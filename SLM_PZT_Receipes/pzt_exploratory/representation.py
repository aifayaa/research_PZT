from __future__ import annotations

from typing import Dict, Iterable, List

from pzt_core.semantic_memory import DEFAULT_SEMANTIC_MEMORY, SemanticMemory, normalize_alias
from pzt_core.semantic_schema import CanonicalizedRecipe
from pzt_semantic.registry import SemanticRegistry
from pzt_semantic.schema import ProjectionDecision
from pzt_transfer_v2.ontology import is_minor_ingredient
from pzt_transfer_v2.schema import PREPARATION, TransferRecipe, TransformationEvent

from .schema import ExploratoryRecipe, ProjectionTrace


def represent_exploratory_recipe(
    recipe: CanonicalizedRecipe,
    *,
    registry: SemanticRegistry,
    decisions: Dict[tuple[str, str], ProjectionDecision],
    memory: SemanticMemory = DEFAULT_SEMANTIC_MEMORY,
    low_confidence_score: float = 0.65,
) -> ExploratoryRecipe:
    ingredients: set[str] = set()
    ignored_minor: List[str] = []
    ingredient_traces: List[ProjectionTrace] = []
    operation_traces: List[ProjectionTrace] = []
    transformations: List[TransformationEvent] = []
    ingredient_by_surface: Dict[str, str] = {}

    for ingredient in recipe.canonical_ingredients:
        raw = ingredient.base_object_raw or ingredient.raw
        if is_minor_ingredient(
            canonical_id=ingredient.canonical_ingredient_id,
            raw=raw,
            descriptors=ingredient.descriptors,
        ):
            ignored_minor.append(raw)
            continue
        concept_id = ingredient.canonical_ingredient_id
        if concept_id:
            trace = _known_trace("ingredient", raw, concept_id, memory)
        else:
            resolution = registry.resolve("ingredient", raw)
            concept_id = resolution.concept_id
            trace = _decision_trace(
                decisions[("ingredient", normalize_alias(raw))],
                low_confidence_score=low_confidence_score,
            )
        if concept_id is None:
            raise RuntimeError(f"permissive ingredient was not resolved: {raw}")
        ingredients.add(concept_id)
        ingredient_by_surface[normalize_alias(raw)] = concept_id
        ingredient_traces.append(trace)
        for state in ingredient.preparation_states:
            if state.implied_operation_id:
                transformations.append(TransformationEvent(state.implied_operation_id, concept_id))

    for step in recipe.canonical_instruction_steps:
        for operation in step.canonical_operations:
            raw = operation.operation_lemma_candidate
            operation_id = operation.canonical_operation_id
            if operation_id:
                trace = _known_trace("operation", raw, operation_id, memory)
            else:
                resolution = registry.resolve("operation", raw)
                if resolution.ignored:
                    operation_traces.append(_ignored_trace(raw))
                    continue
                operation_id = resolution.concept_id
                trace = _decision_trace(
                    decisions[("operation", normalize_alias(raw))],
                    low_confidence_score=low_confidence_score,
                )
            if operation_id is None:
                raise RuntimeError(f"permissive operation was not resolved: {raw}")
            transformations.append(
                TransformationEvent(
                    operation_id,
                    _operation_target(
                        operation.input_candidates,
                        ingredient_by_surface=ingredient_by_surface,
                        ingredients=ingredients,
                        memory=memory,
                    ),
                )
            )
            operation_traces.append(trace)
        for warning in step.warnings:
            marker = "unrecognized_instruction_clause:"
            if not warning.startswith(marker):
                continue
            raw = warning[len(marker) :]
            resolution = registry.resolve("operation", raw)
            if resolution.ignored:
                operation_traces.append(_ignored_trace(raw))
                continue
            if resolution.concept_id is None:
                raise RuntimeError(f"permissive clause was not resolved: {raw}")
            transformations.append(TransformationEvent(resolution.concept_id, PREPARATION))
            operation_traces.append(
                _decision_trace(
                    decisions[("operation", normalize_alias(raw))],
                    low_confidence_score=low_confidence_score,
                )
            )

    scientific = TransferRecipe(
        recipe_id=recipe.recipe_id,
        title=recipe.title,
        ingredients=tuple(sorted(ingredients)),
        transformations=tuple(transformations),
        ignored_minor_ingredients=tuple(sorted(set(ignored_minor))),
    )
    return ExploratoryRecipe(
        scientific=scientific,
        ingredient_traces=tuple(ingredient_traces),
        operation_traces=tuple(operation_traces),
    )


def _known_trace(kind: str, raw: str, concept_id: str, memory: SemanticMemory) -> ProjectionTrace:
    concept = memory.lookup(kind, raw)
    return ProjectionTrace(
        kind=kind,
        raw=raw,
        normalized=normalize_alias(raw),
        concept_id=concept_id,
        concept_label=concept.label if concept else concept_id,
        method="exact_semantic_memory",
        score=1.0,
        margin=1.0,
        alternatives=(),
    )


def _decision_trace(decision: ProjectionDecision, *, low_confidence_score: float) -> ProjectionTrace:
    method = decision.reasons[0] if decision.reasons else "embedding_top1"
    label = decision.candidates[0].label if decision.candidates else decision.concept_id
    return ProjectionTrace(
        kind=decision.kind,
        raw=decision.surface,
        normalized=decision.normalized_surface,
        concept_id=decision.concept_id,
        concept_label=label,
        method=method,
        score=decision.score,
        margin=decision.margin,
        alternatives=tuple(
            {
                "concept_id": item.concept_id,
                "label": item.label,
                "score": item.score,
                "best_alias": item.best_alias,
            }
            for item in decision.candidates
        ),
        low_confidence=decision.score < low_confidence_score,
    )


def _ignored_trace(raw: str) -> ProjectionTrace:
    return ProjectionTrace(
        kind="operation",
        raw=raw,
        normalized=normalize_alias(raw),
        concept_id=None,
        concept_label=None,
        method="validated_non_transformation_pattern",
        score=1.0,
        margin=1.0,
        alternatives=(),
        ignored=True,
    )


def _operation_target(
    candidates: Iterable[str],
    *,
    ingredient_by_surface: Dict[str, str],
    ingredients: set[str],
    memory: SemanticMemory,
) -> str:
    resolved: List[str] = []
    for candidate in candidates:
        normalized = normalize_alias(candidate)
        if normalized in ingredient_by_surface:
            resolved.append(ingredient_by_surface[normalized])
            continue
        known = memory.lookup_ingredient(candidate)
        if known and known.canonical_id in ingredients:
            resolved.append(known.canonical_id)
            continue
        for surface, concept_id in ingredient_by_surface.items():
            if surface and (surface in normalized or normalized in surface):
                resolved.append(concept_id)
    unique = list(dict.fromkeys(resolved))
    return unique[0] if len(unique) == 1 else PREPARATION
