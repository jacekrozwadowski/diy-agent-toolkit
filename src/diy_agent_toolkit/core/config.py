"""Konfiguracja: profile i modele (TOML) oraz klucze API (.env, zmienne środowiskowe).

Kolejność (późniejsze nadpisuje wcześniejsze):

1. wartości domyślne wbudowane w toolkit,
2. konfiguracja użytkownika: ``~/.diy/config.toml`` (katalog można zmienić zmienną ``DIY_HOME``),
3. konfiguracja projektu: ``<workspace>/.diy/config.toml``.

Klucze API nie są zapisywane w plikach TOML (N-20). Profil wskazuje tylko nazwę zmiennej
środowiskowej (``api_key_env``), a jej wartość pochodzi ze środowiska albo z plików ``.env``:
``<workspace>/.env`` i ``~/.diy/.env``. Zmienne ustawione w środowisku mają pierwszeństwo.
Na końcu (F-35, dodatek ``[keyring]``) brakujące wartości pochodzą z systemowego magazynu
haseł (moduł ``keystore``).
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.core.network import NetworkSettings, network_from_dict
from diy_agent_toolkit.core.security import SecuritySettings, security_from_config
from diy_agent_toolkit.core.usage import Price, prices_from_dict
from diy_agent_toolkit.i18n import tr

CONFIG_FILE = "config.toml"
ENV_FILE = ".env"
PROJECT_DIR = ".diy"

# Dostawcy modeli: OpenAI i serwery zgodne z jego API (langchain-openai), a od etapu 4
# także Anthropic (langchain-anthropic) i Mistral AI (langchain-mistralai, extra [mistral]).
PDF_MODES = ("auto", "model", "text")
PROVIDERS = ("openai", "openai-compatible", "anthropic", "mistral")

DEFAULT_OPENAI_MODEL = "gpt-6.2-sol"
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5-5"
DEFAULT_MISTRAL_MODEL = "mistral-medium-latest"

# Domyślna zmienna z kluczem API dla dostawców chmurowych (gdy profil nie podaje api_key_env).
DEFAULT_KEY_ENV = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "mistral": "MISTRAL_API_KEY",
}

# Gotowe ustawienia dla popularnych serwerów zgodnych z API OpenAI.
PRESETS: dict[str, dict[str, str]] = {
    "openai": {
        "provider": "openai",
        "model": DEFAULT_OPENAI_MODEL,
        "api_key_env": "OPENAI_API_KEY",
    },
    "anthropic": {
        "provider": "anthropic",
        "model": DEFAULT_ANTHROPIC_MODEL,
        "api_key_env": "ANTHROPIC_API_KEY",
    },
    "mistral": {
        "provider": "mistral",
        "model": DEFAULT_MISTRAL_MODEL,
        "api_key_env": "MISTRAL_API_KEY",
    },
    "ollama": {
        "provider": "openai-compatible",
        "base_url": "http://localhost:11434/v1",
        "model": "qwen3",
    },
    "lmstudio": {
        "provider": "openai-compatible",
        "base_url": "http://localhost:1234/v1",
        "model": "local-model",
    },
}


def diy_home() -> Path:
    """Katalog użytkownika toolkitu (domyślnie ``~/.diy``)."""
    custom = os.environ.get("DIY_HOME")
    return Path(custom).expanduser() if custom else Path.home() / PROJECT_DIR


def user_config_path() -> Path:
    return diy_home() / CONFIG_FILE


def project_config_path(workspace: Path) -> Path:
    return workspace / PROJECT_DIR / CONFIG_FILE


@dataclass(frozen=True)
class Profile:
    """Nazwany zestaw ustawień modelu."""

    name: str
    provider: str = "openai"
    model: str = DEFAULT_OPENAI_MODEL
    base_url: str | None = None
    api_key_env: str | None = None
    temperature: float | None = None
    timeout: float = 120.0
    max_retries: int = 2
    # Jak model czyta PDF-y (F-18): "model" (sam, przez read_file), "text" (tekst
    # i tabele z narzędzia read_pdf, dodatek [pdf]) albo "auto" (zależnie od dostawcy).
    pdf: str = "auto"
    # Zużycie tokenów w odpowiedziach strumieniowanych (stream_options.include_usage).
    # None = włączone dla OpenAI i serwerów zgodnych z jego API (Ollama, LM Studio, vLLM).
    stream_usage: bool | None = None
    # Weryfikacja certyfikatu HTTPS serwera modelu. ``false`` wyłącza ją tylko dla tego
    # profilu (np. firmowy LiteLLM z certyfikatem self-signed). Niebezpieczne: każdy na
    # drodze do serwera może podsłuchać klucz i rozmowę. Tylko w ~/.diy/config.toml.
    verify_ssl: bool = True

    def wants_stream_usage(self) -> bool:
        if self.stream_usage is not None:
            return self.stream_usage
        return self.provider in ("openai", "openai-compatible")

    def pdf_mode(self) -> str:
        """``"model"`` albo ``"text"``. Domyślnie PDF czytają same modele OpenAI
        i Anthropic; modele lokalne i pozostali dostawcy dostają tekst z ``read_pdf``."""
        if self.pdf in PDF_MODES[1:]:
            return self.pdf
        return "model" if self.provider in ("openai", "anthropic") else "text"

    def key_env(self) -> str | None:
        """Nazwa zmiennej z kluczem: z profilu albo domyślna dla dostawcy chmurowego."""
        return self.api_key_env or DEFAULT_KEY_ENV.get(self.provider)

    def api_key(self) -> str | None:
        """Wartość klucza ze środowiska albo ``None``, gdy profil go nie używa."""
        env = self.key_env()
        if not env:
            return None
        return os.environ.get(env) or None


DEFAULT_MAX_DEPTH = 3
DEFAULT_MAX_STEPS = 100


@dataclass(frozen=True)
class AgentLimits:
    """Sekcja [agents]: limity podagentów (F-19).

    ``max_depth`` to liczba poziomów podagentów pod agentem głównym (A → A1 → A1a to 2),
    ``max_steps`` to limit kroków grafu jednego podagenta w jednym zadaniu.
    """

    max_depth: int = DEFAULT_MAX_DEPTH
    max_steps: int = DEFAULT_MAX_STEPS


def _agent_limits(raw: Any, path: Path, base: AgentLimits) -> AgentLimits:
    if not isinstance(raw, dict):
        raise ConfigError(tr("W pliku {path} sekcja [agents] ma zły format.").format(path=path))
    unknown = set(raw) - {"max_depth", "max_steps"}
    if unknown:
        raise ConfigError(
            tr("W pliku {path}, sekcja [agents]: nieznane klucze {x}.").format(
                path=path, x=", ".join(sorted(unknown))
            ),
            hint=tr("Dozwolone: max_depth, max_steps."),
        )
    values: dict[str, int] = {}
    for key, low in (("max_depth", 0), ("max_steps", 10)):
        if key in raw:
            value = raw[key]
            if not isinstance(value, int) or isinstance(value, bool) or value < low:
                raise ConfigError(
                    tr(
                        "W pliku {path}, sekcja [agents]: {key} musi być liczbą całkowitą >= {low}."
                    ).format(path=path, key=key, low=low)
                )
            values[key] = value
    return replace(base, **values)


@dataclass(frozen=True)
class Settings:
    """Wczytana konfiguracja: profile i nazwa profilu domyślnego."""

    default_profile: str = "openai"
    profiles: Mapping[str, Profile] = field(default_factory=dict)
    network: NetworkSettings = field(default_factory=NetworkSettings)
    sources: tuple[Path, ...] = ()
    # Serwery MCP z sekcji [mcp_servers.<nazwa>] (F-12), osobno z pliku użytkownika
    # i projektu, bo serwery projektu wymagają zaufania do katalogu (N-23).
    user_mcp: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    project_mcp: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    # Sekcja [mcp_server]: ustawienia serwera ``diy mcp`` (F-60..F-67), osobno z pliku
    # użytkownika i projektu (projekt może tylko ukrywać, nie zmienia sieci).
    user_mcp_server: Mapping[str, Any] = field(default_factory=dict)
    project_mcp_server: Mapping[str, Any] = field(default_factory=dict)
    # Komendy powłoki, katalogi poza workspace i dziennik narzędzi (F-40..F-42).
    security: SecuritySettings = field(default_factory=SecuritySettings)
    # Sekcja [agents]: głębokość i kroki podagentów (F-19).
    agents: AgentLimits = field(default_factory=AgentLimits)
    # Sekcja [prices."<model>"]: ceny w USD za 1 mln tokenów (F-09, kalkulator kosztów).
    prices: Mapping[str, Price] = field(default_factory=dict)

    def profile(self, name: str | None = None) -> Profile:
        """Zwraca profil o podanej nazwie albo domyślny."""
        wanted = name or self.default_profile
        try:
            return self.profiles[wanted]
        except KeyError:
            known = ", ".join(sorted(self.profiles)) or tr("(brak)")
            raise ConfigError(
                tr("Nie ma profilu {wanted!r}. Dostępne profile: {known}.").format(
                    wanted=wanted, known=known
                ),
                hint=tr("Dodaj profil w ~/.diy/config.toml albo uruchom `diy init`."),
            ) from None


_PROFILE_KEYS = {f for f in Profile.__dataclass_fields__ if f != "name"}


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(
            tr("Błąd składni w pliku {path}: {exc}").format(path=path, exc=exc),
            hint=tr("Popraw plik albo usuń go i uruchom `diy init`."),
        ) from None


def _profile_from_dict(name: str, data: Mapping[str, Any], base: Profile | None) -> Profile:
    unknown = set(data) - _PROFILE_KEYS
    if unknown:
        raise ConfigError(
            tr("Nieznane pola w profilu {name!r}: {x}.").format(
                name=name, x=", ".join(sorted(unknown))
            ),
            hint=tr("Dozwolone pola: {x}.").format(x=", ".join(sorted(_PROFILE_KEYS))),
        )
    profile = replace(base, **data) if base else Profile(name=name, **data)
    validate_profile(profile)
    return profile


def validate_profile(profile: Profile) -> None:
    if profile.provider not in PROVIDERS:
        raise ConfigError(
            tr("Profil {name!r}: nieznany dostawca {provider!r}.").format(
                name=profile.name, provider=profile.provider
            ),
            hint=tr("W tej wersji obsługiwani są: {x}.").format(x=", ".join(PROVIDERS)),
        )
    if profile.provider == "openai-compatible" and not profile.base_url:
        raise ConfigError(
            tr("Profil {name!r}: dostawca 'openai-compatible' wymaga pola base_url.").format(
                name=profile.name
            ),
            hint=tr('Np. base_url = "http://localhost:11434/v1" dla Ollamy.'),
        )
    if not profile.model:
        raise ConfigError(
            tr("Profil {name!r}: brak nazwy modelu (pole model).").format(name=profile.name)
        )
    if profile.pdf not in PDF_MODES:
        raise ConfigError(
            tr("Profil {name!r}: nieznana wartość pdf = {pdf!r}.").format(
                name=profile.name, pdf=profile.pdf
            ),
            hint=tr("Dozwolone: {x}.").format(x=", ".join(PDF_MODES)),
        )
    if profile.stream_usage is not None and not isinstance(profile.stream_usage, bool):
        raise ConfigError(
            tr("Profil {name!r}: pole stream_usage musi mieć wartość true albo false.").format(
                name=profile.name
            )
        )
    if not isinstance(profile.verify_ssl, bool):
        raise ConfigError(
            tr("Profil {name!r}: pole verify_ssl musi mieć wartość true albo false.").format(
                name=profile.name
            )
        )


def builtin_profiles() -> dict[str, Profile]:
    return {name: Profile(name=name, **preset) for name, preset in PRESETS.items()}  # type: ignore[arg-type]


def load_env_files(workspace: Path | None = None) -> list[Path]:
    """Wczytuje ``.env`` z workspace i z ``~/.diy``, a potem brakujące klucze z magazynu
    haseł (F-35). Nie nadpisuje istniejących zmiennych. Zwraca wczytane pliki ``.env``."""
    from dotenv import load_dotenv

    from diy_agent_toolkit.core import keystore

    loaded: list[Path] = []
    candidates = []
    if workspace is not None:
        candidates.append(workspace / ENV_FILE)
    candidates.append(diy_home() / ENV_FILE)
    for path in candidates:
        if path.is_file():
            load_dotenv(path, override=False)
            loaded.append(path)
    keystore.load_into_environ()
    return loaded


def load_settings(workspace: Path | None = None) -> Settings:
    """Wczytuje konfigurację użytkownika i projektu (bez plików .env)."""
    profiles: dict[str, Profile] = builtin_profiles()
    default_profile = "openai"
    network = NetworkSettings()
    limits = AgentLimits()
    prices: dict[str, Price] = {}
    sources: list[Path] = []
    mcp: dict[str, dict[str, Mapping[str, Any]]] = {"user": {}, "project": {}}
    mcp_server: dict[str, Mapping[str, Any]] = {"user": {}, "project": {}}
    raw: dict[str, tuple[dict[str, Any], Path | None]] = {"user": ({}, None), "project": ({}, None)}

    paths = [("user", user_config_path())]
    if workspace is not None:
        paths.append(("project", project_config_path(workspace)))

    for scope, path in paths:
        if not path.is_file():
            continue
        data = _read_toml(path)
        sources.append(path)
        raw[scope] = (data, path)
        mcp[scope] = _mcp_section(data, path)
        raw_server = data.get("mcp_server", {})
        if not isinstance(raw_server, dict):
            raise ConfigError(
                tr("W pliku {path} sekcja [mcp_server] ma zły format.").format(path=path)
            )
        mcp_server[scope] = raw_server
        if "prices" in data:
            prices = prices_from_dict(data["prices"], path, prices)
        if "agents" in data:
            limits = _agent_limits(data["agents"], path, limits)
        if "default_profile" in data:
            default_profile = str(data["default_profile"])
        raw_network = data.get("network", {})
        if not isinstance(raw_network, dict):
            raise ConfigError(
                tr("W pliku {path} sekcja [network] ma zły format.").format(path=path)
            )
        if raw_network:
            network = network_from_dict(raw_network, network)
        raw_profiles = data.get("profiles", {})
        if not isinstance(raw_profiles, dict):
            raise ConfigError(
                tr("W pliku {path} sekcja [profiles] ma zły format.").format(path=path)
            )
        for name, pdata in raw_profiles.items():
            if not isinstance(pdata, dict):
                raise ConfigError(
                    tr("W pliku {path} profil {name!r} musi być tabelą TOML.").format(
                        path=path, name=name
                    )
                )
            if scope == "project" and pdata.get("verify_ssl") is False:
                # Obcy katalog nie może po cichu wyłączyć weryfikacji HTTPS (N-23).
                raise ConfigError(
                    tr(
                        "W pliku {path} profil {name!r} wyłącza weryfikację certyfikatów "
                        "(verify_ssl = false). To wolno tylko w konfiguracji użytkownika."
                    ).format(path=path, name=name),
                    hint=tr("Przenieś verify_ssl = false do profilu w ~/.diy/config.toml."),
                )
            profiles[name] = _profile_from_dict(name, pdata, profiles.get(name))

    security = security_from_config(
        raw["user"][0],
        raw["project"][0],
        user_path=raw["user"][1],
        project_path=raw["project"][1],
    )
    return Settings(
        default_profile=default_profile,
        profiles=profiles,
        network=network,
        sources=tuple(sources),
        user_mcp=mcp["user"],
        project_mcp=mcp["project"],
        user_mcp_server=mcp_server["user"],
        project_mcp_server=mcp_server["project"],
        security=security,
        agents=limits,
        prices=prices,
    )


def _mcp_section(data: Mapping[str, Any], path: Path) -> dict[str, Mapping[str, Any]]:
    raw = data.get("mcp_servers", {})
    if not isinstance(raw, dict):
        raise ConfigError(
            tr("W pliku {path} sekcja [mcp_servers] ma zły format.").format(path=path)
        )
    out: dict[str, Mapping[str, Any]] = {}
    for name, server in raw.items():
        if not isinstance(server, dict):
            raise ConfigError(
                tr("W pliku {path} serwer MCP {name!r} musi być tabelą TOML.").format(
                    path=path, name=name
                ),
                hint=tr(
                    'Np. [mcp_servers.{name}] z polem command = "..." albo url = "...".'
                ).format(name=name),
            )
        out[str(name)] = server
    return out


def project_mcp_servers(workspace: Path) -> dict[str, Mapping[str, Any]]:
    """Serwery MCP zdefiniowane tylko w konfiguracji projektu."""
    path = project_config_path(workspace)
    if not path.is_file():
        return {}
    return _mcp_section(_read_toml(path), path)


def profile_to_dict(profile: Profile) -> dict[str, Any]:
    """Pola profilu do zapisu w TOML (bez nazwy, bez wartości ``None``)."""
    defaults = Profile(name=profile.name)
    out: dict[str, Any] = {"provider": profile.provider, "model": profile.model}
    for key in sorted(_PROFILE_KEYS - {"provider", "model"}):
        value = getattr(profile, key)
        if value is not None and value != getattr(defaults, key):
            out[key] = value
    return out


def save_user_profile(profile: Profile, *, make_default: bool = True) -> Path:
    """Dopisuje lub nadpisuje profil w ``~/.diy/config.toml``, zachowując resztę pliku."""
    import tomli_w

    path = user_config_path()
    data: dict[str, Any] = _read_toml(path) if path.is_file() else {}
    if make_default:
        data["default_profile"] = profile.name
    data.setdefault("profiles", {})[profile.name] = profile_to_dict(profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tomli_w.dumps(data), encoding="utf-8")
    return path


def network_to_dict(settings: NetworkSettings) -> dict[str, Any]:
    """Pola sekcji [network] do zapisu w TOML (tylko różne od domyślnych)."""
    defaults = NetworkSettings()
    return {
        key: getattr(settings, key)
        for key in NetworkSettings.__dataclass_fields__
        if getattr(settings, key) is not None and getattr(settings, key) != getattr(defaults, key)
    }


def save_user_network(settings: NetworkSettings) -> Path:
    """Zapisuje sekcję [network] w ``~/.diy/config.toml`` (pustą usuwa), zachowując resztę."""
    import tomli_w

    path = user_config_path()
    data: dict[str, Any] = _read_toml(path) if path.is_file() else {}
    values = network_to_dict(settings)
    if values:
        data["network"] = values
    else:
        data.pop("network", None)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tomli_w.dumps(data), encoding="utf-8")
    return path


def save_env_value(key: str, value: str, path: Path | None = None) -> Path:
    """Zapisuje ``KEY=wartość`` w pliku .env (domyślnie ``~/.diy/.env``)."""
    from dotenv import set_key

    target = path or diy_home() / ENV_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.touch()
        if os.name != "nt":
            target.chmod(0o600)
    # Cudzysłowy chronią znaki specjalne w hasłach (#, spacje, =).
    set_key(str(target), key, value, quote_mode="always")
    return target


def remove_env_value(key: str, path: Path | None = None) -> bool:
    """Usuwa ``KEY`` z pliku .env (domyślnie ``~/.diy/.env``). Zwraca True, gdy był."""
    from dotenv import dotenv_values, unset_key

    target = path or diy_home() / ENV_FILE
    if not target.is_file() or key not in dotenv_values(target):
        return False
    unset_key(str(target), key, quote_mode="always")
    return True
