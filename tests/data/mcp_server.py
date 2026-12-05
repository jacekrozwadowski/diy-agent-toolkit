"""Mały serwer MCP (stdio) do testów podłączania serwerów jako narzędzi (F-12)."""

import os

from mcp.server.fastmcp import FastMCP

server = FastMCP("testowy")


@server.tool()
def dodaj(a: int, b: int) -> int:
    """Dodaje dwie liczby."""
    return a + b


@server.tool()
def sekret() -> str:
    """Zwraca wartość zmiennej TEST_SEKRET przekazanej w env."""
    return os.environ.get("TEST_SEKRET", "brak")


if __name__ == "__main__":
    server.run("stdio")
