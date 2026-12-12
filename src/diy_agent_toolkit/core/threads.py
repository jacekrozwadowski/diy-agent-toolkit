"""Zapisane rozmowy (wątki) w SQLite (F-21).

Jeden plik ``~/.diy/threads.sqlite`` trzyma:

- stan rozmów zapisywany przez checkpointer LangGraph (``SqliteSaver``),
- tabelę ``diy_threads`` z opisem wątków: workspace, tytuł, profil, model, daty.

SQLite jest wbudowany w Pythona, więc nie trzeba niczego instalować (N-03).
"""

from __future__ import annotations

import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from diy_agent_toolkit.core.config import diy_home
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

THREADS_FILE = "threads.sqlite"
TITLE_LENGTH = 60

_SCHEMA = """
CREATE TABLE IF NOT EXISTS diy_threads (
    id TEXT PRIMARY KEY,
    workspace TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    profile TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS diy_threads_ws ON diy_threads (workspace, updated_at);
"""


def threads_path() -> Path:
    return diy_home() / THREADS_FILE


def new_thread_id() -> str:
    return uuid.uuid4().hex[:12]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def make_title(text: str) -> str:
    """Tytuł wątku z pierwszej wiadomości: jedna linia, przycięta."""
    line = " ".join(text.split())
    if len(line) > TITLE_LENGTH:
        line = line[: TITLE_LENGTH - 1].rstrip() + "…"
    return line


@dataclass(frozen=True)
class ThreadInfo:
    id: str
    workspace: str
    title: str
    profile: str
    model: str
    created_at: str
    updated_at: str

    def when(self) -> str:
        """Data ostatniej zmiany w czasie lokalnym, np. ``2026-12-05 14:03``."""
        try:
            stamp = datetime.fromisoformat(self.updated_at).astimezone()
        except ValueError:
            return self.updated_at
        return stamp.strftime("%Y-%m-%d %H:%M")


class ThreadStore:
    """Wątki rozmów i checkpointer LangGraph we wspólnym pliku SQLite.

    Połączenie jest współdzielone między wątkami (TUI uruchamia agenta w tle),
    dlatego operacje na tabeli wątków chroni blokada.
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or threads_path()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
        except sqlite3.Error as exc:
            raise ConfigError(
                tr("Nie mogę otworzyć pliku rozmów {path}: {exc}").format(path=self.path, exc=exc),
                hint=tr(
                    "Sprawdź uprawnienia do katalogu albo ustaw inny katalog zmienną DIY_HOME."
                ),
            ) from exc
        self._lock = threading.Lock()
        self._saver: Any | None = None

    @property
    def checkpointer(self) -> Any:
        """``SqliteSaver`` na tym samym połączeniu (import leniwy, N-10)."""
        if self._saver is None:
            from langgraph.checkpoint.sqlite import SqliteSaver

            self._saver = SqliteSaver(self._conn)
            self._saver.setup()
        return self._saver

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> ThreadStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- tabela wątków -------------------------------------------------------------

    def touch(
        self,
        thread_id: str,
        workspace: Path,
        *,
        title: str = "",
        profile: str = "",
        model: str = "",
    ) -> None:
        """Tworzy wpis wątku albo odświeża datę, profil i model (tytuł ustawia się raz)."""
        now = _now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO diy_threads
                    (id, workspace, title, profile, model, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = CASE WHEN diy_threads.title = '' THEN excluded.title
                                 ELSE diy_threads.title END,
                    profile = excluded.profile,
                    model = excluded.model,
                    updated_at = excluded.updated_at
                """,
                (thread_id, str(workspace), make_title(title), profile, model, now, now),
            )
            self._conn.commit()

    def get(self, thread_id: str) -> ThreadInfo | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, workspace, title, profile, model, created_at, updated_at "
                "FROM diy_threads WHERE id = ?",
                (thread_id,),
            ).fetchone()
        return ThreadInfo(*row) if row else None

    def find(self, prefix: str, workspace: Path | None = None) -> ThreadInfo:
        """Wątek po identyfikatorze lub jego początku (jak skrócony hash w git)."""
        prefix = prefix.strip()
        exact = self.get(prefix)
        if exact is not None:
            return exact
        matches = [t for t in self.list(workspace, limit=None) if t.id.startswith(prefix)]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise ConfigError(
                tr("Nie ma rozmowy {prefix!r}.").format(prefix=prefix),
                hint=tr("Lista rozmów: diy threads (albo /resume w czacie)."),
            )
        raise ConfigError(
            tr("Identyfikator {prefix!r} pasuje do kilku rozmów.").format(prefix=prefix),
            hint=tr("Podaj dłuższy początek."),
        )

    def list(self, workspace: Path | None = None, limit: int | None = 20) -> list[ThreadInfo]:
        """Wątki od najnowszego; ``workspace=None`` zwraca wszystkie."""
        sql = "SELECT id, workspace, title, profile, model, created_at, updated_at FROM diy_threads"
        params: list[Any] = []
        if workspace is not None:
            sql += " WHERE workspace = ?"
            params.append(str(workspace))
        sql += " ORDER BY updated_at DESC, rowid DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [ThreadInfo(*row) for row in rows]

    def latest(self, workspace: Path) -> ThreadInfo | None:
        found = self.list(workspace, limit=1)
        return found[0] if found else None

    def delete(self, thread_id: str) -> None:
        """Usuwa wątek razem z zapisanym stanem rozmowy."""
        self.checkpointer.delete_thread(thread_id)
        with self._lock:
            self._conn.execute("DELETE FROM diy_threads WHERE id = ?", (thread_id,))
            self._conn.commit()
