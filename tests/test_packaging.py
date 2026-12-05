import tomllib
from pathlib import Path

from diy_agent_toolkit import COMMAND_NAME

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def test_command_name_matches_pyproject() -> None:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    scripts = data["project"]["scripts"]
    assert scripts == {COMMAND_NAME: "diy_agent_toolkit.cli:main"}
