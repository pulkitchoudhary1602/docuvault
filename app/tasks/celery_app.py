from celery import Celery

from app.core.config import settings

celery_app = Celery(
    "docuvault",
    broker=settings.REDIS_URL,
    backend=settings.REDIS_URL,
    include=["app.tasks.documents", "app.tasks.webhooks"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    # Remove a task from the queue only when done, so a crash doesn't lose it.
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    # If Redis is down, fail quickly instead of keeping the upload request waiting.
    broker_transport_options={"socket_connect_timeout": 2},
    task_publish_retry_policy={"max_retries": 1, "interval_start": 0.2},
)
