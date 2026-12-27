"""Optional image-only vision client with SSRF and payload-size safeguards."""

from __future__ import annotations

import base64
import ipaddress
import json
import re
import socket
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.core.config import settings


class VisionResult(BaseModel):
    description: str = Field(default="", max_length=4000)
    tags: list[str] = Field(default_factory=list, max_length=30)
    risk_flags: list[str] = Field(default_factory=list, max_length=30)


class VisionClientError(RuntimeError):
    """Raised when image download or vision inference cannot be completed."""


def _allowed_hosts() -> set[str]:
    return {item.strip().lower() for item in settings.vision_allowed_hosts.split(",") if item.strip()}


def _validate_image_url(value: str) -> str:
    parsed = urlparse(value.strip())
    if parsed.scheme != "https" or not parsed.hostname:
        raise VisionClientError("image_url must be an HTTPS URL")
    host = parsed.hostname.lower().rstrip(".")
    allowed = _allowed_hosts()
    if allowed and host not in allowed and not any(host.endswith(f".{suffix}") for suffix in allowed):
        raise VisionClientError("image host is not allowlisted")
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise VisionClientError("image host could not be resolved") from exc
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise VisionClientError("private or reserved image address is not allowed")
    return value.strip()


def _extract_json_object(content: str) -> dict[str, Any]:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        start = text.find("{")
        if start < 0:
            raise VisionClientError("vision response is not valid JSON") from exc
        try:
            value, _ = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError as nested:
            raise VisionClientError("vision response is not valid JSON") from nested
    if not isinstance(value, dict):
        raise VisionClientError("vision response must be a JSON object")
    return value


def _message_content(payload: dict[str, Any]) -> str:
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise VisionClientError("vision response has no assistant content") from exc
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(item.get("text", "")) for item in content if isinstance(item, dict))
    raise VisionClientError("vision response content has an unsupported format")


class VisionClient:
    def __init__(self) -> None:
        self.provider = (settings.vision_provider or settings.llm_provider).strip().lower()
        self.base_url = (settings.vision_base_url or settings.llm_base_url).strip().rstrip("/")
        self.api_key = settings.vision_api_key.get_secret_value() or settings.llm_api_key.get_secret_value()
        self.model = (settings.vision_model or settings.llm_model).strip()

    @property
    def enabled(self) -> bool:
        if not settings.vision_enabled or self.provider in {"", "disabled", "none"}:
            return False
        if not self.base_url or not self.model:
            return False
        return bool(self.api_key) or self.provider in {"ollama", "local", "local_openai"}

    def analyze_url(self, image_url: str, prompt: str = "Describe this image for an operations analyst.") -> VisionResult:
        if not self.enabled:
            raise VisionClientError("vision model is not configured")
        image, mime_type = self._download_image(image_url)
        encoded = base64.b64encode(image).decode("ascii")
        request = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"{prompt}\nReturn JSON with description, tags and risk_flags."},
                        {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{encoded}"}},
                    ],
                }
            ],
            "temperature": settings.vision_temperature,
            "max_tokens": settings.vision_max_tokens,
        }
        if settings.llm_enable_structured_output:
            request["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            with httpx.Client(timeout=settings.vision_timeout_seconds) as client:
                response = client.post(f"{self.base_url}/chat/completions", headers=headers, json=request)
            response.raise_for_status()
            value = VisionResult.model_validate(_extract_json_object(_message_content(response.json())))
            return value
        except (httpx.HTTPError, ValueError, ValidationError, VisionClientError) as exc:
            if isinstance(exc, VisionClientError):
                raise
            raise VisionClientError(f"vision request failed: {exc}") from exc

    def _download_image(self, image_url: str) -> tuple[bytes, str]:
        current = _validate_image_url(image_url)
        headers = {"Accept": "image/*"}
        for _ in range(settings.vision_max_redirects + 1):
            try:
                with httpx.Client(timeout=settings.vision_timeout_seconds, follow_redirects=False) as client:
                    response = client.get(current, headers=headers)
            except httpx.HTTPError as exc:
                raise VisionClientError(f"image download failed: {exc}") from exc
            if 300 <= response.status_code < 400:
                location = response.headers.get("location")
                if not location:
                    raise VisionClientError("image redirect has no location")
                current = _validate_image_url(urljoin(current, location))
                continue
            try:
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise VisionClientError(f"image download returned {response.status_code}") from exc
            mime_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if mime_type not in {"image/jpeg", "image/png", "image/webp"}:
                raise VisionClientError("only JPEG, PNG and WebP images are supported")
            content = response.content
            if len(content) > settings.vision_max_image_mb * 1024 * 1024:
                raise VisionClientError("image exceeds configured size limit")
            return content, mime_type
        raise VisionClientError("too many image redirects")


def get_vision_client() -> VisionClient:
    return VisionClient()
