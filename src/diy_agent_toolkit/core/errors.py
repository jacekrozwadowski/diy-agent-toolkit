"""Błędy z czytelnym komunikatem dla użytkownika (N-32)."""

from __future__ import annotations


class DiyError(Exception):
    """Błąd, który CLI pokazuje jako komunikat bez stack trace'a.

    `hint` to podpowiedź, jak naprawić problem. `exit_code` trafia do powłoki.
    """

    exit_code = 1

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


class ConfigError(DiyError):
    """Brakująca lub błędna konfiguracja."""

    exit_code = 2


class ProviderError(DiyError):
    """Problem z połączeniem z dostawcą modelu."""

    exit_code = 3
