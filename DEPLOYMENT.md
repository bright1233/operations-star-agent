# Portable deployment

This package owns the Web system and the copied automation tools under
`tools`. It does not move, modify, or read the original PyQt project.

## Required on the receiving computer

- Windows PowerShell 5.1 or newer
- Miniconda/Anaconda with the `yunyinxing-ops` environment (Python 3.11)
- Node.js/npm for starting the Vite frontend
- Redis on `127.0.0.1:6379`
- BitBrowser with its local API on `http://127.0.0.1:54345`
- X accounts logged in to newly configured BitBrowser Profiles

The development defaults are fail-closed: live external execution is off,
global writes are disabled, and one Worker process is used with SQLite. Enable
live execution only after the preflight and approval flow has been verified.

The model endpoint and rollout switches may remain in `backend/.env`, but the
Qwen API key must be injected through the deployment environment or saved by
the Web system into the ignored `backend/data/model_config.secrets.json`.
Never commit or package a plaintext key; rotate any key that was previously
stored in a public configuration file.

## Create a delivery package

From the project root, create a clean package outside the source directory:

```powershell
.\scripts\package.ps1 -OutputPath .-portable
```

The clean package keeps the model endpoint configuration, frontend build
files, source code, and empty media/runtime directories. It omits API secrets,
the current
database, account bindings, Profile IDs, logs, caches, and task state. Add
`-IncludeData` only when the current database and media must be transferred.

## Install and start

```powershell
Set-ExecutionPolicy -Scope Process Bypass
cd .
.\scripts\install.ps1
.\scripts\preflight.ps1
.\scripts\start.ps1
```

Open `http://127.0.0.1:5173`. To stop this Web system, run:

```powershell
.\scripts\stop.ps1
```

The stop script does not close BitBrowser and does not stop a shared Redis
service.

## First-time configuration

1. Start BitBrowser and verify its local API is reachable.
2. Create an administrator in a clean package:

   ```powershell
   cd .-portable\backend
   conda run --no-capture-output -n yunyinxing-ops python -m app.cli create-admin --email admin@example.com --password "change-me-now"
   ```

3. Log in to each X account in its own BitBrowser Profile.
4. Use account management to create the Web account and role.
5. Bind the role to the BitBrowser Profile returned by the local API.
6. Verify the Profile health in browser environment.
7. Configure tasks and run them manually before enabling daily schedules.

For PostgreSQL deployments, run the migration before starting the API:

```powershell
cd .-portable\backend
alembic upgrade head
```

Docker deployments should run the normal Worker on the `default` queue and a
separate browser Worker on the `browser` queue. The browser Worker must run on
the host that can reach BitBrowser; a container loopback address does not point
to the Windows host.

Operator tasks and task templates carry Live-mode intent by default, but the
global safety gate takes precedence: development starts with
`GLOBAL_DRY_RUN=true` and `GLOBAL_WRITE_ENABLED=false`. Confirm the
account/Profile preflight and emergency-stop state before the first run; only
enable live writes after a dry-run rehearsal and an approved production
configuration.

Saving a task configuration does not start a task. The Web system owns task
state, logs, locks, and child-process runtime data under `backend/data`.

## Migration safety

The original tools under `D:\tyk文件交接\推特工具` must remain available as a
rollback reference during acceptance, but the portable runtime does not use
them. Do not copy old `accounts.json`, `roles.json`, task registries, logs,
Profile IDs, or runtime directories into the package. The included account
and role files are empty templates.
