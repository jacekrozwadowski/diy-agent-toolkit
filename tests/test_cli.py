import subprocess
import sys

import pytest

from diy_agent_toolkit import COMMAND_NAME, __version__
from diy_agent_toolkit.cli import main


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith(f"{COMMAND_NAME} {__version__}")


def test_no_args_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert f"usage: {COMMAND_NAME}" in capsys.readouterr().out


def test_unknown_option_fails() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--nie-ma-takiej-opcji"])
    assert exc.value.code == 2


def test_python_m_entry_point() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "diy_agent_toolkit", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert __version__ in result.stdout
