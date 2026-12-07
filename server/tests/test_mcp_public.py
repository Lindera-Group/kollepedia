"""The public MCP endpoint at /mcp: read-only, anonymous visibility.

The session manager behind the Streamable HTTP transport can be started once
per process, so one TestClient with the MCP lifespan is shared by the module;
the tools' session factory is pointed at the per-test in-memory engine.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from starlette.applications import Starlette
from starlette.routing import Route

from app import api_keys, graph, mcp_public
from app.models import (
    ApiKey,
    Collection,
    Concept,
    ConceptRelation,
    LegacyId,
    Organisation,
    OrgMembership,
    User,
    Version,
    VersionEdge,
    utcnow,
)
from tests.test_api import _create_concept
from tests.test_search import _age_main_branch

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


@pytest.fixture(scope="module")
def mcp_client():
    @asynccontextmanager
    async def lifespan(_app):
        async with mcp_public.mcp.session_manager.run():
            yield

    test_app = Starlette(
        routes=[Route("/mcp", endpoint=mcp_public.asgi, methods=["GET", "POST", "DELETE"])],
        lifespan=lifespan,
    )
    with TestClient(test_app) as c:
        yield c


@pytest.fixture()
def mcp_db(engine, monkeypatch):
    monkeypatch.setattr(
        mcp_public,
        "SessionLocal",
        sessionmaker(bind=engine, autoflush=False, expire_on_commit=False),
    )


def _post(mcp_client, method: str, params: dict | None = None, rid: int = 1, key: str = ""):
    body: dict = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        body["params"] = params
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {key}"} if key else MCP_HEADERS
    return mcp_client.post("/mcp", headers=headers, content=json.dumps(body))


def _rpc(mcp_client, method: str, params: dict | None = None, rid: int = 1, key: str = ""):
    resp = _post(mcp_client, method, params, rid, key)
    assert resp.status_code == 200, (resp.status_code, resp.text[:300])
    return resp.json()


def _call(mcp_client, name: str, arguments: dict, key: str = ""):
    data = _rpc(mcp_client, "tools/call", {"name": name, "arguments": arguments}, rid=2, key=key)
    result = data["result"]
    if result.get("isError"):
        return None, result["content"][0]["text"]
    structured = result.get("structuredContent")
    if structured is not None:
        return structured.get("result", structured), None
    return json.loads(result["content"][0]["text"]), None


def test_tools_are_the_five_readers_and_the_three_writers(mcp_client):
    data = _rpc(mcp_client, "tools/list")
    tools = {t["name"]: t for t in data["result"]["tools"]}
    assert sorted(tools) == sorted(mcp_public.READ_TOOLS + mcp_public.WRITE_TOOLS)
    assert sorted(mcp_public.WRITE_TOOLS) == [
        "create_concept",
        "revise_concept",
        "synthesize_concept",
    ]
    # Clients decide from the hints which calls to let through unasked.
    for name in mcp_public.READ_TOOLS:
        assert tools[name]["annotations"]["readOnlyHint"] is True
    for name in mcp_public.WRITE_TOOLS:
        assert tools[name]["annotations"]["readOnlyHint"] is False
        assert tools[name]["annotations"]["destructiveHint"] is False
    assert not any(n.startswith(("delete", "update", "import")) for n in tools)


def test_search_and_read_see_only_public_collections(mcp_client, mcp_db, client, db, collection):
    # The hidden collection is public while the concept is written through the
    # API (the dev identity may not write into org-private space), then hidden.
    private = Collection(slug="intern-lista", name="Intern lista")
    db.add(private)
    db.commit()
    public_concept = _create_concept(client, collection.id, form="hållplats", definition="öppen")
    hidden = _create_concept(client, private.id, form="hemligt begrepp", definition="intern")
    private.visibility = "org_private"
    db.commit()

    hits, err = _call(mcp_client, "search_concepts", {"q": "hållplats"})
    assert err is None and [h["id"] for h in hits] == [public_concept["id"]]
    assert hits[0]["url"].endswith(f"/concepts/{public_concept['id']}")

    none, err = _call(mcp_client, "search_concepts", {"q": "hemligt"})
    assert err is None and none == []

    _, err = _call(mcp_client, "get_concept", {"concept_id": hidden["id"]})
    assert err is not None and "finns inte" in err

    detail, err = _call(mcp_client, "get_concept", {"concept_id": public_concept["id"]})
    assert err is None
    assert detail["canonical_form"] == "hållplats" and detail["version_count"] == 1

    history, err = _call(mcp_client, "get_concept_history", {"concept_id": public_concept["id"]})
    assert err is None and len(history["versions"]) == 1

    listed, err = _call(mcp_client, "list_collections", {})
    assert err is None
    slugs = {c["slug"] for c in listed}
    assert collection.slug in slugs and "intern-lista" not in slugs


def test_search_returns_hits_in_the_same_order_as_the_site(
    mcp_client, mcp_db, client, db, collection
):
    """search_concepts and GET /concepts (the site's search field) answer the
    same question with the same concepts in the same order."""
    other = Collection(slug="andra-samlingen", name="Andra samlingen")
    db.add(other)
    db.commit()
    _create_concept(
        client, collection.id, form="Analyszon", definition="Ett område nära en hållplats."
    )
    _create_concept(client, collection.id, form="Busshållplats")
    _create_concept(client, other.id, form="Hållplatsläge")
    newer = _create_concept(client, collection.id, form="Hållplats")
    older = _create_concept(client, other.id, form="Hållplats")
    _create_concept(client, collection.id, form="Zon", definition="Ett avgiftsområde.")
    # Equal names: the one that entered the bank first comes first.
    _age_main_branch(db, older["id"], days_ago=30)

    def site(**params) -> list[str]:
        resp = client.get("/api/v1/concepts", params=params, headers={"X-User": ""})
        assert resp.status_code == 200, resp.text
        return [item["id"] for item in resp.json()["items"]]

    def over_mcp(**arguments) -> list[str]:
        hits, err = _call(mcp_client, "search_concepts", arguments)
        assert err is None, err
        return [hit["id"] for hit in hits]

    hits, err = _call(mcp_client, "search_concepts", {"q": "hållplats", "limit": 100})
    assert err is None, err
    # Exact name, name-prefix, name-contains, definition-only — not alphabetical.
    assert [h["canonical_form"] for h in hits] == [
        "Hållplats",
        "Hållplats",
        "Hållplatsläge",
        "Busshållplats",
        "Analyszon",
    ]
    assert [h["id"] for h in hits[:2]] == [older["id"], newer["id"]]

    expected = site(q="hållplats", limit=100)
    assert [h["id"] for h in hits] == expected
    # A smaller limit is the head of the same list.
    assert over_mcp(q="hållplats", limit=2) == expected[:2] == site(q="hållplats", limit=2)
    # Surrounding whitespace means the same on both sides.
    assert over_mcp(q="  hållplats ", limit=100) == site(q="  hållplats ", limit=100) == expected
    # One collection.
    narrowed = site(q="hållplats", collection=other.slug, limit=100)
    assert len(narrowed) == 2
    assert over_mcp(q="hållplats", collection=other.slug, limit=100) == narrowed


def test_search_ignores_case_for_swedish_letters(mcp_client, mcp_db, client, collection):
    concept = _create_concept(client, collection.id, form="Övergångsbiljett", definition="x")
    for q in ("övergångsbiljett", "ÖVERGÅNGSBILJETT"):
        hits, err = _call(mcp_client, "search_concepts", {"q": q})
        assert err is None and [h["id"] for h in hits] == [concept["id"]], q


def test_collection_detail_reports_export_rule(mcp_client, mcp_db, db):
    blocked = Collection(
        slug="tillstand",
        name="Tillstånd",
        licence={"label": "© X – no redistribution", "redistribution": "not_permitted"},
    )
    db.add(blocked)
    db.commit()
    detail, err = _call(mcp_client, "get_collection", {"slug": "tillstand"})
    assert err is None
    assert detail["export_allowed"] is False and "export_url" not in detail
    assert detail["licence"] == "© X – no redistribution"


def test_prototype_ids_in_definition_links_resolve_like_on_the_site(
    mcp_client, mcp_db, client, db, collection
):
    """Imported definitions link with the prototype's term ids. The site
    resolves them through legacy_ids; a client that follows such a link over
    MCP must land on the same concept, under its real id."""
    target = _create_concept(client, collection.id, form="hållplatsområde", definition="mål")
    old_id = "00000000-dead-beef-0000-000000000001"
    private = Collection(slug="intern-lista", name="Intern lista", visibility="org_private")
    db.add(private)
    db.flush()
    hidden = graph.create_concept(
        db, collection_id=private.id, canonical_form="hemligt", language="sv", definition_md="x"
    )[0]
    hidden_old_id = "00000000-dead-beef-0000-000000000002"
    db.add_all(
        [
            LegacyId(legacy_id=old_id, concept_id=target["id"]),
            LegacyId(legacy_id=hidden_old_id, concept_id=hidden.id),
        ]
    )
    db.commit()

    detail, err = _call(mcp_client, "get_concept", {"concept_id": old_id})
    assert err is None
    assert detail["id"] == target["id"] and detail["canonical_form"] == "hållplatsområde"
    assert detail["url"].endswith(f"/concepts/{target['id']}")

    history, err = _call(mcp_client, "get_concept_history", {"concept_id": old_id})
    assert err is None and history["concept_id"] == target["id"]

    # An alias never opens a collection the anonymous reader cannot see.
    _, err = _call(mcp_client, "get_concept", {"concept_id": hidden_old_id})
    assert err is not None and "finns inte" in err


def _translation(client, collection_id, source: dict, form: str, definition: str) -> dict:
    """An English concept linked to `source` as its translation."""
    return _create_concept(
        client,
        collection_id,
        form=form,
        definition=definition,
        language="en",
        translated_from_version_id=source["head"]["id"],
    )


def test_translations_tell_same_named_concepts_apart(mcp_client, mcp_db, client, db, collection):
    """A bilingual glossary holds one concept per language and links the pair.
    The term alone does not identify a concept — the same Swedish word is
    there once per English counterpart — so every search hit names its
    translations, and get_concept carries them with their definitions."""
    sv_cluster = _create_concept(
        client, collection.id, form="Hållplatsområde", definition="Grupp av hållplatser."
    )
    en_cluster = _translation(
        client, collection.id, sv_cluster, "Stop cluster", "A group of stops."
    )
    sv_area = _create_concept(
        client, collection.id, form="Hållplatsområde", definition="Område kring en hållplats."
    )
    en_area = _translation(client, collection.id, sv_area, "Stop area", "The area around a stop.")

    hits, err = _call(mcp_client, "search_concepts", {"q": "hållplatsområde"})
    assert err is None
    assert {h["id"]: h["translations"] for h in hits} == {
        sv_cluster["id"]: [
            {"id": en_cluster["id"], "canonical_form": "Stop cluster", "language": "en"}
        ],
        sv_area["id"]: [{"id": en_area["id"], "canonical_form": "Stop area", "language": "en"}],
    }

    # The link reads the same from the other end.
    hits, err = _call(mcp_client, "search_concepts", {"q": "stop cluster"})
    assert err is None and [h["id"] for h in hits] == [en_cluster["id"]]
    assert hits[0]["translations"] == [
        {"id": sv_cluster["id"], "canonical_form": "Hållplatsområde", "language": "sv"}
    ]

    detail, err = _call(mcp_client, "get_concept", {"concept_id": sv_area["id"]})
    assert err is None
    assert detail["translations"] == [
        {
            "id": en_area["id"],
            "canonical_form": "Stop area",
            "language": "en",
            "definition_md": "The area around a stop.",
            "collection_slug": collection.slug,
            "url": f"{mcp_public.public_origin()}/concepts/{en_area['id']}",
        }
    ]


def test_search_narrows_to_one_language_like_the_site(mcp_client, mcp_db, client, collection):
    sv = _create_concept(client, collection.id, form="Linje", definition="En sträcka.")
    en = _translation(client, collection.id, sv, "Line", "Called linje in Swedish.")

    def site(**params) -> list[str]:
        resp = client.get("/api/v1/concepts", params=params, headers={"X-User": ""})
        assert resp.status_code == 200, resp.text
        return [item["id"] for item in resp.json()["items"]]

    def over_mcp(**arguments) -> list[str]:
        hits, err = _call(mcp_client, "search_concepts", arguments)
        assert err is None
        return [h["id"] for h in hits]

    assert over_mcp(q="linje") == site(q="linje") == [sv["id"], en["id"]]
    assert over_mcp(q="linje", language="sv") == site(q="linje", language="sv") == [sv["id"]]
    assert over_mcp(q="linje", language="en") == site(q="linje", language="en") == [en["id"]]


def test_translations_and_relations_stay_within_what_the_public_may_see(
    mcp_client, mcp_db, client, db, collection
):
    """A translation in a collection the anonymous reader cannot see is not
    named; a relation across collections says which language its other end
    is in, so a mapping between languages is visible as one."""
    private = Collection(slug="intern-lista", name="Intern lista")
    standard = Collection(slug="standarden", name="Standarden")
    db.add_all([private, standard])
    db.commit()
    sv = _create_concept(client, collection.id, form="Hållplats", definition="En plats.")
    hidden = _translation(client, private.id, sv, "Internal stop", "Hidden.")
    mapped = _create_concept(
        client, standard.id, form="Stop place", definition="A place.", language="en"
    )
    db.add(
        ConceptRelation(
            relation_type="exact_match", from_concept_id=sv["id"], to_concept_id=mapped["id"]
        )
    )
    private.visibility = "org_private"
    db.commit()

    detail, err = _call(mcp_client, "get_concept", {"concept_id": sv["id"]})
    assert err is None
    assert detail["translations"] == []
    assert detail["relations"] == [
        {
            "relation_type": "exact_match",
            "direction": "out",
            "concept_id": mapped["id"],
            "canonical_form": "Stop place",
            "language": "en",
            "collection_slug": "standarden",
        }
    ]

    hits, err = _call(mcp_client, "search_concepts", {"q": "hållplats"})
    assert err is None and [h["translations"] for h in hits] == [[]]
    assert hidden["id"] not in json.dumps(detail)


# ── With a personal API key: the holder's own reading rights ─────────────


def _key_for(db, handle: str, scope: str = "read") -> tuple[User, str]:
    user = db.query(User).filter(User.handle == handle).first()
    if user is None:
        user = User(handle=handle, display_name=handle.title())
        db.add(user)
        db.flush()
    raw = api_keys.generate()
    db.add(
        ApiKey(
            user_id=user.id,
            name="test",
            prefix=api_keys.shown_prefix(raw),
            key_hash=api_keys.hash_key(raw),
            scope=scope,
        )
    )
    db.commit()
    return user, raw


def _project_room(client, db, collection):
    """An organisation with one org-private collection holding one concept
    that translates a public one, plus a member and an outsider with keys."""
    org = Organisation(slug="projektet", name="Projektet", is_approved=True)
    room = Collection(slug="projektlista", name="Projektlista")
    db.add_all([org, room])
    db.commit()
    public = _create_concept(client, collection.id, form="Hållplats", definition="En plats.")
    inner = _translation(client, room.id, public, "Project stop", "Internal wording.")
    room.organisation_id = org.id
    room.visibility = "org_private"
    member, member_key = _key_for(db, "medlem")
    _, outsider_key = _key_for(db, "utomstaende")
    membership = OrgMembership(user_id=member.id, organisation_id=org.id, role="viewer")
    db.add(membership)
    db.commit()
    return {
        "public": public,
        "inner": inner,
        "member_key": member_key,
        "outsider_key": outsider_key,
        "membership": membership,
    }


def test_a_members_key_reads_the_organisations_private_collection(
    mcp_client, mcp_db, client, db, collection
):
    room = _project_room(client, db, collection)
    key, inner = room["member_key"], room["inner"]

    listed, err = _call(mcp_client, "list_collections", {}, key=key)
    assert err is None
    by_slug = {c["slug"]: c for c in listed}
    assert by_slug["projektlista"]["visibility"] == "org_private"
    assert by_slug["projektlista"]["organisation"] == "Projektet"
    assert "export_url" not in by_slug["projektlista"]
    assert by_slug[collection.slug]["visibility"] == "public"

    detail, err = _call(mcp_client, "get_collection", {"slug": "projektlista"}, key=key)
    assert err is None and detail["concept_count"] == 1

    hits, err = _call(mcp_client, "search_concepts", {"q": "project stop"}, key=key)
    assert err is None and [h["id"] for h in hits] == [inner["id"]]
    hits, err = _call(
        mcp_client, "search_concepts", {"q": "stop", "collection": "projektlista"}, key=key
    )
    assert err is None and [h["id"] for h in hits] == [inner["id"]]

    concept, err = _call(mcp_client, "get_concept", {"concept_id": inner["id"]}, key=key)
    assert err is None and concept["definition_md"] == "Internal wording."
    history, err = _call(mcp_client, "get_concept_history", {"concept_id": inner["id"]}, key=key)
    assert err is None and len(history["versions"]) == 1

    # The public concept now names its internal translation — to the member.
    public, err = _call(mcp_client, "get_concept", {"concept_id": room["public"]["id"]}, key=key)
    assert err is None and [t["id"] for t in public["translations"]] == [inner["id"]]


def test_an_outsiders_key_and_no_key_read_only_the_public(
    mcp_client, mcp_db, client, db, collection
):
    room = _project_room(client, db, collection)
    inner = room["inner"]

    for key in (room["outsider_key"], ""):
        listed, err = _call(mcp_client, "list_collections", {}, key=key)
        assert err is None and "projektlista" not in {c["slug"] for c in listed}
        _, err = _call(mcp_client, "get_collection", {"slug": "projektlista"}, key=key)
        assert err is not None and "finns inte" in err
        hits, err = _call(mcp_client, "search_concepts", {"q": "project stop"}, key=key)
        assert err is None and hits == []
        hits, err = _call(
            mcp_client, "search_concepts", {"q": "stop", "collection": "projektlista"}, key=key
        )
        assert err is None and hits == []
        for tool in ("get_concept", "get_concept_history"):
            _, err = _call(mcp_client, tool, {"concept_id": inner["id"]}, key=key)
            assert err is not None and "finns inte" in err
        public, err = _call(
            mcp_client, "get_concept", {"concept_id": room["public"]["id"]}, key=key
        )
        assert err is None and public["translations"] == []
        assert inner["id"] not in json.dumps(public)


def test_rights_are_read_at_each_call_not_frozen_into_the_key(
    mcp_client, mcp_db, client, db, collection
):
    room = _project_room(client, db, collection)
    key = room["member_key"]
    hits, _ = _call(mcp_client, "search_concepts", {"q": "project stop"}, key=key)
    assert len(hits) == 1

    room["membership"].ended_at = utcnow()
    db.commit()

    hits, err = _call(mcp_client, "search_concepts", {"q": "project stop"}, key=key)
    assert err is None and hits == []


def test_a_private_sandbox_is_read_by_its_creator_only(mcp_client, mcp_db, client, db):
    owner, owner_key = _key_for(db, "skapare")
    _, other_key = _key_for(db, "annan")
    sandbox = Collection(slug="sandlada", name="Sandlåda")
    db.add(sandbox)
    db.commit()
    concept = _create_concept(client, sandbox.id, form="Utkast", definition="Bara mitt.")
    sandbox.visibility = "private"
    sandbox.created_by = owner.id
    db.commit()

    mine, err = _call(mcp_client, "get_concept", {"concept_id": concept["id"]}, key=owner_key)
    assert err is None and mine["canonical_form"] == "Utkast"
    _, err = _call(mcp_client, "get_concept", {"concept_id": concept["id"]}, key=other_key)
    assert err is not None and "finns inte" in err


def test_a_bad_key_is_refused_never_downgraded_to_anonymous(
    mcp_client, mcp_db, client, db, collection
):
    _create_concept(client, collection.id, form="hållplats", definition="öppen")
    user, key = _key_for(db, "medlem")
    call = {"name": "search_concepts", "arguments": {"q": "hållplats"}}

    assert _post(mcp_client, "tools/call", call, key=key).status_code == 200

    unknown = _post(mcp_client, "tools/call", call, key=api_keys.generate())
    assert unknown.status_code == 401
    assert unknown.headers["www-authenticate"].startswith("Bearer")
    assert "hållplats" not in unknown.text
    assert _post(mcp_client, "tools/list", key="inte-en-nyckel").status_code == 401

    user.is_active = False
    db.commit()
    assert _post(mcp_client, "tools/call", call, key=key).status_code == 401

    user.is_active = True
    db.query(ApiKey).update({ApiKey.revoked_at: utcnow()})
    db.commit()
    assert _post(mcp_client, "tools/call", call, key=key).status_code == 401


def test_a_call_with_a_key_stamps_its_use(mcp_client, mcp_db, db):
    _, key = _key_for(db, "medlem")

    _call(mcp_client, "list_collections", {}, key=key)

    db.expire_all()
    assert db.query(ApiKey).one().last_used_at is not None


# ── With a key made to write: the holder's own editing rights ────────────

MODEL = "claude-fable-5-2"


def _workshop(db, role: str = "editor"):
    """An organisation with an org-private collection, and a member of the
    given role who holds a write key and a read key."""
    org = Organisation(slug="verkstaden", name="Verkstaden", is_approved=True)
    db.add(org)
    db.flush()
    room = Collection(
        slug="verkstadslista",
        name="Verkstadslista",
        organisation_id=org.id,
        visibility="org_private",
        edit_policy="org",
    )
    db.add(room)
    member, write_key = _key_for(db, "skribent", scope="write")
    _, read_key = _key_for(db, "skribent")
    db.add(OrgMembership(user_id=member.id, organisation_id=org.id, role=role))
    db.commit()
    return {"org": org, "room": room, "member": member, "write": write_key, "read": read_key}


def _new_concept(mcp_client, key: str, **overrides):
    arguments = {
        "collection": "verkstadslista",
        "canonical_form": "Kombinerad resa",
        "definition_md": "En resa med flera färdsätt.",
        "model": MODEL,
        **overrides,
    }
    return _call(mcp_client, "create_concept", arguments, key=key)


def test_a_write_key_creates_a_concept_marked_as_written_by_a_model(mcp_client, mcp_db, db):
    shop = _workshop(db)

    made, err = _new_concept(mcp_client, shop["write"], note="Första utkastet.", tags=["resa"])

    assert err is None
    assert made["canonical_form"] == "Kombinerad resa" and made["status"] == "draft"
    assert made["collection_slug"] == "verkstadslista"
    assert made["provenance"] == {"kind": "llm", "model": MODEL, "via": "mcp"}
    assert made["author"] == "Skribent"
    assert made["url"].endswith(f"/concepts/{made['concept_id']}")

    version = db.get(Version, made["version_id"])
    assert version.created_by == shop["member"].id
    assert version.provenance == {"kind": "llm", "model": MODEL, "via": "mcp"}
    assert (version.definition_md, version.tags, version.note) == (
        "En resa med flera färdsätt.",
        ["resa"],
        "Första utkastet.",
    )
    assert db.get(Concept, made["concept_id"]).created_by == shop["member"].id

    # What was written reads back, with the version to base the next edit on.
    read, err = _call(
        mcp_client, "get_concept", {"concept_id": made["concept_id"]}, key=shop["read"]
    )
    assert err is None and read["version_id"] == made["version_id"]
    history, _ = _call(
        mcp_client, "get_concept_history", {"concept_id": made["concept_id"]}, key=shop["read"]
    )
    assert history["versions"][0]["provenance"]["kind"] == "llm"


def test_writing_needs_a_key_made_to_write(mcp_client, mcp_db, db):
    shop = _workshop(db)

    _, err = _new_concept(mcp_client, "")
    assert err is not None and "API-nyckel" in err
    _, err = _new_concept(mcp_client, shop["read"])
    assert err is not None and "skrivrätt" in err

    assert db.query(Concept).count() == 0


def test_a_write_key_writes_only_where_its_owner_may_edit(
    mcp_client, mcp_db, client, db, collection
):
    shop = _workshop(db, role="viewer")
    _, outsider = _key_for(db, "utomstaende", scope="write")

    # A reader in the organisation sees the collection but may not edit it.
    _, err = _new_concept(mcp_client, shop["write"])
    assert err is not None and "collection_edit_forbidden" in err
    # To an outsider the collection does not exist.
    _, err = _new_concept(mcp_client, outsider)
    assert err is not None and "finns inte" in err
    assert db.query(Concept).count() == 0

    # A locked collection takes no revisions from a member who is not admin.
    membership = db.query(OrgMembership).filter_by(user_id=shop["member"].id).one()
    membership.role = "editor"
    db.commit()
    made, err = _new_concept(mcp_client, shop["write"])
    assert err is None
    shop["room"].is_locked = True
    db.commit()
    _, err = _call(
        mcp_client,
        "revise_concept",
        {
            "concept_id": made["concept_id"],
            "base_version_id": made["version_id"],
            "canonical_form": "Kombinerad resa",
            "definition_md": "Ändrad.",
            "note": "Försök.",
            "model": MODEL,
        },
        key=shop["write"],
    )
    assert err is not None and "collection_locked" in err
    assert db.query(Version).count() == 1


def test_revising_moves_the_head_and_refuses_a_stale_base(mcp_client, mcp_db, db):
    shop = _workshop(db)
    made, _ = _new_concept(mcp_client, shop["write"], tags=["resa"])
    revision = {
        "concept_id": made["concept_id"],
        "base_version_id": made["version_id"],
        "canonical_form": "Kombinerad resa",
        "definition_md": "En resa där flera färdsätt ingår i samma erbjudande.",
        "note": "Skärpt avgränsning.",
        "model": MODEL,
        "status": "proposed",
    }

    revised, err = _call(mcp_client, "revise_concept", revision, key=shop["write"])

    assert err is None and revised["status"] == "proposed"
    head = graph.head_of(db, db.get(Concept, made["concept_id"]))
    assert head.id == revised["version_id"] and head.tags == ["resa"]
    assert head.provenance["kind"] == "llm" and head.note == "Skärpt avgränsning."
    edge = db.query(VersionEdge).filter_by(child_id=head.id).one()
    assert (edge.parent_id, edge.edge_type) == (made["version_id"], "revised_from")

    # The same base again: someone has moved the concept on since it was read.
    _, err = _call(mcp_client, "revise_concept", revision, key=shop["write"])
    assert err is not None and "base_not_head" in err and "get_concept" in err
    assert db.query(Version).count() == 2

    # A revision says why, and names the model that wrote it.
    current = {**revision, "base_version_id": revised["version_id"]}
    for broken in ({"note": " "}, {"model": ""}, {"canonical_form": "  "}, {"status": "endorsed"}):
        _, err = _call(mcp_client, "revise_concept", {**current, **broken}, key=shop["write"])
        assert err is not None, broken
    assert db.query(Version).count() == 2


def test_synthesis_records_every_source_the_writer_may_read(
    mcp_client, mcp_db, client, db, collection
):
    shop = _workshop(db)
    made, _ = _new_concept(mcp_client, shop["write"])
    public = _create_concept(client, collection.id, form="Resa", definition="En förflyttning.")
    hidden_room = Collection(slug="annans-lista", name="Annans lista")
    db.add(hidden_room)
    db.commit()
    hidden = _create_concept(client, hidden_room.id, form="Hemlig", definition="Intern.")
    hidden_room.visibility = "org_private"
    db.commit()
    synthesis = {
        "concept_id": made["concept_id"],
        "base_version_id": made["version_id"],
        "source_version_ids": [public["head"]["id"]],
        "canonical_form": "Kombinerad resa",
        "definition_md": "En förflyttning med flera färdsätt.",
        "note": "Sammanvägd med Testsamlingens definition av resa.",
        "model": MODEL,
    }

    # A source the writer may not read is answered like one that does not exist.
    _, err = _call(
        mcp_client,
        "synthesize_concept",
        {**synthesis, "source_version_ids": [public["head"]["id"], hidden["head"]["id"]]},
        key=shop["write"],
    )
    assert err is not None and "finns inte" in err
    _, err = _call(
        mcp_client,
        "synthesize_concept",
        {**synthesis, "source_version_ids": [made["version_id"]]},
        key=shop["write"],
    )
    assert err is not None and "source_version_ids" in err
    assert db.query(Version).filter_by(concept_id=made["concept_id"]).count() == 1

    merged, err = _call(mcp_client, "synthesize_concept", synthesis, key=shop["write"])

    assert err is None
    edges = (
        db.query(VersionEdge)
        .filter_by(child_id=merged["version_id"])
        .order_by(VersionEdge.ordinal)
        .all()
    )
    assert [(e.parent_id, e.edge_type) for e in edges] == [
        (made["version_id"], "synthesized_from"),
        (public["head"]["id"], "synthesized_from"),
    ]
    assert db.get(Version, merged["version_id"]).provenance["kind"] == "llm"


def test_a_new_concept_can_be_the_translation_of_another(
    mcp_client, mcp_db, client, db, collection
):
    shop = _workshop(db)
    made, _ = _new_concept(mcp_client, shop["write"])

    english, err = _new_concept(
        mcp_client,
        shop["write"],
        canonical_form="Combined journey",
        definition_md="A journey using several modes.",
        language="en",
        translation_of=made["concept_id"],
    )

    assert err is None and english["language"] == "en"
    read, _ = _call(
        mcp_client, "get_concept", {"concept_id": made["concept_id"]}, key=shop["read"]
    )
    assert [t["id"] for t in read["translations"]] == [english["concept_id"]]

    _, err = _new_concept(mcp_client, shop["write"], language="de")
    assert err is not None and "language" in err
