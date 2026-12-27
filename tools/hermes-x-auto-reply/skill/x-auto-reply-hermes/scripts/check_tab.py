"""Check what's on the DiscussingFilm tab."""
import json
from selenium import webdriver
from selenium.webdriver.edge.options import Options

options = Options()
options.add_experimental_option("debuggerAddress", "127.0.0.1:9224")
driver = webdriver.Edge(options=options)

for h in driver.window_handles:
    driver.switch_to.window(h)
    url = driver.current_url
    if "DiscussingFilm" in url or "2071245648255385875" in url:
        print(f"Tab URL: {url[:100]}")
        # Check composer text
        r = driver.execute_cdp_cmd("Runtime.evaluate", {
            "expression": "(() => { const el = document.querySelector('[role=\"textbox\"][contenteditable=\"true\"]'); return el ? (el.innerText || el.textContent || 'empty') : 'no textbox found'; })()",
            "returnByValue": True
        })
        print(f"Composer: {r.get('result',{}).get('value','?')[:80]}")
        break
else:
    print("DiscussingFilm tab not found")

driver.quit()
