"""Adapter dostawców modeli.

- ``openai`` i ``openai-compatible``: OpenAI oraz serwery zgodne z jego API (Ollama,
  LM Studio, vLLM) przez ``langchain-openai`` (etap 1),
- ``anthropic``: modele Claude przez ``langchain-anthropic`` (etap 4),
- ``mistral``: modele Mistral AI przez ``langchain-mistralai`` (etap 4, extra ``[mistral]``).

Proxy firmowe i certyfikaty (F-34) działają tak samo u wszystkich: dostają klientów HTTP
z tymi samymi ustawieniami z :func:`build_http_clients`. Pole profilu ``verify_ssl = false``
wyłącza weryfikację certyfikatu serwera tylko dla tego profilu (F-37).
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from diy_agent_toolkit.core.config import DEFAULT_KEY_ENV, Profile, validate_profile
from diy_agent_toolkit.core.errors import ConfigError, ProviderError
from diy_agent_toolkit.core.network import ALWAYS_DIRECT, NetworkSettings, build_http_clients
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel

# Serwery lokalne zwykle nie sprawdzają klucza, ale klient OpenAI wymaga jakiejś wartości.
_PLACEHOLDER_KEY = "not-needed"


# Dostawcy z paczką w extras: nazwa modułu i extra do instalacji.
OPTIONAL_PACKAGES = {"mistral": ("langchain_mistralai", "mistral")}


def require_package(profile: Profile) -> None:
    """Sprawdza, czy paczka dostawcy jest zainstalowana (bez importu)."""
    import importlib.util

    if profile.provider not in OPTIONAL_PACKAGES:
        return
    module, extra = OPTIONAL_PACKAGES[profile.provider]
    if importlib.util.find_spec(module) is None:
        raise ConfigError(
            tr("Dostawca {provider!r} wymaga dodatkowej paczki {replace}.").format(
                provider=profile.provider, replace=module.replace("_", "-")
            ),
            hint=tr('Zainstaluj: pip install "diy-agent-toolkit[{extra}]"').format(extra=extra),
        )


def require_api_key(profile: Profile) -> str | None:
    """Sprawdza profil, paczkę i klucz API bez importu LangChain (czat sprawdza to przed
    startem)."""
    validate_profile(profile)
    require_package(profile)
    key = profile.api_key()
    if profile.provider in DEFAULT_KEY_ENV and not key:
        from diy_agent_toolkit.core import keystore

        env = profile.key_env() or ""
        raise ConfigError(
            tr("Brak klucza API: zmienna {env} nie jest ustawiona.").format(env=env),
            hint=tr(
                "Uruchom `diy init`, `diy keys set {env}` albo dodaj {env}=... do pliku .env."
            ).format(env=env)
            + keystore.missing_hint(env),
        )
    return key


def insecure_note(profile: Profile) -> str | None:
    """Ostrzeżenie dla profilu z wyłączoną weryfikacją certyfikatów (F-37) albo ``None``."""
    if profile.verify_ssl:
        return None
    where = profile.base_url or _DEFAULT_HOSTS.get(profile.provider, "api.openai.com")
    return tr(
        "UWAGA: profil {name} nie sprawdza certyfikatu HTTPS serwera {where} "
        "(verify_ssl = false). Klucz API i rozmowę może podsłuchać każdy na drodze do serwera."
    ).format(name=profile.name, where=where)


def _stderr_warning(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


# Gdzie trafia ostrzeżenie o profilu bez weryfikacji certyfikatów. Pełnoekranowy czat
# ustawia własną funkcję (stderr psułby ekran); None wycisza ostrzeżenia.
insecure_warning_sink: Callable[[str], None] | None = _stderr_warning
_warned: set[str] = set()


def warn_insecure(profile: Profile) -> None:
    """Ostrzega raz na proces o każdym profilu z ``verify_ssl = false``."""
    note = insecure_note(profile)
    if note is None or profile.name in _warned:
        return
    _warned.add(profile.name)
    if insecure_warning_sink is not None:
        insecure_warning_sink(note)


def mark_warned(name: str) -> None:
    """Profil, o którym użytkownik już wie (np. z ekranu startowego czatu)."""
    _warned.add(name)


def _clients(
    profile: Profile, network: NetworkSettings | None, lib: Any = None, **extra: Any
) -> tuple[Any, Any] | None:
    """Klienci HTTP z ustawieniami [network] i weryfikacją certyfikatu z profilu."""
    return build_http_clients(
        network or NetworkSettings(), profile.timeout, lib, verify=profile.verify_ssl, **extra
    )


def build_chat_model(
    profile: Profile, network: NetworkSettings | None = None, *, track_usage: bool = True
) -> BaseChatModel:
    """Tworzy model czatu dla profilu. Nie łączy się jeszcze z serwerem.

    ``network`` to ustawienia proxy i certyfikatów z sekcji [network] (F-34). Model zapisuje
    zużycie tokenów do kalkulatora kosztów (F-09), chyba że ``track_usage=False``.
    """
    model = _build_model(profile, network)
    warn_insecure(profile)
    if track_usage:
        from diy_agent_toolkit.core import usage

        usage.track(model, profile.name, profile.model)
    return model


def _build_model(profile: Profile, network: NetworkSettings | None) -> BaseChatModel:
    key = require_api_key(profile)
    if profile.provider == "anthropic":
        return _anthropic_model(profile, key, network)
    if profile.provider == "mistral":
        return _mistral_model(profile, key, network)
    clients = _clients(profile, network)
    from langchain_openai import ChatOpenAI

    kwargs: dict[str, object] = {
        "model": profile.model,
        "api_key": key or _PLACEHOLDER_KEY,
        "timeout": profile.timeout,
        "max_retries": profile.max_retries,
    }
    if profile.base_url:
        kwargs["base_url"] = profile.base_url
    if profile.wants_stream_usage():
        # Zużycie tokenów także przy strumieniowaniu (licznik w czacie, F-08, i /cost,
        # F-09). LangChain włącza to sam tylko dla OpenAI bez własnego klienta HTTP.
        # Ollama, LM Studio, vLLM i llama.cpp obsługują stream_options.include_usage;
        # serwer, który go odrzuca, wyłącza się polem profilu stream_usage = false.
        kwargs["stream_usage"] = True
    if profile.temperature is not None:
        kwargs["temperature"] = profile.temperature
    if clients is not None:
        kwargs["http_client"], kwargs["http_async_client"] = clients
    return ChatOpenAI(**kwargs)  # type: ignore[arg-type]


def _http_lib_of(client_class: type) -> Any:
    """Moduł httpx albo httpx2, na którym zbudowano klienta HTTP danego SDK."""
    import importlib

    for cls in client_class.__mro__:
        top = cls.__module__.partition(".")[0]
        if top in ("httpx", "httpx2"):
            return importlib.import_module(top)
    import httpx

    return httpx


def _anthropic_model(
    profile: Profile, key: str | None, network: NetworkSettings | None
) -> BaseChatModel:
    """Model Claude. Zużycie tokenów przy strumieniowaniu ChatAnthropic podaje sam (F-08)."""
    import anthropic
    from langchain_anthropic import ChatAnthropic

    # SDK Anthropic 2.x przyjmuje tylko klientów httpx2, starsze tylko httpx.
    lib = _http_lib_of(anthropic.DefaultHttpxClient)
    clients = _clients(profile, network, lib)

    kwargs: dict[str, object] = {
        "model": profile.model,
        "api_key": key,
        "timeout": profile.timeout,
        "max_retries": profile.max_retries,
    }
    if profile.base_url:
        # Np. bramka firmowa przed API Anthropic.
        kwargs["base_url"] = profile.base_url
    if profile.temperature is not None:
        kwargs["temperature"] = profile.temperature
    if clients is not None:
        kwargs["http_client"], kwargs["http_async_client"] = clients
    return ChatAnthropic(**kwargs)  # type: ignore[arg-type]


MISTRAL_URL = "https://api.mistral.ai/v1"


def _mistral_model(
    profile: Profile, key: str | None, network: NetworkSettings | None
) -> BaseChatModel:
    """Model Mistral AI. Paczka jest opcjonalna (extra ``[mistral]``)."""
    from langchain_mistralai import ChatMistralAI  # require_package sprawdził instalację

    url = profile.base_url or MISTRAL_URL
    kwargs: dict[str, object] = {
        "model": profile.model,
        "api_key": key,
        "base_url": url,
        "timeout": int(profile.timeout),
        "max_retries": profile.max_retries,
    }
    if profile.temperature is not None:
        kwargs["temperature"] = profile.temperature
    # ChatMistralAI woła API przez podanych klientów httpx z adresem i kluczem
    # w nagłówkach, więc przekazujemy je razem z ustawieniami proxy i certyfikatów.
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {key}",
    }
    clients = _clients(profile, network, base_url=url, headers=headers)
    if clients is not None:
        kwargs["client"], kwargs["async_client"] = clients
    return ChatMistralAI(**kwargs)  # type: ignore[arg-type]


_DEFAULT_HOSTS = {
    "anthropic": "api.anthropic.com",
    "mistral": "api.mistral.ai",
}


def is_local(profile: Profile) -> bool:
    """Czy profil wskazuje serwer modelu na tym komputerze (Ollama, LM Studio)."""
    from urllib.parse import urlsplit

    if profile.provider != "openai-compatible" or not profile.base_url:
        return False
    host = (urlsplit(profile.base_url).hostname or "").lower()
    return host in ALWAYS_DIRECT or host.startswith("127.")


def _api_where(profile: Profile) -> str:
    if profile.base_url:
        return profile.base_url
    return _DEFAULT_HOSTS.get(profile.provider, "api.openai.com")


def _sdk_errors(profile: Profile) -> Any:
    """Moduł SDK dostawcy z klasami błędów (openai i anthropic mają te same nazwy)."""
    try:
        if profile.provider == "anthropic":
            import anthropic

            return anthropic
        import openai

        return openai
    except ImportError:  # pragma: no cover
        return None


def describe_provider_error(
    exc: BaseException, profile: Profile, network: NetworkSettings | None = None
) -> ProviderError | None:
    """Zamienia błąd dostawcy (OpenAI, Anthropic, Mistral) na czytelny komunikat.

    ``None``, gdy błąd jest inny.
    """
    where = _api_where(profile)
    if profile.provider == "mistral":
        return _describe_http_error(exc, profile, where, network)
    sdk = _sdk_errors(profile)
    if sdk is None:  # pragma: no cover
        return None

    if isinstance(exc, sdk.APIConnectionError):
        return _connection_error(exc, where, network, local=is_local(profile))
    if isinstance(exc, sdk.APIStatusError):
        friendly = _status_message(exc.status_code, profile, where)
        return friendly or ProviderError(
            tr("Serwer {where} zwrócił błąd {status_code}: {message}").format(
                where=where, status_code=exc.status_code, message=exc.message
            )
        )
    return None


_BILLING_HINTS = {
    "mistral": (
        tr(
            "Wybierz plan w console.mistral.ai (Admin → Billing). Do prób jest "
            "bezpłatny plan Experiment; klucz zacznie działać kilka minut po "
            "jego włączeniu."
        )
    ),
    "anthropic": tr("Doładuj środki w console.anthropic.com (Settings → Billing)."),
    "openai": tr("Doładuj środki w platform.openai.com (Settings → Billing)."),
}


def _status_message(status: int, profile: Profile, where: str) -> ProviderError | None:
    if status == 401:
        return ProviderError(
            tr("Serwer {where} odrzucił klucz API (profil {name!r}).").format(
                where=where, name=profile.name
            ),
            hint=tr("Sprawdź klucz w ~/.diy/.env albo uruchom ponownie `diy init`."),
        )
    if status == 402:
        return ProviderError(
            tr("Konto u dostawcy ({where}) nie ma aktywnego planu API ani środków.").format(
                where=where
            ),
            hint=_BILLING_HINTS.get(
                profile.provider, tr("Włącz płatności lub plan API w konsoli dostawcy.")
            ),
        )
    if status == 403:
        return ProviderError(
            tr("Serwer {where} odmówił dostępu do modelu {model!r}.").format(
                where=where, model=profile.model
            ),
            hint=tr("Sprawdź uprawnienia klucza API i dostęp do tego modelu na koncie."),
        )
    if status == 404 and is_local(profile):
        return ProviderError(
            tr("Serwer lokalny {where} nie ma modelu {model!r}.").format(
                model=profile.model, where=where
            ),
            hint=tr(
                "Pobierz go: `ollama pull {model}` (Ollama w Dockerze: "
                "`docker exec ollama ollama pull {model}`), w LM Studio wczytaj model. "
                "Pobrane modele pokazuje `ollama list`."
            ).format(model=profile.model),
        )
    if status == 404:
        return ProviderError(
            tr("Model {model!r} nie istnieje na serwerze {where}.").format(
                model=profile.model, where=where
            ),
            hint=tr("Popraw pole model w profilu albo użyj opcji --model."),
        )
    if status == 429:
        return ProviderError(
            tr("Serwer {where} zgłasza przekroczenie limitu lub brak środków.").format(where=where),
            hint=tr("Odczekaj chwilę albo sprawdź limity i saldo konta."),
        )
    if status in (502, 503, 529):
        return ProviderError(
            tr("Serwer {where} jest chwilowo przeciążony (błąd {status}).").format(
                where=where, status=status
            ),
            hint=tr("Spróbuj ponownie za chwilę."),
        )
    return None


def _describe_http_error(
    exc: BaseException, profile: Profile, where: str, network: NetworkSettings | None
) -> ProviderError | None:
    """Błędy dostawców wołanych wprost przez httpx (Mistral)."""
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        friendly = _status_message(status, profile, where)
        if friendly is not None:
            return friendly
        detail = str(exc).split(": ", 2)[-1][:300]
        return ProviderError(
            tr("Serwer {where} zwrócił błąd {status}: {detail}").format(
                where=where, status=status, detail=detail
            )
        )
    if isinstance(exc, httpx.TransportError):
        return _connection_error(exc, where, network, local=is_local(profile))
    return None


def _root_cause(exc: BaseException) -> BaseException:
    while exc.__cause__ is not None or exc.__context__ is not None:
        nxt = exc.__cause__ or exc.__context__
        assert nxt is not None
        exc = nxt
    return exc


def _connection_error(
    exc: BaseException, where: str, network: NetworkSettings | None, *, local: bool = False
) -> ProviderError:
    import ssl

    import httpx

    root = _root_cause(exc)
    via = f" ({network.describe()})" if network and network.proxy else ""
    text = str(root)
    if isinstance(root, httpx.ProxyError) or "407" in text:
        return ProviderError(
            tr("Proxy odrzuciło połączenie z {where}{via}: {text}").format(
                where=where, via=via, text=text
            ),
            hint=(
                tr(
                    "Sprawdź adres proxy oraz login i hasło w ~/.diy/.env "
                    "(DIY_PROXY_USER, DIY_PROXY_PASSWORD) albo uruchom `diy init`."
                )
            ),
        )
    if isinstance(root, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in text:
        return ProviderError(
            tr("Nie udało się zweryfikować certyfikatu {where}{via}.").format(where=where, via=via),
            hint=(
                tr(
                    "Za proxy firmowym ustaw w sekcji [network] system_certs = true "
                    "(certyfikaty z systemu) albo ca_bundle = ścieżka do pliku PEM z "
                    "CA firmy. Ostatecznie (np. serwer z certyfikatem self-signed) "
                    "verify_ssl = false w profilu wyłącza weryfikację tylko dla niego."
                )
            ),
        )
    if local:
        return ProviderError(
            tr("Serwer modelu lokalnego {where} nie odpowiada.").format(where=where),
            hint=tr(
                "Uruchom Ollamę (`ollama serve`, w Dockerze `docker start ollama`) albo "
                "serwer w LM Studio i sprawdź port w base_url profilu."
            ),
        )
    return ProviderError(
        tr("Nie udało się połączyć z {where}{via}.").format(where=where, via=via),
        hint=(
            tr(
                "Sprawdź połączenie z siecią, ustawienia proxy (sekcja [network] "
                "lub HTTPS_PROXY) albo czy serwer lokalny (Ollama, LM Studio) "
                "działa."
            )
        ),
    )


def check_connection(profile: Profile, network: NetworkSettings | None = None) -> str:
    """Wysyła krótkie zapytanie testowe. Zwraca odpowiedź modelu albo zgłasza ProviderError."""
    model = build_chat_model(profile, network)
    try:
        reply = model.invoke(tr("Odpowiedz jednym słowem: OK"))
    except Exception as exc:
        friendly = describe_provider_error(exc, profile, network)
        if friendly is not None:
            raise friendly from exc
        raise
    return str(reply.text).strip()
