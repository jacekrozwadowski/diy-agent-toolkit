"""Dziennik wywołań narzędzi (F-42) i ``diy tools log``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import fake_model, plain, tool_call
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import toollog
from diy_agent_toolkit.core.config import Profile, Settings
from diy_agent_toolkit.core.factory import AgentOptions, build_agent
from diy_agent_toolkit.core.runner import run_task
from diy_agent_toolkit.core.security import SecuritySettings
from diy_agent_toolkit.core.session import ChatSession
from diy_agent_toolkit.core.threads import ThreadStore


def test_agent_calls_are_logged(workspace: Path, isolated_env: Path) -> None:
    model = fake_model(
        tool_call("write_file", "c1", file_path="/a.txt", content="x" * 2000),
        tool_call("read_file", "c2", file_path="/nie-ma.txt"),
        "koniec",
    )
    agent = build_agent(model, AgentOptions(workspace=workspace, log_source="run"))
    run_task(agent, "x")
    entries = toollog.read_entries()
    assert [e["tool"] for e in entries] == ["write_file", "read_file"]
    first = entries[0]
    assert first["source"] == "run" and first["status"] == "ok"
    assert first["agent"] == "diy"
    assert first["workspace"] == str(workspace.resolve())
    assert len(first["args"]["content"]) < 600  # długi tekst skrócony
    assert "ms" in first and "ts" in first
    assert toollog.log_path().parent == isolated_env / "logs"


def test_log_disabled(workspace: Path) -> None:
    model = fake_model(tool_call("ls", path="/"), "koniec")
    options = AgentOptions(workspace=workspace, security=SecuritySettings(tool_log=False))
    run_task(build_agent(model, options), "x")
    assert toollog.read_entries() == []


def test_secret_args_are_masked() -> None:
    toollog.write_entry(
        source="test",
        tool="wyslij",
        args={"api_key": "sk-tajny", "dane": {"password": "h"}, "tekst": "jawny"},
        status="ok",
    )
    raw = toollog.log_path().read_text(encoding="utf-8")
    assert "sk-tajny" not in raw and '"h"' not in raw
    entry = toollog.read_entries()[0]
    assert entry["args"] == {"api_key": "***", "dane": {"password": "***"}, "tekst": "jawny"}


def test_logged_call_records_errors() -> None:
    def boom() -> Any:
        raise ValueError("zepsute")

    with pytest.raises(ValueError):
        toollog.logged_call(boom, enabled=True, source="flow", tool="t", args={})
    assert toollog.logged_call(lambda: 42, enabled=True, source="flow", tool="t", args={}) == 42
    assert toollog.logged_call(lambda: 1, enabled=False, source="flow", tool="t", args={}) == 1
    entries = toollog.read_entries()
    assert [(e["status"], e.get("result")) for e in entries] == [("error", None), ("ok", "42")]
    assert "zepsute" in entries[0]["error"]


def test_chat_rejection_is_logged(workspace: Path) -> None:
    model = fake_model(tool_call("write_file", file_path="/a.txt", content="x"), "dobrze")
    profile = Profile(name="t", provider="openai-compatible", model="fake")
    with ThreadStore() as store:
        session = ChatSession(
            settings=Settings(default_profile="t", profiles={"t": profile}),
            profile=profile,
            workspace=workspace,
            store=store,
            model_factory=lambda _p: model,
        )
        result = session.send("zapisz", lambda e: None)
        session.resume({result.pending[0].interrupt_id: ["reject"]}, lambda e: None)
    entries = toollog.read_entries()
    assert [(e["tool"], e["status"], e["source"]) for e in entries] == [
        ("write_file", "rejected", "chat")
    ]
    assert entries[0]["thread"] == session.thread_id


def test_read_entries_spans_months(isolated_env: Path) -> None:
    logs = isolated_env / "logs"
    logs.mkdir(parents=True)
    (logs / "tools-2026-11.jsonl").write_text(
        json.dumps({"tool": "stary"}) + "\nzepsuta linia\n", encoding="utf-8"
    )
    (logs / "tools-2026-12.jsonl").write_text(json.dumps({"tool": "nowy"}) + "\n", encoding="utf-8")
    assert [e["tool"] for e in toollog.read_entries()] == ["stary", "nowy"]
    assert [e["tool"] for e in toollog.read_entries(1)] == ["nowy"]


def test_cli_tools_log(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["tools", "log"]) == 0
    assert "pusty" in capsys.readouterr().out
    toollog.write_entry(
        source="chat", tool="shell", args={"command": "git status"}, status="ok", ms=5
    )
    toollog.write_entry(
        source="run", tool="write_file", args={"file_path": "/a"}, status="rejected"
    )
    assert main(["tools", "log"]) == 0
    out = plain(capsys.readouterr().out)
    assert "shell" in out and "git status" in out and "odrzucone" in out and "5 ms" in out
    assert main(["tools", "log", "--tool", "shell", "--json"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["tool"] == "shell"
    assert main(["tools", "log", "-s", "rejected", "-n", "5"]) == 0
    assert "write_file" in capsys.readouterr().out
