"""Evaluate a closed, small Python AST subset without running repository code."""

import ast
import operator
import textwrap
from dataclasses import dataclass

from reviewpilot.context.symbols import module_name

PRIMITIVES = (int, bool, str, type(None))
OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Div: operator.truediv,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}


class Unsupported(Exception):
    pass


def bounded_function(node):
    nodes = list(ast.walk(node))
    return len(nodes) <= 160 and not any(
        isinstance(item, (ast.Yield, ast.YieldFrom, ast.Global, ast.Nonlocal)) for item in nodes
    )


@dataclass(frozen=True)
class BehaviorProbe:
    path: str
    symbol: str
    line: int
    argument: int | bool | str | None
    baseline: str
    error: str
    test: str
    base_line: int


def _bounded(value):
    if type(value) not in (*PRIMITIVES, float):
        raise Unsupported
    if type(value) is int and abs(value) > 1_000_000:
        raise Unsupported
    if isinstance(value, str) and len(value) > 128:
        raise Unsupported
    return value


def _expr(node, variables):
    if isinstance(node, ast.Constant):
        return _bounded(node.value)
    if isinstance(node, ast.Name) and node.id in variables:
        return variables[node.id]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not _expr(node.operand, variables)
    if isinstance(node, ast.BinOp):
        left, right = _expr(node.left, variables), _expr(node.right, variables)
        operation = OPERATORS.get(type(node.op))
        if operation and not (
            isinstance(node.op, ast.Mult) and (isinstance(left, str) or isinstance(right, str))
        ):
            if isinstance(node.op, ast.Mod) and isinstance(left, str):
                raise Unsupported
            return _bounded(operation(left, right))
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        operation = OPERATORS.get(type(node.ops[0]))
        if operation:
            return operation(_expr(node.left, variables), _expr(node.comparators[0], variables))
    raise Unsupported


def _body(nodes, variables, offset):
    for node in nodes:
        try:
            if isinstance(node, ast.Return):
                return (
                    True,
                    _expr(node.value, variables) if node.value else None,
                    offset + node.lineno - 1,
                )
            if isinstance(node, ast.If):
                branch = node.body if _expr(node.test, variables) else node.orelse
                returned, value, line = _body(branch, variables, offset)
                if returned:
                    return returned, value, line
            elif (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                variables[node.targets[0].id] = _expr(node.value, variables)
            elif not (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                raise Unsupported
        except (TypeError, ZeroDivisionError) as error:
            return True, (type(error).__name__, offset + node.lineno - 1), offset + node.lineno - 1
    return False, None, None


def _function(lines):
    body = ast.parse(textwrap.dedent("\n".join(lines))).body
    if len(body) != 1 or not isinstance(body[0], ast.FunctionDef):
        raise Unsupported
    fn = body[0]
    args = fn.args
    positional = [*args.posonlyargs, *args.args]
    if (
        len(positional) != 1
        or args.defaults
        or args.kwonlyargs
        or args.vararg
        or args.kwarg
        or fn.decorator_list
        or not bounded_function(fn)
    ):
        raise Unsupported
    return fn, positional[0].arg


def _sample(fn):
    annotation = (
        fn.args.posonlyargs[0].annotation if fn.args.posonlyargs else fn.args.args[0].annotation
    )
    if isinstance(annotation, ast.Name) and annotation.id == "str":
        return ("", "a")
    if isinstance(annotation, ast.Name) and annotation.id == "bool":
        return (False, True)
    return (0, 1, -1, 2)


def differential_probe(path, old, new, before, after, changed):
    if not old or not new or not changed or new.qualified_name != f"{module_name(path)}.{new.name}":
        return None
    try:
        previous, old_parameter = _function(before.lines[old.start - 1 : old.end])
        current, new_parameter = _function(after.lines[new.start - 1 : new.end])
        for value in _sample(current):
            try:
                old_ran, old_value, base_line = _body(
                    previous.body, {old_parameter: value}, old.start
                )
                ran, result, _ = _body(current.body, {new_parameter: value}, new.start)
            except Unsupported:
                continue
            if old_ran and not isinstance(old_value, tuple) and ran and isinstance(result, tuple):
                error, line = result
                if line in changed:
                    return BehaviorProbe(
                        path,
                        new.qualified_name,
                        line,
                        value,
                        repr(old_value),
                        error,
                        f"assert {new.name}({value!r}) == {old_value!r}",
                        base_line,
                    )
    except (Unsupported, SyntaxError, RecursionError, ValueError):
        return None
    return None
