"""Język interfejsu (F-36): polski albo angielski.

Komunikaty w kodzie są pisane po polsku i opakowane w :func:`tr`. Dla języka angielskiego
:func:`tr` zwraca tłumaczenie z katalogu ``locales/en.py`` (kluczem jest tekst polski),
a gdy tłumaczenia brak, tekst polski. Wstawki mają postać ``{nazwa}`` i są uzupełniane
przez ``str.format`` po tłumaczeniu, np. ``tr("Brak pliku {path}").format(path=p)``.

Język ustala się raz na proces, w kolejności:

1. zmienna środowiskowa ``DIY_LANG`` (``pl``, ``en`` albo ``auto``),
2. sekcja ``[ui] lang`` w ``~/.diy/config.toml`` (albo w ``$DIY_HOME/config.toml``),
3. język systemu: zmienne ``LC_ALL``/``LC_MESSAGES``/``LANG``/``LANGUAGE``, na Windows
   język interfejsu użytkownika, na końcu moduł :mod:`locale`.

Polski system daje polski interfejs, każdy inny angielski.
"""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path

LANGUAGES = ("pl", "en")
ENV_VAR = "DIY_LANG"

_current: str | None = None
_catalog: dict[str, str] | None = None


def normalize(value: object) -> str | None:
    """``"pl"``/``"en"`` z wartości typu ``pl_PL.UTF-8``, ``English``, ``EN``; inaczej None."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if not text or text in ("auto", "c", "posix"):
        return None
    if text.startswith(("pl", "polish")):
        return "pl"
    return "en"


def _config_lang() -> str | None:
    custom = os.environ.get("DIY_HOME")
    home = Path(custom).expanduser() if custom else Path.home() / ".diy"
    path = home / "config.toml"
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    ui = data.get("ui")
    return normalize(ui.get("lang")) if isinstance(ui, dict) else None


def _windows_lang() -> str | None:  # pragma: no cover - tylko Windows
    try:
        import ctypes

        langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()  # type: ignore[attr-defined]
    except Exception:
        return None
    # Główny identyfikator języka to dolne 10 bitów; 0x15 = polski.
    return "pl" if int(langid) & 0x3FF == 0x15 else "en"


def system_lang() -> str:
    """Język systemu: ``"pl"`` dla polskich ustawień, w pozostałych przypadkach ``"en"``."""
    for var in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        found = normalize(os.environ.get(var, "").split(":")[0])
        if found:
            return found
    if sys.platform == "win32":  # pragma: no cover - tylko Windows
        found = _windows_lang()
        if found:
            return found
    import locale

    try:
        name = locale.getlocale()[0]
    except ValueError:  # pragma: no cover
        name = None
    return normalize(name) or "en"


def detect() -> str:
    """Język według ``DIY_LANG``, potem ``[ui] lang``, potem ustawień systemu."""
    return normalize(os.environ.get(ENV_VAR)) or _config_lang() or system_lang()


def lang() -> str:
    """Bieżący język interfejsu (ustalany przy pierwszym użyciu)."""
    global _current
    if _current is None:
        _current = detect()
    return _current


def set_lang(value: str | None) -> None:
    """Ustawia język (``None`` = ustal od nowa przy następnym użyciu)."""
    global _current
    _current = normalize(value) if value is not None else None


def catalog() -> dict[str, str]:
    """Katalog tłumaczeń angielskich (tekst polski → angielski)."""
    global _catalog
    if _catalog is None:
        from diy_agent_toolkit.locales.en import MESSAGES

        _catalog = MESSAGES
    return _catalog


def tr(message: str) -> str:
    """Tłumaczy komunikat na bieżący język interfejsu."""
    if lang() == "pl":
        return message
    return catalog().get(message, message)


def pick(pl: str, en: str) -> str:
    """Wybiera wartość według języka (np. nazwę pliku szablonu)."""
    return pl if lang() == "pl" else en
