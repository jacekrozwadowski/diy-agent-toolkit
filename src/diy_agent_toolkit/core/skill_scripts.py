"""Uruchamianie skryptów skilli (F-26) i zawężanie narzędzi według ``allowed-tools`` (F-28).

Skille ze standardu Agent Skills mają często katalog ``scripts/`` (np. ``pdf`` wypełnia
formularze skryptem Pythona). Agent uruchamia je narzędziem ``run_skill_script``, a nie
powłoką:

- skrypt musi leżeć w katalogu jednego ze skilli agenta (bez ``..`` i dowiązań na zewnątrz),
- program uruchamia się bez powłoki (lista argumentów), w katalogu workspace,
- środowisko jest jak dla komend powłoki: bez kluczy API, tokenów i haseł (N-20),
- ``PYTHONPATH`` dostaje katalog zależności tego skilla (``~/.diy/skill-deps/<skill>``),
- działa limit czasu z ``[skills] timeout``,
- w czacie każde uruchomienie czeka na zgodę („zawsze” = dla tego skilla do końca sesji);
  bez człowieka (``diy run``) działają tylko skille z ``[skills] allow``, a w przepływie
  zgodę daje ``approve: [run_skill_script]``.

``allowed-tools`` w nagłówku ``SKILL.md`` to lista narzędzi, których skill potrzebuje.
Gdy agent w bieżącym zadaniu przeczyta ``SKILL.md`` skilla z taką listą, do końca zadania
(do następnej wiadomości użytkownika) może użyć tylko tych narzędzi oraz narzędzi do
czytania plików; inne wywołania dostają odmowę. Nazwy z Claude Code (``Read``, ``Write``,
``Bash(git:*)``...) są tłumaczone na narzędzia toolkitu.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from diy_agent_toolkit.core.security import SCRIPT_TOOL, SHELL_TOOL
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.factory import AgentOptions
    from diy_agent_toolkit.core.registry import SkillEntry

# Pliki, które da się uruchomić, i czym (``None`` = sam plik, np. .exe).
PYTHON_SUFFIXES = {".py", ".pyw"}
SCRIPT_RUNNERS: dict[str, tuple[str, ...]] = {
    ".sh": ("bash", "sh"),
    ".bash": ("bash",),
    ".js": ("node",),
    ".mjs": ("node",),
    ".cjs": ("node",),
    ".ps1": ("pwsh", "powershell"),
    ".rb": ("ruby",),
    ".pl": ("perl",),
}
WINDOWS_BATCH = {".bat", ".cmd"}
MAX_LISTED = 12

# Narzędzia, które agent ma zawsze, także gdy skill zawęża listę (czytanie plików skilla).
CORE_TOOLS = frozenset({"read_file", "ls", "glob", "grep", "write_todos", SCRIPT_TOOL})

# Nazwy narzędzi Claude Code (allowed-tools w skillach Anthropic) → narzędzia toolkitu.
CLAUDE_CODE_TOOLS: dict[str, tuple[str, ...]] = {
    "read": ("read_file", "read_pdf"),
    "write": ("write_file",),
    "edit": ("edit_file",),
    "multiedit": ("edit_file",),
    "notebookedit": ("edit_file",),
    "glob": ("glob",),
    "grep": ("grep",),
    "ls": ("ls",),
    "bash": (SHELL_TOOL,),
    "task": ("task",),
    "agent": ("task",),
    "todowrite": ("write_todos",),
}

_TOOL_NAME = re.compile(r"^([A-Za-z_][\w.-]*)(\(.*\))?$")


# --- pliki skryptów ---


def is_script(rel: str) -> bool:
    """Czy plik skilla można uruchomić narzędziem ``run_skill_script``."""
    suffix = Path(rel).suffix.lower()
    return (
        suffix in PYTHON_SUFFIXES
        or suffix in SCRIPT_RUNNERS
        or (os.name == "nt" and suffix in WINDOWS_BATCH | {".exe"})
    )


def list_scripts(skill_dir: Path, limit: int | None = None) -> list[str]:
    """Skrypty skilla (ścieżki względne, ``/``); najpierw ``scripts/``, bez ``__init__.py``."""
    from diy_agent_toolkit.core.skill_deps import SKIP_DIRS

    found: list[str] = []
    for current, dirs, files in os.walk(skill_dir, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(files):
            rel = (Path(current) / name).relative_to(skill_dir).as_posix()
            if name == "__init__.py" or not is_script(rel):
                continue
            found.append(rel)
    found.sort(key=lambda r: (not r.startswith("scripts/"), r))
    return found[:limit] if limit else found


def skills_with_scripts(skills: Iterable[SkillEntry]) -> list[SkillEntry]:
    return [s for s in skills if list_scripts(s.path, 1)]


def resolve_script(skill: SkillEntry, script: str) -> Path:
    """Plik skryptu w katalogu skilla; ``ValueError``, gdy ścieżka wychodzi poza skill."""
    raw = script.strip().replace("\\", "/")
    # Agent czasem podaje pełną ścieżkę wirtualną: /.diy-skills/main/project/pdf/scripts/x.py
    marker = f"/{skill.name}/"
    if raw.startswith("/") and marker in raw:
        raw = raw.split(marker, 1)[1]
    raw = raw.lstrip("/").removeprefix("./")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." or p.startswith("~") for p in parts):
        raise ValueError(
            tr("Ścieżka skryptu {script!r} wychodzi poza katalog skilla.").format(script=script)
        )
    root = skill.path.resolve()
    target = root.joinpath(*parts).resolve()
    if not target.is_relative_to(root) or target == root:
        raise ValueError(
            tr("Ścieżka skryptu {script!r} wychodzi poza katalog skilla.").format(script=script)
        )
    return target


def command_for(path: Path) -> list[str]:
    """Polecenie uruchamiające skrypt (bez powłoki). ``ValueError``, gdy brak programu."""
    suffix = path.suffix.lower()
    if suffix in PYTHON_SUFFIXES:
        # Python toolkitu: skrypt widzi biblioteki toolkitu i zależności skilla.
        return [sys.executable, str(path)]
    if os.name == "nt" and suffix in WINDOWS_BATCH:
        return ["cmd.exe", "/d", "/c", str(path)]
    if os.name == "nt" and suffix == ".exe":
        return [str(path)]
    runners = SCRIPT_RUNNERS.get(suffix)
    if runners:
        for runner in runners:
            program = shutil.which(runner)
            if program:
                if suffix == ".ps1":
                    return [program, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)]
                return [program, str(path)]
        raise ValueError(
            tr("Do uruchomienia {name} potrzebny jest program {x}, którego nie ma w PATH.").format(
                name=path.name, x=" albo ".join(runners)
            )
        )
    raise ValueError(
        tr("Nie wiem, jak uruchomić plik {name} (obsługiwane: {x}).").format(
            name=path.name,
            x=", ".join(sorted({*PYTHON_SUFFIXES, *SCRIPT_RUNNERS})),
        )
    )


def map_argument(arg: str, workspace: Path, options: AgentOptions) -> str:
    """Ścieżka w stylu agenta (``/dane/x.pdf``) jako ścieżka na dysku; reszta bez zmian.

    Narzędzia plikowe agenta widzą workspace jako ``/``, a skrypt działa na prawdziwym
    dysku: ``/dane/x.pdf`` zamieniamy na ``<workspace>/dane/x.pdf``, a ścieżkę pliku
    skilla (``/.diy-skills/...``) na jego katalog.
    """
    from diy_agent_toolkit.core.factory import SKILLS_ROOT, resolve_virtual

    if not arg.startswith("/") or arg.startswith("//") or "\n" in arg:
        return arg
    if arg.startswith(SKILLS_ROOT):
        for skill in options.skills:
            marker = f"/{skill.name}/"
            if marker in arg:
                rest = arg.split(marker, 1)[1]
                try:
                    return str(resolve_script(skill, rest))
                except ValueError:
                    return arg
        return arg
    first = arg.strip("/").split("/", 1)[0]
    mounts = {d.mount.strip("/").split("/")[0] for d in options.security.dirs}
    if not first or not ((workspace / first).exists() or first in mounts):
        return arg
    try:
        return str(resolve_virtual(arg, workspace, options.security))
    except ValueError:
        return arg


_MISSING_MODULE = re.compile(r"ModuleNotFoundError: No module named '([^'.]+)")


def missing_module_hint(output: str, skills: Sequence[str]) -> str:
    """Podpowiedź dla agenta, gdy skrypt lub komenda nie znalazła pakietu Pythona."""
    missing = _MISSING_MODULE.search(output)
    if not missing or not skills:
        return ""
    from diy_agent_toolkit.core.skill_deps import pip_name

    module = missing.group(1)
    target = skills[0] if len(skills) == 1 else "<skill>"
    return tr(
        "\nBrakuje pakietu Pythona {module}. Nie instaluj go sam (pip install): powiedz "
        "użytkownikowi, żeby uruchomił: diy skills deps {skill} --package {package}"
    ).format(module=module, skill=target, package=pip_name(module))


def deps_note(skills: Sequence[SkillEntry]) -> str:
    """Dopisek do promptu o pakietach Pythona dla skilli (F-27)."""
    if not skills:
        return ""
    from diy_agent_toolkit.core.skill_deps import deps_dir

    ready = [s.name for s in skills if deps_dir(s.name).is_dir()]
    lines = [
        tr(
            "Nie instaluj pakietów Pythona (pip install) ani innych programów. Gdy skryptowi "
            "skilla brakuje pakietu, poproś użytkownika o polecenie: diy skills deps <skill> "
            "--package <pakiet>."
        )
    ]
    if ready:
        lines.append(
            tr(
                "Pakiety zainstalowane dla skilli {names} są dostępne w Pythonie uruchamianym "
                "przez {tool} i w komendach powłoki (python ...)."
            ).format(names=", ".join(ready), tool=SCRIPT_TOOL)
        )
    return "\n".join(lines)


def script_tool(workspace: Path, options: AgentOptions) -> Any:
    """Narzędzie ``run_skill_script`` (F-26)."""
    from langchain_core.tools import StructuredTool

    from diy_agent_toolkit.core import skill_deps
    from diy_agent_toolkit.core.security import run_command, shell_env

    settings = options.security.scripts
    guard = options.script_mode == "allowlist"
    by_name = {s.name: s for s in options.skills}

    def run_skill_script(
        skill: str,
        script: str,
        arguments: list[str] | None = None,
        timeout: int | None = None,
    ) -> str:
        entry = by_name.get(skill.strip())
        if entry is None:
            return tr("Błąd: nie ma skilla {skill!r}. Twoje skille: {known}.").format(
                skill=skill, known=", ".join(sorted(by_name)) or tr("(brak)")
            )
        if guard and not settings.allowed(entry.name):
            return tr(
                "Odrzucono: skrypty skilla {skill} nie są na liście dozwolonych ([skills] "
                "allow), a nikt nie może teraz zatwierdzić uruchomienia. Nie ponawiaj; "
                "zrób zadanie inaczej albo opisz, co trzeba uruchomić ręcznie."
            ).format(skill=entry.name)
        try:
            path = resolve_script(entry, script)
            if not path.is_file():
                listed = ", ".join(list_scripts(entry.path, MAX_LISTED)) or tr("(brak)")
                return tr("Błąd: skill {skill} nie ma pliku {script}. Skrypty: {listed}.").format(
                    skill=entry.name, script=script, listed=listed
                )
            command = command_for(path)
        except ValueError as exc:
            return tr("Błąd: {exc}").format(exc=exc)
        command += [map_argument(str(a), workspace, options) for a in arguments or []]
        env = shell_env()
        env["PYTHONIOENCODING"] = "utf-8"
        env["DIY_SKILL_DIR"] = str(entry.path)
        pythonpath = skill_deps.python_path(entry.name, env.get("PYTHONPATH"))
        if pythonpath:
            env["PYTHONPATH"] = pythonpath
        limit = min(timeout, settings.timeout) if timeout and timeout > 0 else settings.timeout
        result = run_command(command, cwd=workspace, env=env, timeout=limit)
        output = result.output.rstrip() or tr("(brak wyjścia)")
        if result.truncated:
            output += tr("\n[wyjście skrócone]")
        if result.timed_out:
            output += tr("\n[przerwano po {limit} s; skrypt trwał za długo]").format(limit=limit)
        elif result.exit_code:
            output += tr("\n\nKod wyjścia: {exit_code}").format(exit_code=result.exit_code)
            output += missing_module_hint(result.output, [entry.name])
        return output

    return StructuredTool.from_function(
        run_skill_script,
        name=SCRIPT_TOOL,
        description=tr(
            "Uruchamia skrypt z katalogu skilla (np. scripts/fill_form.py) i zwraca jego "
            "wyjście oraz kod wyjścia, gdy jest różny od 0. skill: nazwa skilla. script: "
            "ścieżka skryptu względem katalogu skilla. arguments: argumenty skryptu jako lista "
            "napisów; ścieżki plików z workspace podawaj jak w narzędziach plikowych (np. "
            "/dane/x.pdf). Katalogiem bieżącym skryptu jest workspace. timeout: opcjonalny "
            "limit w sekundach."
        ),
    )


def prompt_note(options: AgentOptions, skills: Sequence[SkillEntry]) -> str:
    """Dopisek do promptu: jakie skille mają skrypty i jak je uruchamiać."""
    if not skills:
        return ""
    lines = [
        tr(
            "Skrypty skilli możesz uruchamiać narzędziem {tool}(skill, script, arguments), "
            "mimo że opis skilli poniżej mówi, że nie da się ich wykonać; nie uruchamiaj ich "
            "powłoką. script to ścieżka względem katalogu skilla (np. scripts/x.py). "
            "Skrypty mają te skille: {names}."
        ).format(tool=SCRIPT_TOOL, names=", ".join(s.name for s in skills))
    ]
    if options.script_mode == "ask":
        lines.append(tr("Każde uruchomienie skryptu wymaga zgody użytkownika."))
    elif options.script_mode == "allowlist":
        allowed = [s.name for s in skills if options.security.scripts.allowed(s.name)]
        lines.append(
            tr("Pracujesz bez człowieka: działają tylko skrypty skilli {x}.").format(
                x=", ".join(allowed)
            )
            if allowed
            else tr("Pracujesz bez człowieka: skrypty skilli nie zostaną uruchomione.")
        )
    return "\n".join(lines)


# --- allowed-tools (F-28) ---


def map_allowed_tools(names: Iterable[str]) -> tuple[set[str], list[str]]:
    """Nazwy z ``allowed-tools`` jako narzędzia toolkitu; drugi element: nieznane nazwy.

    Nazwy toolkitu (``read_file``, ``shell``, ``moje_narzedzie``) przechodzą bez zmian;
    nazwy Claude Code tłumaczymy (``Bash(git:*)`` → ``shell``); ``mcp__serwer__narz``
    → ``serwer__narz``.
    """
    tools: set[str] = set()
    unknown: list[str] = []  # wpisy, które nie wyglądają jak nazwa narzędzia
    for raw in names:
        match = _TOOL_NAME.match(raw.strip())
        if not match:
            unknown.append(raw)
            continue
        name = match.group(1)
        mapped = CLAUDE_CODE_TOOLS.get(name.lower()) if name[:1].isupper() else None
        if mapped:
            tools.update(mapped)
        elif name.startswith("mcp__"):
            tools.add(name.removeprefix("mcp__"))
        else:
            tools.add(name)
    return tools, unknown


def _skill_from_path(path: str, skills: dict[str, SkillEntry]) -> SkillEntry | None:
    from diy_agent_toolkit.core.registry import SKILL_FILE

    parts = [p for p in str(path).replace("\\", "/").split("/") if p]
    if len(parts) < 2 or parts[-1] != SKILL_FILE:
        return None
    return skills.get(parts[-2])


def active_skills(messages: Sequence[Any], skills: dict[str, SkillEntry]) -> list[SkillEntry]:
    """Skille, których ``SKILL.md`` agent przeczytał od ostatniej wiadomości użytkownika."""
    active: list[SkillEntry] = []
    for message in reversed(messages):
        kind = getattr(message, "type", "")
        if kind == "human":
            break
        if kind != "ai":
            continue
        for call in getattr(message, "tool_calls", None) or []:
            if call.get("name") != "read_file":
                continue
            args = call.get("args") or {}
            entry = _skill_from_path(str(args.get("file_path") or args.get("path") or ""), skills)
            if entry is not None and entry not in active:
                active.append(entry)
    return active


def allowed_for(active: Sequence[SkillEntry]) -> set[str] | None:
    """Narzędzia dozwolone przy aktywnych skillach; ``None`` = bez zawężania.

    Zawężamy tylko wtedy, gdy każdy aktywny skill podaje ``allowed-tools``: skill bez tej
    listy niczego nie deklaruje, więc agent zachowuje wszystkie narzędzia.
    """
    if not active or any(not s.allowed_tools for s in active):
        return None
    tools: set[str] = set(CORE_TOOLS)
    for skill in active:
        tools |= map_allowed_tools(skill.allowed_tools)[0]
    return tools


def _tool_name(tool: Any) -> str:
    if isinstance(tool, dict):
        return str(tool.get("name") or (tool.get("function") or {}).get("name") or "")
    return str(getattr(tool, "name", ""))


def blocked(messages: Sequence[Any], skills: Sequence[SkillEntry], tool: str) -> bool:
    """Czy ``allowed-tools`` aktywnych skilli zabrania teraz narzędzia ``tool`` (F-28)."""
    allowed = allowed_for(active_skills(messages, {s.name: s for s in skills}))
    return allowed is not None and tool not in allowed


def allowed_tools_middleware(skills: Sequence[SkillEntry]) -> Any:
    """Middleware zawężające narzędzia według ``allowed-tools`` aktywnych skilli (F-28).

    Lista narzędzi wysyłana do modelu się nie zmienia: Anthropic wiąże bloki „thinking”
    z listą narzędzi (inna lista w środku rozmowy = błąd 400), a zmiana psułaby też cache
    promptu. Zamiast tego wywołanie narzędzia spoza listy dostaje odmowę z listą
    dozwolonych narzędzi, więc model wie, czego może użyć.
    """
    from langchain.agents.middleware import AgentMiddleware
    from langchain_core.messages import ToolMessage

    by_name = {s.name: s for s in skills}

    def _allowed(messages: Sequence[Any]) -> tuple[set[str] | None, list[SkillEntry]]:
        active = active_skills(messages, by_name)
        return allowed_for(active), active

    def _denied(request: Any) -> Any | None:
        state = request.state
        messages = state.get("messages", []) if isinstance(state, dict) else []
        allowed, active = _allowed(messages)
        call = request.tool_call
        if allowed is None or call.get("name") in allowed:
            return None
        return ToolMessage(
            content=tr(
                "Odrzucono: skill {skills} pozwala tylko na narzędzia: {tools} (allowed-tools "
                "w SKILL.md). Zrób zadanie tymi narzędziami albo zapytaj użytkownika."
            ).format(skills=", ".join(s.name for s in active), tools=", ".join(sorted(allowed))),
            tool_call_id=call.get("id") or "",
            name=call.get("name") or "",
            status="error",
        )

    class AllowedToolsMiddleware(AgentMiddleware):
        @property
        def name(self) -> str:
            return "DiySkillAllowedTools"

        def wrap_tool_call(self, request: Any, handler: Any) -> Any:
            denied = _denied(request)
            return denied if denied is not None else handler(request)

        async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
            denied = _denied(request)
            return denied if denied is not None else await handler(request)

    return AllowedToolsMiddleware()
