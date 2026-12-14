"""Zgodność skilli ze specyfikacją Agent Skills (agentskills.io, F-24).

Specyfikacja (https://agentskills.io/specification) opisuje nagłówek YAML pliku ``SKILL.md``:

- ``name`` (wymagane): 1-64 znaki, małe litery, cyfry i myślniki, bez myślnika na początku
  i końcu, bez ``--``, taka sama jak nazwa katalogu skilla,
- ``description`` (wymagane): 1-1024 znaki,
- ``license``, ``compatibility`` (do 500 znaków), ``metadata`` (słownik tekst → tekst),
  ``allowed-tools`` (lista narzędzi rozdzielona spacjami, eksperymentalne) - opcjonalne.

Tak jak wzorcowy walidator ``skills-ref`` i deepagents, za „małe litery” uznajemy też litery
spoza ASCII (np. ``księgowość``). Toolkit rozróżnia błędy (skill nie da się użyć: brak nazwy
lub opisu, nazwa inna niż katalog) i ostrzeżenia (skill działa, ale łamie standard, np.
podkreślnik w nazwie). Ostrzeżenia pokazują ``diy tools list``, ``diy skills check``
i ``diy doctor``; dzięki temu skille z 1.0/1.1 działają dalej bez zmian.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from diy_agent_toolkit.i18n import tr

MAX_NAME = 64
MAX_DESCRIPTION = 1024
MAX_COMPATIBILITY = 500
SPEC_FIELDS = ("name", "description", "license", "compatibility", "metadata", "allowed-tools")


@dataclass
class SkillCheck:
    """Wynik sprawdzenia nagłówka: błędy (skill nieużywalny) i ostrzeżenia (łamie standard)."""

    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def compliant(self) -> bool:
        return not self.errors and not self.warnings


def normalize(name: str) -> str:
    return unicodedata.normalize("NFKC", name.strip())


def name_problem(name: str) -> str | None:
    """Dlaczego nazwa łamie specyfikację (bez porównania z katalogiem); ``None`` = zgodna."""
    if not name:
        return tr("nazwa jest pusta")
    if len(name) > MAX_NAME:
        return tr("nazwa ma {count} znaków (najwyżej {limit})").format(
            count=len(name), limit=MAX_NAME
        )
    if name != name.lower():
        return tr("nazwa musi mieć tylko małe litery")
    if name.startswith("-") or name.endswith("-"):
        return tr("nazwa nie może zaczynać się ani kończyć myślnikiem")
    if "--" in name:
        return tr("nazwa nie może mieć dwóch myślników obok siebie")
    bad = sorted(
        {c for c in name if not (c == "-" or c.isdigit() or (c.isalpha() and c.islower()))}
    )
    if bad:
        return tr("niedozwolone znaki {chars} (tylko małe litery, cyfry i myślnik)").format(
            chars=" ".join(repr(c) for c in bad)
        )
    return None


def suggest_name(name: str) -> str:
    """Nazwa zgodna ze specyfikacją z dowolnego tekstu (``Moj_Skill`` → ``moj-skill``)."""
    text = normalize(name).lower()
    text = re.sub(r"[^\w-]+|_", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-")
    return text[:MAX_NAME].rstrip("-")


def parse_allowed_tools(raw: object) -> tuple[str, ...]:
    """``allowed-tools``: tekst rozdzielony spacjami (spec) albo lista YAML (Claude Code)."""
    if isinstance(raw, str):
        return tuple(t for t in re.split(r"[\s,]+", raw) if t)
    if isinstance(raw, list):
        return tuple(str(t).strip() for t in raw if isinstance(t, str) and t.strip())
    return ()


def parse_metadata(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items()}


def check_frontmatter(data: dict[str, Any], dir_name: str | None) -> SkillCheck:
    """Sprawdza nagłówek ``SKILL.md``. ``dir_name`` = nazwa katalogu skilla (``None`` = bez)."""
    check = SkillCheck()
    raw_name = data.get("name")
    name = normalize(str(raw_name)) if isinstance(raw_name, str | int) else ""
    if not name:
        check.errors.append(tr("brak pola name"))
    else:
        problem = name_problem(name)
        if problem:
            check.warnings.append(
                tr("pole name {name!r} łamie standard: {problem} (np. {suggestion!r})").format(
                    name=name, problem=problem, suggestion=suggest_name(name) or "moj-skill"
                )
            )
        if dir_name is not None and name != normalize(dir_name):
            check.errors.append(
                tr("pole name ({name!r}) musi być takie jak nazwa katalogu").format(name=name)
            )

    description = data.get("description")
    if not isinstance(description, str) or not description.strip():
        check.errors.append(tr("brak pola description"))
    elif len(description.strip()) > MAX_DESCRIPTION:
        check.warnings.append(
            tr(
                "pole description ma {count} znaków (najwyżej {limit}); reszta zostanie obcięta"
            ).format(count=len(description.strip()), limit=MAX_DESCRIPTION)
        )

    if "license" in data and not isinstance(data["license"], str):
        check.warnings.append(tr("pole license musi być tekstem"))
    if "compatibility" in data:
        value = data["compatibility"]
        if not isinstance(value, str) or not value.strip():
            check.warnings.append(tr("pole compatibility musi być niepustym tekstem"))
        elif len(value.strip()) > MAX_COMPATIBILITY:
            check.warnings.append(
                tr("pole compatibility ma {count} znaków (najwyżej {limit})").format(
                    count=len(value.strip()), limit=MAX_COMPATIBILITY
                )
            )
    if "metadata" in data:
        value = data["metadata"]
        if not isinstance(value, dict):
            check.warnings.append(tr("pole metadata musi być słownikiem klucz: wartość"))
        elif not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
            check.warnings.append(
                tr('pole metadata: klucze i wartości muszą być tekstem (np. version: "1.0")')
            )
    if "allowed-tools" in data and not isinstance(data["allowed-tools"], str | list):
        check.warnings.append(
            tr("pole allowed-tools musi być tekstem (nazwy rozdzielone spacjami)")
        )

    extra = sorted(str(k) for k in data if k not in SPEC_FIELDS)
    if extra:
        check.warnings.append(
            tr("pola spoza standardu: {fields} (dozwolone dodatkowe dane: metadata)").format(
                fields=", ".join(extra)
            )
        )
    return check
