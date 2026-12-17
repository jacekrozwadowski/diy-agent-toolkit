"""Punkt wejścia polecenia terminalowego (Typer)."""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from typing import Annotated

import typer

from diy_agent_toolkit import COMMAND_NAME, __version__
from diy_agent_toolkit.cli import (
    chat_cmd,
    cost_cmd,
    doctor_cmd,
    flow_cmd,
    init_cmd,
    keys_cmd,
    mcp_cmd,
    new_cmd,
    plugins_cmd,
    run_cmd,
    skills_cmd,
    tools_cmd,
)
from diy_agent_toolkit.cli._common import state
from diy_agent_toolkit.i18n import tr

app = typer.Typer(
    name=COMMAND_NAME,
    help=tr("DIY Agent Toolkit: twórz własne narzędzia oparte o agentów LLM."),
    add_completion=False,
    no_args_is_help=False,
    invoke_without_command=True,
    pretty_exceptions_enable=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)
app.command(
    "chat",
    help=tr("Interaktywny czat z agentem w bieżącym katalogu (to samo co samo `diy`)."),
    epilog=tr("Przykłady: diy chat -c (ostatnia rozmowa), diy chat --plain (tryb liniowy)"),
)(chat_cmd.chat)
app.command(
    "threads",
    help=tr("Zapisane rozmowy w tym katalogu: lista, usuwanie."),
)(chat_cmd.threads)
app.command(
    "init",
    help=tr("Pierwsza konfiguracja: dostawca, model, klucz API i test połączenia."),
)(init_cmd.init)
app.command(
    "run",
    help=(
        tr(
            "Wykonaj jedno zadanie agentem w katalogu roboczym albo przepływ z "
            "pliku .yaml i wypisz wynik. Postęp trafia na stderr, wynik na "
            "stdout."
        )
    ),
    epilog=tr(
        'Przykłady: diy run "Podsumuj pliki .md w tym katalogu"; diy run '
        "raport.yaml --input katalog=dane"
    ),
)(run_cmd.run)
app.command(
    "doctor",
    help=tr("Sprawdź instalację: Python, zależności, konfigurację, klucze i połączenie z modelem."),
    epilog=tr("Przykłady: diy doctor; diy doctor --all; diy doctor --offline --json"),
)(doctor_cmd.doctor)
app.add_typer(new_cmd.app, name="new")
app.add_typer(tools_cmd.app, name="tools")
app.add_typer(skills_cmd.app, name="skills")
app.add_typer(plugins_cmd.app, name="plugins")
app.add_typer(flow_cmd.app, name="flow")
app.add_typer(mcp_cmd.app, name="mcp")
app.add_typer(cost_cmd.app, name="cost")
app.add_typer(keys_cmd.app, name="keys")


def _version(value: bool) -> None:
    if value:
        typer.echo(f"{COMMAND_NAME} {__version__} (Python {sys.version.split()[0]})")
        raise typer.Exit()


@app.callback()
def root(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            callback=_version,
            is_eager=True,
            help=tr("Pokaż wersję i zakończ."),
        ),
    ] = False,
    debug: Annotated[
        bool, typer.Option("--debug", help=tr("Pokaż pełny ślad błędu (stack trace)."))
    ] = False,
    cont: Annotated[
        bool,
        typer.Option("--continue", "-c", help=tr("Czat: wznów ostatnią rozmowę w tym katalogu.")),
    ] = False,
    resume: Annotated[
        str | None, typer.Option("--resume", "-r", help=tr("Czat: wznów rozmowę o podanym id."))
    ] = None,
    plain: Annotated[
        bool, typer.Option("--plain", help=tr("Czat w trybie liniowym (bez pełnego ekranu)."))
    ] = False,
    agent: Annotated[
        str, typer.Option("--agent", "-a", help=tr("Czat: agent z .diy/agents/<nazwa>.toml."))
    ] = "default",
) -> None:
    state["debug"] = debug
    if ctx.invoked_subcommand is None:
        # Samo `diy` otwiera czat w bieżącym katalogu (F-01).
        chat_cmd.chat(resume=resume, cont=cont, plain=plain, agent_name=agent)


def _quiet_telemetry() -> None:
    # N-21: bez telemetrii, chyba że użytkownik sam ją włączy.
    os.environ.setdefault("LANGSMITH_TRACING", "false")
    os.environ.setdefault("LANGCHAIN_TRACING_V2", "false")


def _safe_streams() -> None:
    # Stare konsole Windows (cp1250/cp852) nie mają znaków typu „→”. Zamiast błędu wstawiamy "?".
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")


def main(argv: Sequence[str] | None = None) -> int:
    """Uruchamia CLI i zwraca kod wyjścia (zamiast kończyć proces)."""
    _safe_streams()
    _quiet_telemetry()
    state["debug"] = False
    try:
        app(args=list(argv) if argv is not None else None, prog_name=COMMAND_NAME)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        print(code, file=sys.stderr)
        return 1
    return 0  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
