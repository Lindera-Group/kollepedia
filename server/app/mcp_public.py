"""The MCP endpoint — read, search and write as the caller may on the site.

Mounted by app/main.py at ``/mcp`` (Streamable HTTP, stateless, JSON
responses), so any MCP client — Claude, Claude Code, Cursor, ChatGPT
connectors — can work with Kollepedia. Without an account it reads what is
public:

    claude mcp add --transport http kollepedia https://kollepedia.se/mcp

With a personal API key (app/api_keys.py, made on the profile page) it reads
as the key's owner: the public collections, the organisation-internal ones
where the owner is a member, and the owner's private sandboxes.

    claude mcp add --transport http kollepedia https://kollepedia.se/mcp \\
        --header "Authorization: Bearer kp_…"

The visibility rule is the site's own (``visible_collection_criterion`` /
``can_view_collection``, asked for the reader at every call), and no bulk
content is offered for collections whose licence forbids redistribution
(they stay searchable; ``export_allowed`` says so). A key that is unknown or
revoked is refused with 401 — never read as "no key".

A key made to write (scope ``write``) may also use the three writing tools:
a new concept, a revision, a synthesis. They go through the same graph
service and the same write guard as the site (``ensure_write_allowed``), so
a key writes exactly where its owner may edit. The owner is the author of
what is written, and every such version says in its provenance that a model
wrote it: ``{"kind": "llm", "model": …, "via": "mcp"}``.

The stdio server in ``mcp_server.py`` is the local development variant and
is not exposed.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from fastapi import HTTPException
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.server import StreamableHTTPASGIApp
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import ValidationError
from sqlalchemy import func, or_
from sqlalchemy.orm import Session
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from . import api_keys, graph, schemas, search
from .db import SessionLocal
from .deps import (
    can_view_collection,
    ensure_write_allowed,
    export_allowed,
    visible_collection_criterion,
)
from .models import Collection, Concept, ConceptRelation, User, Version

mcp = FastMCP(
    "kollepedia",
    instructions=(
        "Kollepedia är kollektivtrafikens gemensamma begreppsbank (svenska och "
        "engelska). Sök begrepp, läs definitioner med proveniens och versionshistorik, "
        "och se hur samlingar (Transmodel, NeTEx, SUTI, NOPTIS, Kollektivtrafikordboken …) "
        "relaterar. Utan nyckel läser du de publika samlingarna. "
        "Med en personlig API-nyckel (skapas under Profil på sajten och skickas som "
        "Authorization: Bearer) läser du också de samlingar du har rätt till som "
        "inloggad: organisationsinterna samlingar där du är medlem och dina privata "
        "sandlådor. Varje samling anger sin synlighet (visibility).\n\n"
        "Skriva: en nyckel som skapats med skrivrätt får också använda create_concept, "
        "revise_concept och synthesize_concept, i de samlingar där nyckelns ägare får "
        "redigera på sajten. Versioner ändras aldrig; varje skrivning blir en ny version "
        "och historiken finns kvar. Nyckelns ägare står som upphovsperson, och versionen "
        "märks som skriven av en modell: ange alltid din modell i model. Läs begreppet "
        "med get_concept först och skicka dess version_id som base_version_id, så att "
        "ingen annans ändring skrivs över. Nya versioner är utkast (draft) om inget "
        "annat anges. Skriv bara när användaren har bett om det.\n\n"
        "Språk: varje begrepp har ett språk (language: sv eller en). Samma begrepp på "
        "ett annat språk är ett eget begrepp med egen definition, länkat som översättning "
        "(translations i sökträffar och i get_concept). Samma term kan finnas flera "
        "gånger i en samling med olika översättningar; då är det översättningen som "
        "skiljer betydelserna åt. Motsvarigheter mellan samlingar – till exempel mot "
        "Transmodel, som bara finns på engelska – står som relationer (exact_match, "
        "close_match, broader, related_to), och varje relation anger språket i andra "
        "änden. För att harmonisera ett begrepp mellan språk: sök termen, följ "
        "translations till motsvarigheten, och följ dess relationer eller sök dess "
        "term i målsamlingen (search_concepts med collection och language)."
    ),
    stateless_http=True,
    json_response=True,
    streamable_http_path="/",
    # The endpoint sits behind Traefik on known public hosts; the SDK's
    # localhost-oriented DNS-rebinding guard would otherwise reject them.
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)

READ_TOOLS = (
    "list_collections",
    "get_collection",
    "search_concepts",
    "get_concept",
    "get_concept_history",
)
WRITE_TOOLS = ("create_concept", "revise_concept", "synthesize_concept")

# What a client is told about each tool, so that it can let reads through
# and ask its user before a write. Nothing here deletes or overwrites: a
# write adds a version and the history stays.
READS = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITES = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
)

LANGUAGES = ("sv", "en")
# A model writes drafts and proposals; the other statuses are editorial
# decisions made on the site.
WRITABLE_STATUSES = ("draft", "proposed")
MODEL_MAX = 100


def public_origin() -> str:
    """The site's public origin for links in tool results — the first entry of
    CORS_ORIGINS (set per environment in compose), else the dev frontend."""
    raw = os.getenv("CORS_ORIGINS", "").split(",")[0].strip()
    return raw or "http://localhost:5181"


def _snippet(text: str | None, length: int = 240) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= length else text[: length - 1].rstrip() + "…"


def _reader(db: Session, ctx: Context) -> User | None:
    """Who is reading: the owner of the key the call carries, or None for a
    call without one. The gate in front of the transport has already refused
    bad keys; a key that stops being valid between the gate and here is an
    error too, not an anonymous read."""
    request = ctx.request_context.request
    raw = api_keys.bearer(request.headers.get("authorization")) if request is not None else None
    if raw is None:
        return None
    user = api_keys.authenticate(db, raw)
    if user is None:
        raise ValueError("API-nyckeln är ogiltig eller återkallad.")
    return user


def _writer(db: Session, ctx: Context) -> User:
    """Who is writing: the owner of a key made to write. Writing is never
    anonymous here, whatever a collection's edit policy says — what a model
    writes must have a person behind it."""
    request = ctx.request_context.request
    raw = api_keys.bearer(request.headers.get("authorization")) if request is not None else None
    if raw is None:
        raise ValueError(
            "Att skriva kräver en personlig API-nyckel med skrivrätt. Skapa en under "
            "Profil på sajten och skicka den som Authorization: Bearer."
        )
    found = api_keys.find(db, raw)
    if found is None:
        raise ValueError("API-nyckeln är ogiltig eller återkallad.")
    key, user = found
    if key.scope != "write":
        raise ValueError(
            "API-nyckeln får bara läsa. Skapa en nyckel med skrivrätt under Profil på sajten."
        )
    return user


def _llm_provenance(model: str) -> dict[str, Any]:
    model = " ".join((model or "").split())
    if not model or len(model) > MODEL_MAX:
        raise ValueError(
            f"Ange modellen som skrev texten i model (1–{MODEL_MAX} tecken), "
            "till exempel modellens id."
        )
    return {"kind": "llm", "model": model, "via": "mcp"}


def _required(value: str | None, field: str, why: str) -> str:
    value = (value or "").strip()
    if not value:
        raise ValueError(f"{field} saknas: {why}")
    return value


def _status(status: str) -> str:
    if status not in WRITABLE_STATUSES:
        raise ValueError(
            f"status är {' eller '.join(WRITABLE_STATUSES)}; övriga statusar sätts på sajten."
        )
    return status


# Where the site's wording points at something these tools do not offer,
# the refusal says what the caller can do here instead.
REFUSALS = {
    "base_not_head": "Begreppet har fått en ny version sedan du läste det. Läs det igen "
    "med get_concept och gör om ändringen på den nya texten.",
}


def _refusal(detail: Any) -> str:
    """The site's own refusal, with its code, as a tool error."""
    if isinstance(detail, dict):
        code = detail.get("code")
        return f"{REFUSALS.get(code) or detail.get('message')} ({code})"
    return str(detail)


@contextmanager
def _writing(db: Session) -> Iterator[None]:
    """One write: committed whole, or refused whole with the reason the site
    would give (write guard, graph invariants, field limits)."""
    try:
        yield
        db.commit()
    except HTTPException as exc:
        db.rollback()
        raise ValueError(_refusal(exc.detail)) from None
    except ValidationError as exc:
        db.rollback()
        first = exc.errors()[0]
        field = ".".join(str(part) for part in first["loc"])
        raise ValueError(f"{field}: {first['msg']}") from None


def _written(concept: Concept, version: Version, writer: User) -> dict[str, Any]:
    return {
        "concept_id": concept.id,
        "version_id": version.id,
        "canonical_form": version.canonical_form,
        "language": version.language,
        "status": version.status,
        "collection_slug": concept.collection.slug,
        "author": writer.display_name,
        "provenance": dict(version.provenance or {}),
        "url": f"{public_origin()}/concepts/{concept.id}",
    }


def _collection_out(db: Session, c: Collection, count: int) -> dict[str, Any]:
    licence = c.licence or {}
    out: dict[str, Any] = {
        "slug": c.slug,
        "name": c.name,
        "year": c.year,
        "authoritative": c.authoritative,
        "organisation": c.organisation.name if c.organisation else None,
        "visibility": c.visibility,
        "concept_count": count,
        "licence": licence.get("label"),
        "export_allowed": export_allowed(c),
        "url": f"{public_origin()}/collections/{c.slug}",
    }
    # The export link is fetched without the key, so it is only given where
    # it works that way.
    if export_allowed(c) and c.visibility == "public":
        out["export_url"] = f"{public_origin()}/api/v1/collections/{c.slug}/export?format=csv"
    return out


def _readable_concept(db: Session, reader: User | None, concept_id: str) -> Concept:
    """A concept the reader may see. One they may not see is answered exactly
    like one that does not exist. Prototype term ids, which the links in
    imported definitions carry, resolve as they do on the site."""
    concept = graph.find_concept(db, concept_id)
    if concept is None or not can_view_collection(reader, concept.collection):
        raise ValueError(f"Begreppet {concept_id} finns inte.")
    return concept


def _head_out(concept: Concept, head: Version | None) -> dict[str, Any]:
    return {
        "id": concept.id,
        "version_id": head.id if head else None,
        "canonical_form": head.canonical_form if head else None,
        "definition_md": head.definition_md if head else None,
        "language": head.language if head else None,
        "status": head.status if head else None,
        "tags": list(head.tags or []) if head else [],
        "collection_slug": concept.collection.slug,
        "url": f"{public_origin()}/concepts/{concept.id}",
    }


def _relations(db: Session, reader: User | None, concept: Concept) -> list[dict[str, Any]]:
    rows = (
        db.query(ConceptRelation)
        .filter(
            or_(
                ConceptRelation.from_concept_id == concept.id,
                ConceptRelation.to_concept_id == concept.id,
            )
        )
        .all()
    )
    out: list[dict[str, Any]] = []
    for rel in rows:
        other_id = rel.to_concept_id if rel.from_concept_id == concept.id else rel.from_concept_id
        other = db.get(Concept, other_id)
        if other is None or not can_view_collection(reader, other.collection):
            continue
        head = graph.head_of(db, other)
        out.append(
            {
                "relation_type": rel.relation_type,
                "direction": "out" if rel.from_concept_id == concept.id else "in",
                "concept_id": other.id,
                "canonical_form": head.canonical_form if head else None,
                "language": head.language if head else None,
                "collection_slug": other.collection.slug,
            }
        )
    return out


def _translations(
    db: Session, reader: User | None, concept_ids: list[str]
) -> dict[str, list[tuple[Concept, Version]]]:
    """graph.translations_of, without the concepts the reader may not see."""
    return {
        concept_id: [
            (other, shown)
            for other, shown in found
            if can_view_collection(reader, other.collection)
        ]
        for concept_id, found in graph.translations_of(db, concept_ids).items()
    }


# ── Tools ────────────────────────────────────────────────────────────────


@mcp.tool(annotations=READS)
def list_collections(ctx: Context) -> list[dict[str, Any]]:
    """List the terminology collections you may read, with concept counts,
    licence, visibility and whether bulk export is allowed. Without an API
    key that is the public collections; with one, also the
    organisation-internal collections of your organisations (visibility
    org_private) and your own private sandboxes (private)."""
    with SessionLocal() as db:
        reader = _reader(db, ctx)
        counts = dict(
            db.query(Concept.collection_id, func.count(Concept.id))
            .group_by(Concept.collection_id)
            .all()
        )
        collections = (
            db.query(Collection)
            .filter(visible_collection_criterion(reader), Collection.is_archived.is_(False))
            .order_by(Collection.year.asc().nulls_last(), Collection.name.asc())
            .all()
        )
        return [_collection_out(db, c, counts.get(c.id, 0)) for c in collections]


@mcp.tool(annotations=READS)
def get_collection(slug: str, ctx: Context) -> dict[str, Any]:
    """A collection you may read, in detail: description, credits, source,
    licence."""
    with SessionLocal() as db:
        reader = _reader(db, ctx)
        c = db.query(Collection).filter(Collection.slug == slug).first()
        if c is None or not can_view_collection(reader, c):
            raise ValueError(f"Samlingen {slug!r} finns inte.")
        count = db.query(func.count(Concept.id)).filter(Concept.collection_id == c.id).scalar()
        out = _collection_out(db, c, count or 0)
        out.update(
            {
                "description": c.description,
                "credits": c.credits,
                "source_url": c.source_url,
                "archive_url": c.archive_url,
                "is_locked": c.is_locked,
            }
        )
        return out


@mcp.tool(annotations=READS)
def search_concepts(
    q: str,
    ctx: Context,
    collection: str | None = None,
    language: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Search concepts by term or definition text (current head versions), in
    Swedish and English alike, across the collections you may read. Hits come in the same order as
    in the search field on the site: the exact term first, then terms that
    start with the query, terms that contain it, and last concepts where only
    the definition matches; alphabetical within each group. `collection`
    narrows to one collection slug (or several, comma-separated); `language`
    to concepts written in "sv" or "en"; `limit` ≤ 100.

    Each hit names its `translations`: the same concept in the other
    language, a concept of its own to read with get_concept. A term that
    comes back several times from one collection is one concept per meaning;
    the translations tell them apart."""
    limit = max(1, min(int(limit), 100))
    with SessionLocal() as db:
        reader = _reader(db, ctx)
        # The matching and the order are the site's own (app/search.py).
        query = search.in_collections(search.head_query(db, reader), collection)
        query = search.in_language(query, language)
        query, order = search.text_search(query, q)
        rows = query.order_by(*order).limit(limit).all()
        translations = _translations(db, reader, [concept.id for concept, _, _ in rows])
        return [
            {
                "id": concept.id,
                "canonical_form": head.canonical_form,
                "definition": _snippet(head.definition_md),
                "language": head.language,
                "status": head.status,
                "collection_slug": coll.slug,
                "url": f"{public_origin()}/concepts/{concept.id}",
                "translations": [
                    {
                        "id": other.id,
                        "canonical_form": shown.canonical_form,
                        "language": shown.language,
                    }
                    for other, shown in translations.get(concept.id, [])
                ],
            }
            for concept, head, coll in rows
        ]


@mcp.tool(annotations=READS)
def get_concept(concept_id: str, ctx: Context) -> dict[str, Any]:
    """A concept's current definition with tags, its translations, relations
    to other concepts you may read, and its version count. `version_id` is
    the current head version: the base to give when revising the concept.

    `translations` are the same concept in the other language, each with its
    own definition: what the term is called there and how it is defined.
    `relations` are typed links to other concepts (exact_match, close_match,
    broader, related_to), within and across collections; each gives the
    language of the concept at the other end."""
    with SessionLocal() as db:
        reader = _reader(db, ctx)
        concept = _readable_concept(db, reader, concept_id)
        head = graph.head_of(db, concept)
        out = _head_out(concept, head)
        out["version_count"] = (
            db.query(func.count(Version.id)).filter(Version.concept_id == concept.id).scalar() or 0
        )
        out["translations"] = [
            {
                "id": other.id,
                "canonical_form": shown.canonical_form,
                "language": shown.language,
                "definition_md": shown.definition_md,
                "collection_slug": other.collection.slug,
                "url": f"{public_origin()}/concepts/{other.id}",
            }
            for other, shown in _translations(db, reader, [concept.id]).get(concept.id, [])
        ]
        out["relations"] = _relations(db, reader, concept)
        return out


@mcp.tool(annotations=READS)
def get_concept_history(concept_id: str, ctx: Context) -> dict[str, Any]:
    """A concept's version history (oldest first): text, status, note, date
    and provenance per version (who or what wrote it: human, llm with its
    model, or import), plus the branches."""
    with SessionLocal() as db:
        reader = _reader(db, ctx)
        concept = _readable_concept(db, reader, concept_id)
        versions = (
            db.query(Version)
            .filter(Version.concept_id == concept.id)
            .order_by(Version.created_at.asc())
            .all()
        )
        return {
            "concept_id": concept.id,
            "collection_slug": concept.collection.slug,
            "url": f"{public_origin()}/concepts/{concept.id}/history",
            "branches": [
                {"name": b.name, "head_version_id": b.head_version_id} for b in concept.branches
            ],
            "versions": [
                {
                    "id": v.id,
                    "canonical_form": v.canonical_form,
                    "definition_md": v.definition_md,
                    "language": v.language,
                    "status": v.status,
                    "note": v.note,
                    "provenance": dict(v.provenance or {}),
                    "created_at": v.created_at.isoformat(),
                    "branch_id": v.branch_id,
                }
                for v in versions
            ],
        }


# ── Writing tools (a key made to write) ──────────────────────────────────


@mcp.tool(annotations=WRITES)
def create_concept(
    collection: str,
    canonical_form: str,
    definition_md: str,
    model: str,
    ctx: Context,
    language: str = "sv",
    tags: list[str] | None = None,
    note: str | None = None,
    status: str = "draft",
    translation_of: str | None = None,
) -> dict[str, Any]:
    """Create a new concept in a collection (by slug) where you may edit.
    Needs an API key made to write. You become the author, and the version
    is marked as written by a model: give your own model id in `model`.

    `definition_md` is Markdown; link to another concept with
    [term](/concepts/<id>). `language` is "sv" or "en". `status` is "draft"
    (the default) or "proposed". `translation_of` is the id of the concept
    this one translates: the same concept in the other language is a concept
    of its own, linked to its source. Search first, so that a concept that
    already exists is revised instead of made twice."""
    with SessionLocal() as db:
        writer = _writer(db, ctx)
        provenance = _llm_provenance(model)
        form = _required(canonical_form, "canonical_form", "begreppets benämning.")
        if language not in LANGUAGES:
            raise ValueError(f"language är {' eller '.join(LANGUAGES)}.")
        c = db.query(Collection).filter(Collection.slug == collection).first()
        if c is None or not can_view_collection(writer, c):
            raise ValueError(f"Samlingen {collection!r} finns inte.")
        source = None
        if translation_of:
            source = graph.head_of(db, _readable_concept(db, writer, translation_of))
        with _writing(db):
            ensure_write_allowed(writer, c)
            payload = schemas.ConceptCreate(
                collection_id=c.id,
                canonical_form=form,
                language=language,
                definition_md=definition_md,
                status=_status(status),
                tags=tags or [],
                note=(note or "").strip() or None,
                translated_from_version_id=source.id if source else None,
            )
            concept, version, _branch = graph.create_concept(
                db,
                collection_id=c.id,
                canonical_form=payload.canonical_form,
                language=payload.language,
                definition_md=payload.definition_md,
                status=payload.status,
                tags=payload.tags,
                note=payload.note,
                provenance=provenance,
                created_by=writer.id,
                translated_from_version_id=payload.translated_from_version_id,
            )
        return _written(concept, version, writer)


def _new_version(
    ctx: Context,
    *,
    mode: str,
    concept_id: str,
    base_version_id: str,
    canonical_form: str,
    definition_md: str,
    note: str,
    model: str,
    tags: list[str] | None,
    status: str,
    source_version_ids: list[str] | None = None,
) -> dict[str, Any]:
    with SessionLocal() as db:
        writer = _writer(db, ctx)
        provenance = _llm_provenance(model)
        form = _required(canonical_form, "canonical_form", "begreppets benämning.")
        why = _required(note, "note", "skriv vad som ändrats och varför.")
        concept = _readable_concept(db, writer, concept_id)
        sources: list[str] = []
        for version_id in source_version_ids or []:
            source = db.get(Version, version_id)
            if source is None or not can_view_collection(writer, source.concept.collection):
                raise ValueError(f"Versionen {version_id} finns inte.")
            if source.id != base_version_id and source.id not in sources:
                sources.append(source.id)
        if mode == "synthesize" and not sources:
            raise ValueError(
                "source_version_ids saknar källor: ange minst en annan version än "
                "base_version_id som texten vägts samman med."
            )
        with _writing(db):
            ensure_write_allowed(writer, concept.collection)
            payload = schemas.VersionCreate(
                mode=mode,
                base_version_id=base_version_id,
                canonical_form=form,
                definition_md=definition_md,
                status=_status(status),
                tags=tags,
                note=why,
                extra_parent_ids=sources,
            )
            version = graph.add_version(
                db,
                concept=concept,
                mode=payload.mode,
                base_version_id=payload.base_version_id,
                canonical_form=payload.canonical_form,
                definition_md=payload.definition_md,
                status=payload.status,
                tags=payload.tags,
                note=payload.note,
                provenance=provenance,
                created_by=writer.id,
                extra_parent_ids=payload.extra_parent_ids,
            )
        return _written(concept, version, writer)


@mcp.tool(annotations=WRITES)
def revise_concept(
    concept_id: str,
    base_version_id: str,
    canonical_form: str,
    definition_md: str,
    note: str,
    model: str,
    ctx: Context,
    tags: list[str] | None = None,
    status: str = "draft",
) -> dict[str, Any]:
    """Save a new version of a concept: the whole term and definition as
    they should now read. Needs an API key made to write and the right to
    edit the collection. You become the author, and the version is marked as
    written by a model: give your own model id in `model`.

    `base_version_id` is the version you read (`version_id` from
    get_concept). If someone has saved since, the call is refused: read the
    concept again and redo the change on the new text. `note` says what
    changed and why; it is shown in the history. `tags` replaces the tags
    when given and keeps them otherwise. `status` is "draft" (the default)
    or "proposed". Nothing is overwritten: the earlier versions stay in the
    history."""
    return _new_version(
        ctx,
        mode="revise",
        concept_id=concept_id,
        base_version_id=base_version_id,
        canonical_form=canonical_form,
        definition_md=definition_md,
        note=note,
        model=model,
        tags=tags,
        status=status,
    )


@mcp.tool(annotations=WRITES)
def synthesize_concept(
    concept_id: str,
    base_version_id: str,
    source_version_ids: list[str],
    canonical_form: str,
    definition_md: str,
    note: str,
    model: str,
    ctx: Context,
    tags: list[str] | None = None,
    status: str = "draft",
) -> dict[str, Any]:
    """Save a new version of a concept that weighs its current text together
    with other versions, and record every source in the history. Needs an
    API key made to write and the right to edit the collection. You become
    the author, and the version is marked as written by a model: give your
    own model id in `model`.

    `base_version_id` is the concept's current version (`version_id` from
    get_concept). `source_version_ids` are the other versions the text draws
    on: earlier versions or branches of the same concept, or versions of
    other concepts you may read, for example the same term in another
    collection (their `version_id` from get_concept, or ids from
    get_concept_history). `note` says how the sources were weighed. The rest
    is as in revise_concept."""
    return _new_version(
        ctx,
        mode="synthesize",
        concept_id=concept_id,
        base_version_id=base_version_id,
        canonical_form=canonical_form,
        definition_md=definition_md,
        note=note,
        model=model,
        tags=tags,
        status=status,
        source_version_ids=source_version_ids,
    )


# Built once at import. streamable_http_app() creates the (lazy) session
# manager that the application lifespan drives; the bare ASGI handler is what
# main.py registers as an exact Route — a Mount would redirect /mcp to /mcp/,
# which MCP clients do not follow.
mcp.streamable_http_app()


class KeyGate:
    """The door in front of the transport. A request without credentials
    passes as the anonymous reader. One that carries a key passes only if
    the key is live — its use is stamped here — and is otherwise answered
    with 401, whatever it asked for: a bad key is a mistake its owner must
    hear about, not a quiet fall back to public reading.

    A class, not a function: Starlette treats a function endpoint as a
    request handler and an object as the ASGI app this is."""

    def __init__(self, transport: StreamableHTTPASGIApp) -> None:
        self.transport = transport

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        raw = api_keys.bearer(Headers(scope=scope).get("authorization"))
        if raw is not None and not self._admit(raw):
            refusal = JSONResponse(
                {
                    "error": "invalid_api_key",
                    "message": "The API key is unknown or revoked. Make a new one "
                    "on your profile page, or remove the Authorization header "
                    "to read what is public.",
                },
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
            )
            await refusal(scope, receive, send)
            return
        await self.transport(scope, receive, send)

    @staticmethod
    def _admit(raw: str) -> bool:
        with SessionLocal() as db:
            admitted = api_keys.authenticate(db, raw, touch=True) is not None
            db.commit()
            return admitted


asgi = KeyGate(StreamableHTTPASGIApp(mcp.session_manager))
