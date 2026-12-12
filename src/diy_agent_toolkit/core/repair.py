"""Naprawa wywołań narzędzi z zepsutym JSON-em argumentów.

Małe modele lokalne (np. 1,5B w Ollamie) czasem wysyłają argumenty narzędzia, których nie
da się odczytać jako JSON (brak nawiasu, ucięty tekst). LangChain odkłada takie wywołanie
do ``invalid_tool_calls``, a pętla agenta widzi „brak wywołań” i kończy pracę z pustą
odpowiedzią, bez żadnego błędu.

To middleware odpowiada modelowi komunikatem o błędzie (``ToolMessage`` ze statusem
``error``) i wraca do modelu, żeby poprawił wywołanie. Liczba poprawek w jednym zadaniu
jest ograniczona (``MAX_REPAIRS``); po jej przekroczeniu agent kończy pracę jak dotąd.
"""

from __future__ import annotations

from typing import Any

from diy_agent_toolkit.i18n import tr

MAX_REPAIRS = 3
MAX_ARGS = 300
_MARK = "diy_invalid_tool_call"


def _repairs_since_human(messages: list[Any]) -> int:
    count = 0
    for message in reversed(messages):
        if getattr(message, "type", "") == "human":
            break
        if (getattr(message, "additional_kwargs", None) or {}).get(_MARK):
            count += 1
    return count


def error_messages(message: Any) -> list[Any]:
    """Odpowiedzi z błędem dla każdego zepsutego wywołania w wiadomości modelu."""
    from langchain_core.messages import ToolMessage

    out = []
    for bad in getattr(message, "invalid_tool_calls", None) or []:
        if not bad.get("id"):
            continue
        name = bad.get("name") or "?"
        out.append(
            ToolMessage(
                content=tr(
                    "Błąd: argumenty wywołania narzędzia {name} to nie jest poprawny JSON: "
                    "{args}. Wywołaj narzędzie jeszcze raz z poprawnym obiektem JSON."
                ).format(name=name, args=str(bad.get("args") or "")[:MAX_ARGS]),
                tool_call_id=bad["id"],
                name=name,
                status="error",
                additional_kwargs={_MARK: True},
            )
        )
    return out


def invalid_tool_call_middleware() -> Any:
    """Middleware agenta (import leniwy, jak pozostałe)."""
    from langchain.agents.middleware import AgentMiddleware, hook_config

    class InvalidToolCallMiddleware(AgentMiddleware):
        @property
        def name(self) -> str:
            return "DiyInvalidToolCall"

        @hook_config(can_jump_to=["model"])
        def after_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
            messages = state["messages"]
            if not messages:
                return None
            last = messages[-1]
            if getattr(last, "type", "") != "ai" or not getattr(last, "invalid_tool_calls", None):
                return None
            replies = error_messages(last)
            if not replies:
                return None
            if last.tool_calls:
                # Część wywołań jest poprawna: one idą do narzędzi, a zepsute dostają
                # odpowiedź od razu (API OpenAI wymaga odpowiedzi na każde wywołanie).
                return {"messages": replies}
            if _repairs_since_human(messages) >= MAX_REPAIRS:
                return None
            return {"messages": replies, "jump_to": "model"}

    return InvalidToolCallMiddleware()
