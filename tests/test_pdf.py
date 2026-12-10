"""Czytanie PDF jako Markdown (F-18, narzędzie read_pdf, dodatek [pdf])."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from langchain_core.messages import ToolMessage

from conftest import fake_model, tool_call
from diy_agent_toolkit.core import mentions
from diy_agent_toolkit.core import pdf as pdflib
from diy_agent_toolkit.core.config import Profile, validate_profile
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.core.factory import (
    AgentOptions,
    build_agent,
    pdf_note,
    pdf_tool,
    resolve_virtual,
)
from diy_agent_toolkit.core.security import ExtraDir, SecuritySettings

DATA = Path(__file__).parent / "data" / "pdf"
needs_pdf = pytest.mark.skipif(not pdflib.available(), reason="brak dodatku [pdf]")


# --- zakres stron ---


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        (None, [1, 2, 3, 4, 5]),
        ("", [1, 2, 3, 4, 5]),
        ("3", [3]),
        ("1-3", [1, 2, 3]),
        ("2, 4-5", [2, 4, 5]),
        ("4-", [4, 5]),
        ("-2", [1, 2]),
        ("1\u20132;5", [1, 2, 5]),
        ("2,2,1-2", [2, 1]),
    ],
)
def test_parse_pages(spec: str | None, expected: list[int]) -> None:
    assert pdflib.parse_pages(spec, 5) == expected


@pytest.mark.parametrize("spec", ["0", "6", "3-1", "a", "1-2-3", "-"])
def test_parse_pages_errors(spec: str) -> None:
    with pytest.raises(pdflib.PdfError):
        pdflib.parse_pages(spec, 5)


def test_format_ranges() -> None:
    assert pdflib.format_ranges([5, 1, 2, 3, 7, 8]) == "1-3, 5, 7-8"
    assert pdflib.format_ranges([]) == ""


# --- tabele ---


def test_table_header_with_merged_cells() -> None:
    raw = [
        ["Lp.", "Towar", "Cena", None],
        [None, None, "netto", "brutto"],
        ["1.", "Jabłka", "10 zł", "12 zł"],
        [None, "Gruszki | bio", "20 zł", "24 zł"],
    ]
    table = pdflib.table_to_markdown(raw)
    assert table is not None
    assert table.markdown.splitlines() == [
        "| Lp. | Towar | Cena netto | Cena brutto |",
        "|---|---|---|---|",
        "| 1. | Jabłka | 10 zł | 12 zł |",
        # Scalenie pionowe w pierwszej kolumnie wypełnione w dół, | w komórce ucieczony.
        "| 1. | Gruszki \\| bio | 20 zł | 24 zł |",
    ]


def test_table_continuation_without_header() -> None:
    first = pdflib.table_to_markdown([["A", "B"], ["1", "2"]])
    assert first is not None
    rest = pdflib.table_to_markdown([["3", "4"], ["5", "6"]], continues=first)
    assert rest is not None
    assert rest.markdown.splitlines()[0] == "| A | B |"
    assert "| 3 | 4 |" in rest.markdown


def test_table_continuation_with_repeated_header() -> None:
    first = pdflib.table_to_markdown([["Konto", "Karta 5)"], ["1", "2"]])
    assert first is not None
    # Nagłówek powtórzony z drobną różnicą (przypis) nie trafia do treści.
    rest = pdflib.table_to_markdown([["Konto", "Karta 5"], ["3", "4"]], continues=first)
    assert rest is not None
    assert rest.markdown.splitlines() == ["| Konto | Karta 5) |", "|---|---|", "| 3 | 4 |"]


def test_layout_table_as_rows() -> None:
    raw = [["Tytuł", *[None] * 7], [None, "a", None, None, "b", None, None, None]]
    table = pdflib.table_to_markdown(raw)
    assert table is not None and table.layout
    assert table.markdown == "- Tytuł\n- a | b"


def test_empty_table() -> None:
    assert pdflib.table_to_markdown([[None, ""], ["", None]]) is None


# --- całe pliki ---


@needs_pdf
def test_read_pdf_tables_and_text_in_order() -> None:
    result = pdflib.read_pdf(DATA / "cennik.pdf")
    md = result.markdown()
    assert md.startswith("# cennik.pdf (strony 1-3 z 3)")
    page1, page2, page3 = md.split("## Strona ")[1:]
    assert "Cennik — zażółć gęślą jaźń" in page1
    assert page1.index("Cennik") < page1.index("| Lp. | Towar | Cena netto | Cena brutto |")
    assert "| 1. | Żółć gęślą 1 | 10 zł | 12 zł |" in page1
    # Tabela przechodzi na stronę 2 bez powtórzonego nagłówka: nagłówek przeniesiony.
    assert "(ciąg dalszy tabeli ze strony 1)" in page2
    assert "| Lp. | Towar | Cena netto | Cena brutto |" in page2
    assert "| 60. | Żółć gęślą 60 | 600 zł | 720 zł |" in page2
    # Tekst pod tabelą, po niej.
    assert page2.index("| 60.") < page2.index("Ceny zawierają VAT")
    assert "Koniec cennika." in page3
    assert not result.skipped and not result.scanned


@needs_pdf
def test_read_pdf_page_range_and_limit() -> None:
    result = pdflib.read_pdf(DATA / "cennik.pdf", "2-3")
    assert [p.number for p in result.pages] == [2, 3]
    # Bez poprzedniej strony nie ma czego kontynuować.
    assert "ciąg dalszy" not in result.markdown()

    short = pdflib.read_pdf(DATA / "cennik.pdf", max_chars=100)
    assert [p.number for p in short.pages] == [1]
    assert short.skipped == [2, 3]
    assert 'pages="2-3"' in short.markdown()


@needs_pdf
def test_read_pdf_scan_password_and_missing(tmp_path: Path) -> None:
    scan = pdflib.read_pdf(DATA / "skan.pdf")
    assert scan.scanned == [1]
    assert "bez warstwy tekstu" in scan.markdown()
    with pytest.raises(pdflib.PdfError, match="hasłem"):
        pdflib.read_pdf(DATA / "haslo.pdf")
    with pytest.raises(pdflib.PdfError, match="Nie ma pliku"):
        pdflib.read_pdf(tmp_path / "brak.pdf")
    bad = tmp_path / "zly.pdf"
    bad.write_text("to nie jest PDF", encoding="utf-8")
    with pytest.raises(pdflib.PdfError, match="Nie udało się otworzyć"):
        pdflib.read_pdf(bad)


def test_require_without_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdflib, "available", lambda: False)
    with pytest.raises(pdflib.PdfError) as info:
        pdflib.read_pdf(DATA / "cennik.pdf")
    assert "[pdf]" in (info.value.hint or "")


# --- profil, @plik.pdf, narzędzie agenta ---


def test_profile_pdf_mode() -> None:
    assert Profile("a", provider="openai").pdf_mode() == "model"
    assert Profile("a", provider="anthropic").pdf_mode() == "model"
    assert Profile("a", provider="mistral").pdf_mode() == "text"
    local = Profile("a", provider="openai-compatible", base_url="http://x/v1")
    assert local.pdf_mode() == "text"
    assert Profile("a", provider="openai", pdf="text").pdf_mode() == "text"
    assert Profile("a", provider="openai-compatible", pdf="model").pdf_mode() == "model"
    with pytest.raises(ConfigError, match="pdf"):
        validate_profile(Profile("a", pdf="ocr"))


def test_mention_points_to_read_pdf(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shutil.copy(DATA / "cennik.pdf", workspace / "cennik.pdf")
    local = Profile("l", provider="openai-compatible", base_url="http://x/v1")
    monkeypatch.setattr(pdflib, "available", lambda: True)
    assert mentions.pdf_reader(local) == "read_pdf"
    assert mentions.pdf_reader(Profile("o")) == "read_file"
    expanded = mentions.expand("streść @cennik.pdf", workspace, pdf_tool="read_pdf")
    assert 'read_pdf("/cennik.pdf")' in expanded.text
    assert "przez read_pdf" in expanded.notes()[0]

    monkeypatch.setattr(pdflib, "available", lambda: False)
    assert mentions.pdf_reader(local) is None
    expanded = mentions.expand("streść @cennik.pdf", workspace, pdf_tool=None)
    assert not expanded.attachments
    assert "[pdf]" in expanded.skipped[0].reason


def test_resolve_virtual(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ext = tmp_path / "ext"
    ws.mkdir()
    ext.mkdir()
    security = SecuritySettings(dirs=(ExtraDir(path=ext, write=False, name="faktury"),))
    assert resolve_virtual("/dane/a.pdf", ws, security) == ws.resolve() / "dane" / "a.pdf"
    assert resolve_virtual("dane\\a.pdf", ws, security) == ws.resolve() / "dane" / "a.pdf"
    assert resolve_virtual("/zewn/faktury/f.pdf", ws, security) == ext.resolve() / "f.pdf"
    for bad in ("/../x.pdf", "/zewn/faktury/../../x.pdf", "~/x.pdf"):
        with pytest.raises(ValueError):
            resolve_virtual(bad, ws, security)


def test_pdf_note() -> None:
    text = AgentOptions(workspace=Path("."), pdf_mode="text")
    model = AgentOptions(workspace=Path("."), pdf_mode="model")
    assert "wyłącznie narzędziem read_pdf" in pdf_note(text, True)
    assert "[pdf]" in pdf_note(text, False)
    assert "read_pdf" in pdf_note(model, True)
    assert pdf_note(model, False) == ""


@needs_pdf
def test_pdf_tool_errors(workspace: Path) -> None:
    tool = pdf_tool(workspace, AgentOptions(workspace=workspace))
    assert "nie ma pliku" in tool.invoke({"file_path": "/brak.pdf"})
    assert "poza workspace" in tool.invoke({"file_path": "/../x.pdf"})
    shutil.copy(DATA / "cennik.pdf", workspace / "c.pdf")
    assert "Nieprawidłowy zakres" in tool.invoke({"file_path": "/c.pdf", "pages": "x"})


@needs_pdf
def test_agent_reads_pdf(workspace: Path) -> None:
    (workspace / "dane").mkdir()
    shutil.copy(DATA / "cennik.pdf", workspace / "dane" / "cennik.pdf")
    model = fake_model(
        tool_call("read_pdf", file_path="/dane/cennik.pdf", pages="2"),
        "Na stronie 2 jest koniec cennika.",
    )
    agent = build_agent(model, AgentOptions(workspace=workspace, pdf_mode="text"))
    state = agent.invoke({"messages": [{"role": "user", "content": "x"}]})
    out = [str(m.content) for m in state["messages"] if isinstance(m, ToolMessage)]
    assert out[0].startswith("# /dane/cennik.pdf (strony 2 z 3)")
    assert "| 60. | Żółć gęślą 60 | 600 zł | 720 zł |" in out[0]
