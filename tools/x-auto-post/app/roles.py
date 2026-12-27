from __future__ import annotations

from pathlib import Path
from typing import Any

from app.json_store import read_json


def load_roles(config_path: Path) -> dict[str, dict[str, Any]]:
    payload = read_json(config_path, {"roles": []})
    roles = payload.get("roles", [])
    if not isinstance(roles, list):
        raise ValueError("roles.json: roles must be an array")
    result: dict[str, dict[str, Any]] = {}
    for role in roles:
        role_id = str(role.get("roleId", "")).strip()
        if not role_id:
            raise ValueError("roles.json: each role must include roleId")
        if role_id in result:
            raise ValueError(f"roles.json: duplicate roleId {role_id}")
        result[role_id] = role
    return result


def get_enabled_role(roles: dict[str, dict[str, Any]], role_id: str) -> dict[str, Any]:
    role = roles.get(str(role_id))
    if not role:
        raise ValueError(f"unknown roleId: {role_id}")
    if not role.get("enabled", False):
        raise ValueError(f"role {role_id} is disabled")
    if not str(role.get("bitBrowserProfileId", "")).strip():
        raise ValueError(f"role {role_id} has no bitBrowserProfileId")
    return role


def is_enabled(role: dict[str, Any]) -> bool:
    """Return whether a configured role is eligible for automatic scheduling."""
    return bool(role.get("enabled", False))
