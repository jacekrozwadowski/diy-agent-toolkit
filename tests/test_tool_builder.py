"""Agent-konstruktor narzędzi i skilli (F-15)."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import FakeToolModel, fake_model, plain
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import providers, tool_builder
from diy_agent_toolkit.core.tool_builder import (
    build_skill,
    build_tool,
    check_skill_text,
    check_tool_files,
    example_args,
    extract_blocks,
    outer_block,
)

TOOL = '''\
"""Liczenie słów."""

from typing import Annotated

from diy_agent_toolkit import tool


@tool
def licz_slowa(tekst: Annotated[str, "Tekst do policzenia"]) -> dict[str, int]:
    """Liczy słowa w tekście."""
    if not isinstance(tekst, str):
        raise ValueError("Podaj tekst")
    print("liczę")
    return {"slowa": len(tekst.split())}
'''

TEST = """\
from licz_slowa import licz_slowa


def test_typowy() -> None:
    assert licz_slowa.invoke({"tekst": "Ala ma kota"}) == {"slowa": 3}


def test_pusty() -> None:
    assert licz_slowa.invoke({"tekst": ""}) == {"slowa": 0}
"""

FAILING_TEST = TEST.replace('{"slowa": 0}', '{"slowa": 1}')


def reply(code: str, test: str) -> str:
    return f"Proszę:\n```python\n{code}```\n\n```python\n{test}```\n"


def check(code: str, test: str, tmp_path: Path, **kwargs: object) -> tool_builder.ToolBuild:
    return check_tool_files(code, test, "licz_slowa", workspace=tmp_path, **kwargs)  # type: ignore[arg-type]


def test_extract_blocks() -> None:
    text = "a\n```python\nx = 1\n```\nb\n```\ny = 2\n```\n```yaml\nz: 3\n```"
    assert extract_blocks(text, ("python",)) == ["x = 1\n", "y = 2\n"]


def test_outer_block_keeps_nested_fences() -> None:
    text = "```markdown\n# T\n\n```python\nx = 1\n```\nkoniec\n```\npo"
    assert outer_block(text, ("markdown",)) == "# T\n\n```python\nx = 1\n```\nkoniec\n"
    assert outer_block("bez bloku", ("markdown",)) is None


def test_check_tool_files_runs_tests(tmp_path: Path) -> None:
    build = check(TOOL, TEST, tmp_path)
    assert build.ok, build.errors
    assert [t["name"] for t in build.tests] == ["test_typowy", "test_pusty"]
    assert build.info is not None
    assert build.info["description"] == "Liczy słowa w tekście."
    assert "tekst" in build.info["args"]
    assert "liczę" in build.output
    assert build.info["required"] == ["tekst"]


def test_example_args() -> None:
    args = {"tekst": {"type": "string"}, "limit": {"type": "integer"}, "x": {"type": "number"}}
    info = {"args": args, "required": ["tekst", "x"]}
    assert example_args(info) == '--arg tekst="wartość" --arg x=1.5'
    assert example_args({"args": {"n": {"type": "integer"}}, "required": []}) == "--arg n=1"
    assert example_args({"args": {}, "required": []}) == ""
    assert example_args(None) == ""


def test_check_tool_files_reports_failing_test(tmp_path: Path) -> None:
    build = check(TOOL, FAILING_TEST, tmp_path)
    assert not build.ok
    assert len(build.errors) == 1
    assert "test_pusty nie przeszedł" in build.errors[0]
    assert "AssertionError" in build.errors[0]
    assert "test_licz_slowa.py:" in build.errors[0]


def test_check_tool_files_syntax_error(tmp_path: Path) -> None:
    build = check("def x(:\n", TEST, tmp_path)
    assert build.errors == ["Błąd składni w licz_slowa.py, linia 1: invalid syntax"]


def test_check_tool_files_wrong_name(tmp_path: Path) -> None:
    code = TOOL.replace("def licz_slowa", "def policz")
    build = check(code, TEST, tmp_path)
    assert "nie ma narzędzia @tool o nazwie 'licz_slowa' (jest: policz)" in build.errors[0]


def test_check_tool_files_import_error(tmp_path: Path) -> None:
    build = check("import nie_ma_takiej_paczki\n", TEST, tmp_path)
    assert "Nie da się wczytać licz_slowa.py" in build.errors[0]
    assert "ModuleNotFoundError" in build.errors[0]


def test_check_tool_files_no_tests(tmp_path: Path) -> None:
    build = check(TOOL, "X = 1\n", tmp_path)
    assert build.errors == ["W test_licz_slowa.py nie ma żadnej funkcji test_*."]


def test_check_tool_files_timeout(tmp_path: Path) -> None:
    test = "def test_wisi() -> None:\n    while True:\n        pass\n"
    build = check(TOOL, test, tmp_path, timeout=3)
    assert "dłużej niż 3 s" in build.errors[0]


def test_check_tool_files_hides_api_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-tajne")
    test = (
        "import os\n\n\ndef test_bez_klucza() -> None:\n"
        '    assert "OPENAI_API_KEY" not in os.environ\n'
    )
    assert check(TOOL, test, tmp_path).ok


def test_check_tool_files_cwd_is_workspace(tmp_path: Path) -> None:
    (tmp_path / "dane.txt").write_text("x", encoding="utf-8")
    test = (
        "from pathlib import Path\n\n\ndef test_cwd() -> None:\n"
        "    assert Path('dane.txt').exists()\n"
    )
    assert check(TOOL, test, tmp_path).ok


def test_build_tool_fixes_after_feedback(tmp_path: Path) -> None:
    model = fake_model("nie umiem", reply(TOOL, FAILING_TEST), reply(TOOL, TEST))
    attempts: list[int] = []
    build = build_tool(
        model,
        "Policz słowa",
        name="licz_slowa",
        workspace=tmp_path,
        on_attempt=lambda n, b: attempts.append(n),
    )
    assert build.ok
    assert build.attempts == 3
    assert attempts == [1, 2, 3]
    assert build.code == TOOL
    system = str(model.prompts[0][0].content)
    assert "def licz_slowa(" in system
    assert "Policz słowa" in str(model.prompts[0][1].content)
    assert "dwa bloki" in str(model.prompts[1][-1].content)
    assert "test_pusty nie przeszedł" in str(model.prompts[2][-1].content)


def test_build_tool_gives_up(tmp_path: Path) -> None:
    model = fake_model(*["nic"] * (tool_builder.MAX_FIXES + 1))
    build = build_tool(model, "x", name="licz_slowa", workspace=tmp_path)
    assert not build.ok
    assert build.attempts == tool_builder.MAX_FIXES + 1


SKILL = """\
```markdown
---
name: notatka
description: Zamienia notatki ze spotkania w podsumowanie. Użyj, gdy użytkownik wkleja notatki.
---

# Notatka ze spotkania

## Kroki
1. Przeczytaj notatki.
2. Wypisz decyzje i zadania.

```text
Decyzje: ...
```
```
"""


def test_check_skill_text() -> None:
    assert check_skill_text("bez nagłówka\n", "notatka").errors
    text = outer_block(SKILL, ("markdown",))
    assert text is not None
    build = check_skill_text(text, "notatka")
    assert build.ok, build.errors
    assert build.description.startswith("Zamienia notatki")


def test_build_skill_fixes_after_feedback() -> None:
    model = fake_model("```markdown\n# bez nagłówka\n```", SKILL)
    build = build_skill(model, "Podsumuj notatki", name="notatka", shell=True)
    assert build.ok
    assert build.attempts == 2
    assert "Decyzje: ..." in build.text
    assert "shell (komendy powłoki)" in str(model.prompts[0][0].content)
    assert "Zły nagłówek SKILL.md" in str(model.prompts[1][-1].content)


@pytest.fixture
def use_model(monkeypatch: pytest.MonkeyPatch) -> list[FakeToolModel]:
    models: list[FakeToolModel] = []
    monkeypatch.setattr(providers, "build_chat_model", lambda p, n=None: models.pop(0))
    return models


def test_cli_new_tool_from_description(
    workspace: Path, capsys: pytest.CaptureFixture[str], use_model: list[FakeToolModel]
) -> None:
    use_model.append(fake_model(reply(TOOL, FAILING_TEST), reply(TOOL, TEST)))
    args = ["new", "tool", "licz_slowa", "--opis", "Liczy słowa\nw tekście", "--yes"]
    assert main(args) == 0
    out, err = capsys.readouterr()
    tool_path = workspace / ".diy" / "tools" / "licz_slowa.py"
    code = tool_path.read_text(encoding="utf-8")
    assert code.startswith("# Narzędzie napisane przez agenta-konstruktora")
    assert "#   w tekście\n" in code
    assert (workspace / ".diy" / "tools" / "test_licz_slowa.py").read_text(encoding="utf-8") == TEST
    assert "Próba 1: 1 problemów" in err
    assert "Próba 2: testy przeszły (2)" in err
    assert 'tools test licz_slowa --arg tekst="wartość"' in plain(out)
    # Rejestr widzi nowe narzędzie od razu (projekt jest zaufany).
    assert main(["tools", "test", "licz_slowa", "--arg", "tekst=a b"]) == 0
    assert '"slowa": 2' in capsys.readouterr().out


def test_cli_new_tool_needs_consent_without_tty(
    workspace: Path, capsys: pytest.CaptureFixture[str], use_model: list[FakeToolModel]
) -> None:
    assert main(["new", "tool", "licz_slowa", "--opis", "x"]) == 2
    assert "--yes" in capsys.readouterr().err
    assert not (workspace / ".diy" / "tools").exists()


def test_cli_new_tool_existing_file(
    workspace: Path, capsys: pytest.CaptureFixture[str], use_model: list[FakeToolModel]
) -> None:
    assert main(["new", "tool", "licz_slowa"]) == 0
    capsys.readouterr()
    assert main(["new", "tool", "licz_slowa", "--opis", "x", "--yes"]) == 2
    assert "--force" in capsys.readouterr().err


def test_cli_new_tool_gives_up(
    workspace: Path, capsys: pytest.CaptureFixture[str], use_model: list[FakeToolModel]
) -> None:
    use_model.append(fake_model(*["nic"] * (tool_builder.MAX_FIXES + 1)))
    assert main(["new", "tool", "licz_slowa", "--opis", "x", "-y"]) == 2
    assert "po 4 próbach" in capsys.readouterr().err
    assert not (workspace / ".diy" / "tools" / "licz_slowa.py").exists()


def test_cli_new_skill_from_description(
    workspace: Path, capsys: pytest.CaptureFixture[str], use_model: list[FakeToolModel]
) -> None:
    use_model.append(fake_model(SKILL))
    assert main(["new", "skill", "notatka", "--opis", "Podsumuj notatki"]) == 0
    text = (workspace / ".diy" / "skills" / "notatka" / "SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\nname: notatka")
    assert not (workspace / ".diy" / "skills" / "notatka" / "przyklad.md").exists()
    capsys.readouterr()
    assert main(["tools", "list"]) == 0
    assert "notatka" in capsys.readouterr().out
