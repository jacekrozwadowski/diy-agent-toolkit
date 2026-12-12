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

if TYPE_CHECKING:
    from diy_agent_toolkit.core.flow_runner import FlowEvent, FlowRun
    from diy_agent_toolkit.core.flows import Flow
    from diy_agent_toolkit.core.registry import Registry

app = typer.Typer(
    help="Przepływy (automatyzacje): uruchamianie, sprawdzanie, historia, harmonogram.",
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)

FlowArg = Annotated[
    str,
    typer.Argument(
        metavar="PRZEPŁYW",
        help="Plik .yaml/.py (plik.py:nazwa) albo nazwa przepływu z .diy/flows/.",
        show_default=False,
    ),
]
WorkspaceOpt = Annotated[
    Path | None,
    typer.Option("--workspace", "-C", help="Katalog roboczy (domyślnie bieżący)."),
]
InputOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--input", "-i", metavar="KLUCZ=WARTOŚĆ", help="Parametr wejściowy (można powtarzać)."
    ),
]
InputFileOpt = Annotated[
    Path | None,
    typer.Option("--input-file", metavar="PLIK.json", help="Parametry z pliku JSON (obiekt)."),
]

STATUS_LABELS = {
    "ok": "ok",
    "error": "błąd",
    "approval": "brak zgody",
    "cancelled": "przerwany",
    "running": "w toku",
}


def _workspace(path: Path | None) -> Path:
    workspace = (path or Path.cwd()).resolve()
    if not workspace.is_dir():
        raise ConfigError(f"Katalog roboczy {workspace} nie istnieje.")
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
                raise ConfigError(f"Nie da się odczytać {input_file}: {exc.strerror}.") from None
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ConfigError(f"Plik {input_file} nie jest poprawnym JSON-em: {exc}.") from None
        if not isinstance(data, dict):
            raise ConfigError(f'Plik {input_file} musi zawierać obiekt JSON {{"klucz": ...}}.')
        values.update(data)
    for pair in pairs or []:
        key, sep, value = pair.partition("=")
        if not sep or not key.strip():
            raise ConfigError(f"Zły parametr {pair!r}.", hint="Użyj postaci --input klucz=wartość.")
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
        eprint(f"Przepływ {event.text} · przebieg {event.data.get('run_id')}")
    elif kind == "step":
        eprint(f"▶ {event.text}")
    elif kind == "done":
        duration = event.data.get("duration_s")
        took = f" ({duration:.1f} s)" if isinstance(duration, (int, float)) else ""
        eprint(f"  ✓ {event.step}{took}: {event.text}")
    elif kind == "skip":
        eprint(f"  ↷ {event.step} pominięty ({event.text})")
    elif kind == "retry":
        eprint(
            f"  ↻ {event.step}: {event.text}; próba {event.data.get('attempt')}/"
            f"{event.data.get('of')} za {event.data.get('delay', 0):.0f} s"
        )
    elif kind == "fail":
        text = event.text.removeprefix(f"Krok {event.step}: ")
        eprint(f"  ✗ {event.step}: {text}")
    elif kind == "continue":
        eprint(f"  → {event.step}: błąd pominięty (on_error: continue)")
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
    eprint(f"Błąd: {result.error}")
    if result.hint:
        eprint(f"Podpowiedź: {result.hint}")
    if result.log_dir is not None:
        eprint(f"Log przebiegu: {result.log_dir}")


@app.command("run", help="Uruchom przepływ bez człowieka (to samo co diy run plik.yaml).")
@guarded
def run(
    ref: FlowArg,
    inputs: InputOpt = None,
    input_file: InputFileOpt = None,
    workspace_opt: WorkspaceOpt = None,
    profile_name: Annotated[
        str | None, typer.Option("--profile", "-p", help="Profil modelu dla kroków agent.")
    ] = None,
    model_name: Annotated[
        str | None, typer.Option("--model", "-m", help="Model dla kroków agent.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Wynik i kroki jako JSON.")] = False,
    quiet: Annotated[bool, typer.Option("--quiet", "-q", help="Bez postępu na stderr.")] = False,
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


@app.command("validate", help="Sprawdź przepływ bez uruchamiania: składnia, narzędzia, odwołania.")
@guarded
def validate(
    ref: FlowArg,
    workspace_opt: WorkspaceOpt = None,
    no_tools: Annotated[
        bool,
        typer.Option("--no-tools", help="Nie wczytuj narzędzi (sprawdź tylko plik)."),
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
        print(f"Uwaga: {warning}")
    if not report.ok:
        for error in report.errors:
            print(f"Błąd: {error}")
        print(f"Przepływ {flow.name}: {len(report.errors)} błędów.")
        return 2
    steps = f"liczba kroków: {len(flow.steps)}" if flow.func is None else "funkcja @flow"
    print(
        f"Przepływ {flow.name} jest poprawny ({steps}, parametry: "
        f"{', '.join(flow.inputs) or 'brak'})."
    )
    return 0


@app.command("show", help="Opis przepływu: parametry wejściowe, kroki i schemat JSON.")
@guarded
def show(
    ref: FlowArg,
    workspace_opt: WorkspaceOpt = None,
    as_json: Annotated[bool, typer.Option("--json", help="Jako JSON.")] = False,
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
    print("Parametry:")
    if not flow.inputs:
        print("  (brak)")
    for spec in flow.inputs.values():
        default = "wymagany" if spec.required else f"domyślnie {spec.default!r}"
        desc = f" · {spec.description}" if spec.description else ""
        print(f"  {spec.name}: {spec.type}, {default}{desc}")
    if flow.steps:
        print("Kroki:")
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
        print(f"Zgody: {', '.join(flow.approve)}")
    return 0


@app.command("list", help="Przepływy z .diy/flows/ (projekt) i ~/.diy/flows/ (użytkownik).")
@guarded
def list_flows(
    workspace_opt: WorkspaceOpt = None,
    as_json: Annotated[bool, typer.Option("--json", help="Jako JSON.")] = False,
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
        print(f"Brak przepływów. Nowy: {COMMAND_NAME} new flow <nazwa>.")
    else:
        width = max(len(name) for name in flows)
        for ref in sorted(flows.values(), key=lambda f: f.name):
            text = f"BŁĄD: {ref.error}" if ref.error else ref.description
            print(f"  {ref.name.ljust(width)}  {ref.scope:<11} {text}")
    flows_dir = workspace / ".diy" / "flows"
    if flows_dir.is_dir() and any(flows_dir.iterdir()) and not reg.is_trusted(workspace):
        eprint(
            "Uwaga: przepływy projektu (.diy/flows/) są ukryte, bo katalog nie jest zaufany. "
            f"Zaufaj mu: {COMMAND_NAME} tools trust"
        )
    return 0


def _duration(value: float | None) -> str:
    if value is None:
        return "-"
    if value < 60:
        return f"{value:.1f} s"
    return f"{int(value // 60)} min {int(value % 60)} s"


@app.command("runs", help="Historia przebiegów (log w ~/.diy/runs/) albo szczegóły jednego.")
@guarded
def runs_cmd(
    run_id: Annotated[
        str | None,
        typer.Argument(help="Id przebiegu (lub jego początek), żeby zobaczyć szczegóły."),
    ] = None,
    flow_name: Annotated[
        str | None, typer.Option("--flow", "-f", help="Tylko przebiegi tego przepływu.")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="Ile ostatnich pokazać.")] = 20,
    as_json: Annotated[bool, typer.Option("--json", help="Jako JSON.")] = False,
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
        print(f"Brak przebiegów w {runs.runs_dir()}.")
        return 0
    width = max(len(r.id) for r in items)
    for info in items:
        status = STATUS_LABELS.get(info.status, info.status)
        error = info.data.get("error")
        tail = f"  {str(error)[:70]}" if error else ""
        print(f"  {info.id.ljust(width)}  {status:<10} {_duration(info.duration):>9}{tail}")
    print(f"Szczegóły: {COMMAND_NAME} flow runs <id>. Logi: {runs.runs_dir()}")
    return 0


def _print_run(info: Any) -> None:
    data = info.data
    print(
        f"Przebieg {info.id}: {data.get('flow')} · {STATUS_LABELS.get(info.status, info.status)}"
        f" · {_duration(info.duration)}"
    )
    print(f"  Plik: {data.get('file')}")
    print(f"  Start: {data.get('started')}  Katalog: {data.get('workspace')}")
    print(f"  Wejście: {json.dumps(data.get('inputs', {}), ensure_ascii=False, default=str)}")
    for record in data.get("steps", []):
        took = _duration(record.get("duration_s"))
        print(
            f"  - {record.get('id')} ({record.get('type')} {record.get('target')}): "
            f"{STATUS_LABELS.get(record.get('status'), record.get('status'))}, {took}"
        )
        for call in record.get("tool_calls", []):
            print(f"      → {call.get('name')}")
        if record.get("error"):
            print(f"      błąd: {record['error']}")
    if data.get("error"):
        print(f"  Błąd: {data['error']}")
    output = data.get("output")
    if output is not None:
        text = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
        print("  Wynik:")
        for line in str(text).splitlines() or [""]:
            print(f"    {line}")
    print(f"  Log: {info.path}")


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
        raise ConfigError(f"Zła godzina {value!r}.", hint="Użyj postaci GG:MM, np. --at 07:30.")
    return h, m


def _parse_days(value: str) -> list[tuple[str, int]]:
    days = []
    for raw in value.replace(";", ",").split(","):
        key = raw.strip().lower()
        if not key:
            continue
        if key not in _DAYS:
            raise ConfigError(f"Nieznany dzień {raw!r}.", hint="Dni: pn,wt,sr,cz,pt,so,nd.")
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
            f"Zły odstęp {value!r}.", hint="Np. --every 15m (1-59 minut) albo --every 2h (1-23)."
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
            "# crontab -e, a potem dodaj linię:",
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
            "# Wiersz poleceń Windows (cmd), Harmonogram zadań:",
            f'schtasks /Create /TN "{task}" /TR "{inner}" {" ".join(sched)} /F',
        ]
        if len(inner) > 261:
            lines.append(
                "# Uwaga: polecenie w /TR ma ponad 261 znaków; schtasks może je odrzucić. "
                "Przenieś parametry do pliku i użyj --input-file."
            )
    return lines


@app.command(
    "schedule",
    help="Wypisz wpis crontab albo polecenie schtasks (Windows) uruchamiające przepływ.",
    epilog="Przykłady: diy flow schedule raport.yaml --at 7:30 --days pn,wt,sr,cz,pt; "
    "diy flow schedule raport.yaml --every 15m",
)
@guarded
def schedule(
    ref: FlowArg,
    at: Annotated[str, typer.Option("--at", help="Godzina GG:MM.")] = "07:00",
    days: Annotated[
        str | None,
        typer.Option("--days", help="Dni tygodnia, np. pn,wt,sr,cz,pt (domyślnie codziennie)."),
    ] = None,
    every: Annotated[
        str | None, typer.Option("--every", help="Co ile: 15m albo 2h (zamiast --days).")
    ] = None,
    inputs: InputOpt = None,
    system: Annotated[
        str,
        typer.Option("--system", help="cron, windows albo all (domyślnie bieżący system)."),
    ] = "auto",
    workspace_opt: WorkspaceOpt = None,
) -> int:
    if system not in ("auto", "cron", "windows", "all"):
        raise ConfigError("--system musi być cron, windows, all albo auto.")
    if days and every:
        raise ConfigError("Podaj --days albo --every, nie oba naraz.")
    workspace = _workspace(workspace_opt)
    flow = _load_flow(ref, workspace)
    # Parametry sprawdzamy od razu, żeby harmonogram nie odpalał co dzień błędu.
    flow.prepare_inputs(parse_inputs(inputs, None))
    for line in schedule_lines(
        flow, workspace, at=at, days=days, every=every, inputs=inputs or [], system=system
    ):
        print(line)
    eprint(
        f"Wynik każdego przebiegu: {COMMAND_NAME} flow runs. Kod wyjścia ≠ 0 oznacza błąd. "
        "Klucze API: ~/.diy/.env (cron i Harmonogram nie widzą zmiennych z Twojej sesji, "
        "a magazyn haseł bywa dla nich niedostępny; sprawdź: diy keys)."
    )
    return 0
