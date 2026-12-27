(() => {
  const normalize = (value) => String(value || "").replace(/\s+/g, " ").trim();

  function visible(element) {
    if (!element) return false;
    const rect = element.getBoundingClientRect();
    const style = window.getComputedStyle(element);
    return rect.width > 0 && rect.height > 0 && style.visibility !== "hidden" && style.display !== "none";
  }

  function statusId(article) {
    const href = article.querySelector('a[href*="/status/"]')?.getAttribute("href") || "";
    return href.match(/\/status\/(\d+)/)?.[1] || "";
  }

  function clickPoint(element, selector) {
    if (!visible(element)) return { ok: false, error: "Element is not visible.", selector };
    if (element.disabled || element.getAttribute("aria-disabled") === "true") {
      return { ok: false, error: "Element is disabled.", selector };
    }
    element.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
    const rect = element.getBoundingClientRect();
    const x = Math.round(Math.min(Math.max(rect.left + rect.width / 2, 1), window.innerWidth - 1));
    const y = Math.round(Math.min(Math.max(rect.top + rect.height / 2, 1), window.innerHeight - 1));
    const hit = document.elementFromPoint(x, y);
    if (!hit || (hit !== element && !element.contains(hit) && !hit.contains(element))) {
      return { ok: false, error: "Element is covered.", selector };
    }
    return { ok: true, x, y, selector };
  }

  function isPromoted(article) {
    const text = normalize(article.innerText || article.textContent).toLowerCase();
    return /(^|\s)(promoted|ad)(\s|$)|推广|赞助/.test(text);
  }

  function extract(article) {
    const id = statusId(article);
    if (!id) return null;
    const href = article.querySelector('a[href*="/status/"]')?.getAttribute("href") || "";
    const authorHref = article.querySelector('a[href^="/"][role="link"]')?.getAttribute("href") || "";
    const authorHandle = authorHref.match(/^\/([^/]+)$/)?.[1] || "";
    const likeButton = article.querySelector('[data-testid="like"], [data-testid="unlike"]');
    const text = normalize(article.querySelector('[data-testid="tweetText"]')?.innerText || "");
    return {
      id,
      url: href ? new URL(href, window.location.origin).toString() : "",
      authorHandle,
      text,
      promoted: isPromoted(article),
      likeState: likeButton?.getAttribute("data-testid") || "",
      visible: visible(article)
    };
  }

  function visiblePosts() {
    const seen = new Set();
    return [...document.querySelectorAll('article[data-testid="tweet"]')]
      .map(extract)
      .filter((post) => post && post.visible && !seen.has(post.id) && (seen.add(post.id) || true));
  }

  function getLikeInfo(tweetId) {
    const article = [...document.querySelectorAll('article[data-testid="tweet"]')]
      .find((item) => statusId(item) === String(tweetId));
    if (!article) return { ok: false, error: "Tweet is not visible." };
    const button = article.querySelector('[data-testid="like"], [data-testid="unlike"]');
    const state = button?.getAttribute("data-testid") || "";
    if (state === "unlike") return { ok: false, error: "Tweet is already liked.", alreadyLiked: true };
    if (state !== "like") return { ok: false, error: "Like button was not found." };
    return { ...clickPoint(button, '[data-testid="like"]'), tweetId: String(tweetId) };
  }

  function isLiked(tweetId) {
    const article = [...document.querySelectorAll('article[data-testid="tweet"]')]
      .find((item) => statusId(item) === String(tweetId));
    return Boolean(article?.querySelector('[data-testid="unlike"]'));
  }

  function getFollowInfo(tweetId) {
    const article = [...document.querySelectorAll('article[data-testid="tweet"]')]
      .find((item) => statusId(item) === String(tweetId));
    if (!article) return { ok: false, error: "Tweet is not visible." };
    const button = article.querySelector('[data-testid$="-follow"]');
    if (!button) return { ok: false, error: "Follow button was not found." };
    return { ...clickPoint(button, '[data-testid$="-follow"]'), tweetId: String(tweetId) };
  }

  function isFollowing(tweetId) {
    const article = [...document.querySelectorAll('article[data-testid="tweet"]')]
      .find((item) => statusId(item) === String(tweetId));
    return Boolean(article?.querySelector('[data-testid$="-unfollow"]'));
  }

  function getProfileFollowInfo() {
    const button = document.querySelector('[data-testid$="-follow"]');
    if (!button) return { ok: false, error: "Profile follow button was not found." };
    return clickPoint(button, '[data-testid$="-follow"]');
  }

  function isProfileFollowing() {
    return Boolean(document.querySelector('[data-testid$="-unfollow"]'));
  }

  function scrollByAmount(amount) {
    window.scrollBy({ top: Number(amount) || 800, left: 0, behavior: "auto" });
    const column = document.querySelector('[data-testid="primaryColumn"]');
    if (column) column.scrollTop += Number(amount) || 800;
    return { ok: true, posts: visiblePosts().length };
  }

  window.__xAutoEngagement = { visiblePosts, getLikeInfo, isLiked, getFollowInfo, isFollowing, getProfileFollowInfo, isProfileFollowing, scrollByAmount };
  return { ok: true, helper: "__xAutoEngagement" };
})();
