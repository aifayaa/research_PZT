from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from . import VERSION


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RecipeStimulus(Record):
    recipe_id: str
    title: str
    ingredients: List[str]
    instructions: List[str]


class PairStimulus(Record):
    pair_id: str
    source: RecipeStimulus
    target: RecipeStimulus


class PairModelEvidence(Record):
    pair_id: str
    bucket: Literal["strong", "low", "random"]
    structural_switch_count: int
    structural_switch_ratio: float
    parameter_change_count: int
    preserved_elements: int
    low_confidence_projections: int
    replay_equivalent: bool
    v5_ranking_key: list
    retrieved_rank_percentile: Optional[float]
    script: dict
    formulation: str


class ExperimentProtocol(Record):
    version: str = VERSION
    seed: str = "pzt-human-2026-09-10"
    phases: List[str] = ["titles", "ingredients", "full"]
    trial_order: Literal["phase-major/1.0", "pair-major/1.0"] = "phase-major/1.0"
    delays_seconds: Dict[str, int] = {"titles": 2, "ingredients": 5, "full": 10}
    lists: List[List[str]]
    pairs_per_bucket: int = 30
    rating_min: int = 1
    rating_max: int = 6
    primary_predictor: str = "structural_switch_ratio"
    primary_outcome: str = "full_phase_pair_mean_rating"
    consent_version: str = "pzt-consent/1.0"
    question: str = (
        "If you already knew how to make A, how easy would it be to adapt it to make B?"
    )
    title: str = "Étude d’adaptation de recettes"
    recipe_language: Literal["en", "fr"] = "en"
    target_per_list: int = Field(default=6, ge=1, le=1000)
    minimum_per_list: int = Field(default=4, ge=1, le=1000)
    analysis_plan: str = "prespecified-v1"
    questionnaire: Optional[dict] = None
    journey: Literal["adaptation-v3", "example-v4"] = "adaptation-v3"
    task: Optional[dict] = None


class ParticipantSession(Record):
    participant_id: str
    list_index: int
    seed: str
    mode: Literal["debug", "experiment"]
    protocol_hash: str
    consent_version: str
    consent_at: float
    profile: dict


class TrialResponse(Record):
    trial_id: str
    rating: StrictInt = Field(ge=1, le=6)
    confidence: StrictInt = Field(ge=1, le=6)
    comment: str = Field(default="", max_length=2000)
