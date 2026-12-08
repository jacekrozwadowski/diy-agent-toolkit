"""Zmiana dostawcy w trakcie rozmowy (/model, F-30): historia z wywołaniem narzędzia
jednego dostawcy trafia do drugiego w jego formacie (lokalne serwery SSE, bez internetu)."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

import test_session_anthropic as anth
import test_session_mistral as mis
import test_session_openai as oai
from diy_agent_toolkit.core import providers
from diy_agent_toolkit.core.config import Profile, Settings
from diy_agent_toolkit.core.session import AssistantMessage, ChatSession, Event
from diy_agent_toolkit.core.threads import ThreadStore


def _serve(handler: type, **attrs: Any) -> tuple[ThreadingHTTPServer, str]:
    cls = type("H", (handler,), attrs)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), cls)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_port}"


@pytest.fixture
def servers() -> Iterator[dict[str, tuple[str, list[dict[str, Any]]]]]:
    out: dict[str, tuple[str, list[dict[str, Any]]]] = {}
    running = []
    for name, handler, suffix, extra in (
        ("openai", oai._Handler, "/v1", {}),
        ("anthropic", anth._Handler, "", {"headers_seen": []}),
        ("mistral", mis._Handler, "/v1", {"seen": []}),
    ):
        calls: list[dict[str, Any]] = []
        httpd, url = _serve(handler, calls=calls, **extra)
        running.append(httpd)
        out[name] = (url + suffix, calls)
    yield out
    for httpd in running:
        httpd.shutdown()


@pytest.mark.parametrize(
    ("first", "second"), [("openai", "anthropic"), ("openai", "mistral"), ("anthropic", "mistral")]
)
def test_switch_provider_keeps_history(
    first: str,
    second: str,
    servers: dict[str, tuple[str, list[dict[str, Any]]]],
    workspace: Path,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("langchain_mistralai")
    for env in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "MISTRAL_API_KEY"):
        monkeypatch.setenv(env, "k-test")
    profiles = {
        name: Profile(name=name, provider=name, base_url=url, model=f"{name}-m")
        for name, (url, _) in servers.items()
    }
    with ThreadStore() as store:
        session = ChatSession(
            settings=Settings(default_profile=first, profiles=profiles),
            profile=profiles[first],
            workspace=workspace,
            store=store,
            model_factory=providers.build_chat_model,
        )
        events: list[Event] = []
        result = session.send("zapisz", events.append)
        session.resume({result.pending[0].interrupt_id: ["approve"]}, events.append)
        assert (workspace / "a.txt").is_file()

        session.set_profile(profiles[second])
        events.clear()
        # Drugi dostawca najpierw też prosi o write_file (jego serwer liczy od 1. wywołania).
        result = session.send("jeszcze raz", events.append)
        assert [r.name for r in result.pending] == ["write_file"]
        session.resume({result.pending[0].interrupt_id: ["approve"]}, events.append)
        assert AssistantMessage("Gotowe, zapisane.") in events

    sent = json.dumps(servers[second][1][0]["messages"], ensure_ascii=False)
    # Historia z pierwszego dostawcy (polecenie i wynik narzędzia) dotarła do drugiego.
    assert "zapisz" in sent
    assert "jeszcze raz" in sent
