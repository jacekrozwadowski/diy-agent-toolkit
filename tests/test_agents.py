"""Agent z rejestru: własne narzędzia, skille, podagenci, prompt i zatwierdzanie (F-13, F-04)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from langchain_core.messages import ToolMessage

from conftest import fake_model, tool_call
from diy_agent_toolkit.core import registry as reg
from diy_agent_toolkit.core.builder import pick_profile, resolve
from diy_agent_toolkit.core.config import Profile, Settings, load_settings
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.core.factory import build_agent
from diy_agent_toolkit.core.runner import run_task
from diy_agent_toolkit.core.session import ChatSession, Event, ToolFinished
from diy_agent_toolkit.core.threads import ThreadStore
from test_registry import skill, write

TOOLS = '''
from diy_agent_toolkit import tool


@tool
def mnoz(a: int, b: int) -> int:
    """Mnoży dwie liczby."""
    return a * b


@tool(risky=True)
def wyslij(tresc: str) -> str:
    """Udaje wysłanie wiadomości."""
    return "wysłano: " + tresc
'''


@pytest.fixture
def project(workspace: Path) -> Path:
    write(workspace / ".diy" / "tools" / "liczby.py", TOOLS)
    skill(workspace / ".diy" / "skills", "raport", "Pisanie raportu tygodniowego.")
    skill(workspace / ".diy" / "skills", "faktura", "Wystawianie faktur.")
    reg.trust(workspace)
    return workspace


@pytest.fixture
def store(isolated_env: Path) -> Iterator[ThreadStore]:
    with ThreadStore() as s:
        yield s


def options_for(workspace: Path, name: str = "default", **kwargs: object):  # type: ignore[no-untyped-def]
    registry = reg.load_registry(workspace)
    resolved = resolve(registry, name)
    return resolved, resolved.options(
        workspace, settings=load_settings(workspace), model_factory=lambda p: None, **kwargs
    )


def system_text(model: object) -> str:
    prompts = model.prompts  # type: ignore[attr-defined]
    return str(prompts[0][0].content)


def test_default_agent_uses_custom_tool_and_sees_skills(project: Path) -> None:
    _, options = options_for(project)
    model = fake_model(tool_call("mnoz", a=6, b=7), "Wynik to 42.")
    agent = build_agent(model, options)
    result = run_task(agent, "Ile to 6 razy 7?")
    assert result.output == "Wynik to 42."
    assert result.tool_calls[0].name == "mnoz"
    prompt = system_text(model)
    assert "raport" in prompt and "Pisanie raportu tygodniowego." in prompt
    assert "/.diy-skills/main/project/raport/SKILL.md" in prompt


def test_tool_result_reaches_model(project: Path) -> None:
    _, options = options_for(project)
    model = fake_model(tool_call("mnoz", a=2, b=3), "ok")
    run_task(build_agent(model, options), "policz")
    second = model.prompts[1]
    results = [m for m in second if isinstance(m, ToolMessage)]
    assert results and results[-1].content == "6"


def test_agent_file_limits_tools_skills_and_adds_prompt(project: Path) -> None:
    write(
        project / ".diy" / "agents" / "ksiegowy.toml",
        'description = "Faktury"\nprompt = "Zawsze podawaj kwoty brutto."\n'
        'tools = ["mnoz"]\nskills = ["faktura"]\n',
    )
    resolved, options = options_for(project, "ksiegowy")
    assert [t.name for t in resolved.tools] == ["mnoz"]
    assert options.name == "ksiegowy"
    model = fake_model("Gotowe.")
    run_task(build_agent(model, options), "zadanie")
    prompt = system_text(model)
    assert "Zawsze podawaj kwoty brutto." in prompt
    assert "Wystawianie faktur." in prompt
    assert "Pisanie raportu" not in prompt
    # Agent widzi skill przez read_file, ale nie może go zmienić.
    model = fake_model(
        tool_call("write_file", file_path="/.diy-skills/main/project/faktura/x.md", content="x"),
        "ok",
    )
    run_task(build_agent(model, options), "zapisz")
    assert not (project / ".diy" / "skills" / "faktura" / "x.md").exists()


def test_read_skill_file_through_backend(project: Path) -> None:
    _, options = options_for(project)
    model = fake_model(
        tool_call("read_file", file_path="/.diy-skills/main/project/raport/SKILL.md"), "ok"
    )
    run_task(build_agent(model, options), "czytaj")
    results = [m for m in model.prompts[1] if isinstance(m, ToolMessage)]
    assert "name: raport" in str(results[-1].content)


def test_subagent_gets_its_tools(project: Path) -> None:
    write(
        project / ".diy" / "agents" / "szef.toml",
        'description = "Szef"\ntools = []\nsubagents = ["rachmistrz"]\n',
    )
    write(
        project / ".diy" / "agents" / "rachmistrz.toml",
        'description = "Liczy"\ntools = ["mnoz"]\nskills = ["raport"]\n',
    )
    resolved, options = options_for(project, "szef")
    assert resolved.tools == ()
    sub = options.subagents[0]
    assert sub.name == "rachmistrz" and [t.name for t in sub.tools] == ["mnoz"]
    model = fake_model(
        tool_call("task", description="Policz 2*21", subagent_type="rachmistrz"),
        tool_call("mnoz", a=2, b=21),
        "42",
        "Podagent policzył: 42",
    )
    result = run_task(build_agent(model, options), "policz przez podagenta")
    assert result.output == "Podagent policzył: 42"


def test_unknown_subagent_or_tool_is_config_error(project: Path) -> None:
    write(project / ".diy" / "agents" / "a.toml", 'subagents = ["nie-ma"]\n')
    write(project / ".diy" / "agents" / "b.toml", 'tools = ["nie_ma"]\n')
    registry = reg.load_registry(project)
    with pytest.raises(ConfigError, match="podagenta"):
        resolve(registry, "a")
    with pytest.raises(ConfigError, match="Nie ma narzędzia"):
        resolve(registry, "b")


def test_approval_list_includes_risky_and_configured(project: Path) -> None:
    write(project / ".diy" / "agents" / "a.toml", 'approve = ["mnoz"]\n')
    _, options = options_for(project, "a", approval=True)
    assert {"write_file", "wyslij", "mnoz"} <= set(options.approval_tools)
    _, batch = options_for(project, "a")
    assert batch.approval_tools == ()


def test_pick_profile_order(isolated_env: Path) -> None:
    write(
        isolated_env / "config.toml",
        '[profiles.lokalny]\nprovider = "openai-compatible"\nbase_url = "http://x/v1"\n'
        'model = "m1"\n',
    )
    settings = load_settings(None)
    registry = reg.Registry(workspace=None)
    agent = registry.agent("default")
    assert pick_profile(settings, agent).name == "openai"
    from dataclasses import replace

    agent = replace(agent, profile="lokalny", model="m2")
    assert pick_profile(settings, agent).model == "m2"
    assert pick_profile(settings, agent, "lokalny").model == "m1"
    assert pick_profile(settings, agent, None, "m3").model == "m3"


def test_chat_session_asks_before_risky_tool(project: Path, store: ThreadStore) -> None:
    profile = Profile(name="test", provider="openai-compatible", model="fake")
    model = fake_model(tool_call("wyslij", tresc="hej"), "Wysłane.")
    session = ChatSession(
        settings=Settings(default_profile="test", profiles={"test": profile}),
        profile=profile,
        workspace=project,
        store=store,
        model_factory=lambda _p: model,
        registry=reg.load_registry(project),
    )
    assert {"mnoz", "wyslij"} <= set(session.tool_names())
    events: list[Event] = []
    result = session.send("wyślij hej", events.append)
    assert [r.name for r in result.pending] == ["wyslij"]
    assert result.pending[0].summary() == "wyslij(tresc='hej')"
    result = session.resume({result.pending[0].interrupt_id: ["approve"]}, events.append)
    assert result.done
    finished = [e for e in events if isinstance(e, ToolFinished)]
    assert finished and "wysłano: hej" in finished[0].preview()


def test_default_prompt_tells_agent_about_files_and_images(project: Path) -> None:
    _, options = options_for(project)
    model = fake_model("ok")
    run_task(build_agent(model, options), "odczytaj plik dane/ocr.png")
    prompt = system_text(model)
    assert "/dane/ocr.png" in prompt and "obrazy" in prompt
    assert "nie odpowiadaj, że nie masz" in prompt
