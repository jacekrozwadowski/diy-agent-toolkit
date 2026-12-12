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
from diy_agent_toolkit.core import config, keystore
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.core.network import NetworkSettings, validate_network
from diy_agent_toolkit.i18n import tr


class Kind(StrEnum):
    openai = "openai"
    anthropic = "anthropic"
    mistral = "mistral"
    ollama = "ollama"
    lmstudio = "lmstudio"
    compatible = "compatible"


class Store(StrEnum):
    keyring = "keyring"
    env = "env"


PRESET_LABELS = {
    Kind.openai: tr("OpenAI (chmura, wymaga klucza API)"),
    Kind.anthropic: tr("Anthropic Claude (chmura, wymaga klucza API)"),
    Kind.mistral: tr("Mistral AI (chmura, wymaga klucza API i paczki [mistral])"),
    Kind.ollama: tr("Ollama (model lokalny, API zgodne z OpenAI)"),
    Kind.lmstudio: tr("LM Studio (model lokalny, API zgodne z OpenAI)"),
    Kind.compatible: tr("inny serwer zgodny z API OpenAI (np. vLLM)"),
}


def _ask(prompt: str, default: str | None, interactive: bool) -> str:
    if not interactive:
        return default or ""
    suffix = f" [{default}]" if default else ""
    answer = input(f"{prompt}{suffix}: ").strip()
    return answer or (default or "")


def _yes_no(prompt: str, default: bool) -> bool:
    hint = tr("T/n") if default else tr("t/N")
    while True:
        answer = input(f"{prompt} [{hint}]: ").strip().lower()
        if not answer:
            return default
        if answer in ("t", "tak", "y", "yes"):
            return True
        if answer in ("n", "nie", "no"):
            return False
        print(tr("Odpowiedz t lub n."))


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
        if _yes_no(tr("Czy łączysz się przez proxy firmowe?"), default=bool(suggested)):
            url = _ask(tr("Adres proxy (np. http://proxy.firma.pl:8080)"), suggested, True)
            proxy = _strip_auth(url) if url else None
            no_proxy = _ask(
                tr("Adresy bez proxy, po przecinku (NO_PROXY)"),
                current.no_proxy or os.environ.get("NO_PROXY") or None,
                True,
            )
            user_now = os.environ.get(current.proxy_user_env)
            proxy_user = _ask(tr("Login do proxy (Enter = bez logowania)"), user_now, True)
            if proxy_user:
                hint = (
                    tr(" (Enter = zostaw obecne)")
                    if os.environ.get(current.proxy_password_env)
                    else ""
                )
                proxy_password = (
                    getpass.getpass(tr("Hasło do proxy{hint}: ").format(hint=hint)) or None
                )
            system_certs = _yes_no(
                tr("Używać certyfikatów z systemu (zalecane, gdy proxy sprawdza ruch HTTPS)?"),
                default=True,
            )
            ca_bundle = _ask(
                tr("Plik PEM z certyfikatem CA firmy (Enter = brak)"), current.ca_bundle, True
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
    print(tr("Wybierz dostawcę modelu:"))
    for i, kind in enumerate(kinds, 1):
        print(f"  {i}. {PRESET_LABELS[kind]}")
    while True:
        answer = input("Numer [1]: ").strip() or "1"
        if answer.isdigit() and 1 <= int(answer) <= len(kinds):
            return kinds[int(answer) - 1]
        if answer in Kind.__members__:
            return Kind(answer)
        print(tr("Podaj numer z listy."))


def _key_location(name: str) -> str | None:
    """Gdzie jest teraz klucz: magazyn haseł, ~/.diy/.env albo gdzie indziej (None)."""
    from dotenv import dotenv_values

    if keystore.was_loaded(name):
        return keystore.KEYRING
    env_path = config.diy_home() / config.ENV_FILE
    if env_path.is_file() and name in dotenv_values(env_path):
        return keystore.ENV
    return None


def _choose_store(store: Store | None, interactive: bool, current: str | None = None) -> str:
    """Gdzie zapisać klucz i hasło do proxy (F-35): magazyn haseł albo ~/.diy/.env.

    ``current`` to obecne miejsce pozostawionego klucza: wtedy Enter niczego nie zmienia."""
    state = keystore.status()
    if store is not None:
        if store == Store.keyring and not state.available:
            raise ConfigError(
                tr("Nie można zapisać w magazynie haseł: {detail}.").format(detail=state.detail),
                hint=keystore.INSTALL_HINT
                if not state.installed
                else tr("Użyj --store env (zapis w ~/.diy/.env)."),
            )
        return store.value
    if not state.available or not interactive:
        # Bez pytań (skrypty, --yes) zostaje plik .env, jak w wersji 1.0.
        return keystore.ENV
    env_path = config.diy_home() / config.ENV_FILE
    now = {keystore.KEYRING: "1", keystore.ENV: "2"}.get(current or "", "")
    mark = {"1": "", "2": ""} | ({now: tr(" (teraz)")} if now else {})
    print(tr("Gdzie trzymać klucz?") if current else tr("Gdzie zapisać klucz?"))
    print(
        tr("  1. systemowy magazyn haseł: {detail}{mark}").format(
            detail=state.detail, mark=mark["1"]
        )
    )
    print(
        tr("  2. plik {env_path} (działa też z crona i Harmonogramu zadań){mark}").format(
            env_path=env_path, mark=mark["2"]
        )
    )
    default = now or "1"
    while True:
        answer = input(tr("Numer [{default}]: ").format(default=default)).strip() or default
        if answer in ("1", "keyring"):
            return keystore.KEYRING
        if answer in ("2", "env"):
            return keystore.ENV
        print(tr("Podaj 1 albo 2."))


@guarded
def init(
    provider: Annotated[
        Kind | None, typer.Option("--provider", help=tr("Rodzaj dostawcy."), show_default=False)
    ] = None,
    profile_name: Annotated[
        str | None, typer.Option("--profile", help=tr("Nazwa profilu (domyślnie jak dostawca)."))
    ] = None,
    model: Annotated[str | None, typer.Option("--model", help=tr("Nazwa modelu."))] = None,
    base_url: Annotated[
        str | None,
        typer.Option(
            "--base-url",
            help=tr("Adres serwera zgodnego z API OpenAI (albo bramki przed API dostawcy)."),
        ),
    ] = None,
    api_key_env: Annotated[
        str | None,
        typer.Option(
            "--api-key-env",
            help=(
                tr(
                    "Nazwa zmiennej z kluczem (domyślnie OPENAI_API_KEY dla OpenAI "
                    "ANTHROPIC_API_KEY dla Anthropic, MISTRAL_API_KEY dla Mistrala)."
                )
            ),
        ),
    ] = None,
    api_key: Annotated[
        str | None,
        typer.Option(
            "--api-key",
            help=tr("Klucz API (lepiej podać interaktywnie, żeby nie trafił do historii powłoki)."),
        ),
    ] = None,
    store: Annotated[
        Store | None,
        typer.Option(
            "--store",
            help=(
                tr(
                    "Gdzie zapisać klucz i hasło do proxy: keyring (systemowy magazyn "
                    "haseł, dodatek \\[keyring]) albo env (~/.diy/.env). Bez opcji "
                    "kreator pyta; z --yes zapisuje w .env."
                )
            ),
            show_default=False,
        ),
    ] = None,
    no_test: Annotated[bool, typer.Option("--no-test", help=tr("Pomiń test połączenia."))] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help=tr("Nie pytaj, użyj wartości z opcji i domyślnych.")),
    ] = False,
    proxy: Annotated[
        str | None,
        typer.Option(
            "--proxy",
            help=tr('Adres proxy firmowego, np. http://proxy.firma.pl:8080; "none" wyłącza.'),
            rich_help_panel=tr("Sieć i proxy"),
        ),
    ] = None,
    no_proxy: Annotated[
        str | None,
        typer.Option(
            "--no-proxy",
            help=tr("Adresy bez proxy, po przecinku (localhost jest zawsze bez proxy)."),
            rich_help_panel=tr("Sieć i proxy"),
        ),
    ] = None,
    proxy_user: Annotated[
        str | None,
        typer.Option(
            "--proxy-user",
            help=tr("Login do proxy (zapis tam, gdzie klucz: --store)."),
            rich_help_panel=tr("Sieć i proxy"),
        ),
    ] = None,
    proxy_password: Annotated[
        str | None,
        typer.Option(
            "--proxy-password",
            help=tr("Hasło do proxy (lepiej podać interaktywnie)."),
            rich_help_panel=tr("Sieć i proxy"),
        ),
    ] = None,
    system_certs: Annotated[
        bool | None,
        typer.Option(
            "--system-certs/--no-system-certs",
            help=tr("Weryfikuj HTTPS certyfikatami z systemu (np. CA firmy z magazynu Windows)."),
            rich_help_panel=tr("Sieć i proxy"),
            show_default=False,
        ),
    ] = None,
    ca_bundle: Annotated[
        str | None,
        typer.Option(
            "--ca-bundle",
            help=tr("Plik PEM z certyfikatem CA firmy."),
            rich_help_panel=tr("Sieć i proxy"),
        ),
    ] = None,
) -> int:
    """Tworzy lub uzupełnia ~/.diy/config.toml i zapisuje klucz API w ~/.diy/.env
    albo w systemowym magazynie haseł."""
    from diy_agent_toolkit.core import providers

    interactive = not yes and sys.stdin.isatty()
    kind = provider or _choose_provider(interactive)

    preset = config.PRESETS.get(kind.value, {"provider": "openai-compatible"})
    # Brak paczki dostawcy (extra) zgłaszamy od razu, zanim zapytamy o resztę.
    providers.require_package(config.Profile(name=kind.value, provider=preset["provider"]))
    name = profile_name or _ask(tr("Nazwa profilu"), kind.value, interactive)

    url = base_url or preset.get("base_url")
    if preset["provider"] == "openai-compatible" and not base_url:
        url = _ask(tr("Adres serwera (base_url)"), url, interactive)
        if not url:
            raise ConfigError(tr("Brak adresu serwera."), hint=tr("Podaj go opcją --base-url."))

    model_name = model or _ask(tr("Model"), preset.get("model"), interactive)

    key_env = api_key_env or preset.get("api_key_env")
    key_value = api_key
    if preset["provider"] in config.DEFAULT_KEY_ENV:
        key_env = key_env or config.DEFAULT_KEY_ENV[preset["provider"]]
        config.load_env_files()
        existing = os.environ.get(key_env)
        if not key_value and interactive:
            hint = tr(" (Enter = zostaw obecny)") if existing else ""
            key_value = (
                getpass.getpass(
                    tr("Klucz API ({key_env}){hint}: ").format(key_env=key_env, hint=hint)
                ).strip()
                or None
            )
        if not key_value and not existing:
            raise ConfigError(
                tr("Brak klucza API w zmiennej {key_env}.").format(key_env=key_env),
                hint=tr("Podaj klucz interaktywnie albo opcją --api-key."),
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

    if (key_value and key_env) or secrets:
        where_to = _choose_store(store, interactive)
        if key_value and key_env:
            where = keystore.store_secret(key_env, key_value, where_to)
            print(tr("Klucz zapisany w {where}").format(where=where))
        for env_name, value in secrets.items():
            where = keystore.store_secret(env_name, value, where_to)
        if secrets:
            print(tr("Login i hasło do proxy zapisane w {where}").format(where=where))
    elif key_env and os.environ.get(key_env):
        # Pozostawiony klucz: kreator pyta, gdzie go trzymać (Enter = bez zmian), a
        # `--store` przenosi go bez pytania.
        current = _key_location(key_env)
        ask = interactive and current is not None and keystore.status().available
        if store is not None or ask:
            target = _choose_store(store, interactive, current)
            if target != current:
                where = keystore.store_secret(key_env, os.environ[key_env], target)
                print(
                    tr("Klucz {key_env} przeniesiony do: {where}").format(
                        key_env=key_env, where=where
                    )
                )

    cfg_path = config.save_user_profile(profile)
    print(
        tr("Profil {name!r} zapisany w {cfg_path} jako domyślny.").format(
            name=name, cfg_path=cfg_path
        )
    )
    if network != current_network:
        config.save_user_network(network)
        print(
            tr("Ustawienia sieci zapisane w {cfg_path}: {describe}.").format(
                cfg_path=cfg_path, describe=network.describe()
            )
        )

    if no_test:
        return 0
    print(tr("Test połączenia z modelem {model_name}...").format(model_name=model_name), flush=True)
    reply = providers.check_connection(profile, network)
    print(tr("Połączenie działa. Odpowiedź modelu: {reply}").format(reply=reply[:60]))
    print(tr('Gotowe. Spróbuj: diy run "Wypisz pliki w tym katalogu"'))
    return 0
