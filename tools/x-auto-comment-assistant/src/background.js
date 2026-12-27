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
  tweetCopyModel: "gpt-4.1-mini",
  autoCommentEnabled: false,
  autoCommentHour: 9,
  autoCommentMinute: 15,
  autoFeedUrl: "https://x.com/home",
  autoDailyLimit: 1,
  autoScanScrolls: 5,
  autoCandidateLimit: 10
};

const MESSAGE_TYPES = {
  GENERATE_REPLY: "GENERATE_REPLY",
  SELECT_REPLY_TARGETS: "SELECT_REPLY_TARGETS",
  GENERATE_TWEET_COPY: "GENERATE_TWEET_COPY",
  RUN_AUTO_COMMENT_NOW: "RUN_AUTO_COMMENT_NOW",
  SCAN_AUTO_COMMENT_CANDIDATES: "SCAN_AUTO_COMMENT_CANDIDATES",
  POST_REPLY: "POST_REPLY",
  PING: "PING",
  GET_LOGS: "GET_LOGS",
  CLEAR_LOGS: "CLEAR_LOGS",
  APPEND_LOG: "APPEND_LOG",
  FETCH_IMAGE_BASE64: "FETCH_IMAGE_BASE64"
};

function normalizeBaseUrl(baseUrl) {
  return (baseUrl || DEFAULT_SETTINGS.apiBaseUrl).replace(/\/+$/, "");
}

function sanitizeDraft(value) {
  return String(value || "")
    .replace(/^```[a-z]*\s*/i, "")
    .replace(/```$/i, "")
    .replace(/^['\"]|['\"]$/g, "")
    .trim();
}

function stripCodeFence(value) {
  return String(value || "")
    .replace(/^```(?:json)?\s*/i, "")
    .replace(/```$/i, "")
    .trim();
}

function normalizeDraftObject(value) {
  if (!value) return null;
  if (typeof value === "object") {
    const english = sanitizeDraft(value.english || value.en || value.reply || value.text || "");
    const chinese = sanitizeDraft(value.chinese || value.zh || value.translation || "");
    if (english) return { english, chinese, raw: english };
    return null;
  }

  const raw = sanitizeDraft(value);
  if (!raw) return null;

  try {
    const parsed = JSON.parse(stripCodeFence(raw));
    const normalized = normalizeDraftObject(parsed);
    if (normalized) return { ...normalized, raw };
  } catch {
    // Fall through to text parsing.
  }

  const englishMatch = raw.match(/(?:english|英文)\s*[:：]\s*([\s\S]*?)(?=(?:chinese|中文)\s*[:：]|$)/i);
  const chineseMatch = raw.match(/(?:chinese|中文)\s*[:：]\s*([\s\S]*)/i);
  const english = sanitizeDraft(englishMatch?.[1] || raw);
  const chinese = sanitizeDraft(chineseMatch?.[1] || "");

  return english ? { english, chinese, raw } : null;
}

function collectTextParts(value) {
  if (!value) return [];
  if (typeof value === "string") return [value];
  if (Array.isArray(value)) return value.flatMap(collectTextParts);
  if (typeof value !== "object") return [];

  return [value.text, value.content, value.output_text, value.value].flatMap(collectTextParts);
}

function extractTextFromPayload(payload) {
  const candidates = [
    payload?.choices?.[0]?.message?.content,
    payload?.choices?.[0]?.message?.reasoning_content,
    payload?.choices?.[0]?.text,
    payload?.message?.content,
    payload?.message?.reasoning_content,
    payload?.output_text,
    payload?.text,
    payload?.content,
    payload?.data?.choices?.[0]?.message?.content,
    payload?.data?.choices?.[0]?.message?.reasoning_content,
    payload?.data?.choices?.[0]?.text,
    payload?.data?.output_text,
    payload?.data?.text,
    payload?.data?.content
  ];

  if (Array.isArray(payload?.output)) {
    candidates.push(payload.output.flatMap((item) => [item?.content, item?.text, item?.output_text]));
  }

  return sanitizeDraft(collectTextParts(candidates).join("\n"));
}

function extractDraftFromPayload(payload) {
  const candidates = [
    payload?.choices?.[0]?.message?.content,
    payload?.choices?.[0]?.text,
    payload?.message?.content,
    payload?.output_text,
    payload?.text,
    payload?.content,
    payload?.data?.choices?.[0]?.message?.content,
    payload?.data?.output_text
  ];

  if (Array.isArray(payload?.output)) {
    candidates.push(payload.output.flatMap((item) => [item?.content, item?.text, item?.output_text]));
  }

  for (const candidate of candidates) {
    const draft = normalizeDraftObject(collectTextParts(candidate).join("\n"));
    if (draft) return draft;
  }

  return null;
}

function hasReasoningWithoutContent(payload) {
  const message = payload?.choices?.[0]?.message;
  const content = sanitizeDraft(collectTextParts(message?.content).join("\n"));
  const reasoning = sanitizeDraft(message?.reasoning_content);

  return Boolean(reasoning && !content);
}

function summarizePayloadShape(payload) {
  if (!payload || typeof payload !== "object") return typeof payload;

  const keys = Object.keys(payload).slice(0, 8);
  const choiceKeys = Object.keys(payload?.choices?.[0] || {}).slice(0, 8);
  const messageKeys = Object.keys(payload?.choices?.[0]?.message || {}).slice(0, 8);

  return `顶层字段：${keys.join(", ") || "无"}；choice字段：${choiceKeys.join(", ") || "无"}；message字段：${messageKeys.join(", ") || "无"}`;
}

async function analyzeImage(imageUrl, altText, settings, imageBase64 = "") {
    let imageData = imageBase64;
    let dataSource = imageBase64 ? "base64" : "url";
    let downloadError = null;
    if (!imageData && imageUrl) {
      try {
        console.log("[X Reply Assistant] SW downloading image:", imageUrl.slice(0, 100));
        imageData = await downloadImageAsBase64(imageUrl);
        dataSource = "base64-downloaded";
        console.log("[X Reply Assistant] image downloaded, base64 length:", imageData.length);
      } catch (err) {
        downloadError = err?.message || "网络错误";
        console.error("[X Reply Assistant] SW image download failed:", downloadError);
      }
    }
    if (!imageData) {
      throw new Error("图片下载失败：" + (downloadError || "无法获取图片数据") + "。请检查网络连接或确认图片链接可访问。");
    }
    if (!imageData.startsWith("data:image/")) {
      throw new Error("图片数据格式异常，预期 data:image/ 前缀，实际：" + imageData.slice(0, 60));
    }

    const endpoint = `${normalizeBaseUrl(settings.apiBaseUrl)}/chat/completions`;
    const messages = [
      { role: "system", content: "Describe this image in one short sentence in American English. Focus on what is shown, the mood, and any text visible. Be factual and concise." },
      { role: "user", content: [
        { type: "text", text: altText ? `Alt text: ${altText}. Describe this image briefly.` : "Describe this image briefly." },
        { type: "image_url", image_url: { url: imageData } }
      ] }
    ];
    const startTime = Date.now();
    const visionModel = settings.visionModel || DEFAULT_SETTINGS.visionModel;
    const response = await fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${settings.apiKey}` },
      body: JSON.stringify({ model: visionModel, messages, max_tokens: 2000, temperature: 0.3 })
    });
    const payload = await response.json().catch(() => ({}));
    const elapsed = Date.now() - startTime;
    const description = extractTextFromPayload(payload);
    appendLog({
      timestamp: new Date().toISOString(),
      type: "vision",
      model: visionModel,
      imageUrl: imageUrl.slice(0, 200),
      dataSource: dataSource,
      dataLength: imageData ? imageData.length : 0,
      status: response.status,
      elapsedMs: elapsed,
      description,
      payloadShape: summarizePayloadShape(payload),
      usage: payload?.usage || null
    }).catch(() => {});
    if (!response.ok) throw new Error(payload?.error?.message || "图片分析失败。");
    return description;
  }

const LOG_STORAGE_KEY = "llmLogs";
const SAVED_ANALYSES_KEY = "savedReplyAnalyses";
const TWEET_COPY_HISTORY_KEY = "tweetCopyUsedHistory";
const AUTO_COMMENT_HISTORY_KEY = "autoCommentHistory";
const AUTO_COMMENT_LOCK_KEY = "autoCommentRunLock";
const AUTO_COMMENT_LAST_RUN_KEY = "autoCommentLastRunDate";
const AUTO_COMMENT_ALARM_NAME = "daily-auto-comment";
const AUTO_COMMENT_LOCK_TIMEOUT_MS = 15 * 60 * 1000;
const MAX_LOG_ENTRIES = 200;
const SUCCESSFUL_REPLY_EXAMPLE_LIMIT = 20;
const SUCCESSFUL_REPLY_CANDIDATE_POOL = 80;
const SUCCESSFUL_REPLY_TEXT_LIMIT = 260;

async function appendLog(entry) {
  const stored = await chrome.storage.local.get({ [LOG_STORAGE_KEY]: [] });
  const logs = stored[LOG_STORAGE_KEY] || [];
  logs.push(entry);
  while (logs.length > MAX_LOG_ENTRIES) logs.shift();
  await chrome.storage.local.set({ [LOG_STORAGE_KEY]: logs });
}

async function getLogs() {
  const stored = await chrome.storage.local.get({ [LOG_STORAGE_KEY]: [] });
  return stored[LOG_STORAGE_KEY] || [];
}

async function clearLogs() {
  await chrome.storage.local.set({ [LOG_STORAGE_KEY]: [] });
}

function compactPromptText(value, limit = SUCCESSFUL_REPLY_TEXT_LIMIT) {
  const text = sanitizeDraft(value).replace(/\s+/g, " ");
  if (!text) return "";
  return text.length > limit ? text.slice(0, limit - 1) + "..." : text;
}

function replyEngagementScore(item) {
  return Number(item?.likeCount || 0) + Number(item?.repostCount || 0) * 2 + Number(item?.replyCount || 0);
}

function analysisTimestampValue(value) {
  const time = new Date(value || 0).getTime();
  return Number.isFinite(time) ? time : 0;
}

function normalizeSavedReplyAnalysis(entry) {
  const stats = entry?.stats || entry || {};
  if ((stats.analysisKind || "replies") === "posts") return null;
  const items = stats.allReplies || stats.sortedReplies || stats.topReplies || [];
  if (!Array.isArray(items) || !items.length) return null;
  return {
    timestamp: entry?.timestamp || stats.analyzedAt || "",
    items
  };
}

function normalizeSuccessfulReplyExample(item, analysisTimestamp) {
  const parentText = compactPromptText(item?.parentTweetText || item?.parentTweet?.text || "");
  const replyText = compactPromptText(item?.text || item?.replyText || item?.draftText || "");
  if (!parentText || !replyText) return null;

  return {
    key: item?.id || item?.tweetUrl || `${parentText}|${replyText}`,
    parentAuthor: compactPromptText([item?.parentTweetAuthorName, item?.parentTweetAuthorHandle].filter(Boolean).join(" "), 80),
    parentText,
    replyText,
    score: replyEngagementScore(item),
    likes: Number(item?.likeCount || 0),
    replies: Number(item?.replyCount || 0),
    reposts: Number(item?.repostCount || 0),
    views: Number(item?.viewCount || 0),
    analysisTimestamp
  };
}

async function getSuccessfulReplyExamples(limit = SUCCESSFUL_REPLY_EXAMPLE_LIMIT) {
  const stored = await chrome.storage.local.get({ [SAVED_ANALYSES_KEY]: [] });
  const analyses = (stored[SAVED_ANALYSES_KEY] || [])
    .map(normalizeSavedReplyAnalysis)
    .filter(Boolean)
    .sort((a, b) => analysisTimestampValue(b.timestamp) - analysisTimestampValue(a.timestamp));

  const examples = [];
  const seen = new Set();
  for (const analysis of analyses) {
    const sortedItems = analysis.items
      .slice()
      .sort((a, b) => replyEngagementScore(b) - replyEngagementScore(a));

    for (const item of sortedItems) {
      const example = normalizeSuccessfulReplyExample(item, analysis.timestamp);
      if (!example || seen.has(example.key)) continue;
      seen.add(example.key);
      examples.push(example);
      if (examples.length >= SUCCESSFUL_REPLY_CANDIDATE_POOL) break;
    }
    if (examples.length >= SUCCESSFUL_REPLY_CANDIDATE_POOL) break;
  }

  return examples
    .sort((a, b) => (b.score - a.score) || (analysisTimestampValue(b.analysisTimestamp) - analysisTimestampValue(a.analysisTimestamp)))
    .slice(0, limit);
}

function formatSuccessfulParentPostExamples(examples) {
  if (!examples?.length) return "(no saved high-performing reply examples yet)";
  return examples.map((item, index) => [
    `#${index + 1}`,
    item.parentAuthor ? `original_post_author: ${item.parentAuthor}` : "",
    `original_post: ${item.parentText}`,
    `successful_reply_metrics: likes=${item.likes}, replies=${item.replies}, reposts=${item.reposts}, views=${item.views}`
  ].filter(Boolean).join("\n")).join("\n\n");
}

function formatSuccessfulReplyExamples(examples) {
  if (!examples?.length) return "(no saved high-performing reply examples yet)";
  return examples.map((item, index) => [
    `#${index + 1}`,
    item.parentAuthor ? `original_post_author: ${item.parentAuthor}` : "",
    `original_post: ${item.parentText}`,
    `our_successful_reply: ${item.replyText}`,
    `metrics: likes=${item.likes}, replies=${item.replies}, reposts=${item.reposts}, views=${item.views}`
  ].filter(Boolean).join("\n")).join("\n\n");
}

function isOverusedProfileBaitDraft(draft) {
  const text = sanitizeDraft(
    typeof draft === "object" ? (draft.english || draft.text || draft.raw || "") : draft
  ).toLowerCase();
  if (!text) return false;

  return [
    /\bi (have|got|have got)\b.{0,40}\b(similar|same|just like|like that)\b.{0,40}\b(pic|photo|picture|one)\b/,
    /\b(similar|same)\b.{0,30}\b(pic|photo|picture)\b.{0,40}\b(on|in) my phone\b/,
    /\btoo shy\b.{0,40}\b(post|share|upload)\b/,
    /\bi'?m too shy to\b.{0,30}\b(post|share|upload)\b/,
    /\bin my closet\b/,
    /\bi have that exact\b/,
    /\bi'?m active (now|rn|right now)\b/
  ].some((pattern) => pattern.test(text));
}

async function getUsedTweetCopyHistoryText() {
  const stored = await chrome.storage.local.get({ [TWEET_COPY_HISTORY_KEY]: [] });
  const history = stored[TWEET_COPY_HISTORY_KEY] || [];
  return history
    .slice(0, 300)
    .map((item, index) => {
      const english = sanitizeDraft(item?.english || "");
      const usedAt = sanitizeDraft(item?.usedAt || "");
      return english ? `${index + 1}. ${english}${usedAt ? ` (${usedAt})` : ""}` : "";
    })
    .filter(Boolean)
    .join("\n");
}

async function getSettings() {
  return chrome.storage.sync.get(DEFAULT_SETTINGS);
}

function getTodayKey(date = new Date()) {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function getNextRunDate(hour, minute) {
  const now = new Date();
  const target = new Date(now);
  target.setHours(Number(hour) || 0, Number(minute) || 0, 0, 0);
  if (target <= now) {
    target.setDate(target.getDate() + 1);
  }
  return target;
}

async function appendAutoCommentHistory(entry) {
  const stored = await chrome.storage.local.get({ [AUTO_COMMENT_HISTORY_KEY]: [] });
  const history = stored[AUTO_COMMENT_HISTORY_KEY] || [];
  history.unshift(entry);
  while (history.length > 100) history.pop();
  await chrome.storage.local.set({ [AUTO_COMMENT_HISTORY_KEY]: history });
}

async function getAutoCommentHistory() {
  const stored = await chrome.storage.local.get({ [AUTO_COMMENT_HISTORY_KEY]: [] });
  return stored[AUTO_COMMENT_HISTORY_KEY] || [];
}

async function getRunLock() {
  const stored = await chrome.storage.local.get({ [AUTO_COMMENT_LOCK_KEY]: null });
  const lock = stored[AUTO_COMMENT_LOCK_KEY];
  if (!lock) return null;
  if (Date.now() > (lock.expiresAt || 0)) return null;
  return lock;
}

async function acquireRunLock(trigger) {
  const current = await getRunLock();
  if (current) return null;
  const lock = { startedAt: Date.now(), trigger, expiresAt: Date.now() + AUTO_COMMENT_LOCK_TIMEOUT_MS };
  await chrome.storage.local.set({ [AUTO_COMMENT_LOCK_KEY]: lock });
  return lock;
}

async function releaseRunLock() {
  await chrome.storage.local.remove(AUTO_COMMENT_LOCK_KEY);
}

async function setLastRunDate(value) {
  await chrome.storage.local.set({ [AUTO_COMMENT_LAST_RUN_KEY]: value });
}

async function getLastRunDate() {
  const stored = await chrome.storage.local.get({ [AUTO_COMMENT_LAST_RUN_KEY]: "" });
  return stored[AUTO_COMMENT_LAST_RUN_KEY] || "";
}

async function sendMessageToTab(tabId, message, attempts = 10, delayMs = 500) {
  let lastError = null;
  for (let i = 0; i < attempts; i++) {
    try {
      const response = await chrome.tabs.sendMessage(tabId, message);
      if (response) return response;
    } catch (error) {
      lastError = error;
    }
    await new Promise((resolve) => setTimeout(resolve, delayMs));
  }
  throw new Error(lastError?.message || "无法与页面脚本通信。请确认内容脚本已加载。");
}

async function findXTab() {
  const tabs = await chrome.tabs.query({ url: ["https://x.com/*", "https://twitter.com/*"] });
  return tabs.find((tab) => tab.id != null) || null;
}

async function ensureXTab(url) {
  const existing = await findXTab();
  if (existing?.id != null) {
    await chrome.tabs.update(existing.id, { active: true });
    return existing;
  }

  const tab = await chrome.tabs.create({ url, active: true });
  return tab;
}

function normalizeTweetCandidate(tweet) {
  if (!tweet || !tweet.id || !tweet.tweetUrl) return null;
  return {
    ...tweet,
    text: sanitizeDraft(tweet.text || ""),
    tweetUrl: sanitizeDraft(tweet.tweetUrl || "")
  };
}

function isRecentDuplicate(text, history) {
  const normalized = sanitizeDraft(text).toLowerCase();
  if (!normalized) return false;
  return history.some((item) => sanitizeDraft(item?.draftText || item?.replyText || "").toLowerCase() === normalized);
}

function getPostedCountForDate(history, dateKey) {
  return history.filter((item) => item?.status === "posted" && getTodayKey(new Date(item.timestamp || 0)) === dateKey).length;
}

function wasTweetHandled(tweet, history) {
  return history.some((item) => item?.tweetId === tweet.id || item?.tweetUrl === tweet.tweetUrl);
}

function validateDraftText(text, history) {
  const normalized = sanitizeDraft(text);
  if (!normalized) throw new Error("模型没有返回可用评论。");
  if (normalized.length > 280) throw new Error("评论超过 X 字数限制。");
  if (/```/.test(normalized)) throw new Error("评论包含代码块，已拒绝发布。");
  if (isRecentDuplicate(normalized, history)) throw new Error("评论与最近发布内容重复。");
  return normalized;
}

async function scheduleAutoCommentAlarm() {
  const settings = await getSettings();
  await chrome.alarms.clear(AUTO_COMMENT_ALARM_NAME);
  if (!settings.autoCommentEnabled) return;
  const nextRun = getNextRunDate(settings.autoCommentHour, settings.autoCommentMinute);
  const delayInMinutes = Math.max(1, Math.round((nextRun.getTime() - Date.now()) / 60000));
  await chrome.alarms.create(AUTO_COMMENT_ALARM_NAME, { delayInMinutes, periodInMinutes: 1440 });
}

async function runAutoCommentCycle(trigger) {
  const settings = await getSettings();
  if (!settings.autoCommentEnabled && trigger !== "manual") {
    return { ok: false, error: "自动评论未启用。" };
  }
  if (!settings.apiKey) {
    return { ok: false, error: "尚未配置 API 密钥。请先打开扩展设置页面进行配置。" };
  }

  const lock = await acquireRunLock(trigger);
  if (!lock) {
    return { ok: false, error: "已有自动评论任务正在运行。" };
  }

  try {
    const todayKey = getTodayKey();
    const lastRunDate = await getLastRunDate();
    const history = await getAutoCommentHistory();
    const postedToday = getPostedCountForDate(history, todayKey);
    if (lastRunDate === todayKey && postedToday >= Number(settings.autoDailyLimit || DEFAULT_SETTINGS.autoDailyLimit)) {
      return { ok: false, error: "今天已经达到自动评论上限。" };
    }

    const tab = await ensureXTab(settings.autoFeedUrl || "https://x.com/home");
    if (!tab?.id) {
      throw new Error("无法打开 X 页面。");
    }

    await chrome.tabs.update(tab.id, { url: settings.autoFeedUrl || "https://x.com/home", active: true });
    await new Promise((resolve) => setTimeout(resolve, 5000));

    const ping = await sendMessageToTab(tab.id, { type: MESSAGE_TYPES.PING });
    if (!ping?.ok) {
      throw new Error("内容脚本未就绪。");
    }

    const scan = await sendMessageToTab(tab.id, {
      type: MESSAGE_TYPES.SCAN_AUTO_COMMENT_CANDIDATES,
      maxScrolls: settings.autoScanScrolls,
      candidateLimit: settings.autoCandidateLimit
    });
    if (!scan?.ok) {
      throw new Error(scan?.error || "扫描候选失败。");
    }

    const candidates = (scan.candidates || [])
      .map(normalizeTweetCandidate)
      .filter(Boolean)
      .filter((tweet) => !wasTweetHandled(tweet, history));
    if (!candidates.length) {
      return { ok: false, error: "未找到可评论的候选推文。" };
    }

    const candidateTargets = await selectReplyTargets(candidates);
    const selected = candidateTargets
      .map((target) => candidates.find((tweet) => tweet.id === target.id))
      .find(Boolean);
    if (!selected) {
      return { ok: false, error: "模型未选出合适目标。" };
    }

    const draft = await generateReply(selected);
    const replyText = validateDraftText(draft?.english || draft?.text || draft, history);
    await chrome.tabs.update(tab.id, { url: selected.tweetUrl, active: true });
    await new Promise((resolve) => setTimeout(resolve, 6000));
    await sendMessageToTab(tab.id, { type: MESSAGE_TYPES.PING });
    const postResult = await sendMessageToTab(tab.id, {
      type: MESSAGE_TYPES.POST_REPLY,
      tweetId: selected.id,
      draftText: replyText
    });

    const attemptRecord = {
      trigger,
      tweetId: selected.id,
      tweetUrl: selected.tweetUrl,
      authorHandle: selected.authorHandle || "",
      draftText: replyText,
      reason: candidateTargets.find((target) => target.id === selected.id)?.reason || "",
      status: postResult?.ok ? "posted" : "failed",
      error: postResult?.ok ? "" : (postResult?.error || "发布失败。"),
      timestamp: new Date().toISOString()
    };
    await appendAutoCommentHistory(attemptRecord);

    if (!postResult?.ok) {
      throw new Error(postResult?.error || "发布失败。");
    }

    const record = {
      ...attemptRecord,
      status: "posted"
    };
    await appendLog({
      timestamp: record.timestamp,
      type: "auto-comment",
      trigger,
      tweetId: selected.id,
      tweetUrl: selected.tweetUrl,
      status: "posted",
      reason: record.reason,
      draftText: replyText
    });
    await setLastRunDate(todayKey);
    return { ok: true, message: "自动评论已发布。" };
  } catch (error) {
    await appendLog({
      timestamp: new Date().toISOString(),
      type: "auto-comment",
      trigger,
      status: "failed",
      error: error?.message || "自动评论失败。"
    });
    throw error;
  } finally {
    await releaseRunLock().catch(() => {});
  }
}


async function readExtensionText(path) {
  const response = await fetch(chrome.runtime.getURL(path));
  if (!response.ok) throw new Error("读取素材文件失败：" + path);
  return response.text();
}

function getUSDateContext() {
  const now = new Date();
  return new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York",
    weekday: "long",
    year: "numeric",
    month: "long",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit"
  }).format(now);
}

function buildTweetCopyMessages(historyText, usedHistoryText, referencesText) {
  const prompt = [
    "You are a viral X/Twitter account-growth copywriting expert.",
    "You are growing an X/Twitter account and want strong traffic, replies, and engagement.",
    "The account theme is: documenting the daily activities, fitness records, and lifestyle of a sexy adult woman.",
    "Use a suggestive but platform-safe tone. Do not write explicit sexual acts, coercive language, age-play, or minor-coded framing.",
    "Do not use or ask for an image. Generate the tweet copy directly from the account voice, past history, references, and today's context.",
    "The final tweet should be direct, simple, flirty, and reply-bait focused. It should invite men to answer immediately.",
    "Prefer short questions, playful honesty prompts, and imagined first-meeting scenarios.",
    "Make the English sound like a native US X/Twitter user casually posting from her phone, not like translated marketing copy.",
    "Use everyday American phrasing, contractions, lowercase when natural, small imperfections, and a familiar girl-next-door vibe.",
    "Strong target style examples: 'Am I your type?', 'What was the first thing that caught your attention in this photo?', 'Be honest — did you pretend not to notice?', 'Imagine we randomly met during a walk 😊 What would be the first thing you'd say? I'm genuinely curious to read your answers 👇'.",
    "You may mention 'this photo' generically, but do not describe specific image details, outfits, locations, time, weather, transport, city, events, or actions.",
    "Avoid making up concrete scene details such as train rides, 5am, gym sessions, restaurants, cars, airports, or exact activities.",
    "Avoid stiff or translated phrases such as 'do you like this real look', 'I became the distraction', 'this photo is very attractive', 'how do you evaluate me', or overly polished complete sentences.",
    "Avoid generic influencer captions, hashtags, links, sales language, engagement-farming clichés that feel corporate, and excessive emojis.",
    "Target length: 4-24 English words. One or two short sentences max.",
    "Past tweets from the original file are provided under HISTORY_FILE. Confirmed used tweets are provided under CONFIRMED_USED_HISTORY.",
    "Treat CONFIRMED_USED_HISTORY as already posted. Do not reuse the same wording, opening phrase, question structure, or hook pattern.",
    "Avoid near-duplicates: change the setup, sentence rhythm, main question, and emotional angle from the used history.",
    "If a used tweet asks 'am I your type', do not generate another 'am I your...' variant. If a used tweet asks what caught attention, do not generate another first-attention question.",
    "Write today's post based on the account voice, past tweets, confirmed used history, and reference tweets.",
    "You may consider the current US date/time, US holidays, seasonal context, and recent entertainment/pop-culture energy, but do not invent specific breaking news unless it is obvious from the prompt.",
    "Do not copy the references verbatim. Avoid repeating recent history too closely.",
    "Output only compact JSON with this exact shape: {\"english\":\"...\",\"chinese\":\"...\",\"why\":\"...\"}.",
    "The english field is the final tweet copy. Keep it native, casual, localized for US X, direct, flirty, reply-oriented, and suitable for X. Do not use hashtags by default.",
    "The chinese field is a natural Chinese translation for the user interface.",
    "The why field is one short Chinese sentence explaining the hook.",
    "",
    `CURRENT US DATE/TIME: ${getUSDateContext()}`,
    "",
    "HISTORY_FILE:",
    historyText,
    "",
    "CONFIRMED_USED_HISTORY:",
    usedHistoryText || "(none yet)",
    "",
    "REFERENCES:",
    referencesText
  ].join("\n");

  return [
    {
      role: "system",
      content: "You write short, direct, viral, platform-safe X/Twitter copy for an adult beauty daily-life persona. The copy should feel like a native US woman posting a flirty reply-bait question from her phone. Return JSON only."
    },
    {
      role: "user",
      content: prompt
    }
  ];
}

function normalizeTweetCopyObject(value) {
  if (!value) return null;
  if (typeof value === "object") {
    const english = sanitizeDraft(value.english || value.en || value.tweet || value.text || "");
    const chinese = sanitizeDraft(value.chinese || value.zh || value.translation || "");
    const why = sanitizeDraft(value.why || value.reason || "");
    if (english) return { english, chinese, why };
    return null;
  }

  const raw = sanitizeDraft(value);
  if (!raw) return null;
  try {
    return normalizeTweetCopyObject(JSON.parse(stripCodeFence(raw)));
  } catch {
    return { english: raw, chinese: "", why: "" };
  }
}

async function generateTweetCopy() {
  const settings = await getSettings();
  if (!settings.apiKey) throw new Error("请先在设置页填写 API 密钥。");

  const [historyText, usedHistoryText, referencesText] = await Promise.all([
    readExtensionText("data/history.txt"),
    getUsedTweetCopyHistoryText(),
    readExtensionText("data/references.txt")
  ]);

  const endpoint = `${normalizeBaseUrl(settings.apiBaseUrl)}/chat/completions`;
  const model = settings.tweetCopyModel || DEFAULT_SETTINGS.tweetCopyModel;
  const startTime = Date.now();
  const requestBody = {
    model,
    messages: buildTweetCopyMessages(historyText, usedHistoryText, referencesText),
    temperature: 0.85,
    max_tokens: Math.min(1200, Math.max(200, Number.parseInt(settings.maxTokens, 10) || DEFAULT_SETTINGS.maxTokens))
  };

  const response = await fetch(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${settings.apiKey}`
    },
    body: JSON.stringify(requestBody)
  });
  const payload = await response.json().catch(() => ({}));
  const elapsed = Date.now() - startTime;
  const copy = normalizeTweetCopyObject(payload?.choices?.[0]?.message?.content || payload?.output_text || payload);

  appendLog({
    timestamp: new Date().toISOString(),
    type: "tweet-copy",
    model,
    mode: "direct",
    status: response.status,
    elapsedMs: elapsed,
    copy,
    usage: payload?.usage || null
  }).catch(() => {});

  if (!response.ok) throw new Error(payload?.error?.message || "生成推特文案失败。");
  if (!copy?.english) throw new Error("模型没有返回可用文案。");
  return copy;
}

async function getTweetImageDescription(tweet, settings) {
  if (!tweet?.firstImageUrl) return "";

  let base64Data = tweet.imageBase64 || "";
  if (!base64Data) {
    try {
      base64Data = await downloadImageAsBase64(tweet.firstImageUrl);
    } catch {
      return "Image is present, but image analysis failed.";
    }
  }

  try {
    return await analyzeImage(tweet.firstImageUrl, tweet.imageAltText || "", settings, base64Data);
  } catch {
    return "Image is present, but image analysis failed.";
  }
}

function buildReplyTargetSelectionMessages(candidates, successfulReplyExamples = []) {
  const candidateText = candidates.map((item, index) => [
    `#${index + 1}`,
    `id: ${item.id}`,
    `author: ${item.authorName || ""} ${item.authorHandle || ""}`.trim(),
    `text: ${item.text || ""}`,
    `image_description: ${item.imageDescription || "No image description."}`,
    `stats: replies=${item.replyCount || 0}, reposts=${item.repostCount || 0}, likes=${item.likeCount || 0}, views=${item.viewCount || 0}`,
    `local_interest_score: ${item.maleInterestScore || 0}`,
    `local_interest_reasons: ${(item.maleInterestReasons || []).join(", ") || "none"}`
  ].join("\n")).join("\n\n");
  const successfulParentPosts = formatSuccessfulParentPostExamples(successfulReplyExamples);

  return [
    {
      role: "system",
      content: [
        "You are selecting which X/Twitter posts our account should reply to.",
        "Our account persona is a young adult woman with a warm girl-next-door vibe: familiar, casual, approachable, lightly playful, and naturally chatty.",
        "Choose posts that are likely to interest our target male audience or that this persona could naturally reply to without sounding forced.",
        "Use both the tweet text and the image description. Do not rely only on metrics.",
        "Use saved original-post examples from previously high-performing replies as calibration for what kinds of source posts work.",
        "Do not require candidates to be exact matches to those examples; compare topic, social opening, simplicity, and reply potential.",
        "Prefer posts with good reply-bait potential: everyday situations, attractive lifestyle images, sports/games/tech/pop-culture hooks, light controversy, or easy low-friction questions.",
        "Skip posts that are too political, tragic, hateful, explicit, risky, overly niche, hard to understand, or unrelated to the persona.",
        "It is fine to select zero posts if none are worth replying to.",
        "Return only compact JSON with this exact shape: {\"targets\":[{\"id\":\"...\",\"shouldReply\":true,\"reason\":\"short Chinese reason\"}]}."
      ].join(" ")
    },
    {
      role: "user",
      content: [
        "Evaluate these currently displayed candidate posts and select which ones should receive reply drafts.",
        "",
        "SAVED ORIGINAL POSTS FROM HIGH-PERFORMING REPLIES:",
        successfulParentPosts,
        "",
        "CURRENT CANDIDATE POSTS:",
        "",
        candidateText
      ].join("\n")
    }
  ];
}

function normalizeReplyTargetSelection(payload) {
  const raw = collectTextParts(
    payload?.choices?.[0]?.message?.content ||
    payload?.choices?.[0]?.text ||
    payload?.output_text ||
    payload?.content ||
    payload
  ).join("\n");

  try {
    const parsed = typeof payload === "object" && payload?.targets ? payload : JSON.parse(stripCodeFence(raw));
    const targets = Array.isArray(parsed?.targets) ? parsed.targets : Array.isArray(parsed) ? parsed : [];
    return targets
      .map((item) => ({
        id: sanitizeDraft(item.id || item.tweetId || ""),
        shouldReply: item.shouldReply !== false,
        reason: sanitizeDraft(item.reason || "")
      }))
      .filter((item) => item.id && item.shouldReply);
  } catch {
    return [];
  }
}

async function selectReplyTargets(tweets) {
  const settings = await getSettings();
  if (!settings.apiKey) {
    throw new Error("尚未配置 API 密钥。请先打开扩展设置页面进行配置。");
  }

  const candidates = (Array.isArray(tweets) ? tweets : [])
    .filter((tweet) => tweet?.id && tweet?.text)
    .slice(0, 10);
  if (!candidates.length) return [];

  const enriched = [];
  for (const tweet of candidates) {
    enriched.push({
      ...tweet,
      imageDescription: await getTweetImageDescription(tweet, settings)
    });
  }
  const successfulReplyExamples = await getSuccessfulReplyExamples(SUCCESSFUL_REPLY_EXAMPLE_LIMIT);

  const endpoint = `${normalizeBaseUrl(settings.apiBaseUrl)}/chat/completions`;
  const model = settings.model || DEFAULT_SETTINGS.model;
  const requestBody = {
    model,
    messages: buildReplyTargetSelectionMessages(enriched, successfulReplyExamples),
    temperature: 0.25,
    max_tokens: 1200
  };
  const startTime = Date.now();
  const response = await fetch(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${settings.apiKey}`
    },
    body: JSON.stringify(requestBody)
  });
  const payload = await response.json().catch(() => ({}));
  const elapsed = Date.now() - startTime;
  const targets = normalizeReplyTargetSelection(payload);

  appendLog({
    timestamp: new Date().toISOString(),
    type: "reply-target-selection",
    model,
    candidateCount: enriched.length,
    selectedCount: targets.length,
    successfulReplyExampleCount: successfulReplyExamples.length,
    targets,
    status: response.status,
    elapsedMs: elapsed,
    usage: payload?.usage || null
  }).catch(() => {});

  if (!response.ok) throw new Error(payload?.error?.message || "筛选应回复推文失败。");
  return targets;
}

function buildMessages(tweet, settings, retryWithoutReasoning = false, mediaContext = "", successfulReplyExamples = [], avoidOverusedProfileBait = false) {
  const customPrompt = settings.customPrompt?.trim();
  const personaPrompt = settings.personaPrompt?.trim() || DEFAULT_SETTINGS.personaPrompt;
  const contextPrompt = "Interpret X posts with social-media common sense. Text and image may intentionally mismatch as a meme, bait, roleplay, thirst trap, or ironic contrast. Do not assume the image is wrong or say things like 'wrong pic', 'did you upload the wrong image', or 'what does this have to do with it'. When text and image conflict, respond to the intended vibe or joke in the text first, and only lightly acknowledge the contrast if it helps.";
  const profileCuriosityPrompt = "Optional growth goal: profile-curiosity bait is rare, not the default. Use it only when the current post directly invites comparison to the persona's own profile, outfit, photo, routine, or playful self-reference. Most replies should respond to the post itself with a small observation, a teasing question, a reaction to the mood, or a conversational hook. Do not use recurring self-photo claims like 'I have a similar pic', 'it's on my phone', 'I'm too shy to post', 'I have the same outfit', or 'I'm active right now'. Never force this angle into news, serious topics, arguments, condolences, politics, or posts where it would feel off-topic. Do not give explicit commands like 'click my profile', 'follow me', or 'check my page'.";
  const stylePrompt = customPrompt || "Write one short reply in natural American English. Sound like a real person typing quickly on their phone -- lowercase is fine, run-on thoughts are fine, you can drop periods and commas, use fragments, keep it loose and unpolished. It should feel like a casual text message or a quick X reply, not a crafted statement. Keep it warm, lightly playful, and easy to reply to. Do not use hashtags, links, sales language, generic compliments, excessive emojis, or over-politeness. Absolutely no AI assistant tone.";
  const successfulReplyBlock = formatSuccessfulReplyExamples(successfulReplyExamples);

  const messages = [
    {
      role: "system",
      content: [
        "Generate one final X/Twitter reply that will be posted automatically.",
        personaPrompt,
        contextPrompt,
        profileCuriosityPrompt,
        "Make it read like a real American user wrote it on X.",
        "You may receive examples of original posts and our previous high-performing replies. Use them only to learn target fit, conversational shape, and casual rhythm.",
        "Never copy example wording or invent example-specific facts. Do not claim the persona owns, wears, has, is doing, or is currently online unless the current target post directly supports that claim.",
        "Avoid repetitive self-photo/profile-bait templates, especially claims about having a similar photo, keeping it on the phone, being too shy to post it, owning the same clothes, or being active right now.",
        "Return only compact JSON with this exact shape: {\"english\":\"...\",\"chinese\":\"...\"}.",
        "The english field is the actual X reply. The chinese field is a faithful Chinese translation for the user interface only.",
        "Do not return reasoning, analysis, markdown fences, or hidden-thought style content.",
        "Do not include hashtags, links, explicit requests to follow, DM, click, buy, insults, sexual harassment, or unsupported claims that conflict with the tweet."
      ].join(" ")
    },
    {
      role: "user",
      content: [
        `目标语言：${settings.replyLanguage || DEFAULT_SETTINGS.replyLanguage}`,
        `风格要求：${stylePrompt}`,
        `主页好奇心要求：${profileCuriosityPrompt}`,
        "推文上下文：",
        `作者：${tweet.authorName || "未知"} ${tweet.authorHandle || ""}`.trim(),
        `正文：${tweet.text}`,
        mediaContext ? `Media context is secondary; use it only to understand the vibe, not to override the tweet text. ${mediaContext}` : "",
        `评论数：${tweet.replyCount || 0}`,
        `转发数：${tweet.repostCount || 0}`,
        `点赞数：${tweet.likeCount || 0}`,
        "",
        "REFERENCE EXAMPLES FROM SAVED HIGH-PERFORMING REPLIES:",
        "Each example includes the original post and our reply that performed well. Use these as style and selection references only. Do not copy their concrete facts.",
        successfulReplyBlock,
        "",
        "Avoid overused angles: do not say you have a similar pic/photo, that it is on your phone, that you are too shy to post/share it, that you own the same outfit, or that you are active right now.",
        "Prefer one of these alternate reply angles when it fits: react to the mood, ask a tiny playful question, notice one specific detail from the post, tease the situation, or give a short human agreement/disagreement.",
        "",
        "生成一条简短的英文评论草稿，并给出对应中文翻译。只输出 JSON。"
      ].join("\n")
    }
  ];

  if (retryWithoutReasoning) {
    messages.push({
      role: "user",
      content: "上一次响应没有在 message.content 中返回最终 JSON。请不要输出 reasoning_content，只在 content 中返回 {\"english\":\"...\",\"chinese\":\"...\"}。"
    });
  }

  if (avoidOverusedProfileBait) {
    messages.push({
      role: "user",
      content: "The previous draft used an over-repeated self-photo/profile-bait pattern. Rewrite from a different angle. Do not mention having a similar pic/photo, your phone, being shy to post/share, owning the same outfit, or being active now. Reply to the target post itself."
    });
  }

  return messages;
}

async function requestChatCompletion(endpoint, settings, tweet, retryWithoutReasoning = false, mediaContext = "", successfulReplyExamples = [], avoidOverusedProfileBait = false) {
  const requestBody = {
    model: settings.model || DEFAULT_SETTINGS.model,
    messages: buildMessages(tweet, settings, retryWithoutReasoning, mediaContext, successfulReplyExamples, avoidOverusedProfileBait),
    temperature: 0.7,
    max_tokens: Math.min(8000, Math.max(100, Number.parseInt(settings.maxTokens, 10) || DEFAULT_SETTINGS.maxTokens))
  };
  const startTime = Date.now();
  const response = await fetch(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${settings.apiKey}`
    },
    body: JSON.stringify(requestBody)
  });

  const payload = await response.json().catch(() => ({}));
  const elapsed = Date.now() - startTime;
  appendLog({
    timestamp: new Date().toISOString(),
    type: "reply",
    model: requestBody.model,
    tweetId: tweet?.id || "",
    tweetText: (tweet?.text || "").slice(0, 200),
    mediaContext: mediaContext || "",
    successfulReplyExampleCount: successfulReplyExamples.length,
    avoidOverusedProfileBait: !!avoidOverusedProfileBait,
    requestTokens: requestBody.max_tokens,
    status: response.status,
    elapsedMs: elapsed,
    draft: payload?.choices?.[0]?.message?.content || "",
    usage: payload?.usage || null
  }).catch(() => {});

  if (!response.ok) {
    const message = payload?.error?.message || `AI 请求失败，HTTP 状态码：${response.status}。`;
    throw new Error(message);
  }

  const draft = extractDraftFromPayload(payload);
  return { draft, payload };
}

async function generateReply(tweet) {
  if (!tweet?.text) {
    throw new Error("缺少推文正文。");
  }

  const settings = await getSettings();
  if (!settings.apiKey) {
    throw new Error("尚未配置 API 密钥。请先打开扩展设置页面进行配置。");
  }

  let mediaContext = "";
    let mediaLabel = "";
    if (tweet.hasVideo) {
      mediaContext = "推文附带一个视频资源。";
      mediaLabel = "来源：视频（未分析）";
    } else if (tweet.firstImageUrl && settings.visionScoringEnabled) {
      // Ensure we have base64 before calling analyzeImage.
      // Layer 1: content.js may have already provided imageBase64.
      // Layer 2: if empty, download here in the service worker.
      let base64Data = tweet.imageBase64 || "";
      if (!base64Data) {
        try {
          console.log("[X Reply Assistant] imageBase64 missing from content script, downloading in SW…");
          base64Data = await downloadImageAsBase64(tweet.firstImageUrl);
          console.log("[X Reply Assistant] SW download succeeded, base64 length:", base64Data.length);
        } catch (dlError) {
          console.error("[X Reply Assistant] SW download also failed:", dlError?.message);
        }
      } else {
        console.log("[X Reply Assistant] using base64 from content script, length:", base64Data.length);
      }
      try {
        const imageDescription = await analyzeImage(tweet.firstImageUrl, tweet.imageAltText || "", settings, base64Data);
        mediaContext = imageDescription ? `推文图片描述：${imageDescription}` : "";
        mediaLabel = imageDescription ? "来源：图片分析" : "";
      } catch (error) {
        console.error("[X Reply Assistant] analyzeImage failed:", error?.message);
        mediaContext = "推文包含图片（分析失败）。";
        mediaLabel = "来源：图片（分析失败）";
      }
    } else if (tweet.firstImageUrl) {
      mediaContext = "推文包含图片。";
        mediaLabel = "来源：图片（未启用分析）";
    }

  const endpoint = `${normalizeBaseUrl(settings.apiBaseUrl)}/chat/completions`;
  const successfulReplyExamples = await getSuccessfulReplyExamples(SUCCESSFUL_REPLY_EXAMPLE_LIMIT);
  let { draft, payload } = await requestChatCompletion(endpoint, settings, tweet, false, mediaContext, successfulReplyExamples);

  if (!draft && hasReasoningWithoutContent(payload)) {
    ({ draft, payload } = await requestChatCompletion(endpoint, settings, tweet, true, mediaContext, successfulReplyExamples));
  }

  if (draft && isOverusedProfileBaitDraft(draft)) {
    appendLog({
      timestamp: new Date().toISOString(),
      type: "reply-retry",
      reason: "overused-profile-bait",
      tweetId: tweet?.id || "",
      rejectedDraft: typeof draft === "object" ? (draft.english || draft.text || draft.raw || "") : draft
    }).catch(() => {});
    ({ draft, payload } = await requestChatCompletion(endpoint, settings, tweet, false, mediaContext, successfulReplyExamples, true));
    if (draft && isOverusedProfileBaitDraft(draft)) {
      throw new Error("模型连续生成了重复的自我照片/主页引流模板，已拒绝使用。请重新生成。");
    }
  }

  if (!draft) {
    const reasoningHint = hasReasoningWithoutContent(payload) ? "检测到模型返回了 reasoning_content 但 content 为空；请换用非推理/聊天模型，或在网关中关闭推理输出。" : "";
    throw new Error(`AI 响应中没有可用的评论草稿。${reasoningHint}请确认 API 基础地址使用 chat/completions 兼容接口，且模型 ${settings.model || DEFAULT_SETTINGS.model} 会在 message.content 返回文本。${summarizePayloadShape(payload)}`);
  }

  if (draft && typeof draft === "object") {
      draft.mediaLabel = mediaLabel;
    }
    return draft;
}

async function downloadImageAsBase64(url) {
  if (!url) throw new Error("URL 为空");

  const strategies = [
    {
      label: "default",
      options: {}
    },
    {
      label: "credentials:include",
      options: { credentials: "include" }
    },
    {
      label: "no-cors",
      options: { mode: "no-cors" }
    }
  ];

  // Also try fix.twimg.com as an alternate CDN host
  const urls = [url];
  if (url.includes("pbs.twimg.com")) {
    urls.push(url.replace("pbs.twimg.com", "fix.twimg.com"));
  }

  let lastError = null;

  for (const targetUrl of urls) {
    for (const strategy of strategies) {
      try {
        console.log(`[X Reply Assistant] trying fetch: ${strategy.label} → ${targetUrl.slice(0, 80)}`);
        const response = await fetch(targetUrl, strategy.options);

        if (!response.ok) {
          lastError = `${strategy.label}: HTTP ${response.status} ${response.statusText || ""}`;
          console.warn(`[X Reply Assistant] fetch failed: ${lastError}`);
          continue;
        }

        // no-cors returns opaque response, body cannot be read
        if (response.type === "opaque") {
          lastError = `${strategy.label}: opaque response (body unreadable)`;
          console.warn(`[X Reply Assistant] ${lastError}`);
          continue;
        }

        const buffer = await response.arrayBuffer();
        if (buffer.byteLength === 0) {
          lastError = `${strategy.label}: empty response body`;
          console.warn(`[X Reply Assistant] ${lastError}`);
          continue;
        }

        const bytes = new Uint8Array(buffer);
        let binary = "";
        for (let i = 0; i < bytes.byteLength; i++) {
          binary += String.fromCharCode(bytes[i]);
        }
        const contentType = response.headers.get("content-type") || "image/jpeg";
        const base64 = "data:" + contentType + ";base64," + btoa(binary);
        console.log(`[X Reply Assistant] fetch succeeded: ${strategy.label}, size=${buffer.byteLength}, base64 length=${base64.length}`);
        return base64;
      } catch (err) {
        lastError = `${strategy.label}: ${err?.message || "unknown error"}`;
        console.warn(`[X Reply Assistant] fetch error: ${lastError}`);
      }
    }
  }

  throw new Error("所有下载策略均失败。最后错误: " + (lastError || "未知错误"));
}

// Open side panel when extension icon is clicked
chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});

chrome.runtime.onInstalled.addListener(() => {
  scheduleAutoCommentAlarm().catch(() => {});
});

chrome.runtime.onStartup.addListener(() => {
  scheduleAutoCommentAlarm().catch(() => {});
});

chrome.storage.onChanged.addListener((changes, areaName) => {
  if (areaName !== "sync") return;
  if (changes.autoCommentEnabled || changes.autoCommentHour || changes.autoCommentMinute) {
    scheduleAutoCommentAlarm().catch(() => {});
  }
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm?.name !== AUTO_COMMENT_ALARM_NAME) return;
  runAutoCommentCycle("alarm").catch(() => {});
});

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type === MESSAGE_TYPES.FETCH_IMAGE_BASE64) {
    downloadImageAsBase64(message.url)
      .then((base64) => sendResponse({ ok: true, base64 }))
      .catch((error) => sendResponse({ ok: false, error: error?.message || "图片下载失败。" }));
    return true;
  }

  if (message?.type === MESSAGE_TYPES.GENERATE_REPLY) {
    generateReply(message.tweet)
      .then((draft) => sendResponse({ ok: true, draft }))
      .catch((error) => sendResponse({ ok: false, error: error?.message || "生成评论草稿失败。" }));
    return true;
  }

  if (message?.type === MESSAGE_TYPES.SELECT_REPLY_TARGETS) {
    selectReplyTargets(message.tweets)
      .then((targets) => sendResponse({ ok: true, targets }))
      .catch((error) => sendResponse({ ok: false, error: error?.message || "筛选应回复推文失败。" }));
    return true;
  }

  if (message?.type === MESSAGE_TYPES.GENERATE_TWEET_COPY) {
    generateTweetCopy()
      .then((copy) => sendResponse({ ok: true, copy }))
      .catch((error) => sendResponse({ ok: false, error: error?.message || "生成推特文案失败。" }));
    return true;
  }

  if (message?.type === MESSAGE_TYPES.RUN_AUTO_COMMENT_NOW) {
    runAutoCommentCycle("manual")
      .then((result) => sendResponse(result))
      .catch((error) => sendResponse({ ok: false, error: error?.message || "自动评论失败。" }));
    return true;
  }

  if (message?.type === MESSAGE_TYPES.GET_LOGS) {
    getLogs().then((logs) => sendResponse({ ok: true, logs }));
    return true;
  }

  if (message?.type === MESSAGE_TYPES.APPEND_LOG) {
    appendLog(message.entry || {})
      .then(() => sendResponse({ ok: true }))
      .catch((error) => sendResponse({ ok: false, error: error?.message || "写入日志失败。" }));
    return true;
  }

  if (message?.type === MESSAGE_TYPES.CLEAR_LOGS) {
    clearLogs().then(() => sendResponse({ ok: true }));
    return true;
  }

  return false;
});
