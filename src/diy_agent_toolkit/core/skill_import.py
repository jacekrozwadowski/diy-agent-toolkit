"""Import skilli z repozytorium git, archiwum zip albo katalogu (``diy skills add``, F-25).

Źródła:

- katalog lokalny (skill albo katalog z wieloma skillami),
- plik ``.zip`` na dysku albo adres ``http(s)://...zip``,
- repozytorium GitHub (``https://github.com/wlasciciel/repo`` z opcjonalnym
  ``/tree/<gałąź>/<ścieżka>``): toolkit pobiera archiwum zip przez HTTPS, z proxy
  i certyfikatami z ``[network]``, bez programu git,
- inne repozytorium git (adres kończący się ``.git`` albo ``git@...``): tylko gdy w systemie
  jest program ``git`` (płytki klon).

Archiwum rozpakowujemy ostrożnie: bez ścieżek bezwzględnych i ``..``, bez dowiązań
symbolicznych, z limitem rozmiaru i liczby plików. Skille trafiają do ``.diy/skills/``
projektu albo ``~/.diy/skills/``; obok ``SKILL.md`` zapisujemy ``.diy-source.json``
(skąd i kiedy skill pochodzi).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import subprocess
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from diy_agent_toolkit.core.errors import ConfigError, DiyError
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.network import NetworkSettings
    from diy_agent_toolkit.core.skills import SkillCheck

SKILL_FILE = "SKILL.md"
SOURCE_FILE = ".diy-source.json"
MAX_DOWNLOAD = 100 * 1024 * 1024  # bajtów pobranego archiwum
MAX_UNPACKED = 300 * 1024 * 1024  # bajtów po rozpakowaniu
MAX_FILES = 20_000
MAX_DEPTH = 5  # jak głęboko w źródle szukamy katalogów ze SKILL.md
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", ".hg", ".svn"}
SCRIPT_SUFFIXES = {
    ".py", ".sh", ".bash", ".zsh", ".js", ".mjs", ".cjs", ".ts", ".ps1", ".psm1", ".bat",
    ".cmd", ".exe", ".dll", ".so", ".dylib", ".rb", ".pl", ".php", ".jar", ".vbs",
}  # fmt: skip

GITHUB_HOSTS = {"github.com", "www.github.com"}
SAFE_DIR_NAME = re.compile(r"[^\W_][\w.-]{0,127}")


class ImportFailed(DiyError):
    """Nie udało się pobrać albo rozpakować źródła."""


@dataclass(frozen=True)
class Source:
    """Rozpoznane źródło skilli."""

    kind: str  # "dir" | "zip" | "url" | "github" | "git"
    location: str  # ścieżka, adres archiwum albo adres repozytorium
    ref: str | None = None  # gałąź/tag/commit (github, git)
    subpath: str = ""  # podkatalog w źródle
    display: str = ""  # jak pokazać źródło użytkownikowi

    def describe(self) -> str:
        text = self.display or self.location
        if self.ref and self.kind in ("github", "git"):
            text += f" @ {self.ref}"
        if self.subpath:
            text += f" ({self.subpath})"
        return text


def _clean_subpath(path: str | None) -> str:
    if not path:
        return ""
    parts = [p for p in PurePosixPath(path.replace("\\", "/")).parts if p not in ("", ".", "/")]
    if any(p == ".." for p in parts):
        raise ConfigError(tr("Ścieżka w źródle nie może zawierać '..': {path}").format(path=path))
    return "/".join(parts)


def parse_source(text: str, *, ref: str | None = None, path: str | None = None) -> Source:
    """Rozpoznaje źródło z linii poleceń. ``ref`` i ``path`` nadpisują te z adresu."""
    raw = text.strip()
    if not raw:
        raise ConfigError(tr("Podaj źródło skilli: katalog, plik .zip albo adres repozytorium."))
    subpath = _clean_subpath(path)

    if raw.startswith("git@") or raw.startswith("ssh://"):
        return Source("git", raw, ref, subpath, raw)

    parsed = urlparse(raw)
    if parsed.scheme in ("http", "https"):
        host = (parsed.hostname or "").lower()
        segments = [s for s in parsed.path.split("/") if s]
        if host in GITHUB_HOSTS and len(segments) >= 2:
            owner, repo = segments[0], segments[1]
            if repo.endswith(".git"):
                repo = repo[:-4]
            url_ref: str | None = None
            url_path = ""
            # /tree/<ref>/<ścieżka> albo /blob/<ref>/<ścieżka>/SKILL.md
            if len(segments) >= 4 and segments[2] in ("tree", "blob"):
                url_ref = segments[3]
                rest = segments[4:]
                if segments[2] == "blob" and rest and rest[-1] == SKILL_FILE:
                    rest = rest[:-1]
                url_path = "/".join(rest)
            return Source(
                "github",
                f"https://github.com/{owner}/{repo}",
                ref or url_ref,
                subpath or _clean_subpath(url_path),
                f"github.com/{owner}/{repo}",
            )
        if parsed.path.lower().endswith(".zip"):
            return Source("url", raw, None, subpath, raw)
        if parsed.path.endswith(".git"):
            return Source("git", raw, ref, subpath, raw)
        raise ConfigError(
            tr("Nie wiem, jak pobrać {raw}.").format(raw=raw),
            hint=tr(
                "Obsługiwane adresy: repozytorium GitHub (https://github.com/właściciel/repo), "
                "archiwum .zip (https://.../plik.zip) i repozytorium git z końcówką .git "
                "(wymaga programu git)."
            ),
        )

    local = Path(raw).expanduser()
    if local.is_dir():
        return Source("dir", str(local.resolve()), None, subpath, str(local))
    if local.is_file() and local.suffix.lower() == ".zip":
        return Source("zip", str(local.resolve()), None, subpath, str(local))
    if local.is_file() and local.name == SKILL_FILE:
        return Source("dir", str(local.parent.resolve()), None, subpath, str(local.parent))
    raise ConfigError(
        tr("Nie ma katalogu ani pliku .zip: {raw}").format(raw=raw),
        hint=tr("Podaj katalog ze skillem, plik .zip albo adres https://github.com/..."),
    )


def github_archive_url(repo_url: str, ref: str | None) -> str:
    """Adres archiwum zip repozytorium GitHub (``HEAD`` = gałąź domyślna)."""
    owner_repo = repo_url.rstrip("/").split("github.com/", 1)[1]
    return f"https://codeload.github.com/{owner_repo}/zip/{ref or 'HEAD'}"


# --- pobieranie i rozpakowanie ---


def download(url: str, dest: Path, network: NetworkSettings | None, timeout: float = 60.0) -> Path:
    """Pobiera plik przez HTTPS (proxy i certyfikaty z ``[network]``) z limitem rozmiaru."""
    import httpx

    from diy_agent_toolkit.core.network import NetworkSettings, _client_kwargs, mask_url

    kwargs = _client_kwargs(network or NetworkSettings(), timeout)
    shown = mask_url(url)
    try:
        with (
            httpx.Client(**kwargs, follow_redirects=True) as client,
            client.stream("GET", url) as response,
        ):
            if response.status_code == 404:
                raise ImportFailed(
                    tr("Nie znaleziono {url} (HTTP 404).").format(url=shown),
                    hint=tr(
                        "Sprawdź adres, nazwę gałęzi (--ref) i czy repozytorium jest publiczne."
                    ),
                )
            if response.status_code >= 400:
                raise ImportFailed(
                    tr("Serwer odrzucił pobieranie {url}: HTTP {status}.").format(
                        url=shown, status=response.status_code
                    ),
                    hint=tr("Za proxy firmowym sprawdź sekcję [network]: diy doctor."),
                )
            size = 0
            with dest.open("wb") as out:
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > MAX_DOWNLOAD:
                        raise ImportFailed(
                            tr("Archiwum jest większe niż {limit} MB.").format(
                                limit=MAX_DOWNLOAD // (1024 * 1024)
                            ),
                            hint=tr("Pobierz je ręcznie i podaj katalog ze skillem albo --path."),
                        )
                    out.write(chunk)
    except httpx.HTTPError as exc:
        raise ImportFailed(
            tr("Nie udało się pobrać {url}: {exc}").format(
                url=shown, exc=exc or type(exc).__name__
            ),
            hint=tr("Sprawdź połączenie i proxy ([network] w ~/.diy/config.toml, diy doctor)."),
        ) from None
    return dest


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(info.external_attr >> 16)


def safe_extract(archive: Path, dest: Path) -> Path:
    """Rozpakowuje zip bez ścieżek wychodzących poza ``dest`` i bez dowiązań.

    Zwraca katalog z treścią: gdy archiwum ma jeden katalog główny (jak archiwa GitHuba),
    to właśnie ten katalog.
    """
    try:
        zf = zipfile.ZipFile(archive)
    except zipfile.BadZipFile:
        raise ImportFailed(
            tr("To nie jest poprawne archiwum zip: {archive}").format(archive=archive)
        ) from None
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    total = 0
    with zf:
        members = zf.infolist()
        if len(members) > MAX_FILES:
            raise ImportFailed(tr("Archiwum ma ponad {limit} plików.").format(limit=MAX_FILES))
        for info in members:
            name = info.filename.replace("\\", "/")
            parts = PurePosixPath(name).parts
            if name.startswith("/") or ".." in parts or (parts and ":" in parts[0]):
                raise ImportFailed(
                    tr("Archiwum zawiera niebezpieczną ścieżkę: {name}").format(name=name)
                )
            if _is_symlink(info):
                continue  # dowiązania pomijamy
            target = (dest / name).resolve()
            if target != root and root not in target.parents:
                raise ImportFailed(
                    tr("Archiwum zawiera niebezpieczną ścieżkę: {name}").format(name=name)
                )
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            total += info.file_size
            if total > MAX_UNPACKED:
                raise ImportFailed(
                    tr("Po rozpakowaniu archiwum ma ponad {limit} MB.").format(
                        limit=MAX_UNPACKED // (1024 * 1024)
                    )
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, target.open("wb") as out:
                shutil.copyfileobj(src, out)
    entries = [p for p in dest.iterdir() if p.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return dest


def git_clone(url: str, ref: str | None, dest: Path, timeout: float = 300.0) -> Path:
    git = shutil.which("git")
    if git is None:
        raise ImportFailed(
            tr("Do pobrania {url} potrzebny jest program git, a nie ma go w systemie.").format(
                url=url
            ),
            hint=tr(
                "Pobierz repozytorium jako .zip (przycisk Code → Download ZIP) i podaj plik: "
                "diy skills add repo.zip"
            ),
        )
    cmd = [git, "clone", "--depth", "1", "--quiet"]
    if ref:
        cmd += ["--branch", ref]
    cmd += ["--", url, str(dest)]
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, env=env, check=False
        )
    except subprocess.TimeoutExpired:
        raise ImportFailed(
            tr("git clone przekroczył czas {timeout} s.").format(timeout=int(timeout))
        ) from None
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise ImportFailed(
            tr("git clone nie powiódł się: {detail}").format(
                detail=detail[-1] if detail else result.returncode
            )
        )
    return dest


def fetch(source: Source, workdir: Path, network: NetworkSettings | None) -> Path:
    """Udostępnia treść źródła jako katalog (dla katalogu lokalnego: sam katalog)."""
    if source.kind == "dir":
        return Path(source.location)
    if source.kind == "zip":
        return safe_extract(Path(source.location), workdir / "src")
    if source.kind == "git":
        return git_clone(source.location, source.ref, workdir / "src")
    url = (
        github_archive_url(source.location, source.ref)
        if source.kind == "github"
        else source.location
    )
    archive = download(url, workdir / "archive.zip", network)
    return safe_extract(archive, workdir / "src")


# --- wyszukiwanie skilli w źródle ---


def _walk_dirs(root: Path, depth: int) -> Iterator[Path]:
    yield root
    if depth <= 0:
        return
    try:
        children = sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink())
    except OSError:
        return
    for child in children:
        if child.name in SKIP_DIRS or child.name.startswith("."):
            continue
        yield from _walk_dirs(child, depth - 1)


def find_skills(root: Path, subpath: str = "") -> list[Path]:
    """Katalogi ze ``SKILL.md`` w źródle (bez skilli zagnieżdżonych w innym skillu)."""
    base = root / subpath if subpath else root
    resolved_root = root.resolve()
    resolved = base.resolve()
    if resolved != resolved_root and resolved_root not in resolved.parents:
        raise ConfigError(tr("Ścieżka {path} wychodzi poza źródło.").format(path=subpath))
    if not base.is_dir():
        raise ConfigError(
            tr("W źródle nie ma katalogu {path}.").format(path=subpath),
            hint=tr("Sprawdź --path albo adres (…/tree/<gałąź>/<ścieżka>)."),
        )
    if (base / SKILL_FILE).is_file():
        return [base]
    found: list[Path] = []
    for directory in _walk_dirs(base, MAX_DEPTH):
        if any(directory.is_relative_to(f) for f in found):
            continue
        if (directory / SKILL_FILE).is_file():
            found.append(directory)
    return found


# --- ocena i instalacja ---


@dataclass
class Candidate:
    """Skill znaleziony w źródle, gotowy do pokazania użytkownikowi i instalacji."""

    path: Path
    name: str  # nazwa katalogu docelowego
    description: str = ""
    license: str | None = None
    check: SkillCheck | None = None
    files: list[str] = field(default_factory=list)
    scripts: list[str] = field(default_factory=list)
    size: int = 0
    renamed: bool = False  # katalog w źródle miał inną nazwę niż pole name
    source_path: str = ""  # ścieżka skilla w źródle (do .diy-source.json)

    @property
    def ok(self) -> bool:
        return self.check is not None and self.check.ok


def _skill_files(directory: Path) -> Iterator[Path]:
    for current, dirs, files in os.walk(directory, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            path = Path(current) / name
            if not path.is_symlink():
                yield path


def _is_script(rel: PurePosixPath, path: Path) -> bool:
    if rel.suffix.lower() in SCRIPT_SUFFIXES:
        return True
    if rel.parts and rel.parts[0] == "scripts":
        return True
    try:
        with path.open("rb") as fh:
            return fh.read(2) == b"#!"
    except OSError:
        return False


def inspect(directory: Path, root: Path | None = None) -> Candidate:
    """Czyta nagłówek skilla, sprawdza zgodność ze standardem i spisuje pliki.

    ``root`` to katalog główny źródła (do zapamiętania ścieżki skilla w źródle).
    """
    from diy_agent_toolkit.core import skills
    from diy_agent_toolkit.core.registry import read_frontmatter

    candidate = Candidate(path=directory, name=directory.name)
    if root is not None and directory != root:
        candidate.source_path = directory.relative_to(root).as_posix()
    try:
        data = read_frontmatter(directory / SKILL_FILE)
    except Exception as exc:
        candidate.check = skills.SkillCheck(errors=[str(exc)])
        return candidate
    raw_name = data.get("name")
    name = skills.normalize(str(raw_name)) if isinstance(raw_name, str) else ""
    # Katalog dostaje nazwę z pola name (tak wymaga standard), jeśli da się nią nazwać
    # katalog; nazwa niezgodna ze standardem zostaje wtedy tylko ostrzeżeniem.
    if name and name != directory.name and SAFE_DIR_NAME.fullmatch(name):
        candidate.name = name
        candidate.renamed = True
    candidate.check = skills.check_frontmatter(data, candidate.name)
    description = data.get("description")
    candidate.description = " ".join(str(description or "").split())
    lic = data.get("license")
    candidate.license = str(lic).strip() if lic else None
    for path in _skill_files(directory):
        rel = PurePosixPath(path.relative_to(directory).as_posix())
        candidate.files.append(str(rel))
        with contextlib.suppress(OSError):
            candidate.size += path.stat().st_size
        if _is_script(rel, path):
            candidate.scripts.append(str(rel))
    if candidate.license is None:
        for name in candidate.files:
            if re.fullmatch(r"(?i)(license|licence|copying)(\.(txt|md))?", name):
                candidate.license = tr("plik {rel}").format(rel=name)
                break
    return candidate


def install(candidate: Candidate, base: Path, source: Source, *, force: bool = False) -> Path:
    """Kopiuje skill do ``base/<nazwa>`` (bez dowiązań i katalogów ``.git``)."""
    target = base / candidate.name
    if target.exists():
        if not force:
            raise ConfigError(
                tr("Skill {name} już jest w {target}.").format(name=candidate.name, target=target),
                hint=tr("Nadpisz go opcją --force."),
            )
        shutil.rmtree(target)
    base.mkdir(parents=True, exist_ok=True)
    staging = base / f".{candidate.name}.diy-new"
    if staging.exists():
        shutil.rmtree(staging)
    try:
        for path in _skill_files(candidate.path):
            dest = staging / path.relative_to(candidate.path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
        info = {
            "source": source.location,
            "kind": source.kind,
            "ref": source.ref,
            "path": candidate.source_path or None,
            "installed": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        (staging / SOURCE_FILE).write_text(
            json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        staging.rename(target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return target
