"""Pełna ścieżka przez langchain-openai i HTTP do lokalnej atrapy serwera zgodnego z OpenAI.

Sprawdza to samo, co dzieje się z Ollamą lub LM Studio, ale bez sieci i bez klucza.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from diy_agent_toolkit.cli import main


def _completion(message: dict[str, Any], finish: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 0,
        "model": "atrapa",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
    }


SCRIPT = [
    _completion(
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps({"file_path": "/z-serwera.txt", "content": "ok"}),
                    },
                }
            ],
        },
        "tool_calls",
    ),
    _completion({"role": "assistant", "content": "Plik zapisany."}, "stop"),
]


class FakeOpenAIServer:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.paths: list[str] = []
        self.auth: list[str | None] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                outer.requests.append(json.loads(self.rfile.read(length)))
                outer.paths.append(self.path)
                outer.auth.append(self.headers.get("Authorization"))
                index = min(len(outer.requests), len(SCRIPT)) - 1
                body = json.dumps(SCRIPT[index]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/v1"


@pytest.fixture
def server() -> Iterator[FakeOpenAIServer]:
    srv = FakeOpenAIServer()
    thread = threading.Thread(target=srv.httpd.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.httpd.shutdown()
    srv.httpd.server_close()


def test_run_against_compatible_server(
    workspace: Path, server: FakeOpenAIServer, capsys: pytest.CaptureFixture[str]
) -> None:
    (workspace / ".diy").mkdir()
    (workspace / ".diy" / "config.toml").write_text(
        f'default_profile = "lokalny"\n[profiles.lokalny]\nprovider = "openai-compatible"\n'
        f'base_url = "{server.url}"\nmodel = "atrapa"\nmax_retries = 0\n',
        encoding="utf-8",
    )
    assert main(["run", "--json", "-q", "Zapisz plik"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["output"] == "Plik zapisany."
    assert data["usage"]["total_tokens"] == 20
    assert (workspace / "z-serwera.txt").read_text(encoding="utf-8") == "ok"

    assert server.paths == ["/v1/chat/completions", "/v1/chat/completions"]
    first = server.requests[0]
    assert first["model"] == "atrapa"
    tool_names = {t["function"]["name"] for t in first["tools"]}
    assert {"write_file", "read_file", "ls", "write_todos"} <= tool_names
    assert server.auth[0] == "Bearer not-needed"


def test_init_tests_connection(
    server: FakeOpenAIServer, isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["init", "-y", "--provider", "compatible", "--profile", "srv"]
    argv += ["--base-url", server.url, "--model", "atrapa"]
    # Atrapa odpowiada wywołaniem narzędzia, więc tekst odpowiedzi jest pusty; liczy się brak błędu.
    assert main(argv) == 0
    assert "Połączenie działa" in capsys.readouterr().out
