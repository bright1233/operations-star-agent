# Local Redis and Docker

This directory is for local development only. The application continues to
use SQLite at `backend/data/app.db`; Redis is used by Celery and the analysis
queue.

Prerequisites:

- Docker Desktop installed and running
- Docker Compose v2 (`docker compose`)

Start Redis from the project root:

```powershell
cd .
docker compose --env-file infra/local-services/.env.example -f infra/local-services/docker-compose.yml up -d
docker compose -f infra/local-services/docker-compose.yml ps
```

The Redis endpoint is `redis://localhost:6379/0`. It is bound to localhost and
is not exposed to the LAN. Data is stored in the Docker volume
`local-services_redis_data`.

If Docker Desktop is waiting for a Windows restart or its Linux engine is not
available yet, the local Redis 8 Windows package can be used temporarily:

```powershell
cd .
powershell.exe -ExecutionPolicy Bypass -File .\infra\local-services\start-native-redis.ps1
```

Stop it with:

```powershell
powershell.exe -ExecutionPolicy Bypass -File .\infra\local-services\stop-native-redis.ps1
```

Use only one Redis implementation on port 6379 at a time. After Docker Desktop
is healthy, stop the native process and start the container with:

```powershell
powershell.exe -ExecutionPolicy Bypass -File .\infra\local-services\start.ps1
```

Stop the service without deleting data:

```powershell
docker compose -f infra/local-services/docker-compose.yml down
```

To remove the local Redis data as well, use `down -v` deliberately.

Troubleshooting Docker Desktop on Windows:

- If `docker desktop status` remains `starting` and Docker logs show
  `wslUpdateRequired: true`, verify the WSL package and Windows optional
  features before switching Redis implementations.
- Do not stop Native Redis until `docker info` returns a Server section. The
  application can continue using the Native Redis fallback meanwhile.
