from __future__ import annotations

from typing import Optional

from pzt_core.semantic_memory import normalize_alias


INGREDIENT_FAMILIES = {
    "ING_CHICKEN": "PROTEIN",
    "ING_TOFU": "PROTEIN",
    "ING_FISH": "PROTEIN",
    "ING_EGG": "PROTEIN",
    "ING_BEAN": "PROTEIN",
    "ING_LENTIL": "PROTEIN",
    "ING_BUTTER": "FAT",
    "ING_OIL": "FAT",
}

MINOR_CANONICAL_IDS = {"ING_SALT", "ING_PEPPER"}
MINOR_SURFACES = {
    "allspice",
    "basil",
    "bay leaf",
    "cayenne",
    "chili powder",
    "cinnamon",
    "clove",
    "cloves",
    "coriander",
    "cumin",
    "dill",
    "food coloring",
    "garnish",
    "herb",
    "herbs",
    "nutmeg",
    "oregano",
    "paprika",
    "parsley",
    "pepper",
    "salt",
    "seasoning",
    "spice",
    "spices",
    "thyme",
}


def ingredient_family(canonical_id: str) -> Optional[str]:
    return INGREDIENT_FAMILIES.get(canonical_id)


def is_minor_ingredient(
    *, canonical_id: str | None, raw: str, descriptors: list[str]
) -> bool:
    if canonical_id in MINOR_CANONICAL_IDS:
        return True
    normalized = normalize_alias(raw)
    descriptor_text = " ".join(normalize_alias(item) for item in descriptors)
    if "optional" in normalized or "optional" in descriptor_text:
        return True
    tokens = set(normalized.split())
    return any(surface == normalized or set(surface.split()) <= tokens for surface in MINOR_SURFACES)
