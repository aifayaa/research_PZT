"""Authoritative unit-Levenshtein PZT model."""

from .distance import generate_switches
from .replay import ReplayValidationError, apply_switches
from .scoring import score_transfer

CONTRACT_VERSION = "pzt-levenshtein-unit/v1.0.0"

__all__ = [
    "CONTRACT_VERSION",
    "ReplayValidationError",
    "apply_switches",
    "generate_switches",
    "score_transfer",
]
