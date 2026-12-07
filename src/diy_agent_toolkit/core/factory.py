"""Fabryka agentów: składa agenta przez ``deepagents.create_deep_agent``.

To jedyne miejsce, które zna API deepagents. Gdy deepagents zmieni API (wersje 0.x),
poprawki powinny dotyczyć tylko tego modułu.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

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
Odpowiadaj w języku, w którym napisano zadanie. Pisz zwięźle i konkretnie.
"""

MEMORY_FILE = "AGENTS.md"

# Narzędzia, które zmieniają pliki lub uruchamiają komendy. W czacie każde wywołanie
# czeka na zgodę użytkownika (F-04). ``execute`` jest na liście na zapas: backend i tak
# nie uruchamia komend (F-41, etap 4).
APPROVAL_TOOLS = ("write_file", "edit_file", "delete", "execute")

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


def build_permissions(read_only: bool) -> list[Any]:
    from deepagents import FilesystemPermission

    rules = [
        FilesystemPermission(
            operations=["read", "write"], paths=list(SECRET_PATTERNS), mode="deny"
        ),
        FilesystemPermission(operations=["write"], paths=[f"{SKILLS_ROOT}**"], mode="deny"),
    ]
    if read_only:
        rules.append(FilesystemPermission(operations=["write"], paths=["/**"], mode="deny"))
    return rules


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


def build_agent(
    model: BaseChatModel,
    options: AgentOptions,
    *,
    checkpointer: Any | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Tworzy agenta z narzędziami plikowymi ograniczonymi do workspace (F-40).

    - Backend plików działa w trybie wirtualnym: ``/`` to katalog workspace, a ścieżki
      z ``..`` lub ``~`` są blokowane.
    - Backend nie uruchamia komend: narzędzie ``execute`` zwraca błąd (F-41, etap 4).
    - Agent ma listę zadań ``write_todos`` (planowanie kroków).
    - ``AGENTS.md`` z workspace jest wczytywany jako pamięć projektu (F-17).
    - ``checkpointer`` zapisuje rozmowę (F-21); zatwierdzanie (``approval_tools``)
      wymaga checkpointera, bo agent czeka na decyzję w zapisanym stanie.
    """
    from deepagents import create_deep_agent
    from deepagents.backends import CompositeBackend, FilesystemBackend
    from langchain.agents.middleware import TodoListMiddleware

    workspace = options.workspace.resolve()
    backend: Any = FilesystemBackend(root_dir=workspace, virtual_mode=True)
    routes, skill_sources = skill_routes(f"{SKILLS_ROOT}main/", options.skills)
    subagents: list[dict[str, Any]] = []
    for sub in options.subagents:
        sub_routes, sub_sources = skill_routes(f"{SKILLS_ROOT}{sub.name}/", sub.skills)
        routes.update(sub_routes)
        spec: dict[str, Any] = {
            "name": sub.name,
            "description": sub.description or f"Agent {sub.name}",
            "system_prompt": sub.system_prompt,
            "tools": list(sub.tools),
        }
        if sub_sources:
            spec["skills"] = sub_sources
        if sub.model is not None:
            spec["model"] = sub.model
        subagents.append(spec)
    if routes:
        backend = CompositeBackend(default=backend, routes=routes)
    memory = [f"/{MEMORY_FILE}"] if (workspace / MEMORY_FILE).is_file() else None
    interrupt_on: dict[str, Any] | None = None
    if options.approval_tools:
        if checkpointer is None:
            raise ValueError("Zatwierdzanie narzędzi wymaga checkpointera.")
        interrupt_on = {
            name: {"allowed_decisions": ["approve", "reject"]} for name in options.approval_tools
        }

    return create_deep_agent(
        model=model,
        tools=list(options.tools) or None,
        system_prompt=options.system_prompt,
        subagents=subagents or None,  # type: ignore[arg-type]
        skills=skill_sources or None,  # type: ignore[arg-type]
        backend=backend,
        permissions=build_permissions(options.read_only),
        memory=memory,
        # deepagents 0.7 nie dodaje już listy zadań domyślnie; potrzebna dla F-03.
        middleware=[TodoListMiddleware()],
        interrupt_on=interrupt_on,
        checkpointer=checkpointer,
        name=options.name,
    )
