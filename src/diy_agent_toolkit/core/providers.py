"""Adapter dostawców modeli.

Etap 1 obsługuje OpenAI oraz serwery zgodne z jego API (Ollama, LM Studio, vLLM),
wszystko przez ``langchain-openai``. Kolejny dostawca dojdzie w etapie 4.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from diy_agent_toolkit.core.config import Profile, validate_profile
from diy_agent_toolkit.core.errors import ConfigError, ProviderError

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel

# Serwery lokalne zwykle nie sprawdzają klucza, ale klient OpenAI wymaga jakiejś wartości.
_PLACEHOLDER_KEY = "not-needed"


def build_chat_model(profile: Profile) -> BaseChatModel:
    """Tworzy model czatu dla profilu. Nie łączy się jeszcze z serwerem."""
    validate_profile(profile)
    from langchain_openai import ChatOpenAI

    key = profile.api_key()
    if profile.provider == "openai" and not key:
        env = profile.api_key_env or "OPENAI_API_KEY"
        raise ConfigError(
            f"Brak klucza API: zmienna {env} nie jest ustawiona.",
            hint=f"Uruchom `diy init` albo dodaj {env}=... do pliku .env.",
        )

    kwargs: dict[str, object] = {
        "model": profile.model,
        "api_key": key or _PLACEHOLDER_KEY,
        "timeout": profile.timeout,
        "max_retries": profile.max_retries,
    }
    if profile.base_url:
        kwargs["base_url"] = profile.base_url
    if profile.temperature is not None:
        kwargs["temperature"] = profile.temperature
    return ChatOpenAI(**kwargs)  # type: ignore[arg-type]


def describe_provider_error(exc: BaseException, profile: Profile) -> ProviderError | None:
    """Zamienia błąd klienta OpenAI na czytelny komunikat. ``None``, gdy błąd jest inny."""
    try:
        import openai
    except ImportError:  # pragma: no cover
        return None

    where = profile.base_url or "api.openai.com"
    if isinstance(exc, openai.AuthenticationError):
        return ProviderError(
            f"Serwer {where} odrzucił klucz API (profil {profile.name!r}).",
            hint="Sprawdź klucz w ~/.diy/.env albo uruchom ponownie `diy init`.",
        )
    if isinstance(exc, openai.NotFoundError):
        return ProviderError(
            f"Model {profile.model!r} nie istnieje na serwerze {where}.",
            hint="Popraw pole model w profilu albo użyj opcji --model.",
        )
    if isinstance(exc, openai.RateLimitError):
        return ProviderError(
            f"Serwer {where} zgłasza przekroczenie limitu lub brak środków.",
            hint="Odczekaj chwilę albo sprawdź limity i saldo konta.",
        )
    if isinstance(exc, openai.APIConnectionError):
        return ProviderError(
            f"Nie udało się połączyć z {where}.",
            hint="Sprawdź połączenie z siecią albo czy serwer lokalny (Ollama, LM Studio) działa.",
        )
    if isinstance(exc, openai.APIStatusError):
        return ProviderError(f"Serwer {where} zwrócił błąd {exc.status_code}: {exc.message}")
    return None


def check_connection(profile: Profile) -> str:
    """Wysyła krótkie zapytanie testowe. Zwraca odpowiedź modelu albo zgłasza ProviderError."""
    model = build_chat_model(profile)
    try:
        reply = model.invoke("Odpowiedz jednym słowem: OK")
    except Exception as exc:
        friendly = describe_provider_error(exc, profile)
        if friendly is not None:
            raise friendly from exc
        raise
    return str(reply.text).strip()
