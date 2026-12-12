"""Wyrażenia ``${{ ... }}`` w plikach przepływów (F-50, F-53).

Wyrażenie to mały, bezpieczny podzbiór Pythona: odwołania (``steps.pobierz.output``,
``inputs.limit``, ``item``), indeksy (``steps.lista.output[0]``), porównania, ``and``/``or``/
``not``, ``in``, proste działania i kilka funkcji (``len``, ``str``, ``int``, ``float``,
``bool``, ``lower``, ``upper``, ``join``, ``json``). Nie ma dostępu do atrybutów obiektów
Pythona, importów ani wywołań dowolnych funkcji, więc plik przepływu nie wykona kodu.

Gdy cały tekst to jedno wyrażenie (``"${{ steps.a.output }}"``), wynik zachowuje typ
(lista, słownik, liczba). W tekście z innymi znakami wyniki są wstawiane jako tekst,
a listy i słowniki jako JSON.
"""

from __future__ import annotations

import ast
import json
import operator
import re
from collections.abc import Callable, Mapping
from typing import Any

from diy_agent_toolkit.core.errors import DiyError
from diy_agent_toolkit.i18n import tr

EXPR_RE = re.compile(r"\$\{\{\s*(.*?)\s*\}\}", re.DOTALL)


class ExprError(DiyError):
    """Błąd w wyrażeniu ``${{ ... }}`` (składnia lub brakujące odwołanie)."""

    exit_code = 2


class Missing(ExprError):
    """Odwołanie do czegoś, czego nie ma (np. kroku, który się nie wykonał)."""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _join(value: Any, sep: str = ", ") -> str:
    return sep.join(str(v) for v in value)


FUNCTIONS: dict[str, Callable[..., Any]] = {
    "len": len,
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "lower": lambda s: str(s).lower(),
    "upper": lambda s: str(s).upper(),
    "strip": lambda s: str(s).strip(),
    "join": _join,
    "json": _json,
    "default": lambda value, fallback: fallback if value is None else value,
}

_BINARY: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
_COMPARE: dict[type[ast.cmpop], Callable[[Any, Any], Any]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
    ast.Is: lambda a, b: a is b,
    ast.IsNot: lambda a, b: a is not b,
}
# true/false/null jak w YAML i JSON.
_LITERALS = {"true": True, "false": False, "null": None, "none": None}


def _lookup(container: Any, key: Any, path: str) -> Any:
    if isinstance(container, Mapping):
        if key in container:
            return container[key]
        known = ", ".join(str(k) for k in container) or tr("(brak)")
        raise Missing(
            tr("W wyrażeniu {path!r} nie ma klucza {key!r}. Dostępne: {known}.").format(
                path=path, key=key, known=known
            )
        )
    if isinstance(container, (list, tuple, str)) and isinstance(key, int):
        try:
            return container[key]
        except IndexError:
            raise Missing(
                tr("W wyrażeniu {path!r} indeks {key} jest poza listą.").format(path=path, key=key)
            ) from None
    raise Missing(
        tr("W wyrażeniu {path!r} nie da się wziąć {key!r} z wartości typu {name}.").format(
            path=path, key=key, name=type(container).__name__
        )
    )


class _Evaluator:
    def __init__(self, context: Mapping[str, Any], source: str) -> None:
        self.context = context
        self.source = source

    def fail(self, node: ast.AST) -> ExprError:
        text = ast.unparse(node) if isinstance(node, ast.AST) else str(node)
        return ExprError(
            tr("Niedozwolony element {text!r} w wyrażeniu ${{{{ {source} }}}}.").format(
                text=text, source=self.source
            ),
            hint=tr(
                "Wyrażenia mogą zawierać odwołania (steps.x.output), porównania, "
                "and/or/not i funkcje: "
            )
            + ", ".join(sorted(FUNCTIONS))
            + ".",
        )

    def eval(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return self.eval(node.body)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in self.context:
                return self.context[node.id]
            if node.id in _LITERALS:
                return _LITERALS[node.id]
            known = ", ".join(sorted(self.context))
            raise Missing(
                tr("Nieznana nazwa {id!r} w wyrażeniu. Dostępne: {known}.").format(
                    id=node.id, known=known
                )
            )
        if isinstance(node, ast.Attribute):
            return _lookup(self.eval(node.value), node.attr, self.source)
        if isinstance(node, ast.Subscript):
            return _lookup(self.eval(node.value), self.eval(node.slice), self.source)
        if isinstance(node, ast.List | ast.Tuple):
            return [self.eval(e) for e in node.elts]
        if isinstance(node, ast.Dict):
            return {
                self.eval(k): self.eval(v)
                for k, v in zip(node.keys, node.values, strict=True)
                if k is not None
            }
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                result: Any = True
                for value in node.values:
                    result = self.eval(value)
                    if not result:
                        return result
                return result
            result = False
            for value in node.values:
                result = self.eval(value)
                if result:
                    return result
            return result
        if isinstance(node, ast.UnaryOp):
            value = self.eval(node.operand)
            if isinstance(node.op, ast.Not):
                return not value
            if isinstance(node.op, ast.USub):
                return -value
            if isinstance(node.op, ast.UAdd):
                return +value
            raise self.fail(node)
        if isinstance(node, ast.BinOp):
            func = _BINARY.get(type(node.op))
            if func is None:
                raise self.fail(node)
            return self._apply(func, self.eval(node.left), self.eval(node.right), node=node)
        if isinstance(node, ast.Compare):
            left = self.eval(node.left)
            for op, comparator in zip(node.ops, node.comparators, strict=True):
                right = self.eval(comparator)
                if not self._apply(_COMPARE[type(op)], left, right, node=node):
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return self.eval(node.body) if self.eval(node.test) else self.eval(node.orelse)
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS:
                raise self.fail(node.func)
            if node.keywords:
                raise self.fail(node)
            args = [self.eval(a) for a in node.args]
            return self._apply(FUNCTIONS[node.func.id], *args, node=node)
        raise self.fail(node)

    def _apply(self, func: Callable[..., Any], *args: Any, node: ast.AST) -> Any:
        try:
            return func(*args)
        except Exception as exc:
            raise ExprError(
                tr("Wyrażenie ${{{{ {source} }}}}: {name}: {exc}").format(
                    source=self.source, name=type(exc).__name__, exc=exc
                )
            ) from exc


def parse(source: str) -> ast.Expression:
    try:
        return ast.parse(source.strip(), mode="eval")
    except SyntaxError as exc:
        raise ExprError(
            tr("Błąd składni w wyrażeniu ${{{{ {source} }}}}: {msg}.").format(
                source=source, msg=exc.msg
            )
        ) from None


def evaluate(source: str, context: Mapping[str, Any]) -> Any:
    return _Evaluator(context, source).eval(parse(source))


def references(source: str) -> list[tuple[str, ...]]:
    """Odwołania w wyrażeniu jako ścieżki nazw, np. ``("steps", "pobierz", "output")``.

    Służy do sprawdzania przepływu bez uruchamiania (F-58).
    """
    tree = parse(source)
    found: list[tuple[str, ...]] = []

    def chain(node: ast.AST) -> tuple[str, ...] | None:
        if isinstance(node, ast.Name):
            return (node.id,)
        if isinstance(node, ast.Attribute):
            base = chain(node.value)
            return None if base is None else (*base, node.attr)
        if isinstance(node, ast.Subscript):
            base = chain(node.value)
            if base is not None and isinstance(node.slice, ast.Constant):
                return (*base, str(node.slice.value))
            return base
        return None

    class Visitor(ast.NodeVisitor):
        def visit_Attribute(self, node: ast.Attribute) -> None:
            path = chain(node)
            if path is not None:
                found.append(path)
            else:
                self.generic_visit(node)

        def visit_Subscript(self, node: ast.Subscript) -> None:
            path = chain(node)
            if path is not None:
                found.append(path)
                self.visit(node.slice)
            else:
                self.generic_visit(node)

        def visit_Name(self, node: ast.Name) -> None:
            if node.id not in FUNCTIONS and node.id not in _LITERALS:
                found.append((node.id,))

        def visit_Call(self, node: ast.Call) -> None:
            for arg in node.args:
                self.visit(arg)

    Visitor().visit(tree)
    return found


def expressions(value: Any) -> list[str]:
    """Wszystkie wyrażenia ``${{ ... }}`` w wartości (także w listach i słownikach)."""
    if isinstance(value, str):
        return [m.group(1) for m in EXPR_RE.finditer(value)]
    if isinstance(value, Mapping):
        return [e for v in value.values() for e in expressions(v)]
    if isinstance(value, list | tuple):
        return [e for v in value for e in expressions(v)]
    return []


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list, tuple)):
        return _json(value)
    return str(value)


def render(value: Any, context: Mapping[str, Any]) -> Any:
    """Podstawia wyrażenia w tekście, liście lub słowniku (rekurencyjnie)."""
    if isinstance(value, str):
        text = value.strip()
        found = list(EXPR_RE.finditer(text))
        if len(found) == 1 and found[0].span() == (0, len(text)):
            return evaluate(found[0].group(1), context)
        return EXPR_RE.sub(lambda m: _as_text(evaluate(m.group(1), context)), value)
    if isinstance(value, Mapping):
        return {k: render(v, context) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [render(v, context) for v in value]
    return value


def condition(value: Any, context: Mapping[str, Any]) -> bool:
    """Warunek ``when``: wyrażenie z ``${{ }}`` albo bez (``when: inputs.limit > 3``)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and not EXPR_RE.search(value):
        return bool(evaluate(value, context))
    result = render(value, context)
    if isinstance(result, str):
        return result.strip().lower() not in ("", "false", "0", "no", "nie", "none", "null")
    return bool(result)
