"""
Run scan on Edge browser via Selenium CDP and save candidates to JSON.
"""
import json, sys
from selenium import webdriver
from selenium.webdriver.edge.options import Options

EDGE_PORT = 9224
SCRIPT_PATH = r"C:\Users\tangyk\AppData\Local\hermes\skills\x-auto-reply-hermes\scripts\x-page-automation.js"

with open(SCRIPT_PATH, encoding="utf-8") as f:
    PAGE_SCRIPT = f.read()

options = Options()
options.add_experimental_option("debuggerAddress", "127.0.0.1:9224")
driver = webdriver.Edge(options=options)

handles = driver.window_handles
x_handle = None
for h in handles:
    driver.switch_to.window(h)
    url = driver.current_url
    if "x.com/home" in url or "x.com" in url:
        x_handle = h
        break

if not x_handle:
    print("ERROR: no x.com tab found")
    driver.quit()
    sys.exit(1)

driver.switch_to.window(x_handle)

# Inject script
result = driver.execute_cdp_cmd("Runtime.evaluate", {
    "expression": PAGE_SCRIPT,
    "returnByValue": True
})

# Check helper
check = driver.execute_cdp_cmd("Runtime.evaluate", {
    "expression": "window.__xHermesAutoReply ? true : false",
    "returnByValue": True
})

if not check.get("result", {}).get("value"):
    print("ERROR: __xHermesAutoReply not available after injection")
    driver.quit()
    sys.exit(1)

# Scan
result = driver.execute_cdp_cmd("Runtime.evaluate", {
    "expression": "(async () => { const r = await window.__xHermesAutoReply.scanCandidates({ maxScrolls: 5, candidateLimit: 10 }); return JSON.stringify(r); })()",
    "awaitPromise": True,
    "returnByValue": True,
    "timeout": 60000
})

if "exceptionDetails" in result:
    print("ERROR during scan:", json.dumps(result["exceptionDetails"])[:500])
    driver.quit()
    sys.exit(1)

raw = result.get("result", {}).get("value", "{}")
data = json.loads(raw) if isinstance(raw, str) else raw
candidates = data.get("candidates", [])
total = data.get("total", 0)

print(f"Total tweets scanned: {total}")
print(f"Candidates returned: {len(candidates)}")

out_path = r"C:\Users\tangyk\AppData\Local\hermes\skills\x-auto-reply-hermes\scripts\candidates.json"
with open(out_path, "w", encoding="utf-8") as f:
    json.dump(candidates, f, ensure_ascii=False, indent=2)
print(f"Saved to {out_path}")

driver.quit()
print("Done.")
