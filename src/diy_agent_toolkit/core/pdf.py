"""Lokalne czytanie PDF jako Markdown (F-18, narzędzie ``read_pdf``, dodatek ``[pdf]``).

To zapas dla modeli, które nie czytają PDF-ów same (modele lokalne, słabsze modele):
zamiast pliku model dostaje tekst. Zasady:

- pypdfium2 szybko czyta tekst strony i sprawdza, czy strona ma linie lub ramki,
- tylko strony z liniami idą do pdfplumber, który wykrywa tabele z ramkami
  i zamienia je na tabele Markdown (scalenia w nagłówku łączone, pierwsza kolumna
  wypełniana w dół),
- tekst poza tabelami trafia do wyniku w kolejności od góry strony,
- tabela kontynuowana na kolejnej stronie bez powtórzonego nagłówka dostaje nagłówek
  z poprzedniej strony,
- strona bez warstwy tekstu (skan) daje komunikat zamiast treści (bez OCR).

Moduł nie importuje LangChain. Biblioteki PDF importuje dopiero przy czytaniu.
"""

from __future__ import annotations

import importlib.util
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from diy_agent_toolkit.core.errors import DiyError
from diy_agent_toolkit.i18n import tr

PDF_EXTRA = "pdf"
INSTALL_HINT = 'pip install "diy-agent-toolkit[pdf]"'
# Domyślny limit znaków wyniku: słabsze modele mają mały kontekst. Kolejne strony
# model doczyta, podając zakres stron.
DEFAULT_MAX_CHARS = 40_000
# Tabela z wieloma kolumnami, w większości pustymi, to zwykle układ strony (formularz),
# a nie dane: zapisujemy ją jako listę wierszy.
_LAYOUT_MIN_COLS = 7
_LAYOUT_EMPTY_SHARE = 0.5
# Tolerancja (pt) przy porównaniu położenia kolumn tabel na sąsiednich stronach.
_COLUMN_TOLERANCE = 3.0
# Tyle linii tekstu nad tabelą (np. nagłówek strony) nie przeszkadza w uznaniu jej
# za ciąg dalszy tabeli z poprzedniej strony.
_CONTINUATION_MAX_LINES_ABOVE = 3


class PdfError(DiyError):
    """PDF nie do odczytania (brak pliku, hasło, uszkodzony plik, zły zakres stron)."""


def available() -> bool:
    """Czy dodatek ``[pdf]`` jest zainstalowany (bez importu bibliotek)."""
    return all(importlib.util.find_spec(m) is not None for m in ("pypdfium2", "pdfplumber"))


def require() -> None:
    if not available():
        raise PdfError(
            tr("Czytanie PDF wymaga dodatku [pdf] (pypdfium2 i pdfplumber)."),
            hint=tr("Zainstaluj: {INSTALL_HINT}").format(INSTALL_HINT=INSTALL_HINT),
        )


# --- zakres stron ---


def parse_pages(spec: str | None, count: int) -> list[int]:
    """Numery stron (od 1) z zapisu ``"1-3,5,10-"``. ``None`` lub pusty = wszystkie.

    ``"-3"`` to strony 1-3, ``"10-"`` to od 10 do końca. Strony poza dokumentem są błędem.
    """
    if spec is None or not str(spec).strip():
        return list(range(1, count + 1))
    pages: list[int] = []
    for raw in str(spec).replace(";", ",").split(","):
        part = raw.strip().replace("\u2013", "-")  # półpauza
        if not part:
            continue
        match = re.fullmatch(r"(\d*)\s*-\s*(\d*)|(\d+)", part)
        if not match or part == "-":
            raise PdfError(
                tr("Nieprawidłowy zakres stron: {part!r}.").format(part=part),
                hint=tr('Podaj np. "3", "1-5", "2,4,7-9" albo "10-" (od 10 do końca).'),
            )
        if match.group(3):
            start = end = int(match.group(3))
        else:
            start = int(match.group(1) or 1)
            end = int(match.group(2) or count)
        if start < 1 or end > count or start > end:
            raise PdfError(
                tr("Zakres stron {part!r} wykracza poza dokument (strony 1-{count}).").format(
                    part=part, count=count
                ),
            )
        pages.extend(range(start, end + 1))
    return list(dict.fromkeys(pages))


def format_ranges(pages: Sequence[int]) -> str:
    """``[1, 2, 3, 5]`` -> ``"1-3, 5"``."""
    out: list[str] = []
    run: list[int] = []
    for n in sorted(set(pages)):
        if run and n == run[-1] + 1:
            run.append(n)
            continue
        if run:
            out.append(str(run[0]) if len(run) == 1 else f"{run[0]}-{run[-1]}")
        run = [n]
    if run:
        out.append(str(run[0]) if len(run) == 1 else f"{run[0]}-{run[-1]}")
    return ", ".join(out)


# --- tabele ---


def _cell(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _md_cell(value: str | None) -> str:
    return (value or "").replace("|", "\\|")


@dataclass
class TableMd:
    """Tabela zamieniona na Markdown oraz to, co potrzebne do sklejania stron."""

    markdown: str
    columns: list[str] = field(default_factory=list)
    header_rows: list[list[str | None]] = field(default_factory=list)
    layout: bool = False


def _is_layout(rows: list[list[str | None]]) -> bool:
    cells = [c for r in rows for c in r]
    if not rows or len(rows[0]) < _LAYOUT_MIN_COLS or not cells:
        return False
    return sum(c is None for c in cells) / len(cells) > _LAYOUT_EMPTY_SHARE


def _layout_md(rows: list[list[str | None]]) -> str:
    lines = []
    for row in rows:
        cells = list(dict.fromkeys(c for c in row if c))
        if cells:
            lines.append("- " + " | ".join(_md_cell(c) for c in cells))
    return "\n".join(lines)


def _header_size(rows: list[list[str | None]]) -> int:
    """Liczba wierszy nagłówka: kolejne wiersze z pustymi dwiema pierwszymi komórkami
    (a niepustymi dalej) to dalsze poziomy nagłówka ze scaleniami."""
    size = 1
    if len(rows[0]) < 2:
        return size
    while size < len(rows):
        row = rows[size]
        if row[0] is None and row[1] is None and any(c is not None for c in row):
            size += 1
        else:
            break
    return size


def _columns(header: list[list[str | None]], raw_first: Sequence[Any]) -> list[str]:
    rows = [r[:] for r in header]
    # Scalenie poziome w pierwszym wierszu nagłówka: pusta komórka przejmuje wartość z lewej.
    first = rows[0]
    for i in range(1, len(first)):
        if first[i] is None and raw_first[i] is None:
            first[i] = first[i - 1]
    return [" ".join(dict.fromkeys(c for c in col if c)) for col in zip(*rows, strict=True)]


def _body_md(columns: list[str], body: list[list[str | None]]) -> str:
    rows = [r[:] for r in body]
    # Scalenie pionowe w pierwszej kolumnie (np. numer pozycji): wypełnij w dół.
    for i in range(1, len(rows)):
        if rows[i] and rows[i][0] is None and any(rows[i][1:]):
            rows[i][0] = rows[i - 1][0]
    lines = [
        "| " + " | ".join(_md_cell(c) for c in columns) + " |",
        "|" + "---|" * len(columns),
    ]
    lines += ["| " + " | ".join(_md_cell(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


def _key(value: str | None) -> str:
    return re.sub(r"[\W_]+", "", value or "").lower()


def _same_header(rows: list[list[str | None]], header: list[list[str | None]]) -> bool:
    """Czy wiersze powtarzają nagłówek z poprzedniej strony (drobne różnice, np. przypis
    "5)" zamiast "5", nie przeszkadzają)."""
    if len(rows) != len(header):
        return False
    pairs = [
        (_key(a), _key(b))
        for ra, rb in zip(rows, header, strict=True)
        for a, b in zip(ra, rb, strict=False)
    ]
    filled = [(a, b) for a, b in pairs if a or b]
    if not filled:
        return False
    same = sum(1 for a, b in filled if a == b or (a and b and (a.startswith(b) or b.startswith(a))))
    return same / len(filled) >= 0.8


def table_to_markdown(
    raw: Sequence[Sequence[Any]], continues: TableMd | None = None
) -> TableMd | None:
    """Tabela z pdfplumber (wiersze, ``None`` w scalonych komórkach) jako Markdown.

    ``continues``: tabela z poprzedniej strony, której ta jest ciągiem dalszym. Gdy
    pierwszy wiersz nie powtarza jej nagłówka, wszystkie wiersze idą do treści pod
    nagłówkiem z poprzedniej strony.
    """
    rows = [[_cell(c) for c in r] for r in raw if r]
    rows = [r for r in rows if any(c is not None for c in r)]
    if not rows:
        return None
    width = max(len(r) for r in rows)
    rows = [r + [None] * (width - len(r)) for r in rows]
    if _is_layout(rows):
        return TableMd(_layout_md(rows), layout=True)
    if continues is not None and not continues.layout and len(continues.columns) == width:
        size = len(continues.header_rows)
        # Nagłówek powtórzony na nowej stronie pomijamy; bez niego wszystko to treść.
        body = rows[size:] if _same_header(rows[:size], continues.header_rows) else rows
        if not body:
            return None
        return TableMd(
            _body_md(continues.columns, body),
            columns=continues.columns,
            header_rows=continues.header_rows,
        )
    size = _header_size(rows)
    header = rows[:size]
    raw_first = list(raw[0]) + [None] * (width - len(raw[0]))
    columns = _columns(header, raw_first)
    return TableMd(_body_md(columns, rows[size:]), columns=columns, header_rows=header)


# --- strony ---


@dataclass
class _Table:
    bbox: tuple[float, float, float, float]
    xs: list[float]
    raw: list[list[Any]]
    md: TableMd | None = None


@dataclass
class PageResult:
    number: int
    text: str
    scanned: bool = False


@dataclass
class PdfResult:
    """Wynik czytania: Markdown, przeczytane strony i strony pominięte przez limit."""

    path: Path
    page_count: int
    pages: list[PageResult] = field(default_factory=list)
    skipped: list[int] = field(default_factory=list)

    @property
    def scanned(self) -> list[int]:
        return [p.number for p in self.pages if p.scanned]

    def markdown(self, title: str | None = None) -> str:
        name = title or self.path.name
        read = format_ranges([p.number for p in self.pages]) or tr("brak")
        parts = [
            tr("# {name} (strony {read} z {page_count})").format(
                name=name, read=read, page_count=self.page_count
            )
        ]
        for page in self.pages:
            parts.append(
                tr("## Strona {number}\n\n{text}")
                .format(number=page.number, text=page.text)
                .rstrip()
            )
        if self.skipped:
            parts.append(
                tr(
                    "[Pominięto strony {format_ranges} (limit długości wyniku). "
                    'Doczytaj je, podając pages="{replace}".]'
                ).format(
                    format_ranges=format_ranges(self.skipped),
                    replace=format_ranges(self.skipped).replace(" ", ""),
                )
            )
        return "\n\n".join(parts) + "\n"


def _clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    lines = [line.rstrip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _has_paths(page: Any) -> bool:
    """Czy strona ma linie lub prostokąty (kandydat na tabele), wg pypdfium2."""
    import pypdfium2.raw as pdfium_c

    for _ in page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_PATH,)):
        return True
    return False


def _has_images(page: Any) -> bool:
    import pypdfium2.raw as pdfium_c

    for _ in page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,)):
        return True
    return False


def _column_xs(table: Any) -> list[float]:
    """Lewe krawędzie kolumn tabeli (do rozpoznania ciągu dalszego na kolejnej stronie)."""
    return sorted({round(float(c[0]), 1) for c in table.cells})


def _same_columns(a: list[float], b: list[float]) -> bool:
    return len(a) == len(b) and all(
        abs(x - y) <= _COLUMN_TOLERANCE for x, y in zip(a, b, strict=True)
    )


def _crop_text(page: Any, top: float, bottom: float) -> str:
    if bottom - top < 1:
        return ""
    region = page.crop((0, max(0.0, top), page.width, min(float(page.height), bottom)))
    return _clean(region.extract_text() or "")


class _Reader:
    """Czyta strony po kolei i pamięta ostatnią tabelę (ciąg dalszy na kolejnej stronie)."""

    def __init__(self, path: Path) -> None:
        import pdfplumber
        import pypdfium2 as pdfium

        try:
            self.doc = pdfium.PdfDocument(str(path))
        except pdfium.PdfiumError as exc:
            message = str(exc)
            if "password" in message.lower():
                raise PdfError(
                    tr("Plik {name} jest chroniony hasłem.").format(name=path.name),
                    hint=tr("Zapisz go bez hasła i spróbuj ponownie."),
                ) from None
            raise PdfError(
                tr("Nie udało się otworzyć {name} jako PDF: {message}").format(
                    name=path.name, message=message
                )
            ) from None
        self.path = path
        self._plumber_mod = pdfplumber
        self._plumber: Any = None
        # Ostatnia tabela poprzedniej przeczytanej strony (jeśli kończyła stronę).
        self._last: tuple[int, _Table] | None = None

    def close(self) -> None:
        if self._plumber is not None:
            self._plumber.close()
        self.doc.close()

    @property
    def page_count(self) -> int:
        return len(self.doc)

    def _plumber_page(self, number: int) -> Any:
        if self._plumber is None:
            self._plumber = self._plumber_mod.open(str(self.path))
        return self._plumber.pages[number - 1]

    def page(self, number: int) -> PageResult:
        pdfium_page = self.doc[number - 1]
        try:
            textpage = pdfium_page.get_textpage()
            try:
                plain = _clean(textpage.get_text_bounded())
            finally:
                textpage.close()
            if not plain:
                scanned = _has_images(pdfium_page)
                self._last = None
                text = (
                    tr(
                        "[Strona bez warstwy tekstu (skan lub obraz); read_pdf nie "
                        "rozpoznaje tekstu z obrazów.]"
                    )
                    if scanned
                    else ""
                )
                return PageResult(number, text, scanned=scanned)
            if not _has_paths(pdfium_page):
                self._last = None
                return PageResult(number, plain)
        finally:
            pdfium_page.close()
        return PageResult(number, self._with_tables(number) or plain)

    def _with_tables(self, number: int) -> str:
        page = self._plumber_page(number)
        try:
            found = page.find_tables() if (page.lines or page.rects) else []
            if not found:
                self._last = None
                return ""
            tables = sorted(
                (_Table(tuple(t.bbox), _column_xs(t), t.extract()) for t in found),
                key=lambda t: t.bbox[1],
            )
            out: list[str] = []
            top = 0.0
            previous = self._last
            for index, table in enumerate(tables):
                above = _crop_text(page, top, table.bbox[1])
                continues = None
                if (
                    index == 0
                    and previous is not None
                    and previous[0] == number - 1
                    and previous[1].md is not None
                    and len([x for x in above.splitlines() if x.strip()])
                    <= _CONTINUATION_MAX_LINES_ABOVE
                    and _same_columns(previous[1].xs, table.xs)
                ):
                    continues = previous[1].md
                table.md = table_to_markdown(table.raw, continues)
                if above:
                    out.append(above)
                if table.md is not None:
                    if continues is not None:
                        out.append(tr("(ciąg dalszy tabeli ze strony {x})").format(x=number - 1))
                    out.append(table.md.markdown)
                top = max(top, table.bbox[3])
            below = _crop_text(page, top, float(page.height))
            if below:
                out.append(below)
            self._last = (number, tables[-1])
            return "\n\n".join(out)
        finally:
            page.flush_cache()


def read_pdf(
    path: Path | str,
    pages: str | None = None,
    *,
    max_chars: int | None = DEFAULT_MAX_CHARS,
) -> PdfResult:
    """Czyta PDF jako Markdown. ``pages`` to zakres stron (np. ``"1-3,7"``).

    Gdy wynik przekroczy ``max_chars``, kolejne strony są pomijane (lista w ``skipped``),
    ale zawsze czytana jest co najmniej jedna strona.
    """
    require()
    path = Path(path)
    if not path.is_file():
        raise PdfError(tr("Nie ma pliku {path}.").format(path=path))
    reader = _Reader(path)
    try:
        wanted = parse_pages(pages, reader.page_count)
        result = PdfResult(path=path, page_count=reader.page_count)
        total = 0
        for i, number in enumerate(wanted):
            page = reader.page(number)
            size = len(page.text) + 20
            if max_chars and result.pages and total + size > max_chars:
                result.skipped = wanted[i:]
                break
            result.pages.append(page)
            total += size
        return result
    finally:
        reader.close()
