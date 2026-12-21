from __future__ import annotations

from typing import Iterable

from .schema import DetailedRecipe, DetailedSwitch, DetailedTransferScript


_OPERATION_LABELS = {
    "OP_ADD": "ajouter",
    "OP_ASSEMBLE": "assembler",
    "OP_BAKE": "cuire au four",
    "OP_BEAT": "battre",
    "OP_BLEND": "mixer",
    "OP_BOIL": "faire bouillir",
    "OP_BROWN": "faire dorer",
    "OP_CHILL": "réfrigérer",
    "OP_CHOP": "hacher",
    "OP_COOL": "laisser refroidir",
    "OP_CUT": "découper",
    "OP_FOLD": "incorporer délicatement",
    "OP_GRATE": "râper",
    "OP_MIX": "mélanger",
    "OP_MOVE": "déplacer",
    "OP_POUR": "verser",
    "OP_SERVE": "servir",
    "OP_SHAPE": "façonner",
    "OP_SPREAD": "étaler",
    "OP_TOP": "garnir",
}
_PARAMETER_LABELS = {
    "quantity": "la quantité",
    "unit": "l’unité",
    "descriptors": "la description",
    "temperature": "la température",
    "duration": "la durée",
    "vessel": "le contenant",
    "outcome": "le résultat attendu",
}


def render_chef_formulation(
    source: DetailedRecipe,
    target: DetailedRecipe,
    script: DetailedTransferScript,
) -> str:
    lines = [
        f"Pour préparer « {source.title} », utilise "
        f"{_natural_list(source.raw_ingredients)}.",
    ]
    if source.raw_instructions:
        lines.append(
            "La recette originale demande de "
            + _sentences(source.raw_instructions)
            + "."
        )
    else:
        lines.append("La recette originale ne fournit aucune instruction.")

    lines.append(
        f"Pour obtenir « {target.title} » à partir de cette base :"
    )
    structural = [
        _render_structural(item) for item in script.structural_switches
    ]
    parameters = [
        _render_parameter(item, source, target)
        for item in script.parameter_changes
    ]
    changes = [item for item in [*structural, *parameters] if item]
    if changes:
        lines.extend(f"- {item}" for item in changes)
    else:
        lines.append("- conserve exactement les ingrédients et la méthode.")

    if target.completeness == "SOURCE_INCOMPLETE":
        lines.append(
            "Attention : la recette cible est incomplète dans le corpus ; "
            "aucune étape absente n’a été inventée."
        )
    if source.completeness == "SOURCE_INCOMPLETE":
        lines.append(
            "Attention : la recette source est incomplète dans le corpus ; "
            "la transformation ne décrit que les éléments explicitement disponibles."
        )
    return "\n".join(lines)


def _render_structural(switch: DetailedSwitch) -> str:
    if switch.action == "REPLACE_INGREDIENT":
        left = switch.from_value
        right = switch.to_value
        left_name = left["precise_name"]
        right_name = right["precise_name"]
        left_states = tuple(left.get("preparation_states", ()))
        right_states = tuple(right.get("preparation_states", ()))
        if left_name == right_name and left_states != right_states:
            return (
                f"pour `{left_name}`, remplace la préparation "
                f"`{_state_list(left_states)}` par "
                f"`{_state_list(right_states)}`"
            )
        return (
            f"remplace `{_ingredient_surface(left)}` par "
            f"`{_ingredient_surface(right)}`"
        )
    if switch.action == "REMOVE_INGREDIENT":
        return f"retire `{switch.from_value['precise_name']}`"
    if switch.action == "ADD_INGREDIENT":
        return f"ajoute `{switch.to_value['precise_name']}`"
    if switch.action == "INSERT_OPERATION":
        return (
            f"ajoute l’opération « "
            f"{_operation_label(switch.to_value['operation_id'])} » "
            f"{_operation_target_clause(switch.to_value)}"
            f"en position {int(switch.target_position) + 1}"
        )
    if switch.action == "DELETE_OPERATION":
        return (
            f"supprime l’opération « "
            f"{_operation_label(switch.from_value['operation_id'])} »"
            f"{_operation_target_clause(switch.from_value, prefix=' ciblant ')}"
        )
    if switch.action == "REPLACE_OPERATION":
        left = switch.from_value
        right = switch.to_value
        if left["operation_id"] == right["operation_id"]:
            return (
                f"pour « {_operation_label(left['operation_id'])} », "
                f"fais passer la cible de "
                f"`{_target_label(left.get('target'))}` à "
                f"`{_target_label(right.get('target'))}`"
            )
        return (
            f"au lieu de « {_operation_label(left['operation_id'])} »"
            f"{_operation_target_clause(left, prefix=' ciblant ')}, "
            f"fais « {_operation_label(right['operation_id'])} »"
            f"{_operation_target_clause(right)}"
        )
    if switch.action == "MOVE_OPERATION":
        return (
            f"déplace « {_operation_label(switch.from_value['operation_id'])} » "
            f"de la position {int(switch.source_position) + 1} à "
            f"{int(switch.target_position) + 1}"
        )
    return ""


def _render_parameter(
    change: DetailedSwitch,
    source: DetailedRecipe,
    target: DetailedRecipe,
) -> str:
    before = change.from_value.get("value") if change.from_value else None
    after = change.to_value.get("value") if change.to_value else None
    label = _PARAMETER_LABELS.get(str(change.field), str(change.field))
    if change.component == "ingredient":
        position = change.target_position
        ingredient = (
            target.ingredients[position].precise_name
            if position is not None and position < len(target.ingredients)
            else "l’ingrédient"
        )
        return (
            f"pour `{ingredient}`, fais passer {label} de "
            f"`{_display(before)}` à `{_display(after)}`"
        )
    position = change.target_position
    operation = (
        _operation_label(target.operations[position].operation_id)
        if position is not None and position < len(target.operations)
        else "l’opération"
    )
    return (
        f"pour « {operation} », fais passer {label} de "
        f"`{_display(before)}` à `{_display(after)}`"
    )


def _operation_label(operation_id: str) -> str:
    return _OPERATION_LABELS.get(
        operation_id, operation_id.removeprefix("OP_").lower().replace("_", " ")
    )


def _ingredient_surface(value: dict) -> str:
    name = str(value["precise_name"])
    states = tuple(value.get("preparation_states", ()))
    if not states:
        return name
    return f"{name} ({_state_list(states)})"


def _state_list(states: tuple[str, ...]) -> str:
    if not states:
        return "non précisée"
    return ", ".join(
        state.removeprefix("STATE_").lower().replace("_", " ")
        for state in states
    )


def _operation_target_clause(
    value: dict,
    *,
    prefix: str = "sur ",
) -> str:
    target = value.get("target")
    if not target or target == "PREPARATION":
        return ""
    return f"{prefix}`{_target_label(target)}` "


def _target_label(value) -> str:
    if not value or value == "PREPARATION":
        return "la préparation"
    return str(value)


def _natural_list(values: Iterable[str]) -> str:
    items = [f"`{_clean_source_line(item)}`" for item in values]
    if not items:
        return "aucun ingrédient documenté"
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " et " + items[-1]


def _sentences(values: Iterable[str]) -> str:
    items = [
        _clean_source_line(item).rstrip(".")
        for item in values
        if item.strip()
    ]
    return ", puis de ".join(items)


def _clean_source_line(value: str) -> str:
    return value.strip().lstrip("-*•").strip()


def _display(value) -> str:
    if value is None or value == []:
        return "non précisé"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    return str(value)
