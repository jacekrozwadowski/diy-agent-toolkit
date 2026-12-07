"""Sesja czatu: strumieniowanie, zatwierdzanie, zapis i wznawianie rozmów."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from conftest import FakeToolModel, fake_model, tool_call
from diy_agent_toolkit.core.config import Profile, Settings
from diy_agent_toolkit.core.session import (
    AssistantMessage,
    ChatSession,
    Event,
    TextDelta,
    TodosUpdated,
    ToolFinished,
    ToolStarted,
    UsageUpdated,
    preview_diff,
)
from diy_agent_toolkit.core.threads import ThreadStore, make_title


@pytest.fixture
def store(isolated_env: Path) -> Iterator[ThreadStore]:
    with ThreadStore() as s:
        yield s


def make_session(
    store: ThreadStore, workspace: Path, model: FakeToolModel, **kwargs: Any
) -> ChatSession:
    profile = Profile(name="test", provider="openai-compatible", model="fake")
    return ChatSession(
        settings=Settings(default_profile="test", profiles={"test": profile}),
        profile=profile,
        workspace=workspace,
        store=store,
        model_factory=lambda _p: model,
        **kwargs,
    )


def test_streams_text_and_saves_thread(store: ThreadStore, workspace: Path) -> None:
    final = AIMessage(
        content="Cześć, jak mogę pomóc?",
        usage_metadata={"input_tokens": 7, "output_tokens": 5, "total_tokens": 12},
    )
    session = make_session(store, workspace, fake_model(final))
    events: list[Event] = []
    result = session.send("Dzień dobry\nco słychać", events.append)

    assert result.done and not result.cancelled
    deltas = [e.text for e in events if isinstance(e, TextDelta)]
    assert len(deltas) > 1
    assert "".join(deltas) == "Cześć, jak mogę pomóc?"
    assert AssistantMessage("Cześć, jak mogę pomóc?") in events
    assert UsageUpdated({"input_tokens": 7, "output_tokens": 5, "total_tokens": 12}) in events

    info = store.get(session.thread_id)
    assert info is not None
    assert info.title == "Dzień dobry co słychać"
    assert info.workspace == str(workspace.resolve())
    assert info.model == "fake"
    assert [t.id for t in store.list(workspace.resolve())] == [session.thread_id]


def test_write_needs_approval_and_runs_after_yes(store: ThreadStore, workspace: Path) -> None:
    (workspace / "a.txt").write_text("stara\n", encoding="utf-8")
    model = fake_model(
        tool_call("edit_file", file_path="/a.txt", old_string="stara", new_string="nowa"),
        "Zmienione.",
    )
    session = make_session(store, workspace, model)
    events: list[Event] = []
    result = session.send("zmień", events.append)

    assert len(result.pending) == 1
    request = result.pending[0]
    assert request.name == "edit_file"
    assert request.summary() == "Zmiana pliku: /a.txt"
    assert "-stara" in request.diff and "+nowa" in request.diff
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "stara\n"
    assert any(isinstance(e, ToolStarted) and e.call.name == "edit_file" for e in events)

    result = session.resume({request.interrupt_id: ["approve"]}, events.append)
    assert result.done
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "nowa\n"
    finished = [e for e in events if isinstance(e, ToolFinished)]
    assert finished and finished[0].name == "edit_file"
    assert AssistantMessage("Zmienione.") in events


def test_reject_leaves_file_untouched(store: ThreadStore, workspace: Path) -> None:
    model = fake_model(tool_call("write_file", file_path="/x.txt", content="x"), "Dobrze.")
    session = make_session(store, workspace, model)
    result = session.send("zapisz", lambda e: None)
    events: list[Event] = []
    result = session.resume({result.pending[0].interrupt_id: ["reject"]}, events.append)
    assert result.done
    assert not (workspace / "x.txt").exists()
    finished = [e for e in events if isinstance(e, ToolFinished)]
    assert "nie zgodził" in finished[0].output


def test_always_approves_rest_of_session(store: ThreadStore, workspace: Path) -> None:
    model = fake_model(
        tool_call("write_file", "c1", file_path="/1.txt", content="1"),
        tool_call("write_file", "c2", file_path="/2.txt", content="2"),
        "Oba.",
    )
    session = make_session(store, workspace, model)
    first = session.send("zapisz dwa", lambda e: None)
    result = session.resume({first.pending[0].interrupt_id: ["always"]}, lambda e: None)
    assert result.done
    assert session.always_allowed == {"write_file"}
    assert (workspace / "2.txt").read_text(encoding="utf-8") == "2"


def test_resume_thread_in_new_session(store: ThreadStore, workspace: Path) -> None:
    first = make_session(store, workspace, fake_model("Zapamiętałem: 42."))
    first.send("Zapamiętaj liczbę 42", lambda e: None)

    model = fake_model("To było 42.")
    second = make_session(store, workspace, model, thread_id=first.thread_id)
    history = second.history()
    assert isinstance(history[0], HumanMessage)
    assert "42" in str(history[-1].content)
    second.send("Jaka to liczba?", lambda e: None)
    sent = [str(m.content) for m in model.prompts[0]]
    assert any("Zapamiętaj liczbę 42" in text for text in sent)


def test_pending_approval_survives_restart(store: ThreadStore, workspace: Path) -> None:
    model = fake_model(tool_call("write_file", file_path="/p.txt", content="p"), "ok")
    first = make_session(store, workspace, model)
    first.send("zapisz", lambda e: None)
    second = make_session(store, workspace, model, thread_id=first.thread_id)
    pending = second.pending_approvals()
    assert [r.name for r in pending] == ["write_file"]
    second.resume({pending[0].interrupt_id: ["approve"]}, lambda e: None)
    assert (workspace / "p.txt").exists()


class SlowModel(FakeToolModel):
    """Model, który wysyła tokeny powoli, jak prawdziwy dostawca przy długiej odpowiedzi."""

    def _stream(self, *args: Any, **kwargs: Any) -> Iterator[Any]:
        for chunk in super()._stream(*args, **kwargs):
            time.sleep(0.05)
            yield chunk


def test_cancel_stops_model_at_once_and_thread_continues(
    store: ThreadStore, workspace: Path, caplog: pytest.LogCaptureFixture
) -> None:
    long_answer = " ".join(["słowo"] * 200)  # ok. 10 s przy 0,05 s na token
    model = SlowModel(messages=iter([long_answer, "Krótko."]))
    session = make_session(store, workspace, model)
    seen: list[str] = []

    def on_event(event: Event) -> None:
        if isinstance(event, TextDelta):
            seen.append(event.text)
            session.cancel()

    start = time.monotonic()
    result = session.send("mów", on_event)
    assert result.cancelled
    # Przerwanie nie czeka na koniec odpowiedzi modelu.
    assert time.monotonic() - start < 3
    assert len(seen) == 1
    assert "DiyCancelHandler" not in caplog.text

    events: list[Event] = []
    result = session.send("a teraz krótko", events.append)
    assert result.done and not result.cancelled
    assert AssistantMessage("Krótko.") in events


def test_todos_and_tools_list(store: ThreadStore, workspace: Path) -> None:
    model = fake_model(
        tool_call("write_todos", todos=[{"content": "krok 1", "status": "in_progress"}]),
        "plan gotowy",
    )
    session = make_session(store, workspace, model)
    events: list[Event] = []
    session.send("zaplanuj", events.append)
    todos = [e for e in events if isinstance(e, TodosUpdated)]
    assert todos and todos[-1].todos[0]["content"] == "krok 1"
    assert session.todos()[0]["content"] == "krok 1"
    assert {"read_file", "write_file", "write_todos"} <= set(session.tool_names())


def test_set_model_keeps_history(store: ThreadStore, workspace: Path) -> None:
    session = make_session(store, workspace, fake_model("pierwsza", "druga"))
    session.send("1", lambda e: None)
    session.set_model("inny-model")
    assert session.profile.model == "inny-model"
    session.send("2", lambda e: None)
    assert len(session.history()) == 4
    info = store.get(session.thread_id)
    assert info is not None and info.model == "inny-model"


def test_new_thread_and_find(store: ThreadStore, workspace: Path) -> None:
    session = make_session(store, workspace, fake_model("a", "b"))
    session.send("pierwsza rozmowa", lambda e: None)
    first = session.thread_id
    session.new_thread()
    session.send("druga rozmowa", lambda e: None)
    listed = store.list(workspace.resolve())
    assert [t.title for t in listed] == ["druga rozmowa", "pierwsza rozmowa"]
    assert store.find(first[:6]).id == first
    store.delete(first)
    assert store.get(first) is None


def test_preview_diff_variants(workspace: Path) -> None:
    (workspace / "f.txt").write_text("a\nb\n", encoding="utf-8")
    new_file = preview_diff(workspace, "write_file", {"file_path": "/n.txt", "content": "x\n"})
    assert "+x" in new_file
    assert preview_diff(workspace, "delete", {"path": "/f.txt"}).count("-") >= 2
    assert preview_diff(workspace, "edit_file", {"file_path": "/f.txt", "old_string": "zz"}) == ""
    assert preview_diff(workspace, "write_file", {"file_path": "/../poza.txt", "content": ""}) == ""


def test_make_title() -> None:
    assert make_title("  a\n b  ") == "a b"
    assert make_title("x" * 100).endswith("…")
    assert len(make_title("x" * 100)) == 60


def test_history_is_not_repeated_after_resume(store: ThreadStore, workspace: Path) -> None:
    model = fake_model(tool_call("write_file", file_path="/h.txt", content="h"), "ok")
    first = make_session(store, workspace, model)
    first.send("zapisz", lambda e: None)
    second = make_session(store, workspace, model, thread_id=first.thread_id)
    second.history()
    events: list[Event] = []
    pending = second.pending_approvals()
    second.resume({pending[0].interrupt_id: ["approve"]}, events.append)
    assert not [e for e in events if isinstance(e, ToolStarted)]
    assert [e.name for e in events if isinstance(e, ToolFinished)] == ["write_file"]


def test_mentioned_image_reaches_model_through_read_file(
    store: ThreadStore, workspace: Path
) -> None:
    (workspace / "dane").mkdir()
    (workspace / "dane" / "ocr.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    model = fake_model(tool_call("read_file", file_path="/dane/ocr.png"), "Widzę obraz.")
    session = make_session(store, workspace, model)
    events: list[Event] = []
    session.send("Odczytaj @dane/ocr.png", events.append)

    sent = str(session.history()[0].content)
    assert 'read_file("/dane/ocr.png")' in sent
    # Po wywołaniu read_file model dostaje obraz jako blok multimodalny, nie tekst.
    last_prompt = model.prompts[-1]
    tool_result = last_prompt[-1]
    blocks = tool_result.content_blocks
    assert any(b["type"] == "image" for b in blocks), blocks
