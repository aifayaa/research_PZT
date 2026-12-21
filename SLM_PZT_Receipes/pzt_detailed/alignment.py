from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import replace
from typing import Dict, List, Sequence, Tuple

import numpy as np
from scipy.optimize import linear_sum_assignment

from pzt_transfer_v2.ontology import ingredient_family

from .schema import (
    DetailedIngredient,
    DetailedOperation,
    DetailedRecipe,
    DetailedSwitch,
    DetailedTransferScript,
)


_HIGH_COST = 1000.0


def detailed_hash(recipe: DetailedRecipe) -> str:
    encoded = json.dumps(
        recipe.scientific_dict(), sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def generate_detailed_script(
    source: DetailedRecipe, target: DetailedRecipe
) -> DetailedTransferScript:
    (
        ingredient_switches,
        ingredient_parameters,
        ingredient_mapping,
        preserved_ingredients,
    ) = _align_ingredients(source.ingredients, target.ingredients)
    rewritten_operations = tuple(
        replace(
            operation,
            target=ingredient_mapping.get(operation.target, operation.target),
        )
        for operation in source.operations
    )
    (
        operation_switches,
        operation_parameters,
        preserved_operations,
    ) = _align_operations(rewritten_operations, target.operations)
    return DetailedTransferScript(
        source_hash=detailed_hash(source),
        target_hash=detailed_hash(target),
        structural_switches=tuple([*ingredient_switches, *operation_switches]),
        parameter_changes=tuple([*ingredient_parameters, *operation_parameters]),
        preserved_ingredients=preserved_ingredients,
        preserved_operations=preserved_operations,
    )


def _align_ingredients(
    source: Sequence[DetailedIngredient],
    target: Sequence[DetailedIngredient],
) -> tuple[
    List[DetailedSwitch],
    List[DetailedSwitch],
    Dict[str, str],
    int,
]:
    source_count = len(source)
    target_count = len(target)
    size = source_count + target_count
    if size == 0:
        return [], [], {}, 0
    costs = np.full((size, size), _HIGH_COST, dtype=np.float64)
    for source_index, left in enumerate(source):
        for target_index, right in enumerate(target):
            costs[source_index, target_index] = _ingredient_match_cost(left, right)
        costs[source_index, target_count + source_index] = 1.0
    for target_index in range(target_count):
        costs[source_count + target_index, target_index] = 1.0
        costs[source_count + target_index, target_count:] = 0.0

    row_indices, column_indices = linear_sum_assignment(costs)
    matches: List[Tuple[int, int]] = []
    removed: List[int] = []
    added: List[int] = []
    for row, column in zip(row_indices, column_indices):
        if row < source_count and column < target_count:
            if costs[row, column] < 2.0:
                matches.append((int(row), int(column)))
            else:
                removed.append(int(row))
                added.append(int(column))
        elif row < source_count and column >= target_count:
            removed.append(int(row))
        elif row >= source_count and column < target_count:
            added.append(int(column))

    switches: List[DetailedSwitch] = []
    parameter_changes: List[DetailedSwitch] = []
    ingredient_mapping: Dict[str, str] = {}
    source_name_counts = Counter(item.normalized_name for item in source)
    preserved = 0
    for source_index, target_index in sorted(matches):
        left = source[source_index]
        right = target[target_index]
        if source_name_counts[left.normalized_name] == 1:
            ingredient_mapping[left.normalized_name] = right.normalized_name
        if left.structural_key() == right.structural_key():
            preserved += 1
        else:
            switches.append(
                DetailedSwitch(
                    action="REPLACE_INGREDIENT",
                    component="ingredient",
                    from_value=left.to_dict(),
                    to_value=right.to_dict(),
                    source_position=source_index,
                    target_position=target_index,
                    reason=_ingredient_alignment_reason(left, right),
                )
            )
        parameter_changes.extend(
            _ingredient_parameter_changes(left, right, source_index, target_index)
        )
    for source_index in sorted(set(removed), reverse=True):
        switches.append(
            DetailedSwitch(
                action="REMOVE_INGREDIENT",
                component="ingredient",
                from_value=source[source_index].to_dict(),
                source_position=source_index,
            )
        )
    for target_index in sorted(set(added)):
        switches.append(
            DetailedSwitch(
                action="ADD_INGREDIENT",
                component="ingredient",
                to_value=target[target_index].to_dict(),
                target_position=target_index,
            )
        )
    return switches, parameter_changes, ingredient_mapping, preserved


def _ingredient_match_cost(
    left: DetailedIngredient, right: DetailedIngredient
) -> float:
    if left.structural_key() == right.structural_key():
        return 0.0
    if left.abstract_id == right.abstract_id:
        return 1.0
    left_family = ingredient_family(left.abstract_id)
    right_family = ingredient_family(right.abstract_id)
    if left_family and left_family == right_family:
        return 1.5
    return _HIGH_COST


def _ingredient_alignment_reason(
    left: DetailedIngredient, right: DetailedIngredient
) -> str:
    if left.abstract_id == right.abstract_id:
        return "shared_abstract_concept"
    return "shared_ingredient_family"


def _ingredient_parameter_changes(
    left: DetailedIngredient,
    right: DetailedIngredient,
    source_position: int,
    target_position: int,
) -> List[DetailedSwitch]:
    changes = []
    for field in ("quantity", "unit", "descriptors"):
        left_value = getattr(left, field)
        right_value = getattr(right, field)
        if left_value == right_value:
            continue
        changes.append(
            DetailedSwitch(
                action="MODIFY_INGREDIENT_PARAMETER",
                component="ingredient",
                from_value={"value": _json_value(left_value)},
                to_value={"value": _json_value(right_value)},
                source_position=source_position,
                target_position=target_position,
                field=field,
            )
        )
    return changes


def _align_operations(
    source: Sequence[DetailedOperation],
    target: Sequence[DetailedOperation],
) -> tuple[List[DetailedSwitch], List[DetailedSwitch], int]:
    current = list(source)
    switches: List[DetailedSwitch] = []
    parameter_changes: List[DetailedSwitch] = []
    preserved = 0
    for target_position, desired in enumerate(target):
        if (
            target_position < len(current)
            and current[target_position].structural_key() == desired.structural_key()
        ):
            preserved += 1
            parameter_changes.extend(
                _operation_parameter_changes(
                    current[target_position], desired, target_position
                )
            )
            continue
        later_position = _find_operation(
            current, desired.structural_key(), target_position + 1
        )
        if later_position is not None:
            moved = current.pop(later_position)
            current.insert(target_position, moved)
            switches.append(
                DetailedSwitch(
                    action="MOVE_OPERATION",
                    component="operation",
                    from_value=moved.to_dict(),
                    source_position=later_position,
                    target_position=target_position,
                )
            )
            preserved += 1
            parameter_changes.extend(
                _operation_parameter_changes(moved, desired, target_position)
            )
            continue
        current_value = (
            current[target_position] if target_position < len(current) else None
        )
        desired_later = {
            item.structural_key() for item in target[target_position + 1 :]
        }
        if current_value is not None and current_value.structural_key() in desired_later:
            current.insert(target_position, desired)
            switches.append(
                DetailedSwitch(
                    action="INSERT_OPERATION",
                    component="operation",
                    to_value=desired.to_dict(),
                    target_position=target_position,
                )
            )
            continue
        if current_value is None:
            current.append(desired)
            switches.append(
                DetailedSwitch(
                    action="INSERT_OPERATION",
                    component="operation",
                    to_value=desired.to_dict(),
                    target_position=target_position,
                )
            )
            continue
        switches.append(
            DetailedSwitch(
                action="REPLACE_OPERATION",
                component="operation",
                from_value=current_value.to_dict(),
                to_value=desired.to_dict(),
                source_position=target_position,
                target_position=target_position,
            )
        )
        parameter_changes.extend(
            _operation_parameter_changes(current_value, desired, target_position)
        )
        current[target_position] = replace(
            current_value,
            operation_id=desired.operation_id,
            target=desired.target,
        )
    while len(current) > len(target):
        position = len(current) - 1
        switches.append(
            DetailedSwitch(
                action="DELETE_OPERATION",
                component="operation",
                from_value=current[position].to_dict(),
                source_position=position,
            )
        )
        current.pop()
    return switches, parameter_changes, preserved


def _operation_parameter_changes(
    left: DetailedOperation, right: DetailedOperation, position: int
) -> List[DetailedSwitch]:
    changes = []
    for field in ("temperature", "duration", "vessel", "outcome"):
        left_value = getattr(left.parameters, field)
        right_value = getattr(right.parameters, field)
        if left_value == right_value:
            continue
        changes.append(
            DetailedSwitch(
                action="MODIFY_OPERATION_PARAMETER",
                component="operation",
                from_value={"value": left_value},
                to_value={"value": right_value},
                source_position=position,
                target_position=position,
                field=field,
            )
        )
    return changes


def _find_operation(
    values: Sequence[DetailedOperation], key: tuple, start: int
) -> int | None:
    for index in range(start, len(values)):
        if values[index].structural_key() == key:
            return index
    return None


def _json_value(value):
    if isinstance(value, tuple):
        return list(value)
    return value
