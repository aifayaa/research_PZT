from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import List, Optional, Tuple

from . import CONTRACT_VERSION


PREPARATION = "PREPARATION"


@dataclass(frozen=True, order=True)
class TransformationEvent:
    operation_id: str
    target: str = PREPARATION

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class TransferRecipe:
    recipe_id: str
    title: str
    ingredients: Tuple[str, ...]
    transformations: Tuple[TransformationEvent, ...]
    ignored_minor_ingredients: Tuple[str, ...] = ()
    ignored_operations: Tuple[str, ...] = ()
    unknown_ingredients: Tuple[str, ...] = ()
    unknown_operations: Tuple[str, ...] = ()

    def scientific_dict(self) -> dict:
        return {
            "ingredients": list(self.ingredients),
            "transformations": [item.to_dict() for item in self.transformations],
        }

    def with_scientific_state(
        self,
        *,
        ingredients: Tuple[str, ...],
        transformations: Tuple[TransformationEvent, ...],
    ) -> "TransferRecipe":
        return replace(self, ingredients=ingredients, transformations=transformations)


@dataclass(frozen=True)
class TransferSwitch:
    action: str
    from_value: Optional[object] = None
    to_value: Optional[object] = None
    source_position: Optional[int] = None
    target_position: Optional[int] = None
    before: Optional[TransformationEvent] = None

    def to_dict(self) -> dict:
        value = asdict(self)
        return value


@dataclass(frozen=True)
class TransferScript:
    source_hash: str
    target_hash: str
    switches: Tuple[TransferSwitch, ...]
    contract_version: str = CONTRACT_VERSION

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ReplayResult:
    recipe: TransferRecipe = field(repr=False)
    scientific_hash: str
    target_hash: str
    equivalent: bool
    applied_switches: int


@dataclass(frozen=True)
class TransferDecision:
    verdict: str
    reasons: Tuple[str, ...]
    script: Optional[TransferScript]
    replay_equivalent: bool
    ingredient_overlap: float
    transformation_conservation: float
    switch_count: int
    switch_ratio: float
    diagnostic_score: float
    contract_version: str = CONTRACT_VERSION

    @property
    def transferable(self) -> bool:
        return self.verdict == "TRANSFERABLE"

    def ranking_key(self) -> tuple:
        return (
            self.switch_count,
            -self.ingredient_overlap,
            -self.transformation_conservation,
        )
