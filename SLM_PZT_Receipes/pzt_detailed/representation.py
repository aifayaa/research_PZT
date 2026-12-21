from __future__ import annotations

import hashlib
import re
from typing import Dict, Iterable

from pzt_core.semantic_memory import normalize_alias
from pzt_core.semantic_schema import CanonicalizedRecipe
from pzt_exploratory.schema import ExploratoryRecipe, ProjectionTrace

from .schema import (
    PREPARATION,
    DetailedIngredient,
    DetailedOperation,
    DetailedRecipe,
    OperationParameters,
)


_LEADING_PACKAGING = re.compile(
    r"^(?:(?:small|large|medium)\s+)?"
    r"(?:box|jar|bottle|pkg|package|container|can|carton|tub|stick)\s+",
    re.IGNORECASE,
)
_TEMPERATURE = re.compile(
    r"\b(\d{2,3})\s*(?:°|degrees?)\s*([fFcC])?\b", re.IGNORECASE
)
_DURATION = re.compile(
    r"\b("
    r"(?:\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)"
    r"(?:\s*(?:-|to)\s*(?:\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?))?"
    r"\s*(?:seconds?|minutes?|mins?|hours?|hrs?)"
    r")\b",
    re.IGNORECASE,
)
_VESSELS = (
    "baking dish",
    "cookie sheet",
    "pie plate",
    "springform pan",
    "loaf pan",
    "cake pan",
    "saucepan",
    "skillet",
    "frying pan",
    "pan",
    "bowl",
    "rack",
    "mold",
    "mould",
    "pot",
)
_OUTCOME = re.compile(r"\buntil\s+(.+?)(?:[.;]|$)", re.IGNORECASE)


def build_detailed_recipe(
    recipe: CanonicalizedRecipe,
    exploratory: ExploratoryRecipe,
) -> DetailedRecipe:
    ingredient_traces = _trace_map(exploratory.ingredient_traces)
    operation_traces = _trace_map(exploratory.operation_traces)
    ingredients = []
    unresolved_ingredient_lines = []
    for index, ingredient in enumerate(recipe.canonical_ingredients):
        precise_name = _precise_name(
            ingredient.base_object_raw or ingredient.raw,
            raw_line=ingredient.raw,
        )
        if not precise_name:
            unresolved_ingredient_lines.append(ingredient.raw)
            continue
        trace = ingredient_traces.get(normalize_alias(ingredient.base_object_raw or ingredient.raw))
        abstract_id = (
            ingredient.canonical_ingredient_id
            or (trace.concept_id if trace else None)
            or _raw_concept_id(precise_name)
        )
        ingredients.append(
            DetailedIngredient(
                occurrence_id=f"ingredient_{index}",
                raw_line=ingredient.raw,
                precise_name=precise_name,
                normalized_name=normalize_alias(precise_name),
                abstract_id=abstract_id,
                quantity=ingredient.quantity,
                unit=ingredient.unit,
                descriptors=tuple(ingredient.descriptors),
                preparation_states=tuple(
                    state.canonical_state_id for state in ingredient.preparation_states
                ),
                low_confidence=bool(trace and trace.low_confidence),
            )
        )

    operations = []
    operation_index = 0
    for step in recipe.canonical_instruction_steps:
        for operation in step.canonical_operations:
            if _is_v5_false_operation(
                operation.operation_lemma_candidate,
                operation.raw_span,
                step.raw,
            ):
                continue
            trace = operation_traces.get(normalize_alias(operation.operation_lemma_candidate))
            operation_id = (
                operation.canonical_operation_id
                or (trace.concept_id if trace else None)
                or _raw_operation_id(operation.operation_lemma_candidate)
            )
            parameter_text = (
                step.raw
                if operation_id
                in {
                    "OP_BAKE",
                    "OP_BOIL",
                    "OP_BROWN",
                    "OP_CHILL",
                    "OP_COOL",
                    "OP_COOK",
                    "OP_FRY",
                    "OP_ROAST",
                }
                else operation.raw_span
            )
            operations.append(
                DetailedOperation(
                    occurrence_id=f"operation_{operation_index}",
                    step_index=step.step_index,
                    raw_instruction=step.raw,
                    raw_span=operation.raw_span,
                    operation_id=operation_id,
                    target=_resolve_target(
                        operation.input_candidates,
                        ingredients,
                        raw_span=operation.raw_span,
                    ),
                    parameters=extract_operation_parameters(parameter_text),
                    low_confidence=bool(trace and trace.low_confidence),
                )
            )
            operation_index += 1

    completeness_reasons = []
    if not ingredients:
        completeness_reasons.append("no_ingredients")
    if unresolved_ingredient_lines:
        completeness_reasons.append(
            f"unresolved_ingredient_lines:{len(unresolved_ingredient_lines)}"
        )
    if not recipe.raw_instructions:
        completeness_reasons.append("no_instructions")
    if not operations:
        completeness_reasons.append("no_recognized_operations")
    recognized_steps = len({operation.step_index for operation in operations})
    if recipe.raw_instructions and recognized_steps * 2 < len(recipe.raw_instructions):
        completeness_reasons.append("low_instruction_coverage")
    normalized_instructions = normalize_alias(" ".join(recipe.raw_instructions))
    if (
        len(recipe.raw_instructions) >= 4
        and ingredients
        and not any(
            ingredient.normalized_name
            and ingredient.normalized_name in normalized_instructions
            for ingredient in ingredients
        )
    ):
        completeness_reasons.append("ingredient_instruction_disconnect")
    completeness = "SOURCE_INCOMPLETE" if completeness_reasons else "SOURCE_COMPLETE"
    return DetailedRecipe(
        recipe_id=recipe.recipe_id,
        title=recipe.title,
        raw_ingredients=tuple(recipe.raw_ingredients),
        raw_instructions=tuple(recipe.raw_instructions),
        ingredients=tuple(ingredients),
        operations=tuple(operations),
        completeness=completeness,
        completeness_reasons=tuple(completeness_reasons),
    )


def extract_operation_parameters(
    text: str, *, fallback: str = ""
) -> OperationParameters:
    combined = text if text == fallback or not fallback else f"{text}. {fallback}"
    temperature_match = _TEMPERATURE.search(combined)
    duration_match = _DURATION.search(combined)
    normalized = normalize_alias(combined)
    vessel = next(
        (
            item
            for item in _VESSELS
            if re.search(rf"\b{re.escape(item)}s?\b", normalized)
        ),
        None,
    )
    outcome_match = _OUTCOME.search(combined)
    return OperationParameters(
        temperature=_temperature_value(temperature_match),
        duration=_clean_match(duration_match),
        vessel=vessel,
        outcome=outcome_match.group(1).strip() if outcome_match else None,
    )


def _trace_map(traces: Iterable[ProjectionTrace]) -> Dict[str, ProjectionTrace]:
    result: Dict[str, ProjectionTrace] = {}
    for trace in traces:
        result.setdefault(normalize_alias(trace.raw), trace)
    return result


def _is_v5_false_operation(
    lemma: str,
    raw_span: str,
    raw_instruction: str,
) -> bool:
    normalized_lemma = normalize_alias(lemma)
    normalized_span = normalize_alias(raw_span)
    normalized_instruction = normalize_alias(raw_instruction)
    if normalized_lemma == "bake" and normalized_span.startswith("baking "):
        return bool(
            re.search(
                r"\bbaking\s+(?:dish|pan|sheet|tin|tray)\b",
                normalized_instruction,
            )
        )
    if normalized_lemma == "brown" and normalized_span == "brown":
        return "until golden brown" in normalized_instruction
    return False


def _precise_name(value: str, *, raw_line: str = "") -> str:
    branded_number = re.search(r"\b(\d+)\s*-\s*([A-Za-z]+)\b", raw_line)
    if branded_number:
        return normalize_alias(
            f"{branded_number.group(1)} {branded_number.group(2)}"
        )
    normalized = normalize_alias(value)
    previous = None
    while normalized != previous:
        previous = normalized
        normalized = _LEADING_PACKAGING.sub("", normalized).strip()
    return normalized or normalize_alias(value)


def _raw_concept_id(value: str) -> str:
    digest = hashlib.sha1(normalize_alias(value).encode("utf-8")).hexdigest()[:12]
    return f"RAW_INGREDIENT_{digest}"


def _raw_operation_id(value: str) -> str:
    digest = hashlib.sha1(normalize_alias(value).encode("utf-8")).hexdigest()[:12]
    return f"RAW_OPERATION_{digest}"


def _resolve_target(
    candidates: Iterable[str],
    ingredients: Iterable[DetailedIngredient],
    *,
    raw_span: str,
) -> str:
    ingredient_list = list(ingredients)
    span = normalize_alias(raw_span)
    matches = []
    for candidate in candidates:
        normalized = normalize_alias(candidate)
        if not normalized or normalized not in span:
            continue
        for ingredient in ingredient_list:
            name = ingredient.normalized_name
            if name and (name == normalized or name in normalized or normalized in name):
                matches.append(name)
    unique = list(dict.fromkeys(matches))
    return unique[0] if len(unique) == 1 else PREPARATION


def _temperature_value(match: re.Match[str] | None) -> str | None:
    if not match:
        return None
    unit = (match.group(2) or "F").upper()
    return f"{match.group(1)} °{unit}"


def _clean_match(match: re.Match[str] | None) -> str | None:
    if not match:
        return None
    return " ".join(match.group(1).split()).lower()
