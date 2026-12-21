from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from .projector import ProjectionPolicy, SemanticProjector


@dataclass(frozen=True)
class ProjectionLabel:
    kind: str
    surface: str
    expected_concept_id: str | None


@dataclass(frozen=True)
class CalibrationResult:
    policy: ProjectionPolicy
    true_positives: int
    false_positives: int
    false_negatives: int


def evaluate_policy(
    projector: SemanticProjector, labels: Iterable[ProjectionLabel]
) -> CalibrationResult:
    true_positives = false_positives = false_negatives = 0
    for label in labels:
        decision = projector.project(label.kind, label.surface)
        accepted = decision.status in {"KNOWN", "AUTO_ACCEPTED"}
        if accepted and decision.concept_id == label.expected_concept_id:
            true_positives += 1
        elif accepted:
            false_positives += 1
        elif label.expected_concept_id is not None:
            false_negatives += 1
    return CalibrationResult(
        policy=projector.policy,
        true_positives=true_positives,
        false_positives=false_positives,
        false_negatives=false_negatives,
    )


def select_zero_false_positive_policy(
    results: Sequence[CalibrationResult],
) -> CalibrationResult:
    eligible = [item for item in results if item.false_positives == 0]
    if not eligible:
        raise ValueError("no zero-false-positive projection policy")
    return min(
        eligible,
        key=lambda item: (
            -item.true_positives,
            item.false_negatives,
            -item.policy.ingredient_threshold,
            -item.policy.operation_threshold,
            -item.policy.minimum_margin,
        ),
    )
