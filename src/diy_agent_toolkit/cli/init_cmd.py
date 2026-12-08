"""``diy init``: pierwsza konfiguracja (dostawca, model, klucz, test połączenia; F-32)."""

from __future__ import annotations

import getpass
import os
import sys
from dataclasses import replace
from enum import StrEnum
from typing import Annotated
from urllib.parse import unquote, urlsplit, urlunsplit

import typer

from diy_agent_toolkit.cli._common import guarded
from diy_agent_toolkit.core import config
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.core.network import NetworkSettings, validate_network


class Kind(StrEnum):
    openai = "openai"
    anthropic = "anthropic"
    mistral = "mistral"
    ollama = "ollama"
    lmstudio = "lmstudio"
    compatible = "compatible"


PRESET_LABELS = {
    Kind.openai: "OpenAI (chmura, wymaga klucza API)",
    Kind.anthropic: "Anthropic Claude (chmura, wymaga klucza API)",
    Kind.mistral: "Mistral AI (chmura, wymaga klucza API i paczki [mistral])",
    Kind.ollama: "Ollama (model lokalny, API zgodne z OpenAI)",
    Kind.lmstudio: "LM Studio (model lokalny, API zgodne z OpenAI)",
    Kind.compatible: "inny serwer zgodny z API OpenAI (np. vLLM)",
}


def _ask(prompt: str, default: str | None, interactive: bool) -> str:
    if not interactive:
        return default or ""
    suffix = f" [{default}]" if default else ""
    answer = input(f"{prompt}{suffix}: ").strip()
    return answer or (default or "")


def _yes_no(prompt: str, default: bool) -> bool:
    hint = "T/n" if default else "t/N"
    while True:
        answer = input(f"{prompt} [{hint}]: ").strip().lower()
        if not answer:
            return default
        if answer in ("t", "tak", "y", "yes"):
            return True
        if answer in ("n", "nie", "no"):
            return False
        print("Odpowiedz t lub n.")


def _strip_auth(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    netloc = f"{host}:{parts.port}" if parts.port else host
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _env_proxy() -> str | None:
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        if os.environ.get(name):
            return _strip_auth(os.environ[name])
    return None


def _configure_network(
    current: NetworkSettings,
    *,
    interactive: bool,
    proxy: str | None,
    no_proxy: str | None,
    proxy_user: str | None,
    proxy_password: str | None,
    system_certs: bool | None,
    ca_bundle: str | None,
) -> tuple[NetworkSettings, dict[str, str]]:
    """Zwraca nowe ustawienia [network] i wartości do zapisu w ~/.diy/.env."""
    net = current
    secrets: dict[str, str] = {}
    flags_given = any(v is not None for v in (proxy, no_proxy, proxy_user, system_certs, ca_bundle))

    if interactive and not flags_given:
        suggested = current.proxy or _env_proxy()
        if _yes_no("Czy łączysz się przez proxy firmowe?", default=bool(suggested)):
            url = _ask("Adres proxy (np. http://proxy.firma.pl:8080)", suggested, True)
            proxy = _strip_auth(url) if url else None
            no_proxy = _ask(
                "Adresy bez proxy, po przecinku (NO_PROXY)",
                current.no_proxy or os.environ.get("NO_PROXY") or None,
                True,
            )
            user_now = os.environ.get(current.proxy_user_env)
            proxy_user = _ask("Login do proxy (Enter = bez logowania)", user_now, True)
            if proxy_user:
                hint = (
                    " (Enter = zostaw obecne)" if os.environ.get(current.proxy_password_env) else ""
                )
                proxy_password = getpass.getpass(f"Hasło do proxy{hint}: ") or None
            system_certs = _yes_no(
                "Używać certyfikatów z systemu (zalecane, gdy proxy sprawdza ruch HTTPS)?",
                default=True,
            )
            ca_bundle = _ask(
                "Plik PEM z certyfikatem CA firmy (Enter = brak)", current.ca_bundle, True
            )
        else:
            proxy = "none"

    if proxy is not None:
        net = replace(net, proxy=None if proxy.lower() in ("", "none") else _strip_auth(proxy))
        if proxy and proxy.lower() != "none" and urlsplit(proxy).username and not proxy_user:
            # Login i hasło podane w adresie przenosimy do .env.
            parts = urlsplit(proxy)
            proxy_user = unquote(parts.username or "")
            proxy_password = unquote(parts.password or "")
    if no_proxy is not None:
        net = replace(net, no_proxy=no_proxy or None)
    if system_certs is not None:
        net = replace(net, system_certs=system_certs)
    if ca_bundle is not None:
        net = replace(net, ca_bundle=ca_bundle or None)
    if proxy_user:
        secrets[net.proxy_user_env] = proxy_user
        if proxy_password is not None:
            secrets[net.proxy_password_env] = proxy_password
    validate_network(net)
    return net, secrets


def _choose_provider(interactive: bool) -> Kind:
    kinds = list(PRESET_LABELS)
    if not interactive:
        return Kind.openai
    print("Wybierz dostawcę modelu:")
    for i, kind in enumerate(kinds, 1):
        print(f"  {i}. {PRESET_LABELS[kind]}")
    while True:
        answer = input("Numer [1]: ").strip() or "1"
        if answer.isdigit() and 1 <= int(answer) <= len(kinds):
            return kinds[int(answer) - 1]
        if answer in Kind.__members__:
            return Kind(answer)
        print("Podaj numer z listy.")


@guarded
def init(
    provider: Annotated[
        Kind | None, typer.Option("--provider", help="Rodzaj dostawcy.", show_default=False)
    ] = None,
    profile_name: Annotated[
        str | None, typer.Option("--profile", help="Nazwa profilu (domyślnie jak dostawca).")
    ] = None,
    model: Annotated[str | None, typer.Option("--model", help="Nazwa modelu.")] = None,
    base_url: Annotated[
        str | None,
        typer.Option(
            "--base-url",
            help="Adres serwera zgodnego z API OpenAI (albo bramki przed API dostawcy).",
        ),
    ] = None,
    api_key_env: Annotated[
        str | None,
        typer.Option(
            "--api-key-env",
            help=(
                "Nazwa zmiennej z kluczem (domyślnie OPENAI_API_KEY dla OpenAI "
                "ANTHROPIC_API_KEY dla Anthropic, MISTRAL_API_KEY dla Mistrala)."
            ),
        ),
    ] = None,
    api_key: Annotated[
        str | None,
        typer.Option(
            "--api-key",
            help="Klucz API (lepiej podać interaktywnie, żeby nie trafił do historii powłoki).",
        ),
    ] = None,
    no_test: Annotated[bool, typer.Option("--no-test", help="Pomiń test połączenia.")] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Nie pytaj, użyj wartości z opcji i domyślnych."),
    ] = False,
    proxy: Annotated[
        str | None,
        typer.Option(
            "--proxy",
            help='Adres proxy firmowego, np. http://proxy.firma.pl:8080; "none" wyłącza.',
            rich_help_panel="Sieć i proxy",
        ),
    ] = None,
    no_proxy: Annotated[
        str | None,
        typer.Option(
            "--no-proxy",
            help="Adresy bez proxy, po przecinku (localhost jest zawsze bez proxy).",
            rich_help_panel="Sieć i proxy",
        ),
    ] = None,
    proxy_user: Annotated[
        str | None,
        typer.Option(
            "--proxy-user",
            help="Login do proxy (zapis w ~/.diy/.env).",
            rich_help_panel="Sieć i proxy",
        ),
    ] = None,
    proxy_password: Annotated[
        str | None,
        typer.Option(
            "--proxy-password",
            help="Hasło do proxy (lepiej podać interaktywnie).",
            rich_help_panel="Sieć i proxy",
        ),
    ] = None,
    system_certs: Annotated[
        bool | None,
        typer.Option(
            "--system-certs/--no-system-certs",
            help="Weryfikuj HTTPS certyfikatami z systemu (np. CA firmy z magazynu Windows).",
            rich_help_panel="Sieć i proxy",
            show_default=False,
        ),
    ] = None,
    ca_bundle: Annotated[
        str | None,
        typer.Option(
            "--ca-bundle", help="Plik PEM z certyfikatem CA firmy.", rich_help_panel="Sieć i proxy"
        ),
    ] = None,
) -> int:
    """Tworzy lub uzupełnia ~/.diy/config.toml i zapisuje klucz API w ~/.diy/.env."""
    from diy_agent_toolkit.core import providers

    interactive = not yes and sys.stdin.isatty()
    kind = provider or _choose_provider(interactive)

    preset = config.PRESETS.get(kind.value, {"provider": "openai-compatible"})
    # Brak paczki dostawcy (extra) zgłaszamy od razu, zanim zapytamy o resztę.
    providers.require_package(config.Profile(name=kind.value, provider=preset["provider"]))
    name = profile_name or _ask("Nazwa profilu", kind.value, interactive)

    url = base_url or preset.get("base_url")
    if preset["provider"] == "openai-compatible" and not base_url:
        url = _ask("Adres serwera (base_url)", url, interactive)
        if not url:
            raise ConfigError("Brak adresu serwera.", hint="Podaj go opcją --base-url.")

    model_name = model or _ask("Model", preset.get("model"), interactive)

    key_env = api_key_env or preset.get("api_key_env")
    key_value = api_key
    if preset["provider"] in config.DEFAULT_KEY_ENV:
        key_env = key_env or config.DEFAULT_KEY_ENV[preset["provider"]]
        config.load_env_files()
        existing = os.environ.get(key_env)
        if not key_value and interactive:
            hint = " (Enter = zostaw obecny)" if existing else ""
            key_value = getpass.getpass(f"Klucz API ({key_env}){hint}: ").strip() or None
        if not key_value and not existing:
            raise ConfigError(
                f"Brak klucza API w zmiennej {key_env}.",
                hint="Podaj klucz interaktywnie albo opcją --api-key.",
            )
    elif key_value and not key_env:
        key_env = f"DIY_{name.upper().replace('-', '_')}_API_KEY"

    profile = config.Profile(
        name=name,
        provider=preset["provider"],
        model=model_name,
        base_url=url,
        api_key_env=key_env,
    )
    config.validate_profile(profile)

    config.load_env_files()
    current_network = config.load_settings().network
    network, secrets = _configure_network(
        current_network,
        interactive=interactive,
        proxy=proxy,
        no_proxy=no_proxy,
        proxy_user=proxy_user,
        proxy_password=proxy_password,
        system_certs=system_certs,
        ca_bundle=ca_bundle,
    )

    if key_value and key_env:
        env_path = config.save_env_value(key_env, key_value)
        os.environ[key_env] = key_value
        print(f"Klucz zapisany w {env_path}")
    for env_name, value in secrets.items():
        env_path = config.save_env_value(env_name, value)
        os.environ[env_name] = value
    if secrets:
        print(f"Login i hasło do proxy zapisane w {env_path}")

    cfg_path = config.save_user_profile(profile)
    print(f"Profil {name!r} zapisany w {cfg_path} jako domyślny.")
    if network != current_network:
        config.save_user_network(network)
        print(f"Ustawienia sieci zapisane w {cfg_path}: {network.describe()}.")

    if no_test:
        return 0
    print(f"Test połączenia z modelem {model_name}...", flush=True)
    reply = providers.check_connection(profile, network)
    print(f"Połączenie działa. Odpowiedź modelu: {reply[:60]}")
    print('Gotowe. Spróbuj: diy run "Wypisz pliki w tym katalogu"')
    return 0
