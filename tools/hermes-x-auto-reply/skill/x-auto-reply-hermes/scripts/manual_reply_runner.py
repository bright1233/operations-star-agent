"""
x-auto-reply-hermes: manual on-demand workflow runner.
Same core logic as auto_reply_runner but with 3-5min reply intervals.
Window defaults to 00:00-23:59 so it always runs when called.
Run: python manual_reply_runner.py [--dry-run]
"""

import json, sys, os, time, random, requests, argparse
from selenium import webdriver
from selenium.webdriver.edge.options import Options

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(SKILL_DIR, "scripts")
CONFIG_PATH = os.path.join(SKILL_DIR, "config.json")
SCRIPT_PATH = os.path.join(SKILL_DIR, "scripts", "x-page-automation.js")
PROMPTS_PATH = os.path.join(SKILL_DIR, "references", "llm-prompts.md")

with open(CONFIG_PATH) as f:
    config = json.load(f)
with open(SCRIPT_PATH, encoding="utf-8") as f:
    PAGE_SCRIPT = f.read()
with open(PROMPTS_PATH) as f:
    prompts = f.read()

API_BASE = config["apiBaseUrl"].rstrip("/")
API_KEY = config["apiKey"]
REPLY_MODEL = config["replyModel"]
MAX_TOKENS = config.get("maxTokens", 2000)
REPLY_LANG = config.get("replyLanguage", "English reply with Chinese translation")
CUSTOM_PROMPT = config.get("customPrompt", "")
AUTO_SCAN_SCROLLS = config.get("autoScanScrolls", 5)
CANDIDATE_LIMIT = config.get("candidateLimit", 10)
WS = config.get("publishWaitSeconds", {})
VISION_ENABLED = config.get("visionEnabled", False)
VISION_MODEL = config.get("visionModel", REPLY_MODEL)
# Manual mode: 3-5 min between replies (instead of config's 30-45 min)
WS["betweenRepliesMin"] = 180
WS["betweenRepliesMax"] = 300

DEFAULT_STYLE = "Write one short reply in natural American English. Sound like a real person typing quickly on her phone. Lowercase is fine, sentence fragments are fine, and small imperfections are fine. Keep it warm, lightly playful, and easy to reply to. Avoid generic compliments and AI assistant tone."

HEADERS = {
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json"
}

def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

def sanitize_reply_text(text):
    return "".join(ch for ch in str(text or "") if (ch in "\n\t" or (32 <= ord(ch) <= 0xFFFF))).strip()

def rand_wait(a, b):
    t = random.randint(a, b)
    log(f"  Waiting {t}s...")
    time.sleep(t)

def api_call(system, user, model=None):
    m = model or REPLY_MODEL
    payload = {
        "model": m,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user}
        ],
        "max_tokens": MAX_TOKENS,
        "temperature": 0.7
    }
    resp = requests.post(f"{API_BASE}/chat/completions", headers=HEADERS, json=payload, timeout=60)
    if resp.status_code != 200:
        log(f"API error {resp.status_code}: {resp.text[:200]}")
        return None
    return resp.json()["choices"][0]["message"]["content"]

def describe_image(image_url, alt_text=""):
    """Call vision model to describe an image. Returns a one-sentence description."""
    if not image_url:
        return ""
    log(f"  Describing image via {VISION_MODEL}...")
    payload = {
        "model": VISION_MODEL,
        "messages": [
            {"role": "system", "content": "Describe this image in one short sentence in American English. Focus on what is shown, the mood, and visible text. Be factual and concise."},
            {"role": "user", "content": [
                {"type": "text", "text": f"Alt text: {alt_text}. Describe this image briefly."},
                {"type": "image_url", "image_url": {"url": image_url}}
            ]}
        ],
        "max_tokens": 500,
        "temperature": 0.3
    }
    try:
        resp = requests.post(f"{API_BASE}/chat/completions", headers=HEADERS, json=payload, timeout=30)
        if resp.status_code != 200:
            log(f"  Vision API error {resp.status_code}")
            return ""
        desc = resp.json()["choices"][0]["message"]["content"].strip()
        log(f"  Image description: {desc[:80]}")
        return desc
    except Exception as e:
        log(f"  Vision API exception: {e}")
        return ""

def parse_prompts():
    sel_sys, sel_user_tpl, rep_sys, rep_user_tpl = "", "", "", ""
    ts = prompts.split("## Target Selection")[1].split("##")[0] if "## Target Selection" in prompts else ""
    if "System:\n\n```text\n" in ts:
        a = ts.split("System:\n\n```text\n")[1]
        sel_sys = a[:a.find("```")].strip()
    if "User:\n\n```text\n" in ts:
        a = ts.split("User:\n\n```text\n")[1]
        sel_user_tpl = a[:a.find("```")].strip()
    rg = prompts.split("## Reply Generation")[1].split("##")[0] if "## Reply Generation" in prompts else ""
    if "System:\n\n```text\n" in rg:
        a = rg.split("System:\n\n```text\n")[1]
        rep_sys = a[:a.find("```")].strip()
    if "User:\n\n```text\n" in rg:
        a = rg.split("User:\n\n```text\n")[1]
        rep_user_tpl = a[:a.find("```")].strip()
    return sel_sys, sel_user_tpl, rep_sys, rep_user_tpl

def connect_browser():
    options = Options()
    options.add_experimental_option("debuggerAddress", "127.0.0.1:9224")
    return webdriver.Edge(options=options)

def inject_script(driver):
    r = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression": PAGE_SCRIPT,
        "returnByValue": True
    })
    return r.get("result", {}).get("value")

def scan_candidates(driver):
    r = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression": f"(async () => {{ const r = await window.__xHermesAutoReply.scanCandidates({{ maxScrolls: {AUTO_SCAN_SCROLLS}, candidateLimit: {CANDIDATE_LIMIT} }}); return JSON.stringify(r); }})()",
        "awaitPromise": True, "returnByValue": True, "timeout": 60000
    })
    if "exceptionDetails" in r:
        log(f"Scan error: {json.dumps(r['exceptionDetails'])[:300]}")
        return []
    raw = r.get("result", {}).get("value", "{}")
    data = json.loads(raw) if isinstance(raw, str) else raw
    log(f"Scanned {data.get('total',0)} tweets, got {len(data.get('candidates',[]))} candidates")
    return data.get("candidates", [])

def select_targets(candidates, sel_sys, sel_user_tpl):
    blocks = []
    for i, t in enumerate(candidates, 1):
        img_desc = t.get('imageAltText', '') or ''
        if not img_desc and t.get('firstImageUrl', ''):
            img_desc = "Image available (no alt text)"
        if not img_desc:
            img_desc = "No image."
        blocks.append(f"#{i}\nid: {t['id']}\nauthor: {t.get('authorName','')} {t.get('authorHandle','')}\n"
                      f"text: {(t.get('text','') or '')[:280]}\nimage_description: {img_desc}\n"
                      f"stats: replies={t.get('replyCount',0)}, reposts={t.get('repostCount',0)}, "
                      f"likes={t.get('likeCount',0)}, views={t.get('viewCount',0)}\n"
                      f"local_interest_score: {t.get('maleInterestScore', 0)}\n"
                      f"local_interest_reasons: {', '.join(t.get('maleInterestReasons',[]) or [])}")
    content = api_call(sel_sys, sel_user_tpl.replace("{candidate_blocks}", "\n\n".join(blocks)))
    if not content:
        return []
    js, je = content.find("{"), content.rfind("}")
    if js < 0 or je < 0:
        return []
    try:
        sel = json.loads(content[js:je+1])
    except:
        return []
    selected_ids = [t["id"] for t in sel.get("targets", []) if t.get("shouldReply")]
    selected = [c for c in candidates if str(c.get("id","")) in selected_ids]
    log(f"Selected {len(selected)} targets")
    return selected

def generate_drafts(selected, rep_sys, rep_user_tpl):
    drafts = []
    for t in selected:
        media = "No media."
        if t.get('hasVideo'):
            media = "Video available."
        elif t.get('hasGif'):
            media = "GIF available."
        elif t.get('imageCount', 0) > 0:
            img_url = t.get('firstImageUrl', '')
            alt = t.get('imageAltText', '') or ''
            if VISION_ENABLED and img_url:
                vision_desc = describe_image(img_url, alt)
                if vision_desc:
                    media = f"Image description: {vision_desc}"
                else:
                    media = f"Image available: {img_url[:60]} Alt: {alt}" if alt else f"Image available: {img_url[:60]}"
            else:
                media = f"Image available: {img_url[:60]}"
                if alt:
                    media += f" Alt: {alt}"

        user = rep_user_tpl.replace("{replyLanguage}", REPLY_LANG)\
                           .replace("{customPrompt or defaultStyle}", CUSTOM_PROMPT or DEFAULT_STYLE)\
                           .replace("{authorName}", t.get('authorName', ''))\
                           .replace("{authorHandle}", t.get('authorHandle', ''))\
                           .replace("{text}", (t.get('text','') or '')[:280])\
                           .replace("{mediaContext}", media)\
                           .replace("{replyCount}", str(t.get('replyCount', 0)))\
                           .replace("{repostCount}", str(t.get('repostCount', 0)))\
                           .replace("{likeCount}", str(t.get('likeCount', 0)))

        log(f"Generating reply for [{t['id']}] {t.get('authorName','')}")
        content = api_call(rep_sys, user)
        if not content:
            continue
        js, je = content.find("{"), content.rfind("}")
        if js >= 0 and je > js:
            try:
                rd = json.loads(content[js:je+1])
                handle = (t.get('authorHandle', '') or '').lstrip('@')
                english = sanitize_reply_text(rd.get("english", ""))
                chinese = sanitize_reply_text(rd.get("chinese", ""))
                drafts.append({
                    "id": t["id"],
                    "url": t.get("tweetUrl", f"https://x.com/i/status/{t['id']}"),
                    "authorName": t.get("authorName", ""),
                    "authorHandle": handle,
                    "english": english,
                    "chinese": chinese
                })
                log(f"  Draft: {english[:60]}")
            except:
                log(f"  JSON parse failed for reply")
    return drafts

def cdp_click(driver, x, y):
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type":"mouseMoved","x":x,"y":y,"button":"none"})
    time.sleep(random.uniform(0.08, 0.18))
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type":"mousePressed","x":x,"y":y,"button":"left","clickCount":1})
    time.sleep(random.uniform(0.08, 0.18))
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type":"mouseReleased","x":x,"y":y,"button":"left","clickCount":1})

def click_coords(info):
    return info.get("x", info.get("centerX")), info.get("y", info.get("centerY"))

def get_reply_state(driver, tweet_id):
    result = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression": f"window.__xHermesAutoReply.getReplyState('{tweet_id}')",
        "returnByValue": True
    })
    return result.get("result", {}).get("value", {})

def navigate_to_tweet(driver, url):
    log(f"  Navigating to tweet")
    driver.get(url)
    rand_wait(WS.get("afterNavigationMin", 4), WS.get("afterNavigationMax", 9))
    inject_script(driver)

def fill_and_post(driver, tweet_id, draft_text):
    """Fill reply composer and submit. Returns True only if toast or composer-close confirms success."""
    text = sanitize_reply_text(draft_text)
    if not text:
        return False

    # Click reply button
    btn_r = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression": f"window.__xHermesAutoReply.getReplyButtonInfo('{tweet_id}')",
        "awaitPromise": True,
        "returnByValue": True,
        "timeout": 20000
    })
    btn = btn_r.get("result", {}).get("value", {})
    if "error" in (btn or {}):
        log(f"  Reply button error: {btn['error']}")
        return False
    if btn.get("alreadyOpen") and btn.get("reason") != "verified-reply-composer-open":
        log("  Reply composer was not verified; refusing to fill draft.")
        return False
    if not btn.get("alreadyOpen"):
        x, y = click_coords(btn)
        log(f"  CDP-click reply at ({x}, {y})")
        cdp_click(driver, x, y)

    # Fill draft
    rand_wait(2, 4)
    state = get_reply_state(driver, tweet_id)
    if not state.get("verifiedReplyComposer"):
        log(f"  Reply composer state invalid before fill: {state}")
        return False
    fill_js = f"(async () => {{ try {{ const r = await window.__xHermesAutoReply.fillReplyDraft({{ tweetId: '{tweet_id}', draftText: {json.dumps(text)} }}); return JSON.stringify(r); }} catch(e) {{ return JSON.stringify({{error: e.message}}); }} }})()"
    fr = driver.execute_cdp_cmd("Runtime.evaluate", {"expression": fill_js, "awaitPromise": True, "returnByValue": True, "timeout": 30000})
    fill_raw = json.loads((fr.get("result",{})).get("value","{}"))
    if "error" in (fill_raw or {}):
        log(f"  fill error: {fill_raw['error']}")
        return False
    log(f"  Draft filled")

    rand_wait(WS.get("beforeSubmitMin", 8), WS.get("beforeSubmitMax", 18))

    # Verify composer
    state = get_reply_state(driver, tweet_id)
    if not state.get("verifiedReplyComposer"):
        log(f"  Reply composer state invalid before submit: {state}")
        return False
    vr = driver.execute_cdp_cmd("Runtime.evaluate", {"expression":f"window.__xHermesAutoReply.getComposerText('{tweet_id}')","returnByValue":True})
    actual = vr.get("result",{}).get("value","")
    if text[:20] not in actual:
        log(f"  Draft mismatch! Expected '{text[:30]}' got '{actual[:30]}'")
        return False

    # Click submit
    sub = {}
    for attempt in range(1, 4):
        sub_r = driver.execute_cdp_cmd("Runtime.evaluate", {"expression":f"window.__xHermesAutoReply.getSubmitButtonInfo('{tweet_id}')","returnByValue":True})
        sub = sub_r.get("result",{}).get("value",{})
        if "error" not in (sub or {}):
            break
        log(f"  Submit button query failed (attempt {attempt}/3): {sub['error']}")
        time.sleep(1.0)
    if "error" in (sub or {}):
        log(f"  Submit button error: {sub['error']}")
        return False
    x, y = click_coords(sub)
    log(f"  CDP-click submit at ({x}, {y})")
    cdp_click(driver, x, y)

    # Wait for confirmation — CHECK result before returning
    cf = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression":f"(async () => {{ const r = await window.__xHermesAutoReply.waitForPostConfirmation(15000, '{tweet_id}'); return JSON.stringify(r); }})()",
        "awaitPromise": True, "returnByValue": True, "timeout": 20000
    })
    cfr = json.loads(cf.get("result",{}).get("value","{}"))
    confirmed = cfr.get("confirmed", "none")
    if confirmed in ("toast", "composer-closed"):
        log(f"  Published! ({confirmed})")
        return True
    else:
        log(f"  ⚠️ No confirmation ({confirmed}). Post may NOT have gone through.")
        return False

def run_cycle(driver, sel_sys, sel_user_tpl, rep_sys, rep_user_tpl):
    driver.get("https://x.com/home")
    rand_wait(3, 6)
    inject_script(driver)

    log("Step 1: Scanning timeline...")
    candidates = scan_candidates(driver)
    if not candidates:
        log("No candidates found, skipping cycle.")
        return 0, 0

    log("Step 2: Selecting targets via LLM...")
    selected = select_targets(candidates, sel_sys, sel_user_tpl)
    if not selected:
        log("No targets selected, skipping cycle.")
        return 0, 0

    log("Step 3: Generating reply drafts...")
    drafts = generate_drafts(selected, rep_sys, rep_user_tpl)
    if not drafts:
        log("No drafts generated, skipping cycle.")
        return 0, 0

    drafts_path = os.path.join(SCRIPTS_DIR, "drafts.json")
    with open(drafts_path, "w") as f:
        json.dump(drafts, f, ensure_ascii=False, indent=2)
    log(f"Saved {len(drafts)} drafts to {drafts_path}")

    log("Step 4: Publishing...")
    success = 0
    for i, d in enumerate(drafts):
        try:
            navigate_to_tweet(driver, d['url'])
            ok = fill_and_post(driver, d['id'], d['english'])
            if ok:
                success += 1
                log(f"  ✓ [{i+1}/{len(drafts)}] Posted to @{d['authorHandle']}")
            else:
                log(f"  ✗ [{i+1}/{len(drafts)}] Failed @{d['authorHandle']}")
        except Exception as e:
            log(f"  ✗ Exception on @{d['authorHandle']}: {e}")
        if i < len(drafts) - 1:
            rand_wait(WS.get("betweenRepliesMin", 1800), WS.get("betweenRepliesMax", 2700))
    return success, len(drafts)

def main():
    parser = argparse.ArgumentParser(description="x-auto-reply-hermes runner")
    parser.add_argument("--dry-run", action="store_true", help="Scan + generate only, no posting")
    parser.add_argument("--window-start", default="00:00", help="Start time HH:MM (default 00:00)")
    parser.add_argument("--window-end", default="23:59", help="End time HH:MM (default 23:59)")
    args = parser.parse_args()

    # Parse time window
    try:
        ws_h, ws_m = (int(x) for x in args.window_start.split(":"))
        we_h, we_m = (int(x) for x in args.window_end.split(":"))
        window_start_min, window_end_min = ws_h*60+ws_m, we_h*60+we_m
    except:
        log("ERROR: Invalid time format. Use HH:MM"); sys.exit(1)
    if window_end_min <= window_start_min:
        log("ERROR: window-end must be after window-start"); sys.exit(1)

    sel_sys, sel_user_tpl, rep_sys, rep_user_tpl = parse_prompts()
    if not all([sel_sys, sel_user_tpl, rep_sys, rep_user_tpl]):
        log("ERROR: Could not parse prompts"); sys.exit(1)

    log(f"Starting window {args.window_start}-{args.window_end} (dry_run={args.dry_run})")
    driver = connect_browser()
    total_posted = total_targeted = cycle = 0

    try:
        while True:
            now = time.localtime()
            now_min = now.tm_hour*60 + now.tm_min
            if now_min < window_start_min:
                log(f"  Before window, waiting {window_start_min - now_min} min")
                time.sleep((window_start_min - now_min) * 60)
                continue
            if now_min >= window_end_min:
                log(f"  Past window end ({args.window_end}), stopping.")
                break

            cycle += 1
            log(f"\n{'='*60}\nCYCLE {cycle}  {time.strftime('%H:%M')}  Window {args.window_start}-{args.window_end}\n{'='*60}")

            if args.dry_run:
                driver.get("https://x.com/home"); rand_wait(3,6); inject_script(driver)
                candidates = scan_candidates(driver)
                if candidates:
                    selected = select_targets(candidates, sel_sys, sel_user_tpl)
                    if selected:
                        drafts = generate_drafts(selected, rep_sys, rep_user_tpl)
                        total_targeted += len(drafts)
            else:
                posted, targeted = run_cycle(driver, sel_sys, sel_user_tpl, rep_sys, rep_user_tpl)
                total_posted += posted; total_targeted += targeted
    finally:
        driver.quit()

    log(f"\n{'='*60}\n{'DRY-RUN' if args.dry_run else 'COMPLETE'} after {cycle} cycle(s): posted {total_posted}/{total_targeted}\n{'='*60}")

if __name__ == "__main__":
    main()
