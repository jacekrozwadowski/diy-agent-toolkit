"""Sesja czatu z prawdziwym klientem ChatAnthropic i lokalnym serwerem SSE (bez internetu).

Drugi dostawca (etap 4): wywołania narzędzi składane z fragmentów strumienia Messages API,
licznik tokenów i klienci HTTP z ustawień [network] (F-34).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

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


def _ev(name: str, data: dict[str, Any]) -> str:
    return f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n"


def _start(n_in: int) -> str:
    message = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-test",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": n_in, "output_tokens": 1},
    }
    return _ev("message_start", {"message": message})


def _text_block(index: int, *parts: str) -> str:
    out = _ev(
        "content_block_start", {"index": index, "content_block": {"type": "text", "text": ""}}
    )
    for part in parts:
        out += _ev(
            "content_block_delta", {"index": index, "delta": {"type": "text_delta", "text": part}}
        )
    return out + _ev("content_block_stop", {"index": index})


def _tool_block(index: int) -> str:
    block = {"type": "tool_use", "id": "toolu_1", "name": "write_file", "input": {}}
    out = _ev("content_block_start", {"index": index, "content_block": block})
    for part in (ARGS[:10], ARGS[10:]):
        out += _ev(
            "content_block_delta",
            {"index": index, "delta": {"type": "input_json_delta", "partial_json": part}},
        )
    return out + _ev("content_block_stop", {"index": index})


def _end(stop: str, n_in: int, n_out: int) -> str:
    # Jak w API: message_delta niesie końcowe (skumulowane) zużycie tokenów.
    usage = {"input_tokens": n_in, "output_tokens": n_out}
    return _ev(
        "message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": usage}
    ) + _ev("message_stop", {})


class _Handler(BaseHTTPRequestHandler):
    calls: list[dict[str, Any]]
    headers_seen: list[dict[str, str]]

    def log_message(self, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append(body)
        self.headers_seen.append({k.lower(): v for k, v in self.headers.items()})
        if len(self.calls) == 1:
            data = _start(10) + _text_block(0, "Zapiszę plik. ") + _tool_block(1)
            data += _end("tool_use", 10, 3)
        else:
            data = _start(10) + _text_block(0, "Gotowe, ", "zapisane.") + _end("end_turn", 10, 3)
        raw = data.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture
def server() -> Iterator[tuple[str, list[dict[str, Any]], list[dict[str, str]]]]:
    calls: list[dict[str, Any]] = []
    seen: list[dict[str, str]] = []
    handler = type("Handler", (_Handler,), {"calls": calls, "headers_seen": seen})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}", calls, seen
    httpd.shutdown()


@pytest.mark.parametrize("via_proxy_settings", [False, True])
def test_anthropic_streamed_tool_call_and_usage(
    via_proxy_settings: bool,
    server: tuple[str, list[dict[str, Any]], list[dict[str, str]]],
    workspace: Path,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url, calls, seen = server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    profile = Profile(name="c", provider="anthropic", base_url=url, model="claude-test")
    # Proxy w [network]: adres lokalny i tak idzie bezpośrednio, ale model dostaje
    # naszych klientów HTTP (ścieżka używana za proxy firmowym).
    network = NetworkSettings(proxy="http://proxy.invalid:8080") if via_proxy_settings else None
    with ThreadStore() as store:
        session = ChatSession(
            settings=Settings(default_profile="c", profiles={"c": profile}),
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
    assert all(call["model"] == "claude-test" for call in calls)
    # SDK 2.x wysyła klucz jako Bearer, starsze jako x-api-key.
    assert "sk-ant-test" in (seen[0].get("authorization", "") + seen[0].get("x-api-key", ""))
    # Druga tura niesie wynik narzędzia jako tool_result.
    blocks = [
        b for m in calls[1]["messages"] if isinstance(m["content"], list) for b in m["content"]
    ]
    assert any(b.get("type") == "tool_result" and b.get("tool_use_id") == "toolu_1" for b in blocks)
    assert session.usage["input_tokens"] == 20
    assert session.usage["output_tokens"] == 6
    assert session.usage["total_tokens"] == 26
