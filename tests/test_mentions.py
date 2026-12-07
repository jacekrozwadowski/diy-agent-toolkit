"""``@ścieżka``: dołączanie plików do wiadomości i podpowiedzi (F-07)."""

from __future__ import annotations

from pathlib import Path

import pytest

from diy_agent_toolkit.core import mentions
from diy_agent_toolkit.core.mentions import (
    complete,
    expand,
    find_mentions,
    format_mention,
    strip_attachments,
    workspace_files,
)


@pytest.fixture
def ws(workspace: Path) -> Path:
    (workspace / "docs").mkdir()
    (workspace / "docs" / "plan.md").write_text("# Plan\nkrok 1\n", encoding="utf-8")
    (workspace / "notatki.md").write_text("zażółć\n", encoding="utf-8")
    (workspace / "moje notatki.txt").write_text("ze spacją\n", encoding="utf-8")
    (workspace / ".env").write_text("OPENAI_API_KEY=sk-tajny\n", encoding="utf-8")
    (workspace / "docs" / ".env.local").write_text("X=sk-tajny\n", encoding="utf-8")
    (workspace / "obraz.png").write_bytes(b"\x89PNG\r\n\x00\x00\x00")
    (workspace / "dane.bin").write_bytes(b"\x00\x01\x02")
    (workspace / ".git").mkdir()
    (workspace / ".git" / "config").write_text("x", encoding="utf-8")
    return workspace


def test_find_mentions() -> None:
    text = 'Zobacz @a.md, @"b c.txt" i (@dir/x.py). Napisz do jan@firma.pl @a.md'
    assert find_mentions(text) == ["a.md", "b c.txt", "dir/x.py"]
    assert find_mentions("bez wzmianek") == []
    assert find_mentions("@") == []


def test_expand_attaches_text_files(ws: Path) -> None:
    result = expand('Popraw @docs/plan.md i @notatki.md oraz @"moje notatki.txt".', ws)
    assert [a.path for a in result.attachments] == [
        "/docs/plan.md",
        "/notatki.md",
        "/moje notatki.txt",
    ]
    assert result.text.startswith('Popraw @docs/plan.md i @notatki.md oraz @"moje notatki.txt".')
    assert '<file path="/docs/plan.md">\n# Plan\nkrok 1\n</file>' in result.text
    assert "zażółć" in result.text
    assert strip_attachments(result.text) == (
        'Popraw @docs/plan.md i @notatki.md oraz @"moje notatki.txt".'
    )
    # Rozmiar to rozmiar pliku na dysku (na Windows z CRLF jest większy), treść ma LF.
    size = (ws / "docs" / "plan.md").stat().st_size
    assert result.notes()[0] == f"Dołączono /docs/plan.md ({size} B)"


def test_expand_refuses_secrets_outside_and_binary(ws: Path, tmp_path: Path) -> None:
    (tmp_path / "poza.txt").write_text("sekret", encoding="utf-8")
    result = expand(
        "@.env @docs/.env.local @../poza.txt @dane.bin @brak.txt @wszyscy @/notatki.md", ws
    )
    reasons = {s.path: s.reason for s in result.skipped}
    assert "sekretami" in reasons[".env"]
    assert "sekretami" in reasons["docs/.env.local"]
    assert "poza katalogiem" in reasons["../poza.txt"]
    assert reasons["dane.bin"] == "plik binarny"
    assert reasons["brak.txt"] == "nie ma takiego pliku"
    assert "wszyscy" not in reasons  # zwykłe słowo po @, nie ścieżka
    assert [a.path for a in result.attachments] == ["/notatki.md"]
    assert "sk-tajny" not in result.text
    assert any(n.startswith("Pominięto @.env") for n in result.notes())


def test_expand_limits(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (ws / "duzy.txt").write_text("x" * 200, encoding="utf-8")
    monkeypatch.setattr(mentions, "MAX_FILE_BYTES", 100)
    monkeypatch.setattr(mentions, "MAX_TOTAL_BYTES", 20)
    result = expand("@duzy.txt @notatki.md @docs/plan.md", ws)
    reasons = {s.path: s.reason for s in result.skipped}
    assert "za duży" in reasons["duzy.txt"]
    assert "łączny limit" in reasons["docs/plan.md"]
    assert [a.path for a in result.attachments] == ["/notatki.md"]


def test_expand_directory_lists_files(ws: Path) -> None:
    result = expand("Co jest w @docs/ i w @/ ?", ws)
    listing = result.attachments[0]
    assert listing.is_dir and listing.path == "/docs"
    assert listing.content == "/docs/plan.md"
    root = result.attachments[1]
    assert root.path == "/"
    assert "/docs/" in root.content and ".env" not in root.content and ".git" not in root.content
    assert '<directory path="/docs">' in result.text


def test_expand_without_mentions_is_unchanged(ws: Path) -> None:
    result = expand("zwykła wiadomość", ws)
    assert result.text == "zwykła wiadomość" and not result.changed and result.notes() == []


def test_non_utf8_file(ws: Path) -> None:
    (ws / "stary.txt").write_bytes("zażółć".encode("cp1250"))
    assert "zażółć" in expand("@stary.txt", ws).attachments[0].content


def test_workspace_files_and_complete(ws: Path) -> None:
    files = workspace_files(ws)
    assert "docs/" in files and "docs/plan.md" in files and "notatki.md" in files
    assert not any(".env" in f or f.startswith(".git") for f in files)
    assert complete("doc", files)[0] == "docs/"
    assert complete("plan", files) == ["docs/plan.md"]
    assert complete("NOT", files)[0] == "notatki.md"
    assert complete("an.m", files) == ["docs/plan.md"]
    assert "docs/plan.md" not in complete("", files)
    assert complete("zzz", files) == []


def test_format_mention() -> None:
    assert format_mention("a/b.md") == "@a/b.md"
    assert format_mention("moje notatki.txt") == '@"moje notatki.txt"'


def test_windows_line_endings_are_normalized(ws: Path) -> None:
    (ws / "crlf.txt").write_bytes(b"a;b\r\n1;2\r\nstary mac\rkoniec\r\n")
    content = expand("@crlf.txt", ws).attachments[0].content
    assert content == "a;b\n1;2\nstary mac\nkoniec\n"


def test_expand_points_agent_to_images_and_pdf(ws: Path) -> None:
    (ws / "dane").mkdir()
    (ws / "dane" / "skan.PDF").write_bytes(b"%PDF-1.4\x00" + b"x" * 200_000)
    result = expand("Odczytaj @obraz.png i @dane/skan.PDF", ws)
    assert not result.skipped
    assert [(a.path, a.media) for a in result.attachments] == [
        ("/obraz.png", "obraz"),
        ("/dane/skan.PDF", "PDF"),
    ]
    assert '<file path="/obraz.png" type="image">' in result.text
    assert 'read_file("/obraz.png")' in result.text
    assert '<file path="/dane/skan.PDF" type="pdf">' in result.text
    assert "\x89PNG" not in result.text
    assert result.notes()[0].startswith("Dołączono /obraz.png (obraz, 9 B; agent odczyta")
