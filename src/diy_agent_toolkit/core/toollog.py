"""Dziennik wywołań narzędzi (F-42).

Każde wywołanie narzędzia przez agenta (czat, ``diy run``, przepływy, serwer MCP) i każde
wywołanie bez modelu (krok ``tool`` przepływu, ``diy tools test``) to jedna linia JSON
w ``~/.diy/logs/tools-RRRR-MM.jsonl``. Operacje odrzucone w czacie też trafiają do
dziennika. Wyłączenie: ``[log] tools = false`` w ``~/.diy/config.toml``.

Dziennik nie przechowuje sekretów (N-20): wartości argumentów o nazwach typu ``api_key``,
``token`` czy ``password`` są maskowane, a długie teksty skracane.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from diy_agent_toolkit.i18n import tr

LOG_DIR = "logs"
MAX_TEXT = 500
MAX_RESULT = 300

_SECRET_ARG = re.compile(r"(api_?key|token|secret|password|passwd|authorization)", re.I)
_lock = threading.Lock()


def log_dir() -> Path:
    from diy_agent_toolkit.core.config import diy_home

    return diy_home() / LOG_DIR


def log_path(when: datetime | None = None) -> Path:
    when = when or datetime.now()
    return log_dir() / f"tools-{when:%Y-%m}.jsonl"


def _short(value: Any, limit: int) -> Any:
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + f"… (+{len(value) - limit} zn.)"
    if isinstance(value, dict):
        return {
            str(k): "***" if _SECRET_ARG.search(str(k)) else _short(v, limit)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        items = [_short(v, limit) for v in value[:50]]
        if len(value) > 50:
            items.append(f"… (+{len(value) - 50})")
        return items
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _short(str(value), limit)


def _result_text(result: Any) -> str:
    content = getattr(result, "content", result)
    if isinstance(content, list):
        parts = [
            str(c.get("text", "")) if isinstance(c, dict) else str(c)
            for c in content
            if not isinstance(c, dict) or c.get("type") == "text"
        ]
        content = "\n".join(parts) if parts else tr("[treść nietekstowa]")
    return str(content)


def write_entry(
    *,
    source: str,
    tool: str,
    args: Any,
    status: str,
    workspace: Path | str | None = None,
    agent: str | None = None,
    thread: str | None = None,
    ms: int | None = None,
    result: Any = None,
    error: str | None = None,
) -> None:
    """Dopisuje wpis. Błąd zapisu dziennika nigdy nie przerywa pracy agenta."""
    entry: dict[str, Any] = {
        "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": source,
        "tool": tool,
        "status": status,
    }
    if agent:
        entry["agent"] = agent
    if thread:
        entry["thread"] = thread
    if workspace is not None:
        entry["workspace"] = str(workspace)
    entry["args"] = _short(args, MAX_TEXT)
    if ms is not None:
        entry["ms"] = ms
    if result is not None:
        entry["result"] = _short(_result_text(result), MAX_RESULT)
    if error:
        entry["error"] = _short(error, MAX_RESULT)
    line = json.dumps(entry, ensure_ascii=False, default=str)
    try:
        path = log_path()
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(line + "\n")
    except OSError:  # pragma: no cover - pełny dysk, brak uprawnień
        pass


def read_entries(limit: int | None = None) -> list[dict[str, Any]]:
    """Ostatnie wpisy (najnowsze na końcu), z plików miesięcznych od najnowszego."""
    directory = log_dir()
    if not directory.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for path in sorted(directory.glob("tools-*.jsonl"), reverse=True):
        chunk: list[dict[str, Any]] = []
        for line in _lines(path):
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                chunk.append(item)
        entries = chunk + entries
        if limit is not None and len(entries) >= limit:
            break
    return entries[-limit:] if limit else entries


def _lines(path: Path) -> Iterator[str]:
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.strip():
                yield line


def _status(result: Any) -> str:
    if getattr(result, "status", None) == "error":
        return "error"
    text = _result_text(result)
    if text.startswith(tr("Odrzucono: komenda")):
        return "rejected"
    return "ok"


def tool_log_middleware(*, source: str, agent: str, workspace: Path) -> Any:
    """Middleware agenta zapisujące każde wykonane wywołanie narzędzia (import leniwy)."""
    from langchain.agents.middleware import AgentMiddleware

    class ToolLogMiddleware(AgentMiddleware):
        @property
        def name(self) -> str:
            return "DiyToolLog"

        def _log(self, request: Any, started: float, result: Any, error: str | None) -> None:
            call = request.tool_call
            config = getattr(getattr(request, "runtime", None), "config", None) or {}
            thread = (config.get("configurable") or {}).get("thread_id")
            write_entry(
                source=source,
                tool=str(call.get("name", "")),
                args=call.get("args") or {},
                status="error" if error else _status(result),
                workspace=workspace,
                agent=agent,
                thread=thread,
                ms=int((time.monotonic() - started) * 1000),
                result=None if error else result,
                error=error,
            )

        def wrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
            started = time.monotonic()
            try:
                result = handler(request)
            except Exception as exc:
                if not _is_control_flow(exc):
                    self._log(request, started, None, f"{type(exc).__name__}: {exc}")
                raise
            self._log(request, started, result, None)
            return result

        async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
            started = time.monotonic()
            try:
                result = await handler(request)
            except Exception as exc:
                if not _is_control_flow(exc):
                    self._log(request, started, None, f"{type(exc).__name__}: {exc}")
                raise
            self._log(request, started, result, None)
            return result

    return ToolLogMiddleware()


def _is_control_flow(exc: BaseException) -> bool:
    """Przerwania LangGraph (prośba o zgodę, elicitation) to nie błędy narzędzia."""
    return type(exc).__name__ in ("GraphInterrupt", "NodeInterrupt", "ParentCommand")


def logged_call(
    func: Callable[[], Any],
    *,
    enabled: bool,
    source: str,
    tool: str,
    args: Any,
    workspace: Path | str | None = None,
    agent: str | None = None,
) -> Any:
    """Wywołuje narzędzie bez modelu i zapisuje wpis (krok tool, diy tools test)."""
    if not enabled:
        return func()
    started = time.monotonic()
    try:
        result = func()
    except Exception as exc:
        write_entry(
            source=source,
            tool=tool,
            args=args,
            status="error",
            workspace=workspace,
            agent=agent,
            ms=int((time.monotonic() - started) * 1000),
            error=f"{type(exc).__name__}: {exc}",
        )
        raise
    write_entry(
        source=source,
        tool=tool,
        args=args,
        status="ok",
        workspace=workspace,
        agent=agent,
        ms=int((time.monotonic() - started) * 1000),
        result=result,
    )
    return result
