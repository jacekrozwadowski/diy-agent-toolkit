"""Przepływy (automatyzacje): pliki YAML i funkcje Pythona z ``@flow`` (F-50..F-58).

Przykład ``.diy/flows/raport.yaml``::

    name: raport
    description: Podsumowanie plików z katalogu
    inputs:
      katalog: {type: string, default: dane, description: Katalog z plikami}
      limit: {type: integer, default: 5}
    approve: [write_file]            # zgody dla kroków bez człowieka (F-55)
    steps:
      - id: pliki
        tool: lista_plikow           # narzędzie z rejestru, bez modelu
        with: {katalog: "${{ inputs.katalog }}"}
      - id: podsumuj
        agent: default               # zadanie dla agenta
        prompt: "Podsumuj pliki: ${{ steps.pliki.output }}"
        when: "${{ len(steps.pliki.output) > 0 }}"
        retry: 2
      - id: zapisz
        python: skrypty/zapisz.py:zapisz   # funkcja użytkownika
        with: {tekst: "${{ steps.podsumuj.output }}"}
        on_error: continue
    output: "${{ steps.podsumuj.output }}"

Moduł nie zależy od interfejsu: z tego samego API korzysta ``diy run``, ``diy flow``,
a w etapie 3c serwer MCP (``Flow.input_schema()`` to schemat argumentów narzędzia MCP).
"""

from __future__ import annotations

import ast
import importlib.util
import inspect
import json
import re
import sys
import typing
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from diy_agent_toolkit.core import expr
from diy_agent_toolkit.core.errors import ConfigError
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.registry import Registry

FLOWS_DIR = "flows"
FLOW_SUFFIXES = (".yaml", ".yml")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
STEP_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")

STEP_KINDS = ("tool", "agent", "python")
ON_ERROR_MODES = ("fail", "continue")
FORMATS = ("text", "json")
DEFAULT_RETRY_DELAY = 2.0

# Nazwy dostępne w wyrażeniach. Polskie odpowiedniki działają tak samo.
CTX_INPUTS = ("inputs", "wejscie")
CTX_STEPS = ("steps", "kroki")
RESULT_KEYS = ("output", "wynik", "status", "error", "attempts")
LOOP_NAMES = ("item", "index", "element")
ERROR_NAME = "error"

_FLOW_KEYS = {
    "name",
    "description",
    "inputs",
    "steps",
    "output",
    "approve",
    "on_error",
    "profile",
    "model",
    "version",
    "mcp",
}
_STEP_KEYS = {
    "id",
    "name",
    "description",
    *STEP_KINDS,
    "with",
    "prompt",
    "when",
    "for_each",
    "retry",
    "on_error",
    "approve",
    "read_only",
    "format",
    "tools",
    "skills",
    "profile",
    "model",
}

# --- parametry wejściowe (F-54) ---

INPUT_TYPES: dict[str, str] = {
    "string": "string",
    "str": "string",
    "text": "string",
    "tekst": "string",
    "path": "string",
    "integer": "integer",
    "int": "integer",
    "number": "number",
    "float": "number",
    "liczba": "number",
    "boolean": "boolean",
    "bool": "boolean",
    "array": "array",
    "list": "array",
    "lista": "array",
    "object": "object",
    "dict": "object",
    "obiekt": "object",
}
_PY_TYPES = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
    Path: "string",
}
_TRUE = ("1", "true", "t", "tak", "y", "yes", "on")
_FALSE = ("0", "false", "f", "nie", "n", "no", "off")


class _NoDefault:
    def __repr__(self) -> str:
        return tr("<brak>")


NO_DEFAULT: Any = _NoDefault()


@dataclass(frozen=True)
class InputSpec:
    """Parametr wejściowy przepływu: typ, opis, wartość domyślna, dozwolone wartości."""

    name: str
    type: str = "string"
    description: str = ""
    default: Any = NO_DEFAULT
    enum: tuple[Any, ...] | None = None

    @property
    def required(self) -> bool:
        return self.default is NO_DEFAULT

    def schema(self) -> dict[str, Any]:
        data: dict[str, Any] = {"type": self.type}
        if self.description:
            data["description"] = self.description
        if not self.required:
            data["default"] = self.default
        if self.enum is not None:
            data["enum"] = list(self.enum)
        return data

    def coerce(self, value: Any) -> Any:
        """Zamienia wartość (także tekst z ``--input klucz=wartość``) na typ parametru."""
        kind = self.type
        try:
            if kind == "string":
                if isinstance(value, (dict, list)):
                    raise ValueError(tr("oczekiwano tekstu"))
                result: Any = "" if value is None else str(value)
            elif kind == "boolean":
                if isinstance(value, bool):
                    result = value
                elif str(value).strip().lower() in _TRUE:
                    result = True
                elif str(value).strip().lower() in _FALSE:
                    result = False
                else:
                    raise ValueError(tr("oczekiwano tak/nie (true/false)"))
            elif kind == "integer":
                if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
                    raise ValueError(tr("oczekiwano liczby całkowitej"))
                result = int(str(value).strip()) if isinstance(value, str) else int(value)
            elif kind == "number":
                if isinstance(value, bool):
                    raise ValueError(tr("oczekiwano liczby"))
                text = str(value).strip().replace(",", ".") if isinstance(value, str) else value
                result = float(text)
            elif kind in ("array", "object"):
                if isinstance(value, str):
                    text = value.strip()
                    if kind == "array" and not text.startswith("["):
                        value = [v.strip() for v in text.split(",") if v.strip()]
                    else:
                        value = json.loads(text)
                wanted = list if kind == "array" else dict
                if not isinstance(value, wanted):
                    raise ValueError("oczekiwano " + ("listy" if kind == "array" else "obiektu"))
                result = value
            else:  # pragma: no cover - typ sprawdzany przy wczytaniu
                result = value
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                tr("Parametr {name!r}: zła wartość {value!r} dla typu {kind} ({exc}).").format(
                    name=self.name, value=value, kind=kind, exc=exc
                ),
                hint=tr("Przykład: --input {name}={example}").format(
                    name=self.name, example=_example(kind)
                ),
            ) from None
        if self.enum is not None and result not in self.enum:
            allowed = ", ".join(str(v) for v in self.enum)
            raise ConfigError(
                tr("Parametr {name!r}: {result!r} spoza listy: {allowed}.").format(
                    name=self.name, result=result, allowed=allowed
                )
            )
        return result


def _example(kind: str) -> str:
    return {
        "string": "tekst",
        "integer": "10",
        "number": "2.5",
        "boolean": "tak",
        "array": '"[1, 2]"',
        "object": '"{\\"a\\": 1}"',
    }.get(kind, tr("wartość"))


def input_from_yaml(name: str, data: Any, where: str) -> InputSpec:
    if not STEP_ID_RE.match(name):
        raise ConfigError(
            tr("{where}: zła nazwa parametru {name!r} (litery, cyfry, _ i -).").format(
                where=where, name=name
            )
        )
    if isinstance(data, str):
        data = {"type": data}
    elif data is None:
        data = {}
    elif not isinstance(data, Mapping):
        # Skrót: ``limit: 10`` to parametr z wartością domyślną; typ z wartości.
        data = {"type": _PY_TYPES.get(type(data), "string"), "default": data}
    unknown = set(data) - {"type", "description", "default", "enum", "opis"}
    if unknown:
        raise ConfigError(
            tr("{where}: parametr {name!r} ma nieznane pola {x}.").format(
                where=where, name=name, x=", ".join(sorted(unknown))
            ),
            hint=tr("Dozwolone: type, description, default, enum."),
        )
    raw_type = str(data.get("type", "string")).lower()
    if raw_type not in INPUT_TYPES:
        raise ConfigError(
            tr("{where}: parametr {name!r} ma nieznany typ {raw_type!r}.").format(
                where=where, name=name, raw_type=raw_type
            ),
            hint=tr("Typy: string, integer, number, boolean, array, object."),
        )
    enum = data.get("enum")
    if enum is not None and not isinstance(enum, list):
        raise ConfigError(
            tr("{where}: enum parametru {name!r} musi być listą.").format(where=where, name=name)
        )
    spec = InputSpec(
        name=name,
        type=INPUT_TYPES[raw_type],
        description=str(data.get("description") or data.get("opis") or "").strip(),
        enum=tuple(enum) if enum is not None else None,
    )
    if "default" in data:
        default = data["default"]
        spec = InputSpec(
            name=spec.name,
            type=spec.type,
            description=spec.description,
            enum=spec.enum,
            default=None if default is None else spec.coerce(default),
        )
    return spec


# --- kroki ---


@dataclass(frozen=True)
class Retry:
    retries: int = 0
    delay: float = DEFAULT_RETRY_DELAY


@dataclass(frozen=True)
class Step:
    """Krok przepływu YAML."""

    id: str
    kind: str
    target: str
    with_: Mapping[str, Any] = field(default_factory=dict)
    prompt: str | None = None
    description: str = ""
    when: Any = None
    for_each: Any = None
    retry: Retry = Retry()
    on_error: str = "fail"
    handlers: tuple[Step, ...] = ()
    approve: tuple[str, ...] = ()
    read_only: bool = False
    format: str = "text"
    tools: tuple[str, ...] | None = None
    skills: tuple[str, ...] | None = None
    profile: str | None = None
    model: str | None = None
    # Funkcja kroku ``ctx.step`` w przepływie ``@flow`` (nie z pliku YAML).
    func: Callable[..., Any] | None = field(default=None, compare=False, repr=False)

    def label(self) -> str:
        return f"{self.id} ({self.kind} {self.target})"


def _str_tuple(value: Any, where: str, key: str) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(
            tr("{where}: pole {key} musi być listą nazw, np. {key}: [nazwa].").format(
                where=where, key=key
            )
        )
    return tuple(value)


def _retry(value: Any, where: str) -> Retry:
    if value is None or value is False:
        return Retry()
    if isinstance(value, bool) or not isinstance(value, (int, Mapping)):
        raise ConfigError(
            tr("{where}: retry musi być liczbą ponowień albo {{times: 3, delay: 5}}.").format(
                where=where
            ),
        )
    if isinstance(value, int):
        times, delay = value, DEFAULT_RETRY_DELAY
    else:
        unknown = set(value) - {"times", "delay"}
        if unknown:
            raise ConfigError(
                tr("{where}: retry ma nieznane pola {x}.").format(
                    where=where, x=", ".join(sorted(unknown))
                )
            )
        times = value.get("times", 1)
        delay = value.get("delay", DEFAULT_RETRY_DELAY)
    if not isinstance(times, int) or isinstance(times, bool) or not 0 <= times <= 20:
        raise ConfigError(
            tr("{where}: liczba ponowień (retry) musi być od 0 do 20.").format(where=where)
        )
    if not isinstance(delay, (int, float)) or isinstance(delay, bool) or delay < 0:
        raise ConfigError(
            tr("{where}: retry.delay musi być liczbą sekund ≥ 0.").format(where=where)
        )
    return Retry(retries=times, delay=float(delay))


def step_from_yaml(data: Any, index: int, where: str, *, handler: bool = False) -> Step:
    label = (
        tr("{where}, krok {x}").format(where=where, x=index + 1)
        if not handler
        else f"{where}, on_error"
    )
    if not isinstance(data, Mapping):
        raise ConfigError(
            tr("{label}: krok musi być słownikiem (id, tool/agent/python, with...).").format(
                label=label
            )
        )
    unknown = set(data) - _STEP_KEYS
    if unknown:
        raise ConfigError(
            tr("{label}: nieznane pola {x}.").format(label=label, x=", ".join(sorted(unknown))),
            hint=tr("Pola kroku: ") + ", ".join(sorted(_STEP_KEYS)) + ".",
        )
    kinds = [k for k in STEP_KINDS if k in data]
    if len(kinds) != 1:
        raise ConfigError(
            tr("{label}: krok musi mieć dokładnie jedno z pól: tool, agent albo python.").format(
                label=label
            ),
            hint=tr("Np. tool: nazwa_narzedzia, agent: default albo python: plik.py:funkcja."),
        )
    kind = kinds[0]
    target = data[kind]
    if kind == "agent" and target in (None, True):
        target = "default"
    if not isinstance(target, str) or not target.strip():
        raise ConfigError(tr("{label}: pole {kind} musi być nazwą.").format(label=label, kind=kind))
    target = target.strip()
    step_id = str(data.get("id") or data.get("name") or "").strip()
    if not step_id:
        step_id = re.sub(r"\W", "_", target.split(":")[-1]) if not handler else "on_error"
    if not STEP_ID_RE.match(step_id):
        raise ConfigError(
            tr("{label}: zły identyfikator kroku {step_id!r} (litery, cyfry, _ i -).").format(
                label=label, step_id=step_id
            )
        )
    with_ = data.get("with") or {}
    if not isinstance(with_, Mapping):
        raise ConfigError(
            tr("{label}: pole with musi być słownikiem argumentów.").format(label=label)
        )
    prompt = data.get("prompt")
    if kind == "agent":
        if not isinstance(prompt, str) or not prompt.strip():
            raise ConfigError(
                tr("{label}: krok agent wymaga pola prompt (treść zadania).").format(label=label)
            )
    elif prompt is not None:
        raise ConfigError(
            tr("{label}: pole prompt jest tylko dla kroków agent.").format(label=label)
        )
    if kind != "agent":
        for key in ("tools", "skills", "read_only", "profile", "model"):
            if key in data:
                raise ConfigError(
                    tr("{label}: pole {key} jest tylko dla kroków agent.").format(
                        label=label, key=key
                    )
                )
    if kind == "python" and ":" not in target:
        raise ConfigError(
            tr("{label}: python musi mieć postać plik.py:funkcja albo modul:funkcja.").format(
                label=label
            ),
        )
    fmt = str(data.get("format", "text"))
    if fmt not in FORMATS:
        raise ConfigError(tr("{label}: format musi być text albo json.").format(label=label))
    on_error_raw = data.get("on_error", "fail")
    handlers: tuple[Step, ...] = ()
    on_error = "fail"
    if handler and "on_error" in data:
        raise ConfigError(
            tr("{label}: krok obsługi błędu nie może mieć własnego on_error.").format(label=label)
        )
    if isinstance(on_error_raw, str):
        if on_error_raw not in ON_ERROR_MODES:
            raise ConfigError(
                tr(
                    "{label}: on_error musi być fail, continue albo krokiem (lub listą kroków)."
                ).format(label=label)
            )
        on_error = on_error_raw
    else:
        handlers = _handlers(on_error_raw, label)
    for key in ("read_only",):
        if key in data and not isinstance(data[key], bool):
            raise ConfigError(
                tr("{label}: pole {key} musi być true albo false.").format(label=label, key=key)
            )
    return Step(
        id=step_id,
        kind=kind,
        target=target,
        with_=dict(with_),
        prompt=prompt.strip() if isinstance(prompt, str) else None,
        description=str(data.get("description") or "").strip(),
        when=data.get("when"),
        for_each=data.get("for_each"),
        retry=_retry(data.get("retry"), label),
        on_error=on_error,
        handlers=handlers,
        approve=_str_tuple(data["approve"], label, "approve") if "approve" in data else (),
        read_only=bool(data.get("read_only", False)),
        format=fmt,
        tools=_str_tuple(data["tools"], label, "tools") if "tools" in data else None,
        skills=_str_tuple(data["skills"], label, "skills") if "skills" in data else None,
        profile=_opt_str(data.get("profile"), label, "profile"),
        model=_opt_str(data.get("model"), label, "model"),
    )


def _handlers(value: Any, label: str) -> tuple[Step, ...]:
    items = value if isinstance(value, list) else [value]
    return tuple(step_from_yaml(item, i, label, handler=True) for i, item in enumerate(items))


def _opt_str(value: Any, where: str, key: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(tr("{where}: pole {key} musi być tekstem.").format(where=where, key=key))
    return value.strip() or None


# --- przepływ ---

FlowFunc = Callable[..., Any]


@dataclass(frozen=True)
class Flow:
    """Przepływ gotowy do uruchomienia: z pliku YAML albo z funkcji ``@flow``."""

    name: str
    path: Path
    description: str = ""
    inputs: Mapping[str, InputSpec] = field(default_factory=dict)
    steps: tuple[Step, ...] = ()
    output: Any = None
    approve: tuple[str, ...] = ()
    handlers: tuple[Step, ...] = ()
    profile: str | None = None
    model: str | None = None
    # Przepływ w Pythonie (F-52): funkcja z ``@flow``.
    func: FlowFunc | None = None
    scope: str = "plik"
    # Czy serwer ``diy mcp`` wystawia przepływ jako narzędzie (F-61). ``mcp: false`` ukrywa.
    mcp: bool = True

    @property
    def kind(self) -> str:
        return "python" if self.func is not None else "yaml"

    @property
    def base_dir(self) -> Path:
        return self.path.parent

    def input_schema(self) -> dict[str, Any]:
        """Schemat JSON parametrów wejściowych (``--input``, serwer MCP w etapie 3c)."""
        return {
            "type": "object",
            "properties": {name: spec.schema() for name, spec in self.inputs.items()},
            "required": [name for name, spec in self.inputs.items() if spec.required],
            "additionalProperties": False,
        }

    def prepare_inputs(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """Sprawdza i uzupełnia wejście: typy, wartości domyślne, brakujące parametry."""
        unknown = set(values) - set(self.inputs)
        if unknown:
            known = ", ".join(self.inputs) or tr("(przepływ nie ma parametrów)")
            raise ConfigError(
                tr("Przepływ {name}: nieznane parametry {x}.").format(
                    name=self.name, x=", ".join(sorted(unknown))
                ),
                hint=tr("Parametry: {known}.").format(known=known),
            )
        result: dict[str, Any] = {}
        missing = []
        for name, spec in self.inputs.items():
            if name in values:
                result[name] = spec.coerce(values[name])
            elif spec.required:
                missing.append(name)
            else:
                result[name] = spec.default
        if missing:
            example = " ".join(f"--input {m}=..." for m in missing)
            raise ConfigError(
                tr("Przepływ {name}: brak wymaganych parametrów: {x}.").format(
                    name=self.name, x=", ".join(missing)
                ),
                hint=tr("Podaj je, np. {example}").format(example=example),
            )
        return result


def _opt_bool(value: Any, where: str, key: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(
            tr("Przepływ {where}: {key} musi być true albo false.").format(where=where, key=key)
        )
    return value


def _read_yaml(path: Path) -> Any:
    import yaml  # type: ignore[import-untyped]

    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ConfigError(
            tr("Nie da się odczytać przepływu {path}: {strerror}.").format(
                path=path, strerror=exc.strerror
            )
        ) from None
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = (
            tr(" (linia {x}, kolumna {x2})").format(x=mark.line + 1, x2=mark.column + 1)
            if mark
            else ""
        )
        problem = getattr(exc, "problem", None) or str(exc)
        raise ConfigError(
            tr("Błąd składni YAML w {path}{where}: {problem}.").format(
                path=path, where=where, problem=problem
            )
        ) from None


def flow_name_from_path(path: Path) -> str:
    return re.sub(r"[^a-z0-9_-]", "-", path.stem.lower()).strip("-") or "przeplyw"


def flow_from_yaml(data: Any, path: Path, scope: str = "plik") -> Flow:
    where = str(path)
    if not isinstance(data, Mapping):
        raise ConfigError(
            tr("Przepływ {where}: plik musi zawierać słownik (name, inputs, steps).").format(
                where=where
            )
        )
    unknown = set(data) - _FLOW_KEYS
    if unknown:
        raise ConfigError(
            tr("Przepływ {where}: nieznane pola {x}.").format(
                where=where, x=", ".join(sorted(unknown))
            ),
            hint=tr("Pola przepływu: ") + ", ".join(sorted(_FLOW_KEYS)) + ".",
        )
    name = str(data.get("name") or flow_name_from_path(path)).strip()
    if not NAME_RE.match(name):
        raise ConfigError(
            tr("Przepływ {where}: zła nazwa {name!r}.").format(where=where, name=name),
            hint=tr("Małe litery, cyfry, - i _, np. raport-tygodniowy."),
        )
    raw_inputs = data.get("inputs") or {}
    if not isinstance(raw_inputs, Mapping):
        raise ConfigError(
            tr("Przepływ {where}: inputs musi być słownikiem parametrów.").format(where=where)
        )
    inputs = {str(k): input_from_yaml(str(k), v, where) for k, v in raw_inputs.items()}
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ConfigError(
            tr("Przepływ {where}: brak kroków (steps: lista kroków).").format(where=where)
        )
    steps = tuple(step_from_yaml(s, i, where) for i, s in enumerate(raw_steps))
    seen: set[str] = set()
    for step in steps:
        if step.id in seen:
            raise ConfigError(
                tr("Przepływ {where}: identyfikator kroku {id!r} powtarza się.").format(
                    where=where, id=step.id
                ),
                hint=tr("Nadaj krokom różne id."),
            )
        seen.add(step.id)
    handlers = (
        _handlers(data["on_error"], tr("Przepływ {where}").format(where=where))
        if data.get("on_error")
        else ()
    )
    return Flow(
        name=name,
        path=path.resolve(),
        description=str(data.get("description") or "").strip(),
        inputs=inputs,
        steps=steps,
        output=data.get("output"),
        approve=_str_tuple(data["approve"], where, "approve") if "approve" in data else (),
        handlers=handlers,
        profile=_opt_str(data.get("profile"), where, "profile"),
        model=_opt_str(data.get("model"), where, "model"),
        scope=scope,
        mcp=_opt_bool(data.get("mcp", True), where, "mcp"),
    )


# --- przepływy w Pythonie (F-52) ---

FLOW_ATTR = "__diy_flow__"
CTX_PARAM = "ctx"


@dataclass(frozen=True)
class FlowMeta:
    name: str | None
    description: str | None
    approve: tuple[str, ...]
    mcp: bool = True


def flow(
    func: FlowFunc | None = None,
    *,
    name: str | None = None,
    description: str | None = None,
    approve: Iterable[str] = (),
    mcp: bool = True,
) -> Any:
    """Dekorator przepływu w Pythonie (F-52)::

        from diy_agent_toolkit import flow

        @flow(approve=["write_file"])
        def raport(katalog: str = "dane", limit: int = 5, *, ctx) -> str:
            \"\"\"Podsumowanie plików z katalogu.\"\"\"
            pliki = ctx.tool("lista_plikow", katalog=katalog)
            return ctx.agent(f"Podsumuj: {pliki}")

    Parametry funkcji to parametry wejściowe (typy i wartości domyślne z sygnatury),
    docstring to opis. ``ctx`` daje kroki ``tool``, ``agent`` i ``step`` zapisywane w logu.
    Funkcja pozostaje zwykłą funkcją: można ją wywołać w teście z własnym ``ctx``.
    ``mcp=False`` ukrywa przepływ przed serwerem ``diy mcp`` (F-61).
    """

    def mark(target: FlowFunc) -> FlowFunc:
        setattr(target, FLOW_ATTR, FlowMeta(name, description, tuple(approve), mcp))
        return target

    if func is not None:
        return mark(func)
    return mark


def _annotation_info(annotation: Any) -> tuple[str, str]:
    """Typ JSON i opis z adnotacji (``Annotated[int, "opis"]``)."""
    description = ""
    if typing.get_origin(annotation) is typing.Annotated:
        base, *extra = typing.get_args(annotation)
        description = next((str(e) for e in extra if isinstance(e, str)), "")
        annotation = base
    origin = typing.get_origin(annotation) or annotation
    if origin in (typing.Union, getattr(__import__("types"), "UnionType", None)):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        origin = typing.get_origin(args[0]) or args[0] if args else str
    if typing.get_origin(origin) is typing.Literal:
        return "string", description
    return _PY_TYPES.get(origin, "string"), description


def flow_from_function(func: FlowFunc, path: Path, scope: str = "plik") -> Flow:
    meta: FlowMeta = getattr(func, FLOW_ATTR)
    name = meta.name or func.__name__.replace("_", "-")
    where = f"{path}:{func.__name__}"
    if not NAME_RE.match(name):
        raise ConfigError(
            tr("Przepływ {where}: zła nazwa {name!r}.").format(where=where, name=name)
        )
    try:
        hints = typing.get_type_hints(func, include_extras=True)
    except Exception:
        hints = {}
    inputs: dict[str, InputSpec] = {}
    for param in inspect.signature(func).parameters.values():
        if param.name == CTX_PARAM:
            continue
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            raise ConfigError(
                tr("Przepływ {where}: *args i **kwargs nie są obsługiwane.").format(where=where)
            )
        kind, desc = _annotation_info(hints.get(param.name, str))
        enum = None
        annotation = hints.get(param.name)
        if annotation is not None:
            base = (
                typing.get_args(annotation)[0]
                if typing.get_origin(annotation) is typing.Annotated
                else annotation
            )
            if typing.get_origin(base) is typing.Literal:
                enum = tuple(typing.get_args(base))
        default = NO_DEFAULT if param.default is param.empty else param.default
        inputs[param.name] = InputSpec(
            name=param.name, type=kind, description=desc, default=default, enum=enum
        )
    doc = inspect.getdoc(func) or ""
    description = meta.description or (doc.strip().splitlines()[0] if doc.strip() else "")
    return Flow(
        name=name,
        path=path.resolve(),
        description=description,
        inputs=inputs,
        approve=meta.approve,
        func=func,
        scope=scope,
        mcp=meta.mcp,
    )


def load_python_module(path: Path, module_name: str) -> Any:
    """Importuje plik Pythona użytkownika (krok ``python`` albo plik z ``@flow``)."""
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ConfigError(tr("Nie da się wczytać {path}.").format(path=path))
    module = importlib.util.module_from_spec(spec)
    folder = str(path.parent)
    added = folder not in sys.path
    if added:
        sys.path.insert(0, folder)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException as exc:
        sys.modules.pop(module_name, None)
        if isinstance(exc, (KeyboardInterrupt, ConfigError)):
            raise
        raise ConfigError(
            tr("Błąd w pliku {path}: {name}: {exc}").format(
                path=path, name=type(exc).__name__, exc=exc
            )
        ) from exc
    finally:
        if added and folder in sys.path:
            sys.path.remove(folder)
    return module


def _module_name(path: Path) -> str:
    safe = re.sub(r"\W", "_", str(path.resolve()))
    return f"diy_user_flows.{safe}"


def python_flows(path: Path, scope: str = "plik") -> list[Flow]:
    module = load_python_module(path, _module_name(path))
    found = [
        flow_from_function(value, path, scope)
        for attr, value in vars(module).items()
        if callable(value)
        and hasattr(value, FLOW_ATTR)
        and not attr.startswith("_")
        and getattr(value, "__module__", None) == module.__name__
    ]
    return found


def load_flow(path: Path, name: str | None = None, scope: str = "plik") -> Flow:
    """Wczytuje przepływ z pliku YAML albo Pythona (``name`` wybiera funkcję w pliku .py)."""
    path = path.expanduser()
    if not path.is_file():
        raise ConfigError(tr("Nie ma pliku przepływu {path}.").format(path=path))
    if path.suffix.lower() == ".py":
        found = python_flows(path, scope)
        if not found:
            raise ConfigError(
                tr("W {path} nie ma przepływu (funkcji z dekoratorem @flow).").format(path=path),
                hint=tr("from diy_agent_toolkit import flow, a nad funkcją @flow."),
            )
        if name is not None:
            for item in found:
                if item.name == name:
                    return item
            raise ConfigError(
                tr("W {path} nie ma przepływu {name!r}. Są: {x}.").format(
                    path=path, name=name, x=", ".join(f.name for f in found)
                )
            )
        if len(found) > 1:
            raise ConfigError(
                tr("W {path} jest kilka przepływów: {x}.").format(
                    path=path, x=", ".join(f.name for f in found)
                ),
                hint=tr("Wybierz jeden: plik.py:nazwa."),
            )
        return found[0]
    if path.suffix.lower() not in FLOW_SUFFIXES:
        raise ConfigError(
            tr("Przepływ {path}: oczekiwano pliku .yaml, .yml albo .py.").format(path=path)
        )
    return flow_from_yaml(_read_yaml(path), path, scope)


def looks_like_flow_file(value: str) -> bool:
    """Czy argument ``diy run`` to plik przepływu (``.yaml``, ``.yml``, ``.py[:nazwa]``)."""
    path, _ = split_ref(value)
    return path.suffix.lower() in (*FLOW_SUFFIXES, ".py")


def split_ref(value: str) -> tuple[Path, str | None]:
    """``plik.py:nazwa`` → (ścieżka, nazwa). Na Windows nie myli ``C:\\`` z nazwą."""
    head, sep, tail = value.rpartition(":")
    if sep and head and Path(head).suffix.lower() == ".py" and "\\" not in tail and "/" not in tail:
        return Path(head), tail
    return Path(value), None


# --- katalogi przepływów ---


@dataclass(frozen=True)
class FlowRef:
    """Przepływ znaleziony w ``.diy/flows`` (do listy, ``diy flow run`` i serwera MCP)."""

    name: str
    path: Path
    scope: str
    description: str = ""
    error: str | None = None

    def load(self) -> Flow:
        return load_flow(self.path, self.name if self.path.suffix == ".py" else None, self.scope)


def flow_dirs(workspace: Path | None) -> list[tuple[str, Path]]:
    from diy_agent_toolkit.core.registry import scope_dirs

    return scope_dirs(workspace, FLOWS_DIR)


def discover_flows(workspace: Path | None, *, trusted: bool | None = None) -> dict[str, FlowRef]:
    """Przepływy z ``~/.diy/flows`` i ``<workspace>/.diy/flows`` (projekt wygrywa).

    Przepływy projektu mogą uruchamiać jego kod (kroki ``python``, pliki ``@flow``),
    więc są widoczne tylko w zaufanym katalogu (N-23).
    """
    from diy_agent_toolkit.core import plugins
    from diy_agent_toolkit.core.registry import PROJECT, is_trusted

    # Przepływy pluginów (F-29) przed katalogiem tego samego zakresu (katalog wygrywa).
    dirs: list[tuple[str, str, Path]] = []
    by_scope: dict[str, list[tuple[str, str, Path]]] = {}
    for plugin in plugins.installed(workspace).plugins:
        if plugin.flow_dir is not None:
            by_scope.setdefault(plugin.scope, []).append(
                (plugin.scope, plugin.label, plugin.flow_dir)
            )
    for scope, directory in flow_dirs(workspace):
        dirs.extend(by_scope.get(scope, []))
        dirs.append((scope, scope, directory))

    found: dict[str, FlowRef] = {}
    for where, scope, directory in dirs:
        if not directory.is_dir():
            continue
        if where == PROJECT and workspace is not None:
            ok = is_trusted(workspace) if trusted is None else trusted
            if not ok:
                continue
        for path in sorted(directory.iterdir()):
            if not path.is_file() or path.name.startswith(("_", ".", "test_")):
                continue
            suffix = path.suffix.lower()
            if suffix in FLOW_SUFFIXES:
                try:
                    item = load_flow(path, scope=scope)
                    ref = FlowRef(item.name, path, scope, item.description)
                except ConfigError as exc:
                    ref = FlowRef(flow_name_from_path(path), path, scope, error=exc.message)
                found[ref.name] = ref
            elif suffix == ".py":
                try:
                    for item in python_flows(path, scope):
                        found[item.name] = FlowRef(item.name, path, scope, item.description)
                except ConfigError as exc:
                    name = flow_name_from_path(path)
                    found[name] = FlowRef(name, path, scope, error=exc.message)
    return found


def find_flow(ref: str, workspace: Path | None) -> Flow:
    """Przepływ po ścieżce do pliku (``raport.yaml``, ``flows.py:raport``) albo po nazwie."""
    path, name = split_ref(ref)
    candidate = path if path.is_absolute() or workspace is None else workspace / path
    if candidate.is_file() or path.suffix.lower() in (*FLOW_SUFFIXES, ".py"):
        if not candidate.is_file() and path.is_file():
            candidate = path
        return load_flow(candidate, name)
    flows = discover_flows(workspace)
    if ref in flows:
        item = flows[ref]
        if item.error:
            raise ConfigError(item.error)
        return item.load()
    known = ", ".join(sorted(flows)) or tr("(brak)")
    raise ConfigError(
        tr("Nie ma przepływu {ref!r}. Przepływy w .diy/flows: {known}.").format(
            ref=ref, known=known
        ),
        hint=tr("Podaj ścieżkę do pliku .yaml albo utwórz przepływ: diy new flow <nazwa>."),
    )


# --- sprawdzanie bez uruchamiania (F-58) ---


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _check_refs(
    report: Report,
    where: str,
    value: Any,
    flow: Flow,
    available: set[str],
    *,
    loop: bool = False,
    error: bool = False,
    bare: bool = False,
) -> None:
    sources = expr.expressions(value)
    if bare and isinstance(value, str) and not expr.EXPR_RE.search(value):
        # ``when: inputs.limit > 3`` bez ${{ }} to też wyrażenie.
        sources = [value]
    for source in sources:
        try:
            refs = expr.references(source)
        except expr.ExprError as exc:
            report.errors.append(f"{where}: {exc.message}")
            continue
        for ref in refs:
            head = ref[0]
            if head in CTX_INPUTS:
                if len(ref) > 1 and ref[1] not in flow.inputs:
                    report.errors.append(
                        tr("{where}: nie ma parametru {ref!r} (${{{{ {source} }}}}).").format(
                            where=where, ref=ref[1], source=source
                        )
                    )
            elif head in CTX_STEPS:
                if len(ref) > 1 and ref[1] not in available:
                    report.errors.append(
                        tr(
                            "{where}: odwołanie do kroku {ref!r}, który nie wykonał się "
                            "wcześniej (${{{{ {source} }}}})."
                        ).format(where=where, ref=ref[1], source=source)
                    )
                elif len(ref) > 2 and ref[2] not in RESULT_KEYS:
                    report.errors.append(
                        tr(
                            "{where}: krok {ref!r} nie ma pola {ref2!r}; użyj output (${{{{ "
                            "{source} }}}})."
                        ).format(where=where, ref=ref[1], ref2=ref[2], source=source)
                    )
            elif head in LOOP_NAMES:
                if not loop:
                    report.errors.append(
                        tr("{where}: {head!r} działa tylko w krokach z for_each.").format(
                            where=where, head=head
                        )
                    )
            elif head == ERROR_NAME:
                if not error:
                    report.errors.append(
                        tr("{where}: 'error' działa tylko w krokach on_error.").format(where=where)
                    )
            elif head == "env":
                continue
            else:
                report.errors.append(
                    tr(
                        "{where}: nieznana nazwa {head!r} w ${{{{ {source} }}}}; dostępne: "
                        "inputs, steps, item, index, error."
                    ).format(where=where, head=head, source=source)
                )


def _check_python_ref(report: Report, where: str, target: str, base_dir: Path) -> None:
    module_ref, _, func_name = target.rpartition(":")
    if module_ref.endswith(".py"):
        path = Path(module_ref)
        if not path.is_absolute():
            path = base_dir / path
        if not path.is_file():
            report.errors.append(tr("{where}: nie ma pliku {path}.").format(where=where, path=path))
            return
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        except SyntaxError as exc:
            report.errors.append(
                tr("{where}: błąd składni w {path}, linia {lineno}.").format(
                    where=where, path=path, lineno=exc.lineno
                )
            )
            return
        names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)}
        if func_name not in names:
            report.errors.append(
                tr("{where}: w {path} nie ma funkcji {func_name!r}.").format(
                    where=where, path=path, func_name=func_name
                )
            )
    elif importlib.util.find_spec(module_ref.split(".")[0]) is None:
        report.errors.append(
            tr("{where}: nie ma modułu {module_ref!r}.").format(where=where, module_ref=module_ref)
        )


def _check_tool_args(report: Report, where: str, step: Step, registry: Registry) -> None:
    entry = registry.tools[step.target]
    schema = entry.args_schema()
    props = schema.get("properties", {}) or {}
    required = schema.get("required", []) or []
    extra = set(step.with_) - set(props)
    if extra:
        report.errors.append(
            tr("{where}: narzędzie {target} nie ma argumentów {x} (ma: {x2}).").format(
                where=where,
                target=step.target,
                x=", ".join(sorted(extra)),
                x2=", ".join(props) or tr("brak"),
            )
        )
    missing = [r for r in required if r not in step.with_]
    if missing:
        report.errors.append(
            tr("{where}: brak wymaganych argumentów narzędzia {target}: {x}.").format(
                where=where, target=step.target, x=", ".join(missing)
            )
        )


def _approved(name: str, patterns: Iterable[str]) -> bool:
    import fnmatch

    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


def _check_step(
    report: Report,
    flow: Flow,
    step: Step,
    registry: Registry | None,
    available: set[str],
    *,
    handler: bool = False,
) -> None:
    where = tr("krok {id}").format(id=step.id)
    loop = step.for_each is not None
    _check_refs(
        report, f"{where}.with", dict(step.with_), flow, available, loop=loop, error=handler
    )
    if step.prompt:
        _check_refs(
            report, f"{where}.prompt", step.prompt, flow, available, loop=loop, error=handler
        )
    if step.when is not None:
        _check_refs(
            report, f"{where}.when", step.when, flow, available, loop=loop, error=handler, bare=True
        )
    if step.for_each is not None:
        _check_refs(report, f"{where}.for_each", step.for_each, flow, available, error=handler)
    if step.kind == "python":
        _check_python_ref(report, where, step.target, flow.base_dir)
    if registry is None:
        return
    if step.kind == "tool":
        if step.target not in registry.tools:
            known = ", ".join(sorted(registry.tools)) or tr("(brak)")
            report.errors.append(
                tr("{where}: nie ma narzędzia {target!r}. Dostępne: {known}.").format(
                    where=where, target=step.target, known=known
                )
            )
        else:
            _check_tool_args(report, where, step, registry)
            entry = registry.tools[step.target]
            if entry.risky and not _approved(step.target, (*flow.approve, *step.approve)):
                report.errors.append(
                    tr("{where}: narzędzie {target} wymaga zgody, a przepływ jej nie daje.").format(
                        where=where, target=step.target
                    ),
                )
    elif step.kind == "agent":
        from diy_agent_toolkit.core.builder import resolve

        try:
            resolved = resolve(registry, step.target)
            if step.tools is not None:
                registry.select_tools(step.tools)
            if step.skills is not None:
                registry.select_skills(step.skills)
        except ConfigError as exc:
            report.errors.append(f"{where}: {exc.message}")
        else:
            patterns = (*flow.approve, *step.approve)
            tools = list(resolved.approval_tools())
            if step.read_only or resolved.definition.read_only:
                tools = [t for t in tools if t not in ("write_file", "edit_file")]
            need = [
                t
                for t in tools
                if not _approved(t, patterns)
                and t not in ("delete", "execute", "shell", "run_skill_script")
            ]
            if need:
                report.warnings.append(
                    tr(
                        "{where}: agent przerwie przebieg, gdy zechce użyć {x} (brak zgody "
                        "w approve)."
                    ).format(where=where, x=", ".join(need))
                )


def validate(flow: Flow, registry: Registry | None = None) -> Report:
    """Sprawdza przepływ bez uruchamiania: odwołania, narzędzia, agentów, argumenty."""
    report = Report()
    if flow.func is not None:
        return report
    available: set[str] = set()
    for step in flow.steps:
        _check_step(report, flow, step, registry, available)
        for handler in step.handlers:
            _check_step(report, flow, handler, registry, available | {step.id}, handler=True)
        available.add(step.id)
    for handler in flow.handlers:
        _check_step(report, flow, handler, registry, available, handler=True)
    if flow.output is not None:
        _check_refs(report, "output", flow.output, flow, available)
    return report
