from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from conftest import FakeToolModel, fake_model, tool_call
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import providers
from diy_agent_toolkit.core.config import Profile


class FakeProvider:
    """Podmiana ``build_chat_model``: zwraca ``model`` i zapamiętuje użyte profile."""

    def __init__(self) -> None:
        self.model: FakeToolModel = fake_model("Gotowe.")
        self.profiles: list[Profile] = []

    def __call__(self, profile: Profile, network: object = None) -> FakeToolModel:
        self.profiles.append(profile)
        return self.model


@pytest.fixture
def use_fake(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    fake = FakeProvider()
    monkeypatch.setattr(providers, "build_chat_model", fake)
    return fake


def test_run_writes_file_and_prints_result(
    workspace: Path, use_fake: FakeProvider, capsys: pytest.CaptureFixture[str]
) -> None:
    use_fake.model = fake_model(
        tool_call("write_file", file_path="/raport.md", content="# Raport"),
        "Utworzyłem raport.md",
    )
    assert main(["run", "Napisz raport"]) == 0
    out, err = capsys.readouterr()
    assert out.strip() == "Utworzyłem raport.md"
    assert "write_file(file_path='/raport.md'" in err
    assert "profil openai" in err
    assert (workspace / "raport.md").read_text(encoding="utf-8") == "# Raport"


def test_run_json_and_options(
    workspace: Path, tmp_path: Path, use_fake: FakeProvider, capsys: pytest.CaptureFixture[str]
) -> None:
    other = tmp_path / "inny"
    other.mkdir()
    code = main(
        [
            "run",
            "default",
            "zadanie",
            "--json",
            "-q",
            "-C",
            str(other),
            "-p",
            "ollama",
            "-m",
            "llama3",
        ]
    )
    assert code == 0
    out, err = capsys.readouterr()
    assert err == ""
    data = json.loads(out)
    assert data["ok"] is True
    assert data["output"] == "Gotowe."
    assert data["profile"] == "ollama"
    assert data["model"] == "llama3"
    assert data["workspace"] == str(other.resolve())
    assert use_fake.profiles[0].model == "llama3"


def test_run_task_from_stdin(
    workspace: Path,
    use_fake: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("zadanie ze stdin\n"))
    assert main(["run", "-", "-q"]) == 0
    model = use_fake.model
    assert "zadanie ze stdin" in str(model.prompts[0][-1].content)


def test_run_read_only(workspace: Path, use_fake: FakeProvider) -> None:
    use_fake.model = fake_model(tool_call("write_file", file_path="/x.txt", content="x"), "ok")
    assert main(["run", "--read-only", "-q", "zapisz"]) == 0
    assert not (workspace / "x.txt").exists()


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["run", "analityk", "zadanie"], "Nie ma agenta 'analityk'"),
        (["run", "a", "b", "c"], "Za dużo argumentów"),
        (["run", "   "], "Puste zadanie"),
        (["run", "-p", "brak", "x"], "Nie ma profilu 'brak'"),
        (["run", "-C", "nie-ma-katalogu", "x"], "nie istnieje"),
    ],
)
def test_run_usage_errors(
    workspace: Path,
    use_fake: FakeProvider,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    message: str,
) -> None:
    assert main(argv) == 2
    err = capsys.readouterr().err
    assert message in err
    assert "Traceback" not in err


def test_run_without_key_gives_hint(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "x"]) == 2
    err = capsys.readouterr().err
    assert "OPENAI_API_KEY" in err
    assert "diy init" in err


def test_run_reads_key_from_env_file(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (workspace / ".env").write_text("OPENAI_API_KEY=sk-z-pliku\n", encoding="utf-8")
    seen: list[str | None] = []

    def build(profile: Profile, network: object = None) -> FakeToolModel:
        seen.append(profile.api_key())
        return fake_model("ok")

    monkeypatch.setattr(providers, "build_chat_model", build)
    assert main(["run", "-q", "x"]) == 0
    assert seen == ["sk-z-pliku"]


def test_run_provider_error_is_friendly(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (workspace / ".diy").mkdir()
    (workspace / ".diy" / "config.toml").write_text(
        "[profiles.lokalny]\nprovider='openai-compatible'\n"
        "base_url='http://127.0.0.1:9/v1'\nmodel='m'\ntimeout=2\nmax_retries=0\n",
        encoding="utf-8",
    )
    assert main(["run", "-p", "lokalny", "x"]) == 3
    err = capsys.readouterr().err
    assert "Serwer modelu lokalnego http://127.0.0.1:9/v1 nie odpowiada" in err
    assert "Traceback" not in err


def test_unexpected_error_and_debug(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(profile: Profile, network: object = None) -> None:
        raise RuntimeError("coś się zepsuło")

    monkeypatch.setattr(providers, "build_chat_model", boom)
    assert main(["run", "x"]) == 1
    err = capsys.readouterr().err
    assert "Nieoczekiwany błąd: RuntimeError: coś się zepsuło" in err
    assert "--debug" in err

    assert main(["--debug", "run", "x"]) == 1
    assert "Traceback" in capsys.readouterr().err


def test_debug_shows_traceback_for_config_error(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--debug", "run", "x"]) == 2
    assert "Traceback" in capsys.readouterr().err


def test_keyboard_interrupt(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def stop(profile: Profile, network: object = None) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(providers, "build_chat_model", stop)
    assert main(["run", "x"]) == 130
    assert "Przerwano" in capsys.readouterr().err


def test_run_attaches_mentioned_file(
    workspace: Path, use_fake: FakeProvider, capsys: pytest.CaptureFixture[str]
) -> None:
    (workspace / "notatki.md").write_text("TREŚĆ-NOTATEK", encoding="utf-8")
    assert main(["run", "Streść @notatki.md"]) == 0
    err = capsys.readouterr().err
    assert "Dołączono /notatki.md" in err
    assert "TREŚĆ-NOTATEK" in str(use_fake.model.prompts[0][-1].content)


# --- bezpieczeństwo: --shell, --add-dir (etap 4b) ---


def test_run_shell_option_and_add_dir(
    workspace: Path, tmp_path: Path, use_fake: FakeProvider, capsys: pytest.CaptureFixture[str]
) -> None:
    dane = tmp_path / "dane"
    dane.mkdir()
    (dane / "a.txt").write_text("z zewnątrz", encoding="utf-8")
    use_fake.model = fake_model(
        tool_call("shell", "c1", command="echo ala"),
        tool_call("read_file", "c2", file_path="/zewn/dane/a.txt"),
        "Gotowe",
    )
    assert main(["run", "--shell", "--add-dir", str(dane), "zrób"]) == 0
    tool_out = [str(m.content) for m in use_fake.model.prompts[-1] if m.type == "tool"]
    # Bez listy dozwolonych w trybie wsadowym komenda jest odrzucana.
    assert "Odrzucono" in tool_out[0]
    assert "z zewnątrz" in tool_out[1]


def test_run_shell_rejected_for_flows(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workspace / "f.yaml").write_text("steps:\n  - id: a\n    tool: x\n", encoding="utf-8")
    assert main(["run", "f.yaml", "--shell"]) == 2
    assert "tylko dla zadań agenta" in capsys.readouterr().err


def test_run_add_dir_missing(
    workspace: Path, use_fake: FakeProvider, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["run", "--add-dir", "nie-ma-katalogu", "zrób"]) == 2
    assert "nie istnieje" in capsys.readouterr().err
