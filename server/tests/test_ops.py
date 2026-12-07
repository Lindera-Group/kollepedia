"""scripts/ops.py — the super admin's hands inside the container."""

from __future__ import annotations

import importlib.util
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from app.models import (
    EmailMessage,
    Organisation,
    OrgMembership,
    RefreshToken,
    ResetToken,
    User,
    utcnow,
)
from app.routers.auth import hash_token

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _ops():
    spec = importlib.util.spec_from_file_location("ops", SCRIPTS / "ops.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _org(db, slug="svensk-kollektivtrafik", name="Svensk Kollektivtrafik") -> Organisation:
    org = Organisation(slug=slug, name=name, is_approved=True, org_type="industry_association")
    db.add(org)
    db.commit()
    return org


def test_provision_user_creates_verified_passwordless_member_with_reset_link(db) -> None:
    ops = _ops()
    org = _org(db)

    result = ops.provision_user(
        db,
        display_name="Jonas Johansson",
        email="Jonas@Example.org",
        org_slug=org.slug,
        role="admin",
        owner=True,
        origin="https://staging.example",
    )

    user = db.scalar(select(User).where(User.handle == "jonas-johansson"))
    assert user is not None
    assert result["created"] is True and result["membership_created"] is True
    assert user.email == "jonas@example.org"
    assert user.email_verified is True
    # Not NULL (a NULL hash is a claimable author profile), not a usable password.
    assert user.password_hash is not None and user.password_hash.startswith("$argon2")
    assert user.review_status == "approved"
    assert user.affiliation == "Svensk Kollektivtrafik"
    membership = db.scalar(select(OrgMembership).where(OrgMembership.user_id == user.id))
    assert membership is not None and membership.role == "admin" and membership.kind == "member"
    db.refresh(org)
    assert org.owner_user_id == user.id

    link = result["reset_link"]
    assert link.startswith("https://staging.example/reset?token=")
    raw = link.split("token=", 1)[1]
    token = db.scalar(select(ResetToken).where(ResetToken.token_hash == hash_token(raw)))
    assert token is not None and token.user_id == user.id and token.consumed_at is None
    # The report never prints the full address.
    text = ops.report(db)
    assert "jonas-johansson" in text and "j***@example.org" in text
    assert "jonas@example.org" not in text


def test_provision_user_is_idempotent_and_can_change_role(db) -> None:
    ops = _ops()
    org = _org(db)
    first = ops.provision_user(
        db, display_name="Mattias Andersson", email="m@example.org", org_slug=org.slug
    )
    second = ops.provision_user(
        db,
        display_name="Mattias Andersson",
        email="m@example.org",
        org_slug=org.slug,
        role="admin",
    )

    assert first["created"] is True and second["created"] is False
    assert second["membership_created"] is False
    users = db.scalars(select(User).where(User.email == "m@example.org")).all()
    assert len(users) == 1
    membership = db.scalar(select(OrgMembership).where(OrgMembership.user_id == users[0].id))
    assert membership is not None and membership.role == "admin"


def test_provision_user_requires_an_existing_organisation(db) -> None:
    ops = _ops()
    try:
        ops.provision_user(db, display_name="X Y", email="x@example.org", org_slug="saknas")
    except SystemExit as exc:
        assert "saknas" in str(exc)
    else:
        raise AssertionError("expected SystemExit for a missing organisation")


def test_reset_link_invalidates_earlier_tokens_and_refuses_super_admins(db) -> None:
    ops = _ops()
    org = _org(db)
    first = ops.provision_user(
        db, display_name="Eva Ek", email="eva@example.org", org_slug=org.slug
    )
    user = db.scalar(select(User).where(User.email == "eva@example.org"))
    assert user is not None
    second = ops.reset_link(db, user.handle, "https://x")

    raw_first = first["reset_link"].split("token=", 1)[1]
    raw_second = second.split("token=", 1)[1]
    t1 = db.scalar(select(ResetToken).where(ResetToken.token_hash == hash_token(raw_first)))
    t2 = db.scalar(select(ResetToken).where(ResetToken.token_hash == hash_token(raw_second)))
    assert t1 is not None and t1.consumed_at is not None  # superseded
    assert t2 is not None and t2.consumed_at is None

    user.is_super_admin = True
    db.commit()
    try:
        ops.reset_link(db, user.handle, "https://x")
    except SystemExit as exc:
        assert "superadmin" in str(exc)
    else:
        raise AssertionError("expected SystemExit for a super-admin target")


def test_account_shows_links_sessions_and_mail_without_secrets(db) -> None:
    ops = _ops()
    org = _org(db)
    first = ops.provision_user(
        db,
        display_name="Jonas Johansson",
        email="jonas@example.org",
        org_slug=org.slug,
        role="admin",
    )
    user = db.scalar(select(User).where(User.email == "jonas@example.org"))
    assert user is not None
    # A second link supersedes the first; the person then uses the second one,
    # logs in, and the system has mailed the address once.
    second = ops.reset_link(db, user.handle, "https://x")
    raw_second = second.split("token=", 1)[1]
    used = db.scalar(select(ResetToken).where(ResetToken.token_hash == hash_token(raw_second)))
    assert used is not None
    used.consumed_at = utcnow() + timedelta(minutes=5)
    db.add(
        RefreshToken(
            user_id=user.id, token_hash="a" * 64, expires_at=utcnow() + timedelta(days=30)
        )
    )
    db.add(
        EmailMessage(
            to_addr="Jonas@Example.org",
            subject="s",
            body_text="b",
            template="reset_password",
            status="sent",
            sent_at=utcnow(),
        )
    )
    db.commit()

    text = ops.account(db, "jonas-johansson")
    assert "jonas-johansson" in text and "j***@example.org" in text
    assert "jonas@example.org" not in text
    assert "svensk-kollektivtrafik (admin/member)" in text
    assert "ersatt av ny länk" in text and "använd 20" in text
    assert "Inloggningar: 1 sessioner, 1 aktiva" in text
    assert "reset_password | sent" in text
    raw_first = first["reset_link"].split("token=", 1)[1]
    for secret in (raw_first, raw_second, used.token_hash, "a" * 64):
        assert secret not in text

    try:
        ops.account(db, "finns-inte")
    except SystemExit as exc:
        assert "finns inte" in str(exc)
    else:
        raise AssertionError("expected SystemExit for an unknown handle")


def test_create_org_is_approved_ownerless_and_idempotent(db) -> None:
    ops = _ops()

    made = ops.create_org(db, slug=" Projekt-Ett ", name=" Projekt Ett ")

    org = db.scalar(select(Organisation).where(Organisation.slug == "projekt-ett"))
    assert org is not None and made["created"] is True
    assert org.name == "Projekt Ett"
    assert org.is_approved is True and org.is_suspended is False
    assert org.owner_user_id is None and org.org_type is None
    assert db.scalars(select(OrgMembership)).all() == []

    again = ops.create_org(db, slug="projekt-ett", name="Projekt Ett")
    assert again["created"] is False
    assert len(db.scalars(select(Organisation)).all()) == 1


def test_create_org_refuses_what_the_app_refuses(db) -> None:
    ops = _ops()
    _org(db)

    for kwargs, needle in (
        ({"slug": "Två ord", "name": "Två ord"}, "Ogiltig slug"),
        ({"slug": "svensk-kollektivtrafik", "name": "Något annat"}, "tillhör redan"),
        ({"slug": "annan-slug", "name": "Svensk Kollektivtrafik"}, "finns redan"),
        ({"slug": "ny", "name": "Ny", "org_type": "klubb"}, "Ogiltig typ"),
    ):
        try:
            ops.create_org(db, **kwargs)
        except SystemExit as exc:
            assert needle in str(exc)
        else:
            raise AssertionError(f"expected SystemExit for {kwargs}")
    assert len(db.scalars(select(Organisation)).all()) == 1


def test_add_member_attaches_changes_role_and_issues_no_link(db) -> None:
    ops = _ops()
    org = _org(db)
    user = User(handle="anna", display_name="Anna", password_hash="x", review_status="approved")
    db.add(user)
    db.commit()

    first = ops.add_member(db, handle="Anna", org_slug=org.slug, role="editor")
    assert first == {
        "handle": "anna",
        "org": org.slug,
        "role": "editor",
        "kind": "member",
        "membership_created": True,
    }
    second = ops.add_member(db, handle="anna", org_slug=org.slug, role="admin")
    assert second["membership_created"] is False

    rows = db.scalars(select(OrgMembership).where(OrgMembership.user_id == user.id)).all()
    assert [(m.role, m.kind, m.ended_at) for m in rows] == [("admin", "member", None)]
    assert db.scalars(select(ResetToken)).all() == []


def test_add_member_as_guest_sets_the_kind_and_keeps_the_guest_rules(db) -> None:
    ops = _ops()
    org = _org(db)
    anna = User(handle="anna", display_name="Anna", password_hash="x", review_status="approved")
    owner = User(handle="olle", display_name="Olle", password_hash="x", review_status="approved")
    db.add_all([anna, owner])
    db.flush()
    org.owner_user_id = owner.id
    db.commit()

    added = ops.add_member(db, handle="anna", org_slug=org.slug, role="editor", kind="guest")
    assert (added["kind"], added["membership_created"]) == ("guest", True)
    # Stating the kind again changes an existing membership, like the role.
    again = ops.add_member(db, handle="anna", org_slug=org.slug, role="viewer", kind="member")
    assert again["membership_created"] is False
    rows = db.scalars(select(OrgMembership).where(OrgMembership.user_id == anna.id)).all()
    assert [(m.role, m.kind) for m in rows] == [("viewer", "member")]

    for kwargs in (
        {"handle": "anna", "role": "admin", "kind": "guest"},  # a guest is never admin
        {"handle": "olle", "role": "editor", "kind": "guest"},  # nor the owner
        {"handle": "anna", "role": "editor", "kind": "visitor"},
    ):
        try:
            ops.add_member(db, org_slug=org.slug, **kwargs)
        except SystemExit:
            db.rollback()
        else:
            raise AssertionError(f"expected SystemExit for {kwargs}")
    rows = db.scalars(select(OrgMembership).where(OrgMembership.user_id == anna.id)).all()
    assert [(m.role, m.kind) for m in rows] == [("viewer", "member")]
    assert db.scalars(select(OrgMembership).where(OrgMembership.user_id == owner.id)).all() == []


def test_add_member_reinvites_after_an_ended_membership(db) -> None:
    ops = _ops()
    org = _org(db)
    user = User(handle="anna", display_name="Anna", password_hash="x", review_status="approved")
    db.add(user)
    db.flush()
    db.add(
        OrgMembership(user_id=user.id, organisation_id=org.id, role="viewer", ended_at=utcnow())
    )
    db.commit()

    added = ops.add_member(db, handle="anna", org_slug=org.slug, role="editor")

    assert added["membership_created"] is True
    rows = db.scalars(
        select(OrgMembership)
        .where(OrgMembership.user_id == user.id)
        .order_by(OrgMembership.created_at)
    ).all()
    assert [(m.role, m.ended_at is None) for m in rows] == [("viewer", False), ("editor", True)]


def test_memberships_are_never_given_to_super_admins(db) -> None:
    ops = _ops()
    org = _org(db)
    db.add(
        User(
            handle="root",
            display_name="Root",
            email="root@example.org",
            password_hash="x",
            is_super_admin=True,
        )
    )
    db.commit()

    for attempt in (
        lambda: ops.add_member(db, handle="root", org_slug=org.slug, role="admin"),
        lambda: ops.provision_user(
            db, display_name="Root", email="root@example.org", org_slug=org.slug
        ),
    ):
        try:
            attempt()
        except SystemExit as exc:
            assert "superadmin" in str(exc)
        else:
            raise AssertionError("expected SystemExit")
        db.rollback()
    assert db.scalars(select(OrgMembership)).all() == []
