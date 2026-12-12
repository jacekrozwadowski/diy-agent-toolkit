"""Kalkulator kosztów (F-09): zużycie tokenów i koszt dla każdego profilu i modelu.

Każde wywołanie modelu (czat, ``diy run``, przepływy, serwer MCP, podagenci, ``diy new``)
trafia do tabeli ``diy_usage`` w ``~/.diy/threads.sqlite``: czas, dzień, wątek, źródło,
profil, model i tokeny wejścia, wyjścia oraz z cache. Zapisuje je :class:`UsageRecorder`,
callback LangChain dołączany do modelu w :func:`providers.build_chat_model`.

Ceny są w konfiguracji (``[prices."<model>"]``, USD za 1 mln tokenów), bez wbudowanej
tabeli, bo ceny się zmieniają. Gdy serwer nie podaje użycia (część serwerów lokalnych),
wywołanie jest zapisane jako „brak danych”, a nie zero.

Reset (``/cost reset``, ``diy cost reset``) zapisuje chwilę, od której liczy się koszt.
Historia zostaje, więc ``diy cost --all`` pokazuje wszystko od początku.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

log = logging.getLogger(__name__)

PRICE_KEYS = ("input", "output", "cache_read", "cache_write")
ALL_PROFILES = "*"
MILLION = 1_000_000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS diy_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    thread TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    profile TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    input INTEGER NOT NULL DEFAULT 0,
    output INTEGER NOT NULL DEFAULT 0,
    cache_read INTEGER NOT NULL DEFAULT 0,
    cache_write INTEGER NOT NULL DEFAULT 0,
    missing INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS diy_usage_profile ON diy_usage (profile, ts);
CREATE INDEX IF NOT EXISTS diy_usage_thread ON diy_usage (thread);
CREATE TABLE IF NOT EXISTS diy_usage_resets (
    profile TEXT PRIMARY KEY,
    ts TEXT NOT NULL
);
"""

# Źródło wywołań w tym procesie (chat, run, flow, mcp, new). Jedno polecenie ``diy``
# to jeden proces, a modele działają też w wątkach roboczych, więc zwykła zmienna
# modułu wystarcza (contextvar nie przechodzi do wątków TUI).
_source = {"name": ""}


def set_source(name: str) -> None:
    _source["name"] = name


def current_source() -> str:
    return _source["name"]


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


# --- ceny --------------------------------------------------------------------------


@dataclass(frozen=True)
class Price:
    """Ceny w USD za 1 mln tokenów. Brak ceny cache = cena zwykłego wejścia."""

    input: float = 0.0
    output: float = 0.0
    cache_read: float | None = None
    cache_write: float | None = None


def prices_from_dict(raw: Any, path: Path, base: Mapping[str, Price]) -> dict[str, Price]:
    """Sekcja ``[prices."<model>"]`` z pliku konfiguracji (projekt nadpisuje użytkownika)."""
    if not isinstance(raw, dict):
        raise ConfigError(tr("W pliku {path} sekcja [prices] ma zły format.").format(path=path))
    out = dict(base)
    example = '[prices."gpt-4.1"] input = 2.0, output = 8.0'
    for model, data in raw.items():
        if not isinstance(data, dict):
            raise ConfigError(
                tr("W pliku {path} ceny modelu {model!r} muszą być tabelą TOML.").format(
                    path=path, model=model
                ),
                hint=tr("Np. {example} (USD za 1 mln tokenów).").format(example=example),
            )
        unknown = set(data) - set(PRICE_KEYS)
        if unknown:
            raise ConfigError(
                tr("W pliku {path}, ceny modelu {model!r}: nieznane klucze {x}.").format(
                    path=path, model=model, x=", ".join(sorted(unknown))
                ),
                hint=tr("Dozwolone: {x} (USD za 1 mln tokenów).").format(x=", ".join(PRICE_KEYS)),
            )
        values: dict[str, float] = {}
        for key, value in data.items():
            if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
                raise ConfigError(
                    tr("W pliku {path}, ceny modelu {model!r}: {key} musi być liczbą >= 0.").format(
                        path=path, model=model, key=key
                    )
                )
            values[key] = float(value)
        out[str(model)] = Price(**values)
    return out


# --- liczniki ----------------------------------------------------------------------


@dataclass
class Totals:
    """Suma wywołań jednego profilu i modelu (albo wątku)."""

    profile: str = ""
    model: str = ""
    calls: int = 0
    missing: int = 0
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    since: str | None = None

    @property
    def no_data(self) -> bool:
        """Wszystkie wywołania bez informacji o tokenach („brak danych”)."""
        return self.calls > 0 and self.missing == self.calls

    def add(self, other: Totals) -> None:
        for key in ("calls", "missing", "input", "output", "cache_read", "cache_write"):
            setattr(self, key, getattr(self, key) + getattr(other, key))

    def cost(self, price: Price | None) -> float | None:
        """Koszt w USD; ``None`` gdy nie ma ceny albo danych."""
        if price is None or self.no_data:
            return None
        # LangChain wlicza tokeny z cache do input_tokens (OpenAI i Anthropic).
        plain = max(self.input - self.cache_read - self.cache_write, 0)
        read = price.input if price.cache_read is None else price.cache_read
        write = price.input if price.cache_write is None else price.cache_write
        return (
            plain * price.input
            + self.cache_read * read
            + self.cache_write * write
            + self.output * price.output
        ) / MILLION


def usage_of(message: Any) -> dict[str, int] | None:
    """Tokeny z ``usage_metadata`` wiadomości; ``None`` gdy serwer ich nie podał."""
    usage = getattr(message, "usage_metadata", None)
    if not usage:
        return None
    details = usage.get("input_token_details") or {}
    return {
        "input": int(usage.get("input_tokens", 0) or 0),
        "output": int(usage.get("output_tokens", 0) or 0),
        "cache_read": int(details.get("cache_read", 0) or 0),
        "cache_write": int(details.get("cache_creation", 0) or 0),
    }


class UsageStore:
    """Tabela zużycia w pliku rozmów. Własne połączenie, bo ``diy run`` i serwer MCP
    nie otwierają ``ThreadStore``."""

    def __init__(self, path: Path | None = None) -> None:
        from diy_agent_toolkit.core.threads import threads_path

        self.path = path or threads_path()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
        except sqlite3.Error as exc:
            raise ConfigError(
                tr("Nie mogę otworzyć pliku {path}: {exc}").format(path=self.path, exc=exc),
                hint=tr(
                    "Sprawdź uprawnienia do katalogu albo ustaw inny katalog zmienną DIY_HOME."
                ),
            ) from exc
        self._lock = threading.Lock()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> UsageStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def record(
        self,
        *,
        profile: str,
        model: str,
        usage: Mapping[str, int] | None,
        thread: str = "",
        source: str = "",
        moment: datetime | None = None,
    ) -> None:
        moment = moment or _now()
        values = dict(usage or {})
        with self._lock:
            self._conn.execute(
                "INSERT INTO diy_usage (ts, day, thread, source, profile, model, input, output,"
                " cache_read, cache_write, missing) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _stamp(moment),
                    moment.astimezone().strftime("%Y-%m-%d"),
                    thread,
                    source,
                    profile,
                    model,
                    values.get("input", 0),
                    values.get("output", 0),
                    values.get("cache_read", 0),
                    values.get("cache_write", 0),
                    0 if usage is not None else 1,
                ),
            )
            self._conn.commit()

    # --- reset ---

    def reset(self, profile: str | None = None, moment: datetime | None = None) -> None:
        """Od tej chwili koszt liczy się od zera (dla profilu albo wszystkich)."""
        key = profile or ALL_PROFILES
        with self._lock:
            if key == ALL_PROFILES:
                self._conn.execute("DELETE FROM diy_usage_resets")
            self._conn.execute(
                "INSERT INTO diy_usage_resets (profile, ts) VALUES (?, ?) "
                "ON CONFLICT(profile) DO UPDATE SET ts = excluded.ts",
                (key, _stamp(moment or _now())),
            )
            self._conn.commit()

    def resets(self) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute("SELECT profile, ts FROM diy_usage_resets").fetchall()
        return dict(rows)

    def since(self, profile: str) -> str | None:
        """Chwila ostatniego resetu, który dotyczy profilu."""
        resets = self.resets()
        stamps = [s for s in (resets.get(profile), resets.get(ALL_PROFILES)) if s]
        return max(stamps) if stamps else None

    # --- odczyt ---

    def totals(self, *, profile: str | None = None, all_time: bool = False) -> list[Totals]:
        """Sumy dla każdej pary profil + model, od ostatniego resetu (albo od początku)."""
        sql = (
            "SELECT profile, model, COUNT(*), SUM(missing), SUM(input), SUM(output), "
            "SUM(cache_read), SUM(cache_write) FROM diy_usage"
        )
        params: list[Any] = []
        if profile is not None:
            sql += " WHERE profile = ?"
            params.append(profile)
        sql += " GROUP BY profile, model ORDER BY profile, model"
        with self._lock:
            groups = self._conn.execute(sql, params).fetchall()
        out: list[Totals] = []
        for name, model, *_ in groups:
            since = None if all_time else self.since(name)
            row = self._sum("profile = ? AND model = ?", [name, model], since)
            if row.calls:
                row.profile, row.model, row.since = name, model, since
                out.append(row)
        return out

    def thread_totals(self, thread: str) -> list[Totals]:
        """Sumy jednej rozmowy (bez resetu: cała rozmowa), dla każdego profilu i modelu."""
        with self._lock:
            groups = self._conn.execute(
                "SELECT DISTINCT profile, model FROM diy_usage WHERE thread = ? "
                "ORDER BY profile, model",
                (thread,),
            ).fetchall()
        out = []
        for name, model in groups:
            row = self._sum("thread = ? AND profile = ? AND model = ?", [thread, name, model])
            row.profile, row.model = name, model
            out.append(row)
        return out

    def _sum(self, where: str, params: list[Any], since: str | None = None) -> Totals:
        if since is not None:
            where += " AND ts > ?"
            params = [*params, since]
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(missing), 0), COALESCE(SUM(input), 0), "
                "COALESCE(SUM(output), 0), COALESCE(SUM(cache_read), 0), "
                f"COALESCE(SUM(cache_write), 0) FROM diy_usage WHERE {where}",
                params,
            ).fetchone()
        calls, missing, inp, out, read, write = (int(v) for v in row)
        return Totals(
            calls=calls, missing=missing, input=inp, output=out, cache_read=read, cache_write=write
        )


# --- zapis z modelu ----------------------------------------------------------------

_stores: dict[str, UsageStore] = {}
_stores_lock = threading.Lock()


def shared_store(path: Path | None = None) -> UsageStore:
    """Jedno połączenie na plik w procesie (wspólne dla wszystkich modeli)."""
    from diy_agent_toolkit.core.threads import threads_path

    target = path or threads_path()
    key = str(target)
    with _stores_lock:
        store = _stores.get(key)
        if store is None:
            store = _stores[key] = UsageStore(target)
        return store


def close_shared_stores() -> None:
    with _stores_lock:
        for store in _stores.values():
            store.close()
        _stores.clear()


def _recorder_class() -> type:
    from langchain_core.callbacks import BaseCallbackHandler

    class UsageRecorder(BaseCallbackHandler):
        """Zapisuje zużycie każdego wywołania modelu do ``diy_usage``.

        Wątek rozmowy bierze z metadanych LangGraph (``thread_id``). Błąd zapisu nigdy
        nie przerywa pracy agenta: trafia tylko do logu.
        """

        def __init__(self, profile: str, model: str, path: Path | None = None) -> None:
            self.profile = profile
            self.model = model
            self.path = path
            self._threads: dict[Any, str] = {}

        def on_chat_model_start(
            self, serialized: Any, messages: Any, *, run_id: Any, **kwargs: Any
        ) -> None:
            metadata = kwargs.get("metadata") or {}
            self._threads[run_id] = str(metadata.get("thread_id") or "")

        def on_llm_end(self, response: Any, *, run_id: Any, **kwargs: Any) -> None:
            thread = self._threads.pop(run_id, "")
            self._save(_response_usage(response), thread)

        def on_llm_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
            self._threads.pop(run_id, None)

        def _save(self, usage: dict[str, int] | None, thread: str) -> None:
            try:
                shared_store(self.path).record(
                    profile=self.profile,
                    model=self.model,
                    usage=usage,
                    thread=thread,
                    source=current_source(),
                )
            except Exception as exc:  # licznik nie może psuć rozmowy
                log.warning(tr("Nie zapisano zużycia tokenów: %s"), exc)

    return UsageRecorder


def _response_usage(response: Any) -> dict[str, int] | None:
    """Suma tokenów z ``LLMResult`` (zwykle jedna generacja)."""
    found: dict[str, int] | None = None
    for batch in getattr(response, "generations", None) or ():
        for generation in batch:
            usage = usage_of(getattr(generation, "message", None))
            if usage is None:
                continue
            found = found or dict.fromkeys(usage, 0)
            for key, value in usage.items():
                found[key] += value
    return found


def recorder(profile: str, model: str, path: Path | None = None) -> Any:
    return _recorder_class()(profile, model, path)


def track(model: Any, profile: str, model_name: str, path: Path | None = None) -> Any:
    """Dołącza rejestrator zużycia do modelu czatu i go zwraca."""
    callbacks = list(getattr(model, "callbacks", None) or [])
    callbacks.append(recorder(profile, model_name, path))
    model.callbacks = callbacks
    return model


# --- raport ------------------------------------------------------------------------


def fmt_tokens(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def fmt_cost(value: float | None) -> str:
    if value is None:
        return "—"
    return f"${value:.4f}" if value < 100 else f"${value:,.2f}".replace(",", " ")


def _when(stamp: str | None) -> str:
    if not stamp:
        return tr("od początku")
    try:
        local = datetime.fromisoformat(stamp).astimezone()
    except ValueError:
        return tr("od {stamp}").format(stamp=stamp)
    return tr("od resetu {strftime}").format(strftime=local.strftime("%Y-%m-%d %H:%M"))


def _line(row: Totals, price: Price | None) -> str:
    head = f"{row.profile} · {row.model}"
    if row.no_data:
        return tr("{head}: brak danych (serwer nie podaje zużycia), wywołań: {calls}").format(
            head=head, calls=row.calls
        )
    tokens = tr("wejście {fmt_tokens}, wyjście {fmt_tokens2}").format(
        fmt_tokens=fmt_tokens(row.input), fmt_tokens2=fmt_tokens(row.output)
    )
    if row.cache_read or row.cache_write:
        tokens += tr(", cache: odczyt {fmt_tokens}, zapis {fmt_tokens2}").format(
            fmt_tokens=fmt_tokens(row.cache_read), fmt_tokens2=fmt_tokens(row.cache_write)
        )
    cost = row.cost(price)
    money = fmt_cost(cost) if cost is not None else tr("brak ceny")
    text = tr("{head}: {tokens} · {money} · wywołań: {calls}").format(
        head=head, tokens=tokens, money=money, calls=row.calls
    )
    if row.missing:
        text += tr(" (bez danych: {missing})").format(missing=row.missing)
    return text


def report_lines(
    rows: Iterable[Totals],
    prices: Mapping[str, Price],
    *,
    thread_rows: Iterable[Totals] | None = None,
) -> list[str]:
    """Tekst raportu dla ``/cost`` i ``diy cost``."""
    rows = list(rows)
    lines: list[str] = []
    if thread_rows is not None:
        thread_rows = list(thread_rows)
        if thread_rows:
            lines.append(tr("Ta rozmowa:"))
            lines += [f"  {_line(r, prices.get(r.model))}" for r in thread_rows]
            lines.append("")
    if not rows:
        lines.append(tr("Brak zapisanego zużycia (od ostatniego resetu)."))
        return lines
    lines.append(tr("Profile i modele:"))
    total_cost = 0.0
    priced = unpriced = 0
    for row in rows:
        price = prices.get(row.model)
        lines.append(f"  {_line(row, price)}  [{_when(row.since)}]")
        cost = row.cost(price)
        if cost is not None:
            total_cost += cost
            priced += 1
        elif not row.no_data:
            unpriced += 1
    whole = Totals()
    for row in rows:
        whole.add(row)
    money = fmt_cost(total_cost) if priced else tr("brak ceny")
    summary = tr("Razem: wejście {fmt_tokens}, wyjście {fmt_tokens2} · {money}").format(
        fmt_tokens=fmt_tokens(whole.input), fmt_tokens2=fmt_tokens(whole.output), money=money
    )
    if priced and unpriced:
        summary += tr(" (tylko modele z ceną)")
    lines += ["", summary]
    missing = sorted({r.model for r in rows if r.model not in prices and not r.no_data})
    if missing:
        lines.append(
            tr(
                "Brak cen dla: {x}. Dodaj w ~/.diy/config.toml sekcję "
                '[prices."{missing}"] z polami input i output (USD za 1 mln '
                "tokenów), opcjonalnie cache_read i cache_write."
            ).format(x=", ".join(missing), missing=missing[0])
        )
        used = {r.model for r in rows}
        unused = sorted(set(prices) - used)
        if unused:
            lines.append(
                tr(
                    'Ceny w konfiguracji bez użycia: {x}. Nazwa w [prices."..."] musi '
                    "być taka jak model w profilu."
                ).format(x=", ".join(unused))
            )
    return lines


def totals_to_dict(row: Totals, prices: Mapping[str, Price]) -> dict[str, Any]:
    cost = row.cost(prices.get(row.model))
    return {
        "profile": row.profile,
        "model": row.model,
        "calls": row.calls,
        "calls_without_usage": row.missing,
        "input_tokens": None if row.no_data else row.input,
        "output_tokens": None if row.no_data else row.output,
        "cache_read_tokens": None if row.no_data else row.cache_read,
        "cache_write_tokens": None if row.no_data else row.cache_write,
        "cost_usd": None if cost is None else round(cost, 6),
        "since": row.since,
    }
