"""`diy doctor` (F-33): diagnostyka instalacji, konfiguracji i połączenia."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import fake_model, plain
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import doctor, providers
from diy_agent_toolkit.core.config import Profile
from diy_agent_toolkit.core.errors import ProviderError


def _write_config(home: Path, text: str) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(text, encoding="utf-8")


def _by_name(report: doctor.Report) -> dict[tuple[str, str], doctor.Check]:
    return {(c.section, c.name): c for c in report.checks}


def test_mask_secret() -> None:
    assert doctor.mask_secret("sk-proj-1234567890abcd") == "sk-…abcd"
    assert doctor.mask_secret("krotki") == "***"


def test_offline_without_config(isolated_env: Path, workspace: Path) -> None:
    report = doctor.run(workspace, offline=True)
    checks = _by_name(report)
    assert checks[("System", "Python")].status == "ok"
    assert checks[("Zależności", "Instalacja podstawowa")].status == "ok"
    assert checks[("Konfiguracja", "Plik użytkownika")].status == "warn"
    key = checks[("Profil openai", "Klucz API")]
    assert key.status == "error" and "diy init" in key.hint
    assert checks[("Profil openai", "Połączenie")].detail == "pominięte (--offline)"
    assert checks[("Katalogi", "Katalog toolkitu")].status == "ok"
    assert report.exit_code == 1


def test_key_is_masked_and_source_shown(isolated_env: Path, workspace: Path) -> None:
    _write_config(isolated_env, 'default_profile = "openai"\n')
    (isolated_env / ".env").write_text("OPENAI_API_KEY=sk-tajny-1234567890wxyz\n", "utf-8")
    seen: list[Profile] = []

    def connect(profile: Profile, network: Any) -> str:
        seen.append(profile)
        return "OK"

    report = doctor.run(workspace, connect=connect)
    checks = _by_name(report)
    key = checks[("Profil openai", "Klucz API")]
    assert key.status == "ok"
    assert "sk-…wxyz" in key.detail and str(isolated_env / ".env") in key.detail
    assert "tajny" not in json.dumps(report.as_dict())
    assert checks[("Profil openai", "Połączenie")].status == "ok"
    assert [p.name for p in seen] == ["openai"]
    assert report.exit_code == 0


def test_connection_error_and_local_profile(isolated_env: Path, workspace: Path) -> None:
    _write_config(
        isolated_env,
        'default_profile = "lokalny"\n[profiles.lokalny]\nprovider = "openai-compatible"\n'
        'base_url = "http://localhost:1234/v1"\nmodel = "qwen3"\n',
    )

    def connect(profile: Profile, network: Any) -> str:
        raise ProviderError("Nie udało się połączyć z localhost.", hint="Uruchom LM Studio.")

    report = doctor.run(workspace, connect=connect)
    checks = _by_name(report)
    assert checks[("Profil lokalny", "Klucz API")].status == "info"
    conn = checks[("Profil lokalny", "Połączenie")]
    assert conn.status == "error" and conn.hint == "Uruchom LM Studio."
    assert "PDF: tekst z read_pdf" in checks[("Profil lokalny", "Model")].detail


def test_all_profiles_and_unknown_profile(isolated_env: Path, workspace: Path) -> None:
    _write_config(
        isolated_env,
        'default_profile = "openai"\n[profiles.claude]\nprovider = "anthropic"\n'
        'model = "claude-x"\n',
    )
    report = doctor.run(workspace, all_profiles=True, offline=True)
    sections = {c.section for c in report.checks}
    assert {"Profil openai", "Profil claude"} <= sections
    # Profil inny niż domyślny bez klucza to ostrzeżenie, nie błąd.
    assert _by_name(report)[("Profil claude", "Klucz API")].status == "warn"

    report = doctor.run(workspace, profiles=["brak"], offline=True)
    assert _by_name(report)[("Profil brak", "Profil")].status == "error"


def test_bad_config_and_ca_bundle(isolated_env: Path, workspace: Path) -> None:
    _write_config(isolated_env, "to nie jest = = toml\n")
    report = doctor.run(workspace, offline=True)
    assert _by_name(report)[("Konfiguracja", "Wczytanie")].status == "error"

    _write_config(isolated_env, '[network]\nca_bundle = "C:/nie/ma/ca.pem"\n')
    report = doctor.run(workspace, offline=True)
    # Brak pliku CA wykrywa już wczytanie konfiguracji.
    loading = _by_name(report)[("Konfiguracja", "Wczytanie")]
    assert loading.status == "error" and "ca.pem" in loading.detail


def test_missing_extra_and_wrong_version(monkeypatch: pytest.MonkeyPatch) -> None:
    real = doctor._installed

    def installed(name: str) -> str | None:
        if name == "pdfplumber":
            return None
        if name == "deepagents":
            return "0.1.0"
        return real(name)

    monkeypatch.setattr(doctor, "_installed", installed)
    report = doctor.Report()
    doctor.check_dependencies(report)
    checks = _by_name(report)
    core = checks[("Zależności", "Instalacja podstawowa")]
    assert core.status == "error" and "deepagents 0.1.0" in core.detail
    pdf = checks[("Zależności", "[pdf] czytanie PDF (read_pdf)")]
    assert pdf.status == "info" and "[pdf]" in pdf.hint


def test_registry_problems(isolated_env: Path, workspace: Path) -> None:
    from diy_agent_toolkit.core import registry

    tools = workspace / ".diy" / "tools"
    tools.mkdir(parents=True)
    (tools / "zly.py").write_text("import nie_ma_takiego_modulu\n", encoding="utf-8")
    registry.trust(workspace)
    report = doctor.run(workspace, offline=True)
    problems = [c for c in report.checks if c.section == "Projekt" and c.status == "warn"]
    assert problems and "zly.py" in problems[0].detail


def test_cli_doctor(
    isolated_env: Path,
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(providers, "build_chat_model", lambda p, n=None: fake_model("OK"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-1234567890abcd")
    _write_config(isolated_env, 'default_profile = "openai"\n')
    assert main(["doctor"]) == 0
    out = plain(capsys.readouterr().out)
    assert "✓ Połączenie: model odpowiedział" in out
    assert "Wszystko w porządku" in out or "ostrzeżenia" in out
    assert "1234567890" not in out

    monkeypatch.delenv("OPENAI_API_KEY")
    assert main(["doctor", "--offline", "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is False and data["errors"] == 1
