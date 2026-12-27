# X Auto Engagement

## Local Operator Console

Run `启动运营控制台.ps1` and open `http://127.0.0.1:8766`.

The console brings together the existing post queue, BitBrowser reply accounts,
engagement settings, and local role materials. It can create or cancel a
scheduled post task, but intentionally cannot trigger live posting, replies,
or likes from the browser. Those actions retain their explicit CLI safety
switches in the owning modules.

This module runs bounded X timeline browsing sessions for the BitBrowser
profiles registered in `../browser-accounts/accounts.json`.
It records viewed posts and can optionally like an eligible post. The default
mode is dry-run: it scrolls and writes `would_like` events but never clicks
X's like button.

## Safety Controls

- A real like needs both `config/settings.json` `allowLive: true` and `--live`.
- Each account has a daily like limit and a per-session like limit.
- A post already seen or liked that day is skipped.
- The button must be in the `like` state before clicking and in the `unlike`
  state after clicking. An unconfirmed click is never retried.
- The post, reply, and engagement modules share Profile locks in
  `../runtime/profile-locks/`. Post jobs wait up to 15 seconds, reply jobs up
  to 5 seconds, and engagement jobs do not wait.

## Configure

`config/settings.json` holds global limits, dwell times, daily session count,
the daily session window, and the BitBrowser ChromeDriver path when automatic
discovery is not valid.
`config/account_overrides.json` enables accounts and can define each account's
`accountHandle` so the module never likes that account's own posts.

The default filters remove promoted posts, empty posts, previously seen posts,
and text matching `excludedTextPatterns`. Add a handle before turning on live
mode.

## Run

Install the dependency once:

```powershell
python -m pip install -r requirements.txt
```

Production engagement sessions are scheduled only by `../desktop-unified-console`.
The commands below are retained for development or emergency use and require
the explicit `-Standalone` flag. They refuse accounts that already have an
`engagement` task in the unified console.

Run one standalone dry-run session immediately:

```powershell
.\start_engagement.ps1 -SingleSession -Standalone
```

Generate and persist today's dry-run plan. This does not open a browser:

```powershell
.\start_engagement.ps1 -GeneratePlan -Standalone
```

Run planned sessions whose scheduled time has arrived:

```powershell
.\start_engagement.ps1 -RunDue -Standalone
```

Run `启动CMD控制台.ps1` for the interactive terminal menu. It can show the
current plan, generate a plan, run due dry-run sessions, and pause or resume
all accounts or one account. Runtime control state is saved to
`runtime/control.json`; the plan is `runtime/schedule.json`.

To allow real likes, first set `allowLive` to `true`, set account handles and
review the limits, then run:

```powershell
.\start_engagement.ps1 -SingleSession -Account X-Tessa-01 -Live -Standalone
```

Runtime state is saved under `runtime/<accountId>/state.json`; the audit log
is `runtime/<accountId>/events.jsonl`.

## Verify

```powershell
python -m unittest discover -s tests -v
```
