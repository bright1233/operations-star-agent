(() => {
  function normalizeText(value) {
    return String(value || "").replace(/\s+/g, " ").trim();
  }

  function wait(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function parseCount(rawValue) {
    const raw = normalizeText(rawValue);
    if (!raw) return 0;
    const compact = raw.replace(/,/g, "").replace(/\s/g, "");
    const match = compact.match(/([\d.]+)\s*([KMBkmb万萬亿億千]?)/);
    if (!match) return 0;
    const number = Number.parseFloat(match[1]);
    if (!Number.isFinite(number)) return 0;
    const suffix = match[2];
    const multipliers = {
      K: 1000, k: 1000, M: 1000000, m: 1000000, B: 1000000000, b: 1000000000,
      "千": 1000, "万": 10000, "萬": 10000, "亿": 100000000, "億": 100000000
    };
    return Math.round(number * (multipliers[suffix] || 1));
  }

  function getMetric(article, testId) {
    const element = article.querySelector(`[data-testid="${testId}"]`);
    if (!element) return 0;
    return parseCount(element.getAttribute("aria-label") || element.textContent || "");
  }

  function getViewCount(article) {
    const analyticsLink = article.querySelector('a[href*="/analytics"]');
    return parseCount(analyticsLink?.getAttribute("aria-label") || analyticsLink?.textContent || "");
  }

  function getTweetText(article) {
    return normalizeText([...article.querySelectorAll('[data-testid="tweetText"]')]
      .map((node) => normalizeText(node.innerText || node.textContent))
      .filter(Boolean)
      .join("\n"));
  }

  function getTweetUrl(article) {
    const timeLink = article.querySelector('a[href*="/status/"]:has(time)');
    const fallbackLink = article.querySelector('a[href*="/status/"]');
    const href = timeLink?.getAttribute("href") || fallbackLink?.getAttribute("href") || "";
    if (!href) return "";
    try { return new URL(href, window.location.origin).toString(); } catch { return ""; }
  }

  function getTweetId(tweetUrl) {
    return tweetUrl.match(/\/status\/(\d+)/)?.[1] || "";
  }

  function getAuthor(article) {
    const userName = article.querySelector('[data-testid="User-Name"]');
    const text = normalizeText(userName?.innerText || userName?.textContent || "");
    const handleMatch = text.match(/@([A-Za-z0-9_]+)/);
    const authorHandle = handleMatch ? `@${handleMatch[1]}` : "";
    const authorName = authorHandle ? normalizeText(text.split(authorHandle)[0]) : text;
    return { authorName, authorHandle };
  }

  function getMediaItems(article) {
    const photoContainers = article.querySelectorAll('[data-testid="tweetPhoto"]');
    let images = [...photoContainers].flatMap((container) => [...container.querySelectorAll('img[src*="pbs.twimg.com"]')]);
    if (!images.length) {
      images = [...article.querySelectorAll('img[src*="pbs.twimg.com/media"]')]
        .filter((img) => !img.closest('[data-testid="UserAvatar"]'));
    }
    const imageUrls = [...new Set(images.map((img) => img.currentSrc || img.src || "").filter(Boolean))];
    const firstImage = images[0];
    const hasVideo = Boolean(article.querySelector('video, [data-testid="videoPlayer"]'));
    const hasGif = Boolean(article.querySelector('[src*=".gif"]'));
    return {
      firstImageUrl: firstImage?.currentSrc || firstImage?.src || "",
      imageUrls, imageCount: images.length,
      imageAltText: normalizeText(firstImage?.getAttribute("alt") || ""),
      hasVideo, hasGif
    };
  }

  function calculateInterest(tweet) {
    const text = normalizeText(tweet.text).toLowerCase();
    let score = 0;
    const reasons = [];
    const rules = [
      { label: "体育", weight: 35, pattern: /(football|soccer|nba|nfl|ufc|boxing|f1|world cup|champions league|premier league|messi|ronaldo|lebron|curry|世界杯|足球|篮球|拳击|格斗|赛车|梅西)/i },
      { label: "游戏/科技", weight: 28, pattern: /(gaming|game|xbox|playstation|ps5|steam|gpu|ai|tesla|iphone|android|crypto|bitcoin|游戏|电竞|显卡|科技|特斯拉|比特币)/i },
      { label: "汽车/机械", weight: 26, pattern: /(car|cars|truck|bmw|benz|mercedes|porsche|ferrari|lamborghini|engine|motorcycle|auto|汽车|跑车|摩托|发动机)/i },
      { label: "健身/身材", weight: 22, pattern: /(gym|workout|fitness|abs|body|fit|健身|身材|腹肌|训练)/i },
      { label: "颜值/自拍", weight: 18, pattern: /(selfie|cute|hot|pretty|beautiful|girl|woman|fit check|自拍|美女|漂亮|可爱|穿搭)/i },
      { label: "竞争/争议", weight: 14, pattern: /(debate|goat|vs|better|worst|rank|take|controversial|排名|争议|最强|对比)/i }
    ];
    for (const rule of rules) {
      if (rule.pattern.test(text)) { score += rule.weight; reasons.push(rule.label); }
    }
    if (tweet.hasVideo) { score += 12; reasons.push("视频"); }
    if (tweet.firstImageUrl) { score += 8; reasons.push("图片"); }
    score += Math.min(25, Math.log10((tweet.replyCount || 0) + 1) * 10);
    score += Math.min(18, Math.log10((tweet.likeCount || 0) + 1) * 6);
    score += Math.min(12, Math.log10((tweet.repostCount || 0) + 1) * 5);
    if (tweet.viewCount > 0) {
      const engagementRate = ((tweet.replyCount || 0) * 4 + (tweet.likeCount || 0) + (tweet.repostCount || 0) * 3) / tweet.viewCount;
      score += Math.min(20, engagementRate * 200);
    }
    return { score: Math.round(score), reasons: [...new Set(reasons)].slice(0, 4) };
  }

  function isBlockedPromoTweet(tweet) {
    const handle = (tweet.authorHandle || "").toLowerCase();
    const name = normalizeText(tweet.authorName).toLowerCase();
    return handle === "@xdevelopers" || (name === "developers" && handle.includes("xdevelopers"));
  }

  function extractTweet(article) {
    const text = getTweetText(article);
    const tweetUrl = getTweetUrl(article);
    if (!text || !tweetUrl) return null;
    const media = getMediaItems(article);
    const tweet = {
      id: getTweetId(tweetUrl), tweetUrl, text, ...getAuthor(article),
      replyCount: getMetric(article, "reply"), repostCount: getMetric(article, "retweet"),
      likeCount: getMetric(article, "like"), viewCount: getViewCount(article),
      timestamp: article.querySelector("time")?.getAttribute("datetime") || "", ...media
    };
    const interest = calculateInterest(tweet);
    tweet.maleInterestScore = interest.score;
    tweet.maleInterestReasons = interest.reasons;
    return tweet;
  }

  function getPageScrollTop() {
    return Math.max(window.scrollY || 0, document.documentElement.scrollTop || 0, document.body?.scrollTop || 0);
  }

  function scrollPageBy(amount) {
    const before = getPageScrollTop();
    window.scrollBy({ top: amount, left: 0, behavior: "auto" });
    if (Math.abs(getPageScrollTop() - before) > 2) return getPageScrollTop();
    const scrollable = document.querySelector('[data-testid="primaryColumn"]') || document.scrollingElement || document.documentElement;
    if (scrollable) scrollable.scrollTop += amount;
    return getPageScrollTop();
  }

  function collectCandidates(map) {
    for (const article of document.querySelectorAll('article[data-testid="tweet"]')) {
      const tweet = extractTweet(article);
      if (!tweet || !tweet.id || !tweet.tweetUrl || !tweet.text) continue;
      if (isBlockedPromoTweet(tweet)) continue;
      if (tweet.hasVideo || tweet.hasGif) continue;
      map.set(tweet.id, tweet);
    }
  }

  async function scanCandidates(options = {}) {
    const maxScrolls = Math.min(30, Math.max(0, Number.parseInt(options.maxScrolls, 10) || 5));
    const candidateLimit = Math.min(30, Math.max(1, Number.parseInt(options.candidateLimit, 10) || 10));
    const delayMs = Math.min(5000, Math.max(500, Number.parseInt(options.delayMs, 10) || 1600));
    const byId = new Map();
    collectCandidates(byId);
    for (let i = 0; i < maxScrolls; i++) {
      scrollPageBy(Math.max((window.innerHeight || 900) * 1.25, 1000));
      await wait(delayMs + Math.floor(Math.random() * 900));
      collectCandidates(byId);
    }
    const candidates = [...byId.values()].sort((left, right) => {
      const scoreDiff = (right.maleInterestScore || 0) - (left.maleInterestScore || 0);
      if (scoreDiff) return scoreDiff;
      const replyDiff = (right.replyCount || 0) - (left.replyCount || 0);
      if (replyDiff) return replyDiff;
      return ((right.likeCount || 0) + (right.repostCount || 0) * 2) - ((left.likeCount || 0) + (left.repostCount || 0) * 2);
    }).slice(0, candidateLimit);
    return { ok: true, total: byId.size, candidates };
  }

  function isForYouTabText(text) {
    const value = normalizeText(text).toLowerCase();
    return value === "for you" || value.includes("for you") || value.includes("foryou") || value.includes("为你推荐");
  }

  function isFollowingTabText(text) {
    const value = normalizeText(text).toLowerCase();
    return value === "following" || value.includes("following") || value.includes("正在关注");
  }

  function getHomeTimelineTabs() {
    return [...document.querySelectorAll('[role="tab"], a[href="/home"], a[href*="/home"]')]
      .filter(isVisible)
      .map((element) => {
        const text = normalizeText(element.innerText || element.textContent || element.getAttribute("aria-label") || "");
        const selected = element.getAttribute("aria-selected") === "true"
          || element.closest('[aria-selected="true"]') === element
          || element.querySelector('[aria-selected="true"]');
        return { element, text, selected: Boolean(selected) };
      })
      .filter((tab) => tab.text);
  }

  async function ensureForYouTimeline() {
    const tabs = getHomeTimelineTabs();
    const forYouTab = tabs.find((tab) => isForYouTabText(tab.text));
    const selectedTab = tabs.find((tab) => tab.selected);
    if (selectedTab && isForYouTabText(selectedTab.text)) {
      return { ok: true, tab: selectedTab.text, alreadySelected: true, tabs: tabs.map((tab) => ({ text: tab.text, selected: tab.selected })) };
    }
    if (!forYouTab) {
      return { ok: false, reason: "for_you_tab_not_found", selectedTab: selectedTab?.text || "", tabs: tabs.map((tab) => ({ text: tab.text, selected: tab.selected })) };
    }
    scrollElementIntoClickableView(forYouTab.element);
    forYouTab.element.click();
    await wait(1600);
    window.scrollTo({ top: 0, left: 0, behavior: "instant" });
    await wait(500);
    const afterTabs = getHomeTimelineTabs();
    const afterSelected = afterTabs.find((tab) => tab.selected);
    return {
      ok: true,
      clicked: true,
      fromTab: selectedTab?.text || "",
      selectedTab: afterSelected?.text || "",
      tabs: afterTabs.map((tab) => ({ text: tab.text, selected: tab.selected }))
    };
  }

  function isVisible(element) {
    if (!element) return false;
    const rect = element.getBoundingClientRect();
    const style = window.getComputedStyle(element);
    return rect.width > 0
      && rect.height > 0
      && style.visibility !== "hidden"
      && style.display !== "none";
  }

  function pointError(reason, selectorHint = "", element = null) {
    const rect = element?.getBoundingClientRect?.();
    return {
      ok: false,
      error: reason,
      reason,
      selectorHint,
      rect: rect ? {
        left: Math.round(rect.left),
        top: Math.round(rect.top),
        width: Math.round(rect.width),
        height: Math.round(rect.height)
      } : null
    };
  }

  function getViewportSafePoint(element) {
    const rect = element.getBoundingClientRect();
    const minX = Math.max(1, rect.left);
    const maxX = Math.min(window.innerWidth - 1, rect.right);
    const minY = Math.max(1, rect.top);
    const maxY = Math.min(window.innerHeight - 1, rect.bottom);
    if (minX >= maxX || minY >= maxY) return null;
    return {
      x: Math.round(Math.min(Math.max(rect.left + rect.width / 2, minX), maxX)),
      y: Math.round(Math.min(Math.max(rect.top + rect.height / 2, minY), maxY)),
      rect
    };
  }

  function scrollElementIntoClickableView(element) {
    if (!element) return;
    element.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
    let rect = element.getBoundingClientRect();
    const safeTop = 72;
    const safeBottom = Math.max(safeTop + 80, window.innerHeight - 96);
    if (rect.top < safeTop || rect.bottom > safeBottom) {
      const targetCenter = safeTop + (safeBottom - safeTop) / 2;
      const delta = rect.top + rect.height / 2 - targetCenter;
      window.scrollBy({ top: delta, left: 0, behavior: "instant" });
    }
  }

  function clickPointForElement(element, selectorHint) {
    if (!element) return pointError("Element was not found.", selectorHint);
    if (!isVisible(element)) return pointError("Element is not visible.", selectorHint, element);
    if (element.disabled || element.getAttribute("aria-disabled") === "true") {
      return pointError("Element is disabled.", selectorHint, element);
    }

    let point = null;
    for (let attempt = 0; attempt < 3; attempt += 1) {
      scrollElementIntoClickableView(element);
      point = getViewportSafePoint(element);
      if (point) break;
    }
    if (!point) {
      return {
        ...pointError("Element could not be scrolled into the viewport.", selectorHint, element),
        windowHeight: window.innerHeight,
        windowWidth: window.innerWidth,
        scrollY: window.scrollY
      };
    }

    const { x, y, rect } = point;
    const hit = document.elementFromPoint(x, y);
    const hitButton = hit?.closest?.('[data-testid="tweetButton"], [data-testid="tweetButtonInline"], [data-testid="reply"]');
    if (!hit || (hit !== element && !element.contains(hit) && !hit.contains(element) && hitButton !== element)) {
      return {
        ...pointError("Element center is covered by another element.", selectorHint, element),
        hitTag: hit?.tagName || "",
        hitTestId: hit?.getAttribute?.("data-testid") || "",
        hitRole: hit?.getAttribute?.("role") || "",
        windowHeight: window.innerHeight,
        windowWidth: window.innerWidth,
        scrollY: window.scrollY
      };
    }
    const result = {
      ok: true,
      x,
      y,
      reason: "ok",
      selectorHint,
      rect: {
        left: Math.round(rect.left),
        top: Math.round(rect.top),
        width: Math.round(rect.width),
        height: Math.round(rect.height)
      },
      windowHeight: window.innerHeight,
      windowWidth: window.innerWidth,
      scrollY: window.scrollY
    };
    result.centerX = x;
    result.centerY = y;
    result.width = result.rect.width;
    result.height = result.rect.height;
    return result;
  }

  function getCurrentStatusId() {
    return window.location.pathname.match(/\/status\/(\d+)/)?.[1] || "";
  }

  function findTweetArticle(tweetId) {
    if (!tweetId) return document.querySelector('article[data-testid="tweet"]');
    const statusLink = document.querySelector(`a[href*="/status/${CSS.escape(String(tweetId))}"]`);
    const linkedArticle = statusLink?.closest('article[data-testid="tweet"]');
    if (linkedArticle) return linkedArticle;
    if (getCurrentStatusId() === String(tweetId)) return document.querySelector('article[data-testid="tweet"]');
    return null;
  }

  function getReplyTextboxCandidates(root = document) {
    const selector = [
      '[data-testid="tweetTextarea_0"][role="textbox"]',
      '[data-testid^="tweetTextarea_"][role="textbox"]',
      'div[role="textbox"][contenteditable="true"]'
    ].join(", ");
    return [...root.querySelectorAll(selector)].filter(isVisible);
  }

  function composerRootForTextbox(textbox) {
    if (!textbox) return null;
    return textbox.closest('[role="dialog"]')
      || textbox.closest('[data-testid="cellInnerDiv"]')
      || textbox.closest('[data-testid="primaryColumn"]')
      || document;
  }

  function looksLikeNewPostComposer(root) {
    const text = normalizeText(root?.innerText || root?.textContent || "").toLowerCase();
    return /what'?s happening|what is happening|有什么新鲜事|发生了什么/.test(text)
      && !/reply|replying to|post your reply|tweet your reply|回复/.test(text);
  }

  function looksLikeReplyComposer(textbox, tweetId = "") {
    if (!textbox || textbox.closest('article[data-testid="tweet"]')) return false;
    const root = composerRootForTextbox(textbox);
    if (!root || looksLikeNewPostComposer(root)) return false;

    const text = normalizeText(root.innerText || root.textContent || "").toLowerCase();
    if (/replying to|post your reply|tweet your reply|回复|发布你的回复|你的回复/.test(text)) return true;

    const dialog = textbox.closest('[role="dialog"]');
    if (dialog) {
      return Boolean(dialog.querySelector('article[data-testid="tweet"]'));
    }

    const article = findTweetArticle(tweetId) || document.querySelector('article[data-testid="tweet"]');
    if (tweetId && getCurrentStatusId() === String(tweetId) && article) {
      return Boolean(article.compareDocumentPosition(root) & Node.DOCUMENT_POSITION_FOLLOWING);
    }
    return false;
  }

  function findReplyTextbox(tweetId = "") {
    const dialog = document.querySelector('[role="dialog"]');
    if (dialog) {
      const candidates = getReplyTextboxCandidates(dialog).filter((element) => looksLikeReplyComposer(element, tweetId));
      return candidates.find((element) => !normalizeText(element.innerText || element.textContent)) || candidates[0] || null;
    }
    const mainColumn = document.querySelector('[data-testid="primaryColumn"]') || document;
    for (const element of getReplyTextboxCandidates(mainColumn)) {
      if (looksLikeReplyComposer(element, tweetId)) return element;
    }
    return null;
  }

  function getReplyState(tweetId = "") {
    const textbox = findReplyTextbox(tweetId);
    const root = textbox ? composerRootForTextbox(textbox) : null;
    const newPostComposerPresent = [...getReplyTextboxCandidates(document)]
      .some((candidate) => looksLikeNewPostComposer(composerRootForTextbox(candidate)));
    const submitButtons = root
      ? [...root.querySelectorAll('[data-testid="tweetButton"], [data-testid="tweetButtonInline"]')].filter(isVisible)
      : [];
    const enabledSubmit = submitButtons.find((button) => !button.disabled && button.getAttribute("aria-disabled") !== "true") || null;
    return {
      ok: true,
      tweetId: String(tweetId || ""),
      currentStatusId: getCurrentStatusId(),
      verifiedReplyComposer: Boolean(textbox && looksLikeReplyComposer(textbox, tweetId)),
      newPostComposerPresent,
      composerText: normalizeText(textbox?.innerText || textbox?.textContent || ""),
      submitEnabled: Boolean(enabledSubmit),
      submitSelectorHint: enabledSubmit ? '[data-testid="tweetButton"], [data-testid="tweetButtonInline"]' : "",
      composerRect: textbox ? (() => {
        const rect = textbox.getBoundingClientRect();
        return { left: rect.left, top: rect.top, width: rect.width, height: rect.height };
      })() : null
    };
  }

  function findInlineReplyTextbox(tweetId = "") {
    return findReplyTextbox(tweetId);
  }

  async function waitForReplyTextbox(timeoutMs = 10000, tweetId = "") {
    const startedAt = Date.now();
    while (Date.now() - startedAt < timeoutMs) {
      const textbox = findReplyTextbox(tweetId);
      if (textbox) return textbox;
      await wait(150);
    }
    return null;
  }

  /** CDP-click friendly: scroll to tweet, return reply button element info (not click itself) */
  /** Waits up to 15s for the tweet article to render on detail pages. */
  async function getReplyButtonInfo(tweetId) {
    // Already on tweet detail page with inline reply open?
    if (getCurrentStatusId() === String(tweetId)) {
      const textbox = findReplyTextbox(tweetId);
      if (textbox) return { ok: true, alreadyOpen: true, reason: "verified-reply-composer-open" };
    }
    // Retry loop: wait for the tweet article to appear (handles slow-loading detail pages)
    const deadline = Date.now() + 15000;
    let article = null;
    while (Date.now() < deadline) {
      article = findTweetArticle(tweetId) || document.querySelector('article[data-testid="tweet"]');
      if (article) break;
      await wait(200);
    }
    if (!article) return pointError("Target tweet article was not found.", 'article[data-testid="tweet"]');
    const replyButton = article.querySelector('[data-testid="reply"]');
    if (!replyButton) return pointError("Reply button was not found.", '[data-testid="reply"]');
    return { ...clickPointForElement(replyButton, '[data-testid="reply"]'), alreadyOpen: false };
  }

  /** CDP-click friendly: return submit button info */
  function getSubmitButtonInfo(tweetId = "") {
    const textbox = findReplyTextbox(tweetId);
    if (!textbox) return pointError("Reply composer was not found.", '[data-testid^="tweetTextarea_"]');
    const root = composerRootForTextbox(textbox);
    if (!looksLikeReplyComposer(textbox, tweetId)) {
      return pointError("Active composer is not a verified reply composer.", '[data-testid^="tweetTextarea_"]', textbox);
    }
    const buttons = [...root.querySelectorAll('[data-testid="tweetButton"], [data-testid="tweetButtonInline"]')].filter(isVisible);
    const button = buttons.find((b) => !b.disabled && b.getAttribute("aria-disabled") !== "true") || null;
    if (!button) return pointError("Enabled publish button was not found.", '[data-testid="tweetButton"], [data-testid="tweetButtonInline"]');
    return clickPointForElement(button, '[data-testid="tweetButton"], [data-testid="tweetButtonInline"]');
  }

  function placeCaretAtEnd(element) {
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(element);
    range.collapse(false);
    selection.removeAllRanges();
    selection.addRange(range);
  }

  function setTextboxText(textbox, text) {
    textbox.focus();
    placeCaretAtEnd(textbox);
    try {
      const clipboardData = new DataTransfer();
      clipboardData.setData("text/plain", text);
      textbox.dispatchEvent(new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData }));
    } catch {
      document.execCommand("insertText", false, text);
    }
    textbox.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
  }

  /** Fill text into reply composer (text input only, no clicks) */
  async function fillReplyDraft({ tweetId, draftText }) {
    const text = normalizeText(draftText);
    if (!text) throw new Error("Draft is empty.");
    // Textbox should already be open (click handled by CDP side)
    let textbox = findReplyTextbox(tweetId);
    if (!textbox) {
      // Some navigation may have cleared it; wait briefly
      textbox = await waitForReplyTextbox(5000, tweetId);
    }
    if (!textbox) throw new Error("Verified reply textbox was not found.");
    setTextboxText(textbox, text);
    await wait(350);
    const actual = normalizeText(textbox.innerText || textbox.textContent);
    if (!actual.includes(text)) throw new Error("X did not accept the injected draft text.");
    return { ok: true, text: actual };
  }

  function getComposerText(tweetId = "") {
    const textbox = findReplyTextbox(tweetId);
    return normalizeText(textbox?.innerText || textbox?.textContent || "");
  }

  function getReplyComposerRoot(tweetId = "") {
    const textbox = findReplyTextbox(tweetId);
    if (!textbox) return null;
    return composerRootForTextbox(textbox);
  }

  function markReplyPhotoInput(tweetId = "") {
    const root = getReplyComposerRoot(tweetId);
    if (!root) return { error: "Reply composer was not found." };
    document.querySelectorAll('input[data-hermes-reply-photo-input="1"]').forEach((input) => {
      input.removeAttribute("data-hermes-reply-photo-input");
    });
    const inputs = [...root.querySelectorAll('input[type="file"]')].filter((input) => {
      const accept = (input.getAttribute("accept") || "").toLowerCase();
      return accept.includes("image") || accept.includes(".png") || accept.includes(".jpg") || accept.includes(".jpeg") || accept.includes(".webp");
    });
    const input = inputs[0] || root.querySelector('input[type="file"]');
    if (!input) return { error: "Photo file input was not found." };
    input.setAttribute("data-hermes-reply-photo-input", "1");
    return { ok: true, accept: input.getAttribute("accept") || "" };
  }

  function hasReplyPhotoPreview(tweetId = "") {
    const root = getReplyComposerRoot(tweetId);
    if (!root) return false;
    return Boolean(root.querySelector('[data-testid="attachments"], [data-testid="tweetPhoto"], img[src^="blob:"]'));
  }

  /** Check if reply was posted (no clicks), longer timeout for reliability */
  async function waitForPostConfirmation(timeoutMs = 15000, tweetId = "") {
    const textbox = findReplyTextbox(tweetId);
    const startedAt = Date.now();
    while (Date.now() - startedAt < timeoutMs) {
      const toast = document.querySelector('[data-testid="toast"]');
      if (toast && /sent|posted|已发送|已发布/i.test(toast.textContent || "")) return { ok: true, confirmed: "toast" };
      if (!textbox || !document.contains(textbox)) return { ok: true, confirmed: "composer-closed" };
      await wait(200);
    }
    return { ok: true, confirmed: "clicked-unconfirmed" };
  }

  window.__xHermesAutoReply = {
    ensureForYouTimeline,
    scanCandidates,
    getReplyState,
    getReplyButtonInfo,
    getSubmitButtonInfo,
    fillReplyDraft,
    getComposerText,
    markReplyPhotoInput,
    hasReplyPhotoPreview,
    waitForPostConfirmation,
    extractVisibleTweets: async () => {
      const byId = new Map();
      collectCandidates(byId);
      return [...byId.values()];
    }
  };

  return { ok: true, helper: "__xHermesAutoReply" };
})();
