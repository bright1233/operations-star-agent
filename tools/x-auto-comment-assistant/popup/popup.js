(() => {
  const DEFAULT_PERSONA_PROMPT = "Account persona: reply as a young woman with a warm girl-next-door vibe. She feels familiar, easygoing, naturally chatty, approachable, a little playful, and socially confident like she already knows the person. Keep it casual and human, not explicitly sexual, not performative, and not like a brand or assistant.";

  const DEFAULT_SETTINGS = {
    apiBaseUrl: "https://api.openai.com/v1",
    apiKey: "",
    model: "gpt-4.1-mini",
    topN: 5,
    maxTokens: 2000,
    replyLanguage: "简体中文",
    personaPrompt: DEFAULT_PERSONA_PROMPT,
    customPrompt: "",
    visionScoringEnabled: true,
    visionModel: "gpt-5.3-chat-latest",
    tweetCopyModel: "gpt-4.1-mini"
  };

  const MESSAGE_TYPES = {
    GET_VISIBLE_TWEETS: "GET_VISIBLE_TWEETS",
    GENERATE_REPLY: "GENERATE_REPLY",
    SELECT_REPLY_TARGETS: "SELECT_REPLY_TARGETS",
    GENERATE_TWEET_COPY: "GENERATE_TWEET_COPY",
    FILL_REPLY_DRAFT: "FILL_REPLY_DRAFT",
    GET_REPLIES: "GET_REPLIES",
    AUTO_ANALYZE_REPLIES: "AUTO_ANALYZE_REPLIES",
    AUTO_ANALYZE_POSTS: "AUTO_ANALYZE_POSTS",
    AUTO_ANALYZE_COMPETITOR: "AUTO_ANALYZE_COMPETITOR",
    SCROLL_TO_TWEET: "SCROLL_TO_TWEET",
    GET_LOGS: "GET_LOGS",
    APPEND_LOG: "APPEND_LOG",
    CLEAR_LOGS: "CLEAR_LOGS"
  };

  const DRAFT_STORAGE_KEY = "savedReplyDrafts";
  const SAVED_ANALYSES_KEY = "savedReplyAnalyses";
  const SAVED_COMPETITOR_ANALYSES_KEY = "savedCompetitorAnalyses";
  const TWEET_COPY_HISTORY_KEY = "tweetCopyUsedHistory";
  const MAX_SAVED_ANALYSES = 20;
  const MAX_TWEET_COPY_HISTORY = 300;
  const REPLY_ANALYSIS_PREVIEW_LIMIT = 20;

  const state = {
    tweets: [],
    settings: DEFAULT_SETTINGS,
    drafts: new Map(),
    loadingDraftIds: new Set(),
    tweetCopy: null,
    replyTargetReasons: new Map(),
    competitorAnalysis: null,
    replyStats: null,
    replySortMetric: "engagement"
  };

  const el = {
    status: document.getElementById("status"),
    tweetList: document.getElementById("tweetList"),
    refresh: document.getElementById("refreshButton"),
    generateAll: document.getElementById("generateAllButton"),
    smartGenerate: document.getElementById("smartGenerateButton"),
    analyzeReplies: document.getElementById("analyzeRepliesButton"),
    analyzePosts: document.getElementById("analyzePostsButton"),
    analyzeCompetitor: document.getElementById("analyzeCompetitorButton"),
    openAnalytics: document.getElementById("openAnalyticsButton"),
    generateTweetCopy: document.getElementById("generateTweetCopyButton"),
    tweetCopyResult: document.getElementById("tweetCopyResult"),
    options: document.getElementById("optionsButton")
  };

  function setStatus(msg, isErr) {
    el.status.textContent = msg;
    el.status.classList.toggle("error", !!isErr);
  }

  function formatCount(v) {
    var n = Number(v || 0);
    if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
    if (n >= 1e3) return (n / 1e3).toFixed(1) + "K";
    return String(n);
  }

  function esc(s) {
    return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#039;");
  }

  function replyEngagementScore(reply) {
    return (reply.likeCount || 0) + (reply.repostCount || 0) * 2 + (reply.replyCount || 0);
  }

  function replyTimestampValue(reply) {
    var time = new Date(reply && reply.timestamp || 0).getTime();
    return Number.isFinite(time) ? time : 0;
  }

  function getReplySortLabel(metric) {
    var labels = {
      engagement: "综合互动",
      likes: "点赞",
      views: "查看",
      replies: "回复",
      reposts: "转发",
      newest: "发布时间"
    };
    return labels[metric] || labels.engagement;
  }

  function getAnalysisTitle(stats) {
    return stats && stats.analysisKind === "posts" ? "主贴流量分析" : "回复流量分析";
  }

  function getAnalysisItemName(stats) {
    return stats && stats.analysisKind === "posts" ? "主贴" : "回复";
  }

  function getAnalysisFilePrefix(stats) {
    return stats && stats.analysisKind === "posts" ? "post-analysis" : "reply-analysis";
  }

  function formatStopReason(stats) {
    if (!stats) return "未知";
    if (stats.reachedBottom || stats.stoppedReason === "bottom-confirmed" || stats.stoppedReason === "bottom") return "已确认到底";
    if (stats.stoppedReason === "max-scrolls") return "达到滚动上限";
    if (stats.stoppedReason === "stalled-before-bottom") return "未到底但页面无响应";
    return stats.stoppedReason || "未知";
  }

  function sortReplies(replies, metric) {
    var list = (replies || []).slice();
    var selected = metric || "engagement";
    return list.sort(function(a, b) {
      if (selected === "likes") return ((b.likeCount || 0) - (a.likeCount || 0)) || replyEngagementScore(b) - replyEngagementScore(a);
      if (selected === "views") return ((b.viewCount || 0) - (a.viewCount || 0)) || replyEngagementScore(b) - replyEngagementScore(a);
      if (selected === "replies") return ((b.replyCount || 0) - (a.replyCount || 0)) || replyEngagementScore(b) - replyEngagementScore(a);
      if (selected === "reposts") return ((b.repostCount || 0) - (a.repostCount || 0)) || replyEngagementScore(b) - replyEngagementScore(a);
      if (selected === "newest") return (replyTimestampValue(b) - replyTimestampValue(a)) || replyEngagementScore(b) - replyEngagementScore(a);
      return replyEngagementScore(b) - replyEngagementScore(a);
    });
  }

  function buildReplyStats(replies, meta) {
    var allReplies = replies || [];
    var tl = allReplies.reduce(function(s, r) { return s + (r.likeCount || 0); }, 0);
    var tr = allReplies.reduce(function(s, r) { return s + (r.repostCount || 0); }, 0);
    var trp = allReplies.reduce(function(s, r) { return s + (r.replyCount || 0); }, 0);
    var tv = allReplies.reduce(function(s, r) { return s + (r.viewCount || 0); }, 0);
    var al = allReplies.length ? Math.round(tl / allReplies.length) : 0;
    var av = allReplies.length ? Math.round(tv / allReplies.length) : 0;
    var sortedReplies = sortReplies(allReplies, state.replySortMetric);
    var analysisKind = meta && meta.analysisKind || "replies";
    return Object.assign({}, meta || {}, {
      count: allReplies.length,
      totalLikes: tl,
      totalReposts: tr,
      totalReplies: trp,
      totalViews: tv,
      avgLikes: al,
      avgViews: av,
      sortMetric: state.replySortMetric,
      analysisKind: analysisKind,
      allReplies: allReplies,
      sortedReplies: sortedReplies,
      topReplies: sortedReplies.slice(0, REPLY_ANALYSIS_PREVIEW_LIMIT)
    });
  }

  function draftText(d) {
    if (!d) return "";
    if (typeof d === "string") return d;
    return d.english || d.text || d.raw || "";
  }

  function draftTranslation(d) {
    if (!d || typeof d === "string") return "";
    return d.chinese || d.zh || d.translation || "";
  }

  function isXUrl(u) {
    try { var h = new URL(u).hostname; return h === "x.com" || h.endsWith(".x.com") || h === "twitter.com" || h.endsWith(".twitter.com"); } catch (e) { return false; }
  }

  async function getActiveTab() {
    var tabs = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tabs[0] || !tabs[0].id) throw new Error("无活动标签页");
    return tabs[0];
  }

  async function sendToTab(msg) {
    var tab = await getActiveTab();
    if (!isXUrl(tab.url || "")) throw new Error("请先打开 X 页面。");
    // Retry up to 10 times with 1s intervals for content script to be ready
    for (var attempt = 0; attempt < 10; attempt++) {
      try {
        return await chrome.tabs.sendMessage(tab.id, msg);
      } catch (e) {
        if (attempt < 9 && (e.message || "").indexOf("Receiving end") >= 0) {
          await new Promise(function(r) { setTimeout(r, 1000); });
          continue;
        }
        throw e;
      }
    }
  }

  async function appendLog(entry) {
    try {
      await chrome.runtime.sendMessage({
        type: MESSAGE_TYPES.APPEND_LOG,
        entry: Object.assign({ timestamp: new Date().toISOString() }, entry)
      });
    } catch (e) {
    }
  }

  // --- Persistence ---
  async function loadSettings() {
    state.settings = await chrome.storage.sync.get(DEFAULT_SETTINGS);
  }

  async function loadDrafts() {
    var s = await chrome.storage.local.get({ [DRAFT_STORAGE_KEY]: {} });
    state.drafts = new Map(Object.entries(s[DRAFT_STORAGE_KEY] || {}));
  }

  async function saveDraft(id, draft) {
    state.drafts.set(id, draft);
    await chrome.storage.local.set({ [DRAFT_STORAGE_KEY]: Object.fromEntries(state.drafts) });
  }

  async function clearDraft(id) {
    state.drafts.delete(id);
    await chrome.storage.local.set({ [DRAFT_STORAGE_KEY]: Object.fromEntries(state.drafts) });
    render();
    setStatus("草稿已删除。");
  }

  async function generateTweetCopy() {
    el.generateTweetCopy.disabled = true;
    state.tweetCopy = null;
    renderTweetCopy();
    try {
      setStatus("正在生成推特文案...");
      var res = await chrome.runtime.sendMessage({ type: MESSAGE_TYPES.GENERATE_TWEET_COPY });
      if (!res || !res.ok) throw new Error(res && res.error || "生成失败。");
      state.tweetCopy = res.copy;
      renderTweetCopy();
      setStatus("推特文案已生成。");
    } catch (e) {
      setStatus(e && e.message || "错误", true);
    } finally {
      el.generateTweetCopy.disabled = false;
    }
  }

  function renderTweetCopy() {
    if (!el.tweetCopyResult) return;
    var copy = state.tweetCopy;
    if (!copy) {
      el.tweetCopyResult.innerHTML = "";
      return;
    }

    el.tweetCopyResult.innerHTML =
      '<div class="draft-label">Tweet EN</div><div class="tweet-copy-text">' + esc(copy.english || "") + '</div>' +
      '<div class="draft-label">Tweet CN</div><div class="tweet-copy-text">' + esc(copy.chinese || "") + '</div>' +
      (copy.why ? '<div class="draft-label">Why</div><div class="tweet-copy-text">' + esc(copy.why) + '</div>' : '') +
      '<button data-action="copyTweetCopy" type="button">复制英文文案</button>' +
      '<button data-action="confirmTweetCopy" type="button">确认使用当前文案</button>';
  }

  async function confirmTweetCopyUsed() {
    if (!state.tweetCopy || !state.tweetCopy.english) {
      setStatus("没有可确认的文案。", true);
      return;
    }

    var english = String(state.tweetCopy.english || "").trim();
    var stored = await chrome.storage.local.get({ [TWEET_COPY_HISTORY_KEY]: [] });
    var history = stored[TWEET_COPY_HISTORY_KEY] || [];
    var exists = history.some(function(item) {
      return String(item.english || "").trim().toLowerCase() === english.toLowerCase();
    });

    if (!exists) {
      history.unshift({
        english: english,
        chinese: state.tweetCopy.chinese || "",
        why: state.tweetCopy.why || "",
        usedAt: new Date().toISOString()
      });
      if (history.length > MAX_TWEET_COPY_HISTORY) history.length = MAX_TWEET_COPY_HISTORY;
      await chrome.storage.local.set({ [TWEET_COPY_HISTORY_KEY]: history });
    }

    await appendLog({
      type: "tweet-copy-used",
      status: exists ? "duplicate" : "success",
      copy: state.tweetCopy
    });
    setStatus(exists ? "该文案已在历史中。" : "已确认使用，后续会避免雷同。");
  }

  // --- Load tweets ---
  async function loadTweets() {
    setStatus("正在读取推文...");
    el.refresh.disabled = true;
    try {
      await loadSettings();
      await loadDrafts();
      var res = await sendToTab({ type: MESSAGE_TYPES.GET_VISIBLE_TWEETS });
      if (!res || !res.ok) throw new Error(res && res.error || "失败。");
      var n = Math.max(1, Number(state.settings.topN) || DEFAULT_SETTINGS.topN);
      state.tweets = res.tweets.sort(function(a, b) {
        var scoreDiff = (b.maleInterestScore || 0) - (a.maleInterestScore || 0);
        if (scoreDiff) return scoreDiff;
        return b.replyCount - a.replyCount;
      }).slice(0, n);
      render();
      setStatus(state.tweets.length ? "已加载 " + state.tweets.length + " 条推文。" : "未找到推文，请滚动时间线后刷新。");
    } catch (e) {
      state.tweets = [];
      render();
      setStatus(e && e.message || "错误", true);
    } finally {
      el.refresh.disabled = false;
    }
  }

  // --- Generate reply ---
  async function generateDraft(id) {
    var tweet = state.tweets.find(function(t) { return t.id === id; });
    if (!tweet) return;
    state.loadingDraftIds.add(id);
    render();
    try {
      var res = await chrome.runtime.sendMessage({ type: MESSAGE_TYPES.GENERATE_REPLY, tweet: tweet });
      if (!res || !res.ok) throw new Error(res && res.error || "失败");
      await saveDraft(id, res.draft);
      setStatus("评论草稿已生成并保存。");
    } catch (e) {
      setStatus(e && e.message || "错误", true);
    } finally {
      state.loadingDraftIds.delete(id);
      render();
    }
  }

  async function generateAll() {
    if (!state.tweets.length) { setStatus("没有可生成的推文。", true); return; }
    var targets = state.tweets.filter(function(t) { return !state.drafts.has(t.id); });
    if (!targets.length) { setStatus("所有推文均已生成草稿。"); return; }
    el.generateAll.disabled = true;
    setStatus("正在生成 " + targets.length + " 条草稿...");
    var ok = 0;
    for (var i = 0; i < targets.length; i++) {
      try {
        var res = await chrome.runtime.sendMessage({ type: MESSAGE_TYPES.GENERATE_REPLY, tweet: targets[i] });
        if (res && res.ok) { await saveDraft(targets[i].id, res.draft); ok++; }
      } catch (e) { /* skip */ }
      render();
      setStatus("已完成 " + ok + "/" + targets.length + " 条...");
    }
    el.generateAll.disabled = false;
    setStatus("完成： " + ok + "/" + targets.length + " 条。");
  }

  async function smartGenerateReplies() {
    if (!state.tweets.length) { setStatus("没有可筛选的推文。请先刷新。", true); return; }
    var candidates = state.tweets.filter(function(t) { return !state.drafts.has(t.id); });
    if (!candidates.length) { setStatus("当前展示推文均已有草稿。"); return; }

    el.smartGenerate.disabled = true;
    el.generateAll.disabled = true;
    state.replyTargetReasons = new Map();
    render();

    try {
      setStatus("正在让回复模型筛选应回复的推文...");
      var selection = await chrome.runtime.sendMessage({ type: MESSAGE_TYPES.SELECT_REPLY_TARGETS, tweets: candidates });
      if (!selection || !selection.ok) throw new Error(selection && selection.error || "筛选失败。");

      var targetIds = new Set((selection.targets || []).map(function(item) { return item.id; }));
      (selection.targets || []).forEach(function(item) {
        state.replyTargetReasons.set(item.id, item.reason || "模型建议回复");
      });
      var targets = candidates.filter(function(tweet) { return targetIds.has(tweet.id); });
      if (!targets.length) {
        render();
        setStatus("模型认为当前展示推文都不适合回复。");
        return;
      }

      var ok = 0;
      for (var i = 0; i < targets.length; i++) {
        var tweet = targets[i];
        state.loadingDraftIds.add(tweet.id);
        render();
        try {
          var res = await chrome.runtime.sendMessage({ type: MESSAGE_TYPES.GENERATE_REPLY, tweet: tweet });
          if (res && res.ok) {
            await saveDraft(tweet.id, res.draft);
            ok++;
          }
        } catch (e) {
          state.replyTargetReasons.set(tweet.id, "已选中，但生成失败：" + (e && e.message || "未知错误"));
        } finally {
          state.loadingDraftIds.delete(tweet.id);
        }
        render();
        setStatus("智能生成进度：" + ok + "/" + targets.length + " 条。");
      }

      setStatus("智能生成完成：已生成 " + ok + "/" + targets.length + " 条草稿。");
    } catch (e) {
      setStatus(e && e.message || "错误", true);
    } finally {
      el.smartGenerate.disabled = false;
      el.generateAll.disabled = false;
      render();
    }
  }

  // --- Draft actions ---
  async function copyDraft(id) {
    var d = state.drafts.get(id);
    var t = draftText(d);
    if (!t) return;
    await navigator.clipboard.writeText(t);
    setStatus("已复制。");
  }

  async function fillDraft(id) {
    var tweet = state.tweets.find(function(t) { return t.id === id; });
    var t = draftText(state.drafts.get(id));
    if (!tweet || !t) { setStatus("未找到可填入的草稿。", true); return; }
    try {
      var res = await sendToTab({ type: MESSAGE_TYPES.FILL_REPLY_DRAFT, tweetId: tweet.id, draftText: t });
      if (!res || !res.ok) throw new Error(res && res.error || "失败");
      setStatus("已填入回复框。请检查后手动发送。");
    } catch (e) {
      setStatus(e && e.message || "错误", true);
    }
  }

  // --- Scroll to tweet ---
  async function scrollToTweet(id) {
    try {
      var res = await sendToTab({ type: MESSAGE_TYPES.SCROLL_TO_TWEET, tweetId: id });
      if (!res || !res.ok) throw new Error(res && res.error || "失败");
      setStatus("已定位到推文。");
    } catch (e) {
      setStatus(e && e.message || "错误", true);
    }
  }

  async function navigateActiveTab(tab, url) {
    await chrome.tabs.update(tab.id, { url: url });
    await new Promise(function(resolve) {
      var cb = function(tabId, info) {
        if (tabId === tab.id && info.status === "complete") { chrome.tabs.onUpdated.removeListener(cb); resolve(); }
      };
      chrome.tabs.onUpdated.addListener(cb);
      setTimeout(function() { chrome.tabs.onUpdated.removeListener(cb); resolve(); }, 25000);
    });
    await new Promise(function(r) { setTimeout(r, 2000); });
  }

  // --- Analyze replies ---
  async function analyzeReplies() {
    setStatus("正在跳转到主页回复...");
    state.replyStats = null;
    var logBase = { type: "reply-analysis", feature: "analyzeReplies" };
    try {
      var tab = await getActiveTab();
      if (!isXUrl(tab.url || "")) throw new Error("请先打开 X 页面。");
      var u = new URL(tab.url || "https://x.com");
      var m = u.pathname.match(/^\/([^\/]+)/);
      var username = m && m[1] || "";
      if (!username || ["home","i","compose","explore","notifications","messages"].indexOf(username) >= 0) {
        throw new Error("请在 X 个人主页（x.com/用户名）上使用此功能。");
      }
      var repliesUrl = "https://x.com/" + username + "/with_replies";
      if (tab.url.indexOf("/with_replies") < 0) {
        setStatus("正在跳转到 " + repliesUrl);
        await navigateActiveTab(tab, repliesUrl);
      }
      logBase.username = username;
      logBase.repliesUrl = repliesUrl;
      setStatus("正在自动滚动加载全部回复...");
      var res = await sendToTab({ type: MESSAGE_TYPES.AUTO_ANALYZE_REPLIES, myHandle: "@" + username });
      if (!res || !res.ok) throw new Error(res && res.error || "失败");
      var replies = res.replies || [];
      if (!replies.length) {
        await appendLog(Object.assign({}, logBase, { status: "empty", count: 0, totalBeforeFilter: res.totalBeforeFilter || 0 }));
        setStatus("未找到回复。");
        render();
        return;
      }
      state.replyStats = buildReplyStats(replies, {
        analyzedAt: new Date().toISOString(),
        username: username,
        repliesUrl: repliesUrl,
        totalBeforeFilter: res.totalBeforeFilter || 0,
        scrollCount: res.scrollCount || 0,
        stoppedReason: res.stoppedReason || "",
        reachedBottom: !!res.reachedBottom,
        bottomGap: res.bottomGap || 0
      });
      // Auto-save
      var stored = await chrome.storage.local.get({ [SAVED_ANALYSES_KEY]: [] });
      var saved = stored[SAVED_ANALYSES_KEY] || [];
      saved.unshift({ timestamp: new Date().toISOString(), stats: state.replyStats });
      if (saved.length > MAX_SAVED_ANALYSES) saved.length = MAX_SAVED_ANALYSES;
      await chrome.storage.local.set({ [SAVED_ANALYSES_KEY]: saved });
      await appendLog(Object.assign({}, logBase, {
        status: "success",
        count: state.replyStats.count,
        totalLikes: state.replyStats.totalLikes,
        totalReposts: state.replyStats.totalReposts,
        totalReplies: state.replyStats.totalReplies,
        totalViews: state.replyStats.totalViews,
        avgLikes: state.replyStats.avgLikes,
        avgViews: state.replyStats.avgViews,
        totalBeforeFilter: res.totalBeforeFilter || 0,
        scrollCount: state.replyStats.scrollCount,
        stoppedReason: state.replyStats.stoppedReason,
        reachedBottom: state.replyStats.reachedBottom,
        bottomGap: state.replyStats.bottomGap,
        previewReplies: state.replyStats.topReplies
      }));
      setStatus(
        "已分析 " + replies.length + " 条回复。停止原因：" +
        formatStopReason(state.replyStats) +
        "；滚动 " + formatCount(state.replyStats.scrollCount || 0) +
        " 次；距底部 " + formatCount(Math.round(state.replyStats.bottomGap || 0)) + "px。已自动保存。"
      );
    } catch (e) {
      await appendLog(Object.assign({}, logBase, { status: "error", error: e && e.message || "错误" }));
      setStatus(e && e.message || "错误", true);
    }
    render();
  }

  async function analyzePosts() {
    setStatus("正在跳转到主页 Posts...");
    state.replyStats = null;
    var logBase = { type: "post-analysis", feature: "analyzePosts" };
    try {
      var tab = await getActiveTab();
      if (!isXUrl(tab.url || "")) throw new Error("请先打开 X 页面。");
      var u = new URL(tab.url || "https://x.com");
      var m = u.pathname.match(/^\/([^\/]+)/);
      var username = m && m[1] || "";
      if (!username || ["home","i","compose","explore","notifications","messages"].indexOf(username) >= 0) {
        throw new Error("请在 X 个人主页（x.com/用户名）上使用此功能。");
      }
      var postsUrl = "https://x.com/" + username;
      if (u.pathname !== "/" + username) {
        setStatus("正在跳转到 " + postsUrl);
        await navigateActiveTab(tab, postsUrl);
      }

      logBase.username = username;
      logBase.postsUrl = postsUrl;
      setStatus("正在自动滚动加载全部主贴...");
      var res = await sendToTab({ type: MESSAGE_TYPES.AUTO_ANALYZE_POSTS, myHandle: "@" + username });
      if (!res || !res.ok) throw new Error(res && res.error || "失败");
      var posts = res.posts || [];
      if (!posts.length) {
        await appendLog(Object.assign({}, logBase, { status: "empty", count: 0, totalBeforeFilter: res.totalBeforeFilter || 0 }));
        setStatus("未找到主贴。");
        render();
        return;
      }

      state.replyStats = buildReplyStats(posts, {
        analysisKind: "posts",
        analyzedAt: new Date().toISOString(),
        username: username,
        postsUrl: postsUrl,
        profileHandle: res.profileHandle || "@" + username,
        totalBeforeFilter: res.totalBeforeFilter || 0,
        scrollCount: res.scrollCount || 0,
        stoppedReason: res.stoppedReason || "",
        reachedBottom: !!res.reachedBottom,
        bottomGap: res.bottomGap || 0
      });

      var stored = await chrome.storage.local.get({ [SAVED_ANALYSES_KEY]: [] });
      var saved = stored[SAVED_ANALYSES_KEY] || [];
      saved.unshift({ timestamp: new Date().toISOString(), stats: state.replyStats });
      if (saved.length > MAX_SAVED_ANALYSES) saved.length = MAX_SAVED_ANALYSES;
      await chrome.storage.local.set({ [SAVED_ANALYSES_KEY]: saved });
      await appendLog(Object.assign({}, logBase, {
        status: "success",
        count: state.replyStats.count,
        totalLikes: state.replyStats.totalLikes,
        totalReposts: state.replyStats.totalReposts,
        totalReplies: state.replyStats.totalReplies,
        totalViews: state.replyStats.totalViews,
        avgLikes: state.replyStats.avgLikes,
        avgViews: state.replyStats.avgViews,
        totalBeforeFilter: res.totalBeforeFilter || 0,
        scrollCount: state.replyStats.scrollCount,
        stoppedReason: state.replyStats.stoppedReason,
        reachedBottom: state.replyStats.reachedBottom,
        bottomGap: state.replyStats.bottomGap,
        previewPosts: state.replyStats.topReplies
      }));
      setStatus("已分析 " + posts.length + " 条主贴。已自动保存。");
    } catch (e) {
      await appendLog(Object.assign({}, logBase, { status: "error", error: e && e.message || "错误" }));
      setStatus(e && e.message || "错误", true);
    }
    render();
  }

  async function analyzeCompetitor() {
    setStatus("正在分析竞品账号主页...");
    state.competitorAnalysis = null;
    el.analyzeCompetitor.disabled = true;
    render();
    try {
      var tab = await getActiveTab();
      if (!isXUrl(tab.url || "")) throw new Error("请先打开 X 竞品账号主页。");
      var u = new URL(tab.url || "https://x.com");
      if (/\/status\/\d+/.test(u.pathname) || /\/with_replies/.test(u.pathname)) {
        throw new Error("请在竞品账号主页 Posts 页面使用，不要在单条帖子或 Replies 页面使用。");
      }

      var res = await sendToTab({ type: MESSAGE_TYPES.AUTO_ANALYZE_COMPETITOR });
      if (!res || !res.ok) throw new Error(res && res.error || "分析失败");

      var analysis = {
        timestamp: new Date().toISOString(),
        profileHandle: res.profileHandle || "",
        profileUrl: res.profileUrl || tab.url || "",
        collectedCount: res.collectedCount || 0,
        scrollCount: res.scrollCount || 0,
        stoppedReason: res.stoppedReason || "",
        reachedBottom: !!res.reachedBottom,
        bottomGap: res.bottomGap || 0,
        topPosts: res.posts || []
      };

      var stored = await chrome.storage.local.get({ [SAVED_COMPETITOR_ANALYSES_KEY]: [] });
      var saved = stored[SAVED_COMPETITOR_ANALYSES_KEY] || [];
      saved.unshift(analysis);
      if (saved.length > MAX_SAVED_ANALYSES) saved.length = MAX_SAVED_ANALYSES;
      await chrome.storage.local.set({ [SAVED_COMPETITOR_ANALYSES_KEY]: saved });

      state.competitorAnalysis = analysis;
      await appendLog({
        type: "competitor-analysis",
        status: "success",
        profileHandle: analysis.profileHandle,
        profileUrl: analysis.profileUrl,
        collectedCount: analysis.collectedCount,
        scrollCount: analysis.scrollCount,
        stoppedReason: analysis.stoppedReason,
        reachedBottom: analysis.reachedBottom,
        bottomGap: analysis.bottomGap,
        topCount: analysis.topPosts.length,
        topPosts: analysis.topPosts
      });
      setStatus("已保存竞品分析：" + analysis.topPosts.length + " 条热门帖子，采集 " + analysis.collectedCount + " 条。");
    } catch (e) {
      await appendLog({ type: "competitor-analysis", status: "error", error: e && e.message || "错误" });
      setStatus(e && e.message || "错误", true);
    } finally {
      el.analyzeCompetitor.disabled = false;
      render();
    }
  }

  async function saveReplyAnalysis() {
    if (!state.replyStats) return;
    state.replyStats = buildReplyStats(state.replyStats.allReplies || [], state.replyStats);
    var stored = await chrome.storage.local.get({ [SAVED_ANALYSES_KEY]: [] });
    var saved = stored[SAVED_ANALYSES_KEY] || [];
    saved.unshift({ timestamp: new Date().toISOString(), stats: state.replyStats });
    if (saved.length > MAX_SAVED_ANALYSES) saved.length = MAX_SAVED_ANALYSES;
    await chrome.storage.local.set({ [SAVED_ANALYSES_KEY]: saved });
    setStatus("已保存。");
  }

  async function downloadReplyAnalysis() {
    if (!state.replyStats) return;
    var exportStats = buildReplyStats(state.replyStats.allReplies || [], state.replyStats);
    var blob = new Blob([JSON.stringify(exportStats, null, 2)], { type: "application/json" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = getAnalysisFilePrefix(state.replyStats) + "-" + new Date().toISOString().replace(/[:.]/g, "-") + ".json";
    a.click();
    URL.revokeObjectURL(url);
    setStatus("已下载。");
  }

  // --- Logs ---
  async function downloadLogs() {
    var res = await chrome.runtime.sendMessage({ type: MESSAGE_TYPES.GET_LOGS });
    if (!res || !res.ok) { setStatus("没有可下载的日志。", true); return; }
    var stored = await chrome.storage.local.get({
      [SAVED_COMPETITOR_ANALYSES_KEY]: [],
      [SAVED_ANALYSES_KEY]: [],
      [TWEET_COPY_HISTORY_KEY]: []
    });
    var logs = res.logs || [];
    var savedCompetitorAnalyses = stored[SAVED_COMPETITOR_ANALYSES_KEY] || [];
    var savedReplyAnalyses = stored[SAVED_ANALYSES_KEY] || [];
    var tweetCopyUsedHistory = stored[TWEET_COPY_HISTORY_KEY] || [];
    if (!logs.length && !savedCompetitorAnalyses.length && !savedReplyAnalyses.length && !tweetCopyUsedHistory.length) {
      setStatus("没有可下载的日志。", true);
      return;
    }
    var exportData = {
      exportedAt: new Date().toISOString(),
      logs: logs,
      savedCompetitorAnalyses: savedCompetitorAnalyses,
      savedReplyAnalyses: savedReplyAnalyses,
      tweetCopyUsedHistory: tweetCopyUsedHistory
    };
    var blob = new Blob([JSON.stringify(exportData, null, 2)], { type: "application/json" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = "x-assistant-logs-" + new Date().toISOString().replace(/[:.]/g, "-") + ".json";
    a.click();
    URL.revokeObjectURL(url);
    setStatus("已下载 " + logs.length + " 条日志，竞品分析 " + savedCompetitorAnalyses.length + " 份，已用文案 " + tweetCopyUsedHistory.length + " 条。");
  }

  async function clearAllLogs() {
    await chrome.runtime.sendMessage({ type: MESSAGE_TYPES.CLEAR_LOGS });
    setStatus("日志已清除。");
  }

  function openAnalyticsPage() {
    chrome.tabs.create({ url: chrome.runtime.getURL("analytics/analytics.html") });
  }

  // --- Render ---
  function render() {
    var html = "";
    if (state.tweets.length) {
      html += state.tweets.map(function(tweet) {
      var d = state.drafts.get(tweet.id);
      var dt = draftText(d);
      var dl = draftTranslation(d);
      var loading = state.loadingDraftIds.has(tweet.id);
      var targetReason = state.replyTargetReasons.get(tweet.id);
      var author = [tweet.authorName, tweet.authorHandle].filter(Boolean).join(" ") || "未知";

      var s = '<article class="tweet-card" data-id="' + esc(tweet.id) + '">';
      s += '<div class="tweet-meta"><strong>' + esc(author) + '</strong>';
      s += '<span>男性兴趣 ' + formatCount(tweet.maleInterestScore || 0) + '</span>';
      s += '<span>评论 ' + formatCount(tweet.replyCount) + '</span>';
      s += '<span>转发 ' + formatCount(tweet.repostCount) + '</span>';
            s += '<span>点赞 ' + formatCount(tweet.likeCount) + '</span>';
      s += '<span>查看 ' + formatCount(tweet.viewCount) + '</span>';
      if (tweet.hasVideo) s += '<span class="media-badge video">视频</span>';
      if (tweet.firstImageUrl) s += '<span class="media-badge image">图片 ' + (tweet.imageCount || 1) + '</span>';
      if (tweet.maleInterestReasons && tweet.maleInterestReasons.length) s += '<span>原因 ' + esc(tweet.maleInterestReasons.join(" / ")) + '</span>';
      s += '</div><div class="tweet-text">' + esc(tweet.text) + '</div><div class="actions">';
      s += '<button data-action="generate" data-id="' + esc(tweet.id) + '"' + (loading ? ' disabled' : '') + '>' + (loading ? '生成中...' : '生成回复') + '</button>';
      if (dt) s += '<button data-action="copy" data-id="' + esc(tweet.id) + '">复制草稿</button>';
      if (dt) s += '<button data-action="fill" data-id="' + esc(tweet.id) + '">填入草稿</button>';
      if (dt) s += '<button data-action="clear" data-id="' + esc(tweet.id) + '">删除草稿</button>';
      s += '<button data-action="open" data-url="' + esc(tweet.tweetUrl) + '">打开推文</button>';
      s += '</div>';
      if (dt) {
        s += '<div class="draft"><div class="draft-label">英文</div><div>' + esc(dt) + '</div>';
        if (dl) s += '<div class="draft-label">中文</div><div>' + esc(dl) + '</div>';
        if (d && d.mediaLabel) s += '<div class="draft-label media-source">' + esc(d.mediaLabel) + '</div>';
        s += '</div>';
      }
      if (targetReason) {
        s += '<div class="draft"><div class="draft-label">智能筛选原因</div><div>' + esc(targetReason) + '</div></div>';
      }
      s += '</article>';
      return s;
    }).join("");
    }

    if (state.replyStats) {
      var rs = state.replyStats;
      var itemName = getAnalysisItemName(rs);
      var sortedReplies = sortReplies(rs.allReplies || rs.sortedReplies || rs.topReplies || [], state.replySortMetric);
      var previewReplies = sortedReplies.slice(0, REPLY_ANALYSIS_PREVIEW_LIMIT);
      var stoppedLabel = formatStopReason(rs);
      html += '<section class="reply-stats">';
      html += '<h3>' + esc(getAnalysisTitle(rs)) + '（' + rs.count + ' 条）</h3>';
      html += '<div class="reply-analysis-toolbar">';
      html += '<button data-action="saveAnalysis" type="button">保存分析</button>';
      html += '<button data-action="downloadAnalysis" type="button">下载JSON</button>';
      html += '<label>排序 <select id="replySortMetric" data-action="sortReplies">';
      html += '<option value="engagement"' + (state.replySortMetric === "engagement" ? " selected" : "") + '>综合互动</option>';
      html += '<option value="likes"' + (state.replySortMetric === "likes" ? " selected" : "") + '>点赞</option>';
      html += '<option value="views"' + (state.replySortMetric === "views" ? " selected" : "") + '>查看</option>';
      html += '<option value="replies"' + (state.replySortMetric === "replies" ? " selected" : "") + '>回复</option>';
      html += '<option value="reposts"' + (state.replySortMetric === "reposts" ? " selected" : "") + '>转发</option>';
      html += '<option value="newest"' + (state.replySortMetric === "newest" ? " selected" : "") + '>最新</option>';
      html += '</select></label>';
      html += '</div>';
      html += '<div class="stats-grid"><div>总点赞 <strong>' + formatCount(rs.totalLikes) + '</strong></div>';
      html += '<div>总转发 <strong>' + formatCount(rs.totalReposts) + '</strong></div>';
      html += '<div>总回复 <strong>' + formatCount(rs.totalReplies) + '</strong></div>';
            html += '<div>平均点赞 <strong>' + rs.avgLikes + '</strong></div>';
      html += '<div>总查看 <strong>' + formatCount(rs.totalViews) + '</strong></div>';
      html += '<div>平均查看 <strong>' + rs.avgViews + '</strong></div></div>';
      html += '<div class="reply-text">滚动 ' + formatCount(rs.scrollCount || 0) + ' 次，状态：' + esc(stoppedLabel) + '。下载 JSON 包含全部 ' + formatCount(rs.count) + ' 条' + esc(itemName) + '。</div>';
      html += '<h4>按' + esc(getReplySortLabel(state.replySortMetric)) + '排序的前 ' + previewReplies.length + ' 条预览</h4>';
      for (var i = 0; i < previewReplies.length; i++) {
        var r = previewReplies[i];
        html += '<div class="top-reply"><strong>#' + (i + 1) + ' ' + esc(r.authorName || "") + ' ' + esc(r.authorHandle || "") + '</strong>';
        html += '<div class="reply-metrics-line">点赞 ' + formatCount(r.likeCount) + ' | 转发 ' + formatCount(r.repostCount) + ' | 回复 ' + formatCount(r.replyCount) + ' | 查看 ' + formatCount(r.viewCount);
        if (r.tweetUrl) {
          html += '<button class="inline-open-button" data-action="open" data-url="' + esc(r.tweetUrl) + '" type="button">打开</button>';
        }
        html += '</div>';
        if (r.parentTweetText) {
          var parentAuthor = [r.parentTweetAuthorName, r.parentTweetAuthorHandle].filter(Boolean).join(" ");
          html += '<div class="reply-text">主贴' + (parentAuthor ? ' · ' + esc(parentAuthor) : '') + '：' + esc((r.parentTweetText || "").slice(0, 180)) + '</div>';
        }
        html += '<div class="reply-text">' + esc((r.text || "").slice(0, 180)) + '</div>';
        html += '</div>';
      }
      html += '</section>';
    }

    if (state.competitorAnalysis) {
      var ca = state.competitorAnalysis;
      var stoppedLabel = formatStopReason(ca);
      html += '<section class="reply-stats">';
      html += '<h3>竞品热门帖子 ' + esc(ca.profileHandle || "") + '（Top ' + ca.topPosts.length + '）</h3>';
      html += '<div class="reply-text">已采集 ' + formatCount(ca.collectedCount || 0) + ' 条，滚动 ' + formatCount(ca.scrollCount || 0) + ' 次，状态：' + esc(stoppedLabel) + '，结果已保存到本地。</div>';
      for (var j = 0; j < ca.topPosts.length; j++) {
        var p = ca.topPosts[j];
        html += '<div class="top-reply"><strong>#' + (j + 1) + ' 综合分 ' + formatCount(p.competitorScore || 0) + '</strong>';
        html += '<div>评论 ' + formatCount(p.replyCount) + ' | 点赞 ' + formatCount(p.likeCount) + ' | 转发 ' + formatCount(p.repostCount) + ' | 查看 ' + formatCount(p.viewCount) + '</div>';
        html += '<div class="reply-text">' + esc((p.text || "").slice(0, 180)) + '</div>';
        if (p.imageUrls && p.imageUrls.length) {
          html += '<div class="reply-text">图片：' + esc(p.imageUrls.slice(0, 4).join(" | ")) + '</div>';
        }
        if (p.tweetUrl) {
          html += '<button data-action="open" data-url="' + esc(p.tweetUrl) + '" style="font-size:11px;padding:2px 6px;">打开</button>';
        }
        html += '</div>';
      }
      html += '</section>';
    }

    el.tweetList.innerHTML = html;
  }

  // --- Event delegation ---
  document.addEventListener("click", function(evt) {
    if (evt.target.closest("[data-action=\"downloadLogs\"]")) { downloadLogs(); return; }
    if (evt.target.closest("[data-action=\"clearLogs\"]")) { clearAllLogs(); return; }
    if (evt.target.closest("[data-action=\"copyTweetCopy\"]")) {
      if (state.tweetCopy && state.tweetCopy.english) {
        navigator.clipboard.writeText(state.tweetCopy.english);
        setStatus("推特文案已复制。");
      }
      return;
    }
    if (evt.target.closest("[data-action=\"confirmTweetCopy\"]")) {
      confirmTweetCopyUsed();
      return;
    }

    var btn = evt.target.closest("button");
    if (!btn) {
      // Click on tweet card (not button) -> scroll to tweet
      var card = evt.target.closest(".tweet-card");
      if (card && card.dataset.id) scrollToTweet(card.dataset.id);
      return;
    }

    var action = btn.dataset.action;
    var id = btn.dataset.id;
    if (action === "generate") generateDraft(id);
    if (action === "copy") copyDraft(id);
    if (action === "fill") fillDraft(id);
    if (action === "clear") clearDraft(id);
    if (action === "saveAnalysis") saveReplyAnalysis();
    if (action === "downloadAnalysis") downloadReplyAnalysis();
    if (action === "open" && btn.dataset.url) chrome.tabs.create({ url: btn.dataset.url });
  });

  document.addEventListener("change", function(evt) {
    var select = evt.target.closest("[data-action=\"sortReplies\"]");
    if (!select) return;
    state.replySortMetric = select.value || "engagement";
    if (state.replyStats) {
      state.replyStats = buildReplyStats(state.replyStats.allReplies || [], state.replyStats);
    }
    render();
  });

  // --- Init ---
  el.refresh.addEventListener("click", loadTweets);
  el.generateAll.addEventListener("click", generateAll);
  el.smartGenerate.addEventListener("click", smartGenerateReplies);
  el.analyzeReplies.addEventListener("click", analyzeReplies);
  el.analyzePosts.addEventListener("click", analyzePosts);
  el.analyzeCompetitor.addEventListener("click", analyzeCompetitor);
  el.openAnalytics.addEventListener("click", openAnalyticsPage);
  el.generateTweetCopy.addEventListener("click", generateTweetCopy);
  el.options.addEventListener("click", function() { chrome.runtime.openOptionsPage(); });
  document.addEventListener("DOMContentLoaded", loadTweets);
})();
