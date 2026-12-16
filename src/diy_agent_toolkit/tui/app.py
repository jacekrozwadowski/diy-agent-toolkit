"""Pełnoekranowy czat z agentem na Textual (F-01 … F-08)."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widget import Widget
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from diy_agent_toolkit import COMMAND_NAME, __version__
from diy_agent_toolkit.core import clipboard
from diy_agent_toolkit.core.mentions import complete, strip_attachments, workspace_files
from diy_agent_toolkit.core.runner import ToolCall
from diy_agent_toolkit.core.session import (
    ApprovalRequest,
    AssistantMessage,
    ChatSession,
    Decision,
    Event,
    FilesAttached,
    TextDelta,
    TodosUpdated,
    ToolFinished,
    ToolStarted,
    TurnResult,
    UsageUpdated,
    subagent_preview,
)
from diy_agent_toolkit.i18n import tr
from diy_agent_toolkit.tui import commands
from diy_agent_toolkit.tui.widgets import (
    ApprovalScreen,
    AssistantText,
    ChatInput,
    InputHistory,
    Note,
    ResumeScreen,
    StepLine,
    UserMessage,
    todos_markup,
)

SessionFactory = Callable[[], ChatSession]
ErrorFormatter = Callable[[BaseException, ChatSession | None], str]

FLUSH_INTERVAL = 0.05
FILES_CACHE_SECONDS = 10.0


def default_error(exc: BaseException, session: ChatSession | None) -> str:
    message = getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"
    hint = getattr(exc, "hint", None)
    return tr("Błąd: {message}").format(message=message) + (
        tr("\nPodpowiedź: {hint}").format(hint=hint) if hint else ""
    )


def format_usage(usage: dict[str, int]) -> str:
    if not usage:
        return ""
    total = usage.get("total_tokens", 0)
    inp, out = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
    return (
        tr("tokeny: {total:,} (wej. {inp:,} / wyj. {out:,})")
        .format(total=total, inp=inp, out=out)
        .replace(",", " ")
    )


def step_preview(call: ToolCall) -> str:
    """Krótki opis kroku; lista zadań ma własny panel, więc nie powtarzamy jej treści."""
    if call.name == "write_todos":
        todos = call.args.get("todos")
        count = len(todos) if isinstance(todos, list) else 0
        return tr("write_todos (lista zadań: {count})").format(count=count)
    return subagent_preview(call) or call.preview()


class ChatApp(App[None]):
    """Czat w stylu Claude Code: rozmowa, kroki agenta, lista zadań i zatwierdzanie."""

    TITLE = "DIY Agent Toolkit"
    CSS = """
    Screen { layout: vertical; }
    #top { height: 1; padding: 0 1; background: $boost; color: $text-muted; }
    #main { height: 1fr; }
    #log { height: 1fr; padding: 0 1; scrollbar-size-vertical: 1; }
    #side { width: 36; padding: 0 1; border-left: solid $primary-background; display: none; }
    #side.visible { display: block; }
    #side-title { text-style: bold; margin-bottom: 1; }
    .user { margin: 1 0 0 0; color: $text; background: $boost; padding: 0 1; }
    .assistant { margin: 1 0 0 0; padding: 0; }
    .step { margin: 1 0 0 0; }
    .note { margin: 1 0 0 0; color: $text-muted; }
    .note.error { color: $error; }
    .note.welcome { color: $text; border: round $primary; padding: 0 1; }
    #input-box { height: auto; max-height: 12; border: round $primary; padding: 0 1; }
    #input-box.busy { border: round $warning; }
    #prompt { width: 2; color: $primary; }
    ChatInput { height: auto; max-height: 10; border: none; padding: 0; background: transparent; }
    #status { height: 1; padding: 0 1; color: $text-muted; }
    #mentions {
        display: none; height: auto; max-height: 12; margin: 0 1;
        border: round $accent; background: $surface;
    }
    ApprovalScreen, ResumeScreen { align: center middle; }
    #approval, #resume {
        width: 90%; max-width: 120; height: auto; max-height: 90%;
        border: thick $warning; background: $surface; padding: 1 2;
    }
    #resume { border: thick $primary; }
    #approval-summary { margin: 1 0; }
    #approval-diff { height: auto; max-height: 30; border: solid $primary-background; }
    #approval-buttons { height: auto; margin-top: 1; }
    #approval-buttons Button { margin-right: 2; }
    #approval-keys { color: $text-muted; }
    #resume-list { height: auto; max-height: 20; margin-top: 1; }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "interrupt(False)", tr("Przerwij"), show=False),
        Binding("ctrl+c", "interrupt", tr("Przerwij"), show=False, priority=True),
        Binding("ctrl+d", "quit", tr("Wyjdź"), show=False, priority=True),
        Binding("ctrl+o", "copy_last", tr("Kopiuj odpowiedź"), show=False, priority=True),
    ]

    def __init__(
        self,
        session_factory: SessionFactory,
        *,
        history_path: Path | None = None,
        error_formatter: ErrorFormatter = default_error,
        banner: str = "",
    ) -> None:
        super().__init__()
        self._factory = session_factory
        self._format_error = error_formatter
        self._banner = banner
        self.history = InputHistory(history_path)
        self.session: ChatSession | None = None
        self.busy = False
        self._stream_widget: AssistantText | None = None
        self._stream_buffer = ""
        self._stream_text = ""
        self._steps: dict[str, StepLine] = {}
        self._queue: list[str] = []
        self._files: list[str] = []
        self._files_at = -FILES_CACHE_SECONDS
        # Czy ostatnie kopiowanie trafiło do schowka systemowego (False: tylko OSC 52).
        self.copied_to_system = False

    # --- układ ---

    def compose(self) -> ComposeResult:
        yield Static(
            tr("{COMMAND_NAME} {version} · ładowanie agenta…").format(
                COMMAND_NAME=COMMAND_NAME, version=__version__
            ),
            id="top",
        )
        with Horizontal(id="main"):
            yield VerticalScroll(id="log")
            with Vertical(id="side"):
                yield Static(tr("Zadania"), id="side-title")
                yield Static("", id="todos")
        yield OptionList(id="mentions")
        with Horizontal(id="input-box"):
            yield Static(">", id="prompt")
            yield ChatInput(self.history, id="input")
        yield Static(commands.KEYS_TUI, id="status")

    def on_mount(self) -> None:
        welcome = tr(
            "Witaj w {COMMAND_NAME}! Pisz, czego potrzebujesz; agent pracuje "
            "na plikach w bieżącym katalogu.\n/help pokazuje polecenia, /resume "
            "wznawia rozmowę."
        ).format(COMMAND_NAME=COMMAND_NAME)
        if self._banner:
            welcome += "\n" + self._banner
        self._add(Note(welcome, "welcome"))
        chat_input = self.query_one(ChatInput)
        chat_input.popup = self.query_one("#mentions", OptionList)
        chat_input.popup.can_focus = False
        chat_input.focus()
        self.set_interval(FLUSH_INTERVAL, self._flush_stream)
        self._load_session()

    @property
    def log_view(self) -> VerticalScroll:
        return self.query_one("#log", VerticalScroll)

    def _add(self, widget: Widget) -> None:
        log = self.log_view
        at_bottom = log.scroll_y >= log.max_scroll_y - 2
        log.mount(widget)
        if at_bottom:
            log.scroll_end(animate=False)

    def note(self, text: str, kind: str = "info") -> None:
        self._add(Note(text, kind))

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.query_one("#input-box").set_class(busy, "busy")
        status = self.query_one("#status", Static)
        if busy:
            status.update(tr("Agent pracuje… Esc lub Ctrl+C przerywa."))
        else:
            self._update_status()

    def _update_status(self) -> None:
        usage = format_usage(self.session.usage) if self.session else ""
        status = self.query_one("#status", Static)
        status.update(Text(commands.KEYS_TUI + (f"   │ {usage}" if usage else "")))

    def _update_top(self) -> None:
        session = self.session
        if session is None:
            return
        info = session.info()
        title = f" · {info.title}" if info and info.title else ""
        mode = tr(" · tylko odczyt") if session.read_only else ""
        agent = (
            tr(" · agent {agent_name}").format(agent_name=session.agent_name)
            if session.agent_name != "default"
            else ""
        )
        self.query_one("#top", Static).update(
            Text(
                tr(
                    "{COMMAND_NAME}{agent} · {name} · {model} · {workspace}{mode} · "
                    "rozmowa {thread_id}{title}"
                ).format(
                    COMMAND_NAME=COMMAND_NAME,
                    agent=agent,
                    name=session.profile.name,
                    model=session.profile.model,
                    workspace=session.workspace,
                    mode=mode,
                    thread_id=session.thread_id,
                    title=title,
                )
            )
        )

    def _show_todos(self, todos: list[dict[str, Any]]) -> None:
        side = self.query_one("#side")
        side.set_class(bool(todos), "visible")
        self.query_one("#todos", Static).update(todos_markup(todos))

    # --- sesja ---

    @work(thread=True, group="setup")
    def _load_session(self) -> None:
        try:
            session = self._factory()
        except Exception as exc:
            self.call_from_thread(self.note, self._format_error(exc, None), "error")
            self.call_from_thread(
                self.query_one("#top", Static).update,
                tr(
                    "{COMMAND_NAME} · agent niedostępny (popraw konfigurację i uruchom ponownie)"
                ).format(COMMAND_NAME=COMMAND_NAME),
            )
            return
        self.call_from_thread(self._session_ready, session)

    def _session_ready(self, session: ChatSession) -> None:
        self.session = session
        self._update_top()
        self._update_status()
        if session.info() is not None:
            self._render_history()
        queued, self._queue = self._queue, []
        for text in queued:
            self._submit(text)

    def _render_history(self) -> None:
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

        assert self.session is not None
        messages = self.session.history()
        if not messages:
            return
        self.note(
            tr("Wznowiono rozmowę {thread_id} ({messages} wiadomości).").format(
                thread_id=self.session.thread_id, messages=len(messages)
            )
        )
        for message in messages:
            if isinstance(message, HumanMessage):
                self._add(UserMessage(strip_attachments(str(message.text))))
            elif isinstance(message, AIMessage):
                if message.text.strip():
                    self._add(AssistantText(message.text))
                for call in message.tool_calls:
                    line = StepLine(
                        step_preview(ToolCall(call["name"], dict(call.get("args") or {})))
                    )
                    self._steps[str(call.get("id"))] = line
                    self._add(line)
            elif isinstance(message, ToolMessage):
                step = self._steps.get(str(message.tool_call_id))
                if step is not None:
                    text = " ".join(str(message.text).split())[:200]
                    step.finish("ok" if message.name == "write_todos" else text)
        self._show_todos(self.session.todos())
        self.log_view.scroll_end(animate=False)
        pending = self.session.pending_approvals()
        if pending:
            self.note(tr("Ta rozmowa czeka na Twoją zgodę."))
            self._ask_approvals(pending)

    # --- wejście użytkownika ---

    def on_chat_input_submitted(self, message: ChatInput.Submitted) -> None:
        self._submit(message.text)

    # --- podpowiedzi @ścieżka (F-07) ---

    def _workspace_files(self) -> list[str]:
        assert self.session is not None
        now = time.monotonic()
        if now - self._files_at > FILES_CACHE_SECONDS:
            self._files = workspace_files(self.session.workspace)
            self._files_at = now
        return self._files

    def on_chat_input_mention_query(self, message: ChatInput.MentionQuery) -> None:
        popup = self.query_one("#mentions", OptionList)
        if message.prefix is None or self.session is None:
            popup.display = False
            return
        matches = complete(message.prefix, self._workspace_files())
        popup.clear_options()
        if not matches:
            popup.display = False
            return
        popup.add_options([Option(Text(path), id=path) for path in matches])
        popup.highlighted = 0
        popup.display = True

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id == "mentions" and event.option.id:
            chat_input = self.query_one(ChatInput)
            chat_input.accept_mention(event.option.id)
            chat_input.focus()

    def _submit(self, text: str) -> None:
        command = commands.parse(text)
        if command is not None:
            self._run_command(command)
            return
        if text.strip().startswith("//"):
            text = text.strip()[1:]
        if self.busy:
            self.note(tr("Agent jeszcze pracuje. Poczekaj albo przerwij klawiszem Esc."))
            return
        self._add(UserMessage(text))
        self.log_view.scroll_end(animate=False)
        if self.session is None:
            self._queue.append(text)
            self.note(tr("Agent jeszcze się ładuje; wiadomość pójdzie za chwilę."))
            return
        session = self.session
        self._start_turn(lambda emit: session.send(text, emit))

    def _run_command(self, command: commands.SlashCommand) -> None:
        name, arg = command.name, command.arg
        if name == "/exit":
            self.exit()
            return
        if name == "/help":
            self.note(commands.help_text(commands.KEYS_TUI, commands.COPY_HELP_TUI))
            return
        if name == "/clear":
            self.log_view.remove_children()
            self._steps.clear()
            return
        if not commands.known(name):
            self.note(tr("Nie znam polecenia {name}. Lista: /help").format(name=name), "error")
            return
        if self.session is None:
            self.note(tr("Agent jeszcze się ładuje albo nie działa. Spróbuj za chwilę."), "error")
            return
        if self.busy and name in ("/model", "/new", "/resume"):
            self.note(tr("Najpierw poczekaj na koniec odpowiedzi albo przerwij ją (Esc)."))
            return
        session = self.session
        if name == "/copy":
            self._copy_from_history(arg)
        elif name == "/agents":
            self.note(commands.agents_text(session))
        elif name == "/tools":
            self.note(commands.tools_text(session))
        elif name == "/cost":
            try:
                self.note(commands.cost_text(session, arg))
            except Exception as exc:
                self.note(self._format_error(exc, session), "error")
        elif name == "/model":
            if not arg:
                self.note(commands.model_text(session))
                return
            try:
                self.note(commands.switch_model(session, arg))
            except Exception as exc:
                self.note(self._format_error(exc, session), "error")
            self._update_top()
        elif name == "/new":
            session.new_thread()
            self.log_view.remove_children()
            self._steps.clear()
            self._show_todos([])
            self._update_top()
            self._update_status()
            self.note(tr("Nowa rozmowa {thread_id}.").format(thread_id=session.thread_id))
        elif name == "/resume":
            threads = session.store.list(session.workspace)
            if not threads:
                self.note(tr("W tym katalogu nie ma jeszcze zapisanych rozmów."))
                return
            if arg:
                try:
                    thread_id = (
                        commands.resolve_resume_arg(arg, threads)
                        or session.store.find(arg, session.workspace).id
                    )
                except Exception as exc:
                    self.note(self._format_error(exc, session), "error")
                    return
                self._switch_thread(thread_id)
            else:
                self.push_screen(ResumeScreen(threads, session.thread_id), self._on_resume_choice)

    def _on_resume_choice(self, thread_id: str | None) -> None:
        if thread_id:
            self._switch_thread(thread_id)

    def _switch_thread(self, thread_id: str) -> None:
        assert self.session is not None
        self.session.switch_thread(thread_id)
        self.log_view.remove_children()
        self._steps.clear()
        self._show_todos([])
        self._update_top()
        self._update_status()
        self._render_history()

    # --- kopiowanie ---

    def copy_to_clipboard(self, text: str) -> None:
        """Schowek systemowy (Windows bez dodatkowych narzędzi) oraz OSC 52 dla terminala.

        Textual używa tej metody także przy Ctrl+C w polu wpisu i w zaznaczeniu myszą.
        """
        super().copy_to_clipboard(text)
        self.copied_to_system = clipboard.copy(text)

    def _copy(self, text: str, label: str) -> None:
        self.copy_to_clipboard(text)
        self.notify(commands.copied_note(label, text, self.copied_to_system), timeout=3)

    def _copy_from_history(self, arg: str) -> None:
        if self.session is None:
            self.note(tr("Agent jeszcze się ładuje. Spróbuj za chwilę."), "error")
            return
        text, label = commands.copy_payload(self.session.history(), arg)
        if text is None:
            self.notify(label, severity="warning", timeout=3)
            return
        self._copy(text, label)

    def action_copy_last(self) -> None:
        self._copy_from_history("")

    def _copy_selection(self) -> bool:
        """Kopiuje tekst zaznaczony myszą w rozmowie albo w polu wpisu."""
        selected = self.screen.get_selected_text()
        if selected:
            self._copy(selected, "zaznaczenie")
            self.screen.clear_selection()
            return True
        focused = self.focused
        if isinstance(focused, ChatInput) and focused.selected_text:
            self._copy(focused.selected_text, "zaznaczenie")
            return True
        return False

    def action_interrupt(self, clear_input: bool = True) -> None:
        """Esc i Ctrl+C przerywają odpowiedź; gdy agent stoi, Ctrl+C czyści pole wpisu.

        Ctrl+C przy zaznaczonym tekście kopiuje go (jak w zwykłym terminalu).
        """
        if clear_input and self._copy_selection():
            return
        if self.busy and self.session is not None:
            self.session.cancel()
            self.note(tr("Przerywam…"))
            return
        if not clear_input:
            return
        chat_input = self.query_one(ChatInput)
        if chat_input.text:
            chat_input.clear()
        else:
            self.notify(tr("Wyjście: Ctrl+D albo /exit."), timeout=3)

    # --- praca agenta w tle ---

    def _start_turn(self, action: Callable[[Callable[[Event], None]], TurnResult]) -> None:
        self._set_busy(True)
        self._agent_worker(action)

    @work(thread=True, exclusive=True, group="agent")
    def _agent_worker(self, action: Callable[[Callable[[Event], None]], TurnResult]) -> None:
        def emit(event: Event) -> None:
            self.call_from_thread(self._handle_event, event)

        try:
            result = action(emit)
        except Exception as exc:
            message = self._format_error(exc, self.session)
            self.call_from_thread(self._turn_failed, message)
            return
        self.call_from_thread(self._turn_done, result)

    def _handle_event(self, event: Event) -> None:
        if isinstance(event, TextDelta):
            if self._stream_widget is None:
                self._stream_widget = AssistantText()
                self._stream_text = ""
                self._add(self._stream_widget)
            self._stream_buffer += event.text
        elif isinstance(event, AssistantMessage):
            self._finish_stream(event.text)
        elif isinstance(event, ToolStarted):
            self._finish_stream(None)
            step = StepLine(step_preview(event.call), depth=event.depth)
            self._steps[event.call_id] = step
            self._add(step)
        elif isinstance(event, ToolFinished):
            done = self._steps.get(event.call_id)
            if done is not None:
                result = "" if event.name == "write_todos" and not event.error else event.preview()
                done.finish(result or "ok", event.error)
        elif isinstance(event, TodosUpdated):
            self._show_todos(event.todos)
        elif isinstance(event, FilesAttached):
            self.note("\n".join(event.notes))
        elif isinstance(event, UsageUpdated):
            self._update_status_usage(event.usage)

    def _update_status_usage(self, usage: dict[str, int]) -> None:
        if not self.busy:
            self._update_status()

    def _flush_stream(self) -> None:
        if self._stream_widget is not None and self._stream_buffer:
            chunk, self._stream_buffer = self._stream_buffer, ""
            self._stream_text += chunk
            self._stream_widget.append(chunk)
            log = self.log_view
            if log.scroll_y >= log.max_scroll_y - 4:
                log.scroll_end(animate=False)

    def _finish_stream(self, final_text: str | None) -> None:
        widget = self._stream_widget
        if widget is None:
            return
        self._stream_widget = None
        self._stream_buffer = ""
        if final_text is not None:
            widget.update(final_text)
        else:
            widget.update(self._stream_text + self._stream_buffer)
        self._stream_text = ""

    def _turn_failed(self, message: str) -> None:
        self._finish_stream(None)
        self.note(message, "error")
        self._set_busy(False)

    def _turn_done(self, result: TurnResult) -> None:
        self._flush_stream()
        self._finish_stream(None)
        self.call_after_refresh(self.log_view.scroll_end, animate=False)
        self._set_busy(False)
        self._update_top()
        if result.cancelled:
            self.note(tr("Przerwano odpowiedź."))
        elif result.pending:
            self._ask_approvals(result.pending)
        self.query_one(ChatInput).focus()

    # --- zatwierdzanie ---

    def _ask_approvals(self, pending: list[ApprovalRequest]) -> None:
        chosen: dict[tuple[str, int], Decision] = {}
        queue = list(pending)
        total = len(queue)

        def ask_next() -> None:
            if not queue:
                session = self.session
                assert session is not None
                decisions: dict[str, list[Decision]] = {}
                for key in sorted(chosen):
                    decisions.setdefault(key[0], []).append(chosen[key])
                self._start_turn(lambda emit: session.resume(decisions, emit))
                return
            request = queue.pop(0)
            position = f"({total - len(queue)}/{total})" if total > 1 else ""

            def on_decision(decision: Decision | None) -> None:
                decision = decision or "reject"
                chosen[(request.interrupt_id, request.index)] = decision
                label = {"approve": "tak", "reject": "nie", "always": tr("zawsze w tej sesji")}
                self.note(f"{request.summary()}: {label[decision]}")
                if decision == "always":
                    # Kolejne prośby o to samo narzędzie zatwierdzamy bez pytania.
                    for other in list(queue):
                        if other.always_key == request.always_key:
                            queue.remove(other)
                            chosen[(other.interrupt_id, other.index)] = "approve"
                ask_next()

            self.push_screen(ApprovalScreen(request, position), on_decision)

        ask_next()
