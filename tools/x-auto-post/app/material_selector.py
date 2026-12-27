from __future__ import annotations

from pathlib import Path
from typing import Any


def select_material(
    materials: list[dict[str, Any]], used_ids: set[str], preference: str = "auto"
) -> dict[str, Any]:
    candidates = [
        material
        for material in materials
        if material.get("enabled", True)
        and material.get("approved", True)
        and material.get("materialId") not in used_ids
        and Path(str(material.get("path", ""))).is_file()
    ]
    if preference in {"image", "video"}:
        preferred = [item for item in candidates if item.get("type") == preference]
        candidates = preferred or candidates
    if not candidates:
        raise ValueError("no unused, approved material is available for this role")
    return max(candidates, key=lambda item: (int(item.get("quality", 0)), item.get("name", "")))

