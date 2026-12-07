"""Schowek systemowy i treść do skopiowania (/copy)."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from diy_agent_toolkit.core import clipboard
from diy_agent_toolkit.tui import commands

MESSAGES = [
    HumanMessage("Policz pliki"),
    AIMessage("", tool_calls=[{"name": "ls", "args": {"path": "/"}, "id": "c1"}]),
    ToolMessage("['/a.txt']", tool_call_id="c1", name="ls"),
    AIMessage("Jest jeden plik:\n\n```text\n/a.txt\n```\nGotowe."),
    HumanMessage("Dzięki"),
    AIMessage("Proszę."),
]


def test_copy_payload_variants() -> None:
    assert commands.copy_payload(MESSAGES, "") == ("Proszę.", "ostatnia odpowiedź")
    assert commands.copy_payload(MESSAGES, "kod") == ("/a.txt", "ostatni blok kodu")
    text, label = commands.copy_payload(MESSAGES, "all")
    assert label == "cała rozmowa" and text is not None
    assert text.startswith("## Ty\n\nPolicz pliki")
    assert text.count("## Agent") == 2
    assert "## Agent\n\n- narzędzie: `ls(path='/')`\n\nJest jeden plik" in text
    assert text.endswith("## Agent\n\nProszę.\n")
    assert commands.copy_payload(MESSAGES, "coś")[0] is None
    assert commands.copy_payload([], "")[0] is None
    assert commands.copy_payload([], "all")[0] is None
    assert commands.copy_payload([HumanMessage("x")], "kod")[0] is None


@pytest.mark.skipif(sys.platform == "win32", reason="ścieżka poleceń systemowych (macOS/Linux)")
def test_copy_uses_first_available_command(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, bytes]] = []
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: name if name == "xclip" else None)

    def fake_run(command: Any, input: bytes, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append((command, input))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(clipboard.subprocess, "run", fake_run)
    assert clipboard.copy("zażółć")
    assert calls == [(("xclip", "-selection", "clipboard"), "zażółć".encode())]


@pytest.mark.skipif(sys.platform == "win32", reason="ścieżka poleceń systemowych (macOS/Linux)")
def test_copy_without_tools_returns_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: None)
    assert clipboard.copy("x") is False


@pytest.mark.skipif(sys.platform != "win32", reason="WinAPI tylko na Windows")
def test_copy_windows_roundtrip() -> None:
    import ctypes
    from ctypes import wintypes

    if not clipboard.copy("zażółć\ngęślą"):
        pytest.skip("schowek niedostępny w tej sesji (np. usługa bez pulpitu)")
    user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_wchar_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    assert user32.OpenClipboard(None)
    try:
        handle = user32.GetClipboardData(13)
        text = kernel32.GlobalLock(handle)
        kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()
    assert text == "zażółć\r\ngęślą"
