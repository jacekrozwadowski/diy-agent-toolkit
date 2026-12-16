"""Zależności skryptów skilli (F-27): wykrywanie braków i instalacja w osobnym katalogu.

Skrypty skilli (np. ``scripts/fill_form.py`` w skillu ``pdf``) często importują pakiety,
których nie ma w instalacji toolkitu (``pypdf``, ``openpyxl``...). Toolkit:

- czyta ``requirements.txt`` skilla (w katalogu skilla albo w ``scripts/``),
- przegląda importy w plikach ``*.py`` skilla (moduł ``ast``, bez uruchamiania kodu)
  i pomija bibliotekę standardową, moduły samego skilla oraz importy opcjonalne
  (``try: import x`` / ``except ImportError``),
- instaluje brakujące pakiety poleceniem ``pip install --target`` do
  ``~/.diy/skill-deps/<skill>/``, tylko z gotowych wheeli (``--only-binary :all:``),
  przez proxy i certyfikaty z sekcji ``[network]``.

Katalog zależności trafia do ``PYTHONPATH`` tylko wtedy, gdy działa skrypt tego skilla
(narzędzie ``run_skill_script``), więc środowisko toolkitu zostaje nietknięte. Żeby pozbyć
się zależności skilla, wystarczy usunąć jego katalog w ``~/.diy/skill-deps/``.
"""

from __future__ import annotations

import ast
import contextlib
import importlib.machinery
import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit, urlunsplit

from diy_agent_toolkit.core.errors import ConfigError, DiyError
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.network import NetworkSettings

DEPS_DIR = "skill-deps"
MARKER = ".diy-deps.json"
REQUIREMENTS = ("requirements.txt", "scripts/requirements.txt")
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".hg", ".svn"}
MAX_PY_FILES = 500
INSTALL_TIMEOUT = 900

# Nazwa modułu → nazwa pakietu na PyPI, gdy są różne (najczęstsze przypadki w skillach).
PIP_NAMES = {
    "PIL": "pillow",
    "yaml": "pyyaml",
    "cv2": "opencv-python",
    "bs4": "beautifulsoup4",
    "docx": "python-docx",
    "pptx": "python-pptx",
    "sklearn": "scikit-learn",
    "skimage": "scikit-image",
    "fitz": "pymupdf",
    "dateutil": "python-dateutil",
    "dotenv": "python-dotenv",
    "jwt": "pyjwt",
    "Crypto": "pycryptodome",
    "serial": "pyserial",
    "magic": "python-magic",
    "attr": "attrs",
    "win32api": "pywin32",
    "win32com": "pywin32",
    "pythoncom": "pywin32",
    "google": "protobuf",
    "pdfminer": "pdfminer.six",
    "multipart": "python-multipart",
    "Levenshtein": "levenshtein",
    "markdown_it": "markdown-it-py",
    "OpenSSL": "pyopenssl",
    "gi": "pygobject",
    "usb": "pyusb",
    "zmq": "pyzmq",
}


def deps_root() -> Path:
    from diy_agent_toolkit.core import config

    return config.diy_home() / DEPS_DIR


def deps_dir(skill: str) -> Path:
    """Katalog zależności skilla: ``~/.diy/skill-deps/<skill>``."""
    return deps_root() / skill


def python_tag() -> str:
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def pip_name(module: str) -> str:
    return PIP_NAMES.get(module, module.replace("_", "-"))


def normalize_dist(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


# --- przegląd plików skilla ---


def _py_files(skill_dir: Path) -> Iterator[Path]:
    count = 0
    for current, dirs, files in os.walk(skill_dir, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(files):
            if name.endswith(".py"):
                count += 1
                if count > MAX_PY_FILES:
                    return
                yield Path(current) / name


def local_modules(skill_dir: Path) -> set[str]:
    """Nazwy, które skrypt skilla może zaimportować z samego skilla (pliki i katalogi)."""
    names: set[str] = set()
    for path in _py_files(skill_dir):
        names.add(path.stem)
        for parent in path.relative_to(skill_dir).parents:
            if parent.name:
                names.add(parent.name)
    return names


_IMPORT_ERRORS = {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}


def _optional(handlers: list[ast.ExceptHandler]) -> bool:
    for handler in handlers:
        if handler.type is None:
            return True
        types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
        for item in types:
            if isinstance(item, ast.Name) and item.id in _IMPORT_ERRORS:
                return True
    return False


def _imports(tree: ast.AST) -> Iterator[str]:
    """Moduły najwyższego poziomu importowane bezwarunkowo (pomija ``try/except ImportError``)."""

    def visit(node: ast.AST, optional: bool) -> Iterator[str]:
        if isinstance(node, ast.Import) and not optional:
            for alias in node.names:
                yield alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and not optional:
            if node.level == 0 and node.module:
                yield node.module.split(".")[0]
        elif isinstance(node, ast.Try | ast.TryStar):
            body_optional = optional or _optional(node.handlers)
            for child in node.body:
                yield from visit(child, body_optional)
            rest: list[ast.AST] = [*node.handlers, *node.orelse, *node.finalbody]
            for other in rest:
                yield from visit(other, optional)
        else:
            for sub in ast.iter_child_nodes(node):
                yield from visit(sub, optional)

    yield from visit(tree, False)


def scan_imports(skill_dir: Path) -> dict[str, list[str]]:
    """Importy z plików ``*.py`` skilla: moduł → pliki (ścieżki względne), bez stdlib
    i modułów samego skilla."""
    local = local_modules(skill_dir)
    stdlib = set(sys.stdlib_module_names) | set(sys.builtin_module_names)
    found: dict[str, list[str]] = {}
    for path in _py_files(skill_dir):
        try:
            tree = ast.parse(path.read_bytes(), filename=str(path))
        except (SyntaxError, ValueError, OSError):
            continue
        rel = path.relative_to(skill_dir).as_posix()
        for module in _imports(tree):
            if module in stdlib or module in local or module == "__future__":
                continue
            files = found.setdefault(module, [])
            if rel not in files:
                files.append(rel)
    return dict(sorted(found.items()))


def read_requirements(skill_dir: Path) -> tuple[Path | None, list[str]]:
    """Wymagania z ``requirements.txt`` skilla (bez komentarzy i opcji pip)."""
    for name in REQUIREMENTS:
        path = skill_dir / name
        if not path.is_file():
            continue
        lines: list[str] = []
        for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = raw.split(" #", 1)[0].strip()
            if not line or line.startswith(("#", "-")):
                continue
            lines.append(line)
        return path, lines
    return None, []


# --- co już jest zainstalowane ---


def _module_available(module: str, extra: Path | None) -> bool:
    if extra is not None and extra.is_dir():
        with contextlib.suppress(Exception):
            if importlib.machinery.PathFinder.find_spec(module, [str(extra)]) is not None:
                return True
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _installed_versions(extra: Path | None) -> dict[str, str]:
    """Pakiety w katalogu skilla i w środowisku toolkitu (nazwa znormalizowana → wersja)."""
    versions: dict[str, str] = {}
    for dist in importlib.metadata.distributions():
        name = dist.metadata["Name"] if dist.metadata else None
        if name:
            versions.setdefault(normalize_dist(name), dist.version)
    if extra is not None and extra.is_dir():
        for dist in importlib.metadata.distributions(path=[str(extra)]):
            name = dist.metadata["Name"] if dist.metadata else None
            if name:
                versions[normalize_dist(name)] = dist.version
    return versions


def requirement_satisfied(requirement: str, versions: dict[str, str]) -> bool | None:
    """``True``/``False`` albo ``None``, gdy wiersza nie da się odczytać (np. adres URL)."""
    from packaging.requirements import InvalidRequirement, Requirement

    try:
        req = Requirement(requirement)
    except InvalidRequirement:
        return None
    if req.marker is not None and not req.marker.evaluate():
        return True
    version = versions.get(normalize_dist(req.name))
    if version is None:
        return False
    if not req.specifier:
        return True
    return req.specifier.contains(version, prereleases=True)


@dataclass
class DepsReport:
    """Stan zależności jednego skilla."""

    skill: str
    path: Path
    target: Path
    requirements_file: Path | None = None
    requirements: list[str] = field(default_factory=list)
    # Wiersze requirements.txt, których nie spełnia ani toolkit, ani katalog skilla.
    missing_requirements: list[str] = field(default_factory=list)
    # Importy bez pakietu: moduł → pliki, które go importują.
    missing_imports: dict[str, list[str]] = field(default_factory=dict)
    # Katalog zależności zainstalowany pod inną wersją Pythona (trzeba powtórzyć).
    stale: str | None = None
    has_python: bool = False

    @property
    def ok(self) -> bool:
        return not (self.missing_requirements or self.missing_imports or self.stale)

    def to_install(self) -> list[str]:
        """Co zainstalować: brakujące wiersze requirements.txt i pakiety brakujących importów.

        Po zmianie wersji Pythona (``stale``) instalujemy ponownie wszystko, co już było.
        """
        names = list(self.requirements if self.stale else self.missing_requirements)
        if self.stale:
            names += self.installed_packages()
        names += [pip_name(m) for m in self.missing_imports]
        unique: dict[str, str] = {}
        for name in names:
            unique.setdefault(normalize_dist(_req_name(name)), name)
        return list(unique.values())

    def installed_packages(self) -> list[str]:
        info = read_marker(self.target)
        packages = info.get("packages") if isinstance(info, dict) else None
        return [str(p) for p in packages] if isinstance(packages, list) else []

    def summary(self) -> str:
        parts = []
        if self.stale:
            parts.append(
                tr("zależności zainstalowane dla Pythona {old}, a działa {new}").format(
                    old=self.stale, new=python_tag()
                )
            )
        if self.missing_requirements:
            parts.append(
                tr("brak pakietów z {file}: {x}").format(
                    file=self.requirements_file.name if self.requirements_file else "",
                    x=", ".join(self.missing_requirements),
                )
            )
        if self.missing_imports:
            parts.append(
                tr("skrypty importują niezainstalowane moduły: {x}").format(
                    x=", ".join(self.missing_imports)
                )
            )
        return "; ".join(parts)


def read_marker(target: Path) -> dict[str, Any]:
    path = target / MARKER
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def check(skill: str, skill_dir: Path, target: Path | None = None) -> DepsReport:
    """Sprawdza zależności skilla bez uruchamiania jego kodu."""
    target = target or deps_dir(skill)
    report = DepsReport(skill=skill, path=skill_dir, target=target)
    report.has_python = any(True for _ in _py_files(skill_dir))
    report.requirements_file, report.requirements = read_requirements(skill_dir)
    if not report.has_python and not report.requirements:
        return report
    installed = target if target.is_dir() else None
    marker = read_marker(target) if installed else {}
    if marker.get("python") and marker.get("python") != python_tag():
        report.stale = str(marker["python"])
    versions = _installed_versions(installed)
    for line in report.requirements:
        if requirement_satisfied(line, versions) is False:
            report.missing_requirements.append(line)
    covered = {normalize_dist(_req_name(r)) for r in report.requirements}
    for module, files in scan_imports(skill_dir).items():
        if _module_available(module, installed):
            continue
        if normalize_dist(pip_name(module)) in covered or normalize_dist(module) in covered:
            # Pakiet jest w requirements.txt: ewentualny brak pokazuje tamta lista.
            continue
        report.missing_imports[module] = files
    return report


def _req_name(line: str) -> str:
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", line)
    return match.group(1) if match else line


def check_many(skills: Iterable[Any]) -> list[DepsReport]:
    """Raporty dla skilli z rejestru (``SkillEntry``), które mają kod Pythona lub wymagania."""
    out = []
    for entry in skills:
        report = check(entry.name, entry.path)
        if report.has_python or report.requirements:
            out.append(report)
    return out


# --- instalacja ---


class InstallFailed(DiyError):
    """pip (albo uv) nie zainstalował zależności."""


def _proxy_url(network: NetworkSettings) -> str | None:
    if not network.proxy:
        return None
    auth = network.proxy_auth()
    if not auth:
        return network.proxy
    parts = urlsplit(network.proxy)
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    user, password = (quote(a, safe="") for a in auth)
    netloc = f"{user}:{password}@{host}" if password else f"{user}@{host}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def pip_env(network: NetworkSettings | None) -> dict[str, str]:
    """Środowisko instalatora: proxy i certyfikaty z ``[network]`` (bez kluczy API)."""
    from diy_agent_toolkit.core.security import shell_env

    env = shell_env()
    env.pop("PYTHONPATH", None)
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if network is None:
        return env
    proxy = _proxy_url(network)
    if proxy:
        for key in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
            env[key] = proxy
        no_proxy = ",".join(
            h.strip() for h in ("localhost,127.0.0.1", network.no_proxy or "") if h.strip()
        )
        env["NO_PROXY"] = env["no_proxy"] = no_proxy
    if network.ca_bundle:
        bundle = str(Path(network.ca_bundle).expanduser())
        env["PIP_CERT"] = bundle
        env["SSL_CERT_FILE"] = bundle  # uv
    if network.system_certs:
        env["UV_NATIVE_TLS"] = "1"
    return env


def installer() -> list[str]:
    """Polecenie instalatora: ``python -m pip`` albo ``uv pip`` (środowisko bez pip)."""
    if importlib.util.find_spec("pip") is not None:
        return [sys.executable, "-m", "pip", "install"]
    uv = shutil.which("uv")
    if uv:
        return [uv, "pip", "install", "--python", sys.executable]
    raise InstallFailed(
        tr("W środowisku toolkitu nie ma programu pip."),
        hint=tr("Doinstaluj go: {python} -m ensurepip").format(python=sys.executable),
    )


def install_command(packages: list[str], target: Path) -> list[str]:
    cmd = installer()
    uv = "uv" in Path(cmd[0]).name and cmd[1:2] == ["pip"]
    cmd += ["--target", str(target), "--only-binary", ":all:", "--upgrade"]
    if not uv:
        cmd += ["--no-input", "--disable-pip-version-check"]
    return [*cmd, *packages]


def install(
    report: DepsReport,
    network: NetworkSettings | None,
    *,
    packages: list[str] | None = None,
    echo: Any = None,
    timeout: int = INSTALL_TIMEOUT,
) -> list[str]:
    """Instaluje pakiety do katalogu skilla. Zwraca listę zainstalowanych pakietów."""
    names = packages if packages is not None else report.to_install()
    if not names:
        return []
    target = report.target
    target.mkdir(parents=True, exist_ok=True)
    cmd = install_command(names, target)
    if echo is not None:
        echo(" ".join(_shown(cmd)))
    try:
        result = subprocess.run(
            cmd,
            env=pip_env(network),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise InstallFailed(
            tr("Instalacja trwała dłużej niż {timeout} s i została przerwana.").format(
                timeout=timeout
            )
        ) from None
    from diy_agent_toolkit.core.security import decode_output

    output = decode_output(result.stdout or b"")
    if result.returncode != 0:
        tail = "\n".join(output.strip().splitlines()[-15:])
        hint = tr(
            "Sprawdź proxy i certyfikaty w [network] (diy doctor). Pakiet bez gotowego "
            "wheela dla tego systemu nie zostanie zainstalowany (toolkit nie kompiluje)."
        )
        raise InstallFailed(
            tr("Instalacja zależności skilla {skill} nie powiodła się:\n{tail}").format(
                skill=report.skill, tail=tail
            ),
            hint=hint,
        )
    previous = report.installed_packages()
    done = list(dict.fromkeys([*previous, *names]))
    info = {
        "skill": report.skill,
        "python": python_tag(),
        "packages": done,
        "installed": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    (target / MARKER).write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return names


def _shown(cmd: list[str]) -> list[str]:
    """Polecenie do wyświetlenia: krótsza ścieżka Pythona."""
    out = list(cmd)
    if out and out[0] == sys.executable:
        out[0] = "python"
    return out


def python_path(skill: str, current: str | None = None) -> str | None:
    """``PYTHONPATH`` dla skryptu skilla: jego katalog zależności przed dotychczasowym."""
    target = deps_dir(skill)
    if not target.is_dir():
        return current
    return os.pathsep.join(p for p in (str(target), current or "") if p)


def skills_python_path(skills: Iterable[str], current: str | None = None) -> str | None:
    """``PYTHONPATH`` z zależnościami wielu skilli (komendy powłoki agenta ze skillami)."""
    dirs = [str(deps_dir(name)) for name in dict.fromkeys(skills) if deps_dir(name).is_dir()]
    if not dirs:
        return current
    return os.pathsep.join(p for p in (*dirs, current or "") if p)


def ensure_known(skill: str, known: Iterable[str]) -> None:
    names = sorted(known)
    if skill not in names:
        raise ConfigError(
            tr("Nie ma skilla {name!r}. Dostępne: {known}.").format(
                name=skill, known=", ".join(names) or tr("(brak)")
            ),
            hint=tr("Lista: diy tools list."),
        )
