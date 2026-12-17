"""Diagnostyka instalacji i konfiguracji (F-33, ``diy doctor``).

Każde sprawdzenie zwraca ``Check`` ze stanem ``ok``, ``warn``, ``error`` albo ``info``.
Błąd (``error``) oznacza, że toolkit nie zadziała (np. brak klucza, zła wersja zależności,
brak połączenia z modelem); ostrzeżenie, że coś może przeszkadzać. Klucze i hasła nigdy
nie są wypisywane w całości.
"""

from __future__ import annotations

import os
import platform
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from diy_agent_toolkit import __version__
from diy_agent_toolkit.core import config, keystore
from diy_agent_toolkit.core.errors import DiyError
from diy_agent_toolkit.i18n import tr

DIST_NAME = "diy-agent-toolkit"
MIN_PYTHON = (3, 11)
# Dodatki, które sprawdzamy (dev i all to nie funkcje).
EXTRAS = {
    "mcp": tr("serwery MCP i serwer diy mcp"),
    "mistral": tr("dostawca Mistral AI"),
    "pdf": tr("czytanie PDF (read_pdf)"),
    "keyring": tr("klucze w systemowym magazynie haseł"),
}

OK, WARN, ERROR, INFO = "ok", "warn", "error", "info"


@dataclass
class Check:
    section: str
    name: str
    status: str
    detail: str = ""
    hint: str = ""


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)

    def add(self, section: str, name: str, status: str, detail: str = "", hint: str = "") -> Check:
        check = Check(section, name, status, detail, hint)
        self.checks.append(check)
        return check

    @property
    def errors(self) -> list[Check]:
        return [c for c in self.checks if c.status == ERROR]

    @property
    def warnings(self) -> list[Check]:
        return [c for c in self.checks if c.status == WARN]

    @property
    def exit_code(self) -> int:
        return 1 if self.errors else 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": not self.errors,
            "errors": len(self.errors),
            "warnings": len(self.warnings),
            "checks": [asdict(c) for c in self.checks],
        }


def mask_secret(value: str) -> str:
    """``sk-proj-abc...wxyz`` -> ``sk-…wxyz``; krótkie wartości całkiem ukryte."""
    value = value.strip()
    if len(value) < 12:
        return "***"
    return f"{value[:3]}…{value[-4:]}"


# --- system i zależności ---


def check_system(report: Report) -> None:
    section = "System"
    version = sys.version.split()[0]
    if sys.version_info[:2] >= MIN_PYTHON:
        report.add(section, "Python", OK, f"{version} ({sys.executable})")
    else:
        report.add(
            section,
            "Python",
            ERROR,
            version,
            tr("Wymagany Python {MIN_PYTHON}.{MIN_PYTHON2} lub nowszy.").format(
                MIN_PYTHON=MIN_PYTHON[0], MIN_PYTHON2=MIN_PYTHON[1]
            ),
        )
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    report.add(
        section,
        "System",
        INFO,
        f"{platform.system()} {platform.release()} ({platform.machine()})"
        + (tr(", środowisko wirtualne") if in_venv else ""),
    )
    report.add(section, "diy-agent-toolkit", INFO, __version__)


def _requirements() -> list[Any] | None:
    from importlib import metadata

    from packaging.requirements import Requirement

    try:
        raw = metadata.requires(DIST_NAME) or []
    except metadata.PackageNotFoundError:
        return None
    return [Requirement(r) for r in raw]


def _extra_of(req: Any) -> str | None:
    marker = str(req.marker or "")
    if "extra" not in marker:
        return None
    for name in [*EXTRAS, "dev", "all"]:
        if f'extra == "{name}"' in marker:
            return name
    return "?"


def _installed(name: str) -> str | None:
    from importlib import metadata

    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def check_dependencies(report: Report) -> None:
    section = tr("Zależności")
    reqs = _requirements()
    if reqs is None:
        report.add(
            section,
            tr("Pakiet"),
            WARN,
            tr(
                "{DIST_NAME} nie jest zainstalowany jako pakiet (uruchomiony z kodu źródłowego)"
            ).format(DIST_NAME=DIST_NAME),
            tr('Zainstaluj: pip install -e ".[dev]" albo plik .whl.'),
        )
        return
    bad: list[str] = []
    core: list[str] = []
    extras: dict[str, list[tuple[Any, str | None]]] = {}
    for req in reqs:
        extra = _extra_of(req)
        version = _installed(req.name)
        if extra is None:
            if req.marker is not None and not req.marker.evaluate({"extra": ""}):
                continue  # zależność tylko na inny system
            if version is None:
                bad.append(
                    tr("{name}: brak (wymagane {specifier})").format(
                        name=req.name, specifier=req.specifier
                    )
                )
            elif version not in req.specifier:
                bad.append(
                    tr("{name} {version} (wymagane {specifier})").format(
                        name=req.name, version=version, specifier=req.specifier
                    )
                )
            else:
                core.append(f"{req.name} {version}")
        elif extra in EXTRAS:
            extras.setdefault(extra, []).append((req, version))
    if bad:
        report.add(
            section,
            tr("Instalacja podstawowa"),
            ERROR,
            "; ".join(bad),
            tr('Zainstaluj ponownie: pip install --upgrade "{DIST_NAME}"').format(
                DIST_NAME=DIST_NAME
            ),
        )
    else:
        important = [c for c in core if c.split()[0] in ("deepagents", "langchain-openai")]
        report.add(
            section,
            tr("Instalacja podstawowa"),
            OK,
            tr("{core} paczek w wymaganych wersjach ({x})").format(
                core=len(core), x=", ".join(important)
            ),
        )
    for extra, label in EXTRAS.items():
        items = extras.get(extra, [])
        missing = [r.name for r, v in items if v is None]
        wrong = [f"{r.name} {v}" for r, v in items if v is not None and v not in r.specifier]
        name = f"[{extra}] {label}"
        if items and not missing and not wrong:
            versions = ", ".join(f"{r.name} {v}" for r, v in items)
            report.add(section, name, OK, versions)
        elif wrong:
            report.add(
                section,
                name,
                WARN,
                tr("wersje spoza zakresu: ") + ", ".join(wrong),
                f'pip install --upgrade "{DIST_NAME}[{extra}]"',
            )
        else:
            report.add(
                section, name, INFO, tr("nie zainstalowany"), f'pip install "{DIST_NAME}[{extra}]"'
            )


# --- konfiguracja, klucze, sieć ---


def _env_source(name: str, before: set[str], files: list[Path]) -> str:
    if name in before:
        return tr("zmienna środowiskowa")
    from dotenv import dotenv_values

    for path in files:
        if name in dotenv_values(path):
            return str(path)
    if keystore.was_loaded(name):
        return tr("magazyn haseł")
    return tr("zmienna środowiskowa")


def check_keystore(report: Report) -> None:
    """Magazyn haseł (F-35): czy działa i czy da się z niego czytać zapisane klucze."""
    section = tr("Konfiguracja")
    stored = keystore.names()
    state = keystore.status()
    if not state.installed:
        if stored:
            report.add(
                section,
                tr("Magazyn haseł"),
                ERROR,
                tr("klucze {x} są w magazynie, a biblioteki keyring brak").format(
                    x=", ".join(stored)
                ),
                keystore.INSTALL_HINT,
            )
        return
    if not state.available:
        report.add(
            section,
            tr("Magazyn haseł"),
            ERROR if stored else INFO,
            state.detail,
            tr("Zapisuj klucze w ~/.diy/.env (diy keys move NAZWA --to env).") if stored else "",
        )
        return
    detail = state.detail + (tr(" · zapisane: {x}").format(x=", ".join(stored)) if stored else "")
    problem = keystore.problem()
    if problem:
        report.add(section, tr("Magazyn haseł"), WARN, f"{detail} · {problem}")
    else:
        report.add(section, tr("Magazyn haseł"), OK, detail)


def check_config(report: Report, workspace: Path) -> config.Settings | None:
    section = tr("Konfiguracja")
    user_path = config.user_config_path()
    if user_path.is_file():
        report.add(section, tr("Plik użytkownika"), OK, str(user_path))
    else:
        report.add(
            section,
            tr("Plik użytkownika"),
            WARN,
            tr("brak {user_path}").format(user_path=user_path),
            tr("Uruchom `diy init`, żeby wybrać dostawcę i zapisać klucz."),
        )
    project_path = config.project_config_path(workspace)
    if project_path.is_file():
        report.add(section, tr("Plik projektu"), OK, str(project_path))
    try:
        settings = config.load_settings(workspace)
    except DiyError as exc:
        report.add(section, tr("Wczytanie"), ERROR, exc.message, exc.hint or "")
        return None
    if settings.default_profile not in settings.profiles:
        report.add(
            section,
            tr("Profil domyślny"),
            ERROR,
            tr("default_profile = {default_profile!r}, a takiego profilu nie ma").format(
                default_profile=settings.default_profile
            ),
            tr("Dostępne: {x}.").format(x=", ".join(sorted(settings.profiles))),
        )
    else:
        report.add(section, tr("Profil domyślny"), OK, settings.default_profile)
    return settings


def check_profile(
    report: Report,
    profile: config.Profile,
    *,
    env_before: set[str],
    env_files: list[Path],
    required: bool,
) -> bool:
    """Paczka dostawcy i klucz. Zwraca True, gdy profil nadaje się do testu połączenia."""
    from diy_agent_toolkit.core import providers

    section = tr("Profil {name}").format(name=profile.name)
    where = f", {profile.base_url}" if profile.base_url else ""
    pdf = profile.pdf_mode()
    report.add(
        section,
        "Model",
        INFO,
        tr("{provider} · {model}{where} · PDF: ").format(
            provider=profile.provider, model=profile.model, where=where
        )
        + (tr("czyta model") if pdf == "model" else tr("tekst z read_pdf")),
    )
    if not profile.verify_ssl:
        report.add(
            section,
            tr("Certyfikat HTTPS"),
            WARN,
            tr("weryfikacja wyłączona (verify_ssl = false): klucz i rozmowę można podsłuchać"),
            tr(
                "Lepiej: ca_bundle = plik PEM z certyfikatem serwera (lub CA firmy) albo "
                "system_certs = true w sekcji [network], a potem usuń verify_ssl z profilu."
            ),
        )
        providers.mark_warned(profile.name)
    try:
        config.validate_profile(profile)
        providers.require_package(profile)
    except DiyError as exc:
        report.add(section, tr("Dostawca"), ERROR, exc.message, exc.hint or "")
        return False
    env = profile.key_env()
    if not env:
        report.add(section, tr("Klucz API"), INFO, tr("profil nie używa klucza (serwer lokalny)"))
        return True
    value = os.environ.get(env)
    if value:
        source = _env_source(env, env_before, env_files)
        report.add(section, tr("Klucz API"), OK, f"{env} = {mask_secret(value)} ({source})")
        return True
    needed = profile.provider in config.DEFAULT_KEY_ENV
    report.add(
        section,
        tr("Klucz API"),
        (ERROR if required else WARN) if needed else INFO,
        tr("zmienna {env} nie jest ustawiona").format(env=env),
        (
            tr(
                "Uruchom `diy init`, `diy keys set {env}` albo dodaj {env}=... do ~/.diy/.env."
            ).format(env=env)
            + keystore.missing_hint(env)
        )
        if needed
        else "",
    )
    return not needed


def check_network(
    report: Report,
    settings: config.Settings,
    env_before: set[str] | None = None,
    env_files: list[Path] | None = None,
) -> None:
    from diy_agent_toolkit.core.network import mask_url

    section = tr("Sieć")
    net = settings.network
    if net.proxy:
        auth = net.proxy_auth()
        who = (
            tr(", login {auth} z {proxy_user_env}").format(
                auth=auth[0], proxy_user_env=net.proxy_user_env
            )
            if auth
            else ""
        )
        report.add(section, "Proxy", OK, f"{mask_url(net.proxy)}{who}")
        if auth and auth[1] and env_before is not None:
            source = _env_source(net.proxy_password_env, env_before, env_files or [])
            report.add(section, tr("Hasło do proxy"), OK, f"{net.proxy_password_env} ({source})")
        if auth and not auth[1]:
            report.add(
                section,
                tr("Hasło do proxy"),
                WARN,
                tr("zmienna {proxy_password_env} jest pusta").format(
                    proxy_password_env=net.proxy_password_env
                ),
                tr("Dodaj {proxy_password_env}=... do ~/.diy/.env albo uruchom `diy init`.").format(
                    proxy_password_env=net.proxy_password_env
                ),
            )
    else:
        env_proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
        if env_proxy:
            report.add(
                section,
                "Proxy",
                INFO,
                tr("ze zmiennej HTTPS_PROXY: {mask_url}").format(mask_url=mask_url(env_proxy)),
            )
        else:
            report.add(section, "Proxy", INFO, tr("bez proxy"))
    if net.no_proxy:
        report.add(section, tr("Bez proxy"), INFO, net.no_proxy)
    if net.ca_bundle:
        # Istnienie pliku sprawdza już wczytanie konfiguracji (validate_network).
        report.add(section, tr("Plik CA"), OK, str(Path(net.ca_bundle).expanduser()))
    if net.system_certs:
        report.add(
            section, tr("Certyfikaty systemu"), OK, tr("weryfikacja HTTPS magazynem systemu")
        )


def check_dirs(report: Report, workspace: Path) -> None:
    section = tr("Katalogi")
    home = config.diy_home()
    try:
        home.mkdir(parents=True, exist_ok=True)
        probe = home / ".doctor-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        report.add(
            section, tr("Katalog toolkitu"), OK, tr("{home} (zapis działa)").format(home=home)
        )
    except OSError as exc:
        report.add(
            section,
            tr("Katalog toolkitu"),
            ERROR,
            f"{home}: {exc.strerror or exc}",
            tr("Sprawdź uprawnienia albo ustaw inny katalog zmienną DIY_HOME."),
        )
    report.add(section, tr("Katalog roboczy"), INFO, str(workspace))


def check_registry(report: Report, workspace: Path, settings: config.Settings, mcp: bool) -> None:
    from diy_agent_toolkit.core import registry as reg

    section = tr("Projekt")
    try:
        registry = reg.load_registry(workspace, settings, with_mcp=mcp)
    except DiyError as exc:
        report.add(section, tr("Rejestr"), ERROR, exc.message, exc.hint or "")
        return
    report.add(
        section,
        tr("Elementy"),
        INFO,
        tr(
            "narzędzia: {tools}, skille: {skills}, agenci: {agents}, serwery MCP: {mcp_servers}"
        ).format(
            tools=len(registry.tools),
            skills=len(registry.skills),
            agents=len(registry.agents),
            mcp_servers=len(registry.mcp_servers),
        ),
    )
    for problem in registry.problems:
        report.add(section, "Problem", WARN, problem)
    # Skille niezgodne ze standardem Agent Skills (F-24): działają, ale warto je poprawić.
    for entry in sorted(registry.skills.values(), key=lambda s: s.name):
        if entry.warnings:
            report.add(
                section,
                tr("Skill {name}").format(name=entry.name),
                WARN,
                "; ".join(entry.warnings),
                tr("Szczegóły: diy skills check {path}").format(path=entry.path),
            )
    check_skill_deps(report, registry, settings)
    check_plugins(report, registry)
    check_subagents(report, registry)
    if registry.untrusted:
        report.add(
            section,
            tr("Zaufanie"),
            INFO,
            tr("własny kod projektu (.diy/) nie jest wczytywany, bo katalog nie jest zaufany"),
            tr("Zaufaj mu poleceniem: diy tools trust"),
        )


def check_skill_deps(report: Report, registry: Any, settings: config.Settings) -> None:
    """Zależności skryptów skilli (F-27): brakujące pakiety i stara wersja Pythona."""
    from diy_agent_toolkit.core import skill_deps
    from diy_agent_toolkit.core.skill_scripts import skills_with_scripts

    with_scripts = skills_with_scripts(registry.skills.values())
    if not with_scripts:
        return
    section = tr("Projekt")
    if not settings.security.scripts.enabled:
        report.add(
            section,
            tr("Skrypty skilli"),
            INFO,
            tr("wyłączone ([skills] scripts = false); skille ze skryptami: {x}").format(
                x=", ".join(s.name for s in with_scripts)
            ),
        )
        return
    for entry in with_scripts:
        deps = skill_deps.check(entry.name, entry.path)
        if not deps.ok:
            report.add(
                section,
                tr("Skrypty skilla {name}").format(name=entry.name),
                WARN,
                deps.summary(),
                tr("Zainstaluj: diy skills deps {name}").format(name=entry.name),
            )


def check_plugins(report: Report, registry: Any) -> None:
    """Pluginy (F-29): lista i brakujące zależności narzędzi. Problemy z odczytem pluginów
    są już w ``registry.problems``."""
    from diy_agent_toolkit.core import plugins

    section = tr("Projekt")
    for plugin in registry.plugins:
        kind = (
            tr("podpięty z {path}").format(path=plugin.path) if plugin.linked else str(plugin.path)
        )
        report.add(
            section,
            tr("Plugin {name}").format(name=plugin.name),
            INFO,
            f"{plugin.summary()} ({tr(plugin.scope)}, {kind})",
        )
        if plugin.requirements is None and not plugin.tool_files:
            continue
        deps = plugins.deps_report(plugin)
        if not deps.ok:
            report.add(
                section,
                tr("Zależności pluginu {name}").format(name=plugin.name),
                WARN,
                deps.summary(),
                tr("Zainstaluj: diy plugins deps {name}").format(name=plugin.name),
            )


def check_subagents(report: Report, registry: Any) -> None:
    """Drzewa podagentów (F-19): cykle, zbyt głębokie zagnieżdżenie, koszt poziomów."""
    from diy_agent_toolkit.core.builder import try_resolve

    for name in registry.agent_names():
        if not registry.agent(name).subagents:
            continue
        resolved, error = try_resolve(registry, name)
        if error:
            report.add(tr("Projekt"), tr("Agent {name}").format(name=name), WARN, error)
            continue
        assert resolved is not None
        depth = max(d for d, _ in resolved.walk())
        if depth >= 2:
            count = sum(1 for d, _ in resolved.walk() if d)
            report.add(
                tr("Projekt"),
                tr("Agent {name}").format(name=name),
                INFO,
                tr("podagenci na {depth} poziomach ({count} łącznie, limit {max_depth})").format(
                    depth=depth, count=count, max_depth=registry.max_depth
                ),
                tr("Każdy poziom ma własny kontekst i zużywa osobno tokeny."),
            )


# --- połączenie z modelem ---


def check_connection(
    report: Report,
    profile: config.Profile,
    settings: config.Settings,
    connect: Callable[[config.Profile, Any], str] | None = None,
) -> None:
    from diy_agent_toolkit.core import providers

    connect = connect or providers.check_connection
    section = tr("Profil {name}").format(name=profile.name)
    start = time.perf_counter()
    try:
        reply = connect(profile, settings.network)
    except DiyError as exc:
        report.add(section, tr("Połączenie"), ERROR, exc.message, exc.hint or "")
        return
    except Exception as exc:
        report.add(
            section,
            tr("Połączenie"),
            ERROR,
            f"{type(exc).__name__}: {exc}"[:300],
            tr("Uruchom z opcją --debug, żeby zobaczyć szczegóły."),
        )
        return
    took = time.perf_counter() - start
    answer = " ".join(reply.split())[:40]
    report.add(
        section,
        tr("Połączenie"),
        OK,
        tr("model odpowiedział w {took:.1f} s: {answer!r}").format(took=took, answer=answer),
    )


# --- całość ---


def run(
    workspace: Path,
    *,
    profiles: Iterable[str] = (),
    all_profiles: bool = False,
    offline: bool = False,
    connect: Callable[[config.Profile, Any], str] | None = None,
) -> Report:
    report = Report()
    check_system(report)
    check_dependencies(report)
    env_before = set(os.environ)
    env_files = config.load_env_files(workspace)
    settings = check_config(report, workspace)
    if settings is None:
        check_dirs(report, workspace)
        return report
    check_keystore(report)
    check_network(report, settings, env_before, env_files)
    wanted = list(dict.fromkeys(profiles))
    if all_profiles:
        builtin = config.builtin_profiles()
        wanted += [
            name
            for name, p in settings.profiles.items()
            if builtin.get(name) != p or name == settings.default_profile
        ]
    if not wanted:
        wanted = [settings.default_profile]
    for name in dict.fromkeys(wanted):
        try:
            profile = settings.profile(name)
        except DiyError as exc:
            report.add(
                tr("Profil {name}").format(name=name),
                tr("Profil"),
                ERROR,
                exc.message,
                exc.hint or "",
            )
            continue
        explicit = name in profiles or name == settings.default_profile
        usable = check_profile(
            report, profile, env_before=env_before, env_files=env_files, required=explicit
        )
        if offline:
            report.add(
                tr("Profil {name}").format(name=name),
                tr("Połączenie"),
                INFO,
                tr("pominięte (--offline)"),
            )
        elif usable:
            check_connection(report, profile, settings, connect)
    check_dirs(report, workspace)
    check_registry(report, workspace, settings, mcp=not offline)
    return report
