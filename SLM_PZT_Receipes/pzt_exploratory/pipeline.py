from __future__ import annotations

from collections import Counter
from typing import Iterable

from pzt_core.semantic_memory import normalize_alias
from pzt_core.semantic_schema import CanonicalizedRecipe
from pzt_semantic.registry import SemanticRegistry, is_non_transformation
from pzt_semantic.schema import ProjectionDecision
from pzt_transfer_v2.ontology import is_minor_ingredient

from .projector import PermissiveSemanticProjector


def build_exploratory_registry(
    recipes: Iterable[CanonicalizedRecipe],
    *,
    projector: PermissiveSemanticProjector,
    version: str,
) -> tuple[SemanticRegistry, dict[tuple[str, str], ProjectionDecision], dict]:
    ingredient_surfaces: set[str] = set()
    operation_surfaces: set[str] = set()
    for recipe in recipes:
        for ingredient in recipe.canonical_ingredients:
            raw = ingredient.base_object_raw or ingredient.raw
            if ingredient.canonical_ingredient_id or is_minor_ingredient(
                canonical_id=ingredient.canonical_ingredient_id,
                raw=raw,
                descriptors=ingredient.descriptors,
            ):
                continue
            ingredient_surfaces.add(raw)
        for step in recipe.canonical_instruction_steps:
            for operation in step.canonical_operations:
                if operation.canonical_operation_id is None:
                    operation_surfaces.add(operation.operation_lemma_candidate)
            for warning in step.warnings:
                marker = "unrecognized_instruction_clause:"
                if warning.startswith(marker):
                    operation_surfaces.add(warning[len(marker) :])

    registry = SemanticRegistry(version=version)
    decisions: dict[tuple[str, str], ProjectionDecision] = {}
    counters: Counter[str] = Counter()
    for kind, surfaces in (
        ("ingredient", sorted(ingredient_surfaces)),
        ("operation", sorted(operation_surfaces, key=lambda item: (normalize_alias(item), item))),
    ):
        pending = []
        for surface in surfaces:
            normalized = normalize_alias(surface)
            if kind == "operation" and is_non_transformation(normalized):
                registry.add_ignored_operation(
                    surface, rule="validated_non_transformation_pattern"
                )
                counters["operation_ignored"] += 1
            else:
                pending.append(surface)
        for decision in projector.project_many(kind, pending):
            decisions[(kind, decision.normalized_surface)] = decision
            if decision.concept_id is None:
                raise RuntimeError(f"permissive projection unresolved: {kind}:{decision.surface}")
            registry.add_projection(decision)
            method = decision.reasons[0] if decision.reasons else "embedding_top1"
            counters[f"{kind}_{method}"] += 1
            if decision.score < projector.policy.low_confidence_score:
                counters[f"{kind}_low_confidence"] += 1
    audit = {
        "registry_version": version,
        "ingredient_surfaces": len(ingredient_surfaces),
        "operation_surfaces": len(operation_surfaces),
        "records": len(registry.records()),
        "status_counts": dict(sorted(counters.items())),
        "model": projector.backend.evidence(),
        "low_confidence_score": projector.policy.low_confidence_score,
    }
    return registry, decisions, audit
