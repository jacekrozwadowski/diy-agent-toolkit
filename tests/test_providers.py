from __future__ import annotations

import httpx
import openai
import pytest
from langchain_openai import ChatOpenAI

from diy_agent_toolkit.core import providers
from diy_agent_toolkit.core.config import Profile
from diy_agent_toolkit.core.errors import ConfigError, ProviderError

OPENAI = Profile(name="openai", api_key_env="OPENAI_API_KEY")
OLLAMA = Profile(
    name="ollama", provider="openai-compatible", base_url="http://localhost:11434/v1", model="qwen3"
)


def test_openai_requires_key() -> None:
    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        providers.build_chat_model(OPENAI)


def test_openai_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    model = providers.build_chat_model(OPENAI)
    assert isinstance(model, ChatOpenAI)
    assert model.model_name == OPENAI.model
    assert model.openai_api_key is not None
    assert model.openai_api_key.get_secret_value() == "sk-test"


def test_compatible_server_without_key() -> None:
    model = providers.build_chat_model(Profile(**{**OLLAMA.__dict__, "temperature": 0.1}))
    assert isinstance(model, ChatOpenAI)
    assert model.openai_api_base == "http://localhost:11434/v1"
    assert model.temperature == 0.1


def _response(status: int) -> httpx.Response:
    return httpx.Response(status, request=httpx.Request("POST", "http://x"))


@pytest.mark.parametrize(
    ("exc", "text"),
    [
        (openai.AuthenticationError("x", response=_response(401), body=None), "klucz API"),
        (openai.NotFoundError("x", response=_response(404), body=None), "nie istnieje"),
        (openai.RateLimitError("x", response=_response(429), body=None), "limitu"),
        (openai.APIConnectionError(request=httpx.Request("POST", "http://x")), "połączyć"),
        (openai.InternalServerError("boom", response=_response(500), body=None), "500"),
    ],
)
def test_describe_provider_error(exc: Exception, text: str) -> None:
    err = providers.describe_provider_error(exc, OLLAMA)
    assert isinstance(err, ProviderError)
    assert text in err.message


def test_describe_other_error() -> None:
    assert providers.describe_provider_error(ValueError("x"), OLLAMA) is None


def test_check_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    from conftest import fake_model

    monkeypatch.setattr(providers, "build_chat_model", lambda p, n=None: fake_model("OK"))
    assert providers.check_connection(OLLAMA) == "OK"


def test_check_connection_unreachable() -> None:
    # Port 9 (discard) na localhost: połączenie odrzucone, bez wychodzenia do sieci.
    profile = Profile(
        name="x",
        provider="openai-compatible",
        base_url="http://127.0.0.1:9/v1",
        model="m",
        timeout=2,
        max_retries=0,
    )
    with pytest.raises(ProviderError, match="połączyć"):
        providers.check_connection(profile)


def test_check_connection_other_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken:
        def invoke(self, _: str) -> None:
            raise ValueError("inny błąd")

    monkeypatch.setattr(providers, "build_chat_model", lambda p, n=None: Broken())
    with pytest.raises(ValueError, match="inny błąd"):
        providers.check_connection(OLLAMA)


def test_openai_streams_usage_but_compatible_does_not(monkeypatch: pytest.MonkeyPatch) -> None:
    from diy_agent_toolkit.core.config import Profile
    from diy_agent_toolkit.core.providers import build_chat_model

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    cloud = build_chat_model(Profile(name="o", api_key_env="OPENAI_API_KEY"))
    local = build_chat_model(
        Profile(name="l", provider="openai-compatible", base_url="http://localhost:1/v1")
    )
    assert cloud.stream_usage is True  # type: ignore[attr-defined]
    assert not local.stream_usage  # type: ignore[attr-defined]
