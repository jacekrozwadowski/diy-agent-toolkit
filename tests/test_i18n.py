"""Język interfejsu (F-36): wybór języka, kompletność katalogu i komunikaty po angielsku."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import plain
from diy_agent_toolkit import i18n
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.locales.en import MESSAGES

SRC = Path(i18n.__file__).parent
PLACEHOLDER = re.compile(r"(?<!\{)\{([A-Za-z_]\w*)")


def _tr_literals() -> list[tuple[str, int, str]]:
    found = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "tr"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                found.append((path.name, node.lineno, node.args[0].value))
    return found


def _edges(text: str) -> tuple[str, str]:
    return text[: len(text) - len(text.lstrip())], text[len(text.rstrip()) :]


# --- katalog tłumaczeń ---


def test_every_message_has_english_translation() -> None:
    literals = _tr_literals()
    assert len(literals) > 900
    missing = [f"{name}:{line} {text!r}" for name, line, text in literals if text not in MESSAGES]
    assert not missing, "\n".join(missing)


def test_translations_keep_placeholders_and_whitespace() -> None:
    problems = []
    for pl, en in MESSAGES.items():
        if sorted(set(PLACEHOLDER.findall(pl))) != sorted(set(PLACEHOLDER.findall(en))):
            problems.append(f"wstawki: {pl!r} -> {en!r}")
        if _edges(pl) != _edges(en):
            problems.append(f"spacje: {pl!r} -> {en!r}")
        if not en.strip() and pl.strip():
            problems.append(f"puste: {pl!r}")
    assert not problems, "\n".join(problems)


def test_translations_format_like_originals() -> None:
    # Gdzie tekst polski da się uzupełnić przez str.format, angielski też musi.
    broken = []
    for pl, en in MESSAGES.items():
        values = {name: "x" for name in PLACEHOLDER.findall(pl)}
        try:
            pl.format(**values)
        except (KeyError, IndexError, ValueError):
            continue
        try:
            en.format(**values)
        except (KeyError, IndexError, ValueError) as exc:
            broken.append(f"{en!r}: {exc}")
    assert not broken, "\n".join(broken)


def test_catalog_has_no_unused_entries() -> None:
    used = {text for _, _, text in _tr_literals()}
    # Teksty przekazywane do tr() przez zmienną (zakres, rodzaj pliku, nazwy dni).
    dynamic = {"użytkownik", "projekt", "plik", "wbudowany", "obraz"}
    unused = sorted(set(MESSAGES) - used - dynamic)
    assert not unused, unused


# --- wybór języka ---


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("pl", "pl"),
        ("pl_PL.UTF-8", "pl"),
        ("Polish_Poland", "pl"),
        ("EN", "en"),
        ("en_US.UTF-8", "en"),
        ("de_DE", "en"),
        ("auto", None),
        ("C", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize(value: object, expected: str | None) -> None:
    assert i18n.normalize(value) == expected


def test_detect_order(monkeypatch: pytest.MonkeyPatch, isolated_env: Path) -> None:
    for var in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LANG", "pl_PL.UTF-8")
    monkeypatch.setenv("DIY_LANG", "auto")
    assert i18n.detect() == "pl"  # z ustawień systemu

    isolated_env.mkdir(parents=True, exist_ok=True)
    (isolated_env / "config.toml").write_text('[ui]\nlang = "en"\n', encoding="utf-8")
    assert i18n.detect() == "en"  # [ui] lang wygrywa z systemem

    monkeypatch.setenv("DIY_LANG", "pl")
    assert i18n.detect() == "pl"  # DIY_LANG wygrywa ze wszystkim

    monkeypatch.setenv("DIY_LANG", "")
    (isolated_env / "config.toml").write_text("[ui\n", encoding="utf-8")
    monkeypatch.setenv("LANG", "en_GB.UTF-8")
    assert i18n.detect() == "en"  # zły plik nie przerywa pracy


def test_tr_and_pick(english: None) -> None:
    assert i18n.lang() == "en"
    assert i18n.tr("Bezpieczeństwo") == "Security"
    assert i18n.tr("Tekst spoza katalogu") == "Tekst spoza katalogu"
    assert i18n.pick("a", "b") == "b"
    i18n.set_lang("pl")
    assert i18n.tr("Bezpieczeństwo") == "Bezpieczeństwo"
    assert i18n.pick("a", "b") == "a"


def test_config_with_ui_section_is_accepted(isolated_env: Path, workspace: Path) -> None:
    from diy_agent_toolkit.core import config

    isolated_env.mkdir(parents=True, exist_ok=True)
    (isolated_env / "config.toml").write_text('[ui]\nlang = "en"\n', encoding="utf-8")
    assert config.load_settings(workspace).default_profile


# --- komunikaty po angielsku ---


def test_errors_and_hints_in_english(
    english: None, workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["chat", "-C", str(workspace / "nie-ma")]) == 2
    err = plain(capsys.readouterr().err)
    assert "Error: Working directory" in err and "does not exist" in err

    assert main(["flow", "schedule", "x.yaml", "--at", "25:00"]) != 0
    err = plain(capsys.readouterr().err)
    assert "Hint: Use the form HH:MM" in err or "Error:" in err


def test_doctor_offline_in_english(
    english: None, workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["doctor", "--offline", "--json"])
    data = json.loads(capsys.readouterr().out)
    text = json.dumps(data, ensure_ascii=False)
    assert "Dependencies" in text and "Configuration" in text
    assert "Zależności" not in text


def test_new_tool_uses_english_templates(
    english: None, workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["new", "tool", "count_words"]) == 0
    out = plain(capsys.readouterr().out)
    assert "Created:" in out and "Next:" in out
    code = (workspace / ".diy" / "tools" / "count_words.py").read_text(encoding="utf-8")
    assert "Custom tool: count_words" in code and "min_length" in code

    assert main(["tools", "test", "count_words"]) == 0
    assert "OK    test_counts_words" in plain(capsys.readouterr().out)

    assert main(["new", "skill", "weekly-report"]) == 0
    skill = workspace / ".diy" / "skills" / "weekly-report"
    assert (skill / "example.md").is_file()
    assert "## When to use" in (skill / "SKILL.md").read_text(encoding="utf-8")

    assert main(["new", "flow", "daily"]) == 0
    flow = (workspace / ".diy" / "flows" / "daily.yaml").read_text(encoding="utf-8")
    assert "topic:" in flow
    assert main(["flow", "validate", str(workspace / ".diy" / "flows" / "daily.yaml")]) == 0


def test_tui_texts_in_english(english: None) -> None:
    from diy_agent_toolkit.tui import commands

    assert commands.copied_note("x", "abc", system=True).startswith("Copied to the clipboard")
    assert commands.copy_payload([], "code")[1] == "There is no code block in the answers."


def test_help_in_english_in_new_process(tmp_path: Path) -> None:
    # Pomoc Typera powstaje przy imporcie, więc sprawdzamy ją w osobnym procesie.
    env = dict(os.environ, DIY_LANG="en", DIY_HOME=str(tmp_path), COLUMNS="200", NO_COLOR="1")
    env.pop("FORCE_COLOR", None)
    proc = subprocess.run(
        [sys.executable, "-m", "diy_agent_toolkit", "run", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    out = plain(proc.stdout)
    assert proc.returncode == 0, proc.stderr
    assert "Override the profile's model." in out
    assert "Nadpisz model" not in out
