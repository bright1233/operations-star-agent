"""Validate content media references before they cross the API boundary."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

from app.core.config import settings

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov", ".webm"}
WINDOWS_ABSOLUTE = re.compile(r"^[A-Za-z]:[\\/]")


class MediaValidationError(ValueError):
    """Raised when a media reference is outside the configured trust boundary."""


def _allowed_hosts() -> set[str]:
    return {item.strip().lower() for item in settings.media_allowed_hosts.split(",") if item.strip()}


def validate_media_refs(media_refs: list[str]) -> list[str]:
    if len(media_refs) > 4:
        raise MediaValidationError("At most four media references are allowed")
    normalized: list[str] = []
    root = Path(settings.media_root).expanduser().resolve()
    hosts = _allowed_hosts()
    for value in media_refs:
        ref = str(value).strip()
        if not ref:
            raise MediaValidationError("Media references cannot be empty")
        parsed = urlparse(ref)
        if parsed.scheme or parsed.netloc:
            if parsed.scheme.lower() != "https" or not parsed.hostname:
                raise MediaValidationError("Only HTTPS media URLs are allowed")
            if not hosts or parsed.hostname.lower() not in hosts:
                raise MediaValidationError("Media URL host is not allowed")
            normalized.append(ref)
            continue
        if WINDOWS_ABSOLUTE.match(ref) or ref.startswith(("/", "\\")):
            raise MediaValidationError("Absolute media paths are not allowed")
        candidate = (root / Path(ref)).resolve()
        if candidate != root and root not in candidate.parents:
            raise MediaValidationError("Media path escapes the configured media root")
        if candidate.suffix.lower() not in ALLOWED_EXTENSIONS:
            raise MediaValidationError("Unsupported media file type")
        normalized.append(candidate.relative_to(root).as_posix())
    return normalized


def preview_media_refs(media_refs: list[str]) -> list[dict[str, object]]:
    """Return safe preview metadata without exposing arbitrary filesystem paths."""
    root = Path(settings.media_root).expanduser().resolve()
    previews: list[dict[str, object]] = []
    for ref in validate_media_refs(media_refs):
        parsed = urlparse(ref)
        if parsed.scheme:
            previews.append({"ref": ref, "kind": "remote", "exists": None})
            continue
        file_path = (root / ref).resolve()
        previews.append({"ref": ref, "kind": "local", "exists": file_path.is_file(), "extension": file_path.suffix.lower()})
    return previews
