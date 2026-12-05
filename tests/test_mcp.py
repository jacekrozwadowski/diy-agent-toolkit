"""Zewnętrzne serwery MCP jako narzędzia (F-12). Serwer testowy działa lokalnie przez stdio."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from diy_agent_toolkit.core import mcp
from diy_agent_toolkit.core import registry as reg
from diy_agent_toolkit.core.errors import ConfigError
from test_registry import write

pytest.importorskip("langchain_mcp_adapters")

SERVER = Path(__file__).parent / "data" / "mcp_server.py"


def toml_path(path: Path) -> str:
    # Ścieżki Windows w TOML: ukośniki zamiast odwrotnych.
    return path.as_posix()


def server_config(name: str = "test", extra: str = "") -> str:
    return (
        f"[mcp_servers.{name}]\n"
        f'command = "{toml_path(Path(sys.executable))}"\n'
        f'args = ["{toml_path(SERVER)}"]\n'
        "timeout = 120\n"
        f"{extra}"
    )


def test_server_from_dict_validation() -> None:
    ok = mcp.server_from_dict("srv", {"command": "x", "args": ["a"]}, None)
    assert ok.describe() == "x a" and ok.approve is True
    http = mcp.server_from_dict("web", {"url": "https://e/mcp", "approve": ["zapisz*"]}, None)
    assert http.transport == "http"
    assert http.needs_approval("zapisz_plik") and not http.needs_approval("czytaj")
    bad = [
        ("a__b", {"command": "x"}, "nazwa"),
        ("s", {}, "command"),
        ("s", {"command": "x", "url": "u"}, "command"),
        ("s", {"command": "x", "nieznane": 1}, "nieznane"),
        ("s", {"url": "u", "transport": "ws"}, "transport"),
        ("s", {"command": "x", "args": "a"}, "args"),
        ("s", {"command": "x", "timeout": 0}, "timeout"),
    ]
    for name, data, fragment in bad:
        with pytest.raises(ConfigError, match=fragment):
            mcp.server_from_dict(name, data, None)


def test_expand_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DIY_TEST_TOKEN", "abc")
    assert mcp.expand_vars("Bearer ${DIY_TEST_TOKEN}") == "Bearer abc"
    with pytest.raises(ConfigError, match="DIY_TEST_BRAK"):
        mcp.expand_vars("${DIY_TEST_BRAK}")


def test_http_connection_uses_headers_and_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    from diy_agent_toolkit.core.network import NetworkSettings

    monkeypatch.setenv("DIY_TEST_TOKEN", "abc")
    server = mcp.server_from_dict(
        "web",
        {"url": "https://e/mcp", "headers": {"Authorization": "Bearer ${DIY_TEST_TOKEN}"}},
        None,
    )
    conn = mcp.connection(server, NetworkSettings(proxy="http://proxy:8080"))
    assert conn["transport"] == "streamable_http"
    assert conn["headers"] == {"Authorization": "Bearer abc"}
    client = conn["httpx_client_factory"](headers={"X": "1"})
    assert client.headers["X"] == "1"
    assert "httpx_client_factory" not in mcp.connection(server, NetworkSettings())


def test_stdio_server_tools_in_registry(
    workspace: Path,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DIY_TEST_SEKRET", "tajne")
    write(
        isolated_env / "config.toml",
        server_config(extra='env = { TEST_SEKRET = "${DIY_TEST_SEKRET}" }\napprove = ["sekret"]\n')
        + server_config("wylaczony", "enabled = false\n"),
    )
    r = reg.load_registry(workspace)
    assert r.problems == []
    assert sorted(r.tools) == ["test__dodaj", "test__sekret"]
    assert r.invoke("test__dodaj", {"a": 2, "b": 3}) == "5"
    assert r.invoke("test__sekret", {}) == "tajne"
    # Komunikaty serwera trafiają do logu, nie na ekran.
    assert mcp.log_path().is_file()
    assert "Processing request" not in capfd.readouterr().err
    assert r.tools["test__sekret"].risky and not r.tools["test__dodaj"].risky
    assert r.tools["test__dodaj"].scope == "mcp:test"
    assert set(r.tools["test__dodaj"].args_schema()["properties"]) == {"a", "b"}


def test_broken_server_is_warning(workspace: Path, isolated_env: Path) -> None:
    write(
        isolated_env / "config.toml",
        '[mcp_servers.zly]\ncommand = "diy-nie-ma-takiego-programu"\ntimeout = 60\n',
    )
    r = reg.load_registry(workspace)
    assert r.tools == {}
    assert len(r.problems) == 1 and "zly" in r.problems[0]


def test_project_servers_need_trust(workspace: Path) -> None:
    write(workspace / ".diy" / "config.toml", server_config("projektowy"))
    assert reg.needs_trust(workspace)
    r = reg.load_registry(workspace, with_mcp=False)
    assert r.untrusted and r.mcp_servers == {}
    reg.trust(workspace)
    r = reg.load_registry(workspace, with_mcp=False)
    assert list(r.mcp_servers) == ["projektowy"]


def test_missing_adapters_package_is_friendly(
    workspace: Path, isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(isolated_env / "config.toml", '[mcp_servers.a]\ncommand = "x"\n')
    monkeypatch.setitem(sys.modules, "langchain_mcp_adapters", None)
    r = reg.load_registry(workspace)
    assert any("langchain-mcp-adapters" in p for p in r.problems)
    assert any("diy-agent-toolkit[mcp]" in p for p in r.problems)


def test_run_sync_inside_running_loop() -> None:
    import asyncio

    async def value() -> int:
        return 7

    async def outer() -> int:
        return mcp.run_sync(value())

    assert asyncio.run(outer()) == 7
