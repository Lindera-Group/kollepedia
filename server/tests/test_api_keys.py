"""Personal API keys (/api-keys): made, listed and revoked by their owner.

What a key lets its holder read over MCP is covered in test_mcp_public.py."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app import api_keys
from app.models import ApiKey, ResetToken, User, utcnow
from app.routers.auth import hash_token
from tests.test_auth import _bearer, _register

ANNA = {"X-User": "anna"}
BERIT = {"X-User": "berit"}


def _make(client, name="Min assistent", headers=ANNA):
    resp = client.post("/api/v1/api-keys", json={"name": name}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_key_is_shown_once_and_only_its_hash_is_kept(client, db) -> None:
    made = _make(client)

    assert made["key"].startswith(api_keys.KEY_PREFIX) and len(made["key"]) > 40
    assert made["name"] == "Min assistent"
    assert made["key"].startswith(made["prefix"]) and len(made["prefix"]) < 16

    row = db.scalars(select(ApiKey)).one()
    assert row.key_hash == api_keys.hash_key(made["key"])
    assert made["key"] not in (row.name, row.prefix, row.key_hash)

    listed = client.get("/api/v1/api-keys", headers=ANNA).json()
    assert [k["id"] for k in listed] == [made["id"]]
    assert "key" not in listed[0] and listed[0]["last_used_at"] is None


def test_a_key_reads_unless_it_is_made_to_write(client, db) -> None:
    reading = _make(client)
    resp = client.post(
        "/api/v1/api-keys", json={"name": "Skrivare", "scope": "write"}, headers=ANNA
    )
    assert resp.status_code == 201, resp.text
    writing = resp.json()

    assert (reading["scope"], writing["scope"]) == ("read", "write")
    listed = {k["name"]: k["scope"] for k in client.get("/api/v1/api-keys", headers=ANNA).json()}
    assert listed == {"Min assistent": "read", "Skrivare": "write"}
    found = api_keys.find(db, writing["key"])
    assert found is not None and found[0].scope == "write"

    resp = client.post("/api/v1/api-keys", json={"name": "Allt", "scope": "admin"}, headers=ANNA)
    assert resp.status_code == 422 and resp.json()["detail"]["code"] == "api_key_scope_invalid"


def test_keys_belong_to_their_owner(client) -> None:
    mine = _make(client)
    _make(client, name="Berits", headers=BERIT)

    assert [k["name"] for k in client.get("/api/v1/api-keys", headers=ANNA).json()] == [
        "Min assistent"
    ]
    # Somebody else's key is not there to revoke.
    resp = client.delete(f"/api/v1/api-keys/{mine['id']}", headers=BERIT)
    assert resp.status_code == 404 and resp.json()["detail"]["code"] == "api_key_not_found"
    assert len(client.get("/api/v1/api-keys", headers=ANNA).json()) == 1


def test_revoking_keeps_the_row_and_stops_the_key(client, db) -> None:
    made = _make(client)

    assert client.delete(f"/api/v1/api-keys/{made['id']}", headers=ANNA).status_code == 204

    assert client.get("/api/v1/api-keys", headers=ANNA).json() == []
    row = db.scalars(select(ApiKey)).one()
    assert row.revoked_at is not None
    assert api_keys.authenticate(db, made["key"]) is None
    # Already revoked: nothing left to revoke.
    assert client.delete(f"/api/v1/api-keys/{made['id']}", headers=ANNA).status_code == 404


def test_name_is_required_and_bounded(client) -> None:
    for name in ("", "   ", "x" * 61):
        resp = client.post("/api/v1/api-keys", json={"name": name}, headers=ANNA)
        assert resp.status_code == 422, name
        assert resp.json()["detail"]["code"] == "api_key_name_invalid"


def test_a_user_holds_a_bounded_number_of_active_keys(client) -> None:
    made = [_make(client, name=f"Nyckel {i}") for i in range(api_keys.MAX_ACTIVE_KEYS)]

    resp = client.post("/api/v1/api-keys", json={"name": "En till"}, headers=ANNA)
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "api_key_limit"

    # A revoked key frees its place.
    client.delete(f"/api/v1/api-keys/{made[0]['id']}", headers=ANNA)
    _make(client, name="En till")


def test_keys_need_a_login_and_are_not_for_super_admins(client, db) -> None:
    anonymous = {"X-User": ""}
    assert client.get("/api/v1/api-keys", headers=anonymous).status_code == 401
    assert (
        client.post("/api/v1/api-keys", json={"name": "x"}, headers=anonymous).status_code == 401
    )

    db.add(User(handle="root", display_name="Root", is_super_admin=True))
    db.commit()
    resp = client.post("/api/v1/api-keys", json={"name": "x"}, headers={"X-User": "root"})
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == "api_key_super_admin"


def test_authenticate_follows_the_account(client, db) -> None:
    made = _make(client)
    user = db.scalar(select(User).where(User.handle == "anna"))

    assert api_keys.authenticate(db, made["key"]).id == user.id
    assert api_keys.authenticate(db, made["key"] + "x") is None
    assert api_keys.authenticate(db, "") is None

    user.is_active = False
    db.commit()
    assert api_keys.authenticate(db, made["key"]) is None

    user.is_active = True
    user.is_super_admin = True
    db.commit()
    assert api_keys.authenticate(db, made["key"]) is None


def test_use_is_stamped_but_not_on_every_call(client, db) -> None:
    made = _make(client)

    api_keys.authenticate(db, made["key"], touch=True)
    db.commit()
    row = db.scalars(select(ApiKey)).one()
    first = row.last_used_at
    assert first is not None

    api_keys.authenticate(db, made["key"], touch=True)
    db.commit()
    db.refresh(row)
    assert row.last_used_at == first


# ── A key is another device: it does not outlive a change of credentials ──


def _account_with_key(client):
    """A password account (not the first one, which becomes super admin)."""
    admin = _register(client, "forsta")
    anna = _register(client, "anna")
    return admin, anna, _make(client, headers=_bearer(anna))


def test_changing_the_password_revokes_every_key(client, db) -> None:
    _, anna, made = _account_with_key(client)
    assert api_keys.authenticate(db, made["key"]) is not None

    resp = client.post(
        "/api/v1/auth/password",
        json={"current_password": "hemligt-losenord", "new_password": "ett-helt-nytt-losenord"},
        headers=_bearer(anna),
    )
    assert resp.status_code == 204, resp.text

    db.expire_all()
    assert api_keys.authenticate(db, made["key"]) is None
    assert client.get("/api/v1/api-keys", headers=_bearer(anna)).json() == []


def test_resetting_the_password_revokes_every_key(client, db) -> None:
    _, anna, made = _account_with_key(client)
    db.add(
        ResetToken(
            user_id=anna["user"]["id"],
            token_hash=hash_token("engangslank"),
            expires_at=utcnow() + timedelta(hours=1),
        )
    )
    db.commit()

    resp = client.post(
        "/api/v1/auth/reset",
        json={"token": "engangslank", "new_password": "ett-helt-nytt-losenord"},
        headers={"X-User": ""},
    )
    assert resp.status_code == 204, resp.text

    db.expire_all()
    assert api_keys.authenticate(db, made["key"]) is None


def test_suspending_an_account_revokes_its_keys_for_good(client, db) -> None:
    admin, anna, made = _account_with_key(client)
    user_id = anna["user"]["id"]

    for active in (False, True):
        resp = client.patch(
            f"/api/v1/admin/users/{user_id}", json={"is_active": active}, headers=_bearer(admin)
        )
        assert resp.status_code == 200, resp.text

    # Restored, the account makes new keys; the old ones stay dead.
    db.expire_all()
    assert api_keys.authenticate(db, made["key"]) is None
