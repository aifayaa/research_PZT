from __future__ import annotations

from typing import List, Optional, Sequence

from .program import graph_hash, graph_to_program, program_hash, program_to_graph, programs_equal
from .schema import EditScript, GraphToken, ReplayResult


class ReplayValidationError(ValueError):
    pass


def apply_switches(source_graph, script: EditScript, *, expected_target_graph=None) -> ReplayResult:
    if script.contract_version != "pzt-levenshtein-unit/v1.0.0":
        raise ReplayValidationError(f"unsupported edit contract: {script.contract_version!r}")
    source = graph_to_program(source_graph)
    actual_source_hash = program_hash(source)
    if actual_source_hash != script.source_graph_hash:
        raise ReplayValidationError("source graph hash does not match edit script")
    if len(source) != script.source_unit_count:
        raise ReplayValidationError("source unit count does not match edit script")

    output: List[GraphToken] = []
    source_cursor = 0
    target_cursor = 0
    computed_cost = 0
    for index, switch in enumerate(script.switches):
        if switch.source_position != source_cursor or switch.target_position != target_cursor:
            raise ReplayValidationError(f"switch {index} has non-contiguous positions")
        if switch.action in {"preserve", "substitute", "delete"}:
            if source_cursor >= len(source):
                raise ReplayValidationError(f"switch {index} consumes beyond source")
            if switch.from_token != source[source_cursor]:
                raise ReplayValidationError(f"switch {index} source token mismatch")
            source_cursor += 1
        elif switch.from_token is not None:
            raise ReplayValidationError(f"switch {index} insert unexpectedly has a source token")

        if switch.action == "preserve":
            if switch.to_token != switch.from_token or switch.cost != 0:
                raise ReplayValidationError(f"switch {index} invalid preserve")
            output.append(switch.from_token)
            target_cursor += 1
        elif switch.action == "substitute":
            if switch.to_token is None or switch.cost != 1:
                raise ReplayValidationError(f"switch {index} invalid substitute")
            output.append(switch.to_token)
            target_cursor += 1
            computed_cost += 1
        elif switch.action == "delete":
            if switch.to_token is not None or switch.cost != 1:
                raise ReplayValidationError(f"switch {index} invalid delete")
            computed_cost += 1
        elif switch.action == "insert":
            if switch.to_token is None or switch.cost != 1:
                raise ReplayValidationError(f"switch {index} invalid insert")
            output.append(switch.to_token)
            target_cursor += 1
            computed_cost += 1
        else:
            raise ReplayValidationError(f"switch {index} has unsupported action {switch.action!r}")

    if source_cursor != len(source):
        raise ReplayValidationError("edit script does not consume complete source program")
    if target_cursor != script.target_unit_count or len(output) != script.target_unit_count:
        raise ReplayValidationError("edit script does not produce declared target program")
    if computed_cost != script.total_cost:
        raise ReplayValidationError("edit cost is not traceable to switches")

    replay_graph = program_to_graph(output)
    replay_hash = graph_hash(replay_graph)
    if replay_hash != program_hash(output):
        raise ReplayValidationError("deserialized graph is not a lossless replay of the output program")
    if replay_hash != script.target_graph_hash:
        raise ReplayValidationError("replayed graph hash does not match edit script target hash")

    expected_hash: Optional[str] = None
    equivalent: Optional[bool] = None
    if expected_target_graph is not None:
        expected_program = graph_to_program(expected_target_graph)
        expected_hash = program_hash(expected_program)
        equivalent = programs_equal(graph_to_program(replay_graph), expected_program)
        if expected_hash != script.target_graph_hash:
            raise ReplayValidationError("expected target hash does not match edit script")
        if not equivalent:
            raise ReplayValidationError("recipe A plus switches does not reconstruct recipe B")

    return ReplayResult(
        graph_hash=replay_hash,
        target_graph_hash=expected_hash,
        equivalent=equivalent,
        unit_count=len(output),
        consumed_source_units=source_cursor,
        produced_target_units=target_cursor,
        graph=replay_graph,
    )
