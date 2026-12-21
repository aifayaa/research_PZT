from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional, Tuple


@dataclass(frozen=True)
class ProjectionCandidate:
    concept_id: str
    label: str
    score: float
    best_alias: str


@dataclass(frozen=True)
class ProjectionDecision:
    kind: str
    surface: str
    normalized_surface: str
    status: str
    relation: str
    concept_id: Optional[str]
    score: float
    margin: float
    lexical_support: bool
    candidates: Tuple[ProjectionCandidate, ...]
    reasons: Tuple[str, ...]
    model_id: str
    model_revision: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Resolution:
    kind: str
    surface: str
    concept_id: Optional[str]
    relation: str
    ignored: bool = False


@dataclass(frozen=True)
class PromotionRecord:
    kind: str
    surface: str
    normalized_surface: str
    concept_id: Optional[str]
    relation: str
    status: str
    evidence: dict

    def to_dict(self) -> dict:
        return asdict(self)
