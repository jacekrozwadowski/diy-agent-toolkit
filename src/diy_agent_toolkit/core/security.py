"""Bezpieczeństwo agenta: komendy powłoki (F-41), katalogi poza workspace (F-40).

Ustawienia pochodzą z pliku użytkownika ``~/.diy/config.toml`` i z opcji wiersza poleceń.
Plik projektu (``<workspace>/.diy/config.toml``) może je tylko zaostrzyć (``[shell]
enabled = false``), bo obce repozytorium nie powinno dawać sobie dostępu do komputera.

.. code-block:: toml

    [shell]
    enabled = true                       # domyślnie false: agent nie uruchamia komend
    allow = ["git status", "git diff*", "pytest*"]   # bez pytania; * = dowolny ciąg
    timeout = 120                        # sekundy na jedną komendę

    [access]
    read = ["D:/dane"]                   # agent czyta, nie zmienia
    write = ["D:/wyniki"]                # agent czyta i zapisuje (w czacie za zgodą)

    [log]
    tools = true                         # dziennik wywołań narzędzi (F-42), domyślnie true

    [skills]
    scripts = true                       # narzędzie run_skill_script (F-26), domyślnie true
    allow = ["pdf", "raport-*"]          # skrypty tych skilli bez pytania (też w diy run)
    timeout = 300                        # sekundy na jeden skrypt

Komendy z listy ``allow`` działają bez pytania tylko wtedy, gdy nie sklejają kilku komend
ani nie przekierowują wyjścia (``&&``, ``|``, ``;``, ``>``, ...): ``git status && del x``
nie pasuje do wzorca ``git status*``.
"""

from __future__ import annotations

import contextlib
import fnmatch
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

# Narzędzie agenta do komend powłoki (zgoda w przepływie: approve: [shell]).
SHELL_TOOL = "shell"

# Narzędzie agenta do skryptów skilli (F-26; zgoda w przepływie: approve: [run_skill_script]).
SCRIPT_TOOL = "run_skill_script"

# Katalog wirtualny, pod którym agent widzi katalogi spoza workspace (F-40).
EXTRA_ROOT = "/zewn/"

DEFAULT_SHELL_TIMEOUT = 120
DEFAULT_SCRIPT_TIMEOUT = 300
MAX_SHELL_OUTPUT = 100_000

# Znaki, które sklejają komendy, przekierowują wyjście albo podstawiają wynik innej
# komendy (sh i cmd.exe). Komenda z nimi nigdy nie jest zatwierdzana z listy.
_UNSAFE = re.compile(r"[;&|<>`\n\r]|\$\(")

_SHELL_KEYS = {"enabled", "allow", "timeout"}
_ACCESS_KEYS = {"read", "write"}
_LOG_KEYS = {"tools"}
_SKILLS_KEYS = {"scripts", "allow", "timeout"}


@dataclass(frozen=True)
class ShellSettings:
    enabled: bool = False
    allow: tuple[str, ...] = ()
    timeout: int = DEFAULT_SHELL_TIMEOUT


@dataclass(frozen=True)
class ScriptSettings:
    """Sekcja ``[skills]``: skrypty skilli (F-26)."""

    enabled: bool = True
    # Skille (nazwy, ``*`` i ``?`` jak w plikach), których skrypty działają bez pytania.
    allow: tuple[str, ...] = ()
    timeout: int = DEFAULT_SCRIPT_TIMEOUT

    def allowed(self, skill: str) -> bool:
        return any(fnmatch.fnmatchcase(skill, p) for p in self.allow if p.strip())


@dataclass(frozen=True)
class ExtraDir:
    """Katalog spoza workspace widoczny dla agenta jako ``/zewn/<nazwa>/``."""

    path: Path
    write: bool
    name: str

    @property
    def mount(self) -> str:
        return f"{EXTRA_ROOT}{self.name}/"


@dataclass(frozen=True)
class SecuritySettings:
    shell: ShellSettings = field(default_factory=ShellSettings)
    dirs: tuple[ExtraDir, ...] = ()
    tool_log: bool = True
    scripts: ScriptSettings = field(default_factory=ScriptSettings)

    def with_shell(self, enabled: bool | None) -> SecuritySettings:
        """Opcja ``--shell`` / ``--no-shell`` z wiersza poleceń."""
        if enabled is None:
            return self
        return replace(self, shell=replace(self.shell, enabled=enabled))

    def with_dirs(self, read: Iterable[str] = (), write: Iterable[str] = ()) -> SecuritySettings:
        """Opcje ``--add-dir`` / ``--add-dir-write`` z wiersza poleceń."""
        read, write = list(read), list(write)
        if not read and not write:
            return self
        known = [(str(d.path), d.write) for d in self.dirs]
        return replace(
            self,
            dirs=build_dirs([*known, *((p, False) for p in read), *((p, True) for p in write)]),
        )


def normalize_command(command: str) -> str:
    return " ".join(command.split())


def command_allowed(command: str, patterns: Iterable[str]) -> bool:
    """Czy komenda pasuje do listy dozwolonych (i nie skleja kilku komend)."""
    if _UNSAFE.search(command):
        return False
    cmd = normalize_command(command)
    if not cmd:
        return False
    return any(fnmatch.fnmatchcase(cmd, normalize_command(p)) for p in patterns if p.strip())


def secret_env_names(extra: Iterable[str] = ()) -> set[str]:
    """Zmienne, których komendy powłoki nie dostają (N-20)."""
    from diy_agent_toolkit.core.config import DEFAULT_KEY_ENV

    names = set(DEFAULT_KEY_ENV.values()) | set(extra)
    names |= {"DIY_PROXY_USER", "DIY_PROXY_PASSWORD", "DIY_MCP_TOKEN"}
    return names


_SECRET_NAME = re.compile(r"(API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD)$", re.IGNORECASE)


def shell_env(extra_secrets: Iterable[str] = ()) -> dict[str, str]:
    """Środowisko komend: jak toolkitu, ale bez kluczy API, tokenów i haseł."""
    hidden = secret_env_names(extra_secrets)
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in hidden
        and (k == "DIY_HOME" or not k.startswith("DIY_"))
        and not _SECRET_NAME.search(k)
    }
    # Programy w Pythonie uruchamiane przez agenta piszą w UTF-8 (polskie znaki).
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _str_list(value: Any, where: str, key: str) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(
            tr("{where}: pole {key} musi być listą napisów.").format(where=where, key=key)
        )
    return value


def _check_keys(data: Mapping[str, Any], allowed: set[str], where: str) -> None:
    unknown = set(data) - allowed
    if unknown:
        raise ConfigError(
            tr("{where}: nieznane pola {x}.").format(where=where, x=", ".join(sorted(unknown))),
            hint=tr("Dozwolone pola: {x}.").format(x=", ".join(sorted(allowed))),
        )


def _section(data: Mapping[str, Any], name: str, path: Path | None) -> Mapping[str, Any]:
    raw = data.get(name, {})
    if not isinstance(raw, dict):
        raise ConfigError(
            tr("W pliku {path} sekcja [{name}] ma zły format.").format(path=path, name=name)
        )
    return raw


def _mount_name(path: Path, used: set[str]) -> str:
    base = re.sub(r"[^\w.-]+", "_", path.name or path.anchor.strip(":\\/") or "dysk").strip("_")
    base = base or "katalog"
    name, i = base, 2
    while name.lower() in used:
        name, i = f"{base}-{i}", i + 1
    used.add(name.lower())
    return name


def build_dirs(entries: Iterable[tuple[str, bool]]) -> tuple[ExtraDir, ...]:
    """Katalogi z konfiguracji i opcji. Ten sam katalog dwa razy: wygrywa zapis."""
    merged: dict[Path, bool] = {}
    for raw, write in entries:
        path = Path(raw).expanduser().resolve()
        if not path.is_dir():
            raise ConfigError(
                tr("Katalog {raw!r} z ustawień dostępu (F-40) nie istnieje.").format(raw=raw),
                hint=tr("Popraw ścieżkę w sekcji [access] albo w opcji --add-dir."),
            )
        merged[path] = merged.get(path, False) or write
    used: set[str] = set()
    return tuple(ExtraDir(path=p, write=w, name=_mount_name(p, used)) for p, w in merged.items())


def security_from_config(
    user: Mapping[str, Any],
    project: Mapping[str, Any] | None = None,
    *,
    user_path: Path | None = None,
    project_path: Path | None = None,
) -> SecuritySettings:
    """Ustawienia bezpieczeństwa z wczytanych plików TOML (użytkownika i projektu)."""
    where = (
        tr("Plik {user_path}").format(user_path=user_path)
        if user_path
        else tr("Konfiguracja użytkownika")
    )
    shell_raw = _section(user, "shell", user_path)
    _check_keys(shell_raw, _SHELL_KEYS, tr("{where}, sekcja [shell]").format(where=where))
    enabled = shell_raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ConfigError(
            tr("{where}, sekcja [shell]: enabled musi być true albo false.").format(where=where)
        )
    timeout = shell_raw.get("timeout", DEFAULT_SHELL_TIMEOUT)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        raise ConfigError(
            tr("{where}, sekcja [shell]: timeout musi być liczbą sekund > 0.").format(where=where)
        )
    shell = ShellSettings(
        enabled=enabled,
        allow=tuple(_str_list(shell_raw.get("allow", []), where, "allow")),
        timeout=timeout,
    )

    access = _section(user, "access", user_path)
    _check_keys(access, _ACCESS_KEYS, tr("{where}, sekcja [access]").format(where=where))
    dirs = build_dirs(
        [
            *((p, False) for p in _str_list(access.get("read", []), where, "read")),
            *((p, True) for p in _str_list(access.get("write", []), where, "write")),
        ]
    )

    log = _section(user, "log", user_path)
    _check_keys(log, _LOG_KEYS, tr("{where}, sekcja [log]").format(where=where))
    tool_log = log.get("tools", True)
    if not isinstance(tool_log, bool):
        raise ConfigError(
            tr("{where}, sekcja [log]: tools musi być true albo false.").format(where=where)
        )

    skills_raw = _section(user, "skills", user_path)
    _check_keys(skills_raw, _SKILLS_KEYS, tr("{where}, sekcja [skills]").format(where=where))
    scripts_on = skills_raw.get("scripts", True)
    if not isinstance(scripts_on, bool):
        raise ConfigError(
            tr("{where}, sekcja [skills]: scripts musi być true albo false.").format(where=where)
        )
    script_timeout = skills_raw.get("timeout", DEFAULT_SCRIPT_TIMEOUT)
    if (
        not isinstance(script_timeout, int)
        or isinstance(script_timeout, bool)
        or script_timeout <= 0
    ):
        raise ConfigError(
            tr("{where}, sekcja [skills]: timeout musi być liczbą sekund > 0.").format(where=where)
        )
    scripts = ScriptSettings(
        enabled=scripts_on,
        allow=tuple(_str_list(skills_raw.get("allow", []), where, "allow")),
        timeout=script_timeout,
    )

    if project:
        pwhere = (
            tr("Plik {project_path}").format(project_path=project_path)
            if project_path
            else tr("Konfiguracja projektu")
        )
        pshell = _section(project, "shell", project_path)
        if set(pshell) - {"enabled"} or pshell.get("enabled", False) is not False:
            raise ConfigError(
                tr(
                    "{pwhere}: projekt może tylko wyłączyć komendy powłoki ([shell] "
                    "enabled = false)."
                ).format(pwhere=pwhere),
                hint=tr(
                    "Komendy i listę dozwolonych włącza się w ~/.diy/config.toml albo "
                    "opcją --shell."
                ),
            )
        if "enabled" in pshell:
            shell = replace(shell, enabled=False)
        pskills = _section(project, "skills", project_path)
        if set(pskills) - {"scripts"} or pskills.get("scripts", False) is not False:
            raise ConfigError(
                tr(
                    "{pwhere}: projekt może tylko wyłączyć skrypty skilli ([skills] "
                    "scripts = false)."
                ).format(pwhere=pwhere),
                hint=tr("Listę skilli bez pytania ustawia się w ~/.diy/config.toml."),
            )
        if "scripts" in pskills:
            scripts = replace(scripts, enabled=False)
        for name in ("access", "log"):
            if name in project:
                raise ConfigError(
                    tr("{pwhere}: sekcja [{name}] działa tylko w ~/.diy/config.toml.").format(
                        pwhere=pwhere, name=name
                    ),
                    hint=tr("Dostęp poza workspace i dziennik ustawia użytkownik, nie projekt."),
                )
    return SecuritySettings(shell=shell, dirs=dirs, tool_log=tool_log, scripts=scripts)


def prompt_note(security: SecuritySettings, *, shell_mode: str) -> str:
    """Dopisek do promptu systemowego: co agent może poza plikami workspace."""
    import platform

    lines: list[str] = []
    if security.shell.enabled:
        system = platform.system() or "nieznany"
        shell = "cmd.exe" if os.name == "nt" else "sh"
        lines.append(
            tr(
                "Możesz uruchamiać komendy powłoki narzędziem {SHELL_TOOL} (system "
                "{system}, powłoka {shell}); katalogiem bieżącym jest workspace. "
                "Uruchamiaj jedną komendę naraz."
            ).format(SHELL_TOOL=SHELL_TOOL, system=system, shell=shell)
        )
        if security.shell.allow and shell_mode != "all":
            lines.append(
                tr("Bez pytania działają komendy pasujące do listy: ")
                + ", ".join(security.shell.allow)
                + "."
            )
        if shell_mode == "allowlist":
            lines.append(tr("Pracujesz bez człowieka: komendy spoza tej listy zostaną odrzucone."))
    if security.dirs:
        lines.append(tr("Poza workspace masz dostęp tylko do tych katalogów:"))
        for d in security.dirs:
            mode = tr("odczyt i zapis") if d.write else tr("tylko odczyt")
            lines.append(f"- {d.mount} ({mode}) = {d.path}")
        lines.append(
            tr("Nie widać ich w ls /, ale ls {EXTRA_ROOT}<nazwa>/ i read_file działają.").format(
                EXTRA_ROOT=EXTRA_ROOT
            )
        )
    return "\n".join(lines)


# --- uruchamianie komend ---


def _windows_codepages() -> list[str]:
    """Strony kodowe konsoli Windows (np. cp852 dla cmd.exe, cp1250 dla programów ANSI)."""
    pages: list[str] = []
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        for cp in (kernel32.GetConsoleOutputCP(), kernel32.GetOEMCP(), kernel32.GetACP()):
            if cp and cp != 65001 and f"cp{cp}" not in pages:
                pages.append(f"cp{cp}")
    except Exception:  # pragma: no cover - tylko Windows
        pass
    return pages


def decode_output(data: bytes) -> str:
    """Wyjście komendy jako tekst.

    Najpierw UTF-8 (git, Python z PYTHONIOENCODING, nowsze programy), potem strony kodowe
    konsoli Windows (wbudowane komendy cmd.exe piszą w OEM, np. cp852), na końcu kodowanie
    systemu. Bez tego polskie znaki zamieniają się w „krzaki”.
    """
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    import locale

    candidates = _windows_codepages() if os.name == "nt" else []
    candidates.append(locale.getpreferredencoding(False) or "latin-1")
    for encoding in candidates:
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class CommandResult:
    output: str
    exit_code: int | None
    timed_out: bool = False
    truncated: bool = False


def _kill_tree(process: Any) -> None:
    import signal
    import subprocess

    try:
        if os.name == "nt":
            # Zamyka też procesy uruchomione przez cmd.exe (sam kill zostawiłby je).
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except Exception:  # pragma: no cover
        pass
    with contextlib.suppress(Exception):
        process.kill()


def run_command(
    command: str | list[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: int,
    max_output: int = MAX_SHELL_OUTPUT,
) -> CommandResult:
    """Uruchamia komendę w powłoce systemu (cmd.exe albo sh), wyjście jako bajty.

    Lista (``[program, arg, ...]``) uruchamia program bez powłoki (skrypty skilli, F-26).
    """
    import subprocess

    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    process = subprocess.Popen(
        command,
        shell=isinstance(command, str),
        cwd=str(cwd),
        env=dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        **kwargs,
    )
    timed_out = False
    try:
        data, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(process)
        try:
            data, _ = process.communicate(timeout=5)
        except Exception:  # pragma: no cover
            data = b""
    truncated = len(data) > max_output
    text = decode_output(data[:max_output])
    return CommandResult(
        output=text,
        exit_code=None if timed_out else process.returncode,
        timed_out=timed_out,
        truncated=truncated,
    )


# --- izolacja skilli (F-43) ---------------------------------------------------------


def _path_key(path: str, fold: bool) -> tuple[str, ...]:
    parts = Path(path).parts
    return tuple(p.casefold() for p in parts) if fold else parts


@dataclass(frozen=True)
class SkillGuard:
    """Pilnuje, żeby agent z polem ``skills`` czytał tylko pliki swoich skilli (F-43).

    ``roots`` to katalogi ze skillami (``~/.diy/skills``, ``<workspace>/.diy/skills``),
    a ``allowed`` to katalogi skilli agenta. Ścieżka w katalogu skilli, która nie leży
    w dozwolonym skillu, jest blokowana. Sprawdzamy ścieżkę dosłowną i po rozwiązaniu
    symlinków, a na Windows bez rozróżniania wielkości liter (``fold``).
    """

    roots: tuple[tuple[tuple[str, ...], frozenset[str]], ...]
    fold: bool = False

    @classmethod
    def build(
        cls, roots: Iterable[Path], allowed: Iterable[Path], *, fold: bool | None = None
    ) -> SkillGuard:
        fold = os.name == "nt" if fold is None else fold
        allowed_keys = set()
        for path in allowed:
            for variant in {os.path.abspath(path), os.path.realpath(path)}:
                allowed_keys.add(_path_key(variant, fold))
        entries: dict[tuple[str, ...], frozenset[str]] = {}
        for root in roots:
            for variant in {os.path.abspath(root), os.path.realpath(root)}:
                key = _path_key(variant, fold)
                names = frozenset(
                    k[len(key)] for k in allowed_keys if len(k) == len(key) + 1 and k[:-1] == key
                )
                entries[key] = entries.get(key, frozenset()) | names
        return cls(roots=tuple(entries.items()), fold=fold)

    def blocks(self, path: str | Path) -> bool:
        """``True``, gdy ``path`` leży w katalogu skilli, ale nie w skillu agenta."""
        for variant in {os.path.abspath(path), os.path.realpath(path)}:
            key = _path_key(variant, self.fold)
            for root, names in self.roots:
                if (
                    len(key) > len(root)
                    and key[: len(root)] == root
                    and key[len(root)] not in names
                ):
                    return True
        return False
