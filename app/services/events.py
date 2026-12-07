import logging
import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.services.notifications import EventBus, publish_event
from app.services.webhooks import create_deliveries_for_event
from app.tasks.webhooks import deliver_webhook

logger = logging.getLogger(__name__)


def emit_event(
    db: Session, bus: EventBus, user_id: uuid.UUID, type: str, data: dict[str, Any]
) -> None:
    """Send an event to the user's open WebSockets and webhooks.

    Call after committing your own changes, because this commits too. Never raises: what
    the event is about has already happened, so it shouldn't look like it failed.
    """
    event = publish_event(bus, user_id, type, data)
    try:
        delivery_ids = create_deliveries_for_event(db, user_id, event)
        db.commit()
    except SQLAlchemyError:
        logger.exception("Could not create webhook deliveries for %s", type)
        db.rollback()
        return
    for delivery_id in delivery_ids:
        if not enqueue_delivery(delivery_id):
            break  # the rest would fail too, after a long wait each


def emit_to_all(
    db: Session,
    bus: EventBus,
    user_ids: Iterable[uuid.UUID],
    type: str,
    data: dict[str, Any],
) -> None:
    """Like emit_event, for several users."""
    for user_id in user_ids:
        emit_event(db, bus, user_id, type, data)


def enqueue_delivery(delivery_id: uuid.UUID) -> bool:
    """Ask the worker to send a delivery. Returns False if that fails."""
    try:
        deliver_webhook.delay(str(delivery_id))
    except Exception as exc:  # Redis is down
        # The delivery stays pending in the database.
        logger.error("Delivery %s: could not be queued: %s", delivery_id, exc)
        return False
    return True
