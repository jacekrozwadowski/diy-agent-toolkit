"""Widżety czatu: pole wpisywania z historią, wiadomości, kroki agenta, okna dialogowe."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, ClassVar

from rich.markup import escape
from rich.syntax import Syntax
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Markdown, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from diy_agent_toolkit.core.mentions import format_mention
from diy_agent_toolkit.core.session import ApprovalRequest, Decision
from diy_agent_toolkit.core.threads import ThreadInfo
from diy_agent_toolkit.i18n import tr

HISTORY_LIMIT = 500

# Fragment ``@ścieżka`` tuż przed kursorem (podpowiedzi plików, F-07).
_MENTION_AT_CURSOR = re.compile(r"""(?:^|(?<=[\s(\[{,;"'`]))@"?(?P<prefix>[^\s"'`]*)$""")


class InputHistory:
    """Historia wpisanych poleceń zapisywana w pliku (F-06). Jedna linia JSON na wpis."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.items: list[str] = []
        self._pos = 0
        if path is not None and path.is_file():
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    try:
                        value = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(value, str):
                        self.items.append(value)
            except OSError:
                pass
        self.items = self.items[-HISTORY_LIMIT:]
        self._pos = len(self.items)

    def add(self, text: str) -> None:
        if text and (not self.items or self.items[-1] != text):
            self.items.append(text)
            if self.path is not None:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    if len(self.items) > HISTORY_LIMIT * 2:
                        self.items = self.items[-HISTORY_LIMIT:]
                        body = "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in self.items)
                        self.path.write_text(body, encoding="utf-8")
                    else:
                        with self.path.open("a", encoding="utf-8") as fh:
                            fh.write(json.dumps(text, ensure_ascii=False) + "\n")
                except OSError:
                    pass
        self._pos = len(self.items)

    def previous(self) -> str | None:
        if self._pos == 0:
            return None
        self._pos -= 1
        return self.items[self._pos]

    def next(self) -> str | None:
        if self._pos >= len(self.items):
            return None
        self._pos += 1
        return self.items[self._pos] if self._pos < len(self.items) else ""


class ChatInput(TextArea):
    """Wieloliniowe pole wiadomości: Enter wysyła, Shift+Enter / Ctrl+J / ``\\`` dodaje linię.

    Po wpisaniu ``@`` pokazuje podpowiedzi plików w ``popup`` (ustawia je aplikacja):
    ↑/↓ wybór, Tab lub Enter wstawia, Esc zamyka.
    """

    class Submitted(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    class MentionQuery(Message):
        """Zmienił się fragment ``@…`` przy kursorze (``None``: brak fragmentu)."""

        def __init__(self, prefix: str | None) -> None:
            super().__init__()
            self.prefix = prefix

    popup: OptionList | None = None

    def mention_prefix(self) -> str | None:
        row, col = self.cursor_location
        match = _MENTION_AT_CURSOR.search(self.document.get_line(row)[:col])
        return match.group("prefix") if match else None

    def _popup_open(self) -> bool:
        popup = self.popup
        return popup is not None and bool(popup.display) and popup.option_count > 0

    def close_popup(self) -> None:
        if self.popup is not None:
            self.popup.display = False

    def accept_mention(self, path: str) -> None:
        row, col = self.cursor_location
        line = self.document.get_line(row)[:col]
        match = _MENTION_AT_CURSOR.search(line)
        if match is None:
            return
        # Katalog: bez spacji, żeby od razu pisać dalej i zawęzić podpowiedzi.
        suffix = "" if path.endswith("/") else " "
        text = format_mention(path) + suffix
        self.replace(text, (row, match.start()), (row, col))
        if not path.endswith("/"):
            self.close_popup()

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        self.post_message(self.MentionQuery(self.mention_prefix()))

    def on_text_area_selection_changed(self, event: TextArea.SelectionChanged) -> None:
        if self.mention_prefix() is None:
            self.close_popup()

    def __init__(self, history: InputHistory, **kwargs: Any) -> None:
        super().__init__(
            soft_wrap=True, show_line_numbers=False, compact=True, tab_behavior="focus", **kwargs
        )
        self.input_history = history

    def _set(self, text: str) -> None:
        self.text = text
        lines = text.split("\n")
        self.move_cursor((len(lines) - 1, len(lines[-1])))

    async def _on_key(self, event: events.Key) -> None:
        key = event.key
        if self._popup_open() and key in ("up", "down", "tab", "enter", "escape"):
            event.stop()
            event.prevent_default()
            popup = self.popup
            assert popup is not None
            if key == "up":
                popup.action_cursor_up()
            elif key == "down":
                popup.action_cursor_down()
            elif key == "escape":
                self.close_popup()
            else:
                index = popup.highlighted if popup.highlighted is not None else 0
                option_id = popup.get_option_at_index(index).id
                if option_id:
                    self.accept_mention(option_id)
            return
        if key == "enter":
            event.stop()
            event.prevent_default()
            row, col = self.cursor_location
            line = self.document.get_line(row)
            if col > 0 and line[:col].endswith("\\"):
                # „\” na końcu linii: zamień na nową linię (jak w powłoce).
                self.replace("\n", (row, col - 1), (row, col))
                return
            text = self.text
            if text.strip():
                self.input_history.add(text)
                self.post_message(self.Submitted(text.rstrip()))
                self.clear()
            return
        if key in ("shift+enter", "ctrl+j", "alt+enter"):
            event.stop()
            event.prevent_default()
            self.insert("\n")
            return
        if key == "up" and self.cursor_location[0] == 0:
            value = self.input_history.previous()
            if value is not None:
                event.stop()
                event.prevent_default()
                self._set(value)
            return
        if key == "down" and self.cursor_location[0] == self.document.line_count - 1:
            value = self.input_history.next()
            if value is not None:
                event.stop()
                event.prevent_default()
                self._set(value)
            return
        await super()._on_key(event)


class UserMessage(Static):
    def __init__(self, text: str) -> None:
        super().__init__(Text("> " + text), classes="user")


class Note(Static):
    """Komunikat interfejsu (pomoc, błąd, informacja)."""

    def __init__(self, text: str, kind: str = "info") -> None:
        super().__init__(Text(text), classes=f"note {kind}")


class StepLine(Static):
    """Wywołanie narzędzia i jego skrócony wynik (F-03)."""

    def __init__(self, preview: str, depth: int = 0) -> None:
        self._call = preview
        self._result = ""
        self._error = False
        # Kroki podagentów z wcięciem według poziomu (F-19).
        self._indent = "  " * max(depth, 0)
        super().__init__(self._render_text(), classes="step")

    def _render_text(self) -> Text:
        text = Text(self._indent)
        text.append("● ", style="bold cyan" if not self._indent else "cyan")
        text.append(self._call, style="bold" if not self._indent else "")
        if self._result:
            text.append(f"\n{self._indent}  ⎿ ", style="dim")
            text.append(self._result, style="red" if self._error else "dim")
        return text

    def finish(self, result: str, error: bool = False) -> None:
        self._result = result or "(pusto)"
        self._error = error
        self.update(self._render_text())


class AssistantText(Markdown):
    """Odpowiedź agenta renderowana jako Markdown z kolorowaniem kodu (F-02)."""

    DEFAULT_CLASSES = "assistant"


def todos_markup(todos: list[dict[str, Any]]) -> str:
    icons = {"completed": "[green]✔[/]", "in_progress": "[yellow]▶[/]", "pending": "[dim]○[/]"}
    lines = []
    for todo in todos:
        icon = icons.get(str(todo.get("status")), "○")
        content = escape(str(todo.get("content", "")))
        if todo.get("status") == "completed":
            content = f"[dim strike]{content}[/]"
        lines.append(f"{icon} {content}")
    return "\n".join(lines) or tr("[dim](brak)[/]")


class ApprovalScreen(ModalScreen[Decision]):
    """Okno zatwierdzenia: tak / nie / zawsze w tej sesji, z podglądem diffu (F-04)."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("t,y", "decide('approve')", tr("Tak")),
        Binding("n,escape", "decide('reject')", tr("Nie")),
        Binding("z,a", "decide('always')", tr("Zawsze")),
        Binding("up", "scroll_diff(-1)", tr("W górę"), show=False),
        Binding("down", "scroll_diff(1)", tr("W dół"), show=False),
        Binding("pageup", "scroll_diff(-10)", tr("Strona w górę"), show=False),
        Binding("pagedown", "scroll_diff(10)", tr("Strona w dół"), show=False),
    ]

    # Najwyższy podgląd diffu na dużym ekranie; na małym podgląd jest niższy (patrz _fit).
    MAX_DIFF_HEIGHT = 30
    MIN_DIFF_HEIGHT = 3

    def __init__(self, request: ApprovalRequest, position: str = "") -> None:
        super().__init__()
        self.request = request
        self.position = position

    def compose(self) -> ComposeResult:
        request = self.request
        with Vertical(id="approval"):
            title = tr("Agent prosi o zgodę {position}").format(position=self.position).rstrip()
            yield Static(Text(title, style="bold"), id="approval-title")
            yield Static(Text(request.summary()), id="approval-summary")
            with VerticalScroll(id="approval-diff"):
                if request.diff:
                    yield Static(Syntax(request.diff, "diff", theme="ansi_dark", word_wrap=True))
                else:
                    args = json.dumps(request.args, ensure_ascii=False, indent=2)
                    yield Static(Syntax(args, "json", theme="ansi_dark", word_wrap=True))
            with Horizontal(id="approval-buttons"):
                yield Button(tr("Tak (t)"), id="approve", variant="success")
                yield Button(tr("Nie (n)"), id="reject", variant="error")
                yield Button(tr("Zawsze (z)"), id="always")
            yield Static(
                Text(
                    tr(
                        "t: tak · n lub Esc: nie · z: zawsze dla {name} w tej sesji · ↑↓ "
                        "PgUp PgDn: przewijanie podglądu"
                    ).format(name=request.always_label)
                ),
                id="approval-keys",
            )

    def on_mount(self) -> None:
        self.query_one("#approve", Button).focus()
        self.call_after_refresh(self._fit)

    def on_resize(self) -> None:
        self.call_after_refresh(self._fit)

    def _fit(self) -> None:
        """Przyciski i podpowiedź muszą się zmieścić: wysokość podglądu dopasowujemy do
        ekranu, a resztę diffu przewija się w środku (długi diff przy niskim terminalu)."""
        box = self.query_one("#approval", Vertical)
        diff = self.query_one("#approval-diff", VerticalScroll)
        limit = int(self.size.height * 0.9)
        used = box.styles.gutter.height
        for child in box.children:
            if child is diff:
                continue
            margin = child.styles.margin
            used += child.outer_size.height + margin.top + margin.bottom
        diff_margin = diff.styles.margin.top + diff.styles.margin.bottom
        height = min(self.MAX_DIFF_HEIGHT, limit - used - diff_margin)
        diff.styles.max_height = max(self.MIN_DIFF_HEIGHT, height)

    def action_scroll_diff(self, lines: int) -> None:
        diff = self.query_one("#approval-diff", VerticalScroll)
        diff.scroll_relative(y=lines, animate=False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id in ("approve", "reject", "always"):
            self.dismiss(event.button.id)  # type: ignore[arg-type]

    def action_decide(self, decision: str) -> None:
        self.dismiss(decision)  # type: ignore[arg-type]


class ResumeScreen(ModalScreen[str | None]):
    """Wybór zapisanej rozmowy do wznowienia (``/resume``)."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", tr("Anuluj"))]

    def __init__(self, threads: list[ThreadInfo], current: str | None) -> None:
        super().__init__()
        self.threads = threads
        self.current = current

    def compose(self) -> ComposeResult:
        with Vertical(id="resume"):
            yield Static(Text(tr("Wznów rozmowę (Enter wybiera, Esc anuluje)"), style="bold"))
            options = []
            for info in self.threads:
                mark = "● " if info.id == self.current else "  "
                label = f"{mark}{info.when()}  {info.title or tr('(bez tytułu)')}  [{info.id}]"
                options.append(Option(Text(label), id=info.id))
            yield OptionList(*options, id="resume-list")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def action_cancel(self) -> None:
        self.dismiss(None)
