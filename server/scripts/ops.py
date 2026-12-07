"""Operational tasks run inside the server container (Actions workflow `Ops`).

Kvarnen has no SSH route to the VPS, so the things a super admin would
otherwise do by hand in the database go through this script, invoked by
`.github/workflows/ops.yml` as `docker exec <container> python scripts/ops.py …`.
Every run is a workflow run: who, what and when stay in the Actions log.

Actions:
  report          Organisations, their members and account totals. E-mail
                  addresses are masked (j***@example.org) — the log is the
                  audience, not the inbox.
  create-org      Create an approved organisation without an owner — the
                  state a super admin's creation in the app leaves. For the
                  case the app cannot serve: the person who should set it up
                  already owns another organisation (a user owns at most
                  one). Members are attached afterwards with add-member and
                  provision-user; an owner can be assigned in the app.
                  Idempotent on slug + name.
  add-member      Attach an existing account to an organisation by username,
                  or change its role and kind (member | guest) there. A guest
                  is an external participant: never admin, never the owner.
                  No mail, no reset link.
  provision-user  Create (or complete) an account and attach it to an
                  existing organisation. The account is approved and its
                  e-mail marked verified; its password is an unusable random
                  hash (never NULL — a NULL hash is a claimable author
                  profile), so the printed reset link (7 days) is the only
                  way in. Idempotent: an existing account with the same
                  e-mail only gets the membership/role it lacks, and a NULL
                  hash is replaced.
  reset-link      A fresh reset link for an existing account.
  account         One account in depth: flags, memberships, every reset link
                  (issued / used / superseded / expired), sessions and the
                  mail the system produced for the address. Masked address,
                  no token material — the way to see whether a person has
                  actually got going.

Arguments come from the CLI or from OPS_* environment variables (the
workflow passes them as `docker exec -e`), environment taking precedence.
The workflow pipes the repository's copy of this file into the container
(`docker exec -i … python - <action>`), so a new or changed action runs
against a live stack without a deploy.

The reset link is printed to the workflow log, which only repository
collaborators can read. Treat it as the secret it is: hand it to the person,
then delete the run's log (`gh api -X DELETE repos/<owner>/<repo>/actions/runs/<id>/logs`).
A new link invalidates the account's earlier unused ones, links are never
issued for super-admin accounts, and a used link is consumed by the app.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from argon2 import PasswordHasher
from sqlalchemy import func, select
from sqlalchemy.orm import Session

try:
    _source = Path(__file__)
except NameError:  # `python -c`
    _source = Path("<stdin>")
# Run as a file: the repository's server/ directory. Piped in on stdin by the
# Ops workflow (__file__ is "<stdin>"): the container's working directory, /app.
ROOT = Path.cwd() if _source.name.startswith("<") else _source.resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.models import (  # noqa: E402
    MEMBERSHIP_KINDS,
    ORG_ROLES,
    ORG_TYPES,
    EmailMessage,
    Organisation,
    OrgMembership,
    RefreshToken,
    ResetToken,
    User,
    utcnow,
)
from app.routers.auth import (  # noqa: E402
    EMAIL_RE,
    hash_token,
    normalise_handle,
    slugify_handle,
)
from app.routers.orgs import SLUG_RE  # noqa: E402

PROVISION_RESET_TTL = timedelta(days=7)
_hasher = PasswordHasher()


def unusable_password_hash() -> str:
    """An argon2 hash of a random secret nobody keeps. The account is then
    neither claimable through /activate (claiming needs password_hash IS NULL)
    nor usable for login; the only way in is a reset link."""
    return _hasher.hash(secrets.token_urlsafe(32))


def mask_email(email: str | None) -> str:
    if not email or "@" not in email:
        return "–"
    local, domain = email.split("@", 1)
    return f"{local[:1]}***@{domain}"


def report(db: Session) -> str:
    lines: list[str] = []
    total = db.scalar(select(func.count()).select_from(User)) or 0
    supers = sorted(db.scalars(select(User.handle).where(User.is_super_admin)).all())
    pending = (
        db.scalar(select(func.count()).select_from(User).where(User.review_status == "pending"))
        or 0
    )
    without_pw = (
        db.scalar(select(func.count()).select_from(User).where(User.password_hash.is_(None))) or 0
    )
    lines.append(
        f"Konton: {total} (superadmin: {', '.join(supers) or '–'}; "
        f"väntar på granskning: {pending}; utan lösenord: {without_pw})"
    )
    orgs = db.scalars(select(Organisation).order_by(Organisation.name)).all()
    lines.append(f"Organisationer: {len(orgs)}")
    for org in orgs:
        owner = db.get(User, org.owner_user_id) if org.owner_user_id else None
        flags = "godkänd" if org.is_approved else "EJ GODKÄND"
        if org.is_suspended:
            flags += ", avstängd"
        lines.append(
            f"  {org.slug} | {org.name} | {org.org_type or '–'} | {flags} | "
            f"ägare: {owner.handle if owner else '–'}"
        )
        rows = db.execute(
            select(OrgMembership, User)
            .join(User, User.id == OrgMembership.user_id)
            .where(OrgMembership.organisation_id == org.id)
            .order_by(User.handle)
        ).all()
        if not rows:
            lines.append("      (inga medlemmar)")
        for membership, user in rows:
            lines.append(
                f"      {user.handle} | {user.display_name} | {membership.role}/{membership.kind}"
                f" | {mask_email(user.email)} | lösenord: {'ja' if user.password_hash else 'nej'}"
                f" | verifierad: {'ja' if user.email_verified else 'nej'}"
            )
    return "\n".join(lines)


def _as_utc(dt: datetime) -> datetime:
    """SQLite hands naive timestamps back; everything here is UTC."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _stamp(dt: datetime | None) -> str:
    return _as_utc(dt).strftime("%Y-%m-%d %H:%M UTC") if dt else "–"


def _yes(flag: bool) -> str:
    return "ja" if flag else "nej"


def account(db: Session, handle: str) -> str:
    """One account in depth, for the question "has this person got going?":
    flags, memberships, every reset link (issued, used, superseded or
    expired), sessions (refresh tokens: logins and renewals) and the mail
    the system produced for the address. The address is masked and no
    token material is printed."""
    user = db.scalar(select(User).where(User.handle == normalise_handle(handle)))
    if user is None:
        raise SystemExit(f"Kontot {handle!r} finns inte.")
    now = utcnow()
    lines = [
        f"Konto {user.handle} | {user.display_name} | {mask_email(user.email)} | "
        f"verifierad: {_yes(user.email_verified)} | aktiv: {_yes(user.is_active)} | "
        f"granskning: {user.review_status} | superadmin: {_yes(user.is_super_admin)} | "
        f"lösenord: {_yes(bool(user.password_hash))} | skapat: {_stamp(user.created_at)}"
    ]
    memberships = db.execute(
        select(OrgMembership, Organisation)
        .join(Organisation, Organisation.id == OrgMembership.organisation_id)
        .where(OrgMembership.user_id == user.id)
        .order_by(Organisation.slug)
    ).all()
    lines.append(
        "Medlemskap: "
        + (", ".join(f"{org.slug} ({m.role}/{m.kind})" for m, org in memberships) or "–")
    )

    tokens = db.scalars(
        select(ResetToken)
        .where(ResetToken.user_id == user.id)
        .order_by(ResetToken.created_at.desc())
        .limit(10)
    ).all()
    lines.append(f"Återställningslänkar: {len(tokens)} (senaste tio)")
    for token in tokens:
        if token.consumed_at is None:
            state = "oanvänd, gäller" if _as_utc(token.expires_at) > now else "förfallen, oanvänd"
        else:
            consumed = _as_utc(token.consumed_at)
            # reset_link() stamps earlier unused links consumed at the very
            # moment it issues the new one — that is a replacement, not a use.
            superseded = any(
                _as_utc(other.created_at) > _as_utc(token.created_at)
                and abs((_as_utc(other.created_at) - consumed).total_seconds()) < 2
                for other in tokens
            )
            state = f"använd {_stamp(consumed)}"
            if superseded:
                state = f"ersatt av ny länk {_stamp(consumed)}"
        lines.append(
            f"  utfärdad {_stamp(token.created_at)} | går ut {_stamp(token.expires_at)} | {state}"
        )

    sessions = db.scalars(
        select(RefreshToken)
        .where(RefreshToken.user_id == user.id)
        .order_by(RefreshToken.created_at.desc())
    ).all()
    live = [s for s in sessions if not s.revoked and _as_utc(s.expires_at) > now]
    latest = _stamp(sessions[0].created_at) if sessions else "–"
    lines.append(f"Inloggningar: {len(sessions)} sessioner, {len(live)} aktiva, senaste {latest}")

    mails: list[EmailMessage] = []
    if user.email:
        mails = list(
            db.scalars(
                select(EmailMessage)
                .where(func.lower(EmailMessage.to_addr) == user.email.lower())
                .order_by(EmailMessage.created_at.desc())
                .limit(10)
            ).all()
        )
    lines.append(f"Mejl till adressen: {len(mails)} (senaste tio)")
    for mail in mails:
        lines.append(
            f"  {_stamp(mail.created_at)} | {mail.template} | {mail.status} | "
            f"skickat: {_stamp(mail.sent_at)}"
        )
    return "\n".join(lines)


def reset_link(db: Session, handle: str, origin: str = "") -> str:
    user = db.scalar(select(User).where(User.handle == normalise_handle(handle)))
    if user is None:
        raise SystemExit(f"Kontot {handle!r} finns inte.")
    if not user.is_active:
        raise SystemExit(f"Kontot {handle!r} är avstängt — aktivera det först.")
    if user.is_super_admin:
        raise SystemExit("Inga återställningslänkar för superadmin-konton via ops — använd appen.")
    # One live link per account: earlier unused tokens die when a new one is issued.
    now = utcnow()
    for stale in db.scalars(
        select(ResetToken).where(ResetToken.user_id == user.id, ResetToken.consumed_at.is_(None))
    ):
        stale.consumed_at = now
    raw = secrets.token_urlsafe(32)
    db.add(
        ResetToken(
            user_id=user.id,
            token_hash=hash_token(raw),
            expires_at=now + PROVISION_RESET_TTL,
        )
    )
    db.commit()
    return f"{origin.rstrip('/')}/reset?token={raw}"


def create_org(db: Session, *, slug: str, name: str, org_type: str = "") -> dict[str, object]:
    """An approved organisation with no owner and no members. The same rules
    as POST /orgs: slug shape, unique slug, unique name, known type."""
    slug = slug.strip().lower()
    name = name.strip()
    org_type = org_type.strip()
    if not SLUG_RE.match(slug):
        raise SystemExit(f"Ogiltig slug {slug!r}; använd a–z, siffror och bindestreck.")
    if len(name) < 2:
        raise SystemExit("Organisationens namn behöver minst två tecken.")
    if org_type and org_type not in ORG_TYPES:
        raise SystemExit(f"Ogiltig typ {org_type!r}; välj bland {', '.join(ORG_TYPES)}.")
    existing = db.scalar(select(Organisation).where(Organisation.slug == slug))
    if existing is not None:
        if existing.name != name:
            raise SystemExit(f"Sluggen {slug!r} tillhör redan organisationen {existing.name!r}.")
        return {"slug": slug, "name": name, "org_type": existing.org_type, "created": False}
    if db.scalar(select(Organisation).where(Organisation.name == name)) is not None:
        raise SystemExit(f"Det finns redan en organisation som heter {name!r}.")
    db.add(Organisation(slug=slug, name=name, is_approved=True, org_type=org_type or None))
    db.commit()
    return {"slug": slug, "name": name, "org_type": org_type or None, "created": True}


def _attach(db: Session, user: User, org: Organisation, role: str, kind: str = "member") -> bool:
    """Give the account the role and kind in the organisation; True if the
    membership is new. A super admin never holds memberships (G1), and a
    guest is never admin or the owner. Only the active membership counts: an
    ended one stays as history and a fresh row is added, as when an admin
    invites the person again in the app."""
    if role not in ORG_ROLES:
        raise SystemExit(f"Ogiltig roll {role!r}; välj bland {', '.join(ORG_ROLES)}.")
    if kind not in MEMBERSHIP_KINDS:
        raise SystemExit(f"Ogiltig typ {kind!r}; välj bland {', '.join(MEMBERSHIP_KINDS)}.")
    if user.is_super_admin:
        raise SystemExit("Ett superadmin-konto kan inte vara medlem i en organisation.")
    if kind == "guest" and role == "admin":
        raise SystemExit("En gäst kan inte vara admin; välj typen member eller en annan roll.")
    if kind == "guest" and org.owner_user_id == user.id:
        raise SystemExit("Organisationens ägare kan inte vara gäst.")
    membership = db.scalar(
        select(OrgMembership).where(
            OrgMembership.user_id == user.id,
            OrgMembership.organisation_id == org.id,
            OrgMembership.ended_at.is_(None),
        )
    )
    if membership is None:
        db.add(
            OrgMembership(
                user_id=user.id,
                organisation_id=org.id,
                role=role,
                kind=kind,
                is_public=True,
            )
        )
        return True
    membership.role = role
    membership.kind = kind
    return False


def add_member(
    db: Session, *, handle: str, org_slug: str, role: str = "editor", kind: str = "member"
) -> dict[str, object]:
    user = db.scalar(select(User).where(User.handle == normalise_handle(handle)))
    if user is None:
        raise SystemExit(f"Kontot {handle!r} finns inte.")
    if not user.is_active:
        raise SystemExit(f"Kontot {handle!r} är avstängt — aktivera det först.")
    org = db.scalar(select(Organisation).where(Organisation.slug == org_slug.strip().lower()))
    if org is None:
        raise SystemExit(f"Organisationen {org_slug!r} finns inte.")
    created = _attach(db, user, org, role, kind)
    db.commit()
    return {
        "handle": user.handle,
        "org": org.slug,
        "role": role,
        "kind": kind,
        "membership_created": created,
    }


def provision_user(
    db: Session,
    *,
    display_name: str,
    email: str,
    org_slug: str,
    role: str = "editor",
    handle: str = "",
    owner: bool = False,
    origin: str = "",
) -> dict[str, object]:
    if role not in ORG_ROLES:
        raise SystemExit(f"Ogiltig roll {role!r}; välj bland {', '.join(ORG_ROLES)}.")
    email = email.strip().lower()
    if not EMAIL_RE.match(email):
        raise SystemExit(f"Ogiltig e-postadress {email!r}.")
    display_name = display_name.strip()
    if len(display_name) < 2:
        raise SystemExit("Visningsnamnet behöver minst två tecken.")
    org = db.scalar(select(Organisation).where(Organisation.slug == org_slug.strip().lower()))
    if org is None:
        raise SystemExit(f"Organisationen {org_slug!r} finns inte — skapa den först.")

    wanted_handle = normalise_handle(handle) if handle.strip() else slugify_handle(display_name)
    created = False
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        user = db.scalar(select(User).where(User.handle == wanted_handle))
        if user is not None and user.email and user.email != email:
            raise SystemExit(
                f"Användarnamnet {wanted_handle!r} tillhör ett konto med annan e-post."
            )
        if user is None:
            user = User(
                handle=wanted_handle,
                display_name=display_name,
                email=email,
                email_verified=True,
                email_verified_at=utcnow(),
                is_active=True,
                review_status="approved",
                password_hash=unusable_password_hash(),
            )
            db.add(user)
            db.flush()
            created = True
        else:
            # An unclaimed author profile with this handle: attach the e-mail.
            user.email = email
            user.email_verified = True
            user.email_verified_at = utcnow()
            user.review_status = "approved"
    if user.password_hash is None:
        # Never leave a provisioned account claimable through /activate.
        user.password_hash = unusable_password_hash()
    if not user.affiliation:
        user.affiliation = org.name

    membership_created = _attach(db, user, org, role)
    if owner:
        org.owner_user_id = user.id
    db.commit()

    return {
        "handle": user.handle,
        "display_name": user.display_name,
        "email": mask_email(user.email),
        "created": created,
        "membership_created": membership_created,
        "role": role,
        "org": org.slug,
        "owner": owner,
        "reset_link": reset_link(db, user.handle, origin),
    }


def _arg(args: argparse.Namespace, name: str, default: str = "") -> str:
    return os.getenv(f"OPS_{name.upper()}", "") or (getattr(args, name, None) or default)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="action", required=True)
    sub.add_parser("report")
    c = sub.add_parser("create-org")
    c.add_argument("--org", default="")
    c.add_argument("--org-name", dest="org_name", default="")
    c.add_argument("--org-type", dest="org_type", default="")
    m = sub.add_parser("add-member")
    m.add_argument("--handle", default="")
    m.add_argument("--org", default="")
    m.add_argument("--role", default="")
    m.add_argument("--kind", default="")
    p = sub.add_parser("provision-user")
    p.add_argument("--display-name", dest="display_name", default="")
    p.add_argument("--email", default="")
    p.add_argument("--org", default="")
    p.add_argument("--role", default="")
    p.add_argument("--handle", default="")
    p.add_argument("--owner", default="")
    p.add_argument("--origin", default="")
    r = sub.add_parser("reset-link")
    r.add_argument("--handle", default="")
    r.add_argument("--origin", default="")
    a = sub.add_parser("account")
    a.add_argument("--handle", default="")
    args = ap.parse_args(argv)

    from app.db import SessionLocal

    with SessionLocal() as db:
        if args.action == "report":
            print(report(db))
        elif args.action == "create-org":
            made = create_org(
                db,
                slug=_arg(args, "org"),
                name=_arg(args, "org_name"),
                org_type=_arg(args, "org_type"),
            )
            verb = "skapad, godkänd och utan ägare" if made["created"] else "fanns redan"
            print(
                f"Organisation {made['slug']} ({made['name']}, typ {made['org_type'] or '–'}): "
                f"{verb}"
            )
        elif args.action == "add-member":
            added = add_member(
                db,
                handle=_arg(args, "handle"),
                org_slug=_arg(args, "org"),
                role=_arg(args, "role", "editor"),
                kind=_arg(args, "kind", "member"),
            )
            verb = "nytt medlemskap" if added["membership_created"] else "var redan medlem"
            print(
                f"Konto {added['handle']}: {added['role']}/{added['kind']} "
                f"i {added['org']} ({verb})"
            )
        elif args.action == "provision-user":
            result = provision_user(
                db,
                display_name=_arg(args, "display_name"),
                email=_arg(args, "email"),
                org_slug=_arg(args, "org"),
                role=_arg(args, "role", "editor"),
                handle=_arg(args, "handle"),
                owner=_arg(args, "owner").lower() in {"1", "true", "yes", "ja"},
                origin=_arg(args, "origin"),
            )
            verb = "skapat" if result["created"] else "fanns redan"
            print(
                f"Konto {result['handle']} ({result['display_name']}, {result['email']}): {verb}; "
                f"medlem i {result['org']} som {result['role']}"
                + (" (nytt medlemskap)" if result["membership_created"] else "")
                + (", satt som ägare" if result["owner"] else "")
            )
            print(f"Återställningslänk (7 dagar): {result['reset_link']}")
        elif args.action == "reset-link":
            link = reset_link(db, _arg(args, "handle"), _arg(args, "origin"))
            print(f"Återställningslänk (7 dagar): {link}")
        elif args.action == "account":
            print(account(db, _arg(args, "handle")))


if __name__ == "__main__":
    main()
