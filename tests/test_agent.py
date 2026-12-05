"""Fabryka agentów i wykonanie zadania na atrapie modelu."""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage

from conftest import fake_model, tool_call
from diy_agent_toolkit.core.factory import AgentOptions, build_agent
from diy_agent_toolkit.core.runner import RunResult, ToolCall, run_task


def _tool_outputs(agent_state: dict[str, object]) -> list[str]:
    messages = agent_state["messages"]
    assert isinstance(messages, list)
    return [str(m.content) for m in messages if isinstance(m, ToolMessage)]


def test_agent_writes_inside_workspace(workspace: Path) -> None:
    model = fake_model(
        tool_call("write_file", file_path="/wynik.txt", content="cześć"),
        "Zapisałem plik.",
    )
    agent = build_agent(model, AgentOptions(workspace=workspace))
    seen: list[ToolCall] = []
    result = run_task(agent, "zapisz plik", on_step=seen.append)
    assert (workspace / "wynik.txt").read_text(encoding="utf-8") == "cześć"
    assert result.output == "Zapisałem plik."
    assert [c.name for c in result.tool_calls] == ["write_file"]
    assert seen == result.tool_calls


def test_agent_cannot_escape_workspace_or_read_env(workspace: Path) -> None:
    (workspace / ".env").write_text("OPENAI_API_KEY=sk-tajny\n", encoding="utf-8")
    model = fake_model(
        tool_call("read_file", "c1", file_path="/.env"),
        tool_call("read_file", "c2", file_path="/../poza.txt"),
        tool_call("grep", "c3", pattern="sk-tajny"),
        tool_call("ls", "c4", path="/"),
        "koniec",
    )
    agent = build_agent(model, AgentOptions(workspace=workspace))
    state = agent.invoke({"messages": [{"role": "user", "content": "x"}]})
    outputs = _tool_outputs(state)
    assert "permission denied" in outputs[0]
    assert "not allowed" in outputs[1]
    assert "sk-tajny" not in "".join(outputs)
    assert ".env" not in outputs[3]


def test_read_only_blocks_writes(workspace: Path) -> None:
    model = fake_model(tool_call("write_file", file_path="/x.txt", content="x"), "nie wyszło")
    agent = build_agent(model, AgentOptions(workspace=workspace, read_only=True))
    state = agent.invoke({"messages": [{"role": "user", "content": "x"}]})
    assert "permission denied" in _tool_outputs(state)[0]
    assert not (workspace / "x.txt").exists()


def test_agents_md_is_loaded_as_memory(workspace: Path) -> None:
    (workspace / "AGENTS.md").write_text("Zasada projektu: ZAWSZE-PO-POLSKU", encoding="utf-8")
    model = fake_model("ok")
    agent = build_agent(model, AgentOptions(workspace=workspace))
    run_task(agent, "hej")
    system = str(model.prompts[0][0].content)
    assert "ZAWSZE-PO-POLSKU" in system
    assert "DIY Agent Toolkit" in system


def test_no_memory_without_agents_md(workspace: Path) -> None:
    model = fake_model("ok")
    run_task(build_agent(model, AgentOptions(workspace=workspace)), "hej")
    assert "AGENTS.md" not in str(model.prompts[0][0].content)


def test_run_result_usage_and_todos(workspace: Path) -> None:
    final = AIMessage(
        content="gotowe",
        usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
    )
    model = fake_model(
        tool_call("write_todos", todos=[{"content": "krok 1", "status": "in_progress"}]),
        final,
    )
    agent = build_agent(model, AgentOptions(workspace=workspace))
    result = run_task(agent, "zaplanuj")
    assert result.usage == {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
    assert result.todos and result.todos[0]["content"] == "krok 1"
    data = result.to_dict()
    assert data["output"] == "gotowe"
    assert data["tool_calls"][0]["name"] == "write_todos"


def test_tool_call_preview_truncates() -> None:
    call = ToolCall(name="write_file", args={"content": "a" * 200, "file_path": "/x"})
    text = call.preview()
    assert text.startswith("write_file(content='aaa")
    assert "…" in text
    assert "file_path='/x'" in text
    assert RunResult(output="").to_dict()["tool_calls"] == []
