"""Sesja czatu z prawdziwym klientem ChatOpenAI i lokalnym serwerem SSE (bez internetu).

Sprawdza to, czego atrapa modelu nie pokaże: składanie wywołań narzędzi z fragmentów
strumienia i licznik tokenów ze ``stream_options``.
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
from diy_agent_toolkit.core.session import (
    AssistantMessage,
    ChatSession,
    Event,
    TextDelta,
    ToolStarted,
)
from diy_agent_toolkit.core.threads import ThreadStore

ARGS = json.dumps({"file_path": "/a.txt", "content": "hej\n"})


def _chunk(delta: dict[str, Any] | None, finish: str | None = None) -> dict[str, Any]:
    return {
        "id": "x",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "m",
        "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
    }


def _usage() -> dict[str, Any]:
    return {
        **_chunk(None),
        "choices": [],
        "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
    }


class _Handler(BaseHTTPRequestHandler):
    calls: list[dict[str, Any]]

    def log_message(self, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append(body)
        if len(self.calls) == 1:
            chunks = [
                _chunk({"role": "assistant", "content": "Zapiszę plik. "}),
                _chunk(
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "write_file", "arguments": ARGS[:10]},
                            }
                        ]
                    }
                ),
                _chunk({"tool_calls": [{"index": 0, "function": {"arguments": ARGS[10:]}}]}),
                _chunk(None, "tool_calls"),
            ]
        else:
            chunks = [
                _chunk({"role": "assistant", "content": "Gotowe, "}),
                _chunk({"content": "zapisane."}),
                _chunk(None, "stop"),
            ]
        if body.get("stream_options"):
            chunks.append(_usage())
        data = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        raw = data.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture
def server() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    calls: list[dict[str, Any]] = []
    handler = type("Handler", (_Handler,), {"calls": calls})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}/v1", calls
    httpd.shutdown()


@pytest.mark.parametrize("provider", ["openai", "openai-compatible"])
def test_streamed_tool_call_and_usage(
    provider: str,
    server: tuple[str, list[dict[str, Any]]],
    workspace: Path,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url, calls = server
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    profile = Profile(
        name="p", provider=provider, base_url=url, model="m", api_key_env="OPENAI_API_KEY"
    )
    with ThreadStore() as store:
        session = ChatSession(
            settings=Settings(default_profile="p", profiles={"p": profile}),
            profile=profile,
            workspace=workspace,
            store=store,
            model_factory=providers.build_chat_model,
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
    # Licznik tokenów działa także z serwerem zgodnym z OpenAI (Ollama, LM Studio).
    assert session.usage == {"input_tokens": 20, "output_tokens": 6, "total_tokens": 26}
