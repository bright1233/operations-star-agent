# X Auto Post

The first version stores configuration and task state in local JSON files. It is
separate from the existing auto-reply module and defaults to dry-run behavior.

Post copy is generated through the Web system's configured OpenAI-compatible
model endpoint. Task-scoped model settings are passed to the post subprocess
through environment variables; API credentials are not written into project
configuration or task files. The generator creates three candidates and
rejects unsafe or duplicate candidates before selecting one.

## Configure a role

Edit `config/roles.json` with the role's region, X account, BitBrowser profile,
and local material folder. A role must be enabled and have a Profile ID before a
task can run. Region defaults are in `config/region_windows.json`: `US` uses
`America/New_York` and 23:00-07:00; `JP` uses `Asia/Tokyo` and 19:00-23:00.
`recommendedPostWindow` is a read-only regional reference shown in the console;
`postWindow` is the actual Beijing-time window saved by the operator.

Install the project dependencies once. `tzdata` is required on Windows so role
regions such as `America/New_York` handle daylight-saving changes correctly.

```powershell
python -m pip install -r requirements.txt
```

## Create a task

Run from this directory:

```powershell
python -m app.cli create --role example-us-role --media video
python -m app.cli list
```

The first command selects an unused approved file and schedules it in the
role's configured window. Add `--now` to create an immediate task.

## Run a task

```powershell
python -m app.cli run --task <taskId>
```

This is a dry run: it can fill the X composer and upload media, but cannot
click Publish. Actual publishing requires the explicit `--live` flag.

```powershell
python -m app.cli run --task <taskId> --live
```

Before live use, ensure the BitBrowser Profile is already logged into its own X
account and configure a compatible BitBrowser ChromeDriver path when discovery
cannot find one automatically.

The Profile window does not need to be manually opened before every scheduled
post. At task execution, the worker checks the configured Profile through the
BitBrowser local API and calls `browser/open` automatically when needed. It
waits for the dynamic CDP endpoint and retries the open operation up to three
times. BitBrowser itself must still be running, and the Profile must have been
logged into X previously.

## Run due tasks for multiple roles

```powershell
python -m app.cli run-due --workers 2
```

Different roles can run in parallel. The JSON state lock prevents concurrent
tasks from using the same role or X account profile.

## Scheduling

The Web system owns scheduled tasks. Its API scheduler checks due tasks and
Celery/Redis workers execute them under approval, account-lock, retry, and audit
controls. Create and review schedules in the Web task center. This standalone
package's former Hermes Cron installer is retired and exits without making
changes; do not use it to register a second scheduler.

## Automatic Posting Flow

The retired standalone `app.cron_runner` is not part of Web scheduling. Web
tasks move through `pending`, approval/queue, `running`, and a terminal status;
uncertain publishing outcomes require operator review and are never blindly
retried. Dry runs cannot publish.

Failed and review tasks can be explicitly requeued or cancelled:

```powershell
python -m app.cli retry --task <taskId>
python -m app.cli cancel --task <taskId>
```

Task alerts are stored in `runtime\alerts.json` and shown in the operator console.

## Operator Console

Double-click `自动发帖控制台.cmd` to open the legacy local configuration panel.
It can show local tool state and BitBrowser connectivity, but it does not create
or control Web tasks or schedules. Use the 运营星 Web task center for task
creation, approvals, pause/resume, scheduling, and execution history.
