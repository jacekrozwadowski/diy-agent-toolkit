"""Serwer MCP toolkitu: diy mcp (F-60..F-67)."""

from __future__ import annotations

import json
import os
import socket
import ssl
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest

from conftest import fake_model, plain, tool_call
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import config, mcp_server, registry, tls
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.core.mcp_server import (
    Executor,
    ServerOptions,
    build_server,
    collect,
    http_app,
    server_options,
)

TOOLS = '''
from diy_agent_toolkit import tool


@tool
def powitaj(imie: str) -> str:
    """Wita osobę."""
    print("to nie może trafić na stdout serwera")
    return f"Cześć, {imie}"


@tool(risky=True)
def skasuj(nazwa: str) -> str:
    """Udaje kasowanie."""
    return "skasowano " + nazwa


@tool(mcp=False)
def wewnetrzne() -> str:
    """Tylko dla agentów."""
    return "x"
'''

FLOW_WITAJ = """
name: witaj
description: Wita osobę
inputs:
  imie: {type: string, description: Kogo}
  razy: {type: integer, default: 1}
steps:
  - id: a
    tool: powitaj
    with: {imie: "${{ inputs.imie }}"}
  - id: b
    tool: powitaj
    with: {imie: "${{ inputs.imie }}!"}
output: "${{ steps.a.output }} x${{ inputs.razy }}"
"""

FLOW_KASUJ = """
name: kasuj
description: Kasuje bez zgody w pliku
inputs:
  nazwa: {type: string}
steps:
  - id: k
    tool: skasuj
    with: {nazwa: "${{ inputs.nazwa }}"}
"""

FLOW_UKRYTY = """
name: ukryty
mcp: false
steps:
  - id: a
    tool: powitaj
    with: {imie: x}
"""

FLOW_AGENT = """
name: zapisz
description: Agent zapisuje plik
steps:
  - id: z
    agent: default
    prompt: Zapisz plik wynik.txt
"""

PY_FLOW = '''
from diy_agent_toolkit import flow


@flow
def pytaj(*, ctx) -> str:
    """Pyta o kolor."""
    kolor = ctx.ask("Jaki kolor?", choices=["zielony", "niebieski"])
    return "wybrano " + kolor
'''


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def project(workspace: Path) -> Path:
    diy = workspace / ".diy"
    write(diy / "tools" / "testowe.py", TOOLS)
    write(diy / "flows" / "witaj.yaml", FLOW_WITAJ)
    write(diy / "flows" / "kasuj.yaml", FLOW_KASUJ)
    write(diy / "flows" / "ukryty.yaml", FLOW_UKRYTY)
    write(diy / "flows" / "zapisz.yaml", FLOW_AGENT)
    write(diy / "flows" / "pytaj.py", PY_FLOW)
    registry.trust(workspace)
    return workspace


def make_executor(workspace: Path, model: Any = None, options: ServerOptions | None = None):
    settings = config.load_settings(workspace)
    reg = registry.load_registry(workspace, settings, with_mcp=False)
    catalog = collect(workspace, reg, options)
    return Executor(
        workspace=workspace,
        settings=settings,
        registry=reg,
        catalog=catalog,
        model_factory=(lambda profile: model) if model is not None else None,
    )


def run_client(executor: Executor, scenario: Any, elicit: Any = None) -> Any:
    from mcp.shared.memory import create_connected_server_and_client_session

    server = build_server(executor)

    async def go() -> Any:
        async with create_connected_server_and_client_session(
            server, elicitation_callback=elicit
        ) as session:
            return await scenario(session)

    return anyio.run(go)


# --- lista narzędzi (F-61, F-62) ---


def test_catalog_flows_and_tools(project: Path) -> None:
    executor = make_executor(project)
    items = executor.catalog.items
    assert set(items) == {"witaj", "kasuj", "zapisz", "pytaj", "powitaj", "skasuj"}
    assert {"ukryty", "wewnetrzne"} <= set(executor.catalog.hidden)
    witaj = items["witaj"].input_schema
    assert witaj["required"] == ["imie"]
    assert witaj["properties"]["razy"]["type"] == "integer"
    assert items["powitaj"].input_schema["properties"]["imie"]["type"] == "string"
    assert items["skasuj"].risky


def test_hide_and_only_from_config(project: Path, isolated_env: Path) -> None:
    write(isolated_env / "config.toml", '[mcp_server]\nhide = ["kas*"]\n')
    write(project / ".diy" / "config.toml", '[mcp_server]\nonly = ["witaj", "kasuj", "pow*"]\n')
    options = server_options(config.load_settings(project))
    executor = make_executor(project, options=options)
    assert set(executor.catalog.items) == {"witaj", "powitaj"}


def test_project_cannot_change_network(project: Path) -> None:
    write(project / ".diy" / "config.toml", '[mcp_server]\nhost = "0.0.0.0"\n')
    with pytest.raises(ConfigError) as err:
        server_options(config.load_settings(project))
    assert "tylko w ~/.diy/config.toml" in (err.value.hint or "")


def test_untrusted_project_is_skipped(workspace: Path) -> None:
    write(workspace / ".diy" / "flows" / "witaj.yaml", FLOW_WITAJ)
    write(workspace / ".diy" / "tools" / "testowe.py", TOOLS)
    executor = make_executor(workspace)
    assert executor.catalog.items == {}
    assert executor.registry.untrusted


def test_name_collision_flow_wins(project: Path) -> None:
    write(
        project / ".diy" / "flows" / "powitaj.yaml",
        "name: powitaj\nsteps:\n  - id: a\n    tool: powitaj\n    with: {imie: x}\n",
    )
    executor = make_executor(project)
    assert executor.catalog.items["powitaj"].kind == "flow"
    assert any("ta samą nazwę" in n or "tę samą nazwę" in n for n in executor.catalog.notes)


# --- protokół MCP (in-memory) ---


def test_list_and_call_flow_with_progress(project: Path, isolated_env: Path) -> None:
    executor = make_executor(project)
    progress: list[tuple[float, str | None]] = []

    async def scenario(session: Any) -> Any:
        tools = await session.list_tools()
        names = {t.name for t in tools.tools}

        async def on_progress(value: float, total: float | None, message: str | None) -> None:
            progress.append((value, message))

        result = await session.call_tool(
            "witaj", {"imie": "Ala", "razy": 2}, progress_callback=on_progress
        )
        return names, tools, result

    names, tools, result = run_client(executor, scenario)
    assert "witaj" in names and "ukryty" not in names
    skasuj = next(t for t in tools.tools if t.name == "skasuj")
    assert skasuj.annotations.destructiveHint is True
    assert not result.isError
    assert result.content[0].text == "Cześć, Ala x2"
    assert result.structuredContent["status"] == "ok"
    # Log przebiegu (F-63).
    log = Path(result.structuredContent["log"]) / "run.json"
    data = json.loads(log.read_text(encoding="utf-8"))
    assert data["inputs"] == {"imie": "Ala", "razy": 2}
    # Postęp rośnie z każdym powiadomieniem (F-65).
    values = [v for v, _ in progress]
    assert values == sorted(values) and len(set(values)) == len(values)
    assert any("Krok a" in (m or "") for _, m in progress)


def test_call_tool_logs_run(project: Path) -> None:
    executor = make_executor(project)

    async def scenario(session: Any) -> Any:
        return await session.call_tool("skasuj", {"nazwa": "plik.txt"})

    result = run_client(executor, scenario)
    # Klient zatwierdza wywołanie narzędzia (F-64), serwer już nie pyta.
    assert not result.isError
    assert result.content[0].text == "skasowano plik.txt"
    data = json.loads((Path(result.structuredContent["log"]) / "run.json").read_text("utf-8"))
    assert data["kind"] == "tool"
    assert data["steps"][0]["input"] == {"nazwa": "plik.txt"}


def test_invalid_arguments(project: Path) -> None:
    executor = make_executor(project)

    async def scenario(session: Any) -> Any:
        await session.list_tools()
        return await session.call_tool("witaj", {"razy": 1})

    result = run_client(executor, scenario)
    assert result.isError
    assert "imie" in result.content[0].text


def test_approval_without_elicitation_gives_code_4(project: Path) -> None:
    executor = make_executor(project)

    async def scenario(session: Any) -> Any:
        return await session.call_tool("kasuj", {"nazwa": "a"})

    result = run_client(executor, scenario)
    assert result.isError
    assert result.structuredContent["exit_code"] == 4
    assert "approve: [skasuj]" in result.content[0].text


@pytest.mark.parametrize(("accept", "ok"), [(True, True), (False, False)])
def test_approval_by_elicitation(project: Path, accept: bool, ok: bool) -> None:
    from mcp import types

    executor = make_executor(project)
    asked: list[str] = []

    async def elicit(context: Any, params: Any) -> Any:
        asked.append(params.message)
        if accept:
            return types.ElicitResult(action="accept", content={"zgoda": True})
        return types.ElicitResult(action="decline")

    async def scenario(session: Any) -> Any:
        return await session.call_tool("kasuj", {"nazwa": "a"})

    result = run_client(executor, scenario, elicit)
    assert asked and "skasuj" in asked[0]
    assert result.isError is (not ok)
    if ok:
        assert result.content[0].text == "skasowano a"
    else:
        assert result.structuredContent["exit_code"] == 4
    log = json.loads((Path(result.structuredContent["log"]) / "run.json").read_text("utf-8"))
    key = "approved_by_user" if ok else "declined_by_user"
    assert log["steps"][0][key] == ["skasuj"]


def test_agent_step_approval_by_elicitation(project: Path) -> None:
    from mcp import types

    model = fake_model(
        tool_call("write_file", file_path="/wynik.txt", content="dane"),
        "Zapisano.",
    )
    executor = make_executor(project, model=model)

    async def elicit(context: Any, params: Any) -> Any:
        return types.ElicitResult(action="accept", content={"zgoda": True})

    async def scenario(session: Any) -> Any:
        return await session.call_tool("zapisz", {})

    result = run_client(executor, scenario, elicit)
    assert not result.isError, result.content[0].text
    assert result.content[0].text == "Zapisano."
    assert (project / "wynik.txt").read_text(encoding="utf-8") == "dane"


def test_ask_by_elicitation(project: Path) -> None:
    from mcp import types

    executor = make_executor(project)
    schemas: list[Any] = []

    async def elicit(context: Any, params: Any) -> Any:
        schemas.append(params.requestedSchema)
        return types.ElicitResult(action="accept", content={"odpowiedz": "zielony"})

    async def scenario(session: Any) -> Any:
        return await session.call_tool("pytaj", {})

    result = run_client(executor, scenario, elicit)
    assert result.content[0].text == "wybrano zielony"
    assert schemas[0]["properties"]["odpowiedz"]["enum"] == ["zielony", "niebieski"]


def test_ask_without_human_in_cli(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["run", "pytaj", "-C", str(project)])
    assert code == 4
    assert "nie ma kogo zapytać" in plain(capsys.readouterr().err)


# --- stdio (F-60) ---


def test_stdio_subprocess(project: Path, isolated_env: Path) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {**os.environ, "DIY_HOME": str(isolated_env), "PYTHONIOENCODING": "utf-8"}
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "diy_agent_toolkit", "mcp", "-C", str(project)],
        env=env,
    )

    async def go() -> Any:
        with open(os.devnull, "w") as errlog:
            async with (
                stdio_client(params, errlog=errlog) as (read, write_),
                ClientSession(read, write_) as session,
            ):
                await session.initialize()
                tools = await session.list_tools()
                result = await session.call_tool("witaj", {"imie": "Żaneta"})
                return tools, result

    tools, result = anyio.run(go)
    assert "witaj" in {t.name for t in tools.tools}
    assert result.content[0].text == "Cześć, Żaneta x1"


# --- HTTP + HTTPS + token (F-67) ---


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def https_server(project: Path) -> Iterator[tuple[str, str, Path]]:
    import uvicorn

    files = tls.ensure_certs()
    token, _ = tls.ensure_token()
    options = ServerOptions(port=_free_port())
    app = http_app(build_server(make_executor(project)), options, token)
    mcp_server._quiet_disconnect_logs()
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=options.port,
            ssl_certfile=str(files.cert),
            ssl_keyfile=str(files.key),
            log_level="error",
            lifespan="on",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert files.ca is not None
    yield f"https://localhost:{options.port}/mcp", token, files.ca
    server.should_exit = True
    thread.join(5)


def test_http_requires_token_and_https(https_server: tuple[str, str, Path]) -> None:
    import httpx

    url, token, ca = https_server
    context = ssl.create_default_context(cafile=str(ca))
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    with httpx.Client(verify=context) as client:
        assert client.post(url, json=body).status_code == 401
        bad = client.post(url, json=body, headers={"Authorization": "Bearer zly"})
        assert bad.status_code == 401
    # Bez zaufania do CA połączenie jest odrzucane.
    with (
        httpx.Client(verify=ssl.create_default_context()) as client,
        pytest.raises(httpx.ConnectError),
    ):
        client.post(url, json=body, headers={"Authorization": f"Bearer {token}"})


def test_http_mcp_session(https_server: tuple[str, str, Path]) -> None:
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    url, token, ca = https_server
    context = ssl.create_default_context(cafile=str(ca))

    async def go() -> Any:
        client = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {token}"}, verify=context, timeout=30
        )
        async with (
            client,
            streamable_http_client(url, http_client=client) as (read, write_, _),
            ClientSession(read, write_) as session,
        ):
            await session.initialize()
            tools = await session.list_tools()
            result = await session.call_tool("witaj", {"imie": "Ola"})
            return tools, result

    tools, result = anyio.run(go)
    assert "witaj" in {t.name for t in tools.tools}
    assert result.content[0].text == "Cześć, Ola x1"


# --- certyfikat i token ---


def test_certificate_covers_hosts_and_is_reused() -> None:
    files = tls.ensure_certs(["serwer.firma.local", "10.0.0.5"])
    cert = tls.load_cert(files.cert)
    hosts = tls.cert_hosts(cert)
    assert {"localhost", "127.0.0.1", "serwer.firma.local", "10.0.0.5"} <= set(hosts)
    again = tls.ensure_certs(["serwer.firma.local"])
    assert not again.created
    other = tls.ensure_certs(["nowa.nazwa"])
    assert other.created
    # Klucza CA nie ma na dysku.
    assert sorted(p.name for p in files.cert.parent.iterdir()) == [
        "ca.pem",
        "server-key.pem",
        "server.pem",
    ]
    context = ssl.create_default_context(cafile=str(files.ca))
    assert context.cert_store_stats()["x509_ca"] == 1


def test_certificate_with_long_hostname(monkeypatch: pytest.MonkeyPatch) -> None:
    # Runner macOS w CI ma nazwę dłuższą niż limit 64 znaków Common Name.
    long_name = "lvl04-dm357-5be07c84-0d2a-450d-a149-b9170ce9d2ac-7AC1BAB40B0B.local"
    monkeypatch.setattr(tls.socket, "gethostname", lambda: long_name)
    files = tls.ensure_certs()
    assert long_name.lower() in tls.cert_hosts(tls.load_cert(files.cert))
    assert files.ca is not None
    from cryptography.x509.oid import NameOID

    ca = tls.load_cert(files.ca)
    common_name = str(ca.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value)
    assert len(common_name.encode()) <= 64
    assert common_name.startswith("DIY Agent Toolkit local CA (lvl04")


def test_user_cert_requires_key(tmp_path: Path) -> None:
    files = tls.generate([], tmp_path / "c")
    with pytest.raises(ConfigError):
        tls.user_cert(files.cert, None)
    assert tls.user_cert(files.cert, files.key).key == files.key


def test_token_saved_in_env(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(tls.TOKEN_ENV, raising=False)
    token, created = tls.ensure_token()
    assert created and len(token) >= 40
    monkeypatch.delenv(tls.TOKEN_ENV, raising=False)
    assert tls.get_token() == token
    assert tls.TOKEN_ENV in (isolated_env / ".env").read_text(encoding="utf-8")
    assert tls.token_matches(token, f"Bearer {token}")
    assert not tls.token_matches(token, f"Basic {token}")
    assert not tls.token_matches(token, None)


# --- CLI ---


def test_cli_list(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["mcp", "list", "-C", str(project)]) == 0
    out = plain(capsys.readouterr().out)
    assert "witaj" in out and "przepływ" in out and "Ukryte:" in out


def test_cli_config_clients(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["mcp", "config", "claude-desktop", "-C", str(project)]) == 0
    data = json.loads(capsys.readouterr().out)
    server = data["mcpServers"]["diy"]
    assert server["args"][-3:] == ["mcp", "-C", str(project)]

    assert main(["mcp", "config", "vscode", "--http", "-C", str(project)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["servers"]["diy"]["type"] == "http"
    assert data["servers"]["diy"]["url"] == "https://127.0.0.1:8765/mcp"
    assert "${input:" in data["servers"]["diy"]["headers"]["Authorization"]
    assert data["inputs"][0]["password"] is True

    assert main(["mcp", "config", "cursor", "--http", "-C", str(project)]) == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["mcpServers"]["diy"]["headers"]["Authorization"] == f"Bearer {tls.get_token()}"
    assert "zawiera token" in plain(captured.err)

    assert main(["mcp", "config", "claude-desktop", "--http", "-C", str(project)]) == 2
    assert main(["mcp", "config", "nieznany", "-C", str(project)]) == 2


def test_cli_http_options_need_http(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["mcp", "--port", "9000", "-C", str(project)]) == 2
    assert "--http" in plain(capsys.readouterr().err)


def test_disconnect_log_is_quiet() -> None:
    import logging

    import anyio as _anyio

    mcp_server._quiet_disconnect_logs()
    logger = logging.getLogger("mcp.server.streamable_http")
    try:
        raise _anyio.ClosedResourceError
    except _anyio.ClosedResourceError:
        record = logger.makeRecord(logger.name, logging.ERROR, "x", 1, "e", (), sys.exc_info())
    assert not logger.filter(record)
    other = logger.makeRecord(logger.name, logging.ERROR, "x", 1, "inny", (), None)
    assert logger.filter(other)
