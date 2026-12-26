"""Reproduce each v0.2 holdout label against the pinned public source trees."""

import io
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from run_v02_holdout import MANIFEST

PROBES = {
    "pallets/click": (
        "click",
        "",
        "UnboundLocalError",
        """
from click import Path
assert Path(dir_okay=False, allow_dash=True).convert('-', None, None) == '-'
""",
    ),
    "python-attrs/attrs": (
        "src/attr",
        "src",
        "TypeError",
        """
from collections import namedtuple
from attr import asdict, ib, s
Point = namedtuple('Point', 'x y')
@s
class Record:
    value = ib()
assert asdict(Record(Point(1, 2)), retain_collection_types=True) == {'value': Point(1, 2)}
""",
    ),
    "pytest-dev/pluggy": (
        "src/pluggy",
        "src",
        "AssertionError",
        """
from pluggy import HookimplMarker, HookspecMarker, PluginManager
spec = HookspecMarker('holdout')
impl = HookimplMarker('holdout')
class Spec:
    @staticmethod
    @spec
    def apply(cls, item): ...
class Impl:
    @staticmethod
    @impl
    def apply(cls, item):
        return cls, item
manager = PluginManager('holdout')
manager.add_hookspecs(Spec)
assert manager.hook.apply.spec.argnames == ('cls', 'item')
manager.register(Impl())
assert manager.hook.apply(cls=1, item=2) == [(1, 2)]
""",
    ),
}


def main():
    cases = json.loads(MANIFEST.read_text(encoding="utf-8"))
    for case in cases:
        repo = case["repository"]
        package, prefix, expected, probe = PROBES[repo]
        source = Path(".local/historical") / repo.rsplit("/", 1)[1]
        for faulty in (True, False):
            reference = case["fix"] + ("^" if faulty else "")
            archive = subprocess.check_output(
                ["git", "-C", str(source), "archive", "--format=zip", reference, package]
            )
            with TemporaryDirectory(prefix="reviewpilot-oracle-") as directory:
                with ZipFile(io.BytesIO(archive)) as files:
                    files.extractall(directory)
                bootstrap = "import sys; sys.path.insert(0, sys.argv[1])\n"
                result = subprocess.run(
                    [sys.executable, "-I", "-c", bootstrap + probe, str(Path(directory) / prefix)],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
            observed = result.stderr.strip().splitlines()[-1] if result.stderr.strip() else ""
            if faulty and not (result.returncode and observed.startswith(expected)):
                raise SystemExit(
                    f"{case['id']}: faulty revision did not fail as expected: {observed}"
                )
            if not faulty and result.returncode:
                raise SystemExit(f"{case['id']}: fixed revision did not pass: {observed}")
            print(case["id"], "bug reproduced" if faulty else "fixed control passed")


if __name__ == "__main__":
    main()
