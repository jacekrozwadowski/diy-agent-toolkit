"""Fabryka agentów: składa agenta przez ``deepagents.create_deep_agent``.

To jedyne miejsce, które zna API deepagents. Gdy deepagents zmieni API (wersje 0.x),
poprawki powinny dotyczyć tylko tego modułu.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel
    from langgraph.graph.state import CompiledStateGraph

DEFAULT_SYSTEM_PROMPT = """\
Jesteś asystentem DIY Agent Toolkit pracującym w katalogu roboczym (workspace) użytkownika.
Ścieżki plików podawaj względem katalogu głównego workspace, np. /notatki.md.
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


@dataclass(frozen=True)
class AgentOptions:
    """Ustawienia agenta niezależne od modelu."""

    workspace: Path
    read_only: bool = False
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    # Narzędzia wymagające zatwierdzenia. Pusta krotka = bez pytania (tryb wsadowy).
    approval_tools: tuple[str, ...] = ()


def build_permissions(read_only: bool) -> list[Any]:
    from deepagents import FilesystemPermission

    rules = [
        FilesystemPermission(
            operations=["read", "write"], paths=list(SECRET_PATTERNS), mode="deny"
        ),
    ]
    if read_only:
        rules.append(FilesystemPermission(operations=["write"], paths=["/**"], mode="deny"))
    return rules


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
    from deepagents.backends import FilesystemBackend
    from langchain.agents.middleware import TodoListMiddleware

    workspace = options.workspace.resolve()
    backend = FilesystemBackend(root_dir=workspace, virtual_mode=True)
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
        system_prompt=options.system_prompt,
        backend=backend,
        permissions=build_permissions(options.read_only),
        memory=memory,
        # deepagents 0.7 nie dodaje już listy zadań domyślnie; potrzebna dla F-03.
        middleware=[TodoListMiddleware()],
        interrupt_on=interrupt_on,
        checkpointer=checkpointer,
        name="diy",
    )
