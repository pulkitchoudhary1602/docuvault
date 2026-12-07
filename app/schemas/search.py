import uuid

from pydantic import BaseModel


class SearchHit(BaseModel):
    page_number: int
    score: float
    snippet: str  # safe HTML: escaped text with <mark> around the matches


class SearchDocument(BaseModel):
    document_id: uuid.UUID
    filename: str
    content_type: str
    match_count: int  # number of matching pages
    best_score: float
    hits: list[SearchHit]


class SearchResponse(BaseModel):
    query: str
    total: int
    limit: int
    offset: int
    results: list[SearchDocument]
