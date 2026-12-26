"""Compare a fixed set of Pyright diagnostics on isolated source snapshots."""

import json
import os
import subprocess
from collections import Counter
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from reviewpilot.context.ruff_scan import Diagnostic

RULES = {
    "reportArgumentType",
    "reportCallIssue",
    "reportOptionalMemberAccess",
    "reportOptionalOperand",
    "reportReturnType",
    "reportUnboundVariable",
}


def _safe(path):
    parts = PurePosixPath(path).parts
    return bool(parts) and all(
        part not in {".", "..", "/"} and all(char not in part for char in "\\:<>") for part in parts
    )


def _scan(root, processor, files, paths):
    root.mkdir()
    for path, item in files.items():
        if not _safe(path) or item.index is None:
            continue
        target = root.joinpath(*PurePosixPath(path).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(item.text, encoding="utf-8")
    included = [path for path in paths if _safe(path) and (root / path).is_file()]
    if not included:
        return []
    config = root / "pyrightconfig.json"
    config.write_text(
        json.dumps(
            {
                "include": included,
                "extraPaths": ["src"],
                "pythonVersion": "3.12",
                "typeCheckingMode": "off",
                "useLibraryCodeForTypes": False,
                **dict.fromkeys(RULES, "error"),
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        ["node", str(processor), "--project", str(config), "--outputjson"],
        cwd=root,
        capture_output=True,
        timeout=12,
        encoding="utf-8",
        check=False,
    )
    if result.returncode not in (0, 1):
        raise ValueError("Pyright did not complete")
    return [
        (
            Path(item["file"]).resolve().relative_to(root).as_posix(),
            item["rule"],
            item["range"]["start"]["line"] + 1,
            item["message"].splitlines()[0],
        )
        for item in json.loads(result.stdout)["generalDiagnostics"]
        if item.get("rule") in RULES
    ]


def introduced_diagnostics(changes, base, head):
    configured = os.environ.get("REVIEWPILOT_PYRIGHT_JS")
    if not configured:
        return (), "disabled"
    entry = Path(configured).resolve()
    eligible = [row for row in changes if row.status == "reviewed" and row.new_path]
    if not eligible:
        return (), "not_needed"
    limited = eligible[:24]
    try:
        with TemporaryDirectory(prefix="reviewpilot-types-") as directory:
            root = Path(directory).resolve()
            before = _scan(
                root / "base", entry, base.files, [r.old_path for r in limited if r.old_path]
            )
            after = _scan(root / "head", entry, head.files, [r.new_path for r in limited])
    except (OSError, ValueError, subprocess.TimeoutExpired, KeyError):
        return (), "unavailable"
    changes_by_path = {row.new_path: row for row in limited}
    counts = Counter((path, rule, message) for path, rule, _, message in before)
    diagnostics = []
    for path, rule, line, message in sorted(
        after,
        key=lambda row: (
            bool(
                row[0] in changes_by_path and changes_by_path[row[0]].patch.anchor("RIGHT", row[2])
            ),
            row[0],
            row[2],
        ),
    ):
        changed = changes_by_path.get(path)
        if not changed:
            continue
        key = (changed.old_path, rule, message)
        if counts[key]:
            counts[key] -= 1
        elif changed.patch.anchor("RIGHT", line):
            diagnostics.append(Diagnostic(f"pyright_{rule}", path, line, message))
    return tuple(diagnostics), "limited" if len(limited) < len(eligible) else "ran"
