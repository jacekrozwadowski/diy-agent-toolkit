"""Składanie agenta z definicji (F-13) i rejestru: narzędzia, skille, podagenci, model.

Wspólne dla czatu, ``diy run``, a w kolejnych etapach dla kroków ``agent`` w przepływach.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from diy_agent_toolkit.core.factory import (
    APPROVAL_TOOLS,
    DEFAULT_SYSTEM_PROMPT,
    AgentOptions,
    SubagentSpec,
)
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.agents import AgentDef
    from diy_agent_toolkit.core.config import Profile, Settings
    from diy_agent_toolkit.core.registry import Registry, SkillEntry, ToolEntry
    from diy_agent_toolkit.core.security import SkillGuard

ModelFactory = Callable[["Profile"], Any]


def system_prompt(definition: AgentDef) -> str:
    """Zasady wbudowane (workspace, sekrety) plus prompt z pliku agenta."""
    if not definition.prompt:
        return DEFAULT_SYSTEM_PROMPT
    return f"{DEFAULT_SYSTEM_PROMPT}\n{definition.prompt.strip()}\n"


def pick_profile(
    settings: Settings,
    definition: AgentDef,
    profile_name: str | None = None,
    model_name: str | None = None,
) -> Profile:
    """Opcje z linii poleceń mają pierwszeństwo przed plikiem agenta."""
    profile = settings.profile(profile_name or definition.profile)
    model = model_name or (None if profile_name else definition.model)
    return replace(profile, model=model) if model else profile


@dataclass(frozen=True)
class ResolvedAgent:
    """Agent z wybranymi już narzędziami, skillami i drzewem podagentów (bez modelu)."""

    definition: AgentDef
    tools: tuple[ToolEntry, ...]
    skills: tuple[SkillEntry, ...]
    # Podagenci to pełni agenci z własnymi podagentami (F-19).
    subagents: tuple[ResolvedAgent, ...] = ()
    # Katalogi skilli i to, czy pole ``skills`` ogranicza agenta (izolacja skilli, F-43).
    skill_roots: tuple[Path, ...] = ()
    skills_restricted: bool = False

    @property
    def name(self) -> str:
        return self.definition.name

    def level_approval_tools(self, inherited: tuple[str, ...] = ()) -> tuple[str, ...]:
        """Narzędzia, które w czacie czekają na zgodę na tym poziomie (F-04, F-23).

        Podagent ma zgody ze swojego pliku (``approve``, narzędzia ryzykowne) oraz te,
        które obowiązują agenta wywołującego: nigdy mniej niż on.
        """
        names = list(APPROVAL_TOOLS)
        names += [e.name for e in self.tools if e.risky]
        names += list(self.definition.approve)
        names += list(inherited)
        return tuple(dict.fromkeys(names))

    def approval_tools(self) -> tuple[str, ...]:
        """Wszystkie narzędzia wymagające zgody w całym drzewie (np. do zgód przepływu)."""
        names = list(self.level_approval_tools())
        for sub in self.subagents:
            names += sub.approval_tools()
        return tuple(dict.fromkeys(names))

    def walk(self, depth: int = 0) -> Iterator[tuple[int, ResolvedAgent]]:
        """Agent i jego podagenci w głąb, z poziomem (0 = agent główny)."""
        yield depth, self
        for sub in self.subagents:
            yield from sub.walk(depth + 1)

    def skill_guard(self) -> SkillGuard | None:
        if not self.skills_restricted:
            return None
        from diy_agent_toolkit.core.security import SkillGuard

        return SkillGuard.build(self.skill_roots, [s.path for s in self.skills])

    def options(
        self,
        workspace: Path,
        *,
        settings: Settings,
        model_factory: ModelFactory,
        read_only: bool = False,
        approval: bool = False,
        log_source: str | None = None,
        pdf_mode: str = "model",
        inherited_approval: tuple[str, ...] = (),
    ) -> AgentOptions:
        read_only = read_only or self.definition.read_only
        level_approval = self.level_approval_tools(inherited_approval)
        log_source = log_source or ("chat" if approval else "run")
        subagents = []
        for sub in self.subagents:
            model = None
            sub_pdf = pdf_mode
            if sub.definition.profile or sub.definition.model:
                sub_profile = pick_profile(settings, sub.definition)
                model = model_factory(sub_profile)
                sub_pdf = sub_profile.pdf_mode()
            # Podagent nigdy nie ma szerszych uprawnień niż agent wywołujący (F-23).
            sub_options = sub.options(
                workspace,
                settings=settings,
                model_factory=model_factory,
                read_only=read_only,
                approval=approval,
                log_source=log_source,
                pdf_mode=sub_pdf,
                inherited_approval=level_approval,
            )
            subagents.append(
                SubagentSpec(
                    name=sub.name,
                    description=sub.definition.description,
                    options=replace(sub_options, nested=True, skill_prefix=sub.name),
                    model=model,
                    max_steps=settings.agents.max_steps,
                )
            )
        return AgentOptions(
            workspace=workspace,
            read_only=read_only,
            system_prompt=system_prompt(self.definition),
            approval_tools=level_approval if approval else (),
            tools=tuple(t.tool for t in self.tools),
            skills=self.skills,
            subagents=tuple(subagents),
            name=self.definition.name,
            security=settings.security,
            # Czat pyta o komendy spoza listy dozwolonych; bez człowieka działa tylko lista.
            shell_mode="ask" if approval else "allowlist",
            script_mode="ask" if approval else "allowlist",
            log_source=log_source,
            pdf_mode=pdf_mode,
            skill_guard=self.skill_guard(),
        )


def map_levels(options: AgentOptions, fn: Callable[[AgentOptions], AgentOptions]) -> AgentOptions:
    """Stosuje ``fn`` do agenta i wszystkich jego podagentów (np. zgody przepływu)."""
    subs = tuple(replace(s, options=map_levels(s.options, fn)) for s in options.subagents)
    return fn(replace(options, subagents=subs))


def iter_levels(options: AgentOptions) -> Iterator[AgentOptions]:
    yield options
    for sub in options.subagents:
        yield from iter_levels(sub.options)


def resolve(registry: Registry, name: str) -> ResolvedAgent:
    """Wybiera narzędzia, skille i podagentów agenta (F-13, F-19).

    Nieznana nazwa w pliku agenta, cykl w podagentach (A → B → A) i zbyt głębokie
    zagnieżdżenie (``[agents] max_depth``) to błędy konfiguracji ze wskazaniem ścieżki.
    """
    return _resolve(registry, name, (name,))


def _resolve(registry: Registry, name: str, chain: tuple[str, ...]) -> ResolvedAgent:
    from diy_agent_toolkit.core.errors import ConfigError

    definition = registry.agent(name)
    subagents = []
    for sub_name in definition.subagents:
        path = (*chain, sub_name)
        where = " → ".join(path)
        if sub_name in chain:
            raise ConfigError(
                tr("Cykl w podagentach: {where}.").format(where=where),
                hint=tr("Usuń jedno z powiązań w polu subagents plików .diy/agents/*.toml."),
            )
        if sub_name not in registry.agents:
            raise ConfigError(
                tr("Agent {name!r}: nie ma podagenta {sub_name!r} ({where}).").format(
                    name=name, sub_name=sub_name, where=where
                ),
                hint=tr("Podagent to inny agent z pliku .diy/agents/<nazwa>.toml."),
            )
        if len(path) - 1 > registry.max_depth:
            raise ConfigError(
                tr(
                    "Za głęboko zagnieżdżeni podagenci: {where} ({x} poziomy, limit {max_depth})."
                ).format(where=where, x=len(path) - 1, max_depth=registry.max_depth),
                hint=tr("Spłaszcz definicje albo zwiększ [agents] max_depth w config.toml."),
            )
        subagents.append(_resolve(registry, sub_name, path))
    return ResolvedAgent(
        definition=definition,
        tools=tuple(registry.select_tools(definition.tools)),
        skills=tuple(registry.select_skills(definition.skills)),
        subagents=tuple(subagents),
        skill_roots=registry.skill_roots(),
        skills_restricted=definition.skills is not None,
    )


def tree_lines(resolved: ResolvedAgent) -> list[str]:
    """Drzewo podagentów do ``/agents`` i ``diy tools`` (F-19)."""
    lines = []
    for depth, agent in resolved.walk():
        if depth == 0:
            continue
        about = agent.definition.description or tr("(bez opisu)")
        lines.append(f"{'  ' * depth}└ {agent.name}  {about}")
    return lines


def try_resolve(registry: Registry, name: str) -> tuple[ResolvedAgent | None, str | None]:
    """Jak ``resolve``, ale błąd konfiguracji zwraca jako tekst (listy, ``diy doctor``)."""
    from diy_agent_toolkit.core.errors import DiyError

    try:
        return resolve(registry, name), None
    except DiyError as exc:
        return None, exc.message


def tree_data(resolved: ResolvedAgent) -> list[dict[str, Any]]:
    """Drzewo podagentów jako dane (``diy tools list --json``)."""
    return [{"name": s.name, "subagents": tree_data(s)} for s in resolved.subagents]
