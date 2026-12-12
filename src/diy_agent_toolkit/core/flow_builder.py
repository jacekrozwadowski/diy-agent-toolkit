"""Agent-konstruktor przepływów: plik YAML z opisu słownego (F-59).

Model dostaje opis formatu, listę narzędzi (z argumentami) i agentów, pisze plik YAML,
a toolkit sprawdza go tak jak ``diy flow validate``. Przy błędach model dostaje ich listę
i poprawia plik (do ``MAX_FIXES`` razy).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.core.flows import Report, flow_from_yaml, validate
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.registry import Registry

MAX_FIXES = 2

FORMAT_GUIDE = tr(
    "Piszesz plik przepływu (automatyzacji) DIY Agent Toolkit w YAML. "
    "Format:\n\nname: nazwa-przeplywu            # małe litery, cyfry, - "
    "i _\ndescription: Jedno zdanie, co robi przepływ\ninputs:           "
    "               # parametry wejściowe (typ, opis, default; bez "
    "default = wymagany)\n  katalog: {type: string, default: dane, "
    "description: Katalog z plikami}\n  limit: {type: integer, default: "
    "5}\napprove: [write_file]            # narzędzia, których kroki "
    "mogą używać bez pytania człowieka\nsteps:\n  - id: pobierz          "
    "        # unikalny identyfikator kroku\n    tool: nazwa_narzedzia  "
    "      # narzędzie z listy poniżej, wywołanie bez modelu\n    with: "
    '{arg: "${{ inputs.katalog }}"}\n  - id: podsumuj\n    agent: '
    "default               # zadanie dla agenta (agent z listy "
    'poniżej)\n    prompt: "Podsumuj: ${{ steps.pobierz.output }}"\n    '
    "read_only: true              # agent tylko czyta pliki\n    "
    "format: json                 # opcjonalnie: odpowiedź agenta jako "
    "dane JSON\n  - id: przelicz\n    python: skrypty/plik.py:funkcja   "
    "# funkcja Pythona (tylko gdy użytkownik o to prosi)\n    with: {x: "
    '1}\n\nSterowanie krokami (opcjonalne pola kroku):\n  when: "${{ '
    'len(steps.pobierz.output) > 0 }}"   # warunek\n  for_each: "${{ '
    'inputs.lista }}"                # pętla; element to item, numer '
    "to index\n  retry: 2                                       # "
    "ponowienia przy błędzie\n  on_error: continue                      "
    "       # albo krok / lista kroków przy błędzie\n\nWyrażenia ${{ ... "
    "}}: inputs.<nazwa>, steps.<id>.output, item, index, "
    "error.message\n(w on_error); operatory porównania, and/or/not; "
    "funkcje len, str, int, float, lower,\nupper, join, json, "
    'default.\noutput: "${{ steps.podsumuj.output }}"   # wynik '
    "przepływu; bez pola = wynik ostatniego kroku\n\nZasady:\n- Używaj "
    "tylko narzędzi i agentów z listy. Argumenty narzędzi muszą "
    "zgadzać się ze schematem.\n- Gdy krok agenta ma zapisywać pliki, "
    "dodaj write_file (i edit_file) do approve.\n- Zwróć wyłącznie "
    "zawartość pliku YAML w jednym bloku ```yaml, bez komentarza.\n"
)


def _catalog(registry: Registry | None) -> str:
    if registry is None:
        return tr("Narzędzia: (brak)\nAgenci: default")
    lines = [tr("Narzędzia (nazwa: opis; argumenty JSON Schema):")]
    if not registry.tools:
        lines.append(tr("  (brak własnych narzędzi; użyj kroków agent)"))
    for entry in sorted(registry.tools.values(), key=lambda e: e.name):
        schema = entry.args_schema()
        args = json.dumps(
            {"properties": schema.get("properties", {}), "required": schema.get("required", [])},
            ensure_ascii=False,
        )
        risky = tr(" [wymaga zgody: dodaj do approve]") if entry.risky else ""
        lines.append(f"  - {entry.name}: {entry.description[:200]}{risky}; {args}")
    lines.append(tr("Agenci:"))
    for name in registry.agent_names():
        definition = registry.agent(name)
        lines.append(f"  - {name}: {definition.description}")
    return "\n".join(lines)


_YAML_BLOCK = re.compile(r"```(?:ya?ml)?\s*\n(.*?)```", re.DOTALL)


def extract_yaml(text: str) -> str:
    match = _YAML_BLOCK.search(text)
    return (match.group(1) if match else text).strip() + "\n"


@dataclass
class BuildResult:
    text: str
    report: Report
    attempts: int
    errors_seen: list[list[str]] = field(default_factory=list)


def _check(text: str, path: Path, registry: Registry | None) -> Report:
    import yaml  # type: ignore[import-untyped]

    report = Report()
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        report.errors.append(tr("Błąd składni YAML: {exc}").format(exc=exc))
        return report
    try:
        flow = flow_from_yaml(data, path)
    except ConfigError as exc:
        report.errors.append(exc.message)
        return report
    return validate(flow, registry)


def build_flow(
    model: Any,
    description: str,
    *,
    name: str,
    path: Path,
    registry: Registry | None,
    on_attempt: Callable[[int, list[str]], None] | None = None,
) -> BuildResult:
    """Prosi model o plik przepływu i poprawia go, aż przejdzie walidację."""
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

    messages: list[Any] = [
        SystemMessage(content=f"{FORMAT_GUIDE}\n{_catalog(registry)}\n"),
        HumanMessage(
            content=tr("Nazwa przepływu: {name}\nOpis, co ma robić:\n{description}").format(
                name=name, description=description.strip()
            )
        ),
    ]
    seen: list[list[str]] = []
    text = ""
    report = Report()
    for attempt in range(1, MAX_FIXES + 2):
        reply = model.invoke(messages)
        content = reply.content if isinstance(reply.content, str) else str(reply.text)
        text = extract_yaml(content)
        report = _check(text, path, registry)
        if on_attempt is not None:
            on_attempt(attempt, report.errors)
        if report.ok:
            return BuildResult(text=text, report=report, attempts=attempt, errors_seen=seen)
        seen.append(list(report.errors))
        messages += [
            AIMessage(content=content),
            HumanMessage(
                content=tr("Plik ma błędy. Popraw je i zwróć cały plik ponownie:\n")
                + "\n".join(f"- {e}" for e in report.errors)
            ),
        ]
    return BuildResult(text=text, report=report, attempts=MAX_FIXES + 1, errors_seen=seen)
