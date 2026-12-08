import uuid
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import AfterValidator, AwareDatetime

from app.api.deps import CurrentUser, Db, Limit, Offset
from app.api.documents import document_not_found
from app.core.audit_actions import Action
from app.core.rate_limit import rate_limit
from app.schemas.audit import ActivityList, ActivityRead
from app.services import audit

router = APIRouter(
    tags=["activity"],
    dependencies=[Depends(rate_limit("activity", "ACTIVITY_RATE_LIMIT", per_user=True))],
)


def to_utc(value: datetime) -> datetime:
    try:
        return value.astimezone(timezone.utc)
    except OverflowError:  # in the year 1 or 9999
        raise ValueError("is out of range") from None


Time = Annotated[AwareDatetime, AfterValidator(to_utc)]


class Filters:
    """The query parameters of both endpoints."""

    def __init__(
        self,
        action: Annotated[list[Action], Query(description="Any of these")] = [],
        since: Time | None = None,
        until: Annotated[
            Time | None, Query(description="Before this time")
        ] = None,
        limit: Limit = 20,
        offset: Offset = 0,
    ) -> None:
        self.action = action
        self.since = since
        self.until = until
        self.limit = limit
        self.offset = offset


Filtered = Annotated[Filters, Depends()]


@router.get("/activity", response_model=ActivityList)
def list_activity(
    user: CurrentUser, db: Db, filters: Filtered, document_id: uuid.UUID | None = None
):
    events, total = audit.list_events(
        db,
        user.id,
        filters.limit,
        filters.offset,
        document_id=document_id,
        actions=filters.action,
        since=filters.since,
        until=filters.until,
    )
    return ActivityList(
        items=[ActivityRead.model_validate(event) for event in events],
        total=total,
        limit=filters.limit,
        offset=filters.offset,
    )


@router.get("/documents/{document_id}/activity", response_model=ActivityList)
def list_document_activity(
    document_id: uuid.UUID, user: CurrentUser, db: Db, filters: Filtered
):
    # Not with the access helper: the document may be deleted, and others get a 404 even if
    # it's shared with them.
    if not audit.has_owned(db, user.id, document_id):
        raise document_not_found()
    return list_activity(user, db, filters, document_id)
