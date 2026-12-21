from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import List, Sequence

import numpy as np

from pzt_transfer_v2.schema import TransferRecipe

from .backend import LocalEmbeddingBackend, hash_vectors


@dataclass(frozen=True)
class NeighborPair:
    source_index: int
    target_index: int
    ingredient_similarity: float
    transformation_similarity: float
    retrieval_score: float


class RecipeSemanticIndex:
    def __init__(
        self,
        recipes: Sequence[TransferRecipe],
        *,
        backend: LocalEmbeddingBackend,
        ingredient_weight: float = 0.65,
        concept_labels: dict[str, str] | None = None,
    ) -> None:
        if not 0.0 <= ingredient_weight <= 1.0:
            raise ValueError("ingredient_weight must be in [0,1]")
        self.recipes = list(recipes)
        self.backend = backend
        self.ingredient_weight = ingredient_weight
        self.concept_labels = dict(concept_labels or {})
        self.ingredient_vectors = backend.encode(
            [_ingredient_text(item, self.concept_labels) for item in self.recipes]
        )
        self.transformation_vectors = backend.encode(
            [_transformation_text(item, self.concept_labels) for item in self.recipes]
        )

    def neighbor_pairs(
        self,
        *,
        top_k: int = 10,
        block_size: int = 256,
        eligible_indices: Sequence[int] | None = None,
    ) -> List[NeighborPair]:
        pairs: dict[tuple[int, int], NeighborPair] = {}
        indices = np.asarray(
            list(eligible_indices) if eligible_indices is not None else range(len(self.recipes)),
            dtype=np.int64,
        )
        count = len(indices)
        if count < 2:
            return []
        ingredient_vectors = self.ingredient_vectors[indices]
        transformation_vectors = self.transformation_vectors[indices]
        operation_weight = 1.0 - self.ingredient_weight
        for start in range(0, count, block_size):
            stop = min(count, start + block_size)
            ingredient_scores = ingredient_vectors[start:stop] @ ingredient_vectors.T
            operation_scores = (
                transformation_vectors[start:stop] @ transformation_vectors.T
            )
            combined = (
                self.ingredient_weight * ingredient_scores
                + operation_weight * operation_scores
            )
            for local_index, source_local_index in enumerate(range(start, stop)):
                combined[local_index, source_local_index] = -np.inf
                k = min(top_k, count - 1)
                candidates = np.argpartition(combined[local_index], -k)[-k:]
                candidates = sorted(
                    candidates,
                    key=lambda index: (-float(combined[local_index, index]), int(index)),
                )
                source_index = int(indices[source_local_index])
                for target_local_index in candidates:
                    target_index = int(indices[int(target_local_index)])
                    left, right = sorted((source_index, target_index))
                    key = (left, right)
                    record = NeighborPair(
                        source_index=left,
                        target_index=right,
                        ingredient_similarity=float(ingredient_scores[local_index, target_local_index]),
                        transformation_similarity=float(operation_scores[local_index, target_local_index]),
                        retrieval_score=float(combined[local_index, target_local_index]),
                    )
                    previous = pairs.get(key)
                    if previous is None or record.retrieval_score > previous.retrieval_score:
                        pairs[key] = record
        return sorted(
            pairs.values(),
            key=lambda item: (
                -item.retrieval_score,
                item.source_index,
                item.target_index,
            ),
        )

    def evidence(self) -> dict:
        return {
            "recipes": len(self.recipes),
            "dimension": self.backend.dimension,
            "ingredient_weight": self.ingredient_weight,
            "ingredient_vectors_sha256": hash_vectors(self.ingredient_vectors),
            "transformation_vectors_sha256": hash_vectors(self.transformation_vectors),
            "model": self.backend.evidence(),
        }

    def write(self, output_dir: Path) -> dict:
        output_dir.mkdir(parents=True, exist_ok=True)
        vectors_path = output_dir / "recipe_vectors.npz"
        np.savez_compressed(
            vectors_path,
            ingredient_vectors=self.ingredient_vectors,
            transformation_vectors=self.transformation_vectors,
        )
        metadata_path = output_dir / "recipe_index_metadata.json"
        evidence = self.evidence()
        evidence["vectors_file_sha256"] = hashlib.sha256(vectors_path.read_bytes()).hexdigest()
        metadata_path.write_text(
            json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return evidence


def _ingredient_text(recipe: TransferRecipe, labels: dict[str, str]) -> str:
    return "recipe structural ingredients: " + "; ".join(
        _label(item, labels) for item in recipe.ingredients
    )


def _transformation_text(recipe: TransferRecipe, labels: dict[str, str]) -> str:
    events = " then ".join(
        f"{_label(item.operation_id, labels)} on {_label(item.target, labels)}"
        for item in recipe.transformations
        if not item.operation_id.startswith("RAW_OP:")
    )
    return "ordered cooking transformations: " + events


def _label(concept_id: str, labels: dict[str, str]) -> str:
    if concept_id in labels:
        return labels[concept_id]
    return concept_id.removeprefix("ING_").removeprefix("OP_").replace("_", " ").lower()
