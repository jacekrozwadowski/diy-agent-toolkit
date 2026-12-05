"""Wspólne fixtury. Testy nie używają sieci ani prawdziwego klucza API (N-13)."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatResult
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


def fake_model(*steps: AIMessage | str) -> FakeToolModel:
    return FakeToolModel(messages=iter(steps))


def tool_call(name: str, call_id: str = "call_1", **args: Any) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Każdy test ma własny DIY_HOME i nie widzi kluczy z komputera dewelopera."""
    home = tmp_path / "diy-home"
    monkeypatch.setenv("DIY_HOME", str(home))
    for var in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE"):
        monkeypatch.delenv(var, raising=False)
    yield home


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    return ws
