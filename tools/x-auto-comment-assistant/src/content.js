(() => {
  const MESSAGE_TYPES = {
    GET_VISIBLE_TWEETS: "GET_VISIBLE_TWEETS",
    FILL_REPLY_DRAFT: "FILL_REPLY_DRAFT",
    SCROLL_TO_TWEET: "SCROLL_TO_TWEET",
    GET_REPLIES: "GET_REPLIES",
    AUTO_ANALYZE_REPLIES: "AUTO_ANALYZE_REPLIES",
    AUTO_ANALYZE_POSTS: "AUTO_ANALYZE_POSTS",
    AUTO_ANALYZE_COMPETITOR: "AUTO_ANALYZE_COMPETITOR",
    FETCH_IMAGE_BASE64: "FETCH_IMAGE_BASE64",
    PING: "PING",
    SCAN_AUTO_COMMENT_CANDIDATES: "SCAN_AUTO_COMMENT_CANDIDATES",
    POST_REPLY: "POST_REPLY"
  };

  function normalizeText(value) {
    return (value || "").replace(/\s+/g, " ").trim();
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
      K: 1_000,
      k: 1_000,
      M: 1_000_000,
      m: 1_000_000,
      B: 1_000_000_000,
      b: 1_000_000_000,
      千: 1_000,
      万: 10_000,
      萬: 10_000,
      亿: 100_000_000,
      億: 100_000_000
    };

    return Math.round(number * (multipliers[suffix] || 1));
  }

  function getMetric(article, testId) {
    const element = article.querySelector(`[data-testid="${testId}"]`);
    if (!element) return 0;

    const ariaLabel = element.getAttribute("aria-label") || "";
    const visibleText = element.textContent || "";
    return parseCount(ariaLabel || visibleText);
  }

  function getViewCount(article) {
    try {
      const analyticsLink = article.querySelector('a[href*="/analytics"]');
      if (analyticsLink) {
        const ariaLabel = analyticsLink.getAttribute("aria-label") || "";
        if (ariaLabel) return parseCount(ariaLabel);
      }
    } catch (e) { /* ignore, view count is optional */ }
    return 0;
  }

  function getTweetText(article) {
    const textBlocks = [...article.querySelectorAll('[data-testid="tweetText"]')]
      .map((node) => normalizeText(node.innerText || node.textContent))
      .filter(Boolean);

    return normalizeText(textBlocks.join("\n"));
  }

  function getTweetUrl(article) {
    const timeLink = article.querySelector('a[href*="/status/"]:has(time)');
    const fallbackLink = article.querySelector('a[href*="/status/"]');
    const href = timeLink?.getAttribute("href") || fallbackLink?.getAttribute("href") || "";
    if (!href) return "";

    try {
      return new URL(href, window.location.origin).toString();
    } catch {
      return "";
    }
  }

  function getTweetId(tweetUrl) {
    const match = tweetUrl.match(/\/status\/(\d+)/);
    return match?.[1] || tweetUrl || crypto.randomUUID();
  }

  function getAuthor(article) {
    const userName = article.querySelector('[data-testid="User-Name"]');
    const text = normalizeText(userName?.innerText || userName?.textContent || "");
    const handleMatch = text.match(/@([A-Za-z0-9_]+)/);
    const authorHandle = handleMatch ? `@${handleMatch[1]}` : "";

    let authorName = text;
    if (authorHandle) {
      authorName = normalizeText(text.split(authorHandle)[0]);
    }

    return {
      authorName,
      authorHandle
    };
  }

  function getMediaItems(article) {
    const photoContainers = article.querySelectorAll("[data-testid=\"tweetPhoto\"]");
    const images = [...photoContainers].flatMap((container) =>
      [...container.querySelectorAll("img[src*=\"pbs.twimg.com\"]")]
    );
    if (!images.length) {
      const fallback = [...article.querySelectorAll("img[src*=\"pbs.twimg.com/media\"]")]
        .filter((img) => {
          const src = img.getAttribute("src") || "";
          const alt = img.getAttribute("alt") || "";
          if (/profile|avatar/i.test(src) || /profile|avatar/i.test(alt)) return false;
          return !img.closest("[data-testid=\"UserAvatar\"]");
        });
      images.push(...fallback);
    }

    const firstImage = images[0];
    const imageUrl = firstImage?.getAttribute("src") || firstImage?.currentSrc || "";
    const altText = normalizeText(firstImage?.getAttribute("alt") || "");
    const imageUrls = [...new Set(images.map((img) => img.getAttribute("src") || img.currentSrc || "").filter(Boolean))];

    const videoElement = article.querySelector("video, [data-testid=\"videoPlayer\"]");
    const hasVideo = Boolean(videoElement);

    const gifElement = article.querySelector("[src*=\".gif\"]");
    const hasGif = Boolean(gifElement);

    if (!imageUrl && !hasVideo && !hasGif) return null;

    return { imageUrl, imageUrls, altText, imageCount: images.length, hasVideo, hasGif };
  }

  function getTimestamp(article) {
    const time = article.querySelector("time");
    return time?.getAttribute("datetime") || "";
  }

  function extractImageFromPage(url) {
    try {
      // Find the <img> element matching this URL in the page
      const imgs = [...document.querySelectorAll("img[src*=\"pbs.twimg.com\"]")];
      const img = imgs.find((el) => el.src === url || el.currentSrc === url) || imgs[0];
      if (!img || !img.complete || img.naturalWidth === 0) return "";

      const canvas = document.createElement("canvas");
      canvas.width = img.naturalWidth;
      canvas.height = img.naturalHeight;
      const ctx = canvas.getContext("2d");
      ctx.drawImage(img, 0, 0);
      // toDataURL may throw SecurityError if canvas is tainted by CORS
      return canvas.toDataURL("image/jpeg", 0.9);
    } catch (error) {
      console.warn("[X Reply Assistant] canvas extraction failed:", error.message);
      return "";
    }
  }

  async function imageUrlToBase64(url) {
    if (!url) return "";

    // Strategy 1: delegate to background service worker (has host_permissions)
    try {
      const response = await chrome.runtime.sendMessage({
        type: MESSAGE_TYPES.FETCH_IMAGE_BASE64,
        url: url
      });
      if (response?.ok && response.base64) {
        console.log("[X Reply Assistant] background fetch succeeded, base64 length:", response.base64.length);
        return response.base64;
      }
      console.warn("[X Reply Assistant] background fetch returned no data:", response?.error);
    } catch (error) {
      console.warn("[X Reply Assistant] background fetch message failed:", error.message);
    }

    // Strategy 2: extract directly from page DOM via canvas (no network needed)
    const canvasResult = extractImageFromPage(url);
    if (canvasResult && canvasResult.startsWith("data:image/")) {
      console.log("[X Reply Assistant] canvas extraction succeeded, base64 length:", canvasResult.length);
      return canvasResult;
    }

    return "";
  }

  function extractTweet(article, options = {}) {
    const text = getTweetText(article);
    const tweetUrl = getTweetUrl(article);

    if (!tweetUrl) return null;
    if (!text && !options.allowEmptyText) return null;

    const { authorName, authorHandle } = getAuthor(article);

    const tweet = {
      id: getTweetId(tweetUrl),
      authorName,
      authorHandle,
      text,
      tweetUrl,
      replyCount: getMetric(article, "reply"),
      repostCount: getMetric(article, "retweet"),
      likeCount: getMetric(article, "like"),
      viewCount: getViewCount(article),
      hasVideo: false,
      hasGif: false,
      firstImageUrl: "",
      imageUrls: [],
      imageBase64: "",
      imageCount: 0,
      imageAltText: "",
      timestamp: getTimestamp(article)
    };
    const media = getMediaItems(article);
    if (media) {
      tweet.hasVideo = media.hasVideo;
      tweet.hasGif = media.hasGif;
      tweet.firstImageUrl = media.imageUrl;
      tweet.imageUrls = media.imageUrls || (media.imageUrl ? [media.imageUrl] : []);
      tweet.imageCount = media.imageCount;
      tweet.imageAltText = media.altText;
    }
    const maleInterest = calculateMaleInterest(tweet);
    tweet.maleInterestScore = maleInterest.score;
    tweet.maleInterestReasons = maleInterest.reasons;
    return tweet;
  }

  function calculateMaleInterest(tweet) {
    const text = normalizeText(tweet.text).toLowerCase();
    let score = 0;
    const reasons = [];

    const topicRules = [
      { label: "体育", weight: 35, pattern: /(football|soccer|nba|nfl|ufc|boxing|f1|world cup|champions league|premier league|messi|ronaldo|beckham|lebron|curry|世界杯|足球|篮球|拳击|格斗|赛车|贝克汉姆|梅西|罗纳尔多)/i },
      { label: "游戏/科技", weight: 28, pattern: /(gaming|game|xbox|playstation|ps5|steam|gpu|ai|tesla|iphone|android|crypto|bitcoin|游戏|电竞|显卡|科技|特斯拉|比特币)/i },
      { label: "汽车/机械", weight: 26, pattern: /(car|cars|truck|bmw|benz|mercedes|porsche|ferrari|lamborghini|engine|motorcycle|auto|汽车|跑车|摩托|发动机)/i },
      { label: "健身/身材", weight: 22, pattern: /(gym|workout|fitness|abs|body|fit|健身|身材|腹肌|训练)/i },
      { label: "颜值/自拍", weight: 18, pattern: /(selfie|cute|hot|pretty|beautiful|girl|woman|fit check|自拍|美女|漂亮|可爱|身材|穿搭)/i },
      { label: "竞争/争议", weight: 14, pattern: /(debate|goat|vs|better|worst|rank|take|controversial|谁更|排名|争议|最强|对比)/i }
    ];

    for (const rule of topicRules) {
      if (rule.pattern.test(text)) {
        score += rule.weight;
        reasons.push(rule.label);
      }
    }

    if (tweet.hasVideo) {
      score += 12;
      reasons.push("视频");
    }
    if (tweet.firstImageUrl) {
      score += 8;
      reasons.push("图片");
    }

    score += Math.min(25, Math.log10((tweet.replyCount || 0) + 1) * 10);
    score += Math.min(18, Math.log10((tweet.likeCount || 0) + 1) * 6);
    score += Math.min(12, Math.log10((tweet.repostCount || 0) + 1) * 5);

    const viewCount = tweet.viewCount || 0;
    if (viewCount > 0) {
      const engagementRate = ((tweet.replyCount || 0) * 4 + (tweet.likeCount || 0) + (tweet.repostCount || 0) * 3) / viewCount;
      score += Math.min(20, engagementRate * 200);
    }

    return {
      score: Math.round(score),
      reasons: [...new Set(reasons)].slice(0, 4)
    };
  }

  function isBlockedPromoTweet(tweet) {
    const handle = (tweet.authorHandle || "").toLowerCase();
    const name = normalizeText(tweet.authorName).toLowerCase();
    const blockedHandles = new Set([
      "@xdevelopers"
    ]);

    if (blockedHandles.has(handle)) return true;
    return handle === "@xdevelopers" || (name === "developers" && handle.includes("xdevelopers"));
  }

  function getProfileHandleFromPath() {
    const match = window.location.pathname.match(/^\/([^\/?#]+)/);
    const username = match?.[1] || "";
    if (!username || ["home", "i", "compose", "explore", "notifications", "messages", "search"].includes(username)) return "";
    return `@${username}`.toLowerCase();
  }

  function isCompetitorProfileContext() {
    const path = window.location.pathname;
    return Boolean(getProfileHandleFromPath()) && !/\/status\/\d+/.test(path) && !/\/with_replies/.test(path);
  }

  function calculateCompetitorPostScore(tweet) {
    const replies = tweet.replyCount || 0;
    const reposts = tweet.repostCount || 0;
    const likes = tweet.likeCount || 0;
    const views = tweet.viewCount || 0;
    const weightedEngagement = replies * 5 + reposts * 4 + likes;
    const viewBoost = views > 0 ? Math.log10(views + 1) * 18 : 0;
    const engagementRate = views > 0 ? Math.min(80, ((replies * 5 + reposts * 4 + likes) / views) * 1000) : 0;
    const mediaBoost = (tweet.imageUrls || []).length ? 8 : tweet.hasVideo ? 6 : 0;
    return Math.round(weightedEngagement + viewBoost + engagementRate + mediaBoost);
  }

  function collectCompetitorTweets(profileHandle) {
    const articles = [...document.querySelectorAll('article[data-testid="tweet"]')];
    const tweets = [];

    for (const article of articles) {
      const tweet = extractTweet(article);
      if (!tweet || !tweet.id) continue;
      if (profileHandle && (tweet.authorHandle || "").toLowerCase() !== profileHandle) continue;
      if (isBlockedPromoTweet(tweet)) continue;
      tweet.competitorScore = calculateCompetitorPostScore(tweet);
      tweets.push(tweet);
    }

    return tweets;
  }

  function collectProfilePosts(profileHandle) {
    const articles = [...document.querySelectorAll('article[data-testid="tweet"]')];
    const posts = [];

    for (let index = 0; index < articles.length; index++) {
      const article = articles[index];
      const tweet = extractTweet(article, { allowEmptyText: true });
      if (!tweet || !tweet.id) continue;
      if (profileHandle && (tweet.authorHandle || "").toLowerCase() !== profileHandle) continue;
      if (isBlockedPromoTweet(tweet)) continue;
      if (hasExplicitReplyContext(article)) continue;
      if (hasParentTweetImmediatelyBefore(article, articles, index, profileHandle)) continue;
      posts.push(tweet);
    }

    return posts;
  }

  function getVisibleProfilePostSignature(profileHandle) {
    return collectProfilePosts(profileHandle)
      .map(function(tweet) { return tweet.id; })
      .join("|");
  }

  async function autoAnalyzeCompetitor() {
    if (!isCompetitorProfileContext()) {
      return { ok: false, error: "请在竞品账号主页的 Posts 页面使用。" };
    }

    const profileHandle = getProfileHandleFromPath();
    const postsById = new Map();
    let stalledCount = 0;
    let previousScrollTop = getPageScrollTop();
    let previousScrollHeight = getPageScrollHeight();
    let previousVisibleSignature = getVisibleCompetitorTweetSignature(profileHandle);
    let previousCollectedCount = 0;
    let scrollCount = 0;
    let stoppedReason = "max-scrolls";
    const maxScrolls = 600;
    const maxStalledAtBottomScrolls = 18;
    const maxStalledAwayFromBottomScrolls = 60;
    let stalledAwayFromBottomCount = 0;

    for (const tweet of collectCompetitorTweets(profileHandle)) {
      postsById.set(tweet.id, tweet);
    }
    previousCollectedCount = postsById.size;

    for (let i = 0; i < maxScrolls; i++) {
      scrollCount++;
      scrollPageBy(getRandomReplyScrollAmount());
      await wait(randomBetween(1400, 3200));

      for (const tweet of collectCompetitorTweets(profileHandle)) {
        postsById.set(tweet.id, tweet);
      }

      const currentScrollTop = getPageScrollTop();
      const currentScrollHeight = getPageScrollHeight();
      const currentVisibleSignature = getVisibleCompetitorTweetSignature(profileHandle);
      const currentCollectedCount = postsById.size;
      const bottomGap = getPageBottomGap();
      const nearBottom = bottomGap <= Math.max((window.innerHeight || 900) * 2, 1800);
      const loading = isTimelineLoading();
      const madeProgress =
        currentCollectedCount > previousCollectedCount ||
        Math.abs(currentScrollHeight - previousScrollHeight) > 8 ||
        Math.abs(currentScrollTop - previousScrollTop) > 8 ||
        currentVisibleSignature !== previousVisibleSignature;

      if (madeProgress) {
        stalledCount = 0;
        stalledAwayFromBottomCount = 0;
        previousCollectedCount = currentCollectedCount;
        previousScrollHeight = currentScrollHeight;
        previousScrollTop = currentScrollTop;
        previousVisibleSignature = currentVisibleSignature;
      } else {
        if (loading) {
          await wait(randomBetween(2200, 4200));
          continue;
        }

        if (!nearBottom) {
          stalledAwayFromBottomCount++;
          forceScrollReplyPageForward();
          await wait(randomBetween(2400, 5200));
          for (const tweet of collectCompetitorTweets(profileHandle)) {
            postsById.set(tweet.id, tweet);
          }
          const afterForceSignature = getVisibleCompetitorTweetSignature(profileHandle);
          if (postsById.size > currentCollectedCount || afterForceSignature !== currentVisibleSignature) {
            stalledCount = 0;
            previousCollectedCount = postsById.size;
            previousScrollHeight = getPageScrollHeight();
            previousScrollTop = getPageScrollTop();
            previousVisibleSignature = afterForceSignature;
            continue;
          }
          if (stalledAwayFromBottomCount >= maxStalledAwayFromBottomScrolls) {
            stoppedReason = "stalled-before-bottom";
            break;
          }
          continue;
        }

        stalledCount++;
        await wait(randomBetween(1700, 3600));
        for (const tweet of collectCompetitorTweets(profileHandle)) {
          postsById.set(tweet.id, tweet);
        }
        if (postsById.size > currentCollectedCount) {
          stalledCount = 0;
          previousCollectedCount = postsById.size;
        }
        if (stalledCount >= maxStalledAtBottomScrolls) {
          stoppedReason = "bottom";
          break;
        }
      }
    }

    const posts = [...postsById.values()]
      .sort((left, right) => (right.competitorScore || 0) - (left.competitorScore || 0))
      .slice(0, 10);

    return {
      ok: true,
      profileHandle,
      profileUrl: window.location.href,
      collectedCount: postsById.size,
      scrollCount,
      stoppedReason,
      reachedBottom: stoppedReason === "bottom",
      bottomGap: getPageBottomGap(),
      posts
    };
  }

  async function autoAnalyzePosts() {
    if (!isCompetitorProfileContext()) {
      return { ok: false, error: "请在账号主页的 Posts 页面使用，不要在单条帖子或 Replies 页面使用。" };
    }

    const profileHandle = getProfileHandleFromPath();
    const postsById = new Map();
    let stalledCount = 0;
    let previousScrollTop = getPageScrollTop();
    let previousScrollHeight = getPageScrollHeight();
    let previousVisibleSignature = getVisibleProfilePostSignature(profileHandle);
    let previousCollectedCount = 0;
    let scrollCount = 0;
    let stoppedReason = "max-scrolls";
    const maxScrolls = 240;
    const maxStalledAtBottomScrolls = 8;
    const maxStalledAwayFromBottomScrolls = 12;
    let stalledAwayFromBottomCount = 0;

    for (const tweet of collectProfilePosts(profileHandle)) {
      postsById.set(tweet.id, tweet);
    }
    previousCollectedCount = postsById.size;

    for (let i = 0; i < maxScrolls; i++) {
      scrollCount++;
      scrollPageBy(getRandomReplyScrollAmount());
      await wait(randomBetween(1400, 3200));

      for (const tweet of collectProfilePosts(profileHandle)) {
        postsById.set(tweet.id, tweet);
      }

      const currentScrollTop = getPageScrollTop();
      const currentScrollHeight = getPageScrollHeight();
      const currentVisibleSignature = getVisibleProfilePostSignature(profileHandle);
      const currentCollectedCount = postsById.size;
      const bottomGap = getPageBottomGap();
      const nearBottom = bottomGap <= Math.max((window.innerHeight || 900) * 2, 1800);
      const loading = isTimelineLoading();
      const madeProgress =
        currentCollectedCount > previousCollectedCount ||
        Math.abs(currentScrollHeight - previousScrollHeight) > 8 ||
        Math.abs(currentScrollTop - previousScrollTop) > 8 ||
        currentVisibleSignature !== previousVisibleSignature;

      if (madeProgress) {
        stalledCount = 0;
        stalledAwayFromBottomCount = 0;
        previousCollectedCount = currentCollectedCount;
        previousScrollHeight = currentScrollHeight;
        previousScrollTop = currentScrollTop;
        previousVisibleSignature = currentVisibleSignature;
      } else {
        if (loading) {
          await wait(randomBetween(2200, 4200));
          continue;
        }

        if (!nearBottom) {
          stalledAwayFromBottomCount++;
          forceScrollReplyPageForward();
          await wait(randomBetween(2400, 5200));
          for (const tweet of collectProfilePosts(profileHandle)) {
            postsById.set(tweet.id, tweet);
          }
          const afterForceSignature = getVisibleProfilePostSignature(profileHandle);
          if (postsById.size > currentCollectedCount || afterForceSignature !== currentVisibleSignature || getPageScrollTop() !== currentScrollTop) {
            stalledCount = 0;
            previousCollectedCount = postsById.size;
            previousScrollHeight = getPageScrollHeight();
            previousScrollTop = getPageScrollTop();
            previousVisibleSignature = afterForceSignature;
            continue;
          }
          if (stalledAwayFromBottomCount >= maxStalledAwayFromBottomScrolls) {
            stoppedReason = "stalled-before-bottom";
            break;
          }
          continue;
        }

        stalledCount++;
        await wait(randomBetween(1700, 3600));
        for (const tweet of collectProfilePosts(profileHandle)) {
          postsById.set(tweet.id, tweet);
        }
        const lateSignature = getVisibleProfilePostSignature(profileHandle);
        if (postsById.size > currentCollectedCount || lateSignature !== currentVisibleSignature) {
          stalledCount = 0;
          previousCollectedCount = postsById.size;
          previousScrollHeight = getPageScrollHeight();
          previousScrollTop = getPageScrollTop();
          previousVisibleSignature = lateSignature;
          continue;
        }
        if (stalledCount >= maxStalledAtBottomScrolls) {
          stoppedReason = "bottom-confirmed";
          break;
        }
      }
    }

    const posts = [...postsById.values()].sort((a, b) => {
      const ea = a.likeCount + a.repostCount * 2 + a.replyCount;
      const eb = b.likeCount + b.repostCount * 2 + b.replyCount;
      return eb - ea;
    });

    return {
      ok: true,
      posts,
      profileHandle,
      profileUrl: window.location.href,
      totalBeforeFilter: document.querySelectorAll('article[data-testid="tweet"]').length,
      scrollCount,
      stoppedReason,
      reachedBottom: stoppedReason === "bottom-confirmed",
      bottomGap: getPageBottomGap()
    };
  }

  function isRepliesContext() {
    const path = window.location.pathname;
    return /\/status\/\d+/.test(path) || /\/with_replies/.test(path);
}

function getScrollablePageElement() {
    const candidates = [
        document.querySelector('[data-testid="primaryColumn"]'),
        document.querySelector('main[role="main"]'),
        document.scrollingElement,
        document.documentElement,
        document.body
    ].filter(Boolean);

    return candidates.find(function(element) {
        return element.scrollHeight > element.clientHeight;
    }) || document.scrollingElement || document.documentElement || document.body;
}

function getPageScrollTop() {
    return Math.max(
        window.scrollY || 0,
        document.body ? document.body.scrollTop : 0,
        document.documentElement ? document.documentElement.scrollTop : 0,
        document.scrollingElement ? document.scrollingElement.scrollTop : 0
    );
}

function getPageScrollHeight() {
    return Math.max(
        document.body ? document.body.scrollHeight : 0,
        document.documentElement ? document.documentElement.scrollHeight : 0,
        document.scrollingElement ? document.scrollingElement.scrollHeight : 0
    );
}

function getPageBottomGap() {
    return Math.max(0, getPageScrollHeight() - getPageScrollTop() - (window.innerHeight || 0));
}

function scrollPageBy(amount) {
    const before = getPageScrollTop();
    if (typeof window.scrollBy === "function") {
        window.scrollBy({ top: amount, left: 0, behavior: "auto" });
        const after = getPageScrollTop();
        if (Math.abs(after - before) > 2) return after;
    }

    const scrollable = getScrollablePageElement();
    if (scrollable) scrollable.scrollTop += amount;
    return getPageScrollTop();
}

function scrollPageToBottom() {
    const height = getPageScrollHeight();
    const before = getPageScrollTop();
    if (typeof window.scrollTo === "function") {
        window.scrollTo({ top: height, left: 0, behavior: "auto" });
        const after = getPageScrollTop();
        if (Math.abs(after - before) > 2) return after;
    }

    const scrollable = getScrollablePageElement();
    if (scrollable) scrollable.scrollTop = height;
    return getPageScrollTop();
}

function forceScrollPageForward() {
    const amount = Math.max((window.innerHeight || 900) * 2.5, 2200);
    const top = scrollPageBy(amount);
    try {
        window.dispatchEvent(new WheelEvent("wheel", { bubbles: true, cancelable: true, deltaY: amount }));
        document.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, cancelable: true, key: "PageDown", code: "PageDown" }));
    } catch {
    }
    return top;
}

function randomBetween(min, max) {
    return Math.floor(min + Math.random() * (max - min + 1));
}

function getRandomReplyScrollAmount() {
    const viewport = window.innerHeight || 900;
    return Math.max(randomBetween(Math.round(viewport * 1.45), Math.round(viewport * 2.75)), 1500);
}

function getRandomForceReplyScrollAmount() {
    const viewport = window.innerHeight || 900;
    return Math.max(randomBetween(Math.round(viewport * 3.0), Math.round(viewport * 5.0)), 2800);
}

function forceScrollReplyPageForward() {
    const amount = getRandomForceReplyScrollAmount();
    const top = scrollPageBy(amount);
    try {
        window.dispatchEvent(new WheelEvent("wheel", { bubbles: true, cancelable: true, deltaY: amount }));
        document.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, cancelable: true, key: "PageDown", code: "PageDown" }));
    } catch {
    }
    return top;
}

function getVisibleCompetitorTweetSignature(profileHandle) {
    return collectCompetitorTweets(profileHandle)
        .map(function(tweet) { return tweet.id; })
        .join("|");
}

function isTimelineLoading() {
    return [...document.querySelectorAll('[role="progressbar"], [aria-label*="Loading"], [aria-label*="加载"]')]
        .some(function(element) {
            const rect = element.getBoundingClientRect();
            return rect.width > 0 && rect.height > 0;
        });
}

function hasExplicitReplyContext(article) {
    const text = normalizeText(article.innerText || article.textContent || "");
    return /(replying to|回复给|回覆給|回覆给|返信先|en respuesta a|en réponse à|antwort an|in risposta a|respondendo a|em resposta a)/i.test(text);
}

function hasThreadConnector(article) {
    const cell = article.closest('[data-testid="cellInnerDiv"]') || article.parentElement;
    if (!cell) return false;

    return [...cell.querySelectorAll("div")].some(function(element) {
        const rect = element.getBoundingClientRect();
        if (rect.width <= 0 || rect.width > 4 || rect.height < 18) return false;

        const style = window.getComputedStyle(element);
        const color = style.backgroundColor || "";
        return /rgb\(207,\s*217,\s*222\)|rgb\(239,\s*243,\s*244\)|rgba\(15,\s*20,\s*25,\s*0\.[12]\)/i.test(color);
    });
}

function hasParentTweetImmediatelyBefore(article, allArticles, index, myHandle) {
    if (index <= 0) return false;
    const previousArticle = allArticles[index - 1];
    if (!previousArticle) return false;

    const previousTweet = extractTweet(previousArticle);
    if (!previousTweet || !previousTweet.authorHandle) return false;

    const previousHandle = previousTweet.authorHandle.toLowerCase();
    if (previousHandle === myHandle) return false;

    const currentRect = article.getBoundingClientRect();
    const previousRect = previousArticle.getBoundingClientRect();
    const verticalGap = currentRect.top - previousRect.bottom;
    return verticalGap >= -16 && verticalGap <= 96;
}

function getParentTweetImmediatelyBefore(article, allArticles, index, myHandle) {
    if (index <= 0) return null;
    const previousArticle = allArticles[index - 1];
    if (!previousArticle) return null;

    const previousTweet = extractTweet(previousArticle, { allowEmptyText: true });
    if (!previousTweet || !previousTweet.id) return null;

    const previousHandle = (previousTweet.authorHandle || "").toLowerCase();
    if (myHandle && previousHandle === myHandle && !hasExplicitReplyContext(article)) return null;

    const currentRect = article.getBoundingClientRect();
    const previousRect = previousArticle.getBoundingClientRect();
    const verticalGap = currentRect.top - previousRect.bottom;
    const closeEnough = verticalGap >= -16 && verticalGap <= 96;
    if (!closeEnough && !hasThreadConnector(article)) return null;

    return previousTweet;
}

function attachParentTweetContext(tweet, parentTweet) {
    if (!tweet || !parentTweet) return tweet;

    tweet.parentTweetId = parentTweet.id || "";
    tweet.parentTweetText = parentTweet.text || "";
    tweet.parentTweetUrl = parentTweet.tweetUrl || "";
    tweet.parentTweetAuthorName = parentTweet.authorName || "";
    tweet.parentTweetAuthorHandle = parentTweet.authorHandle || "";
    tweet.parentTweetTimestamp = parentTweet.timestamp || "";
    tweet.parentTweet = {
        id: tweet.parentTweetId,
        text: tweet.parentTweetText,
        tweetUrl: tweet.parentTweetUrl,
        authorName: tweet.parentTweetAuthorName,
        authorHandle: tweet.parentTweetAuthorHandle,
        timestamp: tweet.parentTweetTimestamp
    };

    return tweet;
}

function isOwnReplyArticle(article, allArticles, index, myHandle) {
    if (hasExplicitReplyContext(article)) return true;
    if (hasParentTweetImmediatelyBefore(article, allArticles, index, myHandle)) return true;
    return hasThreadConnector(article);
}

function collectReplyTweets(myHandle, excludedTweetIds) {
    const handle = myHandle ? myHandle.toLowerCase() : "";
    const allArticles = [...document.querySelectorAll('article[data-testid="tweet"]')];
    const replies = [];

    for (let index = 0; index < allArticles.length; index++) {
        const article = allArticles[index];
        const tweet = extractTweet(article);
        if (!tweet || !tweet.id) continue;
        if (handle && (!tweet.authorHandle || tweet.authorHandle.toLowerCase() !== handle)) continue;
        if (handle && !isOwnReplyArticle(article, allArticles, index, handle)) continue;
        attachParentTweetContext(tweet, getParentTweetImmediatelyBefore(article, allArticles, index, handle));
        if (excludedTweetIds && excludedTweetIds.has(tweet.id)) continue;
        replies.push(tweet);
    }

    return { replies, totalBeforeFilter: allArticles.length };
}

function getVisibleReplyTweetSignature(myHandle, excludedTweetIds) {
    return collectReplyTweets(myHandle, excludedTweetIds)
        .replies
        .map(function(tweet) { return tweet.id; })
        .join("|");
}

async function collectRepliesIntoMap(repliesById, myHandle, excludedTweetIds) {
    const collected = collectReplyTweets(myHandle, excludedTweetIds);
    for (const tweet of collected.replies) {
        repliesById.set(tweet.id, tweet);
    }
    return collected;
}

async function probeForMoreRepliesAtBottom(repliesById, myHandle, excludedTweetIds, beforeSignature) {
    const beforeCount = repliesById.size;
    const beforeTop = getPageScrollTop();
    const beforeHeight = getPageScrollHeight();

    for (let attempt = 0; attempt < 4; attempt++) {
        forceScrollReplyPageForward();
        await new Promise(r => setTimeout(r, randomBetween(2600, 5600)));
        await collectRepliesIntoMap(repliesById, myHandle, excludedTweetIds);

        const afterSignature = getVisibleReplyTweetSignature(myHandle, excludedTweetIds);
        if (
            repliesById.size > beforeCount ||
            afterSignature !== beforeSignature ||
            Math.abs(getPageScrollHeight() - beforeHeight) > 8 ||
            Math.abs(getPageScrollTop() - beforeTop) > 8 ||
            isTimelineLoading()
        ) {
            return true;
        }

        try {
            document.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, cancelable: true, key: "End", code: "End" }));
        } catch {
        }
        await new Promise(r => setTimeout(r, randomBetween(1600, 3400)));
        await collectRepliesIntoMap(repliesById, myHandle, excludedTweetIds);

        if (repliesById.size > beforeCount || getVisibleReplyTweetSignature(myHandle, excludedTweetIds) !== beforeSignature) {
            return true;
        }
    }

    return false;
}

function getVisibleReplies(myHandle) {
    if (!isRepliesContext()) return [];
    const allArticles = [...document.querySelectorAll('article[data-testid="tweet"]')];
    const handle = myHandle ? myHandle.toLowerCase() : "";
    const replies = [];
    for (let index = 0; index < allArticles.length; index++) {
        const article = allArticles[index];
        const tweet = extractTweet(article);
        if (handle && (!tweet || !tweet.authorHandle || tweet.authorHandle.toLowerCase() !== handle)) continue;
        if (handle && !isOwnReplyArticle(article, allArticles, index, handle)) continue;
        if (tweet) {
            attachParentTweetContext(tweet, getParentTweetImmediatelyBefore(article, allArticles, index, handle));
            replies.push(tweet);
        }
    }
    replies.sort((a, b) => {
        const ea = a.likeCount + a.repostCount * 2 + a.replyCount;
        const eb = b.likeCount + b.repostCount * 2 + b.replyCount;
        return eb - ea;
    });
    return replies;
}

async function autoScrollAndAnalyze(myHandle) {
    if (!isRepliesContext()) return { ok: false, error: "Not on replies page" };
    if (document.querySelectorAll('article[data-testid="tweet"]').length === 0) return { ok: false, error: "No tweets found" };
    const repliesById = new Map();
    const excludedTweetIds = new Set();
    const initial = collectReplyTweets(myHandle);
    const initialReplies = initial.replies;
    for (const tweet of initialReplies) {
        if (!excludedTweetIds.has(tweet.id)) repliesById.set(tweet.id, tweet);
    }
    let stalledCount = 0;
    let stalledAwayFromBottomCount = 0;
    let scrollCount = 0;
    let stoppedReason = "max-scrolls";
    let previousCollectedCount = repliesById.size;
    let previousScrollTop = getPageScrollTop();
    let previousScrollHeight = getPageScrollHeight();
    let previousVisibleSignature = getVisibleReplyTweetSignature(myHandle, excludedTweetIds);
    const maxScrolls = 600;
    const maxStalledAtBottomScrolls = 12;
    const maxStalledAwayFromBottomScrolls = 45;

    for (let i = 0; i < maxScrolls; i++) {
        scrollCount++;
        scrollPageBy(getRandomReplyScrollAmount());
        await new Promise(r => setTimeout(r, randomBetween(1400, 3200)));
        await collectRepliesIntoMap(repliesById, myHandle, excludedTweetIds);
        const currentCollectedCount = repliesById.size;
        const currentScrollTop = getPageScrollTop();
        const currentScrollHeight = getPageScrollHeight();
        const currentVisibleSignature = getVisibleReplyTweetSignature(myHandle, excludedTweetIds);
        const bottomGap = getPageBottomGap();
        const nearBottom = bottomGap <= Math.max((window.innerHeight || 900) * 2, 1800);
        const loading = isTimelineLoading();
        const madeProgress =
            currentCollectedCount > previousCollectedCount ||
            Math.abs(currentScrollHeight - previousScrollHeight) > 8 ||
            Math.abs(currentScrollTop - previousScrollTop) > 8 ||
            currentVisibleSignature !== previousVisibleSignature;

        if (madeProgress) {
            stalledCount = 0;
            stalledAwayFromBottomCount = 0;
            previousCollectedCount = currentCollectedCount;
            previousScrollTop = currentScrollTop;
            previousScrollHeight = currentScrollHeight;
            previousVisibleSignature = currentVisibleSignature;
        } else {
            if (loading) {
                await new Promise(r => setTimeout(r, randomBetween(2200, 4200)));
                continue;
            }

            if (!nearBottom) {
                stalledAwayFromBottomCount++;
                forceScrollReplyPageForward();
                await new Promise(r => setTimeout(r, randomBetween(2400, 5200)));
                await collectRepliesIntoMap(repliesById, myHandle, excludedTweetIds);
                const forcedSignature = getVisibleReplyTweetSignature(myHandle, excludedTweetIds);
                if (repliesById.size > currentCollectedCount || getPageScrollTop() !== currentScrollTop || forcedSignature !== currentVisibleSignature) {
                    stalledCount = 0;
                    previousCollectedCount = repliesById.size;
                    previousScrollTop = getPageScrollTop();
                    previousScrollHeight = getPageScrollHeight();
                    previousVisibleSignature = forcedSignature;
                    continue;
                }
                if (stalledAwayFromBottomCount >= maxStalledAwayFromBottomScrolls) {
                    stoppedReason = "stalled-before-bottom";
                    break;
                }
                continue;
            }

            stalledCount++;
            await new Promise(r => setTimeout(r, randomBetween(1700, 3600)));
            await collectRepliesIntoMap(repliesById, myHandle, excludedTweetIds);
            const lateSignature = getVisibleReplyTweetSignature(myHandle, excludedTweetIds);
            if (repliesById.size > currentCollectedCount || lateSignature !== currentVisibleSignature) {
                stalledCount = 0;
                previousCollectedCount = repliesById.size;
                previousScrollTop = getPageScrollTop();
                previousScrollHeight = getPageScrollHeight();
                previousVisibleSignature = lateSignature;
                continue;
            }
            if (stalledCount >= maxStalledAtBottomScrolls) {
                const foundMore = await probeForMoreRepliesAtBottom(repliesById, myHandle, excludedTweetIds, lateSignature);
                if (foundMore) {
                    stalledCount = 0;
                    previousCollectedCount = repliesById.size;
                    previousScrollTop = getPageScrollTop();
                    previousScrollHeight = getPageScrollHeight();
                    previousVisibleSignature = getVisibleReplyTweetSignature(myHandle, excludedTweetIds);
                    continue;
                }
                stoppedReason = "bottom-confirmed";
                break;
            }
        }
    }
    const allArticles = [...document.querySelectorAll('article[data-testid="tweet"]')];
    const totalBeforeFilter = allArticles.length;

    if (repliesById.size === 0 && totalBeforeFilter > 0) {
        if (myHandle) {
            return { ok: false, error: "未找到自己的回复。请确认用户名 (" + myHandle + ") 正确，并在 /with_replies 页面使用。" };
        }
        return { ok: false, error: "未找到回复。" };
    }

    const replies = [...repliesById.values()];
    replies.sort((a, b) => {
        const ea = a.likeCount + a.repostCount * 2 + a.replyCount;
        const eb = b.likeCount + b.repostCount * 2 + b.replyCount;
        return eb - ea;
    });
    return {
        ok: true,
        replies,
        totalBeforeFilter,
        scrollCount,
        stoppedReason,
        reachedBottom: stoppedReason === "bottom-confirmed",
        bottomGap: getPageBottomGap()
    };
}

async function getVisibleTweets() {
    const articles = [...document.querySelectorAll('article[data-testid="tweet"]')];
    const byId = new Map();

    for (const article of articles) {
      const tweet = extractTweet(article);
      if (!tweet) continue;
      if (isBlockedPromoTweet(tweet)) continue;
      if (!tweet.firstImageUrl || tweet.hasVideo || tweet.hasGif) continue;

      if (tweet.firstImageUrl) {
        tweet.imageBase64 = await imageUrlToBase64(tweet.firstImageUrl);
      }

      byId.set(tweet.id, tweet);
    }

    return [...byId.values()].sort((left, right) => {
      const scoreDiff = (right.maleInterestScore || 0) - (left.maleInterestScore || 0);
      if (scoreDiff) return scoreDiff;
      return right.replyCount - left.replyCount;
    });
  }

  function collectAutoCommentCandidates(byId) {
    const articles = [...document.querySelectorAll('article[data-testid="tweet"]')];
    for (const article of articles) {
      const tweet = extractTweet(article);
      if (!tweet || !tweet.id || !tweet.tweetUrl || !tweet.text) continue;
      if (isBlockedPromoTweet(tweet)) continue;
      byId.set(tweet.id, tweet);
    }
  }

  async function scanAutoCommentCandidates({ maxScrolls = 5, candidateLimit = 10 } = {}) {
    const byId = new Map();
    const scrolls = Math.min(30, Math.max(0, Number.parseInt(maxScrolls, 10) || 0));
    const limit = Math.min(20, Math.max(1, Number.parseInt(candidateLimit, 10) || 10));

    collectAutoCommentCandidates(byId);
    for (let i = 0; i < scrolls; i++) {
      scrollPageBy(Math.max((window.innerHeight || 900) * 1.25, 1000));
      await wait(1600);
      collectAutoCommentCandidates(byId);
    }

    const candidates = [...byId.values()].sort((left, right) => {
      const scoreDiff = (right.maleInterestScore || 0) - (left.maleInterestScore || 0);
      if (scoreDiff) return scoreDiff;
      const replyDiff = (right.replyCount || 0) - (left.replyCount || 0);
      if (replyDiff) return replyDiff;
      return ((right.likeCount || 0) + (right.repostCount || 0) * 2) - ((left.likeCount || 0) + (left.repostCount || 0) * 2);
    }).slice(0, limit);

    return { ok: true, candidates, total: byId.size };
  }

  function wait(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function isVisible(element) {
    if (!element) return false;
    const rect = element.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.top < window.innerHeight;
  }

  async function waitForElement(selector, timeoutMs = 5000, root = document) {
    const startedAt = Date.now();

    while (Date.now() - startedAt < timeoutMs) {
      const element = [...root.querySelectorAll(selector)].find(isVisible);
      if (element) return element;
      await wait(100);
    }

    return null;
  }

  async function waitForReplyTextbox(timeoutMs = 8000) {
    const startedAt = Date.now();

    while (Date.now() - startedAt < timeoutMs) {
      const dialog = document.querySelector('[role="dialog"]');
      if (dialog) {
        const candidates = getReplyTextboxCandidates(dialog);
        const emptyCandidate = candidates.find((element) => !normalizeText(element.innerText || element.textContent));
        if (emptyCandidate) return emptyCandidate;
        if (candidates[0]) return candidates[0];
      }

      await wait(100);
    }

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

  function getCurrentStatusId() {
    const match = window.location.pathname.match(/\/status\/(\d+)/);
    return match ? match[1] : "";
  }

  function findInlineReplyTextbox() {
    const dialog = document.querySelector('[role="dialog"]');
    if (dialog) {
      const candidates = getReplyTextboxCandidates(dialog);
      const emptyCandidate = candidates.find((element) => !normalizeText(element.innerText || element.textContent));
      if (emptyCandidate) return emptyCandidate;
      if (candidates[0]) return candidates[0];
    }

    const mainColumn = document.querySelector('[data-testid="primaryColumn"]') || document;
    const candidates = getReplyTextboxCandidates(mainColumn);

    for (const element of candidates) {
      const article = element.closest('article[data-testid="tweet"]');
      if (article) continue;
      if (!normalizeText(element.innerText || element.textContent)) return element;
    }

    return null;
  }

  
function scrollToTweet(tweetId) {
    const article = findTweetArticle(tweetId);
    if (!article) throw new Error("未在当前页面找到该推文。请滚动时间线后重试。");
    article.scrollIntoView({ behavior: "smooth", block: "center" });
    article.style.transition = "box-shadow 0.4s";
    article.style.boxShadow = "0 0 0 3px rgba(29, 155, 240, 0.6)";
    setTimeout(() => { article.style.boxShadow = ""; }, 2000);
    return { ok: true };
}
function findTweetArticle(tweetId) {
    if (!tweetId) return document.querySelector('article[data-testid="tweet"]');

    const statusLink = document.querySelector(`a[href*="/status/${CSS.escape(String(tweetId))}"]`);
    const linkedArticle = statusLink?.closest('article[data-testid="tweet"]');
    if (linkedArticle) return linkedArticle;

    if (getCurrentStatusId() === String(tweetId)) {
      return document.querySelector('article[data-testid="tweet"]');
    }

    return null;
  }

  async function openReplyComposer(tweetId) {
    if (getCurrentStatusId() === String(tweetId)) {
      const inlineTextbox = findInlineReplyTextbox();
      if (inlineTextbox) return inlineTextbox;
    }

    const article = findTweetArticle(tweetId) || document.querySelector('article[data-testid="tweet"]');
    if (!article) {
      throw new Error("未找到要回复的推文。请先打开目标推文页面。");
    }

    const replyButton = article.querySelector('[data-testid="reply"]');
    if (!replyButton) {
      throw new Error("未找到回复按钮。请确认当前页面是 X 推文页面。");
    }

    replyButton.click();

    const textbox = await waitForReplyTextbox();
    if (!textbox) {
      throw new Error("已点击回复，但未找到回复输入框。");
    }

    return textbox;
  }

  function placeCaretAtEnd(element) {
    if (!element || !document.contains(element)) return;
    const selection = window.getSelection();
    if (!selection) return;
    const range = document.createRange();
    range.selectNodeContents(element);
    range.collapse(false);
    selection.removeAllRanges();
    selection.addRange(range);
  }

  function setTextboxText(textbox, text) {
    textbox.focus();
    try { placeCaretAtEnd(textbox); } catch { /* dialog range not yet attached */ }

    try {
      const clipboardData = new DataTransfer();
      clipboardData.setData("text/plain", text);
      const pasteEvent = new ClipboardEvent("paste", {
        bubbles: true,
        cancelable: true,
        clipboardData
      });
      textbox.dispatchEvent(pasteEvent);
    } catch {
      throw new Error("浏览器阻止了自动粘贴。请使用复制草稿后手动粘贴。");
    }
  }

  async function fillReplyDraft({ tweetId, draftText }) {
    const text = normalizeText(draftText);
    if (!text) {
      throw new Error("草稿为空，无法填入。");
    }
    const textbox = await openReplyComposer(tweetId);
    setTextboxText(textbox, text);

    await wait(250);
    if (!normalizeText(textbox.innerText || textbox.textContent).includes(text)) {
      throw new Error("已找到回复框，但 X 未接受自动填入。请尝试手动复制草稿。");
    }

    return { ok: true };
  }

  function findReplySubmitButton(root = document) {
    const buttons = [
      ...root.querySelectorAll('[data-testid="tweetButton"], [data-testid="tweetButtonInline"]')
    ].filter(isVisible);
    return buttons.find((button) => !button.disabled && button.getAttribute("aria-disabled") !== "true") || null;
  }

  async function waitForReplySubmitButton(root = document, timeoutMs = 8000) {
    const startedAt = Date.now();
    while (Date.now() - startedAt < timeoutMs) {
      const button = findReplySubmitButton(root);
      if (button) return button;
      await wait(150);
    }
    return null;
  }

  async function waitForComposerClosed(textbox, button, timeoutMs = 8000) {
    const startedAt = Date.now();
    while (Date.now() - startedAt < timeoutMs) {
      const toast = document.querySelector('[data-testid="toast"]');
      if (toast && /sent|posted|已发送|已发布/i.test(toast.textContent || "")) return true;
      if (!document.contains(textbox) || !document.contains(button)) return true;
      await wait(200);
    }
    return false;
  }

  async function postReply({ tweetId, draftText }) {
    const text = normalizeText(draftText);
    if (!text) {
      throw new Error("评论为空，无法发布。");
    }

    const textbox = await openReplyComposer(tweetId);
    setTextboxText(textbox, text);
    await wait(300);

    if (!normalizeText(textbox.innerText || textbox.textContent).includes(text)) {
      throw new Error("已找到回复框，但 X 未接受自动填入。");
    }

    const dialog = textbox.closest('[role="dialog"]') || document;
    const button = await waitForReplySubmitButton(dialog);
    if (!button) {
      throw new Error("未找到可点击的发布按钮。");
    }

    button.click();
    const confirmed = await waitForComposerClosed(textbox, button);
    if (!confirmed) {
      throw new Error("已点击发布按钮，但未确认 composer 关闭。 ");
    }

    return { ok: true };
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type === MESSAGE_TYPES.PING) {
      sendResponse({ ok: true });
      return true;
    }

    if (message?.type === MESSAGE_TYPES.GET_VISIBLE_TWEETS) {
      getVisibleTweets()
        .then((tweets) => sendResponse({ ok: true, tweets }))
        .catch((error) => sendResponse({ ok: false, error: error?.message || "读取当前可见推文失败。" }));
      return true;
    }

    if (message?.type === MESSAGE_TYPES.SCROLL_TO_TWEET) {
      try {
        sendResponse(scrollToTweet(message.tweetId));
      } catch (error) {
        sendResponse({ ok: false, error: error?.message || "定位推文失败。" });
      }
      return false;
    }

    if (message?.type === MESSAGE_TYPES.AUTO_ANALYZE_REPLIES) {
      autoScrollAndAnalyze(message.myHandle)
        .then((result) => sendResponse(result))
        .catch((error) => sendResponse({ ok: false, error: error?.message || "自动滚动分析失败。" }));
      return true;
    }

    if (message?.type === MESSAGE_TYPES.AUTO_ANALYZE_POSTS) {
      autoAnalyzePosts()
        .then((result) => sendResponse(result))
        .catch((error) => sendResponse({ ok: false, error: error?.message || "主贴分析失败。" }));
      return true;
    }

    if (message?.type === MESSAGE_TYPES.AUTO_ANALYZE_COMPETITOR) {
      autoAnalyzeCompetitor()
        .then((result) => sendResponse(result))
        .catch((error) => sendResponse({ ok: false, error: error?.message || "竞品账号分析失败。" }));
      return true;
    }

    if (message?.type === MESSAGE_TYPES.SCAN_AUTO_COMMENT_CANDIDATES) {
      scanAutoCommentCandidates({ maxScrolls: message.maxScrolls, candidateLimit: message.candidateLimit })
        .then((result) => sendResponse(result))
        .catch((error) => sendResponse({ ok: false, error: error?.message || "扫描自动评论候选失败。" }));
      return true;
    }

    if (message?.type === MESSAGE_TYPES.GET_REPLIES) {
      sendResponse({ ok: true, replies: getVisibleReplies(message.myHandle) });
      return true;
    }

    if (message?.type === MESSAGE_TYPES.FILL_REPLY_DRAFT) {
      fillReplyDraft(message)
        .then((response) => sendResponse(response))
        .catch((error) => sendResponse({ ok: false, error: error?.message || "填入草稿失败。" }));

      return true;
    }

    if (message?.type === MESSAGE_TYPES.POST_REPLY) {
      postReply(message)
        .then((response) => sendResponse(response))
        .catch((error) => sendResponse({ ok: false, error: error?.message || "发布评论失败。" }));

      return true;
    }

    return false;
  });

  window.__xReplyDraftAssistant = {
    parseCount,
    getVisibleTweets
  };
})();












