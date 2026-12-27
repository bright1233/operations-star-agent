"""Post approved reply drafts to X via Edge CDP."""
import json, sys, time, random
from selenium import webdriver
from selenium.webdriver.edge.options import Options

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

EDGE_PORT = 9224
SCRIPT_PATH = r"C:\Users\tangyk\AppData\Local\hermes\skills\x-auto-reply-hermes\scripts\x-page-automation.js"
DRAFTS_PATH = r"C:\Users\tangyk\AppData\Local\hermes\skills\x-auto-reply-hermes\scripts\drafts.json"
CONFIG_PATH = r"C:\Users\tangyk\AppData\Local\hermes\skills\x-auto-reply-hermes\config.json"

with open(SCRIPT_PATH, encoding="utf-8") as f:
    PAGE_SCRIPT = f.read()

with open(DRAFTS_PATH) as f:
    drafts = json.load(f)

with open(CONFIG_PATH) as f:
    config = json.load(f)

ws = config.get("publishWaitSeconds", {})
nav_min = ws.get("afterNavigationMin", 4)
nav_max = ws.get("afterNavigationMax", 9)
pre_min = ws.get("beforeSubmitMin", 8)
pre_max = ws.get("beforeSubmitMax", 18)
gap_min = ws.get("betweenRepliesMin", 45)
gap_max = ws.get("betweenRepliesMax", 120)

def rand_wait(a, b):
    t = random.randint(a, b)
    print(f"  Waiting {t}s...")
    time.sleep(t)

def inject_script(driver):
    result = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression": PAGE_SCRIPT,
        "returnByValue": True
    })
    return result.get("result", {}).get("value")

def navigate_to_tweet(driver, url):
    print(f"  Navigating to: {url[:80]}")
    driver.get(url)
    rand_wait(nav_min, nav_max)
    # Re-inject script after navigation
    ok = inject_script(driver)
    print(f"  Script re-injected: {ok}")

def click_coords(info):
    return info.get("x", info.get("centerX")), info.get("y", info.get("centerY"))

def cdp_click(driver, x, y):
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
        "type": "mouseMoved", "x": x, "y": y,
        "button": "none"
    })
    time.sleep(random.uniform(0.08, 0.18))
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
        "type": "mousePressed", "x": x, "y": y,
        "button": "left", "clickCount": 1
    })
    time.sleep(random.uniform(0.08, 0.18))
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
        "type": "mouseReleased", "x": x, "y": y,
        "button": "left", "clickCount": 1
    })

def sanitize_reply_text(text):
    return "".join(ch for ch in str(text or "") if (ch in "\n\t" or (32 <= ord(ch) <= 0xFFFF))).strip()

def get_reply_state(driver, tweet_id):
    result = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression": f"window.__xHermesAutoReply.getReplyState('{tweet_id}')",
        "returnByValue": True
    })
    return result.get("result", {}).get("value", {})

def submit_with_retries(driver, tweet_id):
    for submit_attempt in range(1, 4):
        state = get_reply_state(driver, tweet_id)
        if not state.get("verifiedReplyComposer"):
            print(f"  Reply composer state invalid before submit retry: {state}")
            return False

        sub_result = driver.execute_cdp_cmd("Runtime.evaluate", {
            "expression": f"window.__xHermesAutoReply.getSubmitButtonInfo('{tweet_id}')",
            "returnByValue": True
        })
        sub_info = sub_result.get("result", {}).get("value", {})
        if "error" in (sub_info or {}):
            print(f"  Submit button query failed (attempt {submit_attempt}/3): {sub_info['error']}")
            time.sleep(1.0)
            continue

        x, y = click_coords(sub_info)
        print(f"  CDP-clicking submit button at ({x}, {y}) attempt {submit_attempt}/3")
        cdp_click(driver, x, y)

        confirm_js = f"""(async () => {{ const r = await window.__xHermesAutoReply.waitForPostConfirmation(15000, '{tweet_id}'); return JSON.stringify(r); }})()"""
        raw_sub = driver.execute_cdp_cmd("Runtime.evaluate", {
            "expression": confirm_js,
            "awaitPromise": True,
            "returnByValue": True,
            "timeout": 20000
        })
        sub_val = raw_sub.get("result", {}).get("value", "{}")
        sub_result = json.loads(sub_val) if isinstance(sub_val, str) else sub_val
        confirmed = sub_result.get("confirmed", "none")
        if confirmed in ("toast", "composer-closed"):
            print(f"  Published! Confirmed: {confirmed}")
            return True
        print(f"  No confirmation ({confirmed}) after submit attempt {submit_attempt}/3.")
        time.sleep(2.0)

    print("  Submit failed after 3 attempts.")
    return False

def fill_and_post(driver, tweet_id, draft_text):
    """Fill reply composer and submit. Returns True only if X confirms success."""
    text = sanitize_reply_text(draft_text)
    if not text:
        print("  ERROR: empty draft")
        return False

    btn_result = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression": f"window.__xHermesAutoReply.getReplyButtonInfo('{tweet_id}')",
        "awaitPromise": True,
        "returnByValue": True,
        "timeout": 20000
    })
    btn_info = btn_result.get("result", {}).get("value", {})
    if "error" in (btn_info or {}):
        print(f"  Reply button error: {btn_info['error']}")
        return False
    if btn_info.get("alreadyOpen") and btn_info.get("reason") != "verified-reply-composer-open":
        print("  Reply composer was not verified; refusing to fill draft.")
        return False
    if not btn_info.get("alreadyOpen"):
        x, y = click_coords(btn_info)
        print(f"  CDP-clicking reply button at ({x}, {y})")
        cdp_click(driver, x, y)
        rand_wait(2, 4)

    fill_js = f"""
(async () => {{
  try {{
    const r = await window.__xHermesAutoReply.fillReplyDraft({{
      tweetId: "{tweet_id}",
      draftText: {json.dumps(text)}
    }});
    return JSON.stringify(r);
  }} catch(e) {{
    return JSON.stringify({{error: e.message}});
  }}
}})()
"""
    result = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression": fill_js,
        "awaitPromise": True,
        "returnByValue": True,
        "timeout": 30000
    })

    if "exceptionDetails" in result:
        print(f"  ERROR filling draft: {json.dumps(result['exceptionDetails'])[:300]}")
        return False

    raw = result.get("result", {}).get("value", "{}")
    fill_result = json.loads(raw) if isinstance(raw, str) else raw
    if "error" in fill_result:
        print(f"  fillReplyDraft error: {fill_result['error']}")
        return False
    print(f"  Draft filled: {fill_result.get('text','')[:60]}")

    # Wait before submit
    rand_wait(pre_min, pre_max)

    # Verify composer text
    state_js = f"window.__xHermesAutoReply.getReplyState('{tweet_id}')"
    state_result = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression": state_js,
        "returnByValue": True
    })
    state = state_result.get("result", {}).get("value", {})
    if not state.get("verifiedReplyComposer"):
        print(f"  ERROR: active composer is not a verified reply composer: {state}")
        return False

    verify_js = f"window.__xHermesAutoReply.getComposerText('{tweet_id}')"
    verify_result = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression": verify_js,
        "returnByValue": True
    })
    actual_text = verify_result.get("result", {}).get("value", "")
    print(f"  Composer text: '{actual_text[:60]}'")

    # Check if draft text is in composer (allow partial match due to X's formatting)
    if text[:20] not in actual_text:
        print(f"  WARNING: Draft mismatch! Expected '{text[:30]}' not in composer")
        return False

    # Click submit via CDP Input.dispatchMouseEvent (NOT JS click — X.com blocks synthetic JS clicks)
    return submit_with_retries(driver, tweet_id)

    sub_info_js = f"window.__xHermesAutoReply.getSubmitButtonInfo('{tweet_id}')"
    sub_info = {}
    for attempt in range(1, 4):
        sub_result = driver.execute_cdp_cmd("Runtime.evaluate", {
            "expression": sub_info_js,
            "returnByValue": True
        })
        sub_info = sub_result.get("result", {}).get("value", {})
        if "error" not in (sub_info or {}):
            break
        print(f"  Submit button query failed (attempt {attempt}/3): {sub_info['error']}")
        time.sleep(1.0)
    if "error" in (sub_info or {}):
        print(f"  Submit button error: {sub_info['error']}")
        return False
    x, y = click_coords(sub_info)
    print(f"  CDP-clicking submit button at ({x}, {y})")
    cdp_click(driver, x, y)

    # Wait for confirmation
    confirm_js = f"""(async () => {{ const r = await window.__xHermesAutoReply.waitForPostConfirmation(15000, '{tweet_id}'); return JSON.stringify(r); }})()"""
    raw_sub = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression": confirm_js,
        "awaitPromise": True,
        "returnByValue": True,
        "timeout": 20000
    })
    sub_val = raw_sub.get("result", {}).get("value", "{}")
    sub_result = json.loads(sub_val) if isinstance(sub_val, str) else sub_val
    confirmed = sub_result.get("confirmed", "none")
    if confirmed in ("toast", "composer-closed"):
        print(f"  Published! Confirmed: {confirmed}")
        return True
    print(f"  No confirmation ({confirmed}). Reply may NOT have gone through.")
    return False

# ----- MAIN -----
print("Connecting to Edge via Selenium CDP...")
options = Options()
options.add_experimental_option("debuggerAddress", "127.0.0.1:9224")
driver = webdriver.Edge(options=options)
print("Connected.\n")

success_count = 0
for i, d in enumerate(drafts):
    print(f"\n{'='*60}")
    print(f"Reply #{i+1}/{len(drafts)}: [{d['id']}] {d['authorName']} @{d['authorHandle']}")
    print(f"Text: {d['english']}")
    print(f"{'='*60}")

    try:
        navigate_to_tweet(driver, d['url'])
        ok = fill_and_post(driver, d['id'], d['english'])
        if ok:
            success_count += 1
            print(f"  ✓ Reply #{i+1} posted successfully!")
        else:
            print(f"  ✗ Reply #{i+1} failed")

        # Wait between replies (skip after last)
        if i < len(drafts) - 1:
            rand_wait(gap_min, gap_max)

    except Exception as e:
        print(f"  ✗ Exception on reply #{i+1}: {e}")

print(f"\n{'='*60}")
print(f"POSTING COMPLETE: {success_count}/{len(drafts)} replies posted.")
driver.quit()
