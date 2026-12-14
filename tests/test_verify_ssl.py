"""Wyłączanie weryfikacji certyfikatów w profilu (F-37): verify_ssl = false.

Serwer HTTPS z certyfikatem od nieznanego CA (jak firmowy LiteLLM z certyfikatem
self-signed) i proxy z metodą CONNECT działają na localhost, bez internetu.
"""

from __future__ import annotations

import json
import select
import socket
import ssl
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest

from conftest import plain
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import config, doctor, network, providers, tls
from diy_agent_toolkit.core.config import Profile
from diy_agent_toolkit.core.errors import ConfigError, ProviderError
from diy_agent_toolkit.core.network import NetworkSettings

REPLY = {
    "id": "x",
    "object": "chat.completion",
    "created": 0,
    "model": "m",
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}
    ],
}


class _Reply(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        body = json.dumps(REPLY).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def https_server(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    """Serwer zgodny z OpenAI po HTTPS. Zwraca adres i plik CA, którego klient nie zna."""
    files = tls.generate(["127.0.0.1", "localhost"], tmp_path / "certs")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Reply)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(files.cert, files.key)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    assert files.ca is not None
    yield f"https://127.0.0.1:{httpd.server_port}/v1", files.ca
    httpd.shutdown()
    httpd.server_close()


class _Tunnel(BaseHTTPRequestHandler):
    """Proxy HTTP z CONNECT (tak klient łączy się przez proxy firmowe z serwerem HTTPS)."""

    seen: ClassVar[list[str]] = []

    def do_CONNECT(self) -> None:
        _Tunnel.seen.append(self.path)
        _host, port = self.path.rsplit(":", 1)
        upstream = socket.create_connection(("127.0.0.1", int(port)))
        self.send_response(200, "Connection established")
        self.end_headers()
        sockets = [self.connection, upstream]
        try:
            while True:
                ready, _, _ = select.select(sockets, [], [], 5)
                if not ready:
                    break
                for sock in ready:
                    data = sock.recv(65536)
                    if not data:
                        return
                    (upstream if sock is self.connection else self.connection).sendall(data)
        finally:
            upstream.close()

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def connect_proxy() -> Iterator[str]:
    _Tunnel.seen = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Tunnel)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def _profile(url: str, **extra: Any) -> Profile:
    return Profile(
        name="litellm",
        provider="openai-compatible",
        base_url=url,
        model="m",
        max_retries=0,
        timeout=5,
        **extra,
    )


# --- połączenie -------------------------------------------------------------------------


def test_untrusted_certificate_fails_by_default(https_server: tuple[str, Path]) -> None:
    url, _ = https_server
    with pytest.raises(ProviderError) as exc:
        providers.check_connection(_profile(url), NetworkSettings())
    assert "certyfikatu" in exc.value.message
    assert "verify_ssl = false" in (exc.value.hint or "")


def test_verify_ssl_false_connects(
    https_server: tuple[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    url, _ = https_server
    profile = _profile(url, verify_ssl=False)
    # Bez sekcji [network] (network=None) też działa.
    assert providers.check_connection(profile, None) == "OK"
    assert providers.check_connection(profile, NetworkSettings()) == "OK"
    err = capsys.readouterr().err
    # Ostrzeżenie raz na proces, nie przy każdym modelu.
    assert err.count("UWAGA: profil litellm nie sprawdza certyfikatu") == 1


def test_ca_bundle_still_works(https_server: tuple[str, Path]) -> None:
    url, ca = https_server
    assert providers.check_connection(_profile(url), NetworkSettings(ca_bundle=str(ca))) == "OK"


def test_verify_ssl_false_through_proxy(https_server: tuple[str, Path], connect_proxy: str) -> None:
    url, _ = https_server
    # 127.0.0.1 zawsze idzie bez proxy (ALWAYS_DIRECT), więc w teście zdejmujemy wyjątki
    # NO_PROXY, żeby ruch do atrapy serwera poszedł tunelem CONNECT jak do zdalnego hosta.
    net = NetworkSettings(proxy=connect_proxy)
    kwargs = network._client_kwargs(net, 5, verify=False)
    kwargs["mounts"] = {}
    import httpx

    with httpx.Client(**kwargs) as client:
        reply = client.post(url + "/chat/completions", json={})
    assert reply.json()["choices"][0]["message"]["content"] == "OK"
    assert _Tunnel.seen and _Tunnel.seen[0].startswith("127.0.0.1:")
    # Ta sama droga z weryfikacją kończy się błędem certyfikatu.
    strict = network._client_kwargs(net, 5)
    strict["mounts"] = {}
    with httpx.Client(**strict) as client, pytest.raises(httpx.ConnectError):
        client.post(url + "/chat/completions", json={})


@pytest.mark.parametrize("provider", ["openai", "openai-compatible", "anthropic", "mistral"])
@pytest.mark.parametrize("with_proxy", [False, True])
def test_every_provider_gets_unverified_clients(
    provider: str, with_proxy: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-x")
    monkeypatch.setenv("MISTRAL_API_KEY", "sk-x")
    seen: list[dict[str, Any]] = []
    real = network._client_kwargs

    def spy(*args: Any, **kwargs: Any) -> dict[str, Any]:
        out = real(*args, **kwargs)
        seen.append(out)
        return out

    monkeypatch.setattr(network, "_client_kwargs", spy)
    base = "https://llm.firma.example/v1" if provider == "openai-compatible" else None
    profile = Profile(name="p", provider=provider, model="m", base_url=base, verify_ssl=False)
    net = NetworkSettings(proxy="http://proxy.firma.example:8080") if with_proxy else None
    providers.build_chat_model(profile, net, track_usage=False)
    assert seen, "model nie dostał własnych klientów HTTP"
    assert all(kw["verify"] is False for kw in seen)
    if with_proxy:
        assert all("proxy" in kw for kw in seen)


def test_verified_profile_keeps_default_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    assert network.build_http_clients(NetworkSettings(), 5) is None
    assert network.build_http_clients(NetworkSettings(), 5, verify=False) is not None


# --- konfiguracja -----------------------------------------------------------------------


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


LITELLM = (
    '[profiles.litellm]\nprovider = "openai-compatible"\n'
    'base_url = "https://litellm.firma.example/v1"\nmodel = "gpt"\n'
)


def test_config_user_file(isolated_env: Path) -> None:
    _write(isolated_env / "config.toml", LITELLM + "verify_ssl = false\n")
    settings = config.load_settings()
    assert settings.profile("litellm").verify_ssl is False
    assert settings.profile("openai").verify_ssl is True


def test_config_project_cannot_disable(isolated_env: Path, workspace: Path) -> None:
    _write(isolated_env / "config.toml", LITELLM)
    _write(workspace / ".diy" / "config.toml", LITELLM + "verify_ssl = false\n")
    with pytest.raises(ConfigError) as exc:
        config.load_settings(workspace)
    assert "verify_ssl = false" in exc.value.message
    # Włączenie z powrotem w projekcie jest dozwolone.
    _write(isolated_env / "config.toml", LITELLM + "verify_ssl = false\n")
    _write(workspace / ".diy" / "config.toml", "[profiles.litellm]\nverify_ssl = true\n")
    assert config.load_settings(workspace).profile("litellm").verify_ssl is True


def test_config_wrong_type(isolated_env: Path) -> None:
    _write(isolated_env / "config.toml", LITELLM + 'verify_ssl = "nie"\n')
    with pytest.raises(ConfigError) as exc:
        config.load_settings()
    assert "verify_ssl" in exc.value.message


# --- ostrzeżenia ------------------------------------------------------------------------


def test_doctor_warns(isolated_env: Path, workspace: Path) -> None:
    _write(
        isolated_env / "config.toml",
        'default_profile = "litellm"\n' + LITELLM + "verify_ssl = false\n",
    )
    report = doctor.run(workspace, offline=True)
    checks = {(c.section, c.name): c for c in report.checks}
    check = checks[("Profil litellm", "Certyfikat HTTPS")]
    assert check.status == "warn"
    assert "ca_bundle" in check.hint


def test_run_warns_on_stderr(
    isolated_env: Path,
    workspace: Path,
    https_server: tuple[str, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    url, _ = https_server
    _write(
        isolated_env / "config.toml",
        f'default_profile = "litellm"\n[profiles.litellm]\nprovider = "openai-compatible"\n'
        f'base_url = "{url}"\nmodel = "m"\nmax_retries = 0\nverify_ssl = false\n',
    )
    assert main(["run", "hej"]) == 0
    out, err = capsys.readouterr()
    assert out.strip() == "OK"
    assert "UWAGA: profil litellm nie sprawdza certyfikatu HTTPS" in plain(err)


def test_model_switch_reminds() -> None:
    from diy_agent_toolkit.tui.commands import switch_model

    class _Session:
        def __init__(self) -> None:
            self.settings = type(
                "S", (), {"profiles": {"litellm": _profile("https://x/v1", verify_ssl=False)}}
            )()
            self.profile = _profile("https://y/v1")

        def set_profile(self, profile: Profile) -> None:
            self.profile = profile

    text = switch_model(_Session(), "litellm")  # type: ignore[arg-type]
    assert "verify_ssl = false" in text


def test_english_note(english: None) -> None:
    note = providers.insecure_note(_profile("https://x/v1", verify_ssl=False))
    assert note is not None and note.startswith("WARNING")
