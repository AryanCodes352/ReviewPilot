import json
import os
import subprocess
import sys
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from reviewpilot.context import pipeline
from reviewpilot.context.budget import Evidence, offline_counter, pack_evidence
from reviewpilot.context.diff import PatchError, parse_patch
from reviewpilot.context.git_source import GitSource
from reviewpilot.context.pipeline import SymbolCache, build_context
from reviewpilot.context.source import Blob, FileChange, local_patch, source_lines
from reviewpilot.context.symbols import index_python

FIXTURE = Path(__file__).parent / "fixtures" / "cart_context.json"


class FixtureSource:
    merge_base = "fixture-base"
    head = "fixture-head"

    def __init__(self, base, head, pages):
        self.blobs = {}
        self.trees = {self.merge_base: self._tree(base), self.head: self._tree(head)}
        self.pages = pages
        self.read = []
        self.pages_read = 0

    def _tree(self, sources):
        tree = {}
        for path, data in sources.items():
            data = data.encode() if isinstance(data, str) else data
            sha = sha256(data).hexdigest()
            self.blobs[sha] = data
            tree[path] = Blob(sha, len(data))
        return tree

    def tree(self, revision):
        return self.trees[revision]

    def read_blob(self, sha):
        self.read.append(sha)
        return self.blobs[sha]

    def changed_pages(self):
        for page in self.pages:
            self.pages_read += 1
            yield page


@pytest.fixture
def cart():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    pages = [[FileChange(**item) for item in page] for page in data["pages"]]
    return FixtureSource(data["common"] | data["base"], data["common"] | data["head"], pages)


def test_fixture_retrieves_exact_definition_callers_and_transitive_test(cart):
    report = build_context(cart)
    assert cart.pages_read == 2
    assert report.partial
    assert report.changed_counts == {
        "build_output": 1,
        "generated": 2,
        "lockfile": 1,
        "reviewed": 1,
        "unsupported_language": 1,
        "vendored": 1,
    }
    (target,) = report.targets
    assert target.qualified_name == "shop.cart.cart_total"
    assert target.changed_lines == target.deleted_lines == (3,)
    evidence = {item.id: item for item in report.budget.review.evidence}
    assert evidence[target.definition].lines[2] == "        return None"
    assert evidence[target.base_definition].lines[2] == "        return 0"
    assert {(evidence[key].path, evidence[key].focus) for key in target.callers} == {
        ("src/shop/checkout.py", 4),
        ("src/shop/receipt.py", 4),
    }
    assert evidence[target.test].path == "tests/test_checkout.py"
    assert evidence[target.test].focus == 4
    assert "checkout_total([], 5) == 5" in evidence[target.test].render()
    patch = next(change.patch for change in report.changes if change.new_path == target.path)
    assert patch.anchor("LEFT", 3) and patch.anchor("RIGHT", 3)
    assert not patch.anchor("RIGHT", 4)
    assert report.budget.review.evidence_tokens > 0


def test_ruff_reports_only_new_diagnostics_on_exact_added_lines():
    path = "src/demo.py"
    before = "def total():\n    return existing_typo\n"
    after = "def total():\n    return existing_typo + new_typo\n"
    comparison = FixtureSource(
        {path: before}, {path: after}, [[FileChange(path, path, derive_patch=True)]]
    )
    context = build_context(comparison)
    (diagnostic,) = context.diagnostics
    assert (diagnostic.code, diagnostic.path, diagnostic.line) == ("F821", path, 2)
    assert "new_typo" in diagnostic.message


def test_reexport_caller_and_direct_dependency_are_traced():
    target = "src/pkg/core.py"
    before = "from .helpers import scale\n\ndef value(x):\n    return scale(x) + 1\n"
    after = before.replace("+ 1", "+ 2")
    shared = {
        "src/pkg/__init__.py": "from .core import value\n",
        "src/pkg/helpers.py": ("def scale(x):\n    return x * 3\n"),
        "tests/test_core.py": (
            "from pkg import value\n\ndef test_value():\n    assert value(1) == 4\n"
        ),
    }
    context = build_context(
        FixtureSource(
            shared | {target: before},
            shared | {target: after},
            [[FileChange(target, target, derive_patch=True)]],
        )
    )
    (symbol,) = context.targets
    evidence = {item.id: item for item in context.budget.review.evidence}
    assert evidence[symbol.test].path == "tests/test_core.py"
    assert [evidence[key].path for key in symbol.dependencies] == ["src/pkg/helpers.py"]


def test_bounded_behavior_probe_reports_only_a_new_exception():
    path = "src/amount.py"
    before = (
        "def divide(items: int):\n    if items == 0:\n        return 0\n    return 12 // items\n"
    )
    after = "def divide(items: int):\n    return 10 // items\n"
    diff = [[FileChange(path, path, derive_patch=True)]]
    context = build_context(FixtureSource({path: before}, {path: after}, diff))
    (probe,) = context.probes
    assert (probe.argument, probe.line, probe.error) == (0, 2, "ZeroDivisionError")
    assert probe.test == "assert divide(0) == 0"
    unsupported = after.replace("10 // items", "external_call(items)")
    assert not build_context(FixtureSource({path: before}, {path: unsupported}, diff)).probes


def test_extracted_method_retrieves_prior_region_and_lexical_receiver():
    path = "src/worker.py"
    before = (
        "class Worker:\n    def run(self, x):\n        if x < 0:\n"
        "            return 0\n        return x + 1\n"
    )
    after = before.replace("def run(self, x):", "def _calculate(self, x):") + (
        "\n    def run(self, x):\n        return self._calculate(x)\n"
    )
    source = FixtureSource(
        {path: before}, {path: after}, [[FileChange(path, path, derive_patch=True)]]
    )
    result = build_context(source)
    helper = next(
        target for target in result.targets if target.qualified_name.endswith("._calculate")
    )
    evidence = {item.id: item for item in result.budget.review.evidence}
    assert helper.base_definition is None
    assert "return x + 1" in evidence[helper.previous_region].render()
    assert any(
        link.receiver and "self._calculate(x)" in evidence[link.caller].render()
        for link in helper.calls
    )


@pytest.mark.skipif(not os.environ.get("REVIEWPILOT_PYRIGHT_JS"), reason="Pyright is optional")
def test_pyright_finds_only_a_new_typed_return_error():
    path = "src/typed.py"
    before = "def example() -> int:\n    return 3\n"
    after = 'def example() -> int:\n    return "invalid"\n'
    diff = [[FileChange(path, path, derive_patch=True)]]
    context = build_context(FixtureSource({path: before}, {path: after}, diff))
    assert context.pyright == "ran"
    assert [(d.code, d.line) for d in context.diagnostics] == [("pyright_reportReturnType", 2)]


def test_direct_test_wins_and_callers_are_limited_to_two():
    shared = {
        f"caller_{number}.py": "from cart import total\n\ndef caller():\n    return total([])\n"
        for number in range(3)
    }
    shared["tests/test_direct.py"] = (
        "from cart import total\n\ndef test_direct():\n    assert total([]) == 0\n"
    )
    shared["tests/test_indirect.py"] = (
        "from caller_0 import caller\n\ndef test_indirect():\n    assert caller() == 0\n"
    )
    report = build_context(
        FixtureSource(
            shared | {"cart.py": "def total(items):\n    return 0\n"},
            shared | {"cart.py": "def total(items):\n    return None\n"},
            [[FileChange("cart.py", "cart.py", derive_patch=True)]],
        )
    )
    (target,) = report.targets
    excerpts = {item.id: item for item in report.budget.review.evidence}
    assert [excerpts[item].path for item in target.callers] == ["caller_0.py", "caller_1.py"]
    assert excerpts[target.test].path == "tests/test_direct.py"


def test_multihunk_line_maps_ranges_and_eof():
    patch = parse_patch(
        "@@ -3,2 +3,3 @@ title\n a\n-b\n+c\n+d\n"
        "@@ -9,1 +10,0 @@\n-final\n\\ No newline at end of file\n",
        additions=2,
        deletions=2,
    )
    assert [(row.old, row.new) for row in patch.hunks[0].lines] == [
        (3, 3),
        (4, None),
        (None, 4),
        (None, 5),
    ]
    assert patch.anchor("RIGHT", 5, 3)
    assert not patch.anchor("RIGHT", 5, 2)
    assert patch.anchor("LEFT", 9)
    assert not patch.anchor("LEFT", 9, 4)
    assert not patch.anchor("RIGHT", 9)


@pytest.mark.parametrize("patch", ["@@ -1,2 +1,2 @@\n-x\n+y", "@@ -0 +1 @@\n-x\n+y", "garbage"])
def test_malformed_ranges_are_rejected(patch):
    with pytest.raises(PatchError):
        parse_patch(patch)


def test_whole_hunk_omission_is_detected_from_blobs():
    old = "first\n" + "same\n" * 20 + "last"
    new = "new_first\n" + "same\n" * 20 + "new_last"
    complete = local_patch(old, new)
    patch = parse_patch(complete)
    patch.verify(
        source_lines(old), source_lines(new), old_final_newline=False, new_final_newline=False
    )
    last_hunk = complete.rfind("\n@@")
    partial = parse_patch(complete[:last_hunk])
    with pytest.raises(PatchError, match="omits changed lines"):
        partial.verify(source_lines(old), source_lines(new))


@pytest.mark.parametrize(
    ("patch", "reason"),
    [
        (None, "missing_patch"),
        ("@@ -1 +1 @@\n-not-the-base\n+not-the-head", "invalid_or_truncated_patch"),
    ],
)
def test_unverified_patch_does_not_produce_evidence(cart, patch, reason):
    cart.pages[0][0] = replace(cart.pages[0][0], patch=patch)
    report = build_context(cart)
    assert report.partial and report.changed_counts[reason] == 1
    assert not report.targets and not report.budget.review.evidence


def test_newline_only_patch_verifies_and_preserves_marker():
    old, new = "amount = 9", "amount = 9\n"
    patch = parse_patch(local_patch(old, new))
    patch.verify(source_lines(old), source_lines(new), old_final_newline=False)
    assert patch.hunks[0].lines[0].no_newline
    with pytest.raises(PatchError, match="newline"):
        parse_patch("").verify(source_lines(old), source_lines(new), old_final_newline=False)


def test_deleted_file_has_only_left_anchors_and_base_evidence():
    old = "def goodbye():\n    return None\n"
    report = build_context(
        FixtureSource(
            {"deleted.py": old},
            {},
            [[FileChange("deleted.py", None, derive_patch=True)]],
        )
    )
    (target,) = report.targets
    assert target.revision == "base" and not target.changed_lines
    assert target.deleted_lines == (1, 2)
    (change,) = report.changes
    assert change.patch.anchor("LEFT", 2, 1)
    assert not change.patch.anchor("RIGHT", 2)
    assert report.budget.review.evidence[0].lines == ("def goodbye():", "    return None")


def test_filters_binary_mechanical_and_invalid_python():
    old = "def total():\n    return 0\n"
    head = {
        "formatted.py": "# comment\ndef total( ):\n  return 0\n",
        "binary.py": b"\x00binary",
        "broken.py": "def incomplete(\n",
        "encoded.py": b"# coding: latin-1\nlabel = 'caf\xe9'\n",
    }
    changes = [FileChange("formatted.py", "formatted.py", derive_patch=True)]
    changes.extend(
        FileChange(None, path, derive_patch=True) for path in head if path != "formatted.py"
    )
    result = build_context(FixtureSource({"formatted.py": old}, head, [changes]))
    assert result.changed_counts == {"binary": 1, "mechanical": 1, "reviewed": 1, "syntax_error": 1}
    assert result.partial
    assert result.budget.review.evidence[0].lines[-1] == "label = 'café'"


def test_changed_definitions_rank_behavioral_risk_and_keep_exact_span():
    old = "def a_label():\n    return 'old'\n\ndef price_total(items):\n    return sum(items)\n"
    new = old.replace("'old'", "'new'").replace("sum(items)", "sum(items) + 1")
    report = build_context(
        FixtureSource(
            {"buy.py": old}, {"buy.py": new}, [[FileChange("buy.py", "buy.py", derive_patch=True)]]
        )
    )
    assert [target.qualified_name for target in report.targets] == [
        "buy.price_total",
        "buy.a_label",
    ]
    first = report.budget.review.evidence[0]
    assert (first.start, first.end, first.focus) == (4, 5, 5)


def test_ast_indexes_async_decorated_methods_and_ignores_dynamic_and_shadowed_calls():
    index = index_python(
        "src/shop/test_sample.py",
        (
            "from .cart import cart_total as subtotal\n"
            "class TestCart:\n"
            "    @decorate\n"
            "    async def test_price(self, object_provider):\n"
            "        await subtotal([])\n"
            "        object_provider.subtotal([])\n"
            "    def test_shadow(self, subtotal):\n"
            "        subtotal([])\n"
        ),
    )
    first, second = index.symbols
    assert (first.qualified_name, first.start, first.end) == (
        "shop.test_sample.TestCart.test_price",
        3,
        6,
    )
    assert first.is_test and second.is_test
    assert index.imports == ("shop.cart.cart_total",)
    assert [(call.line, call.target) for call in index.calls] == [
        (5, "shop.cart.cart_total"),
        (6, None),
        (8, None),
    ]


def test_changed_dynamic_dispatch_is_reported_unresolved():
    text = "def total(provider):\n    return provider.total()\n"
    report = build_context(
        FixtureSource(
            {},
            {"plugin.py": text},
            [[FileChange(None, "plugin.py", derive_patch=True)]],
        )
    )
    assert report.targets[0].unresolved_call_lines == (2,)


def test_index_caps_are_per_revision_and_cache_contains_metadata(cart, monkeypatch):
    calls = []
    original = pipeline.index_python

    def tracked(path, text):
        calls.append(path)
        return original(path, text)

    monkeypatch.setattr(pipeline, "index_python", tracked)
    cache = SymbolCache()
    report = build_context(cart, max_files=2, cache=cache)
    assert all(stats["files_read"] == 2 for stats in report.indexing.values())
    assert all(stats["excluded"]["file_limit"] > 0 for stats in report.indexing.values())
    first_run = tuple(calls)
    assert first_run
    build_context(cart, max_files=2, cache=cache)
    assert tuple(calls) == first_run
    report = build_context(cart, max_bytes=20)
    assert report.changed_counts["byte_limit"] >= 1
    assert all(stats["bytes_read"] <= 20 for stats in report.indexing.values())


def test_budget_reserves_input_and_completion_caps_and_skips_huge_lines(monkeypatch):
    monkeypatch.delenv("TIKTOKEN_ENCODINGS_BASE", raising=False)
    counter = offline_counter()
    assert counter.count("é") == 2
    line = "x" * 90
    long_block = tuple(line for _ in range(40))
    evidence = [
        Evidence("E1", "head", "cart.py", 1, 40, 20, long_block),
        Evidence("E2", "base", "cart.py", 1, 1, 1, ("é" * 2000,)),
        Evidence("E3", "head", "other.py", 1, 1, 1, ("return 1",)),
    ]
    budget = pack_evidence(evidence, counter)
    for stage in (budget.review, budget.critique):
        assert stage.reduced == ("E1",)
        assert stage.omitted == ("E2",)
        snippet = stage.evidence[0]
        assert snippet.start <= snippet.focus <= snippet.end
        assert snippet.lines == long_block[snippet.start - 1 : snippet.end]
        assert counter.count(stage.render()) == stage.evidence_tokens
        assert stage.evidence_tokens + stage.margin + stage.overhead <= stage.input_limit
    assert (
        sum(
            stage.input_limit + stage.completion_limit for stage in (budget.review, budget.critique)
        )
        == 7000
    )
    assert sum(stage.file_tokens["cart.py"] for stage in (budget.review, budget.critique)) <= 1200


@pytest.mark.skipif(not os.environ.get("TIKTOKEN_ENCODINGS_BASE"), reason="Local vocab is optional")
def test_harmony_counts_literal_source_and_rendered_evidence(cart):
    counter = offline_counter()
    assert counter.unit == "o200k_harmony"
    assert counter.count("return 0") == 3
    assert counter.count("<|end|>") > 1
    budget = build_context(cart, counter=counter).budget
    assert budget.review.evidence_tokens == counter.count(budget.review.render())
    assert budget.critique.evidence_tokens == counter.count(budget.critique.render())


def test_local_git_comparison_pins_merge_base_and_exposes_cli(tmp_path):
    def git(*args):
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-b", "base")
    git("config", "user.email", "reviewpilot@example.invalid")
    git("config", "user.name", "ReviewPilot test")
    git("config", "core.autocrlf", "false")
    old = "def price():\n    return 1\n"
    (tmp_path / "cart.py").write_text(old, encoding="utf-8")
    (tmp_path / "old_name.py").write_text("value = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "initial fixture")
    ancestor = git("rev-parse", "HEAD")
    git("branch", "pr")
    (tmp_path / "base_only.py").write_text("raise RuntimeError()\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "advance base")
    git("checkout", "pr")
    # Source containing a raise proves the checkout is indexed without importing it.
    new = "raise RuntimeError('must not execute')\n\ndef price():\n    return 2\n"
    (tmp_path / "cart.py").write_text(new, encoding="utf-8")
    (tmp_path / "generated").mkdir()
    (tmp_path / "generated" / "item.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "asset.png").write_bytes(b"\x00binary image fixture")
    git("mv", "old_name.py", "new_name.py")
    git("add", ".")
    git("commit", "-m", "change fixture")
    source = GitSource(tmp_path, "base", "pr", page_size=1)
    pages = list(source.changed_pages())
    assert [len(page) for page in pages] == [1, 1, 1, 1]
    assert any(
        page[0].old_path == "old_name.py" and page[0].new_path == "new_name.py" for page in pages
    )
    (tmp_path / "cart.py").write_text("dirty change\n", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "reviewpilot.context.cli",
            "--repo",
            str(tmp_path),
            "--base",
            "base",
            "--head",
            "pr",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    report = json.loads(result.stdout)
    assert report["merge_base"] == ancestor
    assert report["head"] == git("rev-parse", "pr")
    assert report["changed_counts"] == {"binary": 1, "generated": 1, "mechanical": 1, "reviewed": 1}
    assert "        return 2" not in result.stdout
    assert "    return 2" in result.stdout
