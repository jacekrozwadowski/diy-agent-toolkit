"""Proxy firmowe, NO_PROXY i certyfikaty (F-34). Bez sieci: atrapa proxy na localhost."""

from __future__ import annotations

import base64
import json
import ssl
import threading
import tomllib
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import certifi
import httpx
import openai
import pytest
from dotenv import dotenv_values

from conftest import plain
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import config, network, providers
from diy_agent_toolkit.core.config import Profile
from diy_agent_toolkit.core.errors import ConfigError, ProviderError
from diy_agent_toolkit.core.network import NetworkSettings

# --- atrapa proxy, które jednocześnie odpowiada jak serwer zgodny z OpenAI ---------------

REPLY = {
    "id": "x",
    "object": "chat.completion",
    "created": 0,
    "model": "m",
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}
    ],
}


class FakeProxy:
    def __init__(self, require: tuple[str, str] | None = None) -> None:
        self.seen: list[tuple[str, str | None]] = []
        outer = self
        expected = (
            "Basic " + base64.b64encode(f"{require[0]}:{require[1]}".encode()).decode()
            if require
            else None
        )

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                auth = self.headers.get("Proxy-Authorization")
                outer.seen.append((self.path, auth))
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if expected and auth != expected:
                    self.send_response(407)
                    self.send_header("Proxy-Authenticate", 'Basic realm="firma"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = json.dumps(REPLY).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"


@pytest.fixture
def proxy_server(request: pytest.FixtureRequest) -> Iterator[FakeProxy]:
    srv = FakeProxy(require=getattr(request, "param", None))
    thread = threading.Thread(target=srv.httpd.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.httpd.shutdown()
    srv.httpd.server_close()


REMOTE = Profile(
    name="firma",
    provider="openai-compatible",
    base_url="http://llm.firma.example/v1",
    model="m",
    max_retries=0,
    timeout=5,
)


# --- konfiguracja --------------------------------------------------------------------


def test_defaults() -> None:
    net = NetworkSettings()
    assert net.is_default
    assert net.proxy_auth() is None
    assert net.describe() == "bez proxy z konfiguracji"
    assert network.build_http_clients(net, 10) is None
    assert network.build_ssl_context(net) is None


def test_network_section_user_and_project(isolated_env: Path, workspace: Path) -> None:
    isolated_env.mkdir(parents=True)
    (isolated_env / "config.toml").write_text(
        '[network]\nproxy = "http://proxy.firma.pl:8080"\nno_proxy = ".firma.pl"\n',
        encoding="utf-8",
    )
    (workspace / ".diy").mkdir()
    (workspace / ".diy" / "config.toml").write_text(
        "[network]\nsystem_certs = true\n", encoding="utf-8"
    )
    net = config.load_settings(workspace).network
    assert net.proxy == "http://proxy.firma.pl:8080"
    assert net.no_proxy == ".firma.pl"
    assert net.system_certs is True


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('[network]\nproxy = "http://jan:haslo@proxy:8080"\n', "nie może zawierać loginu"),
        ('[network]\nproxy = "proxy.firma.pl:8080"\n', "Zły adres proxy"),
        ('[network]\nca_bundle = "/nie/ma/takiego.pem"\n', "Nie ma pliku"),
        ("[network]\nkolor = 1\n", "Nieznane pola w sekcji"),
        ("network = 1\n", "zły format"),
    ],
)
def test_invalid_network(isolated_env: Path, body: str, message: str) -> None:
    isolated_env.mkdir(parents=True)
    (isolated_env / "config.toml").write_text(body, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        config.load_settings()


def test_credentials_hidden_in_error() -> None:
    with pytest.raises(ConfigError) as exc:
        network.validate_network(NetworkSettings(proxy="ftp://jan:haslo@proxy"))
    assert "haslo" not in exc.value.message


def test_mask_url() -> None:
    assert network.mask_url("http://jan:tajne@proxy:8080") == "http://jan:***@proxy:8080"
    assert network.mask_url("http://:tajne@proxy") == "http://***@proxy"
    assert network.mask_url("http://proxy:8080") == "http://proxy:8080"


def test_proxy_auth_and_describe(monkeypatch: pytest.MonkeyPatch) -> None:
    net = NetworkSettings(proxy="http://proxy:8080")
    assert net.describe() == "przez proxy http://proxy:8080"
    monkeypatch.setenv("DIY_PROXY_USER", "jan")
    monkeypatch.setenv("DIY_PROXY_PASSWORD", "tajne")
    assert net.proxy_auth() == ("jan", "tajne")
    assert net.describe() == "przez proxy http://proxy:8080 jako jan"
    assert "tajne" not in net.describe()


def test_no_proxy_patterns() -> None:
    patterns = network.no_proxy_patterns(".firma.pl, 10.1.2.3,fe80::1, https://wiki.firma.pl,")
    assert set(patterns) == {
        "all://localhost",
        "all://127.0.0.1",
        "all://[::1]",
        "all://*.firma.pl",
        "all://10.1.2.3",
        "all://[fe80::1]",
        "https://wiki.firma.pl",
    }
    assert network.no_proxy_patterns("a.pl,*") == {"all://": None}


def test_ssl_contexts() -> None:
    ca = certifi.where()
    plain_ctx = network.build_ssl_context(NetworkSettings(ca_bundle=ca))
    assert isinstance(plain_ctx, ssl.SSLContext)
    assert plain_ctx.cert_store_stats()["x509_ca"] > 0

    import truststore

    sys_ctx = network.build_ssl_context(NetworkSettings(system_certs=True, ca_bundle=ca))
    assert isinstance(sys_ctx, truststore.SSLContext)
    assert isinstance(network.build_ssl_context(NetworkSettings(system_certs=True)), ssl.SSLContext)


def test_save_user_network(isolated_env: Path) -> None:
    path = config.save_user_network(NetworkSettings(proxy="http://p:1", system_certs=True))
    assert tomllib.loads(path.read_text(encoding="utf-8"))["network"] == {
        "proxy": "http://p:1",
        "system_certs": True,
    }
    config.save_user_network(NetworkSettings())
    assert "network" not in tomllib.loads(path.read_text(encoding="utf-8"))


# --- połączenie przez proxy ------------------------------------------------------------


@pytest.mark.parametrize("proxy_server", [("jan", "p@ss:wörd")], indirect=True)
def test_requests_go_through_proxy_with_auth(
    proxy_server: FakeProxy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DIY_PROXY_USER", "jan")
    monkeypatch.setenv("DIY_PROXY_PASSWORD", "p@ss:wörd")
    net = NetworkSettings(proxy=proxy_server.url)
    assert providers.check_connection(REMOTE, net) == "OK"
    assert proxy_server.seen[0][0] == "http://llm.firma.example/v1/chat/completions"


@pytest.mark.parametrize("proxy_server", [("jan", "dobre")], indirect=True)
def test_wrong_proxy_password_is_friendly(
    proxy_server: FakeProxy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DIY_PROXY_USER", "jan")
    monkeypatch.setenv("DIY_PROXY_PASSWORD", "zle")
    net = NetworkSettings(proxy=proxy_server.url)
    with pytest.raises(ProviderError) as exc:
        providers.check_connection(REMOTE, net)
    # Dla zwykłego HTTP proxy zwraca 407 jako odpowiedź; klient OpenAI zgłasza błąd statusu.
    assert "407" in exc.value.message
    assert "zle" not in exc.value.message


def test_no_proxy_goes_direct(proxy_server: FakeProxy) -> None:
    # Proxy wskazuje martwy port, a serwer jest na localhost: ruch idzie bezpośrednio.
    net = NetworkSettings(proxy="http://127.0.0.1:9")
    direct = Profile(**{**REMOTE.__dict__, "base_url": proxy_server.url + "/v1"})
    assert providers.check_connection(direct, net) == "OK"
    assert proxy_server.seen[0][0] == "/v1/chat/completions"


def test_unreachable_proxy_message() -> None:
    net = NetworkSettings(proxy="http://127.0.0.1:9", no_proxy="")
    with pytest.raises(ProviderError) as exc:
        providers.check_connection(REMOTE, net)
    assert "przez proxy http://127.0.0.1:9" in exc.value.message
    assert "[network]" in (exc.value.hint or "")


def _conn_error(cause: BaseException) -> openai.APIConnectionError:
    err = openai.APIConnectionError(request=httpx.Request("POST", "https://api.openai.com"))
    err.__cause__ = cause
    return err


def test_certificate_error_message() -> None:
    exc = _conn_error(ssl.SSLCertVerificationError("CERTIFICATE_VERIFY_FAILED"))
    err = providers.describe_provider_error(exc, REMOTE, NetworkSettings())
    assert err is not None
    assert "certyfikatu" in err.message
    assert "system_certs" in (err.hint or "")


def test_proxy_error_message() -> None:
    exc = _conn_error(httpx.ProxyError("407 Proxy Authentication Required"))
    err = providers.describe_provider_error(exc, REMOTE, NetworkSettings(proxy="http://p:1"))
    assert err is not None
    assert "Proxy odrzuciło" in err.message
    assert "DIY_PROXY_USER" in (err.hint or "")


def test_run_uses_network_from_config(
    proxy_server: FakeProxy, workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (workspace / ".diy").mkdir()
    (workspace / ".diy" / "config.toml").write_text(
        f'default_profile = "firma"\n[network]\nproxy = "{proxy_server.url}"\n'
        '[profiles.firma]\nprovider = "openai-compatible"\n'
        'base_url = "http://llm.firma.example/v1"\nmodel = "m"\nmax_retries = 0\n',
        encoding="utf-8",
    )
    assert main(["run", "hej"]) == 0
    out, err = capsys.readouterr()
    assert out.strip() == "OK"
    assert f"przez proxy {proxy_server.url}" in err
    assert proxy_server.seen[0][0].startswith("http://llm.firma.example/")


# --- diy init ---------------------------------------------------------------------------


def _cfg(home: Path) -> dict[str, Any]:
    return tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))


def test_init_proxy_options(isolated_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["init", "-y", "--provider", "ollama", "--no-test"]
    argv += ["--proxy", "http://jan:p%40ss@proxy.firma.pl:8080", "--no-proxy", ".firma.pl"]
    argv += ["--system-certs", "--ca-bundle", certifi.where()]
    assert main(argv) == 0
    net = _cfg(isolated_env)["network"]
    assert net == {
        "proxy": "http://proxy.firma.pl:8080",
        "no_proxy": ".firma.pl",
        "system_certs": True,
        "ca_bundle": certifi.where(),
    }
    env = dotenv_values(isolated_env / ".env")
    assert env["DIY_PROXY_USER"] == "jan"
    assert env["DIY_PROXY_PASSWORD"] == "p@ss"
    out = capsys.readouterr().out
    assert "p@ss" not in out
    assert "przez proxy http://proxy.firma.pl:8080 jako jan" in out

    assert main(["init", "-y", "--provider", "ollama", "--no-test", "--proxy", "none"]) == 0
    assert "proxy" not in _cfg(isolated_env)["network"]


def test_init_proxy_user_option(isolated_env: Path) -> None:
    argv = ["init", "-y", "--provider", "lmstudio", "--no-test", "--proxy", "http://p:3128"]
    argv += ["--proxy-user", "ania", "--proxy-password", "x"]
    assert main(argv) == 0
    env = dotenv_values(isolated_env / ".env")
    assert env["DIY_PROXY_USER"] == "ania"
    assert env["DIY_PROXY_PASSWORD"] == "x"


def test_init_interactive_proxy(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch, proxy_server: FakeProxy
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://stary:haslo@proxy.firma.pl:8080")
    answers = iter(
        [
            "4",  # inny serwer zgodny z API OpenAI
            "firma",  # nazwa profilu
            "http://llm.firma.example/v1",
            "m",  # model
            "",  # proxy? domyślnie tak, bo jest HTTPS_PROXY
            proxy_server.url,  # adres proxy
            ".firma.pl",  # NO_PROXY
            "jan",  # login
            "",  # certyfikaty systemowe: domyślnie tak
            "",  # bez pliku CA
        ]
    )
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "tajne")
    assert main(["init"]) == 0
    net = _cfg(isolated_env)["network"]
    assert net["proxy"] == proxy_server.url
    assert net["system_certs"] is True
    assert proxy_server.seen  # test połączenia przeszedł przez proxy
    assert proxy_server.seen[0][1] == "Basic " + base64.b64encode(b"jan:tajne").decode()


def test_init_interactive_suggests_env_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    from diy_agent_toolkit.cli import init_cmd

    monkeypatch.setenv("HTTPS_PROXY", "http://jan:tajne@proxy:8080")
    assert init_cmd._env_proxy() == "http://proxy:8080"
    answers = iter(["x", "nie"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert init_cmd._yes_no("?", default=True) is False


def test_init_help_has_network_panel(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["init", "--help"]) == 0
    out = plain(capsys.readouterr().out)
    assert "Sieć i proxy" in out
    assert "--proxy-user" in out


@pytest.mark.parametrize("proxy_server", [("jan", "tajne")], indirect=True)
def test_sdk_http_client_uses_network_settings(
    isolated_env: Path, proxy_server: FakeProxy, monkeypatch: pytest.MonkeyPatch
) -> None:
    from diy_agent_toolkit import http_client

    isolated_env.mkdir(parents=True, exist_ok=True)
    (isolated_env / "config.toml").write_text(
        f'[network]\nproxy = "{proxy_server.url}"\n', encoding="utf-8"
    )
    (isolated_env / ".env").write_text(
        "DIY_PROXY_USER=jan\nDIY_PROXY_PASSWORD=tajne\n", encoding="utf-8"
    )
    with http_client(timeout=5) as client:
        r = client.post("http://api.example.pl/v1/chat/completions", json={})
    assert r.status_code == 200
    assert proxy_server.seen[0][0] == "http://api.example.pl/v1/chat/completions"
    assert proxy_server.seen[0][1] == "Basic " + base64.b64encode(b"jan:tajne").decode()


def test_sdk_http_client_without_settings(isolated_env: Path) -> None:
    from diy_agent_toolkit import http_client

    with http_client() as client:
        assert isinstance(client, httpx.Client)
        assert client.follow_redirects
