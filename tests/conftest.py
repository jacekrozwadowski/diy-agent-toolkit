"""Wspólne fixtury. Testy nie używają sieci ani prawdziwego klucza API (N-13)."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from pydantic import Field


class FakeToolModel(GenericFakeChatModel):
    """Atrapa modelu: zwraca kolejne przygotowane wiadomości, także z wywołaniami narzędzi.

    W ``prompts`` zapamiętuje wiadomości, które dostał (do sprawdzania promptu systemowego).
    """

    prompts: list[list[BaseMessage]] = Field(default_factory=list)

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> FakeToolModel:
        return self

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        self.prompts.append(list(messages))
        return super()._generate(messages, *args, **kwargs)

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        """Strumień jak u prawdziwego dostawcy: tekst słowo po słowie, wywołania narzędzi
        i użycie tokenów w ostatnim fragmencie (czat używa trybu strumieniowego)."""
        self.prompts.append(list(messages))
        message = next(self.messages)
        if isinstance(message, str):
            message = AIMessage(content=message)
        text = str(message.content)
        words = text.split(" ") if text else [""]
        chunks = [AIMessageChunk(content=word + " ", id=message.id) for word in words[:-1]]
        chunks.append(
            AIMessageChunk(
                content=words[-1],
                id=message.id,
                tool_call_chunks=[
                    {
                        "name": call["name"],
                        "args": json.dumps(call["args"]),
                        "id": call["id"],
                        "index": index,
                    }
                    for index, call in enumerate(message.tool_calls)
                ],
                usage_metadata=message.usage_metadata,
                chunk_position="last",
            )
        )
        for chunk in chunks:
            generation = ChatGenerationChunk(message=chunk)
            if run_manager is not None:
                run_manager.on_llm_new_token(str(chunk.content), chunk=generation)
            yield generation


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def plain(text: str) -> str:
    """Usuwa kody ANSI. Typer/Rich wymusza kolory, gdy jest GITHUB_ACTIONS lub FORCE_COLOR,
    i sprawdza to przy imporcie, więc samo ustawienie zmiennych w teście nie wystarcza."""
    return _ANSI.sub("", text)


def fake_model(*steps: AIMessage | str) -> FakeToolModel:
    return FakeToolModel(messages=iter(steps))


def tool_call(name: str, call_id: str = "call_1", **args: Any) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Każdy test ma własny DIY_HOME i nie widzi kluczy z komputera dewelopera."""
    home = tmp_path / "diy-home"
    monkeypatch.setenv("DIY_HOME", str(home))
    # Szeroki terminal, żeby Rich nie łamał tekstu pomocy w ramkach (CI ma np. 80 kolumn).
    monkeypatch.setenv("COLUMNS", "200")
    for var in (
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_API_BASE",
        "ANTHROPIC_API_KEY",
        "MISTRAL_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    # Proxy i certyfikaty z komputera dewelopera lub CI nie mogą wpływać na testy.
    for var in list(os.environ):
        if var.lower().endswith("_proxy") or var in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
            monkeypatch.delenv(var, raising=False)
    for var in ("DIY_PROXY_USER", "DIY_PROXY_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    yield home
    # Połączenia kalkulatora kosztów (F-09) do pliku z tymczasowego DIY_HOME.
    from diy_agent_toolkit.core import usage

    usage.close_shared_stores()
    usage.set_source("")


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    return ws
