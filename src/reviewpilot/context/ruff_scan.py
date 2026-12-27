import json
import os
import subprocess
import sysconfig
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

RULES = "F821,F823,B012,B025"
MAX_LINT_FILES = 24


@dataclass(frozen=True)
class Diagnostic:
    code: str
    path: str
    line: int
    message: str
    quote: str = ""
    inline: bool = False


def diagnostic(code, path, line, message, change, snapshot):
    lines = snapshot.files[path].lines
    if not 1 <= line <= len(lines):
        raise ValueError("Analyzer returned a line outside its source snapshot")
    return Diagnostic(
        code, path, line, message, lines[line - 1], change.patch.anchor("RIGHT", line)
    )


def _run_ruff(paths):
    executable = Path(sysconfig.get_path("scripts")) / ("ruff.exe" if os.name == "nt" else "ruff")
    if not paths:
        return []
    result = subprocess.run(
        [
            str(executable),
            "check",
            "--isolated",
            "--no-cache",
            "--target-version",
            "py312",
            "--select",
            RULES,
            "--output-format",
            "json",
            "--",
            *map(str, paths),
        ],
        capture_output=True,
        check=False,
        timeout=10,
        encoding="utf-8",
    )
    if result.returncode not in {0, 1}:
        raise ValueError("Ruff did not complete")
    return json.loads(result.stdout)


def introduced_diagnostics(changes, base, head):
    eligible = [change for change in changes if change.status == "reviewed" and change.new_path]
    if not eligible:
        return (), False
    found = []
    try:
        with TemporaryDirectory(prefix="reviewpilot-ruff-") as directory:
            paths = []
            sources = {}
            for index, change in enumerate(eligible[:MAX_LINT_FILES]):
                for revision, original, snapshot in (
                    ("base", change.old_path, base),
                    ("head", change.new_path, head),
                ):
                    if original:
                        path = Path(directory) / f"{index}-{revision}.py"
                        path.write_text(snapshot.files[original].text, encoding="utf-8")
                        paths.append(path)
                        sources[path.name] = index, revision
            baseline = Counter()
            after = []
            for row in _run_ruff(paths):
                if row["code"] not in RULES.split(","):
                    continue
                index, revision = sources[Path(row["filename"]).name]
                signature = (index, row["code"], row["message"])
                if revision == "base":
                    baseline[signature] += 1
                else:
                    after.append((signature, row["location"]["row"]))
            # Consume pre-existing reports before considering added lines in the head.
            for (index, code, message), line in sorted(
                after,
                key=lambda item: (
                    bool(eligible[item[0][0]].patch.anchor("RIGHT", item[1])),
                    item[1],
                ),
            ):
                signature = (index, code, message)
                change = eligible[index]
                if baseline[signature]:
                    baseline[signature] -= 1
                else:
                    found.append(diagnostic(code, change.new_path, line, message, change, head))
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, UnicodeError):
        return (), True
    return tuple(sorted(found, key=lambda item: (item.path, item.line, item.code))), (
        len(eligible) > MAX_LINT_FILES
    )
