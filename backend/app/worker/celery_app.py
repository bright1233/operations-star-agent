from celery import Celery

from app.core.config import settings

celery_app = Celery(
    "x_agent_ops",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.worker.tasks"],
)


_WINDOWS_BROWSER_TASKS = frozenset(
    {
        "x_agent_ops.execute_tool",
        "x_agent_ops.collect_analysis_run",
        "x_agent_ops.collect_scheduled_timeline",
        "x_agent_ops.collect_competitor_timeline",
    }
)


def route_windows_browser_tasks(name, args=None, kwargs=None, options=None, task=None, **_):
    """Keep BitBrowser/Selenium work on the Windows worker queue."""
    if name not in _WINDOWS_BROWSER_TASKS:
        return None
    if name != "x_agent_ops.execute_tool":
        return {"queue": "browser"}
    tool_name = (args or [None])[0]
    if tool_name in {
        "x.post.publish",
        "x.post.generate",
        "x.reply.draft",
        "x.reply.publish",
        "x.engagement.run",
        "x.browser.collect",
    }:
        return {"queue": "browser"}
    return {"queue": "default"}


celery_app.conf.update(
    # Celery also reads CELERY_BROKER_URL from the host environment. Keep the
    # standalone project deterministic by making the application setting the
    # source of truth for both broker and result backend.
    broker_url=settings.redis_url,
    broker_read_url=settings.redis_url,
    broker_write_url=settings.redis_url,
    result_backend=settings.redis_url,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    broker_connection_timeout=2,
    broker_connection_retry_on_startup=False,
    broker_transport_options={"socket_connect_timeout": 2, "socket_timeout": 2},
    task_default_queue="default",
    task_default_exchange="default",
    task_default_routing_key="default",
    task_routes=(route_windows_browser_tasks,),
    beat_schedule={},
)

# Register task decorators for API-side inspection and local health checks.
# Celery workers will also load this module through the ``include`` setting.
from app.worker import tasks as _registered_tasks  # noqa: F401
