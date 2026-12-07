from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from pydantic import StringConstraints
from redis import Redis
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core import metrics
from app.core.rate_limit import rate_limit
from app.core.redis import get_redis
from app.db.session import get_db
from app.models import User
from app.schemas.search import SearchResponse, SearchScope
from app.services.cache import get_cached_search, set_cached_search
from app.services.search import search_documents

router = APIRouter(tags=["search"])


@router.get(
    "/search",
    response_model=SearchResponse,
    dependencies=[Depends(rate_limit("search", "SEARCH_RATE_LIMIT", per_user=True))],
)
def search(
    response: Response,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    q: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=2, max_length=200),
        Query(description='Words, "exact phrase", OR, -excluded'),
    ],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
    offset: Annotated[int, Query(ge=0)] = 0,
    scope: Annotated[
        SearchScope, Query(description="Where to search: filenames, contents or both")
    ] = "all",
):
    cached = get_cached_search(redis, user.id, q, limit, offset, scope)
    response.headers["X-Cache"] = cached.status
    metrics.inc(metrics.SEARCH_REQUESTS, scope=scope, cache=cached.status.lower())
    if cached.response is not None:
        return cached.response

    with metrics.timer(metrics.SEARCH_DB_DURATION, scope=scope):
        results, total = search_documents(db, user, q, limit, offset, scope)
    result = SearchResponse(
        query=q, total=total, limit=limit, offset=offset, results=results
    )
    set_cached_search(redis, cached, result)
    return result
