"""Pluginy w układzie Claude Code z rozszerzeniami toolkitu (F-29, ``diy plugins``).

Plugin to katalog, który toolkit rozumie tak jak Claude Code, plus dwa katalogi DIY::

    jira-testy/
      .claude-plugin/plugin.json   # name, version, description, author, license (opcjonalny)
      skills/<skill>/SKILL.md      # skille Agent Skills (F-24)
      agents/<agent>.md            # agent Claude Code (nagłówek YAML + prompt)
      agents/<agent>.toml          # albo agent w formacie toolkitu (F-13)
      .mcp.json                    # {"mcpServers": {...}} (F-12)
      tools/*.py                   # DIY: narzędzia @tool jak w ~/.diy/tools (F-10)
      flows/*.yaml                 # DIY: przepływy jak w ~/.diy/flows (F-50)
      requirements.txt             # DIY: zależności narzędzi (diy plugins deps)

Zainstalowane pluginy leżą w ``~/.diy/plugins/<nazwa>/`` albo ``<workspace>/.diy/plugins/``.
Plugin podpięty opcją ``--link`` zostaje w swoim katalogu (praca na żywo): ścieżkę zapisujemy
w ``plugins/links.json``. Kod pluginu projektu (narzędzia, serwery MCP, przepływy) działa
tylko w zaufanym katalogu (N-23), tak jak ``.diy/tools`` projektu.

Elementy Claude Code, których toolkit nie obsługuje (komendy, hooki, serwery LSP, ``bin/``),
są pomijane z ostrzeżeniem. Błąd w pluginie nigdy nie zatrzymuje toolkitu: trafia do
``Registry.problems`` (``diy tools list``, ``diy doctor``).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from diy_agent_toolkit.core import config
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.agents import AgentDef
    from diy_agent_toolkit.core.skill_import import Source

PLUGINS_DIR = "plugins"
LINKS_FILE = "links.json"
SOURCE_FILE = ".diy-source.json"
MANIFEST = ".claude-plugin/plugin.json"
MARKETPLACE = ".claude-plugin/marketplace.json"
MCP_FILE = ".mcp.json"
DEPS_DIR = "plugin-deps"
DATA_DIR = "plugin-data"
REQUIREMENTS = "requirements.txt"
SKILL_FILE = "SKILL.md"

SKILLS_SUB, AGENTS_SUB, TOOLS_SUB, FLOWS_SUB = "skills", "agents", "tools", "flows"
SCOPE_PREFIX = "plugin:"
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
MAX_SEARCH_DEPTH = 4
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".hg", ".svn"}

# Elementy Claude Code bez odpowiednika w toolkicie: katalog/plik → opis.
UNSUPPORTED_PATHS = {
    "commands": tr("komendy (commands/)"),
    "hooks/hooks.json": tr("hooki (hooks/)"),
    ".lsp.json": tr("serwery LSP (.lsp.json)"),
    "bin": tr("programy (bin/)"),
    "output-styles": tr("style odpowiedzi (output-styles/)"),
    "monitors/monitors.json": tr("monitory (monitors/)"),
    "workflows": tr("workflowy (workflows/)"),
    "themes": tr("motywy (themes/)"),
}
UNSUPPORTED_KEYS = {
    "commands": tr("komendy"),
    "hooks": tr("hooki"),
    "lspServers": tr("serwery LSP"),
    "outputStyles": tr("style odpowiedzi"),
    "workflows": tr("workflowy"),
    "userConfig": tr("userConfig (ustaw zmienne środowiskowe)"),
    "channels": tr("kanały"),
    "dependencies": tr("zależności od innych pluginów"),
}
# Nazwy narzędzi Claude Code (Read, Bash, Bash(git:*)...): agent toolkitu ma własne
# narzędzia plikowe, więc te nazwy pomijamy w polu tools agenta.
CC_TOOL_RE = re.compile(r"^[A-Z][A-Za-z]*(\(.*\))?$")
# Pola agenta Claude Code, które toolkit czyta; pozostałe (model, color...) pomija.
AGENT_MD_FIELDS = {"name", "description", "tools", "skills"}
# Rozszerzenia toolkitu w nagłówku agenta .md (jak w plikach .toml).
AGENT_MD_DIY_FIELDS = {"subagents", "approve", "read_only", "profile"}
# Pola serwera MCP rozumiane przez toolkit (mcp.server_from_dict).
MCP_KEYS = {
    "command", "args", "env", "cwd", "url", "headers",
    "approve", "enabled", "tools", "timeout",
}  # fmt: skip
_USER_CONFIG_RE = re.compile(r"\$\{user_config\.([A-Za-z_][A-Za-z0-9_]*)\}")


def scope_label(name: str) -> str:
    return f"{SCOPE_PREFIX}{name}"


def is_plugin_scope(scope: str) -> bool:
    return scope.startswith(SCOPE_PREFIX)


# --- opis pluginu ---


@dataclass
class Plugin:
    """Plugin odczytany z dysku: metadane i znalezione elementy."""

    name: str
    path: Path
    scope: str = ""  # registry.USER / registry.PROJECT (zainstalowany) albo "" (źródło)
    version: str | None = None
    description: str = ""
    license: str | None = None
    author: str | None = None
    has_manifest: bool = False
    linked: bool = False
    skill_dirs: list[Path] = field(default_factory=list)  # katalogi z <skill>/SKILL.md
    skills: list[Path] = field(default_factory=list)  # katalogi skilli
    agent_files: list[Path] = field(default_factory=list)
    tool_files: list[Path] = field(default_factory=list)
    flow_dir: Path | None = None
    flow_files: list[Path] = field(default_factory=list)
    mcp_servers: dict[str, dict[str, Any]] = field(default_factory=dict)
    requirements: Path | None = None
    # Ostrzeżenia (pominięte elementy, drobne błędy); plugin i tak działa.
    warnings: list[str] = field(default_factory=list)
    source: dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return scope_label(self.name)

    @property
    def tools_dir(self) -> Path:
        return self.path / TOOLS_SUB

    @property
    def has_code(self) -> bool:
        """Czy plugin uruchamia kod (narzędzia, serwery MCP, przepływy)."""
        return bool(self.tool_files or self.mcp_servers or self.flow_files)

    def summary(self) -> str:
        parts = []
        for count, text in (
            (len(self.skills), tr("skille: {n}")),
            (len(self.agent_files), tr("agenci: {n}")),
            (len(self.tool_files), tr("pliki narzędzi: {n}")),
            (len(self.flow_files), tr("przepływy: {n}")),
            (len(self.mcp_servers), tr("serwery MCP: {n}")),
        ):
            if count:
                parts.append(text.format(n=count))
        return ", ".join(parts) or tr("brak elementów")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ConfigError(
            tr("Nie da się przeczytać {path}: {exc}").format(path=path, exc=exc.strerror or exc)
        ) from None
    except ValueError as exc:
        raise ConfigError(tr("Zły JSON w {path}: {exc}").format(path=path, exc=exc)) from None


def _inside(root: Path, rel: str) -> Path | None:
    """Ścieżka z manifestu (``./x``) wewnątrz pluginu albo ``None``."""
    clean = rel.replace("\\", "/")
    if clean.startswith("/") or ".." in PurePosixPath(clean).parts or ":" in clean.split("/")[0]:
        return None
    path = (root / clean).resolve()
    base = root.resolve()
    if path != base and base not in path.parents:
        return None
    return path


def _paths(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def _visible_files(directory: Path, suffixes: tuple[str, ...]) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(
        p
        for p in directory.iterdir()
        if p.is_file()
        and p.suffix.lower() in suffixes
        and not p.name.startswith(("_", ".", "test_"))
        and p.stem != "conftest"
    )


def _skill_subdirs(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if p.is_dir() and (p / SKILL_FILE).is_file())


def looks_like_plugin(path: Path) -> bool:
    if (path / MANIFEST).is_file() or (path / MCP_FILE).is_file():
        return True
    return any((path / sub).is_dir() for sub in (SKILLS_SUB, AGENTS_SUB, TOOLS_SUB, FLOWS_SUB))


def read_plugin(
    path: Path, *, scope: str = "", linked: bool = False, default_name: str | None = None
) -> Plugin:
    """Czyta plugin z katalogu. ``ConfigError``, gdy nie da się go użyć."""
    path = path.resolve()
    if not path.is_dir():
        raise ConfigError(tr("Nie ma katalogu pluginu {path}.").format(path=path))
    manifest: dict[str, Any] = {}
    if (path / MANIFEST).is_file():
        data = _read_json(path / MANIFEST)
        if not isinstance(data, dict):
            raise ConfigError(
                tr("{path}: manifest musi być obiektem JSON.").format(path=path / MANIFEST)
            )
        manifest = data
    elif not looks_like_plugin(path):
        hint = (
            tr("To pojedynczy skill: zainstaluj go poleceniem diy skills add {path}").format(
                path=path
            )
            if (path / SKILL_FILE).is_file()
            else tr("Plugin ma katalog .claude-plugin/ albo skills/, agents/, tools/, flows/.")
        )
        raise ConfigError(tr("{path} nie wygląda na plugin.").format(path=path), hint=hint)

    raw_name = manifest.get("name") or default_name or path.name
    name = str(raw_name).strip()
    if not NAME_RE.fullmatch(name):
        raise ConfigError(
            tr(
                "Plugin {path}: nazwa {name!r} może mieć tylko litery, cyfry, '.', '_' i '-' "
                "(do 64 znaków)."
            ).format(path=path, name=name)
        )
    author = manifest.get("author")
    if isinstance(author, dict):
        author = author.get("name")
    plugin = Plugin(
        name=name,
        path=path,
        scope=scope,
        version=str(manifest["version"]) if manifest.get("version") is not None else None,
        description=" ".join(str(manifest.get("description") or "").split()),
        license=str(manifest["license"]) if manifest.get("license") else None,
        author=str(author) if author else None,
        has_manifest=bool(manifest),
        linked=linked,
    )
    _find_skills(plugin, manifest)
    _find_agents(plugin, manifest)
    plugin.tool_files = _visible_files(path / TOOLS_SUB, (".py",))
    if (path / FLOWS_SUB).is_dir():
        from diy_agent_toolkit.core.flows import FLOW_SUFFIXES

        plugin.flow_dir = path / FLOWS_SUB
        plugin.flow_files = _visible_files(path / FLOWS_SUB, (*FLOW_SUFFIXES, ".py"))
    _find_mcp(plugin, manifest)
    if (path / REQUIREMENTS).is_file():
        plugin.requirements = path / REQUIREMENTS
    for rel, text in UNSUPPORTED_PATHS.items():
        if (path / rel).exists():
            plugin.warnings.append(
                tr("pominięto {what}: toolkit ich nie obsługuje").format(what=text)
            )
    for key, text in UNSUPPORTED_KEYS.items():
        if key in manifest and not (
            key in ("commands", "hooks") and (path / UNSUPPORTED_PATHS_KEY[key]).exists()
        ):
            plugin.warnings.append(
                tr("pominięto pole {key} manifestu ({what})").format(key=key, what=text)
            )
    return plugin


# Dla pól manifestu, których katalog domyślny już dał ostrzeżenie.
UNSUPPORTED_PATHS_KEY = {"commands": "commands", "hooks": "hooks/hooks.json"}


def _find_skills(plugin: Plugin, manifest: dict[str, Any]) -> None:
    root = plugin.path
    candidates: list[Path] = [root / SKILLS_SUB] if (root / SKILLS_SUB).is_dir() else []
    for rel in _paths(manifest.get("skills")):
        target = _inside(root, rel)
        if target is None or not target.is_dir():
            plugin.warnings.append(
                tr("ścieżka skilli {rel} nie istnieje albo wychodzi poza plugin").format(rel=rel)
            )
            continue
        candidates.append(target)
    seen: set[Path] = set()
    for directory in candidates:
        if (directory / SKILL_FILE).is_file():
            # Katalog wskazany w manifeście to sam skill.
            if directory == root.resolve():
                plugin.warnings.append(
                    tr(
                        "pominięto SKILL.md w katalogu głównym pluginu: "
                        "przenieś skill do skills/<nazwa>/"
                    )
                )
                continue
            if directory not in seen:
                seen.add(directory)
                plugin.skills.append(directory)
                if directory.parent not in plugin.skill_dirs:
                    plugin.skill_dirs.append(directory.parent)
            continue
        found = _skill_subdirs(directory)
        if found and directory not in plugin.skill_dirs:
            plugin.skill_dirs.append(directory)
        for skill in found:
            if skill not in seen:
                seen.add(skill)
                plugin.skills.append(skill)


def _find_agents(plugin: Plugin, manifest: dict[str, Any]) -> None:
    root = plugin.path
    if "agents" in manifest:
        for rel in _paths(manifest.get("agents")):
            target = _inside(root, rel)
            if target is None or not target.is_file():
                plugin.warnings.append(
                    tr("plik agenta {rel} nie istnieje albo wychodzi poza plugin").format(rel=rel)
                )
                continue
            plugin.agent_files.append(target)
        return
    plugin.agent_files = _visible_files(root / AGENTS_SUB, (".md", ".toml"))
    plugin.agent_files = [p for p in plugin.agent_files if p.name.lower() != "readme.md"]


def _mcp_maps(plugin: Plugin, manifest: dict[str, Any]) -> Iterator[tuple[str, Any]]:
    root = plugin.path
    if (root / MCP_FILE).is_file():
        yield MCP_FILE, _read_json(root / MCP_FILE)
    value = manifest.get("mcpServers")
    items = value if isinstance(value, list) else [value] if value is not None else []
    for item in items:
        if isinstance(item, dict):
            yield "plugin.json", {"mcpServers": item}
        elif isinstance(item, str) and item.lower().endswith(".json"):
            target = _inside(root, item)
            if target is None or not target.is_file():
                plugin.warnings.append(
                    tr("plik serwerów MCP {rel} nie istnieje albo wychodzi poza plugin").format(
                        rel=item
                    )
                )
                continue
            yield item, _read_json(target)
        elif isinstance(item, str):
            plugin.warnings.append(
                tr("pominięto pakiet MCP {rel}: toolkit obsługuje tylko pliki .json").format(
                    rel=item
                )
            )


def _find_mcp(plugin: Plugin, manifest: dict[str, Any]) -> None:
    try:
        maps = list(_mcp_maps(plugin, manifest))
    except ConfigError as exc:
        plugin.warnings.append(exc.message)
        return
    for where, data in maps:
        servers = data.get("mcpServers", data) if isinstance(data, dict) else None
        if not isinstance(servers, dict):
            plugin.warnings.append(tr("{where}: oczekiwano obiektu mcpServers").format(where=where))
            continue
        for name, entry in servers.items():
            if not isinstance(entry, dict):
                plugin.warnings.append(
                    tr("serwer MCP {name!r} w {where} musi być obiektem").format(
                        name=name, where=where
                    )
                )
                continue
            plugin.mcp_servers[str(name)] = entry


# --- zmienne i konwersja serwerów MCP ---


def data_dir(name: str) -> Path:
    """Trwały katalog danych pluginu (``${CLAUDE_PLUGIN_DATA}``)."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "-", name)
    return config.diy_home() / DATA_DIR / safe


def deps_dir(name: str) -> Path:
    """Zależności narzędzi pluginu: ``~/.diy/plugin-deps/<nazwa>``."""
    return config.diy_home() / DEPS_DIR / name


def user_config_var(plugin: str, key: str) -> str:
    """``${user_config.api_token}`` w pluginie ``jira`` → zmienna ``JIRA_API_TOKEN``."""
    return re.sub(r"[^A-Za-z0-9_]", "_", f"{plugin}_{key}").upper()


def substitute(text: str, plugin: Plugin, workspace: Path | None) -> str:
    """Podstawia ``${CLAUDE_PLUGIN_ROOT}`` i podobne; zwykłe ``${ZMIENNA}`` zostają na
    później (podstawia je ``mcp.expand_vars`` przy połączeniu)."""
    values = {
        "CLAUDE_PLUGIN_ROOT": str(plugin.path),
        "DIY_PLUGIN_ROOT": str(plugin.path),
        "DIY_PYTHON": sys.executable,
    }
    if "${CLAUDE_PLUGIN_DATA}" in text or "${DIY_PLUGIN_DATA}" in text:
        folder = data_dir(plugin.name)
        folder.mkdir(parents=True, exist_ok=True)
        values["CLAUDE_PLUGIN_DATA"] = values["DIY_PLUGIN_DATA"] = str(folder)
    if workspace is not None:
        values["CLAUDE_PROJECT_DIR"] = str(workspace)
    for key, value in values.items():
        text = text.replace("${" + key + "}", value)
    return _USER_CONFIG_RE.sub(
        lambda m: "${" + user_config_var(plugin.name, m.group(1)) + "}", text
    )


def mcp_entry(
    plugin: Plugin, name: str, entry: dict[str, Any], workspace: Path | None
) -> tuple[dict[str, Any], list[str]]:
    """Wpis serwera MCP z pluginu (format Claude Code) w formacie ``[mcp_servers.x]``.

    Zwraca wpis i listę pominiętych pól.
    """
    kind = str(entry.get("type", "")).lower()
    skipped = sorted(k for k in entry if k not in MCP_KEYS and k != "type")
    out: dict[str, Any] = {}

    def sub(value: Any) -> Any:
        if isinstance(value, str):
            return substitute(value, plugin, workspace)
        if isinstance(value, list):
            return [sub(v) for v in value]
        if isinstance(value, dict):
            return {k: sub(v) for k, v in value.items()}
        return value

    for key in MCP_KEYS:
        if key in entry:
            out[key] = sub(entry[key])
    if "url" in out:
        if kind in ("sse",):
            out["transport"] = "sse"
        elif kind in ("", "http", "streamable-http", "streamable_http"):
            out["transport"] = "http"
        else:
            raise ConfigError(
                tr("Serwer MCP {name!r}: typ {kind!r} nie jest obsługiwany.").format(
                    name=name, kind=kind
                )
            )
    elif "command" in out:
        deps = deps_dir(plugin.name)
        if deps.is_dir():
            env = dict(out.get("env") or {})
            current = env.get("PYTHONPATH")
            env["PYTHONPATH"] = os.pathsep.join(p for p in (str(deps), current) if p)
            out["env"] = env
    return out, skipped


# --- agenci w formacie Claude Code ---


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    import yaml  # type: ignore[import-untyped]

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
    return data, "\n".join(lines[end + 1 :]).strip()


def _names(value: Any) -> list[str]:
    if isinstance(value, str):
        return [t for t in (s.strip() for s in re.split(r",(?![^(]*\))", value)) if t]
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return []


def map_tools(names: list[str]) -> tuple[list[str], list[str]]:
    """Nazwy narzędzi Claude Code → nazwy toolkitu. Zwraca (narzędzia, pominięte)."""
    from diy_agent_toolkit.core.mcp import SEPARATOR

    kept: list[str] = []
    skipped: list[str] = []
    for name in names:
        if name.startswith("mcp__"):
            rest = name[len("mcp__") :]
            kept.append(rest if SEPARATOR in rest else f"{rest}{SEPARATOR}*")
        elif CC_TOOL_RE.match(name):
            skipped.append(name)
        else:
            kept.append(name)
    return kept, skipped


def load_agent_md(path: Path, scope: str) -> tuple[AgentDef, list[str]]:
    """Agent z pliku ``.md`` (Claude Code). Zwraca definicję i pominięte narzędzia/pola."""
    from diy_agent_toolkit.core.agents import agent_from_dict

    try:
        data, body = split_frontmatter(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ConfigError(tr("Agent {path}: {exc}").format(path=path, exc=exc)) from None
    name = str(data.get("name") or path.stem).strip()
    values: dict[str, Any] = {}
    notes: list[str] = []
    if data.get("description") is not None:
        values["description"] = " ".join(str(data["description"]).split())
    if body:
        values["prompt"] = body
    if "tools" in data:
        kept, skipped = map_tools(_names(data["tools"]))
        values["tools"] = kept
        if skipped:
            notes.append(
                tr(
                    "narzędzia Claude Code pominięte (agent ma własne narzędzia plikowe): {x}"
                ).format(x=", ".join(skipped))
            )
    if "skills" in data:
        values["skills"] = _names(data["skills"])
    for key in AGENT_MD_DIY_FIELDS:
        if key in data:
            values[key] = data[key] if key in ("read_only", "profile") else _names(data[key])
    ignored = sorted(k for k in data if k not in AGENT_MD_FIELDS | AGENT_MD_DIY_FIELDS)
    if ignored:
        notes.append(tr("pola pominięte: {x}").format(x=", ".join(ignored)))
    return agent_from_dict(name, values, path, scope), notes


def load_agent(path: Path, scope: str) -> tuple[AgentDef, list[str]]:
    from diy_agent_toolkit.core.agents import load_agent_file

    if path.suffix.lower() == ".toml":
        return load_agent_file(path, scope), []
    return load_agent_md(path, scope)


# --- zainstalowane pluginy ---


def plugins_dir(scope: str, workspace: Path | None) -> Path:
    from diy_agent_toolkit.core.registry import PROJECT, project_dir

    if scope == PROJECT:
        assert workspace is not None
        return project_dir(workspace) / PLUGINS_DIR
    return config.diy_home() / PLUGINS_DIR


def scopes(workspace: Path | None) -> list[str]:
    from diy_agent_toolkit.core.registry import PROJECT, USER

    return [USER, PROJECT] if workspace is not None else [USER]


def read_links(base: Path) -> dict[str, dict[str, Any]]:
    path = base / LINKS_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    links = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(links, dict):
        return {}
    return {str(k): v for k, v in links.items() if isinstance(v, dict) and v.get("path")}


def write_links(base: Path, links: dict[str, dict[str, Any]]) -> None:
    base.mkdir(parents=True, exist_ok=True)
    (base / LINKS_FILE).write_text(
        json.dumps({"plugins": links}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def read_source(path: Path) -> dict[str, Any]:
    file = path / SOURCE_FILE
    if not file.is_file():
        return {}
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


@dataclass
class Installed:
    """Pluginy z katalogów użytkownika i projektu oraz problemy z ich odczytem."""

    plugins: list[Plugin] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def installed(workspace: Path | None) -> Installed:
    """Pluginy w kolejności wczytywania: użytkownik, potem projekt (alfabetycznie)."""
    result = Installed()
    for scope in scopes(workspace):
        base = plugins_dir(scope, workspace)
        found: dict[str, Plugin] = {}
        if base.is_dir():
            for sub in sorted(p for p in base.iterdir() if p.is_dir()):
                if sub.name.startswith(".") or sub.name in SKIP_DIRS:
                    continue
                try:
                    plugin = read_plugin(sub, scope=scope, default_name=sub.name)
                except ConfigError as exc:
                    result.problems.append(
                        tr("Plugin {path}: {message}").format(path=sub, message=exc.message)
                    )
                    continue
                plugin.source = read_source(sub)
                found[plugin.name] = plugin
        for name, info in sorted(read_links(base).items()):
            target = Path(str(info["path"])).expanduser()
            try:
                plugin = read_plugin(target, scope=scope, linked=True, default_name=name)
            except ConfigError as exc:
                result.problems.append(
                    tr("Plugin {name} (podpięty z {path}): {message}").format(
                        name=name, path=target, message=exc.message
                    )
                )
                continue
            if plugin.name != name:
                plugin.warnings.append(
                    tr("podpięty jako {name}, a manifest ma nazwę {real}").format(
                        name=name, real=plugin.name
                    )
                )
                plugin.name = name
            if name in found:
                result.problems.append(
                    tr("Plugin {name} jest i zainstalowany, i podpięty: używam podpiętego.").format(
                        name=name
                    )
                )
            plugin.source = {"source": str(target), "kind": "link", **info}
            found[name] = plugin
        result.plugins.extend(found[n] for n in sorted(found))
    return result


def find(name: str, workspace: Path | None, scope: str | None = None) -> Plugin:
    plugins = [
        p
        for p in installed(workspace).plugins
        if p.name == name and (scope is None or p.scope == scope)
    ]
    if not plugins:
        known = ", ".join(sorted({p.name for p in installed(workspace).plugins})) or tr("(brak)")
        raise ConfigError(
            tr("Nie ma pluginu {name!r}. Zainstalowane: {known}.").format(name=name, known=known),
            hint=tr("Lista: diy plugins list."),
        )
    return plugins[-1]


# --- wyszukiwanie pluginów w źródle ---


@dataclass
class Found:
    """Plugin znaleziony w źródle (katalog) albo wpis marketplace bez lokalnej ścieżki."""

    path: Path | None
    name: str
    note: str = ""


def _marketplace(root: Path) -> list[Found] | None:
    path = root / MARKETPLACE
    if not path.is_file():
        return None
    data = _read_json(path)
    entries = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ConfigError(tr("{path}: brak listy plugins.").format(path=path))
    base_rel = ""
    meta = data.get("metadata") if isinstance(data, dict) else None
    if isinstance(meta, dict) and isinstance(meta.get("pluginRoot"), str):
        base_rel = meta["pluginRoot"]
    out: list[Found] = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        name = str(entry["name"])
        source = entry.get("source")
        if isinstance(source, str):
            rel = source
            if base_rel and not source.startswith(("./", "../", "/")):
                rel = f"{base_rel.rstrip('/')}/{source}"
            target = _inside(root, rel)
            if target is not None and target.is_dir():
                out.append(Found(target, name))
                continue
            out.append(Found(None, name, tr("katalog {rel} nie istnieje").format(rel=source)))
        else:
            kind = source.get("source") if isinstance(source, dict) else None
            out.append(
                Found(
                    None,
                    name,
                    tr("źródło zewnętrzne ({kind}): zainstaluj je, podając jego adres").format(
                        kind=kind or "?"
                    ),
                )
            )
    return out


def _walk(root: Path, depth: int) -> Iterator[Path]:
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
        yield from _walk(child, depth - 1)


def find_plugins(root: Path, subpath: str = "", default_name: str | None = None) -> list[Found]:
    """Pluginy w źródle: wpisy marketplace, sam katalog albo katalogi z manifestem."""
    base = (root / subpath).resolve() if subpath else root.resolve()
    if base != root.resolve() and root.resolve() not in base.parents:
        raise ConfigError(tr("Ścieżka {path} wychodzi poza źródło.").format(path=subpath))
    if not base.is_dir():
        raise ConfigError(
            tr("W źródle nie ma katalogu {path}.").format(path=subpath),
            hint=tr("Sprawdź --path albo adres (…/tree/<gałąź>/<ścieżka>)."),
        )
    market = _marketplace(base)
    if market is not None:
        return market
    if (base / MANIFEST).is_file() or looks_like_plugin(base):
        return [Found(base, default_name if base == root.resolve() and default_name else base.name)]
    found = [
        Found(d, d.name)
        for d in _walk(base, MAX_SEARCH_DEPTH)
        if d != base and (d / MANIFEST).is_file()
    ]
    return found


# --- instalacja ---


def _copy_tree(src: Path, dest: Path) -> None:
    for current, dirs, files in os.walk(src, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            path = Path(current) / name
            if path.is_symlink():
                continue
            target = dest / path.relative_to(src)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)


def _exists(name: str, base: Path) -> str | None:
    if (base / name).exists():
        return tr("zainstalowany w {path}").format(path=base / name)
    if name in read_links(base):
        return tr("podpięty z {path}").format(path=read_links(base)[name]["path"])
    return None


def ensure_free(name: str, base: Path, force: bool) -> None:
    where = _exists(name, base)
    if where and not force:
        raise ConfigError(
            tr("Plugin {name} już jest ({where}).").format(name=name, where=where),
            hint=tr("Nadpisz go opcją --force albo usuń: diy plugins remove {name}").format(
                name=name
            ),
        )


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def install(
    plugin: Plugin, base: Path, source: Source, *, force: bool = False, subpath: str = ""
) -> Path:
    """Kopiuje plugin do ``base/<nazwa>`` (bez dowiązań i katalogów ``.git``)."""
    ensure_free(plugin.name, base, force)
    _drop(plugin.name, base)
    base.mkdir(parents=True, exist_ok=True)
    target = base / plugin.name
    staging = base / f".{plugin.name}.diy-new"
    if staging.exists():
        shutil.rmtree(staging)
    try:
        _copy_tree(plugin.path, staging)
        info = {
            "source": source.location,
            "kind": source.kind,
            "ref": source.ref,
            "path": subpath or None,
            "version": plugin.version,
            "installed": _now(),
        }
        (staging / SOURCE_FILE).write_text(
            json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        staging.rename(target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return target


def link(plugin: Plugin, base: Path, *, force: bool = False) -> Path:
    """Podpina plugin z jego katalogu (bez kopiowania)."""
    ensure_free(plugin.name, base, force)
    _drop(plugin.name, base)
    links = read_links(base)
    links[plugin.name] = {"path": str(plugin.path), "installed": _now()}
    write_links(base, links)
    return plugin.path


def _drop(name: str, base: Path) -> bool:
    removed = False
    target = base / name
    if target.is_dir():
        shutil.rmtree(target)
        removed = True
    links = read_links(base)
    if name in links:
        del links[name]
        write_links(base, links)
        removed = True
    return removed


def remove(name: str, base: Path) -> bool:
    """Usuwa skopiowany plugin albo odpina podpięty (jego katalog zostaje)."""
    return _drop(name, base)


# --- zależności narzędzi pluginu ---


def deps_report(plugin: Plugin) -> Any:
    """Stan zależności pluginu (ten sam mechanizm co dla skilli, F-27)."""
    from diy_agent_toolkit.core import skill_deps

    return skill_deps.check(plugin.name, plugin.path, deps_dir(plugin.name))


def add_deps_to_path(name: str) -> None:
    """Dokłada katalog zależności pluginu na koniec ``sys.path`` (pakiety toolkitu mają
    pierwszeństwo, więc plugin nie podmieni bibliotek, z których korzysta toolkit)."""
    folder = deps_dir(name)
    if folder.is_dir() and str(folder) not in sys.path:
        sys.path.append(str(folder))
