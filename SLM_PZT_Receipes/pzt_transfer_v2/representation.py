from __future__ import annotations

import re
from typing import List

from pzt_core.semantic_memory import DEFAULT_SEMANTIC_MEMORY, SemanticMemory, normalize_alias
from pzt_core.semantic_schema import CanonicalizedRecipe

from .ontology import is_minor_ingredient
from .schema import PREPARATION, TransferRecipe, TransformationEvent


def represent_canonical_recipe(
    recipe: CanonicalizedRecipe,
    *,
    memory: SemanticMemory = DEFAULT_SEMANTIC_MEMORY,
    resolver=None,
) -> TransferRecipe:
    ingredients: set[str] = set()
    ignored_minor: List[str] = []
    unknown_ingredients: set[str] = set()
    transformations: List[TransformationEvent] = []
    unknown_operations: set[str] = set()
    ignored_operations: set[str] = set()

    for ingredient in recipe.canonical_ingredients:
        raw = ingredient.base_object_raw or ingredient.raw
        if is_minor_ingredient(
            canonical_id=ingredient.canonical_ingredient_id,
            raw=raw,
            descriptors=ingredient.descriptors,
        ):
            ignored_minor.append(raw)
            continue
        resolved = resolver.resolve("ingredient", raw) if resolver else None
        ingredient_id = ingredient.canonical_ingredient_id or (
            resolved.concept_id if resolved and resolved.concept_id else _raw_id("RAW_ING", raw)
        )
        ingredients.add(ingredient_id)
        if ingredient.canonical_ingredient_id is None and not (
            resolved and resolved.concept_id
        ):
            unknown_ingredients.add(ingredient_id)
        for state in ingredient.preparation_states:
            if state.implied_operation_id:
                transformations.append(
                    TransformationEvent(state.implied_operation_id, ingredient_id)
                )

    for step in recipe.canonical_instruction_steps:
        for operation in step.canonical_operations:
            operation_id = operation.canonical_operation_id
            if operation_id is None:
                resolved = (
                    resolver.resolve("operation", operation.operation_lemma_candidate)
                    if resolver
                    else None
                )
                if resolved and resolved.ignored:
                    ignored_operations.add(operation.operation_lemma_candidate)
                    continue
                operation_id = (
                    resolved.concept_id
                    if resolved and resolved.concept_id
                    else _raw_id("RAW_OP", operation.operation_lemma_candidate)
                )
                if not (resolved and resolved.concept_id):
                    unknown_operations.add(operation_id)
            transformations.append(
                TransformationEvent(
                    operation_id=operation_id,
                    target=_operation_target(
                        operation.input_candidates, ingredients=ingredients, memory=memory
                    ),
                )
            )
        for warning in step.warnings:
            marker = "unrecognized_instruction_clause:"
            if not warning.startswith(marker):
                continue
            clause = warning[len(marker) :]
            resolved = resolver.resolve("operation", clause) if resolver else None
            if resolved and resolved.ignored:
                ignored_operations.add(clause)
                continue
            operation_id = (
                resolved.concept_id
                if resolved and resolved.concept_id
                else _raw_id("RAW_OP", clause)
            )
            if not (resolved and resolved.concept_id):
                unknown_operations.add(operation_id)
            transformations.append(TransformationEvent(operation_id, PREPARATION))

    return TransferRecipe(
        recipe_id=recipe.recipe_id,
        title=recipe.title,
        ingredients=tuple(sorted(ingredients)),
        transformations=tuple(transformations),
        ignored_minor_ingredients=tuple(sorted(set(ignored_minor))),
        ignored_operations=tuple(sorted(ignored_operations)),
        unknown_ingredients=tuple(sorted(unknown_ingredients)),
        unknown_operations=tuple(sorted(unknown_operations)),
    )


def _operation_target(
    input_candidates: List[str], *, ingredients: set[str], memory: SemanticMemory
) -> str:
    resolved: List[str] = []
    for candidate in input_candidates:
        concept = memory.lookup_ingredient(candidate)
        if concept and concept.canonical_id in ingredients:
            resolved.append(concept.canonical_id)
            continue
        normalized = normalize_alias(candidate)
        for ingredient_id in ingredients:
            if ingredient_id.startswith("RAW_ING:") and ingredient_id.split(":", 1)[1] == _slug(normalized):
                resolved.append(ingredient_id)
    unique = list(dict.fromkeys(resolved))
    return unique[0] if len(unique) == 1 else PREPARATION


def _raw_id(prefix: str, raw: str) -> str:
    return f"{prefix}:{_slug(normalize_alias(raw))}"


def _slug(value: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", value.upper()).strip("_") or "EMPTY"
