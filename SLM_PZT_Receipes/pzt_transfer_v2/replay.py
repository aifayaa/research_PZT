from __future__ import annotations

from typing import List

from .schema import ReplayResult, TransferRecipe, TransferScript, TransferSwitch, TransformationEvent
from .switches import _apply_ingredient_switch, scientific_hash


class TransferReplayError(ValueError):
    pass


def apply_switches(source: TransferRecipe, script: TransferScript) -> ReplayResult:
    if scientific_hash(source) != script.source_hash:
        raise TransferReplayError("source hash does not match script")
    ingredients = list(source.ingredients)
    events = list(source.transformations)
    for switch in script.switches:
        if switch.action in {
            "REPLACE_INGREDIENT",
            "REMOVE_INGREDIENT",
            "ADD_INGREDIENT",
        }:
            _apply_ingredient_checked(ingredients, events, switch)
        else:
            _apply_transformation_checked(events, switch)
    replayed = source.with_scientific_state(
        ingredients=tuple(sorted(ingredients)), transformations=tuple(events)
    )
    replay_hash = scientific_hash(replayed)
    return ReplayResult(
        recipe=replayed,
        scientific_hash=replay_hash,
        target_hash=script.target_hash,
        equivalent=replay_hash == script.target_hash,
        applied_switches=len(script.switches),
    )


def _apply_ingredient_checked(
    ingredients: List[str], events: List[TransformationEvent], switch: TransferSwitch
) -> None:
    if switch.action in {"REPLACE_INGREDIENT", "REMOVE_INGREDIENT"}:
        if switch.from_value not in ingredients:
            raise TransferReplayError(f"missing ingredient: {switch.from_value}")
    if switch.action in {"REPLACE_INGREDIENT", "ADD_INGREDIENT"}:
        if switch.to_value in ingredients:
            raise TransferReplayError(f"duplicate ingredient: {switch.to_value}")
    _apply_ingredient_switch(ingredients, events, switch)


def _apply_transformation_checked(
    events: List[TransformationEvent], switch: TransferSwitch
) -> None:
    position = switch.source_position
    target_position = switch.target_position
    if switch.action == "MOVE_OPERATION":
        if position is None or target_position is None or position >= len(events):
            raise TransferReplayError("invalid move positions")
        if events[position] != switch.from_value:
            raise TransferReplayError("move source event mismatch")
        event = events.pop(position)
        events.insert(target_position, event)
    elif switch.action == "INSERT_OPERATION":
        if target_position is None or not isinstance(switch.to_value, TransformationEvent):
            raise TransferReplayError("invalid insertion")
        events.insert(target_position, switch.to_value)
    elif switch.action == "REPLACE_OPERATION":
        if position is None or position >= len(events) or events[position] != switch.from_value:
            raise TransferReplayError("replacement source event mismatch")
        if not isinstance(switch.to_value, TransformationEvent):
            raise TransferReplayError("invalid replacement target")
        events[position] = switch.to_value
    elif switch.action == "DELETE_OPERATION":
        if position is None or position >= len(events) or events[position] != switch.from_value:
            raise TransferReplayError("deletion source event mismatch")
        events.pop(position)
    else:
        raise TransferReplayError(f"unsupported switch action: {switch.action}")
