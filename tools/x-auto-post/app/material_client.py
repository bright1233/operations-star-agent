"""Local role-material adapter. Replace this adapter when the material API is available."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm"}


def discover_materials(role: dict[str, Any], project_root: Path) -> list[dict[str, Any]]:
    source = str(role.get("materialRoot", "")).strip()
    if not source:
        return []
    root = Path(source)
    if not root.is_absolute():
        root = project_root / root
    if not root.is_dir():
        raise FileNotFoundError(f"materialRoot does not exist: {root}")

    materials: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix not in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS:
            continue
        digest = hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:16]
        materials.append(
            {
                "materialId": f"local-{digest}",
                "path": str(path.resolve()),
                "type": "video" if suffix in VIDEO_EXTENSIONS else "image",
                "name": path.name,
                "quality": 50,
                "enabled": True,
                "approved": True,
            }
        )
    return materials

