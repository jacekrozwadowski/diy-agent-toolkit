"""Wykonanie jednego zadania przez agenta (tryb wsadowy, F-20)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

MAX_ARG_PREVIEW = 80


@dataclass(frozen=True)
class ToolCall:
    name: str
    args: dict[str, Any]

    def preview(self) -> str:
        parts = []
        for key, value in self.args.items():
            text = repr(value)
            if len(text) > MAX_ARG_PREVIEW:
                text = text[: MAX_ARG_PREVIEW - 1] + "…"
            parts.append(f"{key}={text}")
        return f"{self.name}({', '.join(parts)})"


@dataclass
class RunResult:
    output: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    todos: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    # Wywołania, które czekają na zgodę (agent z ``approval_tools`` zatrzymał się).
    pending: list[ToolCall] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "output": self.output,
            "tool_calls": [{"name": c.name, "args": c.args} for c in self.tool_calls],
            "todos": self.todos,
            "usage": self.usage,
        }


StepCallback = Callable[[ToolCall], None]


def _add_usage(total: dict[str, int], message: Any) -> None:
    usage = getattr(message, "usage_metadata", None)
    if not usage:
        return
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        total[key] = total.get(key, 0) + int(usage.get(key, 0) or 0)


def run_task(
    agent: Any,
    task: str,
    *,
    on_step: StepCallback | None = None,
    recursion_limit: int = 100,
    thread_id: str | None = None,
) -> RunResult:
    """Uruchamia zadanie i zbiera wynik. ``on_step`` dostaje każde wywołanie narzędzia na żywo.

    ``thread_id`` jest potrzebny agentowi z checkpointerem (zatwierdzanie narzędzi). Gdy agent
    zatrzyma się na prośbie o zgodę, wywołania trafiają do ``RunResult.pending``.
    """
    from langchain_core.messages import AIMessage

    result = RunResult(output="")
    last_ai: AIMessage | None = None

    run_config: dict[str, Any] = {"recursion_limit": recursion_limit}
    if thread_id is not None:
        run_config["configurable"] = {"thread_id": thread_id}
    stream = agent.stream(
        {"messages": [{"role": "user", "content": task}]},
        config=run_config,
        stream_mode="updates",
    )
    for chunk in stream:
        if not isinstance(chunk, dict):
            continue
        for interrupt in chunk.get("__interrupt__") or ():
            value = getattr(interrupt, "value", None)
            if isinstance(value, dict):
                for action in value.get("action_requests") or []:
                    result.pending.append(
                        ToolCall(
                            name=str(action.get("name", "")), args=dict(action.get("args") or {})
                        )
                    )
        for update in chunk.values():
            if not isinstance(update, dict):
                continue
            if "todos" in update and isinstance(update["todos"], list):
                result.todos = update["todos"]
            messages = update.get("messages") or []
            if not isinstance(messages, list):
                messages = [messages]
            for message in messages:
                if not isinstance(message, AIMessage):
                    continue
                last_ai = message
                _add_usage(result.usage, message)
                for call in message.tool_calls:
                    step = ToolCall(name=call["name"], args=dict(call.get("args") or {}))
                    result.tool_calls.append(step)
                    if on_step is not None:
                        on_step(step)

    if last_ai is not None:
        result.output = str(last_ai.text).strip()
    return result
