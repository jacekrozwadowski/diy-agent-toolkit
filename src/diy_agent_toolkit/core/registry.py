"""Rejestr własnych narzędzi, skilli, agentów i serwerów MCP (F-10..F-13).

Skąd rejestr bierze elementy (projekt ma pierwszeństwo przed użytkownikiem):

- narzędzia: pliki ``*.py`` w ``~/.diy/tools/`` i ``<workspace>/.diy/tools/``; każdy obiekt
  ``BaseTool`` na poziomie modułu (np. funkcja z ``@tool``) jest narzędziem (F-10),
- skille: katalogi z ``SKILL.md`` w ``~/.diy/skills/`` i ``<workspace>/.diy/skills/`` (F-11),
- agenci: pliki ``*.toml`` w ``~/.diy/agents/`` i ``<workspace>/.diy/agents/`` (F-13),
- serwery MCP: sekcje ``[mcp_servers.<nazwa>]`` w ``config.toml`` (F-12).

Kod z ``.diy/tools/`` projektu i serwery MCP z konfiguracji projektu uruchamiają się
z pełnymi prawami użytkownika, więc rejestr wczytuje je tylko z zaufanych katalogów (N-23).
Zaufanie nadaje ``diy tools trust`` albo ``diy new`` w danym katalogu.

Rejestr nie zależy od interfejsu: korzystają z niego czat, ``diy run``, a w kolejnych
etapach przepływy (F-50) i serwer MCP (F-60).
"""

from __future__ import annotations

import fnmatch
import importlib.util
import json
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from diy_agent_toolkit.core import config
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

    from diy_agent_toolkit.core.agents import AgentDef
    from diy_agent_toolkit.core.config import Settings
    from diy_agent_toolkit.core.mcp import McpServer
    from diy_agent_toolkit.core.plugins import Plugin

TOOLS_DIR = "tools"
SKILLS_DIR = "skills"
AGENTS_DIR = "agents"
SKILL_FILE = "SKILL.md"
TRUST_FILE = "trusted.json"

# Klucz w ``BaseTool.metadata``: narzędzie wymaga zatwierdzenia w czacie (F-04).
# Ta sama wartość co w ``diy_agent_toolkit.sdk`` (tam bez importu rejestru).
RISKY_KEY = "diy_risky"

USER = "użytkownik"
PROJECT = "projekt"


def project_dir(workspace: Path) -> Path:
    return workspace / config.PROJECT_DIR


def scope_dirs(workspace: Path | None, sub: str) -> list[tuple[str, Path]]:
    """Katalogi danego rodzaju w kolejności wczytywania: użytkownik, potem projekt."""
    dirs = [(USER, config.diy_home() / sub)]
    if workspace is not None:
        dirs.append((PROJECT, project_dir(workspace) / sub))
    return dirs


# --- zaufanie do katalogów projektu (N-23) ---


def _trust_path() -> Path:
    return config.diy_home() / TRUST_FILE


def _trusted() -> list[str]:
    path = _trust_path()
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("workspaces", []) if isinstance(data, dict) else []
    return [str(item) for item in items if isinstance(item, str)]


def _key(workspace: Path) -> str:
    return str(workspace.resolve())


def is_trusted(workspace: Path) -> bool:
    return _key(workspace) in _trusted()


def trust(workspace: Path) -> bool:
    """Oznacza katalog jako zaufany. Zwraca ``False``, gdy już był zaufany."""
    items = _trusted()
    key = _key(workspace)
    if key in items:
        return False
    items.append(key)
    path = _trust_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"workspaces": items}, indent=2), encoding="utf-8")
    return True


def needs_trust(workspace: Path) -> bool:
    """Czy projekt ma własny kod (narzędzia, serwery MCP), który czeka na zaufanie."""
    if is_trusted(workspace):
        return False
    tools = project_dir(workspace) / TOOLS_DIR
    if tools.is_dir() and any(_tool_files(tools)):
        return True
    from diy_agent_toolkit.core import plugins

    if any(p.scope == PROJECT and p.has_code for p in plugins.installed(workspace).plugins):
        return True
    return bool(config.project_mcp_servers(workspace))


# --- narzędzia ---


@dataclass(frozen=True)
class ToolEntry:
    """Narzędzie z rejestru: obiekt LangChain i informacja, skąd pochodzi."""

    tool: BaseTool
    scope: str
    source: str
    risky: bool = False

    @property
    def name(self) -> str:
        return self.tool.name

    @property
    def description(self) -> str:
        return (self.tool.description or "").strip()

    def args_schema(self) -> dict[str, Any]:
        """Schemat JSON argumentów (do podglądu, przepływów i serwera MCP)."""
        schema: Any = self.tool.tool_call_schema
        if isinstance(schema, dict):
            return schema
        return dict(schema.model_json_schema())


def is_risky(tool: BaseTool) -> bool:
    return bool((tool.metadata or {}).get(RISKY_KEY))


def _tool_files(directory: Path) -> list[Path]:
    return sorted(
        p
        for p in directory.glob("*.py")
        if p.is_file() and not p.name.startswith(("_", "test_", ".")) and p.stem != "conftest"
    )


def _module_name(scope: str, path: Path) -> str:
    tag = "user" if scope == USER else "project"
    safe = re.sub(r"\W", "_", path.stem)
    return f"diy_user_tools.{tag}.{safe}"


PLUGIN_PACKAGE = "diy_plugin_tools"


def plugin_package(plugin: str, folder: Path) -> str:
    """Pakiet z narzędziami pluginu (``diy_plugin_tools.<nazwa>``).

    Każdy plugin ma własną przestrzeń nazw, więc pliki narzędzi dwóch pluginów o tej samej
    nazwie się nie mieszają, a wspólny kod da się importować względnie
    (``from ._klient import polacz``).
    """
    import types

    if PLUGIN_PACKAGE not in sys.modules:
        root = types.ModuleType(PLUGIN_PACKAGE)
        root.__path__ = []
        sys.modules[PLUGIN_PACKAGE] = root
    safe = re.sub(r"\W", "_", plugin)
    name = f"{PLUGIN_PACKAGE}.{safe}"
    # Za każdym wczytaniem rejestru świeży pakiet: zmiany we wspólnych modułach pluginu
    # (np. podpiętego przez --link) są widoczne bez restartu procesu.
    for key in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
        sys.modules.pop(key, None)
    package = types.ModuleType(name)
    package.__path__ = [str(folder)]
    package.__package__ = name
    sys.modules[name] = package
    return name


def load_module_tools(path: Path, scope: str, package: str | None = None) -> list[BaseTool]:
    """Importuje plik narzędzia i zwraca obiekty ``BaseTool`` z poziomu modułu.

    ``package`` (pluginy): moduł trafia do tego pakietu, a katalog narzędzi jest dokładany
    na koniec ``sys.path``, żeby plik pluginu nie zasłonił pakietu z PyPI.
    """
    from langchain_core.tools import BaseTool

    if package is not None:
        stem = re.sub(r"\W", "_", path.stem)
        name = f"{package}.{stem}"
    else:
        name = _module_name(scope, path)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(tr("nie da się wczytać {path}").format(path=path))
    module = importlib.util.module_from_spec(spec)
    # Katalog narzędzi trafia na sys.path, żeby narzędzia mogły importować wspólne moduły.
    folder = str(path.parent)
    added = folder not in sys.path
    if added:
        if package is not None:
            sys.path.append(folder)
        else:
            sys.path.insert(0, folder)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    finally:
        if added and folder in sys.path:
            sys.path.remove(folder)
    found: list[BaseTool] = []
    for attr, value in vars(module).items():
        if attr.startswith("_") or not isinstance(value, BaseTool):
            continue
        # Pomijamy narzędzia zaimportowane z innych modułów.
        if any(value is t for t in found):
            continue
        found.append(value)
    return found


def _short_error(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()
    first = text[-1] if text else ""
    return f"{type(exc).__name__}: {first}" if first else type(exc).__name__


# --- skille ---


@dataclass(frozen=True)
class SkillEntry:
    """Skill z rejestru. Pola opcjonalne jak w specyfikacji Agent Skills (F-24).

    ``warnings`` to niezgodności ze standardem, które nie blokują skilla (np. ``_`` w nazwie).
    ``allowed_tools`` na razie tylko informacyjnie: toolkit nie zawęża według nich narzędzi.
    """

    name: str
    description: str
    path: Path
    scope: str
    license: str | None = None
    compatibility: str | None = None
    metadata: dict[str, str] = field(default_factory=dict, hash=False)
    allowed_tools: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


def read_frontmatter(path: Path) -> dict[str, Any]:
    """Nagłówek YAML pliku ``SKILL.md`` (między liniami ``---``)."""
    import yaml  # type: ignore[import-untyped]

    text = path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError(tr("brak nagłówka YAML (pierwsza linia musi być ---)"))
    try:
        end = next(i for i, line in enumerate(lines[1:], start=1) if line.strip() == "---")
    except StopIteration:
        raise ValueError(tr("nagłówek YAML nie jest zamknięty linią ---")) from None
    data = yaml.safe_load("\n".join(lines[1:end])) or {}
    if not isinstance(data, dict):
        raise ValueError(tr("nagłówek YAML musi być słownikiem"))
    return data


def load_skill(directory: Path, scope: str) -> SkillEntry:
    """Wczytuje skill. Błąd (``ValueError``), gdy nie da się go użyć; niezgodności ze
    standardem trafiają do ``SkillEntry.warnings``."""
    from diy_agent_toolkit.core import skills

    data = read_frontmatter(directory / SKILL_FILE)
    check = skills.check_frontmatter(data, directory.name)
    if check.errors:
        raise ValueError("; ".join(check.errors))
    description = str(data["description"]).strip()[: skills.MAX_DESCRIPTION]
    compatibility = data.get("compatibility")
    license_ = data.get("license")
    return SkillEntry(
        name=skills.normalize(str(data["name"])),
        description=description,
        path=directory,
        scope=scope,
        license=str(license_).strip() or None if license_ is not None else None,
        compatibility=(
            compatibility.strip()[: skills.MAX_COMPATIBILITY] or None
            if isinstance(compatibility, str)
            else None
        ),
        metadata=skills.parse_metadata(data.get("metadata")),
        allowed_tools=skills.parse_allowed_tools(data.get("allowed-tools")),
        warnings=tuple(check.warnings),
    )


# --- rejestr ---


@dataclass
class Registry:
    """Wszystko, co toolkit znalazł w katalogach użytkownika i projektu."""

    workspace: Path | None
    tools: dict[str, ToolEntry] = field(default_factory=dict)
    skills: dict[str, SkillEntry] = field(default_factory=dict)
    agents: dict[str, AgentDef] = field(default_factory=dict)
    mcp_servers: dict[str, McpServer] = field(default_factory=dict)
    # Problemy, które nie zatrzymują pracy (np. błąd w jednym pliku narzędzia).
    problems: list[str] = field(default_factory=list)
    # Projekt ma własny kod, którego nie wczytano, bo katalog nie jest zaufany.
    untrusted: bool = False
    # Limit poziomów podagentów z [agents] max_depth (F-19).
    max_depth: int = config.DEFAULT_MAX_DEPTH
    # Zainstalowane pluginy (F-29) i ich katalogi skilli.
    plugins: list[Plugin] = field(default_factory=list)
    plugin_skill_roots: list[Path] = field(default_factory=list)
    # Wspólne moduły narzędzi pluginów importowane bez kropki: nazwa → plugin.
    _plain_modules: dict[str, str] = field(default_factory=dict, repr=False)

    def skill_roots(self) -> tuple[Path, ...]:
        """Katalogi skilli użytkownika, projektu i pluginów (do izolacji skilli, F-43)."""
        dirs = [d for _, d in scope_dirs(self.workspace, SKILLS_DIR)]
        dirs.extend(d for d in self.plugin_skill_roots if d not in dirs)
        return tuple(dirs)

    def tool(self, name: str) -> ToolEntry:
        try:
            return self.tools[name]
        except KeyError:
            known = ", ".join(sorted(self.tools)) or tr("(brak)")
            raise ConfigError(
                tr("Nie ma narzędzia {name!r}. Dostępne: {known}.").format(name=name, known=known),
                hint=tr("Lista: diy tools list. Nowe narzędzie: diy new tool <nazwa>."),
            ) from None

    def agent(self, name: str) -> AgentDef:
        from diy_agent_toolkit.core.agents import DEFAULT_AGENT, default_agent

        if name in self.agents:
            return self.agents[name]
        if name == DEFAULT_AGENT:
            return default_agent()
        known = ", ".join(sorted({DEFAULT_AGENT, *self.agents}))
        raise ConfigError(
            tr("Nie ma agenta {name!r}. Dostępni agenci: {known}.").format(name=name, known=known),
            hint=tr("Nowy agent: diy new agent <nazwa>."),
        )

    def agent_names(self) -> list[str]:
        from diy_agent_toolkit.core.agents import DEFAULT_AGENT

        return sorted({DEFAULT_AGENT, *self.agents})

    def select_tools(self, patterns: Iterable[str] | None) -> list[ToolEntry]:
        """Narzędzia pasujące do wzorców (``*`` i ``?`` jak w nazwach plików).

        ``None`` oznacza wszystkie. Nazwa bez gwiazdki, której nie ma w rejestrze, to błąd,
        żeby literówka w pliku agenta nie znikała po cichu.
        """
        if patterns is None:
            return list(self.tools.values())
        chosen: dict[str, ToolEntry] = {}
        for pattern in patterns:
            matched = [e for n, e in self.tools.items() if fnmatch.fnmatchcase(n, pattern)]
            if not matched and not any(ch in pattern for ch in "*?["):
                self.tool(pattern)
            for entry in matched:
                chosen.setdefault(entry.name, entry)
        return list(chosen.values())

    def select_skills(self, names: Iterable[str] | None) -> list[SkillEntry]:
        if names is None:
            return list(self.skills.values())
        out: list[SkillEntry] = []
        for name in names:
            matched = [s for n, s in self.skills.items() if fnmatch.fnmatchcase(n, name)]
            if not matched and not any(ch in name for ch in "*?["):
                known = ", ".join(sorted(self.skills)) or tr("(brak)")
                raise ConfigError(
                    tr("Nie ma skilla {name!r}. Dostępne: {known}.").format(name=name, known=known),
                    hint=tr("Nowy skill: diy new skill <nazwa>."),
                )
            out.extend(s for s in matched if s not in out)
        return out

    def invoke(self, name: str, args: dict[str, Any]) -> Any:
        """Wywołuje narzędzie bez modelu (F-16; kroki ``tool`` w przepływach, F-51)."""
        return simplify_result(self.tool(name).tool.invoke(args))


def simplify_result(value: Any) -> Any:
    """Bloki treści MCP (``[{"type": "text", "text": ...}]``) zamienia na zwykły tekst."""
    if (
        isinstance(value, list)
        and value
        and all(isinstance(v, dict) and v.get("type") == "text" for v in value)
    ):
        return "\n".join(str(v.get("text", "")) for v in value)
    return value


def _load_tool_file(
    registry: Registry, path: Path, scope: str, package: str | None = None
) -> list[BaseTool]:
    try:
        found = load_module_tools(path, scope, package)
    except (Exception, SystemExit) as exc:
        registry.problems.append(
            tr("Narzędzia z {path}: {short_error}").format(path=path, short_error=_short_error(exc))
        )
        return []
    if not found:
        registry.problems.append(
            tr("W {path} nie ma żadnego narzędzia (funkcji z dekoratorem @tool).").format(path=path)
        )
    return found


def _note_override(registry: Registry, kind: str, name: str, old: str, new: str) -> None:
    """Konflikt nazw z udziałem pluginu (zwykłe nadpisanie projekt > użytkownik jest ciche)."""
    from diy_agent_toolkit.core.plugins import is_plugin_scope

    if old != new and (is_plugin_scope(old) or is_plugin_scope(new)):
        registry.problems.append(
            tr("{kind} {name!r} z {new} zastępuje to samo z {old}.").format(
                kind=kind, name=name, new=tr(new), old=tr(old)
            )
        )


def _load_plugin_tools(registry: Registry, plugin: Plugin) -> None:
    from diy_agent_toolkit.core import plugins as plugmod

    if not plugin.tool_files:
        return
    plugmod.add_deps_to_path(plugin.name)
    package = plugin_package(plugin.name, plugin.tools_dir)
    folder = plugin.tools_dir.resolve()
    # Wspólne moduły importowane bez kropki (import _klient) trafiają do wspólnego
    # sys.modules: gdy inny plugin już wczytał moduł o tej nazwie, ten plugin dostałby cudzy.
    for stem in sorted(p.stem for p in folder.glob("*.py")):
        owner = registry._plain_modules.get(stem)
        if owner and owner != plugin.name:
            registry.problems.append(
                tr(
                    "Pluginy {a} i {b} mają w tools/ moduł o tej samej nazwie {module}: przy "
                    "imporcie bez kropki drugi plugin dostanie moduł pierwszego. Użyj importu "
                    "względnego (from .{module} import ...) albo unikalnej nazwy."
                ).format(a=owner, b=plugin.name, module=stem)
            )
    for path in plugin.tool_files:
        for tool in _load_tool_file(registry, path, plugin.label, package):
            if tool.name in registry.tools:
                _note_override(
                    registry,
                    tr("Narzędzie"),
                    tool.name,
                    registry.tools[tool.name].scope,
                    plugin.label,
                )
            registry.tools[tool.name] = ToolEntry(
                tool=tool, scope=plugin.label, source=str(path), risky=is_risky(tool)
            )
    for key, module in list(sys.modules.items()):
        file = getattr(module, "__file__", None)
        if "." in key or not file:
            continue
        try:
            if Path(file).resolve().parent == folder:
                registry._plain_modules.setdefault(key, plugin.name)
        except OSError:
            continue


def load_registry(
    workspace: Path | None,
    settings: Settings | None = None,
    *,
    with_mcp: bool = True,
    trusted: bool | None = None,
) -> Registry:
    """Wczytuje narzędzia, skille, agentów i (opcjonalnie) narzędzia serwerów MCP.

    Kolejność (późniejsze wygrywa): pluginy użytkownika, ``~/.diy``, pluginy projektu,
    ``<workspace>/.diy``. ``trusted`` nadpisuje zapisane zaufanie do katalogu projektu
    (np. w testach).
    """
    from diy_agent_toolkit.core import agents, mcp
    from diy_agent_toolkit.core import plugins as plugmod

    if workspace is not None:
        workspace = workspace.resolve()
    if settings is None:
        settings = config.load_settings(workspace)
    project_ok = workspace is None or (is_trusted(workspace) if trusted is None else trusted)
    registry = Registry(workspace=workspace, max_depth=settings.agents.max_depth)

    found = plugmod.installed(workspace)
    registry.plugins = found.plugins
    registry.problems.extend(found.problems)
    for plugin in registry.plugins:
        for warning in plugin.warnings:
            registry.problems.append(
                tr("Plugin {name}: {warning}").format(name=plugin.name, warning=warning)
            )
    by_scope: dict[str, list[Plugin]] = {}
    for plugin in registry.plugins:
        by_scope.setdefault(plugin.scope, []).append(plugin)

    def code_allowed(plugin: Plugin) -> bool:
        if plugin.scope == PROJECT and not project_ok:
            registry.untrusted = registry.untrusted or plugin.has_code
            return False
        return True

    for scope, directory in scope_dirs(workspace, TOOLS_DIR):
        for plugin in by_scope.get(scope, []):
            if code_allowed(plugin):
                _load_plugin_tools(registry, plugin)
        if not directory.is_dir():
            continue
        files = _tool_files(directory)
        if scope == PROJECT and not project_ok:
            registry.untrusted = registry.untrusted or bool(files)
            continue
        for path in files:
            for tool in _load_tool_file(registry, path, scope):
                if tool.name in registry.tools:
                    _note_override(
                        registry,
                        tr("Narzędzie"),
                        tool.name,
                        registry.tools[tool.name].scope,
                        scope,
                    )
                registry.tools[tool.name] = ToolEntry(
                    tool=tool, scope=scope, source=str(path), risky=is_risky(tool)
                )

    def add_skill(sub: Path, scope: str) -> None:
        try:
            skill = load_skill(sub, scope)
        except Exception as exc:
            registry.problems.append(
                tr("Skill {sub}: {short_error}").format(sub=sub, short_error=_short_error(exc))
            )
            return
        if skill.name in registry.skills:
            _note_override(registry, "Skill", skill.name, registry.skills[skill.name].scope, scope)
        registry.skills[skill.name] = skill

    for scope, directory in scope_dirs(workspace, SKILLS_DIR):
        for plugin in by_scope.get(scope, []):
            registry.plugin_skill_roots.extend(plugin.skill_dirs)
            for sub in plugin.skills:
                add_skill(sub, plugin.label)
        if not directory.is_dir():
            continue
        for sub in sorted(p for p in directory.iterdir() if (p / SKILL_FILE).is_file()):
            add_skill(sub, scope)

    def add_agent(definition: AgentDef) -> None:
        if definition.name in registry.agents:
            _note_override(
                registry,
                tr("Agent"),
                definition.name,
                registry.agents[definition.name].scope,
                definition.scope,
            )
        registry.agents[definition.name] = definition

    for scope, directory in scope_dirs(workspace, AGENTS_DIR):
        for plugin in by_scope.get(scope, []):
            for path in plugin.agent_files:
                try:
                    definition, _notes = plugmod.load_agent(path, plugin.label)
                except ConfigError as exc:
                    registry.problems.append(
                        tr("Plugin {name}: {warning}").format(name=plugin.name, warning=exc.message)
                    )
                    continue
                add_agent(definition)
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.toml")):
            try:
                definition = agents.load_agent_file(path, scope)
            except ConfigError as exc:
                registry.problems.append(exc.message)
                continue
            add_agent(definition)

    servers: dict[str, Any] = {}
    for plugin in by_scope.get(USER, []):
        servers.update(_plugin_servers(registry, plugin, workspace))
    servers.update(settings.user_mcp)
    project_plugins = [p for p in by_scope.get(PROJECT, []) if code_allowed(p)]
    for plugin in project_plugins:
        servers.update(_plugin_servers(registry, plugin, workspace))
    if settings.project_mcp:
        if project_ok:
            servers.update(settings.project_mcp)
        else:
            registry.untrusted = True
    for name, data in servers.items():
        try:
            registry.mcp_servers[name] = mcp.server_from_dict(name, data, workspace)
        except ConfigError as exc:
            registry.problems.append(exc.message)

    if with_mcp and registry.mcp_servers:
        mcp.load_tools(registry, settings.network)
    return registry


def _plugin_servers(registry: Registry, plugin: Plugin, workspace: Path | None) -> dict[str, Any]:
    from diy_agent_toolkit.core import plugins as plugmod

    out: dict[str, Any] = {}
    for name, entry in plugin.mcp_servers.items():
        try:
            data, skipped = plugmod.mcp_entry(plugin, name, entry, workspace)
        except ConfigError as exc:
            registry.problems.append(
                tr("Plugin {name}: {warning}").format(name=plugin.name, warning=exc.message)
            )
            continue
        if skipped:
            registry.problems.append(
                tr("Plugin {name}: serwer MCP {server!r}: pominięto pola {x}.").format(
                    name=plugin.name, server=name, x=", ".join(skipped)
                )
            )
        out[name] = data
    return out
