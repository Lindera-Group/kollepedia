"""Personal API keys: a logged-in user's rights for their own tools.

A key is made on the profile page (routers/api_keys.py), shown once, and
sent as ``Authorization: Bearer kp_…`` to the MCP endpoint (mcp_public.py),
which then works as the key's owner instead of as an anonymous visitor. A
key carries no rights of its own: what it may read, and where it may write,
is worked out from the owner's account and memberships at every call, so an
ended membership or a suspended account takes effect at once.

The one thing a key decides is its scope, chosen when it is made and never
changed: a ``read`` key only reads, a ``write`` key may also use the tools
that write. Reading is the default, so a tool that only looks things up
never holds the power to change them.

A key does not outlive a change of credentials: changing or resetting the
password, changing the e-mail address or suspending the account revokes
every key along with the sessions (`revoke_all`).

Super admins see everything, so they hold no keys: a leaked key must never
be a way into every private room.

The key is 32 random bytes, so a plain SHA-256 is enough to store it by —
there is nothing to guess, and the lookup stays a single indexed read.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .models import ApiKey, User, utcnow

KEY_PREFIX = "kp_"
# What the owner sees of a key afterwards: the marker and a few characters.
SHOWN_LENGTH = len(KEY_PREFIX) + 6
MAX_ACTIVE_KEYS = 10
MAX_NAME_LENGTH = 60
# last_used_at tells the owner whether a key is in use, not when each call
# was made: a call within this window of the last stamp writes nothing.
TOUCH_INTERVAL = timedelta(minutes=10)
SCOPES = ("read", "write")


def generate() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def shown_prefix(raw: str) -> str:
    return raw[:SHOWN_LENGTH]


def bearer(authorization: str | None) -> str | None:
    """The credential of an ``Authorization: Bearer …`` header; None when
    the header is absent. A header of another scheme is a credential all the
    same — an empty one, which no key matches."""
    if authorization is None or not authorization.strip():
        return None
    scheme, _, value = authorization.strip().partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


def may_hold_keys(user: User) -> bool:
    return (
        user.is_active
        and not user.is_super_admin
        and getattr(user, "review_status", "approved") != "rejected"
    )


def active_count(db: Session, user_id: str) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(ApiKey)
            .where(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
        )
        or 0
    )


def revoke_all(db: Session, user_id: str) -> int:
    """Revoke every live key of the account — left for the caller to commit.
    A key is another device signed in as the user, so it goes wherever the
    sessions go: a changed or reset password, a changed e-mail address, a
    suspended account (routers/auth.py, routers/admin_users.py). Whoever got
    a key made while they held the account loses it there."""
    result = db.execute(
        update(ApiKey)
        .where(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )
    return result.rowcount or 0


def find(db: Session, raw: str) -> tuple[ApiKey, User] | None:
    """A live key and its owner, or None: unknown or revoked key, or an
    owner who may not hold keys (any more)."""
    if not raw or not raw.startswith(KEY_PREFIX):
        return None
    key = db.scalar(
        select(ApiKey).where(ApiKey.key_hash == hash_key(raw), ApiKey.revoked_at.is_(None))
    )
    if key is None:
        return None
    user = db.get(User, key.user_id)
    if user is None or not may_hold_keys(user):
        return None
    return key, user


def authenticate(db: Session, raw: str, *, touch: bool = False) -> User | None:
    """The owner of a live key (see `find`), or None. With `touch`, the
    key's last use is stamped — left for the caller to commit."""
    found = find(db, raw)
    if found is None:
        return None
    key, user = found
    if touch:
        now = utcnow()
        last = key.last_used_at
        if last is not None and last.tzinfo is None:  # SQLite hands back naive UTC
            last = last.replace(tzinfo=UTC)
        if last is None or now - last >= TOUCH_INTERVAL:
            key.last_used_at = now
    return user
