from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional, Tuple

from pzt_transfer_v2.schema import TransferRecipe, TransferScript


CONTRACT_VERSION = "pzt-exploratory-top3/v4.0.0"


@dataclass(frozen=True)
class ProjectionTrace:
    kind: str
    raw: str
    normalized: str
    concept_id: Optional[str]
    concept_label: Optional[str]
    method: str
    score: float
    margin: float
    alternatives: Tuple[dict, ...]
    ignored: bool = False
    low_confidence: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ExploratoryRecipe:
    scientific: TransferRecipe
    ingredient_traces: Tuple[ProjectionTrace, ...]
    operation_traces: Tuple[ProjectionTrace, ...]

    @property
    def recipe_id(self) -> str:
        return self.scientific.recipe_id

    @property
    def title(self) -> str:
        return self.scientific.title

    def to_dict(self) -> dict:
        return {
            "recipe_id": self.recipe_id,
            "title": self.title,
            "ingredients": list(self.scientific.ingredients),
            "transformations": [item.to_dict() for item in self.scientific.transformations],
            "ingredient_traces": [item.to_dict() for item in self.ingredient_traces],
            "operation_traces": [item.to_dict() for item in self.operation_traces],
        }


@dataclass(frozen=True)
class RankedCandidate:
    source_index: int
    target_index: int
    switch_count: int
    switch_ratio: float
    ingredient_overlap: float
    transformation_conservation: float
    semantic_similarity: float
    replay_equivalent: bool
    script: TransferScript
    source_low_confidence_projections: int
    target_low_confidence_projections: int
    contract_version: str = CONTRACT_VERSION

    def ranking_key(self, target_id: str) -> tuple:
        return (
            self.switch_count,
            self.switch_ratio,
            -self.transformation_conservation,
            -self.ingredient_overlap,
            -self.semantic_similarity,
            target_id,
        )

    def to_dict(self) -> dict:
        return asdict(self)
