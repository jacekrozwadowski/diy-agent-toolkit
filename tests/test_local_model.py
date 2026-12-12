"""Model lokalny (wydanie 1.1): toolkit z serwerem w stylu Ollamy, bez GPU i bez modelu.

Część pierwsza działa wszędzie, także w CI: atrapa Ollamy (``fake_ollama.py``) na
127.0.0.1 odpowiada dokładnie w formacie Ollamy, a test decyduje, co „mówi” model. Tak
sprawdzamy całą drogę przez langchain-openai i HTTP: wbudowany profil ``ollama``, brak
klucza, strumieniowanie w czacie, licznik tokenów i ``diy cost``, omijanie proxy firmowego,
typowe błędy małych modeli (nieznane narzędzie, zepsuty JSON argumentów) oraz komunikaty,
gdy Ollama nie działa albo nie ma pobranego modelu.

Część druga (marker ``local``) rozmawia z prawdziwą Ollamą, np. w Dockerze na CPU::

    docker run -d -p 11434:11434 --name ollama ollama/ollama
    docker exec ollama ollama pull qwen2.5:1.5b
    pytest -m local

Bez działającej Ollamy te testy są pomijane. Adres i model zmieniają zmienne
``DIY_TEST_OLLAMA_URL`` (domyślnie ``http://localhost:11434/v1``) i
``DIY_TEST_OLLAMA_MODEL`` (domyślnie ``qwen2.5:1.5b``).
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import config, providers
from diy_agent_toolkit.core.session import ChatSession, Event, TextDelta, ToolStarted
from diy_agent_toolkit.core.threads import ThreadStore
from fake_ollama import MODEL, FakeOllama, call, closed_port_url, text

DEAD_PROXY = "http://127.0.0.1:9"


def write_config(workspace: Path, url: str, *, extra: str = "", profile: str = "") -> None:
    """Nadpisuje tylko base_url i model wbudowanego profilu ``ollama``."""
    (workspace / ".diy").mkdir(exist_ok=True)
    (workspace / ".diy" / "config.toml").write_text(
        f'default_profile = "ollama"\n{extra}\n'
        f'[profiles.ollama]\nbase_url = "{url}"\nmodel = "{MODEL}"\nmax_retries = 0\n{profile}',
        encoding="utf-8",
    )


def run_json(capsys: pytest.CaptureFixture[str], *argv: str) -> dict:
    assert main(["run", "--json", "-q", *argv]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def ollama() -> Iterator[FakeOllama]:
    with FakeOllama() as srv:
        yield srv


# --- diy run ---


def test_builtin_profile_needs_no_key(
    workspace: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = config.builtin_profiles()["ollama"]
    assert profile.provider == "openai-compatible"
    assert profile.base_url == "http://localhost:11434/v1"
    assert profile.key_env() is None

    with FakeOllama(
        [
            call("write_file", {"file_path": "/notatka.txt", "content": "ok"}),
            text("Zapisałem plik."),
        ]
    ) as srv:
        write_config(workspace, srv.url)
        data = run_json(capsys, "Zapisz notatkę")

    assert data["output"] == "Zapisałem plik."
    assert data["profile"] == "ollama" and data["model"] == MODEL
    assert (workspace / "notatka.txt").read_text(encoding="utf-8") == "ok"
    first = srv.chat_requests[0]
    assert first.auth == "Bearer not-needed"  # żaden prawdziwy klucz nie wychodzi
    assert first.body["model"] == MODEL
    assert {"write_file", "read_file", "ls"} <= {t["function"]["name"] for t in first.body["tools"]}


def test_model_option_switches_local_model(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with FakeOllama([text("Jestem llama.")], models=(MODEL, "llama3.2:1b")) as srv:
        write_config(workspace, srv.url)
        data = run_json(capsys, "-m", "llama3.2:1b", "Kim jesteś?")
    assert data["output"] == "Jestem llama."
    assert srv.chat_requests[0].body["model"] == "llama3.2:1b"


def test_local_server_bypasses_corporate_proxy(
    workspace: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Proxy firmowe (z [network] i ze zmiennych) nie działa; model lokalny ma działać mimo to.
    monkeypatch.setenv("HTTP_PROXY", DEAD_PROXY)
    monkeypatch.setenv("HTTPS_PROXY", DEAD_PROXY)
    with FakeOllama([text("Bez proxy.")]) as srv:
        write_config(workspace, srv.url, extra=f'[network]\nproxy = "{DEAD_PROXY}"')
        assert run_json(capsys, "test")["output"] == "Bez proxy."


def test_reasoning_field_is_not_mixed_into_answer(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Modele „myślące” (qwen3, domyślny model profilu ollama) dokładają pole reasoning.
    with FakeOllama([text("Wynik: 4.", reasoning="2+2 to 4")]) as srv:
        write_config(workspace, srv.url)
        assert run_json(capsys, "Ile to 2+2?")["output"] == "Wynik: 4."


# --- typowe potknięcia małych modeli ---


def test_unknown_tool_goes_back_to_model(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with FakeOllama([call("web_search", {"q": "pogoda"}), text("Nie mam wyszukiwarki.")]) as srv:
        write_config(workspace, srv.url)
        data = run_json(capsys, "Jaka pogoda?")
    assert data["output"] == "Nie mam wyszukiwarki."
    error = srv.chat_requests[1].body["messages"][-1]
    assert error["role"] == "tool"
    assert "web_search is not a valid tool" in error["content"]


def test_broken_json_arguments_are_repaired(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Brak zamykającego nawiasu: bez naprawy agent kończył z pustą odpowiedzią.
    broken = '{"file_path": "/a.txt", "content": "ok"'
    fixed = {"file_path": "/a.txt", "content": "ok"}
    steps = [call("write_file", broken), call("write_file", fixed), text("Gotowe.")]
    with FakeOllama(steps) as srv:
        write_config(workspace, srv.url)
        data = run_json(capsys, "Zapisz plik a.txt")
    assert data["output"] == "Gotowe."
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "ok"
    second = srv.chat_requests[1].body["messages"]
    assert second[-2]["tool_calls"][0]["function"]["arguments"] == broken
    assert second[-1]["role"] == "tool"
    assert "nie jest poprawny JSON" in second[-1]["content"]
    assert second[-1]["tool_call_id"] == second[-2]["tool_calls"][0]["id"]


def test_broken_json_repairs_are_limited(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from diy_agent_toolkit.core.repair import MAX_REPAIRS

    with FakeOllama([call("write_file", "{zepsute")]) as srv:
        write_config(workspace, srv.url)
        assert main(["run", "--json", "-q", "Zapisz"]) == 0
    assert len(srv.chat_requests) == MAX_REPAIRS + 1


# --- błędy: Ollama nie działa, model nie pobrany ---


def test_server_not_running(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    url = closed_port_url()
    write_config(workspace, url)
    assert main(["run", "test"]) == 3
    err = capsys.readouterr().err
    assert f"Serwer modelu lokalnego {url} nie odpowiada" in err
    assert "docker start ollama" in err


def test_model_not_pulled(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with FakeOllama(models=("llama3.2:1b",)) as srv:
        write_config(workspace, srv.url)
        assert main(["run", "test"]) == 3
    err = capsys.readouterr().err
    assert f"nie ma modelu '{MODEL}'" in err
    assert f"docker exec ollama ollama pull {MODEL}" in err


def test_doctor_reports_local_server(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def connection() -> dict:
        main(["doctor", "--json", "-p", "ollama"])
        checks = json.loads(capsys.readouterr().out)["checks"]
        return next(
            c for c in checks if c["section"] == "Profil ollama" and c["name"] == "Połączenie"
        )

    with FakeOllama([text("OK")]) as srv:
        write_config(workspace, srv.url)
        ok = connection()
    assert ok["status"] == "ok" and "'OK'" in ok["detail"]

    write_config(workspace, closed_port_url())
    down = connection()
    assert down["status"] == "error" and "nie odpowiada" in down["detail"]


def test_init_ollama_profile(
    ollama: FakeOllama, isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["init", "-y", "--provider", "ollama", "--model", MODEL, "--base-url", ollama.url]
    assert main(argv) == 0
    assert "Połączenie działa" in capsys.readouterr().out
    saved = (isolated_env / "config.toml").read_text(encoding="utf-8")
    assert MODEL in saved and ollama.url in saved
    assert not (isolated_env / ".env").exists()  # brak klucza do zapisania


# --- czat: strumieniowanie i licznik tokenów ---


def _session(workspace: Path, url: str, store: ThreadStore, **fields: object) -> ChatSession:
    profile = config.Profile(
        **{
            **config.builtin_profiles()["ollama"].__dict__,
            "base_url": url,
            "model": MODEL,
            **fields,
        }
    )
    return ChatSession(
        settings=config.Settings(default_profile="ollama", profiles={"ollama": profile}),
        profile=profile,
        workspace=workspace,
        store=store,
        model_factory=providers.build_chat_model,
    )


def test_chat_streams_tool_call_and_counts_tokens(workspace: Path) -> None:
    steps = [
        call("write_file", {"file_path": "/czat.txt", "content": "hej"}, content="Zapiszę."),
        text("Plik jest zapisany."),
    ]
    with FakeOllama(steps) as srv, ThreadStore() as store:
        session = _session(workspace, srv.url, store)
        events: list[Event] = []
        result = session.send("zapisz", events.append)
        assert [p.name for p in result.pending] == ["write_file"]  # zgoda jak w czacie
        session.resume({result.pending[0].interrupt_id: ["approve"]}, events.append)

    assert (workspace / "czat.txt").read_text(encoding="utf-8") == "hej"
    assert [e.call.name for e in events if isinstance(e, ToolStarted)] == ["write_file"]
    assert TextDelta("jest ") in events  # tekst przychodzi kawałkami
    assert all(r.body["stream"] for r in srv.chat_requests)
    assert all(r.body["stream_options"] == {"include_usage": True} for r in srv.chat_requests)
    assert session.usage == {"input_tokens": 240, "output_tokens": 16, "total_tokens": 256}


def test_stream_usage_can_be_turned_off(workspace: Path) -> None:
    with FakeOllama([text("Cześć.")]) as srv, ThreadStore() as store:
        session = _session(workspace, srv.url, store, stream_usage=False)
        session.send("hej", lambda e: None)
    assert "stream_options" not in srv.chat_requests[0].body
    assert session.usage == {}


def test_cost_counts_local_tokens(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with FakeOllama([text("Raz.")]) as srv:
        write_config(workspace, srv.url)
        run_json(capsys, "pierwsze")
    assert main(["cost", "--json"]) == 0
    row = json.loads(capsys.readouterr().out)["rows"][0]
    assert (row["profile"], row["model"]) == ("ollama", MODEL)
    assert (row["input_tokens"], row["output_tokens"]) == (120, 8)
    assert row["cost_usd"] is None  # model lokalny nie ma ceny w [prices]


def test_cost_without_usage_is_no_data(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with FakeOllama([text("Raz.")], usage=False) as srv:
        write_config(workspace, srv.url)
        run_json(capsys, "pierwsze")
    assert main(["cost", "--json"]) == 0
    row = json.loads(capsys.readouterr().out)["rows"][0]
    assert row["input_tokens"] is None and row["calls_without_usage"] == 1


# --- prawdziwa Ollama (pytest -m local) ---

REAL_URL = os.environ.get("DIY_TEST_OLLAMA_URL", "http://localhost:11434/v1")
REAL_MODEL = os.environ.get("DIY_TEST_OLLAMA_MODEL", "qwen2.5:1.5b")


def _real_models() -> list[str] | None:
    import httpx

    try:
        response = httpx.get(f"{REAL_URL.rstrip('/')}/models", timeout=2, trust_env=False)
        return [m["id"] for m in response.json()["data"]]
    except Exception:
        return None


@pytest.fixture(scope="module")
def real_ollama() -> str:
    models = _real_models()
    if models is None:
        pytest.skip(f"Ollama nie działa pod {REAL_URL}")
    if REAL_MODEL not in models:
        pytest.skip(f"brak modelu {REAL_MODEL}: docker exec ollama ollama pull {REAL_MODEL}")
    return REAL_URL


def _real_config(workspace: Path, url: str) -> None:
    (workspace / ".diy").mkdir(exist_ok=True)
    (workspace / ".diy" / "config.toml").write_text(
        f'default_profile = "ollama"\n[profiles.ollama]\nbase_url = "{url}"\n'
        f'model = "{REAL_MODEL}"\ntemperature = 0\ntimeout = 600\n',
        encoding="utf-8",
    )


@pytest.mark.local
def test_real_connection(real_ollama: str, workspace: Path) -> None:
    profile = config.Profile(
        name="ollama",
        provider="openai-compatible",
        base_url=real_ollama,
        model=REAL_MODEL,
        timeout=600,
    )
    assert providers.check_connection(profile).strip()


@pytest.mark.local
def test_real_run_writes_file(
    real_ollama: str, workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _real_config(workspace, real_ollama)
    prompt = (
        "Użyj narzędzia write_file, aby zapisać plik /wynik.txt z treścią: ok. "
        "Potem odpowiedz jednym słowem: gotowe."
    )
    data = run_json(capsys, prompt)
    assert "write_file" in [c["name"] for c in data["tool_calls"]], data
    assert (workspace / "wynik.txt").read_text(encoding="utf-8").strip().lower().startswith("ok")
    assert data["usage"]["total_tokens"] > 0


@pytest.mark.local
def test_real_chat_streams_and_counts(real_ollama: str, workspace: Path) -> None:
    with ThreadStore() as store:
        session = _session(workspace, real_ollama, store, model=REAL_MODEL, timeout=600.0)
        events: list[Event] = []
        session.send("Napisz jedno krótkie zdanie po polsku o kotach.", events.append)
    assert [e for e in events if isinstance(e, TextDelta)]
    assert session.usage.get("total_tokens", 0) > 0


# --- drobne ---


@pytest.mark.parametrize(
    ("provider", "url", "local"),
    [
        ("openai-compatible", "http://localhost:11434/v1", True),
        ("openai-compatible", "http://127.0.0.1:1234/v1", True),
        ("openai-compatible", "http://[::1]:11434/v1", True),
        ("openai-compatible", "https://llm.firma.pl/v1", False),
        ("anthropic", "http://127.0.0.1:8080", False),  # bramka firmowa, nie Ollama
    ],
)
def test_is_local(provider: str, url: str, local: bool) -> None:
    profile = config.Profile(name="p", provider=provider, base_url=url, model="m")
    assert providers.is_local(profile) is local


def test_stream_usage_must_be_bool(workspace: Path) -> None:
    from diy_agent_toolkit.core.errors import ConfigError

    write_config(workspace, "http://localhost:11434/v1", profile='stream_usage = "tak"\n')
    with pytest.raises(ConfigError, match="stream_usage"):
        config.load_settings(workspace)
