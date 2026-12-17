"""Fabryka agentów: składa agenta przez ``deepagents.create_deep_agent``.

To jedyne miejsce, które zna API deepagents. Gdy deepagents zmieni API (wersje 0.x),
poprawki powinny dotyczyć tylko tego modułu.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from diy_agent_toolkit.core.security import SCRIPT_TOOL, SHELL_TOOL, SecuritySettings, SkillGuard
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel
    from langgraph.graph.state import CompiledStateGraph

    from diy_agent_toolkit.core.registry import SkillEntry

DEFAULT_SYSTEM_PROMPT = tr(
    "Jesteś asystentem DIY Agent Toolkit pracującym w katalogu "
    "roboczym (workspace) użytkownika.\nMasz dostęp do plików w "
    "workspace przez narzędzia: ls, glob, grep i read_file (a "
    "także\nwrite_file i edit_file, gdy nie działasz w trybie tylko do "
    'odczytu).\nŚcieżka "/" to katalog główny workspace. Ścieżkę podaną '
    'przez użytkownika względnie\ntraktuj jako ścieżkę od "/": '
    "dane/ocr.png lub ./dane/ocr.png to /dane/ocr.png.\nread_file czyta "
    "też obrazy (np. .png, .jpg, .gif, .webp) i PDF-y: widzisz ich "
    "zawartość,\nwięc możesz je opisać lub odczytać z nich tekst.\nGdy "
    "zadanie dotyczy pliku lub katalogu, od razu użyj narzędzi; nie "
    "odpowiadaj, że nie masz\ndostępu do plików. Gdy nie znasz "
    "dokładnej ścieżki, sprawdź ją przez ls lub glob.\nNie masz dostępu "
    "do plików spoza workspace ani do plików .env.\nWłasne elementy "
    "toolkitu projektu leżą w katalogu /.diy/: narzędzia w "
    "/.diy/tools/,\nskille w /.diy/skills/, agenci w /.diy/agents/, "
    "przepływy w /.diy/flows/, konfiguracja\nw /.diy/config.toml. Gdy "
    "użytkownik mówi o katalogu tools, skills, agents albo flows,\na w "
    "workspace nie ma go w katalogu głównym, zajrzyj do "
    "/.diy/<nazwa>/. Elementy\nużytkownika z ~/.diy/ nie są dla ciebie "
    "widoczne.\nOdpowiadaj w języku, w którym napisano zadanie. Pisz "
    "zwięźle i konkretnie.\n"
)

MEMORY_FILE = "AGENTS.md"

# Narzędzia, które zmieniają pliki lub uruchamiają komendy. W czacie każde wywołanie
# czeka na zgodę użytkownika (F-04). Komendy uruchamia narzędzie ``shell`` tylko z włączoną
# powłoką (F-41), a te z listy dozwolonych czat zatwierdza sam. ``execute`` z deepagents
# zostaje na liście na zapas: nasz backend go nie obsługuje.
# Wbudowane narzędzie do czytania PDF (F-18, dodatek [pdf]).
PDF_TOOL = "read_pdf"

APPROVAL_TOOLS = ("write_file", "edit_file", "delete", "execute", SHELL_TOOL, SCRIPT_TOOL)

# Pliki z sekretami, których agent nie może czytać ani zmieniać (N-20).
SECRET_PATTERNS = ("/.env", "/.env.*", "/**/.env", "/**/.env.*")

# Wirtualny katalog ze skillami użytkownika i projektu (tylko do odczytu dla agenta).
SKILLS_ROOT = "/.diy-skills/"
_SCOPE_TAGS = {"użytkownik": ("user", tr("Użytkownika")), "projekt": ("project", tr("Projektu"))}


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
    # Skrypty skilli (F-26), jak shell_mode: "ask" (czat), "allowlist" (tylko [skills]
    # allow), "all" (approve: [run_skill_script] w przepływie).
    script_mode: str = "allowlist"
    # Skąd wywołanie (do dziennika narzędzi): chat, run, flow, mcp.
    log_source: str = "run"
    # Jak model czyta PDF-y (F-18): "model" (read_file) albo "text" (read_pdf).
    pdf_mode: str = "model"
    # Izolacja skilli (F-43): ``None`` = agent bez pola skills widzi wszystkie.
    skill_guard: SkillGuard | None = None
    # Podagent (F-19): graf wbudowany w agenta wywołującego, bez własnego checkpointera.
    nested: bool = False
    # Część ścieżki wirtualnego katalogu skilli: /.diy-skills/<skill_prefix>/...
    skill_prefix: str = "main"


@dataclass(frozen=True)
class SubagentSpec:
    """Podagent wywoływany narzędziem ``task`` (F-13): pełny agent z własnymi opcjami (F-19)."""

    name: str
    description: str
    options: AgentOptions
    # ``None`` = ten sam model co agent wywołujący.
    model: Any | None = None
    # Limit kroków grafu podagenta w jednym zadaniu ([agents] max_steps).
    max_steps: int = 100

    @property
    def tools(self) -> tuple[Any, ...]:
        return self.options.tools

    @property
    def skills(self) -> tuple[SkillEntry, ...]:
        return self.options.skills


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

    from diy_agent_toolkit.core import skill_deps, skill_scripts
    from diy_agent_toolkit.core.security import command_allowed, run_command, shell_env

    settings = options.security.shell
    guard = options.shell_mode == "allowlist"

    def shell(command: str, timeout: int | None = None) -> str:
        if guard and not command_allowed(command, settings.allow):
            return tr(
                "Odrzucono: komenda {command!r} nie jest na liście dozwolonych "
                "([shell] allow), a nikt nie może jej teraz zatwierdzić. Nie "
                "ponawiaj jej; zrób zadanie inaczej albo opisz, co trzeba "
                "uruchomić ręcznie."
            ).format(command=command)
        limit = timeout if timeout and timeout > 0 else settings.timeout
        env = shell_env()
        skill_names = [s.name for s in options.skills]
        # Komendy agenta ze skillami widzą zależności tych skilli (F-27): skille często
        # podają gotowe fragmenty Pythona zamiast skryptów (np. python -c "import pypdf").
        pythonpath = skill_deps.skills_python_path(skill_names, env.get("PYTHONPATH"))
        if pythonpath:
            env["PYTHONPATH"] = pythonpath
        result = run_command(command, cwd=workspace, env=env, timeout=limit)
        output = result.output.rstrip() or tr("(brak wyjścia)")
        if result.truncated:
            output += tr("\n[wyjście skrócone]")
        if result.timed_out:
            output += tr("\n[przerwano po {limit} s; komenda trwała za długo]").format(limit=limit)
        elif result.exit_code:
            output += tr("\n\nKod wyjścia: {exit_code}").format(exit_code=result.exit_code)
            output += skill_scripts.missing_module_hint(result.output, skill_names)
        return output

    return StructuredTool.from_function(
        shell,
        name=SHELL_TOOL,
        description=(
            tr(
                "Uruchamia jedną komendę powłoki systemu w katalogu workspace i "
                "zwraca jej wyjście (stdout i stderr) oraz kod wyjścia, gdy jest "
                "różny od 0. Używaj do budowania, testów, git i innych programów; "
                "do plików używaj narzędzi plikowych. timeout: opcjonalny limit w "
                "sekundach."
            )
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
        raise ValueError(tr("Ścieżka {path!r} wychodzi poza workspace.").format(path=path))
    root = workspace
    for extra in security.dirs:
        mount = [p for p in extra.mount.split("/") if p]
        if parts[: len(mount)] == mount:
            root, parts = extra.path, parts[len(mount) :]
            break
    root = root.resolve()
    target = root.joinpath(*parts).resolve()
    if target != root and not target.is_relative_to(root):
        raise ValueError(tr("Ścieżka {path!r} wychodzi poza workspace.").format(path=path))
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
            return tr("Błąd: {exc}").format(exc=exc)
        if is_secret(target.name) or (
            options.skill_guard is not None and options.skill_guard.blocks(target)
        ):
            return tr("Błąd: brak dostępu do {file_path}.").format(file_path=file_path)
        if not target.is_file():
            return tr("Błąd: nie ma pliku {file_path}. Sprawdź ścieżkę przez ls lub glob.").format(
                file_path=file_path
            )
        try:
            result = pdflib.read_pdf(target, pages)
        except pdflib.PdfError as exc:
            return tr("Błąd: {message}").format(message=exc.message) + (
                f" {exc.hint}" if exc.hint else ""
            )
        return result.markdown(title=file_path)

    return StructuredTool.from_function(
        read_pdf,
        name=PDF_TOOL,
        description=(
            tr(
                "Czyta plik PDF z workspace i zwraca jego treść jako Markdown: "
                "tekst stron w kolejności czytania, tabele jako tabele Markdown. "
                "file_path: ścieżka do pliku (np. /dane/umowa.pdf). pages: "
                'opcjonalny zakres stron, np. "1-3", "2,5" albo "10-" (od 10 do '
                "końca); bez niego wszystkie strony, ale długi wynik jest obcinany "
                "i podaje, które strony doczytać. Nie rozpoznaje tekstu ze skanów."
            )
        ),
    )


def pdf_note(options: AgentOptions, available: bool) -> str:
    """Dopisek do promptu o czytaniu PDF-ów (F-18)."""
    if options.pdf_mode == "text":
        if available:
            return tr(
                "PDF-y czytaj wyłącznie narzędziem read_pdf (zwraca tekst i tabele "
                "jako Markdown), nigdy read_file: ten model nie odczyta PDF-a "
                "przez read_file. Długie dokumenty czytaj partiami stron (parametr "
                "pages)."
            )
        return tr(
            "Ten model nie odczyta PDF-ów (ani przez read_file). Gdy zadanie "
            "wymaga PDF-a, powiedz, że trzeba doinstalować dodatek: pip "
            'install "diy-agent-toolkit[pdf]".'
        )
    if available:
        return tr(
            "Masz też narzędzie read_pdf, które zwraca tekst i tabele PDF-a "
            "jako Markdown; przydaje się przy długich dokumentach i tabelach z "
            "liczbami."
        )
    return ""


SKILL_DENIED = tr("brak dostępu: to plik skilla spoza listy skills tego agenta")


def fs_backend(
    root: Path, guard: SkillGuard | None = None, allowed: frozenset[str] | None = None
) -> Any:
    """Backend plików w trybie wirtualnym (``/`` = ``root``) z izolacją skilli (F-43).

    ``guard`` blokuje każdą operację (``ls``, ``read_file``, ``glob``, ``grep``, zapis)
    na plikach skilli spoza listy agenta, także przez ``..``, symlinki i inną wielkość
    liter na Windows. ``allowed`` to katalog skilli: ``ls`` korzenia pokazuje tylko
    te nazwy (projekt nadpisuje skille użytkownika o tej samej nazwie).
    """
    from deepagents.backends import FilesystemBackend

    if guard is None and allowed is None:
        return FilesystemBackend(root_dir=root, virtual_mode=True)

    class GuardedBackend(FilesystemBackend):
        def _blocked(self, virtual: str) -> bool:
            if guard is None:
                return False
            return guard.blocks(self.cwd / virtual.replace("\\", "/").lstrip("/"))

        def _resolve_path(self, key: str) -> Path:
            resolved = super()._resolve_path(key)
            if guard is not None and (self._blocked(key) or guard.blocks(resolved)):
                raise PermissionError(f"{key}: {SKILL_DENIED}")
            return resolved

        def _visible(self, path: str, parent: str | None = None) -> bool:
            if self._blocked(path):
                return False
            if allowed is not None and parent is not None and not parent.strip("/"):
                return path.strip("/").split("/")[-1] in allowed
            return True

        def ls(self, path: str) -> Any:
            result = super().ls(path)
            if not result.entries:
                return result
            entries = [e for e in result.entries if self._visible(e["path"], path)]
            return type(result)(error=result.error, entries=entries)

        def glob(self, pattern: str, path: str | None = None) -> Any:
            result = super().glob(pattern, path)
            if result.matches:
                result.matches = [m for m in result.matches if self._allowed_file(m["path"])]
            return result

        def grep(
            self, pattern: str, path: str | None = None, glob: str | None = None, **kw: Any
        ) -> Any:
            result = super().grep(pattern, path, glob, **kw)
            if result.matches:
                result.matches = [m for m in result.matches if self._allowed_file(m["path"])]
            return result

        def _allowed_file(self, path: str) -> bool:
            if self._blocked(path):
                return False
            if allowed is None:
                return True
            parts = [p for p in path.replace("\\", "/").split("/") if p]
            return not parts or parts[0] in allowed

    return GuardedBackend(root_dir=root, virtual_mode=True)


def skill_routes(
    prefix: str, skills: Sequence[SkillEntry], guard: SkillGuard | None = None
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
        if scope.startswith("plugin:"):
            # Skille pluginu (F-29): /skills/plugin-<nazwa>/ (kilka katalogów: -2, -3...).
            name = re.sub(r"[^\w.-]", "-", scope.split(":", 1)[1])
            tag, label = f"plugin-{name}", tr("Plugin {name}").format(name=name)
        route = f"{prefix}{tag}/"
        n = 2
        while route in routes:
            route = f"{prefix}{tag}-{n}/"
            n += 1
        routes[route] = fs_backend(root, guard, frozenset(names))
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
    from deepagents.backends import CompositeBackend
    from langchain.agents.middleware import TodoListMiddleware

    workspace = options.workspace.resolve()
    security = options.security
    guard = options.skill_guard
    backend: Any = fs_backend(workspace, guard)
    extra_tools = [shell_tool(workspace, options)] if security.shell.enabled else []
    from diy_agent_toolkit.core import pdf as pdflib

    has_pdf = pdflib.available()
    if has_pdf:
        extra_tools.append(pdf_tool(workspace, options))
    from diy_agent_toolkit.core import skill_scripts

    script_skills = (
        skill_scripts.skills_with_scripts(options.skills) if security.scripts.enabled else []
    )
    if script_skills:
        extra_tools.append(skill_scripts.script_tool(workspace, options))
    # Każdy poziom ma własny backend: widzi tylko trasy swoich skilli (F-43).
    routes, skill_sources = skill_routes(
        f"{SKILLS_ROOT}{options.skill_prefix}/", options.skills, guard
    )
    for extra in security.dirs:
        routes[extra.mount] = fs_backend(extra.path, guard)
    tool_log = _tool_log_middleware(options)
    subagents: list[dict[str, Any]] = []
    for sub in options.subagents:
        # Podagent to pełny agent (CompiledSubAgent, F-19): własne narzędzia, skille,
        # uprawnienia (F-23), zgody i podagenci. Graf bez checkpointera korzysta
        # z checkpointera agenta głównego, więc zgody działają na każdym poziomie.
        graph = build_agent(sub.model if sub.model is not None else model, sub.options)
        subagents.append(
            {
                "name": sub.name,
                "description": sub.description or tr("Agent {name}").format(name=sub.name),
                "runnable": graph.with_config(recursion_limit=sub.max_steps),
            }
        )
    if routes:
        backend = CompositeBackend(default=backend, routes=routes)
    memory = [f"/{MEMORY_FILE}"] if (workspace / MEMORY_FILE).is_file() else None
    interrupt_on: dict[str, Any] | None = None
    approval_tools = list(options.approval_tools)
    if options.shell_mode != "ask" or not security.shell.enabled:
        # Bez powłoki nie ma narzędzia shell; bez człowieka pilnuje lista dozwolonych.
        approval_tools = [t for t in approval_tools if t != SHELL_TOOL]
    if options.script_mode != "ask" or not script_skills:
        # Bez człowieka skrypty pilnuje lista [skills] allow (albo zgoda przepływu).
        approval_tools = [t for t in approval_tools if t != SCRIPT_TOOL]
    if approval_tools:
        if checkpointer is None and not options.nested:
            raise ValueError(tr("Zatwierdzanie narzędzi wymaga checkpointera."))
        interrupt_on = {
            name: {"allowed_decisions": ["approve", "reject"]} for name in approval_tools
        }
    system_prompt = options.system_prompt
    from diy_agent_toolkit.core.security import prompt_note

    for note in (
        prompt_note(security, shell_mode=options.shell_mode),
        pdf_note(options, has_pdf),
        skill_scripts.prompt_note(options, script_skills),
        skill_scripts.deps_note(options.skills) if script_skills or security.shell.enabled else "",
    ):
        if note:
            system_prompt = f"{system_prompt.rstrip()}\n\n{note}\n"
    from diy_agent_toolkit.core.repair import invalid_tool_call_middleware

    # Zepsuty JSON argumentów (częsty u małych modeli lokalnych) wraca do modelu jako błąd.
    middleware: list[Any] = [TodoListMiddleware(), invalid_tool_call_middleware()]
    if tool_log is not None:
        middleware.append(tool_log)
    if any(s.allowed_tools for s in options.skills):
        # allowed-tools ze SKILL.md zawęża narzędzia, gdy agent pracuje ze skillem (F-28).
        middleware.append(skill_scripts.allowed_tools_middleware(options.skills))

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
