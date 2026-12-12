"""``diy mcp``: serwer MCP z przepływami i narzędziami (F-60..F-67).

- ``diy mcp`` uruchamia serwer na stdio (tak go uruchamia klient MCP),
- ``diy mcp --http`` uruchamia serwer HTTPS z tokenem (streamable HTTP),
- ``diy mcp list`` pokazuje, co serwer wystawi,
- ``diy mcp config <klient>`` wypisuje fragment konfiguracji klienta,
- ``diy mcp token`` i ``diy mcp cert`` zarządzają tokenem i certyfikatem.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer

from diy_agent_toolkit import COMMAND_NAME
from diy_agent_toolkit.cli._common import eprint, guarded
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.config import Settings
    from diy_agent_toolkit.core.mcp_server import Catalog, ServerOptions
    from diy_agent_toolkit.core.registry import Registry

app = typer.Typer(
    help=(
        tr(
            "Serwer MCP: przepływy i narzędzia dla Claude Desktop, VS Code, "
            "Cursora. Samo `diy mcp` uruchamia serwer na stdio."
        )
    ),
    invoke_without_command=True,
    no_args_is_help=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)

WorkspaceOpt = Annotated[
    Path | None,
    typer.Option(
        "--workspace",
        "-C",
        help=tr(
            "Katalog projektu z .diy/ (domyślnie bieżący). Klient MCP "
            "uruchamia serwer w swoim katalogu, więc w konfiguracji klienta "
            "podawaj go zawsze."
        ),
    ),
]
CLIENTS = ("claude-desktop", "vscode", "cursor", "claude-code")
TOKEN_INPUT_ID = "diy-mcp-token"


def _workspace(path: Path | None) -> Path:
    workspace = (path or Path.cwd()).expanduser().resolve()
    if not workspace.is_dir():
        raise ConfigError(
            tr("Katalog projektu {workspace} nie istnieje.").format(workspace=workspace)
        )
    return workspace


def _load(workspace: Path) -> tuple[Settings, Registry, ServerOptions, Catalog]:
    from diy_agent_toolkit.core import config
    from diy_agent_toolkit.core.mcp_server import collect, server_options
    from diy_agent_toolkit.core.registry import load_registry

    config.load_env_files(workspace)
    settings = config.load_settings(workspace)
    options = server_options(settings)
    # Bez zewnętrznych serwerów MCP: szybki start i brak pętli (diy mcp w [mcp_servers]).
    # Bez pytania o zaufanie: obcy kod projektu jest pomijany (N-23).
    registry = load_registry(workspace, settings, with_mcp=False)
    return settings, registry, options, collect(workspace, registry, options)


def _notes(registry: Registry, catalog: Catalog) -> list[str]:
    notes = [tr("Uwaga: {p}").format(p=p) for p in registry.problems]
    notes += [tr("Uwaga: {n}").format(n=n) for n in catalog.notes]
    if registry.untrusted:
        notes.append(
            tr(
                "Uwaga: narzędzia i przepływy projektu (.diy/) są pominięte, bo "
                "katalog nie jest zaufany. Zaufaj mu: {COMMAND_NAME} tools trust "
                "-C <katalog>"
            ).format(COMMAND_NAME=COMMAND_NAME)
        )
    return notes


# --- serwer ---


@app.callback()
def main(
    ctx: typer.Context,
    workspace_opt: WorkspaceOpt = None,
    http: Annotated[
        bool,
        typer.Option("--http", help=tr("Streamable HTTP po HTTPS z tokenem zamiast stdio.")),
    ] = False,
    host: Annotated[
        str | None,
        typer.Option(help=tr("HTTP: adres nasłuchu (domyślnie 127.0.0.1, tylko ten komputer).")),
    ] = None,
    port: Annotated[int | None, typer.Option(help=tr("HTTP: port (domyślnie 8765)."))] = None,
    cert: Annotated[
        Path | None,
        typer.Option(help=tr("HTTP: własny certyfikat PEM (np. firmowy) zamiast z toolkitu.")),
    ] = None,
    key: Annotated[
        Path | None, typer.Option(help=tr("HTTP: klucz prywatny PEM do --cert."))
    ] = None,
) -> None:
    if ctx.invoked_subcommand is not None:
        return
    serve(workspace_opt, http=http, host=host, port=port, cert=cert, key=key)


@guarded
def serve(
    workspace_opt: Path | None,
    *,
    http: bool,
    host: str | None,
    port: int | None,
    cert: Path | None,
    key: Path | None,
) -> int:
    from dataclasses import replace

    from diy_agent_toolkit.core import mcp_server, usage

    usage.set_source("mcp")  # kalkulator kosztów (F-09)
    mcp_server.require_mcp()
    if not http and any(v is not None for v in (host, port, cert, key)):
        raise ConfigError(
            tr("Opcje --host, --port, --cert i --key dotyczą tylko serwera HTTP."),
            hint=tr("Dodaj --http: {COMMAND_NAME} mcp --http").format(COMMAND_NAME=COMMAND_NAME),
        )
    workspace = _workspace(workspace_opt)
    settings, registry, options, catalog = _load(workspace)
    if host is not None:
        options = replace(options, host=host)
    if port is not None:
        options = replace(options, port=port)
    if cert is not None:
        options = replace(options, cert=cert, key=key)
    elif key is not None:
        raise ConfigError(tr("--key wymaga --cert."))
    for note in _notes(registry, catalog):
        eprint(note)
    executor = mcp_server.Executor(
        workspace=workspace, settings=settings, registry=registry, catalog=catalog
    )
    server = mcp_server.build_server(executor)
    names = ", ".join(catalog.items) or tr("(brak)")
    if not http:
        eprint(
            tr("{COMMAND_NAME} mcp (stdio), {workspace}, narzędzia MCP ({items}): {names}").format(
                COMMAND_NAME=COMMAND_NAME,
                workspace=workspace,
                items=len(catalog.items),
                names=names,
            )
        )
        import anyio

        anyio.run(mcp_server.serve_stdio, server)
        return 0
    return _serve_http(server, options, catalog, workspace)


def _serve_http(server: Any, options: ServerOptions, catalog: Catalog, workspace: Path) -> int:
    from diy_agent_toolkit.core import mcp_server, tls

    token, created = tls.ensure_token()
    if options.cert is not None:
        files = tls.user_cert(options.cert, options.key)
    else:
        extra = [*options.hosts]
        if not options.local:
            extra.append(options.host)
        files = tls.ensure_certs(extra)
    eprint(
        tr("{COMMAND_NAME} mcp (HTTPS), {workspace}, narzędzia MCP: {items}").format(
            COMMAND_NAME=COMMAND_NAME, workspace=workspace, items=len(catalog.items)
        )
    )
    eprint(tr("Adres: {url}").format(url=options.url))
    if not options.local:
        eprint(
            tr(
                "Uwaga: serwer słucha na {host}, czyli jest dostępny z sieci. "
                "Chroni go tylko token."
            ).format(host=options.host)
        )
    if created:
        eprint(
            tr("Nowy token zapisany w ~/.diy/.env ({TOKEN_ENV}).").format(TOKEN_ENV=tls.TOKEN_ENV)
        )
    eprint(
        tr("Token: {COMMAND_NAME} mcp token  (nagłówek Authorization: Bearer <token>)").format(
            COMMAND_NAME=COMMAND_NAME
        )
    )
    for line in tls.describe(files):
        eprint(line)
    if files.created:
        eprint(tr("Utworzono nowy certyfikat. Klient musi ufać plikowi CA (README, sekcja HTTPS)."))
    eprint(tr("Zatrzymanie: Ctrl+C"))
    mcp_server.serve_http(server, options, token, files.cert, files.key)
    return 0


# --- lista ---


@app.command("list", help=tr("Pokaż przepływy i narzędzia, które serwer wystawi jako MCP."))
@guarded
def list_cmd(
    workspace_opt: WorkspaceOpt = None,
    as_json: Annotated[bool, typer.Option("--json", help=tr("Wynik jako JSON."))] = False,
) -> int:
    workspace = _workspace(workspace_opt)
    _, registry, _, catalog = _load(workspace)
    items = list(catalog.items.values())
    if as_json:
        data = {
            "workspace": str(workspace),
            "tools": [
                {
                    "name": i.name,
                    "kind": i.kind,
                    "scope": i.scope,
                    "source": i.source,
                    "description": i.description,
                    "input_schema": i.input_schema,
                }
                for i in items
            ],
            "hidden": catalog.hidden,
            "notes": _notes(registry, catalog),
        }
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    print(tr("Narzędzia MCP ({items}):").format(items=len(items)))
    if not items:
        print(
            tr("  (brak; nowy przepływ: {COMMAND_NAME} new flow <nazwa>)").format(
                COMMAND_NAME=COMMAND_NAME
            )
        )
    width = max((len(i.name) for i in items), default=0)
    for item in items:
        params = ", ".join(item.input_schema.get("properties", {}) or {}) or "-"
        kind = tr("przepływ") if item.kind == "flow" else tr("narzędzie")
        print(
            tr("  {ljust}  {kind:<9} {scope:<11} parametry: {params}").format(
                ljust=item.name.ljust(width), kind=kind, scope=tr(item.scope), params=params
            )
        )
    if catalog.hidden:
        print(tr("Ukryte: {x}").format(x=", ".join(sorted(catalog.hidden))))
    for note in _notes(registry, catalog):
        eprint(note)
    return 0


# --- konfiguracja klientów (F-66) ---


def _stdio_command(workspace: Path) -> tuple[str, list[str]]:
    from diy_agent_toolkit.cli.flow_cmd import _diy_command

    cmd = _diy_command()
    return cmd[0], [*cmd[1:], "mcp", "-C", str(workspace)]


def _config_file_hint(client: str) -> str:
    if client == "claude-desktop":
        if sys.platform == "win32":
            path = r"%APPDATA%\Claude\claude_desktop_config.json"
        elif sys.platform == "darwin":
            path = "~/Library/Application Support/Claude/claude_desktop_config.json"
        else:
            path = "~/.config/Claude/claude_desktop_config.json"
        return tr(
            "Wklej do {path} (Claude Desktop: Ustawienia > Developer > Edit "
            "Config) i uruchom Claude Desktop ponownie."
        ).format(path=path)
    if client == "vscode":
        return tr(
            "Wklej do .vscode/mcp.json w projekcie albo do konfiguracji "
            "użytkownika (paleta poleceń: MCP: Open User Configuration)."
        )
    if client == "cursor":
        return tr(
            "Wklej do ~/.cursor/mcp.json (wszystkie projekty) albo .cursor/mcp.json w projekcie."
        )
    return tr("Uruchom to polecenie w terminalu.")


def client_config(
    client: str,
    workspace: Path,
    *,
    name: str = "diy",
    url: str | None = None,
    token: str | None = None,
) -> str:
    """Fragment konfiguracji klienta (JSON albo polecenie dla Claude Code)."""
    if client not in CLIENTS:
        raise ConfigError(
            tr("Nieznany klient {client!r}.").format(client=client),
            hint=tr("Dostępni: {x}.").format(x=", ".join(CLIENTS)),
        )
    data: dict[str, Any]
    if url is None:
        command, args = _stdio_command(workspace)
        if client == "claude-code":
            import shlex

            return " ".join(
                ["claude", "mcp", "add", "--transport", "stdio", name, "--"]
                + [
                    shlex.quote(p) if sys.platform != "win32" else _win_arg(p)
                    for p in [command, *args]
                ]
            )
        server: dict[str, Any] = {"command": command, "args": args}
        if client == "vscode":
            data = {"servers": {name: {"type": "stdio", **server}}}
        else:
            data = {"mcpServers": {name: server}}
        return json.dumps(data, ensure_ascii=False, indent=2)

    if client == "claude-desktop":
        raise ConfigError(
            tr("Claude Desktop łączy się z lokalnymi serwerami tylko przez stdio."),
            hint=tr("Użyj: {COMMAND_NAME} mcp config claude-desktop (bez --http).").format(
                COMMAND_NAME=COMMAND_NAME
            ),
        )
    if client == "claude-code":
        return (
            f"claude mcp add --transport http {name} {url} "
            f'--header "Authorization: Bearer {token or tr("<token z: diy mcp token>")}"'
        )
    if client == "vscode":
        data = {
            "servers": {
                name: {
                    "type": "http",
                    "url": url,
                    "headers": {"Authorization": f"Bearer ${{input:{TOKEN_INPUT_ID}}}"},
                }
            },
            "inputs": [
                {
                    "type": "promptString",
                    "id": TOKEN_INPUT_ID,
                    "description": tr(
                        "Token serwera {COMMAND_NAME} mcp ({COMMAND_NAME} mcp token)"
                    ).format(COMMAND_NAME=COMMAND_NAME),
                    "password": True,
                }
            ],
        }
    else:
        data = {
            "mcpServers": {
                name: {
                    "url": url,
                    "headers": {"Authorization": f"Bearer {token or '<token>'}"},
                }
            }
        }
    return json.dumps(data, ensure_ascii=False, indent=2)


def _win_arg(value: str) -> str:
    return f'"{value}"' if any(ch in value for ch in ' "&|<>^') or not value else value


@app.command("config", help=tr("Wypisz fragment konfiguracji dla klienta MCP."))
@guarded
def config_cmd(
    client: Annotated[
        str,
        typer.Argument(
            metavar=tr("KLIENT"),
            help=tr("Klient: {x}.").format(x=", ".join(CLIENTS)),
            show_default=False,
        ),
    ],
    workspace_opt: WorkspaceOpt = None,
    http: Annotated[
        bool, typer.Option("--http", help=tr("Połączenie z serwerem HTTPS (diy mcp --http)."))
    ] = False,
    name: Annotated[str, typer.Option(help=tr("Nazwa serwera w konfiguracji klienta."))] = "diy",
) -> int:
    from diy_agent_toolkit.core import config, tls
    from diy_agent_toolkit.core.mcp_server import server_options

    client = client.lower().replace("_", "-")
    aliases = {"claude": "claude-desktop", "code": "vscode", "vs-code": "vscode"}
    client = aliases.get(client, client)
    workspace = _workspace(workspace_opt)
    url = token = None
    if http:
        config.load_env_files(workspace)
        url = server_options(config.load_settings(workspace)).url
        if client in ("cursor", "claude-code"):
            token, created = tls.ensure_token()
            if created:
                eprint(
                    tr("Utworzono token i zapisano w ~/.diy/.env ({TOKEN_ENV}).").format(
                        TOKEN_ENV=tls.TOKEN_ENV
                    )
                )
    text = client_config(client, workspace, name=name, url=url, token=token)
    print(text)
    eprint(_config_file_hint(client))
    if http:
        if token:
            eprint(tr("Uwaga: fragment zawiera token. Nie udostępniaj tego pliku."))
        elif client == "vscode":
            eprint(
                tr(
                    "VS Code zapyta o token przy pierwszym połączeniu: {COMMAND_NAME} mcp token"
                ).format(COMMAND_NAME=COMMAND_NAME)
            )
        eprint(
            tr(
                "Serwer uruchom osobno: {COMMAND_NAME} mcp --http -C {workspace}. "
                "Klient musi ufać certyfikatowi (README, sekcja HTTPS)."
            ).format(COMMAND_NAME=COMMAND_NAME, workspace=workspace)
        )
    return 0


# --- token i certyfikat (F-67) ---


@app.command("token", help=tr("Pokaż token serwera HTTP (tworzy go, gdy go nie ma)."))
@guarded
def token_cmd(
    new: Annotated[
        bool, typer.Option("--new", help=tr("Wygeneruj nowy token (stary przestaje działać)."))
    ] = False,
) -> int:
    from diy_agent_toolkit.core import tls

    if new:
        path = tls.save_token(tls.new_token())
        eprint(
            tr("Nowy token zapisany w {path}. Zmień go też w konfiguracji klientów.").format(
                path=path
            )
        )
    elif os.environ.get(tls.TOKEN_ENV):
        eprint(tr("Token ze zmiennej środowiskowej {TOKEN_ENV}.").format(TOKEN_ENV=tls.TOKEN_ENV))
    token, created = tls.ensure_token()
    if created:
        eprint(
            tr("Utworzono token i zapisano w ~/.diy/.env ({TOKEN_ENV}).").format(
                TOKEN_ENV=tls.TOKEN_ENV
            )
        )
    print(token)
    return 0


@app.command("cert", help=tr("Certyfikat HTTPS z toolkitu: pokaż albo utwórz nowy."))
@guarded
def cert_cmd(
    new: Annotated[bool, typer.Option("--new", help=tr("Utwórz nowy certyfikat i CA."))] = False,
    hosts: Annotated[
        list[str] | None,
        typer.Option(
            "--host",
            help=tr("Dodatkowa nazwa lub IP w certyfikacie (można powtarzać)."),
        ),
    ] = None,
) -> int:
    from diy_agent_toolkit.core import config, tls
    from diy_agent_toolkit.core.mcp_server import server_options

    options = server_options(config.load_settings(None))
    wanted = [*options.hosts, *(hosts or [])]
    if not options.local:
        wanted.append(options.host)
    files = tls.generate(wanted) if new else tls.ensure_certs(wanted)
    if files.created:
        eprint(
            tr(
                "Utworzono nowy certyfikat i CA. Jeśli klient ufał poprzedniemu "
                "CA, dodaj w nim nowy ca.pem."
            )
        )
    for line in tls.describe(files):
        print(line)
    if files.ca is not None:
        print("")
        print(tr("Zaufanie do CA (jedna z dróg):"))
        if sys.platform == "win32":
            print(
                tr('  Windows (bieżący użytkownik): certutil -user -addstore Root "{ca}"').format(
                    ca=files.ca
                )
            )
        elif sys.platform == "darwin":
            print(
                "  macOS: security add-trusted-cert -r trustRoot "
                f'-k ~/Library/Keychains/login.keychain-db "{files.ca}"'
            )
        print(
            tr('  Klienci na Node.js (VS Code, Cursor): NODE_EXTRA_CA_CERTS="{ca}"').format(
                ca=files.ca
            )
        )
        print(f'  Python (httpx, requests): SSL_CERT_FILE="{files.ca}"')
    return 0
