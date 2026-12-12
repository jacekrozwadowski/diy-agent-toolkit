"""``diy new tool|skill|agent|flow <nazwa>``: szkielet gotowy do edycji (F-14, F-58, F-59)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from string import Template
from typing import Annotated, Any

import typer

from diy_agent_toolkit import COMMAND_NAME
from diy_agent_toolkit.cli._common import guarded
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import lang, pick, tr

app = typer.Typer(
    help=tr("Utwórz szkielet własnego narzędzia, skilla, agenta albo przepływu."),
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)

_TOOL_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SKILL_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_AGENT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_RESERVED = {"tool", "test", "conftest"}

GlobalOpt = Annotated[
    bool,
    typer.Option("--global", "-g", help=tr("Utwórz w ~/.diy (dostępne we wszystkich katalogach).")),
]
WorkspaceOpt = Annotated[
    Path | None,
    typer.Option("--workspace", "-C", help=tr("Katalog projektu (domyślnie bieżący).")),
]
ForceOpt = Annotated[bool, typer.Option("--force", help=tr("Nadpisz istniejące pliki."))]
DescriptionOpt = Annotated[
    str | None,
    typer.Option(
        "--opis",
        "--description",
        help=tr("Opis słowny: plik napisze agent-konstruktor (wymaga modelu)."),
    ),
]
ProfileOpt = Annotated[
    str | None, typer.Option("--profile", "-p", help=tr("Profil modelu dla --opis."))
]
YesOpt = Annotated[
    bool,
    typer.Option(
        "--yes",
        "-y",
        help=tr("Nie pytaj przed uruchomieniem testów kodu napisanego przez model."),
    ),
]


@dataclass(frozen=True)
class Target:
    base: Path
    project: Path | None

    def show(self, path: Path) -> str:
        root = self.project
        if root is not None:
            try:
                return str(path.relative_to(root))
            except ValueError:
                pass
        return str(path)


def _target(global_: bool, workspace: Path | None, sub: str) -> Target:
    from diy_agent_toolkit.core import config

    if global_:
        return Target(base=config.diy_home() / sub, project=None)
    root = (workspace or Path.cwd()).resolve()
    if not root.is_dir():
        raise ConfigError(tr("Katalog {root} nie istnieje.").format(root=root))
    return Target(base=root / config.PROJECT_DIR / sub, project=root)


def _render(template: str, **values: str) -> str:
    files = resources.files("diy_agent_toolkit.templates")
    # Szablony angielskie leżą w templates/en/ (F-36).
    localized = files.joinpath("en", template)
    source = localized if lang() == "en" and localized.is_file() else files.joinpath(template)
    text = source.read_text("utf-8")
    return Template(text).substitute(values)


def _write(files: dict[Path, str], force: bool) -> None:
    existing = [p for p in files if p.exists()]
    if existing and not force:
        names = ", ".join(str(p) for p in existing)
        raise ConfigError(
            tr("Plik już istnieje: {names}.").format(names=names),
            hint=tr("Nadpisanie: dodaj --force."),
        )
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        # Znaki końca linii zgodne z systemem (na Windows CRLF), jak przy ręcznej edycji.
        path.write_text(content, encoding="utf-8")


def _trust_project(target: Target) -> None:
    # Plik utworzony przez użytkownika: katalog projektu staje się zaufany (N-23).
    if target.project is not None:
        from diy_agent_toolkit.core.registry import trust

        trust(target.project)


def _report(target: Target, files: list[Path], steps: list[str]) -> None:
    print(tr("Utworzono:"))
    for path in files:
        print(f"  {target.show(path)}")
    print(tr("Dalej:"))
    for number, step in enumerate(steps, start=1):
        print(f"  {number}. {step}")


@app.command(
    "tool",
    help=tr(
        "Narzędzie: funkcja Pythona z @tool i test; z --opis pisze je "
        "agent-konstruktor i uruchamia testy."
    ),
    epilog=tr(
        'Przykład: diy new tool kurs_walut --opis "Pobiera średni kurs '
        'waluty z API NBP dla podanego kodu, np. EUR"'
    ),
)
@guarded
def new_tool(
    name: Annotated[str, typer.Argument(help=tr("Nazwa, np. kurs_walut (litery, cyfry, _)."))],
    description: DescriptionOpt = None,
    profile_name: ProfileOpt = None,
    yes: YesOpt = False,
    global_: GlobalOpt = False,
    workspace: WorkspaceOpt = None,
    force: ForceOpt = False,
) -> int:
    from diy_agent_toolkit.core.registry import TOOLS_DIR

    func = name.replace("-", "_").lower()
    if not _TOOL_RE.match(func) or func in _RESERVED:
        raise ConfigError(
            tr("Zła nazwa narzędzia {name!r}.").format(name=name),
            hint=tr("Użyj małych liter, cyfr i _, zaczynając od litery, np. kurs_walut."),
        )
    target = _target(global_, workspace, TOOLS_DIR)
    tool_path = target.base / f"{func}.py"
    test_path = target.base / f"test_{func}.py"
    if description:
        existing = [p for p in (tool_path, test_path) if p.exists()]
        if existing and not force:
            names = ", ".join(str(p) for p in existing)
            raise ConfigError(
                tr("Plik już istnieje: {names}.").format(names=names),
                hint=tr("Nadpisanie: dodaj --force."),
            )
        code, test_code, example = _build_tool_files(func, description, target, profile_name, yes)
        _write({tool_path: code, test_path: test_code}, force=True)
        _trust_project(target)
        _report(
            target,
            [tool_path, test_path],
            [
                tr("Przejrzyj kod w {show} (napisał go model; testy przeszły)").format(
                    show=target.show(tool_path)
                ),
                tr("Wypróbuj bez modelu: {COMMAND_NAME} tools test {func} {example}")
                .format(COMMAND_NAME=COMMAND_NAME, func=func, example=example)
                .rstrip(),
                tr(
                    'Użyj: {COMMAND_NAME} (czat) albo {COMMAND_NAME} run "...": agent '
                    "widzi narzędzie automatycznie"
                ).format(COMMAND_NAME=COMMAND_NAME),
            ],
        )
        return 0
    values = {"name": func, "func": func, "module": func}
    _write(
        {
            tool_path: _render("tool.py.tmpl", **values),
            test_path: _render("test_tool.py.tmpl", **values),
        },
        force,
    )
    _trust_project(target)
    _report(
        target,
        [tool_path, test_path],
        [
            tr("Zmień kod, opis i parametry w {show}").format(show=target.show(tool_path)),
            tr(
                "Sprawdź bez modelu: {COMMAND_NAME} tools test {func} (albo z "
                'argumentami: --arg tekst="Ala ma kota")'
            ).format(COMMAND_NAME=COMMAND_NAME, func=func),
            tr(
                'Użyj: {COMMAND_NAME} (czat) albo {COMMAND_NAME} run "...": agent '
                "widzi narzędzie automatycznie"
            ).format(COMMAND_NAME=COMMAND_NAME),
        ],
    )
    return 0


@app.command(
    "skill",
    help=tr(
        "Skill: katalog z SKILL.md (instrukcje dla agenta) i przykładem; z "
        "--opis pisze go agent-konstruktor."
    ),
    epilog=tr(
        'Przykład: diy new skill notatka-ze-spotkania --opis "Zamienia '
        "surowe notatki ze spotkania w podsumowanie z decyzjami i "
        'zadaniami"'
    ),
)
@guarded
def new_skill(
    name: Annotated[
        str, typer.Argument(help=tr("Nazwa, np. raport-tygodniowy (litery, cyfry, -)."))
    ],
    description: DescriptionOpt = None,
    profile_name: ProfileOpt = None,
    global_: GlobalOpt = False,
    workspace: WorkspaceOpt = None,
    force: ForceOpt = False,
) -> int:
    from diy_agent_toolkit.core.registry import SKILL_FILE, SKILLS_DIR

    skill = name.replace("_", "-").lower()
    if not _SKILL_RE.match(skill) or len(skill) > 64:
        raise ConfigError(
            tr("Zła nazwa skilla {name!r}.").format(name=name),
            hint=tr("Użyj małych liter, cyfr i -, np. raport-tygodniowy."),
        )
    target = _target(global_, workspace, SKILLS_DIR)
    folder = target.base / skill
    skill_path = folder / SKILL_FILE
    example_path = folder / pick("przyklad.md", "example.md")
    title = skill.replace("-", " ").capitalize()
    if description:
        if skill_path.exists() and not force:
            raise ConfigError(
                tr("Plik już istnieje: {skill_path}.").format(skill_path=skill_path),
                hint=tr("Nadpisanie: dodaj --force."),
            )
        text = _build_skill_text(skill, description, target, profile_name)
        _write({skill_path: text}, force=True)
        _report(
            target,
            [skill_path],
            [
                tr("Przejrzyj {show} (napisał go model)").format(show=target.show(skill_path)),
                tr("Sprawdź: {COMMAND_NAME} tools list").format(COMMAND_NAME=COMMAND_NAME),
                tr(
                    "Użyj: {COMMAND_NAME} (czat); agent sięga po skill, gdy pasuje do zadania"
                ).format(COMMAND_NAME=COMMAND_NAME),
            ],
        )
        return 0
    _write(
        {
            skill_path: _render("SKILL.md.tmpl", name=skill, title=title),
            example_path: _render("przyklad.md.tmpl", name=skill),
        },
        force,
    )
    _report(
        target,
        [skill_path, example_path],
        [
            tr("Wpisz opis (description) i kroki w {show}").format(show=target.show(skill_path)),
            tr("Sprawdź, czy skill jest poprawny: {COMMAND_NAME} tools list").format(
                COMMAND_NAME=COMMAND_NAME
            ),
            tr("Użyj: {COMMAND_NAME} (czat); agent sięga po skill, gdy pasuje do zadania").format(
                COMMAND_NAME=COMMAND_NAME
            ),
        ],
    )
    return 0


@app.command("agent", help=tr("Agent: plik TOML z opisem, promptem, narzędziami i skillami."))
@guarded
def new_agent(
    name: Annotated[str, typer.Argument(help=tr("Nazwa, np. analityk (litery, cyfry, - i _)."))],
    global_: GlobalOpt = False,
    workspace: WorkspaceOpt = None,
    force: ForceOpt = False,
) -> int:
    from diy_agent_toolkit.core.agents import DEFAULT_AGENT
    from diy_agent_toolkit.core.registry import AGENTS_DIR

    agent = name.lower()
    if not _AGENT_RE.match(agent):
        raise ConfigError(
            tr("Zła nazwa agenta {name!r}.").format(name=name),
            hint=tr("Użyj małych liter, cyfr, - i _, np. analityk."),
        )
    target = _target(global_, workspace, AGENTS_DIR)
    path = target.base / f"{agent}.toml"
    _write({path: _render("agent.toml.tmpl", name=agent)}, force)
    steps = [
        tr("Uzupełnij opis, prompt i listę narzędzi w {show}").format(show=target.show(path)),
        tr(
            'Uruchom: {COMMAND_NAME} run {agent} "zadanie" albo {COMMAND_NAME} chat --agent {agent}'
        ).format(COMMAND_NAME=COMMAND_NAME, agent=agent),
    ]
    if agent == DEFAULT_AGENT:
        steps.insert(0, tr("Ten plik zastępuje wbudowanego agenta default"))
    _report(target, [path], steps)
    return 0


@app.command(
    "flow",
    help=tr(
        "Przepływ (automatyzacja): plik YAML z przykładem, z --python "
        "funkcja @flow, a z --opis pisze go agent-konstruktor."
    ),
    epilog=tr(
        'Przykład: diy new flow raport --opis "Co rano podsumuj nowe pliki z dane/ do raport.md"'
    ),
)
@guarded
def new_flow(
    name: Annotated[
        str, typer.Argument(help=tr("Nazwa, np. raport-dzienny (litery, cyfry, - i _)."))
    ],
    python: Annotated[
        bool, typer.Option("--python", help=tr("Przepływ w Pythonie (funkcja z @flow)."))
    ] = False,
    description: Annotated[
        str | None,
        typer.Option(
            "--opis",
            "--description",
            help=tr("Opis słowny: plik napisze agent-konstruktor (wymaga modelu)."),
        ),
    ] = None,
    profile_name: Annotated[
        str | None, typer.Option("--profile", "-p", help=tr("Profil modelu dla --opis."))
    ] = None,
    global_: GlobalOpt = False,
    workspace: WorkspaceOpt = None,
    force: ForceOpt = False,
) -> int:
    from diy_agent_toolkit.core.flows import FLOWS_DIR, NAME_RE

    flow_name = name.lower().replace("_", "-") if not python else name.lower()
    if not NAME_RE.match(flow_name):
        raise ConfigError(
            tr("Zła nazwa przepływu {name!r}.").format(name=name),
            hint=tr("Użyj małych liter, cyfr, - i _, np. raport-dzienny."),
        )
    if python and description:
        raise ConfigError(tr("--opis tworzy przepływ YAML; nie łącz go z --python."))
    target = _target(global_, workspace, FLOWS_DIR)
    if python:
        func = flow_name.replace("-", "_")
        path = target.base / f"{func}.py"
        shown = target.show(path)
        _write({path: _render("flow.py.tmpl", name=flow_name, func=func, path=shown)}, force)
        _trust_project(target)
        steps = [
            tr("Zmień parametry i kroki w {shown}").format(shown=shown),
            tr("Sprawdź: {COMMAND_NAME} flow show {shown}").format(
                COMMAND_NAME=COMMAND_NAME, shown=shown
            ),
            tr('Uruchom: {COMMAND_NAME} run {shown} --input temat="kot"').format(
                COMMAND_NAME=COMMAND_NAME, shown=shown
            ),
        ]
        _report(target, [path], steps)
        return 0
    path = target.base / f"{flow_name}.yaml"
    shown = target.show(path)
    if description:
        _write({path: _build_flow_text(flow_name, description, path, target, profile_name)}, force)
        steps = [
            tr("Przejrzyj plik {shown} (napisał go model)").format(shown=shown),
            tr("Sprawdź: {COMMAND_NAME} flow validate {shown}").format(
                COMMAND_NAME=COMMAND_NAME, shown=shown
            ),
            tr("Uruchom: {COMMAND_NAME} run {shown} --input ...").format(
                COMMAND_NAME=COMMAND_NAME, shown=shown
            ),
        ]
    else:
        _write({path: _render("flow.yaml.tmpl", name=flow_name, path=shown)}, force)
        steps = [
            tr("Zmień parametry i kroki w {shown}").format(shown=shown),
            tr("Sprawdź bez uruchamiania: {COMMAND_NAME} flow validate {shown}").format(
                COMMAND_NAME=COMMAND_NAME, shown=shown
            ),
            tr('Uruchom: {COMMAND_NAME} run {shown} --input temat="kot"').format(
                COMMAND_NAME=COMMAND_NAME, shown=shown
            ),
            tr(
                "Harmonogram (cron / Windows): {COMMAND_NAME} flow schedule {shown} --at 07:00"
            ).format(COMMAND_NAME=COMMAND_NAME, shown=shown),
        ]
    _trust_project(target)
    _report(target, [path], steps)
    return 0


def _builder_model(target: Target, profile_name: str | None) -> tuple[Any, Any, Any]:
    """Model dla agenta-konstruktora: (model, profil, ustawienia)."""
    from diy_agent_toolkit.core import config, providers, usage

    root = target.project
    config.load_env_files(root)
    settings = config.load_settings(root)
    profile = settings.profile(profile_name)
    usage.set_source("new")  # kalkulator kosztów (F-09)
    return providers.build_chat_model(profile, settings.network), profile, settings


def _friendly(exc: Exception, profile: Any, settings: Any) -> Exception:
    from diy_agent_toolkit.core import providers

    friendly = providers.describe_provider_error(exc, profile, settings.network)
    return friendly if friendly is not None else exc


def _build_tool_files(
    name: str, description: str, target: Target, profile_name: str | None, yes: bool
) -> tuple[str, str, str]:
    """Agent-konstruktor (F-15): model pisze narzędzie i test, toolkit uruchamia testy."""
    import sys

    from diy_agent_toolkit.cli._common import ask_yes_no
    from diy_agent_toolkit.core.tool_builder import ToolBuild, build_tool, example_args

    if not yes:
        if not sys.stdin.isatty():
            raise ConfigError(
                tr(
                    "Agent-konstruktor uruchamia testy kodu napisanego przez model, a "
                    "nie ma kogo zapytać o zgodę."
                ),
                hint=tr("Dodaj --yes, jeśli się zgadzasz."),
            )
        print(
            tr(
                "Agent-konstruktor napisze kod narzędzia i testy, a toolkit "
                "uruchomi je na tym komputerze (osobny proces, bez kluczy API w "
                "środowisku)."
            )
        )
        if not ask_yes_no(tr("Kontynuować?")):
            raise ConfigError(tr("Przerwano na prośbę użytkownika."))
    model, profile, settings = _builder_model(target, profile_name)
    workspace = target.project or Path.cwd()

    def progress(attempt: int, build: ToolBuild) -> None:
        passed = sum(1 for t in build.tests if t.get("ok"))
        if build.ok:
            print(
                tr("Próba {attempt}: testy przeszły ({passed}).").format(
                    attempt=attempt, passed=passed
                ),
                file=sys.stderr,
            )
        else:
            print(
                tr("Próba {attempt}: {errors} problemów, poprawiam…").format(
                    attempt=attempt, errors=len(build.errors)
                ),
                file=sys.stderr,
            )
            for error in build.errors[:3]:
                print(f"  - {error.splitlines()[-1][:160]}", file=sys.stderr)

    print(
        tr("Agent-konstruktor pisze narzędzie {name} (model {model})…").format(
            name=name, model=profile.model
        ),
        file=sys.stderr,
    )
    try:
        result = build_tool(model, description, name=name, workspace=workspace, on_attempt=progress)
    except Exception as exc:
        raise _friendly(exc, profile, settings) from exc
    if not result.ok:
        problems = "; ".join(e.splitlines()[-1] for e in result.errors[:3])
        raise ConfigError(
            tr("Model nie napisał działającego narzędzia po {attempts} próbach: {problems}").format(
                attempts=result.attempts, problems=problems
            ),
            hint=tr(
                "Doprecyzuj opis (dane wejściowe, wynik, przykład) albo zacznij od "
                "szablonu: {COMMAND_NAME} new tool {name} (bez --opis)."
            ).format(COMMAND_NAME=COMMAND_NAME, name=name),
        )
    header = tr("# Narzędzie napisane przez agenta-konstruktora na podstawie opisu:\n")
    header += "".join(f"#   {line}\n" for line in description.strip().splitlines())
    return header + result.code, result.test_code, example_args(result.info)


def _build_skill_text(name: str, description: str, target: Target, profile_name: str | None) -> str:
    """Agent-konstruktor (F-15): model pisze SKILL.md, toolkit sprawdza nagłówek."""
    import sys

    from diy_agent_toolkit.core.tool_builder import SkillBuild, build_skill

    model, profile, settings = _builder_model(target, profile_name)

    def progress(attempt: int, build: SkillBuild) -> None:
        if not build.ok:
            print(
                tr("Próba {attempt}: {x}; poprawiam…").format(
                    attempt=attempt, x="; ".join(build.errors)
                ),
                file=sys.stderr,
            )

    print(
        tr("Agent-konstruktor pisze skill {name} (model {model})…").format(
            name=name, model=profile.model
        ),
        file=sys.stderr,
    )
    try:
        result = build_skill(
            model,
            description,
            name=name,
            shell=settings.security.shell.enabled,
            on_attempt=progress,
        )
    except Exception as exc:
        raise _friendly(exc, profile, settings) from exc
    if not result.ok:
        raise ConfigError(
            tr("Model nie napisał poprawnego SKILL.md po {attempts} próbach: ").format(
                attempts=result.attempts
            )
            + "; ".join(result.errors),
            hint=tr(
                "Doprecyzuj opis albo zacznij od szablonu: {COMMAND_NAME} new skill {name}."
            ).format(COMMAND_NAME=COMMAND_NAME, name=name),
        )
    return result.text


def _build_flow_text(
    name: str, description: str, path: Path, target: Target, profile_name: str | None
) -> str:
    """Agent-konstruktor (F-59): model pisze plik, toolkit go sprawdza i odsyła błędy."""
    import sys

    from diy_agent_toolkit.core import config, providers, usage
    from diy_agent_toolkit.core.flow_builder import build_flow
    from diy_agent_toolkit.core.registry import load_registry

    root = target.project
    config.load_env_files(root)
    settings = config.load_settings(root)
    profile = settings.profile(profile_name)
    registry = load_registry(root, settings)
    usage.set_source("new")  # kalkulator kosztów (F-09)
    model = providers.build_chat_model(profile, settings.network)

    def progress(attempt: int, errors: list[str]) -> None:
        if errors:
            print(
                tr("Próba {attempt}: {errors} błędów, poprawiam…").format(
                    attempt=attempt, errors=len(errors)
                ),
                file=sys.stderr,
            )

    print(
        tr("Agent-konstruktor pisze przepływ (model {model})…").format(model=profile.model),
        file=sys.stderr,
    )
    try:
        result = build_flow(
            model, description, name=name, path=path, registry=registry, on_attempt=progress
        )
    except Exception as exc:
        friendly = providers.describe_provider_error(exc, profile, settings.network)
        if friendly is not None:
            raise friendly from exc
        raise
    if not result.report.ok:
        problems = "; ".join(result.report.errors[:5])
        raise ConfigError(
            tr("Model nie napisał poprawnego przepływu po {attempts} próbach: {problems}").format(
                attempts=result.attempts, problems=problems
            ),
            hint=tr("Doprecyzuj opis albo zacznij od szablonu: diy new flow <nazwa> (bez --opis)."),
        )
    for warning in result.report.warnings:
        print(tr("Uwaga: {warning}").format(warning=warning), file=sys.stderr)
    header = tr("# Przepływ napisany przez agenta-konstruktora na podstawie opisu:\n")
    header += "".join(f"#   {line}\n" for line in description.strip().splitlines())
    return header + result.text
