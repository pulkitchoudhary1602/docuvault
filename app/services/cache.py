"""Caches search results in Redis. Redis errors are logged and otherwise ignored."""

import hashlib
import json
import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from pydantic import ValidationError
from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.redis import REDIS_ERRORS, log_redis_error
from app.models import Document, DocumentShare
from app.schemas.search import SearchResponse, SearchScope

logger = logging.getLogger(__name__)


@dataclass
class CacheLookup:
    status: Literal["HIT", "MISS", "BYPASS"]  # BYPASS: Redis is down
    key: str = ""
    response: SearchResponse | None = None  # only for HIT


def version_key(user_id: uuid.UUID) -> str:
    return f"search_version:{user_id}"


def search_key(
    user_id: uuid.UUID,
    version: str,
    q: str,
    limit: int,
    offset: int,
    scope: SearchScope,
) -> str:
    # Search ignores case and extra spaces, so such queries can share a result.
    normalized = " ".join(q.lower().split())
    params = json.dumps([normalized, limit, offset, scope])
    digest = hashlib.sha256(params.encode()).hexdigest()
    return f"search:{user_id}:v{version}:{digest}"


def get_cached_search(
    redis: Redis,
    user_id: uuid.UUID,
    q: str,
    limit: int,
    offset: int,
    scope: SearchScope,
) -> CacheLookup:
    try:
        version = redis.get(version_key(user_id)) or "0"
        key = search_key(user_id, version, q, limit, offset, scope)
        value = redis.get(key)
    except REDIS_ERRORS as exc:
        log_redis_error(logger, "Search cache read failed", exc)
        return CacheLookup("BYPASS")

    if value is None:
        return CacheLookup("MISS", key)
    try:
        response = SearchResponse.model_validate_json(value)
    except ValidationError:  # saved by an older version of the app
        return CacheLookup("MISS", key)
    # The cached query may differ in case or spaces.
    return CacheLookup("HIT", key, response.model_copy(update={"query": q}))


def set_cached_search(redis: Redis, lookup: CacheLookup, response: SearchResponse) -> None:
    """Save the response under the key of an earlier lookup.

    That key has the version from before the query ran. So if the documents change
    meanwhile, the outdated result is saved under the old version and never used.
    """
    if lookup.status == "BYPASS":
        return
    try:
        redis.set(
            lookup.key,
            response.model_dump_json(),
            ex=settings.SEARCH_CACHE_TTL_SECONDS,
        )
    except REDIS_ERRORS as exc:
        log_redis_error(logger, "Search cache write failed", exc)


def bump_search_version(redis: Redis, *user_ids: uuid.UUID) -> None:
    """Invalidate all cached searches of these users. Call after committing changes."""
    try:
        # A pipeline sends everything at once, so if Redis is down we only wait once.
        with redis.pipeline() as pipeline:
            for user_id in user_ids:
                pipeline.incr(version_key(user_id))
            pipeline.execute()
    except REDIS_ERRORS as exc:
        log_redis_error(logger, "Search cache invalidation failed", exc)


@contextmanager
def bump_document_audience(
    db: Session, redis: Redis, document: Document
) -> Iterator[list[uuid.UUID]]:
    """Invalidate the cached searches of everyone who can see the document.

    Change and commit inside the `with` block. The users are looked up before it,
    because deleting a document also deletes its shares, and invalidated after it.
    Gives the users' ids, to notify them with emit_to_all().
    """
    grantee_ids = db.scalars(
        select(DocumentShare.user_id).where(DocumentShare.document_id == document.id)
    )
    user_ids = [document.owner_id, *grantee_ids]
    yield user_ids
    bump_search_version(redis, *user_ids)
