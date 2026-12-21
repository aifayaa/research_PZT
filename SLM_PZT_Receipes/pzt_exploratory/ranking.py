from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, List, Sequence

import numpy as np
from scipy.sparse import csr_matrix

from pzt_transfer_v2.replay import apply_switches
from pzt_transfer_v2.ontology import ingredient_family
from pzt_transfer_v2.schema import TransferSwitch, TransformationEvent
from pzt_transfer_v2.switches import generate_switches, scientific_hash

from .schema import ExploratoryRecipe, RankedCandidate


@dataclass(frozen=True)
class RankingEvidence:
    recipes: int
    directed_candidates_possible: int
    exact_pairs_evaluated: int
    lower_bound_pairs_pruned: int
    duplicate_pairs_skipped: int
    sources_with_three_neighbors: int


@dataclass(frozen=True)
class _PrimaryCandidate:
    target_index: int
    switch_count: int
    switch_ratio: float
    semantic_similarity: float

    @property
    def key(self) -> tuple:
        return (self.switch_count, self.switch_ratio)


class ExhaustiveTopKRanker:
    """Exact top-k under deterministic switch count with admissible pruning."""

    def __init__(
        self,
        recipes: Sequence[ExploratoryRecipe],
        *,
        ingredient_vectors: np.ndarray,
        transformation_vectors: np.ndarray,
        ingredient_weight: float = 0.65,
    ) -> None:
        self.recipes = list(recipes)
        self.ingredient_vectors = ingredient_vectors
        self.transformation_vectors = transformation_vectors
        self.ingredient_weight = ingredient_weight
        self._ingredient_matrix, self._ingredient_lengths = _ingredient_matrix(recipes)
        self._operation_level_matrices = _operation_level_matrices(recipes)
        self._operation_lengths = np.asarray(
            [len(item.scientific.transformations) for item in recipes], dtype=np.int32
        )
        self._hashes = [scientific_hash(item.scientific) for item in recipes]

    def duplicate_groups(self) -> list[list[int]]:
        groups: dict[str, list[int]] = defaultdict(list)
        for index, value in enumerate(self._hashes):
            groups[value].append(index)
        return [indices for _, indices in sorted(groups.items()) if len(indices) > 1]

    def rank(
        self,
        *,
        top_k: int = 3,
        progress: Callable[[int, int], None] | None = None,
    ) -> tuple[list[list[RankedCandidate]], RankingEvidence]:
        count = len(self.recipes)
        results: list[list[RankedCandidate]] = []
        exact_pairs = 0
        complete_sources = 0
        for source_index, source in enumerate(self.recipes):
            lower_bounds = self._lower_bounds(source_index)
            order = np.lexsort((np.arange(count), lower_bounds))
            primary_pool: List[_PrimaryCandidate] = []
            primary_boundary: tuple[int, float] | None = None
            for target_index_value in order:
                target_index = int(target_index_value)
                if target_index == source_index:
                    continue
                if self._hashes[target_index] == self._hashes[source_index]:
                    continue
                if primary_boundary is not None and int(lower_bounds[target_index]) > primary_boundary[0]:
                    break
                target = self.recipes[target_index]
                switch_count = _fast_switch_count(source.scientific, target.scientific)
                exact_pairs += 1
                denominator = max(
                    1,
                    len(source.scientific.ingredients)
                    + len(source.scientific.transformations),
                    len(target.scientific.ingredients)
                    + len(target.scientific.transformations),
                )
                primary = _PrimaryCandidate(
                    target_index=target_index,
                    switch_count=switch_count,
                    switch_ratio=switch_count / denominator,
                    semantic_similarity=0.0,
                )
                if primary_boundary is None or primary.key <= primary_boundary:
                    primary_pool.append(primary)
                    ordered_primary = sorted(item.key for item in primary_pool)
                    if len(ordered_primary) >= top_k:
                        primary_boundary = ordered_primary[top_k - 1]
                        primary_pool = [
                            item for item in primary_pool if item.key <= primary_boundary
                        ]
            best = [
                _score_candidate(
                    source,
                    self.recipes[item.target_index],
                    source_index=source_index,
                    target_index=item.target_index,
                    semantic_similarity=self._semantic_pair(
                        source_index, item.target_index
                    ),
                    source_hash=self._hashes[source_index],
                    target_hash=self._hashes[item.target_index],
                )
                for item in primary_pool
            ]
            best.sort(
                key=lambda item: item.ranking_key(
                    self.recipes[item.target_index].recipe_id
                )
            )
            best = best[:top_k]
            if len(best) == top_k:
                complete_sources += 1
            for candidate in best:
                replay = apply_switches(
                    self.recipes[candidate.source_index].scientific,
                    candidate.script,
                )
                if not replay.equivalent:
                    raise RuntimeError(
                        "ranked exploratory candidate failed exact replay: "
                        f"{self.recipes[candidate.source_index].recipe_id} -> "
                        f"{self.recipes[candidate.target_index].recipe_id}"
                    )
            results.append(best)
            if progress:
                progress(source_index + 1, count)
        possible = count * max(0, count - 1)
        duplicate_pairs = sum(
            len(group) * (len(group) - 1) for group in self.duplicate_groups()
        )
        # Derive pruning from the complete partition so the evidence always
        # reconciles, including duplicates beyond an early lower-bound cutoff.
        pruned = possible - exact_pairs - duplicate_pairs
        return results, RankingEvidence(
            recipes=count,
            directed_candidates_possible=possible,
            exact_pairs_evaluated=exact_pairs,
            lower_bound_pairs_pruned=pruned,
            duplicate_pairs_skipped=duplicate_pairs,
            sources_with_three_neighbors=complete_sources,
        )

    def _lower_bounds(self, source_index: int) -> np.ndarray:
        overlap = np.asarray(
            (self._ingredient_matrix @ self._ingredient_matrix[source_index].T).toarray()
        ).ravel()
        source_length = self._ingredient_lengths[source_index]
        ingredient_bound = np.maximum(
            source_length - overlap,
            self._ingredient_lengths - overlap,
        )
        operation_overlap = np.zeros(len(self.recipes), dtype=np.int32)
        for matrix in self._operation_level_matrices:
            if matrix[source_index].nnz:
                operation_overlap += np.asarray(
                    (matrix @ matrix[source_index].T).toarray()
                ).ravel().astype(np.int32)
        operation_bound = np.maximum(
            self._operation_lengths[source_index] - operation_overlap,
            self._operation_lengths - operation_overlap,
        )
        return np.asarray(ingredient_bound + operation_bound, dtype=np.int32)

    def _semantic_pair(self, source_index: int, target_index: int) -> float:
        ingredient = float(
            self.ingredient_vectors[source_index] @ self.ingredient_vectors[target_index]
        )
        transformations = float(
            self.transformation_vectors[source_index]
            @ self.transformation_vectors[target_index]
        )
        return self.ingredient_weight * ingredient + (
            1.0 - self.ingredient_weight
        ) * transformations


def _ingredient_matrix(
    recipes: Sequence[ExploratoryRecipe],
) -> tuple[csr_matrix, np.ndarray]:
    concepts = sorted(
        {concept for recipe in recipes for concept in recipe.scientific.ingredients}
    )
    columns = {concept: index for index, concept in enumerate(concepts)}
    rows: List[int] = []
    cols: List[int] = []
    for row, recipe in enumerate(recipes):
        for concept in recipe.scientific.ingredients:
            rows.append(row)
            cols.append(columns[concept])
    data = np.ones(len(rows), dtype=np.int8)
    matrix = csr_matrix((data, (rows, cols)), shape=(len(recipes), len(concepts)))
    lengths = np.asarray(matrix.sum(axis=1)).ravel().astype(np.int32)
    return matrix, lengths


def _operation_level_matrices(
    recipes: Sequence[ExploratoryRecipe],
) -> list[csr_matrix]:
    event_counts = []
    event_ids: dict[TransformationEvent, int] = {}
    maximum = 0
    for recipe in recipes:
        counts: dict[int, int] = defaultdict(int)
        for event in recipe.scientific.transformations:
            column = event_ids.setdefault(event, len(event_ids))
            counts[column] += 1
            maximum = max(maximum, counts[column])
        event_counts.append(counts)
    matrices = []
    for level in range(1, maximum + 1):
        rows: List[int] = []
        cols: List[int] = []
        for row, counts in enumerate(event_counts):
            for column, count in counts.items():
                if count >= level:
                    rows.append(row)
                    cols.append(column)
        matrices.append(
            csr_matrix(
                (np.ones(len(rows), dtype=np.int8), (rows, cols)),
                shape=(len(recipes), len(event_ids)),
            )
        )
    return matrices


def _score_candidate(
    source: ExploratoryRecipe,
    target: ExploratoryRecipe,
    *,
    source_index: int,
    target_index: int,
    semantic_similarity: float,
    source_hash: str | None = None,
    target_hash: str | None = None,
    script=None,
) -> RankedCandidate:
    if script is None:
        script = generate_switches(
            source.scientific,
            target.scientific,
            source_hash=source_hash,
            target_hash=target_hash,
        )
    replacements = [
        item for item in script.switches if item.action == "REPLACE_INGREDIENT"
    ]
    exact_common = set(source.scientific.ingredients) & set(target.scientific.ingredients)
    ingredient_overlap = _dice(
        len(exact_common) + len(replacements),
        len(source.scientific.ingredients),
        len(target.scientific.ingredients),
    )
    rewritten = _rewrite_events(source.scientific.transformations, replacements)
    common_operations = _lcs_length(rewritten, target.scientific.transformations)
    transformation_conservation = _dice(
        common_operations, len(rewritten), len(target.scientific.transformations)
    )
    denominator = max(
        1,
        len(source.scientific.ingredients) + len(source.scientific.transformations),
        len(target.scientific.ingredients) + len(target.scientific.transformations),
    )
    replay = apply_switches(source.scientific, script)
    return RankedCandidate(
        source_index=source_index,
        target_index=target_index,
        switch_count=len(script.switches),
        switch_ratio=len(script.switches) / denominator,
        ingredient_overlap=ingredient_overlap,
        transformation_conservation=transformation_conservation,
        semantic_similarity=semantic_similarity,
        replay_equivalent=replay.equivalent,
        script=script,
        source_low_confidence_projections=_low_confidence_count(source),
        target_low_confidence_projections=_low_confidence_count(target),
    )


def _fast_switch_count(source, target) -> int:
    source_remaining = sorted(set(source.ingredients) - set(target.ingredients))
    target_remaining = sorted(set(target.ingredients) - set(source.ingredients))
    consumed_targets: set[str] = set()
    replacements: dict[str, str] = {}
    for source_id in source_remaining:
        family = ingredient_family(source_id)
        if not family:
            continue
        candidates = [
            target_id
            for target_id in target_remaining
            if target_id not in consumed_targets
            and ingredient_family(target_id) == family
        ]
        if candidates:
            replacements[source_id] = candidates[0]
            consumed_targets.add(candidates[0])
    ingredient_switches = (
        len(replacements)
        + len(source_remaining) - len(replacements)
        + len(target_remaining) - len(consumed_targets)
    )
    current = [
        TransformationEvent(event.operation_id, replacements.get(event.target, event.target))
        for event in source.transformations
    ]
    transformation_switches = 0
    for target_position, desired in enumerate(target.transformations):
        if target_position < len(current) and current[target_position] == desired:
            continue
        later_position = _find_event(current, desired, target_position + 1)
        if later_position is not None:
            transformation_switches += 1
            event = current.pop(later_position)
            current.insert(target_position, event)
            continue
        current_value = current[target_position] if target_position < len(current) else None
        if current_value is not None and current_value in target.transformations[target_position + 1 :]:
            transformation_switches += 1
            current.insert(target_position, desired)
        elif current_value is not None:
            transformation_switches += 1
            current[target_position] = desired
        else:
            transformation_switches += 1
            current.append(desired)
    transformation_switches += max(0, len(current) - len(target.transformations))
    return ingredient_switches + transformation_switches


def _find_event(values, desired, start: int) -> int | None:
    for index in range(start, len(values)):
        if values[index] == desired:
            return index
    return None


def _rewrite_events(
    events: Sequence[TransformationEvent], replacements: Sequence[TransferSwitch]
) -> tuple[TransformationEvent, ...]:
    mapping = {str(item.from_value): str(item.to_value) for item in replacements}
    return tuple(
        TransformationEvent(item.operation_id, mapping.get(item.target, item.target))
        for item in events
    )


def _lcs_length(
    left: Sequence[TransformationEvent], right: Sequence[TransformationEvent]
) -> int:
    previous = [0] * (len(right) + 1)
    for left_item in left:
        current = [0]
        for index, right_item in enumerate(right, start=1):
            if left_item == right_item:
                current.append(previous[index - 1] + 1)
            else:
                current.append(max(current[-1], previous[index]))
        previous = current
    return previous[-1]


def _dice(common: int, left: int, right: int) -> float:
    denominator = left + right
    return 2.0 * common / denominator if denominator else 1.0


def _low_confidence_count(recipe: ExploratoryRecipe) -> int:
    return sum(
        item.low_confidence
        for item in (*recipe.ingredient_traces, *recipe.operation_traces)
    )
