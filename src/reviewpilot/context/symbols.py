import ast
import builtins
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from pathlib import PurePosixPath

FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass(frozen=True)
class Symbol:
    name: str
    qualified_name: str
    start: int
    end: int
    is_test: bool
    fingerprint: str
    signature: str
    return_shapes: tuple[str, ...]


@dataclass(frozen=True)
class Call:
    line: int
    end: int
    owner: Symbol | None
    target: str | None
    import_span: tuple[int, int] | None = None
    consumed: bool = False
    receiver: bool = False


@dataclass(frozen=True)
class FileIndex:
    symbols: tuple[Symbol, ...]
    imports: tuple[str, ...]
    calls: tuple[Call, ...]
    fingerprint: str
    exports: tuple[tuple[str, str], ...] = ()


def fingerprint(node: ast.AST) -> str:
    return sha256(ast.dump(node, include_attributes=False).encode()).hexdigest()


class Returns(ast.NodeVisitor):
    def __init__(self):
        self.shapes: set[str] = set()

    def visit_Return(self, node: ast.Return) -> None:
        value = node.value
        if value is None or isinstance(value, ast.Constant) and value.value is None:
            self.shapes.add("none")
        elif isinstance(value, ast.Constant):
            self.shapes.add(type(value.value).__name__)
        else:
            self.shapes.add("expression")

    def visit_Yield(self, _node: ast.AST) -> None:
        self.shapes.add("generator")

    visit_YieldFrom = visit_Yield

    def visit_nested_scope(self, _node: ast.AST) -> None:
        pass

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = visit_Lambda = visit_nested_scope


def module_name(path: str) -> str:
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if len(parts) > 1 and parts[0] == "src":
        parts.pop(0)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def is_test_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return "tests" in parts[:-1] or parts[-1].startswith("test_") or parts[-1].endswith("_test.py")


class Bindings(ast.NodeVisitor):
    """Collect lexical bindings, including shadowing that occurs later in a block."""

    def __init__(self, module: str, package: str, parents: tuple[str, ...]):
        self.module = module
        self.package = package
        self.parents = parents
        self.names: dict[str, list[str | None]] = defaultdict(list)
        self.import_spans: dict[str, set[tuple[int, int]]] = defaultdict(set)
        self.imports: set[str] = set()
        self.wildcard = False
        self.conditional = 0

    def bind(
        self,
        local: str,
        target: str | None = None,
        *,
        origin: ast.stmt | None = None,
    ) -> None:
        self.names[local].append(None if self.conditional else target)
        if origin is not None:
            self.import_spans[local].add((origin.lineno, origin.end_lineno or origin.lineno))

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imports.add(alias.name)
            root = alias.name.split(".")[0]
            self.bind(alias.asname or root, alias.name if alias.asname else root, origin=node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        package = self.package.split(".") if self.package else []
        if node.level:
            prefix = package[: len(package) - node.level + 1] if node.level <= len(package) else []
        else:
            prefix = []
        module = ".".join([*prefix, node.module] if node.module else prefix)
        for alias in node.names:
            if alias.name == "*":
                self.wildcard = True
                continue
            target = ".".join(filter(None, [module, alias.name]))
            self.imports.add(target)
            self.bind(
                alias.asname or alias.name,
                target if not node.level or prefix else None,
                origin=node,
            )

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.bind(node.name, ".".join(filter(None, (self.module, *self.parents, node.name))))
        for decorator in node.decorator_list:
            self.visit(decorator)
        self.visit(node.args)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.bind(node.name, ".".join(filter(None, (self.module, *self.parents, node.name))))
        for expression in (*node.bases, *node.keywords, *node.decorator_list):
            self.visit(expression)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.bind(node.id)

    def visit_Global(self, node: ast.Global) -> None:
        for name in node.names:
            self.bind(name)

    visit_Nonlocal = visit_Global

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.bind(node.name)
        self.visit_conditional(node)

    def visit_MatchAs(self, node: ast.MatchAs) -> None:
        if node.name:
            self.bind(node.name)
        self.generic_visit(node)

    visit_MatchStar = visit_MatchAs

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        if node.rest:
            self.bind(node.rest)
        self.generic_visit(node)

    def visit_conditional(self, node: ast.AST) -> None:
        self.conditional += 1
        self.generic_visit(node)
        self.conditional -= 1

    visit_If = visit_For = visit_AsyncFor = visit_While = visit_Match = visit_conditional
    visit_Try = visit_TryStar = visit_conditional


class Indexer(ast.NodeVisitor):
    def __init__(self, path: str):
        self.module = module_name(path)
        self.package = (
            self.module if path.endswith("__init__.py") else self.module.rpartition(".")[0]
        )
        self.test_file = is_test_path(path)
        self.parents: tuple[str, ...] = ()
        self.scopes: list[tuple[str, Bindings]] = []
        self.owner = None
        self.symbols: list[Symbol] = []
        self.calls: list[Call] = []
        self.imports: set[str] = set()
        self.exports: tuple[tuple[str, str], ...] = ()
        self.parents_of: dict[ast.AST, ast.AST] = {}

    def block(
        self, kind: str, body: list[ast.stmt], arguments: ast.arguments | None = None
    ) -> None:
        bindings = Bindings(self.module, self.package, self.parents)
        if arguments:
            for arg in (
                *arguments.posonlyargs,
                *arguments.args,
                *arguments.kwonlyargs,
                arguments.vararg,
                arguments.kwarg,
            ):
                if arg is not None:
                    bindings.bind(arg.arg)
        for statement in body:
            bindings.visit(statement)
        if kind == "module" and not bindings.wildcard:
            self.exports = tuple(
                (f"{self.module}.{local}", targets[0])
                for local, targets in bindings.names.items()
                if local in bindings.import_spans and len(targets) == 1 and targets[0]
            )
        self.imports.update(bindings.imports)
        self.scopes.append((kind, bindings))
        for statement in body:
            self.visit(statement)
        self.scopes.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        self.visit(node.args)
        if node.returns:
            self.visit(node.returns)
        parents, owner = self.parents, self.owner
        self.parents += (node.name,)
        name = ".".join(filter(None, (self.module, *self.parents)))
        returns = Returns()
        for statement in node.body:
            returns.visit(statement)
        signature = ast.Tuple(elts=[node.args, node.returns or ast.Constant(None)])
        symbol = Symbol(
            node.name,
            name,
            min([node.lineno, *(dec.lineno for dec in node.decorator_list)]),
            node.end_lineno,
            self.test_file and node.name.startswith("test"),
            fingerprint(node),
            type(node).__name__ + ":" + fingerprint(signature),
            tuple(sorted(returns.shapes)),
        )
        self.symbols.append(symbol)
        self.owner = symbol
        self.block("function", node.body, node.args)
        self.parents, self.owner = parents, owner

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for expression in (*node.bases, *node.keywords, *node.decorator_list):
            self.visit(expression)
        parents = self.parents
        self.parents += (node.name,)
        self.block("class", node.body)
        self.parents = parents

    def visit_unresolved_scope(self, node: ast.AST) -> None:
        bindings = Bindings(self.module, self.package, self.parents)
        bindings.wildcard = True
        self.scopes.append(("dynamic", bindings))
        self.generic_visit(node)
        self.scopes.pop()

    visit_Lambda = visit_ListComp = visit_SetComp = visit_GeneratorExp = visit_DictComp = (
        visit_unresolved_scope
    )

    def resolve(self, expression: ast.expr) -> tuple[str | None, tuple[int, int] | None]:
        attributes = []
        while isinstance(expression, ast.Attribute):
            attributes.append(expression.attr)
            expression = expression.value
        if not isinstance(expression, ast.Name):
            return None, None
        for index, (kind, scope) in enumerate(reversed(self.scopes)):
            if kind == "class" and index:
                continue
            if scope.wildcard:
                return None, None
            if expression.id in scope.names:
                values = set(scope.names[expression.id])
                if len(values) == 1 and None not in values:
                    spans = scope.import_spans.get(expression.id, ())
                    return (
                        ".".join([values.pop(), *reversed(attributes)]),
                        next(iter(spans)) if len(spans) == 1 else None,
                    )
                return None, None
        builtin = (
            f"builtins.{expression.id}"
            if hasattr(builtins, expression.id) and not attributes
            else None
        )
        return builtin, None

    def visit_Call(self, node: ast.Call) -> None:
        target, import_span = self.resolve(node.func)
        receiver = None if target else self._receiver_target(node.func)
        parent = self.parents_of.get(node)
        self.calls.append(
            Call(
                node.lineno,
                node.end_lineno,
                self.owner,
                target or receiver,
                import_span,
                isinstance(parent, (ast.BinOp, ast.Compare, ast.Subscript)),
                receiver is not None,
            )
        )
        self.generic_visit(node)

    def _receiver_target(self, expression):
        if not (isinstance(expression, ast.Attribute) and isinstance(expression.value, ast.Name)):
            return None
        ancestor = self.parents_of.get(expression)
        while ancestor is not None and not isinstance(
            ancestor, (*FUNCTION, ast.Lambda, ast.ClassDef)
        ):
            ancestor = self.parents_of.get(ancestor)
        if (
            not isinstance(ancestor, FUNCTION)
            or ancestor.decorator_list
            or not isinstance(self.parents_of.get(ancestor), ast.ClassDef)
            or not self.owner
        ):
            return None
        positional = [*ancestor.args.posonlyargs, *ancestor.args.args]
        kind, bindings = self.scopes[-1]
        name = expression.value.id
        if (
            kind != "function"
            or not positional
            or positional[0].arg != name
            or bindings.names.get(name) != [None]
        ):
            return None
        return self.owner.qualified_name.rpartition(".")[0] + "." + expression.attr


def index_python(path: str, source: str) -> FileIndex:
    tree = ast.parse(source, filename=path)
    indexer = Indexer(path)
    indexer.parents_of = {
        child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)
    }
    indexer.block("module", tree.body)
    return FileIndex(
        tuple(indexer.symbols),
        tuple(sorted(indexer.imports)),
        tuple(indexer.calls),
        fingerprint(tree),
        indexer.exports,
    )
