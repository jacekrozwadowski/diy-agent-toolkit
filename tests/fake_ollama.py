"""Atrapa Ollamy: serwer HTTP zgodny z API OpenAI, odpowiadający tak jak Ollama.

Format odpowiedzi odwzorowuje ``openai/openai.go`` z repozytorium Ollamy:

- ``system_fingerprint = "fp_ollama"``, ``content = ""`` w fragmentach z narzędziami,
- wywołanie narzędzia przychodzi w strumieniu w całości, w jednym fragmencie (z ``index``),
- modele „myślące” (np. qwen3) dokładają pole ``reasoning``,
- zużycie tokenów w strumieniu tylko przy ``stream_options.include_usage``,
- nieznany model: kod 404 i ``{"error": {"type": "not_found_error", ...}}``.

Odpowiedzi modelu to scenariusz (lista kroków), więc test decyduje, co „powie” model.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar

MODEL = "qwen2.5:1.5b"


@dataclass
class Step:
    """Jedna odpowiedź modelu: tekst i/lub wywołania narzędzi."""

    content: str = ""
    tool_calls: list[tuple[str, dict[str, Any] | str]] = field(default_factory=list)
    reasoning: str = ""


def text(content: str, reasoning: str = "") -> Step:
    return Step(content=content, reasoning=reasoning)


def call(name: str, args: dict[str, Any] | str, content: str = "") -> Step:
    """Wywołanie narzędzia; ``args`` jako tekst pozwala podać zepsuty JSON."""
    return Step(content=content, tool_calls=[(name, args)])


@dataclass
class Request:
    path: str
    body: dict[str, Any]
    auth: str | None


class FakeOllama:
    """Serwer na 127.0.0.1 z losowym portem. Użycie: ``with FakeOllama(steps) as srv``."""

    def __init__(
        self,
        steps: list[Step] | None = None,
        *,
        models: tuple[str, ...] = (MODEL,),
        usage: bool = True,
    ) -> None:
        self.steps = list(steps or [text("Cześć!")])
        self.models = models
        self.usage = usage  # False = serwer bez zużycia tokenów (starsze serwery lokalne)
        self.requests: list[Request] = []
        self._answered = 0
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.path.rstrip("/") == "/v1/models":
                    data = [{"id": m, "object": "model"} for m in outer.models]
                    self._json(200, {"object": "list", "data": data})
                else:
                    self._json(404, {"error": "not found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                with outer._lock:
                    outer.requests.append(
                        Request(self.path, body, self.headers.get("Authorization"))
                    )
                if self.path != "/v1/chat/completions":
                    self._json(404, {"error": "404 page not found"})
                    return
                model = body.get("model")
                if model not in outer.models:
                    message = f'model "{model}" not found, try pulling it first'
                    self._json(404, _error("not_found_error", message))
                    return
                with outer._lock:
                    index = min(outer._answered, len(outer.steps) - 1)
                    outer._answered += 1
                step = outer.steps[index]
                if body.get("stream"):
                    include = bool((body.get("stream_options") or {}).get("include_usage"))
                    self._stream(outer._chunks(step, model, include and outer.usage))
                else:
                    self._json(200, outer._completion(step, model))

            def _json(self, status: int, payload: Any) -> None:
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _stream(self, chunks: list[dict[str, Any]]) -> None:
                data = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
                raw = (data + "data: [DONE]\n\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/v1"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    # --- cykl życia ---

    def __enter__(self) -> FakeOllama:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def chat_requests(self) -> list[Request]:
        return [r for r in self.requests if r.path == "/v1/chat/completions"]

    # --- odpowiedzi w formacie Ollamy ---

    _USAGE: ClassVar[dict[str, int]] = {
        "prompt_tokens": 120,
        "completion_tokens": 8,
        "total_tokens": 128,
    }

    def _tool_calls(self, step: Step) -> list[dict[str, Any]]:
        out = []
        for i, (name, args) in enumerate(step.tool_calls):
            arguments = args if isinstance(args, str) else json.dumps(args)
            out.append(
                {
                    "id": f"call_{self._answered}_{i}",
                    "index": i,
                    "type": "function",
                    "function": {"name": name, "arguments": arguments},
                }
            )
        return out

    def _completion(self, step: Step, model: str) -> dict[str, Any]:
        message: dict[str, Any] = {"role": "assistant", "content": step.content}
        if step.reasoning:
            message["reasoning"] = step.reasoning
        if step.tool_calls:
            message["tool_calls"] = self._tool_calls(step)
        payload: dict[str, Any] = {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 0,
            "model": model,
            "system_fingerprint": "fp_ollama",
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": "tool_calls" if step.tool_calls else "stop",
                }
            ],
        }
        if self.usage:
            payload["usage"] = dict(self._USAGE)
        return payload

    def _chunks(self, step: Step, model: str, include_usage: bool) -> list[dict[str, Any]]:
        def chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
            return {
                "id": "chatcmpl-1",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": model,
                "system_fingerprint": "fp_ollama",
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }

        chunks = []
        if step.reasoning:
            chunks.append(chunk({"role": "assistant", "content": "", "reasoning": step.reasoning}))
        # Ollama przysyła tekst kawałkami (token po tokenie), tu po słowach.
        words = step.content.split(" ") if step.content else []
        for i, word in enumerate(words):
            delta: dict[str, Any] = {"content": word if i == len(words) - 1 else word + " "}
            if i == 0 and not step.reasoning:
                delta["role"] = "assistant"
            chunks.append(chunk(delta))
        if step.tool_calls:
            chunks.append(chunk({"content": "", "tool_calls": self._tool_calls(step)}))
        chunks.append(chunk({}, "tool_calls" if step.tool_calls else "stop"))
        if include_usage:
            chunks.append({**chunk({}), "choices": [], "usage": dict(self._USAGE)})
        return chunks


def _error(kind: str, message: str) -> dict[str, Any]:
    return {"error": {"message": message, "type": kind, "param": None, "code": None}}


def closed_port_url() -> str:
    """Adres, pod którym na pewno nic nie nasłuchuje (Ollama nie działa)."""
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}/v1"
