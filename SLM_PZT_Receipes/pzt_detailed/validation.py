from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from pzt_core.semantic_memory import normalize_alias
from pzt_transfer_v2.switches import scientific_hash

from .alignment import detailed_hash
from .rendering import render_chef_formulation
from .replay import apply_detailed_script
from .schema import (
    AbstractNeighbor,
    DetailedCandidate,
    DetailedRecipe,
)


@dataclass(frozen=True)
class ValidationResult:
    gate: str
    passed: bool
    violations: tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "gate": self.gate,
            "passed": self.passed,
            "violations": list(self.violations),
        }


def validate_detailed_recipe(recipe: DetailedRecipe) -> ValidationResult:
    violations: list[str] = []
    ingredient_ids = [item.occurrence_id for item in recipe.ingredients]
    operation_ids = [item.occurrence_id for item in recipe.operations]
    if len(ingredient_ids) != len(set(ingredient_ids)):
        violations.append("duplicate_ingredient_occurrence_id")
    if len(operation_ids) != len(set(operation_ids)):
        violations.append("duplicate_operation_occurrence_id")
    for ingredient in recipe.ingredients:
        if ingredient.raw_line not in recipe.raw_ingredients:
            violations.append(
                f"ingredient_without_source_line:{ingredient.occurrence_id}"
            )
        if not ingredient.normalized_name:
            violations.append(
                f"ingredient_without_normalized_name:{ingredient.occurrence_id}"
            )
    for operation in recipe.operations:
        if operation.raw_instruction not in recipe.raw_instructions:
            violations.append(
                f"operation_without_source_instruction:{operation.occurrence_id}"
            )
        if normalize_alias(operation.raw_span) not in normalize_alias(
            operation.raw_instruction
        ):
            violations.append(
                f"operation_span_outside_instruction:{operation.occurrence_id}"
            )
    if recipe.completeness == "SOURCE_COMPLETE" and recipe.completeness_reasons:
        violations.append("complete_recipe_has_incompleteness_reasons")
    if recipe.completeness == "SOURCE_INCOMPLETE" and not recipe.completeness_reasons:
        violations.append("incomplete_recipe_has_no_reason")
    return ValidationResult(
        gate="detailed_recipe_provenance",
        passed=not violations,
        violations=tuple(violations),
    )


def validate_abstract_rows(
    rows: Sequence[Sequence[AbstractNeighbor]],
    exploratory_recipes,
    *,
    requested_top_k: int,
) -> ValidationResult:
    violations: list[str] = []
    if len(rows) != len(exploratory_recipes):
        violations.append("abstract_row_count_mismatch")
    hashes = [scientific_hash(item.scientific) for item in exploratory_recipes]
    for source_index, row in enumerate(rows):
        expected = min(
            requested_top_k,
            sum(
                target_index != source_index
                and hashes[target_index] != hashes[source_index]
                for target_index in range(len(hashes))
            ),
        )
        if len(row) != expected:
            violations.append(
                f"abstract_neighbor_count:{source_index}:{len(row)}:{expected}"
            )
        targets = [item.target_index for item in row]
        if len(targets) != len(set(targets)):
            violations.append(f"abstract_duplicate_target:{source_index}")
        for item in row:
            if item.source_index != source_index:
                violations.append(
                    f"abstract_wrong_source_index:{source_index}:{item.source_index}"
                )
            if item.target_index == source_index:
                violations.append(f"abstract_self_neighbor:{source_index}")
            elif hashes[item.target_index] == hashes[source_index]:
                violations.append(
                    f"abstract_scientific_duplicate:{source_index}:{item.target_index}"
                )
    return ValidationResult(
        gate="abstract_candidate_retrieval",
        passed=not violations,
        violations=tuple(violations),
    )


def validate_detailed_candidate(
    candidate: DetailedCandidate,
    source: DetailedRecipe,
    target: DetailedRecipe,
) -> ValidationResult:
    violations: list[str] = []
    if candidate.script.source_hash != detailed_hash(source):
        violations.append("script_source_hash_mismatch")
    if candidate.script.target_hash != detailed_hash(target):
        violations.append("script_target_hash_mismatch")
    if candidate.structural_switch_count != len(
        candidate.script.structural_switches
    ):
        violations.append("structural_switch_count_mismatch")
    replay = apply_detailed_script(source, candidate.script)
    if not replay.equivalent:
        violations.append("detailed_replay_not_equivalent")
    if not candidate.replay_equivalent:
        violations.append("candidate_replay_flag_false")
    expected_formulation = render_chef_formulation(
        source, target, candidate.script
    )
    if candidate.formulation != expected_formulation:
        violations.append("formulation_not_deterministic")
    if source.title not in candidate.formulation:
        violations.append("formulation_missing_source_title")
    if target.title not in candidate.formulation:
        violations.append("formulation_missing_target_title")
    for index, raw in enumerate(source.raw_ingredients):
        if _clean_source_line(raw) not in candidate.formulation:
            violations.append(f"formulation_missing_source_ingredient:{index}")
    for index, raw in enumerate(source.raw_instructions):
        if _clean_source_line(raw).rstrip(".") not in candidate.formulation:
            violations.append(f"formulation_missing_source_instruction:{index}")
    for index, switch in enumerate(candidate.script.structural_switches):
        for surface in _switch_surfaces(switch):
            if surface and surface not in candidate.formulation:
                violations.append(
                    f"formulation_missing_switch_surface:{index}:{surface}"
                )
    for index, change in enumerate(candidate.script.parameter_changes):
        before = _display_parameter(change.from_value)
        after = _display_parameter(change.to_value)
        if before not in candidate.formulation:
            violations.append(
                f"formulation_missing_parameter_before:{index}:{before}"
            )
        if after not in candidate.formulation:
            violations.append(
                f"formulation_missing_parameter_after:{index}:{after}"
            )
    return ValidationResult(
        gate="detailed_candidate_replay_and_rendering",
        passed=not violations,
        violations=tuple(violations),
    )


def _switch_surfaces(switch) -> tuple[str, ...]:
    values = []
    for value in (switch.from_value, switch.to_value):
        if not value:
            continue
        precise_name = value.get("precise_name")
        if precise_name:
            values.append(str(precise_name))
    return tuple(values)


def _display_parameter(value: dict | None) -> str:
    raw = value.get("value") if value else None
    if raw is None or raw == []:
        return "non précisé"
    if isinstance(raw, list):
        return ", ".join(str(item) for item in raw)
    return str(raw)


def _clean_source_line(value: str) -> str:
    return value.strip().lstrip("-*•").strip()
