from __future__ import annotations

from collections import Counter
from dataclasses import replace

from .alignment import detailed_hash
from .schema import (
    DetailedIngredient,
    DetailedOperation,
    DetailedRecipe,
    DetailedReplayResult,
    DetailedSwitch,
    DetailedTransferScript,
    OperationParameters,
)


class DetailedReplayError(RuntimeError):
    pass


def apply_detailed_script(
    source: DetailedRecipe, script: DetailedTransferScript
) -> DetailedReplayResult:
    if detailed_hash(source) != script.source_hash:
        raise DetailedReplayError("source hash does not match detailed script")
    ingredients = list(source.ingredients)
    operations = list(source.operations)
    for change in script.parameter_changes:
        if change.component == "ingredient":
            _apply_ingredient_parameter(ingredients, change)
    source_name_counts = Counter(
        ingredient.normalized_name for ingredient in source.ingredients
    )
    ingredient_target_mapping = {
        str(switch.from_value["normalized_name"]): str(
            switch.to_value["normalized_name"]
        )
        for switch in script.structural_switches
        if switch.action == "REPLACE_INGREDIENT"
        and switch.from_value
        and switch.to_value
        and source_name_counts[
            str(switch.from_value["normalized_name"])
        ] == 1
    }
    for switch in script.structural_switches:
        if switch.component == "ingredient":
            _apply_ingredient_switch(ingredients, switch)
        elif switch.component == "operation":
            if ingredient_target_mapping:
                operations = [
                    replace(
                        operation,
                        target=ingredient_target_mapping.get(
                            operation.target, operation.target
                        ),
                    )
                    for operation in operations
                ]
                ingredient_target_mapping = {}
            _apply_operation_switch(operations, switch)
        else:
            raise DetailedReplayError(f"unknown component: {switch.component}")
    if ingredient_target_mapping:
        operations = [
            replace(
                operation,
                target=ingredient_target_mapping.get(
                    operation.target, operation.target
                ),
            )
            for operation in operations
        ]
    for change in script.parameter_changes:
        if change.component == "operation":
            _apply_operation_parameter(operations, change)
        elif change.component != "ingredient":
            raise DetailedReplayError(f"unknown parameter component: {change.component}")
    replayed = DetailedRecipe(
        recipe_id=source.recipe_id,
        title=source.title,
        raw_ingredients=source.raw_ingredients,
        raw_instructions=source.raw_instructions,
        ingredients=tuple(ingredients),
        operations=tuple(operations),
        completeness=source.completeness,
        completeness_reasons=source.completeness_reasons,
    )
    replay_hash = detailed_hash(replayed)
    return DetailedReplayResult(
        recipe=replayed,
        scientific_hash=replay_hash,
        target_hash=script.target_hash,
        equivalent=replay_hash == script.target_hash,
        applied_structural_switches=len(script.structural_switches),
        applied_parameter_changes=len(script.parameter_changes),
    )


def _apply_ingredient_switch(
    ingredients: list[DetailedIngredient],
    switch: DetailedSwitch,
) -> None:
    if switch.action == "REPLACE_INGREDIENT":
        position = _required_position(switch.source_position)
        target = _ingredient_from_dict(_required_dict(switch.to_value))
        current = ingredients[position]
        ingredients[position] = replace(
            current,
            precise_name=target.precise_name,
            normalized_name=target.normalized_name,
            abstract_id=target.abstract_id,
            preparation_states=target.preparation_states,
        )
    elif switch.action == "REMOVE_INGREDIENT":
        ingredients.pop(_required_position(switch.source_position))
    elif switch.action == "ADD_INGREDIENT":
        ingredients.append(_ingredient_from_dict(_required_dict(switch.to_value)))
    else:
        raise DetailedReplayError(f"unsupported ingredient switch: {switch.action}")


def _apply_operation_switch(
    operations: list[DetailedOperation], switch: DetailedSwitch
) -> None:
    if switch.action == "MOVE_OPERATION":
        source_position = _required_position(switch.source_position)
        target_position = _required_position(switch.target_position)
        operation = operations.pop(source_position)
        operations.insert(target_position, operation)
    elif switch.action == "INSERT_OPERATION":
        target_position = _required_position(switch.target_position)
        operations.insert(
            target_position, _operation_from_dict(_required_dict(switch.to_value))
        )
    elif switch.action == "REPLACE_OPERATION":
        position = _required_position(switch.source_position)
        target = _operation_from_dict(_required_dict(switch.to_value))
        current = operations[position]
        operations[position] = replace(
            current,
            operation_id=target.operation_id,
            target=target.target,
        )
    elif switch.action == "DELETE_OPERATION":
        operations.pop(_required_position(switch.source_position))
    else:
        raise DetailedReplayError(f"unsupported operation switch: {switch.action}")


def _apply_ingredient_parameter(
    ingredients: list[DetailedIngredient], change: DetailedSwitch
) -> None:
    position = _required_position(change.source_position)
    value = _required_dict(change.to_value).get("value")
    if change.field == "quantity":
        ingredients[position] = replace(ingredients[position], quantity=value)
    elif change.field == "unit":
        ingredients[position] = replace(ingredients[position], unit=value)
    elif change.field == "descriptors":
        ingredients[position] = replace(
            ingredients[position], descriptors=tuple(value or ())
        )
    else:
        raise DetailedReplayError(f"unsupported ingredient parameter: {change.field}")


def _apply_operation_parameter(
    operations: list[DetailedOperation], change: DetailedSwitch
) -> None:
    position = _required_position(change.source_position)
    value = _required_dict(change.to_value).get("value")
    parameters = operations[position].parameters
    if change.field not in {"temperature", "duration", "vessel", "outcome"}:
        raise DetailedReplayError(f"unsupported operation parameter: {change.field}")
    operations[position] = replace(
        operations[position],
        parameters=replace(parameters, **{str(change.field): value}),
    )


def _ingredient_from_dict(value: dict) -> DetailedIngredient:
    return DetailedIngredient(
        occurrence_id=str(value["occurrence_id"]),
        raw_line=str(value["raw_line"]),
        precise_name=str(value["precise_name"]),
        normalized_name=str(value["normalized_name"]),
        abstract_id=str(value["abstract_id"]),
        quantity=value.get("quantity"),
        unit=value.get("unit"),
        descriptors=tuple(value.get("descriptors", ())),
        preparation_states=tuple(value.get("preparation_states", ())),
        low_confidence=bool(value.get("low_confidence", False)),
    )


def _operation_from_dict(value: dict) -> DetailedOperation:
    raw_parameters = value.get("parameters", {})
    return DetailedOperation(
        occurrence_id=str(value["occurrence_id"]),
        step_index=int(value["step_index"]),
        raw_instruction=str(value["raw_instruction"]),
        raw_span=str(value["raw_span"]),
        operation_id=str(value["operation_id"]),
        target=str(value["target"]),
        parameters=OperationParameters(**raw_parameters),
        low_confidence=bool(value.get("low_confidence", False)),
    )


def _required_position(value: int | None) -> int:
    if value is None:
        raise DetailedReplayError("switch position is required")
    return value


def _required_dict(value: dict | None) -> dict:
    if value is None:
        raise DetailedReplayError("switch value is required")
    return value
