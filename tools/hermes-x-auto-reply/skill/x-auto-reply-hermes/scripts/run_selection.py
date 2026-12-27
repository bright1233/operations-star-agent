"""Select targets and generate reply drafts using LLM."""
import json, sys, requests

CONFIG_PATH = r"C:\Users\tangyk\AppData\Local\hermes\skills\x-auto-reply-hermes\config.json"
PROMPTS_PATH = r"C:\Users\tangyk\AppData\Local\hermes\skills\x-auto-reply-hermes\references\llm-prompts.md"
CANDIDATES_PATH = r"C:\Users\tangyk\AppData\Local\hermes\skills\x-auto-reply-hermes\scripts\candidates.json"

with open(CONFIG_PATH) as f:
    config = json.load(f)
with open(PROMPTS_PATH) as f:
    prompts = f.read()
with open(CANDIDATES_PATH) as f:
    all_candidates = json.load(f)

api_base = config["apiBaseUrl"].rstrip("/")
api_key = config["apiKey"]
reply_model = config["replyModel"]
max_tokens = config.get("maxTokens", 2000)
reply_lang = config.get("replyLanguage", "English reply with Chinese translation")
custom_prompt = config.get("customPrompt", "")
default_style = """Write one short reply in natural American English. Sound like a real person typing quickly on her phone. Lowercase is fine, sentence fragments are fine, and small imperfections are fine. Keep it warm, lightly playful, and easy to reply to. Avoid generic compliments and AI assistant tone."""

headers = {
    "Authorization": f"Bearer {api_key}",
    "Content-Type": "application/json"
}

def call_llm(system, user, model=None):
    m = model or reply_model
    payload = {
        "model": m,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user}
        ],
        "max_tokens": max_tokens,
        "temperature": 0.7
    }
    resp = requests.post(f"{api_base}/chat/completions", headers=headers, json=payload, timeout=60)
    if resp.status_code != 200:
        print(f"API error {resp.status_code}: {resp.text[:300]}")
        return None
    result = resp.json()
    return result.get("choices", [{}])[0].get("message", {}).get("content", "")

# ----- STEP 1: TARGET SELECTION -----
ts_section = prompts.split("## Target Selection")[1].split("##")[0] if "## Target Selection" in prompts else ""

system_start = ts_section.find("System:\n\n```text\n")
after_system = ts_section[system_start + len("System:\n\n```text\n"):]
sel_system = after_system[:after_system.find("```")].strip()

user_start = ts_section.find("User:\n\n```text\n")
after_user = ts_section[user_start + len("User:\n\n```text\n"):]
sel_user_tpl = after_user[:after_user.find("```")].strip()

# Format candidate blocks
blocks = []
for i, t in enumerate(all_candidates, 1):
    img_desc = t.get('imageAltText', '') or ''
    if not img_desc and t.get('firstImageUrl', ''):
        img_desc = "Image available (no alt text)"
    if not img_desc:
        img_desc = "No image."
    block = (
        f"#{i}\n"
        f"id: {t.get('id', '')}\n"
        f"author: {t.get('authorName', '')} {t.get('authorHandle', '')}\n"
        f"text: {t.get('text', '')[:280]}\n"
        f"image_description: {img_desc}\n"
        f"stats: replies={t.get('replyCount',0)}, reposts={t.get('repostCount',0)}, likes={t.get('likeCount',0)}, views={t.get('viewCount',0)}\n"
        f"local_interest_score: {t.get('maleInterestScore', 0)}\n"
        f"local_interest_reasons: {', '.join(t.get('maleInterestReasons', []) or [])}"
    )
    blocks.append(block)

user_content = sel_user_tpl.replace("{candidate_blocks}", "\n\n".join(blocks))

print(">>> TARGET SELECTION <<<")
content = call_llm(sel_system, user_content)
if not content:
    sys.exit(1)
print(f"Response: {content[:1500]}")

# Parse JSON
json_start = content.find("{")
json_end = content.rfind("}")
sel_data = {}
if json_start >= 0 and json_end > json_start:
    try:
        sel_data = json.loads(content[json_start:json_end+1])
    except:
        print("JSON parse failed")
        sys.exit(1)

selected_ids = [t["id"] for t in sel_data.get("targets", []) if t.get("shouldReply")]
selected = [c for c in all_candidates if str(c.get("id","")) in selected_ids]
print(f"\nSelected {len(selected)} targets: {[s.get('id','') for s in selected]}")
print()

# ----- STEP 2: REPLY GENERATION -----
rg_section = prompts.split("## Reply Generation")[1].split("##")[0] if "## Reply Generation" in prompts else ""

sys_start = rg_section.find("System:\n\n```text\n")
after_sys = rg_section[sys_start + len("System:\n\n```text\n"):]
reply_system = after_sys[:after_sys.find("```")].strip()

usr_start = rg_section.find("User:\n\n```text\n")
after_usr = rg_section[usr_start + len("User:\n\n```text\n"):]
reply_user_tpl = after_usr[:after_usr.find("```")].strip()

if not reply_system or not reply_user_tpl:
    print("ERROR: Could not parse reply prompts")
    sys.exit(1)

drafts = []
for t in selected:
    media_context = "No media."
    if t.get('imageCount', 0) > 0:
        media_context = f"Image available: {t.get('firstImageUrl','')[:80]}"
        alt = t.get('imageAltText', '') or ''
        if alt:
            media_context += f" Alt: {alt}"
    if t.get('hasVideo', False):
        media_context = "Video available."
    if t.get('hasGif', False):
        media_context = "GIF available."

    user_msg = reply_user_tpl.replace("{replyLanguage}", reply_lang)
    user_msg = user_msg.replace("{customPrompt or defaultStyle}", custom_prompt or default_style)
    user_msg = user_msg.replace("{authorName}", t.get('authorName', ''))
    user_msg = user_msg.replace("{authorHandle}", t.get('authorHandle', ''))
    user_msg = user_msg.replace("{text}", t.get('text', '')[:280])
    user_msg = user_msg.replace("{mediaContext}", media_context)
    user_msg = user_msg.replace("{replyCount}", str(t.get('replyCount', 0)))
    user_msg = user_msg.replace("{repostCount}", str(t.get('repostCount', 0)))
    user_msg = user_msg.replace("{likeCount}", str(t.get('likeCount', 0)))

    print(f">>> Generating reply for [{t.get('id','')}] {t.get('authorName','')} {t.get('authorHandle','')} <<<")
    reply_content = call_llm(reply_system, user_msg)
    if not reply_content:
        continue
    print(f"Response: {reply_content[:800]}")
    print()

    # Parse JSON
    rj_start = reply_content.find("{")
    rj_end = reply_content.rfind("}")
    if rj_start >= 0 and rj_end > rj_start:
        try:
            rd = json.loads(reply_content[rj_start:rj_end+1])
            drafts.append({
                "id": t.get("id",""),
                "url": t.get("tweetUrl",""),
                "authorName": t.get("authorName",""),
                "authorHandle": t.get("authorHandle",""),
                "english": rd.get("english",""),
                "chinese": rd.get("chinese","")
            })
        except:
            print(f"  JSON parse failed for reply")
    else:
        print(f"  No JSON in reply")

# ----- OUTPUT -----
print("\n" + "="*60)
print("DRAFT SUMMARY")
print("="*60)
for d in drafts:
    print(f"\n--- [{d['id']}] {d['authorName']} ({d['authorHandle']}) ---")
    print(f"URL: {d['url']}")
    print(f"EN: {d['english']}")
    print(f"CN: {d['chinese']}")

# Save drafts
out = r"C:\Users\tangyk\AppData\Local\hermes\skills\x-auto-reply-hermes\scripts\drafts.json"
with open(out, "w", encoding="utf-8") as f:
    json.dump(drafts, f, ensure_ascii=False, indent=2)
print(f"\nDrafts saved to {out}")
