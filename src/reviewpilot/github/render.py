import ast
import html
import re
from hashlib import sha256

from reviewpilot.context.diff import PatchError, parse_patch
from reviewpilot.context.source import SourceError, decode_source, source_lines
from reviewpilot.github.client import PullSource


def text(value: str) -> str:
    escaped = html.escape(" ".join(value.split()), quote=False).replace("@", "&#64;")
    # User/model strings never introduce a link, formatting, a table cell, or an HTML marker.
    return re.sub(r"[\\`*_{}\[\]()|~]", r"\\\g<0>", escaped)


def marker(kind: str, value) -> str:
    return f"<!-- reviewpilot:{kind}:{value} -->"


def marked(comment, value: str) -> bool:
    return value in (comment.get("body") or "").splitlines()


def plan_key(*parts) -> str:
    return sha256(":".join(map(str, parts)).encode()).hexdigest()


def location(source: PullSource, path: str):
    change = next(
        (item for page in source.changed_pages() for item in page if item.new_path == path), None
    )
    if not change or not change.patch:
        return None
    tree = source.tree(source.head)
    blob = tree.get(path)
    if not blob or not blob.regular or blob.size > 2_000_000 or not path.endswith(".py"):
        return None
    old_blob = source.tree(source.merge_base).get(change.old_path) if change.old_path else None
    if change.old_path and (not old_blob or not old_blob.regular or old_blob.size > 2_000_000):
        return None
    try:
        raw = source.read_blob(blob.sha)
        old_raw = source.read_blob(old_blob.sha) if old_blob else b""
        if len(raw) != blob.size or (old_blob and len(old_raw) != old_blob.size):
            return None
        file, old = decode_source(raw), decode_source(old_raw)
        patch = parse_patch(change.patch, additions=change.additions, deletions=change.deletions)
        before, after = source_lines(old), source_lines(file)
        patch.verify(
            before,
            after,
            old_final_newline=old.endswith("\n"),
            new_final_newline=file.endswith("\n"),
        )
    except (SourceError, PatchError):
        return None
    return patch, after, file.endswith("\n")


def suggestion(data: dict, current) -> str | None:
    if not current or not data.get("replacement"):
        return None
    patch, lines, final_newline = current
    first, last = data["start"], data["line"]
    expected, replacement = data["expected"], data["replacement"]
    if (
        not patch.anchor("RIGHT", last, first)
        or lines[first - 1 : last] != tuple(expected)
        or not 1 <= len(replacement) <= 8
        or any(
            "\n" in line or "\r" in line or "```" in line or "\x00" in line for line in replacement
        )
    ):
        return None
    updated = "\n".join((*lines[: first - 1], *replacement, *lines[last:]))
    try:
        ast.parse(updated + ("\n" if final_newline else ""))
    except (SyntaxError, RecursionError):
        return None
    return "```suggestion\n" + "\n".join(replacement) + "\n```"


def make_findings(context, report, source, previous):
    excerpts = {
        (item.id, line): item
        for item in (
            *context.budget.review.evidence,
            *context.budget.critique.evidence,
            *context.proof_evidence,
        )
        for line in range(item.start, item.end + 1)
    }
    rows = []
    inline = []
    seen = set(previous)
    for note in report.diagnostic_notes:
        item = note.diagnostic
        label = item.code.replace("pyright_", "Pyright ")
        message = f"{label} · {item.message}"
        if note.explanation:
            message += f" AI explanation: {note.explanation}"
        if note.suggested_fix:
            message += f" Proposed fix for review: {note.suggested_fix}"
        rows.append((f"{item.path} L{item.line}", message, 10))
        if not item.inline or len(inline) >= 3:
            continue
        current = location(source, item.path)
        if (
            not current
            or not current[0].anchor("RIGHT", item.line)
            or current[1][item.line - 1] != item.quote
        ):
            continue
        fingerprint = plan_key(item.code, item.path, item.line, item.quote, item.message)
        if fingerprint in seen:
            continue
        inline.append(
            {
                "fingerprint": fingerprint,
                "path": item.path,
                "line": item.line,
                "start": item.line,
                "expected": [item.quote],
                "replacement": [],
                "details": text(message),
                "test": "Run the same analyzer again and confirm the diagnostic is resolved.",
                "title": text(f"{label} · Introduced diagnostic"),
            }
        )
        seen.add(fingerprint)
    for accepted in report.findings:
        finding, anchor = accepted.finding, accepted.location
        references = tuple(
            dict.fromkeys(
                f"{excerpts[(cite.evidence_id, cite.line)].path} L{cite.line}"
                for cite in accepted.verified_evidence
                if (cite.evidence_id, cite.line) in excerpts
            )
        )
        details = (finding.code_path, finding.consequence)
        if accepted.explanation_lead == "impact":
            details = details[::-1]
        explanation = " ".join(map(text, details))
        if accepted.suggested_fix:
            explanation += " Suggested fix: " + text(accepted.suggested_fix)
        if references:
            explanation += " Evidence: " + ", ".join(map(text, references)) + "."
        rows.append((f"{anchor.path} L{anchor.line}", finding.title, accepted.confidence))
        if len(inline) >= 3 or anchor.side != "RIGHT":
            continue
        current = location(source, anchor.path)
        if not current or not current[0].anchor("RIGHT", anchor.line):
            continue
        exact = current[1][anchor.line - 1]
        if exact.strip() != finding.anchor.quote:
            continue
        target = next(
            (item for item in context.targets if item.definition == finding.anchor.evidence_id),
            None,
        )
        fingerprint = plan_key(
            finding.category,
            anchor.path,
            target.qualified_name if target else "",
            exact.strip(),
            *sorted({cite.quote.strip() for cite in accepted.verified_evidence}),
        )
        if fingerprint in seen:
            continue
        # Offer the previous integer zero only for a verified None-to-arithmetic regression.
        # Other corrections remain prose unless a separately validated edit is available.
        numeric_use = bool(
            target
            and any(
                cite.evidence_id in target.callers and re.search(r"\)\s*[+*%-]", cite.quote)
                for cite in accepted.verified_evidence
            )
        )
        prior_zero = bool(
            target
            and any(
                (base_line := excerpts.get((target.base_definition, number)))
                and base_line.lines[number - base_line.start].strip() == "return 0"
                for number in target.deleted_lines
            )
        )
        replacement = (
            [exact.replace("None", "0", 1)]
            if not accepted.suggested_fix
            and numeric_use
            and prior_zero
            and exact.strip() == "return None"
            else []
        )
        data = {
            "fingerprint": fingerprint,
            "path": anchor.path,
            "line": anchor.line,
            "start": anchor.line,
            "expected": [exact],
            "replacement": replacement,
            "details": explanation,
            "test": text(finding.regression_test),
            "title": text(finding.title),
        }
        if not suggestion(data, current):
            data["replacement"] = []
        inline.append(data)
        seen.add(fingerprint)
    return inline, rows


def summary(report, rows, head):
    state = "Incomplete" if report.status == "incomplete" else report.summary
    pieces = [f"## ReviewPilot · {text(state)}", f"Revision `{head[:12]}`"]
    if report.risk is not None:
        pieces.append(f"Risk {report.risk}/10")
    coverage = ", ".join(
        f"{text(key.replace('_', ' '))} {value}" for key, value in report.coverage.items()
    )
    pieces.append(
        f"Coverage ({'partial' if report.partial_coverage else 'complete'}): "
        f"{coverage or 'no eligible files'}."
    )
    pieces.append("Affected files: " + (", ".join(map(text, report.affected_components)) or "none"))
    pieces.append(
        f"Elapsed {report.elapsed_ms} ms · {report.input_tokens} input and "
        f"{report.output_tokens} output tokens."
    )
    if any(metric.provider == "fake" for metric in report.metrics):
        pieces.append("Synthetic sandbox review.")
    notes = report.deterministic[:5]
    if notes:
        pieces += ["Deterministic checks"] + [
            f"- {text(note.path)} · {text(note.code.replace('_', ' '))}" for note in notes
        ]
    if rows:
        heading = (
            "| Location | Diagnostic and guidance | Analyzer match |\n| --- | --- | --- |\n"
            if report.diagnostic_notes
            else "| Location | Finding | Confidence |\n| --- | --- | --- |\n"
        )
        pieces.append(
            heading
            + "\n".join(
                f"| {text(path)} | {text(title)} | "
                + ("New" if report.diagnostic_notes else f"{confidence}/10")
                + " |"
                for path, title, confidence in rows
            )
        )
    return "\n\n".join(pieces)
