"""Sieć: proxy firmowe (z loginem i hasłem), NO_PROXY i certyfikaty CA (F-34).

Ustawienia są w sekcji ``[network]`` pliku ``config.toml``. Login i hasło do proxy nie
trafiają do TOML (N-20): pochodzą ze zmiennych środowiskowych lub plików ``.env``
(domyślnie ``DIY_PROXY_USER`` i ``DIY_PROXY_PASSWORD``).

Gdy ``[network]`` nie podaje proxy, działa zwykłe zachowanie httpx: zmienne
``HTTPS_PROXY``, ``HTTP_PROXY``, ``NO_PROXY`` (oraz ustawienia systemowe Windows i macOS).
"""

from __future__ import annotations

import ipaddress
import os
import ssl
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

DEFAULT_USER_ENV = "DIY_PROXY_USER"
DEFAULT_PASSWORD_ENV = "DIY_PROXY_PASSWORD"

# Serwery lokalne (Ollama, LM Studio) nigdy nie idą przez proxy firmowe.
ALWAYS_DIRECT = ("localhost", "127.0.0.1", "::1")


@dataclass(frozen=True)
class NetworkSettings:
    """Sekcja ``[network]`` z config.toml."""

    proxy: str | None = None
    no_proxy: str | None = None
    proxy_user_env: str = DEFAULT_USER_ENV
    proxy_password_env: str = DEFAULT_PASSWORD_ENV
    ca_bundle: str | None = None
    system_certs: bool = False

    @property
    def is_default(self) -> bool:
        return self == NetworkSettings()

    def proxy_auth(self) -> tuple[str, str] | None:
        user = os.environ.get(self.proxy_user_env)
        if not user:
            return None
        return user, os.environ.get(self.proxy_password_env, "")

    def describe(self) -> str:
        """Krótki opis do komunikatów, bez hasła."""
        if not self.proxy:
            return tr("bez proxy z konfiguracji")
        auth = self.proxy_auth()
        who = tr(" jako {auth}").format(auth=auth[0]) if auth else ""
        return tr("przez proxy {proxy}{who}").format(proxy=self.proxy, who=who)


NETWORK_KEYS = set(NetworkSettings.__dataclass_fields__)


def network_from_dict(data: dict[str, Any], base: NetworkSettings | None = None) -> NetworkSettings:
    unknown = set(data) - NETWORK_KEYS
    if unknown:
        raise ConfigError(
            tr("Nieznane pola w sekcji [network]: {x}.").format(x=", ".join(sorted(unknown))),
            hint=tr("Dozwolone pola: {x}.").format(x=", ".join(sorted(NETWORK_KEYS))),
        )
    merged = {**(base.__dict__ if base else {}), **data}
    settings = NetworkSettings(**merged)
    validate_network(settings)
    return settings


def validate_network(settings: NetworkSettings) -> None:
    if settings.proxy:
        parts = urlsplit(settings.proxy)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ConfigError(
                tr("Zły adres proxy: {mask_url}.").format(mask_url=mask_url(settings.proxy)),
                hint=tr('Podaj pełny adres, np. proxy = "http://proxy.firma.pl:8080".'),
            )
        if parts.username or parts.password:
            raise ConfigError(
                tr("Adres proxy w config.toml nie może zawierać loginu ani hasła."),
                hint=(
                    tr(
                        "Usuń je z adresu i zapisz w ~/.diy/.env jako {proxy_user_env}=... "
                        "i {proxy_password_env}=... (albo uruchom `diy init`)."
                    ).format(
                        proxy_user_env=settings.proxy_user_env,
                        proxy_password_env=settings.proxy_password_env,
                    )
                ),
            )
    if settings.ca_bundle and not Path(settings.ca_bundle).expanduser().is_file():
        raise ConfigError(
            tr("Nie ma pliku z certyfikatami CA: {ca_bundle}.").format(
                ca_bundle=settings.ca_bundle
            ),
            hint=tr("Popraw ścieżkę ca_bundle w sekcji [network] albo ją usuń."),
        )


def mask_url(url: str) -> str:
    """Ukrywa hasło w adresie URL (``http://jan:***@proxy:8080``)."""
    parts = urlsplit(url)
    if parts.password is None:
        return url
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    netloc = f"{parts.username}:***@{host}" if parts.username else f"***@{host}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def no_proxy_patterns(no_proxy: str | None) -> dict[str, None]:
    """Zamienia listę NO_PROXY na wzorce httpx (te same zasady co curl i httpx)."""
    hosts = [*ALWAYS_DIRECT, *(h.strip() for h in (no_proxy or "").split(","))]
    patterns: dict[str, None] = {}
    for host in hosts:
        if not host:
            continue
        if host == "*":
            return {"all://": None}
        if "://" in host:
            patterns[host] = None
            continue
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None:
            patterns[f"all://[{host}]" if ip.version == 6 else f"all://{host}"] = None
        elif host.lower() == "localhost":
            patterns["all://localhost"] = None
        else:
            # ".firma.pl" pomija subdomeny, "firma.pl" także samą domenę.
            patterns[f"all://*{host}"] = None
    return patterns


def build_ssl_context(settings: NetworkSettings) -> ssl.SSLContext | None:
    """Kontekst TLS z magazynem systemowym i/lub własnym plikiem CA. ``None`` = domyślny."""
    if not settings.system_certs and not settings.ca_bundle:
        return None
    if settings.system_certs:
        import truststore

        ctx: ssl.SSLContext = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        if settings.ca_bundle:
            ctx.load_verify_locations(cafile=str(Path(settings.ca_bundle).expanduser()))
        return ctx
    assert settings.ca_bundle is not None
    return ssl.create_default_context(cafile=str(Path(settings.ca_bundle).expanduser()))


def _client_kwargs(
    settings: NetworkSettings, timeout: float, lib: Any = None, *, verify: bool = True
) -> dict[str, Any]:
    if lib is None:
        import httpx as lib
    httpx = lib
    kwargs: dict[str, Any] = {"timeout": httpx.Timeout(timeout, connect=min(timeout, 30.0))}
    if not verify:
        # Pole profilu verify_ssl = false: bez sprawdzania certyfikatu i nazwy serwera.
        kwargs["verify"] = False
    else:
        ctx = build_ssl_context(settings)
        if ctx is not None:
            kwargs["verify"] = ctx
    if settings.proxy:
        kwargs["proxy"] = httpx.Proxy(settings.proxy, auth=settings.proxy_auth())
        kwargs["mounts"] = no_proxy_patterns(settings.no_proxy)
        # Jawna konfiguracja ma pierwszeństwo przed zmiennymi HTTPS_PROXY itp.
        kwargs["trust_env"] = False
    return kwargs


def build_http_clients(
    settings: NetworkSettings,
    timeout: float,
    lib: Any = None,
    *,
    verify: bool = True,
    **extra: Any,
) -> tuple[Any, Any] | None:
    """Klienci HTTP dla modelu. ``None``, gdy wystarczają ustawienia domyślne.

    ``lib`` to moduł klienta: ``httpx`` (domyślnie, langchain-openai) albo ``httpx2``
    (nowsze SDK Anthropic przyjmują tylko jego klientów). Oba mają to samo API.
    ``extra`` trafia do konstruktora klienta (np. ``base_url`` i nagłówki dla Mistrala).
    ``verify=False`` wyłącza weryfikację certyfikatu serwera (pole profilu ``verify_ssl``).
    """
    if settings.is_default and verify:
        return None
    if lib is None:
        import httpx as lib

    kwargs = {**_client_kwargs(settings, timeout, lib, verify=verify), **extra}
    return lib.Client(**kwargs), lib.AsyncClient(**kwargs)
