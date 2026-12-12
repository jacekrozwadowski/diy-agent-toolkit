"""``diy flow``: przepływy (automatyzacje) z plików YAML i funkcji ``@flow`` (F-50..F-58).

``diy run plik.yaml`` to skrót od ``diy flow run plik.yaml``.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer

from diy_agent_toolkit import COMMAND_NAME
from diy_agent_toolkit.cli._common import eprint, guarded, load_cli_registry, registry_notes
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.flow_runner import FlowEvent, FlowRun
    from diy_agent_toolkit.core.flows import Flow
    from diy_agent_toolkit.core.registry import Registry

app = typer.Typer(
    help=tr("Przepływy (automatyzacje): uruchamianie, sprawdzanie, historia, harmonogram."),
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)

FlowArg = Annotated[
    str,
    typer.Argument(
        metavar=tr("PRZEPŁYW"),
        help=tr("Plik .yaml/.py (plik.py:nazwa) albo nazwa przepływu z .diy/flows/."),
        show_default=False,
    ),
]
WorkspaceOpt = Annotated[
    Path | None,
    typer.Option("--workspace", "-C", help=tr("Katalog roboczy (domyślnie bieżący).")),
]
InputOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--input",
        "-i",
        metavar=tr("KLUCZ=WARTOŚĆ"),
        help=tr("Parametr wejściowy (można powtarzać)."),
    ),
]
InputFileOpt = Annotated[
    Path | None,
    typer.Option(
        "--input-file", metavar=tr("PLIK.json"), help=tr("Parametry z pliku JSON (obiekt).")
    ),
]

STATUS_LABELS = {
    "ok": "ok",
    "error": tr("błąd"),
    "approval": tr("brak zgody"),
    "cancelled": tr("przerwany"),
    "running": tr("w toku"),
}


def _workspace(path: Path | None) -> Path:
    workspace = (path or Path.cwd()).resolve()
    if not workspace.is_dir():
        raise ConfigError(
            tr("Katalog roboczy {workspace} nie istnieje.").format(workspace=workspace)
        )
    return workspace


def parse_inputs(pairs: Sequence[str] | None, input_file: Path | None) -> dict[str, Any]:
    """``--input-file`` (JSON), potem ``--input klucz=wartość`` (wygrywa przy powtórzeniu)."""
    values: dict[str, Any] = {}
    if input_file is not None:
        if str(input_file) == "-":
            text = sys.stdin.read()
        else:
            try:
                text = input_file.read_text(encoding="utf-8-sig")
            except OSError as exc:
                raise ConfigError(
                    tr("Nie da się odczytać {input_file}: {strerror}.").format(
                        input_file=input_file, strerror=exc.strerror
                    )
                ) from None
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ConfigError(
                tr("Plik {input_file} nie jest poprawnym JSON-em: {exc}.").format(
                    input_file=input_file, exc=exc
                )
            ) from None
        if not isinstance(data, dict):
            raise ConfigError(
                tr('Plik {input_file} musi zawierać obiekt JSON {{"klucz": ...}}.').format(
                    input_file=input_file
                )
            )
        values.update(data)
    for pair in pairs or []:
        key, sep, value = pair.partition("=")
        if not sep or not key.strip():
            raise ConfigError(
                tr("Zły parametr {pair!r}.").format(pair=pair),
                hint=tr("Użyj postaci --input klucz=wartość."),
            )
        values[key.strip()] = value
    return values


def _load_flow(ref: str, workspace: Path) -> Flow:
    from diy_agent_toolkit.core.flows import find_flow

    return find_flow(ref, workspace)


def _registry(workspace: Path) -> Registry:
    from diy_agent_toolkit.core import config

    config.load_env_files(workspace)
    settings = config.load_settings(workspace)
    return load_cli_registry(workspace, settings, ask=False)


def _show_event(event: FlowEvent) -> None:
    kind = event.kind
    if kind == "start":
        eprint(
            tr("Przepływ {text} · przebieg {get}").format(
                text=event.text, get=event.data.get("run_id")
            )
        )
    elif kind == "step":
        eprint(f"▶ {event.text}")
    elif kind == "done":
        duration = event.data.get("duration_s")
        took = f" ({duration:.1f} s)" if isinstance(duration, (int, float)) else ""
        eprint(f"  ✓ {event.step}{took}: {event.text}")
    elif kind == "skip":
        eprint(tr("  ↷ {step} pominięty ({text})").format(step=event.step, text=event.text))
    elif kind == "retry":
        eprint(
            tr("  ↻ {step}: {text}; próba {get}/{get2} za {get3:.0f} s").format(
                step=event.step,
                text=event.text,
                get=event.data.get("attempt"),
                get2=event.data.get("of"),
                get3=event.data.get("delay", 0),
            )
        )
    elif kind == "fail":
        text = event.text.removeprefix(tr("Krok {step}: ").format(step=event.step))
        eprint(f"  ✗ {event.step}: {text}")
    elif kind == "continue":
        eprint(tr("  → {step}: błąd pominięty (on_error: continue)").format(step=event.step))
    elif kind == "tool_call":
        eprint(f"    → {event.text}")
    elif kind == "note":
        eprint(f"  · {event.text}")


def _print_output(value: Any) -> None:
    if value is None:
        return
    if isinstance(value, str):
        print(value)
    else:
        print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def run_flow_cli(
    ref: str,
    *,
    inputs: Sequence[str] | None = None,
    input_file: Path | None = None,
    workspace_opt: Path | None = None,
    profile_name: str | None = None,
    model_name: str | None = None,
    as_json: bool = False,
    quiet: bool = False,
) -> int:
    """Wspólna część ``diy run plik.yaml`` i ``diy flow run`` (F-54, F-55)."""
    from diy_agent_toolkit.core import config, usage
    from diy_agent_toolkit.core.flow_runner import FlowEngine

    usage.set_source("flow")  # kalkulator kosztów (F-09)
    workspace = _workspace(workspace_opt)
    values = parse_inputs(inputs, input_file)
    config.load_env_files(workspace)
    settings = config.load_settings(workspace)
    flow = _load_flow(ref, workspace)
    # Sprawdzamy parametry, zanim wczytamy narzędzia (szybki błąd przy literówce).
    flow.prepare_inputs(values)
    # Tryb bez człowieka: nie pytamy o zaufanie, obcy kod projektu jest pomijany (N-23).
    registry = load_cli_registry(workspace, settings, ask=False)
    for note in registry_notes(registry):
        eprint(note)
    engine = FlowEngine(
        workspace=workspace,
        settings=settings,
        registry=registry,
        on_event=None if quiet else _show_event,
        profile=profile_name,
        model=model_name,
    )
    result = engine.run(flow, values)
    if as_json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2, default=str))
    elif result.ok:
        _print_output(result.output)
    if not result.ok:
        _report_failure(result)
    return result.exit_code


def _report_failure(result: FlowRun) -> None:
    eprint(tr("Błąd: {error}").format(error=result.error))
    if result.hint:
        eprint(tr("Podpowiedź: {hint}").format(hint=result.hint))
    if result.log_dir is not None:
        eprint(tr("Log przebiegu: {log_dir}").format(log_dir=result.log_dir))


@app.command("run", help=tr("Uruchom przepływ bez człowieka (to samo co diy run plik.yaml)."))
@guarded
def run(
    ref: FlowArg,
    inputs: InputOpt = None,
    input_file: InputFileOpt = None,
    workspace_opt: WorkspaceOpt = None,
    profile_name: Annotated[
        str | None, typer.Option("--profile", "-p", help=tr("Profil modelu dla kroków agent."))
    ] = None,
    model_name: Annotated[
        str | None, typer.Option("--model", "-m", help=tr("Model dla kroków agent."))
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help=tr("Wynik i kroki jako JSON."))] = False,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help=tr("Bez postępu na stderr."))
    ] = False,
) -> int:
    return run_flow_cli(
        ref,
        inputs=inputs,
        input_file=input_file,
        workspace_opt=workspace_opt,
        profile_name=profile_name,
        model_name=model_name,
        as_json=as_json,
        quiet=quiet,
    )


@app.command(
    "validate", help=tr("Sprawdź przepływ bez uruchamiania: składnia, narzędzia, odwołania.")
)
@guarded
def validate(
    ref: FlowArg,
    workspace_opt: WorkspaceOpt = None,
    no_tools: Annotated[
        bool,
        typer.Option("--no-tools", help=tr("Nie wczytuj narzędzi (sprawdź tylko plik).")),
    ] = False,
) -> int:
    from diy_agent_toolkit.core.flows import validate as check

    workspace = _workspace(workspace_opt)
    flow = _load_flow(ref, workspace)
    registry = None if no_tools else _registry(workspace)
    if registry is not None:
        for note in registry_notes(registry):
            eprint(note)
    report = check(flow, registry)
    for warning in report.warnings:
        print(tr("Uwaga: {warning}").format(warning=warning))
    if not report.ok:
        for error in report.errors:
            print(tr("Błąd: {error}").format(error=error))
        print(
            tr("Przepływ {name}: {errors} błędów.").format(
                name=flow.name, errors=len(report.errors)
            )
        )
        return 2
    steps = (
        tr("liczba kroków: {steps}").format(steps=len(flow.steps))
        if flow.func is None
        else "funkcja @flow"
    )
    print(
        tr("Przepływ {name} jest poprawny ({steps}, parametry: {x}).").format(
            name=flow.name, steps=steps, x=", ".join(flow.inputs) or tr("brak")
        )
    )
    return 0


@app.command("show", help=tr("Opis przepływu: parametry wejściowe, kroki i schemat JSON."))
@guarded
def show(
    ref: FlowArg,
    workspace_opt: WorkspaceOpt = None,
    as_json: Annotated[bool, typer.Option("--json", help=tr("Jako JSON."))] = False,
) -> int:
    workspace = _workspace(workspace_opt)
    flow = _load_flow(ref, workspace)
    if as_json:
        data = {
            "name": flow.name,
            "description": flow.description,
            "file": str(flow.path),
            "kind": flow.kind,
            "input_schema": flow.input_schema(),
            "steps": [{"id": s.id, "type": s.kind, "target": s.target} for s in flow.steps],
            "approve": list(flow.approve),
        }
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return 0
    print(f"{flow.name} ({flow.kind}, {flow.path})")
    if flow.description:
        print(f"  {flow.description}")
    print(tr("Parametry:"))
    if not flow.inputs:
        print(tr("  (brak)"))
    for spec in flow.inputs.values():
        default = (
            "wymagany"
            if spec.required
            else tr("domyślnie {default!r}").format(default=spec.default)
        )
        desc = f" · {spec.description}" if spec.description else ""
        print(f"  {spec.name}: {spec.type}, {default}{desc}")
    if flow.steps:
        print(tr("Kroki:"))
        for number, step in enumerate(flow.steps, start=1):
            extra = []
            if step.when is not None:
                extra.append("when")
            if step.for_each is not None:
                extra.append("for_each")
            if step.retry.retries:
                extra.append(f"retry {step.retry.retries}")
            if step.on_error != "fail" or step.handlers:
                extra.append("on_error")
            more = f" [{', '.join(extra)}]" if extra else ""
            print(f"  {number}. {step.id}: {step.kind} {step.target}{more}")
    if flow.approve:
        print(tr("Zgody: {x}").format(x=", ".join(flow.approve)))
    return 0


@app.command("list", help=tr("Przepływy z .diy/flows/ (projekt) i ~/.diy/flows/ (użytkownik)."))
@guarded
def list_flows(
    workspace_opt: WorkspaceOpt = None,
    as_json: Annotated[bool, typer.Option("--json", help=tr("Jako JSON."))] = False,
) -> int:
    from diy_agent_toolkit.core import registry as reg
    from diy_agent_toolkit.core.flows import discover_flows

    workspace = _workspace(workspace_opt)
    flows = discover_flows(workspace)
    if as_json:
        data = [
            {
                "name": f.name,
                "scope": f.scope,
                "file": str(f.path),
                "description": f.description,
                "error": f.error,
            }
            for f in flows.values()
        ]
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    if not flows:
        print(
            tr("Brak przepływów. Nowy: {COMMAND_NAME} new flow <nazwa>.").format(
                COMMAND_NAME=COMMAND_NAME
            )
        )
    else:
        width = max(len(name) for name in flows)
        for ref in sorted(flows.values(), key=lambda f: f.name):
            text = tr("BŁĄD: {error}").format(error=ref.error) if ref.error else ref.description
            print(f"  {ref.name.ljust(width)}  {tr(ref.scope):<11} {text}")
    flows_dir = workspace / ".diy" / "flows"
    if flows_dir.is_dir() and any(flows_dir.iterdir()) and not reg.is_trusted(workspace):
        eprint(
            tr(
                "Uwaga: przepływy projektu (.diy/flows/) są ukryte, bo katalog nie "
                "jest zaufany. Zaufaj mu: {COMMAND_NAME} tools trust"
            ).format(COMMAND_NAME=COMMAND_NAME)
        )
    return 0


def _duration(value: float | None) -> str:
    if value is None:
        return "-"
    if value < 60:
        return f"{value:.1f} s"
    return f"{int(value // 60)} min {int(value % 60)} s"


@app.command("runs", help=tr("Historia przebiegów (log w ~/.diy/runs/) albo szczegóły jednego."))
@guarded
def runs_cmd(
    run_id: Annotated[
        str | None,
        typer.Argument(help=tr("Id przebiegu (lub jego początek), żeby zobaczyć szczegóły.")),
    ] = None,
    flow_name: Annotated[
        str | None, typer.Option("--flow", "-f", help=tr("Tylko przebiegi tego przepływu."))
    ] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help=tr("Ile ostatnich pokazać."))] = 20,
    as_json: Annotated[bool, typer.Option("--json", help=tr("Jako JSON."))] = False,
) -> int:
    from itertools import islice

    from diy_agent_toolkit.core import runs

    if run_id is not None:
        info = runs.get_run(run_id)
        if as_json:
            print(json.dumps(info.data, ensure_ascii=False, indent=2, default=str))
            return 0
        _print_run(info)
        return 0
    items = list(islice(runs.iter_runs(flow_name), max(limit, 1)))
    if as_json:
        print(
            json.dumps(
                [
                    {
                        "id": r.id,
                        "flow": r.flow,
                        "status": r.status,
                        "started": r.started,
                        "duration_s": r.duration,
                        "error": r.data.get("error"),
                    }
                    for r in items
                ],
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if not items:
        print(tr("Brak przebiegów w {runs_dir}.").format(runs_dir=runs.runs_dir()))
        return 0
    width = max(len(r.id) for r in items)
    for info in items:
        status = STATUS_LABELS.get(info.status, info.status)
        error = info.data.get("error")
        tail = f"  {str(error)[:70]}" if error else ""
        print(f"  {info.id.ljust(width)}  {status:<10} {_duration(info.duration):>9}{tail}")
    print(
        tr("Szczegóły: {COMMAND_NAME} flow runs <id>. Logi: {runs_dir}").format(
            COMMAND_NAME=COMMAND_NAME, runs_dir=runs.runs_dir()
        )
    )
    return 0


def _print_run(info: Any) -> None:
    data = info.data
    print(
        tr("Przebieg {id}: {get} · {get2} · {duration}").format(
            id=info.id,
            get=data.get("flow"),
            get2=STATUS_LABELS.get(info.status, info.status),
            duration=_duration(info.duration),
        )
    )
    print(tr("  Plik: {get}").format(get=data.get("file")))
    print(
        tr("  Start: {get}  Katalog: {get2}").format(
            get=data.get("started"), get2=data.get("workspace")
        )
    )
    print(
        tr("  Wejście: {dumps}").format(
            dumps=json.dumps(data.get("inputs", {}), ensure_ascii=False, default=str)
        )
    )
    for record in data.get("steps", []):
        took = _duration(record.get("duration_s"))
        print(
            f"  - {record.get('id')} ({record.get('type')} {record.get('target')}): "
            f"{STATUS_LABELS.get(record.get('status'), record.get('status'))}, {took}"
        )
        for call in record.get("tool_calls", []):
            print(f"      → {call.get('name')}")
        if record.get("error"):
            print(tr("      błąd: {error}").format(error=record["error"]))
    if data.get("error"):
        print(tr("  Błąd: {error}").format(error=data["error"]))
    output = data.get("output")
    if output is not None:
        text = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
        print(tr("  Wynik:"))
        for line in str(text).splitlines() or [""]:
            print(f"    {line}")
    print(tr("  Log: {path}").format(path=info.path))


# --- harmonogram (F-56) ---

_DAYS = {
    "pn": ("MON", 1),
    "pon": ("MON", 1),
    "mon": ("MON", 1),
    "wt": ("TUE", 2),
    "wto": ("TUE", 2),
    "tue": ("TUE", 2),
    "sr": ("WED", 3),
    "śr": ("WED", 3),
    "sro": ("WED", 3),
    "wed": ("WED", 3),
    "cz": ("THU", 4),
    "czw": ("THU", 4),
    "thu": ("THU", 4),
    "pt": ("FRI", 5),
    "pia": ("FRI", 5),
    "pią": ("FRI", 5),
    "fri": ("FRI", 5),
    "so": ("SAT", 6),
    "sob": ("SAT", 6),
    "sat": ("SAT", 6),
    "nd": ("SUN", 0),
    "nie": ("SUN", 0),
    "ndz": ("SUN", 0),
    "sun": ("SUN", 0),
}


def _parse_time(value: str) -> tuple[int, int]:
    hour, sep, minute = value.strip().partition(":")
    try:
        h, m = int(hour), int(minute if sep else "0")
    except ValueError:
        h, m = -1, -1
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ConfigError(
            tr("Zła godzina {value!r}.").format(value=value),
            hint=tr("Użyj postaci GG:MM, np. --at 07:30."),
        )
    return h, m


def _parse_days(value: str) -> list[tuple[str, int]]:
    days = []
    for raw in value.replace(";", ",").split(","):
        key = raw.strip().lower()
        if not key:
            continue
        if key not in _DAYS:
            raise ConfigError(
                tr("Nieznany dzień {raw!r}.").format(raw=raw), hint=tr("Dni: pn,wt,sr,cz,pt,so,nd.")
            )
        if _DAYS[key] not in days:
            days.append(_DAYS[key])
    return days


def _parse_every(value: str) -> tuple[int, str]:
    text = value.strip().lower().replace(" ", "")
    unit = text[-1:] if text[-1:] in ("m", "h") else "m"
    number = text[:-1] if text[-1:] in ("m", "h") else text
    try:
        count = int(number)
    except ValueError:
        count = 0
    limit = 59 if unit == "m" else 23
    if not 1 <= count <= limit:
        raise ConfigError(
            tr("Zły odstęp {value!r}.").format(value=value),
            hint=tr("Np. --every 15m (1-59 minut) albo --every 2h (1-23)."),
        )
    return count, unit


def _diy_command() -> list[str]:
    """Pełna ścieżka do polecenia ``diy`` (cron i Harmonogram zadań nie znają PATH)."""
    # Najpierw obok bieżącego Pythona (venv, pipx), potem PATH. Bez resolve(): w venv
    # python to dowiązanie, a jego cel nie widzi pakietów z venv.
    python = Path(sys.executable).absolute()
    for name in (f"{COMMAND_NAME}.exe", COMMAND_NAME):
        candidate = python.parent / name
        if candidate.is_file():
            return [str(candidate)]
    found = shutil.which(COMMAND_NAME)
    if found:
        return [str(Path(found).absolute())]
    return [str(python), "-m", "diy_agent_toolkit"]


def _win_quote(value: str) -> str:
    return f'"{value}"' if any(ch in value for ch in ' "&|<>^') or not value else value


def schedule_lines(
    flow: Flow,
    workspace: Path,
    *,
    at: str = "07:00",
    days: str | None = None,
    every: str | None = None,
    inputs: Sequence[str] = (),
    system: str = "auto",
    command: list[str] | None = None,
) -> list[str]:
    """Gotowy wpis crontab i/lub polecenie ``schtasks`` (Windows) z pełnymi ścieżkami."""
    from diy_agent_toolkit.core import runs

    hour, minute = _parse_time(at)
    day_list = _parse_days(days) if days else []
    interval = _parse_every(every) if every else None
    base = command or _diy_command()
    flow_path = str(flow.path) if flow.func is None else f"{flow.path}:{flow.name}"
    args = [*base, "run", flow_path, "-q", "-C", str(workspace)]
    for pair in inputs:
        args += ["--input", pair]
    if system == "auto":
        system = "windows" if os.name == "nt" else "cron"
    lines: list[str] = []
    if system in ("cron", "all"):
        if interval is not None:
            count, unit = interval
            when = f"*/{count} * * * *" if unit == "m" else f"{minute} */{count} * * *"
        else:
            dow = ",".join(str(n) for _, n in day_list) if day_list else "*"
            when = f"{minute} {hour} * * {dow}"
        log = runs.runs_dir() / "cron.log"
        cmd = " ".join(shlex.quote(a) for a in args)
        lines += [
            tr("# crontab -e, a potem dodaj linię:"),
            f"{when} cd {shlex.quote(str(workspace))} && {cmd} >> {shlex.quote(str(log))} 2>&1",
        ]
    if system in ("windows", "all"):
        inner = " ".join(_win_quote(a) for a in args).replace('"', '\\"')
        sched = ["/SC", "DAILY", "/ST", f"{hour:02d}:{minute:02d}"]
        if interval is not None:
            count, unit = interval
            sched = [
                "/SC",
                "MINUTE" if unit == "m" else "HOURLY",
                "/MO",
                str(count),
                "/ST",
                f"{hour:02d}:{minute:02d}",
            ]
        elif day_list:
            sched = [
                "/SC",
                "WEEKLY",
                "/D",
                ",".join(d for d, _ in day_list),
                "/ST",
                f"{hour:02d}:{minute:02d}",
            ]
        task = f"diy\\{flow.name}"
        if lines:
            lines.append("")
        lines += [
            tr("# Wiersz poleceń Windows (cmd), Harmonogram zadań:"),
            f'schtasks /Create /TN "{task}" /TR "{inner}" {" ".join(sched)} /F',
        ]
        if len(inner) > 261:
            lines.append(
                tr(
                    "# Uwaga: polecenie w /TR ma ponad 261 znaków; schtasks może je "
                    "odrzucić. Przenieś parametry do pliku i użyj --input-file."
                )
            )
    return lines


@app.command(
    "schedule",
    help=tr("Wypisz wpis crontab albo polecenie schtasks (Windows) uruchamiające przepływ."),
    epilog=tr(
        "Przykłady: diy flow schedule raport.yaml --at 7:30 --days "
        "pn,wt,sr,cz,pt; diy flow schedule raport.yaml --every 15m"
    ),
)
@guarded
def schedule(
    ref: FlowArg,
    at: Annotated[str, typer.Option("--at", help=tr("Godzina GG:MM."))] = "07:00",
    days: Annotated[
        str | None,
        typer.Option("--days", help=tr("Dni tygodnia, np. pn,wt,sr,cz,pt (domyślnie codziennie).")),
    ] = None,
    every: Annotated[
        str | None, typer.Option("--every", help=tr("Co ile: 15m albo 2h (zamiast --days)."))
    ] = None,
    inputs: InputOpt = None,
    system: Annotated[
        str,
        typer.Option("--system", help=tr("cron, windows albo all (domyślnie bieżący system).")),
    ] = "auto",
    workspace_opt: WorkspaceOpt = None,
) -> int:
    if system not in ("auto", "cron", "windows", "all"):
        raise ConfigError(tr("--system musi być cron, windows, all albo auto."))
    if days and every:
        raise ConfigError(tr("Podaj --days albo --every, nie oba naraz."))
    workspace = _workspace(workspace_opt)
    flow = _load_flow(ref, workspace)
    # Parametry sprawdzamy od razu, żeby harmonogram nie odpalał co dzień błędu.
    flow.prepare_inputs(parse_inputs(inputs, None))
    for line in schedule_lines(
        flow, workspace, at=at, days=days, every=every, inputs=inputs or [], system=system
    ):
        print(line)
    eprint(
        tr(
            "Wynik każdego przebiegu: {COMMAND_NAME} flow runs. Kod wyjścia ≠ "
            "0 oznacza błąd. Klucze API: ~/.diy/.env (cron i Harmonogram nie "
            "widzą zmiennych z Twojej sesji, a magazyn haseł bywa dla nich "
            "niedostępny; sprawdź: diy keys)."
        ).format(COMMAND_NAME=COMMAND_NAME)
    )
    return 0
