"""Wspólna obsługa błędów poleceń: komunikat po polsku zamiast stack trace'a (N-32)."""

from __future__ import annotations

import functools
import sys
import traceback
from collections.abc import Callable
from typing import ParamSpec

import typer

from diy_agent_toolkit.core.errors import DiyError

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
            eprint(f"Błąd: {exc.message}")
            if exc.hint:
                eprint(f"Podpowiedź: {exc.hint}")
            code = exc.exit_code
        except KeyboardInterrupt:
            eprint("\nPrzerwano.")
            code = 130
        except (typer.Exit, typer.Abort):
            raise
        except Exception as exc:
            if state["debug"]:
                traceback.print_exc()
            else:
                eprint(f"Nieoczekiwany błąd: {type(exc).__name__}: {exc}")
                eprint("Podpowiedź: uruchom z opcją --debug, żeby zobaczyć szczegóły.")
            code = 1
        if code:
            raise typer.Exit(code)

    return wrapper
