"""Przykład z samouczka (examples/kursy-walut) musi działać z bieżącą wersją toolkitu."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import registry

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "kursy-walut"


@pytest.fixture
def example(tmp_path: Path) -> Path:
    target = tmp_path / "kursy-walut"
    shutil.copytree(EXAMPLE, target)
    registry.trust(target)
    return target


def test_example_registry(example: Path) -> None:
    reg = registry.load_registry(example, with_mcp=False)
    assert not reg.problems
    assert "kurs_walut" in reg.tools
    assert "analityk" in reg.agents
    assert list(reg.agents["analityk"].tools or []) == ["kurs_walut"]


def test_example_tool_tests_and_flow(example: Path) -> None:
    assert main(["tools", "test", "kurs_walut", "-C", str(example)]) == 0
    assert main(["flow", "validate", "kursy", "-C", str(example)]) == 0
