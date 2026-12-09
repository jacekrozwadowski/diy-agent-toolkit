"""Dekorator ``tool`` dla własnych narzędzi (F-10).

To ``langchain_core.tools.tool`` z jednym dodatkiem: ``risky=True`` oznacza narzędzie
jako ryzykowne, więc w czacie każde jego wywołanie czeka na zatwierdzenie (F-04)::

    from diy_agent_toolkit import tool

    @tool(risky=True)
    def usun_plik(sciezka: str) -> str:
        \"\"\"Usuwa plik.\"\"\"
        ...

``mcp=False`` ukrywa narzędzie przed serwerem ``diy mcp`` (F-61).

``http_client()`` daje klienta httpx z ustawieniami sieci toolkitu (proxy firmowe,
certyfikaty z sekcji [network], F-34), żeby własne narzędzia działały za proxy::

    from diy_agent_toolkit import http_client, tool

    @tool
    def kurs(waluta: str) -> float:
        \"\"\"Kurs średni NBP.\"\"\"
        with http_client() as client:
            r = client.get(f"https://api.nbp.pl/api/exchangerates/rates/a/{waluta}/?format=json")
            r.raise_for_status()
            return r.json()["rates"][0]["mid"]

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


def http_client(timeout: float = 30.0) -> Any:
    """Klient ``httpx.Client`` z proxy i certyfikatami z ``~/.diy/config.toml`` ([network]).

    Login i hasło do proxy pochodzą z ``~/.diy/.env`` (DIY_PROXY_USER, DIY_PROXY_PASSWORD).
    Bez ustawień [network] działa jak zwykły ``httpx.Client`` (zmienne HTTPS_PROXY itd.).
    Używaj w bloku ``with``, żeby zamknąć połączenia.
    """
    import httpx

    from diy_agent_toolkit.core import config
    from diy_agent_toolkit.core.network import _client_kwargs

    config.load_env_files()
    try:
        network = config.load_settings().network
    except Exception:
        network = None
    if network is None or network.is_default:
        return httpx.Client(timeout=timeout, follow_redirects=True)
    return httpx.Client(**_client_kwargs(network, timeout), follow_redirects=True)


__all__ = ["MCP_KEY", "RISKY_KEY", "http_client", "tool"]
