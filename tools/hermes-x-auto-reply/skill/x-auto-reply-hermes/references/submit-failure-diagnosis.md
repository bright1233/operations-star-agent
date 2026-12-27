# CDP Submit Failure Diagnosis

## Case Study: Systematic `clicked-unconfirmed` (2026-06-30)

On 2026-06-30, a full-window run (02:00–13:00, accelerated window 02:24–04:24) produced **10/10 failed publish attempts** across 3 cycles. Every attempt progressed to clicking the submit button but never received X's toast confirmation.

## Environment

| Setting | Value |
|---------|-------|
| Model | deepseek-v4-flash |
| Vision model | qwen3.6-plus (not triggered — no images in candidates) |
| Accelerated interval | 600–900s (10–15 min) |
| Normal interval | 1800–2700s (30–45 min) |
| Accelerated window | 02:24–04:24 |
| Drafts per cycle | C1: 4, C2: 4, C3: 7 |

## Failure Pattern

| Attempt # | Cycle | Target | Outcome |
|-----------|-------|--------|---------|
| 1 | C1 | @jfa_samuraiblue | Reply textbox not found (page render) |
| 2 | C1 | @FabrizioRomano | clicked-unconfirmed at (875, 933) |
| 3 | C1 | @zel_kinne | clicked-unconfirmed at (875, 909) |
| 4 | C1 | @kskgroup2017 | clicked-unconfirmed at (875, 881) |
| 5 | C2 | @zel_kinne | clicked-unconfirmed at (875, 909) |
| 6 | C2 | @DUALIPA | clicked-unconfirmed at (875, 715) |
| 7 | C2 | @TommyTweetz1 | clicked-unconfirmed at (875, 794) |
| 8 | C2 | @Kishore95517827 | clicked-unconfirmed at (875, 739) |
| 9 | C3 | @zel_kinne | clicked-unconfirmed at (875, 909) |
| 10 | C3 | @justvickybaby | clicked-unconfirmed at (875, —) |

## Observed Symptoms

1. **Draft filling succeeded** — `fillReplyDraft` ran without error, returned "Draft filled" each time
2. **Submit coordinates changed per tweet** — Y varied from 715 to 933, suggesting the page layout shifted or different tweet positions affected the reply dialog placement
3. **No overlay or pushy element visible** — the `getSubmitButtonInfo()` JS returned valid coordinates, meaning the button was found
4. **Non-BMP chars present** — all drafts contained emoji (🔥, 🇯🇵, ✨, 🥺, 👀, 😭) which are outside the BMP range
5. **Draft text lengths were short** — all under 80 chars, some under 30 chars

## Root Cause Candidates

### 1. Non-BMP chars disabling the submit button
Most likely. X.com's reply composer may strip non-BMP characters on input, leaving the "visible" text empty or trivially short, which disables the submit button. The CDP click lands on the correct coordinates but the button is in `aria-disabled="true"` state — X accepts the click event but does nothing.

**Test**: Submit a reply with only ASCII text (no emoji) and see if it goes through.

### 2. Submit button needs mouseover first
Chromium CDP's `Input.dispatchMouseEvent` with type `mousePressed` + `mouseReleased` may not trigger X's `:hover` CSS or `pointerenter`/`mouseenter` event handlers. Some SPA buttons require a `mouseMoved` event to activate.

**Fix**: Add a `mouseMoved` at the same coordinates before the press:
```python
driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
    "type": "mouseMoved", "x": x, "y": y
})
driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
    "type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1
})
driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
    "type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1
})
```

### 3. Page layout / scroll position mismatch
The submit button coordinates were queried at one scroll position but the page may have shifted before the CDP click executed (due to background rendering, lazy loading, or ad insertion).

**Fix**: Re-query `getSubmitButtonInfo()` immediately before each click attempt, not cached from earlier in the pipeline.

### 4. X safety prompt intercepting clicks
X sometimes shows a "Are you sure you want to post this?" or "This may violate our rules" safety prompt after clicking submit on short or emoji-heavy content. The prompt overlays the page and intercepts the next click. The toast check would time out waiting for a "Your post was sent" notification that never appears.

## Diagnostic Commands

Run these in the Edge DevTools console or via CDP `Runtime.evaluate` while the reply dialog is open:

```js
// Check if the submit button is truly enabled
document.querySelector('[data-testid="tweetButton"]').getAttribute('aria-disabled');

// Check the actual text content after X processes it
document.querySelector('[data-testid="tweetTextarea_0"]')?.textContent;

// Check if any overlays are present
document.querySelector('[role="dialog"][aria-modal="true"]')?.outerHTML?.slice(0, 200);

// Check the submit button's bounding rect
JSON.stringify(document.querySelector('[data-testid="tweetButton"]')?.getBoundingClientRect());
```

## Prevention

1. **Strip non-BMP chars from draft text** before calling `fillReplyDraft` — even though CDP text entry works, X may reject them on the backend.
2. **Add mouseover before click** in `cdp_click()` — dispatch `mouseMoved` first.
3. **Verify submit button state** after filling — check `aria-disabled` and `.disabled` properties; retry with text-only if disabled.
4. **Scroll the button into view** before clicking — `element.scrollIntoView()` via CDP `Runtime.evaluate`.
