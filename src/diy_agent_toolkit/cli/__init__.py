"""Punkt wejścia polecenia terminalowego (Typer)."""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from typing import Annotated

import typer

from diy_agent_toolkit import COMMAND_NAME, __version__
from diy_agent_toolkit.cli import init_cmd, run_cmd
from diy_agent_toolkit.cli._common import state

app = typer.Typer(
    name=COMMAND_NAME,
    help="DIY Agent Toolkit: twórz własne narzędzia oparte o agentów LLM.",
    add_completion=False,
    no_args_is_help=False,
    invoke_without_command=True,
    pretty_exceptions_enable=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)
app.command(
    "init",
    help="Pierwsza konfiguracja: dostawca, model, klucz API i test połączenia.",
)(init_cmd.init)
app.command(
    "run",
    help=(
        "Wykonaj jedno zadanie agentem w katalogu roboczym i wypisz wynik. "
        "Postęp (wywołania narzędzi) trafia na stderr, wynik na stdout."
    ),
    epilog='Przykład: diy run "Podsumuj pliki .md w tym katalogu"',
)(run_cmd.run)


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
            help="Pokaż wersję i zakończ.",
        ),
    ] = False,
    debug: Annotated[
        bool, typer.Option("--debug", help="Pokaż pełny ślad błędu (stack trace).")
    ] = False,
) -> None:
    state["debug"] = debug
    if ctx.invoked_subcommand is None:
        # Czat (TUI) dojdzie w etapie 2. Na razie pokazujemy pomoc.
        typer.echo(ctx.get_help())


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
