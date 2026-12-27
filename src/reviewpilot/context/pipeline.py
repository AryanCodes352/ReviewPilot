from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Literal

from reviewpilot.context.behavior import BehaviorProbe, differential_probe
from reviewpilot.context.budget import (
    Budget,
    Evidence,
    TokenCounter,
    offline_counter,
    pack_evidence,
)
from reviewpilot.context.diff import Patch, PatchError, parse_patch
from reviewpilot.context.exception_routes import ExceptionRoute, changed_routes
from reviewpilot.context.pyright_scan import introduced_diagnostics as pyright_diagnostics
from reviewpilot.context.python_contract import CallProof, prove_imported_calls
from reviewpilot.context.ruff_scan import Diagnostic, introduced_diagnostics
from reviewpilot.context.source import (
    Blob,
    FileChange,
    RevisionSource,
    SourceError,
    decode_source,
    generated_source,
    local_patch,
    path_exclusion,
    source_lines,
)
from reviewpilot.context.symbols import FileIndex, Symbol, index_python, module_name

MAX_FILES = 150
MAX_BYTES = 2_000_000
RISK_TERMS = (
    "permission",
    "authorize",
    "access",
    "commit",
    "execute",
    "delete",
    "insert",
    "session",
    "total",
    "price",
    "payment",
    "discount",
    "lock",
    "thread",
    "async",
    "await",
)


class SymbolCache:
    """A bounded cache of identifiers, fingerprints and locations for one repository."""

    def __init__(self):
        self.entries: OrderedDict[tuple[str, str], FileIndex | None] = OrderedDict()

    def index(self, path: str, sha: str, text: str) -> FileIndex | None:
        key = (sha, path)
        if key not in self.entries:
            try:
                self.entries[key] = index_python(path, text)
            except (SyntaxError, RecursionError):
                self.entries[key] = None
            if len(self.entries) > 512:
                self.entries.popitem(last=False)
        self.entries.move_to_end(key)
        return self.entries[key]


@dataclass(frozen=True)
class IndexedFile:
    text: str
    lines: tuple[str, ...]
    index: FileIndex | None


class Snapshot:
    def __init__(
        self,
        source: RevisionSource,
        revision: str,
        max_files: int,
        max_bytes: int,
        cache: SymbolCache,
    ):
        self.source = source
        self.tree = source.tree(revision)
        self.max_files = max_files
        self.max_bytes = max_bytes
        self.cache = cache
        self.files: dict[str, IndexedFile] = {}
        self.excluded: dict[str, str] = {}
        self.files_read = 0
        self.bytes_read = 0

    def load(self, path: str) -> IndexedFile | None:
        if path in self.files or path in self.excluded:
            return self.files.get(path)
        blob: Blob | None = self.tree.get(path)
        reason = path_exclusion(path, blob)
        if reason is None:
            if blob is None:
                reason = "missing_blob"
            elif self.files_read >= self.max_files:
                reason = "file_limit"
            elif self.bytes_read + blob.size > self.max_bytes:
                reason = "byte_limit"
        if reason:
            self.excluded[path] = reason
            return None

        self.files_read += 1
        self.bytes_read += blob.size
        try:
            data = self.source.read_blob(blob.sha)
            if len(data) != blob.size:
                raise SourceError("blob_size_mismatch")
            text = decode_source(data)
            if generated_source(text):
                raise SourceError("generated")
        except (KeyError, OSError):
            self.excluded[path] = "missing_blob"
            return None
        except SourceError as error:
            self.excluded[path] = str(error)
            return None
        result = IndexedFile(text, source_lines(text), self.cache.index(path, blob.sha, text))
        self.files[path] = result
        return result

    def finish(self, preferred: set[str]) -> None:
        modules = {module_name(path) for path in preferred if path.endswith(".py")}
        packages = {module.rpartition(".")[0] for module in modules}
        stems = {module.rpartition(".")[2] for module in modules}
        imports = {
            name
            for path in preferred
            if (file := self.files.get(path)) and file.index
            for name in file.index.imports
        }

        def rank(path):
            module = module_name(path)
            package = module.rpartition(".")[0]
            stem = PurePosixPath(path).stem
            related_test = (
                stem.startswith("test_")
                and stem[5:] in stems
                or stem.endswith("_test")
                and stem[:-5] in stems
            )
            direct_import = module in imports or any(
                name.startswith(f"{module}.") for name in imports
            )
            return (not (related_test or direct_import), package not in packages, path)

        for path in sorted(self.tree, key=rank):
            self.load(path)

    def stats(self) -> dict:
        reasons = Counter(self.excluded.values())
        reasons["syntax_error"] += sum(file.index is None for file in self.files.values())
        return {
            "files_read": self.files_read,
            "bytes_read": self.bytes_read,
            "indexed": sum(file.index is not None for file in self.files.values()),
            "excluded": {name: count for name, count in sorted(reasons.items()) if count},
        }


@dataclass(frozen=True)
class ChangedFile:
    old_path: str | None
    new_path: str | None
    status: str
    patch: Patch | None = None
    introduced_imports: tuple[str, ...] = ()
    syntax_errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class CallLink:
    caller: str
    line: int
    callee: str
    binding: str | None
    receiver: bool = False


@dataclass(frozen=True)
class Target:
    qualified_name: str
    path: str
    revision: Literal["base", "head"]
    changed_lines: tuple[int, ...]
    deleted_lines: tuple[int, ...]
    definition: str | None
    base_definition: str | None
    callers: tuple[str, ...]
    test: str | None
    unresolved_call_lines: tuple[int, ...]
    signature_changed: bool = False
    base_returns: tuple[str, ...] = ()
    head_returns: tuple[str, ...] = ()
    calls: tuple[CallLink, ...] = ()
    dependencies: tuple[str, ...] = ()
    previous_region: str | None = None
    exception_routes: tuple[ExceptionRoute, ...] = ()


@dataclass(frozen=True)
class ContextReport:
    merge_base: str
    head: str
    partial: bool
    changes: tuple[ChangedFile, ...]
    changed_counts: dict[str, int]
    indexing: dict[str, dict]
    targets: tuple[Target, ...]
    budget: Budget
    diagnostics: tuple[Diagnostic, ...] = ()
    pyright: str = "disabled"
    probes: tuple[BehaviorProbe, ...] = ()
    model_budget: Budget | None = None
    call_proofs: tuple[tuple[CallProof, str, str, str], ...] = ()
    proof_evidence: tuple[Evidence, ...] = ()


def _inspect(change: FileChange, base: Snapshot, head: Snapshot) -> ChangedFile:
    def result(status: str, patch: Patch | None = None) -> ChangedFile:
        return ChangedFile(change.old_path, change.new_path, status, patch)

    if change.binary:
        return result("binary")
    for path, snapshot in ((change.old_path, base), (change.new_path, head)):
        if path and (reason := path_exclusion(path, snapshot.tree.get(path))):
            return result(reason)

    old = base.load(change.old_path) if change.old_path else None
    new = head.load(change.new_path) if change.new_path else None
    for path, snapshot, file in ((change.old_path, base, old), (change.new_path, head, new)):
        if path and file is None:
            return result(snapshot.excluded[path])
    old_text, new_text = old.text if old else "", new.text if new else ""
    raw = local_patch(old_text, new_text) if change.derive_patch else change.patch
    if not raw and old_text != new_text:
        return result("missing_patch")
    try:
        patch = parse_patch(raw or "", additions=change.additions, deletions=change.deletions)
        patch.verify(
            old.lines if old else (),
            new.lines if new else (),
            old_final_newline=old_text.endswith("\n"),
            new_final_newline=new_text.endswith("\n"),
        )
    except PatchError:
        return result("invalid_or_truncated_patch")
    if (old and old.index is None) or (new and new.index is None):
        errors = tuple(
            revision
            for revision, file in (("base", old), ("head", new))
            if file and file.index is None
        )
        return ChangedFile(
            change.old_path, change.new_path, "syntax_error", patch, syntax_errors=errors
        )
    if not patch.hunks or (
        old
        and new
        and old.index.fingerprint == new.index.fingerprint
        and change.old_path == change.new_path
    ):
        return result("mechanical", patch)
    added_imports = set(new.index.imports if new else ()) - set(old.index.imports if old else ())
    return ChangedFile(
        change.old_path,
        change.new_path,
        "reviewed",
        patch,
        introduced_imports=tuple(sorted(added_imports)),
    )


def _touched(symbols: tuple[Symbol, ...], line: int) -> Symbol | None:
    return min(
        (symbol for symbol in symbols if symbol.start <= line <= symbol.end),
        key=lambda symbol: (symbol.end - symbol.start, -symbol.start),
        default=None,
    )


def _relative(symbol: Symbol, path: str) -> str:
    return symbol.qualified_name.removeprefix(f"{module_name(path)}.")


def _counterpart(symbol: Symbol, path: str, index: FileIndex | None, other: str) -> Symbol | None:
    if index is None:
        return None
    name = _relative(symbol, path)
    matches = [item for item in index.symbols if _relative(item, other) == name]
    return matches[0] if len(matches) == 1 else None


class Dependencies:
    def __init__(self, snapshot: Snapshot):
        definitions = defaultdict(list)
        exports = defaultdict(set)
        self.callers = defaultdict(list)
        for path, file in snapshot.files.items():
            if file.index:
                for symbol in file.index.symbols:
                    definitions[symbol.qualified_name].append((path, symbol))
                for alias, target in file.index.exports:
                    exports[alias].add(target)
        self.definitions = {
            name: values[0]
            for name, values in definitions.items()
            if len(values) == 1 and name not in exports
        }
        self.exports = {
            name: next(iter(values))
            for name, values in exports.items()
            if len(values) == 1 and name not in definitions
        }
        for path, file in snapshot.files.items():
            if file.index:
                for call in file.index.calls:
                    resolved = self.resolve(call.target)
                    if resolved:
                        self.callers[resolved].append((path, call))

    def resolve(self, name):
        for _ in range(5):
            if name in self.definitions:
                return name
            name = self.exports.get(name)
            if name is None:
                break
        return None

    def callees(self, index, owner):
        seen = set()
        for call in index.calls:
            if call.owner == owner and (name := self.resolve(call.target)) and name not in seen:
                seen.add(name)
                yield self.definitions[name]


class EvidenceSet:
    def __init__(self, base: Snapshot, head: Snapshot, changes: tuple[ChangedFile, ...]):
        self.snapshots = {"base": base, "head": head}
        self.renames = {
            change.old_path: change.new_path
            for change in changes
            if change.old_path and change.new_path and change.old_path != change.new_path
        }
        self.locations: dict[tuple, Evidence] = {}

    def add(self, revision, path, start, end, focus) -> str:
        key = (revision, path, start, end, focus)
        if key not in self.locations:
            file = self.snapshots[revision].files[path]
            self.locations[key] = Evidence(
                f"E{len(self.locations) + 1}",
                revision,
                path,
                start,
                end,
                focus,
                file.lines[start - 1 : end],
                self.renames.get(path) if revision == "base" else None,
            )
        return self.locations[key].id


@dataclass(frozen=True)
class Candidate:
    change: ChangedFile
    old: Symbol | None
    new: Symbol | None
    removed: tuple[int, ...]
    added: tuple[int, ...]
    score: int


def _candidates(change: ChangedFile, base: Snapshot, head: Snapshot) -> list[Candidate]:
    old_file = base.files.get(change.old_path)
    new_file = head.files.get(change.new_path)
    old_index = old_file.index if old_file else None
    new_index = new_file.index if new_file else None
    pairs = defaultdict(lambda: (set(), set()))
    for number, hunk in enumerate(change.patch.hunks):
        for line in hunk.lines:
            if line.kind == "added":
                new = _touched(new_index.symbols, line.new)
                old = (
                    _counterpart(new, change.new_path, old_index, change.old_path) if new else None
                )
                pairs[(old, new, None if new else number)][1].add(line.new)
            elif line.kind == "removed":
                old = _touched(old_index.symbols, line.old)
                new = (
                    _counterpart(old, change.old_path, new_index, change.new_path) if old else None
                )
                pairs[(old, new, None if old else number)][0].add(line.old)
    results = []
    for (old, new, _), (removed, added) in pairs.items():
        if (
            old
            and new
            and old.fingerprint == new.fingerprint
            and change.old_path == change.new_path
        ):
            continue
        file, symbol, lines = (new_file, new, added) if new or added else (old_file, old, removed)
        if symbol:
            text = "\n".join(file.lines[symbol.start - 1 : symbol.end])
        else:
            text = "\n".join(file.lines[line - 1] for line in sorted(lines))
        score = sum(term in text.lower() for term in RISK_TERMS) + (symbol is not None)
        results.append(
            Candidate(change, old, new, tuple(sorted(removed)), tuple(sorted(added)), score)
        )
    return results


def _previous_region(candidate, evidence):
    """Find a prior owner for unchanged lines carried into a new definition."""
    change, symbol = candidate.change, candidate.new
    if candidate.old or not symbol or not change.old_path:
        return None
    previous = evidence.snapshots["base"].files[change.old_path]
    matches = defaultdict(list)
    for hunk in change.patch.hunks:
        for row in hunk.lines:
            if row.kind == "context" and row.text.strip() and symbol.start <= row.new <= symbol.end:
                owner = _touched(previous.index.symbols, row.old)
                if owner:
                    matches[owner].append(row.old)
    if len(matches) != 1:
        return None
    owner, lines = next(iter(matches.items()))
    if len(lines) < 2:
        return None
    center = lines[len(lines) // 2]
    return evidence.add(
        "base", change.old_path, max(owner.start, center - 8), min(owner.end, center + 8), center
    )


def _target(candidate: Candidate, evidence: EvidenceSet, lookup: dict) -> Target:
    old, new = candidate.old, candidate.new
    old_path, new_path = candidate.change.old_path, candidate.change.new_path
    removed, added = candidate.removed, candidate.added
    old_id = head_id = None
    if new or added:
        focus = added[0] if added else new.start
        head_id = evidence.add(
            "head", new_path, new.start if new else focus, new.end if new else added[-1], focus
        )
    if old or removed:
        focus = removed[0] if removed else old.start
        old_id = evidence.add(
            "base", old_path, old.start if old else focus, old.end if old else removed[-1], focus
        )
    revision = "head" if head_id else "base"
    symbol, path = (new, new_path) if revision == "head" else (old, old_path)
    file = evidence.snapshots[revision].files[path]
    callers = []
    test = None
    selected_calls = []
    graph = lookup[revision]
    if symbol:
        call_index = graph.callers
        matches = sorted(
            call_index.get(symbol.qualified_name, ()),
            key=lambda item: (
                not item[1].consumed,
                item[0] == path,
                item[1].owner is None,
                item[0],
                item[1].line,
            ),
        )
        seen = set()
        indirect_tests = []
        for caller_path, call in matches:
            if caller_path == path and call.owner == symbol:
                continue
            key = (caller_path, call.owner or call.line)
            if key in seen:
                continue
            seen.add(key)
            is_test = call.owner and call.owner.is_test
            if (is_test and test) or (not is_test and len(callers) == 2):
                continue
            start = call.owner.start if call.owner else call.line
            end = call.owner.end if call.owner else call.end
            identifier = evidence.add(revision, caller_path, start, end, call.line)
            selected_calls.append((identifier, caller_path, call, head_id or old_id))
            if is_test:
                test = identifier
            else:
                callers.append(identifier)
                if call.owner:
                    indirect_tests.extend(
                        (test_path, test_call, identifier)
                        for test_path, test_call in call_index.get(call.owner.qualified_name, ())
                        if test_call.owner and test_call.owner.is_test
                    )
        if not test and indirect_tests:
            test_path, call, caller_id = min(
                indirect_tests, key=lambda item: (item[0], item[1].line)
            )
            test = evidence.add(revision, test_path, call.owner.start, call.owner.end, call.line)
            selected_calls.append((test, test_path, call, caller_id))
    calls = []
    for identifier, caller_path, call, callee_id in selected_calls:
        binding = None
        if call.import_span:
            start, end = call.import_span
            binding = evidence.add(revision, caller_path, start, end, start)
        calls.append(CallLink(identifier, call.line, callee_id, binding, call.receiver))
    dependencies = []
    if symbol:
        for dependency_path, dependency in graph.callees(file.index, symbol):
            if dependency != symbol:
                dependencies.append(
                    evidence.add(
                        revision,
                        dependency_path,
                        dependency.start,
                        dependency.end,
                        dependency.start,
                    )
                )
            if len(dependencies) == 2:
                break
    unresolved = tuple(
        sorted(
            {
                call.line
                for call in file.index.calls
                if call.target is None
                and call.owner == symbol
                and (symbol or call.line in (added if revision == "head" else removed))
            }
        )
    )
    routes = ()
    if old and new and (old_id or head_id):
        routes = changed_routes(
            evidence.snapshots["base"].files[old_path],
            evidence.snapshots["head"].files[new_path],
            old,
            new,
            removed,
            added,
        )
    return Target(
        symbol.qualified_name if symbol else "<module>",
        path,
        revision,
        added,
        removed,
        head_id or old_id,
        old_id,
        tuple(callers),
        test,
        unresolved,
        bool(old and new and old.signature != new.signature),
        old.return_shapes if old else (),
        new.return_shapes if new else (),
        tuple(calls),
        tuple(dependencies),
        _previous_region(candidate, evidence),
        routes,
    )


def build_context(
    source: RevisionSource,
    *,
    counter: TokenCounter | None = None,
    cache: SymbolCache | None = None,
    max_files: int = MAX_FILES,
    max_bytes: int = MAX_BYTES,
) -> ContextReport:
    if not 1 <= max_files <= MAX_FILES or not 1 <= max_bytes <= MAX_BYTES:
        raise ValueError("Index limits must be positive and within the milestone caps")
    cache = cache or SymbolCache()
    base = Snapshot(source, source.merge_base, max_files, max_bytes, cache)
    head = Snapshot(source, source.head, max_files, max_bytes, cache)
    changed = [file for page in source.changed_pages() for file in page]
    # Bind each path and its patch to a single change in the pinned comparison.
    if len({item.path for item in changed}) != len(changed):
        raise ValueError("Duplicate changed path")
    changed.sort(key=lambda item: item.path)
    changes = tuple(_inspect(change, base, head) for change in changed)
    diagnostics, lint_partial = introduced_diagnostics(changes, base, head)
    base.finish({item.old_path for item in changed if item.old_path})
    head.finish({item.new_path for item in changed if item.new_path})
    typed, pyright_status = pyright_diagnostics(changes, base, head)
    lookup = {"base": Dependencies(base), "head": Dependencies(head)}
    candidates = [
        candidate
        for change in changes
        if change.status == "reviewed"
        for candidate in _candidates(change, base, head)
    ]
    candidates.sort(key=lambda item: -item.score)
    probes = tuple(
        probe
        for candidate in candidates[:20]
        if candidate.old
        and candidate.new
        and candidate.change.new_path
        and (
            probe := differential_probe(
                candidate.change.new_path,
                candidate.old,
                candidate.new,
                base.files[candidate.change.old_path],
                head.files[candidate.change.new_path],
                candidate.added,
            )
        )
    )
    evidence = EvidenceSet(base, head, changes)
    targets = tuple(_target(candidate, evidence, lookup) for candidate in candidates)
    counter = counter or offline_counter()
    budget = pack_evidence(evidence.locations.values(), counter)
    model_budget = None
    if len(targets) > 1:
        # Give several changed symbols a base/head window before spending on long bodies.
        order = dict.fromkeys(
            ref
            for target in targets[:5]
            for ref in (target.definition, target.base_definition, target.previous_region)
            if ref
        )
        nearby = []
        for item in sorted(evidence.locations.values(), key=lambda item: item.id not in order):
            start, end = max(item.start, item.focus - 8), min(item.end, item.focus + 8)
            nearby.append(
                replace(
                    item,
                    start=start,
                    end=end,
                    lines=item.lines[start - item.start : end - item.start + 1],
                )
            )
        model_budget = pack_evidence(nearby, counter)
    counts = Counter(change.status for change in changes)
    indexing = {"base": base.stats(), "head": head.stats()}
    limited = {
        "file_limit",
        "byte_limit",
        "missing_blob",
        "syntax_error",
        "blob_size_mismatch",
        "invalid_source_encoding",
    }
    partial = bool(
        lint_partial
        or pyright_status in {"unavailable", "limited"}
        or counts.keys() - {"reviewed", "mechanical"}
        or any(limited.intersection(item["excluded"]) for item in indexing.values())
        or any(stage.omitted or stage.reduced for stage in (budget.review, budget.critique))
    )
    proofs = []
    proof_refs = set()
    for candidate in candidates[:20]:
        if not candidate.new:
            continue
        for proof in prove_imported_calls(
            candidate, base, head, lookup["head"].callers[candidate.new.qualified_name][:10]
        ):
            refs = tuple(
                evidence.add(revision, path, line, line, line)
                for revision, path, line in (
                    ("head", proof.path, proof.line),
                    ("base", proof.path, proof.base_line),
                    ("head", proof.caller_path, proof.caller_line),
                )
            )
            proof_refs.update(refs)
            proofs.append((proof, *refs))
    return ContextReport(
        source.merge_base,
        source.head,
        partial,
        changes,
        dict(sorted(counts.items())),
        indexing,
        targets,
        budget,
        (*diagnostics, *typed),
        pyright_status,
        probes,
        model_budget,
        tuple(proofs),
        tuple(item for item in evidence.locations.values() if item.id in proof_refs),
    )
