"""Wskazywanie plików w wiadomości przez ``@ścieżka`` (F-07).

``Popraw literówki w @docs/plan.md`` dołącza treść pliku do wiadomości dla agenta,
więc agent nie musi go najpierw czytać narzędziem. Zasady:

- tylko pliki z katalogu roboczego (workspace); ``..`` i ścieżki spoza niego są pomijane,
- nigdy pliki z sekretami (``.env``, ``.env.*``), tak jak w uprawnieniach agenta (N-20),
- obrazy i PDF-y nie są wklejane: wiadomość wskazuje je agentowi, a ten czyta je
  narzędziem ``read_file`` (deepagents przekazuje modelowi ich zawartość),
- inne pliki binarne i zbyt duże są pomijane z czytelnym powodem,
- ``@katalog/`` dołącza listę plików w katalogu (bez ich treści),
- ścieżkę ze spacjami ujmij w cudzysłów: ``@"moje notatki.md"``,
- adresy e-mail (``jan@firma.pl``) nie są traktowane jako ścieżki.

Moduł nie importuje LangChain, więc nadaje się też do podpowiedzi w interfejsie.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from diy_agent_toolkit.i18n import tr

MAX_FILE_BYTES = 100_000
MAX_TOTAL_BYTES = 300_000
MAX_DIR_ENTRIES = 200
MAX_SCAN_FILES = 5_000

# Katalogi, których nie pokazujemy w podpowiedziach ani w listach katalogów.
SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".idea",
        ".vscode",
        "dist",
        "build",
        ".diy-tmp",
    }
)

# ``@`` na początku tekstu albo po spacji / nawiasie / cudzysłowie, więc e-mail nie pasuje.
_MENTION = re.compile(r"""(?<![^\s(\[{,;"'`])@(?:"(?P<quoted>[^"\n]+)"|(?P<bare>[^\s"'`]+))""")
_TRAILING = ".,;:!?)]}>"

# Pliki, które ``read_file`` oddaje modelowi jako obraz lub dokument (nie jako tekst).
MEDIA_KINDS = {
    ".png": "obraz",
    ".jpg": "obraz",
    ".jpeg": "obraz",
    ".gif": "obraz",
    ".webp": "obraz",
    ".pdf": "PDF",
}


ATTACHMENTS_MARKER = tr(
    "\n\n---\nPliki wskazane przez użytkownika (@ścieżka), stan z chwili wysłania:\n\n"
)


def strip_attachments(text: str) -> str:
    """Treść wiadomości bez dołączonych plików (do pokazania w historii rozmowy)."""
    return text.split(ATTACHMENTS_MARKER, 1)[0]


def is_secret(name: str) -> bool:
    """``.env`` i ``.env.cokolwiek`` (np. ``.env.local``)."""
    return name == ".env" or name.startswith(".env.")


@dataclass(frozen=True)
class Attachment:
    """Dołączony plik albo katalog (ścieżka względem workspace, z ``/`` na początku)."""

    path: str
    content: str
    size: int
    is_dir: bool = False
    # „obraz” albo „PDF”: treści nie wklejamy, agent czyta plik narzędziem read_file
    # (PDF przy modelu bez obsługi PDF-ów: read_pdf, F-18).
    media: str = ""
    reader: str = "read_file"


@dataclass(frozen=True)
class Skipped:
    path: str
    reason: str


@dataclass
class Expanded:
    """Wynik rozwinięcia wiadomości."""

    text: str
    attachments: list[Attachment] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.attachments)

    def notes(self) -> list[str]:
        """Krótkie komunikaty dla użytkownika, po jednym na wzmiankę."""
        lines = []
        for item in self.attachments:
            if item.is_dir:
                kind = tr("katalog")
            elif item.media:
                size = human_size(item.size)
                kind = tr("{media}, {size}; agent odczyta go przez {reader}").format(
                    media=tr(item.media), size=size, reader=item.reader
                )
            else:
                kind = human_size(item.size)
            lines.append(tr("Dołączono {path} ({kind})").format(path=item.path, kind=kind))
        for skipped in self.skipped:
            lines.append(
                tr("Pominięto @{path}: {reason}").format(path=skipped.path, reason=skipped.reason)
            )
        return lines


def human_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    return f"{size / 1024:.1f} KB".replace(".", ",")


def find_mentions(text: str) -> list[str]:
    """Ścieżki wskazane w tekście, bez powtórzeń, w kolejności wystąpienia."""
    found: list[str] = []
    for match in _MENTION.finditer(text):
        raw = match.group("quoted") or match.group("bare") or ""
        if match.group("bare"):
            raw = raw.rstrip(_TRAILING)
        if raw and raw not in found:
            found.append(raw)
    return found


def _resolve(workspace: Path, raw: str) -> Path | None:
    rel = raw.replace("\\", "/").lstrip("/")
    candidate = (workspace / rel).resolve() if rel else workspace
    if candidate != workspace and workspace not in candidate.parents:
        return None
    return candidate


def _display(workspace: Path, path: Path) -> str:
    rel = path.relative_to(workspace).as_posix()
    return "/" + rel if rel != "." else "/"


def _looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _dir_listing(workspace: Path, directory: Path) -> str:
    entries = []
    try:
        children = sorted(directory.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError:
        return ""
    for child in children:
        if is_secret(child.name) or (child.is_dir() and child.name in SKIP_DIRS):
            continue
        entries.append(_display(workspace, child) + ("/" if child.is_dir() else ""))
        if len(entries) >= MAX_DIR_ENTRIES:
            entries.append(
                tr("… (więcej niż {MAX_DIR_ENTRIES} pozycji)").format(
                    MAX_DIR_ENTRIES=MAX_DIR_ENTRIES
                )
            )
            break
    return "\n".join(entries)


def pdf_reader(profile: Any) -> str | None:
    """Narzędzie, którym agent ma czytać PDF-y wskazane przez ``@`` (F-18).

    ``read_file`` dla modeli czytających PDF same, ``read_pdf`` dla pozostałych (gdy jest
    dodatek [pdf]), ``None``, gdy model PDF-a nie odczyta.
    """
    if profile.pdf_mode() != "text":
        return "read_file"
    from diy_agent_toolkit.core import pdf

    return "read_pdf" if pdf.available() else None


def expand(text: str, workspace: Path, pdf_tool: str | None = "read_file") -> Expanded:
    """Dołącza do wiadomości treść plików wskazanych przez ``@ścieżka``.

    ``pdf_tool``: narzędzie do PDF-ów (``read_file`` albo ``read_pdf``); ``None``, gdy
    model nie czyta PDF-ów i nie ma dodatku [pdf].
    """
    workspace = workspace.resolve()
    result = Expanded(text=text)
    total = 0
    for raw in find_mentions(text):
        path = _resolve(workspace, raw)
        if path is None:
            result.skipped.append(Skipped(raw, tr("poza katalogiem roboczym")))
            continue
        if any(is_secret(part) for part in path.relative_to(workspace).parts):
            result.skipped.append(Skipped(raw, tr("plik z sekretami (.env) jest niedostępny")))
            continue
        if not path.exists():
            # Np. „@wszyscy” albo dekorator w kodzie: zostawiamy tekst bez zmian.
            if "/" in raw or "." in raw:
                result.skipped.append(Skipped(raw, tr("nie ma takiego pliku")))
            continue
        shown = _display(workspace, path)
        if path.is_dir():
            listing = _dir_listing(workspace, path)
            result.attachments.append(Attachment(shown, listing, len(listing), is_dir=True))
            continue
        media = MEDIA_KINDS.get(path.suffix.lower())
        reader = "read_file"
        if media == "PDF":
            if pdf_tool is None:
                result.skipped.append(
                    Skipped(
                        raw,
                        tr(
                            "ten model nie czyta PDF-ów; zainstaluj dodatek: pip install "
                            '"diy-agent-toolkit[pdf]"'
                        ),
                    )
                )
                continue
            reader = pdf_tool
        if media:
            try:
                size = path.stat().st_size
            except OSError as exc:
                result.skipped.append(
                    Skipped(raw, tr("nie da się odczytać ({x})").format(x=exc.strerror or exc))
                )
                continue
            note = tr(
                "{capitalize} ({lstrip}, {human_size}); treść nie jest wklejona. "
                'Odczytaj plik narzędziem {reader}("{shown}").'
            ).format(
                capitalize=tr(media).capitalize(),
                lstrip=path.suffix.lower().lstrip("."),
                human_size=human_size(size),
                reader=reader,
                shown=shown,
            )
            result.attachments.append(Attachment(shown, note, size, media=media, reader=reader))
            continue
        try:
            size = path.stat().st_size
            if size > MAX_FILE_BYTES:
                limit = human_size(MAX_FILE_BYTES)
                result.skipped.append(
                    Skipped(
                        raw,
                        tr(
                            "za duży ({human_size}, limit {limit}); agent może go przeczytać "
                            "narzędziem read_file"
                        ).format(human_size=human_size(size), limit=limit),
                    )
                )
                continue
            if total + size > MAX_TOTAL_BYTES:
                result.skipped.append(
                    Skipped(
                        raw,
                        tr("łączny limit dołączonych plików ({human_size})").format(
                            human_size=human_size(MAX_TOTAL_BYTES)
                        ),
                    )
                )
                continue
            data = path.read_bytes()
        except OSError as exc:
            result.skipped.append(
                Skipped(raw, tr("nie da się odczytać ({x})").format(x=exc.strerror or exc))
            )
            continue
        if _looks_binary(data):
            result.skipped.append(Skipped(raw, tr("plik binarny")))
            continue
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            content = data.decode("cp1250", errors="replace")
        # Końce linii jak w trybie tekstowym Pythona: CRLF (Windows) i CR → LF.
        content = content.replace("\r\n", "\n").replace("\r", "\n")
        total += size
        result.attachments.append(Attachment(shown, content, size))

    if result.attachments:
        blocks = []
        for item in result.attachments:
            tag = "directory" if item.is_dir else "file"
            kind = ' type="image"' if item.media == "obraz" else ' type="pdf"' if item.media else ""
            blocks.append(f'<{tag} path="{item.path}"{kind}>\n{item.content.rstrip()}\n</{tag}>')
        result.text = text.rstrip() + ATTACHMENTS_MARKER + "\n\n".join(blocks)
    return result


# --- podpowiedzi ---------------------------------------------------------------------


def workspace_files(workspace: Path, limit: int = MAX_SCAN_FILES) -> list[str]:
    """Pliki i katalogi workspace (względne, z ``/`` dla katalogów), bez śmieci i sekretów."""
    workspace = workspace.resolve()
    found: list[str] = []
    for root, dirs, files in os.walk(workspace):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.endswith(".egg-info"))
        base = Path(root).relative_to(workspace)
        for name in dirs:
            found.append((base / name).as_posix() + "/")
        for name in sorted(files):
            if not is_secret(name):
                found.append((base / name).as_posix())
        if len(found) >= limit:
            break
    return found[:limit]


def complete(prefix: str, candidates: list[str], limit: int = 10) -> list[str]:
    """Podpowiedzi dla wpisanego fragmentu: najpierw początek ścieżki, potem nazwy pliku,
    na końcu dowolne wystąpienie (bez rozróżniania wielkości liter)."""
    needle = prefix.replace("\\", "/").lstrip("/").lower()
    if not needle:
        top = [c for c in candidates if "/" not in c.rstrip("/")]
        return top[:limit]
    starts, names, contains = [], [], []
    for candidate in candidates:
        low = candidate.lower()
        name = low.rstrip("/").rsplit("/", 1)[-1]
        if low == needle:
            continue  # już wpisane w całości, np. „docs/” po wybraniu katalogu
        if low.startswith(needle):
            starts.append(candidate)
        elif name.startswith(needle):
            names.append(candidate)
        elif needle in low:
            contains.append(candidate)
    ranked = sorted(starts, key=len) + sorted(names, key=len) + sorted(contains, key=len)
    return ranked[:limit]


def format_mention(path: str) -> str:
    """``@ścieżka`` gotowa do wstawienia; ścieżka ze spacją w cudzysłowie."""
    return f'@"{path}"' if " " in path else f"@{path}"
