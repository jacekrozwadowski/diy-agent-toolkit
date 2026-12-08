"""Bezpieczeństwo (etap 4b): komendy powłoki (F-41), katalogi poza workspace (F-40)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import ToolMessage

from conftest import FakeToolModel, fake_model, tool_call
from diy_agent_toolkit.core import config
from diy_agent_toolkit.core.config import Profile, Settings
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.core.factory import AgentOptions, build_agent
from diy_agent_toolkit.core.runner import run_task
from diy_agent_toolkit.core.security import (
    SecuritySettings,
    ShellSettings,
    build_dirs,
    command_allowed,
    security_from_config,
    shell_env,
)
from diy_agent_toolkit.core.session import ChatSession
from diy_agent_toolkit.core.threads import ThreadStore

PY = f'"{sys.executable}"'


def _outputs(state: dict[str, Any]) -> list[str]:
    return [str(m.content) for m in state["messages"] if isinstance(m, ToolMessage)]


# --- lista dozwolonych komend ---


@pytest.mark.parametrize(
    ("command", "ok"),
    [
        ("git status", True),
        ("  git   status ", True),
        ("git status --short", False),
        ("git diff src/a.py", True),
        ("pytest -q tests", True),
        ("git status && del /s x", False),
        ("git status; rm -rf /", False),
        ("git diff | sh", False),
        ("git diff > plik.txt", False),
        ("git diff $(whoami)", False),
        ("git diff `whoami`", False),
        ("git diff\nrm x", False),
        ("rm -rf /", False),
        ("", False),
    ],
)
def test_command_allowed(command: str, ok: bool) -> None:
    assert command_allowed(command, ["git status", "git diff*", "pytest*"]) is ok


def test_command_allowed_empty_list() -> None:
    assert not command_allowed("git status", [])


# --- konfiguracja ---


def test_defaults() -> None:
    sec = security_from_config({})
    assert sec.shell.enabled is False
    assert sec.dirs == ()
    assert sec.tool_log is True


def test_user_config(tmp_path: Path) -> None:
    dane = tmp_path / "dane"
    dane.mkdir()
    wyniki = tmp_path / "wyniki"
    wyniki.mkdir()
    sec = security_from_config(
        {
            "shell": {"enabled": True, "allow": ["git status"], "timeout": 30},
            "access": {"read": [str(dane)], "write": str(wyniki)},
            "log": {"tools": False},
        }
    )
    assert sec.shell == ShellSettings(enabled=True, allow=("git status",), timeout=30)
    assert [(d.name, d.write) for d in sec.dirs] == [("dane", False), ("wyniki", True)]
    assert sec.dirs[0].mount == "/zewn/dane/"
    assert sec.tool_log is False


@pytest.mark.parametrize(
    ("data", "text"),
    [
        ({"shell": {"enable": True}}, "nieznane pola"),
        ({"shell": {"enabled": "tak"}}, "true albo false"),
        ({"shell": {"timeout": 0}}, "timeout"),
        ({"shell": {"allow": [1]}}, "listą napisów"),
        ({"access": {"read": ["/nie/ma/takiego/katalogu"]}}, "nie istnieje"),
        ({"log": {"tools": 1}}, "true albo false"),
        ({"shell": []}, "zły format"),
    ],
)
def test_user_config_errors(data: dict[str, Any], text: str) -> None:
    with pytest.raises(ConfigError, match=text):
        security_from_config(data)


def test_project_can_only_disable_shell() -> None:
    user = {"shell": {"enabled": True, "allow": ["git status"]}}
    sec = security_from_config(user, {"shell": {"enabled": False}})
    assert sec.shell.enabled is False
    with pytest.raises(ConfigError, match="tylko wyłączyć"):
        security_from_config(user, {"shell": {"enabled": True}})
    with pytest.raises(ConfigError, match="tylko wyłączyć"):
        security_from_config(user, {"shell": {"allow": ["*"]}})
    with pytest.raises(ConfigError, match=r"\[access\] działa tylko"):
        security_from_config(user, {"access": {"read": ["/"]}})
    with pytest.raises(ConfigError, match=r"\[log\] działa tylko"):
        security_from_config(user, {"log": {"tools": False}})


def test_load_settings_reads_security(isolated_env: Path, workspace: Path) -> None:
    isolated_env.mkdir(parents=True, exist_ok=True)
    (isolated_env / "config.toml").write_text(
        '[shell]\nenabled = true\nallow = ["git status"]\n', encoding="utf-8"
    )
    assert config.load_settings(workspace).security.shell.enabled is True
    (workspace / ".diy").mkdir()
    (workspace / ".diy" / "config.toml").write_text("[shell]\nenabled = false\n", encoding="utf-8")
    assert config.load_settings(workspace).security.shell.enabled is False


def test_mount_names_unique(tmp_path: Path) -> None:
    a = tmp_path / "a" / "dane"
    b = tmp_path / "b" / "dane"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    dirs = build_dirs([(str(a), False), (str(b), False), (str(a), True)])
    assert [(d.name, d.write) for d in dirs] == [("dane", True), ("dane-2", False)]


def test_cli_overrides(tmp_path: Path) -> None:
    sec = SecuritySettings().with_shell(True).with_dirs([str(tmp_path)], [])
    assert sec.shell.enabled
    assert sec.dirs[0].path == tmp_path.resolve()
    assert SecuritySettings(shell=ShellSettings(enabled=True)).with_shell(None).shell.enabled


def test_shell_env_hides_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-tajny")
    monkeypatch.setenv("DIY_PROXY_PASSWORD", "haslo")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp")
    monkeypatch.setenv("MOJA_ZMIENNA", "widoczna")
    env = shell_env()
    assert "OPENAI_API_KEY" not in env
    assert "DIY_PROXY_PASSWORD" not in env
    assert "GITHUB_TOKEN" not in env
    assert env["MOJA_ZMIENNA"] == "widoczna"
    assert "DIY_HOME" in env
    assert "PATH" in env or "Path" in env


# --- agent z powłoką ---


def _shell(*allow: str) -> SecuritySettings:
    return SecuritySettings(shell=ShellSettings(enabled=True, allow=allow))


def test_shell_disabled_by_default(workspace: Path) -> None:
    model = fake_model(tool_call("shell", command="echo ala"), "koniec")
    agent = build_agent(model, AgentOptions(workspace=workspace))
    state = agent.invoke({"messages": [{"role": "user", "content": "x"}]})
    assert "ala" not in _outputs(state)[0]


def test_batch_runs_only_allowed_commands(workspace: Path) -> None:
    model = fake_model(
        tool_call("shell", "c1", command="echo ala"),
        tool_call("shell", "c2", command="echo kot"),
        tool_call("shell", "c3", command="echo ala && echo kot"),
        "koniec",
    )
    options = AgentOptions(workspace=workspace, security=_shell("echo ala"))
    state = build_agent(model, options).invoke({"messages": [{"role": "user", "content": "x"}]})
    out = _outputs(state)
    assert "ala" in out[0] and "Odrzucono" not in out[0]
    assert "Odrzucono" in out[1] and "nie jest na liście" in out[1]
    assert "Odrzucono" in out[2]
    # Prompt mówi agentowi o powłoce i o liście dozwolonych.
    system = str(model.prompts[0][0].content)
    assert "narzędziem shell" in system and "echo ala" in system and "odrzucone" in system


def test_shell_runs_in_workspace_without_secrets(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-tajny")
    (workspace / "znacznik.txt").write_text("x", encoding="utf-8")
    code = "import os;print(os.environ.get('OPENAI_API_KEY','BRAK'), os.listdir('.'))"
    model = fake_model(tool_call("shell", command=f'{PY} -c "{code}"'), "koniec")
    options = AgentOptions(workspace=workspace, security=_shell(), shell_mode="all")
    state = build_agent(model, options).invoke({"messages": [{"role": "user", "content": "x"}]})
    out = _outputs(state)[0]
    assert "BRAK" in out and "sk-tajny" not in out
    assert "znacznik.txt" in out


@pytest.fixture
def store(isolated_env: Path) -> Any:
    with ThreadStore() as s:
        yield s


def _session(
    store: ThreadStore, workspace: Path, model: FakeToolModel, sec: SecuritySettings
) -> ChatSession:
    profile = Profile(name="test", provider="openai-compatible", model="fake")
    return ChatSession(
        settings=Settings(default_profile="test", profiles={"test": profile}, security=sec),
        profile=profile,
        workspace=workspace,
        store=store,
        model_factory=lambda _p: model,
    )


def test_chat_asks_for_commands_outside_allowlist(store: ThreadStore, workspace: Path) -> None:
    model = fake_model(
        tool_call("shell", "c1", command="echo ala"),
        tool_call("shell", "c2", command="echo kot"),
        tool_call("shell", "c3", command="echo ala && echo kot"),
        tool_call("shell", "c4", command="echo kot"),
        "koniec",
    )
    session = _session(store, workspace, model, _shell("echo ala"))
    assert "shell" in session.approval_tools
    # echo ala: z listy, bez pytania; echo kot: pytanie.
    result = session.send("x", lambda e: None)
    assert [r.args["command"] for r in result.pending] == ["echo kot"]
    result = session.resume({result.pending[0].interrupt_id: ["always"]}, lambda e: None)
    # Sklejona komenda zawsze pyta, mimo że zaczyna się od dozwolonej.
    assert [r.args["command"] for r in result.pending] == ["echo ala && echo kot"]
    result = session.resume({result.pending[0].interrupt_id: ["reject"]}, lambda e: None)
    # echo kot zatwierdzone „zawsze”: drugi raz bez pytania.
    assert result.done and not result.pending
    assert session.always_commands == {"echo kot"}
    assert "shell" not in session.always_allowed


def test_chat_without_shell_does_not_mark_execute(store: ThreadStore, workspace: Path) -> None:
    session = _session(store, workspace, fake_model("ok"), SecuritySettings())
    assert "shell" not in session.approval_tools
    assert "shell" not in session.tool_names()


# --- katalogi poza workspace ---


def test_extra_dirs(workspace: Path, tmp_path: Path) -> None:
    dane = tmp_path / "dane"
    dane.mkdir()
    (dane / "a.txt").write_text("tajne dane", encoding="utf-8")
    (dane / ".env").write_text("KEY=sk", encoding="utf-8")
    wyniki = tmp_path / "wyniki"
    wyniki.mkdir()
    sec = SecuritySettings(dirs=build_dirs([(str(dane), False), (str(wyniki), True)]))
    model = fake_model(
        tool_call("read_file", "c1", file_path="/zewn/dane/a.txt"),
        tool_call("write_file", "c2", file_path="/zewn/dane/b.txt", content="x"),
        tool_call("write_file", "c3", file_path="/zewn/wyniki/w.txt", content="wynik"),
        tool_call("read_file", "c4", file_path="/zewn/dane/.env"),
        tool_call("read_file", "c5", file_path="/zewn/dane/../../poza.txt"),
        "koniec",
    )
    options = AgentOptions(workspace=workspace, security=sec)
    agent = build_agent(model, options)
    result = run_task(agent, "x")
    assert result.output == "koniec"
    assert not (dane / "b.txt").exists()
    assert (wyniki / "w.txt").read_text(encoding="utf-8") == "wynik"
    state_out = [str(m.content) for m in model.prompts[-1] if isinstance(m, ToolMessage)]
    assert "tajne dane" in state_out[0]
    assert "permission denied" in state_out[1]
    assert "permission denied" in state_out[3]
    assert "sk" not in state_out[3].replace("ask", "")
    assert "not allowed" in state_out[4] or "Error" in state_out[4]
    system = str(model.prompts[0][0].content)
    assert "/zewn/dane/ (tylko odczyt)" in system
    assert "/zewn/wyniki/ (odczyt i zapis)" in system


# --- dekodowanie wyjścia komend (polskie znaki na Windows) ---


@pytest.mark.parametrize("encoding", ["utf-8", "cp852", "cp1250"])
def test_decode_output_polish(encoding: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from diy_agent_toolkit.core import security

    text = "Zażółć gęślą jaźń: działa"
    monkeypatch.setattr(security.os, "name", "nt")
    monkeypatch.setattr(security, "_windows_codepages", lambda: ["cp852", "cp1250"])
    decoded = security.decode_output(text.encode(encoding))
    if encoding == "cp1250":
        # cp1250 czytane jako cp852 daje inne litery, ale nigdy nie psuje UTF-8 ani OEM.
        assert decoded
    else:
        assert decoded == text


def test_shell_output_utf8_from_python(workspace: Path) -> None:
    code = "print('zadziałał żółw')"
    model = fake_model(tool_call("shell", command=f'{PY} -c "{code}"'), "koniec")
    options = AgentOptions(workspace=workspace, security=_shell(), shell_mode="all")
    state = build_agent(model, options).invoke({"messages": [{"role": "user", "content": "x"}]})
    assert "zadziałał żółw" in _outputs(state)[0]


def test_shell_timeout_and_exit_code(workspace: Path) -> None:
    model = fake_model(
        tool_call("shell", "c1", command=f'{PY} -c "import time; time.sleep(10)"', timeout=1),
        tool_call("shell", "c2", command=f'{PY} -c "raise SystemExit(3)"'),
        "koniec",
    )
    options = AgentOptions(workspace=workspace, security=_shell(), shell_mode="all")
    state = build_agent(model, options).invoke({"messages": [{"role": "user", "content": "x"}]})
    out = _outputs(state)
    assert "przerwano po 1 s" in out[0]
    assert "Kod wyjścia: 3" in out[1]
