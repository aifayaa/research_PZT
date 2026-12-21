from __future__ import annotations

from dataclasses import dataclass
from typing import List, Sequence

from .replay import apply_switches
from .schema import TransferDecision, TransferRecipe, TransferSwitch, TransformationEvent
from .switches import generate_switches


@dataclass(frozen=True)
class TransferPolicy:
    minimum_ingredient_overlap: float = 0.60
    minimum_transformation_conservation: float = 0.50
    maximum_switches: int = 3
    maximum_switch_ratio: float = 0.35


def evaluate_transfer(
    source: TransferRecipe,
    target: TransferRecipe,
    *,
    policy: TransferPolicy = TransferPolicy(),
) -> TransferDecision:
    reasons: List[str] = []
    if not source.ingredients or not target.ingredients:
        reasons.append("missing_structural_ingredients")
    if not source.transformations or not target.transformations:
        reasons.append("missing_transformations")

    ingredient_unknown_delta = set(source.unknown_ingredients) ^ set(target.unknown_ingredients)
    operation_unknown_delta = set(source.unknown_operations) ^ set(target.unknown_operations)
    if ingredient_unknown_delta:
        reasons.append("different_unknown_ingredients")
    if operation_unknown_delta:
        reasons.append("different_unknown_transformations")

    if reasons:
        return _early_abstention(reasons)

    script = generate_switches(source, target)
    replay = apply_switches(source, script)
    if not replay.equivalent:
        reasons.append("replay_not_exact")
    if not script.switches:
        reasons.append("identity_pair")

    exact_common = set(source.ingredients) & set(target.ingredients)
    if not exact_common:
        reasons.append("no_exact_common_structural_ingredient")
    replacements = [
        item for item in script.switches if item.action == "REPLACE_INGREDIENT"
    ]
    matched_ingredients = len(exact_common) + len(replacements)
    ingredient_overlap = _dice(
        matched_ingredients, len(source.ingredients), len(target.ingredients)
    )
    if ingredient_overlap < policy.minimum_ingredient_overlap:
        reasons.append("ingredient_overlap_below_threshold")

    rewritten_source = _rewrite_source_events(source.transformations, replacements)
    common_transformations = _lcs_length(rewritten_source, target.transformations)
    transformation_conservation = _dice(
        common_transformations,
        len(rewritten_source),
        len(target.transformations),
    )
    if not common_transformations:
        reasons.append("no_common_transformation")
    if transformation_conservation < policy.minimum_transformation_conservation:
        reasons.append("transformation_conservation_below_threshold")

    switch_count = len(script.switches)
    denominator = max(
        1,
        len(source.ingredients) + len(source.transformations),
        len(target.ingredients) + len(target.transformations),
    )
    switch_ratio = switch_count / denominator
    if switch_count > policy.maximum_switches:
        reasons.append("switch_budget_exceeded")
    if switch_ratio > policy.maximum_switch_ratio:
        reasons.append("switch_ratio_exceeded")

    diagnostic_score = (
        ingredient_overlap
        * transformation_conservation
        * max(0.0, 1.0 - switch_ratio)
    )
    verdict = "TRANSFERABLE" if not reasons else "ABSTAIN"
    return TransferDecision(
        verdict=verdict,
        reasons=tuple(reasons),
        script=script,
        replay_equivalent=replay.equivalent,
        ingredient_overlap=ingredient_overlap,
        transformation_conservation=transformation_conservation,
        switch_count=switch_count,
        switch_ratio=switch_ratio,
        diagnostic_score=diagnostic_score,
    )


def _early_abstention(reasons: Sequence[str]) -> TransferDecision:
    return TransferDecision(
        verdict="ABSTAIN",
        reasons=tuple(reasons),
        script=None,
        replay_equivalent=False,
        ingredient_overlap=0.0,
        transformation_conservation=0.0,
        switch_count=0,
        switch_ratio=0.0,
        diagnostic_score=0.0,
    )


def _rewrite_source_events(
    events: Sequence[TransformationEvent], replacements: Sequence[TransferSwitch]
) -> tuple[TransformationEvent, ...]:
    mapping = {str(item.from_value): str(item.to_value) for item in replacements}
    return tuple(
        TransformationEvent(item.operation_id, mapping.get(item.target, item.target))
        for item in events
    )


def _dice(common: int, left: int, right: int) -> float:
    denominator = left + right
    return 2.0 * common / denominator if denominator else 0.0


def _lcs_length(left: Sequence[object], right: Sequence[object]) -> int:
    previous = [0] * (len(right) + 1)
    for left_item in left:
        current = [0]
        for index, right_item in enumerate(right, start=1):
            if left_item == right_item:
                current.append(previous[index - 1] + 1)
            else:
                current.append(max(previous[index], current[index - 1]))
        previous = current
    return previous[-1]
