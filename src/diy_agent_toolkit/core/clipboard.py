"""Kopiowanie tekstu do schowka systemowego bez zewnętrznych bibliotek.

Windows: WinAPI przez ``ctypes`` (działa w każdym terminalu, także w starej konsoli).
macOS: ``pbcopy``. Linux: ``wl-copy``, ``xclip`` lub ``xsel``, jeśli są zainstalowane.
TUI dodatkowo wysyła sekwencję OSC 52, którą obsługuje większość terminali (także przez SSH).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from typing import Any, cast

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002

_UNIX_COMMANDS = (
    ("pbcopy",),
    ("wl-copy",),
    ("xclip", "-selection", "clipboard"),
    ("xsel", "--clipboard", "--input"),
)


def copy(text: str) -> bool:
    """Kopiuje ``text`` do schowka systemowego. Zwraca ``False``, gdy się nie udało."""
    try:
        if sys.platform == "win32":
            return _copy_windows(text)
        return _copy_command(text)
    except Exception:
        return False


def _copy_windows(text: str) -> bool:
    import ctypes
    from ctypes import wintypes

    win_dll = cast(Any, ctypes).WinDLL  # istnieje tylko na Windows
    user32 = win_dll("user32", use_last_error=True)
    kernel32 = win_dll("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]

    data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-16-le") + b"\0\0"
    # Schowek bywa chwilowo zajęty przez inny program: kilka prób.
    for _ in range(10):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return False
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
        if not handle:
            return False
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            kernel32.GlobalFree(handle)
            return False
        ctypes.memmove(pointer, data, len(data))
        kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(_CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)
            return False
        # Po udanym SetClipboardData pamięć należy do systemu: nie zwalniamy jej.
        return True
    finally:
        user32.CloseClipboard()


def _copy_command(text: str) -> bool:
    for command in _UNIX_COMMANDS:
        if shutil.which(command[0]) is None:
            continue
        result = subprocess.run(
            command, input=text.encode("utf-8"), capture_output=True, timeout=5, check=False
        )
        if result.returncode == 0:
            return True
    return False
