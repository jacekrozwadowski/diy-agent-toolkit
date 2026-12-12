"""Klucze w systemowym magazynie haseł (F-35, dodatek [keyring]).

Testy używają magazynu w pamięci (fixtura memory_keyring); bez niej magazyn jest
"niedostępny", więc prawdziwy Menedżer poświadczeń / Pęk kluczy nigdy nie jest używany.
"""

from __future__ import annotations

import io
import json
import os
import tomllib
from pathlib import Path
from typing import Any

import pytest
from dotenv import dotenv_values

from conftest import MemoryKeyring, fake_model, plain
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import config, doctor, keystore, providers
from diy_agent_toolkit.core.config import Profile
from diy_agent_toolkit.core.errors import ConfigError

SERVICE = keystore.SERVICE


def _forget(*names: str) -> None:
    """Jak nowy proces: zmienne z poprzedniego wczytania znikają ze środowiska."""
    for name in names:
        os.environ.pop(name, None)
    keystore._loaded.clear()


@pytest.fixture
def tested(monkeypatch: pytest.MonkeyPatch) -> list[Profile]:
    seen: list[Profile] = []

    def build(profile: Profile, network: object = None) -> Any:
        seen.append(profile)
        return fake_model("OK")

    monkeypatch.setattr(providers, "build_chat_model", build)
    return seen


def test_unavailable_by_default(isolated_env: Path) -> None:
    state = keystore.status()
    assert state.installed and not state.available
    assert keystore.default_store() == keystore.ENV
    with pytest.raises(ConfigError):
        keystore.set_value("OPENAI_API_KEY", "x")
    assert keystore.names() == []


def test_store_and_load(
    isolated_env: Path, memory_keyring: MemoryKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "")
    assert keystore.status().available
    assert keystore.default_store() == keystore.KEYRING
    where = keystore.store_secret("OPENAI_API_KEY", "sk-z-magazynu", keystore.KEYRING)
    assert "magazynie haseł" in where
    assert memory_keyring.data[(SERVICE, "OPENAI_API_KEY")] == "sk-z-magazynu"
    # Spis zawiera tylko nazwy, nigdy wartości.
    index = (isolated_env / keystore.INDEX_FILE).read_text(encoding="utf-8")
    assert "OPENAI_API_KEY" in index and "sk-z-magazynu" not in index
    assert not (isolated_env / ".env").exists()

    _forget("OPENAI_API_KEY")
    config.load_env_files()
    assert os.environ["OPENAI_API_KEY"] == "sk-z-magazynu"
    assert keystore.was_loaded("OPENAI_API_KEY")
    assert Profile(name="openai").api_key() == "sk-z-magazynu"


def test_order_env_then_dotenv_then_keyring(
    isolated_env: Path, workspace: Path, memory_keyring: MemoryKeyring
) -> None:
    keystore.set_value("OPENAI_API_KEY", "z-magazynu")
    keystore.set_value("ANTHROPIC_API_KEY", "z-magazynu")
    keystore.set_value("MISTRAL_API_KEY", "z-magazynu")
    (workspace / ".env").write_text("ANTHROPIC_API_KEY=z-pliku\n", encoding="utf-8")
    os.environ["MISTRAL_API_KEY"] = "ze-srodowiska"
    try:
        config.load_env_files(workspace)
        assert os.environ["OPENAI_API_KEY"] == "z-magazynu"
        assert os.environ["ANTHROPIC_API_KEY"] == "z-pliku"
        assert os.environ["MISTRAL_API_KEY"] == "ze-srodowiska"
        assert keystore.was_loaded("OPENAI_API_KEY")
        assert not keystore.was_loaded("ANTHROPIC_API_KEY")
    finally:
        _forget("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "MISTRAL_API_KEY")


def test_store_in_env_removes_keyring_copy(
    isolated_env: Path, memory_keyring: MemoryKeyring
) -> None:
    keystore.store_secret("DIY_PROXY_PASSWORD", "stare", keystore.KEYRING)
    keystore.store_secret("DIY_PROXY_PASSWORD", "nowe #haslo", keystore.ENV)
    assert dotenv_values(isolated_env / ".env")["DIY_PROXY_PASSWORD"] == "nowe #haslo"
    assert memory_keyring.data == {}
    assert keystore.names() == []
    # I odwrotnie: zapis w magazynie usuwa wpis z ~/.diy/.env.
    keystore.store_secret("DIY_PROXY_PASSWORD", "w-magazynie", keystore.KEYRING)
    assert "DIY_PROXY_PASSWORD" not in dotenv_values(isolated_env / ".env")
    _forget("DIY_PROXY_PASSWORD")


def test_disabled_and_failing_keyring(
    isolated_env: Path, memory_keyring: MemoryKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    keystore.set_value("ANTHROPIC_API_KEY", "sk-ant")
    monkeypatch.setenv(keystore.DISABLE_ENV, "0")
    config.load_env_files()
    assert "ANTHROPIC_API_KEY" not in os.environ
    assert "DIY_KEYRING=0" in (keystore.problem() or "")

    monkeypatch.delenv(keystore.DISABLE_ENV)
    memory_keyring.fail = True
    config.load_env_files()
    assert "ANTHROPIC_API_KEY" not in os.environ
    assert "zablokowany" in (keystore.problem() or "")
    with pytest.raises(ConfigError) as exc:
        providers.require_api_key(Profile(name="a", provider="anthropic"))
    assert "diy keys move ANTHROPIC_API_KEY --to env" in (exc.value.hint or "")


def test_init_store_keyring(
    isolated_env: Path,
    memory_keyring: MemoryKeyring,
    tested: list[Profile],
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = ["init", "-y", "--provider", "anthropic", "--api-key", "sk-ant-x", "--store", "keyring"]
    assert main([*args, "--proxy", "http://proxy:8080", "--proxy-user", "jan"]) == 0
    assert memory_keyring.data[(SERVICE, "ANTHROPIC_API_KEY")] == "sk-ant-x"
    assert memory_keyring.data[(SERVICE, "DIY_PROXY_USER")] == "jan"
    assert not (isolated_env / ".env").exists()
    assert tested[0].api_key() == "sk-ant-x"
    out = capsys.readouterr().out
    assert "Klucz zapisany w magazynie haseł" in out and "sk-ant-x" not in out
    cfg = tomllib.loads((isolated_env / "config.toml").read_text(encoding="utf-8"))
    assert "sk-ant-x" not in json.dumps(cfg)
    _forget("ANTHROPIC_API_KEY", "DIY_PROXY_USER")


def test_init_without_store_keeps_env(
    isolated_env: Path, memory_keyring: MemoryKeyring, tested: list[Profile]
) -> None:
    # Bez pytań (--yes) zostaje .env, jak w 1.0, nawet gdy magazyn działa.
    assert main(["init", "-y", "--provider", "openai", "--api-key", "sk-test"]) == 0
    assert dotenv_values(isolated_env / ".env")["OPENAI_API_KEY"] == "sk-test"
    assert memory_keyring.data == {}
    _forget("OPENAI_API_KEY")


def test_init_store_keyring_unavailable(
    isolated_env: Path, tested: list[Profile], capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["init", "-y", "--provider", "openai", "--api-key", "sk-test", "--store", "keyring"]
    assert main(args) == 2
    err = capsys.readouterr().err
    assert "magazynie haseł" in err and "--store env" in err
    assert not (isolated_env / ".env").exists()


def test_init_interactive_asks_store(
    isolated_env: Path,
    memory_keyring: MemoryKeyring,
    tested: list[Profile],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from diy_agent_toolkit.cli import init_cmd

    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    answers = iter(["", "", "n", "1"])  # profil, model, bez proxy, magazyn haseł
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(init_cmd.getpass, "getpass", lambda prompt="": "sk-interaktywny")
    monkeypatch.setattr(init_cmd, "_choose_provider", lambda interactive: init_cmd.Kind.openai)
    assert main(["init", "--no-test"]) == 0
    assert memory_keyring.data[(SERVICE, "OPENAI_API_KEY")] == "sk-interaktywny"
    _forget("OPENAI_API_KEY")


def test_cli_keys_set_list_move_delete(
    isolated_env: Path,
    workspace: Path,
    memory_keyring: MemoryKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (isolated_env / "config.toml").parent.mkdir(parents=True, exist_ok=True)
    (isolated_env / "config.toml").write_text('default_profile = "openai"\n', encoding="utf-8")
    monkeypatch.setattr("sys.stdin", io.StringIO("sk-proj-1234567890abcd\n"))
    assert main(["keys", "set", "OPENAI_API_KEY"]) == 0
    assert memory_keyring.data[(SERVICE, "OPENAI_API_KEY")] == "sk-proj-1234567890abcd"
    capsys.readouterr()
    _forget("OPENAI_API_KEY")

    assert main(["keys"]) == 0
    out = plain(capsys.readouterr().out)
    assert "OPENAI_API_KEY = sk-…abcd  (magazyn haseł) · profil openai" in out
    assert "1234567890" not in out

    _forget("OPENAI_API_KEY")
    assert main(["keys", "move", "OPENAI_API_KEY", "--to", "env"]) == 0
    assert dotenv_values(isolated_env / ".env")["OPENAI_API_KEY"] == "sk-proj-1234567890abcd"
    assert memory_keyring.data == {}
    assert main(["keys", "move", "OPENAI_API_KEY", "--to", "keyring"]) == 0
    assert "OPENAI_API_KEY" not in dotenv_values(isolated_env / ".env")
    assert keystore.names() == ["OPENAI_API_KEY"]

    _forget("OPENAI_API_KEY")
    capsys.readouterr()
    assert main(["keys", "list", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["keyring"]["available"] is True
    assert data["keys"][0]["name"] == "OPENAI_API_KEY"
    assert "1234567890" not in json.dumps(data)

    assert main(["keys", "delete", "OPENAI_API_KEY", "-y"]) == 0
    assert memory_keyring.data == {} and keystore.names() == []
    assert main(["keys", "delete", "OPENAI_API_KEY", "-y"]) == 1
    _forget("OPENAI_API_KEY")


def test_cli_keys_bad_name_and_unavailable(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["keys", "set", "ZŁA NAZWA"]) == 2
    monkeypatch.setattr("sys.stdin", io.StringIO("wartosc\n"))
    assert main(["keys", "set", "X_KEY", "--store", "keyring"]) == 2
    monkeypatch.setattr("sys.stdin", io.StringIO("wartosc\n"))
    # Bez działającego magazynu domyślnie zapis trafia do .env.
    assert main(["keys", "set", "X_KEY"]) == 0
    assert dotenv_values(isolated_env / ".env")["X_KEY"] == "wartosc"
    _forget("X_KEY")


def test_doctor_shows_keyring_source(
    isolated_env: Path, workspace: Path, memory_keyring: MemoryKeyring
) -> None:
    (isolated_env / "config.toml").parent.mkdir(parents=True, exist_ok=True)
    (isolated_env / "config.toml").write_text(
        'default_profile = "openai"\n[network]\nproxy = "http://proxy:8080"\n', encoding="utf-8"
    )
    keystore.set_value("OPENAI_API_KEY", "sk-tajny-1234567890wxyz")
    keystore.set_value("DIY_PROXY_USER", "jan")
    keystore.set_value("DIY_PROXY_PASSWORD", "haslo-tajne")
    try:
        report = doctor.run(workspace, offline=True)
        checks = {(c.section, c.name): c for c in report.checks}
        key = checks[("Profil openai", "Klucz API")]
        assert key.status == "ok" and "(magazyn haseł)" in key.detail
        assert checks[("Sieć", "Hasło do proxy")].detail == "DIY_PROXY_PASSWORD (magazyn haseł)"
        store = checks[("Konfiguracja", "Magazyn haseł")]
        assert store.status == "ok" and "OPENAI_API_KEY" in store.detail
        dump = json.dumps(report.as_dict())
        assert "tajny" not in dump and "haslo-tajne" not in dump
    finally:
        _forget("OPENAI_API_KEY", "DIY_PROXY_USER", "DIY_PROXY_PASSWORD")


def test_doctor_keyring_names_but_unavailable(isolated_env: Path, workspace: Path) -> None:
    isolated_env.mkdir(parents=True, exist_ok=True)
    (isolated_env / keystore.INDEX_FILE).write_text(
        json.dumps({"names": ["OPENAI_API_KEY"]}), encoding="utf-8"
    )
    report = doctor.run(workspace, offline=True)
    checks = {(c.section, c.name): c for c in report.checks}
    assert checks[("Konfiguracja", "Magazyn haseł")].status == "error"
    assert "diy keys move" in checks[("Profil openai", "Klucz API")].hint


def test_without_keyring_package(
    isolated_env: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(keystore, "installed", lambda: False)
    state = keystore.status()
    assert not state.installed and not state.available
    assert keystore.default_store() == keystore.ENV
    # Spis bez biblioteki: odczyt nie przerywa pracy, doctor podpowiada instalację.
    isolated_env.mkdir(parents=True, exist_ok=True)
    (isolated_env / keystore.INDEX_FILE).write_text(
        json.dumps({"names": ["OPENAI_API_KEY"]}), encoding="utf-8"
    )
    config.load_env_files()
    assert "keyring" in (keystore.problem() or "")
    report = doctor.run(workspace, offline=True)
    store = {(c.section, c.name): c for c in report.checks}[("Konfiguracja", "Magazyn haseł")]
    assert store.status == "error" and "[keyring]" in store.hint
    assert keystore.delete("OPENAI_API_KEY") is True
    assert keystore.names() == []


@pytest.mark.parametrize(("answer", "in_keyring"), [("1", True), ("", False)])
def test_init_interactive_moves_kept_key(
    isolated_env: Path,
    memory_keyring: MemoryKeyring,
    tested: list[Profile],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: str,
    in_keyring: bool,
) -> None:
    from diy_agent_toolkit.cli import init_cmd

    isolated_env.mkdir(parents=True, exist_ok=True)
    (isolated_env / ".env").write_text("ANTHROPIC_API_KEY=sk-ant-stary\n", encoding="utf-8")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    answers = iter(["", "", "n", answer])  # profil, model, bez proxy, miejsce klucza
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(init_cmd.getpass, "getpass", lambda prompt="": "")  # Enter = zostaw
    monkeypatch.setattr(init_cmd, "_choose_provider", lambda interactive: init_cmd.Kind.anthropic)
    assert main(["init", "--no-test"]) == 0
    out = capsys.readouterr().out
    assert "Gdzie trzymać klucz?" in out and "(teraz)" in out
    stored = (SERVICE, "ANTHROPIC_API_KEY") in memory_keyring.data
    assert stored is in_keyring
    in_file = "ANTHROPIC_API_KEY" in dotenv_values(isolated_env / ".env")
    assert in_file is not in_keyring
    _forget("ANTHROPIC_API_KEY")
