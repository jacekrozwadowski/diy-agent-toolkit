"""``diy init``: pierwsza konfiguracja (dostawca, model, klucz, test połączenia; F-32)."""

from __future__ import annotations

import getpass
import os
import sys
from enum import StrEnum
from typing import Annotated

import typer

from diy_agent_toolkit.cli._common import guarded
from diy_agent_toolkit.core import config
from diy_agent_toolkit.core.errors import ConfigError


class Kind(StrEnum):
    openai = "openai"
    ollama = "ollama"
    lmstudio = "lmstudio"
    compatible = "compatible"


PRESET_LABELS = {
    Kind.openai: "OpenAI (chmura, wymaga klucza API)",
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
        str | None, typer.Option("--base-url", help="Adres serwera zgodnego z API OpenAI.")
    ] = None,
    api_key_env: Annotated[
        str | None,
        typer.Option(
            "--api-key-env",
            help="Nazwa zmiennej z kluczem (domyślnie OPENAI_API_KEY dla OpenAI).",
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
) -> int:
    """Tworzy lub uzupełnia ~/.diy/config.toml i zapisuje klucz API w ~/.diy/.env."""
    from diy_agent_toolkit.core import providers

    interactive = not yes and sys.stdin.isatty()
    kind = provider or _choose_provider(interactive)

    preset = config.PRESETS.get(kind.value, {"provider": "openai-compatible"})
    name = profile_name or _ask("Nazwa profilu", kind.value, interactive)

    url = base_url or preset.get("base_url")
    if preset["provider"] == "openai-compatible" and not base_url:
        url = _ask("Adres serwera (base_url)", url, interactive)
        if not url:
            raise ConfigError("Brak adresu serwera.", hint="Podaj go opcją --base-url.")

    model_name = model or _ask("Model", preset.get("model"), interactive)

    key_env = api_key_env or preset.get("api_key_env")
    key_value = api_key
    if preset["provider"] == "openai":
        key_env = key_env or "OPENAI_API_KEY"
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

    if key_value and key_env:
        env_path = config.save_env_value(key_env, key_value)
        os.environ[key_env] = key_value
        print(f"Klucz zapisany w {env_path}")

    cfg_path = config.save_user_profile(profile)
    print(f"Profil {name!r} zapisany w {cfg_path} jako domyślny.")

    if no_test:
        return 0
    print(f"Test połączenia z modelem {model_name}...", flush=True)
    reply = providers.check_connection(profile)
    print(f"Połączenie działa. Odpowiedź modelu: {reply[:60]}")
    print('Gotowe. Spróbuj: diy run "Wypisz pliki w tym katalogu"')
    return 0
