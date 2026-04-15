"""Agentic AI loop with LiteLLM (provider-agnostic tool calling).

The AgentLoop class takes a system prompt, a set of tools, and runs an
autonomous conversation loop: the LLM decides which tools to call, the loop
executes them, feeds results back, and repeats until the LLM says it's done.

Supports any model LiteLLM supports — Gemini, OpenAI, Anthropic, Ollama, etc.
Cloud: set the model string and the matching API key env var.
Local Ollama: use e.g. ollama_chat/qwen2.5:latest and set llm.api_base to
http://localhost:11434 (see LiteLLM Ollama docs). Prefer ollama_chat/* for tool calling.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

import litellm

logger = logging.getLogger(__name__)

litellm.drop_params = True


@dataclass
class AgentEvent:
    """A single event in the agent's execution timeline."""

    type: str  # "thinking" | "tool_call" | "tool_result" | "message" | "error"
    data: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass
class ToolDef:
    """One tool the agent can invoke."""

    name: str
    description: str
    parameters: dict[str, Any]
    function: Callable[..., Any]

    def to_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class AgentLoop:
    """Run an autonomous LLM-driven loop with tool calling.

    Usage::

        loop = AgentLoop(model="gemini/gemini-2.0-flash", tools=[...])
        result = loop.run(system_prompt, user_message)

    Model naming follows LiteLLM conventions:
      - Gemini:    gemini/gemini-2.0-flash, gemini/gemini-2.5-pro
      - OpenAI:    gpt-4o-mini, gpt-4o
      - Anthropic: claude-sonnet-4-20250514, claude-opus-4-20250514

    Rate limiting:
      requests_per_minute controls the minimum interval between LLM calls.
      Default is 15 RPM (Gemini free tier). The loop sleeps enough time after
      each call so the average rate never exceeds this limit.
    """

    DEFAULT_MAX_ITERATIONS = 20
    DEFAULT_RPM = 15  # Gemini free tier

    def __init__(
        self,
        *,
        model: str = "gemini/gemini-2.0-flash",
        tools: list[ToolDef] | None = None,
        max_iterations: int | None = None,
        requests_per_minute: int | None = None,
        max_tokens: int = 2048,
        api_base: str | None = None,
    ):
        self.model = model
        self.api_base = (
            api_base.strip()
            if isinstance(api_base, str) and api_base.strip()
            else None
        )
        self.tools: dict[str, ToolDef] = {t.name: t for t in (tools or [])}
        self.events: list[AgentEvent] = []
        self._running = False
        self.max_iterations = max_iterations or self.DEFAULT_MAX_ITERATIONS
        self.max_tokens = max_tokens
        rpm = requests_per_minute or self.DEFAULT_RPM
        # Minimum seconds between consecutive LLM calls to stay within RPM limit.
        # Add a 10 % safety margin so we never hit the limit exactly.
        self._min_call_interval = (60.0 / rpm) * 1.1
        self._last_call_ts: float = 0.0

    def stop(self) -> None:
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    def _rate_limit_wait(self) -> None:
        """Sleep just long enough to respect the configured RPM limit."""
        elapsed = time.monotonic() - self._last_call_ts
        wait = self._min_call_interval - elapsed
        if wait > 0:
            self._emit(
                "thinking",
                message=f"Rate-limit pause: {wait:.1f}s (≤{60/self._min_call_interval*1.1:.0f} RPM)",
            )
            time.sleep(wait)

    def run(self, system_prompt: str, user_message: str) -> str:
        """Execute the agent loop.  Returns the final assistant message."""
        self._running = True
        self.events.clear()
        self._last_call_ts = 0.0

        messages: list[dict] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ]
        tool_schemas = [t.to_schema() for t in self.tools.values()] or None

        for iteration in range(self.max_iterations):
            if not self._running:
                self._emit("message", message="Agent stopped by user.")
                return "Agent stopped."

            self._emit("thinking", message=f"Iteration {iteration + 1}/{self.max_iterations}...")

            self._rate_limit_wait()

            try:
                kwargs: dict[str, Any] = {
                    "model": self.model,
                    "messages": messages,
                    "max_tokens": self.max_tokens,
                }
                if self.api_base:
                    kwargs["api_base"] = self.api_base
                if tool_schemas:
                    kwargs["tools"] = tool_schemas
                    kwargs["tool_choice"] = "auto"

                response = litellm.completion(**kwargs)
                self._last_call_ts = time.monotonic()
            except Exception as exc:
                self._last_call_ts = time.monotonic()
                self._emit("error", message=f"LLM API error: {exc}")
                self._running = False
                return f"Agent error: {exc}"

            choice = response.choices[0]

            if choice.finish_reason == "stop" or not choice.message.tool_calls:
                final = choice.message.content or ""
                self._emit("message", message=final)
                self._running = False
                return final

            messages.append(choice.message.model_dump())

            for tool_call in choice.message.tool_calls:
                name = tool_call.function.name
                raw_args = tool_call.function.arguments

                try:
                    args = json.loads(raw_args) if raw_args else {}
                except json.JSONDecodeError:
                    args = {}

                self._emit("tool_call", tool=name, args=args)
                logger.debug("AgentLoop tool_call: %s %s", name, args)

                result = self._execute_tool(name, args)

                self._emit("tool_result", tool=name, result=result)
                _rp = str(result)
                if len(_rp) > 400:
                    _rp = _rp[:400] + "…"
                logger.debug("AgentLoop tool_result: %s → %s", name, _rp)

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": json.dumps(result, default=str),
                    }
                )

        self._running = False
        self._emit("message", message="Agent reached iteration limit.")
        return "Agent reached iteration limit."

    def _execute_tool(self, name: str, args: dict) -> Any:
        tool = self.tools.get(name)
        if not tool:
            return {"error": f"Unknown tool: {name}"}
        try:
            return tool.function(**args)
        except Exception as exc:
            logger.exception("Tool %s raised an error", name)
            return {"error": str(exc)}

    def _emit(self, event_type: str, **data: Any) -> None:
        event = AgentEvent(type=event_type, data=data)
        self.events.append(event)
        if event_type == "error":
            logger.error("Agent event: %s %s", event_type, data)
        else:
            logger.info("Agent event: %s %s", event_type, data.get("message", data.get("tool", "")))
