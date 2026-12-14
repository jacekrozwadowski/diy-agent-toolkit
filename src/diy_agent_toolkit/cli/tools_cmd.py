"""``diy tools``: lista narzędzi, skilli, agentów i serwerów MCP, test bez modelu (F-16),
zaufanie do katalogu projektu (N-23)."""

from __future__ import annotations

import inspect
import json
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer

from diy_agent_toolkit import COMMAND_NAME
from diy_agent_toolkit.cli._common import eprint, guarded, registry_notes, state
from diy_agent_toolkit.core.errors import ConfigError, DiyError
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.registry import Registry, ToolEntry

app = typer.Typer(
    help=tr("Własne narzędzia, skille, agenci i serwery MCP: lista, test, zaufanie."),
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)

WorkspaceOpt = Annotated[
    Path | None,
    typer.Option("--workspace", "-C", help=tr("Katalog projektu (domyślnie bieżący).")),
]
DESCRIPTION_WIDTH = 70


def _workspace(path: Path | None) -> Path:
    workspace = (path or Path.cwd()).resolve()
    if not workspace.is_dir():
        raise ConfigError(tr("Katalog {workspace} nie istnieje.").format(workspace=workspace))
    return workspace


def _registry(workspace: Path, *, with_mcp: bool = True) -> Registry:
    from diy_agent_toolkit.core import config
    from diy_agent_toolkit.core.registry import load_registry

    config.load_env_files(workspace)
    settings = config.load_settings(workspace)
    return load_registry(workspace, settings, with_mcp=with_mcp)


def _short(text: str, width: int = DESCRIPTION_WIDTH) -> str:
    line = " ".join(text.split())
    return line if len(line) <= width else line[: width - 1] + "…"


def _table(rows: Sequence[tuple[str, ...]]) -> list[str]:
    if not rows:
        return []
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]) - 1)]
    return [
        "  "
        + "  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=False))
        + "  "
        + row[-1]
        for row in rows
    ]


def _listing(registry: Registry) -> dict[str, Any]:
    tools = [
        {
            "name": e.name,
            "scope": e.scope,
            "risky": e.risky,
            "description": e.description,
            "source": e.source,
            "args": e.args_schema(),
        }
        for e in sorted(registry.tools.values(), key=lambda e: e.name)
    ]
    skills = [
        {
            "name": s.name,
            "scope": s.scope,
            "description": s.description,
            "path": str(s.path),
            "license": s.license,
            "compatibility": s.compatibility,
            "metadata": s.metadata,
            "allowed_tools": list(s.allowed_tools),
            # Niezgodności ze standardem Agent Skills (F-24); skill i tak działa.
            "warnings": list(s.warnings),
        }
        for s in sorted(registry.skills.values(), key=lambda s: s.name)
    ]
    from diy_agent_toolkit.core.builder import tree_data, tree_lines, try_resolve

    agents = []
    for name in registry.agent_names():
        a = registry.agent(name)
        resolved, error = try_resolve(registry, name) if a.subagents else (None, None)
        agents.append(
            {
                "name": a.name,
                "scope": a.scope,
                "description": a.description,
                "source": a.source,
                # Drzewo podagentów (F-19); błąd konfiguracji, np. cykl.
                "subagents": tree_data(resolved) if resolved else [],
                "tree": tree_lines(resolved) if resolved else [],
                "error": error,
            }
        )
    servers = []
    for server in registry.mcp_servers.values():
        count = sum(1 for e in registry.tools.values() if e.scope == f"mcp:{server.name}")
        servers.append(
            {
                "name": server.name,
                "enabled": server.enabled,
                "target": server.describe(),
                "tools": count,
            }
        )
    return {
        "workspace": str(registry.workspace),
        "tools": tools,
        "skills": skills,
        "agents": agents,
        "mcp_servers": servers,
        "problems": registry.problems,
        "untrusted": registry.untrusted,
    }


@app.command("list", help=tr("Pokaż narzędzia, skille, agentów i serwery MCP z rejestru."))
@guarded
def list_cmd(
    workspace: WorkspaceOpt = None,
    no_mcp: Annotated[
        bool, typer.Option("--no-mcp", help=tr("Nie łącz się z serwerami MCP (szybciej)."))
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help=tr("Wynik jako JSON."))] = False,
) -> int:
    registry = _registry(_workspace(workspace), with_mcp=not no_mcp)
    data = _listing(registry)
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    rows = [
        (t["name"], tr(t["scope"]), ("* " if t["risky"] else "") + _short(t["description"]))
        for t in data["tools"]
    ]
    print(tr("Narzędzia ({rows}):").format(rows=len(rows)))
    print(
        "\n".join(_table(rows))
        if rows
        else tr("  (brak; nowe: {COMMAND_NAME} new tool <nazwa>)").format(COMMAND_NAME=COMMAND_NAME)
    )
    if any(t["risky"] for t in data["tools"]):
        print(tr("  * wymaga zatwierdzenia w czacie"))

    rows = [
        (s["name"], tr(s["scope"]), ("! " if s["warnings"] else "") + _short(s["description"]))
        for s in data["skills"]
    ]
    print(tr("\nSkille ({rows}):").format(rows=len(rows)))
    print(
        "\n".join(_table(rows))
        if rows
        else tr("  (brak; nowy: {COMMAND_NAME} new skill <nazwa>)").format(
            COMMAND_NAME=COMMAND_NAME
        )
    )
    noncompliant = [s for s in data["skills"] if s["warnings"]]
    if noncompliant:
        print(tr("  ! łamie standard Agent Skills (działa, ale popraw nagłówek SKILL.md):"))
        for s in noncompliant:
            for warning in s["warnings"]:
                print(f"    {s['name']}: {warning}")

    rows = [(a["name"], tr(a["scope"]), _short(a["description"])) for a in data["agents"]]
    print(tr("\nAgenci ({rows}):").format(rows=len(rows)))
    for line, agent in zip(_table(rows), data["agents"], strict=True):
        print(line)
        for sub in agent["tree"]:
            print(f"  {sub}")
        if agent["error"]:
            print(f"    ! {agent['error']}")

    if data["mcp_servers"]:
        rows = []
        for s in data["mcp_servers"]:
            if not s["enabled"]:
                status = tr("wyłączony")
            elif no_mcp:
                status = tr("nie sprawdzano")
            else:
                status = tr("narzędzia: {tools}").format(tools=s["tools"])
            rows.append((s["name"], status, s["target"]))
        print(tr("\nSerwery MCP ({rows}):").format(rows=len(rows)))
        print("\n".join(_table(rows)))

    notes = registry_notes(registry)
    if notes:
        print()
        for note in notes:
            print(note)
    return 0


def _parse_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _parse_args(pairs: list[str], raw_json: str | None) -> dict[str, Any] | None:
    if raw_json is not None:
        text = sys.stdin.read() if raw_json == "-" else raw_json
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ConfigError(tr("Zły JSON w --json: {exc}").format(exc=exc)) from None
        if not isinstance(data, dict):
            raise ConfigError(tr('--json musi być obiektem, np. {"tekst": "Ala"}.'))
        return data
    if not pairs:
        return None
    args: dict[str, Any] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise ConfigError(
                tr("Zły argument {pair!r}.").format(pair=pair),
                hint=tr('Format: --arg nazwa=wartość, np. --arg tekst="Ala".'),
            )
        args[key.strip()] = _parse_value(value)
    return args


def _describe_args(entry: ToolEntry) -> str:
    schema = entry.args_schema()
    props = schema.get("properties", {})
    required = set(schema.get("required", []))
    if not props:
        return tr("  (bez argumentów)")
    lines = []
    for key, spec in props.items():
        kind = spec.get("type", "dowolny")
        need = (
            "wymagany"
            if key in required
            else tr("domyślnie {get!r}").format(get=spec.get("default"))
        )
        about = f" · {spec['description']}" if spec.get("description") else ""
        lines.append(f"  {key} ({kind}, {need}){about}")
    return "\n".join(lines)


def _show_result(value: Any) -> None:
    if isinstance(value, str):
        print(value)
    else:
        try:
            print(json.dumps(value, ensure_ascii=False, indent=2, default=str))
        except (TypeError, ValueError):
            print(repr(value))


def _run_test_file(path: Path) -> int:
    """Wywołuje funkcje ``test_*`` bez parametrów (bez pytesta). Zwraca liczbę porażek."""
    import importlib.util

    folder = str(path.parent)
    added = folder not in sys.path
    if added:
        sys.path.insert(0, folder)
    name = f"diy_user_tests.{path.stem}"
    # Moduły z tego katalogu (np. testowane narzędzie) wczytane wcześniej z innego katalogu
    # przesłoniłyby właściwe pliki: zapomnij je, żeby import poszedł z tego katalogu.
    for sibling in path.parent.glob("*.py"):
        cached = sys.modules.get(sibling.stem)
        origin = getattr(cached, "__file__", None)
        if cached is not None and origin and Path(origin).resolve() != sibling.resolve():
            del sys.modules[sibling.stem]
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except Exception as exc:
            print(
                tr("BŁĄD  nie da się wczytać {name}: {name2}: {exc}").format(
                    name=path.name, name2=type(exc).__name__, exc=exc
                )
            )
            return 1
        tests = [
            (n, f)
            for n, f in vars(module).items()
            if n.startswith("test_") and inspect.isfunction(f) and f.__module__ == name
        ]
        if not tests:
            print(tr("W {name} nie ma funkcji test_*.").format(name=path.name))
            return 0
        failures = 0
        for test_name, func in tests:
            if inspect.signature(func).parameters:
                print(
                    tr("POMINIĘTO  {test_name} (ma parametry; uruchom pytestem)").format(
                        test_name=test_name
                    )
                )
                continue
            try:
                func()
            except AssertionError as exc:
                failures += 1
                detail = f": {exc}" if str(exc) else ""
                print(tr("BŁĄD  {test_name}{detail}").format(test_name=test_name, detail=detail))
                if state["debug"]:
                    traceback.print_exc()
            except Exception as exc:
                failures += 1
                print(
                    tr("BŁĄD  {test_name}: {name}: {exc}").format(
                        test_name=test_name, name=type(exc).__name__, exc=exc
                    )
                )
                if state["debug"]:
                    traceback.print_exc()
            else:
                print(f"OK    {test_name}")
        return failures
    finally:
        sys.modules.pop(name, None)
        if added and folder in sys.path:
            sys.path.remove(folder)


@app.command(
    "test",
    help=tr("Wywołaj narzędzie bez modelu z podanymi argumentami albo uruchom jego testy."),
    epilog=(
        tr(
            'Przykłady: diy tools test policz --arg tekst="Ala ma kota" · diy '
            'tools test policz --json \'{"tekst": "Ala"}\' · diy tools test '
            "policz (testy)"
        )
    ),
)
@guarded
def test_cmd(
    name: Annotated[str, typer.Argument(help=tr("Nazwa narzędzia (diy tools list)."))],
    arg: Annotated[
        list[str] | None,
        typer.Option("--arg", "-a", help=tr("Argument nazwa=wartość (można powtarzać).")),
    ] = None,
    raw_json: Annotated[
        str | None,
        typer.Option("--json", help=tr('Argumenty jako obiekt JSON ("-" czyta ze stdin).')),
    ] = None,
    workspace: WorkspaceOpt = None,
) -> int:
    root = _workspace(workspace)
    registry = _registry(root, with_mcp="__" in name)
    for note in registry_notes(registry):
        eprint(note)
    entry = registry.tool(name)
    args = _parse_args(arg or [], raw_json)

    if args is None:
        test_file = Path(entry.source).with_name(f"test_{Path(entry.source).stem}.py")
        if entry.scope.startswith("mcp:") or not test_file.is_file():
            schema = entry.args_schema()
            if schema.get("required"):
                raise ConfigError(
                    tr("Narzędzie {name!r} nie ma testów, a wymaga argumentów:\n").format(name=name)
                    + _describe_args(entry),
                    hint=tr(
                        'Podaj je: {COMMAND_NAME} tools test {name} --arg nazwa="wartość".'
                    ).format(COMMAND_NAME=COMMAND_NAME, name=name),
                )
            args = {}
        else:
            print(tr("Testy z {test_file}:").format(test_file=test_file))
            failures = _run_test_file(test_file)
            if failures:
                eprint(tr("Nieudane testy: {failures}.").format(failures=failures))
                return 1
            return 0

    from diy_agent_toolkit.core import config
    from diy_agent_toolkit.core.toollog import logged_call

    try:
        result = logged_call(
            lambda: registry.invoke(name, args),
            enabled=config.load_settings(root).security.tool_log,
            source="test",
            tool=name,
            args=args,
            workspace=root,
        )
    except DiyError:
        raise
    except Exception as exc:
        if state["debug"]:
            traceback.print_exc()
        errors = getattr(exc, "errors", None)
        if type(exc).__name__ == "ValidationError" and callable(errors):
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', '')}"
                for e in errors()
            )
            eprint(
                tr("Błąd: złe argumenty narzędzia {name!r}: {problems}").format(
                    name=name, problems=problems
                )
            )
            eprint(
                tr("Argumenty narzędzia:\n{describe_args}").format(
                    describe_args=_describe_args(entry)
                )
            )
        else:
            eprint(
                tr("Błąd: narzędzie {name!r} zgłosiło {name2}: {exc}").format(
                    name=name, name2=type(exc).__name__, exc=exc
                )
            )
        return 1
    _show_result(result)
    return 0


@app.command("trust", help=tr("Zaufaj katalogowi: wczytuj jego narzędzia i serwery MCP (.diy/)."))
@guarded
def trust_cmd(workspace: WorkspaceOpt = None) -> int:
    from diy_agent_toolkit.core.registry import trust

    root = _workspace(workspace)
    if trust(root):
        print(
            tr("Zaufano katalogowi {root}. Jego narzędzia z .diy/tools/ będą wczytywane.").format(
                root=root
            )
        )
    else:
        print(tr("Katalog {root} jest już zaufany.").format(root=root))
    return 0


_STATUS_LABEL = {"ok": "ok", "error": tr("BŁĄD"), "rejected": "odrzucone"}


@app.command(
    "log",
    help=tr("Pokaż dziennik wywołań narzędzi (~/.diy/logs/tools-RRRR-MM.jsonl)."),
    epilog=tr(
        "Przykłady: diy tools log · diy tools log -n 50 --tool execute · diy tools log --json"
    ),
)
@guarded
def log_cmd(
    limit: Annotated[int, typer.Option("--limit", "-n", help=tr("Ile ostatnich wpisów."))] = 20,
    tool: Annotated[
        str | None, typer.Option("--tool", "-t", help=tr("Tylko to narzędzie (np. execute)."))
    ] = None,
    status: Annotated[
        str | None,
        typer.Option("--status", "-s", help=tr("Tylko wpisy o statusie: ok, error, rejected.")),
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help=tr("Wpisy jako JSON (jeden na linię)."))
    ] = False,
) -> int:
    from diy_agent_toolkit.core.toollog import log_dir, read_entries

    entries = read_entries()
    if tool:
        entries = [e for e in entries if e.get("tool") == tool]
    if status:
        entries = [e for e in entries if e.get("status") == status]
    entries = entries[-limit:] if limit > 0 else entries
    if as_json:
        for entry in entries:
            print(json.dumps(entry, ensure_ascii=False))
        return 0
    if not entries:
        print(tr("Dziennik jest pusty ({log_dir}).").format(log_dir=log_dir()))
        return 0
    for e in entries:
        ts = str(e.get("ts", ""))[:19].replace("T", " ")
        label = _STATUS_LABEL.get(str(e.get("status")), str(e.get("status")))
        args = json.dumps(e.get("args", {}), ensure_ascii=False)
        if len(args) > 100:
            args = args[:99] + "…"
        ms = f" {e['ms']} ms" if "ms" in e else ""
        print(f"{ts}  {e.get('source', '?'):5} {label:9} {e.get('tool', '?')} {args}{ms}")
    print(
        tr("({entries} wpisów; pliki w {log_dir})").format(entries=len(entries), log_dir=log_dir())
    )
    return 0
