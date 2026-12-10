"""``diy doctor``: sprawdzenie instalacji, konfiguracji i połączenia z modelem (F-33)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from diy_agent_toolkit.cli._common import guarded
from diy_agent_toolkit.core.errors import ConfigError

MARKS = {"ok": "✓", "warn": "!", "error": "✗", "info": "·"}
STYLES = {"ok": "green", "warn": "yellow", "error": "bold red", "info": "dim"}


@guarded
def doctor(
    profile: Annotated[
        list[str] | None,
        typer.Option(
            "--profile",
            "-p",
            help="Sprawdź ten profil (można podać kilka razy; domyślnie profil domyślny).",
        ),
    ] = None,
    all_profiles: Annotated[
        bool, typer.Option("--all", "-a", help="Sprawdź wszystkie profile z konfiguracji.")
    ] = False,
    offline: Annotated[
        bool,
        typer.Option(
            "--offline", help="Bez połączeń sieciowych (bez testu modelu i serwerów MCP)."
        ),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Wynik jako JSON.")] = False,
    workspace_opt: Annotated[
        Path | None,
        typer.Option("--workspace", "-C", help="Katalog projektu (domyślnie bieżący)."),
    ] = None,
) -> int:
    """Sprawdza Pythona, zależności, konfigurację, klucze, sieć i połączenie z modelem."""
    from rich.console import Console
    from rich.markup import escape

    from diy_agent_toolkit.core import doctor as doc

    workspace = (workspace_opt or Path.cwd()).resolve()
    if not workspace.is_dir():
        raise ConfigError(f"Katalog roboczy {workspace} nie istnieje.")
    console = Console(highlight=False, soft_wrap=True)
    if not as_json and not offline:
        console.print("[dim]Sprawdzam (test modelu może potrwać kilka sekund)...[/dim]")
    report = doc.run(workspace, profiles=profile or (), all_profiles=all_profiles, offline=offline)
    if as_json:
        typer.echo(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
        return report.exit_code

    section = None
    for check in report.checks:
        if check.section != section:
            section = check.section
            console.print(f"\n[bold]{escape(section)}[/bold]")
        mark = MARKS.get(check.status, "?")
        style = STYLES.get(check.status, "")
        detail = f": {escape(check.detail)}" if check.detail else ""
        console.print(f"  [{style}]{mark}[/{style}] {escape(check.name)}{detail}")
        if check.hint and check.status != "ok":
            console.print(f"    [dim]→ {escape(check.hint)}[/dim]")
    errors, warnings = len(report.errors), len(report.warnings)
    console.print()
    if errors:
        console.print(
            f"[bold red]Błędy: {errors}[/bold red], ostrzeżenia: {warnings}. "
            "Popraw błędy według podpowiedzi (→) i uruchom diy doctor ponownie."
        )
    elif warnings:
        console.print(f"[yellow]Działa, ale są ostrzeżenia: {warnings}.[/yellow]")
    else:
        console.print("[green]Wszystko w porządku.[/green]")
    return report.exit_code
