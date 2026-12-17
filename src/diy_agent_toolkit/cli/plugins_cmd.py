"""``diy plugins``: pluginy w układzie Claude Code z rozszerzeniami toolkitu (F-29)."""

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
    from diy_agent_toolkit.core.plugins import Found, Plugin
    from diy_agent_toolkit.core.skill_import import Source

app = typer.Typer(
    help=tr(
        "Pluginy w układzie Claude Code (skille, agenci, .mcp.json) z narzędziami tools/ "
        "i przepływami flows/: instalacja, lista, aktualizacja, usuwanie, zależności."
    ),
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)

WorkspaceOpt = Annotated[
    Path | None,
    typer.Option("--workspace", "-C", help=tr("Katalog projektu (domyślnie bieżący).")),
]
GlobalOpt = Annotated[
    bool,
    typer.Option(
        "--global",
        "-g",
        help=tr("Pluginy użytkownika w ~/.diy/plugins/ (dla wszystkich projektów)."),
    ),
]
YesOpt = Annotated[
    bool, typer.Option("--yes", "-y", help=tr("Nie pytaj o potwierdzenie (ufam źródłu)."))
]
MAX_LISTED = 8


def _workspace(path: Path | None) -> Path:
    workspace = (path or Path.cwd()).resolve()
    if not workspace.is_dir():
        raise ConfigError(tr("Katalog {workspace} nie istnieje.").format(workspace=workspace))
    return workspace


def _scope(global_: bool) -> str:
    from diy_agent_toolkit.core.registry import PROJECT, USER

    return USER if global_ else PROJECT


def _names(items: list[str]) -> str:
    shown = ", ".join(items[:MAX_LISTED])
    more = len(items) - MAX_LISTED
    if more > 0:
        shown += tr(" i {more} innych").format(more=more)
    return shown


def _confirm(question: str, yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        raise ConfigError(
            tr("Potrzebne potwierdzenie."),
            hint=tr("Bez terminala dodaj --yes, jeśli ufasz źródłu."),
        )
    if ask_yes_no(question):
        return True
    print(tr("Anulowano."))
    return False


def _show(plugin: Plugin, target: str, workspace: Path) -> None:
    from diy_agent_toolkit.core import plugins as plugmod

    head = plugin.name + (f" {plugin.version}" if plugin.version else "")
    print(f"\n  {head}")
    if plugin.description:
        print(tr("    opis: {description}").format(description=plugin.description))
    print(
        tr("    licencja: {license}").format(license=plugin.license or tr("brak informacji"))
        + (tr("  ·  autor: {author}").format(author=plugin.author) if plugin.author else "")
    )
    if plugin.skills:
        print(tr("    skille: {x}").format(x=_names([s.name for s in plugin.skills])))
    if plugin.agent_files:
        print(tr("    agenci: {x}").format(x=_names([p.stem for p in plugin.agent_files])))
    if plugin.tool_files:
        print(
            tr("    narzędzia (tools/): {x}").format(x=_names([p.name for p in plugin.tool_files]))
        )
    if plugin.flow_files:
        print(
            tr("    przepływy (flows/): {x}").format(x=_names([p.name for p in plugin.flow_files]))
        )
    for name, entry in plugin.mcp_servers.items():
        try:
            data, _ = plugmod.mcp_entry(plugin, name, entry, workspace)
            what = data.get("url") or " ".join(
                [str(data.get("command", "")), *map(str, data.get("args", []))]
            )
        except ConfigError as exc:
            what = exc.message
        print(tr("    serwer MCP {name}: {what}").format(name=name, what=what))
    if plugin.requirements is not None:
        report = plugmod.deps_report(plugin)
        if not report.ok:
            print(tr("    zależności: {summary}").format(summary=report.summary()))
    for path in plugin.agent_files:
        try:
            _, notes = plugmod.load_agent(path, plugin.label)
        except ConfigError as exc:
            notes = [exc.message]
        for note in notes:
            print(tr("    ! agent {name}: {note}").format(name=path.stem, note=note))
    for warning in plugin.warnings:
        print(tr("    ! {warning}").format(warning=warning))
    print(tr("    cel: {target}").format(target=target))


def _choose(found: list[Found], names: list[str], all_: bool) -> list[Found]:
    if not found:
        raise ConfigError(
            tr("W źródle nie ma pluginu."),
            hint=tr(
                "Plugin ma katalog .claude-plugin/ albo skills/, agents/, tools/, flows/. "
                "Wskaż podkatalog: --path <ścieżka>."
            ),
        )
    if names:
        by_name = {f.name: f for f in found}
        missing = [n for n in names if n not in by_name]
        if missing:
            raise ConfigError(
                tr("W źródle nie ma pluginów: {missing}. Są: {known}.").format(
                    missing=", ".join(missing), known=", ".join(sorted(by_name))
                )
            )
        chosen = [by_name[n] for n in dict.fromkeys(names)]
    elif len(found) == 1 or all_:
        chosen = found
    else:
        lines = "\n".join(f"  {f.name}" + (f"  ({f.note})" if f.note else "") for f in found)
        raise ConfigError(
            tr("Źródło ma {count} pluginów:\n{lines}").format(count=len(found), lines=lines),
            hint=tr("Wybierz: --plugin <nazwa> (można powtarzać) albo --all."),
        )
    unusable = [f for f in chosen if f.path is None]
    if unusable and not all_:
        f = unusable[0]
        raise ConfigError(tr("Plugin {name}: {note}").format(name=f.name, note=f.note))
    for f in unusable:
        eprint(tr("Pomijam plugin {name}: {note}").format(name=f.name, note=f.note))
    return [f for f in chosen if f.path is not None]


def _default_name(src: Source) -> str | None:
    if src.kind == "github":
        return src.location.rstrip("/").rsplit("/", 1)[-1]
    if src.kind == "git":
        tail = src.location.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
        return tail[:-4] if tail.endswith(".git") else tail
    if src.kind in ("zip", "url"):
        return Path(src.location.split("?", 1)[0]).stem
    return None


def _after_install(plugin: Plugin, scope: str, workspace: Path) -> None:
    from diy_agent_toolkit.core import plugins as plugmod
    from diy_agent_toolkit.core.registry import PROJECT, is_trusted

    if plugin.requirements is not None or plugin.tool_files:
        report = plugmod.deps_report(plugin)
        if not report.ok:
            print(tr("  ! {summary}").format(summary=report.summary()))
            print(
                tr("    Zainstaluj je: {COMMAND_NAME} plugins deps {name}").format(
                    COMMAND_NAME=COMMAND_NAME, name=plugin.name
                )
            )
    if scope == PROJECT and plugin.has_code and not is_trusted(workspace):
        print(
            tr(
                "  ! Kod pluginu projektu (narzędzia, serwery MCP, przepływy) działa dopiero w "
                "zaufanym katalogu: {COMMAND_NAME} tools trust"
            ).format(COMMAND_NAME=COMMAND_NAME)
        )


def _fetch_plugins(
    src: Source, tmp: Path, workspace: Path, names: list[str], all_: bool
) -> list[Plugin]:
    from diy_agent_toolkit.core import config
    from diy_agent_toolkit.core import plugins as plugmod
    from diy_agent_toolkit.core import skill_import as si

    network = None
    if src.kind in ("github", "url"):
        config.load_env_files(workspace)
        network = config.load_settings(workspace).network
        eprint(tr("Pobieram {source}…").format(source=src.describe()))
    elif src.kind == "git":
        eprint(tr("Pobieram {source}…").format(source=src.describe()))
    content = si.fetch(src, tmp, network)
    found = plugmod.find_plugins(content, src.subpath, _default_name(src))
    chosen = _choose(found, names, all_)
    out = []
    for item in chosen:
        assert item.path is not None
        out.append(plugmod.read_plugin(item.path, default_name=item.name))
    return out


@app.command(
    "add",
    help=tr(
        "Zainstaluj plugin z repozytorium GitHub, git, archiwum .zip albo katalogu (do "
        ".diy/plugins/ projektu albo z --global do ~/.diy/plugins/). --link podpina katalog "
        "bez kopiowania (zmiany widać od razu)."
    ),
    epilog=tr(
        "Przykłady: diy plugins add https://github.com/wlasciciel/narzedzia --plugin jira-testy "
        "· diy plugins add D:\\narzedzia\\plugins\\jira-testy --link -g · diy plugins add "
        "plugin.zip"
    ),
)
@guarded
def add_cmd(
    source: Annotated[
        str,
        typer.Argument(help=tr("Katalog, plik .zip, adres .zip albo repozytorium (GitHub, git).")),
    ],
    plugin: Annotated[
        list[str] | None,
        typer.Option("--plugin", "-p", help=tr("Tylko ten plugin ze źródła (można powtarzać).")),
    ] = None,
    all_: Annotated[
        bool, typer.Option("--all", help=tr("Wszystkie pluginy znalezione w źródle."))
    ] = False,
    ref: Annotated[
        str | None,
        typer.Option("--ref", help=tr("Gałąź, tag albo commit repozytorium (domyślnie główna).")),
    ] = None,
    path: Annotated[
        str | None,
        typer.Option("--path", help=tr("Podkatalog źródła, w którym szukać pluginów.")),
    ] = None,
    link: Annotated[
        bool,
        typer.Option(
            "--link",
            help=tr("Podepnij katalog lokalny bez kopiowania (praca na żywo nad pluginem)."),
        ),
    ] = False,
    global_: GlobalOpt = False,
    force: Annotated[
        bool, typer.Option("--force", help=tr("Nadpisz plugin o tej samej nazwie."))
    ] = False,
    yes: YesOpt = False,
    workspace: WorkspaceOpt = None,
) -> int:
    from diy_agent_toolkit.core import plugins as plugmod
    from diy_agent_toolkit.core import skill_import as si

    root = _workspace(workspace)
    scope = _scope(global_)
    base = plugmod.plugins_dir(scope, root)
    src = si.parse_source(source, ref=ref, path=path)
    if link and src.kind != "dir":
        raise ConfigError(
            tr("--link działa tylko z katalogiem na dysku."),
            hint=tr("Sklonuj repozytorium i podaj jego katalog."),
        )

    with tempfile.TemporaryDirectory(prefix="diy-plugins-", ignore_cleanup_errors=True) as tmp:
        chosen = _fetch_plugins(src, Path(tmp), root, plugin or [], all_)
        print(
            tr("Źródło: {source}").format(source=src.describe())
            + "\n"
            + tr("Pluginy do instalacji ({count}):").format(count=len(chosen))
        )
        for item in chosen:
            target = (
                tr("{path} (podpięty)").format(path=item.path) if link else str(base / item.name)
            )
            _show(item, target, root)
        names = [p.name for p in chosen]
        if len(set(names)) != len(names):
            raise ConfigError(tr("Źródło ma kilka pluginów o tej samej nazwie: wybierz --plugin."))
        for item in chosen:
            plugmod.ensure_free(item.name, base, force)

        print(
            "\n"
            + tr(
                "Plugin może mieć kod: narzędzia z tools/, serwery MCP i przepływy działają z "
                "Twoimi uprawnieniami, a skille i agenci to instrukcje dla modelu. Instaluj tylko "
                "pluginy ze źródeł, którym ufasz."
            )
        )
        if not _confirm(tr("Zainstalować {count} plugin(y)?").format(count=len(chosen)), yes):
            return 1
        for item in chosen:
            if link:
                plugmod.link(item, base, force=force)
                print(tr("Podpięto {name} → {path}").format(name=item.name, path=item.path))
            else:
                installed_to = plugmod.install(item, base, src, force=force, subpath=src.subpath)
                print(
                    tr("Zainstalowano {name} → {target}").format(
                        name=item.name, target=installed_to
                    )
                )
            _after_install(item, scope, root)
    print(
        tr("Sprawdź: {COMMAND_NAME} plugins list · {COMMAND_NAME} tools list").format(
            COMMAND_NAME=COMMAND_NAME
        )
    )
    return 0


def _row(plugin: Plugin) -> dict[str, Any]:
    return {
        "name": plugin.name,
        "version": plugin.version,
        "scope": plugin.scope,
        "linked": plugin.linked,
        "path": str(plugin.path),
        "description": plugin.description,
        "skills": [s.name for s in plugin.skills],
        "agents": [p.stem for p in plugin.agent_files],
        "tools": [p.name for p in plugin.tool_files],
        "flows": [p.name for p in plugin.flow_files],
        "mcp_servers": sorted(plugin.mcp_servers),
        "source": plugin.source,
        "warnings": plugin.warnings,
    }


@app.command("list", help=tr("Pokaż zainstalowane i podpięte pluginy."))
@guarded
def list_cmd(
    as_json: Annotated[bool, typer.Option("--json", help=tr("Wynik jako JSON."))] = False,
    workspace: WorkspaceOpt = None,
) -> int:
    from diy_agent_toolkit.core import plugins as plugmod

    root = _workspace(workspace)
    found = plugmod.installed(root)
    if as_json:
        print(
            json.dumps(
                {"plugins": [_row(p) for p in found.plugins], "problems": found.problems},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if not found.plugins:
        print(
            tr("Brak pluginów. Instalacja: {COMMAND_NAME} plugins add <źródło>").format(
                COMMAND_NAME=COMMAND_NAME
            )
        )
    for plugin in found.plugins:
        head = plugin.name + (f" {plugin.version}" if plugin.version else "")
        kind = tr("podpięty") if plugin.linked else tr("kopia")
        print(f"{head}  ({tr(plugin.scope)}, {kind})")
        if plugin.description:
            print(f"    {plugin.description}")
        print(f"    {plugin.summary()}")
        origin = plugin.source.get("source")
        print(tr("    katalog: {path}").format(path=plugin.path))
        if origin and not plugin.linked:
            print(tr("    źródło: {source}").format(source=origin))
        for warning in plugin.warnings:
            print(tr("    ! {warning}").format(warning=warning))
    for problem in found.problems:
        print(tr("Uwaga: {p}").format(p=problem))
    return 0


def _installed(name: str, root: Path, global_: bool | None) -> Plugin:
    from diy_agent_toolkit.core import plugins as plugmod

    scope = None if global_ is None else _scope(global_)
    return plugmod.find(name, root, scope)


@app.command(
    "remove",
    help=tr("Usuń plugin (kopię w .diy/plugins/) albo odepnij podpięty (jego katalog zostaje)."),
)
@guarded
def remove_cmd(
    name: Annotated[str, typer.Argument(help=tr("Nazwa pluginu."))],
    global_: Annotated[
        bool | None,
        typer.Option(
            "--global/--project",
            "-g",
            help=tr("Plugin użytkownika albo projektu (domyślnie ten, który jest)."),
            show_default=False,
        ),
    ] = None,
    yes: YesOpt = False,
    workspace: WorkspaceOpt = None,
) -> int:
    from diy_agent_toolkit.core import plugins as plugmod

    root = _workspace(workspace)
    plugin = _installed(name, root, global_)
    base = plugmod.plugins_dir(plugin.scope, root)
    question = (
        tr("Odpiąć plugin {name} ({path})?")
        if plugin.linked
        else tr("Usunąć plugin {name} ({path})?")
    ).format(name=name, path=plugin.path)
    if not _confirm(question, yes):
        return 1
    plugmod.remove(name, base)
    print((tr("Odpięto {name}.") if plugin.linked else tr("Usunięto {name}.")).format(name=name))
    return 0


@app.command(
    "update",
    help=tr("Pobierz plugin ponownie z jego źródła (gałąź z instalacji albo --ref)."),
)
@guarded
def update_cmd(
    name: Annotated[str, typer.Argument(help=tr("Nazwa pluginu."))],
    ref: Annotated[
        str | None, typer.Option("--ref", help=tr("Inna gałąź, tag albo commit."))
    ] = None,
    global_: Annotated[
        bool | None,
        typer.Option(
            "--global/--project",
            "-g",
            help=tr("Plugin użytkownika albo projektu (domyślnie ten, który jest)."),
            show_default=False,
        ),
    ] = None,
    yes: YesOpt = False,
    workspace: WorkspaceOpt = None,
) -> int:
    from diy_agent_toolkit.core import plugins as plugmod
    from diy_agent_toolkit.core import skill_import as si

    root = _workspace(workspace)
    plugin = _installed(name, root, global_)
    if plugin.linked:
        print(
            tr("Plugin {name} jest podpięty z {path}: zmiany widać od razu.").format(
                name=name, path=plugin.path
            )
        )
        return 0
    info = plugin.source
    if not info.get("source"):
        raise ConfigError(
            tr("Plugin {name} nie ma zapisanego źródła ({file}).").format(
                name=name, file=plugmod.SOURCE_FILE
            ),
            hint=tr("Zainstaluj go ponownie: diy plugins add <źródło> --force"),
        )
    src = si.parse_source(str(info["source"]), ref=ref or info.get("ref"), path=info.get("path"))
    base = plugmod.plugins_dir(plugin.scope, root)
    with tempfile.TemporaryDirectory(prefix="diy-plugins-", ignore_cleanup_errors=True) as tmp:
        chosen = _fetch_plugins(src, Path(tmp), root, [], True)
        match = [p for p in chosen if p.name == name]
        if not match:
            raise ConfigError(
                tr("W źródle {source} nie ma już pluginu {name}.").format(
                    source=src.describe(), name=name
                )
            )
        new = match[0]
        print(
            tr("{name}: wersja {old} → {new}").format(
                name=name, old=plugin.version or "?", new=new.version or "?"
            )
        )
        _show(new, str(base / name), root)
        if not _confirm(tr("Zaktualizować?"), yes):
            return 1
        plugmod.install(new, base, src, force=True, subpath=src.subpath)
        print(tr("Zaktualizowano {name}.").format(name=name))
        _after_install(new, plugin.scope, root)
    return 0


@app.command(
    "deps",
    help=tr(
        "Sprawdź i zainstaluj zależności narzędzi pluginu (requirements.txt i importy) do "
        "~/.diy/plugin-deps/<plugin>, tylko z gotowych wheeli, przez proxy z [network]."
    ),
    epilog=tr(
        "Przykłady: diy plugins deps jira-testy · diy plugins deps jira-testy --check. "
        "Usunięcie zależności: skasuj katalog ~/.diy/plugin-deps/<plugin>."
    ),
)
@guarded
def deps_cmd(
    name: Annotated[str, typer.Argument(help=tr("Nazwa pluginu."))],
    check_only: Annotated[
        bool, typer.Option("--check", help=tr("Tylko sprawdź, niczego nie instaluj."))
    ] = False,
    package: Annotated[
        list[str] | None,
        typer.Option(
            "--package", help=tr("Zainstaluj ten pakiet zamiast wykrytych (można powtarzać).")
        ),
    ] = None,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help=tr("Nie pytaj o potwierdzenie."))
    ] = False,
    workspace: WorkspaceOpt = None,
) -> int:
    from diy_agent_toolkit.core import config, skill_deps
    from diy_agent_toolkit.core import plugins as plugmod

    root = _workspace(workspace)
    plugin = _installed(name, root, None)
    report = plugmod.deps_report(plugin)
    if report.ok and not package:
        print(tr("OK    {name}  (zależności na miejscu)").format(name=name))
        return 0
    if not report.ok:
        print(tr("BRAK  {name}  {summary}").format(name=name, summary=report.summary()))
        for module, files in report.missing_imports.items():
            print(
                tr("      {module} → pakiet {pip} (import w {files})").format(
                    module=module, pip=skill_deps.pip_name(module), files=", ".join(files[:3])
                )
            )
    if check_only:
        return 0 if report.ok else 1
    names = list(package) if package else report.to_install()
    if not names:
        print(tr("Nic do zainstalowania."))
        return 0
    print(tr("Do zainstalowania: {names}").format(names=", ".join(names)))
    print(tr("  katalog: {target}").format(target=report.target))
    if not _confirm(tr("Zainstalować?"), yes):
        return 1
    config.load_env_files(root)
    settings = config.load_settings(root)
    if settings.network.proxy:
        eprint(settings.network.describe())
    eprint(tr("Instaluję zależności pluginu {name}…").format(name=name))
    skill_deps.install(
        report, settings.network, packages=names, echo=lambda line: eprint(f"  $ {line}")
    )
    after = plugmod.deps_report(plugin)
    if after.ok:
        print(tr("OK    {name}  (zależności na miejscu)").format(name=name))
        return 0
    print(tr("BRAK  {name}  {summary}").format(name=name, summary=after.summary()))
    return 1
