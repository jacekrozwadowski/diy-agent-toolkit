"""``diy run``: jedno zadanie dla agenta bez interfejsu czatu (F-20)."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Annotated

import typer

from diy_agent_toolkit.cli._common import eprint, guarded
from diy_agent_toolkit.core.errors import ConfigError

DEFAULT_AGENT = "default"


def _parse_positionals(values: list[str]) -> tuple[str, str]:
    if len(values) == 1:
        agent, task = DEFAULT_AGENT, values[0]
    elif len(values) == 2:
        agent, task = values
    else:
        raise ConfigError(
            "Za dużo argumentów.",
            hint='Ujmij zadanie w cudzysłów: diy run "treść zadania".',
        )
    if agent != DEFAULT_AGENT:
        raise ConfigError(
            f"Nie znam agenta {agent!r}. W tej wersji jest tylko agent 'default'.",
            hint="Własni agenci z plików TOML pojawią się w etapie 3.",
        )
    if task == "-":
        task = sys.stdin.read()
    task = task.strip()
    if not task:
        raise ConfigError("Puste zadanie.", hint='Podaj treść, np. diy run "Wypisz pliki".')
    return agent, task


@guarded
def run(
    args: Annotated[
        list[str],
        typer.Argument(
            metavar="[AGENT] ZADANIE",
            help='Treść zadania; "-" czyta ją ze standardowego wejścia. '
            "Opcjonalnie najpierw nazwa agenta (na razie tylko 'default').",
            show_default=False,
        ),
    ],
    profile_name: Annotated[
        str | None,
        typer.Option("--profile", "-p", help="Profil z konfiguracji (domyślnie default_profile)."),
    ] = None,
    model_name: Annotated[
        str | None, typer.Option("--model", "-m", help="Nadpisz model z profilu.")
    ] = None,
    workspace_opt: Annotated[
        Path | None,
        typer.Option("--workspace", "-C", help="Katalog roboczy agenta (domyślnie bieżący)."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Wynik jako JSON na stdout.")] = False,
    read_only: Annotated[
        bool,
        typer.Option("--read-only", help="Agent może tylko czytać pliki, bez zapisu."),
    ] = False,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Nie pokazuj postępu na stderr.")
    ] = False,
) -> int:
    from diy_agent_toolkit.core import config, mentions, providers
    from diy_agent_toolkit.core.factory import AgentOptions, build_agent
    from diy_agent_toolkit.core.runner import ToolCall, run_task

    agent_name, task = _parse_positionals(args)
    workspace = (workspace_opt or Path.cwd()).resolve()
    if not workspace.is_dir():
        raise ConfigError(f"Katalog roboczy {workspace} nie istnieje.")

    config.load_env_files(workspace)
    settings = config.load_settings(workspace)
    profile = settings.profile(profile_name)
    if model_name:
        profile = replace(profile, model=model_name)

    # @ścieżka w zadaniu dołącza treść pliku (F-07).
    expanded = mentions.expand(task, workspace)
    task = expanded.text

    model = providers.build_chat_model(profile, settings.network)
    agent = build_agent(model, AgentOptions(workspace=workspace, read_only=read_only))

    def show_step(step: ToolCall) -> None:
        eprint(f"  → {step.preview()}")

    if not quiet:
        via = f" · {settings.network.describe()}" if settings.network.proxy else ""
        eprint(f"diy · profil {profile.name} · model {profile.model} · {workspace}{via}")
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
