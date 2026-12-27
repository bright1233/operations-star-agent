# 运营星智能体系统后端

FastAPI foundation for the X multi-account agent operations system.

## Local setup

```powershell
cd .\backend
conda env create -f ..\environment.yml
conda run --no-capture-output -n yunyinxing-ops python -m pip install -e ".[dev]"
Copy-Item .env.example .env
conda run --no-capture-output -n yunyinxing-ops python -m app.cli create-admin --email admin@example.com --password "change-me-now"
conda run --no-capture-output -n yunyinxing-ops uvicorn app.main:app --reload
```

With Redis available, the API automatically starts its local Celery Worker and
in-process scheduler. The default configuration maintains two Windows
`solo` Workers so different accounts can run in parallel while the Redis
account lock keeps the same account serial. Configure the count with
`WORKER_PROCESSES` and the crash monitor interval with
`WORKER_WATCHDOG_INTERVAL_SECONDS`.

For a deployment that manages Worker processes separately, set
`AUTO_START_WORKER=false` and run the execution worker and scheduler in
separate terminals:

```powershell
conda run --no-capture-output -n yunyinxing-ops celery -A app.worker.celery_app:celery_app worker --loglevel=INFO
conda run --no-capture-output -n yunyinxing-ops celery -A app.worker.celery_app:celery_app beat --loglevel=INFO
```

The model configuration page stores the model endpoint in
`data/model_config.json` and the API key separately in
`data/model_config.secrets.json`; the latter is excluded from source control
and is written with owner-only permissions where supported. The public JSON
file is never treated as a secret fallback. If an older copy contained a
plaintext key, rotate it before deployment.

The default local database is SQLite. Production must use PostgreSQL by setting
`DATABASE_URL` to an `postgresql+asyncpg://...` URL. The API is available at
`http://127.0.0.1:8000`, and OpenAPI is at `/docs`.

## Local SQLite workflow

SQLite is sufficient for local single-process development and analysis import
verification. The database file is `backend/data/app.db` and the default URL is
`sqlite+aiosqlite:///./data/app.db`.

```powershell
cd .\backend
conda run --no-capture-output -n yunyinxing-ops alembic upgrade head
conda run --no-capture-output -n yunyinxing-ops uvicorn app.main:app --host 127.0.0.1 --port 8010
```

The analysis workbench accepts normalized JSON arrays and the JSON export files
produced by the existing extension. The upload endpoints are:

```text
POST /api/v1/analysis-runs/{run_id}/upload
POST /api/v1/analysis-runs/{run_id}/queue-upload
```

The queue endpoints require Redis and a running Celery Worker. Without Redis,
direct SQLite import remains available and the queue API returns `503`.

Operational endpoints are `/api/v1/ready` for database/Redis/queue readiness
and `/api/v1/metrics` for Prometheus scraping. In production, readiness
requires both the `default` and `browser` Worker consumers. Admin users can import the existing
non-sensitive account registry through `POST /api/v1/accounts/import-existing`.

## Safety boundary

This service does not execute X actions in the API process. Real operations will
be dispatched to the Celery Worker through registered Tool Adapters. Operator
tasks use Live mode by default and must pass permission, risk, approval (when
enabled), Profile health and rate-limit checks before a write operation is
accepted. Set `GLOBAL_DRY_RUN=true` when a dry-run rehearsal is required.

The Web runtime owns account state, task configuration snapshots, runtime
directories, logs and locks under `data/runtime/web`. Legacy `accounts.json`
and `roles.json` files are read-only import or diagnostic sources. Their
`enabled` flags do not block Web task execution.
