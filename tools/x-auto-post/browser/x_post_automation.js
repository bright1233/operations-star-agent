(() => {
  const normalize = (value) => String(value || "").replace(/\s+/g, " ").trim();
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  function visible(element) {
    if (!element) return false;
    const rect = element.getBoundingClientRect();
    const style = window.getComputedStyle(element);
    return rect.width > 0 && rect.height > 0 && style.visibility !== "hidden" && style.display !== "none";
  }

  function error(reason, selector = "", element = null) {
    const rect = element?.getBoundingClientRect?.();
    return { ok: false, error: reason, selector, rect: rect ? { x: rect.x, y: rect.y, width: rect.width, height: rect.height } : null };
  }

  function composerCandidates(root = document) {
    return [...root.querySelectorAll('[data-testid^="tweetTextarea_"][role="textbox"], div[role="textbox"][contenteditable="true"]')]
      .filter(visible);
  }

  function composerRoot(textbox) {
    return textbox?.closest('[role="dialog"]')
      || textbox?.closest('[data-testid="cellInnerDiv"]')
      || textbox?.closest('[data-testid="primaryColumn"]')
      || document;
  }

  function isReply(textbox) {
    const text = normalize(composerRoot(textbox)?.innerText).toLowerCase();
    return /replying to|post your reply|tweet your reply|回复|发布你的回复/.test(text);
  }

  function findNewPostTextbox() {
    const candidates = composerCandidates().filter((item) => !isReply(item));
    return candidates.find((item) => !normalize(item.innerText)) || candidates[0] || null;
  }

  function safeClickPoint(element, selector) {
    if (!visible(element)) return error("Element is not visible.", selector, element);
    if (element.disabled || element.getAttribute("aria-disabled") === "true") return error("Element is disabled.", selector, element);
    element.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
    const rect = element.getBoundingClientRect();
    const x = Math.round(Math.min(Math.max(rect.left + rect.width / 2, 1), window.innerWidth - 1));
    const y = Math.round(Math.min(Math.max(rect.top + rect.height / 2, 1), window.innerHeight - 1));
    const hit = document.elementFromPoint(x, y);
    if (!hit || (hit !== element && !element.contains(hit) && !hit.contains(element))) return error("Element is covered.", selector, element);
    return { ok: true, x, y, selector };
  }

  function getState() {
    const textbox = findNewPostTextbox();
    const root = composerRoot(textbox);
    const buttons = root ? [...root.querySelectorAll('[data-testid="tweetButton"], [data-testid="tweetButtonInline"]')].filter(visible) : [];
    const button = buttons.find((item) => !item.disabled && item.getAttribute("aria-disabled") !== "true") || null;
    return { ok: true, composerFound: Boolean(textbox), composerText: normalize(textbox?.innerText), submitEnabled: Boolean(button) };
  }

  function insertText(textbox, text) {
    textbox.focus();
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(textbox);
    range.collapse(false);
    selection.removeAllRanges();
    selection.addRange(range);
    try {
      const clipboardData = new DataTransfer();
      clipboardData.setData("text/plain", text);
      textbox.dispatchEvent(new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData }));
    } catch {
      document.execCommand("insertText", false, text);
    }
    textbox.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
  }

  async function fillNewPost({ text }) {
    const cleaned = normalize(text);
    if (!cleaned) throw new Error("Post text is empty.");
    let textbox = findNewPostTextbox();
    for (let attempt = 0; !textbox && attempt < 30; attempt += 1) {
      await wait(250);
      textbox = findNewPostTextbox();
    }
    if (!textbox) throw new Error("New post composer was not found.");
    insertText(textbox, cleaned);
    await wait(400);
    const actual = normalize(textbox.innerText || textbox.textContent);
    if (!actual.includes(cleaned)) throw new Error("X did not accept the post text.");
    return { ok: true, text: actual };
  }

  function markMediaInput() {
    const textbox = findNewPostTextbox();
    const root = composerRoot(textbox);
    if (!root) return error("New post composer was not found.");
    document.querySelectorAll('input[data-x-auto-post-media="1"]').forEach((item) => item.removeAttribute("data-x-auto-post-media"));
    const input = [...root.querySelectorAll('input[type="file"]')].find((item) => /image|video|mp4|webp|jpeg|png/i.test(item.accept || "")) || root.querySelector('input[type="file"]');
    if (!input) return error("Media file input was not found.");
    input.setAttribute("data-x-auto-post-media", "1");
    return { ok: true, accept: input.accept || "" };
  }

  function hasMediaPreview() {
    const root = composerRoot(findNewPostTextbox());
    return Boolean(root?.querySelector('[data-testid="attachments"], [data-testid="tweetPhoto"], video, img[src^="blob:"]'));
  }

  function getMediaUploadState() {
    const root = composerRoot(findNewPostTextbox());
    const text = normalize(`${root?.innerText || ""} ${document.querySelector('[role="alert"]')?.innerText || ""}`).toLowerCase();
    if (/upload failed|failed due to network|check your connection|something went wrong|上传失败|网络.*失败|出了点问题/.test(text)) {
      return { ok: false, state: "failed", error: "X reported a media upload or network failure." };
    }
    return { ok: true, state: hasMediaPreview() ? "preview_ready" : "uploading" };
  }

  function getSubmitInfo() {
    const textbox = findNewPostTextbox();
    let root = textbox ? composerRoot(textbox) : null;
    let button = null;
    // X places the editor and its Post button in sibling containers on some home layouts.
    while (root && root !== document.body && !button) {
      button = [...root.querySelectorAll('[data-testid="tweetButton"], [data-testid="tweetButtonInline"]')]
        .filter(visible)
        .find((item) => !item.disabled && item.getAttribute("aria-disabled") !== "true") || null;
      root = root.parentElement;
    }
    if (!button) {
      const enabledButtons = [...document.querySelectorAll('[data-testid="tweetButton"], [data-testid="tweetButtonInline"], button, [role="button"]')]
        .filter(visible)
        .filter((item) => !item.disabled && item.getAttribute("aria-disabled") !== "true")
        .filter((item) => {
          const testId = item.getAttribute("data-testid") || "";
          const text = normalize(item.innerText || item.textContent).toLowerCase();
          return testId === "tweetButton" || testId === "tweetButtonInline" || /^(post|publish|发布)$/.test(text);
        });
      // Refuse ambiguity. A single enabled X post button is safe to use even
      // when X has replaced the composer DOM after media upload.
      if (enabledButtons.length === 1) button = enabledButtons[0];
    }
    if (!button) return error("Enabled post button was not found.");
    return safeClickPoint(button, '[data-testid="tweetButton"]');
  }

  async function waitForConfirmation(timeoutMs = 20000) {
    const textbox = findNewPostTextbox();
    const startedAt = Date.now();
    while (Date.now() - startedAt < timeoutMs) {
      const toast = document.querySelector('[data-testid="toast"]');
      if (toast && /sent|posted|已发送|已发布/i.test(toast.textContent || "")) return { ok: true, confirmed: "toast" };
      if (textbox && !document.contains(textbox)) return { ok: true, confirmed: "composer-closed" };
      await wait(250);
    }
    return { ok: false, confirmed: "unconfirmed" };
  }

  function getRecentPosts() {
    return [...document.querySelectorAll('article[data-testid="tweet"]')].map((article) => {
      const href = article.querySelector('a[href*="/status/"]')?.getAttribute('href') || "";
      const match = href.match(/\/status\/(\d+)/);
      try {
        return { url: href ? new URL(href, window.location.origin).toString() : "", statusId: match?.[1] || "", text: normalize(article.querySelector('[data-testid="tweetText"]')?.innerText || "") };
      } catch { return { url: "", statusId: "", text: "" }; }
    }).filter((post) => post.url && post.statusId);
  }

  function findNewPostEvidence(text, previousUrls) {
    const expected = normalize(text);
    if (!expected) return {};
    const known = new Set(Array.isArray(previousUrls) ? previousUrls : []);
    const matches = getRecentPosts().filter((post) => post.text === expected && !known.has(post.url));
    return matches.length === 1 ? matches[0] : {};
  }

  window.__xAutoPost = { getState, fillNewPost, markMediaInput, hasMediaPreview, getMediaUploadState, getSubmitInfo, waitForConfirmation, getRecentPosts, findNewPostEvidence };
  return { ok: true, helper: "__xAutoPost" };
})();
