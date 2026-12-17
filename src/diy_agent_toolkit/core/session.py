"""Sesja czatu: rozmowa z agentem niezależna od interfejsu (TUI i tryb liniowy).

Sesja:

- trzyma agenta, wątek rozmowy i checkpointer (zapis w SQLite, F-21),
- strumieniuje odpowiedź jako zdarzenia (tekst, narzędzia, lista zadań, użycie tokenów),
- zatrzymuje się, gdy narzędzie wymaga zgody, i zwraca prośby o zatwierdzenie (F-04),
- pamięta zgody „zawsze w tej sesji”,
- pozwala przerwać odpowiedź (``cancel``) i zmienić model w trakcie (``/model``, F-30).

Interfejs woła ``send()`` albo ``resume()`` (zwykle w wątku w tle) i dostaje zdarzenia
przez callback. Sesja sama nic nie wypisuje.
"""

from __future__ import annotations

import difflib
import logging
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from diy_agent_toolkit.core.config import Profile, Settings
from diy_agent_toolkit.core.factory import build_agent
from diy_agent_toolkit.core.runner import ToolCall
from diy_agent_toolkit.core.security import SCRIPT_TOOL, SHELL_TOOL
from diy_agent_toolkit.core.threads import ThreadInfo, ThreadStore, new_thread_id
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.registry import Registry

DEFAULT_AGENT = "default"

RESULT_PREVIEW = 200
DIFF_CONTEXT = 3
MAX_DIFF_LINES = 400

# --- zdarzenia -----------------------------------------------------------------------


@dataclass(frozen=True)
class TextDelta:
    """Kolejny fragment odpowiedzi agenta (strumieniowanie, F-02)."""

    text: str


@dataclass(frozen=True)
class AssistantMessage:
    """Pełna wiadomość agenta po zakończeniu strumienia (do renderowania Markdown)."""

    text: str


@dataclass(frozen=True)
class ToolStarted:
    call: ToolCall
    call_id: str
    # Poziom agenta: 0 = agent główny, 1 = jego podagent, 2 = podagent podagenta (F-19).
    depth: int = 0


@dataclass(frozen=True)
class ToolFinished:
    name: str
    call_id: str
    output: str
    error: bool = False
    depth: int = 0

    def preview(self, limit: int = RESULT_PREVIEW) -> str:
        text = " ".join(self.output.split())
        return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass(frozen=True)
class TodosUpdated:
    todos: list[dict[str, Any]]


@dataclass(frozen=True)
class FilesAttached:
    """Wynik rozwinięcia ``@ścieżka`` w wiadomości (F-07): co dołączono, co pominięto."""

    notes: list[str]


@dataclass(frozen=True)
class UsageUpdated:
    """Łączne zużycie tokenów w sesji (F-08)."""

    usage: dict[str, int]


Event = (
    TextDelta
    | AssistantMessage
    | ToolStarted
    | ToolFinished
    | TodosUpdated
    | UsageUpdated
    | FilesAttached
)
EventCallback = Callable[[Event], None]


def namespace_depth(namespace: Any) -> int:
    """Poziom podagenta ze ścieżki podgrafu LangGraph: każdy ``tools:…`` to jeden poziom."""
    return sum(1 for part in namespace or () if str(part).startswith("tools:"))


def subagent_preview(call: ToolCall, limit: int = 80) -> str | None:
    """Opis wywołania podagenta (narzędzie ``task``) do listy kroków."""
    if call.name != "task":
        return None
    who = str(call.args.get("subagent_type") or "?")
    what = " ".join(str(call.args.get("description") or "").split())
    if len(what) > limit:
        what = what[: limit - 1] + "…"
    return (
        tr("podagent {who}: {what}").format(who=who, what=what)
        if what
        else tr("podagent {who}").format(who=who)
    )


# --- zatwierdzanie -------------------------------------------------------------------


@dataclass(frozen=True)
class ApprovalRequest:
    """Prośba agenta o zgodę na wywołanie narzędzia."""

    interrupt_id: str
    index: int
    name: str
    args: dict[str, Any]
    diff: str = ""

    @property
    def path(self) -> str | None:
        value = self.args.get("file_path") or self.args.get("path")
        return str(value) if value else None

    @property
    def always_key(self) -> tuple[str, str]:
        """Czego dotyczy „zawsze w tej sesji”: komenda, skill (skrypty) albo narzędzie."""
        if self.name == SHELL_TOOL:
            return ("command", _command_of(self))
        if self.name == SCRIPT_TOOL:
            return ("skill", str(self.args.get("skill", "")).strip())
        return ("tool", self.name)

    @property
    def always_label(self) -> str:
        """Do podpowiedzi w oknie zgody: „zawsze dla …”."""
        kind, value = self.always_key
        if kind == "skill":
            return tr("skryptów skilla {skill}").format(skill=value)
        if kind == "command":
            return tr("tej komendy")
        return self.name

    def summary(self) -> str:
        labels = {
            "write_file": tr("Zapis pliku"),
            "edit_file": tr("Zmiana pliku"),
            "delete": tr("Usunięcie"),
            "execute": tr("Komenda"),
            SHELL_TOOL: tr("Komenda"),
        }
        label = labels.get(self.name, tr("Narzędzie {name}").format(name=self.name))
        if self.name == SCRIPT_TOOL:
            args = self.args.get("arguments") or []
            shown = " ".join(str(a) for a in args) if isinstance(args, list) else str(args)
            return tr("Skrypt skilla {skill}: {script}").format(
                skill=self.args.get("skill", "?"), script=self.args.get("script", "?")
            ) + (f" {shown}" if shown else "")
        if self.name in ("execute", SHELL_TOOL):
            return f"{label}: {self.args.get('command', '')}"
        return f"{label}: {self.path}" if self.path else ToolCall(self.name, self.args).preview()


Decision = Literal["approve", "reject", "always"]


@dataclass
class TurnResult:
    """Wynik jednego kroku rozmowy."""

    pending: list[ApprovalRequest] = field(default_factory=list)
    cancelled: bool = False

    @property
    def done(self) -> bool:
        return not self.pending


def _workspace_file(workspace: Path, virtual: str | None) -> Path | None:
    if not virtual:
        return None
    candidate = (workspace / virtual.lstrip("/")).resolve()
    if candidate != workspace and workspace not in candidate.parents:
        return None
    return candidate


def _read_text(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _unified(old: str, new: str, name: str) -> str:
    lines = list(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a{name}",
            tofile=f"b{name}",
            n=DIFF_CONTEXT,
        )
    )
    if len(lines) > MAX_DIFF_LINES:
        hidden = len(lines) - MAX_DIFF_LINES
        lines = [
            *lines[:MAX_DIFF_LINES],
            tr("… (ukryto {hidden} linii diffu)\n").format(hidden=hidden),
        ]
    return "".join(line if line.endswith("\n") else line + "\n" for line in lines)


def preview_diff(workspace: Path, name: str, args: dict[str, Any]) -> str:
    """Diff, który pokazujemy przy zatwierdzaniu zapisu lub edycji pliku (F-04)."""
    virtual = str(args.get("file_path") or args.get("path") or "")
    target = _workspace_file(workspace, virtual)
    current = _read_text(target)
    if name == "write_file":
        return _unified(current or "", str(args.get("content", "")), virtual)
    if name == "edit_file":
        if current is None:
            return ""
        old, new = str(args.get("old_string", "")), str(args.get("new_string", ""))
        if not old or old not in current:
            return ""
        count = -1 if args.get("replace_all") else 1
        return _unified(current, current.replace(old, new, count), virtual)
    if name == "delete" and current is not None:
        return _unified(current, "", virtual)
    return ""


# --- przerywanie ----------------------------------------------------------------------


class Cancelled(Exception):
    """Użytkownik przerwał odpowiedź (Esc / Ctrl+C)."""


def _cancel_handler(flag: threading.Event) -> Any:
    """Callback LangChain, który przerywa strumień modelu przy następnym tokenie.

    Samo przerwanie pętli po stronie interfejsu nie wystarcza: LangGraph przy zamykaniu
    strumienia czeka, aż węzeł modelu skończy, czyli aż przyjdzie cała odpowiedź.
    Wyjątek z ``on_llm_new_token`` (``raise_error``) zatrzymuje wywołanie modelu od razu.
    """
    from langchain_core.callbacks import BaseCallbackHandler

    class DiyCancelHandler(BaseCallbackHandler):
        raise_error = True

        def on_llm_new_token(self, *args: Any, **kwargs: Any) -> None:
            if flag.is_set():
                raise Cancelled(tr("Przerwano odpowiedź."))

    _quiet_cancel_warnings()
    return DiyCancelHandler()


def _drop_cancel_record(record: logging.LogRecord) -> bool:
    args = record.args if isinstance(record.args, tuple) else ()
    return not (args and args[0] == "DiyCancelHandler")


def _quiet_cancel_warnings() -> None:
    """LangChain loguje każdy wyjątek z callbacku; przerwanie przez użytkownika to nie błąd."""
    log = logging.getLogger("langchain_core.callbacks.manager")
    if _drop_cancel_record not in log.filters:
        log.addFilter(_drop_cancel_record)


# --- sesja ---------------------------------------------------------------------------


def _command_of(request: ApprovalRequest) -> str:
    from diy_agent_toolkit.core.security import normalize_command

    return normalize_command(str(request.args.get("command", "")))


ModelFactory = Callable[[Profile], Any]


class ChatSession:
    """Rozmowa z agentem w jednym workspace, zapisywana w ``ThreadStore``."""

    def __init__(
        self,
        *,
        settings: Settings,
        profile: Profile,
        workspace: Path,
        store: ThreadStore,
        model_factory: ModelFactory,
        read_only: bool = False,
        thread_id: str | None = None,
        recursion_limit: int = 100,
        registry: Registry | None = None,
        agent_name: str = DEFAULT_AGENT,
    ) -> None:
        from diy_agent_toolkit.core.registry import Registry

        self.settings = settings
        self.registry = registry if registry is not None else Registry(workspace=workspace)
        self.agent_name = agent_name
        self.profile = profile
        self.workspace = workspace.resolve()
        self.store = store
        self.read_only = read_only
        self.recursion_limit = recursion_limit
        self._model_factory = model_factory
        self.thread_id = thread_id or new_thread_id()
        self.always_allowed: set[str] = set()
        # Komendy powłoki zatwierdzone „zawsze w tej sesji” (dokładnie ta komenda, F-41).
        self.always_commands: set[str] = set()
        # Skille, których skrypty użytkownik zatwierdził „zawsze w tej sesji” (F-26).
        self.always_skills: set[str] = set()
        self.usage: dict[str, int] = {}
        self._cancel = threading.Event()
        self._seen: tuple[set[str], set[str], set[str]] = (set(), set(), set())
        self._agent = self._build()

    # --- budowa i konfiguracja ---

    def _build(self) -> Any:
        from diy_agent_toolkit.core.builder import resolve

        self.resolved = resolve(self.registry, self.agent_name)
        options = self.resolved.options(
            self.workspace,
            settings=self.settings,
            model_factory=self._model_factory,
            read_only=self.read_only,
            approval=True,
            pdf_mode=self.profile.pdf_mode(),
        )
        self.approval_tools = tuple(
            t
            for t in options.approval_tools
            if t != "execute"
            and (t != SHELL_TOOL or options.security.shell.enabled)
            and (t != SCRIPT_TOOL or self._has_scripts(options))
        )
        return build_agent(
            self._model_factory(self.profile), options, checkpointer=self.store.checkpointer
        )

    @staticmethod
    def _has_scripts(options: Any) -> bool:
        from diy_agent_toolkit.core.skill_scripts import skills_with_scripts

        return options.security.scripts.enabled and bool(skills_with_scripts(options.skills))

    @property
    def agent(self) -> Any:
        return self._agent

    @property
    def _config(self) -> dict[str, Any]:
        return {
            "configurable": {"thread_id": self.thread_id},
            "recursion_limit": self.recursion_limit,
        }

    def set_profile(self, profile: Profile) -> None:
        """Zmienia profil lub model w trakcie rozmowy; historia zostaje (F-30)."""
        previous = self.profile
        self.profile = profile
        try:
            self._agent = self._build()
        except Exception:
            self.profile = previous
            raise

    def set_model(self, model: str) -> None:
        self.set_profile(replace(self.profile, model=model))

    def tool_names(self) -> list[str]:
        node = self._agent.nodes.get("tools")
        tools = getattr(getattr(node, "bound", None), "tools_by_name", {}) or {}
        return sorted(tools)

    # --- wątki ---

    def new_thread(self) -> str:
        self.thread_id = new_thread_id()
        self.usage = {}
        self._seen = (set(), set(), set())
        return self.thread_id

    def switch_thread(self, thread_id: str) -> None:
        self.thread_id = thread_id
        self.usage = {}
        self._seen = (set(), set(), set())

    def info(self) -> ThreadInfo | None:
        return self.store.get(self.thread_id)

    def history(self) -> list[Any]:
        """Zapisane wiadomości bieżącego wątku (do pokazania po wznowieniu)."""
        state = self._agent.get_state(self._config)
        messages = list(state.values.get("messages", []) if state and state.values else [])
        # Pokazana historia nie powinna wrócić jako nowe zdarzenia po wznowieniu.
        seen_calls, seen_results, seen_ai = self._seen
        for message in messages:
            seen_ai.add(str(getattr(message, "id", "")))
            for call in getattr(message, "tool_calls", None) or []:
                seen_calls.add(str(call.get("id") or ""))
            if getattr(message, "tool_call_id", None):
                seen_results.add(str(message.tool_call_id))
        return messages

    def todos(self) -> list[dict[str, Any]]:
        state = self._agent.get_state(self._config)
        values = state.values if state and state.values else {}
        todos = values.get("todos") or []
        return list(todos) if isinstance(todos, list) else []

    def pending_approvals(self) -> list[ApprovalRequest]:
        """Prośby o zgodę zapisane w wątku (np. po wznowieniu przerwanej rozmowy)."""
        state = self._agent.get_state(self._config)
        return self._requests(getattr(state, "interrupts", ()) or ())

    # --- rozmowa ---

    def cancel(self) -> None:
        """Przerywa bieżącą odpowiedź przy najbliższym fragmencie strumienia (F-06)."""
        self._cancel.set()

    def send(self, text: str, on_event: EventCallback) -> TurnResult:
        """Wysyła wiadomość użytkownika; ``@ścieżka`` dołącza treść pliku (F-07)."""
        from diy_agent_toolkit.core.mentions import expand, pdf_reader

        expanded = expand(text, self.workspace, pdf_tool=pdf_reader(self.profile))
        notes = expanded.notes()
        if notes:
            on_event(FilesAttached(notes))
        self.store.touch(
            self.thread_id,
            self.workspace,
            title=text,
            profile=self.profile.name,
            model=self.profile.model,
        )
        return self._run({"messages": [{"role": "user", "content": expanded.text}]}, on_event)

    def resume(self, decisions: dict[str, list[Decision]], on_event: EventCallback) -> TurnResult:
        """Wznawia agenta po decyzjach użytkownika.

        ``decisions`` mapuje identyfikator przerwania na decyzje dla kolejnych próśb.
        ``always`` zatwierdza i zapamiętuje narzędzie do końca sesji.
        """
        return self._run(self._resume_command(decisions), on_event)

    def _resume_command(self, decisions: dict[str, list[Decision]]) -> Any:
        from langgraph.types import Command

        payload: dict[str, Any] = {}
        pending = {(r.interrupt_id, r.index): r for r in self.pending_approvals()}
        for interrupt_id, items in decisions.items():
            converted = []
            for index, decision in enumerate(items):
                request = pending.get((interrupt_id, index))
                if decision == "always":
                    if request is not None and request.name == SHELL_TOOL:
                        self.always_commands.add(_command_of(request))
                    elif request is not None and request.name == SCRIPT_TOOL:
                        self.always_skills.add(request.always_key[1])
                    elif request is not None:
                        self.always_allowed.add(request.name)
                    decision = "approve"
                if decision != "approve" and request is not None:
                    self._log_rejected(request)
                if decision == "approve":
                    converted.append({"type": "approve"})
                else:
                    converted.append(
                        {
                            "type": "reject",
                            "message": tr(
                                "Użytkownik nie zgodził się na tę operację. Nie ponawiaj jej bez "
                                "pytania; zapytaj, co zrobić inaczej."
                            ),
                        }
                    )
            payload[interrupt_id] = {"decisions": converted}
        return Command(resume=payload)

    def _skill_blocks(self, request: ApprovalRequest) -> bool:
        skills = [s for s in self.resolved.skills if s.allowed_tools]
        if not skills:
            return False
        from diy_agent_toolkit.core.skill_scripts import blocked

        try:
            messages = self._agent.get_state(self._config).values.get("messages", [])
        except Exception:  # pragma: no cover - stan zawsze jest przy przerwaniu
            return False
        return blocked(messages, skills, request.name)

    def _auto_approved(self, request: ApprovalRequest) -> bool:
        """Zgoda bez pytania: „zawsze w tej sesji” albo komenda z listy dozwolonych."""
        if request.name == SHELL_TOOL:
            from diy_agent_toolkit.core.security import command_allowed

            command = _command_of(request)
            return command in self.always_commands or command_allowed(
                command, self.settings.security.shell.allow
            )
        if request.name == SCRIPT_TOOL:
            skill = request.always_key[1]
            return skill in self.always_skills or self.settings.security.scripts.allowed(skill)
        return request.name in self.always_allowed

    def _log_rejected(self, request: ApprovalRequest) -> None:
        if not self.settings.security.tool_log:
            return
        from diy_agent_toolkit.core.toollog import write_entry

        write_entry(
            source="chat",
            tool=request.name,
            args=request.args,
            status="rejected",
            workspace=self.workspace,
            agent=self.agent_name,
            thread=self.thread_id,
        )

    def _requests(self, interrupts: Any) -> list[ApprovalRequest]:
        requests: list[ApprovalRequest] = []
        for item in interrupts:
            value = getattr(item, "value", None)
            if not isinstance(value, dict):
                continue
            for index, action in enumerate(value.get("action_requests") or []):
                name = str(action.get("name", ""))
                args = dict(action.get("args") or {})
                requests.append(
                    ApprovalRequest(
                        interrupt_id=str(item.id),
                        index=index,
                        name=name,
                        args=args,
                        diff=preview_diff(self.workspace, name, args),
                    )
                )
        return requests

    def _run(self, payload: Any, on_event: EventCallback) -> TurnResult:
        self._cancel.clear()
        while True:
            cancelled = self._stream(payload, on_event)
            self.store.touch(
                self.thread_id,
                self.workspace,
                profile=self.profile.name,
                model=self.profile.model,
            )
            if cancelled:
                return TurnResult(cancelled=True)
            pending = self.pending_approvals()
            if not pending:
                return TurnResult()
            # Zgody „zawsze w tej sesji”: odpowiadamy sami, bez pytania.
            by_interrupt: dict[str, list[ApprovalRequest]] = {}
            for request in pending:
                by_interrupt.setdefault(request.interrupt_id, []).append(request)
            # Narzędzie zabronione przez allowed-tools skilla (F-28) i tak dostanie odmowę,
            # więc nie pytamy o nie człowieka.
            if all(self._auto_approved(r) or self._skill_blocks(r) for r in pending):
                payload = self._resume_command(
                    {key: ["approve"] * len(items) for key, items in by_interrupt.items()}
                )
                continue
            return TurnResult(pending=pending)

    def _chunks(self, payload: Any) -> Iterator[Any]:
        config = {**self._config, "callbacks": [_cancel_handler(self._cancel)]}
        chunks: Iterator[Any] = iter(
            self._agent.stream(
                payload,
                config=config,
                stream_mode=["messages", "updates"],
                subgraphs=True,
            )
        )
        return chunks

    def _stream(self, payload: Any, on_event: EventCallback) -> bool:
        """Przetwarza strumień agenta. Zwraca ``True``, gdy użytkownik przerwał."""
        from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage

        # Po wznowieniu (zatwierdzenie) LangGraph ponownie wysyła tę samą wiadomość agenta,
        # więc pamiętamy, co już pokazaliśmy w tym wątku.
        seen_calls, seen_results, seen_ai = self._seen
        streamed = ""
        stream = self._chunks(payload)
        try:
            for item in self._guarded(stream):
                if self._cancel.is_set():
                    return True
                if not isinstance(item, tuple) or len(item) != 3:
                    continue
                namespace, mode, data = item
                top_level = not namespace
                depth = namespace_depth(namespace)
                if mode == "messages":
                    message, meta = data
                    if (
                        top_level
                        and isinstance(message, AIMessageChunk)
                        and isinstance(meta, dict)
                        and meta.get("langgraph_node") == "model"
                    ):
                        delta = message.text
                        if delta:
                            streamed += delta
                            on_event(TextDelta(delta))
                    continue
                if mode != "updates" or not isinstance(data, dict):
                    continue
                for update in data.values():
                    if not isinstance(update, dict):
                        continue
                    todos = update.get("todos")
                    if top_level and isinstance(todos, list):
                        on_event(TodosUpdated(list(todos)))
                    messages = update.get("messages") or []
                    if not isinstance(messages, list):
                        messages = [messages]
                    for message in messages:
                        if isinstance(message, AIMessage):
                            key = str(message.id)
                            if key in seen_ai:
                                continue
                            seen_ai.add(key)
                            self._count_usage(message, on_event)
                            text = str(message.text).strip()
                            if top_level and text:
                                if not streamed:
                                    # Model bez strumieniowania: cały tekst naraz.
                                    on_event(TextDelta(text))
                                on_event(AssistantMessage(text))
                                streamed = ""
                            for call in message.tool_calls:
                                call_id = str(call.get("id") or "")
                                if call_id in seen_calls:
                                    continue
                                seen_calls.add(call_id)
                                on_event(
                                    ToolStarted(
                                        ToolCall(call["name"], dict(call.get("args") or {})),
                                        call_id,
                                        depth,
                                    )
                                )
                        elif isinstance(message, ToolMessage):
                            key = str(message.tool_call_id)
                            if key in seen_results:
                                continue
                            seen_results.add(key)
                            on_event(
                                ToolFinished(
                                    name=str(message.name or ""),
                                    call_id=key,
                                    output=str(message.text),
                                    error=getattr(message, "status", "") == "error",
                                    depth=depth,
                                )
                            )
        except KeyboardInterrupt:
            # Ctrl+C w trybie liniowym: zatrzymaj model, zanim zamkniemy strumień.
            self._cancel.set()
            raise
        finally:
            close = getattr(stream, "close", None)
            if close is not None:
                close()
        return self._cancel.is_set()

    def _guarded(self, stream: Iterator[Any]) -> Iterator[Any]:
        """Kończy strumień bez błędu, gdy model przerwano przez ``cancel()``."""
        try:
            yield from stream
        except Exception:
            if self._cancel.is_set():
                return
            raise

    def _count_usage(self, message: Any, on_event: EventCallback) -> None:
        usage = getattr(message, "usage_metadata", None)
        if not usage:
            return
        for key in ("input_tokens", "output_tokens", "total_tokens"):
            self.usage[key] = self.usage.get(key, 0) + int(usage.get(key, 0) or 0)
        on_event(UsageUpdated(dict(self.usage)))
