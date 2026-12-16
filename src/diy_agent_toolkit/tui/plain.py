"""Tryb liniowy czatu (``diy chat --plain``) dla terminali bez pełnego ekranu (N-12).

Czyta wiadomości ze standardowego wejścia, odpowiedź wypisuje na bieżąco. Działa też
z przekierowanym wejściem, np. ``echo "podsumuj README" | diy chat --plain``.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import TextIO

from rich.console import Console
from rich.markup import escape
from rich.syntax import Syntax

from diy_agent_toolkit import COMMAND_NAME
from diy_agent_toolkit.core import clipboard
from diy_agent_toolkit.core.mentions import strip_attachments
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
    subagent_preview,
)
from diy_agent_toolkit.i18n import tr
from diy_agent_toolkit.tui import commands
from diy_agent_toolkit.tui.app import format_usage
from diy_agent_toolkit.tui.widgets import InputHistory

ErrorFormatter = Callable[[BaseException, ChatSession | None], str]

_ANSWERS: dict[str, Decision] = {
    "t": "approve",
    "tak": "approve",
    "y": "approve",
    "yes": "approve",
    "n": "reject",
    "nie": "reject",
    "no": "reject",
    "z": "always",
    "zawsze": "always",
    "a": "always",
}


class PlainChat:
    def __init__(
        self,
        session: ChatSession,
        *,
        error_formatter: ErrorFormatter,
        history: InputHistory | None = None,
        stdin: TextIO | None = None,
        console: Console | None = None,
    ) -> None:
        self.session = session
        self.format_error = error_formatter
        self.history = history or InputHistory(None)
        self.stdin = stdin or sys.stdin
        self.console = console or Console(highlight=False, soft_wrap=True)
        self.interactive = self.stdin.isatty()
        self._streaming = False

    # --- wejście ---

    def _readline(self, prompt: str) -> str | None:
        if self.interactive:
            try:
                return input(prompt)
            except EOFError:
                return None
        line = self.stdin.readline()
        if not line:
            return None
        return line.rstrip("\r\n")

    def read_message(self) -> str | None:
        """Wiadomość użytkownika; linia kończąca się ``\\`` łączy się z następną."""
        lines: list[str] = []
        prompt = "> "
        while True:
            line = self._readline(prompt)
            if line is None:
                return "\n".join(lines) if lines else None
            if line.endswith("\\"):
                lines.append(line[:-1])
                prompt = "… "
                continue
            lines.append(line)
            return "\n".join(lines)

    def ask(self, request: ApprovalRequest) -> Decision:
        con = self.console
        con.print(
            tr("\n[bold yellow]Agent prosi o zgodę:[/] {escape}").format(
                escape=escape(request.summary())
            )
        )
        if request.diff:
            con.print(Syntax(request.diff, "diff", theme="ansi_dark", word_wrap=True))
        if not self.interactive:
            con.print(tr("[dim]Brak terminala do zapytania: odrzucam.[/]"))
            return "reject"
        while True:
            answer = self._readline(tr("Zgoda? [t]ak / [n]ie / [z]awsze w tej sesji: "))
            if answer is None:
                return "reject"
            decision = _ANSWERS.get(answer.strip().lower())
            if decision is not None:
                return decision

    # --- zdarzenia ---

    def on_event(self, event: Event) -> None:
        con = self.console
        if isinstance(event, TextDelta):
            if not self._streaming:
                con.print()
                self._streaming = True
            con.out(event.text, end="", highlight=False)
            con.file.flush()
            return
        if isinstance(event, AssistantMessage):
            if self._streaming:
                con.out("")
            self._streaming = False
            return
        if self._streaming:
            con.out("")
            self._streaming = False
        if isinstance(event, FilesAttached):
            con.print(f"[dim]{escape(chr(10).join(event.notes))}[/]")
        elif isinstance(event, ToolStarted):
            pad = "  " * event.depth
            text = subagent_preview(event.call) or event.call.preview()
            con.print(f"{pad}[cyan]●[/] {escape(text)}")
        elif isinstance(event, ToolFinished):
            style = "red" if event.error else "dim"
            pad = "  " * event.depth
            con.print(f"{pad}  [{style}]⎿ {escape(event.preview())}[/]")
        elif isinstance(event, TodosUpdated):
            icons = {"completed": "✔", "in_progress": "▶", "pending": "○"}
            lines = [
                f"  {icons.get(str(t.get('status')), '○')} {t.get('content', '')}"
                for t in event.todos
            ]
            con.print(tr("[bold]Zadania:[/]\n") + escape("\n".join(lines)))

    # --- pętla ---

    def _turn(self, action: Callable[[Callable[[Event], None]], TurnResult]) -> None:
        try:
            result = action(self.on_event)
        except KeyboardInterrupt:
            self.session.cancel()
            self._end_stream()
            self.console.print(tr("[yellow]Przerwano odpowiedź.[/]"))
            return
        except Exception as exc:
            self._end_stream()
            self.console.print(f"[red]{escape(self.format_error(exc, self.session))}[/]")
            return
        self._end_stream()
        if result.pending:
            self._approve(result.pending)

    def _end_stream(self) -> None:
        if self._streaming:
            self.console.out("")
            self._streaming = False

    def _approve(self, pending: list[ApprovalRequest]) -> None:
        chosen: dict[tuple[str, int], Decision] = {}
        always: set[tuple[str, str]] = set()
        for request in pending:
            decision: Decision = "approve" if request.always_key in always else self.ask(request)
            if decision == "always":
                always.add(request.always_key)
            chosen[(request.interrupt_id, request.index)] = decision
        decisions: dict[str, list[Decision]] = {}
        for key in sorted(chosen):
            decisions.setdefault(key[0], []).append(chosen[key])
        self._turn(lambda emit: self.session.resume(decisions, emit))

    def banner(self) -> None:
        s = self.session
        agent = (
            tr(" · agent {escape}").format(escape=escape(s.agent_name))
            if s.agent_name != "default"
            else ""
        )
        self.console.print(
            tr(
                "[bold]{COMMAND_NAME}[/]{agent} · profil {escape} · model "
                "{escape2} · {escape3} · rozmowa {thread_id}"
            ).format(
                COMMAND_NAME=COMMAND_NAME,
                agent=agent,
                escape=escape(s.profile.name),
                escape2=escape(s.profile.model),
                escape3=escape(str(s.workspace)),
                thread_id=s.thread_id,
            )
        )
        if self.interactive:
            self.console.print(
                tr("[dim]/help: polecenia · {KEYS_PLAIN}[/]").format(KEYS_PLAIN=commands.KEYS_PLAIN)
            )

    def show_history(self) -> None:
        from langchain_core.messages import AIMessage, HumanMessage

        messages = self.session.history()
        if not messages:
            return
        self.console.print(
            tr("[dim]Wznowiono rozmowę ({messages} wiadomości). Ostatnie:[/]").format(
                messages=len(messages)
            )
        )
        for message in messages[-6:]:
            if isinstance(message, HumanMessage):
                text = strip_attachments(str(message.text))
                self.console.print(f"[bold]>[/] {escape(text)}")
            elif isinstance(message, AIMessage) and message.text.strip():
                self.console.print(escape(str(message.text)))
        pending = self.session.pending_approvals()
        if pending:
            self._approve(pending)

    def command(self, cmd: commands.SlashCommand) -> bool:
        """Wykonuje polecenie. Zwraca ``False``, gdy trzeba zakończyć."""
        con, s = self.console, self.session
        name, arg = cmd.name, cmd.arg
        if name == "/exit":
            return False
        if name == "/help":
            con.print(escape(commands.help_text(commands.KEYS_PLAIN)))
        elif name == "/clear":
            con.clear()
        elif name == "/copy":
            text, label = commands.copy_payload(s.history(), arg)
            if text is None:
                con.print(escape(label))
            elif clipboard.copy(text):
                con.print(escape(commands.copied_note(label, text, system=True)))
            else:
                con.print(
                    tr("[red]Nie udało się skopiować do schowka (brak dostępu do schowka).[/]")
                )
        elif name == "/agents":
            con.print(escape(commands.agents_text(s)))
        elif name == "/tools":
            con.print(escape(commands.tools_text(s)))
        elif name == "/cost":
            try:
                text = commands.cost_text(s, arg)
            except Exception as exc:
                text = self.format_error(exc, s)
            con.print(escape(text))
        elif name == "/model":
            try:
                text = commands.switch_model(s, arg) if arg else commands.model_text(s)
            except Exception as exc:
                text = self.format_error(exc, s)
            con.print(escape(text))
        elif name == "/new":
            s.new_thread()
            con.print(tr("Nowa rozmowa {thread_id}.").format(thread_id=s.thread_id))
        elif name == "/resume":
            threads = s.store.list(s.workspace)
            if not threads:
                con.print(tr("W tym katalogu nie ma jeszcze zapisanych rozmów."))
            elif not arg:
                for i, info in enumerate(threads, 1):
                    con.print(escape(commands.thread_line(i, info, s.thread_id)))
                con.print(tr("Wybierz: /resume <numer lub id>"))
            else:
                try:
                    thread_id = (
                        commands.resolve_resume_arg(arg, threads)
                        or s.store.find(arg, s.workspace).id
                    )
                except Exception as exc:
                    con.print(f"[red]{escape(self.format_error(exc, s))}[/]")
                else:
                    s.switch_thread(thread_id)
                    self.show_history()
        else:
            con.print(
                tr("[red]Nie znam polecenia {escape}. Lista: /help[/]").format(escape=escape(name))
            )
        return True

    def run(self) -> int:
        self.banner()
        if self.session.info() is not None:
            self.show_history()
        while True:
            try:
                text = self.read_message()
            except KeyboardInterrupt:
                self.console.print()
                break
            if text is None:
                break
            if not text.strip():
                continue
            if self.interactive:
                self.history.add(text)
            cmd = commands.parse(text)
            if cmd is not None:
                if not self.command(cmd):
                    break
                continue
            if text.strip().startswith("//"):
                text = text.strip()[1:]
            self._turn(lambda emit, t=text: self.session.send(t, emit))  # type: ignore[misc]
        usage = format_usage(self.session.usage)
        if usage:
            self.console.print(f"[dim]{usage}[/]")
        if self.session.info() is not None:
            self.console.print(
                tr(
                    "[dim]Rozmowa zapisana. Wznowienie: {COMMAND_NAME} chat --resume {thread_id}[/]"
                ).format(COMMAND_NAME=COMMAND_NAME, thread_id=self.session.thread_id)
            )
        return 0
