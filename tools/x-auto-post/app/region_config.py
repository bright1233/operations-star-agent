from __future__ import annotations

from pathlib import Path
from typing import Any

from app.json_store import read_json


def apply_region_defaults(role: dict[str, Any], config_path: Path) -> dict[str, Any]:
    """Return a role with its region's timezone and publish window filled in."""
    region = str(role.get("region", "")).upper().strip()
    regions = read_json(config_path, {"regions": {}}).get("regions", {})
    defaults = regions.get(region)
    if not defaults:
        raise ValueError(f"region {region or '<empty>'} is not configured")
    resolved = dict(role)
    resolved.setdefault("timezone", defaults["timezone"])
    resolved.setdefault("postWindow", defaults["postWindow"])
    return resolved

