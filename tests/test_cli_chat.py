"""``diy chat`` w trybie liniowym (--plain) i ``diy threads``."""

from __future__ import annotations

import builtins
import io
from collections.abc import Iterator
from pathlib import Path

import pytest

from conftest import FakeToolModel, fake_model, plain, tool_call
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import providers
from diy_agent_toolkit.core.config import Profile
from diy_agent_toolkit.core.threads import ThreadStore


class FakeProvider:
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
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    return fake


def feed(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(text))


class TtyInput(io.StringIO):
    def isatty(self) -> bool:
        return True


def interactive(monkeypatch: pytest.MonkeyPatch, lines: list[str]) -> None:
    """Udaje terminal: ``input()`` zwraca kolejne linie, potem EOF (Ctrl+D)."""
    queue: Iterator[str] = iter(lines)

    def fake_input(prompt: str = "") -> str:
        try:
            return next(queue)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("sys.stdin", TtyInput(""))
    monkeypatch.setattr(builtins, "input", fake_input)


def threads(workspace: Path) -> list[str]:
    with ThreadStore() as store:
        return [t.title for t in store.list(workspace.resolve())]


def test_piped_chat_answers_and_saves_thread(
    workspace: Path,
    use_fake: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use_fake.model = fake_model("Cześć z czatu.")
    feed(monkeypatch, "Dzień dobry\n")
    assert main(["chat"]) == 0
    out = plain(capsys.readouterr().out)
    assert "Cześć z czatu." in out
    assert "model gpt-6.2-sol" in out
    assert "chat --resume" in out
    assert threads(workspace) == ["Dzień dobry"]


def test_piped_chat_rejects_writes_without_terminal(
    workspace: Path,
    use_fake: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use_fake.model = fake_model(
        tool_call("write_file", file_path="/x.txt", content="x"), "Nie mogłem zapisać."
    )
    feed(monkeypatch, "zapisz x\n")
    assert main(["chat", "--plain"]) == 0
    out = plain(capsys.readouterr().out)
    assert "Agent prosi o zgodę: Zapis pliku: /x.txt" in out
    assert "odrzucam" in out
    assert not (workspace / "x.txt").exists()


def test_interactive_approval_and_commands(
    workspace: Path,
    use_fake: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use_fake.model = fake_model(
        tool_call("write_file", file_path="/a.txt", content="A\n"),
        "Zapisane.",
    )
    interactive(
        monkeypatch,
        [
            "/help",
            "/tools",
            "/agents",
            "/model",
            "/nic",
            "zapisz \\",
            "plik a",
            "co?",
            "t",
            "/exit",
        ],
    )
    assert main(["chat", "--plain"]) == 0
    out = plain(capsys.readouterr().out)
    assert "/resume [id]" in out
    assert "write_file *" in out
    assert "Profil: openai" in out
    assert "Nie znam polecenia /nic" in out
    assert "+A" in out
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "A\n"
    assert "Zapisane." in out
    assert threads(workspace) == ["zapisz plik a"]


def test_continue_and_resume(
    workspace: Path,
    use_fake: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use_fake.model = fake_model("pierwsza", "druga", "trzecia")
    feed(monkeypatch, "rozmowa jeden\n")
    assert main(["chat"]) == 0
    feed(monkeypatch, "dalej\n")
    assert main(["-c", "--plain"]) == 0
    assert threads(workspace) == ["rozmowa jeden"]
    capsys.readouterr()

    with ThreadStore() as store:
        thread_id = store.list(workspace.resolve())[0].id
    interactive(monkeypatch, ["/new", "inna", "/resume", f"/resume {thread_id[:5]}", "/resume xyz"])
    assert main(["chat"]) == 0
    out = plain(capsys.readouterr().out)
    assert "Wznowiono rozmowę (4 wiadomości)" in out
    assert "Nie ma rozmowy 'xyz'" in out

    assert main(["threads"]) == 0
    listing = plain(capsys.readouterr().out)
    assert "rozmowa jeden" in listing and "inna" in listing

    assert main(["threads", "--delete", thread_id]) == 0
    assert threads(workspace) == ["inna"]


def test_continue_without_threads_fails(
    workspace: Path,
    use_fake: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    feed(monkeypatch, "")
    assert main(["chat", "-c"]) == 2
    assert "nie ma jeszcze zapisanych rozmów" in plain(capsys.readouterr().err)
    assert main(["chat", "--resume", "abc"]) == 2
    assert main(["threads"]) == 0
    assert "Brak zapisanych rozmów" in capsys.readouterr().out


def test_threads_all(
    workspace: Path,
    tmp_path: Path,
    use_fake: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    other = tmp_path / "inny"
    other.mkdir()
    use_fake.model = fake_model("a", "b")
    feed(monkeypatch, "tutaj\n")
    main(["chat"])
    feed(monkeypatch, "tam\n")
    main(["chat", "-C", str(other)])
    capsys.readouterr()
    assert main(["threads", "--all"]) == 0
    out = plain(capsys.readouterr().out)
    assert "tutaj" in out and "tam" in out and str(other) in out


def test_plain_chat_attaches_mentioned_file(
    workspace: Path,
    use_fake: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (workspace / "dane.csv").write_text("a;b\n1;2\n", encoding="utf-8")
    use_fake.model = fake_model("Dwie kolumny.")
    feed(monkeypatch, "Opisz @dane.csv i @.env\n")
    assert main(["chat"]) == 0
    out = plain(capsys.readouterr().out)
    assert "Dołączono /dane.csv" in out
    assert "Pominięto @.env" in out
    sent = str(use_fake.model.prompts[0][-1].content)
    assert '<file path="/dane.csv">\na;b\n1;2\n</file>' in sent


TOOL_FILE = (
    "from diy_agent_toolkit import tool\n\n@tool\ndef licz(tekst: str) -> int:\n"
    '    """Liczy słowa."""\n    return len(tekst.split())\n'
)


def test_chat_with_custom_agent(
    workspace: Path,
    use_fake: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from diy_agent_toolkit.core import registry

    tools = workspace / ".diy" / "tools"
    tools.mkdir(parents=True)
    (tools / "licz.py").write_text(TOOL_FILE, encoding="utf-8")
    agents = workspace / ".diy" / "agents"
    agents.mkdir()
    (agents / "liczydlo.toml").write_text('description = "Liczy słowa"\n', encoding="utf-8")
    registry.trust(workspace)
    use_fake.model = fake_model(tool_call("licz", tekst="a b c"), "Trzy.")
    interactive(monkeypatch, ["Ile słów?", "/agents", "/tools"])
    assert main(["chat", "--plain", "--agent", "liczydlo"]) == 0
    out = plain(capsys.readouterr().out)
    assert "agent liczydlo" in out
    assert "Trzy." in out
    assert "● liczydlo  Liczy słowa" in out
    assert "licz" in out.split("Narzędzia:")[1]


def test_chat_asks_to_trust_project_tools(
    workspace: Path,
    use_fake: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from diy_agent_toolkit.core import registry

    tools = workspace / ".diy" / "tools"
    tools.mkdir(parents=True)
    (tools / "licz.py").write_text(TOOL_FILE, encoding="utf-8")
    interactive(monkeypatch, ["n", "/tools"])
    assert main(["chat", "--plain"]) == 0
    captured = capsys.readouterr()
    assert "diy tools trust" in plain(captured.err)
    assert not registry.is_trusted(workspace)

    interactive(monkeypatch, ["t", "/tools"])
    assert main(["chat", "--plain"]) == 0
    out = plain(capsys.readouterr().out)
    assert registry.is_trusted(workspace)
    assert "licz" in out.split("Narzędzia:")[1]
