"""Skille zgodne ze standardem Agent Skills (F-24) i ``diy skills add|check`` (F-25)."""

from __future__ import annotations

import http.server
import io
import json
import stat
import threading
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar

import pytest

from conftest import plain
from diy_agent_toolkit.cli import main
from diy_agent_toolkit.core import doctor, skills
from diy_agent_toolkit.core import registry as reg
from diy_agent_toolkit.core import skill_import as si
from diy_agent_toolkit.core.errors import ConfigError
from test_registry import write


def skill_md(name: str, description: str = "Robi coś. Użyj, gdy trzeba.", extra: str = "") -> str:
    return f"---\nname: {name}\ndescription: {description}\n{extra}---\n\n# {name}\n\nKroki.\n"


def make_skill(root: Path, dirname: str, name: str | None = None, extra: str = "") -> Path:
    write(root / dirname / "SKILL.md", skill_md(name or dirname, extra=extra))
    return root / dirname


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    out, err = capsys.readouterr()
    return code, plain(out), plain(err)


# --- specyfikacja (F-24) ---


@pytest.mark.parametrize(
    "name",
    ["pdf", "pdf-processing", "a1", "księgowość", "x" * 64, "mcp-builder", "2fa"],
)
def test_valid_names(name: str) -> None:
    assert skills.name_problem(name) is None


@pytest.mark.parametrize(
    ("name", "fragment"),
    [
        ("Pdf", "małe litery"),
        ("-pdf", "myślnikiem"),
        ("pdf-", "myślnikiem"),
        ("pdf--x", "dwóch myślników"),
        ("moj_skill", "'_'"),
        ("a b", "' '"),
        ("x" * 65, "65 znaków"),
        ("", "pusta"),
    ],
)
def test_invalid_names(name: str, fragment: str) -> None:
    problem = skills.name_problem(name)
    assert problem is not None and fragment in problem


def test_suggest_name() -> None:
    assert skills.suggest_name("Moj_Skill  v2") == "moj-skill-v2"
    assert skills.suggest_name("--a__b--") == "a-b"


def test_check_frontmatter_optional_fields() -> None:
    data = {
        "name": "pdf",
        "description": "Opis.",
        "license": "Apache-2.0",
        "compatibility": "Wymaga Pythona",
        "metadata": {"author": "ja", "version": "1.0"},
        "allowed-tools": "Bash(git:*) Read",
    }
    check = skills.check_frontmatter(data, "pdf")
    assert check.compliant

    bad = skills.check_frontmatter(
        {
            "name": "pdf",
            "description": "d" * 1025,
            "compatibility": "c" * 501,
            "metadata": {"version": 1.0},
            "allowed-tools": 5,
            "model": "sonnet",
        },
        "pdf",
    )
    assert bad.ok and not bad.compliant
    text = "\n".join(bad.warnings)
    for fragment in ("1025 znaków", "501 znaków", "metadata", "allowed-tools", "model"):
        assert fragment in text

    missing = skills.check_frontmatter({"name": "x"}, "y")
    assert len(missing.errors) == 2  # inna nazwa katalogu i brak description


def test_parse_allowed_tools() -> None:
    assert skills.parse_allowed_tools("Bash(git:*)  Read,Write") == ("Bash(git:*)", "Read", "Write")
    assert skills.parse_allowed_tools(["Read", " ", 3]) == ("Read",)
    assert skills.parse_allowed_tools(None) == ()


def test_registry_keeps_old_names_with_warning(workspace: Path) -> None:
    root = workspace / ".diy" / "skills"
    make_skill(root, "stary_skill")
    make_skill(
        root,
        "nowy",
        extra=(
            "license: MIT\ncompatibility: Windows\nmetadata:\n  author: ja\n"
            "allowed-tools: read_file grep\n"
        ),
    )
    r = reg.load_registry(workspace)
    assert sorted(r.skills) == ["nowy", "stary_skill"]
    assert r.problems == []
    old = r.skills["stary_skill"]
    assert old.warnings and "'_'" in old.warnings[0] and "stary-skill" in old.warnings[0]
    new = r.skills["nowy"]
    assert new.warnings == ()
    assert new.license == "MIT" and new.compatibility == "Windows"
    assert new.metadata == {"author": "ja"}
    assert new.allowed_tools == ("read_file", "grep")


def test_tools_list_and_doctor_show_noncompliant(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_skill(workspace / ".diy" / "skills", "Duzy")
    code, out, _ = run(capsys, "tools", "list", "--no-mcp")
    assert code == 0
    assert "! Robi coś" in out and "łamie standard Agent Skills" in out
    code, out, _ = run(capsys, "tools", "list", "--no-mcp", "--json")
    data = json.loads(out)
    assert data["skills"][0]["warnings"]

    report = doctor.run(workspace, offline=True)
    warns = [c for c in report.checks if c.name == "Skill Duzy"]
    assert warns and warns[0].status == "warn" and "diy skills check" in warns[0].hint


def test_new_skill_template_is_compliant(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(capsys, "new", "skill", "Notatka_Spotkania")[0] == 0
    code, out, _ = run(capsys, "skills", "check")
    assert code == 0, out
    assert "OK    notatka-spotkania" in out
    assert "Zgodne ze standardem: 1 z 1." in out


def test_skills_check(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = workspace / ".diy" / "skills"
    make_skill(root, "dobry")
    make_skill(root, "zly_skill")
    make_skill(root, "inny", name="obcy")
    code, out, _ = run(capsys, "skills", "check")
    assert code == 1
    assert "OK    dobry" in out
    assert "UWAGA zly_skill" in out
    assert "BŁĄD  inny" in out
    code, out, _ = run(capsys, "skills", "check", str(root / "dobry"))
    assert code == 0
    code, out, _ = run(capsys, "skills", "check", "--json")
    data = json.loads(out)
    assert data["noncompliant"] == 2


# --- źródła (F-25) ---


def test_parse_source_github() -> None:
    s = si.parse_source("https://github.com/anthropics/skills")
    assert (s.kind, s.location, s.ref, s.subpath) == (
        "github",
        "https://github.com/anthropics/skills",
        None,
        "",
    )
    s = si.parse_source("https://github.com/anthropics/skills/tree/main/skills/pdf")
    assert (s.ref, s.subpath) == ("main", "skills/pdf")
    s = si.parse_source("https://github.com/a/b/blob/v1/x/y/SKILL.md", ref="dev")
    assert (s.ref, s.subpath) == ("dev", "x/y")
    s = si.parse_source("https://github.com/a/b.git", path="skills")
    assert (s.location, s.subpath) == ("https://github.com/a/b", "skills")
    assert si.github_archive_url(s.location, None) == "https://codeload.github.com/a/b/zip/HEAD"
    assert si.github_archive_url(s.location, "v1") == "https://codeload.github.com/a/b/zip/v1"


def test_parse_source_other(tmp_path: Path) -> None:
    assert si.parse_source("https://example.com/s.zip").kind == "url"
    assert si.parse_source("https://gitlab.com/a/b.git").kind == "git"
    assert si.parse_source("git@example.com:a/b.git").kind == "git"
    with pytest.raises(ConfigError, match="Nie wiem"):
        si.parse_source("https://example.com/strona")
    with pytest.raises(ConfigError, match="Nie ma katalogu"):
        si.parse_source(str(tmp_path / "brak"))
    with pytest.raises(ConfigError, match=r"'\.\.'"):
        si.parse_source(str(tmp_path), path="../x")
    make_skill(tmp_path, "a")
    assert si.parse_source(str(tmp_path / "a" / "SKILL.md")).location == str(tmp_path / "a")
    (tmp_path / "s.zip").write_bytes(b"")
    assert si.parse_source(str(tmp_path / "s.zip")).kind == "zip"


def _zip(entries: dict[str, str], symlinks: dict[str, str] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in entries.items():
            zf.writestr(name, text)
        for name, target in (symlinks or {}).items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, target)
    return buf.getvalue()


def repo_zip() -> bytes:
    """Układ jak w anthropics/skills: katalog główny z archiwum GitHuba, skills/<nazwa>/."""
    return _zip(
        {
            "skills-main/README.md": "# skille\n",
            "skills-main/skills/pdf/SKILL.md": skill_md("pdf", extra="license: Apache-2.0\n"),
            "skills-main/skills/pdf/scripts/fill.py": "print('x')\n",
            "skills-main/skills/pdf/LICENSE.txt": "Apache\n",
            "skills-main/skills/docx/SKILL.md": skill_md("docx"),
            "skills-main/skills/docx/ooxml/README.md": "x\n",
            # skill zagnieżdżony w innym skillu nie jest osobnym skillem
            "skills-main/skills/docx/inner/SKILL.md": skill_md("inner"),
            "skills-main/template/SKILL.md": skill_md("template-skill"),
            "skills-main/.git/SKILL.md": skill_md("git"),
        },
        symlinks={"skills-main/skills/pdf/link": "/etc/passwd"},
    )


def test_safe_extract_and_find(tmp_path: Path) -> None:
    archive = tmp_path / "a.zip"
    archive.write_bytes(repo_zip())
    root = si.safe_extract(archive, tmp_path / "out")
    assert root.name == "skills-main"
    assert not (root / "skills" / "pdf" / "link").exists()
    found = [p.relative_to(root).as_posix() for p in si.find_skills(root)]
    assert found == ["skills/docx", "skills/pdf", "template"]
    assert [p.name for p in si.find_skills(root, "skills/pdf")] == ["pdf"]
    with pytest.raises(ConfigError, match="nie ma katalogu"):
        si.find_skills(root, "brak")

    pdf = si.inspect(root / "skills" / "pdf", root)
    assert pdf.ok and pdf.check is not None and pdf.check.compliant
    assert pdf.license == "Apache-2.0"
    assert pdf.scripts == ["scripts/fill.py"]
    assert pdf.source_path == "skills/pdf"
    # template/ ma w polu name "template-skill": katalog dostanie tę nazwę
    template = si.inspect(root / "template", root)
    assert template.renamed and template.name == "template-skill" and template.ok


@pytest.mark.parametrize("bad", ["../evil.txt", "/abs.txt", "a/../../evil.txt"])
def test_safe_extract_rejects_bad_paths(tmp_path: Path, bad: str) -> None:
    archive = tmp_path / "a.zip"
    archive.write_bytes(_zip({bad: "x"}))
    with pytest.raises(si.ImportFailed, match="niebezpieczną"):
        si.safe_extract(archive, tmp_path / "out")


def test_safe_extract_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    archive = tmp_path / "a.zip"
    archive.write_bytes(_zip({"a/x.txt": "x" * 100}))
    monkeypatch.setattr(si, "MAX_UNPACKED", 10)
    with pytest.raises(si.ImportFailed, match="MB"):
        si.safe_extract(archive, tmp_path / "out")
    (tmp_path / "zly.zip").write_bytes(b"to nie zip")
    with pytest.raises(si.ImportFailed, match="poprawne archiwum"):
        si.safe_extract(tmp_path / "zly.zip", tmp_path / "out2")


# --- diy skills add ---


def test_add_from_directory(
    workspace: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "zrodlo"
    make_skill(src, "raport", extra="license: MIT\n")
    write(src / "raport" / "wzor.md", "wzór\n")
    code, out, _ = run(capsys, "skills", "add", str(src / "raport"), "--yes")
    assert code == 0, out
    target = workspace / ".diy" / "skills" / "raport"
    assert (target / "wzor.md").is_file()
    info = json.loads((target / si.SOURCE_FILE).read_text(encoding="utf-8"))
    assert info["kind"] == "dir" and info["installed"]
    assert "licencja: MIT" in out and "zgodny ze standardem" in out
    assert "raport" in reg.load_registry(workspace).skills

    # ponownie: bez --force błąd, z --force nadpisuje
    code, _, err = run(capsys, "skills", "add", str(src / "raport"), "--yes")
    assert code == 2 and "--force" in err
    write(src / "raport" / "nowy.md", "x\n")
    assert run(capsys, "skills", "add", str(src / "raport"), "--yes", "--force")[0] == 0
    assert (target / "nowy.md").is_file()


def test_add_selection_global_and_errors(
    workspace: Path, tmp_path: Path, isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    archive = tmp_path / "repo.zip"
    archive.write_bytes(repo_zip())

    code, _, err = run(capsys, "skills", "add", str(archive), "--yes")
    assert code == 2
    assert "Źródło ma 3 skilli" in err and "--all" in err

    code, out, _ = run(capsys, "skills", "add", str(archive), "-s", "pdf", "-g", "--yes")
    assert code == 0, out
    assert (isolated_env / "skills" / "pdf" / "scripts" / "fill.py").is_file()
    assert not (isolated_env / "skills" / "pdf" / "link").exists()
    assert "skrypty: scripts/fill.py" in out

    code, _, err = run(capsys, "skills", "add", str(archive), "-s", "brak", "--yes")
    assert code == 2 and "nie ma skilli: brak" in err

    code, out, _ = run(capsys, "skills", "add", str(archive), "--all", "--yes")
    assert code == 0
    installed = sorted(p.name for p in (workspace / ".diy" / "skills").iterdir())
    assert installed == ["docx", "pdf", "template-skill"]
    assert "katalog template zostanie zapisany jako template-skill" in out


def test_add_rejects_broken_and_strict(
    workspace: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "zrodlo"
    write(src / "zly" / "SKILL.md", "bez nagłówka\n")
    make_skill(src, "Stary_Skill", name="stary_skill")
    code, _, err = run(capsys, "skills", "add", str(src), "--all", "--yes")
    assert code == 1
    assert "Pominięto skille z błędami: 1" in err
    assert (workspace / ".diy" / "skills" / "stary_skill").is_dir()

    code, _, err = run(capsys, "skills", "add", str(src / "Stary_Skill"), "--strict", "--yes")
    assert code == 1 and "--strict" in err


def test_add_asks_for_confirmation(
    workspace: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_skill(tmp_path / "z", "raport")
    source = str(tmp_path / "z" / "raport")
    # bez terminala i bez --yes: błąd z podpowiedzią
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    code, _, err = run(capsys, "skills", "add", source)
    assert code == 2 and "--yes" in err

    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda _q="": "n")
    code, out, _ = run(capsys, "skills", "add", source)
    assert code == 1 and "Anulowano" in out
    assert not (workspace / ".diy" / "skills" / "raport").exists()

    monkeypatch.setattr("builtins.input", lambda _q="": "t")
    code, out, _ = run(capsys, "skills", "add", source)
    assert code == 0 and "Instaluj tylko skille ze źródeł, którym ufasz" in out
    assert (workspace / ".diy" / "skills" / "raport" / "SKILL.md").is_file()


class _ZipHandler(http.server.BaseHTTPRequestHandler):
    payload = b""
    paths: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        type(self).paths.append(self.path)
        if not self.path.endswith(".zip") and "/zip/" not in self.path:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        self.wfile.write(self.payload)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def zip_server() -> Iterator[str]:
    _ZipHandler.payload = repo_zip()
    _ZipHandler.paths = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ZipHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_add_from_url_and_github(
    workspace: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    zip_server: str,
) -> None:
    code, _, err = run(capsys, "skills", "add", f"{zip_server}/repo.zip", "-s", "docx", "-y")
    assert code == 0, err
    assert "Pobieram" in err
    assert (workspace / ".diy" / "skills" / "docx" / "SKILL.md").is_file()

    # GitHub: adres archiwum wskazuje na lokalny serwer zamiast codeload.github.com
    monkeypatch.setattr(
        si,
        "github_archive_url",
        lambda repo, ref: f"{zip_server}/{repo.split('github.com/')[1]}/zip/{ref or 'HEAD'}",
    )
    code, _, err = run(
        capsys, "skills", "add", "https://github.com/anthropics/skills/tree/main/skills/pdf", "-y"
    )
    assert code == 0, err
    assert _ZipHandler.paths[-1] == "/anthropics/skills/zip/main"
    info = json.loads(
        (workspace / ".diy" / "skills" / "pdf" / si.SOURCE_FILE).read_text(encoding="utf-8")
    )
    assert info == {
        "source": "https://github.com/anthropics/skills",
        "kind": "github",
        "ref": "main",
        "path": "skills/pdf",
        "installed": info["installed"],
    }


def test_download_errors(tmp_path: Path, zip_server: str) -> None:
    with pytest.raises(si.ImportFailed, match="HTTP 404"):
        si.download(f"{zip_server}/brak", tmp_path / "a.zip", None)
    with pytest.raises(si.ImportFailed, match="Nie udało się pobrać"):
        si.download("http://127.0.0.1:9/x.zip", tmp_path / "b.zip", None, timeout=2)


def test_download_limit(tmp_path: Path, zip_server: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(si, "MAX_DOWNLOAD", 10)
    with pytest.raises(si.ImportFailed, match="większe niż"):
        si.download(f"{zip_server}/a.zip", tmp_path / "a.zip", None)


def test_git_source_without_git(
    workspace: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(si.shutil, "which", lambda _name: None)
    code, _, err = run(capsys, "skills", "add", "https://gitlab.com/a/b.git", "-y")
    assert code == 1
    assert "potrzebny jest program git" in err and "Download ZIP" in err
