"""Definicje agentów w plikach TOML (F-13).

Przykład ``.diy/agents/kursy.toml``::

    description = "Odpowiada na pytania o kursy walut"
    prompt = \"\"\"Jesteś asystentem walutowym. Kursy sprawdzaj narzędziem kurs_walut.\"\"\"
    tools = ["kurs_walut"]        # brak pola = wszystkie narzędzia z rejestru, [] = żadne
    skills = []                   # brak pola = wszystkie skille
    subagents = ["badacz"]        # inni agenci jako podagenci (narzędzie task)
    profile = "openai"            # opcjonalnie: profil z config.toml
    model = "gpt-6.2-sol"         # opcjonalnie: inny model niż w profilu
    read_only = false             # true = agent nie zapisuje plików w workspace
    approve = ["kurs_walut"]      # dodatkowe narzędzia wymagające zatwierdzenia w czacie

Nazwą agenta jest nazwa pliku bez ``.toml``.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

DEFAULT_AGENT = "default"

_LIST_FIELDS = ("tools", "skills", "subagents", "approve")
_STR_FIELDS = ("description", "prompt", "profile", "model")
_KNOWN = {*_LIST_FIELDS, *_STR_FIELDS, "read_only"}


@dataclass(frozen=True)
class AgentDef:
    """Agent z pliku TOML (albo wbudowany ``default``)."""

    name: str
    description: str = ""
    prompt: str | None = None
    # ``None`` = wszystkie z rejestru.
    tools: tuple[str, ...] | None = None
    skills: tuple[str, ...] | None = None
    subagents: tuple[str, ...] = ()
    profile: str | None = None
    model: str | None = None
    read_only: bool = False
    approve: tuple[str, ...] = ()
    scope: str = "wbudowany"
    source: str | None = None


def default_agent() -> AgentDef:
    return AgentDef(
        name=DEFAULT_AGENT,
        description=tr("Wbudowany: pliki w workspace, lista zadań, wszystkie narzędzia i skille."),
    )


def _str_list(path: Path, key: str, value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(
            tr('Agent {path}: pole {key} musi być listą nazw, np. {key} = ["nazwa"].').format(
                path=path, key=key
            )
        )
    return tuple(value)


def agent_from_dict(name: str, data: dict[str, Any], path: Path, scope: str) -> AgentDef:
    unknown = set(data) - _KNOWN
    if unknown:
        raise ConfigError(
            tr("Agent {path}: nieznane pola {x}.").format(path=path, x=", ".join(sorted(unknown))),
            hint=tr("Dozwolone pola: {x}.").format(x=", ".join(sorted(_KNOWN))),
        )
    values: dict[str, Any] = {}
    for key in _STR_FIELDS:
        if key in data:
            if not isinstance(data[key], str):
                raise ConfigError(
                    tr("Agent {path}: pole {key} musi być tekstem.").format(path=path, key=key)
                )
            values[key] = data[key].strip() or None
    for key in _LIST_FIELDS:
        if key in data:
            values[key] = _str_list(path, key, data[key])
    if "read_only" in data:
        if not isinstance(data["read_only"], bool):
            raise ConfigError(
                tr("Agent {path}: pole read_only musi być true albo false.").format(path=path)
            )
        values["read_only"] = data["read_only"]
    if name in values.get("subagents", ()):
        raise ConfigError(
            tr("Agent {path}: agent nie może być swoim własnym podagentem.").format(path=path)
        )
    values["description"] = values.get("description") or ""
    return AgentDef(name=name, scope=scope, source=str(path), **values)


def load_agent_file(path: Path, scope: str) -> AgentDef:
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(
            tr("Agent {path}: błąd składni TOML: {exc}").format(path=path, exc=exc)
        ) from None
    return agent_from_dict(path.stem, data, path, scope)
