"""``diy run``: jedno zadanie dla agenta bez interfejsu czatu (F-20)
albo przepływ z pliku: ``diy run plik.yaml --input klucz=wartość`` (F-54)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

import typer

from diy_agent_toolkit.cli._common import (
    AddDirOpt,
    AddDirWriteOpt,
    ShellOpt,
    apply_security,
    eprint,
    guarded,
    load_cli_registry,
    registry_notes,
)
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

DEFAULT_AGENT = "default"


def _parse_positionals(values: list[str]) -> tuple[str, str]:
    if len(values) == 1:
        agent, task = DEFAULT_AGENT, values[0]
    elif len(values) == 2:
        agent, task = values
    else:
        raise ConfigError(
            tr("Za dużo argumentów."),
            hint=tr('Ujmij zadanie w cudzysłów: diy run "treść zadania".'),
        )
    if task == "-":
        task = sys.stdin.read()
    task = task.strip()
    if not task:
        raise ConfigError(tr("Puste zadanie."), hint=tr('Podaj treść, np. diy run "Wypisz pliki".'))
    return agent, task


def _is_flow_ref(args: list[str], workspace: Path | None, with_inputs: bool) -> bool:
    """Czy argumenty to przepływ (plik albo nazwa z .diy/flows), a nie treść zadania.

    ``.py`` liczy się tylko, gdy plik istnieje (zadanie „popraw main.py” to nie przepływ).
    Samo słowo (bez spacji) to przepływ, gdy jest taki w .diy/flows albo podano --input.
    """
    from diy_agent_toolkit.core.flows import FLOW_SUFFIXES, looks_like_flow_file, split_ref

    if len(args) != 1 and not (args and looks_like_flow_file(args[0])):
        return False
    value = args[0]
    if any(ch.isspace() for ch in value) or value == "-":
        return False
    if looks_like_flow_file(value):
        path, _ = split_ref(value)
        bases = [Path.cwd()] + ([workspace] if workspace is not None else [])
        if (path.is_absolute() and path.is_file()) or any((b / path).is_file() for b in bases):
            return True
        return path.suffix.lower() in FLOW_SUFFIXES
    if with_inputs:
        return True
    from diy_agent_toolkit.core.flows import discover_flows

    try:
        return value in discover_flows((workspace or Path.cwd()).resolve())
    except Exception:
        return False


@guarded
def run(
    args: Annotated[
        list[str],
        typer.Argument(
            metavar=tr("[AGENT] ZADANIE"),
            help=tr(
                'Treść zadania; "-" czyta ją ze standardowego wejścia. Opcjonalnie '
                "najpierw nazwa agenta z .diy/agents/ (domyślnie 'default'). Plik "
                ".yaml (albo plik.py z @flow) uruchamia przepływ."
            ),
            show_default=False,
        ),
    ],
    profile_name: Annotated[
        str | None,
        typer.Option(
            "--profile", "-p", help=tr("Profil z konfiguracji (domyślnie default_profile).")
        ),
    ] = None,
    model_name: Annotated[
        str | None, typer.Option("--model", "-m", help=tr("Nadpisz model z profilu."))
    ] = None,
    workspace_opt: Annotated[
        Path | None,
        typer.Option("--workspace", "-C", help=tr("Katalog roboczy agenta (domyślnie bieżący).")),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help=tr("Wynik jako JSON na stdout."))] = False,
    read_only: Annotated[
        bool,
        typer.Option("--read-only", help=tr("Agent może tylko czytać pliki, bez zapisu.")),
    ] = False,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help=tr("Nie pokazuj postępu na stderr."))
    ] = False,
    inputs: Annotated[
        list[str] | None,
        typer.Option(
            "--input",
            "-i",
            metavar=tr("KLUCZ=WARTOŚĆ"),
            help=tr("Przepływ: parametr wejściowy (można powtarzać)."),
        ),
    ] = None,
    input_file: Annotated[
        Path | None,
        typer.Option(
            "--input-file", metavar=tr("PLIK.json"), help=tr("Przepływ: parametry z JSON.")
        ),
    ] = None,
    shell: ShellOpt = None,
    add_dir: AddDirOpt = None,
    add_dir_write: AddDirWriteOpt = None,
) -> int:
    from diy_agent_toolkit.core import config, mentions, providers, usage
    from diy_agent_toolkit.core.builder import pick_profile, resolve
    from diy_agent_toolkit.core.factory import build_agent
    from diy_agent_toolkit.core.runner import ToolCall, run_task

    usage.set_source("run")  # kalkulator kosztów (F-09); przepływ zmienia na "flow"
    if _is_flow_ref(args, workspace_opt, bool(inputs) or input_file is not None):
        from diy_agent_toolkit.cli.flow_cmd import run_flow_cli

        if len(args) > 1:
            raise ConfigError(
                tr("Przepływ przyjmuje parametry przez --input, nie jako tekst zadania."),
                hint=tr("Np. diy run {args} --input klucz=wartość").format(args=args[0]),
            )
        if shell is not None or add_dir or add_dir_write:
            raise ConfigError(
                tr("--shell i --add-dir działają tylko dla zadań agenta, nie dla przepływów."),
                hint=tr(
                    "Przepływ korzysta z sekcji [shell] i [access] w "
                    "~/.diy/config.toml; zgodę na dowolne komendy daje approve: "
                    "[execute]."
                ),
            )
        if read_only:
            raise ConfigError(
                tr("--read-only działa tylko dla zadań agenta, nie dla przepływów."),
                hint=tr("W przepływie ustaw read_only: true w kroku agent."),
            )
        return run_flow_cli(
            args[0],
            inputs=inputs,
            input_file=input_file,
            workspace_opt=workspace_opt,
            profile_name=profile_name,
            model_name=model_name,
            as_json=as_json,
            quiet=quiet,
        )
    if inputs or input_file is not None:
        raise ConfigError(
            tr("--input i --input-file działają tylko z plikiem przepływu."),
            hint=tr("Np. diy run raport.yaml --input katalog=dane"),
        )
    agent_name, task = _parse_positionals(args)
    workspace = (workspace_opt or Path.cwd()).resolve()
    if not workspace.is_dir():
        raise ConfigError(
            tr("Katalog roboczy {workspace} nie istnieje.").format(workspace=workspace)
        )

    config.load_env_files(workspace)
    settings = apply_security(config.load_settings(workspace), shell, add_dir, add_dir_write)
    # Tryb wsadowy (cron, skrypty) nie pyta o zaufanie: obcy kod projektu jest pomijany.
    registry = load_cli_registry(workspace, settings, ask=False)
    resolved = resolve(registry, agent_name)
    profile = pick_profile(settings, resolved.definition, profile_name, model_name)

    # @ścieżka w zadaniu dołącza treść pliku (F-07).
    expanded = mentions.expand(task, workspace, pdf_tool=mentions.pdf_reader(profile))
    task = expanded.text

    def model_factory(p: config.Profile) -> object:
        return providers.build_chat_model(p, settings.network)

    options = resolved.options(
        workspace,
        settings=settings,
        model_factory=model_factory,
        read_only=read_only,
        pdf_mode=profile.pdf_mode(),
    )
    agent = build_agent(model_factory(profile), options)  # type: ignore[arg-type]

    def show_step(step: ToolCall) -> None:
        eprint(f"  → {step.preview()}")

    for note in registry_notes(registry):
        eprint(note)
    if not quiet:
        via = f" · {settings.network.describe()}" if settings.network.proxy else ""
        who = (
            tr(" · agent {agent_name}").format(agent_name=agent_name)
            if agent_name != DEFAULT_AGENT
            else ""
        )
        eprint(
            tr("diy{who} · profil {name} · model {model} · {workspace}{via}").format(
                who=who, name=profile.name, model=profile.model, workspace=workspace, via=via
            )
        )
        for note in expanded.notes():
            eprint(f"  {note}")

    try:
        result = run_task(agent, task, on_step=None if quiet else show_step)
    except Exception as exc:
        friendly = providers.describe_provider_error(exc, profile, settings.network)
        if friendly is not None:
            raise friendly from exc
        raise

    if as_json:
        payload = {
            "ok": True,
            "agent": agent_name,
            "profile": profile.name,
            "model": profile.model,
            "workspace": str(workspace),
            **result.to_dict(),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(result.output)
    return 0
