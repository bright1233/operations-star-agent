import logging
from contextlib import asynccontextmanager
from time import perf_counter

import sentry_sdk
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from app.core.config import settings
from app.core.metrics import IN_FLIGHT, REQUEST_LATENCY, REQUESTS
from app.db import init_db
from app.routers import (
    accounts,
    agent,
    analysis_runs,
    analytics,
    approvals,
    auth,
    browser_environment,
    browser_profiles,
    contents,
    health,
    roles,
    system,
    task_templates,
    tasks,
    users,
)
from app.services.model_config import load_model_configuration
from app.services.scheduler import SchedulerCoordinator
from app.services.worker_supervisor import worker_supervisor

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        load_model_configuration()
    except (OSError, TypeError, ValueError) as exc:
        logger.warning("Stored model configuration was ignored: %s", exc)
    await init_db()
    await worker_supervisor.start()
    scheduler = SchedulerCoordinator()
    await scheduler.start()
    try:
        yield
    finally:
        await scheduler.stop()
        await worker_supervisor.stop()


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
if settings.sentry_dsn:
    sentry_sdk.init(dsn=settings.sentry_dsn, environment=settings.app_env, traces_sample_rate=0.1)


class MetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        started = perf_counter()
        IN_FLIGHT.inc()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            route = request.scope.get("route")
            path = getattr(route, "path", None) or request.url.path
            REQUESTS.labels(request.method, path, str(status_code)).inc()
            REQUEST_LATENCY.labels(request.method, path).observe(perf_counter() - started)
            IN_FLIGHT.dec()


app.add_middleware(MetricsMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router, prefix=settings.api_prefix)
app.include_router(system.router, prefix=settings.api_prefix)
app.include_router(auth.router, prefix=settings.api_prefix)
app.include_router(roles.router, prefix=settings.api_prefix)
app.include_router(accounts.router, prefix=settings.api_prefix)
app.include_router(accounts.groups_router, prefix=settings.api_prefix)
app.include_router(browser_profiles.router, prefix=settings.api_prefix)
app.include_router(browser_environment.router, prefix=settings.api_prefix)
app.include_router(tasks.router, prefix=settings.api_prefix)
app.include_router(approvals.router, prefix=settings.api_prefix)
app.include_router(task_templates.router, prefix=settings.api_prefix)
app.include_router(agent.router, prefix=settings.api_prefix)
app.include_router(contents.router, prefix=settings.api_prefix)
app.include_router(analytics.router, prefix=settings.api_prefix)
app.include_router(users.router, prefix=settings.api_prefix)
app.include_router(analysis_runs.router, prefix=settings.api_prefix)
app.include_router(analysis_runs.competitors_router, prefix=settings.api_prefix)
