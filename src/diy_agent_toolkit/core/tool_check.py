"""Sprawdzenie narzędzia napisanego przez agenta-konstruktora (F-15), w osobnym procesie.

Uruchamiane przez ``tool_builder`` jako::

    python -m diy_agent_toolkit.core.tool_check <plik_narzędzia> <plik_testu> <nazwa>

Wczytuje plik narzędzia, szuka narzędzia ``@tool`` o podanej nazwie, wywołuje funkcje
``test_*`` z pliku testu i wypisuje wynik jako JSON w ostatniej linii wyjścia. Osobny
proces chroni toolkit przed zawieszeniem lub awarią kodu z modelu (limit czasu).
"""

from __future__ import annotations

import importlib.util
import inspect
import io
import json
import sys
import traceback
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from diy_agent_toolkit.i18n import tr

MARKER = "DIY_TOOL_CHECK:"


def _short_trace(exc: BaseException, files: tuple[str, ...]) -> str:
    """Ślad błędu tylko z plików narzędzia i testu (bez wnętrza bibliotek)."""
    frames = [
        f"{Path(f.filename).name}:{f.lineno} w {f.name}: {(f.line or '').strip()}"
        for f in traceback.extract_tb(exc.__traceback__)
        if Path(f.filename).name in files
    ]
    head = f"{type(exc).__name__}: {exc}"
    return "\n".join([*frames[-4:], head]) if frames else head


def _load(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _required(entry: Any) -> list[str]:
    try:
        schema = entry.tool_call_schema.model_json_schema()
    except Exception:
        return list(entry.args)
    return [str(x) for x in schema.get("required", [])]


def check(tool_path: Path, test_path: Path, tool_name: str) -> dict[str, Any]:
    from langchain_core.tools import BaseTool

    files = (tool_path.name, test_path.name)
    result: dict[str, Any] = {"errors": [], "tests": [], "tool": None}
    sys.path.insert(0, str(tool_path.parent))
    try:
        module = _load(tool_path, tool_path.stem)
    except BaseException as exc:
        result["errors"].append(
            tr("Nie da się wczytać {name}: {short_trace}").format(
                name=tool_path.name, short_trace=_short_trace(exc, files)
            )
        )
        return result
    tools = {v.name: v for v in vars(module).values() if isinstance(v, BaseTool)}
    if tool_name not in tools:
        found = ", ".join(sorted(tools)) or tr("żadnego")
        result["errors"].append(
            tr(
                "W {name} nie ma narzędzia @tool o nazwie {tool_name!r} (jest: "
                "{found}). Funkcja z dekoratorem @tool musi nazywać się "
                "{tool_name}."
            ).format(name=tool_path.name, tool_name=tool_name, found=found)
        )
        return result
    entry = tools[tool_name]
    if not (entry.description or "").strip():
        result["errors"].append(
            tr("Narzędzie {tool_name} nie ma opisu (docstring).").format(tool_name=tool_name)
        )
    result["tool"] = {
        "description": entry.description,
        "args": entry.args,
        "required": _required(entry),
        "risky": bool((entry.metadata or {}).get("diy_risky")),
    }
    try:
        tests_module = _load(test_path, test_path.stem)
    except BaseException as exc:
        result["errors"].append(
            tr("Nie da się wczytać {name}: {short_trace}").format(
                name=test_path.name, short_trace=_short_trace(exc, files)
            )
        )
        return result
    tests = [
        (n, f)
        for n, f in vars(tests_module).items()
        if n.startswith("test_") and inspect.isfunction(f) and f.__module__ == test_path.stem
    ]
    if not tests:
        result["errors"].append(
            tr("W {name} nie ma żadnej funkcji test_*.").format(name=test_path.name)
        )
    for test_name, func in tests:
        if inspect.signature(func).parameters:
            result["errors"].append(
                tr("Test {test_name} ma parametry; testy muszą być bez nich.").format(
                    test_name=test_name
                )
            )
            continue
        try:
            func()
        except BaseException as exc:
            result["tests"].append({"name": test_name, "ok": False})
            result["errors"].append(
                tr("Test {test_name} nie przeszedł: {short_trace}").format(
                    test_name=test_name, short_trace=_short_trace(exc, files)
                )
            )
        else:
            result["tests"].append({"name": test_name, "ok": True})
    return result


def main(argv: list[str]) -> int:
    tool_path, test_path, name = Path(argv[0]), Path(argv[1]), argv[2]
    # Wyjście print() z kodu narzędzia nie może zepsuć raportu w ostatniej linii.
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        result = check(tool_path, test_path, name)
    result["stdout"] = buffer.getvalue()[-2000:]
    sys.stdout.write(MARKER + json.dumps(result, ensure_ascii=True, default=str) + "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover - uruchamiane w osobnym procesie
    raise SystemExit(main(sys.argv[1:]))
