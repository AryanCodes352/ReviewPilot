"""Check direct imported calls using a closed subset of Python syntax."""

import ast
from dataclasses import dataclass

from reviewpilot.context.behavior import Unsupported, _body, _bounded, bounded_function
from reviewpilot.context.symbols import module_name


@dataclass(frozen=True)
class CallProof:
    category: str
    path: str
    line: int
    head_source: str
    base_line: int
    base_source: str
    caller_path: str
    caller_line: int
    caller_source: str
    caller: str
    baseline: str
    error: str
    fix: str


def _definition(file, name):
    tree = ast.parse(file.text)
    matches = [
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name
    ]
    # Other module statements can rebind the function or modify its signature.
    if (
        len(matches) != 1
        or not bounded_function(matches[0])
        or any(
            not _plain_declaration(node)
            and not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))
            for node in tree.body
        )
    ):
        raise Unsupported
    return matches[0]


def _plain_declaration(node):
    if not isinstance(node, ast.FunctionDef) or node.decorator_list:
        return False
    args = node.args
    annotations = [
        *(arg.annotation for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)),
        *(arg.annotation for arg in (args.vararg, args.kwarg) if arg),
        node.returns,
    ]
    return all(
        annotation is None or isinstance(annotation, ast.Constant) for annotation in annotations
    ) and all(
        item is None or isinstance(item, ast.Constant)
        for item in (*args.defaults, *args.kw_defaults)
    )


def _parameters(node, call):
    params = node.args
    slots = [*params.posonlyargs, *params.args]
    if params.defaults or params.kwonlyargs or params.vararg or params.kwarg:
        raise Unsupported
    if len(slots) != len(call.args):
        return None
    return {slot.arg: _bounded(arg.value) for slot, arg in zip(slots, call.args)}


def _wrapper(file, link, module, name):
    tree = ast.parse(file.text)
    imports = []
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and stmt.level == 0 and stmt.module == module:
            imports.extend(alias.asname or alias.name for alias in stmt.names if alias.name == name)
            if any(alias.name == "*" for alias in stmt.names):
                raise Unsupported
        elif not _plain_declaration(stmt):
            if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)):
                raise Unsupported
    if len(imports) != 1 or any(
        isinstance(stmt, ast.FunctionDef) and stmt.name == imports[0] for stmt in tree.body
    ):
        raise Unsupported
    for fn in tree.body:
        if (
            not isinstance(fn, ast.FunctionDef)
            or fn.decorator_list
            or fn.args.posonlyargs
            or fn.args.args
            or fn.args.kwonlyargs
            or fn.args.vararg
            or fn.args.kwarg
            or len(fn.body) != 1
            or not isinstance(fn.body[0], ast.Return)
        ):
            continue
        value = fn.body[0].value
        calls = (
            [item for item in ast.walk(value) if isinstance(item, ast.Call)]
            if value is not None
            else []
        )
        if len(calls) != 1:
            continue
        call = calls[0]
        if (
            call.lineno == link.line
            and isinstance(call.func, ast.Name)
            and call.func.id == imports[0]
            and not call.keywords
            and all(isinstance(arg, ast.Constant) for arg in call.args)
        ):
            return fn, value, call
    raise Unsupported


def _evaluate(fn, variables, expression, call):
    ran, result, line = _body(fn.body, variables, 1)
    if not ran or isinstance(result, tuple):
        raise Unsupported

    class Substitute(ast.NodeTransformer):
        def visit_Call(self, node):
            if ast.dump(node) != ast.dump(call):
                raise Unsupported
            return ast.Constant(result)

    statement = ast.Return(Substitute().visit(ast.parse(ast.unparse(expression), mode="eval").body))
    statement.lineno = 1
    _, outcome, _ = _body([statement], {}, 1)
    return result, outcome, line


def prove_imported_calls(candidate, base, head, callers):
    path = candidate.change.new_path
    if not candidate.old or not candidate.new or not path or path != candidate.change.old_path:
        return ()
    module = module_name(path)
    if (
        candidate.new.qualified_name != f"{module}.{candidate.new.name}"
        or sum(module_name(other) == module for other in head.tree if other.endswith(".py")) != 1
        or sum(module_name(other) == module for other in base.tree if other.endswith(".py")) != 1
    ):
        return ()
    old_file, new_file = base.files[path], head.files[path]
    try:
        old = _definition(old_file, candidate.old.name)
        new = _definition(new_file, candidate.new.name)
    except (SyntaxError, Unsupported, RecursionError):
        return ()
    proofs = []
    for caller_path, link in callers:
        before, after = base.files.get(caller_path), head.files.get(caller_path)
        if not before or not after or before.text != after.text or link.receiver:
            continue
        try:
            wrapper, expression, call = _wrapper(after, link, module, new.name)
            old_args, new_args = _parameters(old, call), _parameters(new, call)
            if old_args is None:
                continue
            _, baseline, base_line = _evaluate(old, old_args, expression, call)
            if isinstance(baseline, tuple):
                continue
            if new_args is None:
                category, line, base_line = "signature", new.lineno, old.lineno
                error = "TypeError while binding the same positional arguments"
                fix = "Restore the compatible signature or update the verified caller."
            else:
                returned, outcome, line = _evaluate(new, new_args, expression, call)
                if not isinstance(outcome, tuple) or outcome[0] != "TypeError":
                    continue
                category = "none" if returned is None else "type"
                error = f"TypeError when the caller consumes {returned!r}"
                fix = "Preserve the previous return contract or adapt the caller before use."
            if line in candidate.added:
                proofs.append(
                    CallProof(
                        category,
                        path,
                        line,
                        new_file.lines[line - 1].strip(),
                        base_line,
                        old_file.lines[base_line - 1].strip(),
                        caller_path,
                        link.line,
                        after.lines[link.line - 1].strip(),
                        wrapper.name,
                        repr(baseline),
                        error,
                        fix,
                    )
                )
        except (Unsupported, SyntaxError, RecursionError, ValueError):
            continue
    return tuple(proofs)
