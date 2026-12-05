"""Rejestr: narzędzia z tools/, skille, agenci TOML, zaufanie do katalogu (F-10..F-13, N-23)."""

from __future__ import annotations

from pathlib import Path

import pytest

from diy_agent_toolkit.core import registry as reg
from diy_agent_toolkit.core.agents import DEFAULT_AGENT
from diy_agent_toolkit.core.errors import ConfigError

TOOL = '''
from diy_agent_toolkit import tool
from langchain_core.tools import tool as lc_tool


@tool
def powitaj(imie: str) -> str:
    """Wita osobę."""
    return f"Cześć, {imie}!"


@tool(risky=True)
def skasuj(nazwa: str) -> str:
    """Udaje kasowanie."""
    return "skasowano " + nazwa


@lc_tool("zwykle", description="Narzędzie LangChain bez dodatków.")
def podwoj(x: int) -> int:
    return x * 2


def pomocnik() -> None:
    """Zwykła funkcja: nie jest narzędziem."""
'''


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def skill(root: Path, name: str, description: str = "Opis skilla.") -> Path:
    return write(
        root / name / "SKILL.md", f"---\nname: {name}\ndescription: {description}\n---\n# {name}\n"
    )


def test_discovers_tools_from_user_and_trusted_project(workspace: Path, isolated_env: Path) -> None:
    write(isolated_env / "tools" / "globalne.py", TOOL)
    write(
        workspace / ".diy" / "tools" / "projekt.py",
        "from langchain_core.tools import tool\n\n@tool\ndef powitaj(imie: str) -> str:\n"
        '    """Wersja projektu."""\n    return "projekt"\n',
    )
    write(workspace / ".diy" / "tools" / "test_projekt.py", "raise RuntimeError('nie wczytuj')")
    write(workspace / ".diy" / "tools" / "_wspolne.py", "raise RuntimeError('nie wczytuj')")

    r = reg.load_registry(workspace, trusted=True)
    assert sorted(r.tools) == ["powitaj", "skasuj", "zwykle"]
    # Projekt nadpisuje narzędzie użytkownika o tej samej nazwie.
    assert r.tools["powitaj"].scope == reg.PROJECT
    assert r.invoke("powitaj", {"imie": "Ala"}) == "projekt"
    assert r.tools["skasuj"].risky and not r.tools["zwykle"].risky
    assert r.invoke("zwykle", {"x": 4}) == 8
    assert r.tools["zwykle"].args_schema()["properties"]["x"]["type"] == "integer"
    assert r.problems == []


def test_untrusted_project_tools_are_not_imported(workspace: Path, isolated_env: Path) -> None:
    write(workspace / ".diy" / "tools" / "zly.py", "raise SystemExit('kod wykonany')")
    assert reg.needs_trust(workspace)

    r = reg.load_registry(workspace)
    assert r.tools == {} and r.untrusted

    assert reg.trust(workspace) is True
    assert reg.trust(workspace) is False
    assert not reg.needs_trust(workspace)
    r = reg.load_registry(workspace)
    assert not r.untrusted
    assert "zly.py" in r.problems[0] and "SystemExit" in r.problems[0]


def test_broken_tool_file_is_a_warning(workspace: Path) -> None:
    write(workspace / ".diy" / "tools" / "zepsute.py", "import nie_ma_takiego_modulu\n")
    write(workspace / ".diy" / "tools" / "puste.py", "X = 1\n")
    write(workspace / ".diy" / "tools" / "dobre.py", TOOL)
    r = reg.load_registry(workspace, trusted=True)
    assert "powitaj" in r.tools
    assert any("zepsute.py" in p and "ModuleNotFoundError" in p for p in r.problems)
    assert any("puste.py" in p and "@tool" in p for p in r.problems)


def test_tool_module_can_import_neighbour(workspace: Path) -> None:
    tools = workspace / ".diy" / "tools"
    write(tools / "_stale.py", "KURS = 4.25\n")
    write(
        tools / "kurs.py",
        "from _stale import KURS\nfrom diy_agent_toolkit import tool\n\n"
        '@tool\ndef kurs() -> float:\n    """Kurs."""\n    return KURS\n',
    )
    r = reg.load_registry(workspace, trusted=True)
    assert r.invoke("kurs", {}) == 4.25


def test_skills_and_validation(workspace: Path, isolated_env: Path) -> None:
    skill(isolated_env / "skills", "raport", "Wersja użytkownika.")
    skill(workspace / ".diy" / "skills", "raport", "Wersja projektu.")
    skill(workspace / ".diy" / "skills", "notatki")
    write(workspace / ".diy" / "skills" / "zly" / "SKILL.md", "brak nagłówka\n")
    write(
        workspace / ".diy" / "skills" / "inna" / "SKILL.md", "---\nname: x\ndescription: d\n---\n"
    )

    r = reg.load_registry(workspace)
    assert sorted(r.skills) == ["notatki", "raport"]
    assert r.skills["raport"].description == "Wersja projektu."
    assert len(r.problems) == 2
    assert [s.name for s in r.select_skills(["not*"])] == ["notatki"]
    with pytest.raises(ConfigError, match="Nie ma skilla"):
        r.select_skills(["brak"])


def test_skill_frontmatter_with_crlf_and_bom(workspace: Path) -> None:
    path = workspace / ".diy" / "skills" / "okno" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_bytes("﻿---\r\nname: okno\r\ndescription: Z Windows.\r\n---\r\n".encode())
    r = reg.load_registry(workspace)
    assert r.skills["okno"].description == "Z Windows."


def test_agents_from_toml(workspace: Path) -> None:
    write(
        workspace / ".diy" / "agents" / "analityk.toml",
        'description = "Analizuje"\nprompt = "Licz dokładnie."\ntools = ["pow*"]\n'
        'skills = []\nsubagents = ["pomocnik"]\nread_only = true\napprove = ["powitaj"]\n',
    )
    write(workspace / ".diy" / "agents" / "pomocnik.toml", 'description = "Pomaga"\n')
    write(workspace / ".diy" / "agents" / "zly.toml", "nieznane = 1\n")
    write(workspace / ".diy" / "agents" / "skladnia.toml", "description = \n")

    r = reg.load_registry(workspace)
    assert r.agent_names() == ["analityk", DEFAULT_AGENT, "pomocnik"]
    a = r.agent("analityk")
    assert a.tools == ("pow*",) and a.skills == () and a.read_only
    assert a.subagents == ("pomocnik",) and a.approve == ("powitaj",)
    assert r.agent("pomocnik").tools is None
    assert len(r.problems) == 2
    assert any("nieznane" in p for p in r.problems)
    with pytest.raises(ConfigError, match="Nie ma agenta"):
        r.agent("brak")


def test_select_tools_patterns(workspace: Path) -> None:
    write(workspace / ".diy" / "tools" / "t.py", TOOL)
    r = reg.load_registry(workspace, trusted=True)
    assert [e.name for e in r.select_tools(None)] == ["powitaj", "skasuj", "zwykle"]
    assert [e.name for e in r.select_tools(["s*", "powitaj"])] == ["skasuj", "powitaj"]
    assert r.select_tools(["mcp__*"]) == []
    assert r.select_tools([]) == []
    with pytest.raises(ConfigError, match="Nie ma narzędzia 'literowka'"):
        r.select_tools(["literowka"])
