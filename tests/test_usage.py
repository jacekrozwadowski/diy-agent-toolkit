"""Kalkulator kosztów (F-09): zapis zużycia, ceny, reset, /cost i diy cost."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from typer.testing import CliRunner

from conftest import fake_model, plain
from diy_agent_toolkit.cli import app
from diy_agent_toolkit.core import usage
from diy_agent_toolkit.core.config import Profile, Settings, load_settings
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.core.session import ChatSession
from diy_agent_toolkit.core.threads import ThreadStore
from diy_agent_toolkit.tui import commands

runner = CliRunner()
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def answer(text: str, inp: int = 100, out: int = 20, **details: int) -> AIMessage:
    meta: dict = {"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out}
    if details:
        meta["input_token_details"] = details
    return AIMessage(content=text, usage_metadata=meta)


def write_config(home: Path, text: str) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(text, encoding="utf-8")


# --- ceny ---


def test_prices_from_config(isolated_env: Path) -> None:
    write_config(
        isolated_env,
        '[prices."gpt-4.1"]\ninput = 2\noutput = 8.0\ncache_read = 0.5\n'
        '[prices."claude-x"]\ninput = 3.0\noutput = 15.0\n',
    )
    prices = load_settings().prices
    assert prices["gpt-4.1"] == usage.Price(input=2.0, output=8.0, cache_read=0.5)
    assert prices["claude-x"].cache_write is None


def test_project_prices_override_user(isolated_env: Path, workspace: Path) -> None:
    write_config(isolated_env, '[prices."m"]\ninput = 1.0\noutput = 2.0\n')
    write_config(workspace / ".diy", '[prices."m"]\ninput = 5.0\noutput = 6.0\n')
    assert load_settings(workspace).prices["m"].input == 5.0


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('[prices."m"]\ninput = 1.0\nwyjscie = 2.0\n', "nieznane klucze"),
        ('[prices."m"]\ninput = -1.0\n', "liczbą >= 0"),
        ('[prices."m"]\ninput = "dużo"\n', "liczbą >= 0"),
        ("[prices]\nm = 3\n", "tabelą TOML"),
    ],
)
def test_bad_prices(isolated_env: Path, body: str, message: str) -> None:
    write_config(isolated_env, body)
    with pytest.raises(ConfigError, match=message):
        load_settings()


def test_cost_counts_cache_separately() -> None:
    row = usage.Totals(calls=1, input=1_000_000, output=500_000, cache_read=400_000)
    price = usage.Price(input=2.0, output=8.0, cache_read=0.5)
    # 600 tys. zwykłego wejścia * 2 + 400 tys. z cache * 0,5 + 500 tys. wyjścia * 8
    assert row.cost(price) == pytest.approx(1.2 + 0.2 + 4.0)
    # Bez ceny cache: tokeny z cache po cenie wejścia.
    assert row.cost(usage.Price(input=2.0, output=8.0)) == pytest.approx(2.0 + 4.0)
    assert row.cost(None) is None


def test_usage_of_reads_cache_details() -> None:
    message = answer("x", inp=50, out=5, cache_read=30, cache_creation=10)
    assert usage.usage_of(message) == {
        "input": 50,
        "output": 5,
        "cache_read": 30,
        "cache_write": 10,
    }
    assert usage.usage_of(AIMessage(content="x")) is None


# --- magazyn ---


def test_store_totals_reset_and_history(isolated_env: Path) -> None:
    with usage.UsageStore() as store:
        store.record(profile="a", model="m1", usage={"input": 10, "output": 1}, moment=T0)
        store.record(profile="b", model="m2", usage={"input": 5, "output": 2}, moment=T0)
        store.reset("a", moment=T0 + timedelta(minutes=1))
        store.record(
            profile="a", model="m1", usage={"input": 7, "output": 3}, moment=T0 + timedelta(2)
        )
        rows = {r.profile: r for r in store.totals()}
        assert (rows["a"].input, rows["a"].output, rows["a"].calls) == (7, 3, 1)
        assert rows["a"].since is not None
        assert (rows["b"].input, rows["b"].since) == (5, None)
        # Historia zostaje.
        everything = {r.profile: r for r in store.totals(all_time=True)}
        assert everything["a"].input == 17

        # Reset wszystkich profili: licznik zaczyna od zera dla każdego.
        store.reset(moment=T0 + timedelta(3))
        assert store.totals() == []
        assert [r.profile for r in store.totals(profile="b", all_time=True)] == ["b"]


def test_missing_usage_is_no_data_not_zero(isolated_env: Path) -> None:
    with usage.UsageStore() as store:
        store.record(profile="lokalny", model="llama", usage=None)
        store.record(profile="lokalny", model="llama", usage=None)
        (row,) = store.totals()
    assert row.no_data and row.calls == 2
    text = "\n".join(usage.report_lines([row], {"llama": usage.Price(1, 1)}))
    assert "brak danych" in text
    assert usage.totals_to_dict(row, {})["input_tokens"] is None


def test_report_lines_hint_for_missing_price(isolated_env: Path) -> None:
    rows = [
        usage.Totals(profile="a", model="m1", calls=2, input=1000, output=200),
        usage.Totals(profile="b", model="m2", calls=2, input=10, output=5, missing=1),
    ]
    text = "\n".join(usage.report_lines(rows, {"m1": usage.Price(input=2.0, output=8.0)}))
    assert "a · m1: wejście 1 000, wyjście 200 · $0.0036 · wywołań: 2" in text
    assert "brak ceny" in text and "(bez danych: 1)" in text
    assert '[prices."m2"]' in text
    assert "Razem: wejście 1 010, wyjście 205 · $0.0036 (tylko modele z ceną)" in text


def test_report_lines_points_at_unused_price_names() -> None:
    rows = [usage.Totals(profile="claude", model="claude-sonnet-5-5", calls=1, input=10)]
    prices = {"claude-sonnet-4-5": usage.Price(input=3.0, output=15.0)}
    text = "\n".join(usage.report_lines(rows, prices))
    assert "Razem: wejście 10, wyjście 0 · brak ceny" in text
    assert "$0.0000" not in text
    assert '[prices."claude-sonnet-5-5"]' in text
    assert "Ceny w konfiguracji bez użycia: claude-sonnet-4-5" in text


# --- zapis z modelu ---


def make_session(store: ThreadStore, workspace: Path, model: object) -> ChatSession:
    profile = Profile(name="test", provider="openai-compatible", model="fake")
    usage.track(model, profile.name, profile.model)
    return ChatSession(
        settings=Settings(
            default_profile="test",
            profiles={"test": profile},
            prices={"fake": usage.Price(input=1.0, output=2.0)},
        ),
        profile=profile,
        workspace=workspace,
        store=store,
        model_factory=lambda _p: model,
    )


def test_chat_records_usage_per_thread(isolated_env: Path, workspace: Path) -> None:
    usage.set_source("chat")
    with ThreadStore() as store:
        session = make_session(
            store, workspace, fake_model(answer("Raz", 100, 10), answer("Dwa", 200, 20))
        )
        session.send("pierwsze", lambda _e: None)
        first = session.thread_id
        session.new_thread()
        session.send("drugie", lambda _e: None)

        text = commands.cost_text(session, "")
        assert "Ta rozmowa:" in text
        assert "test · fake: wejście 200, wyjście 20" in text
        assert "test · fake: wejście 300, wyjście 30" in text

        with usage.UsageStore() as us:
            (one,) = us.thread_totals(first)
            assert (one.input, one.output) == (100, 10)
            sources = us._conn.execute("SELECT DISTINCT source FROM diy_usage").fetchall()
        assert sources == [("chat",)]

        assert "wyzerowane" in commands.cost_text(session, "reset")
        after = commands.cost_text(session, "")
        assert "Brak zapisanego zużycia" in after
        assert "Bieżący profil test · fake: brak wywołań od ostatniego resetu" in after
        assert "wejście 300" in commands.cost_text(session, "all")
        assert "Nie ma profilu" in commands.cost_text(session, "reset nieznany")
        assert "Użycie" in commands.cost_text(session, "cokolwiek")


def test_record_error_does_not_break_model(isolated_env: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("dysk pełny")

    monkeypatch.setattr(usage.UsageStore, "record", broken)
    model = usage.track(fake_model(answer("ok")), "p", "m")
    assert model.invoke("hej").content == "ok"


def test_build_chat_model_tracks_usage(isolated_env: Path) -> None:
    from diy_agent_toolkit.core import providers

    profile = Profile(
        name="lok", provider="openai-compatible", model="m", base_url="http://localhost:1/v1"
    )
    model = providers.build_chat_model(profile)
    assert any(type(c).__name__ == "UsageRecorder" for c in model.callbacks or [])
    bare = providers.build_chat_model(profile, track_usage=False)
    assert not bare.callbacks


# --- diy cost ---


def test_cli_cost_report_json_and_reset(isolated_env: Path, workspace: Path) -> None:
    write_config(isolated_env, '[prices."m1"]\ninput = 1.0\noutput = 2.0\n')
    with usage.UsageStore() as store:
        store.record(profile="openai", model="m1", usage={"input": 1000, "output": 500})
        store.record(profile="inny", model="m2", usage={"input": 1, "output": 1})

    result = runner.invoke(app, ["cost"])
    assert result.exit_code == 0, result.output
    out = plain(result.output)
    assert "openai · m1: wejście 1 000, wyjście 500 · $0.0020" in out

    result = runner.invoke(app, ["cost", "--json", "--profile", "openai"])
    data = json.loads(result.output)
    assert [r["profile"] for r in data["rows"]] == ["openai"]
    assert data["rows"][0]["cost_usd"] == pytest.approx(0.002)

    result = runner.invoke(app, ["cost", "reset", "--profile", "openai"])
    assert result.exit_code == 0
    out = plain(runner.invoke(app, ["cost"]).output)
    assert "openai" not in out and "inny · m2" in out

    result = runner.invoke(app, ["cost", "reset", "-p", "brak"])
    assert result.exit_code != 0 and "Nie ma profilu" in plain(result.output)

    assert runner.invoke(app, ["cost", "reset"]).exit_code == 0
    out = plain(runner.invoke(app, ["cost"]).output)
    assert "Brak zapisanego zużycia" in out and "diy cost --all" in out
    assert "openai · m1" in plain(runner.invoke(app, ["cost", "--all"]).output)
