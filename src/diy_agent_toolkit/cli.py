"""Punkt wejścia polecenia terminalowego."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from diy_agent_toolkit import COMMAND_NAME, __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=COMMAND_NAME,
        description="DIY Agent Toolkit: twórz własne narzędzia oparte o agentów LLM.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"{COMMAND_NAME} {__version__} (Python {sys.version.split()[0]})",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    parser.parse_args(argv)
    # Czat (TUI) dojdzie w etapie 2. Na razie pokazujemy pomoc.
    parser.print_help()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
