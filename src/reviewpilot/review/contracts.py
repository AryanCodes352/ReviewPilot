"""Conservative static checks over the exact retrieved evidence."""

import ast
import inspect
from dataclasses import dataclass

from reviewpilot.context.pipeline import ContextReport


@dataclass(frozen=True)
class ContractFinding:
    kind: str
    path: str
    line: int
    caller_path: str
    caller_line: int
    detail: str


def signature(node):
    args = node.args
    positional = [*args.posonlyargs, *args.args]
    defaults = [inspect.Parameter.empty] * (len(positional) - len(args.defaults)) + [None] * len(
        args.defaults
    )
    params = []
    for index, (arg, default) in enumerate(zip(positional, defaults)):
        kind = (
            inspect.Parameter.POSITIONAL_ONLY
            if index < len(args.posonlyargs)
            else inspect.Parameter.POSITIONAL_OR_KEYWORD
        )
        params.append(inspect.Parameter(arg.arg, kind, default=default))
    if args.vararg:
        params.append(inspect.Parameter(args.vararg.arg, inspect.Parameter.VAR_POSITIONAL))
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        params.append(
            inspect.Parameter(
                arg.arg,
                inspect.Parameter.KEYWORD_ONLY,
                default=inspect.Parameter.empty if default is None else None,
            )
        )
    if args.kwarg:
        params.append(inspect.Parameter(args.kwarg.arg, inspect.Parameter.VAR_KEYWORD))
    return inspect.Signature(params)


def _consumer(call, parent, parents):
    if isinstance(parent, ast.Assign) and parent.value == call and len(parent.targets) == 1:
        target = parent.targets[0]
        owner = parents.get(parent)
        if isinstance(target, ast.Name) and isinstance(
            owner, (ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            offset = owner.body.index(parent) + 1 if parent in owner.body else len(owner.body)
            if offset < len(owner.body) and isinstance(owner.body[offset], ast.Return):
                value = owner.body[offset].value
                if isinstance(value, ast.BinOp) and any(
                    isinstance(side, ast.Name) and side.id == target.id
                    for side in (value.left, value.right)
                ):
                    return value
    return parent


def check_contracts(context: ContextReport):
    excerpts = {e.id: e for e in context.budget.review.evidence}
    findings, unsupported = [], []
    for target in context.targets:
        head, base = excerpts.get(target.definition), excerpts.get(target.base_definition)
        if not head or not base or not target.calls:
            unsupported.append(
                f"{target.qualified_name}: missing definition, base, or resolved caller"
            )
            continue
        try:
            # Dedent methods so AST can parse their retrieved source.
            import textwrap

            new_tree = ast.parse(textwrap.dedent("\n".join(head.lines)))
            old_tree = ast.parse(textwrap.dedent("\n".join(base.lines)))
            new = next(
                n for n in new_tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            )
            old = next(
                n for n in old_tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            )
        except (SyntaxError, StopIteration, ValueError):
            unsupported.append(f"{target.qualified_name}: truncated or non-function definition")
            continue
        for link in target.calls:
            if link.callee != target.definition:
                continue
            caller = excerpts.get(link.caller)
            if not caller or not caller.start <= link.line <= caller.end:
                unsupported.append(f"{target.qualified_name}: caller evidence unavailable")
                continue
            try:
                tree = ast.parse(textwrap.dedent("\n".join(caller.lines)))
            except SyntaxError:
                unsupported.append(f"{target.qualified_name}: truncated caller")
                continue
            matches = [
                n
                for n in ast.walk(tree)
                if isinstance(n, ast.Call) and n.lineno + caller.start - 1 == link.line
            ]
            if len(matches) != 1 or isinstance(matches[0].func, ast.Attribute):
                unsupported.append(f"{target.qualified_name}: ambiguous or attribute call")
                continue
            call = matches[0]
            if any(isinstance(a, ast.Starred) for a in call.args) or any(
                k.arg is None for k in call.keywords
            ):
                unsupported.append(f"{target.qualified_name}: dynamic arguments")
                continue
            arguments = [object()] * len(call.args)
            keywords = {k.arg: object() for k in call.keywords}
            try:
                signature(old).bind(*arguments, **keywords)
            except TypeError:
                unsupported.append(f"{target.qualified_name}: caller already incompatible on base")
                continue
            try:
                signature(new).bind(*arguments, **keywords)
            except TypeError:
                if not target.changed_lines:
                    unsupported.append(f"{target.qualified_name}: no changed head signature line")
                    continue
                findings.append(
                    ContractFinding(
                        "signature_mismatch",
                        head.path,
                        target.changed_lines[0],
                        caller.path,
                        link.line,
                        "A resolved call binds to the base signature but not the head signature.",
                    )
                )
            parents = {
                child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)
            }
            parent = _consumer(call, parents.get(call), parents)
            if (
                "none" in target.head_returns
                and "none" not in target.base_returns
                and isinstance(parent, ast.BinOp)
                and isinstance(parent.op, (ast.Add, ast.Sub, ast.Mult, ast.Div))
                and any(
                    isinstance(r, ast.Return)
                    and isinstance(r.value, ast.Constant)
                    and r.value.value is None
                    for r in ast.walk(new)
                )
            ):
                return_line = next(
                    r.lineno + head.start - 1
                    for r in ast.walk(new)
                    if isinstance(r, ast.Return)
                    and isinstance(r.value, ast.Constant)
                    and r.value.value is None
                )
                if return_line in target.changed_lines:
                    findings.append(
                        ContractFinding(
                            "return_type_mismatch",
                            head.path,
                            return_line,
                            caller.path,
                            link.line,
                            "The function can return None into an arithmetic operation.",
                        )
                    )
    return tuple(findings), tuple(unsupported)
