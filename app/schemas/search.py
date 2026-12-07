import uuid
from typing import Literal

from pydantic import BaseModel

from app.services.access import Access


SearchScope = Literal["all", "name", "content"]


class SearchHit(BaseModel):
    page_number: int
    score: float
    snippet: str  # safe HTML: escaped text with <mark> around the matches


class SearchDocument(BaseModel):
    document_id: uuid.UUID
    filename: str
    filename_highlighted: str  # safe HTML, like SearchHit.snippet
    content_type: str
    access: Access  # what the current user may do with it
    status: str
    matched_in: list[Literal["name", "content"]]
    match_count: int  # number of matching pages, 0 if only the name matches
    best_score: float  # of the pages, 0 if only the name matches
    hits: list[SearchHit]


class SearchResponse(BaseModel):
    query: str
    total: int
    limit: int
    offset: int
    results: list[SearchDocument]
