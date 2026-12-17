"""Pluginy w układzie Claude Code z rozszerzeniami toolkitu (F-29, ``diy plugins``)."""

from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

from conftest import plain
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import builder, doctor, factory, flows, mcp
from diy_agent_toolkit.core import plugins as pl
from diy_agent_toolkit.core import registry as reg
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.core.security import SkillGuard
from test_registry import write


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    out, err = capsys.readouterr()
    return code, plain(out), plain(err)


TOOL = '''from diy_agent_toolkit import tool
from ._klient import powitanie


@tool
def {name}(tekst: str) -> str:
    """Narzędzie {name}."""
    return powitanie() + tekst
'''


def make_plugin(
    root: Path,
    name: str = "jira-testy",
    *,
    tool: str = "jira_ping",
    greeting: str = "jira:",
    manifest: bool = True,
) -> Path:
    if manifest:
        write(
            root / ".claude-plugin" / "plugin.json",
            json.dumps(
                {
                    "name": name,
                    "version": "0.1.0",
                    "description": "Test plany w Jirze",
                    "license": "MIT",
                    "author": {"name": "Autor"},
                }
            ),
        )
    write(
        root / "skills" / f"{name}-zasady" / "SKILL.md",
        f"---\nname: {name}-zasady\ndescription: Zasady pisania test planów.\n---\n# Zasady\n",
    )
    write(
        root / "agents" / "tester.md",
        "---\nname: tester\ndescription: Tworzy test plany\n"
        f"tools: Read, Grep, Bash(git:*), {tool}, mcp__fake__echo\nmodel: sonnet\ncolor: blue\n"
        f"skills: {name}-zasady\napprove: [{tool}]\n---\nJesteś testerem.\n",
    )
    write(root / "tools" / "_klient.py", f"def powitanie():\n    return {greeting!r}\n")
    write(root / "tools" / "jira.py", TOOL.format(name=tool))
    write(root / "tools" / "test_jira.py", "def test_x():\n    pass\n")
    write(
        root / "flows" / "plan.yaml",
        f"name: {name}-plan\ndescription: Przepływ pluginu\nsteps:\n"
        f"  - id: ping\n    tool: {tool}\n    with: {{tekst: x}}\n",
    )
    write(
        root / ".mcp.json",
        json.dumps(
            {
                "mcpServers": {
                    "fake": {
                        "type": "stdio",
                        "command": "${DIY_PYTHON}",
                        "args": ["${CLAUDE_PLUGIN_ROOT}/srv.py"],
                        "env": {"TOKEN": "${user_config.api_token}"},
                    }
                }
            }
        ),
    )
    return root


def marketplace(root: Path) -> Path:
    make_plugin(root / "plugins" / "jira-testy")
    make_plugin(root / "plugins" / "konfluencja", "konfluencja", tool="conf_ping", greeting="c:")
    write(
        root / ".claude-plugin" / "marketplace.json",
        json.dumps(
            {
                "name": "diy-tools",
                "owner": {"name": "x"},
                "plugins": [
                    {"name": "jira-testy", "source": "./plugins/jira-testy"},
                    {"name": "konfluencja", "source": "./plugins/konfluencja"},
                    {"name": "zdalny", "source": {"source": "github", "repo": "a/b"}},
                ],
            }
        ),
    )
    return root


# --- odczyt pluginu ---


def test_read_plugin_finds_components(tmp_path: Path) -> None:
    root = make_plugin(tmp_path / "p")
    write(root / "commands" / "x.md", "x\n")
    write(root / "hooks" / "hooks.json", "{}")
    plugin = pl.read_plugin(root)
    assert (plugin.name, plugin.version, plugin.license, plugin.author) == (
        "jira-testy",
        "0.1.0",
        "MIT",
        "Autor",
    )
    assert [s.name for s in plugin.skills] == ["jira-testy-zasady"]
    assert [p.name for p in plugin.agent_files] == ["tester.md"]
    assert [p.name for p in plugin.tool_files] == ["jira.py"]  # bez _klient i test_
    assert [p.name for p in plugin.flow_files] == ["plan.yaml"]
    assert list(plugin.mcp_servers) == ["fake"]
    assert plugin.has_code
    text = " ".join(plugin.warnings)
    assert "commands/" in text and "hooks/" in text


def test_read_plugin_without_manifest_uses_directory_name(tmp_path: Path) -> None:
    root = make_plugin(tmp_path / "moj-plugin", manifest=False)
    assert pl.read_plugin(root).name == "moj-plugin"
    assert pl.read_plugin(root, default_name="repo").name == "repo"


def test_read_plugin_rejects_single_skill_and_bad_names(tmp_path: Path) -> None:
    write(tmp_path / "skill" / "SKILL.md", "---\nname: skill\ndescription: x\n---\n")
    with pytest.raises(ConfigError) as exc:
        pl.read_plugin(tmp_path / "skill")
    assert "skills add" in (exc.value.hint or "")
    write(tmp_path / "zly" / ".claude-plugin" / "plugin.json", '{"name": "zła nazwa"}')
    with pytest.raises(ConfigError):
        pl.read_plugin(tmp_path / "zly")
    write(tmp_path / "json" / ".claude-plugin" / "plugin.json", "{")
    with pytest.raises(ConfigError, match="JSON"):
        pl.read_plugin(tmp_path / "json")


def test_manifest_paths_for_skills_agents_and_mcp(tmp_path: Path) -> None:
    root = tmp_path / "p"
    write(
        root / ".claude-plugin" / "plugin.json",
        json.dumps(
            {
                "name": "p",
                "skills": ["./extra/", "./jeden", "../poza"],
                "agents": ["./inni/a.md", "./brak.md"],
                "mcpServers": [{"inline": {"url": "https://example.com/mcp"}}, "./x.mcpb"],
                "hooks": "./h.json",
            }
        ),
    )
    write(root / "extra" / "s1" / "SKILL.md", "---\nname: s1\ndescription: x\n---\n")
    write(root / "jeden" / "SKILL.md", "---\nname: jeden\ndescription: x\n---\n")
    write(root / "agents" / "pominiety.md", "---\nname: pominiety\n---\nx\n")
    write(root / "inni" / "a.md", "---\nname: a\n---\nx\n")
    plugin = pl.read_plugin(root)
    assert sorted(s.name for s in plugin.skills) == ["jeden", "s1"]
    assert [p.name for p in plugin.agent_files] == ["a.md"]  # agents zastępuje agents/
    assert list(plugin.mcp_servers) == ["inline"]
    text = " ".join(plugin.warnings)
    assert "../poza" in text and "./brak.md" in text and ".mcpb" in text and "hooks" in text


# --- agenci i serwery MCP w formacie Claude Code ---


def test_agent_md_maps_claude_code_fields(tmp_path: Path) -> None:
    root = make_plugin(tmp_path / "p")
    agent, notes = pl.load_agent(root / "agents" / "tester.md", "plugin:jira-testy")
    assert agent.name == "tester"
    assert agent.prompt == "Jesteś testerem."
    assert agent.tools == ("jira_ping", "fake__echo")
    assert agent.skills == ("jira-testy-zasady",)
    assert agent.approve == ("jira_ping",)
    assert agent.model is None
    joined = " ".join(notes)
    assert "Read, Grep, Bash(git:*)" in joined and "color, model" in joined


def test_agent_toml_in_plugin(tmp_path: Path) -> None:
    path = write(tmp_path / "agents" / "x.toml", 'description = "X"\ntools = []\n')
    agent, notes = pl.load_agent(path, "plugin:p")
    assert agent.tools == () and agent.scope == "plugin:p" and notes == []


def test_map_tools() -> None:
    assert pl.map_tools(["Read", "mcp__srv", "mcp__srv__x", "moje"]) == (
        ["srv__*", "srv__x", "moje"],
        ["Read"],
    )


def test_mcp_entry_substitutes_plugin_variables(tmp_path: Path) -> None:
    root = make_plugin(tmp_path / "p")
    plugin = pl.read_plugin(root)
    data, skipped = pl.mcp_entry(plugin, "fake", plugin.mcp_servers["fake"], tmp_path)
    assert data["command"] == sys.executable
    assert data["args"] == [f"{root.resolve()}/srv.py"]
    assert data["env"] == {"TOKEN": "${JIRA_TESTY_API_TOKEN}"}
    assert skipped == []
    server = mcp.server_from_dict("fake", data, tmp_path)
    assert server.command == sys.executable

    pl.deps_dir("jira-testy").mkdir(parents=True)
    data, _ = pl.mcp_entry(plugin, "fake", plugin.mcp_servers["fake"], tmp_path)
    assert str(pl.deps_dir("jira-testy")) in data["env"]["PYTHONPATH"]

    entry = {"type": "http", "url": "${CLAUDE_PROJECT_DIR}", "oauth": {}, "headersHelper": "x"}
    data, skipped = pl.mcp_entry(plugin, "h", entry, tmp_path)
    assert data["transport"] == "http" and data["url"] == str(tmp_path)
    assert skipped == ["headersHelper", "oauth"]
    data, _ = pl.mcp_entry(plugin, "s", {"type": "sse", "url": "https://e.com"}, None)
    assert data["transport"] == "sse"
    with pytest.raises(ConfigError, match="ws"):
        pl.mcp_entry(plugin, "w", {"type": "ws", "url": "wss://e.com"}, None)

    data, _ = pl.mcp_entry(plugin, "d", {"command": "x", "args": ["${CLAUDE_PLUGIN_DATA}"]}, None)
    assert Path(data["args"][0]).is_dir()


def test_expand_vars_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DIY_TEST_BRAK", raising=False)
    assert mcp.expand_vars("${DIY_TEST_BRAK:-domyślna}") == "domyślna"
    monkeypatch.setenv("DIY_TEST_BRAK", "jest")
    assert mcp.expand_vars("${DIY_TEST_BRAK:-domyślna}") == "jest"


# --- źródła ---


def test_find_plugins_in_marketplace_and_tree(tmp_path: Path) -> None:
    root = marketplace(tmp_path / "repo")
    found = pl.find_plugins(root)
    assert [(f.name, f.path is not None) for f in found] == [
        ("jira-testy", True),
        ("konfluencja", True),
        ("zdalny", False),
    ]
    (root / ".claude-plugin" / "marketplace.json").unlink()
    assert [f.name for f in pl.find_plugins(root)] == ["jira-testy", "konfluencja"]
    assert [f.name for f in pl.find_plugins(root, "plugins/jira-testy")] == ["jira-testy"]
    with pytest.raises(ConfigError):
        pl.find_plugins(root, "../x")


# --- polecenia ---


def test_add_list_remove_from_marketplace(
    workspace: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = marketplace(tmp_path / "repo")
    code, _, err = run(capsys, "plugins", "add", str(src), "--yes")
    assert code == 2 and "--plugin" in err and "zdalny" in err

    code, out, _ = run(capsys, "plugins", "add", str(src), "--plugin", "jira-testy", "--yes")
    assert code == 0, out
    target = workspace / ".diy" / "plugins" / "jira-testy"
    assert (target / "tools" / "jira.py").is_file()
    info = json.loads((target / pl.SOURCE_FILE).read_text(encoding="utf-8"))
    assert info["kind"] == "dir" and info["version"] == "0.1.0"
    assert "skille: jira-testy-zasady" in out and "serwer MCP fake" in out
    assert "Read, Grep" in out
    assert "diy tools trust" in out  # kod pluginu projektu czeka na zaufanie

    code, _, err = run(capsys, "plugins", "add", str(src), "-p", "jira-testy", "--yes")
    assert code == 2 and "--force" in err
    assert run(capsys, "plugins", "add", str(src), "-p", "jira-testy", "-y", "--force")[0] == 0

    code, out, _ = run(capsys, "plugins", "list")
    assert "jira-testy 0.1.0  (projekt, kopia)" in out
    data = json.loads(run(capsys, "plugins", "list", "--json")[1])
    assert data["plugins"][0]["tools"] == ["jira.py"]

    code, out, _ = run(capsys, "plugins", "remove", "jira-testy", "-y")
    assert code == 0 and not target.exists()
    code, _, err = run(capsys, "plugins", "remove", "jira-testy", "-y")
    assert code == 2 and "Nie ma pluginu" in err


def test_add_requires_confirmation_without_terminal(
    workspace: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = make_plugin(tmp_path / "jira-testy")
    code, _, err = run(capsys, "plugins", "add", str(src))
    assert code == 2 and "--yes" in err
    assert not (workspace / ".diy" / "plugins").exists()


def test_link_keeps_plugin_in_place(
    workspace: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = make_plugin(tmp_path / "jira-testy")
    code, out, _ = run(capsys, "plugins", "add", str(src), "--link", "-g", "--yes")
    assert code == 0, out
    links = pl.read_links(pl.plugins_dir(reg.USER, None))
    assert links["jira-testy"]["path"] == str(src.resolve())

    registry = reg.load_registry(workspace)
    assert registry.tools["jira_ping"].tool.invoke({"tekst": "a"}) == "jira:a"
    # praca na żywo: zmiana w katalogu źródłowym widoczna bez instalacji
    write(src / "tools" / "_klient.py", "def powitanie():\n    return 'zmienione:'\n")
    registry = reg.load_registry(workspace)
    assert registry.tools["jira_ping"].tool.invoke({"tekst": "a"}) == "zmienione:a"

    code, out, _ = run(capsys, "plugins", "update", "jira-testy")
    assert code == 0 and "zmiany widać od razu" in out
    code, out, _ = run(capsys, "plugins", "remove", "jira-testy", "--yes")
    assert code == 0 and "Odpięto" in out and src.is_dir()
    assert pl.read_links(pl.plugins_dir(reg.USER, None)) == {}


def test_link_requires_local_directory(
    workspace: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("p/.claude-plugin/plugin.json", '{"name": "p"}')
    archive = tmp_path / "p.zip"
    archive.write_bytes(buf.getvalue())
    code, _, err = run(capsys, "plugins", "add", str(archive), "--link", "-y")
    assert code == 2 and "--link" in err
    code, out, _ = run(capsys, "plugins", "add", str(archive), "-y")
    assert code == 0, out
    assert (workspace / ".diy" / "plugins" / "p" / ".claude-plugin" / "plugin.json").is_file()


def test_update_reinstalls_from_source(
    workspace: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = make_plugin(tmp_path / "jira-testy")
    assert run(capsys, "plugins", "add", str(src), "-g", "-y")[0] == 0
    manifest = src / ".claude-plugin" / "plugin.json"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace("0.1.0", "0.2.0"), "utf-8")
    code, out, _ = run(capsys, "plugins", "update", "jira-testy", "-y")
    assert code == 0 and "0.1.0 → 0.2.0" in out
    assert pl.find("jira-testy", workspace).version == "0.2.0"


def test_deps_check(workspace: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = make_plugin(tmp_path / "jira-testy")
    write(src / "requirements.txt", "pakiet-ktorego-nie-ma-diy==1.0\n")
    assert run(capsys, "plugins", "add", str(src), "-g", "-y")[0] == 0
    code, out, _ = run(capsys, "plugins", "deps", "jira-testy", "--check")
    assert code == 1 and "pakiet-ktorego-nie-ma-diy" in out
    report = doctor.Report()
    doctor.check_plugins(report, reg.load_registry(workspace, with_mcp=False))
    assert any(c.status == doctor.WARN and "plugins deps" in c.hint for c in report.checks)


# --- rejestr ---


def test_registry_loads_plugin_components(workspace: Path, tmp_path: Path) -> None:
    make_plugin(pl.plugins_dir(reg.USER, None) / "jira-testy")
    registry = reg.load_registry(workspace, with_mcp=False)
    assert registry.tools["jira_ping"].scope == "plugin:jira-testy"
    assert registry.tools["jira_ping"].tool.invoke({"tekst": "x"}) == "jira:x"
    assert registry.skills["jira-testy-zasady"].scope == "plugin:jira-testy"
    assert registry.agents["tester"].scope == "plugin:jira-testy"
    assert "fake" in registry.mcp_servers
    assert pl.plugins_dir(reg.USER, None) / "jira-testy" / "skills" in registry.skill_roots()
    assert "jira-testy-plan" in flows.discover_flows(workspace)


def test_project_plugin_code_needs_trust(workspace: Path) -> None:
    make_plugin(pl.plugins_dir(reg.PROJECT, workspace) / "jira-testy")
    registry = reg.load_registry(workspace, with_mcp=False, trusted=False)
    assert "jira_ping" not in registry.tools and "fake" not in registry.mcp_servers
    assert registry.untrusted
    assert "jira-testy-zasady" in registry.skills  # skille i agenci bez kodu działają
    assert reg.needs_trust(workspace)
    assert "jira-testy-plan" not in flows.discover_flows(workspace, trusted=False)

    registry = reg.load_registry(workspace, with_mcp=False, trusted=True)
    assert "jira_ping" in registry.tools and "fake" in registry.mcp_servers
    assert "jira-testy-plan" in flows.discover_flows(workspace, trusted=True)


def test_plugins_have_separate_module_namespaces(workspace: Path) -> None:
    base = pl.plugins_dir(reg.USER, None)
    make_plugin(base / "a", "a", tool="a_ping", greeting="A:")
    make_plugin(base / "b", "b", tool="b_ping", greeting="B:")
    registry = reg.load_registry(workspace, with_mcp=False)
    # oba pluginy mają tools/jira.py i tools/_klient.py, a każdy dostaje własny moduł
    assert registry.tools["a_ping"].tool.invoke({"tekst": "1"}) == "A:1"
    assert registry.tools["b_ping"].tool.invoke({"tekst": "1"}) == "B:1"
    assert not any("wspólny" in p or "tej samej nazwie" in p for p in registry.problems)


def test_plain_import_collision_is_reported(workspace: Path) -> None:
    base = pl.plugins_dir(reg.USER, None)
    for name in ("pa", "pb"):
        write(base / name / "tools" / "_diy_test_wspolny.py", f"NAZWA = {name!r}\n")
        write(
            base / name / "tools" / "narz.py",
            "import _diy_test_wspolny\nfrom diy_agent_toolkit import tool\n\n\n"
            f'@tool\ndef {name}_x() -> str:\n    """X."""\n'
            "    return _diy_test_wspolny.NAZWA\n",
        )
    try:
        registry = reg.load_registry(workspace, with_mcp=False)
        assert any("_diy_test_wspolny" in p for p in registry.problems)
    finally:
        sys.modules.pop("_diy_test_wspolny", None)


def test_broken_plugin_does_not_break_registry(workspace: Path) -> None:
    base = pl.plugins_dir(reg.USER, None)
    write(base / "zly" / ".claude-plugin" / "plugin.json", "{")
    write(base / "blad" / "tools" / "x.py", "raise RuntimeError('ups')\n")
    write(base / "agent" / "agents" / "a.md", "bez nagłówka\n")
    write(base / pl.LINKS_FILE, json.dumps({"plugins": {"brak": {"path": "/nie/ma/tego"}}}))
    registry = reg.load_registry(workspace, with_mcp=False)
    text = "\n".join(registry.problems)
    assert "zly" in text and "ups" in text and "a.md" in text and "brak" in text


def test_conflicts_with_plugins_are_reported(workspace: Path) -> None:
    make_plugin(pl.plugins_dir(reg.USER, None) / "jira-testy")
    write(
        workspace.parent / "diy-home" / "tools" / "moje.py",
        "from diy_agent_toolkit import tool\n\n\n@tool\ndef jira_ping(tekst: str) -> str:\n"
        '    """Moje."""\n    return "moje"\n',
    )
    registry = reg.load_registry(workspace, with_mcp=False)
    assert registry.tools["jira_ping"].scope == reg.USER  # własny katalog wygrywa
    assert any("jira_ping" in p and "plugin:jira-testy" in p for p in registry.problems)


def test_plugin_skills_get_own_route_and_isolation(workspace: Path) -> None:
    make_plugin(pl.plugins_dir(reg.USER, None) / "jira-testy")
    write(
        workspace / ".diy" / "skills" / "inny" / "SKILL.md",
        "---\nname: inny\ndescription: x\n---\n",
    )
    registry = reg.load_registry(workspace, with_mcp=False)
    routes, sources = factory.skill_routes("/skills/", list(registry.skills.values()))
    assert "/skills/plugin-jira-testy/" in routes
    assert ("/skills/plugin-jira-testy/", "Plugin jira-testy") in sources

    write(
        pl.plugins_dir(reg.USER, None) / "jira-testy" / "agents" / "tester.md",
        "---\nname: tester\ndescription: x\ntools: jira_ping\nskills: jira-testy-zasady\n---\nx\n",
    )
    registry = reg.load_registry(workspace, with_mcp=False)
    resolved = builder.resolve(registry, "tester")
    guard = resolved.skill_guard()
    assert isinstance(guard, SkillGuard)
    skill_dir = registry.skills["jira-testy-zasady"].path
    assert not guard.blocks(skill_dir / "SKILL.md")
    assert guard.blocks(workspace / ".diy" / "skills" / "inny" / "SKILL.md")


def test_doctor_lists_plugins(workspace: Path) -> None:
    make_plugin(pl.plugins_dir(reg.USER, None) / "jira-testy")
    report = doctor.Report()
    doctor.check_plugins(report, reg.load_registry(workspace, with_mcp=False))
    assert any("jira-testy" in c.name and c.status == doctor.INFO for c in report.checks)
