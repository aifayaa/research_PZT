from __future__ import annotations

from bisect import insort
from dataclasses import dataclass, replace
from typing import Callable, List, Sequence

import numpy as np

from pzt_exploratory.ranking import (
    ExhaustiveTopKRanker,
    _fast_switch_count,
    _score_candidate,
)
from pzt_exploratory.schema import ExploratoryRecipe

from .alignment import generate_detailed_script
from .rendering import render_chef_formulation
from .replay import apply_detailed_script
from .schema import (
    AbstractNeighbor,
    DetailedCandidate,
    DetailedRecipe,
)


@dataclass(frozen=True)
class RetrievalEvidence:
    recipes: int
    abstract_candidate_k: int
    candidates_retrieved: int
    exact_pairs_evaluated: int
    duplicate_pairs_skipped: int


@dataclass(frozen=True)
class DetailedRankingEvidence:
    detailed_pairs_evaluated: int
    candidates_published: int
    sources_with_top_k: int
    all_replays_exact: bool


@dataclass(frozen=True)
class _Primary:
    target_index: int
    switch_count: int
    switch_ratio: float

    @property
    def key(self) -> tuple:
        return self.switch_count, self.switch_ratio


class AbstractCandidateRetriever:
    """Retrieve exact V4 top-k while retaining only lightweight evidence."""

    def __init__(self, ranker: ExhaustiveTopKRanker) -> None:
        self.ranker = ranker
        self.recipes = ranker.recipes

    def retrieve(
        self,
        *,
        top_k: int = 50,
        progress: Callable[[int, int], None] | None = None,
        source_indices: Sequence[int] | None = None,
    ) -> tuple[list[list[AbstractNeighbor]], RetrievalEvidence]:
        rows = []
        exact_pairs = 0
        duplicate_pairs = 0
        count = len(self.recipes)
        indices = range(count) if source_indices is None else list(source_indices)
        if len(set(indices)) != len(indices) or any(i < 0 or i >= count for i in indices):
            raise ValueError("Invalid retrieval source indices")
        for source_index in indices:
            source = self.recipes[source_index]
            lower_bounds = self.ranker._lower_bounds(source_index)
            order = np.lexsort((np.arange(count), lower_bounds))
            pool: List[_Primary] = []
            best_primary_keys: list[tuple[int, float]] = []
            boundary: tuple[int, float] | None = None
            for value in order:
                target_index = int(value)
                if target_index == source_index:
                    continue
                if (
                    self.ranker._hashes[target_index]
                    == self.ranker._hashes[source_index]
                ):
                    duplicate_pairs += 1
                    continue
                if boundary is not None and int(lower_bounds[target_index]) > boundary[0]:
                    break
                target = self.recipes[target_index]
                switch_count = _fast_switch_count(
                    source.scientific, target.scientific
                )
                exact_pairs += 1
                denominator = max(
                    1,
                    len(source.scientific.ingredients)
                    + len(source.scientific.transformations),
                    len(target.scientific.ingredients)
                    + len(target.scientific.transformations),
                )
                item = _Primary(
                    target_index=target_index,
                    switch_count=switch_count,
                    switch_ratio=switch_count / denominator,
                )
                if boundary is None or item.key <= boundary:
                    pool.append(item)
                    insort(best_primary_keys, item.key)
                    if len(best_primary_keys) > top_k:
                        best_primary_keys.pop()
                    if len(best_primary_keys) == top_k:
                        boundary = best_primary_keys[-1]
            if boundary is not None:
                pool = [
                    candidate
                    for candidate in pool
                    if candidate.key <= boundary
                ]
            scored = [
                _score_candidate(
                    source,
                    self.recipes[item.target_index],
                    source_index=source_index,
                    target_index=item.target_index,
                    semantic_similarity=self.ranker._semantic_pair(
                        source_index, item.target_index
                    ),
                    source_hash=self.ranker._hashes[source_index],
                    target_hash=self.ranker._hashes[item.target_index],
                )
                for item in pool
            ]
            scored.sort(
                key=lambda candidate: candidate.ranking_key(
                    self.recipes[candidate.target_index].recipe_id
                )
            )
            rows.append(
                [
                    AbstractNeighbor(
                        source_index=item.source_index,
                        target_index=item.target_index,
                        switch_count=item.switch_count,
                        switch_ratio=item.switch_ratio,
                        ingredient_overlap=item.ingredient_overlap,
                        transformation_conservation=item.transformation_conservation,
                        semantic_similarity=item.semantic_similarity,
                    )
                    for item in scored[:top_k]
                ]
            )
            if progress:
                progress(source_index + 1, count)
        return rows, RetrievalEvidence(
            recipes=count,
            abstract_candidate_k=top_k,
            candidates_retrieved=sum(len(row) for row in rows),
            exact_pairs_evaluated=exact_pairs,
            duplicate_pairs_skipped=duplicate_pairs,
        )


def rerank_detailed(
    detailed_recipes: Sequence[DetailedRecipe],
    abstract_rows: Sequence[Sequence[AbstractNeighbor]],
    *,
    top_k: int = 3,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[list[list[DetailedCandidate]], DetailedRankingEvidence]:
    results = []
    evaluated = 0
    all_exact = True
    complete_sources = 0
    total = len(detailed_recipes)
    for source_index, abstract_candidates in enumerate(abstract_rows):
        source = detailed_recipes[source_index]
        candidates = []
        for abstract in abstract_candidates:
            target = detailed_recipes[abstract.target_index]
            script = generate_detailed_script(source, target)
            replay = apply_detailed_script(source, script)
            if not replay.equivalent:
                raise RuntimeError(
                    "detailed replay failed: "
                    f"{source.recipe_id} -> {target.recipe_id}"
                )
            all_exact = all_exact and replay.equivalent
            switch_count = len(script.structural_switches)
            denominator = max(
                1,
                len(source.ingredients) + len(source.operations),
                len(target.ingredients) + len(target.operations),
            )
            candidates.append(
                DetailedCandidate(
                    source_index=source_index,
                    target_index=abstract.target_index,
                    structural_switch_count=switch_count,
                    structural_switch_ratio=switch_count / denominator,
                    preserved_elements=(
                        script.preserved_ingredients + script.preserved_operations
                    ),
                    low_confidence_projections=_low_confidence(source)
                    + _low_confidence(target),
                    replay_equivalent=replay.equivalent,
                    script=script,
                    abstract_neighbor=abstract,
                    formulation="",
                )
            )
            evaluated += 1
        candidates.sort(
            key=lambda item: item.ranking_key(
                detailed_recipes[item.target_index].recipe_id
            )
        )
        selected = []
        for item in candidates[:top_k]:
            target = detailed_recipes[item.target_index]
            selected.append(
                replace(
                    item,
                    formulation=render_chef_formulation(
                        source, target, item.script
                    ),
                )
            )
        if len(selected) == top_k:
            complete_sources += 1
        results.append(selected)
        if progress:
            progress(source_index + 1, total)
    return results, DetailedRankingEvidence(
        detailed_pairs_evaluated=evaluated,
        candidates_published=sum(len(row) for row in results),
        sources_with_top_k=complete_sources,
        all_replays_exact=all_exact,
    )


def _low_confidence(recipe: DetailedRecipe) -> int:
    return sum(item.low_confidence for item in recipe.ingredients) + sum(
        item.low_confidence for item in recipe.operations
    )
