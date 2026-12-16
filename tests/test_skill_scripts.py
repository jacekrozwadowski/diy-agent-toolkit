"""Skrypty skilli (F-26), ich zależności (F-27) i ``allowed-tools`` (F-28)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import ToolMessage

from conftest import FakeToolModel, fake_model, plain, tool_call
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import doctor, skill_deps, skill_scripts
from diy_agent_toolkit.core import registry as reg
from diy_agent_toolkit.core.config import Profile, Settings
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.core.factory import AgentOptions, build_agent
from diy_agent_toolkit.core.network import NetworkSettings
from diy_agent_toolkit.core.runner import run_task
from diy_agent_toolkit.core.security import (
    SCRIPT_TOOL,
    ScriptSettings,
    SecuritySettings,
    security_from_config,
)
from diy_agent_toolkit.core.session import ChatSession
from diy_agent_toolkit.core.threads import ThreadStore
from test_registry import write

HELLO = (
    "import os, sys\n"
    "print('hej', ' | '.join(sys.argv[1:]))\n"
    "print('cwd', os.getcwd())\n"
    "print('key', os.environ.get('OPENAI_API_KEY', 'BRAK'))\n"
    "print('pp', os.environ.get('PYTHONPATH', ''))\n"
    "print('skill', os.environ.get('DIY_SKILL_DIR', ''))\n"
)


def make_skill(
    workspace: Path,
    name: str,
    *,
    scripts: dict[str, str] | None = None,
    extra: str = "",
) -> Path:
    root = workspace / ".diy" / "skills" / name
    write(
        root / "SKILL.md", f"---\nname: {name}\ndescription: Skill {name}.\n{extra}---\n\nKroki.\n"
    )
    for rel, text in (scripts or {}).items():
        write(root / rel, text)
    return root


def entry(workspace: Path, name: str) -> reg.SkillEntry:
    return reg.load_skill(workspace / ".diy" / "skills" / name, reg.PROJECT)


def outputs(model: FakeToolModel) -> dict[str, str]:
    return {
        str(m.tool_call_id): str(m.content) for m in model.prompts[-1] if isinstance(m, ToolMessage)
    }


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    out, err = capsys.readouterr()
    return code, plain(out), plain(err)


# --- konfiguracja [skills] ---


def test_skills_section_defaults_and_values() -> None:
    sec = security_from_config({})
    assert sec.scripts == ScriptSettings()
    assert sec.scripts.enabled and sec.scripts.timeout == 300
    sec = security_from_config({"skills": {"allow": ["pdf", "raport-*"], "timeout": 30}})
    assert sec.scripts.allowed("pdf") and sec.scripts.allowed("raport-x")
    assert not sec.scripts.allowed("xlsx")
    assert sec.scripts.timeout == 30
    with pytest.raises(ConfigError, match="timeout"):
        security_from_config({"skills": {"timeout": 0}})
    with pytest.raises(ConfigError, match="nieznane pola"):
        security_from_config({"skills": {"run": True}})


def test_project_can_only_disable_scripts() -> None:
    sec = security_from_config({}, {"skills": {"scripts": False}})
    assert not sec.scripts.enabled
    with pytest.raises(ConfigError, match="tylko wyłączyć skrypty"):
        security_from_config({}, {"skills": {"allow": ["pdf"]}})
    with pytest.raises(ConfigError, match="tylko wyłączyć skrypty"):
        security_from_config({}, {"skills": {"scripts": True}})


# --- pliki skryptów ---


def test_list_and_resolve_scripts(workspace: Path) -> None:
    root = make_skill(
        workspace,
        "pdf",
        scripts={
            "scripts/fill.py": "print(1)",
            "scripts/__init__.py": "",
            "tools/run.sh": "echo",
            "reference.md": "x",
        },
    )
    write(workspace / "poza.py", "print('poza')")
    skill = entry(workspace, "pdf")
    assert skill_scripts.list_scripts(root) == ["scripts/fill.py", "tools/run.sh"]
    assert (
        skill_scripts.resolve_script(skill, "scripts/fill.py")
        == (root / "scripts/fill.py").resolve()
    )
    assert skill_scripts.resolve_script(skill, "./scripts\\fill.py").name == "fill.py"
    # Pełna ścieżka wirtualna z /.diy-skills/ też działa.
    virtual = "/.diy-skills/main/project/pdf/scripts/fill.py"
    assert skill_scripts.resolve_script(skill, virtual).name == "fill.py"
    for bad in ("../../poza.py", "scripts/../../../poza.py", "~/x.py", ""):
        with pytest.raises(ValueError):
            skill_scripts.resolve_script(skill, bad)
    assert skill_scripts.command_for(root / "scripts/fill.py")[0] == sys.executable
    with pytest.raises(ValueError, match="Nie wiem"):
        skill_scripts.command_for(root / "reference.md")


# --- narzędzie run_skill_script ---


def test_script_runs_without_secrets_with_deps_and_paths(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-tajny")
    make_skill(workspace, "pdf", scripts={"scripts/hello.py": HELLO})
    write(workspace / "dane" / "x.txt", "x")
    deps = skill_deps.deps_dir("pdf")
    deps.mkdir(parents=True)
    model = fake_model(
        tool_call(
            SCRIPT_TOOL,
            "c1",
            skill="pdf",
            script="scripts/hello.py",
            arguments=["/dane/x.txt", "-v", "/nie-ma/y"],
        ),
        tool_call(SCRIPT_TOOL, "c2", skill="pdf", script="../../poza.py"),
        tool_call(SCRIPT_TOOL, "c3", skill="xlsx", script="a.py"),
        tool_call(SCRIPT_TOOL, "c4", skill="pdf", script="scripts/brak.py"),
        "koniec",
    )
    options = AgentOptions(
        workspace=workspace, skills=(entry(workspace, "pdf"),), script_mode="all"
    )
    assert run_task(build_agent(model, options), "x").output == "koniec"
    out = outputs(model)
    # Ścieżki bez repr(): na Windows repr listy podwaja backslashe.
    assert f"hej {workspace / 'dane' / 'x.txt'} | -v | /nie-ma/y" in out["c1"]
    assert f"cwd {workspace}" in out["c1"]
    assert "key BRAK" in out["c1"] and "sk-tajny" not in out["c1"]
    assert f"pp {deps}" in out["c1"]
    assert "skill " + str(workspace / ".diy" / "skills" / "pdf") in out["c1"]
    assert "wychodzi poza katalog skilla" in out["c2"]
    assert "nie ma skilla 'xlsx'" in out["c3"]
    assert "nie ma pliku scripts/brak.py" in out["c4"] and "scripts/hello.py" in out["c4"]
    system = str(model.prompts[0][0].content)
    assert "run_skill_script" in system and "Skrypty mają te skille: pdf" in system


def test_script_timeout_exit_code_and_missing_module(workspace: Path) -> None:
    make_skill(
        workspace,
        "wolny",
        scripts={
            "scripts/sleep.py": "import time; time.sleep(30)",
            "scripts/fail.py": "import sys; print('zle'); sys.exit(3)",
            "scripts/mod.py": "import pakiet_ktorego_nie_ma",
        },
    )
    sec = SecuritySettings(scripts=ScriptSettings(timeout=1))
    model = fake_model(
        tool_call(SCRIPT_TOOL, "c1", skill="wolny", script="scripts/sleep.py", timeout=60),
        tool_call(SCRIPT_TOOL, "c2", skill="wolny", script="scripts/fail.py"),
        tool_call(SCRIPT_TOOL, "c3", skill="wolny", script="scripts/mod.py"),
        "koniec",
    )
    options = AgentOptions(
        workspace=workspace, skills=(entry(workspace, "wolny"),), security=sec, script_mode="all"
    )
    run_task(build_agent(model, options), "x")
    out = outputs(model)
    # Limit z wywołania nie może przekroczyć limitu z [skills] timeout.
    assert "przerwano po 1 s" in out["c1"]
    assert "zle" in out["c2"] and "Kod wyjścia: 3" in out["c2"]
    assert "pakiet_ktorego_nie_ma" in out["c3"] and "diy skills deps wolny" in out["c3"]


def test_batch_runs_only_allowed_skills(workspace: Path) -> None:
    make_skill(workspace, "pdf", scripts={"scripts/hello.py": HELLO})
    make_skill(workspace, "xlsx", scripts={"scripts/hello.py": HELLO})
    sec = SecuritySettings(scripts=ScriptSettings(allow=("pdf",)))
    model = fake_model(
        tool_call(SCRIPT_TOOL, "c1", skill="pdf", script="scripts/hello.py"),
        tool_call(SCRIPT_TOOL, "c2", skill="xlsx", script="scripts/hello.py"),
        "koniec",
    )
    options = AgentOptions(
        workspace=workspace,
        skills=(entry(workspace, "pdf"), entry(workspace, "xlsx")),
        security=sec,
    )
    run_task(build_agent(model, options), "x")
    out = outputs(model)
    assert "hej" in out["c1"]
    assert "Odrzucono" in out["c2"] and "[skills]" in out["c2"]
    system = str(model.prompts[0][0].content)
    assert "działają tylko skrypty skilli pdf" in system


def test_no_tool_without_scripts_or_when_disabled(workspace: Path) -> None:
    make_skill(workspace, "notatki")
    make_skill(workspace, "pdf", scripts={"scripts/hello.py": HELLO})
    seen: list[list[str]] = []

    class Model(FakeToolModel):
        def bind_tools(self, tools: Any, **kwargs: Any) -> Model:
            seen.append([getattr(t, "name", "") for t in tools])
            return self

    def tools_for(skills: tuple[reg.SkillEntry, ...], sec: SecuritySettings) -> list[str]:
        seen.clear()
        model = Model(messages=iter(["ok"]))
        run_task(
            build_agent(model, AgentOptions(workspace=workspace, skills=skills, security=sec)), "x"
        )
        return seen[0]

    assert SCRIPT_TOOL not in tools_for((entry(workspace, "notatki"),), SecuritySettings())
    assert SCRIPT_TOOL in tools_for((entry(workspace, "pdf"),), SecuritySettings())
    off = SecuritySettings(scripts=ScriptSettings(enabled=False))
    assert SCRIPT_TOOL not in tools_for((entry(workspace, "pdf"),), off)


# --- czat: zgoda z „zawsze dla tego skilla” ---


@pytest.fixture
def store(isolated_env: Path) -> Any:
    with ThreadStore() as s:
        yield s


def _session(
    store: ThreadStore, workspace: Path, model: FakeToolModel, sec: SecuritySettings
) -> ChatSession:
    profile = Profile(name="test", provider="openai-compatible", model="fake")
    settings = Settings(default_profile="test", profiles={"test": profile}, security=sec)
    return ChatSession(
        settings=settings,
        profile=profile,
        workspace=workspace,
        store=store,
        model_factory=lambda _p: model,
        registry=reg.load_registry(workspace, settings, with_mcp=False, trusted=True),
    )


def test_chat_asks_and_always_means_this_skill(store: ThreadStore, workspace: Path) -> None:
    make_skill(workspace, "pdf", scripts={"scripts/hello.py": HELLO})
    make_skill(workspace, "xlsx", scripts={"scripts/hello.py": HELLO})
    make_skill(workspace, "docx", scripts={"scripts/hello.py": HELLO})
    model = fake_model(
        tool_call(SCRIPT_TOOL, "c1", skill="pdf", script="scripts/hello.py", arguments=["a"]),
        tool_call(SCRIPT_TOOL, "c2", skill="pdf", script="scripts/hello.py", arguments=["b"]),
        tool_call(SCRIPT_TOOL, "c3", skill="xlsx", script="scripts/hello.py"),
        tool_call(SCRIPT_TOOL, "c4", skill="docx", script="scripts/hello.py"),
        "koniec",
    )
    sec = SecuritySettings(scripts=ScriptSettings(allow=("docx",)))
    session = _session(store, workspace, model, sec)
    assert SCRIPT_TOOL in session.approval_tools
    result = session.send("x", lambda e: None)
    [request] = result.pending
    assert request.summary() == "Skrypt skilla pdf: scripts/hello.py a"
    assert request.always_key == ("skill", "pdf")
    assert request.always_label == "skryptów skilla pdf"
    result = session.resume({request.interrupt_id: ["always"]}, lambda e: None)
    # Drugi skrypt pdf bez pytania; xlsx pyta, bo „zawsze” dotyczy tylko skilla pdf.
    [request] = result.pending
    assert request.args["skill"] == "xlsx"
    result = session.resume({request.interrupt_id: ["reject"]}, lambda e: None)
    # docx z [skills] allow: bez pytania.
    assert result.done
    assert session.always_skills == {"pdf"}
    assert SCRIPT_TOOL not in session.always_allowed
    out = outputs(model)
    assert "hej b" in out["c2"]
    assert "nie zgodził się" in out["c3"]
    assert "hej" in out["c4"]


def test_chat_without_script_skills_has_no_approval(store: ThreadStore, workspace: Path) -> None:
    make_skill(workspace, "notatki")
    session = _session(store, workspace, fake_model("ok"), SecuritySettings())
    assert SCRIPT_TOOL not in session.approval_tools
    assert SCRIPT_TOOL not in session.tool_names()


# --- allowed-tools (F-28) ---


def test_map_allowed_tools() -> None:
    tools, unknown = skill_scripts.map_allowed_tools(
        ["Read", "Bash(git status:*)", "Write", "mcp__github__issues", "moje_narzedzie", "???"]
    )
    assert {
        "read_file",
        "read_pdf",
        "shell",
        "write_file",
        "github__issues",
        "moje_narzedzie",
    } <= tools
    assert unknown == ["???"]


def test_allowed_tools_narrow_after_reading_skill(workspace: Path) -> None:
    make_skill(
        workspace, "pdf", scripts={"scripts/hello.py": HELLO}, extra="allowed-tools: Read Bash\n"
    )
    make_skill(workspace, "wolny")
    seen: list[list[str]] = []

    class Model(FakeToolModel):
        def bind_tools(self, tools: Any, **kwargs: Any) -> Model:
            seen.append(sorted(getattr(t, "name", "") for t in tools))
            return self

    model = Model(
        messages=iter(
            [
                tool_call("write_file", "c0", file_path="/przed.txt", content="ok"),
                tool_call("read_file", "c1", file_path="/.diy-skills/main/project/pdf/SKILL.md"),
                tool_call("write_file", "c2", file_path="/po.txt", content="nie"),
                "koniec",
                tool_call("write_file", "c3", file_path="/nowe.txt", content="ok"),
                "koniec 2",
            ]
        )
    )
    options = AgentOptions(
        workspace=workspace,
        skills=(entry(workspace, "pdf"), entry(workspace, "wolny")),
        script_mode="all",
    )
    from langgraph.checkpoint.memory import InMemorySaver

    agent = build_agent(model, options, checkpointer=InMemorySaver())
    run_task(agent, "zadanie", thread_id="t1")
    assert (workspace / "przed.txt").is_file()
    assert not (workspace / "po.txt").exists()
    out = outputs(model)
    assert "pozwala tylko na narzędzia" in out["c2"]
    # Lista narzędzi dla modelu się nie zmienia (Anthropic wiąże z nią bloki thinking):
    # zawężenie działa przez odmowę wywołania.
    assert all(tools == seen[0] for tools in seen) and "write_file" in seen[0]
    # Nowa wiadomość użytkownika: skill nie jest już aktywny.
    run_task(agent, "inne zadanie", thread_id="t1")
    assert (workspace / "nowe.txt").is_file()


def test_chat_does_not_ask_for_tools_blocked_by_skill(store: ThreadStore, workspace: Path) -> None:
    make_skill(workspace, "pdf", extra="allowed-tools: Read\n")
    model = fake_model(
        tool_call("read_file", "c1", file_path="/.diy-skills/main/project/pdf/SKILL.md"),
        tool_call("write_file", "c2", file_path="/wynik.txt", content="x"),
        "nie mogę zapisać",
        tool_call("write_file", "c3", file_path="/wynik.txt", content="x"),
        "zapisane",
    )
    session = _session(store, workspace, model, SecuritySettings())
    # write_file zabroniony przez skill: bez pytania, od razu odmowa.
    result = session.send("Skillem pdf zapisz wynik", lambda e: None)
    assert result.done
    assert not (workspace / "wynik.txt").exists()
    assert "pozwala tylko na narzędzia" in outputs(model)["c2"]
    # Następna wiadomość: skill nieaktywny, zapis znów pyta o zgodę.
    result = session.send("zapisz wynik", lambda e: None)
    assert [r.name for r in result.pending] == ["write_file"]


def test_skill_without_allowed_tools_does_not_narrow(workspace: Path) -> None:
    make_skill(workspace, "pdf", extra="allowed-tools: Read\n")
    make_skill(workspace, "wolny")
    pdf, wolny = entry(workspace, "pdf"), entry(workspace, "wolny")
    assert skill_scripts.allowed_for([pdf]) is not None
    assert skill_scripts.allowed_for([pdf, wolny]) is None
    assert skill_scripts.allowed_for([]) is None


# --- zależności (F-27) ---


SCRIPT_IMPORTS = """\
import os, json
import yaml
from PIL import Image
import pakiet_x.sub
from . import lokalny
import pomocnik
try:
    import opcjonalny
except ImportError:
    opcjonalny = None
def f():
    import wewnatrz_funkcji
"""


def test_scan_imports(workspace: Path) -> None:
    root = make_skill(
        workspace,
        "pdf",
        scripts={"scripts/main.py": SCRIPT_IMPORTS, "scripts/pomocnik.py": "import re\n"},
    )
    found = skill_deps.scan_imports(root)
    assert set(found) == {"yaml", "PIL", "pakiet_x", "wewnatrz_funkcji"}
    assert found["PIL"] == ["scripts/main.py"]
    report = skill_deps.check("pdf", root)
    # yaml jest w toolkicie; reszty brakuje.
    assert "yaml" not in report.missing_imports
    assert {"pakiet_x", "wewnatrz_funkcji"} <= set(report.missing_imports)
    assert "pakiet-x" in report.to_install()
    assert skill_deps.pip_name("PIL") == "pillow" and skill_deps.pip_name("a_b") == "a-b"
    assert not report.ok and "niezainstalowane moduły" in report.summary()


def test_requirements_and_installed_target(workspace: Path) -> None:
    root = make_skill(
        workspace,
        "pdf",
        scripts={
            "scripts/main.py": "import pypdf_atrapa\nimport yaml\n",
            "requirements.txt": "# komentarz\npypdf-atrapa>=4.0\npyyaml\n-r inne.txt\n",
        },
    )
    report = skill_deps.check("pdf", root)
    assert report.requirements == ["pypdf-atrapa>=4.0", "pyyaml"]
    assert report.missing_requirements == ["pypdf-atrapa>=4.0"]
    # Import pokryty przez requirements.txt nie jest liczony drugi raz.
    assert report.missing_imports == {}
    assert report.to_install() == ["pypdf-atrapa>=4.0"]

    # Pakiet „zainstalowany” w katalogu skilla (metadane jak po pip --target).
    target = skill_deps.deps_dir("pdf")
    write(target / "pypdf_atrapa" / "__init__.py", "")
    write(
        target / "pypdf_atrapa-4.1.dist-info" / "METADATA",
        "Metadata-Version: 2.1\nName: pypdf-atrapa\nVersion: 4.1\n",
    )
    report = skill_deps.check("pdf", root)
    assert report.ok, report.summary()
    write(target / skill_deps.MARKER, json.dumps({"python": "2.7", "packages": ["pypdf-atrapa"]}))
    report = skill_deps.check("pdf", root)
    assert report.stale == "2.7" and "Pythona 2.7" in report.summary()
    assert report.to_install() == ["pypdf-atrapa>=4.0", "pyyaml"]


class FakeRun:
    def __init__(self, code: int = 0, output: bytes = b"Successfully installed x") -> None:
        self.calls: list[tuple[list[str], dict[str, str]]] = []
        self.code, self.output = code, output

    def __call__(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        self.calls.append((cmd, kwargs["env"]))
        return subprocess.CompletedProcess(cmd, self.code, self.output)


def test_install_uses_target_wheels_proxy_and_certs(
    workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = make_skill(workspace, "pdf", scripts={"scripts/main.py": "import pakiet_x\n"})
    fake = FakeRun()
    monkeypatch.setattr(skill_deps.subprocess, "run", fake)
    monkeypatch.setattr(skill_deps, "installer", lambda: ["python", "-m", "pip", "install"])
    monkeypatch.setenv("DIY_PROXY_USER", "jan")
    monkeypatch.setenv("DIY_PROXY_PASSWORD", "ta jne@")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-tajny")
    ca = write(tmp_path / "ca.pem", "x")
    network = NetworkSettings(proxy="http://proxy:8080", no_proxy=".firma.pl", ca_bundle=str(ca))
    report = skill_deps.check("pdf", root)
    assert skill_deps.install(report, network) == ["pakiet-x"]
    [(cmd, env)] = fake.calls
    target = str(skill_deps.deps_dir("pdf"))
    assert cmd[cmd.index("--target") + 1] == target
    assert cmd[cmd.index("--only-binary") + 1] == ":all:"
    assert cmd[-1] == "pakiet-x"
    assert env["HTTPS_PROXY"] == "http://jan:ta%20jne%40@proxy:8080"
    assert ".firma.pl" in env["NO_PROXY"]
    assert env["PIP_CERT"] == str(ca)
    assert "OPENAI_API_KEY" not in env
    marker = json.loads((skill_deps.deps_dir("pdf") / skill_deps.MARKER).read_text("utf-8"))
    assert marker["packages"] == ["pakiet-x"] and marker["python"] == skill_deps.python_tag()

    failing = FakeRun(code=1, output=b"ERROR: No matching distribution found for pakiet-x")
    monkeypatch.setattr(skill_deps.subprocess, "run", failing)
    with pytest.raises(skill_deps.InstallFailed, match="No matching distribution"):
        skill_deps.install(report, network)


def test_installer_falls_back_to_uv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(skill_deps.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(
        skill_deps.shutil, "which", lambda name: "/bin/uv" if name == "uv" else None
    )
    cmd = skill_deps.install_command(["x"], Path("/t"))
    assert cmd[:3] == ["/bin/uv", "pip", "install"] and "--python" in cmd
    assert "--no-input" not in cmd
    monkeypatch.setattr(skill_deps.shutil, "which", lambda name: None)
    with pytest.raises(skill_deps.InstallFailed, match="nie ma programu pip") as info:
        skill_deps.installer()
    assert "ensurepip" in (info.value.hint or "")


# --- CLI i diy doctor ---


def test_cli_deps_check_and_install(
    workspace: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    make_skill(workspace, "pdf", scripts={"scripts/main.py": "import pakiet_x\n"})
    make_skill(workspace, "notatki")
    code, out, _ = run(capsys, "skills", "deps", "--check")
    assert code == 1
    assert "BRAK  pdf" in out and "pakiet_x → pakiet pakiet-x" in out and "notatki" not in out
    code, out, _ = run(capsys, "skills", "deps", "pdf", "--json")
    data = json.loads(out)
    assert data["skills"][0]["to_install"] == ["pakiet-x"]
    code, out, err = run(capsys, "skills", "deps", "nie-ma")
    assert code != 0 and "Nie ma skilla" in err

    def fake_install(
        report: Any, network: Any, *, packages: Any = None, echo: Any = None
    ) -> list[str]:
        write(report.target / "pakiet_x" / "__init__.py", "")
        return list(packages or [])

    monkeypatch.setattr(skill_deps, "install", fake_install)
    code, out, _ = run(capsys, "skills", "deps", "pdf", "--yes")
    assert code == 0
    assert "Do zainstalowania dla pdf: pakiet-x" in out
    assert "OK    pdf" in out
    code, out, _ = run(capsys, "skills", "deps", "--check")
    assert code == 0


def test_skills_add_reports_missing_deps(
    workspace: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "zrodlo"
    write(src / "raport" / "SKILL.md", "---\nname: raport\ndescription: Raport.\n---\nx\n")
    write(src / "raport" / "scripts" / "go.py", "import pakiet_x\n")
    code, out, _ = run(capsys, "skills", "add", str(src / "raport"), "--yes")
    assert code == 0
    assert "pakiet_x" in out and "skills deps raport" in out
    assert "run_skill_script" in out


def test_doctor_warns_about_missing_deps(workspace: Path) -> None:
    make_skill(workspace, "pdf", scripts={"scripts/main.py": "import pakiet_x\n"})
    make_skill(workspace, "ok", scripts={"scripts/main.py": "import json\n"})
    reg.trust(workspace)
    report = doctor.run(workspace, offline=True)
    warns = {c.name: c for c in report.checks if c.name.startswith("Skrypty skilla")}
    assert set(warns) == {"Skrypty skilla pdf"}
    assert warns["Skrypty skilla pdf"].status == "warn"
    assert "diy skills deps pdf" in warns["Skrypty skilla pdf"].hint


# --- przepływy: approve: [run_skill_script] ---


@pytest.mark.parametrize(
    ("approve", "allow", "runs"),
    [("", "", False), ("approve: [run_skill_script]\n", "", True), ("", '["pdf"]', True)],
)
def test_flow_step_script_approval(
    workspace: Path, isolated_env: Path, approve: str, allow: str, runs: bool
) -> None:
    from diy_agent_toolkit.core import config
    from diy_agent_toolkit.core.flow_runner import FlowEngine
    from diy_agent_toolkit.core.flows import load_flow, validate

    if allow:
        write(isolated_env / "config.toml", f"[skills]\nallow = {allow}\n")
    make_skill(workspace, "pdf", scripts={"scripts/hello.py": HELLO})
    model = fake_model(
        tool_call(SCRIPT_TOOL, "c1", skill="pdf", script="scripts/hello.py"), "Gotowe"
    )
    path = write(
        workspace / "f.yaml",
        approve + "steps:\n  - id: k\n    agent: default\n    prompt: Uruchom\n",
    )
    registry = reg.load_registry(workspace, with_mcp=False, trusted=True)
    flow = load_flow(path)
    # Brak zgody nie jest ostrzeżeniem walidacji: działa wtedy lista [skills] allow.
    assert not [w for w in validate(flow, registry).warnings if SCRIPT_TOOL in w]
    result = FlowEngine(
        workspace=workspace,
        settings=config.load_settings(workspace),
        registry=registry,
        model_factory=lambda profile: model,
        sleep=lambda seconds: None,
    ).run(flow)
    assert result.ok, result.error
    out = outputs(model)
    assert ("hej" in out["c1"]) is runs
    assert ("Odrzucono" in out["c1"]) is not runs


def test_shell_sees_skill_deps_and_gets_no_pip_hint(workspace: Path) -> None:
    from diy_agent_toolkit.core.security import ShellSettings

    make_skill(workspace, "pdf")
    write(skill_deps.deps_dir("pdf") / "pakiet_skilla" / "__init__.py", "X = 'z katalogu skilla'\n")
    py = sys.executable
    model = fake_model(
        tool_call(
            "shell", "c1", command=f'"{py}" -c "import pakiet_skilla; print(pakiet_skilla.X)"'
        ),
        tool_call("shell", "c2", command=f'"{py}" -c "import reportlab_atrapa"'),
        "koniec",
    )
    sec = SecuritySettings(shell=ShellSettings(enabled=True))
    options = AgentOptions(
        workspace=workspace, skills=(entry(workspace, "pdf"),), security=sec, shell_mode="all"
    )
    run_task(build_agent(model, options), "x")
    out = outputs(model)
    assert "z katalogu skilla" in out["c1"]
    assert "diy skills deps pdf --package reportlab-atrapa" in out["c2"]
    system = str(model.prompts[0][0].content)
    assert "Nie instaluj pakietów Pythona" in system and "skilli pdf są dostępne" in system
