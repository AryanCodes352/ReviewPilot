from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Score = Annotated[int, Field(ge=1, le=10)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
EvidenceID = Annotated[str, StringConstraints(pattern=r"^E[1-9][0-9]{0,5}$")]


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Citation(Schema):
    evidence_id: EvidenceID
    line: Annotated[int, Field(ge=1, le=2_000_000)]
    quote: ShortText


class Finding(Schema):
    category: Literal["wrong_result", "edge_case", "cleanup", "concurrency"]
    title: ShortText
    trigger: ShortText
    code_path: ShortText
    consequence: ShortText
    regression_test: ShortText
    anchor: Citation
    evidence: Annotated[list[Citation], Field(min_length=1, max_length=4)]
    severity: Score
    confidence: Score

    @model_validator(mode="after")
    def unique_support(self):
        # The provider sometimes repeats the anchor within its supporting citations.
        support = list(
            {
                (item.evidence_id, item.line, item.quote): item
                for item in self.evidence
                if item != self.anchor
            }.values()
        )
        if not 1 <= len(support) <= 3:
            raise ValueError("A finding requires one to three distinct supporting citations")
        self.evidence = support
        return self


class ReviewOutput(Schema):
    findings: Annotated[list[Finding], Field(max_length=3)]


class CritiqueVerdict(Schema):
    candidate: Annotated[int, Field(ge=1, le=3)]
    decision: Literal["supported", "pre_existing", "style", "unsupported", "duplicate"]
    reason: ShortText
    evidence: Annotated[list[Citation], Field(max_length=4)]
    severity: Score
    confidence: Score


class CritiqueOutput(Schema):
    verdicts: Annotated[list[CritiqueVerdict], Field(max_length=3)]


def wire_schema(model: type[Schema]) -> dict:
    """Use the provider's strict structural subset; enforce all limits locally."""
    unsupported = {
        "title",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "pattern",
    }

    def prune(value):
        if isinstance(value, list):
            return [prune(item) for item in value]
        if isinstance(value, dict):
            return {
                key: (
                    {name: prune(item) for name, item in child.items()}
                    if key in {"properties", "$defs"}
                    else prune(child)
                )
                for key, child in value.items()
                if key not in unsupported
            }
        return value

    return prune(model.model_json_schema())
