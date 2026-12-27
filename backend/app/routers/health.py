from fastapi import APIRouter, Depends, HTTPException, status
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.metrics import render_metrics
from app.db import get_db
from app.services.worker_supervisor import worker_queue_status, worker_supervisor

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "x-agent-ops-api"}


@router.get("/ready")
async def ready(session: AsyncSession = Depends(get_db)) -> dict[str, object]:
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Database unavailable: {exc}") from exc
    redis_ready = True
    try:
        Redis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=1).ping()
    except (RedisError, OSError):
        redis_ready = False
    worker_queues = worker_queue_status()
    worker_ready = any(worker_queues.values())
    browser_ready = worker_queues.get("browser", False)
    execution_ready = redis_ready and worker_queues.get("default", False) and browser_ready
    status_text = "ready" if execution_ready else "degraded"
    if settings.app_env == "production" and not execution_ready:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "status": status_text,
                "database": True,
                "redis": redis_ready,
                "worker": worker_ready,
                "worker_queues": worker_queues,
            },
        )
    return {
        "status": status_text,
        "database": True,
        "redis": redis_ready,
        "worker": worker_ready,
        "worker_queues": worker_queues,
        "worker_details": {
            "managed": worker_supervisor.managed,
            "restart_count": worker_supervisor.restart_count,
            "last_heartbeat_at": worker_supervisor.last_heartbeat_at,
            "last_error": worker_supervisor.last_error,
        },
    }


@router.get("/metrics", include_in_schema=False)
async def metrics():
    from fastapi.responses import Response

    body, content_type = render_metrics()
    return Response(content=body, media_type=content_type.split(";", 1)[0])
