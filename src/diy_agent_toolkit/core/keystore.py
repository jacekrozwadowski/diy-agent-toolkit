"""Klucze API i hasło do proxy w systemowym magazynie haseł (F-35, dodatek ``[keyring]``).

Magazyn to Menedżer poświadczeń Windows, Pęk kluczy macOS albo Secret Service w Linuksie,
obsługiwane przez bibliotekę ``keyring``. Każdy sekret to wpis usługi ``diy-agent-toolkit``,
a nazwą konta jest nazwa zmiennej (np. ``OPENAI_API_KEY``).

Kolejność odczytu: zmienna środowiskowa, pliki ``.env``, magazyn haseł. Wartości z magazynu
trafiają do ``os.environ`` (tak jak wartości z ``.env``), więc reszta toolkitu, np. proxy,
serwery MCP i token ``diy mcp``, działa bez zmian.

Magazyn nie pozwala wyliczyć swoich wpisów, dlatego toolkit trzyma w ``~/.diy/keyring.json``
same nazwy zapisanych zmiennych (bez wartości). Gdy ten plik jest pusty, biblioteka
``keyring`` nie jest nawet importowana, więc start bez magazynu nic nie kosztuje.
``DIY_KEYRING=0`` wyłącza odczyt z magazynu (np. w zadaniach z harmonogramu).
"""

from __future__ import annotations

import importlib.util
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

SERVICE = "diy-agent-toolkit"
INDEX_FILE = "keyring.json"
DISABLE_ENV = "DIY_KEYRING"
KEYRING = "keyring"
ENV = "env"
STORES = (KEYRING, ENV)
INSTALL_HINT = tr('Zainstaluj: pip install "diy-agent-toolkit[keyring]"')

# Zmienne wczytane z magazynu w tym procesie (dla `diy doctor` i `diy keys`).
_loaded: set[str] = set()
# Ostatni problem z odczytem (magazyn niedostępny, zablokowany itp.).
_problem: str | None = None


@dataclass(frozen=True)
class Status:
    """Stan magazynu haseł: czy można go używać i co to za magazyn."""

    available: bool
    detail: str
    installed: bool = True


def installed() -> bool:
    return importlib.util.find_spec("keyring") is not None


def disabled() -> bool:
    return os.environ.get(DISABLE_ENV, "").strip().lower() in ("0", "false", "no", "off", "nie")


def _backend_name(backend: Any) -> str:
    cls = type(backend)
    known = {
        "WinVaultKeyring": tr("Menedżer poświadczeń Windows"),
        "Keyring": tr("Pęk kluczy macOS") if cls.__module__.endswith("macOS") else "",
        "SecretServiceKeyring": "Secret Service",
        "KWallet": "KWallet",
        "KWallet5": "KWallet",
        "KWallet6": "KWallet",
    }
    label = known.get(cls.__name__) or ""
    name = f"{cls.__module__.removeprefix('keyring.backends.')}.{cls.__name__}"
    return f"{label} ({name})" if label else name


def _backend() -> Any:
    """Aktywny backend ``keyring`` albo wyjątek ConfigError z wyjaśnieniem."""
    if not installed():
        raise ConfigError(tr("Brak biblioteki keyring (magazyn haseł)."), hint=INSTALL_HINT)
    import keyring
    from keyring.backends import fail

    backend = keyring.get_keyring()
    priority = getattr(backend, "priority", 1)
    if isinstance(backend, fail.Keyring) or (isinstance(priority, (int, float)) and priority <= 0):
        raise ConfigError(
            tr("Systemowy magazyn haseł jest niedostępny."),
            hint=(
                tr(
                    "W Linuksie potrzebna jest usługa Secret Service (np. GNOME "
                    "Keyring, KWallet) i sesja D-Bus. Bez niej zapisuj klucze w "
                    "~/.diy/.env (--store env)."
                )
            ),
        )
    return backend


def status() -> Status:
    if not installed():
        return Status(False, tr("nie zainstalowany"), installed=False)
    try:
        backend = _backend()
    except ConfigError as exc:
        return Status(False, exc.message.rstrip("."))
    except Exception as exc:  # pragma: no cover - zależy od systemu
        return Status(False, tr("błąd: {exc}").format(exc=exc))
    return Status(True, _backend_name(backend))


# --- spis nazw (bez wartości) ---


def index_path() -> Path:
    from diy_agent_toolkit.core.config import diy_home

    return diy_home() / INDEX_FILE


def names() -> list[str]:
    """Nazwy zmiennych zapisanych w magazynie przez toolkit."""
    path = index_path()
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    raw = data.get("names", []) if isinstance(data, dict) else []
    return sorted({str(n) for n in raw if isinstance(n, str) and n})


def _save_names(values: set[str]) -> None:
    path = index_path()
    if not values:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    content = {
        "info": "Nazwy kluczy w systemowym magazynie haseł (diy keys). Bez wartości.",
        "service": SERVICE,
        "names": sorted(values),
    }
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# --- odczyt i zapis ---


def get(name: str) -> str | None:
    """Wartość z magazynu albo ``None``. Błąd magazynu to ConfigError."""
    backend = _backend()
    try:
        value = backend.get_password(SERVICE, name)
    except Exception as exc:
        raise ConfigError(
            tr("Nie udało się odczytać {name} z magazynu haseł: {exc}").format(name=name, exc=exc)
        ) from None
    return value or None


def set_value(name: str, value: str) -> None:
    """Zapisuje sekret w magazynie i dopisuje nazwę do spisu."""
    backend = _backend()
    try:
        backend.set_password(SERVICE, name, value)
    except Exception as exc:
        raise ConfigError(
            tr("Nie udało się zapisać {name} w magazynie haseł: {exc}").format(name=name, exc=exc),
            hint=tr("Zapisz klucz w ~/.diy/.env (--store env)."),
        ) from None
    _save_names({*names(), name})


def delete(name: str) -> bool:
    """Usuwa sekret z magazynu i ze spisu. Zwraca True, gdy był w magazynie."""
    known = set(names())
    found = False
    if installed():
        try:
            backend = _backend()
        except ConfigError:
            if name not in known:
                return False
            raise
        try:
            if backend.get_password(SERVICE, name) is not None:
                backend.delete_password(SERVICE, name)
                found = True
        except Exception as exc:
            raise ConfigError(
                tr("Nie udało się usunąć {name} z magazynu haseł: {exc}").format(name=name, exc=exc)
            ) from None
    if name in known:
        _save_names(known - {name})
        found = True
    _loaded.discard(name)
    return found


def load_into_environ() -> list[str]:
    """Wczytuje do ``os.environ`` sekrety ze spisu, których nie ma jeszcze w środowisku
    ani w ``.env`` (wywoływane po wczytaniu plików ``.env``). Błędy nie przerywają pracy:
    brakujący klucz zgłosi później zwykły komunikat, a ``problem()`` powie dlaczego."""
    global _problem
    wanted = [n for n in names() if not os.environ.get(n)]
    if not wanted or disabled():
        return []
    loaded: list[str] = []
    try:
        for name in wanted:
            value = get(name)
            if value:
                os.environ[name] = value
                _loaded.add(name)
                loaded.append(name)
        _problem = None
    except ConfigError as exc:
        _problem = exc.message
    return loaded


def was_loaded(name: str) -> bool:
    return name in _loaded


def problem() -> str | None:
    """Dlaczego nie udało się wczytać kluczy z magazynu (gdy są w spisie)."""
    if _problem:
        return _problem
    if disabled() and names():
        return tr("odczyt z magazynu haseł wyłączony ({DISABLE_ENV}=0)").format(
            DISABLE_ENV=DISABLE_ENV
        )
    return None


def missing_hint(env: str) -> str:
    """Dopisek do komunikatu o brakującym kluczu, gdy ten jest w magazynie."""
    if env in names():
        reason = problem() or tr("magazyn nie zwrócił wartości")
        return tr(
            " Klucz {env} jest zapisany w magazynie haseł, ale nie udało się "
            "go odczytać ({reason}). Cron i Harmonogram zadań często nie mają "
            "dostępu do magazynu: przenieś klucz do pliku poleceniem `diy keys "
            "move {env} --to env`."
        ).format(env=env, reason=reason)
    return ""


# --- zapis w wybranym miejscu ---


def default_store() -> str:
    """Magazyn haseł, gdy działa; w przeciwnym razie plik .env."""
    return KEYRING if status().available else ENV


def store_secret(name: str, value: str, store: str) -> str:
    """Zapisuje sekret w magazynie albo w ``~/.diy/.env`` i usuwa go z drugiego miejsca,
    żeby nie było dwóch różnych wartości. Zwraca opis miejsca zapisu."""
    from diy_agent_toolkit.core import config

    if store not in STORES:
        raise ConfigError(
            tr("Nieznane miejsce zapisu {store!r}.").format(store=store),
            hint=tr("Dozwolone: keyring, env."),
        )
    if store == KEYRING:
        set_value(name, value)
        config.remove_env_value(name)
        where = tr("magazynie haseł ({detail})").format(detail=status().detail)
    else:
        where = str(config.save_env_value(name, value))
        if name in names():
            delete(name)
    os.environ[name] = value
    return where


def store_label(store: str) -> str:
    from diy_agent_toolkit.core import config

    if store == KEYRING:
        return tr("magazyn haseł")
    return str(config.diy_home() / config.ENV_FILE)
