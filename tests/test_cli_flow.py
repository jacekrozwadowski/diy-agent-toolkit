"""CLI przepływów: diy run plik.yaml, diy flow ..., diy new flow (F-54..F-59)."""

from __future__ import annotations

import json
from pathlib import Path
from shlex import quote as q

import pytest

from conftest import FakeToolModel, fake_model, plain, tool_call
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.cli.flow_cmd import schedule_lines
from diy_agent_toolkit.core import providers
from diy_agent_toolkit.core.flows import load_flow

TOOLS = '''
from diy_agent_toolkit import tool


@tool
def powitaj(imie: str) -> str:
    """Wita osobę."""
    return f"Cześć, {imie}"


@tool(risky=True)
def skasuj(nazwa: str) -> str:
    """Udaje kasowanie."""
    return "skasowano " + nazwa
'''

FLOW = """
name: witaj
description: Wita osobę
inputs:
  imie: {type: string, description: Kogo}
  razy: {type: integer, default: 1}
steps:
  - id: a
    tool: powitaj
    with: {imie: "${{ inputs.imie }}"}
output: "${{ steps.a.output }} x${{ inputs.razy }}"
"""


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def tools(isolated_env: Path) -> Path:
    return write(isolated_env / "tools" / "testowe.py", TOOLS)


@pytest.fixture
def use_model(monkeypatch: pytest.MonkeyPatch) -> list[FakeToolModel]:
    models: list[FakeToolModel] = []

    def build(profile: object, network: object = None) -> FakeToolModel:
        return models.pop(0)

    monkeypatch.setattr(providers, "build_chat_model", build)
    return models


def test_diy_run_yaml_with_inputs(
    workspace: Path, tools: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(workspace / "witaj.yaml", FLOW)
    assert main(["run", "witaj.yaml", "--input", "imie=Ala", "-i", "razy=3"]) == 0
    out, err = capsys.readouterr()
    assert out.strip() == "Cześć, Ala x3"
    assert "▶ a (tool powitaj)" in err
    assert "✓ a" in err


def test_diy_run_input_file_json_and_quiet(
    workspace: Path, tools: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(workspace / "witaj.yaml", FLOW)
    write(workspace / "dane.json", json.dumps({"imie": "Ola", "razy": 2}))
    code = main(["run", "witaj.yaml", "--input-file", "dane.json", "-i", "razy=5", "--json", "-q"])
    assert code == 0
    out, err = capsys.readouterr()
    data = json.loads(out)
    assert data["ok"] is True
    assert data["output"] == "Cześć, Ola x5"
    assert data["steps"][0]["id"] == "a"
    assert Path(data["log"]).is_file()
    assert err == ""


def test_diy_run_missing_input_exit_2(
    workspace: Path, tools: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(workspace / "witaj.yaml", FLOW)
    assert main(["run", "witaj.yaml"]) == 2
    err = capsys.readouterr().err
    assert "brak wymaganych parametrów: imie" in err
    assert "--input imie=..." in err


def test_diy_run_approval_exit_4_and_runs_history(
    workspace: Path, tools: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(workspace / "kasuj.yaml", "steps:\n  - {id: k, tool: skasuj, with: {nazwa: x}}\n")
    assert main(["run", "kasuj.yaml"]) == 4
    err = capsys.readouterr().err
    assert "wymaga zgody" in err
    assert "Log przebiegu:" in err
    assert main(["flow", "runs"]) == 0
    out = plain(capsys.readouterr().out)
    assert "kasuj" in out and "brak zgody" in out
    run_id = out.split()[0]
    assert main(["flow", "runs", run_id[:15]]) == 0
    details = plain(capsys.readouterr().out)
    assert "k (tool skasuj): brak zgody" in details
    assert main(["flow", "runs", "--json", "--flow", "kasuj"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["status"] == "approval"


def test_run_task_with_py_name_is_not_a_flow(
    workspace: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(providers, "build_chat_model", lambda p, n=None: fake_model("Dobrze"))
    assert main(["run", "popraw błąd w main.py", "-q"]) == 0
    assert capsys.readouterr().out.strip() == "Dobrze"
    assert main(["run", "napisz", "zadanie", "--input", "a=b"]) == 2
    assert main(["run", "nie-ma-przeplywu", "--input", "a=b"]) == 2
    assert "Nie ma przepływu 'nie-ma-przeplywu'" in capsys.readouterr().err


def test_flow_validate(workspace: Path, tools: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(workspace / "witaj.yaml", FLOW)
    assert main(["flow", "validate", "witaj.yaml"]) == 0
    assert "jest poprawny" in capsys.readouterr().out
    write(workspace / "zly.yaml", "steps:\n  - {id: a, tool: nie_ma}\n")
    assert main(["flow", "validate", "zly.yaml"]) == 2
    assert "nie ma narzędzia 'nie_ma'" in capsys.readouterr().out
    assert main(["flow", "validate", "zly.yaml", "--no-tools"]) == 0
    write(workspace / "skladnia.yaml", "steps: [\n")
    assert main(["flow", "validate", "skladnia.yaml"]) == 2
    assert "Błąd składni YAML" in capsys.readouterr().err


def test_flow_show_and_list(
    workspace: Path, isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(isolated_env / "flows" / "witaj.yaml", FLOW)
    assert main(["flow", "list"]) == 0
    assert "witaj" in capsys.readouterr().out
    assert main(["flow", "show", "witaj", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["input_schema"]["required"] == ["imie"]
    assert main(["flow", "show", "witaj"]) == 0
    out = capsys.readouterr().out
    assert "imie: string, wymagany · Kogo" in out
    assert "1. a: tool powitaj" in out


def test_schedule_cron_and_windows(workspace: Path) -> None:
    flow = load_flow(write(workspace / "witaj.yaml", FLOW))
    lines = schedule_lines(
        flow,
        workspace,
        at="7:30",
        days="pn,śr,pt",
        inputs=["imie=Ala"],
        system="all",
        command=["/opt/diy/bin/diy"],
    )
    cron = next(line for line in lines if line.startswith("30 7"))
    assert cron.startswith("30 7 * * 1,3,5 cd ")
    # Na Windows ścieżki z \ są w cudzysłowach (shlex.quote), więc porównujemy tak samo.
    expected = f"/opt/diy/bin/diy run {q(str(flow.path))} -q -C {q(str(workspace))}"
    assert f"{expected} --input imie=Ala" in cron
    assert "cron.log" in cron
    win = next(line for line in lines if line.startswith("schtasks"))
    assert '/TN "diy\\witaj"' in win
    assert "/SC WEEKLY /D MON,WED,FRI /ST 07:30 /F" in win
    every = schedule_lines(flow, workspace, every="15m", system="all", command=["diy"])
    assert any(line.startswith("*/15 * * * * ") for line in every)
    assert any("/SC MINUTE /MO 15" in line for line in every)


def test_schedule_cli_checks_inputs(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(workspace / "witaj.yaml", FLOW)
    assert main(["flow", "schedule", "witaj.yaml"]) == 2
    assert "imie" in capsys.readouterr().err
    assert main(["flow", "schedule", "witaj.yaml", "-i", "imie=A", "--system", "cron"]) == 0
    assert "0 7 * * *" in capsys.readouterr().out
    assert main(["flow", "schedule", "witaj.yaml", "-i", "imie=A", "--at", "25:00"]) == 2


def test_new_flow_template_validates_and_runs(
    workspace: Path, capsys: pytest.CaptureFixture[str], use_model: list[FakeToolModel]
) -> None:
    assert main(["new", "flow", "notatka"]) == 0
    path = workspace / ".diy" / "flows" / "notatka.yaml"
    assert path.is_file()
    capsys.readouterr()
    assert main(["flow", "validate", "notatka"]) == 0
    assert "Uwaga" not in capsys.readouterr().out
    use_model.append(
        fake_model(
            "Koty są miłe.",
            tool_call("write_file", file_path="/notatki/kot.md", content="Koty są miłe."),
            "notatki/kot.md",
        )
    )
    assert main(["run", str(path), "-i", "temat=kot", "-q"]) == 0
    assert capsys.readouterr().out.strip() == "notatki/kot.md"
    assert (workspace / "notatki" / "kot.md").read_text(encoding="utf-8") == "Koty są miłe."
    assert main(["new", "flow", "notatka"]) == 2  # już istnieje


def test_new_flow_python_template(
    workspace: Path, capsys: pytest.CaptureFixture[str], use_model: list[FakeToolModel]
) -> None:
    assert main(["new", "flow", "notatka", "--python"]) == 0
    path = workspace / ".diy" / "flows" / "notatka.py"
    flow = load_flow(path)
    assert flow.name == "notatka" and list(flow.inputs) == ["temat", "zdania"]
    use_model.append(fake_model("", "nic"))
    capsys.readouterr()
    assert main(["run", str(path), "-i", "temat=kot", "-q"]) == 0
    assert capsys.readouterr().out.strip() == "Agent nie zwrócił tekstu."


def test_new_flow_from_description(
    workspace: Path,
    tools: Path,
    capsys: pytest.CaptureFixture[str],
    use_model: list[FakeToolModel],
) -> None:
    bad = "```yaml\nname: powitanie\nsteps:\n  - {id: a, tool: nie_ma}\n```"
    good = (
        "Proszę:\n```yaml\nname: powitanie\ninputs: {imie: string}\nsteps:\n"
        '  - id: a\n    tool: powitaj\n    with: {imie: "${{ inputs.imie }}"}\n```'
    )
    model = fake_model(bad, good)
    use_model.append(model)
    assert main(["new", "flow", "powitanie", "--opis", "Przywitaj osobę narzędziem"]) == 0
    path = workspace / ".diy" / "flows" / "powitanie.yaml"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Przepływ napisany przez agenta-konstruktora")
    assert "tool: powitaj" in text
    err = capsys.readouterr().err
    assert "Próba 1: 1 błędów" in err
    # Model dostał katalog narzędzi i listę błędów do poprawy.
    assert "powitaj" in str(model.prompts[0][0].content)
    assert "nie ma narzędzia 'nie_ma'" in str(model.prompts[1][-1].content)
    assert main(["run", "powitanie", "-i", "imie=Ala", "-q"]) == 0
    assert capsys.readouterr().out.strip() == "Cześć, Ala"


def test_new_flow_from_description_gives_up(
    workspace: Path, capsys: pytest.CaptureFixture[str], use_model: list[FakeToolModel]
) -> None:
    use_model.append(fake_model("nie wiem", "nadal nie", "dalej nie"))
    assert main(["new", "flow", "x", "--opis", "coś"]) == 2
    assert "po 3 próbach" in capsys.readouterr().err
    assert not (workspace / ".diy" / "flows" / "x.yaml").exists()
