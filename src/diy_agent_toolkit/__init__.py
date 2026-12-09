"""DIY Agent Toolkit: własne narzędzia oparte o agentów LLM, uruchamiane w terminalu."""

__version__ = "0.1.0.dev0"

# Robocza nazwa polecenia. Musi być zgodna z kluczem w [project.scripts] w pyproject.toml.
COMMAND_NAME = "diy"

__all__ = ["COMMAND_NAME", "__version__", "flow", "http_client", "tool"]


def __getattr__(name: str) -> object:
    # Leniwy import: ``from diy_agent_toolkit import tool`` w plikach narzędzi, bez
    # spowalniania startu polecenia ``diy`` (N-10).
    if name == "tool":
        from diy_agent_toolkit.sdk import tool

        return tool
    if name == "http_client":
        from diy_agent_toolkit.sdk import http_client

        return http_client
    if name == "flow":
        from diy_agent_toolkit.core.flows import flow

        return flow
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
