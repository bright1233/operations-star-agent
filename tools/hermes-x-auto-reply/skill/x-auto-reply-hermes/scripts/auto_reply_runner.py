"""
x-auto-reply-hermes: full autonomous workflow runner.
Scans X timeline, selects targets via LLM, generates replies, posts them.

Run: python auto_reply_runner.py [--dry-run] [--window-start 06:00] [--window-end 09:00]

Time window mode (default): starts at window-start, loops cycles scanning+posting
with 30-45min between replies, automatically stops after window-end.
Designed for daily cron job at window-start.
"""

import base64, json, sys, os, time, random, requests, argparse, subprocess, re
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.edge.options import Options
from selenium.webdriver.common.by import By

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(SKILL_DIR, "scripts")
CONFIG_PATH = os.environ.get("HERMES_CONFIG_PATH", os.path.join(SKILL_DIR, "config.json"))
SCRIPT_PATH = os.path.join(SKILL_DIR, "scripts", "x-page-automation.js")
PROMPTS_PATH = os.path.join(SKILL_DIR, "references", "llm-prompts.md")

def resolve_edge_profile_dir(user_data_dir, profile_name):
    local_state_path = os.path.join(user_data_dir, "Local State")
    try:
        with open(local_state_path, encoding="utf-8-sig") as f:
            local_state = json.load(f)
        info_cache = local_state.get("profile", {}).get("info_cache", {})
        for profile_dir, profile_info in info_cache.items():
            if str(profile_info.get("name", "")).casefold() == str(profile_name).casefold():
                return profile_dir
    except Exception:
        pass
    return profile_name

with open(CONFIG_PATH, encoding="utf-8-sig") as f:
    config = json.load(f)
with open(SCRIPT_PATH, encoding="utf-8") as f:
    PAGE_SCRIPT = f.read()
with open(PROMPTS_PATH, encoding="utf-8") as f:
    prompts = f.read()

ACCOUNT_ID = re.sub(r"[^A-Za-z0-9._-]+", "-", str(config.get("accountId", "default"))).strip(".-") or "default"
STATE_DIR = os.path.abspath(config.get("stateDir", os.path.join(SCRIPTS_DIR, "accounts", ACCOUNT_ID)))
os.makedirs(STATE_DIR, exist_ok=True)
EVENTS_PATH = os.path.join(STATE_DIR, "runner_events.jsonl")
REPLIED_TWEETS_PATH = os.path.join(STATE_DIR, "replied_tweets.json")
DRAFTS_PATH = os.path.join(STATE_DIR, "drafts.json")

API_BASE = config["apiBaseUrl"].rstrip("/")
API_KEY = config["apiKey"]
REPLY_MODEL = config["replyModel"]
MAX_TOKENS = config.get("maxTokens", 2000)
REPLY_LANG = config.get("replyLanguage", "English reply with Chinese translation")
CUSTOM_PROMPT = config.get("customPrompt", "")
AUTO_SCAN_SCROLLS = config.get("autoScanScrolls", 5)
CANDIDATE_LIMIT = int(config.get("candidateLimit", 10))
DAILY_LIMIT = max(0, int(config.get("dailyLimit", 1)))
WS = config.get("publishWaitSeconds", {})
VISION_ENABLED = config.get("visionEnabled", False)
VISION_MODEL = config.get("visionModel", REPLY_MODEL)
VISION_CACHE = {}
FEMALE_IMAGE_PRIORITY_ENABLED = bool(config.get("femaleImagePriorityEnabled", True))
FEMALE_IMAGE_CANDIDATE_POOL_LIMIT = int(config.get("femaleImageCandidatePoolLimit", max(CANDIDATE_LIMIT, 30)))
REPLIED_TWEET_DEDUPE_ENABLED = bool(config.get("repliedTweetDedupeEnabled", True))
SCAN_RETRIES = int(config.get("scanRetries", 3))
SCAN_RETRY_WAIT_SECONDS = int(config.get("scanRetryWaitSeconds", 60))
API_RETRIES = int(config.get("apiRetries", 3))
API_RETRY_WAIT_SECONDS = int(config.get("apiRetryWaitSeconds", 8))
BROWSER_CONNECT_RETRIES = int(config.get("browserConnectRetries", 3))
BROWSER_CONNECT_RETRY_WAIT_SECONDS = int(config.get("browserConnectRetryWaitSeconds", 10))
EMPTY_CYCLE_WAIT_SECONDS = int(config.get("emptyCycleWaitSeconds", 300))
REPLY_PHOTO_ENABLED = bool(config.get("replyPhotoEnabled", True))
REPLY_PHOTO_DIR = config.get("replyPhotoDir", r"C:\Users\tangyk\Desktop\comment_photo")
REPLY_PHOTO_EXTENSIONS = tuple(ext.lower() for ext in config.get("replyPhotoExtensions", [".png", ".jpg", ".jpeg", ".webp"]))
PHOTO_UPLOAD_TIMEOUT_SECONDS = int(config.get("photoUploadTimeoutSeconds", 30))
ACTIVE_WINDOW_RANDOM = bool(config.get("activeWindowRandom", True))
ACTIVE_WINDOW_DURATION_MINUTES = int(config.get("activeWindowDurationMinutes", 120))
ACCELERATED_REPLY_WAIT_MIN_SECONDS = int(config.get("acceleratedReplyWaitMinSeconds", 600))
ACCELERATED_REPLY_WAIT_MAX_SECONDS = int(config.get("acceleratedReplyWaitMaxSeconds", 900))
AUTOMATION_TAB_HANDLE = None
BROWSER_PROVIDER = str(config.get("browserProvider", "edge")).strip().lower()
BITBROWSER_API_URL = str(config.get("bitBrowserApiUrl", "http://127.0.0.1:54345")).rstrip("/")
BITBROWSER_PROFILE_ID = str(config.get("bitBrowserProfileId", "")).strip()
BITBROWSER_CHROMEDRIVER_PATH = str(config.get(
    "bitBrowserChromeDriverPath",
    os.path.join(os.environ.get("APPDATA", ""), "BitBrowser", "chromedriver", "148", "chromedriver.exe"),
)).strip()
CDP_URL = str(config.get("cdpUrl", "http://127.0.0.1:9224")).rstrip("/")
EDGE_USER_DATA_DIR = config.get(
    "edgeUserDataDir",
    os.environ.get(
        "HERMES_EDGE_USER_DATA_DIR",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Edge", "User Data"),
    ),
)
EDGE_PROFILE_NAME = config.get("edgeProfileName", os.environ.get("HERMES_EDGE_PROFILE_NAME", "main"))
EDGE_PROFILE_DIR = config.get(
    "edgeProfileDir",
    os.environ.get("HERMES_EDGE_PROFILE_DIR", resolve_edge_profile_dir(EDGE_USER_DATA_DIR, EDGE_PROFILE_NAME)),
)
EXTENSION_ID = "kijnpjeimdejabadcafnihopmiaighhb"
EXTENSION_ANALYTICS_URL = f"chrome-extension://{EXTENSION_ID}/analytics/analytics.html"
HISTORICAL_REPLY_CONTEXT_LIMIT = 20

DEFAULT_STYLE = "Write one short reply in natural American English. Sound like a real person typing quickly on her phone. Lowercase is fine, sentence fragments are fine, and small imperfections are fine. Keep it warm, lightly playful, and easy to reply to. Avoid generic compliments and AI assistant tone."

HEADERS = {
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json"
}

def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

def normalize_reply_text(text):
    return " ".join(str(text or "").split())

def sanitize_reply_text(text):
    cleaned = "".join(ch for ch in str(text or "") if (ch in "\n\t" or (32 <= ord(ch) <= 0xFFFF)))
    return normalize_reply_text(cleaned)

OVERUSED_SELF_PHOTO_PATTERNS = [
    "similar pic",
    "similar photo",
    "same kind of pic",
    "same kind of photo",
    "pic on my phone",
    "photo on my phone",
    "camera roll",
    "too shy to post",
    "too scared to post",
    "too nervous to post",
    "too lazy to take pics",
    "too lazy to take photos",
    "post mine",
    "post yours",
    "want to actually post mine",
    "makes me want to post",
    "open my camera",
]

def is_overused_self_photo_reply(text):
    value = normalize_reply_text(text).lower()
    if any(pattern in value for pattern in OVERUSED_SELF_PHOTO_PATTERNS):
        return True
    has_self_reference = bool(re.search(r"\b(i|i'm|ive|i've|me|my|mine)\b", value))
    has_photo_reference = bool(re.search(r"\b(pic|pics|photo|photos|selfie|selfies|camera|phone)\b", value))
    has_post_hesitation = bool(re.search(r"\b(shy|lazy|scared|nervous|embarrassed|post|posted|posting)\b", value))
    return has_self_reference and has_photo_reference and has_post_hesitation

def compact_prompt_text(text, limit=280):
    value = normalize_reply_text(text)
    if len(value) <= limit:
        return value
    return value[:limit - 3].rstrip() + "..."

def event(event_type, **data):
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "event": event_type,
        **data,
    }
    with open(EVENTS_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")

def load_replied_tweet_ids():
    if not REPLIED_TWEET_DEDUPE_ENABLED:
        return set()
    try:
        with open(REPLIED_TWEETS_PATH, encoding="utf-8-sig") as f:
            data = json.load(f)
        if isinstance(data, dict):
            ids = data.get("tweet_ids", [])
        else:
            ids = data
        return {str(tweet_id) for tweet_id in ids if str(tweet_id)}
    except FileNotFoundError:
        return set()
    except Exception as e:
        event("replied_tweets_load_failed", path=REPLIED_TWEETS_PATH, error=str(e))
        return set()

def save_replied_tweet_ids(tweet_ids):
    data = {
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "tweet_ids": sorted(str(tweet_id) for tweet_id in tweet_ids if str(tweet_id)),
    }
    with open(REPLIED_TWEETS_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=True, indent=2)

def mark_tweet_replied(tweet_id):
    if not REPLIED_TWEET_DEDUPE_ENABLED:
        return
    tweet_id = str(tweet_id or "")
    if not tweet_id:
        return
    ids = load_replied_tweet_ids()
    if tweet_id not in ids:
        ids.add(tweet_id)
        save_replied_tweet_ids(ids)
    event("replied_tweet_recorded", tweet_id=tweet_id, total=len(ids))

def filter_unreplied_candidates(candidates, stage):
    if not REPLIED_TWEET_DEDUPE_ENABLED:
        return candidates
    replied_ids = load_replied_tweet_ids()
    if not replied_ids:
        return candidates
    kept, skipped = [], []
    for candidate in candidates:
        tweet_id = str(candidate.get("id", ""))
        if tweet_id in replied_ids:
            skipped.append(tweet_id)
        else:
            kept.append(candidate)
    if skipped:
        event(
            "replied_tweets_filtered",
            stage=stage,
            input_count=len(candidates),
            output_count=len(kept),
            skipped_ids=skipped,
        )
    return kept

def coerce_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "y")
    if isinstance(value, (int, float)):
        return bool(value)
    return False

def available_reply_photos():
    if not REPLY_PHOTO_ENABLED:
        event("photo_selection_skipped", reason="disabled")
        return []
    if not os.path.isdir(REPLY_PHOTO_DIR):
        event("photo_selection_skipped", reason="dir_missing", directory=REPLY_PHOTO_DIR)
        return []
    photos = []
    for name in os.listdir(REPLY_PHOTO_DIR):
        path = os.path.join(REPLY_PHOTO_DIR, name)
        if os.path.isfile(path) and os.path.splitext(name)[1].lower() in REPLY_PHOTO_EXTENSIONS:
            photos.append(path)
    return photos

def select_reply_photo(tweet_id):
    photos = available_reply_photos()
    if not photos:
        event("photo_selection_failed", tweet_id=tweet_id, directory=REPLY_PHOTO_DIR, extensions=list(REPLY_PHOTO_EXTENSIONS))
        return ""
    photo = random.choice(photos)
    event("photo_selected", tweet_id=tweet_id, photo_path=photo, photo_name=os.path.basename(photo), available_count=len(photos))
    return photo

def fmt_minute(minute):
    minute %= 24 * 60
    return f"{minute // 60:02d}:{minute % 60:02d}"

def choose_active_window(window_start_min, window_end_min):
    if not ACTIVE_WINDOW_RANDOM:
        return window_start_min, window_end_min
    latest_start = window_end_min - ACTIVE_WINDOW_DURATION_MINUTES
    if latest_start <= window_start_min:
        return window_start_min, window_end_min
    start = random.randint(window_start_min, latest_start)
    end = start + ACTIVE_WINDOW_DURATION_MINUTES
    event(
        "active_window_selected",
        outer_start=fmt_minute(window_start_min),
        outer_end=fmt_minute(window_end_min),
        active_start=fmt_minute(start),
        active_end=fmt_minute(end),
        duration_minutes=ACTIVE_WINDOW_DURATION_MINUTES,
    )
    return start, end

def current_minute(window_start_min=None):
    now = time.localtime()
    minute = now.tm_hour * 60 + now.tm_min
    if window_start_min is not None and minute < window_start_min:
        return minute + (24 * 60)
    return minute

def in_active_window(now_min, active_start_min, active_end_min):
    return active_start_min <= now_min < active_end_min

def wait_between_replies(active_start_min=None, active_end_min=None, outer_window_end_min=None, outer_window_start_min=None):
    now_min = current_minute(outer_window_start_min)
    accelerated = (
        active_start_min is not None
        and active_end_min is not None
        and in_active_window(now_min, active_start_min, active_end_min)
    )
    if accelerated:
        min_wait, max_wait = ACCELERATED_REPLY_WAIT_MIN_SECONDS, ACCELERATED_REPLY_WAIT_MAX_SECONDS
        mode = "accelerated"
    else:
        min_wait, max_wait = WS.get("betweenRepliesMin", 1800), WS.get("betweenRepliesMax", 2700)
        mode = "normal"
    if outer_window_end_min is not None:
        remaining_seconds = ((outer_window_end_min - now_min) * 60) - time.localtime().tm_sec
        if remaining_seconds <= 0:
            log("  Outer window ended; skipping next reply.")
            return False
        max_wait = min(max_wait, remaining_seconds)
        min_wait = min(min_wait, max_wait)
    event("between_reply_wait_selected", mode=mode, current_time=fmt_minute(now_min), active_start=fmt_minute(active_start_min) if active_start_min is not None else None, active_end=fmt_minute(active_end_min) if active_end_min is not None else None, min_seconds=min_wait, max_seconds=max_wait)
    log(f"  Using {mode} reply interval ({min_wait}-{max_wait}s).")
    rand_wait(min_wait, max_wait)
    return outer_window_end_min is None or current_minute(outer_window_start_min) < outer_window_end_min

def rand_wait(a, b):
    t = random.randint(a, b)
    log(f"  Waiting {t}s...")
    event("wait", seconds=t, min=a, max=b)
    time.sleep(t)

def api_call(system, user, model=None):
    m = model or REPLY_MODEL
    payload = {
        "model": m,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user}
        ],
        "max_tokens": MAX_TOKENS,
        "temperature": 0.7
    }
    last_error = None
    for attempt in range(1, API_RETRIES + 1):
        try:
            resp = requests.post(f"{API_BASE}/chat/completions", headers=HEADERS, json=payload, timeout=60)
            if resp.status_code != 200:
                last_error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                log(f"API error {resp.status_code} on attempt {attempt}/{API_RETRIES}: {resp.text[:200]}")
                event("api_error", model=m, attempt=attempt, max_attempts=API_RETRIES, status_code=resp.status_code, response_text=resp.text[:1000])
            else:
                try:
                    body = resp.json()
                    content = body["choices"][0]["message"]["content"]
                except Exception as e:
                    last_error = f"JSON parse error: {e}; response={resp.text[:200]!r}"
                    log(f"API JSON parse error on attempt {attempt}/{API_RETRIES}: {e}")
                    event("api_json_error", model=m, attempt=attempt, max_attempts=API_RETRIES, error=str(e), response_text=resp.text[:1000])
                else:
                    if not str(content or "").strip():
                        last_error = "empty message content"
                        log(f"API empty content on attempt {attempt}/{API_RETRIES}")
                        event("api_empty_content", model=m, attempt=attempt, max_attempts=API_RETRIES)
                    else:
                        event("api_response", model=m, system=system, user=user, content=content)
                        return content
        except requests.RequestException as e:
            last_error = repr(e)
            log(f"API request exception on attempt {attempt}/{API_RETRIES}: {e}")
            event("api_request_exception", model=m, attempt=attempt, max_attempts=API_RETRIES, error=repr(e))

        if attempt < API_RETRIES:
            wait = API_RETRY_WAIT_SECONDS * attempt
            event("api_retry_wait", model=m, attempt=attempt, seconds=wait)
            time.sleep(wait)

    event("api_failed", model=m, attempts=API_RETRIES, last_error=last_error)
    return None

def image_url_to_data_url(image_url):
    """Download an image locally and return a data URL accepted by strict vision APIs."""
    try:
        resp = requests.get(
            image_url,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
            },
            timeout=20,
        )
        if resp.status_code != 200:
            event("vision_image_download_error", image_url=image_url, status_code=resp.status_code, response_text=resp.text[:500])
            return ""
        content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not content_type.startswith("image/"):
            content_type = "image/jpeg"
        encoded = base64.b64encode(resp.content).decode("ascii")
        event("vision_image_downloaded", image_url=image_url, content_type=content_type, byte_count=len(resp.content))
        return f"data:{content_type};base64,{encoded}"
    except Exception as e:
        event("vision_image_download_exception", image_url=image_url, error=str(e))
        return ""

def describe_image(image_url, alt_text=""):
    """Call vision model to describe an image. Returns a one-sentence description."""
    if not image_url:
        return ""
    cache_key = f"{image_url}|{alt_text or ''}"
    if cache_key in VISION_CACHE:
        event("vision_cache_hit", model=VISION_MODEL, image_url=image_url, alt_text=alt_text, description=VISION_CACHE[cache_key])
        return VISION_CACHE[cache_key]
    log(f"  Describing image via {VISION_MODEL}...")
    api_image_url = image_url_to_data_url(image_url) or image_url
    payload = {
        "model": VISION_MODEL,
        "messages": [
            {"role": "system", "content": "Describe this image in one short sentence in American English. Focus on what is shown, the mood, and visible text. Be factual and concise."},
            {"role": "user", "content": [
                {"type": "text", "text": f"Alt text: {alt_text}. Describe this image briefly."},
                {"type": "image_url", "image_url": {"url": api_image_url}}
            ]}
        ],
        "max_tokens": 500,
        "temperature": 0.3
    }
    try:
        resp = requests.post(f"{API_BASE}/chat/completions", headers=HEADERS, json=payload, timeout=30)
        if resp.status_code != 200:
            log(f"  Vision API error {resp.status_code}")
            event("vision_error", model=VISION_MODEL, image_url=image_url, alt_text=alt_text, status_code=resp.status_code, response_text=resp.text)
            VISION_CACHE[cache_key] = ""
            return ""
        desc = resp.json()["choices"][0]["message"]["content"].strip()
        log(f"  Image description: {desc[:80]}")
        event("vision_description", model=VISION_MODEL, image_url=image_url, image_transport="data_url" if api_image_url.startswith("data:") else "remote_url", alt_text=alt_text, description=desc, raw_response=resp.json())
        VISION_CACHE[cache_key] = desc
        return desc
    except Exception as e:
        log(f"  Vision API exception: {e}")
        event("vision_exception", model=VISION_MODEL, image_url=image_url, alt_text=alt_text, error=str(e))
        VISION_CACHE[cache_key] = ""
        return ""

def image_context_for_tweet(t):
    """Return the best available image context for selection and reply generation."""
    alt = t.get("imageAltText", "") or ""
    vision_desc = t.get("visionDescription", "") or ""
    if vision_desc:
        return f"Image description: {vision_desc}"
    if alt:
        return f"Image alt text: {alt}"
    if t.get("firstImageUrl", ""):
        return "Image available (no description)."
    return "No image."

def enrich_candidates_with_vision(candidates):
    """Attach qwen vision descriptions for first images before LLM selection."""
    if not VISION_ENABLED:
        log("Vision analysis disabled; using alt text/image presence only.")
        event("vision_skipped", reason="disabled")
        return candidates

    image_candidates = [t for t in candidates if t.get("firstImageUrl", "")]
    if not image_candidates:
        log("Vision analysis enabled; no candidate images found.")
        event("vision_skipped", reason="no_candidate_images")
        return candidates

    log(f"Vision analysis enabled; describing first images for {len(image_candidates)} candidate(s).")
    event("vision_batch_start", count=len(image_candidates), model=VISION_MODEL)
    for t in image_candidates:
        alt = t.get("imageAltText", "") or ""
        desc = describe_image(t.get("firstImageUrl", ""), alt)
        if desc:
            t["visionDescription"] = desc
            event("candidate_vision_attached", tweet_id=t.get("id"), author_handle=t.get("authorHandle"), image_url=t.get("firstImageUrl"), description=desc)
    return candidates

FEMALE_IMAGE_TERMS = (
    "woman", "women", "female", "girl", "girls", "lady", "ladies",
    "actress", "model", "bride", "cheerleader", "bikini", "lingerie",
    "dress", "makeup", "selfie", "her hair", "female athlete",
)

def has_female_image(candidate):
    if not candidate.get("firstImageUrl", ""):
        return False
    image_text = " ".join([
        str(candidate.get("visionDescription", "") or ""),
        str(candidate.get("imageAltText", "") or ""),
    ]).lower()
    return any(term in image_text for term in FEMALE_IMAGE_TERMS)

def prioritize_female_image_candidates(candidates, limit=None):
    if not FEMALE_IMAGE_PRIORITY_ENABLED:
        return candidates[:limit] if limit else candidates
    ranked = sorted(
        enumerate(candidates),
        key=lambda item: (
            0 if has_female_image(item[1]) else 1,
            -(item[1].get("maleInterestScore", 0) or 0),
            item[0],
        ),
    )
    reordered = [candidate for _, candidate in ranked]
    prioritized = reordered[:limit] if limit else reordered
    female_ids = [str(t.get("id", "")) for t in prioritized if has_female_image(t)]
    event(
        "female_image_priority_applied",
        enabled=True,
        input_count=len(candidates),
        output_count=len(prioritized),
        female_image_count=len(female_ids),
        female_image_ids=female_ids,
    )
    return prioritized

def parse_prompts():
    sel_sys, sel_user_tpl, rep_sys, rep_user_tpl = "", "", "", ""
    ts = prompts.split("## Target Selection")[1].split("##")[0] if "## Target Selection" in prompts else ""
    if "System:\n\n```text\n" in ts:
        a = ts.split("System:\n\n```text\n")[1]
        sel_sys = a[:a.find("```")].strip()
    if "User:\n\n```text\n" in ts:
        a = ts.split("User:\n\n```text\n")[1]
        sel_user_tpl = a[:a.find("```")].strip()
    rg = prompts.split("## Reply Generation")[1].split("##")[0] if "## Reply Generation" in prompts else ""
    if "System:\n\n```text\n" in rg:
        a = rg.split("System:\n\n```text\n")[1]
        rep_sys = a[:a.find("```")].strip()
    if "User:\n\n```text\n" in rg:
        a = rg.split("User:\n\n```text\n")[1]
        rep_user_tpl = a[:a.find("```")].strip()
    return sel_sys, sel_user_tpl, rep_sys, rep_user_tpl

def cdp_available():
    try:
        r = requests.get(f"{CDP_URL}/json/version", timeout=2)
        if r.ok and "webSocketDebuggerUrl" in r.text:
            return True
    except Exception:
        pass
    return False

def open_bitbrowser_profile():
    """Open a BitBrowser profile and capture its dynamically assigned CDP address."""
    global CDP_URL
    if not BITBROWSER_PROFILE_ID:
        raise RuntimeError("bitBrowserProfileId is required when browserProvider is bitbrowser")
    response = requests.post(
        f"{BITBROWSER_API_URL}/browser/open",
        json={"id": BITBROWSER_PROFILE_ID},
        timeout=60,
    )
    payload = response.json()
    address = str((payload.get("data") or {}).get("http") or "").strip()
    if not response.ok or not payload.get("success") or not address:
        raise RuntimeError(f"BitBrowser did not return a CDP address: {payload.get('msg') or response.status_code}")
    CDP_URL = f"http://{address.lstrip('/')}"
    event("bitbrowser_profile_opened", account_id=ACCOUNT_ID, profile_id=BITBROWSER_PROFILE_ID, cdp_url=CDP_URL)
    return CDP_URL

def find_edge_exe():
    candidates = [
        os.path.join(os.environ.get("PROGRAMFILES", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return "msedge.exe"

def stop_existing_edge_for_cdp_start():
    try:
        for image_name in ("msedgedriver.exe", "msedge.exe"):
            subprocess.run(
                ["taskkill", "/F", "/IM", image_name, "/T"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
        time.sleep(3)
    except Exception as e:
        event("edge_stop_failed", error=str(e))

def start_edge_cdp():
    edge_exe = find_edge_exe()
    args = [
        edge_exe,
        "--remote-debugging-port=9224",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={EDGE_USER_DATA_DIR}",
        f"--profile-directory={EDGE_PROFILE_DIR}",
        "https://x.com/home",
    ]
    event("edge_cdp_starting", edge_exe=edge_exe, user_data_dir=EDGE_USER_DATA_DIR, profile_name=EDGE_PROFILE_NAME, profile_directory=EDGE_PROFILE_DIR)
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(20):
        time.sleep(1)
        if cdp_available():
            event("edge_cdp_started", profile_name=EDGE_PROFILE_NAME, profile_directory=EDGE_PROFILE_DIR)
            return True
    event("edge_cdp_start_failed", profile_name=EDGE_PROFILE_NAME, profile_directory=EDGE_PROFILE_DIR)
    return False

def ensure_edge_cdp():
    if cdp_available():
        event("edge_cdp_available", url=CDP_URL)
        return
    log("Edge CDP 9224 not available; starting main profile Edge.")
    event("edge_cdp_unavailable", url=CDP_URL)
    stop_existing_edge_for_cdp_start()
    if not start_edge_cdp():
        raise RuntimeError("Could not start Edge CDP on 127.0.0.1:9224")

def ensure_browser_cdp():
    if BROWSER_PROVIDER == "bitbrowser":
        open_bitbrowser_profile()
        if not cdp_available():
            raise RuntimeError(f"BitBrowser CDP is unavailable at {CDP_URL}")
        event("bitbrowser_cdp_available", account_id=ACCOUNT_ID, url=CDP_URL)
        return
    ensure_edge_cdp()

def restart_edge_cdp_for_connect_failure(reason):
    if BROWSER_PROVIDER == "bitbrowser":
        log("Browser attach failed; refreshing BitBrowser CDP address.")
        event("bitbrowser_cdp_refresh_for_connect_failure", account_id=ACCOUNT_ID, reason=reason)
        ensure_browser_cdp()
        return
    log("Browser attach failed; restarting main profile Edge CDP.")
    event("edge_cdp_restart_for_connect_failure", url=CDP_URL, reason=reason)
    stop_existing_edge_for_cdp_start()
    if not start_edge_cdp():
        raise RuntimeError("Could not restart Edge CDP on 127.0.0.1:9224")

def connect_browser():
    global AUTOMATION_TAB_HANDLE
    ensure_browser_cdp()
    debugger_address = CDP_URL.removeprefix("http://").removeprefix("https://")
    if BROWSER_PROVIDER == "bitbrowser":
        options = ChromeOptions()
        options.add_experimental_option("debuggerAddress", debugger_address)
        if not os.path.isfile(BITBROWSER_CHROMEDRIVER_PATH):
            raise RuntimeError(f"BitBrowser ChromeDriver was not found: {BITBROWSER_CHROMEDRIVER_PATH}")
        driver = webdriver.Chrome(service=ChromeService(BITBROWSER_CHROMEDRIVER_PATH), options=options)
    else:
        options = Options()
        options.add_experimental_option("debuggerAddress", debugger_address)
        driver = webdriver.Edge(options=options)
    driver.switch_to.new_window("tab")
    AUTOMATION_TAB_HANDLE = driver.current_window_handle
    driver.get("https://x.com/home")
    event("automation_tab_created", handle=AUTOMATION_TAB_HANDLE, url=driver.current_url)
    return driver

def connect_browser_with_retries():
    last_error = None
    for attempt in range(1, BROWSER_CONNECT_RETRIES + 1):
        try:
            return connect_browser()
        except Exception as e:
            last_error = repr(e)
            log(f"Browser connect failed on attempt {attempt}/{BROWSER_CONNECT_RETRIES}: {e}")
            event("browser_connect_exception", attempt=attempt, max_attempts=BROWSER_CONNECT_RETRIES, error=last_error)
            if attempt < BROWSER_CONNECT_RETRIES:
                try:
                    restart_edge_cdp_for_connect_failure(last_error)
                except Exception as restart_error:
                    last_error = f"{last_error}; restart_error={repr(restart_error)}"
                    event("edge_cdp_restart_failed", attempt=attempt, error=repr(restart_error))
                wait = BROWSER_CONNECT_RETRY_WAIT_SECONDS * attempt
                event("browser_connect_retry_wait", attempt=attempt, seconds=wait)
                time.sleep(wait)
    raise RuntimeError(f"Could not connect browser after {BROWSER_CONNECT_RETRIES} attempts: {last_error}")

def ensure_automation_tab(driver):
    """Keep CDP input bound to the dedicated X automation tab, even if the user opens other tabs."""
    global AUTOMATION_TAB_HANDLE
    handles = driver.window_handles
    if AUTOMATION_TAB_HANDLE not in handles:
        driver.switch_to.new_window("tab")
        AUTOMATION_TAB_HANDLE = driver.current_window_handle
        driver.get("https://x.com/home")
        event("automation_tab_recreated", handle=AUTOMATION_TAB_HANDLE, url=driver.current_url)
    elif driver.current_window_handle != AUTOMATION_TAB_HANDLE:
        driver.switch_to.window(AUTOMATION_TAB_HANDLE)
    try:
        driver.execute_cdp_cmd("Page.bringToFront", {})
    except Exception as e:
        event("automation_tab_bring_to_front_failed", error=str(e))
    return AUTOMATION_TAB_HANDLE

def read_saved_reply_analysis_examples(driver):
    """Read compact top-performing reply examples from the Edge extension storage."""
    ensure_automation_tab(driver)
    original_handle = driver.current_window_handle
    temp_handle = None
    script = f"""
(() => new Promise((resolve) => {{
  try {{
    chrome.storage.local.get(["savedReplyAnalyses"], (data) => {{
      const saved = data.savedReplyAnalyses || [];
      const replyAnalyses = saved
        .filter((entry) => (((entry.stats && entry.stats.analysisKind) || "replies") !== "posts"))
        .sort((a, b) => {{
          const at = Date.parse(a.timestamp || (a.stats && a.stats.analyzedAt) || "") || 0;
          const bt = Date.parse(b.timestamp || (b.stats && b.stats.analyzedAt) || "") || 0;
          return bt - at;
        }});
      const latest = replyAnalyses[0] || null;
      const stats = latest && latest.stats || {{}};
      const items = stats.allReplies || stats.sortedReplies || stats.topReplies || [];
      const examples = items
        .filter((item) => item && item.parentTweetText && item.text)
        .sort((a, b) => (Number(b.viewCount || 0) - Number(a.viewCount || 0)))
        .slice(0, {HISTORICAL_REPLY_CONTEXT_LIMIT})
        .map((item) => ({{
          parentTweetText: String(item.parentTweetText || ""),
          parentTweetAuthorHandle: String(item.parentTweetAuthorHandle || ""),
          text: String(item.text || ""),
          viewCount: Number(item.viewCount || 0),
          likeCount: Number(item.likeCount || 0),
          replyCount: Number(item.replyCount || 0),
          repostCount: Number(item.repostCount || 0)
        }}));
      resolve(JSON.stringify({{
        ok: true,
        savedCount: saved.length,
        replyAnalysisCount: replyAnalyses.length,
        latestTimestamp: latest && (latest.timestamp || stats.analyzedAt || ""),
        latestReplyCount: items.length,
        examples
      }}));
    }});
  }} catch (error) {{
    resolve(JSON.stringify({{ ok: false, error: error && error.message || String(error) }}));
  }}
}}))()
"""
    try:
        driver.switch_to.new_window("tab")
        temp_handle = driver.current_window_handle
        driver.get(EXTENSION_ANALYTICS_URL)
        time.sleep(1)
        result = driver.execute_cdp_cmd("Runtime.evaluate", {
            "expression": script,
            "awaitPromise": True,
            "returnByValue": True,
            "timeout": 10000,
        })
        raw = result.get("result", {}).get("value", "{}")
        data = json.loads(raw) if isinstance(raw, str) else raw
        if not data.get("ok"):
            event("saved_reply_analyses_read_failed", error=data.get("error", "unknown"))
            return []
        examples = data.get("examples", []) or []
        event(
            "saved_reply_analyses_read",
            extension_id=EXTENSION_ID,
            saved_count=data.get("savedCount", 0),
            reply_analysis_count=data.get("replyAnalysisCount", 0),
            latest_timestamp=data.get("latestTimestamp", ""),
            latest_reply_count=data.get("latestReplyCount", 0),
            example_count=len(examples),
        )
        return examples
    except Exception as e:
        event("saved_reply_analyses_read_failed", extension_id=EXTENSION_ID, error=repr(e))
        return []
    finally:
        try:
            if temp_handle and temp_handle in driver.window_handles:
                driver.switch_to.window(temp_handle)
                driver.close()
        except Exception as e:
            event("saved_reply_analyses_temp_tab_close_failed", error=repr(e))
        try:
            if original_handle in driver.window_handles:
                driver.switch_to.window(original_handle)
        except Exception as e:
            event("saved_reply_analyses_restore_tab_failed", error=repr(e))
        try:
            ensure_automation_tab(driver)
        except Exception as e:
            event("saved_reply_analyses_automation_tab_restore_failed", error=repr(e))

def build_historical_reply_context(driver):
    examples = read_saved_reply_analysis_examples(driver)
    lines = []
    for index, item in enumerate(examples, 1):
        parent_text = compact_prompt_text(item.get("parentTweetText", ""), 280)
        reply_text = compact_prompt_text(item.get("text", ""), 180)
        if not parent_text or not reply_text:
            continue
        handle = compact_prompt_text(item.get("parentTweetAuthorHandle", ""), 60)
        parent_prefix = f"{handle} " if handle else ""
        lines.append(
            f"#{index}\n"
            f"parent_post: {parent_prefix}{parent_text}\n"
            f"successful_reply: {reply_text}\n"
            f"stats: views={int(item.get('viewCount') or 0)}, likes={int(item.get('likeCount') or 0)}, "
            f"replies={int(item.get('replyCount') or 0)}, reposts={int(item.get('repostCount') or 0)}"
        )
    if not lines:
        event("historical_reply_context_built", count=0, source="savedReplyAnalyses")
        return "No historical high-performing reply examples available."
    context = "\n\n".join(lines)
    event("historical_reply_context_built", count=len(lines), source="savedReplyAnalyses")
    return context

def inject_script(driver):
    ensure_automation_tab(driver)
    r = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression": PAGE_SCRIPT,
        "returnByValue": True
    })
    return r.get("result", {}).get("value")

def ensure_for_you_timeline(driver):
    try:
        r = driver.execute_cdp_cmd("Runtime.evaluate", {
            "expression": "(async () => { const helper = window.__xHermesAutoReply; if (!helper || !helper.ensureForYouTimeline) return JSON.stringify({ ok: false, reason: 'helper_missing' }); const result = await helper.ensureForYouTimeline(); return JSON.stringify(result); })()",
            "awaitPromise": True,
            "returnByValue": True,
            "timeout": 10000,
        })
        raw = r.get("result", {}).get("value", "{}")
        result = json.loads(raw) if isinstance(raw, str) else raw
        event("for_you_timeline_check", result=result)
        return bool(result.get("ok"))
    except Exception as e:
        event("for_you_timeline_check_failed", error=str(e))
        return False

def refresh_home_after_empty_scan(driver, attempt):
    log(f"Scan attempt {attempt} returned zero tweets; refreshing X home before retry.")
    event("scan_empty_refresh_start", attempt=attempt)
    ensure_automation_tab(driver)
    driver.get("https://x.com/home")
    rand_wait(5, 8)
    try:
        driver.refresh()
        event("scan_empty_page_refreshed", attempt=attempt, url=driver.current_url)
        rand_wait(6, 10)
    except Exception as e:
        event("scan_empty_page_refresh_failed", attempt=attempt, error=repr(e))
    inject_script(driver)
    ensure_for_you_timeline(driver)
    event("scan_empty_refresh_complete", attempt=attempt, url=driver.current_url)

def scan_candidates(driver):
    last_error = None
    scan_candidate_limit = max(CANDIDATE_LIMIT, FEMALE_IMAGE_CANDIDATE_POOL_LIMIT) if FEMALE_IMAGE_PRIORITY_ENABLED else CANDIDATE_LIMIT
    for attempt in range(1, SCAN_RETRIES + 1):
        try:
            inject_script(driver)
            ensure_for_you_timeline(driver)
            r = driver.execute_cdp_cmd("Runtime.evaluate", {
                "expression": f"(async () => {{ const r = await window.__xHermesAutoReply.scanCandidates({{ maxScrolls: {AUTO_SCAN_SCROLLS}, candidateLimit: {scan_candidate_limit} }}); return JSON.stringify(r); }})()",
                "awaitPromise": True, "returnByValue": True, "timeout": 60000
            })
            if "exceptionDetails" in r:
                last_error = json.dumps(r["exceptionDetails"], ensure_ascii=False)[:1000]
                log(f"Scan error on attempt {attempt}/{SCAN_RETRIES}: {last_error[:300]}")
                event("scan_error", attempt=attempt, max_attempts=SCAN_RETRIES, error=last_error)
            else:
                raw = r.get("result", {}).get("value", "{}")
                data = json.loads(raw) if isinstance(raw, str) else raw
                candidates = data.get("candidates", [])
                total = data.get("total", 0)
                log(f"Scanned {total} tweets, got {len(candidates)} candidates")
                event("scan_result", attempt=attempt, total=total, requested_limit=scan_candidate_limit, final_limit=CANDIDATE_LIMIT, candidates=candidates)
                if total == 0 and attempt < SCAN_RETRIES:
                    refresh_home_after_empty_scan(driver, attempt)
                    continue
                return candidates
        except Exception as e:
            last_error = repr(e)
            log(f"Scan exception on attempt {attempt}/{SCAN_RETRIES}: {e}")
            event("scan_exception", attempt=attempt, max_attempts=SCAN_RETRIES, error=last_error)

        if attempt < SCAN_RETRIES:
            wait = SCAN_RETRY_WAIT_SECONDS
            log(f"  Scan failed, waiting {wait}s before retry...")
            event("scan_retry_wait", attempt=attempt, seconds=wait)
            time.sleep(wait)

    event("scan_failed", max_attempts=SCAN_RETRIES, last_error=last_error)
    return None

def select_targets(candidates, sel_sys, sel_user_tpl, historical_reply_context=""):
    blocks = []
    for i, t in enumerate(candidates, 1):
        img_desc = image_context_for_tweet(t)
        blocks.append(f"#{i}\nid: {t['id']}\nauthor: {t.get('authorName','')} {t.get('authorHandle','')}\n"
                      f"text: {(t.get('text','') or '')[:280]}\nimage_description: {img_desc}\n"
                      f"stats: replies={t.get('replyCount',0)}, reposts={t.get('repostCount',0)}, "
                      f"likes={t.get('likeCount',0)}, views={t.get('viewCount',0)}\n"
                      f"local_interest_score: {t.get('maleInterestScore', 0)}\n"
                      f"local_interest_reasons: {', '.join(t.get('maleInterestReasons',[]) or [])}")
    user_prompt = sel_user_tpl.replace(
        "{historical_reply_context}",
        historical_reply_context or "No historical high-performing reply examples available.",
    ).replace("{candidate_blocks}", "\n\n".join(blocks))
    content = api_call(sel_sys, user_prompt)
    if not content:
        event("selection_empty_response")
        return []
    js, je = content.find("{"), content.rfind("}")
    if js < 0 or je < 0:
        event("selection_parse_error", raw_content=content, reason="json_not_found")
        return []
    try:
        sel = json.loads(content[js:je+1])
    except:
        event("selection_parse_error", raw_content=content, reason="json_parse_failed")
        return []
    selected_ids = [t["id"] for t in sel.get("targets", []) if t.get("shouldReply")]
    selected = [c for c in candidates if str(c.get("id","")) in selected_ids]
    log(f"Selected {len(selected)} targets")
    event("selection_result", raw_content=content, parsed=sel, selected_ids=selected_ids, selected=selected)
    return selected

def generate_drafts(selected, rep_sys, rep_user_tpl, historical_reply_context=""):
    drafts = []
    for t in selected:
        media = "No media."
        if t.get('hasVideo'):
            media = "Video available."
        elif t.get('hasGif'):
            media = "GIF available."
        elif t.get('imageCount', 0) > 0:
            img_url = t.get('firstImageUrl', '')
            alt = t.get('imageAltText', '') or ''
            vision_desc = t.get("visionDescription", "") or ""
            if vision_desc:
                media = f"Image description: {vision_desc}"
            else:
                media = f"Image available: {img_url[:60]}"
                if alt:
                    media += f" Alt: {alt}"

        user = rep_user_tpl.replace("{replyLanguage}", REPLY_LANG)\
                           .replace("{customPrompt or defaultStyle}", CUSTOM_PROMPT or DEFAULT_STYLE)\
                           .replace("{historical_reply_context}", historical_reply_context or "No historical high-performing reply examples available.")\
                           .replace("{authorName}", t.get('authorName', ''))\
                           .replace("{authorHandle}", t.get('authorHandle', ''))\
                           .replace("{text}", (t.get('text','') or '')[:280])\
                           .replace("{mediaContext}", media)\
                           .replace("{replyCount}", str(t.get('replyCount', 0)))\
                           .replace("{repostCount}", str(t.get('repostCount', 0)))\
                           .replace("{likeCount}", str(t.get('likeCount', 0)))

        log(f"Generating reply for [{t['id']}] {t.get('authorName','')}")
        event("draft_request", tweet=t, media_context=media, prompt=user)
        for draft_attempt in range(1, 3):
            draft_prompt = user
            if draft_attempt > 1:
                draft_prompt = user + "\n\nRevision constraint: The previous draft used an overused self-photo/camera-roll pattern. Rewrite from scratch. Do not mention having a similar pic/photo, photos on your phone, camera roll, being too shy/lazy/nervous to post, or wanting to post yours. React to one specific detail in the current tweet instead."
                event("draft_rewrite_request", tweet=t, attempt=draft_attempt, reason="overused_self_photo_template", prompt=draft_prompt)

            content = api_call(rep_sys, draft_prompt)
            if not content:
                event("draft_empty_response", tweet_id=t.get("id"), attempt=draft_attempt)
                break
            js, je = content.find("{"), content.rfind("}")
            if js >= 0 and je > js:
                try:
                    rd = json.loads(content[js:je+1])
                    handle = (t.get('authorHandle', '') or '').lstrip('@')
                    english_raw = rd.get("english", "")
                    english = sanitize_reply_text(english_raw)
                    chinese = sanitize_reply_text(rd.get("chinese", ""))
                    if english != str(english_raw or "").strip():
                        event("draft_text_sanitized", tweet_id=t.get("id"), before=english_raw, after=english)
                    attach_photo = coerce_bool(rd.get("attachPhoto", False))
                    if not english:
                        log("  Empty draft, skipping")
                        event("draft_empty", tweet_id=t.get("id"), raw_content=content, attempt=draft_attempt)
                        break
                    if is_overused_self_photo_reply(english):
                        log("  Draft used overused self-photo pattern; requesting rewrite" if draft_attempt == 1 else "  Draft still used overused self-photo pattern; skipping")
                        event(
                            "draft_overused_self_photo_template",
                            tweet_id=t.get("id"),
                            attempt=draft_attempt,
                            english=english,
                            raw_content=content,
                        )
                        if draft_attempt < 2:
                            continue
                        event("draft_skipped_overused_self_photo_template", tweet_id=t.get("id"), english=english)
                        break
                    photo_path = select_reply_photo(t.get("id")) if attach_photo else ""
                    drafts.append({
                        "id": t["id"],
                        "url": t.get("tweetUrl", f"https://x.com/i/status/{t['id']}"),
                        "authorName": t.get("authorName", ""),
                        "authorHandle": handle,
                        "english": english,
                        "chinese": chinese,
                        "attachPhoto": attach_photo,
                        "photoPath": photo_path,
                        "visionDescription": t.get("visionDescription", ""),
                        "mediaContext": media
                    })
                    log(f"  Draft: {english[:60]}{' [photo]' if photo_path else ''}")
                    event("draft_result", tweet=t, raw_content=content, parsed=rd, attach_photo=attach_photo, photo_path=photo_path, media_context=media, attempt=draft_attempt)
                    break
                except Exception as e:
                    log(f"  JSON parse failed for reply")
                    event("draft_parse_error", tweet_id=t.get("id"), raw_content=content, error=repr(e), attempt=draft_attempt)
                    break
    return drafts

def cdp_click(driver, x, y):
    ensure_automation_tab(driver)
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type":"mouseMoved","x":x,"y":y,"button":"none"})
    time.sleep(random.uniform(0.08, 0.18))
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type":"mousePressed","x":x,"y":y,"button":"left","clickCount":1})
    time.sleep(random.uniform(0.08, 0.18))
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type":"mouseReleased","x":x,"y":y,"button":"left","clickCount":1})

def click_coords(info):
    return info.get("x", info.get("centerX")), info.get("y", info.get("centerY"))

def get_reply_state(driver, tweet_id):
    ensure_automation_tab(driver)
    result = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression": f"window.__xHermesAutoReply.getReplyState('{tweet_id}')",
        "returnByValue": True
    })
    return result.get("result", {}).get("value", {})

def navigate_to_tweet(driver, url):
    ensure_automation_tab(driver)
    log(f"  Navigating to tweet")
    driver.get(url)
    rand_wait(WS.get("afterNavigationMin", 4), WS.get("afterNavigationMax", 9))
    inject_script(driver)

def wait_for_photo_preview(driver, tweet_id, timeout_seconds):
    ensure_automation_tab(driver)
    started = time.time()
    while time.time() - started < timeout_seconds:
        try:
            r = driver.execute_cdp_cmd("Runtime.evaluate", {"expression": f"window.__xHermesAutoReply.hasReplyPhotoPreview('{tweet_id}')", "returnByValue": True})
            if r.get("result", {}).get("value"):
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False

def upload_reply_photo(driver, tweet_id, photo_path):
    ensure_automation_tab(driver)
    if not photo_path:
        return False
    if not os.path.isfile(photo_path):
        log(f"  Photo not found, posting text only: {photo_path}")
        event("publish_photo_upload_failed", tweet_id=tweet_id, photo_path=photo_path, reason="file_missing")
        return False

    try:
        mark = driver.execute_cdp_cmd("Runtime.evaluate", {
            "expression": f"window.__xHermesAutoReply.markReplyPhotoInput('{tweet_id}')",
            "returnByValue": True,
        }).get("result", {}).get("value", {})
        if "error" in (mark or {}):
            log("  Photo upload input not found, posting text only.")
            event("publish_photo_upload_failed", tweet_id=tweet_id, photo_path=photo_path, reason="input_not_found", marker_result=mark)
            return False

        target_input = driver.find_element(By.CSS_SELECTOR, 'input[data-hermes-reply-photo-input="1"]')
        target_input.send_keys(photo_path)
        event("publish_photo_upload_started", tweet_id=tweet_id, photo_path=photo_path)
        if wait_for_photo_preview(driver, tweet_id, PHOTO_UPLOAD_TIMEOUT_SECONDS):
            log(f"  Photo uploaded: {os.path.basename(photo_path)}")
            event("publish_photo_uploaded", tweet_id=tweet_id, photo_path=photo_path, photo_name=os.path.basename(photo_path))
            return True

        log("  Photo preview timeout, posting text only.")
        event("publish_photo_upload_failed", tweet_id=tweet_id, photo_path=photo_path, reason="preview_timeout")
        return False
    except Exception as e:
        log(f"  Photo upload failed, posting text only: {e}")
        event("publish_photo_upload_failed", tweet_id=tweet_id, photo_path=photo_path, reason="exception", error=str(e))
        return False

def submit_with_retries(driver, tweet_id):
    for submit_attempt in range(1, 4):
        state = get_reply_state(driver, tweet_id)
        if not state.get("verifiedReplyComposer"):
            log(f"  Reply composer state invalid before submit retry: {state}")
            event("publish_reply_composer_invalid_before_submit_retry", tweet_id=tweet_id, attempt=submit_attempt, reply_state=state)
            return False

        sub_r = driver.execute_cdp_cmd("Runtime.evaluate", {
            "expression": f"window.__xHermesAutoReply.getSubmitButtonInfo('{tweet_id}')",
            "returnByValue": True,
        })
        sub = sub_r.get("result", {}).get("value", {})
        if "error" in (sub or {}):
            log(f"  Submit button query failed (attempt {submit_attempt}/3): {sub['error']}")
            event("publish_submit_button_query_failed", tweet_id=tweet_id, attempt=submit_attempt, error=sub["error"], submit_button_info=sub)
            time.sleep(1.0)
            continue

        x, y = click_coords(sub)
        log(f"  CDP-click submit at ({x}, {y}) attempt {submit_attempt}/3")
        event("publish_submit_clicked", tweet_id=tweet_id, attempt=submit_attempt, submit_button_info=sub)
        cdp_click(driver, x, y)

        cf = driver.execute_cdp_cmd("Runtime.evaluate", {
            "expression": f"(async () => {{ const r = await window.__xHermesAutoReply.waitForPostConfirmation(15000, '{tweet_id}'); return JSON.stringify(r); }})()",
            "awaitPromise": True,
            "returnByValue": True,
            "timeout": 20000,
        })
        cfr = json.loads(cf.get("result", {}).get("value", "{}"))
        confirmed = cfr.get("confirmed", "none")
        if confirmed in ("toast", "composer-closed"):
            log(f"  Published! ({confirmed})")
            event("publish_confirmed", tweet_id=tweet_id, confirmed=confirmed, confirmation_result=cfr)
            return True

        log(f"  No confirmation ({confirmed}) after submit attempt {submit_attempt}/3.")
        event("publish_unconfirmed", tweet_id=tweet_id, attempt=submit_attempt, confirmed=confirmed, confirmation_result=cfr)
        time.sleep(2.0)

    log("  Submit failed after 3 attempts.")
    event("publish_submit_failed_after_retries", tweet_id=tweet_id)
    return False

def fill_and_post(driver, tweet_id, draft_text, photo_path=""):
    """Fill reply composer and submit. Returns True only if toast or composer-close confirms success."""
    ensure_automation_tab(driver)
    text = sanitize_reply_text(draft_text)
    if not text:
        return False

    # Click reply button
    btn_r = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression": f"window.__xHermesAutoReply.getReplyButtonInfo('{tweet_id}')",
        "awaitPromise": True,
        "returnByValue": True,
        "timeout": 20000
    })
    btn = btn_r.get("result", {}).get("value", {})
    if "error" in (btn or {}):
        log(f"  Reply button error: {btn['error']}")
        event("publish_reply_button_error", tweet_id=tweet_id, error=btn["error"], reply_button_info=btn)
        return False
    if btn.get("alreadyOpen") and btn.get("reason") != "verified-reply-composer-open":
        log("  Reply composer was not verified; refusing to fill draft.")
        event("publish_reply_composer_unverified", tweet_id=tweet_id, reply_button_info=btn)
        return False
    if not btn.get("alreadyOpen"):
        x, y = click_coords(btn)
        log(f"  CDP-click reply at ({x}, {y})")
        cdp_click(driver, x, y)

    # Fill draft
    rand_wait(2, 4)
    state = get_reply_state(driver, tweet_id)
    if not state.get("verifiedReplyComposer"):
        log(f"  Reply composer state invalid before fill: {state}")
        event("publish_reply_composer_invalid_before_fill", tweet_id=tweet_id, reply_state=state)
        return False
    fill_js = f"(async () => {{ try {{ const r = await window.__xHermesAutoReply.fillReplyDraft({{ tweetId: '{tweet_id}', draftText: {json.dumps(text)} }}); return JSON.stringify(r); }} catch(e) {{ return JSON.stringify({{error: e.message}}); }} }})()"
    fr = driver.execute_cdp_cmd("Runtime.evaluate", {"expression": fill_js, "awaitPromise": True, "returnByValue": True, "timeout": 30000})
    fill_raw = json.loads((fr.get("result",{})).get("value","{}"))
    if "error" in (fill_raw or {}):
        log(f"  fill error: {fill_raw['error']}")
        event("publish_fill_error", tweet_id=tweet_id, error=fill_raw["error"], fill_result=fill_raw)
        return False
    log(f"  Draft filled")
    event("publish_draft_filled", tweet_id=tweet_id, draft_text=text, fill_result=fill_raw)

    if photo_path:
        upload_reply_photo(driver, tweet_id, photo_path)

    rand_wait(WS.get("beforeSubmitMin", 8), WS.get("beforeSubmitMax", 18))

    # Verify composer
    state = get_reply_state(driver, tweet_id)
    if not state.get("verifiedReplyComposer"):
        log(f"  Reply composer state invalid before submit: {state}")
        event("publish_reply_composer_invalid_before_submit", tweet_id=tweet_id, reply_state=state)
        return False
    vr = driver.execute_cdp_cmd("Runtime.evaluate", {"expression":f"window.__xHermesAutoReply.getComposerText('{tweet_id}')","returnByValue":True})
    actual = vr.get("result",{}).get("value","")
    expected_norm = normalize_reply_text(text)
    actual_norm = normalize_reply_text(actual)
    if expected_norm[:20] not in actual_norm:
        log(f"  Draft mismatch! Expected '{expected_norm[:30]}' got '{actual_norm[:30]}'")
        event("publish_draft_mismatch", tweet_id=tweet_id, expected=text, actual=actual, expected_normalized=expected_norm, actual_normalized=actual_norm)
        return False
    return submit_with_retries(driver, tweet_id)

    # Click submit
    sub = {}
    for attempt in range(1, 4):
        sub_r = driver.execute_cdp_cmd("Runtime.evaluate", {"expression":f"window.__xHermesAutoReply.getSubmitButtonInfo('{tweet_id}')","returnByValue":True})
        sub = sub_r.get("result",{}).get("value",{})
        if "error" not in (sub or {}):
            break
        log(f"  Submit button query failed (attempt {attempt}/3): {sub['error']}")
        event("publish_submit_button_query_failed", tweet_id=tweet_id, attempt=attempt, error=sub["error"], submit_button_info=sub)
        time.sleep(1.0)
    if "error" in (sub or {}):
        log(f"  Submit button error: {sub['error']}")
        event("publish_submit_button_error", tweet_id=tweet_id, error=sub["error"], submit_button_info=sub)
        return False
    x, y = click_coords(sub)
    log(f"  CDP-click submit at ({x}, {y})")
    event("publish_submit_clicked", tweet_id=tweet_id, submit_button_info=sub)
    cdp_click(driver, x, y)

    # Wait for confirmation — CHECK result before returning
    cf = driver.execute_cdp_cmd("Runtime.evaluate", {
        "expression":f"(async () => {{ const r = await window.__xHermesAutoReply.waitForPostConfirmation(15000, '{tweet_id}'); return JSON.stringify(r); }})()",
        "awaitPromise": True, "returnByValue": True, "timeout": 20000
    })
    cfr = json.loads(cf.get("result",{}).get("value","{}"))
    confirmed = cfr.get("confirmed", "none")
    if confirmed in ("toast", "composer-closed"):
        log(f"  Published! ({confirmed})")
        event("publish_confirmed", tweet_id=tweet_id, confirmed=confirmed, confirmation_result=cfr)
        return True
    else:
        log(f"  ⚠️ No confirmation ({confirmed}). Post may NOT have gone through.")
        event("publish_unconfirmed", tweet_id=tweet_id, confirmed=confirmed, confirmation_result=cfr)
        return False

def run_cycle(driver, cycle, sel_sys, sel_user_tpl, rep_sys, rep_user_tpl, historical_reply_context="", active_start_min=None, active_end_min=None, outer_window_end_min=None, outer_window_start_min=None, remaining_posts=None):
    event("cycle_start", cycle=cycle)
    ensure_automation_tab(driver)
    driver.get("https://x.com/home")
    rand_wait(3, 6)
    inject_script(driver)

    log("Step 1: Scanning timeline...")
    candidates = scan_candidates(driver)
    if candidates is None:
        log(f"Scan failed after retries, skipping cycle and waiting {EMPTY_CYCLE_WAIT_SECONDS}s.")
        event("cycle_end", cycle=cycle, posted=0, targeted=0, reason="scan_failed")
        time.sleep(EMPTY_CYCLE_WAIT_SECONDS)
        return 0, 0, driver
    if not candidates:
        log(f"No candidates found, skipping cycle and waiting {EMPTY_CYCLE_WAIT_SECONDS}s.")
        event("cycle_end", cycle=cycle, posted=0, targeted=0, reason="no_candidates")
        time.sleep(EMPTY_CYCLE_WAIT_SECONDS)
        return 0, 0, driver
    candidates = filter_unreplied_candidates(candidates, "post_scan")
    if not candidates:
        log("All candidates were already replied to, skipping cycle.")
        event("cycle_end", cycle=cycle, posted=0, targeted=0, reason="all_candidates_already_replied")
        return 0, 0, driver
    candidates = enrich_candidates_with_vision(candidates)
    candidates = prioritize_female_image_candidates(candidates, CANDIDATE_LIMIT)

    log("Step 2: Selecting targets via LLM...")
    selected = select_targets(candidates, sel_sys, sel_user_tpl, historical_reply_context)
    selected = filter_unreplied_candidates(selected, "post_selection")
    if not selected:
        log("No targets selected, skipping cycle.")
        event("cycle_end", cycle=cycle, posted=0, targeted=0, reason="no_targets")
        return 0, 0, driver

    log("Step 3: Generating reply drafts...")
    drafts = generate_drafts(selected, rep_sys, rep_user_tpl, historical_reply_context)
    if not drafts:
        log("No drafts generated, skipping cycle.")
        event("cycle_end", cycle=cycle, posted=0, targeted=0, reason="no_drafts")
        return 0, 0, driver

    if remaining_posts is not None:
        drafts = drafts[:max(0, remaining_posts)]
        if not drafts:
            log("Daily limit reached; skipping publish.")
            event("cycle_end", cycle=cycle, posted=0, targeted=0, reason="daily_limit_reached")
            return 0, 0, driver

    with open(DRAFTS_PATH, "w", encoding="utf-8") as f:
        json.dump(drafts, f, ensure_ascii=True, indent=2)
    log(f"Saved {len(drafts)} drafts to {DRAFTS_PATH}")
    event("drafts_saved", cycle=cycle, path=DRAFTS_PATH, drafts=drafts)

    log("Step 4: Publishing...")
    success = 0
    for i, d in enumerate(drafts):
        if outer_window_end_min is not None and current_minute(outer_window_start_min) >= outer_window_end_min:
            log("Outer window ended; stopping publish cycle.")
            break
        ok, driver = publish_draft_with_recovery(driver, cycle, i + 1, len(drafts), d)
        if ok:
            success += 1
            log(f"  Posted [{i+1}/{len(drafts)}] to @{d['authorHandle']}")
            event("publish_result", cycle=cycle, index=i+1, total=len(drafts), ok=True, draft=d)
        else:
            log(f"  Failed [{i+1}/{len(drafts)}] @{d['authorHandle']}; continuing without long wait.")
            event("publish_result", cycle=cycle, index=i+1, total=len(drafts), ok=False, draft=d)
        if ok and i < len(drafts) - 1:
            if not wait_between_replies(
                active_start_min,
                active_end_min,
                outer_window_end_min,
                outer_window_start_min,
            ):
                break
        continue
        try:
            navigate_to_tweet(driver, d['url'])
            ok = fill_and_post(driver, d['id'], d['english'], d.get("photoPath", ""))
            if ok:
                success += 1
                log(f"  ✓ [{i+1}/{len(drafts)}] Posted to @{d['authorHandle']}")
                event("publish_result", cycle=cycle, index=i+1, total=len(drafts), ok=True, draft=d)
            else:
                log(f"  ✗ [{i+1}/{len(drafts)}] Failed @{d['authorHandle']}")
                event("publish_result", cycle=cycle, index=i+1, total=len(drafts), ok=False, draft=d)
        except Exception as e:
            log(f"  ✗ Exception on @{d['authorHandle']}: {e}")
            event("publish_exception", cycle=cycle, index=i+1, total=len(drafts), draft=d, error=str(e))
        if i < len(drafts) - 1:
            wait_between_replies(active_start_min, active_end_min)
    event("cycle_end", cycle=cycle, posted=success, targeted=len(drafts), reason="complete")
    return success, len(drafts), driver

def publish_draft_with_recovery(driver, cycle, index, total, draft):
    tweet_id = str(draft.get("id", ""))
    if REPLIED_TWEET_DEDUPE_ENABLED and tweet_id in load_replied_tweet_ids():
        event(
            "publish_skipped_already_replied",
            cycle=cycle,
            index=index,
            total=total,
            tweet_id=tweet_id,
            draft=draft,
        )
        return False, driver
    attempts = 2
    for attempt in range(1, attempts + 1):
        try:
            event(
                "publish_attempt",
                cycle=cycle,
                index=index,
                total=total,
                attempt=attempt,
                tweet_id=draft.get("id"),
                url=draft.get("url"),
            )
            navigate_to_tweet(driver, draft["url"])
            ok = fill_and_post(driver, draft["id"], draft["english"], draft.get("photoPath", ""))
            if ok:
                mark_tweet_replied(draft["id"])
                return True, driver
            event(
                "publish_attempt_failed",
                cycle=cycle,
                index=index,
                total=total,
                attempt=attempt,
                draft=draft,
                reason="unconfirmed_or_false",
            )
            return False, driver
        except Exception as e:
            event(
                "publish_exception",
                cycle=cycle,
                index=index,
                total=total,
                attempt=attempt,
                draft=draft,
                error=str(e),
            )
            if attempt >= attempts:
                return False, driver
            event(
                "publish_recovery_start",
                cycle=cycle,
                index=index,
                total=total,
                attempt=attempt,
                tweet_id=draft.get("id"),
            )
            driver = recover_browser_after_cycle_exception(driver, cycle)
            event(
                "publish_recovery_retry",
                cycle=cycle,
                index=index,
                total=total,
                next_attempt=attempt + 1,
                tweet_id=draft.get("id"),
            )

def recover_browser_after_cycle_exception(driver, cycle):
    log("Recovering browser state after cycle exception...")
    event("cycle_recovery_start", cycle=cycle)
    try:
        ensure_automation_tab(driver)
        driver.get("https://x.com/home")
        rand_wait(3, 6)
        inject_script(driver)
        event("cycle_recovery_ok", cycle=cycle, mode="reuse_driver", url=driver.current_url)
        return driver
    except Exception as e:
        log(f"Browser recovery via existing driver failed: {e}")
        event("cycle_recovery_existing_driver_failed", cycle=cycle, error=repr(e))
        try:
            driver.quit()
        except Exception:
            pass
        driver = connect_browser_with_retries()
        driver.get("https://x.com/home")
        rand_wait(3, 6)
        inject_script(driver)
        event("cycle_recovery_ok", cycle=cycle, mode="reconnect_driver", url=driver.current_url)
        return driver

def main():
    parser = argparse.ArgumentParser(description="x-auto-reply-hermes runner")
    parser.add_argument("--dry-run", action="store_true", help="Scan + generate only, no posting")
    parser.add_argument("--window-start", default="06:00", help="Start time HH:MM (default 06:00)")
    parser.add_argument("--window-end", default="09:00", help="End time HH:MM (default 09:00)")
    args = parser.parse_args()

    try:
        ws_h, ws_m = (int(x) for x in args.window_start.split(":"))
        we_h, we_m = (int(x) for x in args.window_end.split(":"))
        window_start_min, window_end_min = ws_h*60+ws_m, we_h*60+we_m
    except:
        log("ERROR: Invalid time format. Use HH:MM"); sys.exit(1)
    if window_end_min <= window_start_min:
        window_end_min += 24 * 60

    sel_sys, sel_user_tpl, rep_sys, rep_user_tpl = parse_prompts()
    if not all([sel_sys, sel_user_tpl, rep_sys, rep_user_tpl]):
        log("ERROR: Could not parse prompts"); sys.exit(1)

    active_start_min, active_end_min = choose_active_window(window_start_min, window_end_min)
    active_start, active_end = fmt_minute(active_start_min), fmt_minute(active_end_min)

    log(f"Starting window {args.window_start}-{args.window_end}; active window {active_start}-{active_end} (dry_run={args.dry_run})")
    event(
        "run_start",
        window_start=args.window_start,
        window_end=args.window_end,
        active_window_start=active_start,
        active_window_end=active_end,
        edge_user_data_dir=EDGE_USER_DATA_DIR,
        edge_profile_name=EDGE_PROFILE_NAME,
        edge_profile_dir=EDGE_PROFILE_DIR,
        active_window_random=ACTIVE_WINDOW_RANDOM,
        active_window_duration_minutes=active_end_min - active_start_min,
        dry_run=args.dry_run,
        config={k: v for k, v in config.items() if k != "apiKey"},
    )
    driver = connect_browser_with_retries()
    historical_reply_context = build_historical_reply_context(driver)
    total_posted = total_targeted = cycle = 0

    try:
        while True:
            now_min = current_minute(window_start_min)
            if now_min < window_start_min:
                log(f"  Before outer window ({args.window_start}), waiting {window_start_min - now_min} min")
                time.sleep((window_start_min - now_min) * 60)
                continue
            if now_min >= window_end_min:
                log(f"  Past outer window end ({args.window_end}), stopping.")
                break
            if not args.dry_run and total_posted >= DAILY_LIMIT:
                log(f"  Daily limit ({DAILY_LIMIT}) reached; stopping.")
                break

            cycle += 1
            log(f"\n{'='*60}\nCYCLE {cycle}  {time.strftime('%H:%M')}  Active {active_start}-{active_end}  Outer {args.window_start}-{args.window_end}\n{'='*60}")

            try:
                if args.dry_run:
                    driver.get("https://x.com/home"); rand_wait(3,6); inject_script(driver)
                    candidates = scan_candidates(driver)
                    if candidates is None:
                        log(f"Scan failed after retries, waiting {EMPTY_CYCLE_WAIT_SECONDS}s.")
                        time.sleep(EMPTY_CYCLE_WAIT_SECONDS)
                        continue
                    if candidates:
                        candidates = filter_unreplied_candidates(candidates, "dry_run_post_scan")
                        if not candidates:
                            continue
                        candidates = enrich_candidates_with_vision(candidates)
                        candidates = prioritize_female_image_candidates(candidates, CANDIDATE_LIMIT)
                        selected = select_targets(candidates, sel_sys, sel_user_tpl, historical_reply_context)
                        selected = filter_unreplied_candidates(selected, "dry_run_post_selection")
                        if selected:
                            drafts = generate_drafts(selected, rep_sys, rep_user_tpl, historical_reply_context)
                            total_targeted += len(drafts)
                else:
                    posted, targeted, driver = run_cycle(
                        driver,
                        cycle,
                        sel_sys,
                        sel_user_tpl,
                        rep_sys,
                        rep_user_tpl,
                        historical_reply_context=historical_reply_context,
                        active_start_min=active_start_min,
                        active_end_min=active_end_min,
                        outer_window_end_min=window_end_min,
                        outer_window_start_min=window_start_min,
                        remaining_posts=DAILY_LIMIT - total_posted,
                    )
                    total_posted += posted; total_targeted += targeted
            except Exception as e:
                log(f"Cycle {cycle} crashed, recovering and continuing: {e}")
                event("cycle_exception", cycle=cycle, error=repr(e))
                try:
                    driver = recover_browser_after_cycle_exception(driver, cycle)
                except Exception as recovery_error:
                    log(f"Cycle {cycle} recovery failed, waiting {EMPTY_CYCLE_WAIT_SECONDS}s before retry: {recovery_error}")
                    event("cycle_recovery_failed", cycle=cycle, error=repr(recovery_error))
                    time.sleep(EMPTY_CYCLE_WAIT_SECONDS)
            if args.dry_run:
                log("Dry-run cycle completed; stopping without publishing.")
                break
    finally:
        if driver is not None:
            driver.quit()

    log(f"\n{'='*60}\n{'DRY-RUN' if args.dry_run else 'COMPLETE'} after {cycle} cycle(s): posted {total_posted}/{total_targeted}\n{'='*60}")
    event("run_complete", dry_run=args.dry_run, cycles=cycle, total_posted=total_posted, total_targeted=total_targeted)

if __name__ == "__main__":
    main()
