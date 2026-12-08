from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest
from dotenv import dotenv_values

from conftest import fake_model
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import providers
from diy_agent_toolkit.core.config import Profile


def _config(home: Path) -> dict[str, Any]:
    return tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))


@pytest.fixture
def tested(monkeypatch: pytest.MonkeyPatch) -> list[Profile]:
    seen: list[Profile] = []

    def build(profile: Profile, network: object = None) -> Any:
        seen.append(profile)
        return fake_model("OK")

    monkeypatch.setattr(providers, "build_chat_model", build)
    return seen


def test_init_openai_non_interactive(
    isolated_env: Path, tested: list[Profile], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["init", "-y", "--provider", "openai", "--api-key", "sk-test"]) == 0
    cfg = _config(isolated_env)
    assert cfg["default_profile"] == "openai"
    assert cfg["profiles"]["openai"]["api_key_env"] == "OPENAI_API_KEY"
    assert "sk-test" not in (isolated_env / "config.toml").read_text(encoding="utf-8")
    assert dotenv_values(isolated_env / ".env")["OPENAI_API_KEY"] == "sk-test"
    assert tested[0].api_key() == "sk-test"
    out = capsys.readouterr().out
    assert "Połączenie działa" in out
    assert "sk-test" not in out


def test_init_ollama_no_test(isolated_env: Path, tested: list[Profile]) -> None:
    code = main(["init", "-y", "--provider", "ollama", "--model", "llama3.2", "--no-test"])
    assert code == 0
    prof = _config(isolated_env)["profiles"]["ollama"]
    assert prof == {
        "provider": "openai-compatible",
        "model": "llama3.2",
        "base_url": "http://localhost:11434/v1",
    }
    assert tested == []


def test_init_compatible_with_key(isolated_env: Path, tested: list[Profile]) -> None:
    argv = [
        "init",
        "-y",
        "--provider",
        "compatible",
        "--profile",
        "vllm",
        "--base-url",
        "http://gpu:8000/v1",
        "--model",
        "m",
        "--api-key",
        "abc",
    ]
    assert main(argv) == 0
    prof = _config(isolated_env)["profiles"]["vllm"]
    assert prof["api_key_env"] == "DIY_VLLM_API_KEY"
    assert dotenv_values(isolated_env / ".env")["DIY_VLLM_API_KEY"] == "abc"


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["init", "-y", "--provider", "openai"], "Brak klucza API"),
        (["init", "-y", "--provider", "compatible", "--model", "m"], "Brak adresu serwera"),
    ],
)
def test_init_errors(
    isolated_env: Path, capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    assert main(argv) == 2
    assert message in capsys.readouterr().err


def test_init_interactive(
    isolated_env: Path, tested: list[Profile], monkeypatch: pytest.MonkeyPatch
) -> None:
    # zły numer, potem Ollama; domyślna nazwa i adres; model; bez proxy
    answers = iter(["9", "4", "", "", "gemma3", "n"])
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert main(["init"]) == 0
    prof = _config(isolated_env)["profiles"]["ollama"]
    assert prof["model"] == "gemma3"
    assert tested[0].base_url == "http://localhost:11434/v1"


def test_init_interactive_openai_keeps_existing_key(
    isolated_env: Path, tested: list[Profile], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-juz-jest")
    answers = iter(["openai", "", "", ""])
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "")
    assert main(["init"]) == 0
    assert not (isolated_env / ".env").exists()
    assert tested[0].api_key() == "sk-juz-jest"


def test_init_anthropic_non_interactive(
    isolated_env: Path, tested: list[Profile], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["init", "-y", "--provider", "anthropic", "--api-key", "sk-ant-test"]) == 0
    cfg = _config(isolated_env)
    assert cfg["default_profile"] == "anthropic"
    assert cfg["profiles"]["anthropic"] == {
        "provider": "anthropic",
        "model": "claude-sonnet-5-5",
        "api_key_env": "ANTHROPIC_API_KEY",
    }
    assert dotenv_values(isolated_env / ".env")["ANTHROPIC_API_KEY"] == "sk-ant-test"
    assert tested[0].provider == "anthropic"
    assert tested[0].api_key() == "sk-ant-test"
    assert "sk-ant-test" not in capsys.readouterr().out


def test_init_anthropic_requires_key(
    isolated_env: Path,
    tested: list[Profile],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main(["init", "-y", "--provider", "anthropic"]) == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_init_interactive_anthropic_by_number(
    isolated_env: Path, tested: list[Profile], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 2 = Anthropic; domyślna nazwa; model claude-haiku-5-5; bez proxy
    answers = iter(["2", "", "claude-haiku-5-5", "n"])
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "sk-ant-x")
    assert main(["init"]) == 0
    prof = _config(isolated_env)["profiles"]["anthropic"]
    assert prof["model"] == "claude-haiku-5-5"
    assert tested[0].api_key() == "sk-ant-x"


def test_init_mistral_non_interactive(isolated_env: Path, tested: list[Profile]) -> None:
    pytest.importorskip("langchain_mistralai")
    assert main(["init", "-y", "--provider", "mistral", "--api-key", "mi-test"]) == 0
    cfg = _config(isolated_env)
    assert cfg["default_profile"] == "mistral"
    assert cfg["profiles"]["mistral"] == {
        "provider": "mistral",
        "model": "mistral-medium-latest",
        "api_key_env": "MISTRAL_API_KEY",
    }
    assert dotenv_values(isolated_env / ".env")["MISTRAL_API_KEY"] == "mi-test"


def test_init_mistral_without_package(
    isolated_env: Path,
    tested: list[Profile],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import importlib.util

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a: None if name == "langchain_mistralai" else real(name, *a),
    )
    assert main(["init", "-y", "--provider", "mistral", "--api-key", "mi-test"]) == 2
    assert "diy-agent-toolkit[mistral]" in capsys.readouterr().err
    assert not (isolated_env / "config.toml").exists()
