import subprocess
import sys

import pytest

from conftest import plain
from diy_agent_toolkit import COMMAND_NAME, __version__
from diy_agent_toolkit.cli import main


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--version"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"{COMMAND_NAME} {__version__}")


def test_help_lists_commands(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--help"]) == 0
    out = plain(capsys.readouterr().out)
    assert f"Usage: {COMMAND_NAME}" in out
    for command in ("chat", "threads", "init", "run"):
        assert command in out


def test_no_args_opens_chat_and_needs_key(
    workspace: object, capsys: pytest.CaptureFixture[str]
) -> None:
    # Samo `diy` otwiera czat; bez klucza API kończy się czytelnym błędem konfiguracji.
    assert main([]) == 2
    assert "Brak klucza API" in plain(capsys.readouterr().err)


def test_unknown_option_fails(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--nie-ma-takiej-opcji"]) == 2
    assert "--nie-ma-takiej-opcji" in plain(capsys.readouterr().err)


def test_run_without_task_is_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run"]) == 2


def test_subcommand_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "--help"]) == 0
    out = plain(capsys.readouterr().out)
    assert "--read-only" in out
    assert "[AGENT] ZADANIE" in out


def test_python_m_entry_point() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "diy_agent_toolkit", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert __version__ in result.stdout
