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


def load_module_tools(path: Path, scope: str) -> list[BaseTool]:
    """Importuje plik narzędzia i zwraca obiekty ``BaseTool`` z poziomu modułu."""
    from langchain_core.tools import BaseTool

    name = _module_name(scope, path)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(tr("nie da się wczytać {path}").format(path=path))
    module = importlib.util.module_from_spec(spec)
    # Katalog narzędzi trafia na sys.path, żeby narzędzia mogły importować wspólne moduły.
    folder = str(path.parent)
    added = folder not in sys.path
    if added:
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

    def skill_roots(self) -> tuple[Path, ...]:
        """Katalogi skilli użytkownika i projektu (do izolacji skilli, F-43)."""
        return tuple(d for _, d in scope_dirs(self.workspace, SKILLS_DIR))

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


def load_registry(
    workspace: Path | None,
    settings: Settings | None = None,
    *,
    with_mcp: bool = True,
    trusted: bool | None = None,
) -> Registry:
    """Wczytuje narzędzia, skille, agentów i (opcjonalnie) narzędzia serwerów MCP.

    ``trusted`` nadpisuje zapisane zaufanie do katalogu projektu (np. w testach).
    """
    from diy_agent_toolkit.core import agents, mcp

    if workspace is not None:
        workspace = workspace.resolve()
    if settings is None:
        settings = config.load_settings(workspace)
    project_ok = workspace is None or (is_trusted(workspace) if trusted is None else trusted)
    registry = Registry(workspace=workspace, max_depth=settings.agents.max_depth)

    for scope, directory in scope_dirs(workspace, TOOLS_DIR):
        if not directory.is_dir():
            continue
        files = _tool_files(directory)
        if scope == PROJECT and not project_ok:
            registry.untrusted = registry.untrusted or bool(files)
            continue
        for path in files:
            try:
                found = load_module_tools(path, scope)
            except (Exception, SystemExit) as exc:
                registry.problems.append(
                    tr("Narzędzia z {path}: {short_error}").format(
                        path=path, short_error=_short_error(exc)
                    )
                )
                continue
            if not found:
                registry.problems.append(
                    tr("W {path} nie ma żadnego narzędzia (funkcji z dekoratorem @tool).").format(
                        path=path
                    )
                )
            for tool in found:
                registry.tools[tool.name] = ToolEntry(
                    tool=tool, scope=scope, source=str(path), risky=is_risky(tool)
                )

    for scope, directory in scope_dirs(workspace, SKILLS_DIR):
        if not directory.is_dir():
            continue
        for sub in sorted(p for p in directory.iterdir() if (p / SKILL_FILE).is_file()):
            try:
                skill = load_skill(sub, scope)
            except Exception as exc:
                registry.problems.append(
                    tr("Skill {sub}: {short_error}").format(sub=sub, short_error=_short_error(exc))
                )
                continue
            registry.skills[skill.name] = skill

    for scope, directory in scope_dirs(workspace, AGENTS_DIR):
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.toml")):
            try:
                definition = agents.load_agent_file(path, scope)
            except ConfigError as exc:
                registry.problems.append(exc.message)
                continue
            registry.agents[definition.name] = definition

    servers: dict[str, Any] = dict(settings.user_mcp)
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
