"""Przepływy: wyrażenia, wczytywanie YAML/@flow, walidacja i wykonanie (F-50..F-58)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import fake_model, tool_call
from diy_agent_toolkit.core import config, expr, runs
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.core.flow_runner import (
    EXIT_APPROVAL,
    EXIT_CONFIG,
    EXIT_FAILED,
    FlowEngine,
    FlowEvent,
    parse_json_output,
)
from diy_agent_toolkit.core.flows import discover_flows, find_flow, load_flow, validate
from diy_agent_toolkit.core.registry import Registry, load_registry

TOOLS = '''
from diy_agent_toolkit import tool


@tool
def powitaj(imie: str, wykrzyknik: bool = False) -> str:
    """Wita osobę."""
    return f"Cześć, {imie}" + ("!" if wykrzyknik else "")


@tool
def lista(n: int) -> list[int]:
    """Zwraca liczby od 0 do n-1."""
    return list(range(n))


@tool(risky=True)
def skasuj(nazwa: str) -> str:
    """Udaje kasowanie."""
    return "skasowano " + nazwa


@tool
def zawodne(klucz: str) -> str:
    """Pada przy pierwszym wywołaniu dla danego klucza."""
    import builtins

    licznik = builtins.__dict__.setdefault("_diy_test_licznik", {})
    licznik[klucz] = licznik.get(klucz, 0) + 1
    if licznik[klucz] < 2:
        raise RuntimeError("chwilowy błąd")
    return "udało się"
'''

STEPS_PY = """
def podwoj(x):
    return x * 2


def zlacz(a, b="-"):
    return f"{a}{b}"


def blad():
    raise ValueError("coś poszło nie tak")


ZAPIS = []


def zapisz(tekst):
    ZAPIS.append(tekst)
    return len(ZAPIS)
"""


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def registry(workspace: Path, isolated_env: Path) -> Registry:
    write(isolated_env / "tools" / "testowe.py", TOOLS)
    reg = load_registry(workspace, with_mcp=False)
    assert not reg.problems, reg.problems
    return reg


class Recorder:
    def __init__(self) -> None:
        self.events: list[FlowEvent] = []

    def __call__(self, event: FlowEvent) -> None:
        self.events.append(event)

    def kinds(self, step: str | None = None) -> list[str]:
        return [e.kind for e in self.events if step is None or e.step == step]


def engine(
    workspace: Path, registry: Registry, model: Any = None, recorder: Recorder | None = None
) -> FlowEngine:
    return FlowEngine(
        workspace=workspace,
        settings=config.load_settings(workspace),
        registry=registry,
        model_factory=(lambda profile: model) if model is not None else None,
        on_event=recorder,
        sleep=lambda seconds: None,
    )


# --- wyrażenia ---


def test_expressions_keep_types_and_interpolate() -> None:
    ctx = {"inputs": {"n": 3, "imie": "Ala"}, "steps": {"a": {"output": [1, 2]}}}
    assert expr.render("${{ inputs.n }}", ctx) == 3
    assert expr.render("${{ steps.a.output }}", ctx) == [1, 2]
    assert expr.render("n=${{ inputs.n }}, lista=${{ steps.a.output }}", ctx) == "n=3, lista=[1, 2]"
    assert expr.render({"x": ["${{ inputs.imie }}"]}, ctx) == {"x": ["Ala"]}
    assert expr.render("${{ inputs.imie }}: ${{ inputs.n }}", ctx) == "Ala: 3"
    assert expr.evaluate("len(steps.a.output) > 1 and inputs.imie == 'Ala'", ctx) is True
    assert expr.evaluate("steps.a.output[1] * 10", ctx) == 20
    assert expr.evaluate("upper(inputs.imie) if inputs.n else 'x'", ctx) == "ALA"
    assert expr.condition("inputs.n > 5", ctx) is False
    assert expr.condition("${{ inputs.n > 2 }}", ctx) is True


@pytest.mark.parametrize(
    "source",
    ["__import__('os')", "inputs.__class__", "(lambda: 1)()", "open('x')", "[x for x in y]"],
)
def test_expressions_reject_code(source: str) -> None:
    with pytest.raises(expr.ExprError):
        expr.evaluate(source, {"inputs": {}})


def test_missing_reference_names_available_keys() -> None:
    with pytest.raises(expr.Missing, match="Dostępne: a"):
        expr.evaluate("steps.b.output", {"steps": {"a": {}}})


def test_references_for_validation() -> None:
    refs = expr.references("len(steps.a.output) > inputs.n and item")
    assert ("steps", "a", "output") in refs
    assert ("inputs", "n") in refs
    assert ("item",) in refs


def test_parse_json_output_accepts_fences_and_text() -> None:
    assert parse_json_output('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_output("Oto wynik: [1, 2] gotowe") == [1, 2]
    with pytest.raises(ValueError):
        parse_json_output("brak")


# --- wczytywanie i parametry ---


def test_load_flow_and_input_schema(workspace: Path) -> None:
    path = write(
        workspace / "f.yaml",
        """
name: raport
description: Opis
inputs:
  katalog: {type: string, description: Katalog}
  limit: {type: integer, default: 5}
  tryb: {type: string, default: krotko, enum: [krotko, dlugo]}
  flaga: boolean
  liczba: 2.5
steps:
  - python: kroki.py:podwoj
    with: {x: 1}
""",
    )
    flow = load_flow(path)
    assert flow.name == "raport"
    assert flow.steps[0].id == "podwoj"
    schema = flow.input_schema()
    assert schema["required"] == ["katalog", "flaga"]
    assert schema["properties"]["limit"] == {"type": "integer", "default": 5}
    assert schema["properties"]["tryb"]["enum"] == ["krotko", "dlugo"]
    assert schema["properties"]["liczba"] == {"type": "number", "default": 2.5}
    values = flow.prepare_inputs({"katalog": "dane", "flaga": "tak", "limit": "7"})
    assert values == {"katalog": "dane", "flaga": True, "limit": 7, "tryb": "krotko", "liczba": 2.5}
    with pytest.raises(ConfigError, match="brak wymaganych parametrów: flaga"):
        flow.prepare_inputs({"katalog": "x"})
    with pytest.raises(ConfigError, match="nieznane parametry"):
        flow.prepare_inputs({"katalog": "x", "flaga": True, "inny": 1})
    with pytest.raises(ConfigError, match="limit"):
        flow.prepare_inputs({"katalog": "x", "flaga": True, "limit": "dużo"})
    with pytest.raises(ConfigError, match="spoza listy"):
        flow.prepare_inputs({"katalog": "x", "flaga": True, "tryb": "inny"})


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("steps: []", "brak kroków"),
        ("steps:\n  - id: a\n", "dokładnie jedno"),
        ("steps:\n  - {tool: a, agent: b}", "dokładnie jedno"),
        ("steps:\n  - {agent: default}", "wymaga pola prompt"),
        ("steps:\n  - {tool: a}\n  - {tool: a}", "powtarza się"),
        ("steps:\n  - {tool: a, retry: dużo}", "retry"),
        ("steps:\n  - {tool: a, on_error: ignoruj}", "on_error"),
        ("steps:\n  - {tool: a, nieznane: 1}", "nieznane pola"),
        ("kroki: []", "nieznane pola"),
        ("steps:\n  - {python: bez_dwukropka}", "plik.py:funkcja"),
        ("inputs: {a: {type: data}}\nsteps:\n  - {tool: a}", "nieznany typ"),
        ("steps: [\n", "Błąd składni YAML"),
    ],
)
def test_bad_flow_files(workspace: Path, body: str, message: str) -> None:
    path = write(workspace / "zly.yaml", body)
    with pytest.raises(ConfigError, match=message):
        load_flow(path)


def test_validate_reports_refs_tools_and_args(workspace: Path, registry: Registry) -> None:
    path = write(
        workspace / "f.yaml",
        """
inputs: {imie: string}
steps:
  - id: a
    tool: powitaj
    with: {imie: "${{ inputs.imie }}", zly_arg: 1}
  - id: b
    tool: nie_ma_takiego
  - id: c
    tool: powitaj
    with: {imie: "${{ steps.d.output }} ${{ inputs.brak }} ${{ item }}"}
  - id: d
    tool: skasuj
    with: {nazwa: x}
  - id: e
    tool: lista
  - id: f
    python: kroki.py:nie_ma
  - id: g
    agent: nieznany
    prompt: x
  - id: h
    tool: powitaj
    with: {imie: "${{ steps.a.wynik_zly }}"}
    when: "steps.a.output == 1 and cos"
""",
    )
    write(workspace / "kroki.py", STEPS_PY)
    report = validate(load_flow(path), registry)
    text = "\n".join(report.errors)
    assert "zly_arg" in text
    assert "nie_ma_takiego" in text
    assert "'d', który nie wykonał się wcześniej" in text
    assert "parametru 'brak'" in text
    assert "'item' działa tylko w krokach z for_each" in text
    assert "skasuj wymaga zgody" in text
    assert "brak wymaganych argumentów narzędzia lista: n" in text
    assert "nie ma funkcji 'nie_ma'" in text
    assert "Nie ma agenta 'nieznany'" in text
    assert "nie ma pola 'wynik_zly'" in text
    assert "nieznana nazwa 'cos'" in text
    assert not validate(load_flow(path), None).ok  # bez rejestru też sprawdza odwołania


def test_validate_ok_and_agent_warning(workspace: Path, registry: Registry) -> None:
    path = write(
        workspace / "f.yaml",
        """
inputs: {imie: {type: string, default: Ola}}
steps:
  - id: a
    tool: powitaj
    with: {imie: "${{ inputs.imie }}"}
  - id: b
    agent: default
    prompt: "Popraw: ${{ steps.a.output }}"
""",
    )
    report = validate(load_flow(path), registry)
    assert report.ok, report.errors
    assert any("write_file" in w for w in report.warnings)
    path.write_text(path.read_text(encoding="utf-8") + "approve: ['*']\n", encoding="utf-8")
    assert validate(load_flow(path), registry).warnings == []


# --- wykonanie ---


def test_tool_and_python_steps_with_refs_loop_when(workspace: Path, registry: Registry) -> None:
    write(workspace / "kroki.py", STEPS_PY)
    path = write(
        workspace / "f.yaml",
        """
name: liczby
inputs:
  n: {type: integer, default: 4}
  imie: {type: string, default: Ola}
steps:
  - id: liczby
    tool: lista
    with: {n: "${{ inputs.n }}"}
  - id: podwojone
    python: kroki.py:podwoj
    for_each: "${{ steps.liczby.output }}"
    when: "item % 2 == 1"
    with: {x: "${{ item }}"}
  - id: pominiety
    tool: powitaj
    when: "${{ inputs.n > 100 }}"
    with: {imie: x}
  - id: witaj
    tool: powitaj
    with: {imie: "${{ inputs.imie }}", wykrzyknik: true}
output:
  podwojone: "${{ steps.podwojone.output }}"
  powitanie: "${{ kroki.witaj.wynik }}"
  pominiety: "${{ steps.pominiety.status }}"
""",
    )
    recorder = Recorder()
    result = engine(workspace, registry, recorder=recorder).run(load_flow(path), {"n": "5"})
    assert result.ok, result.error
    assert result.exit_code == 0
    assert result.output == {
        "podwojone": [2, 6],
        "powitanie": "Cześć, Ola!",
        "pominiety": "skipped",
    }
    assert recorder.kinds("pominiety") == ["step", "skip"]
    assert recorder.kinds()[0] == "start" and recorder.kinds()[-1] == "end"

    # Log przebiegu (F-57).
    assert result.log_dir is not None and result.log_dir.parent == runs.runs_dir()
    data = json.loads((result.log_dir / "run.json").read_text(encoding="utf-8"))
    assert data["status"] == "ok"
    assert data["inputs"] == {"n": 5, "imie": "Ola"}
    assert [s["id"] for s in data["steps"]] == ["liczby", "podwojone", "pominiety", "witaj"]
    assert data["steps"][0]["input"] == {"n": 5}
    assert data["steps"][0]["output"] == [0, 1, 2, 3, 4]
    assert data["steps"][1]["items"] == 5
    assert all("duration_s" in s for s in data["steps"])
    assert [r.id for r in runs.iter_runs()] == [result.id]


def test_retry_then_success(workspace: Path, registry: Registry) -> None:
    path = write(
        workspace / "f.yaml",
        "steps:\n  - id: z\n    tool: zawodne\n    with: {klucz: retry1}\n"
        "    retry: {times: 2, delay: 0}\n",
    )
    recorder = Recorder()
    result = engine(workspace, registry, recorder=recorder).run(load_flow(path))
    assert result.ok and result.output == "udało się"
    assert recorder.kinds("z") == ["step", "retry", "done"]
    assert result.data["steps"][0]["attempts"] == 2


def test_failure_exit_code_handlers_and_continue(workspace: Path, registry: Registry) -> None:
    write(workspace / "kroki.py", STEPS_PY)
    path = write(
        workspace / "f.yaml",
        """
steps:
  - id: miekki
    python: kroki.py:blad
    on_error: continue
  - id: twardy
    python: kroki.py:blad
    on_error:
      - id: powiadom
        python: kroki.py:zapisz
        with: {tekst: "${{ error.step }}: ${{ error.message }}"}
  - id: nigdy
    python: kroki.py:podwoj
    with: {x: 1}
on_error:
  - id: globalny
    python: kroki.py:zapisz
    with: {tekst: "przepływ padł"}
""",
    )
    result = engine(workspace, registry).run(load_flow(path))
    assert result.status == "error"
    assert result.exit_code == EXIT_FAILED
    assert "Krok twardy: ValueError: coś poszło nie tak" in (result.error or "")
    ids = [(s["id"], s["status"]) for s in result.data["steps"]]
    assert ids == [
        ("miekki", "error"),
        ("twardy", "error"),
        ("powiadom", "ok"),
        ("globalny", "ok"),
    ]
    assert result.data["steps"][2]["input"] == {"tekst": "twardy: ValueError: coś poszło nie tak"}
    assert result.data["steps"][2]["handler_for"] == "twardy"
    saved = json.loads((result.log_dir / "run.json").read_text(encoding="utf-8"))  # type: ignore[operator]
    assert saved["status"] == "error" and saved["exit_code"] == EXIT_FAILED


def test_bad_expression_is_config_error(workspace: Path, registry: Registry) -> None:
    path = write(
        workspace / "f.yaml",
        "steps:\n  - id: a\n    tool: powitaj\n    with: {imie: '${{ steps.nie.output }}'}\n",
    )
    result = engine(workspace, registry).run(load_flow(path))
    assert result.exit_code == EXIT_CONFIG
    assert "nie ma klucza 'nie'" in (result.error or "")


def test_risky_tool_needs_approval_in_file(workspace: Path, registry: Registry) -> None:
    body = "steps:\n  - id: k\n    tool: skasuj\n    with: {nazwa: plik}\n"
    path = write(workspace / "f.yaml", body)
    result = engine(workspace, registry).run(load_flow(path))
    assert result.status == "approval"
    assert result.exit_code == EXIT_APPROVAL
    assert "approve: [skasuj]" in (result.hint or "")
    path.write_text(body + "approve: [skas*]\n", encoding="utf-8")
    result = engine(workspace, registry).run(load_flow(path))
    assert result.ok and result.output == "skasowano plik"


def test_agent_step_runs_tools_and_logs_calls(workspace: Path, registry: Registry) -> None:
    model = fake_model(
        tool_call("powitaj", imie="Ala"),
        '```json\n{"powitanie": "Cześć, Ala", "ok": true}\n```',
    )
    path = write(
        workspace / "f.yaml",
        """
inputs: {imie: string}
steps:
  - id: agent
    agent: default
    prompt: "Przywitaj ${{ inputs.imie }}"
    tools: [powitaj]
    format: json
output: "${{ steps.agent.output.powitanie }}"
""",
    )
    recorder = Recorder()
    result = engine(workspace, registry, model, recorder).run(load_flow(path), {"imie": "Ala"})
    assert result.ok, result.error
    assert result.output == "Cześć, Ala"
    step = result.data["steps"][0]
    assert step["input"] == "Przywitaj Ala"
    assert step["tool_calls"] == [{"name": "powitaj", "args": {"imie": "Ala"}}]
    assert step["agent"] == "default"
    assert "tool_call" in recorder.kinds("agent")
    # Model dostał prompt z podstawionym parametrem.
    assert "Przywitaj Ala" in str(model.prompts[0][-1].content)


def test_agent_write_without_approval_stops_flow(workspace: Path, registry: Registry) -> None:
    model = fake_model(tool_call("write_file", file_path="/a.txt", content="x"), "Zapisane")
    path = write(
        workspace / "f.yaml",
        "steps:\n  - id: zapis\n    agent: default\n    prompt: Zapisz plik\n",
    )
    result = engine(workspace, registry, model).run(load_flow(path))
    assert result.status == "approval", result.error
    assert result.exit_code == EXIT_APPROVAL
    assert "write_file" in (result.error or "")
    assert not (workspace / "a.txt").exists()


def test_agent_write_with_approval(workspace: Path, registry: Registry) -> None:
    model = fake_model(tool_call("write_file", file_path="/a.txt", content="x"), "Zapisane")
    path = write(
        workspace / "f.yaml",
        "approve: [write_file]\nsteps:\n  - id: zapis\n    agent: default\n"
        "    prompt: Zapisz plik\n",
    )
    result = engine(workspace, registry, model).run(load_flow(path))
    assert result.ok, result.error
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "x"


def test_agent_step_prompt_says_no_human_and_lists_approvals(
    workspace: Path, registry: Registry
) -> None:
    """Skill każący pytać o potwierdzenie nie może zatrzymać przepływu pytaniem (F-55)."""
    model = fake_model("Gotowe")
    path = write(
        workspace / "f.yaml",
        "steps:\n  - id: k\n    agent: default\n    prompt: Księguj\n"
        "    approve: [skasuj, write_file]\n",
    )
    result = engine(workspace, registry, model).run(load_flow(path))
    assert result.ok, result.error
    system = model.prompts[0][0].text
    assert "TRYB AUTOMATYCZNY" in system
    assert "Nie pytaj o zgodę" in system
    granted = next(line for line in system.splitlines() if "zatwierdził z góry" in line)
    assert "skasuj" in granted and "write_file" in granted
    # Lista narzędzi bez zgody zniechęca agenta do próby; zamiast kodu 4 byłby „sukces”.
    assert "edit_file" not in system.split("TRYB AUTOMATYCZNY")[1]
    assert "po prostu je wywołaj" in system


# --- przepływ w Pythonie (F-52) ---

PY_FLOW = '''
from typing import Annotated, Literal

from diy_agent_toolkit import flow


@flow(approve=["skasuj"])
def porzadki(
    imie: Annotated[str, "Kogo przywitać"],
    ile: int = 2,
    tryb: Literal["a", "b"] = "a",
    *,
    ctx,
) -> dict:
    """Wita i sprząta."""
    powitanie = ctx.tool("powitaj", imie=imie)
    liczby = ctx.tool("lista", n=ile)
    ctx.log("policzono")
    suma = ctx.step("suma", sum, liczby)
    ctx.tool("skasuj", nazwa="tmp")
    odpowiedz = ctx.agent(f"Oceń: {powitanie}")
    return {"powitanie": powitanie, "suma": suma, "tryb": tryb, "agent": odpowiedz}


@flow(name="drugi")
def inny(ctx) -> str:
    return "drugi"
'''


def test_python_flow_runs_as_langgraph_with_logged_steps(
    workspace: Path, registry: Registry
) -> None:
    path = write(workspace / "flows.py", PY_FLOW)
    flow = load_flow(path, "porzadki")
    assert flow.kind == "python"
    assert flow.description == "Wita i sprząta."
    schema = flow.input_schema()
    assert schema["required"] == ["imie"]
    assert schema["properties"]["imie"] == {"type": "string", "description": "Kogo przywitać"}
    assert schema["properties"]["tryb"]["enum"] == ["a", "b"]
    with pytest.raises(ConfigError, match="kilka przepływów"):
        load_flow(path)

    model = fake_model("Bardzo dobrze")
    result = engine(workspace, registry, model).run(flow, {"imie": "Ala", "ile": "3"})
    assert result.ok, result.error
    assert result.output == {
        "powitanie": "Cześć, Ala",
        "suma": 3,
        "tryb": "a",
        "agent": "Bardzo dobrze",
    }
    ids = [s["id"] for s in result.data["steps"]]
    assert ids == ["powitaj", "lista", "suma", "skasuj", "agent-default"]
    assert result.data["notes"] == ["policzono"]


def test_python_flow_error_and_missing_approval(workspace: Path, registry: Registry) -> None:
    path = write(
        workspace / "flows.py",
        "from diy_agent_toolkit import flow\n\n"
        "@flow\ndef zly(*, ctx):\n    ctx.tool('skasuj', nazwa='x')\n\n"
        "@flow\ndef pada(*, ctx):\n    ctx.tool('powitaj', imie='a')\n    raise KeyError('x')\n",
    )
    result = engine(workspace, registry).run(load_flow(path, "zly"))
    assert result.exit_code == EXIT_APPROVAL
    result = engine(workspace, registry).run(load_flow(path, "pada"))
    assert result.exit_code == EXIT_FAILED
    assert "KeyError" in (result.error or "")


# --- katalogi przepływów ---


def test_discover_flows_respects_trust(workspace: Path, isolated_env: Path) -> None:
    write(isolated_env / "flows" / "globalny.yaml", "steps:\n  - {python: a.py:b}\n")
    write(workspace / ".diy" / "flows" / "projektowy.yaml", "name: proj\nsteps:\n  - {tool: x}\n")
    write(workspace / ".diy" / "flows" / "zepsuty.yaml", "steps: 1\n")
    write(workspace / ".diy" / "flows" / "py.py", PY_FLOW)
    assert set(discover_flows(workspace, trusted=False)) == {"globalny"}
    found = discover_flows(workspace, trusted=True)
    assert set(found) == {"globalny", "proj", "zepsuty", "porzadki", "drugi"}
    assert found["zepsuty"].error
    assert found["porzadki"].load().name == "porzadki"
    with pytest.raises(ConfigError, match="Nie ma przepływu"):
        find_flow("nie-ma", workspace)
    assert find_flow("globalny", workspace).name == "globalny"
    assert find_flow(".diy/flows/py.py:drugi", workspace).name == "drugi"


# --- komendy powłoki w krokach agenta (etap 4b, F-41) ---


def _enable_shell(home: Path, allow: str = '["echo ala"]') -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(
        f"[shell]\nenabled = true\nallow = {allow}\n", encoding="utf-8"
    )


@pytest.mark.parametrize(("approve", "kot_runs"), [("", False), ("approve: [shell]\n", True)])
def test_agent_step_shell_allowlist_or_approval(
    workspace: Path, registry: Registry, isolated_env: Path, approve: str, kot_runs: bool
) -> None:
    _enable_shell(isolated_env)
    model = fake_model(
        tool_call("shell", "c1", command="echo ala"),
        tool_call("shell", "c2", command="echo kot"),
        "Gotowe",
    )
    path = write(
        workspace / "f.yaml",
        approve + "steps:\n  - id: k\n    agent: default\n    prompt: Uruchom\n",
    )
    result = engine(workspace, registry, model).run(load_flow(path))
    # Komenda spoza listy nie przerywa przebiegu (kod 4): agent dostaje odmowę.
    assert result.ok, result.error
    outputs = [m.content for m in model.prompts[-1] if m.type == "tool"]
    assert "ala" in str(outputs[0])
    assert ("Odrzucono" in str(outputs[1])) is not kot_runs
    from diy_agent_toolkit.core import toollog

    assert [e["source"] for e in toollog.read_entries()] == ["flow", "flow"]


def test_tool_step_is_logged(workspace: Path, registry: Registry) -> None:
    from diy_agent_toolkit.core import toollog

    path = write(
        workspace / "f.yaml", "steps:\n  - id: a\n    tool: powitaj\n    with: {imie: Ala}\n"
    )
    assert engine(workspace, registry).run(load_flow(path)).ok
    entries = toollog.read_entries()
    assert [(e["tool"], e["source"], e["status"]) for e in entries] == [("powitaj", "flow", "ok")]
    assert entries[0]["agent"] == "f"
