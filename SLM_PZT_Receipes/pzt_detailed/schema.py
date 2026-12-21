from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional, Tuple


CONTRACT_VERSION = "pzt-detailed-switches/v5.0.0"
PREPARATION = "PREPARATION"


@dataclass(frozen=True)
class OperationParameters:
    temperature: Optional[str] = None
    duration: Optional[str] = None
    vessel: Optional[str] = None
    outcome: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class DetailedIngredient:
    occurrence_id: str
    raw_line: str
    precise_name: str
    normalized_name: str
    abstract_id: str
    quantity: Optional[str]
    unit: Optional[str]
    descriptors: Tuple[str, ...] = ()
    preparation_states: Tuple[str, ...] = ()
    low_confidence: bool = False

    def structural_key(self) -> tuple:
        return self.normalized_name, self.preparation_states

    def scientific_dict(self) -> dict:
        return {
            "normalized_name": self.normalized_name,
            "quantity": self.quantity,
            "unit": self.unit,
            "descriptors": list(self.descriptors),
            "preparation_states": list(self.preparation_states),
        }

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class DetailedOperation:
    occurrence_id: str
    step_index: int
    raw_instruction: str
    raw_span: str
    operation_id: str
    target: str = PREPARATION
    parameters: OperationParameters = OperationParameters()
    low_confidence: bool = False

    def structural_key(self) -> tuple:
        return self.operation_id, self.target

    def scientific_dict(self) -> dict:
        return {
            "operation_id": self.operation_id,
            "target": self.target,
            "parameters": self.parameters.to_dict(),
        }

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class DetailedRecipe:
    recipe_id: str
    title: str
    raw_ingredients: Tuple[str, ...]
    raw_instructions: Tuple[str, ...]
    ingredients: Tuple[DetailedIngredient, ...]
    operations: Tuple[DetailedOperation, ...]
    completeness: str
    completeness_reasons: Tuple[str, ...] = ()

    def scientific_dict(self) -> dict:
        ingredients = sorted(
            (item.scientific_dict() for item in self.ingredients),
            key=lambda item: (
                item["normalized_name"],
                tuple(item["preparation_states"]),
                item["quantity"] or "",
                item["unit"] or "",
                tuple(item["descriptors"]),
            ),
        )
        return {
            "ingredients": ingredients,
            "operations": [item.scientific_dict() for item in self.operations],
        }

    def to_dict(self) -> dict:
        return {
            "recipe_id": self.recipe_id,
            "title": self.title,
            "raw_ingredients": list(self.raw_ingredients),
            "raw_instructions": list(self.raw_instructions),
            "ingredients": [item.to_dict() for item in self.ingredients],
            "operations": [item.to_dict() for item in self.operations],
            "completeness": self.completeness,
            "completeness_reasons": list(self.completeness_reasons),
        }

    @classmethod
    def from_dict(cls, value: dict) -> "DetailedRecipe":
        return cls(
            recipe_id=str(value["recipe_id"]),
            title=str(value["title"]),
            raw_ingredients=tuple(value.get("raw_ingredients", ())),
            raw_instructions=tuple(value.get("raw_instructions", ())),
            ingredients=tuple(
                DetailedIngredient(
                    occurrence_id=str(item["occurrence_id"]),
                    raw_line=str(item["raw_line"]),
                    precise_name=str(item["precise_name"]),
                    normalized_name=str(item["normalized_name"]),
                    abstract_id=str(item["abstract_id"]),
                    quantity=item.get("quantity"),
                    unit=item.get("unit"),
                    descriptors=tuple(item.get("descriptors", ())),
                    preparation_states=tuple(
                        item.get("preparation_states", ())
                    ),
                    low_confidence=bool(item.get("low_confidence", False)),
                )
                for item in value.get("ingredients", ())
            ),
            operations=tuple(
                DetailedOperation(
                    occurrence_id=str(item["occurrence_id"]),
                    step_index=int(item["step_index"]),
                    raw_instruction=str(item["raw_instruction"]),
                    raw_span=str(item["raw_span"]),
                    operation_id=str(item["operation_id"]),
                    target=str(item.get("target", PREPARATION)),
                    parameters=OperationParameters(
                        **item.get("parameters", {})
                    ),
                    low_confidence=bool(item.get("low_confidence", False)),
                )
                for item in value.get("operations", ())
            ),
            completeness=str(value["completeness"]),
            completeness_reasons=tuple(value.get("completeness_reasons", ())),
        )


@dataclass(frozen=True)
class DetailedSwitch:
    action: str
    component: str
    from_value: Optional[dict] = None
    to_value: Optional[dict] = None
    source_position: Optional[int] = None
    target_position: Optional[int] = None
    field: Optional[str] = None
    reason: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class DetailedTransferScript:
    source_hash: str
    target_hash: str
    structural_switches: Tuple[DetailedSwitch, ...]
    parameter_changes: Tuple[DetailedSwitch, ...]
    preserved_ingredients: int
    preserved_operations: int
    contract_version: str = CONTRACT_VERSION

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class DetailedReplayResult:
    recipe: DetailedRecipe
    scientific_hash: str
    target_hash: str
    equivalent: bool
    applied_structural_switches: int
    applied_parameter_changes: int


@dataclass(frozen=True)
class AbstractNeighbor:
    source_index: int
    target_index: int
    switch_count: int
    switch_ratio: float
    ingredient_overlap: float
    transformation_conservation: float
    semantic_similarity: float

    def ranking_key(self, target_id: str) -> tuple:
        return (
            self.switch_count,
            self.switch_ratio,
            -self.transformation_conservation,
            -self.ingredient_overlap,
            -self.semantic_similarity,
            target_id,
        )


@dataclass(frozen=True)
class DetailedCandidate:
    source_index: int
    target_index: int
    structural_switch_count: int
    structural_switch_ratio: float
    preserved_elements: int
    low_confidence_projections: int
    replay_equivalent: bool
    script: DetailedTransferScript
    abstract_neighbor: AbstractNeighbor
    formulation: str
    status: str = "DETAILED_NEIGHBOR_CANDIDATE"

    def ranking_key(self, target_id: str) -> tuple:
        return (
            self.structural_switch_count,
            self.structural_switch_ratio,
            -self.preserved_elements,
            self.low_confidence_projections,
            *self.abstract_neighbor.ranking_key(target_id),
        )
