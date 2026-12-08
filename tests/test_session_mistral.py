"""Sesja czatu z prawdziwym klientem ChatMistralAI i lokalnym serwerem SSE (bez internetu).

Drugi dostawca (etap 4): wywołanie narzędzia, licznik tokenów z ostatniego fragmentu
strumienia i klienci HTTP z ustawień [network] (F-34).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("langchain_mistralai")

from diy_agent_toolkit.core import providers
from diy_agent_toolkit.core.config import Profile, Settings
from diy_agent_toolkit.core.network import NetworkSettings
from diy_agent_toolkit.core.session import (
    AssistantMessage,
    ChatSession,
    Event,
    TextDelta,
    ToolStarted,
)
from diy_agent_toolkit.core.threads import ThreadStore

ARGS = json.dumps({"file_path": "/a.txt", "content": "hej\n"})
USAGE = {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}


def _chunk(
    delta: dict[str, Any], finish: str | None = None, usage: dict[str, int] | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": "x",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "mistral-test",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    if usage:
        out["usage"] = usage
    return out


class _Handler(BaseHTTPRequestHandler):
    calls: list[dict[str, Any]]
    seen: list[tuple[str, dict[str, str]]]

    def log_message(self, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append(body)
        self.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
        if len(self.calls) == 1:
            call = {"id": "abc123XYZ", "function": {"name": "write_file", "arguments": ARGS}}
            chunks = [
                _chunk({"role": "assistant", "content": "Zapiszę plik. "}),
                _chunk({"content": "", "tool_calls": [call]}, "tool_calls", USAGE),
            ]
        else:
            chunks = [
                _chunk({"role": "assistant", "content": "Gotowe, "}),
                _chunk({"content": "zapisane."}, "stop", USAGE),
            ]
        data = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        raw = data.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture
def server() -> Iterator[tuple[str, list[dict[str, Any]], list[tuple[str, dict[str, str]]]]]:
    calls: list[dict[str, Any]] = []
    seen: list[tuple[str, dict[str, str]]] = []
    handler = type("Handler", (_Handler,), {"calls": calls, "seen": seen})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}/v1", calls, seen
    httpd.shutdown()


@pytest.mark.parametrize("via_proxy_settings", [False, True])
def test_mistral_streamed_tool_call_and_usage(
    via_proxy_settings: bool,
    server: tuple[str, list[dict[str, Any]], list[tuple[str, dict[str, str]]]],
    workspace: Path,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url, calls, seen = server
    monkeypatch.setenv("MISTRAL_API_KEY", "mi-test")
    profile = Profile(name="m", provider="mistral", base_url=url, model="mistral-test")
    # Proxy w [network]: adres lokalny i tak idzie bezpośrednio, ale model dostaje
    # naszych klientów HTTP (ścieżka używana za proxy firmowym).
    network = NetworkSettings(proxy="http://proxy.invalid:8080") if via_proxy_settings else None
    with ThreadStore() as store:
        session = ChatSession(
            settings=Settings(default_profile="m", profiles={"m": profile}),
            profile=profile,
            workspace=workspace,
            store=store,
            model_factory=lambda p: providers.build_chat_model(p, network),
        )
        events: list[Event] = []
        result = session.send("zapisz", events.append)
        assert [r.name for r in result.pending] == ["write_file"]
        assert result.pending[0].args == json.loads(ARGS)
        assert [e.call.name for e in events if isinstance(e, ToolStarted)] == ["write_file"]

        session.resume({result.pending[0].interrupt_id: ["approve"]}, events.append)

    assert (workspace / "a.txt").read_text(encoding="utf-8") == "hej\n"
    assert TextDelta("zapisane.") in events
    assert AssistantMessage("Gotowe, zapisane.") in events
    assert all(call["stream"] for call in calls)
    assert all(call["model"] == "mistral-test" for call in calls)
    assert all(path == "/v1/chat/completions" for path, _ in seen)
    assert seen[0][1]["authorization"] == "Bearer mi-test"
    # Druga tura niesie wynik narzędzia z tym samym id wywołania.
    tool_msgs = [m for m in calls[1]["messages"] if m["role"] == "tool"]
    assert tool_msgs and tool_msgs[0]["tool_call_id"] == "abc123XYZ"
    assert session.usage == {"input_tokens": 20, "output_tokens": 6, "total_tokens": 26}
