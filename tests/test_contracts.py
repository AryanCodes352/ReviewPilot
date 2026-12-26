from test_context import FixtureSource

from reviewpilot.context.pipeline import build_context
from reviewpilot.context.source import FileChange
from reviewpilot.review.contracts import check_contracts
from reviewpilot.review.fixture import FAKE_COUNTER


def analyze(base, head, caller):
    common = {"consumer.py": "from api import value\n\ndef run():\n    " + caller + "\n"}
    source = FixtureSource(
        common | {"api.py": base},
        common | {"api.py": head},
        [[FileChange("api.py", "api.py", derive_patch=True)]],
    )
    return check_contracts(build_context(source, counter=FAKE_COUNTER))


def test_new_required_argument_breaks_existing_call():
    findings, _ = analyze(
        "def value(x):\n    return x\n", "def value(x, y):\n    return x + y\n", "return value(2)"
    )
    assert [item.kind for item in findings] == ["signature_mismatch"]
    assert findings[0].caller_line == 4


def test_optional_argument_remains_compatible():
    findings, _ = analyze(
        "def value(x):\n    return x\n", "def value(x, y=1):\n    return x + y\n", "return value(2)"
    )
    assert not findings


def test_none_in_direct_arithmetic_and_guarded_use():
    base = "def value(x):\n    return 0\n"
    head = "def value(x):\n    return None\n"
    findings, _ = analyze(base, head, "return value(2) + 1")
    assert [item.kind for item in findings] == ["return_type_mismatch"]
    guarded, _ = analyze(base, head, "return (value(2) or 0) + 1")
    assert not guarded


def test_variadic_calls_are_explicitly_unsupported():
    findings, unsupported = analyze(
        "def value(x):\n    return x\n",
        "def value(x, y):\n    return x + y\n",
        "return value(*[2])",
    )
    assert not findings and any("dynamic arguments" in item for item in unsupported)
