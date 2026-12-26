from dataclasses import dataclass

from reviewpilot.context.pipeline import ContextReport
from reviewpilot.review.contracts import check_contracts


@dataclass(frozen=True)
class ImportRule:
    path_prefix: str
    module: str


@dataclass(frozen=True)
class Observation:
    code: str
    path: str
    symbol: str | None
    detail: str


def check_context(
    context: ContextReport,
    policy: tuple[ImportRule, ...] = (),
) -> tuple[Observation, ...]:
    notes = [
        Observation(
            "bounded_behavior_regression",
            p.path,
            p.symbol,
            f"Line {p.line}: base returned {p.baseline}; head raised {p.error}. "
            f"Candidate: {p.test}",
        )
        for p in context.probes
    ]
    notes.extend(
        [
            Observation(
                item.code if item.code.startswith("pyright_") else f"ruff_{item.code}",
                item.path,
                None,
                f"Line {item.line}: {item.message}",
            )
            for item in context.diagnostics
        ]
    )
    findings, unsupported = check_contracts(context)
    notes.extend(
        Observation(
            item.kind,
            item.path,
            None,
            f"{item.detail} Changed line {item.line}; "
            f"caller {item.caller_path}:{item.caller_line}.",
        )
        for item in findings
    )
    notes.extend(Observation("unsupported_contract", "", None, message) for message in unsupported)
    for change in context.changes:
        for revision in change.syntax_errors:
            path = change.new_path if revision == "head" else change.old_path
            notes.append(
                Observation("syntax_error", path, None, f"Python AST parse failed on {revision}")
            )
        if not change.new_path:
            continue
        for rule in policy:
            prefix = rule.path_prefix.rstrip("/")
            if (
                prefix
                and change.new_path != prefix
                and not change.new_path.startswith(prefix + "/")
            ):
                continue
            for name in change.introduced_imports:
                if name == rule.module or name.startswith(rule.module + "."):
                    notes.append(Observation("disallowed_import", change.new_path, None, name))
    for target in context.targets:
        if target.qualified_name == "<module>":
            continue
        if target.signature_changed:
            notes.append(
                Observation(
                    "signature_changed",
                    target.path,
                    target.qualified_name,
                    "Parameters, annotations or async qualifier changed",
                )
            )
        if (
            target.base_definition
            and target.revision == "head"
            and (target.base_returns != target.head_returns)
        ):
            notes.append(
                Observation(
                    "explicit_returns_changed",
                    target.path,
                    target.qualified_name,
                    f"{', '.join(target.base_returns) or 'none observed'} -> "
                    f"{', '.join(target.head_returns) or 'none observed'}",
                )
            )
        if not target.test:
            notes.append(
                Observation(
                    "no_test_reference",
                    target.path,
                    target.qualified_name,
                    "The index found no direct or one-hop test reference",
                )
            )
        if target.unresolved_call_lines:
            notes.append(
                Observation(
                    "unresolved_dispatch",
                    target.path,
                    target.qualified_name,
                    ", ".join(map(str, target.unresolved_call_lines)),
                )
            )
    return tuple(notes)
