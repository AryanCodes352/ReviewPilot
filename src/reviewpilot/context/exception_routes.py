"""Facts for a plain try/return whose exception dispatch changed."""

import ast
import builtins
import textwrap
from dataclasses import dataclass


@dataclass(frozen=True)
class ExceptionRoute:
    operation: str
    exception: str
    head_catches: bool
    head_attempts: str | None
    old_line: int
    new_line: int


def _exception_names(handler):
    if handler.type is None:
        return ("BaseException",)
    nodes = handler.type.elts if isinstance(handler.type, ast.Tuple) else (handler.type,)
    return (
        tuple(node.id for node in nodes if isinstance(node, ast.Name))
        if all(isinstance(node, ast.Name) for node in nodes)
        else ()
    )


def _suite(file, symbol):
    lines = file.lines[symbol.start - 1 : symbol.end]
    tree = ast.parse(textwrap.dedent("\n".join(lines)))
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
        return None
    func = tree.body[0]
    body = [
        node
        for node in func.body
        if not (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        )
    ]
    if len(body) != 1 or func.decorator_list or not isinstance(body[0], ast.Try):
        return None
    node = body[0]
    if (
        node.orelse
        or node.finalbody
        or len(node.body) != 1
        or not isinstance(node.body[0], ast.Return)
        or not isinstance(node.body[0].value, ast.Call)
    ):
        return None
    namespace = ast.parse(file.text)
    bound = {
        item.id
        for item in ast.walk(namespace)
        if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store)
    }
    bound.update(item.arg for item in ast.walk(func) if isinstance(item, ast.arg))
    bound.update(
        item.name
        for item in ast.walk(namespace)
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    )
    for item in ast.walk(namespace):
        if isinstance(item, (ast.Import, ast.ImportFrom)):
            bound.update(alias.asname or alias.name.split(".")[0] for alias in item.names)
    if "*" in bound:
        return None
    handlers = []
    for handler in node.handlers:
        names = _exception_names(handler)
        if not names or any(
            name in bound
            or not isinstance(getattr(builtins, name, None), type)
            or not issubclass(getattr(builtins, name), BaseException)
            for name in names
        ):
            return None
        handlers.append((handler, names))
    return ast.unparse(node.body[0].value), handlers


def _matching(handlers, name):
    return next(
        (
            handler
            for handler, names in handlers
            if any(
                issubclass(getattr(builtins, name), getattr(builtins, caught)) for caught in names
            )
        ),
        None,
    )


def changed_routes(before, after, old, new, removed, added):
    try:
        prior, current = _suite(before, old), _suite(after, new)
    except (SyntaxError, RecursionError, ValueError):
        return ()
    if not prior or not current or prior[0] != current[0]:
        return ()
    all_names = {name for _, names in (*prior[1], *current[1]) for name in names}
    result = []
    for name in sorted(all_names):
        previous_handler, head_handler = _matching(prior[1], name), _matching(current[1], name)
        if bool(previous_handler) == bool(head_handler):
            continue
        old_line = old.start + (previous_handler or prior[1][0][0]).lineno - 1
        new_line = new.start + (head_handler or current[1][0][0]).lineno - 1
        if old_line not in removed and new_line not in added:
            continue
        attempted = None
        if head_handler:
            first = head_handler.body[0]
            while isinstance(first, ast.Try):
                first = first.body[0]
            if isinstance(first, (ast.Assign, ast.Return)) and isinstance(
                first.value, ast.Attribute
            ):
                attempted = first.value.attr
        result.append(
            ExceptionRoute(
                current[0], name, head_handler is not None, attempted, old_line, new_line
            )
        )
    return tuple(result)
