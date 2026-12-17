"""Zewnętrzne serwery MCP jako narzędzia agenta (F-12).

Konfiguracja w ``~/.diy/config.toml`` albo ``<workspace>/.diy/config.toml``::

    [mcp_servers.fetch]              # serwer lokalny (stdio)
    command = "uvx"
    args = ["mcp-server-fetch"]
    env = { API_KEY = "${MOJ_KLUCZ}" }   # ${ZMIENNA} z .env albo środowiska

    [mcp_servers.docs]               # serwer zdalny (HTTP)
    url = "https://example.com/mcp"
    headers = { Authorization = "Bearer ${DOCS_TOKEN}" }

Narzędzia serwera trafiają do rejestru pod nazwą ``<serwer>__<narzędzie>``. Domyślnie
w czacie każde wywołanie narzędzia MCP czeka na zatwierdzenie (``approve = false`` to
wyłącza, lista wzorców ogranicza do wybranych narzędzi).

Wymaga dodatku ``pip install "diy-agent-toolkit[mcp]"`` (langchain-mcp-adapters).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import fnmatch
import os
import re
from collections.abc import Coroutine, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

    from diy_agent_toolkit.core.network import NetworkSettings
    from diy_agent_toolkit.core.registry import Registry

SEPARATOR = "__"
INSTALL_HINT = 'pip install "diy-agent-toolkit[mcp]"'
DEFAULT_TIMEOUT = 30.0

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_KEYS = {
    "command", "args", "env", "cwd", "url", "transport", "headers",
    "approve", "enabled", "tools", "timeout",
}  # fmt: skip

T = TypeVar("T")


@dataclass(frozen=True)
class McpServer:
    name: str
    command: str | None = None
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    transport: str = "stdio"
    headers: Mapping[str, str] = field(default_factory=dict)
    # True = wszystkie narzędzia wymagają zatwierdzenia, lista = tylko pasujące do wzorców.
    approve: bool | tuple[str, ...] = True
    enabled: bool = True
    tools: tuple[str, ...] | None = None
    timeout: float = DEFAULT_TIMEOUT

    def describe(self) -> str:
        if self.url:
            return f"{self.transport} {self.url}"
        return " ".join([self.command or "", *self.args]).strip()

    def needs_approval(self, tool_name: str) -> bool:
        if isinstance(self.approve, bool):
            return self.approve
        return any(fnmatch.fnmatchcase(tool_name, p) for p in self.approve)

    def wants(self, tool_name: str) -> bool:
        if self.tools is None:
            return True
        return any(fnmatch.fnmatchcase(tool_name, p) for p in self.tools)


def expand_vars(value: str) -> str:
    """Podstawia ``${ZMIENNA}`` (i ``${ZMIENNA:-domyślna}``) ze środowiska. Brak zmiennej
    bez wartości domyślnej to błąd (sekret nie wycieka)."""

    def sub(match: re.Match[str]) -> str:
        var, default = match.group(1), match.group(2)
        if var not in os.environ and default is not None:
            return default  # ${ZMIENNA:-domyślna} jak w Claude Code
        if var not in os.environ:
            raise ConfigError(
                tr("Brak zmiennej środowiskowej {var} użytej w konfiguracji MCP.").format(var=var),
                hint=tr("Dopisz {var}=... do ~/.diy/.env albo .env w katalogu projektu.").format(
                    var=var
                ),
            )
        return os.environ[var]

    return _VAR_RE.sub(sub, value)


def _str_map(name: str, key: str, value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
        raise ConfigError(
            tr("Serwer MCP {name!r}: pole {key} musi być tabelą tekstów.").format(
                name=name, key=key
            )
        )
    return {str(k): v for k, v in value.items()}


def _str_tuple(name: str, key: str, value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(
            tr("Serwer MCP {name!r}: pole {key} musi być listą tekstów.").format(name=name, key=key)
        )
    return tuple(value)


def server_from_dict(name: str, data: Mapping[str, Any], workspace: Path | None) -> McpServer:
    """Sprawdza wpis ``[mcp_servers.<nazwa>]``. Zmienne ``${...}`` podstawia dopiero przy
    połączeniu, żeby ``diy tools list`` działało bez sekretów."""
    if not _NAME_RE.match(name) or SEPARATOR in name:
        raise ConfigError(
            tr(
                "Serwer MCP {name!r}: nazwa może mieć tylko litery, cyfry, - i pojedyncze _."
            ).format(name=name),
        )
    unknown = set(data) - _KEYS
    if unknown:
        raise ConfigError(
            tr("Serwer MCP {name!r}: nieznane pola {x}.").format(
                name=name, x=", ".join(sorted(unknown))
            ),
            hint=tr("Dozwolone pola: {x}.").format(x=", ".join(sorted(_KEYS))),
        )
    command, url = data.get("command"), data.get("url")
    if bool(command) == bool(url):
        raise ConfigError(
            tr(
                "Serwer MCP {name!r}: podaj command (serwer lokalny) albo url (serwer HTTP)."
            ).format(name=name),
        )
    values: dict[str, Any] = {"name": name}
    if command:
        if not isinstance(command, str):
            raise ConfigError(
                tr("Serwer MCP {name!r}: command musi być tekstem.").format(name=name)
            )
        values["command"] = command
        values["args"] = _str_tuple(name, "args", data.get("args", []))
        values["env"] = _str_map(name, "env", data.get("env", {}))
        cwd = data.get("cwd")
        if cwd is not None:
            path = Path(str(cwd)).expanduser()
            if not path.is_absolute() and workspace is not None:
                path = workspace / path
            values["cwd"] = str(path)
    else:
        transport = str(data.get("transport", "http"))
        if transport not in ("http", "sse"):
            raise ConfigError(
                tr("Serwer MCP {name!r}: transport musi być 'http' albo 'sse'.").format(name=name)
            )
        values["url"] = str(url)
        values["transport"] = transport
        values["headers"] = _str_map(name, "headers", data.get("headers", {}))
    approve = data.get("approve", True)
    if isinstance(approve, bool):
        values["approve"] = approve
    else:
        values["approve"] = _str_tuple(name, "approve", approve)
    if "tools" in data:
        values["tools"] = _str_tuple(name, "tools", data["tools"])
    enabled = data.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError(
            tr("Serwer MCP {name!r}: enabled musi być true albo false.").format(name=name)
        )
    values["enabled"] = enabled
    timeout = data.get("timeout", DEFAULT_TIMEOUT)
    if not isinstance(timeout, int | float) or timeout <= 0:
        raise ConfigError(
            tr("Serwer MCP {name!r}: timeout musi być liczbą sekund > 0.").format(name=name)
        )
    values["timeout"] = float(timeout)
    return McpServer(**values)


def connection(server: McpServer, network: NetworkSettings | None = None) -> dict[str, Any]:
    """Parametry połączenia w formacie langchain-mcp-adapters."""
    if server.command:
        env = None
        if server.env:
            # Serwer dostaje środowisko użytkownika (PATH itd.) plus własne zmienne.
            env = {**os.environ, **{k: expand_vars(v) for k, v in server.env.items()}}
        conn: dict[str, Any] = {
            "transport": "stdio",
            "command": server.command,
            "args": list(server.args),
            "env": env,
        }
        if server.cwd:
            conn["cwd"] = server.cwd
        return conn
    conn = {
        "transport": "streamable_http" if server.transport == "http" else "sse",
        "url": server.url,
        "headers": {k: expand_vars(v) for k, v in server.headers.items()} or None,
    }
    if network is not None and not network.is_default:
        conn["httpx_client_factory"] = _client_factory(network)
    return conn


def _client_factory(network: NetworkSettings) -> Any:
    """Klient HTTP z ustawieniami proxy i certyfikatów z sekcji [network] (F-34)."""
    import httpx

    from diy_agent_toolkit.core.network import _client_kwargs

    def factory(
        headers: dict[str, str] | None = None,
        timeout: httpx.Timeout | None = None,
        auth: httpx.Auth | None = None,
    ) -> httpx.AsyncClient:
        kwargs = _client_kwargs(network, DEFAULT_TIMEOUT)
        if timeout is not None:
            kwargs["timeout"] = timeout
        return httpx.AsyncClient(headers=headers, auth=auth, follow_redirects=True, **kwargs)

    return factory


def run_sync(coro: Coroutine[Any, Any, T]) -> T:
    """Uruchamia korutynę z kodu synchronicznego, także gdy w wątku działa już pętla."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _root_message(exc: BaseException) -> str:
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    cause = exc.__cause__ or exc.__context__
    if isinstance(exc, TimeoutError | asyncio.TimeoutError):
        return tr("brak odpowiedzi serwera w wyznaczonym czasie")
    if isinstance(exc, FileNotFoundError):
        return tr("nie znaleziono programu ({x})").format(x=exc.filename or exc)
    text = str(exc).strip() or (str(cause).strip() if cause else "")
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def wrap_tool(server: McpServer, tool: BaseTool) -> BaseTool:
    """Kopia narzędzia MCP z nazwą ``<serwer>__<narzędzie>`` i wersją synchroniczną.

    Narzędzia z langchain-mcp-adapters są tylko asynchroniczne, a ``diy run`` i czat
    wywołują agenta synchronicznie.
    """
    from diy_agent_toolkit.core.registry import RISKY_KEY

    coroutine = getattr(tool, "coroutine", None)

    def func(**kwargs: Any) -> Any:
        assert coroutine is not None
        if server.command:
            _redirect_server_stderr()
        return run_sync(coroutine(**kwargs))

    metadata = {**(tool.metadata or {}), RISKY_KEY: server.needs_approval(tool.name)}
    metadata["mcp_server"] = server.name
    metadata["mcp_tool"] = tool.name
    return tool.model_copy(
        update={"name": f"{server.name}{SEPARATOR}{tool.name}", "func": func, "metadata": metadata}
    )


LOG_FILE = "mcp.log"
_errlog: Any = None


def log_path() -> Path:
    from diy_agent_toolkit.core.config import diy_home

    return diy_home() / "logs" / LOG_FILE


def _redirect_server_stderr() -> None:
    """Komunikaty serwerów stdio (stderr) idą do ``~/.diy/logs/mcp.log``, a nie na ekran,
    gdzie psułyby pełnoekranowy czat. ``stdio_client`` z pakietu mcp przyjmuje plik
    ``errlog``, ale langchain-mcp-adapters go nie przekazuje, więc podmieniamy domyślny."""
    global _errlog
    try:
        from langchain_mcp_adapters import sessions
        from mcp.client.stdio import stdio_client
    except ImportError:  # pragma: no cover
        return
    path = log_path()
    if _errlog is None or _errlog.closed or Path(_errlog.name) != path:
        path.parent.mkdir(parents=True, exist_ok=True)
        _errlog = path.open("a", encoding="utf-8")  # plik żyje razem z procesem

    def quiet_stdio_client(params: Any, errlog: Any = None) -> Any:
        return stdio_client(params, errlog=errlog or _errlog)

    if hasattr(sessions, "stdio_client"):
        sessions.stdio_client = quiet_stdio_client


async def _server_tools(server: McpServer, network: NetworkSettings | None) -> list[BaseTool]:
    from langchain_mcp_adapters.client import MultiServerMCPClient

    if server.command:
        _redirect_server_stderr()

    client = MultiServerMCPClient({server.name: connection(server, network)})  # type: ignore[dict-item]
    return await asyncio.wait_for(client.get_tools(server_name=server.name), server.timeout)


def fetch_tools(server: McpServer, network: NetworkSettings | None = None) -> list[BaseTool]:
    """Łączy się z serwerem i zwraca jego narzędzia (już z prefiksem i wersją sync)."""
    try:
        import langchain_mcp_adapters  # noqa: F401
    except ImportError:
        raise ConfigError(
            tr("Serwery MCP wymagają dodatkowego pakietu langchain-mcp-adapters."),
            hint=tr("Zainstaluj: {INSTALL_HINT}").format(INSTALL_HINT=INSTALL_HINT),
        ) from None
    tools = run_sync(_server_tools(server, network))
    return [wrap_tool(server, t) for t in tools if server.wants(t.name)]


def load_tools(registry: Registry, network: NetworkSettings | None = None) -> None:
    """Dodaje do rejestru narzędzia włączonych serwerów. Błąd serwera to tylko ostrzeżenie."""
    from diy_agent_toolkit.core.registry import ToolEntry, is_risky

    for server in registry.mcp_servers.values():
        if not server.enabled:
            continue
        try:
            tools = fetch_tools(server, network)
        except ConfigError as exc:
            registry.problems.append(
                tr("Serwer MCP {name!r}: {message}").format(name=server.name, message=exc.message)
            )
            if exc.hint:
                registry.problems.append(f"  {exc.hint}")
            if "langchain-mcp-adapters" in exc.message:
                return
            continue
        except Exception as exc:
            hint = (
                tr(" (szczegóły: {log_path})").format(log_path=log_path()) if server.command else ""
            )
            registry.problems.append(
                tr("Serwer MCP {name!r} ({describe}): {root_message}{hint}").format(
                    name=server.name,
                    describe=server.describe(),
                    root_message=_root_message(exc),
                    hint=hint,
                )
            )
            continue
        for tool in tools:
            registry.tools[tool.name] = ToolEntry(
                tool=tool,
                scope=f"mcp:{server.name}",
                source=server.describe(),
                risky=is_risky(tool),
            )
