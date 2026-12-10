"""Składanie agenta z definicji (F-13) i rejestru: narzędzia, skille, podagenci, model.

Wspólne dla czatu, ``diy run``, a w kolejnych etapach dla kroków ``agent`` w przepływach.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from diy_agent_toolkit.core.factory import (
    APPROVAL_TOOLS,
    DEFAULT_SYSTEM_PROMPT,
    AgentOptions,
    SubagentSpec,
)

if TYPE_CHECKING:
    from diy_agent_toolkit.core.agents import AgentDef
    from diy_agent_toolkit.core.config import Profile, Settings
    from diy_agent_toolkit.core.registry import Registry, SkillEntry, ToolEntry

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
    """Agent z wybranymi już narzędziami i skillami (bez modelu)."""

    definition: AgentDef
    tools: tuple[ToolEntry, ...]
    skills: tuple[SkillEntry, ...]
    subagents: tuple[tuple[AgentDef, tuple[ToolEntry, ...], tuple[SkillEntry, ...]], ...]

    @property
    def name(self) -> str:
        return self.definition.name

    def approval_tools(self) -> tuple[str, ...]:
        """Narzędzia, które w czacie czekają na zgodę (F-04)."""
        names = list(APPROVAL_TOOLS)
        entries = [*self.tools, *(t for _, tools, _ in self.subagents for t in tools)]
        names += [e.name for e in entries if e.risky]
        names += list(self.definition.approve)
        return tuple(dict.fromkeys(names))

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
    ) -> AgentOptions:
        subagents = []
        for sub, tools, skills in self.subagents:
            model = None
            if sub.profile or sub.model:
                model = model_factory(pick_profile(settings, sub))
            subagents.append(
                SubagentSpec(
                    name=sub.name,
                    description=sub.description,
                    system_prompt=system_prompt(sub),
                    tools=tuple(t.tool for t in tools),
                    skills=skills,
                    model=model,
                )
            )
        return AgentOptions(
            workspace=workspace,
            read_only=read_only or self.definition.read_only,
            system_prompt=system_prompt(self.definition),
            approval_tools=self.approval_tools() if approval else (),
            tools=tuple(t.tool for t in self.tools),
            skills=self.skills,
            subagents=tuple(subagents),
            name=self.definition.name,
            security=settings.security,
            # Czat pyta o komendy spoza listy dozwolonych; bez człowieka działa tylko lista.
            shell_mode="ask" if approval else "allowlist",
            log_source=log_source or ("chat" if approval else "run"),
            pdf_mode=pdf_mode,
        )


def resolve(registry: Registry, name: str) -> ResolvedAgent:
    """Wybiera narzędzia i skille agenta. Nieznana nazwa w pliku agenta to błąd."""
    from diy_agent_toolkit.core.errors import ConfigError

    definition = registry.agent(name)
    subagents = []
    for sub_name in definition.subagents:
        if sub_name not in registry.agents:
            raise ConfigError(
                f"Agent {name!r}: nie ma podagenta {sub_name!r}.",
                hint="Podagent to inny agent z pliku .diy/agents/<nazwa>.toml.",
            )
        sub = registry.agents[sub_name]
        subagents.append(
            (
                sub,
                tuple(registry.select_tools(sub.tools)),
                tuple(registry.select_skills(sub.skills)),
            )
        )
    return ResolvedAgent(
        definition=definition,
        tools=tuple(registry.select_tools(definition.tools)),
        skills=tuple(registry.select_skills(definition.skills)),
        subagents=tuple(subagents),
    )
