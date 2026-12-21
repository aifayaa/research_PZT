from __future__ import annotations

from .distance import generate_switches, levenshtein_distance
from .program import graph_to_program
from .replay import ReplayValidationError, apply_switches
from .schema import EditScript, TransferResult


def score_transfer(source_graph, target_graph, script: EditScript | None = None) -> TransferResult:
    source_program = graph_to_program(source_graph)
    target_program = graph_to_program(target_graph)
    script = script or generate_switches(source_graph, target_graph)
    minimum_cost = levenshtein_distance(source_program, target_program)
    if script.total_cost != minimum_cost:
        raise ReplayValidationError(
            f"edit script is not minimal: declared {script.total_cost}, minimum {minimum_cost}"
        )
    replay = apply_switches(source_graph, script, expected_target_graph=target_graph)
    if replay.equivalent is not True:
        raise ReplayValidationError("replay did not establish target equivalence")

    source_count = len(source_program)
    target_count = len(target_program)
    denominator = max(source_count, target_count)
    if denominator <= 0:
        raise ReplayValidationError("cannot score empty recipe graphs")
    d_norm = script.total_cost / denominator
    if not 0.0 <= d_norm <= 1.0:
        raise ReplayValidationError(f"normalized Levenshtein distance is outside [0,1]: {d_norm}")
    conservation_denominator = source_count + target_count
    conservation = 2.0 * script.preserved_unit_count / conservation_denominator
    t_raw = _clamp01(conservation * (1.0 - d_norm))
    novelty = _clamp01(d_norm / 0.10)
    pzt_score = _clamp01(t_raw * novelty)
    return TransferResult(
        source_recipe_id=source_graph.recipe_id,
        target_recipe_id=target_graph.recipe_id,
        d_edit=script.total_cost,
        d_norm=d_norm,
        matched_units_count=script.preserved_unit_count,
        source_units_count=source_count,
        target_units_count=target_count,
        conservation_score=conservation,
        t_raw=t_raw,
        novelty_factor=novelty,
        pzt_score=pzt_score,
        replay_graph_hash=replay.graph_hash,
        replay_equivalent=True,
        edit_script=script,
    )


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))
