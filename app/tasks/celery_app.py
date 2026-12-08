from celery import Celery
from celery.signals import (
    beat_init,
    before_task_publish,
    setup_logging,
    task_postrun,
    task_prerun,
    worker_init,
    worker_process_init,
    worker_ready,
)

from app.core import metrics
from app.core.config import (
    InsecureSettingsError,
    settings,
    validate_production_settings,
)
from app.core.logging import configure_logging, get_request_id, start_log_context
from app.db.session import forget_connections, use_worker_timeout

celery_app = Celery(
    "docuvault",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.tasks.documents", "app.tasks.webhooks", "app.tasks.sweepers"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    # Remove a task from the queue only when done, so a crash doesn't lose it.
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    # Soft: raises SoftTimeLimitExceeded inside the task. Hard: kills the process.
    task_soft_time_limit=settings.CELERY_TASK_SOFT_TIME_LIMIT,
    task_time_limit=settings.CELERY_TASK_TIME_LIMIT,
    worker_hijack_root_logger=False,
    broker_connection_retry_on_startup=True,
    # If Redis is down or hangs, fail quickly instead of keeping the upload request waiting.
    broker_transport_options={
        "socket_connect_timeout": settings.CELERY_BROKER_TIMEOUT_SECONDS,
        "socket_timeout": settings.CELERY_BROKER_TIMEOUT_SECONDS,
    },
    task_publish_retry_policy={"max_retries": 1, "interval_start": 0.2},
    beat_schedule={
        name: {
            "task": name,
            "schedule": settings.SWEEPER_INTERVAL_SECONDS,
            # If no worker is running, don't let these pile up in the queue.
            "options": {"expires": settings.SWEEPER_INTERVAL_SECONDS},
        }
        for name in (
            "sweep_webhook_deliveries",
            "sweep_stuck_documents",
            "sweep_audit_events",
            "sweep_old_webhook_deliveries",
        )
    },
)


@worker_init.connect
@beat_init.connect
def check_settings(**kwargs) -> None:
    try:
        validate_production_settings(settings)
    except InsecureSettingsError as exc:
        # Celery ignores other exceptions here.
        raise SystemExit(str(exc)) from exc


@worker_init.connect
def set_database_timeout(**kwargs) -> None:
    use_worker_timeout()


@worker_init.connect
def clear_metrics(**kwargs) -> None:
    metrics.clear_multiprocess_files()


@worker_process_init.connect  # with the prefork pool, in each child process
def separate_from_parent(**kwargs) -> None:
    forget_connections()


@worker_ready.connect  # only in the main process
def start_metrics_server(**kwargs) -> None:
    metrics.start_worker_server()


@setup_logging.connect  # this also stops Celery from setting up its own logging
def set_up_logging(**kwargs) -> None:
    configure_logging()


# The request id travels with the task, so that the worker's log lines have it too.


@before_task_publish.connect
def send_request_id(headers: dict, **kwargs) -> None:
    request_id = get_request_id()
    if request_id:
        headers["request_id"] = request_id


@task_prerun.connect
def receive_request_id(task, **kwargs) -> None:
    start_log_context(getattr(task.request, "request_id", None))


@task_postrun.connect
def forget_request_id(**kwargs) -> None:
    start_log_context(None)
