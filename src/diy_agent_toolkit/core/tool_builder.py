"""Agent-konstruktor narzędzi i skilli: kod lub SKILL.md z opisu słownego (F-15).

Narzędzie: model pisze plik ``<nazwa>.py`` z funkcją ``@tool`` oraz ``test_<nazwa>.py``.
Toolkit sprawdza składnię, a potem w osobnym procesie (z limitem czasu i bez kluczy API
w środowisku) wczytuje narzędzie i uruchamia jego testy. Błędy wracają do modelu, który
poprawia pliki (do ``MAX_FIXES`` razy). Dopiero sprawdzone pliki trafiają do
``.diy/tools/``, gdzie rejestr widzi je automatycznie.

Skill: model pisze ``SKILL.md``; toolkit sprawdza nagłówek (name, description) tak jak
rejestr przy wczytywaniu.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from diy_agent_toolkit.i18n import tr

MAX_FIXES = 3
CHECK_TIMEOUT = 90

TOOL_GUIDE = tr(
    "Jesteś agentem-konstruktorem DIY Agent Toolkit. Piszesz własne "
    "narzędzie dla agenta LLM:\nplik Pythona z jedną funkcją z "
    "dekoratorem @tool oraz plik z testami.\n\nWzór pliku "
    'narzędzia:\n\n```python\n"""Krótki opis modułu."""\n\nfrom typing '
    "import Annotated\n\nfrom diy_agent_toolkit import tool\n\n\n@tool\ndef "
    '{name}(\n    tekst: Annotated[str, "Opis parametru dla modelu"],\n  '
    '  limit: Annotated[int, "Opis parametru"] = 10,\n) -> dict[str, '
    'int]:\n    """Co robi narzędzie i kiedy agent ma go użyć (jedno '
    'lub dwa zdania)."""\n    ...\n    return {{"wynik": 1}}\n```\n\nWzór '
    "pliku testu (funkcje test_* bez parametrów, zwykłe assert, bez "
    "pytesta):\n\n```python\nfrom {name} import {name}\n\n\ndef "
    'test_podstawowy() -> None:\n    wynik = {name}.invoke({{"tekst": '
    '"Ala ma kota"}})\n    assert wynik == {{"wynik": '
    "1}}\n```\n\nZasady:\n- Funkcja nazywa się dokładnie {name}. Opis "
    "(docstring) i opisy parametrów (Annotated) są\n  dla modelu: pisz "
    "je konkretnie, po polsku.\n- Zwracaj proste dane (str, int, float, "
    "bool, list, dict), które da się zapisać jako JSON.\n- Używaj "
    "biblioteki standardowej Pythona. Do HTTP używaj\n  `from "
    "diy_agent_toolkit import http_client` i `with http_client() as "
    "client:\n  client.get(url)` (httpx z ustawieniami proxy "
    "użytkownika). Inne paczki tylko te,\n  które podał użytkownik.\n- "
    "Narzędzie, które usuwa lub nadpisuje dane albo wysyła coś na "
    "zewnątrz, oznacz\n  @tool(risky=True): w czacie każde wywołanie "
    "będzie czekać na zgodę.\n- Ścieżki plików traktuj względem "
    "bieżącego katalogu (katalogu roboczego użytkownika).\n- Błędne "
    "dane wejściowe zgłaszaj wyjątkiem ValueError z czytelnym "
    "komunikatem po polsku.\n- Testy nie mogą zależeć od internetu ani "
    "plików użytkownika: część sieciową wydziel\n  do osobnej funkcji i "
    "w teście podmień ją (np. przypisaniem w module) albo testuj "
    "logikę\n  przetwarzania danych. Testy tworzą potrzebne pliki w "
    "katalogu tymczasowym (tempfile).\n- Napisz od 2 do 4 testów: "
    "typowy przypadek i co najmniej jeden brzegowy lub "
    "błędny.\n\nOdpowiedz dwoma blokami kodu, bez komentarza poza nimi: "
    "najpierw ```python z plikiem\n{name}.py, potem ```python z plikiem "
    "test_{name}.py.\n"
)

SKILL_GUIDE = tr(
    "Jesteś agentem-konstruktorem DIY Agent Toolkit. Piszesz skill: "
    "plik SKILL.md z\ninstrukcjami, po które agent LLM sięga, gdy "
    "zadanie pasuje do opisu skilla.\n\nFormat:\n\n```markdown\n---\nname: "
    "{name}\ndescription: Jedno lub dwa zdania, co robi skill i KIEDY "
    "agent ma go użyć (po tym opisie\n  agent decyduje, czy czytać "
    "resztę).\n---\n\n# Tytuł\n\n## Kiedy używać\n- ...\n\n## Kroki\n1. ...\n\n## "
    "Zasady\n- ...\n```\n\nZasady:\n- Pole name ma wartość dokładnie "
    "{name}. description: maks. 1024 znaki, konkretnie.\n- Kroki mają "
    "być wykonalne narzędziami agenta: ls, glob, grep, read_file, "
    "write_file,\n  edit_file{extra_tools}.\n- Pisz po polsku, zwięźle. "
    "Gdy kroki wymagają wzoru dokumentu, umieść go w "
    "treści.\n\nOdpowiedz jednym blokiem ```markdown z całą zawartością "
    "SKILL.md, bez komentarza.\n"
)

_BLOCK = re.compile(r"```([a-zA-Z]*)[^\n]*\n(.*?)```", re.DOTALL)


def outer_block(text: str, languages: tuple[str, ...]) -> str | None:
    """Treść od pierwszego płotu ```<język> do ostatniego ``` (z blokami w środku)."""
    lines = text.splitlines()
    start = next(
        (
            i
            for i, line in enumerate(lines)
            if line.startswith("```") and line[3:].strip().lower() in languages
        ),
        None,
    )
    if start is None:
        return None
    end = next((i for i in range(len(lines) - 1, start, -1) if lines[i].strip() == "```"), None)
    if end is None:
        return None
    return "\n".join(lines[start + 1 : end]).strip() + "\n"


def extract_blocks(text: str, languages: tuple[str, ...]) -> list[str]:
    """Bloki kodu w podanych językach (pusta nazwa języka też pasuje)."""
    return [
        body.strip() + "\n"
        for lang, body in _BLOCK.findall(text)
        if lang.lower() in languages or not lang
    ]


_EXAMPLE_VALUES = {"integer": "1", "number": "1.5", "boolean": "true"}


def example_args(info: dict[str, Any] | None) -> str:
    """Przykładowe ``--arg`` dla ``diy tools test`` z wymaganych parametrów narzędzia."""
    if not info:
        return ""
    args: dict[str, Any] = info.get("args") or {}
    names = [n for n in info.get("required") or [] if n in args] or list(args)[:1]
    parts = []
    for name in names:
        kind = str((args.get(name) or {}).get("type", ""))
        value = _EXAMPLE_VALUES.get(kind, tr('"wartość"'))
        parts.append(f"--arg {name}={value}")
    return " ".join(parts)


@dataclass
class ToolBuild:
    code: str = ""
    test_code: str = ""
    errors: list[str] = field(default_factory=list)
    attempts: int = 0
    tests: list[dict[str, Any]] = field(default_factory=list)
    info: dict[str, Any] | None = None
    output: str = ""

    @property
    def ok(self) -> bool:
        return not self.errors and bool(self.code)


def _env_without_secrets() -> dict[str, str]:
    from diy_agent_toolkit import i18n
    from diy_agent_toolkit.core.security import shell_env

    env = shell_env()
    # Komunikaty sprawdzenia w języku interfejsu (F-36).
    env[i18n.ENV_VAR] = i18n.lang()
    return env


def check_tool_files(
    code: str, test_code: str, name: str, *, workspace: Path, timeout: int = CHECK_TIMEOUT
) -> ToolBuild:
    """Składnia, wczytanie i testy narzędzia w osobnym procesie (katalog tymczasowy)."""
    from diy_agent_toolkit.core.tool_check import MARKER

    build = ToolBuild(code=code, test_code=test_code)
    for filename, source in ((f"{name}.py", code), (f"test_{name}.py", test_code)):
        try:
            compile(source, filename, "exec")
        except SyntaxError as exc:
            build.errors.append(
                tr("Błąd składni w {filename}, linia {lineno}: {msg}").format(
                    filename=filename, lineno=exc.lineno, msg=exc.msg
                )
            )
    if build.errors:
        return build
    with tempfile.TemporaryDirectory(prefix="diy-tool-") as tmp:
        folder = Path(tmp)
        tool_path = folder / f"{name}.py"
        test_path = folder / f"test_{name}.py"
        tool_path.write_text(code, encoding="utf-8")
        test_path.write_text(test_code, encoding="utf-8")
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "diy_agent_toolkit.core.tool_check",
                    str(tool_path),
                    str(test_path),
                    name,
                ],
                cwd=str(workspace),
                env=_env_without_secrets(),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            build.errors.append(
                tr(
                    "Testy trwały dłużej niż {timeout} s (zawieszenie, pętla albo "
                    "sieć). Testy muszą być szybkie i nie mogą korzystać z internetu."
                ).format(timeout=timeout)
            )
            return build
    from diy_agent_toolkit.core.security import decode_output

    out = decode_output(proc.stdout)
    line = next((x for x in reversed(out.splitlines()) if x.startswith(MARKER)), None)
    if line is None:
        err = decode_output(proc.stderr).strip()[-1500:]
        build.errors.append(
            tr("Sprawdzenie narzędzia nie zakończyło się (kod {returncode}): {err}").format(
                returncode=proc.returncode, err=err
            )
        )
        return build
    report = json.loads(line[len(MARKER) :])
    build.errors = list(report.get("errors", []))
    build.tests = list(report.get("tests", []))
    build.info = report.get("tool")
    build.output = str(report.get("stdout", ""))
    return build


def build_tool(
    model: Any,
    description: str,
    *,
    name: str,
    workspace: Path,
    on_attempt: Callable[[int, ToolBuild], None] | None = None,
    check: Callable[[str, str], ToolBuild] | None = None,
) -> ToolBuild:
    """Prosi model o narzędzie z testami i poprawia je, aż testy przejdą."""
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

    run_check = check or (
        lambda code, test: check_tool_files(code, test, name, workspace=workspace)
    )
    messages: list[Any] = [
        SystemMessage(content=TOOL_GUIDE.format(name=name)),
        HumanMessage(
            content=tr("Nazwa narzędzia: {name}\nCo ma robić:\n{description}").format(
                name=name, description=description.strip()
            )
        ),
    ]
    build = ToolBuild()
    for attempt in range(1, MAX_FIXES + 2):
        reply = model.invoke(messages)
        content = reply.content if isinstance(reply.content, str) else str(reply.text)
        blocks = extract_blocks(content, ("python", "py"))
        if len(blocks) < 2:
            build = ToolBuild(
                code=blocks[0] if blocks else "",
                errors=[tr("Odpowiedź musi mieć dwa bloki ```python: narzędzie i test.")],
            )
        else:
            build = run_check(blocks[0], blocks[1])
        build.attempts = attempt
        if on_attempt is not None:
            on_attempt(attempt, build)
        if build.ok:
            return build
        messages += [
            AIMessage(content=content),
            HumanMessage(
                content=tr(
                    "Sprawdzenie nie przeszło. Popraw kod lub testy i zwróć oba pliki "
                    "ponownie (dwa bloki ```python):\n"
                )
                + "\n".join(f"- {e}" for e in build.errors)
            ),
        ]
    return build


@dataclass
class SkillBuild:
    text: str = ""
    errors: list[str] = field(default_factory=list)
    attempts: int = 0
    description: str = ""

    @property
    def ok(self) -> bool:
        return not self.errors and bool(self.text)


def check_skill_text(text: str, name: str) -> SkillBuild:
    from diy_agent_toolkit.core.registry import SKILL_FILE, load_skill

    build = SkillBuild(text=text)
    with tempfile.TemporaryDirectory(prefix="diy-skill-") as tmp:
        folder = Path(tmp) / name
        folder.mkdir()
        (folder / SKILL_FILE).write_text(text, encoding="utf-8")
        try:
            entry = load_skill(folder, "projekt")
        except Exception as exc:  # każdy problem nagłówka wraca do modelu
            build.errors.append(tr("Zły nagłówek SKILL.md: {exc}").format(exc=exc))
            return build
    # Skill z agenta-konstruktora ma być w pełni zgodny ze standardem Agent Skills (F-24).
    build.errors.extend(
        tr("Niezgodność ze standardem Agent Skills: {warning}").format(warning=w)
        for w in entry.warnings
    )
    if len(text.splitlines()) < 6:
        build.errors.append(tr("Treść skilla jest za krótka: dodaj sekcje z krokami i zasadami."))
    build.description = entry.description
    return build


def build_skill(
    model: Any,
    description: str,
    *,
    name: str,
    shell: bool = False,
    on_attempt: Callable[[int, SkillBuild], None] | None = None,
) -> SkillBuild:
    """Prosi model o SKILL.md i poprawia go, aż nagłówek będzie poprawny."""
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

    extra = tr(", shell (komendy powłoki)") if shell else ""
    messages: list[Any] = [
        SystemMessage(content=SKILL_GUIDE.format(name=name, extra_tools=extra)),
        HumanMessage(
            content=tr("Nazwa skilla: {name}\nCo ma robić:\n{description}").format(
                name=name, description=description.strip()
            )
        ),
    ]
    build = SkillBuild()
    for attempt in range(1, MAX_FIXES + 2):
        reply = model.invoke(messages)
        content = reply.content if isinstance(reply.content, str) else str(reply.text)
        text = outer_block(content, ("markdown", "md")) or content.strip() + "\n"
        build = check_skill_text(text, name)
        build.attempts = attempt
        if on_attempt is not None:
            on_attempt(attempt, build)
        if build.ok:
            return build
        messages += [
            AIMessage(content=content),
            HumanMessage(
                content=tr("Plik ma błędy. Popraw je i zwróć cały SKILL.md ponownie:\n")
                + "\n".join(f"- {e}" for e in build.errors)
            ),
        ]
    return build
