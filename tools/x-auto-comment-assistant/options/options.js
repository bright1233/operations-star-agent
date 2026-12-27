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

const form = document.getElementById("settingsForm");
const statusElement = document.getElementById("status");
const resetButton = document.getElementById("resetButton");
const runAutoCommentButton = document.getElementById("runAutoCommentButton");

function setStatus(message) {
  statusElement.textContent = message;
}

function setFormValues(settings) {
  for (const [key, value] of Object.entries(settings)) {
    const field = form.elements[key];
    if (!field) continue;
    if (field.type === "checkbox") {
      field.checked = Boolean(value);
    } else {
      field.value = value;
    }
  }
}

function getApiOriginPattern(apiBaseUrl) {
  try {
    const url = new URL(apiBaseUrl);
    if (url.protocol !== "https:") return "";
    return `${url.origin}/*`;
  } catch {
    return "";
  }
}

async function ensureApiHostPermission(apiBaseUrl) {
  const originPattern = getApiOriginPattern(apiBaseUrl);
  if (!originPattern || originPattern === "https://api.openai.com/*") return true;

  const alreadyAllowed = await chrome.permissions.contains({ origins: [originPattern] });
  if (alreadyAllowed) return true;

  return chrome.permissions.request({ origins: [originPattern] });
}

function getFormValues() {
  return {
    apiBaseUrl: form.elements.apiBaseUrl.value.trim().replace(/\/+$/, ""),
    apiKey: form.elements.apiKey.value.trim(),
    model: form.elements.model.value.trim(),
    topN: Math.min(20, Math.max(1, Number.parseInt(form.elements.topN.value, 10) || DEFAULT_SETTINGS.topN)),
    maxTokens: Math.min(8000, Math.max(100, Number.parseInt(form.elements.maxTokens.value, 10) || DEFAULT_SETTINGS.maxTokens)),
    replyLanguage: form.elements.replyLanguage.value.trim() || DEFAULT_SETTINGS.replyLanguage,
    personaPrompt: form.elements.personaPrompt.value.trim() || DEFAULT_SETTINGS.personaPrompt,
    customPrompt: form.elements.customPrompt.value.trim(),
    visionScoringEnabled: Boolean(form.elements.visionScoringEnabled.checked),
    visionModel: form.elements.visionModel.value.trim() || DEFAULT_SETTINGS.visionModel,
    tweetCopyModel: form.elements.tweetCopyModel.value.trim() || DEFAULT_SETTINGS.tweetCopyModel,
    autoCommentEnabled: Boolean(form.elements.autoCommentEnabled.checked),
    autoCommentHour: Math.min(23, Math.max(0, Number.parseInt(form.elements.autoCommentHour.value, 10) || DEFAULT_SETTINGS.autoCommentHour)),
    autoCommentMinute: Math.min(59, Math.max(0, Number.parseInt(form.elements.autoCommentMinute.value, 10) || DEFAULT_SETTINGS.autoCommentMinute)),
    autoFeedUrl: form.elements.autoFeedUrl.value.trim() || DEFAULT_SETTINGS.autoFeedUrl,
    autoDailyLimit: Math.min(10, Math.max(1, Number.parseInt(form.elements.autoDailyLimit.value, 10) || DEFAULT_SETTINGS.autoDailyLimit)),
    autoScanScrolls: Math.min(30, Math.max(0, Number.parseInt(form.elements.autoScanScrolls.value, 10) || DEFAULT_SETTINGS.autoScanScrolls)),
    autoCandidateLimit: Math.min(20, Math.max(1, Number.parseInt(form.elements.autoCandidateLimit.value, 10) || DEFAULT_SETTINGS.autoCandidateLimit))
  };
}

async function loadSettings() {
  const settings = await chrome.storage.sync.get(DEFAULT_SETTINGS);
  setFormValues(settings);
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const settings = getFormValues();

  if (!settings.apiBaseUrl.startsWith("https://")) {
    setStatus("API 基础地址必须使用 https://。");
    return;
  }

  if (!settings.autoFeedUrl.startsWith("https://x.com/") && !settings.autoFeedUrl.startsWith("https://twitter.com/")) {
    setStatus("推荐流地址必须是 https://x.com/ 或 https://twitter.com/ 页面。");
    return;
  }

  const hasPermission = await ensureApiHostPermission(settings.apiBaseUrl);
  if (!hasPermission) {
    setStatus("未授予 API 域名访问权限，设置未保存。");
    return;
  }

  await chrome.storage.sync.set(settings);
  setFormValues(settings);
  setStatus("设置已保存。");
});

resetButton.addEventListener("click", async () => {
  await chrome.storage.sync.set(DEFAULT_SETTINGS);
  setFormValues(DEFAULT_SETTINGS);
  setStatus("已恢复默认设置。");
});

runAutoCommentButton.addEventListener("click", async () => {
  setStatus("正在启动自动评论流程...");
  const response = await chrome.runtime.sendMessage({ type: "RUN_AUTO_COMMENT_NOW" }).catch((error) => ({ ok: false, error: error?.message || "启动失败。" }));
  if (response?.ok) {
    setStatus(response.message || "自动评论流程已完成。");
  } else {
    setStatus(response?.error || "自动评论流程失败。");
  }
});

document.addEventListener("DOMContentLoaded", loadSettings);






