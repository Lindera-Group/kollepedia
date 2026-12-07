"""Personal API keys — made, listed and revoked by their owner (/api-keys).

The raw key is in the answer to POST and nowhere else, ever. See
app/api_keys.py for what a key is and what it may do.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import api_keys
from ..db import get_db
from ..deps import require_user
from ..errors import api_error
from ..models import ApiKey, User, utcnow

router = APIRouter(prefix="/api-keys", tags=["api-keys"])


class ApiKeyIn(BaseModel):
    name: str
    scope: str = "read"


class ApiKeyOut(BaseModel):
    id: str
    name: str
    prefix: str
    scope: str
    created_at: datetime
    last_used_at: datetime | None


class ApiKeyCreatedOut(ApiKeyOut):
    key: str


def _out(key: ApiKey) -> dict[str, object]:
    return {
        "id": key.id,
        "name": key.name,
        "prefix": key.prefix,
        "scope": key.scope,
        "created_at": key.created_at,
        "last_used_at": key.last_used_at,
    }


@router.get("", response_model=list[ApiKeyOut])
def list_keys(db: Session = Depends(get_db), user: User = Depends(require_user)) -> list[dict]:
    keys = db.scalars(
        select(ApiKey)
        .where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))
        .order_by(ApiKey.created_at.desc(), ApiKey.id)
    ).all()
    return [_out(key) for key in keys]


@router.post("", response_model=ApiKeyCreatedOut, status_code=201)
def create_key(
    payload: ApiKeyIn, db: Session = Depends(get_db), user: User = Depends(require_user)
) -> dict:
    if user.is_super_admin:
        raise api_error(
            403,
            "api_key_super_admin",
            "A super administrator reads everything and therefore holds no API keys.",
        )
    if not api_keys.may_hold_keys(user):
        raise api_error(403, "account_suspended", "Account is suspended.")
    name = payload.name.strip()
    if not name or len(name) > api_keys.MAX_NAME_LENGTH:
        raise api_error(
            422,
            "api_key_name_invalid",
            f"Give the key a name of 1–{api_keys.MAX_NAME_LENGTH} characters.",
            max=api_keys.MAX_NAME_LENGTH,
        )
    if payload.scope not in api_keys.SCOPES:
        raise api_error(
            422,
            "api_key_scope_invalid",
            f"A key's scope is one of: {', '.join(api_keys.SCOPES)}.",
        )
    if api_keys.active_count(db, user.id) >= api_keys.MAX_ACTIVE_KEYS:
        raise api_error(
            409,
            "api_key_limit",
            f"You already have {api_keys.MAX_ACTIVE_KEYS} keys; revoke one first.",
            max=api_keys.MAX_ACTIVE_KEYS,
        )
    raw = api_keys.generate()
    key = ApiKey(
        user_id=user.id,
        name=name,
        prefix=api_keys.shown_prefix(raw),
        key_hash=api_keys.hash_key(raw),
        scope=payload.scope,
    )
    db.add(key)
    db.commit()
    return {**_out(key), "key": raw}


@router.delete("/{key_id}", status_code=204)
def revoke_key(
    key_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)
) -> Response:
    key = db.scalar(
        select(ApiKey).where(
            ApiKey.id == key_id, ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None)
        )
    )
    if key is None:
        raise api_error(404, "api_key_not_found", "API key not found.")
    key.revoked_at = utcnow()
    db.commit()
    return Response(status_code=204)
