from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import StringConstraints
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.session import get_db
from app.models import User
from app.schemas.search import SearchResponse
from app.services.search import search_documents

router = APIRouter(tags=["search"])


@router.get("/search", response_model=SearchResponse)
def search(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    q: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=2, max_length=200),
        Query(description='Words, "exact phrase", OR, -excluded'),
    ],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    results, total = search_documents(db, user, q, limit, offset)
    return SearchResponse(
        query=q, total=total, limit=limit, offset=offset, results=results
    )
