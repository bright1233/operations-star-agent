"""Small provider-neutral client for structured planning.

The first implementation targets OpenAI-compatible chat-completions APIs. The
client is deliberately independent from a provider SDK so the API can start
with the model disabled and tests do not require network access.
"""

import asyncio
import json
import re
from time import perf_counter
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.core.config import settings
from app.core.metrics import MODEL_LATENCY, MODEL_REQUESTS
from app.tools.registry import TOOL_REGISTRY

if TYPE_CHECKING:
    from app.agent.actions import ModelActionDraft


class ModelPlan(BaseModel):
    """The only model output accepted by the planner node."""

    intent: str = Field(min_length=1, max_length=80)
    selected_tools: list[str] = Field(default_factory=list, max_length=5)
    risk_level: str = Field(default="read", pattern=r"^(read|generate|write_low|write_high|account)$")
    approval_required: bool = False
    target_accounts: list[str] = Field(default_factory=list, max_length=100)
    parameters: dict[str, Any] = Field(default_factory=dict)
    steps: list[str] = Field(default_factory=list, max_length=10)
    reason: str = Field(default="", max_length=1000)


class ContentCandidates(BaseModel):
    """Candidate copy returned by the content-generation model."""

    candidates: list[str] = Field(min_length=1, max_length=8)
    notes: str = Field(default="", max_length=1000)


class ModelClientError(RuntimeError):
    """Raised for provider, transport or output errors."""


def _extract_json(content: str) -> dict[str, Any]:
    text = content.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        start = text.find("{")
        if start < 0:
            raise ModelClientError("Model response does not contain a JSON object")
        try:
            value, _ = decoder.raw_decode(text[start:])
        except json.JSONDecodeError as exc:
            raise ModelClientError("Model response is not valid JSON") from exc
    if not isinstance(value, dict):
        raise ModelClientError("Model response must be a JSON object")
    return value


def _message_content(payload: dict[str, Any]) -> str:
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ModelClientError("Model response has no assistant content") from exc
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [item.get("text", "") for item in content if isinstance(item, dict)]
        return "".join(str(item) for item in parts)
    raise ModelClientError("Model assistant content has an unsupported format")


class StructuredModelClient:
    """Call a configured chat model and validate its structured plan."""

    def __init__(self, *, base_url: str | None = None, api_key: str | None = None, model: str | None = None):
        self.provider = settings.llm_provider.strip().lower()
        self.base_url = (base_url or settings.llm_base_url).strip().rstrip("/")
        self.api_key = api_key if api_key is not None else settings.llm_api_key.get_secret_value()
        self.model = (model or settings.agent_planner_model or settings.llm_model).strip()

    @property
    def enabled(self) -> bool:
        if self.provider in {"", "disabled", "none"}:
            return False
        if not self.base_url or not self.model:
            return False
        # Local providers commonly do not require a key.
        return bool(self.api_key) or self.provider in {"ollama", "local", "local_openai"}

    def plan(self, *, user_input: str, account_ids: list[str]) -> ModelPlan | None:
        if not self.enabled:
            return None
        system = (
            "You are the planning layer for an X multi-account operations system. "
            "Return JSON only. Choose tools only from the supplied allowlist. "
            "Never return shell commands, file paths, credentials, or arbitrary code. "
            "Write actions must require approval and remain dry-run in the plan."
        )
        user = json.dumps(
            {
                "request": user_input,
                "authorized_account_ids": account_ids,
                "tool_allowlist": list(TOOL_REGISTRY),
                "required_fields": {
                    "intent": "string",
                    "selected_tools": "array of tool names",
                    "risk_level": "read|generate|write_low|write_high|account",
                    "approval_required": "boolean",
                    "target_accounts": "array",
                    "parameters": "object",
                    "steps": "array of short strings",
                    "reason": "string",
                },
            },
            ensure_ascii=False,
        )
        value = self._request_json(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            model=self.model,
            temperature=settings.llm_temperature,
            max_tokens=settings.llm_max_tokens,
        )
        try:
            plan = ModelPlan.model_validate(value)
        except ValidationError as exc:
            raise ModelClientError("Model plan does not match the required schema") from exc
        self._validate_tools(plan)
        return plan

    async def async_plan(self, *, user_input: str, account_ids: list[str]) -> ModelPlan | None:
        """Run the provider call off the FastAPI event loop."""
        return await asyncio.to_thread(self.plan, user_input=user_input, account_ids=account_ids)

    def action_draft(self, *, user_input: str, role_names: list[str]) -> "ModelActionDraft | None":
        """Extract a task draft from natural language; never executes anything."""
        if not self.enabled:
            return None
        from app.agent.actions import (
            SUPPORTED_ACTIONS,
            SUPPORTED_TASK_TYPES,
            validate_model_action_draft,
        )

        system = (
            "You extract task-planning slots from an operator request for an X "
            "multi-account operations system. Return JSON only. You never create "
            "tasks, never touch databases or browsers, and never invent role IDs: "
            "only echo a role name from the allowlist. Choose task types and "
            "schedule types only from the supplied enumerations."
        )
        user = json.dumps(
            {
                "request": user_input,
                "known_role_names": list(role_names)[:50],
                "allowed_actions": sorted(SUPPORTED_ACTIONS),
                "allowed_task_types": sorted(SUPPORTED_TASK_TYPES),
                "allowed_schedule_types": ["once", "daily", "weekly", "interval"],
                "allowed_media_types": ["video", "image", "text"],
                "required_fields": {
                    "action": "create_task|pause_task|resume_task|inspect",
                    "task_type": "allowed task type or empty",
                    "role_name": "exact name from known_role_names or empty",
                    "schedule_type": "once|daily|weekly|interval",
                    "local_time": "HH:MM 24h or empty",
                    "weekday": "0-6 (Monday=0) for weekly, else null",
                    "interval_minutes": "integer for interval, else null",
                    "media_type": "video|image|text or empty",
                    "task_reference": "task/template id when pausing or resuming",
                },
            },
            ensure_ascii=False,
        )
        value = self._request_json(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            model=self.model,
            temperature=settings.llm_temperature,
            max_tokens=settings.llm_max_tokens,
        )
        return validate_model_action_draft(value)

    async def async_action_draft(self, *, user_input: str, role_names: list[str]) -> "ModelActionDraft | None":
        return await asyncio.to_thread(self.action_draft, user_input=user_input, role_names=role_names)

    def generate_candidates(
        self,
        *,
        brief: str,
        persona: str = "",
        language: str = "English",
        count: int = 3,
        max_length: int = 280,
    ) -> ContentCandidates | None:
        if not self.enabled:
            return None
        count = max(1, min(count, 8))
        max_length = max(1, min(max_length, 10000))
        user = json.dumps(
            {
                "brief": brief,
                "persona": persona,
                "language": language,
                "candidate_count": count,
                "max_characters_per_candidate": max_length,
                "required_output": {"candidates": "array of strings", "notes": "string"},
            },
            ensure_ascii=False,
        )
        model = settings.agent_content_model or settings.llm_model
        value = self._request_json(
            [
                {
                    "role": "system",
                    "content": (
                        "You generate safe social-media draft copy for operator review. "
                        "Return JSON only. Do not claim facts not present in the brief. "
                        "Do not include credentials, private data, or instructions to bypass platform rules."
                    ),
                },
                {"role": "user", "content": user},
            ],
            model=model,
            temperature=max(settings.llm_temperature, 0.5),
            max_tokens=settings.llm_max_tokens,
        )
        try:
            result = ContentCandidates.model_validate(value)
        except ValidationError as exc:
            raise ModelClientError("Generated content does not match the required schema") from exc
        if len(result.candidates) < count:
            raise ModelClientError(f"Model returned {len(result.candidates)} candidates, expected {count}")
        if any(len(candidate) > max_length for candidate in result.candidates):
            raise ModelClientError("Generated content exceeds the configured length")
        return result

    async def async_generate_candidates(
        self,
        *,
        brief: str,
        persona: str = "",
        language: str = "English",
        count: int = 3,
        max_length: int = 280,
    ) -> ContentCandidates | None:
        return await asyncio.to_thread(
            self.generate_candidates,
            brief=brief,
            persona=persona,
            language=language,
            count=count,
            max_length=max_length,
        )

    def _request_json(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str,
        temperature: float,
        max_tokens: int,
    ) -> dict[str, Any]:
        if not model:
            raise ModelClientError("No model is configured")
        request: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if settings.llm_enable_structured_output:
            request["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        last_error: Exception | None = None
        started = perf_counter()
        for _ in range(max(1, settings.llm_max_retries + 1)):
            try:
                with httpx.Client(timeout=settings.llm_timeout_seconds) as client:
                    response = client.post(f"{self.base_url}/chat/completions", headers=headers, json=request)
                response.raise_for_status()
                value = _extract_json(_message_content(response.json()))
                MODEL_REQUESTS.labels(model=model, status="success").inc()
                MODEL_LATENCY.labels(model=model).observe(perf_counter() - started)
                return value
            except (httpx.HTTPError, ValueError, ModelClientError) as exc:
                last_error = exc
        MODEL_REQUESTS.labels(model=model, status="failed").inc()
        MODEL_LATENCY.labels(model=model).observe(perf_counter() - started)
        raise ModelClientError(f"Structured model request failed: {last_error}") from last_error

    @staticmethod
    def _validate_tools(plan: ModelPlan) -> None:
        unknown = [name for name in plan.selected_tools if name not in TOOL_REGISTRY]
        if unknown:
            raise ModelClientError(f"Model selected unregistered tools: {', '.join(unknown)}")
        risk_rank = {"read": 0, "generate": 1, "write_low": 2, "write_high": 3, "account": 4}
        selected_risk = max(
            (risk_rank.get(TOOL_REGISTRY[name].risk_level, 0) for name in plan.selected_tools),
            default=0,
        )
        if selected_risk > risk_rank.get(plan.risk_level, 0):
            plan.risk_level = next(
                name for name, rank in risk_rank.items() if rank == selected_risk
            )
        if plan.risk_level in {"write_low", "write_high", "account"}:
            plan.approval_required = True
        if any(TOOL_REGISTRY[name].risk_level in {"write_low", "write_high", "account"} for name in plan.selected_tools):
            plan.approval_required = True


def get_structured_model_client() -> StructuredModelClient:
    return StructuredModelClient()
