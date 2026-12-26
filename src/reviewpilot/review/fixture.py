import json
from hashlib import sha256
from pathlib import Path

from reviewpilot.context.budget import TokenCounter
from reviewpilot.context.source import Blob, FileChange
from reviewpilot.review.provider import FakeProvider, ModelResponse, Usage

FIXTURE_DIGEST = "c38898b4bd6935eb685ed2ad1b4e8e19e8072c5e2b95c6753c4d8e88ec497894"
FAKE_COUNTER = TokenCounter("scripted_test_units", lambda text: (len(text.encode()) + 3) // 4)


class CartFixture:
    merge_base = "cart-fixture-base"
    head = "cart-fixture-head"

    def __init__(self, path: Path):
        data = json.loads(path.read_text(encoding="utf-8"))
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        if sha256(canonical).hexdigest() != FIXTURE_DIGEST:
            raise ValueError("Cart fixture contents do not match the pinned public sample")
        self._blobs = {}
        self._trees = {
            revision: self._tree(data["common"] | data[side])
            for revision, side in ((self.merge_base, "base"), (self.head, "head"))
        }
        self._pages = tuple(tuple(FileChange(**item) for item in page) for page in data["pages"])

    def _tree(self, sources):
        entries = {}
        for path, source in sources.items():
            blob = source.encode()
            sha = sha256(blob).hexdigest()
            self._blobs[sha] = blob
            entries[path] = Blob(sha, len(blob))
        return entries

    def tree(self, revision):
        return self._trees[revision]

    def changed_pages(self):
        return iter(self._pages)

    def read_blob(self, sha):
        return self._blobs[sha]


def fake_fixture_provider(
    *, caller_line: int = 4, caller_quote: str = "return subtotal(items) + shipping"
) -> FakeProvider:
    anchor = {"evidence_id": "E1", "line": 3, "quote": "return None"}
    caller = {"evidence_id": "E3", "line": caller_line, "quote": caller_quote}
    finding = {
        "category": "wrong_result",
        "title": "Empty carts break checkout",
        "trigger": "Call checkout_total with no items and numeric shipping.",
        "code_path": "cart_total returns None and checkout_total adds it to shipping.",
        "consequence": "Checkout raises TypeError for an empty cart.",
        "regression_test": "Assert checkout_total([], 5) == 5.",
        "anchor": anchor,
        "evidence": [caller],
        "severity": 7,
        "confidence": 9,
    }
    verdict = {
        "candidate": 1,
        "decision": "supported",
        "reason": "On head the checkout adds None to shipping; on base it adds zero.",
        "evidence": [anchor, caller],
        "severity": 7,
        "confidence": 9,
    }
    return FakeProvider(
        ModelResponse(json.dumps({"findings": [finding]}), Usage(900, 140)),
        ModelResponse(json.dumps({"verdicts": [verdict]}), Usage(970, 110)),
    )
