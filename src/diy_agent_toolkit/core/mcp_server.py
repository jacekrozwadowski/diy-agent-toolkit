"""Serwer MCP toolkitu: ``diy mcp`` (F-60..F-67).

Przepływy (``.diy/flows``, ``~/.diy/flows``) i własne narzędzia z rejestru (``.diy/tools``,
``~/.diy/tools``) są wystawiane jako narzędzia MCP dla Claude Desktop, VS Code, Cursora
i innych klientów.

- Transport stdio (domyślny): klient uruchamia ``diy mcp`` jako proces, bez portu i kluczy.
- Transport streamable HTTP (``diy mcp --http``): HTTPS z tokenem Bearer, domyślnie tylko
  na ``127.0.0.1`` (F-67, moduł :mod:`diy_agent_toolkit.core.tls`).

Każde wywołanie jest bezstanowe i ma log przebiegu w ``~/.diy/runs/`` (F-63). Zgodę na
wywołanie daje klient MCP (F-64); gdy przepływ potrzebuje zgody, której nie ma w pliku,
albo zadaje pytanie (``ctx.ask``), serwer pyta człowieka przez MCP elicitation. Postęp
kroków trafia do klienta jako powiadomienia o postępie (F-65).

Ta część modułu nie importuje biblioteki ``mcp``: lista narzędzi i ich wykonanie działają
też bez niej (testy, ``diy mcp list``). Serwer budują funkcje ``build_server``/``serve_*``.
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from diy_agent_toolkit import __version__
from diy_agent_toolkit.core.errors import ConfigError, DiyError
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.config import Settings
    from diy_agent_toolkit.core.flow_runner import (
        Approver,
        Asker,
        EventCallback,
        FlowEvent,
        ModelFactory,
    )
    from diy_agent_toolkit.core.flows import Flow
    from diy_agent_toolkit.core.registry import Registry, ToolEntry

SERVER_NAME = "diy-agent-toolkit"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_PATH = "/mcp"
MCP_KEY = "diy_mcp"
APPROVE_FIELD = "zgoda"
MAX_ARG_PREVIEW = 300
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")

# Pola sekcji [mcp_server]. Projekt może tylko wybierać, co pokazać (hide/only); ustawień
# sieci nie zmienia, żeby obce repo nie otworzyło serwera na świat.
_FILTER_KEYS = {"hide", "only"}
_NETWORK_KEYS = {"host", "port", "path", "cert", "key", "hosts", "allowed_hosts"}

INSTRUCTIONS = tr(
    "Narzędzia tego serwera to przepływy (automatyzacje) i narzędzia z "
    "DIY Agent Toolkit użytkownika. Każde wywołanie jest niezależne: "
    "przyjmuje wejście i zwraca wynik. Przepływy mogą działać dłużej "
    "(kroki z modelem LLM) i raportują postęp."
)


def mcp_available() -> bool:
    try:
        import mcp.server.lowlevel  # noqa: F401
    except ImportError:
        return False
    return True


def require_mcp() -> None:
    if not mcp_available():
        raise ConfigError(
            tr("Serwer MCP wymaga dodatku [mcp]."),
            hint=tr(
                'Zainstaluj: pip install "diy-agent-toolkit[mcp]" (albo uv tool '
                'install "diy-agent-toolkit[mcp]").'
            ),
        )


# --- ustawienia ---


def _patterns(value: Any, where: str, key: str) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(
            tr("{where}: {key} musi być listą nazw (wzorce z * i ?).").format(where=where, key=key)
        )
    return tuple(value)


@dataclass(frozen=True)
class ServerOptions:
    """Ustawienia serwera z sekcji ``[mcp_server]`` i opcji wiersza poleceń."""

    hide: tuple[str, ...] = ()
    only: tuple[str, ...] | None = None
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    path: str = DEFAULT_PATH
    cert: Path | None = None
    key: Path | None = None
    # Dodatkowe nazwy w certyfikacie z toolkitu (np. nazwa komputera w sieci firmy).
    hosts: tuple[str, ...] = ()
    # Nagłówki Host przyjmowane, gdy serwer słucha poza localhostem (ochrona DNS rebinding).
    allowed_hosts: tuple[str, ...] = ()

    def visible(self, name: str) -> bool:
        if any(fnmatch.fnmatchcase(name, p) for p in self.hide):
            return False
        if self.only is not None:
            return any(fnmatch.fnmatchcase(name, p) for p in self.only)
        return True

    @property
    def local(self) -> bool:
        return self.host in LOCAL_HOSTS

    @property
    def url(self) -> str:
        # Adres IP, nie "localhost": klienci (np. Node w VS Code) próbują najpierw ::1,
        # a serwer domyślnie słucha tylko na 127.0.0.1. Certyfikat obejmuje oba.
        host = "127.0.0.1" if self.host == "localhost" else self.host
        if host in ("0.0.0.0", "::"):
            import socket

            host = socket.gethostname() or "localhost"
        if ":" in host:
            host = f"[{host}]"
        return f"https://{host}:{self.port}{self.path}"


def server_options(settings: Settings) -> ServerOptions:
    user = dict(settings.user_mcp_server)
    project = dict(settings.project_mcp_server)
    where_user = tr("Sekcja [mcp_server] w ~/.diy/config.toml")
    where_project = tr("Sekcja [mcp_server] w .diy/config.toml projektu")
    for data, where, allowed in (
        (user, where_user, _FILTER_KEYS | _NETWORK_KEYS),
        (project, where_project, _FILTER_KEYS),
    ):
        unknown = set(data) - allowed
        if not unknown:
            continue
        hint = tr("Dozwolone pola: ") + ", ".join(sorted(allowed)) + "."
        if data is project and unknown & _NETWORK_KEYS:
            hint = tr("Ustawienia sieci (host, port, cert...) są tylko w ~/.diy/config.toml.")
        if any(isinstance(data[k], dict) for k in unknown):
            hint += tr(" Zewnętrzne serwery MCP opisuje sekcja [mcp_servers.<nazwa>].")
        raise ConfigError(
            tr("{where}: nieznane pola {x}.").format(where=where, x=", ".join(sorted(unknown))),
            hint=hint,
        )

    hide: list[str] = []
    only: list[str] | None = None
    for data, where in ((user, where_user), (project, where_project)):
        if "hide" in data:
            hide.extend(_patterns(data["hide"], where, "hide"))
        if "only" in data:
            only = list(_patterns(data["only"], where, "only"))
    port = user.get("port", DEFAULT_PORT)
    if not isinstance(port, int) or not 0 < port < 65536:
        raise ConfigError(
            tr("{where_user}: port musi być liczbą 1-65535.").format(where_user=where_user)
        )
    path = str(user.get("path", DEFAULT_PATH))
    if not path.startswith("/"):
        path = "/" + path
    return ServerOptions(
        hide=tuple(hide),
        only=tuple(only) if only is not None else None,
        host=str(user.get("host", DEFAULT_HOST)),
        port=port,
        path=path.rstrip("/") or DEFAULT_PATH,
        cert=Path(str(user["cert"])).expanduser() if user.get("cert") else None,
        key=Path(str(user["key"])).expanduser() if user.get("key") else None,
        hosts=_patterns(user.get("hosts", []), where_user, "hosts"),
        allowed_hosts=_patterns(user.get("allowed_hosts", []), where_user, "allowed_hosts"),
    )


# --- co serwer wystawia (F-61, F-62) ---


@dataclass(frozen=True)
class Exposed:
    """Jedno narzędzie MCP: przepływ albo narzędzie z rejestru."""

    name: str
    kind: str  # "flow" albo "tool"
    description: str
    input_schema: Mapping[str, Any]
    scope: str
    source: str
    risky: bool = False
    flow: Flow | None = None
    tool: ToolEntry | None = None

    @property
    def title(self) -> str:
        return f"{tr('Przepływ') if self.kind == 'flow' else tr('Narzędzie')} {self.name}"


@dataclass
class Catalog:
    items: dict[str, Exposed] = field(default_factory=dict)
    hidden: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _flow_description(flow: Flow) -> str:
    text = flow.description or tr("Przepływ {name}.").format(name=flow.name)
    extra = []
    if flow.approve:
        extra.append(tr("Przepływ ma zgodę na: {x}.").format(x=", ".join(flow.approve)))
    extra.append(
        tr("Plik: {name}. Wynik przepływu wraca jako tekst lub JSON.").format(name=flow.path.name)
    )
    return text + "\n\n" + " ".join(extra)


def _tool_hidden(entry: ToolEntry) -> bool:
    return (entry.tool.metadata or {}).get(MCP_KEY) is False


def collect(workspace: Path, registry: Registry, options: ServerOptions | None = None) -> Catalog:
    """Przepływy i narzędzia do wystawienia. Przepływ wygrywa przy tej samej nazwie."""
    from diy_agent_toolkit.core.flows import discover_flows

    options = options or ServerOptions()
    catalog = Catalog()
    for ref in sorted(discover_flows(workspace).values(), key=lambda r: r.name):
        if ref.error:
            catalog.notes.append(
                tr("Przepływ {name} pominięty: {error}").format(name=ref.name, error=ref.error)
            )
            continue
        try:
            flow = ref.load()
        except ConfigError as exc:
            catalog.notes.append(
                tr("Przepływ {name} pominięty: {message}").format(
                    name=ref.name, message=exc.message
                )
            )
            continue
        if not flow.mcp or not options.visible(flow.name):
            catalog.hidden.append(flow.name)
            continue
        catalog.items[flow.name] = Exposed(
            name=flow.name,
            kind="flow",
            description=_flow_description(flow),
            input_schema=flow.input_schema(),
            scope=flow.scope,
            source=str(flow.path),
            risky=bool(flow.approve),
            flow=flow,
        )
    for name, entry in sorted(registry.tools.items()):
        if _tool_hidden(entry) or not options.visible(name):
            catalog.hidden.append(name)
            continue
        if name in catalog.items:
            catalog.notes.append(
                tr("Narzędzie {name} jest ukryte, bo przepływ ma tę samą nazwę.").format(name=name)
            )
            continue
        try:
            schema = entry.args_schema()
        except Exception as exc:
            catalog.notes.append(
                tr("Narzędzie {name} pominięte: zły schemat ({exc}).").format(name=name, exc=exc)
            )
            continue
        catalog.items[name] = Exposed(
            name=name,
            kind="tool",
            description=entry.description or tr("Narzędzie {name}.").format(name=name),
            input_schema=_clean_schema(schema),
            scope=entry.scope,
            source=entry.source,
            risky=entry.risky,
            tool=entry,
        )
    return catalog


def _clean_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Schemat argumentów jako obiekt JSON (MCP wymaga ``type: object``)."""
    data = dict(schema)
    data.pop("title", None)
    data.setdefault("type", "object")
    data.setdefault("properties", {})
    return data


# --- wykonanie (bez biblioteki mcp) ---


@dataclass(frozen=True)
class CallOutcome:
    ok: bool
    text: str
    data: dict[str, Any]


def _output_text(value: Any) -> str:
    if value is None:
        return tr("(przepływ nie zwrócił wyniku)")
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def format_call(name: str, args: Mapping[str, Any]) -> str:
    text = json.dumps(dict(args), ensure_ascii=False, default=str)
    if len(text) > MAX_ARG_PREVIEW:
        text = text[: MAX_ARG_PREVIEW - 1] + "…"
    return f"{name}({text})"


class Executor:
    """Wykonuje wywołania narzędzi MCP: każde to osobny, bezstanowy przebieg z logiem."""

    def __init__(
        self,
        *,
        workspace: Path,
        settings: Settings,
        registry: Registry,
        catalog: Catalog,
        model_factory: ModelFactory | None = None,
    ) -> None:
        self.workspace = workspace
        self.settings = settings
        self.registry = registry
        self.catalog = catalog
        self._model_factory = model_factory

    def call(
        self,
        name: str,
        arguments: Mapping[str, Any] | None,
        *,
        on_event: EventCallback | None = None,
        approver: Approver | None = None,
        asker: Asker | None = None,
    ) -> CallOutcome:
        from diy_agent_toolkit.core.flow_runner import FlowEngine

        item = self.catalog.items.get(name)
        if item is None:
            known = ", ".join(sorted(self.catalog.items)) or tr("(brak)")
            return CallOutcome(
                False,
                tr("Nie ma narzędzia {name!r}. Dostępne: {known}.").format(name=name, known=known),
                {},
            )
        engine = FlowEngine(
            workspace=self.workspace,
            settings=self.settings,
            registry=self.registry,
            model_factory=self._model_factory,
            on_event=on_event,
            approver=approver,
            asker=asker,
        )
        args = dict(arguments or {})
        try:
            if item.flow is not None:
                result = engine.run(item.flow, args)
            else:
                result = engine.run_tool(item.name, args)
        except DiyError as exc:
            text = tr("Błąd: {message}").format(message=exc.message)
            if exc.hint:
                text += tr("\nPodpowiedź: {hint}").format(hint=exc.hint)
            return CallOutcome(False, text, {"ok": False, "exit_code": exc.exit_code})
        data = {
            "ok": result.ok,
            "run_id": result.id,
            "status": result.status,
            "exit_code": result.exit_code,
            "log": str(result.log_dir) if result.log_dir else None,
        }
        if result.ok:
            return CallOutcome(True, _output_text(result.output), data)
        lines = [
            tr("Błąd (kod {exit_code}): {error}").format(
                exit_code=result.exit_code, error=result.error
            )
        ]
        if result.hint:
            lines.append(tr("Podpowiedź: {hint}").format(hint=result.hint))
        if result.log_dir is not None:
            lines.append(tr("Log przebiegu: {log_dir}").format(log_dir=result.log_dir))
        return CallOutcome(False, "\n".join(lines), data)


def event_text(event: FlowEvent) -> str | None:
    """Krótki opis zdarzenia przebiegu jako komunikat postępu (F-65)."""
    kind = event.kind
    if kind == "start":
        return tr("Start: {text}").format(text=event.text)
    if kind == "step":
        return tr("Krok {step}: {text}").format(step=event.step, text=event.text)
    if kind == "done":
        return tr("Gotowe: {step}").format(step=event.step)
    if kind == "skip":
        return tr("Pominięty: {step}").format(step=event.step)
    if kind == "retry":
        return tr("Ponowienie {step} ({get}/{get2})").format(
            step=event.step, get=event.data.get("attempt"), get2=event.data.get("of")
        )
    if kind == "fail":
        return tr("Błąd w kroku {step}").format(step=event.step)
    if kind == "tool_call":
        return f"{event.step}: {event.text}"
    if kind == "note":
        return event.text
    if kind == "end":
        # Klient (np. VS Code) pokazuje ostatni komunikat jako tytuł wywołania.
        return (
            tr("Gotowe") if event.text == "ok" else tr("Zakończono: {text}").format(text=event.text)
        )
    return None


# --- serwer MCP ---

ProgressSink = Callable[[float, str], None]


def approval_request(item: Exposed, step: str, calls: Iterable[Any]) -> tuple[str, dict[str, Any]]:
    """Treść i schemat pytania o zgodę (elicitation)."""
    listed = "\n".join(f"- {format_call(c.name, c.args)}" for c in calls)
    message = tr(
        "{title}, krok {step}, chce wykonać operację, na którą plik "
        "przepływu nie daje zgody:\n{listed}\nZatwierdzić?"
    ).format(title=item.title, step=step, listed=listed)
    schema = {
        "type": "object",
        "properties": {
            APPROVE_FIELD: {
                "type": "boolean",
                "title": tr("Zatwierdzam tę operację"),
                "default": True,
            }
        },
        "required": [APPROVE_FIELD],
    }
    return message, schema


def build_server(executor: Executor) -> Any:
    """Serwer MCP (niskopoziomowe API ``mcp.server.lowlevel``)."""
    import anyio
    import anyio.from_thread
    import anyio.to_thread
    from mcp import types
    from mcp.server.lowlevel import Server

    server: Any = Server(SERVER_NAME, version=__version__, instructions=INSTRUCTIONS)

    @server.list_tools()  # type: ignore[untyped-decorator]
    async def list_tools() -> list[types.Tool]:
        tools = []
        for item in executor.catalog.items.values():
            tools.append(
                types.Tool(
                    name=item.name,
                    title=item.title,
                    description=item.description,
                    inputSchema=dict(item.input_schema),
                    annotations=types.ToolAnnotations(
                        title=item.title,
                        readOnlyHint=False,
                        destructiveHint=item.risky,
                        idempotentHint=False,
                        openWorldHint=item.kind == "flow",
                    ),
                )
            )
        return tools

    @server.call_tool()  # type: ignore[untyped-decorator]
    async def call_tool(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        ctx = server.request_context
        session = ctx.session
        request_id = ctx.request_id
        token = ctx.meta.progressToken if ctx.meta is not None else None
        can_elicit = session.check_client_capability(
            types.ClientCapabilities(elicitation=types.ElicitationCapability())
        )
        item = executor.catalog.items.get(name)
        counter = {"progress": 0.0}

        async def send_progress(progress: float, message: str) -> None:
            if token is None:
                return
            # Klient mógł zamknąć połączenie; przebieg trwa dalej.
            with contextlib.suppress(Exception):
                await session.send_progress_notification(
                    token, progress, None, message, related_request_id=str(request_id)
                )

        def on_event(event: FlowEvent) -> None:
            text = event_text(event)
            if text is None or token is None:
                return
            counter["progress"] += 1
            with contextlib.suppress(Exception):
                portal.call(send_progress, counter["progress"], text)

        async def elicit(message: str, schema: dict[str, Any]) -> Any:
            return await session.elicit(message, schema, related_request_id=request_id)

        def approver(step: str, calls: list[Any]) -> bool:
            if not can_elicit or item is None:
                return False
            message, schema = approval_request(item, step, calls)
            try:
                result = portal.call(elicit, message, schema)
            except Exception:
                return False
            content = result.content or {}
            return bool(result.action == "accept" and content.get(APPROVE_FIELD, True) is True)

        def asker(question: str, schema: dict[str, Any]) -> dict[str, Any] | None:
            if not can_elicit:
                return None
            label = item.title if item is not None else name
            try:
                result = portal.call(elicit, f"{label}: {question}", schema)
            except Exception:
                return None
            if result.action != "accept":
                return None
            return dict(result.content or {})

        def work() -> CallOutcome:
            return executor.call(
                name,
                arguments,
                on_event=on_event,
                approver=approver if can_elicit else None,
                asker=asker if can_elicit else None,
            )

        # Portal pozwala wołać klienta (postęp, elicitation) z dowolnego wątku: także
        # z wątków, w których LangGraph wykonuje kroki przepływu ``@flow``.
        async with anyio.from_thread.BlockingPortal() as portal:
            outcome = await anyio.to_thread.run_sync(work)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=outcome.text)],
            structuredContent=outcome.data or None,
            isError=not outcome.ok,
        )

    return server


async def serve_stdio(server: Any) -> None:
    """Transport stdio (F-60). Zwykły ``print`` w kodzie użytkownika trafia na stderr,
    bo stdout należy do protokołu."""
    import io

    import anyio
    from mcp.server.stdio import stdio_server

    out = anyio.wrap_file(io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", newline="\n"))
    sys.stdout = sys.stderr
    async with stdio_server(stdout=out) as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


class BearerAuth:
    """ASGI: każde żądanie musi mieć ``Authorization: Bearer <token>`` (F-67)."""

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        from diy_agent_toolkit.core.tls import token_matches

        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        header = None
        for key, value in scope.get("headers") or []:
            if key.lower() == b"authorization":
                header = value.decode("latin-1")
                break
        if token_matches(self.token, header):
            await self.app(scope, receive, send)
            return
        body = json.dumps(
            {
                "error": "unauthorized",
                "message": tr("Brak albo zły token (Authorization: Bearer)."),
            },
            ensure_ascii=False,
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"www-authenticate", b'Bearer realm="diy-mcp"'),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def http_app(server: Any, options: ServerOptions, token: str) -> Any:
    """Aplikacja ASGI: streamable HTTP pod ``options.path`` z tokenem."""
    import contextlib

    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.applications import Starlette
    from starlette.routing import Route

    if options.local:
        hosts = [f"{h}:*" for h in ("127.0.0.1", "localhost", "[::1]")]
        hosts += [f"{h}:*" for h in options.allowed_hosts]
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=hosts,
            allowed_origins=[f"https://{h}" for h in hosts] + [f"http://{h}" for h in hosts],
        )
    elif options.allowed_hosts:
        hosts = [h if ":" in h else f"{h}:*" for h in options.allowed_hosts]
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=hosts,
            allowed_origins=[f"https://{h}" for h in hosts],
        )
    else:
        # Poza localhostem nazwy hosta nie znamy; chroni token.
        security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    manager = StreamableHTTPSessionManager(app=server, security_settings=security)

    class Endpoint:
        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            await manager.handle_request(scope, receive, send)

    @contextlib.asynccontextmanager
    async def lifespan(_: Any) -> Any:
        async with manager.run():
            yield

    app = Starlette(routes=[Route(options.path, endpoint=Endpoint())], lifespan=lifespan)
    return BearerAuth(app, token)


class _QuietClosedStreams:
    """Filtr logów: biblioteka mcp loguje ślad błędu ``ClosedResourceError``, gdy klient
    zamyka strumień SSE (np. restart serwera w VS Code). To normalne rozłączenie."""

    def filter(self, record: Any) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        return not (exc is not None and type(exc).__name__ == "ClosedResourceError")


def _quiet_disconnect_logs() -> None:
    import logging

    for name in ("mcp.server.streamable_http", "mcp.server.streamable_http_manager"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, _QuietClosedStreams) for f in logger.filters):
            logger.addFilter(_QuietClosedStreams())


def serve_http(server: Any, options: ServerOptions, token: str, cert: Path, key: Path) -> None:
    """Transport streamable HTTP po HTTPS (F-67). Blokuje do Ctrl+C."""
    import uvicorn

    _quiet_disconnect_logs()

    app = http_app(server, options, token)
    config = uvicorn.Config(
        app,
        host=options.host,
        port=options.port,
        ssl_certfile=str(cert),
        ssl_keyfile=str(key),
        log_level="warning",
        server_header=False,
        lifespan="on",
    )
    uvicorn.Server(config).run()
