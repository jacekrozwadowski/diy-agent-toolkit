"""Adapter dostawców modeli.

Etap 1 obsługuje OpenAI oraz serwery zgodne z jego API (Ollama, LM Studio, vLLM),
wszystko przez ``langchain-openai``. Kolejny dostawca dojdzie w etapie 4.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from diy_agent_toolkit.core.config import Profile, validate_profile
from diy_agent_toolkit.core.errors import ConfigError, ProviderError
from diy_agent_toolkit.core.network import NetworkSettings, build_http_clients

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel

# Serwery lokalne zwykle nie sprawdzają klucza, ale klient OpenAI wymaga jakiejś wartości.
_PLACEHOLDER_KEY = "not-needed"


def require_api_key(profile: Profile) -> str | None:
    """Sprawdza profil i klucz API bez importu LangChain (czat sprawdza to przed startem)."""
    validate_profile(profile)
    key = profile.api_key()
    if profile.provider == "openai" and not key:
        env = profile.api_key_env or "OPENAI_API_KEY"
        raise ConfigError(
            f"Brak klucza API: zmienna {env} nie jest ustawiona.",
            hint=f"Uruchom `diy init` albo dodaj {env}=... do pliku .env.",
        )
    return key


def build_chat_model(profile: Profile, network: NetworkSettings | None = None) -> BaseChatModel:
    """Tworzy model czatu dla profilu. Nie łączy się jeszcze z serwerem.

    ``network`` to ustawienia proxy i certyfikatów z sekcji [network] (F-34).
    """
    key = require_api_key(profile)
    from langchain_openai import ChatOpenAI

    kwargs: dict[str, object] = {
        "model": profile.model,
        "api_key": key or _PLACEHOLDER_KEY,
        "timeout": profile.timeout,
        "max_retries": profile.max_retries,
    }
    if profile.base_url:
        kwargs["base_url"] = profile.base_url
    if profile.provider == "openai":
        # Zużycie tokenów także przy strumieniowaniu (licznik w czacie, F-08). LangChain
        # włącza to sam tylko bez własnego klienta HTTP, a za proxy go podajemy.
        kwargs["stream_usage"] = True
    if profile.temperature is not None:
        kwargs["temperature"] = profile.temperature
    clients = build_http_clients(network, profile.timeout) if network else None
    if clients is not None:
        kwargs["http_client"], kwargs["http_async_client"] = clients
    return ChatOpenAI(**kwargs)  # type: ignore[arg-type]


def describe_provider_error(
    exc: BaseException, profile: Profile, network: NetworkSettings | None = None
) -> ProviderError | None:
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
        return _connection_error(exc, where, network)
    if isinstance(exc, openai.APIStatusError):
        return ProviderError(f"Serwer {where} zwrócił błąd {exc.status_code}: {exc.message}")
    return None


def _root_cause(exc: BaseException) -> BaseException:
    while exc.__cause__ is not None or exc.__context__ is not None:
        nxt = exc.__cause__ or exc.__context__
        assert nxt is not None
        exc = nxt
    return exc


def _connection_error(
    exc: BaseException, where: str, network: NetworkSettings | None
) -> ProviderError:
    import ssl

    import httpx

    root = _root_cause(exc)
    via = f" ({network.describe()})" if network and network.proxy else ""
    text = str(root)
    if isinstance(root, httpx.ProxyError) or "407" in text:
        return ProviderError(
            f"Proxy odrzuciło połączenie z {where}{via}: {text}",
            hint=(
                "Sprawdź adres proxy oraz login i hasło w ~/.diy/.env "
                "(DIY_PROXY_USER, DIY_PROXY_PASSWORD) albo uruchom `diy init`."
            ),
        )
    if isinstance(root, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in text:
        return ProviderError(
            f"Nie udało się zweryfikować certyfikatu {where}{via}.",
            hint=(
                "Za proxy firmowym ustaw w sekcji [network] system_certs = true "
                "(certyfikaty z systemu) albo ca_bundle = ścieżka do pliku PEM z CA firmy."
            ),
        )
    return ProviderError(
        f"Nie udało się połączyć z {where}{via}.",
        hint=(
            "Sprawdź połączenie z siecią, ustawienia proxy (sekcja [network] lub HTTPS_PROXY) "
            "albo czy serwer lokalny (Ollama, LM Studio) działa."
        ),
    )


def check_connection(profile: Profile, network: NetworkSettings | None = None) -> str:
    """Wysyła krótkie zapytanie testowe. Zwraca odpowiedź modelu albo zgłasza ProviderError."""
    model = build_chat_model(profile, network)
    try:
        reply = model.invoke("Odpowiedz jednym słowem: OK")
    except Exception as exc:
        friendly = describe_provider_error(exc, profile, network)
        if friendly is not None:
            raise friendly from exc
        raise
    return str(reply.text).strip()
