from __future__ import annotations

import hashlib
import json
from typing import List, Sequence, Tuple

from .ontology import ingredient_family
from .schema import TransferRecipe, TransferScript, TransferSwitch, TransformationEvent


def scientific_hash(recipe: TransferRecipe) -> str:
    encoded = json.dumps(
        recipe.scientific_dict(), sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def generate_switches(
    source: TransferRecipe,
    target: TransferRecipe,
    *,
    source_hash: str | None = None,
    target_hash: str | None = None,
) -> TransferScript:
    ingredient_switches = _ingredient_switches(source.ingredients, target.ingredients)
    working_ingredients = list(source.ingredients)
    working_events = list(source.transformations)
    for switch in ingredient_switches:
        _apply_ingredient_switch(working_ingredients, working_events, switch)
    transformation_switches = _transformation_switches(
        working_events, target.transformations
    )
    return TransferScript(
        source_hash=source_hash or scientific_hash(source),
        target_hash=target_hash or scientific_hash(target),
        switches=tuple([*ingredient_switches, *transformation_switches]),
    )


def _ingredient_switches(
    source: Sequence[str], target: Sequence[str]
) -> List[TransferSwitch]:
    source_remaining = sorted(set(source) - set(target))
    target_remaining = sorted(set(target) - set(source))
    switches: List[TransferSwitch] = []
    consumed_targets: set[str] = set()
    consumed_sources: set[str] = set()
    for source_id in source_remaining:
        family = ingredient_family(source_id)
        if not family:
            continue
        candidates = [
            target_id
            for target_id in target_remaining
            if target_id not in consumed_targets and ingredient_family(target_id) == family
        ]
        if not candidates:
            continue
        target_id = candidates[0]
        consumed_sources.add(source_id)
        consumed_targets.add(target_id)
        switches.append(
            TransferSwitch(
                action="REPLACE_INGREDIENT",
                from_value=source_id,
                to_value=target_id,
            )
        )
    for source_id in source_remaining:
        if source_id not in consumed_sources:
            switches.append(
                TransferSwitch(action="REMOVE_INGREDIENT", from_value=source_id)
            )
    for target_id in target_remaining:
        if target_id not in consumed_targets:
            switches.append(TransferSwitch(action="ADD_INGREDIENT", to_value=target_id))
    return switches


def _transformation_switches(
    source: Sequence[TransformationEvent], target: Sequence[TransformationEvent]
) -> List[TransferSwitch]:
    current = list(source)
    switches: List[TransferSwitch] = []
    for target_position, desired in enumerate(target):
        if target_position < len(current) and current[target_position] == desired:
            continue
        later_position = _find_from(current, desired, target_position + 1)
        if later_position is not None:
            before = current[target_position] if target_position < len(current) else None
            switches.append(
                TransferSwitch(
                    action="MOVE_OPERATION",
                    from_value=desired,
                    source_position=later_position,
                    target_position=target_position,
                    before=before,
                )
            )
            event = current.pop(later_position)
            current.insert(target_position, event)
            continue
        current_value = current[target_position] if target_position < len(current) else None
        if current_value is not None and current_value in target[target_position + 1 :]:
            switches.append(
                TransferSwitch(
                    action="INSERT_OPERATION",
                    to_value=desired,
                    target_position=target_position,
                    before=current_value,
                )
            )
            current.insert(target_position, desired)
            continue
        if current_value is not None:
            switches.append(
                TransferSwitch(
                    action="REPLACE_OPERATION",
                    from_value=current_value,
                    to_value=desired,
                    source_position=target_position,
                    target_position=target_position,
                )
            )
            current[target_position] = desired
        else:
            switches.append(
                TransferSwitch(
                    action="INSERT_OPERATION",
                    to_value=desired,
                    target_position=target_position,
                )
            )
            current.append(desired)
    while len(current) > len(target):
        position = len(current) - 1
        switches.append(
            TransferSwitch(
                action="DELETE_OPERATION",
                from_value=current[position],
                source_position=position,
            )
        )
        current.pop()
    if tuple(current) != tuple(target):
        raise RuntimeError("deterministic switch generation did not reach target")
    return switches


def _find_from(
    values: Sequence[TransformationEvent], value: TransformationEvent, start: int
) -> int | None:
    for index in range(start, len(values)):
        if values[index] == value:
            return index
    return None


def _apply_ingredient_switch(
    ingredients: List[str], events: List[TransformationEvent], switch: TransferSwitch
) -> None:
    if switch.action == "REPLACE_INGREDIENT":
        source_id = str(switch.from_value)
        target_id = str(switch.to_value)
        ingredients[ingredients.index(source_id)] = target_id
        ingredients.sort()
        for index, event in enumerate(events):
            if event.target == source_id:
                events[index] = TransformationEvent(event.operation_id, target_id)
    elif switch.action == "REMOVE_INGREDIENT":
        ingredients.remove(str(switch.from_value))
    elif switch.action == "ADD_INGREDIENT":
        ingredients.append(str(switch.to_value))
        ingredients.sort()
