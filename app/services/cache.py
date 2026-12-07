"""Caches search results in Redis. Redis errors are logged and otherwise ignored."""

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Literal

from pydantic import ValidationError
from redis import Redis

from app.core.config import settings
from app.core.redis import REDIS_ERRORS
from app.schemas.search import SearchResponse

logger = logging.getLogger(__name__)


@dataclass
class CacheLookup:
    status: Literal["HIT", "MISS", "BYPASS"]  # BYPASS: Redis is down
    key: str = ""
    response: SearchResponse | None = None  # only for HIT


def version_key(user_id: uuid.UUID) -> str:
    return f"search_version:{user_id}"


def search_key(
    user_id: uuid.UUID, version: str, q: str, limit: int, offset: int
) -> str:
    # Search ignores case and extra spaces, so such queries can share a result.
    normalized = " ".join(q.lower().split())
    params = json.dumps([normalized, limit, offset])
    digest = hashlib.sha256(params.encode()).hexdigest()
    return f"search:{user_id}:v{version}:{digest}"


def get_cached_search(
    redis: Redis, user_id: uuid.UUID, q: str, limit: int, offset: int
) -> CacheLookup:
    try:
        version = redis.get(version_key(user_id)) or "0"
        key = search_key(user_id, version, q, limit, offset)
        value = redis.get(key)
    except REDIS_ERRORS as exc:
        logger.warning("Search cache read failed: %s", exc)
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
        logger.warning("Search cache write failed: %s", exc)


def bump_search_version(redis: Redis, user_id: uuid.UUID) -> None:
    """Invalidate all of the user's cached searches. Call after committing changes."""
    try:
        redis.incr(version_key(user_id))
    except REDIS_ERRORS as exc:
        logger.warning("Search cache invalidation failed: %s", exc)
