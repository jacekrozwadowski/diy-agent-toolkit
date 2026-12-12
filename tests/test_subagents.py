"""Zagnieżdżeni podagenci (F-19), uprawnienia podagenta (F-23) i izolacja skilli (F-43)."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from langchain_core.messages import ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from conftest import fake_model, tool_call
from diy_agent_toolkit.core import doctor
from diy_agent_toolkit.core import registry as reg
from diy_agent_toolkit.core.builder import iter_levels, resolve, tree_lines
from diy_agent_toolkit.core.config import load_settings
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.core.factory import build_agent, fs_backend
from diy_agent_toolkit.core.runner import run_task
from diy_agent_toolkit.core.security import SkillGuard
from diy_agent_toolkit.core.session import ChatSession, Event, ToolStarted, namespace_depth
from diy_agent_toolkit.core.threads import ThreadStore
from test_agents import TOOLS
from test_cli_tools import run
from test_registry import skill, write


def agent(workspace: Path, name: str, text: str) -> None:
    write(workspace / ".diy" / "agents" / f"{name}.toml", text)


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


def options_for(workspace: Path, name: str, **kwargs: object):  # type: ignore[no-untyped-def]
    registry = reg.load_registry(workspace)
    resolved = resolve(registry, name)
    return resolved, resolved.options(
        workspace, settings=load_settings(workspace), model_factory=lambda p: None, **kwargs
    )


def tool_results(model: object) -> list[str]:
    """Treść wyników narzędzi, które widział model (w kolejności wywołań)."""
    seen: list[str] = []
    for prompt in model.prompts:  # type: ignore[attr-defined]
        for message in prompt:
            if isinstance(message, ToolMessage) and str(message.content) not in seen:
                seen.append(str(message.content))
    return seen


# --- F-19: drzewo, cykle, głębokość ----------------------------------------------------


def test_nested_tree_is_resolved(project: Path) -> None:
    agent(project, "a", 'subagents = ["b"]\n')
    agent(project, "b", 'description = "Badacz"\nsubagents = ["c"]\n')
    agent(project, "c", 'description = "Czytelnik"\ntools = ["mnoz"]\n')
    resolved, options = options_for(project, "a")
    assert [(d, a.name) for d, a in resolved.walk()] == [(0, "a"), (1, "b"), (2, "c")]
    assert tree_lines(resolved) == ["  └ b  Badacz", "    └ c  Czytelnik"]
    levels = list(iter_levels(options))
    assert [lv.name for lv in levels] == ["a", "b", "c"]
    assert [lv.nested for lv in levels] == [False, True, True]
    assert [t.name for t in levels[2].tools] == ["mnoz"]


def test_cycle_is_config_error_with_path(project: Path) -> None:
    agent(project, "a", 'subagents = ["b"]\n')
    agent(project, "b", 'subagents = ["c"]\n')
    agent(project, "c", 'subagents = ["a"]\n')
    with pytest.raises(ConfigError, match="Cykl w podagentach: a → b → c → a"):
        resolve(reg.load_registry(project), "a")


def test_depth_limit_from_config(project: Path) -> None:
    agent(project, "a", 'subagents = ["b"]\n')
    agent(project, "b", 'subagents = ["c"]\n')
    agent(project, "c", "")
    resolve(reg.load_registry(project), "a")
    write(project / ".diy" / "config.toml", "[agents]\nmax_depth = 1\n")
    with pytest.raises(ConfigError, match=r"a → b → c \(2 poziomy, limit 1\)") as err:
        resolve(reg.load_registry(project), "a")
    assert "max_depth" in (err.value.hint or "")


def test_agents_section_is_validated(project: Path) -> None:
    write(project / ".diy" / "config.toml", "[agents]\nmax_depth = -1\n")
    with pytest.raises(ConfigError, match="max_depth"):
        load_settings(project)
    write(project / ".diy" / "config.toml", "[agents]\nglebokosc = 2\n")
    with pytest.raises(ConfigError, match="nieznane klucze"):
        load_settings(project)
    write(project / ".diy" / "config.toml", "[agents]\nmax_steps = 40\n")
    settings = load_settings(project)
    assert settings.agents.max_steps == 40 and settings.agents.max_depth == 3


def test_diamond_is_not_a_cycle(project: Path) -> None:
    agent(project, "a", 'subagents = ["b", "c"]\n')
    agent(project, "b", 'subagents = ["d"]\n')
    agent(project, "c", 'subagents = ["d"]\n')
    agent(project, "d", "")
    resolved = resolve(reg.load_registry(project), "a")
    assert [a.name for _, a in resolved.walk()] == ["a", "b", "d", "c", "d"]


def test_nested_subagents_run_and_return_result(project: Path) -> None:
    agent(project, "a", 'tools = []\nsubagents = ["b"]\n')
    agent(project, "b", 'description = "B"\ntools = []\nsubagents = ["c"]\n')
    agent(project, "c", 'description = "C"\ntools = ["mnoz"]\n')
    _, options = options_for(project, "a")
    model = fake_model(
        tool_call("task", "t1", description="Policz przez C", subagent_type="b"),
        tool_call("task", "t2", description="Policz 6*7", subagent_type="c"),
        tool_call("mnoz", "m1", a=6, b=7),
        "C: 42",
        "B: 42",
        "Wynik: 42",
    )
    result = run_task(build_agent(model, options), "policz")
    assert result.output == "Wynik: 42"
    assert "42" in tool_results(model)


def test_chat_approval_and_steps_on_every_level(project: Path, store: ThreadStore) -> None:
    agent(project, "a", 'tools = []\nsubagents = ["b"]\n')
    agent(project, "b", 'description = "B"\ntools = []\nsubagents = ["c"]\n')
    agent(project, "c", 'description = "C"\ntools = []\n')
    model = fake_model(
        tool_call("task", "t1", description="zrób", subagent_type="b"),
        tool_call("task", "t2", description="zapisz plik", subagent_type="c"),
        tool_call("write_file", "w1", file_path="/x.txt", content="hej"),
        "C gotowe",
        "B gotowe",
        "A gotowe",
    )
    settings = load_settings(project)
    session = ChatSession(
        settings=settings,
        profile=settings.profile(),
        workspace=project,
        store=store,
        model_factory=lambda p: model,
        registry=reg.load_registry(project),
        agent_name="a",
    )
    events: list[Event] = []
    result = session.send("start", events.append)
    assert [r.name for r in result.pending] == ["write_file"]
    assert not (project / "x.txt").exists()
    result = session.resume({result.pending[0].interrupt_id: ["approve"]}, events.append)
    assert result.done
    assert (project / "x.txt").read_text(encoding="utf-8") == "hej"
    started = [(e.call.name, e.depth) for e in events if isinstance(e, ToolStarted)]
    assert started == [("task", 0), ("task", 1), ("write_file", 2)]


def test_run_task_sees_nested_approval(project: Path) -> None:
    agent(project, "a", 'tools = []\nsubagents = ["b"]\n')
    agent(project, "b", 'description = "B"\ntools = ["wyslij"]\n')
    _, options = options_for(project, "a", approval=True)
    model = fake_model(
        tool_call("task", "t1", description="wyślij", subagent_type="b"),
        tool_call("wyslij", "s1", tresc="hej"),
        "B wysłał",
        "A gotowe",
    )
    agent_graph = build_agent(model, options, checkpointer=InMemorySaver())
    result = run_task(agent_graph, "wyślij", thread_id="t")
    assert [c.name for c in result.pending] == ["wyslij"]


def test_namespace_depth() -> None:
    assert namespace_depth(()) == 0
    assert namespace_depth(("tools:1",)) == 1
    assert namespace_depth(("tools:1", "model:2", "tools:3")) == 2


def test_tools_list_and_doctor_show_tree_and_cycles(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    agent(project, "a", 'description = "Szef"\nsubagents = ["b"]\n')
    agent(project, "b", 'description = "Badacz"\nsubagents = ["c"]\n')
    agent(project, "c", 'description = "Czytelnik"\n')
    agent(project, "x", 'subagents = ["y"]\n')
    agent(project, "y", 'subagents = ["x"]\n')
    _, out, _ = run(capsys, "tools", "list", "--no-mcp")
    assert "└ b  Badacz" in out and "└ c  Czytelnik" in out
    assert "Cykl w podagentach: x → y → x" in out
    data = json.loads(run(capsys, "tools", "list", "--no-mcp", "--json")[1])
    a = next(item for item in data["agents"] if item["name"] == "a")
    assert a["subagents"] == [{"name": "b", "subagents": [{"name": "c", "subagents": []}]}]
    report = doctor.run(project, offline=True)
    details = [c.detail for c in report.checks]
    assert any("Cykl w podagentach: x → y → x" in d for d in details)
    assert any("podagenci na 2 poziomach" in d for d in details)


# --- F-23: uprawnienia z pliku podagenta -----------------------------------------------


def test_subagent_read_only_from_its_file(project: Path) -> None:
    agent(project, "a", 'tools = []\nsubagents = ["czytelnik"]\n')
    agent(project, "czytelnik", 'description = "Tylko czyta"\ntools = []\nread_only = true\n')
    _, options = options_for(project, "a")
    levels = list(iter_levels(options))
    assert [lv.read_only for lv in levels] == [False, True]
    model = fake_model(
        tool_call("task", "t1", description="zapisz", subagent_type="czytelnik"),
        tool_call("write_file", "w1", file_path="/x.txt", content="hej"),
        "nie mogę",
        "koniec",
    )
    run_task(build_agent(model, options), "zapisz")
    assert not (project / "x.txt").exists()


def test_parent_read_only_and_approvals_reach_subagents(project: Path) -> None:
    agent(project, "a", 'tools = []\nread_only = true\napprove = ["mnoz"]\nsubagents = ["b"]\n')
    agent(project, "b", 'tools = ["mnoz", "wyslij"]\napprove = ["kurs"]\n')
    _, options = options_for(project, "a", approval=True)
    top, sub = list(iter_levels(options))
    assert sub.read_only
    # Podagent: zgody z pliku (kurs), ryzykowne narzędzia (wyslij) i zgody rodzica (mnoz).
    assert {"mnoz", "wyslij", "kurs", "write_file"} <= set(sub.approval_tools)
    # Rodzic nie dostaje zgód podagenta: każdy poziom pyta o swoje.
    assert "wyslij" not in top.approval_tools and "kurs" not in top.approval_tools
    # Bez człowieka (diy run) nikt nie pyta na żadnym poziomie.
    _, batch = options_for(project, "a")
    assert all(not lv.approval_tools for lv in iter_levels(batch))


# --- F-43: izolacja skilli -------------------------------------------------------------


def test_guard_blocks_other_skills_and_folds_case(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    (root / "raport").mkdir(parents=True)
    (root / "faktura").mkdir()
    guard = SkillGuard.build([root], [root / "raport"], fold=True)
    assert not guard.blocks(root / "raport" / "SKILL.md")
    assert not guard.blocks(root)
    assert not guard.blocks(tmp_path / "dane.txt")
    assert guard.blocks(root / "faktura" / "SKILL.md")
    assert guard.blocks(root / "FAKTURA" / "SKILL.md")
    assert guard.blocks(root / "notatki.md")
    # Na Windows inna wielkość liter w ścieżce do własnego skilla nadal działa.
    assert not guard.blocks(Path(str(root).upper()) / "RAPORT" / "SKILL.md")


@pytest.mark.skipif(os.name == "nt", reason="symlinki na Windows wymagają uprawnień")
def test_guard_follows_symlinks(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    skill(root, "raport")
    skill(root, "faktura")
    (root / "raport" / "skrot.md").symlink_to(root / "faktura" / "SKILL.md")
    (tmp_path / "link").symlink_to(root / "faktura")
    guard = SkillGuard.build([root], [root / "raport"])
    assert guard.blocks(root / "raport" / "skrot.md")
    assert guard.blocks(tmp_path / "link" / "SKILL.md")


def project_backend(project: Path, allowed: list[str]):  # type: ignore[no-untyped-def]
    root = project / ".diy" / "skills"
    guard = SkillGuard.build([root], [root / n for n in allowed])
    return fs_backend(project.resolve(), guard)


def test_backend_filters_all_reads_in_workspace(project: Path) -> None:
    backend = project_backend(project, ["raport"])
    listing = backend.ls("/.diy/skills")
    assert [e["path"].rstrip("/").split("/")[-1] for e in listing.entries] == ["raport"]
    assert backend.read("/.diy/skills/raport/SKILL.md").error is None
    denied = backend.read("/.diy/skills/faktura/SKILL.md")
    assert denied.error and "skills" in denied.error
    assert backend.ls("/.diy/skills/faktura").error
    globbed = [m["path"] for m in backend.glob("**/SKILL.md", "/.diy/skills").matches]
    assert globbed == ["/.diy/skills/raport/SKILL.md"]
    grepped = {m["path"] for m in backend.grep("name:", "/.diy/skills").matches}
    assert grepped == {"/.diy/skills/raport/SKILL.md"}
    # Zapis do cudzego skilla też jest zablokowany.
    assert backend.write("/.diy/skills/faktura/x.md", "x").error
    assert not (project / ".diy" / "skills" / "faktura" / "x.md").exists()


def test_unrestricted_agent_sees_all_skills(project: Path) -> None:
    _, options = options_for(project, "default")
    assert options.skill_guard is None
    model = fake_model(tool_call("read_file", file_path="/.diy/skills/faktura/SKILL.md"), "ok")
    run_task(build_agent(model, options), "czytaj")
    assert any("name: faktura" in r for r in tool_results(model))


def test_agent_with_skills_field_cannot_read_other_skill(project: Path) -> None:
    agent(project, "ksiegowy", 'tools = []\nskills = ["faktura"]\n')
    _, options = options_for(project, "ksiegowy")
    model = fake_model(
        tool_call("read_file", "r1", file_path="/.diy/skills/raport/SKILL.md"),
        tool_call("read_file", "r2", file_path="/.diy-skills/main/project/raport/SKILL.md"),
        tool_call("read_file", "r3", file_path="/.diy-skills/main/project/faktura/SKILL.md"),
        "ok",
    )
    run_task(build_agent(model, options), "czytaj")
    results = tool_results(model)
    assert not any("name: raport" in r for r in results)
    assert any("name: faktura" in r for r in results)


def test_subagent_cannot_reach_parent_skill_routes(project: Path) -> None:
    agent(project, "a", 'tools = []\nskills = ["raport"]\nsubagents = ["b"]\n')
    agent(project, "b", 'description = "B"\ntools = []\nskills = ["faktura"]\n')
    _, options = options_for(project, "a")
    model = fake_model(
        tool_call("task", "t1", description="czytaj", subagent_type="b"),
        tool_call("read_file", "r1", file_path="/.diy-skills/main/project/raport/SKILL.md"),
        tool_call("read_file", "r2", file_path="/.diy/skills/raport/SKILL.md"),
        tool_call("read_file", "r3", file_path="/.diy-skills/b/project/faktura/SKILL.md"),
        "B przeczytał",
        "koniec",
    )
    run_task(build_agent(model, options), "czytaj")
    results = tool_results(model)
    assert not any("name: raport" in r for r in results)
    assert any("name: faktura" in r for r in results)


def test_read_pdf_respects_skill_guard(project: Path) -> None:
    from diy_agent_toolkit.core.factory import pdf_tool

    write(project / ".diy" / "skills" / "raport" / "wzor.pdf", "nie pdf")
    agent(project, "ksiegowy", 'tools = []\nskills = ["faktura"]\n')
    _, options = options_for(project, "ksiegowy")
    tool = pdf_tool(project.resolve(), options)
    assert "brak dostępu" in tool.invoke({"file_path": "/.diy/skills/raport/wzor.pdf"})


# --- przepływy: zgody na każdym poziomie ----------------------------------------------


@pytest.mark.parametrize("approve", [False, True])
def test_flow_approvals_reach_nested_subagent(project: Path, approve: bool) -> None:
    from diy_agent_toolkit.core.flow_runner import EXIT_APPROVAL
    from diy_agent_toolkit.core.flows import load_flow
    from test_flows import engine

    agent(project, "a", 'tools = []\nsubagents = ["b"]\n')
    agent(project, "b", 'description = "B"\ntools = []\nsubagents = ["c"]\n')
    agent(project, "c", 'description = "C"\ntools = []\n')
    model = fake_model(
        tool_call("task", "t1", description="zrób", subagent_type="b"),
        tool_call("task", "t2", description="zapisz", subagent_type="c"),
        tool_call("write_file", "w1", file_path="/a.txt", content="x"),
        "C gotowe",
        "B gotowe",
        "A gotowe",
    )
    head = "approve: [write_file]\n" if approve else ""
    path = write(
        project / "f.yaml",
        f"{head}steps:\n  - id: zapis\n    agent: a\n    prompt: Zapisz plik\n",
    )
    result = engine(project, reg.load_registry(project), model).run(load_flow(path))
    if approve:
        assert result.ok, result.error
        assert (project / "a.txt").read_text(encoding="utf-8") == "x"
    else:
        assert result.exit_code == EXIT_APPROVAL, result.error
        assert not (project / "a.txt").exists()


def test_step_lines_are_indented_by_level() -> None:
    from diy_agent_toolkit.core.runner import ToolCall
    from diy_agent_toolkit.core.session import subagent_preview
    from diy_agent_toolkit.tui.widgets import StepLine

    call = ToolCall("task", {"subagent_type": "badacz", "description": "Znajdź kursy"})
    assert subagent_preview(call) == "podagent badacz: Znajdź kursy"
    assert subagent_preview(ToolCall("ls", {})) is None
    line = StepLine("read_file /a.txt", depth=2)
    line._result = "ok"  # finish() wymaga działającej aplikacji Textual
    text = line._render_text().plain
    assert text.startswith("    ● read_file") and "\n      ⎿ ok" in text
