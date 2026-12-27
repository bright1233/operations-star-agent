---
name: x-auto-reply-hermes
description: Use this skill when Hermes must operate X/Twitter through the browser CDP connection to a local Microsoft Edge instance, without the Edge extension, to scan the home timeline, select reply targets, generate LLM reply drafts, fill reply composers, and publish approved replies with paced browser actions. Also use when the user asks to migrate the local X auto-comment extension workflow into a Hermes skill or configure OpenAI-compatible LLM API settings for this workflow.
---

# X Auto Reply Hermes

## Core Rules

Use Hermes browser CDP, not the Edge extension. Keep the LLM API key in Hermes-side configuration only; never paste it into the X page, browser local storage, or injected page scripts.

Require an explicit run request from the user before posting. Do not bypass login, CAPTCHA, rate limits, account locks, or X safety prompts. Use randomized waits to let the page settle and to reduce accidental duplicate actions, not to evade platform detection.

Prefer a conservative daily limit. Default to one posted reply per run unless the user explicitly asks for more.

## Required Setup

Before doing browser work, guide the user to connect to local Edge via CDP:
1. Start or reuse a Microsoft Edge profile already logged into X.
2. Ensure Edge exposes a local Chromium CDP endpoint (port 9222/9224 typical).
3. Connect using **Selenium with `debuggerAddress`** (not raw WebSocket — Edge disallows raw WS connections without `--remote-allow-origins`):
   ```python
   from selenium.webdriver.edge.options import Options
   options = Options()
   options.add_experimental_option("debuggerAddress", "127.0.0.1:PORT")
   driver = webdriver.Edge(options=options)
   ```
4. Open `https://x.com/home` in the connected browser.
5. **Inject scripts via CDP Runtime.evaluate** — X.com CSP blocks inline `<script>` tags. Always pass the entire IIFE as a string to `Runtime.evaluate`.

Before generating replies, load LLM settings from `config.json` in this skill folder. If it does not exist, tell the user to copy `templates/config.json` to `config.json` and fill in:

- `apiBaseUrl`: OpenAI-compatible HTTPS base URL, for example `https://token.sensenova.cn/v1`
- `apiKey`: API key, stored only in this Hermes-side local config
- `replyModel`: chat/completions-compatible model for target selection and reply generation
- `visionModel`: vision-capable model for image descriptions
- `tweetCopyModel`: text model for generating standalone X post copy
- `maxTokens`: default `2000` — **shared across all three models** (replyModel, visionModel, tweetCopyModel)
- `replyLanguage`: default `English reply with Chinese translation`
- `customPrompt`: optional style constraints
- `visionEnabled`: optional; if true, use `visionModel` for image descriptions

Treat `config.json` as secret local state. Do not paste its contents into browser pages or final answers. If any required config value is missing, ask the user to fill `config.json` before scanning or posting.

## Scheduled Runner Launch

For Hermes cron jobs, start the long-running runner through `scripts/launch_auto_reply_runner.ps1` in a foreground terminal call, for example:

`powershell -NoProfile -ExecutionPolicy Bypass -File .\launch_auto_reply_runner.ps1 -WindowStart 02:00 -WindowEnd 12:00`

Do not use `terminal(..., background=True)` for long auto-reply windows. The launcher uses Windows `Start-Process`, writes `runner.pid` and `launcher_status.json`, and lets `auto_reply_runner.py` continue after the Hermes cron agent turn or terminal environment is cleaned up.

## Workflow

1. Connect with `/browser connect`.
2. Navigate the connected Edge tab to `https://x.com/home`.
3. Read `config.json` from this skill folder and validate required fields.
4. Inject `scripts/x-page-automation.js` into the page with CDP Runtime.evaluate. The page helper must only return click coordinates and diagnostics; it must not use synthetic `element.click()` for reply or publish.
5. When operating through Hermes tools, locate buttons with `browser_cdp(method="Runtime.evaluate", ...)`, then click the returned `{ x, y }` using `browser_click_point(x, y)`. Re-query coordinates before each retry.
6. **Scheduled (auto)** — run `auto_reply_runner.py` through `scripts/launch_auto_reply_runner.ps1` with `-WindowStart HH:MM -WindowEnd HH:MM`:
   - Current cron: `x-auto-reply-morning` runs daily at **02:00** with window **02:00-12:00**
   - Replies spaced **30-45 minutes** (`betweenRepliesMin/Max: 1800/2700`)
   - Use `powershell -NoProfile -ExecutionPolicy Bypass -File .\launch_auto_reply_runner.ps1 -WindowStart 02:00 -WindowEnd 12:00`
   - Cron prompt must not use Hermes `background=True`; the launcher detaches the Python runner from the Hermes terminal lifecycle.

7. **Manual (on-demand)** — run `manual_reply_runner.py` when the user asks:
   - Same logic but replies spaced **3-5 minutes** (`betweenRepliesMin/Max: 180/300`)
   - Window defaults to 00:00-23:59 (always available)
   - Use `python manual_reply_runner.py` (no window params needed)
   - Suitable for foreground mode with `timeout=600`
8. **Toast confirmation + retry** — built into both scripts. After submit, waits 15s for X toast. If no confirmation, retries the click with freshly queried coordinates (up to 3 times). Returns `False` if all attempts fail.

9. **Vision model integration** — when `visionEnabled: true` in `config.json` and a tweet has an image (no video/GIF), the `describe_image()` function calls the `visionModel` (e.g. `sensenova-6.7-flash-lite`) via OpenAI-compatible chat completions with `image_url` content. The returned one-sentence description replaces the plain "Image available: URL" text in the `mediaContext` field passed to the reply generation LLM. This lets the reply LLM respond to what the image actually shows rather than guessing from the text alone.

10. **Historical reply context** — `auto_reply_runner.py` reads compact high-performing examples from the Edge extension `savedReplyAnalyses` storage when available. It passes the top recent replies by view count, including each parent post and successful reply, into both target selection and reply generation prompts. If storage is missing or unreadable, the runner records an event and continues with the normal workflow.

## Candidate Rules

Scan X articles in the home timeline and collect:

- tweet id and URL
- author name and handle
- tweet text
- reply, repost, like, and view counts
- first image URL, image count, alt text, video/GIF flags
- timestamp
- local interest score and reasons

Skip empty tweets, malformed URLs, blocked promotional accounts, and obvious duplicates. Skip any post containing video or GIF content. Prefer text-only or image posts, but do not require media if the text is a strong fit.

Use the local score only as a ranking hint. The LLM must reject posts that are political, tragic, hateful, explicit, too risky, too niche, or unnatural for the account persona to reply to.

## Reply Style

Persona: a young adult woman with a warm girl-next-door vibe. Replies should sound casual, familiar, lightly playful, socially confident, and naturally typed from a phone.

Reply constraints:
- English reply is the text to post.
- Chinese translation is for operator review only.
- Keep the English reply short and under X limits.
- Do not use hashtags, links, sales language, follow/DM requests, insults, harassment, or explicit sexual content.
- Do not claim unsupported experiences.
- Avoid polished assistant tone and generic compliments.
- If text and image conflict, respond to the intended joke or vibe first.

## Validation Before Posting

Before clicking publish, validate:
- draft is non-empty
- draft is under 280 characters unless the user explicitly accepts longer X behavior
- draft contains no markdown fences
- draft is not a duplicate of another draft in the current run
- composer text contains the exact intended draft
- publish button is enabled

If validation fails, stop that reply, report the reason, and continue only if the user asks.

## Post-Submit Confirmation (Retry)

After clicking submit, the script validates the post actually went through with **up to 3 retries**:
1. Call `waitForPostConfirmation()` (15s timeout) → returns `{ ok, confirmed: "toast" | "composer-closed" | "clicked-unconfirmed" }`
2. **`"toast"`** = ✅ X showed a "Your post was sent" notification → success, move on
3. **`"composer-closed"`** = ✅ No toast but the composer disappeared → likely posted, mark success with warning
4. **`"clicked-unconfirmed"`** = ❌ Click landed but X gave no feedback. Script:
   - Re-queries `getSubmitButtonInfo()` for fresh coordinates
   - CDP-clicks submit again
   - Waits 3-5s
   - Repeats confirmation check (up to 3 total attempts)
5. If all 3 attempts fail → `fill_and_post()` returns **`False`**, the draft is marked as failed, and the runner continues to the next draft.

⚠️ **Historical failure (2026-06-26)**: `@brfootball` post showed `Published! (clicked-unconfirmed)` but DID NOT go through because the old code unconditionally returned `True` after submit. The user had to post it manually. The retry logic above was added to prevent this.

## Pitfalls

| Symptom | Cause + fix |
|---------|-------------|
| `Runtime.evaluate` returns `false` for injection | X.com CSP blocks inline `<script>` tags. **Don't** create a script element with `textContent`. Instead, evaluate the entire IIFE script content directly via `Runtime.evaluate` — CSP doesn't apply to CDP-injected JS. |
| Websocket `403 Forbidden` on CDP | Edge/Chrome rejects raw WebSocket connections unless launched with `--remote-allow-origins=*`. **Fix**: use Selenium with `debuggerAddress` instead (`Options().add_experimental_option('debuggerAddress', '127.0.0.1:9224')`). |
| `execute_cdp_cmd` result parsing confusion | Selenium's `execute_cdp_cmd` returns the inner result directly: `result.get("result", {}).get("value")`. NOT double-nested `result["result"]["result"]["value"]`. |
| Scan returns 0 candidates | x.com tab needs to be on the home timeline (`x.com/home`), not a tweet detail page. Also ensure the page is scrolled far enough — `maxScrolls: 5` is usually sufficient. |
| `send_keys` crashes on non-BMP chars | EdgeDriver only supports BMP characters (U+0000–U+FFFF). Characters like emoji (🇯🇵🔥✨😭) are outside this range and crash `send_keys`. **Fix**: filter: `bmp_text = ''.join(c for c in text if ord(c) < 65536)`. **⚠️ Secondary effect**: even if text enters the composer via CDP `Runtime.evaluate` (bypassing `send_keys`), non-BMP chars may cause X's submit button to remain disabled — X may strip them and treat the text as empty. If all submit clicks fail with `clicked-unconfirmed` and drafts contain emoji, try a text-only draft with no non-BMP chars to isolate the cause. |
| `driver.quit()` closes all browser tabs | Call only when the entire workflow is done. To preserve the browser session, keep the driver alive or don't quit. |
| Cron job timeout kills long runs | `auto_reply_runner.py --window-start 02:00 --window-end 12:00` can run 10 hours. **Fix**: cron must call `launch_auto_reply_runner.ps1` in foreground; the launcher detaches Python with Windows `Start-Process`, writes `runner.pid`, and keeps the runner alive after the Hermes terminal environment is cleaned up. |
| Runner stdout not captured in preview | Detached runner output is not the Hermes terminal preview. **Fix**: the launcher redirects stdout/stderr to `runner_output.log` and `runner_error.log`. Poll those files plus `launcher_status.json` and `runner.pid` instead of relying on Hermes background process preview. |
| `getReplyButtonInfo` returns `"Target tweet article was not found"` after navigation | The 4–9s `afterNavigationMin/Max` wait may be insufficient — the tweet detail page `<article>` element hasn't rendered when the JS query runs. **Fix**: increase `afterNavigationMax` to 15–20s, OR call `getReplyButtonInfo` with a Python retry (re-inject + retry every 3s up to 15s), OR patch `getReplyButtonInfo` in `x-page-automation.js` to add an internal 15s wait loop before returning the error. |
| Reply button detected but `Element center is outside the viewport` on CDP click | The reply button element exists but its center coordinate falls outside the visible viewport — X may have scrolled or the page may have shifted between detection and click. **Fix**: scroll the reply button into view before clicking: call `Runtime.evaluate` with `arguments[0].scrollIntoView({block:'center'})` passing the selector, then re-query coordinates. Also add a `window.scrollY` diagnostic to `getReplyButtonInfo` return to help debug. Observed 2026-07-01 — post navigation to FabrizioRomano tweet, reply button was at `{top: 841, left: 344}` but above the visible viewport after the nav settled. |
| Composer empty after `fillReplyDraft` succeeds | X reply dialog may not be fully rendered after CDP-clicking the reply button. **Fix**: increase `publishWaitSeconds.afterNavigationMax` or add an extra `wait(3,5)` after the click. Also ensure the tweet detail page is fully loaded before clicking reply. |
| Reply turns into a standalone new post | The automation filled a generic/new-post composer instead of a verified reply composer. Observed 2026-07-01: the log had no `CDP-click reply` before `Draft filled`, then submit produced a new post. **Fix**: never fill or submit unless `getReplyState(tweetId).verifiedReplyComposer === true`; `getReplyButtonInfo(tweetId)` may return `alreadyOpen` only with `reason: "verified-reply-composer-open"`; `getSubmitButtonInfo(tweetId)`, `getComposerText(tweetId)`, photo upload helpers, and confirmation checks must all be keyed by the target tweet id. |
| Interrupted mid-cycle loses drafts | Fixed: `auto_reply_runner.py` saves `drafts.json` to `scripts/` before the publish loop. Use `publish_remaining.py` or a fresh `drafts.json` read to retry. |
| `betweenRepliesMin/Max` values are seconds, not minutes | Config values are in **seconds**. 30 minutes = `1800`, 45 minutes = `2700`. Mistaking them for minutes causes 30–45s gaps instead of 30–45m. **Fix**: check `config.json` values. |
| `--window-end` does NOT interrupt a running cycle | The time check fires at the `while`-loop top before each new cycle starts. A cycle that began at 20:50 will finish posting all its replies even if 21:00 passes. Only the NEXT cycle is blocked. This is by design. |
| `--window-end` also does NOT interrupt between-reply sleep | If a reply posts shortly before `window-end`, the runner may enter `betweenRepliesMin/Max` sleep and then continue with the next draft after the requested window has ended. For narrow cron windows where posting must stop exactly at `window-end`, either patch the runner to check the outer window immediately before each post and/or use interruptible sleep, or monitor and kill the background process at/after `window-end`. After killing, verify no orphaned matching `auto_reply_runner.py` Python process remains (on Windows/Git-Bash, `ps aux | grep -E 'auto_reply_runner.py|msedgedriver|python' | grep -v grep`; PowerShell alternative: `wmic process where "name='python.exe'" get ProcessId,CommandLine /FORMAT:LIST`). Report any selected-but-unposted drafts separately from failures: they may simply be skipped because the next accelerated wait crossed the window boundary. Report unreached photo drafts as **photo upload not attempted / N/A**, not as failed uploads. Observed 2026-07-02: 11:40-12:00 run posted at 11:56, entered a 786s wait, and needed manual process kill to prevent out-of-window posting; later 17:40-18:00 run posted 2/3, uploaded one photo, then was killed cleanly at 18:00 with no orphaned Python/msedgedriver process. Observed 2026-07-03: 17:40-18:00 run posted 2/4, then slept 774s after a 17:59:47 toast-confirmed post; a selected photo draft was not reached, so no upload was attempted. Observed 2026-07-05: 17:40-18:00 run posted 2/6, then slept 678s after 17:56:15; all drafts had `attachPhoto: false`, so photo upload was N/A. Observed 2026-07-08: 17:40-18:00 run posted 2/5, then slept 777s after a 17:59:12 toast-confirmed post; one unreached draft had `attachPhoto: true`, so report that photo upload was not attempted / N/A rather than failed. See `references/short-window-boundary-kill-2026-07-02-evening.md`, `references/short-window-boundary-kill-2026-07-03-evening.md`, `references/short-window-boundary-kill-2026-07-05-evening.md`, and `references/short-window-boundary-kill-2026-07-08-evening.md`. |
| `dailyLimit` in config is NOT enforced by the runner | The runner scans, selects, and publishes in a continuous loop without reading `dailyLimit`. Observed: config had `dailyLimit: 1` but the runner posted 5+ replies across 3 cycles. **Fix**: implement limit checking in `auto_reply_runner.py`, or accept that `dailyLimit` is an aspirational operator guideline. |
| Duplicate tweet selection across cycles | The LLM may select the same tweet in different cycles (observed: tweet 2070356858184053113 was selected in Cycle 1 and again in Cycle 3). The runner does not persist `replied_to` IDs across cycles. **Fix**: extend `drafts.json` persistence to track replied tweet IDs and filter them in the LLM selection prompt or in the Python loop. |
| `Published! (clicked-unconfirmed)` after submit | The script calls `waitForPostConfirmation()` but X didn't show a toast or close the composer. **This does NOT mean the post went through.** The click may have hit a disabled button, an overlay, or the wrong element. **Fix**: check the return value — `"toast"` or `"composer-closed"` = success; `"clicked-unconfirmed"` = log a warning and do NOT mark as published. Consider retrying once with a fresh coordinate query. See session 2026-06-26 @brfootball failure. |
| **All submit clicks return `clicked-unconfirmed`** (systematic — every draft in a run fails the same way) | The submit button CDP click lands (coordinates verified) but X never shows a toast. This is NOT the same as an intermittent fluke — something is blocking the submission systemically. **Troubleshooting checklist**: (1) Check `[data-testid="tweetButton"]` JS properties via `Runtime.evaluate`: `getAttribute('aria-disabled')`, `.className`, `.disabled` — if disabled, find why. (2) Try adding a `mouseMoved` event to the same coordinates before the `mousePressed` + `mouseReleased` pair. (3) Try `Input.dispatchKeyEvent` with Enter as an alternative to mouse click on the submit button. (4) Check if draft text contains only non-BMP chars (emoji) that X strips in the composer — X may disable the button when the "visible" text is empty. (5) Check if an overlay element (safety prompt, login nudge, cookie banner) is intercepting clicks. (6) Verify `getSubmitButtonInfo()` coords in `x-page-automation.js` match the actual rendered position — X's layout may differ between viewports. See `references/submit-failure-diagnosis.md` for a real-world case (10/10 failures, 2026-06-30). |
| **LLM API returns HTTP 200 with non-JSON/empty body** | Observed 2026-07-02 during `select_targets`: `requests.exceptions.JSONDecodeError: Expecting value: line 1 column 1 (char 0)` after several vision calls. The runner crashed before selection/posting because `api_call()` assumes `resp.json()["choices"][0]["message"]["content"]` always exists. **Fix**: wrap `resp.json()` in try/except, log `api_error` with status/content-type/body prefix, return `None`, and let selection/draft generation skip or retry instead of crashing. |
| Python stdout buffering hides real-time log output | Even with `> runner_output.log 2>&1`, Python buffers stdout by default (~8KB), so log lines may not appear until the buffer fills or the script exits. **Fix**: use `PYTHONUNBUFFERED=1 python auto_reply_runner.py ... > runner_output.log 2>&1` or `python -u auto_reply_runner.py ... > runner_output.log 2>&1` for real-time log visibility. |
| Foreground `timeout=600` kills shell but orphans Python subprocess | Running `python auto_reply_runner.py --window-start 00:00 --window-end 23:59` in a normal foreground shell with a tool timeout can kill the shell after 10m and leave confusing child-process state. Hermes `background=True` can also lose long sleepers when the parent session ends. **Fix**: use `launch_auto_reply_runner.ps1` for cron windows >1h, then manage the detached PID recorded in `runner.pid`. |
| Browser tab closed mid-cycle (`no such window: target window already closed`) | The Edge tab was closed or navigated away while the script was processing the publish queue. The script catches `WebDriverException` and logs the error, then enters the between-reply wait and continues to the **next** cycle (not the next draft in the current queue). **Consequence**: remaining drafts in the current publish queue (FabrizioRomano, etc.) are abandoned — the re-scan loses them. The accelerator window may also be re-randomized on recovery, producing a second `active_window_selected` event. **Fix**: (a) ensure no other process or tab management closes the Edge tab during the run; (b) if recovery is needed, use `publish_remaining.py` with the saved `drafts.json` from the interrupted cycle before the exception. |
| `replyPhotoEnabled: true` but all drafts returned `attachPhoto: false` | The reply model (e.g. deepseek-v4-flash) consistently decides against attaching selfies for sports, celebrity, news, and pop culture posts — the expected behavior per the prompt ("Set attachPhoto to true only when a casual selfie would naturally enhance the reply"). **This is not a bug**. If you want more photo attachment, adjust the LLM system prompt in `auto_reply_runner.py` to bias toward `attachPhoto: true` (e.g. "Set attachPhoto to true more freely for casual or lifestyle posts"). The photo directory had 28+ images available during this run — the model chose text-only each time. |
| **Hermes `process kill` does NOT kill the Python subprocess** | Calling `process(action='kill')` on a background Hermes process only kills the shell wrapper, NOT the child Python process. The Python subprocess becomes orphaned (PPID=1) and continues running, operating Edge browser (causing unexpected page navigation). **Fix**: always verify with `ps aux | grep python` after killing, and use `kill -9 <PID>` directly on the orphaned Python process. Observed 2026-07-01 — two orphaned Python processes (PIDs 1028, 1332) from manual test runs continued operating Edge after `process kill`. |
| **`cronjob remove` does NOT stop an already-running job** | Removing a cron job with `cronjob(action='remove', job_id=...)` only deletes the schedule entry — the running agent session spawned by that job continues executing, and any Python subprocesses it launched (Selenium, msedgedriver) keep operating the browser and posting replies. **Fix**: after removing the cron job, also: (1) verify no orphaned Python processes — `powershell "Get-Process python*"`, (2) kill all `msedgedriver` processes — `powershell "Get-Process msedgedriver | Stop-Process -Force"`, (3) kill any Edge processes started by the cron job (check `StartTime` around the cron trigger time), (4) verify port 9224 has no more ESTABLISHED connections from automation drivers. Observed 2026-07-01 — removing `xreplyevening1` schedule did not stop the running `evening_single_cycle_runner.py`; msedgedrivers continued posting for several minutes until manually killed. |
| **`evening_single_cycle_runner.py` lacks between-reply pacing** | The evening runner posts all drafts in a tight `for` loop with no `sleep()` or `rand_wait()` between drafts — it calls `navigate_to_tweet → fill_and_post` sequentially for every draft in the batch. This means **all replies post with only a few seconds between them**, ignoring `config.json > publishWaitSeconds.betweenRepliesMin/Max` (which is 1800–2100s). **Impact**: a batch of 3–5 replies all land within ~1 minute, which looks unnatural and may trigger X rate limits. **User-confirmed (2026-07-01)**: the user explicitly complained replies were posting "甚至没有间隔" (without even intervals). **Fix**: add `runner.rand_wait(config['publishWaitSeconds']['betweenRepliesMin'], config['publishWaitSeconds']['betweenRepliesMax'])` between drafts in the publish loop. Until fixed, the evening runner is NOT suitable for normal paced operation — use `auto_reply_runner.py` (which respects between-reply intervals) for automated runs. |
| **`cronjob list` fails with `Cron database corrupted: Unexpected UTF-8 BOM`** | The `jobs.json` file at `~/AppData/Local/hermes/cron/jobs.json` has a UTF-8 BOM prefix (`ef bb bf`). The `cronjob` management tool can't parse it but the **scheduler itself may still run** existing jobs. New jobs created after BOM corruption may never fire. **Diagnosis**: read `jobs.json` directly and check `last_run_at`/`last_status`; examine `output/<job_id>/` for log files. The scheduler reads the file differently than the management tool. **Fix**: strip the BOM by reading with `utf-8-sig` and writing with `utf-8`. See `references/cron-diagnostics.md`. |
| **Vision API `KeyError: 'content'` on some images** | When `visionEnabled: true`, the `describe_image()` function calls the vision model API. Some image requests fail with `Vision API exception: 'content'` — the API returns a response without the expected `choices[0].message.content` field. Causes: (1) image download failed (image_url_to_data_url returns empty string), (2) API returned an error JSON instead of a normal completion, (3) API rate limiting. **Impact**: failed images get empty `visionDescription`, so the reply LLM sees only the raw image URL instead of a description. **Observed**: 6/10 images failed in a single run (2026-07-01). **Mitigation**: the runner continues with remaining images and falls back to alt text or raw URL. No action needed unless all images fail. |
| **`templates/config.json` must match `config.json`** | The example template (`templates/config.json`) should reflect the current production config (`config.json`) — same API base URL, same model names, same API key placeholder. If they diverge, new users copying the template will get a stale config. **Fix**: update `templates/config.json` whenever `config.json` changes (API URL, model names, etc.). Observed 2026-07-01 — template had old `token.fun.tv` URL and `qwen3.6-plus` model while production used `token.sensenova.cn` and `sensenova-6.7-flash-lite`. |
| **Cron 401 but interactive chat works — `LLM_API_KEY` env var mismatch** | Cron jobs read `config.yaml > model.api_key` but do **NOT** inherit the `$LLM_API_KEY` env var. If the env var has a different (valid) key than config.yaml, interactive sessions work while cron jobs fail with 401. **Diagnosis**: compare both keys. **Fix**: update `config.yaml`'s `api_key` to match the env var — use Python `re.sub` since the key is auto-redacted and can't be manually pasted. **Then restart gateway** (`hermes gateway restart`) — the gateway caches config at startup and won't pick up changes until restarted. See `references/cron-auth-failure-workflow.md` §2a. |
| | **Even after updating config.yaml + restarting gateway, requests still get 401** | The gateway's **credential pool** (`auth.json`) may still have a stale named credential (`source: "config:funToken"`) at higher priority that is marked `exhausted` — it blocks the pool from falling through to `model_config` (which reads dynamically from config.yaml). **Fix**: `hermes auth remove <provider> <1-based-index>` to drop the exhausted credential, then `hermes auth reset <provider>` to clear flags. Verify with `cat ~/AppData/Local/hermes/auth.json`. See `references/cron-auth-failure-workflow.md` §0. |

## Scheduling (Time Window)

For daily unattended operation, use `auto_reply_runner.py` with the time-window flags:

```bash
powershell -NoProfile -ExecutionPolicy Bypass -File .\launch_auto_reply_runner.ps1 -WindowStart 02:00 -WindowEnd 12:00
```

For on-demand manual runs (3-5 min intervals), use `manual_reply_runner.py`:

```bash
python manual_reply_runner.py
```

### Time Window Behavior
1. **Waits** until `window-start` if started early
2. **Loops cycles** continuously — each cycle scans the timeline, selects targets via LLM, generates drafts, and posts them
3. **Breaks** when current time >= `window-end` — the script exits cleanly
4. Within each cycle, replies are spaced by `publishWaitSeconds.betweenRepliesMin/Max` from config.json

### Cron Job Setup

Create a single cron job at `window-start` time:

Current active cron: `x-auto-reply-morning`

```
schedule: "0 2 * * *"
name: x-auto-reply-morning
prompt: |
  Run launch_auto_reply_runner.ps1 with -WindowStart 02:00 -WindowEnd 12:00.
  Do not use Hermes background=True; the launcher starts a detached
  Python process and writes runner.pid plus launcher_status.json.
```

**CRITICAL**: The script can run for up to 10 hours (02:00-12:00). Cron should call `launch_auto_reply_runner.ps1` in a short foreground terminal call and then inspect `launcher_status.json`, `runner.pid`, `runner_output.log`, and `runner_error.log`. Do not use Hermes `background=True` for long auto-reply windows.

### Cron Job Diagnostics (when `cronjob list` fails)

If `cronjob` tools return errors like `Cron database corrupted and unrepairable: Unexpected UTF-8 BOM`, the scheduler itself may still be working — this is a file-reading issue in the management tool, not in the scheduler. Follow this offline diagnosis workflow:

1. **Read `jobs.json` directly** — located at `~/AppData/Local/hermes/cron/jobs.json`. The file may have a UTF-8 BOM prefix (`ef bb bf`) that breaks some parsers. Read with `utf-8-sig` encoding or use `read_file` which strips it automatically.
2. **Check `last_run_at` and `last_status`** in the JSON — these show the most recent execution result. A status of `"ok"` means the scheduler IS running jobs despite the tool error.
3. **Check output logs** — look at `~/AppData/Local/hermes/cron/output/<job_id>/` for `.md` log files named by date. Each file documents the full run including scan candidates, posts, failures.
4. **Verify new jobs** — a job created after the BOM was introduced may never fire because the scheduler can't parse the file to discover new entries. Existing jobs registered before BOM corruption continue to run normally.
5. **To check if process is running** — use `process(action='list')`. Hermes background processes for cron jobs show as active sessions.
6. **Verify Edge CDP is alive** — restart Edge with `--remote-debugging-port=9224` if needed.

**BOM Fix** (recovery steps — requires write access to `jobs.json`):
- Strip the BOM bytes from `jobs.json`: read with `utf-8-sig`, write with `utf-8` (no BOM).
- After fixing, `cronjob list` should work again and newly created jobs will fire on schedule.
- On Windows, `write_file` may re-add BOM to this specific file — verify with `xxd -l 3 <path>` after writing. If BOM persists, delete the file first then recreate. See `references/cron-diagnostics.md` for detailed recovery steps.

### Config-Driven Wait Times

**⚠️ Verification rule**: Config values in `config.json` are the *declared* values, but the *actual runtime values* depend on how the Python code reads them (`config.get("betweenRepliesMax", 2700)` means code fallback may differ from config). **Always verify by reading the source code** — `grep` for the key in `auto_reply_runner.py` to confirm which value the running script actually uses. The user explicitly requires source-code verification over config-file trust.

All pacing comes from `config.json` > `publishWaitSeconds`. **All values are in seconds:**

| Key | Default | Purpose |
|-----|---------|---------|
| `afterNavigationMin/Max` | 4–9s | Wait after opening a tweet page |
| `beforeSubmitMin/Max` | 8–18s | Wait after filling draft, before clicking submit |
| `betweenRepliesMin/Max` | 1800–2100 (30–35m) | Wait between posting one reply and the next |

**⚠️ Trap**: `betweenRepliesMin: 30` = 30 **seconds**, not 30 minutes. Set `1800` for 30 min, `2700` for 45 min.

## Testing the Script

To test the script runs correctly (without actually posting), use a narrow time window that has already passed:

```bash
python -u auto_reply_runner.py --window-start 02:00 --window-end 12:00
```

If current time is past 12:00, the script will exit immediately with "Past outer window end" — confirming the script loads config and connects properly without posting anything.

To test with an active window (will actually post replies), extend the window-end past current time:

```bash
python -u auto_reply_runner.py --window-start 02:00 --window-end 14:00
```

**⚠️ Warning**: This will actually post replies. Only use for testing if you want to verify the full pipeline works.

## Resources

- `scripts/x-page-automation.js`: page-context helper to inject through CDP Runtime.evaluate after opening X. Returns element coordinates for CDP clicks rather than executing JS clicks.
- `scripts/launch_auto_reply_runner.ps1`: durable Windows launcher for cron-triggered long-running runner processes. Starts `auto_reply_runner.py` with `Start-Process`, writes `runner.pid` and `launcher_status.json`, and redirects logs to `runner_output.log` / `runner_error.log`.
- `scripts/auto_reply_runner.py`: full autonomous workflow runner. Connects to Edge via Selenium CDP, then loops cycles within a configurable time window. Supports `--window-start HH:MM`, `--window-end HH:MM`, and `--dry-run`. When `visionEnabled: true` in config, calls `visionModel` API to describe tweet images before generating replies. Saves `drafts.json` to `scripts/` before each publish loop so interrupted runs can be resumed. Replies spaced **30-45 min**. Cron should run it through `launch_auto_reply_runner.ps1`.
- `scripts/manual_reply_runner.py`: same workflow but with **3-5 min** between replies and a default window of 00:00-23:59. For on-demand runs when the user asks. Run with: `python manual_reply_runner.py`
- `scripts/run_publish.py`: lightweight publisher. Reads `drafts.json` and posts using CDP clicks. Use after `auto_reply_runner` was killed mid-cycle but `drafts.json` was already saved.
- `scripts/publish_remaining.py`: resume after an interrupted run — opens each tweet URL, extracts fresh context via LLM, and posts.
- `scripts/scan_and_save.py`: standalone scanner. Connects to Edge CDP, injects the page script, scans candidates, and saves them to `candidates.json`.
- `scripts/run_scan.py`: scan-only workflow step.
- `scripts/run_selection.py`: selection-only workflow step (reads candidates, calls LLM, writes selected targets).
- `references/llm-prompts.md`: prompt templates for target selection, optional image description, and reply generation.
- `references/observed-behavior.md`: real-world runtime observations from full window runs (cycle counts, timing, draft examples, pitfalls encountered).
- `references/submit-failure-diagnosis.md`: root cause analysis and troubleshooting steps for systematic `clicked-unconfirmed` submit failures (case study from 2026-06-30, 10/10 failures).
- `references/cron-diagnostics.md`: Hermes cron job troubleshooting — offline diagnosis when `cronjob list` is broken, BOM recovery procedure, and verifying job execution via raw `jobs.json` and output logs.
- `references/short-window-cron-run-2026-07-02.md`: Short-window cron run notes covering active-window reporting, `process wait` clamp behavior, drafts/photo reporting, and orphan-process verification after exit.
- `references/short-window-boundary-kill-2026-07-02-evening.md`: Evening short-window example where a 17:40-18:00 run posted 2/3 selected drafts, uploaded one photo, then required a clean boundary kill because the next accelerated sleep would cross `window-end`.
- `references/short-window-boundary-kill-2026-07-03-evening.md`: Evening short-window example where a 17:40-18:00 run posted 2/4 selected drafts, then entered accelerated sleep after 17:59:47; it was killed after the boundary, orphan processes were checked, and an unreached photo draft was reported as upload `N/A / not attempted`.
- `references/short-window-boundary-kill-2026-07-05-evening.md`: Evening short-window example where the full 17:40-18:00 window was the active window; the runner posted 2/6 selected drafts, then entered a 678s accelerated sleep after 17:56:15. It was killed at/after 18:00 and verified clean with no lingering `auto_reply_runner.py`, `msedgedriver`, or Python automation process. All drafts had `attachPhoto: false`, so photo upload was `N/A / not attempted`.
- `references/short-window-boundary-kill-2026-07-06-evening.md`: Evening short-window example where the full 17:40-18:00 window was active; the runner scanned 12 tweets, selected 6, posted 2 with toast confirmation, then entered an 804s accelerated sleep at 17:58:50. It was killed exactly at 18:00 and verified clean with no lingering automation processes. All drafts had `attachPhoto: false`, so photo upload was `N/A / not attempted`.
- `references/short-window-boundary-kill-2026-07-08-evening.md`: Evening short-window example where the full 17:40-18:00 window was active; the runner scanned 12 tweets, selected 5, posted 2 with toast confirmation, then entered a 777s accelerated sleep at 17:59:12. It was killed after 18:00 and verified clean. One unreached draft had `attachPhoto: true`, so its photo upload was `not attempted / N/A`, not a failure.
- `references/cron-auth-failure-workflow.md`: Auth failure diagnosis (401 errors), credential pool exhausted-credential cleanup, lingering process cleanup after cron job removal, and full orphan-kill workflow.

## Edge startup note

Before running the workflow, ensure Edge is started with CDP:
1. Kill any existing `msedge.exe` processes using PowerShell: `Get-Process msedge* | Stop-Process -Force`
2. Launch Edge with `--remote-debugging-port=9224`
3. Open `https://x.com/home` and verify you're logged in
