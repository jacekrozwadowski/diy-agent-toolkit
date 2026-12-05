from __future__ import annotations

import os
import tomllib
from pathlib import Path

import pytest

from diy_agent_toolkit.core import config
from diy_agent_toolkit.core.errors import ConfigError


def test_builtin_profiles_without_files(workspace: Path) -> None:
    settings = config.load_settings(workspace)
    assert settings.default_profile == "openai"
    assert set(settings.profiles) >= {"openai", "ollama", "lmstudio"}
    assert settings.profile().api_key_env == "OPENAI_API_KEY"
    assert settings.profile("ollama").base_url == "http://localhost:11434/v1"
    assert settings.sources == ()


def test_project_overrides_user(isolated_env: Path, workspace: Path) -> None:
    isolated_env.mkdir(parents=True)
    (isolated_env / "config.toml").write_text(
        'default_profile = "lokalny"\n'
        "[profiles.lokalny]\n"
        'provider = "openai-compatible"\n'
        'base_url = "http://127.0.0.1:8000/v1"\n'
        'model = "a"\n',
        encoding="utf-8",
    )
    (workspace / ".diy").mkdir()
    (workspace / ".diy" / "config.toml").write_text(
        '[profiles.lokalny]\nmodel = "b"\ntemperature = 0.2\n', encoding="utf-8"
    )
    settings = config.load_settings(workspace)
    prof = settings.profile()
    assert prof.name == "lokalny"
    assert prof.model == "b"
    assert prof.base_url == "http://127.0.0.1:8000/v1"
    assert prof.temperature == 0.2
    assert len(settings.sources) == 2


def test_unknown_profile(workspace: Path) -> None:
    with pytest.raises(ConfigError, match="Nie ma profilu 'xyz'"):
        config.load_settings(workspace).profile("xyz")


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("[profiles.a]\nprovider = 'gemini'\n", "nieznany dostawca"),
        ("[profiles.a]\nprovider = 'openai-compatible'\nmodel='m'\n", "base_url"),
        ("[profiles.a]\nkolor = 'zielony'\n", "Nieznane pola"),
        ("[profiles\n", "Błąd składni"),
        ("profiles = 3\n", "zły format"),
        ("[profiles]\na = 1\n", "tabelą TOML"),
    ],
)
def test_invalid_config(isolated_env: Path, workspace: Path, body: str, message: str) -> None:
    isolated_env.mkdir(parents=True)
    (isolated_env / "config.toml").write_text(body, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        config.load_settings(workspace)


def test_empty_model_rejected() -> None:
    with pytest.raises(ConfigError, match="brak nazwy modelu"):
        config.validate_profile(config.Profile(name="x", model=""))


def test_env_files_do_not_override_environment(
    isolated_env: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (workspace / ".env").write_text("OPENAI_API_KEY=z-projektu\nDIY_X=1\n", encoding="utf-8")
    isolated_env.mkdir(parents=True)
    (isolated_env / ".env").write_text("OPENAI_API_KEY=z-home\nDIY_Y=2\n", encoding="utf-8")
    monkeypatch.delenv("DIY_X", raising=False)
    monkeypatch.delenv("DIY_Y", raising=False)
    loaded = config.load_env_files(workspace)
    assert loaded == [workspace / ".env", isolated_env / ".env"]
    assert os.environ["OPENAI_API_KEY"] == "z-projektu"
    assert os.environ["DIY_Y"] == "2"

    monkeypatch.setenv("OPENAI_API_KEY", "ze-srodowiska")
    config.load_env_files(workspace)
    assert os.environ["OPENAI_API_KEY"] == "ze-srodowiska"


def test_save_profile_keeps_other_profiles(isolated_env: Path) -> None:
    config.save_user_profile(config.Profile(name="a", model="m1", api_key_env="K"))
    path = config.save_user_profile(
        config.Profile(name="b", provider="openai-compatible", base_url="http://x/v1", model="m2"),
        make_default=False,
    )
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["default_profile"] == "a"
    assert data["profiles"]["a"] == {"provider": "openai", "model": "m1", "api_key_env": "K"}
    assert data["profiles"]["b"]["base_url"] == "http://x/v1"
    assert "api_key" not in path.read_text(encoding="utf-8").lower().replace("api_key_env", "")


def test_save_env_value(isolated_env: Path) -> None:
    path = config.save_env_value("OPENAI_API_KEY", "sk-test")
    config.save_env_value("OPENAI_API_KEY", "sk-nowy")
    config.save_env_value("DIY_PROXY_PASSWORD", "a#b c'd=\"e")
    assert path == isolated_env / ".env"
    from dotenv import dotenv_values

    assert dotenv_values(path) == {
        "OPENAI_API_KEY": "sk-nowy",
        "DIY_PROXY_PASSWORD": "a#b c'd=\"e",
    }


def test_diy_home_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DIY_HOME")
    assert config.diy_home() == Path.home() / ".diy"
