"""``diy new`` (F-14) i ``diy tools`` (F-16, N-23) z linii poleceń."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import fake_model, plain, tool_call
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import providers
from diy_agent_toolkit.core import registry as reg
from test_cli_run import FakeProvider
from test_registry import write


@pytest.fixture
def use_fake(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    fake = FakeProvider()
    monkeypatch.setattr(providers, "build_chat_model", fake)
    return fake


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    out, err = capsys.readouterr()
    return code, plain(out), plain(err)


def test_new_tool_then_test_and_list(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "new", "tool", "Kurs-Walut")
    assert code == 0
    assert (workspace / ".diy" / "tools" / "kurs_walut.py").is_file()
    assert (workspace / ".diy" / "tools" / "test_kurs_walut.py").is_file()
    assert "diy tools test kurs_walut" in out
    # Katalog, w którym użytkownik sam utworzył narzędzie, jest zaufany.
    assert reg.is_trusted(workspace)

    code, out, _ = run(capsys, "tools", "test", "kurs_walut")
    assert code == 0, out
    assert "OK    test_liczy_slowa" in out and "OK    test_min_dlugosc" in out

    code, out, _ = run(capsys, "tools", "test", "kurs_walut", "--arg", "tekst=Ala ma kota")
    assert code == 0
    assert json.loads(out) == {"slowa": 3, "znaki": 11}

    code, out, _ = run(
        capsys, "tools", "test", "kurs_walut", "--json", '{"tekst": "a bb ccc", "min_dlugosc": 2}'
    )
    assert json.loads(out)["slowa"] == 2

    code, out, _ = run(capsys, "tools", "list", "--no-mcp")
    assert code == 0
    assert "kurs_walut" in out and "projekt" in out and "Agenci (1)" in out

    code, out, _ = run(capsys, "tools", "list", "--json")
    data = json.loads(out)
    assert data["tools"][0]["name"] == "kurs_walut"
    assert data["tools"][0]["args"]["required"] == ["tekst"]


def test_new_tool_refuses_overwrite_and_bad_names(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(capsys, "new", "tool", "abc")[0] == 0
    code, _, err = run(capsys, "new", "tool", "abc")
    assert code == 2 and "już istnieje" in err and "--force" in err
    assert run(capsys, "new", "tool", "abc", "--force")[0] == 0
    for bad in ("1abc", "zła nazwa", "test"):
        code, _, err = run(capsys, "new", "tool", bad)
        assert code == 2 and "Zła nazwa" in err


def test_failing_tool_test_and_errors(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "new", "tool", "licz")
    test_file = workspace / ".diy" / "tools" / "test_licz.py"
    text = test_file.read_text(encoding="utf-8").replace("== 2", "== 99")
    test_file.write_text(text, encoding="utf-8")
    code, out, err = run(capsys, "tools", "test", "licz")
    assert code == 1
    assert "BŁĄD  test_min_dlugosc" in out and "Nieudane testy: 1" in err

    code, _, err = run(capsys, "tools", "test", "licz", "--arg", "x=1")
    assert code == 1 and "tekst: Field required" in err and "tekst (string, wymagany)" in err

    code, _, err = run(capsys, "tools", "test", "licz", "--arg", "bez-rownasie")
    assert code == 2 and "nazwa=wartość" in err

    code, _, err = run(capsys, "tools", "test", "nie_ma")
    assert code == 2 and "Nie ma narzędzia 'nie_ma'" in err

    test_file.unlink()
    code, _, err = run(capsys, "tools", "test", "licz")
    assert code == 2 and "wymaga argumentów" in err


def test_new_skill_and_agent(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "new", "skill", "raport_tygodniowy")
    assert code == 0
    skill_md = workspace / ".diy" / "skills" / "raport-tygodniowy" / "SKILL.md"
    assert skill_md.is_file()
    code, out, _ = run(capsys, "new", "agent", "analityk")
    assert code == 0 and 'diy run analityk "zadanie"' in out
    code, out, _ = run(capsys, "tools", "list", "--no-mcp")
    assert "raport-tygodniowy" in out and "analityk" in out
    assert "Uwaga" not in out


def test_new_global_goes_to_diy_home(
    workspace: Path, isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(capsys, "new", "tool", "wszedzie", "-g")[0] == 0
    assert (isolated_env / "tools" / "wszedzie.py").is_file()
    assert not reg.is_trusted(workspace)
    _, out, _ = run(capsys, "tools", "list", "--no-mcp")
    assert "wszedzie" in out and "użytkownik" in out


def test_untrusted_project_and_trust_command(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(
        workspace / ".diy" / "tools" / "obce.py",
        "from langchain_core.tools import tool\n\n@tool\ndef obce() -> str:\n"
        '    """Obce."""\n    return "x"\n',
    )
    code, out, _ = run(capsys, "tools", "list", "--no-mcp")
    assert "Narzędzia (0)" in out and "diy tools trust" in out
    code, out, _ = run(capsys, "tools", "trust")
    assert code == 0 and "Zaufano" in out
    assert run(capsys, "tools", "trust")[1].startswith("Katalog")
    code, out, _ = run(capsys, "tools", "list", "--no-mcp")
    assert "obce" in out


def test_run_with_custom_agent_and_tool(
    workspace: Path, use_fake: FakeProvider, capsys: pytest.CaptureFixture[str]
) -> None:
    run(capsys, "new", "tool", "licz")
    write(
        workspace / ".diy" / "agents" / "liczydlo.toml",
        'description = "Liczy"\nprompt = "Licz słowa narzędziem licz."\ntools = ["licz"]\n'
        'model = "model-agenta"\n',
    )
    use_fake.model = fake_model(tool_call("licz", tekst="raz dwa"), "Dwa słowa.")
    code, out, err = run(capsys, "run", "liczydlo", "Ile słów?", "--json")
    assert code == 0, err
    data = json.loads(out)
    assert data["agent"] == "liczydlo" and data["output"] == "Dwa słowa."
    assert data["tool_calls"][0]["name"] == "licz"
    assert data["model"] == "model-agenta"
    assert "agent liczydlo" in err
    prompt = str(use_fake.model.prompts[0][0].content)
    assert "Licz słowa narzędziem licz." in prompt


def test_run_untrusted_project_warns_and_skips(
    workspace: Path, use_fake: FakeProvider, capsys: pytest.CaptureFixture[str]
) -> None:
    write(workspace / ".diy" / "tools" / "zly.py", "raise SystemExit('nie powinno ruszyć')\n")
    code, out, err = run(capsys, "run", "zadanie")
    assert code == 0 and out.strip() == "Gotowe."
    assert "diy tools trust" in err
