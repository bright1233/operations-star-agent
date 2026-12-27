"""Inject page script into x.com tab via Selenium CDP, scan candidates."""
import json, sys, time
from selenium import webdriver
from selenium.webdriver.edge.options import Options

EDGE_PORT = 9224
SCRIPT_PATH = r"C:\Users\tangyk\AppData\Local\hermes\skills\x-auto-reply-hermes\scripts\x-page-automation.js"

with open(SCRIPT_PATH, encoding="utf-8") as f:
    PAGE_SCRIPT = f.read()

print("Connecting to Edge via Selenium CDP...")
options = Options()
options.add_experimental_option("debuggerAddress", f"127.0.0.1:{EDGE_PORT}")
driver = webdriver.Edge(options=options)
print("Connected.")

# Find the x.com/home tab
handles = driver.window_handles
x_handle = None
for h in handles:
    driver.switch_to.window(h)
    url = driver.current_url
    if "x.com/home" in url or "x.com" in url:
        x_handle = h
        print(f"Found x.com tab: {driver.title} | {url[:80]}")
        break

if not x_handle:
    print("ERROR: No x.com tab found.")
    driver.quit()
    sys.exit(1)

driver.switch_to.window(x_handle)

# Inject page script by evaluating it directly (bypasses CSP)
result = driver.execute_cdp_cmd("Runtime.evaluate", {
    "expression": PAGE_SCRIPT,
    "returnByValue": True
})
inj_ok = result.get("result", {}).get("value")
if inj_ok:
    print("Page script injected successfully.")
else:
    # Check if there's an exception
    if "exceptionDetails" in result:
        print("ERROR during injection:", json.dumps(result["exceptionDetails"])[:1000])
    else:
        print(f"Injection result: {json.dumps(result)[:500]}")
    driver.quit()
    sys.exit(1)

# Verify the helper is available
check = driver.execute_cdp_cmd("Runtime.evaluate", {
    "expression": "window.__xHermesAutoReply ? 'available' : 'not available'",
    "returnByValue": True
})
print(f"Helper status: {check.get('result',{}).get('value','unknown')}")

# Scan candidates
scan_code = """
(async () => {
  const r = await window.__xHermesAutoReply.scanCandidates({ maxScrolls: 5, candidateLimit: 10 });
  return JSON.stringify(r);
})()
"""
result = driver.execute_cdp_cmd("Runtime.evaluate", {
    "expression": scan_code,
    "awaitPromise": True,
    "returnByValue": True,
    "timeout": 60000
})

# Check for errors
if "exceptionDetails" in result:
    print("ERROR during scan:", json.dumps(result["exceptionDetails"], indent=2)[:1000])
    driver.quit()
    sys.exit(1)

raw = result.get("result", {}).get("value", "")
print(f"Raw result length: {len(raw)} chars")

try:
    data = json.loads(raw) if isinstance(raw, str) else raw
except Exception as e:
    print(f"Failed to parse scan result: {e}")
    print(raw[:2000])
    driver.quit()
    sys.exit(1)

print(f"\n=== SCAN RESULTS ===")
print(f"Total tweets scanned: {data.get('total', 0)}")
candidates = data.get("candidates", [])
print(f"Candidates returned: {len(candidates)}")
print()

if not candidates:
    print("No candidates found.")
    driver.quit()
    sys.exit(0)

for i, t in enumerate(candidates, 1):
    text = (t.get('text', '') or '')[:200]
    img_url = t.get('firstImageUrl', '') or ''
    print(f"#{i}")
    print(f"id: {t.get('id', '')}")
    print(f"author: {t.get('authorName', '')} {t.get('authorHandle', '')}")
    print(f"text: {text}")
    print(f"image_count: {t.get('imageCount', 0)}")
    if img_url:
        print(f"first_image: {img_url[:100]}")
    print(f"video: {t.get('video', False) or t.get('hasVideo', False)}")
    print(f"stats: replies={t.get('replyCount',0)}, reposts={t.get('repostCount',0)}, likes={t.get('likeCount',0)}, views={t.get('viewCount',0)}")
    print(f"local_interest_score: {t.get('maleInterestScore', 0)}")
    reasons = t.get('maleInterestReasons', []) or []
    print(f"local_interest_reasons: {', '.join(reasons)}")
    print()

driver.quit()
print("Done.")
