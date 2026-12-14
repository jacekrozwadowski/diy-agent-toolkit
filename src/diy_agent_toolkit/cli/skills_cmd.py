"""``diy skills``: import skilli (F-25) i sprawdzanie zgodności ze standardem (F-24)."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer

from diy_agent_toolkit import COMMAND_NAME
from diy_agent_toolkit.cli._common import ask_yes_no, eprint, guarded
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.skill_import import Candidate

app = typer.Typer(
    help=tr("Skille zgodne ze standardem Agent Skills: import i sprawdzanie."),
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)

WorkspaceOpt = Annotated[
    Path | None,
    typer.Option("--workspace", "-C", help=tr("Katalog projektu (domyślnie bieżący).")),
]
MAX_LISTED_SCRIPTS = 8


def _workspace(path: Path | None) -> Path:
    workspace = (path or Path.cwd()).resolve()
    if not workspace.is_dir():
        raise ConfigError(tr("Katalog {workspace} nie istnieje.").format(workspace=workspace))
    return workspace


def _size(num: int) -> str:
    if num < 1024:
        return f"{num} B"
    if num < 1024 * 1024:
        return f"{num / 1024:.0f} KB"
    return f"{num / (1024 * 1024):.1f} MB"


def _choose(found: list[Candidate], names: list[str], all_: bool) -> list[Candidate]:
    if names:
        by_name = {c.name: c for c in found} | {c.path.name: c for c in found}
        missing = [n for n in names if n not in by_name]
        if missing:
            known = ", ".join(sorted(c.name for c in found))
            raise ConfigError(
                tr("W źródle nie ma skilli: {missing}. Są: {known}.").format(
                    missing=", ".join(missing), known=known
                )
            )
        chosen: list[Candidate] = []
        for name in names:
            if by_name[name] not in chosen:
                chosen.append(by_name[name])
        return chosen
    if len(found) == 1 or all_:
        return found
    lines = "\n".join(f"  {c.name}  {_short(c.description)}" for c in found)
    raise ConfigError(
        tr("Źródło ma {count} skilli:\n{lines}").format(count=len(found), lines=lines),
        hint=tr("Wybierz: --skill <nazwa> (można powtarzać) albo --all."),
    )


def _short(text: str, width: int = 70) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def _show_candidate(c: Candidate, target: Path) -> None:
    from diy_agent_toolkit.core.skill_import import SKILL_FILE

    assert c.check is not None
    status = tr("zgodny ze standardem") if c.check.compliant else tr("niezgodny ze standardem")
    print(f"\n  {c.name}  ({status})")
    if c.description:
        print(tr("    opis: {description}").format(description=_short(c.description, 100)))
    print(
        tr("    licencja: {license}").format(license=c.license or tr("brak informacji"))
        + "  ·  "
        + tr("pliki: {count} ({size})").format(count=len(c.files), size=_size(c.size))
    )
    if c.renamed:
        print(
            tr("    katalog {old} zostanie zapisany jako {new} (jak pole name)").format(
                old=c.path.name, new=c.name
            )
        )
    if c.scripts:
        shown = ", ".join(c.scripts[:MAX_LISTED_SCRIPTS])
        more = len(c.scripts) - MAX_LISTED_SCRIPTS
        if more > 0:
            shown += tr(" i {more} innych").format(more=more)
        print(tr("    skrypty: {shown}").format(shown=shown))
    for warning in c.check.warnings:
        print(tr("    ! {warning}").format(warning=warning))
    for error in c.check.errors:
        print(tr("    BŁĄD: {error} ({file})").format(error=error, file=SKILL_FILE))
    print(tr("    cel: {target}").format(target=target / c.name))


@app.command(
    "add",
    help=tr(
        "Zainstaluj skille z repozytorium GitHub, archiwum .zip, adresu .zip albo katalogu "
        "(do .diy/skills/ projektu albo z --global do ~/.diy/skills/)."
    ),
    epilog=tr(
        "Przykłady: diy skills add https://github.com/anthropics/skills --skill pdf · "
        "diy skills add https://github.com/anthropics/skills/tree/main/skills/docx -g · "
        "diy skills add moje-skille.zip --all · diy skills add ../inny-projekt/.diy/skills/raport"
    ),
)
@guarded
def add_cmd(
    source: Annotated[
        str,
        typer.Argument(help=tr("Katalog, plik .zip, adres .zip albo repozytorium GitHub.")),
    ],
    skill: Annotated[
        list[str] | None,
        typer.Option("--skill", "-s", help=tr("Tylko ten skill ze źródła (można powtarzać).")),
    ] = None,
    all_: Annotated[
        bool, typer.Option("--all", help=tr("Wszystkie skille znalezione w źródle."))
    ] = False,
    ref: Annotated[
        str | None,
        typer.Option("--ref", help=tr("Gałąź, tag albo commit repozytorium (domyślnie główna).")),
    ] = None,
    path: Annotated[
        str | None,
        typer.Option("--path", help=tr("Podkatalog źródła, w którym szukać skilli.")),
    ] = None,
    global_: Annotated[
        bool,
        typer.Option(
            "--global", "-g", help=tr("Zainstaluj w ~/.diy/skills/ (dla wszystkich projektów).")
        ),
    ] = False,
    force: Annotated[
        bool, typer.Option("--force", help=tr("Nadpisz skill o tej samej nazwie."))
    ] = False,
    strict: Annotated[
        bool,
        typer.Option("--strict", help=tr("Odrzuć skille, które łamią standard Agent Skills.")),
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help=tr("Nie pytaj o potwierdzenie (ufam źródłu)."))
    ] = False,
    workspace: WorkspaceOpt = None,
) -> int:
    from diy_agent_toolkit.core import config
    from diy_agent_toolkit.core import skill_import as si
    from diy_agent_toolkit.core.registry import SKILLS_DIR, project_dir

    root = _workspace(workspace)
    base = config.diy_home() / SKILLS_DIR if global_ else project_dir(root) / SKILLS_DIR
    src = si.parse_source(source, ref=ref, path=path)
    network = None
    if src.kind in ("github", "url"):
        config.load_env_files(root)
        network = config.load_settings(root).network

    with tempfile.TemporaryDirectory(prefix="diy-skills-", ignore_cleanup_errors=True) as tmp:
        if src.kind in ("github", "url", "git"):
            eprint(tr("Pobieram {source}…").format(source=src.describe()))
        content = si.fetch(src, Path(tmp), network)
        dirs = si.find_skills(content, src.subpath)
        if not dirs:
            raise ConfigError(
                tr("W {source} nie ma żadnego katalogu z plikiem SKILL.md.").format(
                    source=src.describe()
                ),
                hint=tr("Wskaż podkatalog: --path <ścieżka>."),
            )
        found = [si.inspect(d, content) for d in dirs]
        chosen = _choose(found, skill or [], all_)

        print(
            tr("Źródło: {source}").format(source=src.describe())
            + "\n"
            + tr("Skille do instalacji ({count}):").format(count=len(chosen))
        )
        for c in chosen:
            _show_candidate(c, base)

        ready = [c for c in chosen if c.ok and not (strict and not c.check.compliant)]  # type: ignore[union-attr]
        rejected = len(chosen) - len(ready)
        if rejected:
            eprint(
                tr("\nPominięto skille z błędami: {count}.").format(count=rejected)
                if not strict
                else tr(
                    "\nPominięto skille z błędami lub niezgodne ze standardem (--strict): {count}."
                ).format(count=rejected)
            )
        if not ready:
            return 1
        names = [c.name for c in ready]
        if len(set(names)) != len(names):
            raise ConfigError(
                tr("Źródło ma kilka skilli o tej samej nazwie: wybierz jeden --skill.")
            )
        existing = [c.name for c in ready if (base / c.name).exists()]
        if existing and not force:
            raise ConfigError(
                tr("Skille już zainstalowane w {base}: {names}.").format(
                    base=base, names=", ".join(existing)
                ),
                hint=tr("Nadpisz je opcją --force."),
            )

        print(
            "\n"
            + tr(
                "Skill to instrukcje dla agenta. Agent wykonuje je jak polecenia użytkownika, "
                "a skrypty skilla może uruchomić, gdy ma włączoną powłokę ([shell]). "
                "Instaluj tylko skille ze źródeł, którym ufasz."
            )
        )
        if not yes:
            if not sys.stdin.isatty():
                raise ConfigError(
                    tr("Potrzebne potwierdzenie instalacji."),
                    hint=tr("Bez terminala dodaj --yes, jeśli ufasz źródłu."),
                )
            if not ask_yes_no(tr("Zainstalować {count} skill(e)?").format(count=len(ready))):
                print(tr("Anulowano."))
                return 1

        for c in ready:
            target = si.install(c, base, src, force=force)
            print(tr("Zainstalowano {name} → {target}").format(name=c.name, target=target))
    print(
        tr("Sprawdź: {COMMAND_NAME} tools list · użyj w czacie: {COMMAND_NAME}").format(
            COMMAND_NAME=COMMAND_NAME
        )
    )
    return 1 if rejected else 0


def _check_dirs(target: Path) -> list[Path]:
    from diy_agent_toolkit.core.skill_import import SKILL_FILE, find_skills

    if target.is_file() and target.name == SKILL_FILE:
        return [target.parent]
    if not target.is_dir():
        raise ConfigError(tr("Nie ma katalogu {target}.").format(target=target))
    return find_skills(target)


@app.command(
    "check",
    help=tr(
        "Sprawdź skille ze standardem Agent Skills (agentskills.io): wskazany katalog albo "
        "wszystkie skille projektu i użytkownika."
    ),
    epilog=tr(
        "Przykłady: diy skills check · diy skills check .diy/skills/raport · "
        "diy skills check --json"
    ),
)
@guarded
def check_cmd(
    target: Annotated[
        Path | None, typer.Argument(help=tr("Katalog skilla albo katalog ze skillami."))
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help=tr("Wynik jako JSON."))] = False,
    workspace: WorkspaceOpt = None,
) -> int:
    from diy_agent_toolkit.core import registry as reg
    from diy_agent_toolkit.core import skills
    from diy_agent_toolkit.core.registry import SKILL_FILE, read_frontmatter

    if target is not None:
        dirs = _check_dirs(target.expanduser().resolve())
    else:
        root = _workspace(workspace)
        dirs = []
        for _, directory in reg.scope_dirs(root, reg.SKILLS_DIR):
            if directory.is_dir():
                dirs.extend(sorted(p for p in directory.iterdir() if (p / SKILL_FILE).is_file()))
    results: list[dict[str, Any]] = []
    for directory in dirs:
        try:
            check = skills.check_frontmatter(
                read_frontmatter(directory / SKILL_FILE), directory.name
            )
        except Exception as exc:
            check = skills.SkillCheck(errors=[str(exc)])
        results.append(
            {
                "path": str(directory),
                "name": directory.name,
                "compliant": check.compliant,
                "errors": check.errors,
                "warnings": check.warnings,
            }
        )
    bad = sum(1 for r in results if not r["compliant"])
    if as_json:
        print(json.dumps({"skills": results, "noncompliant": bad}, ensure_ascii=False, indent=2))
        return 1 if bad else 0
    if not results:
        print(tr("Brak skilli do sprawdzenia."))
        return 0
    for r in results:
        label = "OK" if r["compliant"] else (tr("BŁĄD") if r["errors"] else tr("UWAGA"))
        print(f"{label:<5} {r['name']}  ({r['path']})")
        for error in r["errors"]:
            print(f"      - {error}")
        for warning in r["warnings"]:
            print(f"      - {warning}")
    print(
        tr("Zgodne ze standardem: {ok} z {total}.").format(
            ok=len(results) - bad, total=len(results)
        )
    )
    return 1 if bad else 0
