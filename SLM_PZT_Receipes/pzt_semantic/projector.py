from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List

import numpy as np

from pzt_core.semantic_memory import DEFAULT_SEMANTIC_MEMORY, SemanticMemory, normalize_alias

from .backend import LocalEmbeddingBackend
from .schema import ProjectionCandidate, ProjectionDecision


CONTEXT_PREFIX = {
    "ingredient": "food ingredient: ",
    "operation": "cooking transformation: ",
}

SAFE_ALIAS_MODIFIERS = {
    "additional",
    "all",
    "purpose",
    "plain",
    "unbleached",
    "fresh",
    "frozen",
    "dried",
    "raw",
    "cooked",
    "boiled",
    "boned",
    "peeled",
    "sliced",
    "diced",
    "chopped",
    "minced",
    "grated",
    "large",
    "medium",
    "small",
    "lg",
    "med",
    "cup",
    "cups",
    "ounce",
    "ounces",
    "gram",
    "grams",
    "pound",
    "pounds",
    "lb",
    "lbs",
    "package",
    "pkg",
    "can",
    "jar",
    "bottle",
    "carton",
    "stick",
    "head",
    "bunch",
    "bunches",
    "dozen",
    "of",
}


@dataclass(frozen=True)
class ProjectionPolicy:
    ingredient_threshold: float = 0.78
    operation_threshold: float = 0.80
    minimum_margin: float = 0.08
    top_k: int = 5
    require_lexical_support: bool = True

    def threshold(self, kind: str) -> float:
        return (
            self.ingredient_threshold if kind == "ingredient" else self.operation_threshold
        )


class SemanticProjector:
    def __init__(
        self,
        *,
        backend: LocalEmbeddingBackend | None = None,
        memory: SemanticMemory = DEFAULT_SEMANTIC_MEMORY,
        policy: ProjectionPolicy = ProjectionPolicy(),
    ) -> None:
        self.backend = backend or LocalEmbeddingBackend()
        self.memory = memory
        self.policy = policy
        self._indexes: Dict[str, tuple] = {}

    def project(self, kind: str, surface: str) -> ProjectionDecision:
        return self.project_many(kind, [surface])[0]

    def project_many(self, kind: str, surfaces: Iterable[str]) -> List[ProjectionDecision]:
        surface_list = list(surfaces)
        if kind not in CONTEXT_PREFIX:
            raise ValueError(f"unsupported projection kind: {kind}")
        decisions: List[ProjectionDecision | None] = []
        pending: List[tuple[int, str, str]] = []
        for surface in surface_list:
            normalized = normalize_alias(surface)
            existing = self.memory.lookup(kind, normalized)
            if existing:
                decisions.append(self._known_decision(kind, surface, normalized, existing.canonical_id))
            else:
                pending.append((len(decisions), surface, normalized))
                decisions.append(None)
        if pending:
            queries = self.backend.encode(
                [CONTEXT_PREFIX[kind] + item[2] for item in pending]
            )
            for (index, surface, normalized), query in zip(pending, queries):
                decisions[index] = self._project_vector(kind, surface, normalized, query)
        return [item for item in decisions if item is not None]

    def _project_vector(self, kind: str, surface: str, normalized: str, query) -> ProjectionDecision:
        concept_ids, labels, aliases, vectors = self._index(kind)
        scores = vectors @ query
        best_by_concept: Dict[str, tuple[float, str, str]] = {}
        for index, score in enumerate(scores):
            current = best_by_concept.get(concept_ids[index])
            candidate = (float(score), aliases[index], labels[index])
            if current is None or candidate[0] > current[0]:
                best_by_concept[concept_ids[index]] = candidate
        ordered = sorted(
            best_by_concept.items(), key=lambda item: (-item[1][0], item[0])
        )
        candidates = tuple(
            ProjectionCandidate(
                concept_id=concept_id,
                label=value[2],
                score=value[0],
                best_alias=value[1],
            )
            for concept_id, value in ordered[: self.policy.top_k]
        )
        if not candidates:
            return self._decision(kind, surface, normalized, candidates, ("no_anchor",))
        score = candidates[0].score
        runner_up = candidates[1].score if len(candidates) > 1 else 0.0
        margin = score - runner_up
        lexical = _lexical_support(normalized, candidates[0].best_alias)
        reasons: List[str] = []
        if score < self.policy.threshold(kind):
            reasons.append("score_below_threshold")
        if margin < self.policy.minimum_margin:
            reasons.append("margin_below_threshold")
        if self.policy.require_lexical_support and not lexical:
            reasons.append("missing_lexical_support")
        status = "AUTO_ACCEPTED" if not reasons else "PROPOSED"
        return ProjectionDecision(
            kind=kind,
            surface=surface,
            normalized_surface=normalized,
            status=status,
            relation="ALIAS_OF" if status == "AUTO_ACCEPTED" else "SEMANTIC_NEIGHBOR",
            concept_id=candidates[0].concept_id if status == "AUTO_ACCEPTED" else None,
            score=score,
            margin=margin,
            lexical_support=lexical,
            candidates=candidates,
            reasons=tuple(reasons),
            model_id=self.backend.model_id,
            model_revision=self.backend.model_revision,
        )

    def _known_decision(self, kind, surface, normalized, concept_id):
        return ProjectionDecision(
            kind=kind,
            surface=surface,
            normalized_surface=normalized,
            status="KNOWN",
            relation="ALIAS_OF",
            concept_id=concept_id,
            score=1.0,
            margin=1.0,
            lexical_support=True,
            candidates=(),
            reasons=(),
            model_id=self.backend.model_id,
            model_revision=self.backend.model_revision,
        )

    def _index(self, kind: str) -> tuple:
        if kind in self._indexes:
            return self._indexes[kind]
        concept_ids: List[str] = []
        labels: List[str] = []
        aliases: List[str] = []
        texts: List[str] = []
        for concept in self.memory.concepts(kind):
            for alias in concept.aliases:
                concept_ids.append(concept.canonical_id)
                labels.append(concept.label)
                aliases.append(alias)
                texts.append(CONTEXT_PREFIX[kind] + alias)
        vectors = self.backend.encode(texts)
        self._indexes[kind] = (concept_ids, labels, aliases, vectors)
        return self._indexes[kind]

    def _decision(self, kind, surface, normalized, candidates, reasons):
        return ProjectionDecision(
            kind=kind,
            surface=surface,
            normalized_surface=normalized,
            status="PROPOSED",
            relation="SEMANTIC_NEIGHBOR",
            concept_id=None,
            score=0.0,
            margin=0.0,
            lexical_support=False,
            candidates=candidates,
            reasons=tuple(reasons),
            model_id=self.backend.model_id,
            model_revision=self.backend.model_revision,
        )


def _lexical_support(left: str, right: str) -> bool:
    left_tokens = set(normalize_alias(left).split())
    right_tokens = set(normalize_alias(right).split())
    if not right_tokens or not right_tokens <= left_tokens:
        return False
    return (left_tokens - right_tokens) <= SAFE_ALIAS_MODIFIERS
