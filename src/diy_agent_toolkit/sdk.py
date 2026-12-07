"""Dekorator ``tool`` dla własnych narzędzi (F-10).

To ``langchain_core.tools.tool`` z jednym dodatkiem: ``risky=True`` oznacza narzędzie
jako ryzykowne, więc w czacie każde jego wywołanie czeka na zatwierdzenie (F-04)::

    from diy_agent_toolkit import tool

    @tool(risky=True)
    def usun_plik(sciezka: str) -> str:
        \"\"\"Usuwa plik.\"\"\"
        ...

``mcp=False`` ukrywa narzędzie przed serwerem ``diy mcp`` (F-61).

Zwykłe ``from langchain_core.tools import tool`` też działa (narzędzie bez zatwierdzania).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langchain_core.tools import BaseTool
from langchain_core.tools import tool as _lc_tool

RISKY_KEY = "diy_risky"
MCP_KEY = "diy_mcp"


def _mark(value: BaseTool, risky: bool, mcp: bool = True) -> BaseTool:
    if risky:
        value.metadata = {**(value.metadata or {}), RISKY_KEY: True}
    if not mcp:
        value.metadata = {**(value.metadata or {}), MCP_KEY: False}
    return value


def tool(*args: Any, risky: bool = False, mcp: bool = True, **kwargs: Any) -> Any:
    """``@tool``, ``@tool(risky=True)``, ``@tool(mcp=False)``, ``@tool("nazwa", ...)`` itd."""
    if args and callable(args[0]) and not isinstance(args[0], str) and not kwargs:
        return _mark(_lc_tool(args[0]), risky, mcp)
    inner = _lc_tool(*args, **kwargs)
    if isinstance(inner, BaseTool):
        return _mark(inner, risky, mcp)

    def decorator(func: Callable[..., Any]) -> BaseTool:
        return _mark(inner(func), risky, mcp)

    return decorator


__all__ = ["MCP_KEY", "RISKY_KEY", "tool"]
