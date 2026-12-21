from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class GraphToken:
    token_type: str
    unit_kind: str
    stable_key: str
    payload: Dict[str, Any]

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict) -> "GraphToken":
        return cls(
            token_type=str(value["token_type"]),
            unit_kind=str(value["unit_kind"]),
            stable_key=str(value["stable_key"]),
            payload=dict(value.get("payload") or {}),
        )


@dataclass(frozen=True)
class Switch:
    action: str
    source_position: int
    target_position: int
    from_token: Optional[GraphToken]
    to_token: Optional[GraphToken]
    cost: int
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict) -> "Switch":
        from_value = value.get("from_token")
        to_value = value.get("to_token")
        return cls(
            action=str(value["action"]),
            source_position=int(value["source_position"]),
            target_position=int(value["target_position"]),
            from_token=GraphToken.from_dict(from_value) if from_value else None,
            to_token=GraphToken.from_dict(to_value) if to_value else None,
            cost=int(value["cost"]),
            reason=str(value["reason"]),
        )


@dataclass(frozen=True)
class EditScript:
    source_graph_hash: str
    target_graph_hash: str
    source_unit_count: int
    target_unit_count: int
    switches: List[Switch]
    total_cost: int
    preserved_unit_count: int
    contract_version: str = "pzt-levenshtein-unit/v1.0.0"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict) -> "EditScript":
        return cls(
            source_graph_hash=str(value["source_graph_hash"]),
            target_graph_hash=str(value["target_graph_hash"]),
            source_unit_count=int(value["source_unit_count"]),
            target_unit_count=int(value["target_unit_count"]),
            switches=[Switch.from_dict(item) for item in value.get("switches", [])],
            total_cost=int(value["total_cost"]),
            preserved_unit_count=int(value["preserved_unit_count"]),
            contract_version=str(value.get("contract_version", "")),
        )


@dataclass(frozen=True)
class ReplayResult:
    graph_hash: str
    target_graph_hash: Optional[str]
    equivalent: Optional[bool]
    unit_count: int
    consumed_source_units: int
    produced_target_units: int
    graph: Any = field(repr=False)

    def to_dict(self) -> dict:
        value = asdict(self)
        value.pop("graph", None)
        return value


@dataclass(frozen=True)
class TransferResult:
    source_recipe_id: str
    target_recipe_id: str
    d_edit: int
    d_norm: float
    matched_units_count: int
    source_units_count: int
    target_units_count: int
    conservation_score: float
    t_raw: float
    novelty_factor: float
    pzt_score: float
    replay_graph_hash: str
    replay_equivalent: bool
    edit_script: EditScript
    contract_version: str = "pzt-levenshtein-unit/v1.0.0"

    def to_dict(self) -> dict:
        return asdict(self)
