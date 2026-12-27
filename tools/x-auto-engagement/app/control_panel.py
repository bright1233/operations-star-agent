"""Local operator console for the X automation projects.

The panel reads the existing configuration and runtime files. It intentionally
does not expose a direct live-publish, reply, or like action.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, render_template, request

ROOT = Path(__file__).resolve().parents[1]
POST_ROOT = ROOT.parent / "x-auto-post"
ACCOUNTS_PATH = ROOT.parent / "browser-accounts" / "accounts.json"
sys.path.insert(0, str(POST_ROOT))

from app.material_client import discover_materials  # noqa: E402
from app.material_selector import select_material  # noqa: E402
from app.task_manager import TaskManager  # noqa: E402

app = Flask(__name__, template_folder="../templates", static_folder="../static")


def read_json(path: Path, fallback: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return fallback


def iso_to_local(value: str) -> str:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%m-%d %H:%M")
    except (ValueError, AttributeError):
        return "--"


def load_roles() -> list[dict[str, Any]]:
    return read_json(POST_ROOT / "config" / "roles.json", {}).get("roles", [])


def account_map() -> dict[str, dict[str, Any]]:
    return {str(item.get("profileId")): item for item in read_json(ACCOUNTS_PATH, {}).get("accounts", [])}


def material_summary(roles: list[dict[str, Any]], manager: TaskManager) -> dict[str, int]:
    summary = {"total": 0, "video": 0, "image": 0, "available": 0}
    for role in roles:
        try:
            materials = discover_materials(role, POST_ROOT.parent)
        except OSError:
            continue
        used = manager.used_ids(str(role.get("roleId")))
        summary["total"] += len(materials)
        summary["video"] += sum(item["type"] == "video" for item in materials)
        summary["image"] += sum(item["type"] == "image" for item in materials)
        summary["available"] += sum(item["materialId"] not in used for item in materials)
    return summary


def panel_data() -> dict[str, Any]:
    manager = TaskManager(POST_ROOT / "runtime")
    roles = load_roles()
    tasks = manager.tasks()
    profiles = account_map()
    engagement = read_json(ROOT / "config" / "settings.json", {})
    overrides = read_json(ROOT / "config" / "account_overrides.json", {}).get("accounts", {})
    today = datetime.now().date()
    scheduled = [task for task in tasks if task.get("status") in {"scheduled", "retry_scheduled", "needs_review"}]
    published_today = [task for task in tasks if task.get("status") == "published" and str(task.get("updatedAt", "")).startswith(today.isoformat())]
    role_cards = []
    for role in roles:
        profile = profiles.get(str(role.get("bitBrowserProfileId")), {})
        account_id = str(profile.get("accountId", ""))
        role_tasks = [task for task in tasks if str(task.get("roleId")) == str(role.get("roleId"))]
        role_cards.append({
            "roleId": role.get("roleId"), "name": role.get("roleName"), "handle": role.get("xAccount", "--"),
            "region": role.get("region", "--"), "enabled": bool(role.get("enabled")),
            "replyAccount": account_id or "未绑定", "replyLimit": profile.get("dailyLimit", 0),
            "engagementEnabled": bool(overrides.get(account_id, {}).get("enabled")),
            "queued": sum(task.get("status") in {"scheduled", "retry_scheduled"} for task in role_tasks),
        })
    queue = []
    for task in sorted(tasks, key=lambda item: str(item.get("nextAttemptAt") or item.get("scheduledAt") or ""))[-40:][::-1]:
        role = next((item for item in roles if str(item.get("roleId")) == str(task.get("roleId"))), {})
        queue.append({"id": task.get("taskId"), "role": role.get("roleName", task.get("roleId")), "handle": role.get("xAccount", "--"), "type": task.get("material", {}).get("type", "media"), "material": task.get("material", {}).get("name", "--"), "status": task.get("status", "unknown"), "time": iso_to_local(str(task.get("nextAttemptAt") or task.get("scheduledAt") or "")), "text": task.get("text", "")})
    return {
        "metrics": {"planned": len(scheduled), "published": len(published_today), "materials": material_summary(roles, manager), "review": sum(task.get("status") == "needs_review" for task in tasks), "roles": len([role for role in roles if role.get("enabled")])},
        "roles": role_cards, "queue": queue,
        "automation": {"replyWindow": "由 Web 任务中心调度", "replyInterval": "--", "engagementLive": bool(engagement.get("allowLive")), "likeLimit": engagement.get("dailyLikeLimit", 0)},
    }


@app.get("/")
def index() -> str:
    return render_template("index.html")


@app.get("/api/overview")
def overview():
    return jsonify(panel_data())


@app.post("/api/posts")
def create_post():
    payload = request.get_json(silent=True) or {}
    role_id = str(payload.get("roleId", "")).strip()
    text = str(payload.get("text", "")).strip()
    material_type = str(payload.get("materialType", "auto"))
    if not role_id or not text:
        return jsonify({"error": "请选择账号并填写文案。"}), 400
    if len(text) > 280:
        return jsonify({"error": "文案不能超过 280 个字符。"}), 400
    roles = load_roles()
    role = next((item for item in roles if str(item.get("roleId")) == role_id and item.get("enabled")), None)
    if not role:
        return jsonify({"error": "账号不存在或未启用。"}), 400
    manager = TaskManager(POST_ROOT / "runtime")
    try:
        material = select_material(discover_materials(role, POST_ROOT.parent), manager.used_ids(role_id), material_type)
        scheduled = datetime.now(timezone.utc) + timedelta(minutes=5)
        task = manager.create(role_id, material, text, scheduled, request_id=f"panel-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')}")
    except (OSError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"task": {"id": task["taskId"], "status": task["status"]}}), 201


@app.post("/api/tasks/<task_id>/cancel")
def cancel_post(task_id: str):
    try:
        task = TaskManager(POST_ROOT / "runtime").cancel(task_id, "Cancelled from local control panel.")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"task": {"id": task["taskId"], "status": task["status"]}})


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8766, debug=False)
