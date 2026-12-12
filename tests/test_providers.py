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
    remote = Profile(**{**OLLAMA.__dict__, "base_url": "https://llm.firma.pl/v1"})
    err = providers.describe_provider_error(exc, remote)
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
    with pytest.raises(ProviderError, match="nie odpowiada") as info:
        providers.check_connection(profile)
    assert "docker start ollama" in (info.value.hint or "")


def test_check_connection_other_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken:
        def invoke(self, _: str) -> None:
            raise ValueError("inny błąd")

    monkeypatch.setattr(providers, "build_chat_model", lambda p, n=None: Broken())
    with pytest.raises(ValueError, match="inny błąd"):
        providers.check_connection(OLLAMA)


def test_stream_usage_for_openai_and_compatible(monkeypatch: pytest.MonkeyPatch) -> None:
    from diy_agent_toolkit.core.config import Profile
    from diy_agent_toolkit.core.providers import build_chat_model

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    cloud = build_chat_model(Profile(name="o", api_key_env="OPENAI_API_KEY"))
    local = build_chat_model(
        Profile(name="l", provider="openai-compatible", base_url="http://localhost:1/v1")
    )
    assert cloud.stream_usage is True  # type: ignore[attr-defined]
    # Ollama, LM Studio i vLLM podają zużycie w strumieniu (stream_options.include_usage).
    assert local.stream_usage is True  # type: ignore[attr-defined]
    off = build_chat_model(
        Profile(
            name="s",
            provider="openai-compatible",
            base_url="http://localhost:1/v1",
            stream_usage=False,
        )
    )
    assert not off.stream_usage  # type: ignore[attr-defined]


# --- Anthropic (etap 4) ---

ANTHROPIC = Profile(name="anthropic", provider="anthropic", model="claude-sonnet-5-5")


def test_anthropic_requires_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        providers.build_chat_model(ANTHROPIC)


def test_anthropic_model(monkeypatch: pytest.MonkeyPatch) -> None:
    from langchain_anthropic import ChatAnthropic

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    model = providers.build_chat_model(
        Profile(**{**ANTHROPIC.__dict__, "temperature": 0.2, "timeout": 30.0})
    )
    assert isinstance(model, ChatAnthropic)
    assert model.model == "claude-sonnet-5-5"
    assert model.anthropic_api_key.get_secret_value() == "sk-ant-test"
    assert model.temperature == 0.2
    assert model.default_request_timeout == 30.0
    assert model.stream_usage is True
    # Wartość z profilu modelu, nie skromna wartość awaryjna.
    assert model.max_tokens is not None and model.max_tokens > 4096


def test_anthropic_custom_key_env_and_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MOJ_KLUCZ", "sk-ant-2")
    model = providers.build_chat_model(
        Profile(
            name="a",
            provider="anthropic",
            model="claude-haiku-5-5",
            api_key_env="MOJ_KLUCZ",
            base_url="https://bramka.firma.pl/anthropic",
        )
    )
    assert model.anthropic_api_key.get_secret_value() == "sk-ant-2"  # type: ignore[attr-defined]
    assert model.anthropic_api_url == "https://bramka.firma.pl/anthropic"  # type: ignore[attr-defined]


def test_anthropic_uses_proxy_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    from diy_agent_toolkit.core.network import NetworkSettings

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    net = NetworkSettings(proxy="http://proxy.firma.pl:8080")
    model = providers.build_chat_model(ANTHROPIC, net)
    assert model.http_client is not None  # type: ignore[attr-defined]
    assert model.http_async_client is not None  # type: ignore[attr-defined]
    # Klient SDK korzysta z naszego klienta httpx (proxy, certyfikaty firmy).
    assert model._client._client is model.http_client  # type: ignore[attr-defined]


def _anthropic_response(status: int) -> httpx.Response:
    return httpx.Response(status, request=httpx.Request("POST", "https://api.anthropic.com"))


@pytest.mark.parametrize(
    ("make", "text"),
    [
        (
            lambda a: a.AuthenticationError("x", response=_anthropic_response(401), body=None),
            "klucz API",
        ),
        (
            lambda a: a.PermissionDeniedError("x", response=_anthropic_response(403), body=None),
            "odmówił",
        ),
        (
            lambda a: a.NotFoundError("x", response=_anthropic_response(404), body=None),
            "nie istnieje",
        ),
        (lambda a: a.RateLimitError("x", response=_anthropic_response(429), body=None), "limitu"),
        (
            lambda a: a.APIStatusError("x", response=_anthropic_response(529), body=None),
            "przeciążony",
        ),
        (lambda a: a.APIConnectionError(request=httpx.Request("POST", "https://x")), "połączyć"),
    ],
)
def test_describe_anthropic_error(make: object, text: str) -> None:
    import anthropic

    exc = make(anthropic)  # type: ignore[operator]
    err = providers.describe_provider_error(exc, ANTHROPIC)
    assert isinstance(err, ProviderError)
    assert text in err.message
    assert "api.anthropic.com" in err.message


def test_anthropic_error_not_matched_for_openai_profile() -> None:
    import anthropic

    exc = anthropic.AuthenticationError("x", response=_anthropic_response(401), body=None)
    assert providers.describe_provider_error(exc, OLLAMA) is None


def test_anthropic_connection_refused() -> None:
    profile = Profile(
        name="a",
        provider="anthropic",
        model="claude-sonnet-5-5",
        base_url="http://127.0.0.1:9",
        api_key_env="DIY_TEST_KEY",
        timeout=2,
        max_retries=0,
    )
    import os

    os.environ["DIY_TEST_KEY"] = "sk-ant-x"
    try:
        with pytest.raises(ProviderError, match="połączyć"):
            providers.check_connection(profile)
    finally:
        del os.environ["DIY_TEST_KEY"]


def test_builtin_anthropic_profile() -> None:
    from diy_agent_toolkit.core import config

    prof = config.builtin_profiles()["anthropic"]
    assert prof.provider == "anthropic"
    assert prof.key_env() == "ANTHROPIC_API_KEY"


def test_default_key_env_without_field(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    prof = Profile(name="x", provider="anthropic", model="m")
    assert prof.key_env() == "ANTHROPIC_API_KEY"
    assert prof.api_key() == "sk-ant"
    assert Profile(name="l", provider="openai-compatible", base_url="http://x").key_env() is None


# --- Mistral AI (etap 4) ---

MISTRAL = Profile(name="mistral", provider="mistral", model="mistral-medium-latest")


def test_mistral_requires_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    with pytest.raises(ConfigError, match="MISTRAL_API_KEY"):
        providers.build_chat_model(MISTRAL)


def test_mistral_model(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("langchain_mistralai")
    from langchain_mistralai import ChatMistralAI

    monkeypatch.setenv("MISTRAL_API_KEY", "mi-test")
    model = providers.build_chat_model(Profile(**{**MISTRAL.__dict__, "temperature": 0.3}))
    assert isinstance(model, ChatMistralAI)
    assert model.model == "mistral-medium-latest"
    assert model.mistral_api_key is not None
    assert model.mistral_api_key.get_secret_value() == "mi-test"
    assert model.endpoint == "https://api.mistral.ai/v1"
    assert model.temperature == 0.3


def test_mistral_uses_proxy_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("langchain_mistralai")
    from diy_agent_toolkit.core.network import NetworkSettings

    monkeypatch.setenv("MISTRAL_API_KEY", "mi-test")
    net = NetworkSettings(proxy="http://proxy.firma.pl:8080")
    model = providers.build_chat_model(MISTRAL, net)
    client = model.client  # type: ignore[attr-defined]
    assert str(client.base_url).rstrip("/") == "https://api.mistral.ai/v1"
    assert client.headers["Authorization"] == "Bearer mi-test"
    assert not client.trust_env  # proxy z [network], nie ze zmiennych
    assert model.async_client.headers["Authorization"] == "Bearer mi-test"  # type: ignore[attr-defined]


def test_mistral_missing_package(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a: None if name == "langchain_mistralai" else real(name, *a),
    )
    monkeypatch.setenv("MISTRAL_API_KEY", "mi-test")
    with pytest.raises(ConfigError, match="langchain-mistralai") as info:
        providers.build_chat_model(MISTRAL)
    assert "diy-agent-toolkit[mistral]" in (info.value.hint or "")


def _mistral_status(status: int) -> Exception:
    req = httpx.Request("POST", "https://api.mistral.ai/v1/chat/completions")
    resp = httpx.Response(status, request=req)
    return httpx.HTTPStatusError(
        f"Error response {status} while fetching x: boom", request=req, response=resp
    )


@pytest.mark.parametrize(
    ("status", "text"),
    [
        (401, "klucz API"),
        (402, "planu API"),
        (403, "odmówił"),
        (404, "nie istnieje"),
        (429, "limitu"),
        (503, "przeciążony"),
        (500, "500"),
    ],
)
def test_describe_mistral_status_error(status: int, text: str) -> None:
    err = providers.describe_provider_error(_mistral_status(status), MISTRAL)
    assert isinstance(err, ProviderError)
    assert text in err.message
    assert "api.mistral.ai" in err.message


def test_describe_mistral_connection_error() -> None:
    exc = httpx.ConnectError("refused", request=httpx.Request("POST", "https://x"))
    err = providers.describe_provider_error(exc, MISTRAL)
    assert isinstance(err, ProviderError)
    assert "połączyć" in err.message
    assert providers.describe_provider_error(ValueError("x"), MISTRAL) is None


def test_mistral_connection_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("langchain_mistralai")
    monkeypatch.setenv("MISTRAL_API_KEY", "mi-test")
    profile = Profile(
        name="m",
        provider="mistral",
        model="mistral-small-latest",
        base_url="http://127.0.0.1:9/v1",
        timeout=2,
        max_retries=0,
    )
    with pytest.raises(ProviderError, match="połączyć"):
        providers.check_connection(profile)


def test_mistral_402_hint_mentions_plan() -> None:
    err = providers.describe_provider_error(_mistral_status(402), MISTRAL)
    assert isinstance(err, ProviderError)
    assert "Experiment" in (err.hint or "")
