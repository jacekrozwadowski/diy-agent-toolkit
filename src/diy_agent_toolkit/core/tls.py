"""HTTPS i token dla ``diy mcp --http`` (F-67).

Toolkit sam tworzy certyfikat, bez OpenSSL i innych programów (biblioteka ``cryptography``
z gotowych wheeli):

- ``ca.pem``: lokalny urząd certyfikacji (CA). Ten plik dodaje się do zaufanych w kliencie
  albo w systemie. Klucz prywatny CA nie jest nigdzie zapisywany, więc po utworzeniu
  certyfikatu serwera nikt już nim nie podpisze certyfikatu dla obcej domeny,
- ``server.pem`` i ``server-key.pem``: certyfikat serwera podpisany przez to CA, z nazwami
  ``localhost``, ``127.0.0.1``, ``::1``, nazwą komputera i hostami z ``--host``.

Wszystko leży w ``~/.diy/mcp/``. Zamiast tego można podać własny certyfikat i klucz
(np. firmowy): ``--cert`` i ``--key`` albo ``cert``/``key`` w sekcji ``[mcp_server]``.

Token (Bearer) jest w ``~/.diy/.env`` jako ``DIY_MCP_TOKEN``, nigdy w plikach TOML (N-20).
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import secrets
import socket
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from diy_agent_toolkit.core import config
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

TOKEN_ENV = "DIY_MCP_TOKEN"
CERT_DIR = "mcp"
CA_FILE = "ca.pem"
CERT_FILE = "server.pem"
KEY_FILE = "server-key.pem"
# Przeglądarki i część klientów nie przyjmują certyfikatów serwera ważnych dłużej niż 398 dni.
SERVER_DAYS = 397
CA_DAYS = 3650
RENEW_BEFORE = timedelta(days=14)


def cert_dir() -> Path:
    return config.diy_home() / CERT_DIR


# --- token ---


def new_token() -> str:
    return secrets.token_urlsafe(32)


def get_token() -> str | None:
    """Token z ``DIY_MCP_TOKEN`` (środowisko albo ``~/.diy/.env``)."""
    value = os.environ.get(TOKEN_ENV)
    if value:
        return value.strip()
    path = config.diy_home() / config.ENV_FILE
    if path.is_file():
        from dotenv import dotenv_values

        stored = dotenv_values(path).get(TOKEN_ENV)
        if stored:
            return stored.strip()
    return None


def save_token(token: str) -> Path:
    path = config.save_env_value(TOKEN_ENV, token)
    os.environ[TOKEN_ENV] = token
    return path


def ensure_token() -> tuple[str, bool]:
    """Istniejący token albo nowy, zapisany w ``~/.diy/.env``. Zwraca (token, czy_nowy)."""
    token = get_token()
    if token:
        return token, False
    token = new_token()
    save_token(token)
    return token, True


def token_matches(expected: str, header: str | None) -> bool:
    """Sprawdza nagłówek ``Authorization: Bearer <token>`` w stałym czasie."""
    import hmac

    if not header:
        return False
    scheme, _, value = header.strip().partition(" ")
    if scheme.lower() != "bearer":
        return False
    return hmac.compare_digest(value.strip().encode(), expected.encode())


# --- certyfikaty ---


@dataclass(frozen=True)
class CertFiles:
    cert: Path
    key: Path
    # Plik CA do dodania w kliencie (tylko dla certyfikatu z toolkitu).
    ca: Path | None = None
    created: bool = False


def default_hosts() -> list[str]:
    hosts = ["localhost", "127.0.0.1", "::1"]
    name = socket.gethostname()
    if name and name not in hosts:
        hosts.append(name)
    return hosts


def _norm_hosts(hosts: Iterable[str]) -> list[str]:
    out: list[str] = []
    for host in [*default_hosts(), *hosts]:
        host = host.strip().strip("[]").lower()
        if host and host not in ("0.0.0.0", "::") and host not in out:
            out.append(host)
    return out


def _san(hosts: Iterable[str]) -> list[Any]:
    from cryptography import x509

    names: list[Any] = []
    for host in hosts:
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(host)))
        except ValueError:
            names.append(x509.DNSName(host))
    return names


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if os.name != "nt":
        path.chmod(0o600)


CN_MAX = 64  # limit długości Common Name w X.509


def _common_name(machine: str) -> str:
    """Nazwa CA z nazwą komputera, przycięta do 64 znaków (długie nazwy np. na macOS w CI)."""
    name = f"DIY Agent Toolkit local CA ({machine})"
    if len(name.encode()) <= CN_MAX:
        return name
    prefix, suffix = "DIY Agent Toolkit local CA (", "…)"
    room = CN_MAX - len(prefix.encode()) - len(suffix.encode())
    short = machine.encode()[:room].decode(errors="ignore")
    return prefix + short + suffix


def generate(hosts: Iterable[str] = (), directory: Path | None = None) -> CertFiles:
    """Nowe CA i certyfikat serwera w ``~/.diy/mcp/`` (stare pliki są zastępowane)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    target = directory or cert_dir()
    names = _norm_hosts(hosts)
    now = datetime.now(UTC) - timedelta(minutes=5)
    machine = socket.gethostname() or "localhost"

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "DIY Agent Toolkit"),
            x509.NameAttribute(NameOID.COMMON_NAME, _common_name(machine)),
        ]
    )
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=CA_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        # Bez NameConstraints: Electron (BoringSSL w VS Code) odrzuca je błędem
        # "unsupported name constraint type". Chroni to, że klucz CA nie jest zapisywany.
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False)
        .sign(ca_key, hashes.SHA256())
    )

    key = ec.generate_private_key(ec.SECP256R1())
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0][:CN_MAX])]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=SERVER_DAYS))
        .add_extension(x509.SubjectAlternativeName(_san(names)), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_encipherment=False,
                key_cert_sign=False,
                crl_sign=False,
                content_commitment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False
        )
        .sign(ca_key, hashes.SHA256())
    )
    # Klucz CA nie jest zapisywany: po wydaniu certyfikatu serwera nie jest potrzebny.
    pem = serialization.Encoding.PEM
    files = CertFiles(
        cert=target / CERT_FILE, key=target / KEY_FILE, ca=target / CA_FILE, created=True
    )
    target.mkdir(parents=True, exist_ok=True)
    assert files.ca is not None
    files.ca.write_bytes(ca_cert.public_bytes(pem))
    # Plik serwera zawiera też CA (pełny łańcuch), co lubią niektórzy klienci.
    files.cert.write_bytes(cert.public_bytes(pem) + ca_cert.public_bytes(pem))
    _write_private(
        files.key,
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
    )
    return files


def load_cert(path: Path) -> Any:
    from cryptography import x509

    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ConfigError(
            tr("Nie da się odczytać certyfikatu {path}: {strerror}.").format(
                path=path, strerror=exc.strerror
            )
        ) from None
    try:
        return x509.load_pem_x509_certificate(data)
    except ValueError:
        raise ConfigError(
            tr("Plik {path} nie jest certyfikatem PEM.").format(path=path),
            hint=tr("Podaj certyfikat w formacie PEM (tekst od -----BEGIN CERTIFICATE-----)."),
        ) from None


def cert_hosts(cert: Any) -> list[str]:
    from cryptography import x509

    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return []
    hosts = [str(v) for v in san.get_values_for_type(x509.DNSName)]
    hosts += [str(v) for v in san.get_values_for_type(x509.IPAddress)]
    return hosts


def fingerprint(cert: Any) -> str:
    from cryptography.hazmat.primitives import serialization

    digest = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest().upper()
    return ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))


def ensure_certs(hosts: Iterable[str] = ()) -> CertFiles:
    """Certyfikat z toolkitu: istniejący, jeśli obejmuje hosty i jest ważny; inaczej nowy."""
    wanted = _norm_hosts(hosts)
    directory = cert_dir()
    files = CertFiles(cert=directory / CERT_FILE, key=directory / KEY_FILE, ca=directory / CA_FILE)
    if files.cert.is_file() and files.key.is_file() and files.ca is not None and files.ca.is_file():
        try:
            cert = load_cert(files.cert)
        except ConfigError:
            cert = None
        if cert is not None:
            covered = set(cert_hosts(cert))
            fresh = cert.not_valid_after_utc - RENEW_BEFORE > datetime.now(UTC)
            if fresh and all(h in covered for h in wanted):
                return files
    return generate(wanted, directory)


def user_cert(cert: Path, key: Path | None) -> CertFiles:
    """Własny certyfikat (np. firmowy). Klucz może być w tym samym pliku PEM."""
    cert = cert.expanduser()
    load_cert(cert)
    key_path = (key or cert).expanduser()
    if not key_path.is_file():
        raise ConfigError(tr("Nie ma pliku klucza {key_path}.").format(key_path=key_path))
    if key is None and b"PRIVATE KEY" not in key_path.read_bytes():
        raise ConfigError(
            tr("Plik {cert} nie zawiera klucza prywatnego.").format(cert=cert),
            hint=tr("Podaj klucz osobno: --key plik.key (albo key = ... w [mcp_server])."),
        )
    return CertFiles(cert=cert, key=key_path)


def describe(files: CertFiles) -> list[str]:
    """Kilka linii o certyfikacie do pokazania przy starcie serwera."""
    cert = load_cert(files.cert)
    lines = [
        tr("Certyfikat: {cert}").format(cert=files.cert),
        tr("  nazwy: {x}").format(x=", ".join(cert_hosts(cert)) or tr("(brak SAN)")),
        tr("  ważny do: {not_valid_after_utc:%Y-%m-%d}").format(
            not_valid_after_utc=cert.not_valid_after_utc
        ),
        f"  SHA-256: {fingerprint(cert)}",
    ]
    if files.ca is not None:
        lines.append(tr("  CA do zaufania w kliencie: {ca}").format(ca=files.ca))
    return lines
