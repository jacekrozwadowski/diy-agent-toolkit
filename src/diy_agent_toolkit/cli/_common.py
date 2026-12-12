"""Wspólna obsługa błędów poleceń: komunikat po polsku zamiast stack trace'a (N-32)."""

from __future__ import annotations

import functools
import sys
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, ParamSpec

import typer

from diy_agent_toolkit.core.errors import DiyError
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.config import Settings
    from diy_agent_toolkit.core.registry import Registry

P = ParamSpec("P")

# Ustawiane przez globalną opcję --debug.
state = {"debug": False}


def eprint(*parts: object) -> None:
    print(*parts, file=sys.stderr, flush=True)


def guarded(func: Callable[P, int | None]) -> Callable[P, None]:
    """Zamienia wyjątki na kody wyjścia: DiyError → jej kod, Ctrl+C → 130, inne → 1."""

    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
        try:
            code = func(*args, **kwargs) or 0
        except DiyError as exc:
            if state["debug"]:
                traceback.print_exc()
            eprint(tr("Błąd: {message}").format(message=exc.message))
            if exc.hint:
                eprint(tr("Podpowiedź: {hint}").format(hint=exc.hint))
            code = exc.exit_code
        except KeyboardInterrupt:
            eprint(tr("\nPrzerwano."))
            code = 130
        except (typer.Exit, typer.Abort):
            raise
        except Exception as exc:
            if state["debug"]:
                traceback.print_exc()
            else:
                eprint(
                    tr("Nieoczekiwany błąd: {name}: {exc}").format(name=type(exc).__name__, exc=exc)
                )
                eprint(tr("Podpowiedź: uruchom z opcją --debug, żeby zobaczyć szczegóły."))
            code = 1
        if code:
            raise typer.Exit(code)

    return wrapper


def trust_prompt_text(workspace: object) -> str:
    return tr(
        "Katalog {workspace} ma własne narzędzia lub serwery MCP (.diy/). To kod "
        "uruchamiany z Twoimi uprawnieniami. Wczytywać go w tym katalogu?"
    ).format(workspace=workspace)


def ask_yes_no(question: str) -> bool:
    """Pytanie tak/nie po polsku (t/tak, także y/yes). Domyślnie nie."""
    try:
        answer = input(f"{question} [{tr('t/N')}] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("t", "tak", "y", "yes")


def load_cli_registry(workspace: Path, settings: Settings, *, ask: bool) -> Registry:
    """Rejestr dla poleceń CLI. Przy obcym katalogu pyta o zaufanie (N-23), gdy ``ask``."""
    from diy_agent_toolkit.core import registry as reg

    if (
        ask
        and reg.needs_trust(workspace)
        and sys.stdin.isatty()
        and ask_yes_no(trust_prompt_text(workspace))
    ):
        reg.trust(workspace)
    return reg.load_registry(workspace, settings)


def registry_notes(registry: Registry) -> list[str]:
    """Ostrzeżenia rejestru do pokazania przed pracą agenta."""
    notes = [tr("Uwaga: {p}").format(p=p) for p in registry.problems]
    if registry.untrusted:
        notes.append(
            tr(
                "Uwaga: własne narzędzia i serwery MCP projektu (.diy/) nie zostały "
                "wczytane, bo katalog nie jest zaufany. Zaufaj mu poleceniem: diy tools "
                "trust"
            )
        )
    return notes


# --- bezpieczeństwo: opcje wspólne dla czatu i diy run (F-40, F-41) ---

ShellOpt = Annotated[
    bool | None,
    typer.Option(
        "--shell/--no-shell",
        help=tr("Włącz lub wyłącz komendy powłoki agenta (domyślnie wg [shell] w config.toml)."),
        show_default=False,
        rich_help_panel=tr("Bezpieczeństwo"),
    ),
]
AddDirOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--add-dir",
        metavar=tr("KATALOG"),
        help=tr("Daj agentowi odczyt katalogu spoza workspace (widoczny jako /zewn/<nazwa>/)."),
        rich_help_panel=tr("Bezpieczeństwo"),
    ),
]
AddDirWriteOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--add-dir-write",
        metavar=tr("KATALOG"),
        help=tr("Jak --add-dir, ale z prawem zapisu."),
        rich_help_panel=tr("Bezpieczeństwo"),
    ),
]


def apply_security(
    settings: Settings,
    shell: bool | None,
    add_dir: list[str] | None,
    add_dir_write: list[str] | None,
) -> Settings:
    """Ustawienia z config.toml uzupełnione o opcje wiersza poleceń."""
    from dataclasses import replace

    security = settings.security.with_shell(shell).with_dirs(add_dir or (), add_dir_write or ())
    return replace(settings, security=security)
