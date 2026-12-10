"""Fabryka agentów: składa agenta przez ``deepagents.create_deep_agent``.

To jedyne miejsce, które zna API deepagents. Gdy deepagents zmieni API (wersje 0.x),
poprawki powinny dotyczyć tylko tego modułu.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from diy_agent_toolkit.core.security import SHELL_TOOL, SecuritySettings

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel
    from langgraph.graph.state import CompiledStateGraph

    from diy_agent_toolkit.core.registry import SkillEntry

DEFAULT_SYSTEM_PROMPT = """\
Jesteś asystentem DIY Agent Toolkit pracującym w katalogu roboczym (workspace) użytkownika.
Masz dostęp do plików w workspace przez narzędzia: ls, glob, grep i read_file (a także
write_file i edit_file, gdy nie działasz w trybie tylko do odczytu).
Ścieżka "/" to katalog główny workspace. Ścieżkę podaną przez użytkownika względnie
traktuj jako ścieżkę od "/": dane/ocr.png lub ./dane/ocr.png to /dane/ocr.png.
read_file czyta też obrazy (np. .png, .jpg, .gif, .webp) i PDF-y: widzisz ich zawartość,
więc możesz je opisać lub odczytać z nich tekst.
Gdy zadanie dotyczy pliku lub katalogu, od razu użyj narzędzi; nie odpowiadaj, że nie masz
dostępu do plików. Gdy nie znasz dokładnej ścieżki, sprawdź ją przez ls lub glob.
Nie masz dostępu do plików spoza workspace ani do plików .env.
Własne elementy toolkitu projektu leżą w katalogu /.diy/: narzędzia w /.diy/tools/,
skille w /.diy/skills/, agenci w /.diy/agents/, przepływy w /.diy/flows/, konfiguracja
w /.diy/config.toml. Gdy użytkownik mówi o katalogu tools, skills, agents albo flows,
a w workspace nie ma go w katalogu głównym, zajrzyj do /.diy/<nazwa>/. Elementy
użytkownika z ~/.diy/ nie są dla ciebie widoczne.
Odpowiadaj w języku, w którym napisano zadanie. Pisz zwięźle i konkretnie.
"""

MEMORY_FILE = "AGENTS.md"

# Narzędzia, które zmieniają pliki lub uruchamiają komendy. W czacie każde wywołanie
# czeka na zgodę użytkownika (F-04). Komendy uruchamia narzędzie ``shell`` tylko z włączoną
# powłoką (F-41), a te z listy dozwolonych czat zatwierdza sam. ``execute`` z deepagents
# zostaje na liście na zapas: nasz backend go nie obsługuje.
# Wbudowane narzędzie do czytania PDF (F-18, dodatek [pdf]).
PDF_TOOL = "read_pdf"

APPROVAL_TOOLS = ("write_file", "edit_file", "delete", "execute", SHELL_TOOL)

# Pliki z sekretami, których agent nie może czytać ani zmieniać (N-20).
SECRET_PATTERNS = ("/.env", "/.env.*", "/**/.env", "/**/.env.*")

# Wirtualny katalog ze skillami użytkownika i projektu (tylko do odczytu dla agenta).
SKILLS_ROOT = "/.diy-skills/"
_SCOPE_TAGS = {"użytkownik": ("user", "Użytkownika"), "projekt": ("project", "Projektu")}


@dataclass(frozen=True)
class SubagentSpec:
    """Podagent wywoływany narzędziem ``task`` (F-13)."""

    name: str
    description: str
    system_prompt: str
    tools: tuple[Any, ...] = ()
    skills: tuple[SkillEntry, ...] = ()
    model: Any | None = None


@dataclass(frozen=True)
class AgentOptions:
    """Ustawienia agenta niezależne od modelu."""

    workspace: Path
    read_only: bool = False
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    # Narzędzia wymagające zatwierdzenia. Pusta krotka = bez pytania (tryb wsadowy).
    approval_tools: tuple[str, ...] = ()
    # Własne narzędzia z rejestru (BaseTool), skille i podagenci (etap 3).
    tools: tuple[Any, ...] = ()
    skills: tuple[SkillEntry, ...] = ()
    subagents: tuple[SubagentSpec, ...] = field(default_factory=tuple)
    name: str = "diy"
    # Powłoka, katalogi poza workspace, dziennik (F-40..F-42).
    security: SecuritySettings = field(default_factory=SecuritySettings)
    # Jak traktować komendy powłoki: "ask" (czat: spoza listy dozwolonych pytają o zgodę),
    # "allowlist" (bez człowieka: tylko komendy z listy), "all" (zgoda dana z góry, np.
    # approve: [execute] w przepływie).
    shell_mode: str = "allowlist"
    # Skąd wywołanie (do dziennika narzędzi): chat, run, flow, mcp.
    log_source: str = "run"
    # Jak model czyta PDF-y (F-18): "model" (read_file) albo "text" (read_pdf).
    pdf_mode: str = "model"


def build_permissions(read_only: bool, security: SecuritySettings | None = None) -> list[Any]:
    from deepagents import FilesystemPermission

    rules = [
        FilesystemPermission(
            operations=["read", "write"], paths=list(SECRET_PATTERNS), mode="deny"
        ),
        FilesystemPermission(operations=["write"], paths=[f"{SKILLS_ROOT}**"], mode="deny"),
    ]
    for extra in security.dirs if security else ():
        if not extra.write:
            rules.append(
                FilesystemPermission(operations=["write"], paths=[f"{extra.mount}**"], mode="deny")
            )
    if read_only:
        rules.append(FilesystemPermission(operations=["write"], paths=["/**"], mode="deny"))
    return rules


def shell_tool(workspace: Path, options: AgentOptions) -> Any:
    """Narzędzie ``shell``: komenda powłoki w workspace (F-41).

    To osobne narzędzie, a nie ``execute`` z deepagents: deepagents nie łączy reguł
    ``permissions`` (np. zakazu czytania .env) z backendem, który uruchamia komendy,
    a jego backend dekoduje wyjście stałym kodowaniem (krzaki zamiast polskich liter).
    W trybie "allowlist" (bez człowieka) komendy spoza listy dozwolonych są odrzucane.
    """
    from langchain_core.tools import StructuredTool

    from diy_agent_toolkit.core.security import command_allowed, run_command, shell_env

    settings = options.security.shell
    guard = options.shell_mode == "allowlist"

    def shell(command: str, timeout: int | None = None) -> str:
        if guard and not command_allowed(command, settings.allow):
            return (
                f"Odrzucono: komenda {command!r} nie jest na liście dozwolonych "
                "([shell] allow), a nikt nie może jej teraz zatwierdzić. Nie ponawiaj jej; "
                "zrób zadanie inaczej albo opisz, co trzeba uruchomić ręcznie."
            )
        limit = timeout if timeout and timeout > 0 else settings.timeout
        result = run_command(command, cwd=workspace, env=shell_env(), timeout=limit)
        output = result.output.rstrip() or "(brak wyjścia)"
        if result.truncated:
            output += "\n[wyjście skrócone]"
        if result.timed_out:
            output += f"\n[przerwano po {limit} s; komenda trwała za długo]"
        elif result.exit_code:
            output += f"\n\nKod wyjścia: {result.exit_code}"
        return output

    return StructuredTool.from_function(
        shell,
        name=SHELL_TOOL,
        description=(
            "Uruchamia jedną komendę powłoki systemu w katalogu workspace i zwraca jej wyjście "
            "(stdout i stderr) oraz kod wyjścia, gdy jest różny od 0. Używaj do budowania, "
            "testów, git i innych programów; do plików używaj narzędzi plikowych. "
            "timeout: opcjonalny limit w sekundach."
        ),
    )


def resolve_virtual(path: str, workspace: Path, security: SecuritySettings) -> Path:
    """Ścieżka agenta (``/dane/x.pdf``, ``/zewn/<nazwa>/x.pdf``) jako plik na dysku.

    Tak jak backend plików: ``/`` to workspace, ścieżka nie może wyjść poza swój katalog.
    """
    raw = path.strip().replace("\\", "/")
    if not raw.startswith("/"):
        raw = "/" + raw.removeprefix("./")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if any(p == ".." or p.startswith("~") for p in parts):
        raise ValueError(f"Ścieżka {path!r} wychodzi poza workspace.")
    root = workspace
    for extra in security.dirs:
        mount = [p for p in extra.mount.split("/") if p]
        if parts[: len(mount)] == mount:
            root, parts = extra.path, parts[len(mount) :]
            break
    root = root.resolve()
    target = root.joinpath(*parts).resolve()
    if target != root and not target.is_relative_to(root):
        raise ValueError(f"Ścieżka {path!r} wychodzi poza workspace.")
    return target


def pdf_tool(workspace: Path, options: AgentOptions) -> Any:
    """Narzędzie ``read_pdf`` (F-18): PDF jako Markdown, czytany lokalnie (dodatek [pdf])."""
    from langchain_core.tools import StructuredTool

    from diy_agent_toolkit.core import pdf as pdflib
    from diy_agent_toolkit.core.mentions import is_secret

    def read_pdf(file_path: str, pages: str | None = None) -> str:
        try:
            target = resolve_virtual(file_path, workspace, options.security)
        except ValueError as exc:
            return f"Błąd: {exc}"
        if is_secret(target.name):
            return f"Błąd: brak dostępu do {file_path}."
        if not target.is_file():
            return f"Błąd: nie ma pliku {file_path}. Sprawdź ścieżkę przez ls lub glob."
        try:
            result = pdflib.read_pdf(target, pages)
        except pdflib.PdfError as exc:
            return f"Błąd: {exc.message}" + (f" {exc.hint}" if exc.hint else "")
        return result.markdown(title=file_path)

    return StructuredTool.from_function(
        read_pdf,
        name=PDF_TOOL,
        description=(
            "Czyta plik PDF z workspace i zwraca jego treść jako Markdown: tekst stron "
            "w kolejności czytania, tabele jako tabele Markdown. file_path: ścieżka do pliku "
            '(np. /dane/umowa.pdf). pages: opcjonalny zakres stron, np. "1-3", "2,5" albo '
            '"10-" (od 10 do końca); bez niego wszystkie strony, ale długi wynik jest '
            "obcinany i podaje, które strony doczytać. Nie rozpoznaje tekstu ze skanów."
        ),
    )


def pdf_note(options: AgentOptions, available: bool) -> str:
    """Dopisek do promptu o czytaniu PDF-ów (F-18)."""
    if options.pdf_mode == "text":
        if available:
            return (
                "PDF-y czytaj wyłącznie narzędziem read_pdf (zwraca tekst i tabele jako "
                "Markdown), nigdy read_file: ten model nie odczyta PDF-a przez read_file. "
                "Długie dokumenty czytaj partiami stron (parametr pages)."
            )
        return (
            "Ten model nie odczyta PDF-ów (ani przez read_file). Gdy zadanie wymaga PDF-a, "
            'powiedz, że trzeba doinstalować dodatek: pip install "diy-agent-toolkit[pdf]".'
        )
    if available:
        return (
            "Masz też narzędzie read_pdf, które zwraca tekst i tabele PDF-a jako Markdown; "
            "przydaje się przy długich dokumentach i tabelach z liczbami."
        )
    return ""


def _filtered_backend(root: Path, allowed: frozenset[str]) -> Any:
    """Katalog skilli, w którym agent widzi tylko wybrane skille (F-13: pole skills)."""
    from deepagents.backends import FilesystemBackend

    class SkillDirBackend(FilesystemBackend):
        def ls(self, path: str) -> Any:
            result = super().ls(path)
            if path.strip("/") or not result.entries:
                return result
            entries = [e for e in result.entries if e["path"].strip("/").split("/")[-1] in allowed]
            return type(result)(error=result.error, entries=entries)

    return SkillDirBackend(root_dir=root, virtual_mode=True)


def skill_routes(
    prefix: str, skills: Sequence[SkillEntry]
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """Trasy backendu i źródła skilli dla deepagents. Projekt nadpisuje użytkownika."""
    by_root: dict[tuple[str, Path], set[str]] = {}
    for skill in skills:
        by_root.setdefault((skill.scope, skill.path.parent), set()).add(skill.path.name)
    routes: dict[str, Any] = {}
    sources: list[tuple[str, str]] = []
    order = list(_SCOPE_TAGS)
    for (scope, root), names in sorted(
        by_root.items(), key=lambda item: order.index(item[0][0]) if item[0][0] in order else 9
    ):
        tag, label = _SCOPE_TAGS.get(scope, (scope, scope))
        route = f"{prefix}{tag}/"
        routes[route] = _filtered_backend(root, frozenset(names))
        sources.append((route, label))
    return routes, sources


def _tool_log_middleware(options: AgentOptions) -> Any:
    if not options.security.tool_log:
        return None
    from diy_agent_toolkit.core.toollog import tool_log_middleware

    return tool_log_middleware(
        source=options.log_source, agent=options.name, workspace=options.workspace
    )


def build_agent(
    model: BaseChatModel,
    options: AgentOptions,
    *,
    checkpointer: Any | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Tworzy agenta z narzędziami plikowymi ograniczonymi do workspace (F-40).

    - Backend plików działa w trybie wirtualnym: ``/`` to katalog workspace, a ścieżki
      z ``..`` lub ``~`` są blokowane.
    - Komendy powłoki (narzędzie ``shell``) tylko z włączoną sekcją [shell] (F-41).
      Katalogi spoza workspace są widoczne pod ``/zewn/<nazwa>/`` (F-40).
    - Każde wywołanie narzędzia trafia do dziennika (F-42), chyba że [log] tools = false.
    - Agent ma listę zadań ``write_todos`` (planowanie kroków).
    - ``AGENTS.md`` z workspace jest wczytywany jako pamięć projektu (F-17).
    - ``checkpointer`` zapisuje rozmowę (F-21); zatwierdzanie (``approval_tools``)
      wymaga checkpointera, bo agent czeka na decyzję w zapisanym stanie.
    """
    from deepagents import create_deep_agent
    from deepagents.backends import CompositeBackend, FilesystemBackend
    from langchain.agents.middleware import TodoListMiddleware

    workspace = options.workspace.resolve()
    security = options.security
    backend: Any = FilesystemBackend(root_dir=workspace, virtual_mode=True)
    extra_tools = [shell_tool(workspace, options)] if security.shell.enabled else []
    from diy_agent_toolkit.core import pdf as pdflib

    has_pdf = pdflib.available()
    if has_pdf:
        extra_tools.append(pdf_tool(workspace, options))
    routes, skill_sources = skill_routes(f"{SKILLS_ROOT}main/", options.skills)
    for extra in security.dirs:
        routes[extra.mount] = FilesystemBackend(root_dir=extra.path, virtual_mode=True)
    tool_log = _tool_log_middleware(options)
    subagents: list[dict[str, Any]] = []
    for sub in options.subagents:
        sub_routes, sub_sources = skill_routes(f"{SKILLS_ROOT}{sub.name}/", sub.skills)
        routes.update(sub_routes)
        spec: dict[str, Any] = {
            "name": sub.name,
            "description": sub.description or f"Agent {sub.name}",
            "system_prompt": sub.system_prompt,
            "tools": [*sub.tools, *extra_tools],
        }
        if tool_log is not None:
            spec["middleware"] = [tool_log]
        if sub_sources:
            spec["skills"] = sub_sources
        if sub.model is not None:
            spec["model"] = sub.model
        subagents.append(spec)
    if routes:
        backend = CompositeBackend(default=backend, routes=routes)
    memory = [f"/{MEMORY_FILE}"] if (workspace / MEMORY_FILE).is_file() else None
    interrupt_on: dict[str, Any] | None = None
    approval_tools = list(options.approval_tools)
    if options.shell_mode != "ask" or not security.shell.enabled:
        # Bez powłoki nie ma narzędzia shell; bez człowieka pilnuje lista dozwolonych.
        approval_tools = [t for t in approval_tools if t != SHELL_TOOL]
    if approval_tools:
        if checkpointer is None:
            raise ValueError("Zatwierdzanie narzędzi wymaga checkpointera.")
        interrupt_on = {
            name: {"allowed_decisions": ["approve", "reject"]} for name in approval_tools
        }
    system_prompt = options.system_prompt
    from diy_agent_toolkit.core.security import prompt_note

    for note in (
        prompt_note(security, shell_mode=options.shell_mode),
        pdf_note(options, has_pdf),
    ):
        if note:
            system_prompt = f"{system_prompt.rstrip()}\n\n{note}\n"
    middleware: list[Any] = [TodoListMiddleware()]
    if tool_log is not None:
        middleware.append(tool_log)

    return create_deep_agent(
        model=model,
        tools=[*options.tools, *extra_tools] or None,
        system_prompt=system_prompt,
        subagents=subagents or None,  # type: ignore[arg-type]
        skills=skill_sources or None,  # type: ignore[arg-type]
        backend=backend,
        permissions=build_permissions(options.read_only, security),
        memory=memory,
        # deepagents 0.7 nie dodaje już listy zadań domyślnie; potrzebna dla F-03.
        middleware=middleware,
        interrupt_on=interrupt_on,
        checkpointer=checkpointer,
        name=options.name,
    )
