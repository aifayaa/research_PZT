from __future__ import annotations

import hashlib
import heapq
import json
from collections import Counter
from pathlib import Path
from typing import Iterable, List

from pzt_core.canonicalization_pipeline import canonicalize_recipe_extraction
from pzt_core.extraction_pipeline import extract_recipe_candidates
from pzt_core.parsing import parse_recipe_object
from pzt_core.semantic_memory import normalize_alias
from pzt_core.semantic_schema import CanonicalizedRecipe
from pzt_transfer_v2.ontology import is_minor_ingredient

from .projector import SemanticProjector
from .registry import SemanticRegistry, is_non_transformation


def sample_canonical_recipes(
    path: Path, *, sample_size: int, candidate_factor: int, seed: str
) -> tuple[List[CanonicalizedRecipe], dict]:
    candidate_count = sample_size * candidate_factor
    heap: list[tuple[int, int, int, str]] = []
    scanned = 0
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            scanned += 1
            rank = int.from_bytes(
                hashlib.sha256(
                    f"{seed}:{line_number}:".encode("utf-8") + line.encode("utf-8")
                ).digest(),
                "big",
            )
            item = (-rank, -line_number, line_number, line)
            if len(heap) < candidate_count:
                heapq.heappush(heap, item)
            elif item > heap[0]:
                heapq.heapreplace(heap, item)
    candidates = sorted(
        ((-rank, line_number, line) for rank, _, line_number, line in heap),
        key=lambda item: (item[0], item[1]),
    )
    recipes: List[CanonicalizedRecipe] = []
    failures: List[str] = []
    for _, line_number, line in candidates:
        try:
            parsed = parse_recipe_object(json.loads(line), source_line_number=line_number)
            recipes.append(
                canonicalize_recipe_extraction(extract_recipe_candidates(parsed))
            )
        except Exception as exc:
            failures.append(f"line_{line_number}:{type(exc).__name__}:{exc}")
        if len(recipes) == sample_size:
            break
    if len(recipes) != sample_size:
        raise RuntimeError(f"only {len(recipes)} valid recipes selected")
    return recipes, {
        "method": "bottom_sha256_over_seed_line_number_and_raw_line",
        "seed": seed,
        "input_lines_scanned": scanned,
        "candidate_count": candidate_count,
        "failures": failures,
    }


def build_semantic_registry(
    recipes: Iterable[CanonicalizedRecipe],
    *,
    projector: SemanticProjector,
    version: str,
) -> tuple[SemanticRegistry, dict, list[dict]]:
    recipe_list = list(recipes)
    ingredient_surfaces: set[str] = set()
    operation_surfaces: set[str] = set()
    for recipe in recipe_list:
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
    decisions = []
    counters: Counter[str] = Counter()
    for decision in projector.project_many("ingredient", sorted(ingredient_surfaces)):
        decisions.append(decision.to_dict())
        counters[f"ingredient_{decision.status.lower()}"] += 1
        if decision.status == "KNOWN" and decision.concept_id:
            registry.add_known("ingredient", decision.surface, decision.concept_id)
        elif decision.status == "AUTO_ACCEPTED":
            registry.add_projection(decision)
        else:
            registry.add_singleton(decision.surface)
    pending_operation_surfaces = []
    # The raw surface is an explicit tie-breaker. Multiple spellings can share
    # one normalized key, and set iteration order must never select which raw
    # spelling is persisted in the registry.
    for surface in sorted(operation_surfaces, key=lambda item: (normalize_alias(item), item)):
        if is_non_transformation(normalize_alias(surface)):
            registry.add_ignored_operation(surface, rule="validated_non_transformation_pattern")
            counters["operation_ignored"] += 1
            continue
        pending_operation_surfaces.append(surface)
    for decision in projector.project_many("operation", pending_operation_surfaces):
        decisions.append(decision.to_dict())
        counters[f"operation_{decision.status.lower()}"] += 1
        if decision.status == "KNOWN" and decision.concept_id:
            registry.add_known("operation", decision.surface, decision.concept_id)
        elif decision.status == "AUTO_ACCEPTED":
            registry.add_projection(decision)
    audit = {
        "registry_version": version,
        "ingredient_surfaces": len(ingredient_surfaces),
        "operation_surfaces": len(operation_surfaces),
        "records": len(registry.records()),
        "status_counts": dict(sorted(counters.items())),
        "model": projector.backend.evidence(),
    }
    return registry, audit, decisions
