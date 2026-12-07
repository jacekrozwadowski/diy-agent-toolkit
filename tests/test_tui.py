"""Czat w Textual: testy na atrapie modelu przez ``App.run_test`` (bez prawdziwego terminala)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Markdown, OptionList, Static

from conftest import FakeToolModel, fake_model, tool_call
from diy_agent_toolkit.core.config import Profile, Settings
from diy_agent_toolkit.core.session import ChatSession
from diy_agent_toolkit.core.threads import ThreadStore
from diy_agent_toolkit.tui.app import ChatApp, format_usage
from diy_agent_toolkit.tui.widgets import (
    ApprovalScreen,
    ChatInput,
    InputHistory,
    Note,
    ResumeScreen,
    StepLine,
    UserMessage,
)

PROFILES = {
    "test": Profile(name="test", provider="openai-compatible", model="fake", base_url="http://x"),
    "drugi": Profile(name="drugi", provider="openai-compatible", model="m2", base_url="http://y"),
}


@pytest.fixture
def store(isolated_env: Path) -> Iterator[ThreadStore]:
    with ThreadStore() as s:
        yield s


def factory(
    store: ThreadStore, workspace: Path, model: FakeToolModel, thread_id: str | None = None
) -> Callable[[], ChatSession]:
    def make() -> ChatSession:
        return ChatSession(
            settings=Settings(default_profile="test", profiles=PROFILES),
            profile=PROFILES["test"],
            workspace=workspace,
            store=store,
            model_factory=lambda _p: model,
            thread_id=thread_id,
        )

    return make


def run_app(app: ChatApp, scenario: Callable[[Pilot[None]], Coroutine[Any, Any, None]]) -> None:
    async def main() -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            await wait_ready(app, pilot)
            await scenario(pilot)

    asyncio.run(main())


async def wait_ready(app: ChatApp, pilot: Pilot[None]) -> None:
    for _ in range(200):
        if app.session is not None:
            return
        await pilot.pause(0.02)
    raise AssertionError("sesja się nie załadowała")


async def settle(app: ChatApp, pilot: Pilot[None]) -> None:
    """Czeka, aż agent skończy pracę i interfejs się odświeży."""
    for _ in range(300):
        await pilot.pause(0.02)
        if not app.busy and not app.workers._workers:
            break
    await pilot.pause(0.1)


async def type_and_send(app: ChatApp, pilot: Pilot[None], text: str) -> None:
    chat_input = app.query_one(ChatInput)
    chat_input.focus()
    chat_input.text = text
    await pilot.press("end")
    await pilot.press("enter")
    await settle(app, pilot)


def texts(app: ChatApp, kind: type[Any]) -> list[str]:
    result = []
    for widget in app.query(kind):
        if isinstance(widget, Markdown):
            result.append(widget.source)
        elif isinstance(widget, Static):
            result.append(str(widget.render()))
    return result


def test_chat_streams_markdown_answer(store: ThreadStore, workspace: Path) -> None:
    model = fake_model("**Cześć!** Oto `kod`.")
    app = ChatApp(factory(store, workspace, model))

    async def scenario(pilot: Pilot[None]) -> None:
        await type_and_send(app, pilot, "hej")
        assert texts(app, UserMessage) == ["> hej"]
        assert texts(app, Markdown) == ["**Cześć!** Oto `kod`."]
        assert app.session is not None
        assert store.get(app.session.thread_id) is not None
        top = str(app.query_one("#top", Static).render())
        assert "fake" in top and app.session.thread_id in top

    run_app(app, scenario)


def test_approval_yes_writes_file(store: ThreadStore, workspace: Path) -> None:
    model = fake_model(tool_call("write_file", file_path="/a.txt", content="treść\n"), "Zapisane.")
    app = ChatApp(factory(store, workspace, model))

    async def scenario(pilot: Pilot[None]) -> None:
        await type_and_send(app, pilot, "zapisz plik")
        assert isinstance(app.screen, ApprovalScreen)
        assert "+treść" in app.screen.request.diff
        assert not (workspace / "a.txt").exists()
        await pilot.press("t")
        await settle(app, pilot)
        assert (workspace / "a.txt").read_text(encoding="utf-8") == "treść\n"
        steps = texts(app, StepLine)
        assert steps and "write_file" in steps[0] and "Updated file" in steps[0]
        assert "Zapisane." in texts(app, Markdown)

    run_app(app, scenario)


def test_approval_no_and_always(store: ThreadStore, workspace: Path) -> None:
    model = fake_model(
        tool_call("write_file", "c1", file_path="/1.txt", content="1"),
        "Nie zapisałem.",
        tool_call("write_file", "c2", file_path="/2.txt", content="2"),
        tool_call("write_file", "c3", file_path="/3.txt", content="3"),
        "Oba zapisane.",
    )
    app = ChatApp(factory(store, workspace, model))

    async def scenario(pilot: Pilot[None]) -> None:
        await type_and_send(app, pilot, "zapisz 1")
        assert isinstance(app.screen, ApprovalScreen)
        await pilot.press("n")
        await settle(app, pilot)
        assert not (workspace / "1.txt").exists()

        await type_and_send(app, pilot, "zapisz 2 i 3")
        assert isinstance(app.screen, ApprovalScreen)
        await pilot.press("z")
        await settle(app, pilot)
        # Drugi zapis przeszedł bez pytania („zawsze w tej sesji”).
        assert not isinstance(app.screen, ApprovalScreen)
        assert (workspace / "2.txt").exists() and (workspace / "3.txt").exists()

    run_app(app, scenario)


def test_slash_commands(store: ThreadStore, workspace: Path) -> None:
    model = fake_model("pierwsza odpowiedź")
    app = ChatApp(factory(store, workspace, model))

    async def scenario(pilot: Pilot[None]) -> None:
        await type_and_send(app, pilot, "/help")
        assert any("/resume" in t for t in texts(app, Note))
        await type_and_send(app, pilot, "/tools")
        assert any("write_file *" in t for t in texts(app, Note))
        await type_and_send(app, pilot, "/agents")
        await type_and_send(app, pilot, "/nieznane")
        assert any("Nie znam polecenia" in t for t in texts(app, Note))
        await type_and_send(app, pilot, "/model")
        assert any("Profil: test" in t for t in texts(app, Note))
        await type_and_send(app, pilot, "/model drugi")
        assert app.session is not None and app.session.profile.model == "m2"
        await type_and_send(app, pilot, "/model inny")
        assert app.session.profile.model == "inny"
        await type_and_send(app, pilot, "pytanie")
        first = app.session.thread_id
        await type_and_send(app, pilot, "/new")
        assert app.session.thread_id != first
        assert texts(app, UserMessage) == []
        await type_and_send(app, pilot, "/clear")
        assert len(app.query(Note)) == 0

    run_app(app, scenario)


def test_resume_shows_history(store: ThreadStore, workspace: Path) -> None:
    first = factory(store, workspace, fake_model("Zapamiętane: 42"))()
    first.send("zapamiętaj 42", lambda e: None)
    model = fake_model("Druga")
    app = ChatApp(factory(store, workspace, model))

    async def scenario(pilot: Pilot[None]) -> None:
        await type_and_send(app, pilot, "/resume")
        assert isinstance(app.screen, ResumeScreen)
        await pilot.press("enter")
        await settle(app, pilot)
        assert app.session is not None and app.session.thread_id == first.thread_id
        assert texts(app, UserMessage) == ["> zapamiętaj 42"]
        assert "Zapamiętane: 42" in texts(app, Markdown)
        await type_and_send(app, pilot, "/resume 1")
        assert app.session.thread_id == first.thread_id

    run_app(app, scenario)


def test_resume_pending_approval_on_start(store: ThreadStore, workspace: Path) -> None:
    model = fake_model(tool_call("write_file", file_path="/p.txt", content="p"), "ok")
    first = factory(store, workspace, model)()
    first.send("zapisz", lambda e: None)
    app = ChatApp(factory(store, workspace, model, thread_id=first.thread_id))

    async def scenario(pilot: Pilot[None]) -> None:
        await settle(app, pilot)
        assert isinstance(app.screen, ApprovalScreen)
        await pilot.press("t")
        await settle(app, pilot)
        assert (workspace / "p.txt").exists()

    run_app(app, scenario)


def test_escape_cancels_running_answer(store: ThreadStore, workspace: Path) -> None:
    class SlowModel(FakeToolModel):
        def _stream(self, *args: Any, **kwargs: Any) -> Any:
            for chunk in super()._stream(*args, **kwargs):
                time.sleep(0.05)
                yield chunk

    # 400 tokenów to ok. 20 s: test sprawdza, że Esc nie czeka na koniec odpowiedzi.
    model = SlowModel(messages=iter([" ".join(["słowo"] * 400)]))
    app = ChatApp(factory(store, workspace, model))

    async def scenario(pilot: Pilot[None]) -> None:
        chat_input = app.query_one(ChatInput)
        chat_input.text = "mów długo"
        await pilot.press("end", "enter")
        for _ in range(250):
            await pilot.pause(0.02)
            if app.query(Markdown):
                break
        assert app.busy and app.query(Markdown)
        await pilot.press("escape")
        start = time.monotonic()
        while app.busy and time.monotonic() - start < 10:
            await pilot.pause(0.05)
        assert not app.busy
        assert time.monotonic() - start < 5
        await pilot.pause(0.1)
        assert any("Przerwano" in t for t in texts(app, Note))

    run_app(app, scenario)


def test_load_error_is_shown(isolated_env: Path) -> None:
    def broken() -> ChatSession:
        raise RuntimeError("brak klucza")

    app = ChatApp(broken)

    async def main() -> None:
        async with app.run_test() as pilot:
            await pilot.pause(0.3)
            assert any("brak klucza" in t for t in texts(app, Note))
            assert app.session is None
            await pilot.press("ctrl+d")

    asyncio.run(main())


def test_input_history_and_multiline(tmp_path: Path, store: ThreadStore, workspace: Path) -> None:
    path = tmp_path / "hist.jsonl"
    app = ChatApp(factory(store, workspace, fake_model("a", "b")), history_path=path)

    async def scenario(pilot: Pilot[None]) -> None:
        chat_input = app.query_one(ChatInput)
        chat_input.focus()
        await pilot.press("l", "1", "\\", "enter", "l", "2")
        assert chat_input.text == "l1\nl2"
        await pilot.press("enter")
        await settle(app, pilot)
        assert texts(app, UserMessage) == ["> l1\nl2"]
        await pilot.press("up")
        assert chat_input.text == "l1\nl2"
        await pilot.press("ctrl+c")
        assert chat_input.text == ""

    run_app(app, scenario)
    assert InputHistory(path).items == ["l1\nl2"]


def test_format_usage() -> None:
    assert format_usage({}) == ""
    text = format_usage({"input_tokens": 1200, "output_tokens": 30, "total_tokens": 1230})
    assert text == "tokeny: 1 230 (wej. 1 200 / wyj. 30)"


def test_mention_autocomplete_and_attach(store: ThreadStore, workspace: Path) -> None:
    (workspace / "docs").mkdir()
    (workspace / "docs" / "plan.md").write_text("PLAN-TREŚĆ\n", encoding="utf-8")
    (workspace / ".env").write_text("SEKRET\n", encoding="utf-8")
    model = fake_model("Przeczytałem.")
    app = ChatApp(factory(store, workspace, model))

    async def scenario(pilot: Pilot[None]) -> None:
        chat_input = app.query_one(ChatInput)
        popup = app.query_one("#mentions", OptionList)
        chat_input.focus()
        await pilot.press("p", "o", "k", "a", "ż", "space", "@", "d", "o")
        await pilot.pause(0.1)
        assert popup.display and popup.get_option_at_index(0).id == "docs/"
        await pilot.press("tab")  # katalog: wstawia i podpowiada dalej
        await pilot.pause(0.1)
        assert chat_input.text == "pokaż @docs/"
        assert popup.get_option_at_index(0).id == "docs/plan.md"
        await pilot.press("enter")  # Enter przy otwartej liście wybiera, nie wysyła
        await pilot.pause(0.1)
        assert chat_input.text == "pokaż @docs/plan.md "
        assert not popup.display
        await pilot.press("@", ".", "e")
        await pilot.pause(0.1)
        assert not popup.display  # .env nie jest podpowiadany
        await pilot.press("escape", "backspace", "backspace", "backspace")
        await pilot.press("enter")
        await settle(app, pilot)
        assert texts(app, UserMessage) == ["> pokaż @docs/plan.md"]
        assert any("Dołączono /docs/plan.md" in t for t in texts(app, Note))
        sent = str(model.prompts[0][-1].content)
        assert "PLAN-TREŚĆ" in sent and "SEKRET" not in sent

        # Po wznowieniu rozmowy widać wiadomość bez dołączonej treści.
        assert app.session is not None
        await type_and_send(app, pilot, f"/resume {app.session.thread_id}")
        assert texts(app, UserMessage) == ["> pokaż @docs/plan.md"]

    run_app(app, scenario)


@pytest.mark.parametrize("size", [(80, 18), (100, 24), (120, 40)])
def test_approval_buttons_visible_with_long_diff(
    store: ThreadStore, workspace: Path, size: tuple[int, int]
) -> None:
    """Długi diff w niskim terminalu: przewija się podgląd, a przyciski zostają na ekranie."""
    content = "".join(f"2026-11-{i:02d};pozycja {i};{i * 10}.00;EUR\n" for i in range(1, 41))
    (workspace / "dane.csv").write_text(content.replace("EUR", "PLN"), encoding="utf-8")
    model = fake_model(tool_call("write_file", file_path="/dane.csv", content=content), "Gotowe.")
    app = ChatApp(factory(store, workspace, model))

    async def main() -> None:
        async with app.run_test(size=size) as pilot:
            await wait_ready(app, pilot)
            await type_and_send(app, pilot, "zapisz")
            screen = app.screen
            assert isinstance(screen, ApprovalScreen)
            await pilot.pause(0.1)
            height = size[1]
            for selector in ("#approve", "#reject", "#always", "#approval-keys"):
                region = screen.query_one(selector).region
                assert region.height > 0, selector
                assert region.y >= 0 and region.bottom <= height, (selector, region, size)
            box = screen.query_one("#approval").region
            assert box.bottom <= height
            assert screen.query_one("#approve").region.bottom <= box.bottom
            diff = screen.query_one("#approval-diff")
            assert diff.max_scroll_y > 0
            await pilot.press("pagedown")
            assert diff.scroll_y > 0
            await pilot.press("t")
            await settle(app, pilot)
            assert (workspace / "dane.csv").read_text(encoding="utf-8") == content

    asyncio.run(main())


# --- kopiowanie ---


@pytest.fixture
def copied(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Zamiast schowka systemowego zapisuje skopiowane teksty w liście."""
    from diy_agent_toolkit.core import clipboard

    result: list[str] = []

    def fake_copy(text: str) -> bool:
        result.append(text)
        return True

    monkeypatch.setattr(clipboard, "copy", fake_copy)
    return result


def test_copy_last_answer_and_conversation(
    store: ThreadStore, workspace: Path, copied: list[str]
) -> None:
    model = fake_model("Pierwsza.", "Kod:\n\n```python\nprint(1)\n```\n")
    app = ChatApp(factory(store, workspace, model))

    async def scenario(pilot: Pilot[None]) -> None:
        await type_and_send(app, pilot, "/copy")
        assert copied == []
        await type_and_send(app, pilot, "pytanie 1")
        await pilot.press("ctrl+o")
        await pilot.pause()
        assert copied[-1] == "Pierwsza."
        assert app.copied_to_system
        await type_and_send(app, pilot, "pytanie 2")
        await type_and_send(app, pilot, "/copy")
        assert copied[-1].startswith("Kod:") and "print(1)" in copied[-1]
        await type_and_send(app, pilot, "/copy kod")
        assert copied[-1] == "print(1)"
        await type_and_send(app, pilot, "/copy all")
        whole = copied[-1]
        assert whole.index("pytanie 1") < whole.index("Pierwsza.") < whole.index("pytanie 2")
        assert "## Ty" in whole and "## Agent" in whole

    run_app(app, scenario)


def test_ctrl_c_copies_mouse_selection(
    store: ThreadStore, workspace: Path, copied: list[str]
) -> None:
    from textual.selection import SELECT_ALL

    model = fake_model("Odpowiedź do skopiowania.")
    app = ChatApp(factory(store, workspace, model))

    async def scenario(pilot: Pilot[None]) -> None:
        await type_and_send(app, pilot, "hej")
        message = app.query_one(UserMessage)
        app.screen.selections = {message: SELECT_ALL}
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert copied == ["> hej"]
        assert not app.screen.selections
        # Bez zaznaczenia Ctrl+C dalej czyści pole wpisu.
        chat_input = app.query_one(ChatInput)
        chat_input.insert("szkic")
        chat_input.select_all()
        await pilot.press("ctrl+c")
        assert copied[-1] == "szkic"
        chat_input.move_cursor((0, 0))
        await pilot.press("ctrl+c")
        assert chat_input.text == ""

    run_app(app, scenario)


def test_mouse_drag_selects_answer_text(
    store: ThreadStore, workspace: Path, copied: list[str]
) -> None:
    model = fake_model("Zaznaczalny tekst odpowiedzi.")
    app = ChatApp(factory(store, workspace, model))

    async def scenario(pilot: Pilot[None]) -> None:
        await type_and_send(app, pilot, "hej")
        answer = app.query_one(Markdown)
        region = answer.region
        await pilot.mouse_down(offset=(region.x, region.y))
        await pilot.hover(offset=(region.x + 20, region.y))
        await pilot.mouse_up(offset=(region.x + 20, region.y))
        await pilot.pause()
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert copied and copied[-1].startswith("Zaznaczalny")

    run_app(app, scenario)
