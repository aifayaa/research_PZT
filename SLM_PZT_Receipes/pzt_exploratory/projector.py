from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List

from pzt_core.semantic_memory import DEFAULT_SEMANTIC_MEMORY, SemanticMemory, normalize_alias
from pzt_semantic.backend import LocalEmbeddingBackend
from pzt_semantic.projector import ProjectionPolicy, SemanticProjector
from pzt_semantic.schema import ProjectionCandidate, ProjectionDecision


@dataclass(frozen=True)
class ExploratoryProjectionPolicy:
    low_confidence_score: float = 0.65
    top_k: int = 5


class PermissiveSemanticProjector:
    """Resolve every non-noise surface while retaining auditable uncertainty."""

    def __init__(
        self,
        *,
        backend: LocalEmbeddingBackend | None = None,
        memory: SemanticMemory = DEFAULT_SEMANTIC_MEMORY,
        policy: ExploratoryProjectionPolicy = ExploratoryProjectionPolicy(),
    ) -> None:
        self.backend = backend or LocalEmbeddingBackend()
        self.memory = memory
        self.policy = policy
        self._semantic = SemanticProjector(
            backend=self.backend,
            memory=memory,
            policy=ProjectionPolicy(
                ingredient_threshold=0.0,
                operation_threshold=0.0,
                minimum_margin=-1.0,
                top_k=policy.top_k,
                require_lexical_support=False,
            ),
        )
        self._ingredient_aliases = self._build_ingredient_aliases()

    def project(self, kind: str, surface: str) -> ProjectionDecision:
        return self.project_many(kind, [surface])[0]

    def project_many(self, kind: str, surfaces: Iterable[str]) -> List[ProjectionDecision]:
        values = list(surfaces)
        decisions: List[ProjectionDecision | None] = [None] * len(values)
        semantic_values: List[str] = []
        semantic_indices: List[int] = []
        for index, surface in enumerate(values):
            normalized = normalize_alias(surface)
            exact = self.memory.lookup(kind, normalized)
            if exact:
                decisions[index] = self._fixed_decision(
                    kind, surface, exact.canonical_id, "exact_semantic_memory"
                )
                continue
            if kind == "ingredient":
                base = self._contained_base(normalized)
                if base is not None:
                    decisions[index] = self._fixed_decision(
                        kind, surface, base[0], "contained_base_anchor", label=base[1]
                    )
                    continue
            semantic_indices.append(index)
            semantic_values.append(surface)
        if semantic_values:
            projected = self._semantic.project_many(kind, semantic_values)
            for index, decision in zip(semantic_indices, projected):
                decisions[index] = decision
        return [item for item in decisions if item is not None]

    def _build_ingredient_aliases(self) -> list[tuple[tuple[str, ...], str, str]]:
        aliases = []
        for concept in self.memory.concepts("ingredient"):
            for alias in concept.aliases:
                tokens = tuple(normalize_alias(alias).split())
                if tokens:
                    aliases.append((tokens, concept.canonical_id, concept.label))
        return sorted(aliases, key=lambda item: (-len(item[0]), -len(" ".join(item[0])), item[1]))

    def _contained_base(self, normalized: str) -> tuple[str, str] | None:
        tokens = normalized.split()
        for alias_tokens, concept_id, label in self._ingredient_aliases:
            width = len(alias_tokens)
            if any(tuple(tokens[index : index + width]) == alias_tokens for index in range(len(tokens) - width + 1)):
                return concept_id, label
        return None

    def _fixed_decision(
        self,
        kind: str,
        surface: str,
        concept_id: str,
        method: str,
        *,
        label: str | None = None,
    ) -> ProjectionDecision:
        normalized = normalize_alias(surface)
        concept = self.memory.lookup(kind, normalized)
        concept_label = label or (concept.label if concept else concept_id)
        return ProjectionDecision(
            kind=kind,
            surface=surface,
            normalized_surface=normalized,
            status="AUTO_ACCEPTED",
            relation="ALIAS_OF",
            concept_id=concept_id,
            score=1.0,
            margin=1.0,
            lexical_support=True,
            candidates=(ProjectionCandidate(concept_id, concept_label, 1.0, normalized),),
            reasons=(method,),
            model_id=self.backend.model_id,
            model_revision=self.backend.model_revision,
        )
