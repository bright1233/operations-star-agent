"""LangChain Runnable wrapper used by the focused operational specialists."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langchain_core.runnables import Runnable, RunnableLambda


def specialist_runnable(name: str, handler: Callable[..., Any]) -> Runnable:
    """Expose an existing specialist implementation through LangChain's Runnable API."""
    return RunnableLambda(handler).with_config(
        {"run_name": name, "tags": ["ops-agent", name.replace("_", "-")]}
    )
