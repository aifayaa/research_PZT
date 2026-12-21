from __future__ import annotations

from typing import List, Sequence, Tuple

from .program import graph_hash, graph_to_program
from .schema import EditScript, GraphToken, Switch


def generate_switches(source_graph, target_graph) -> EditScript:
    source = graph_to_program(source_graph)
    target = graph_to_program(target_graph)
    skeleton = _minimum_edits(source, target)
    switches: List[Switch] = []
    source_position = 0
    target_position = 0
    for action, from_token, to_token in skeleton:
        cost = 0 if action == "preserve" else 1
        switches.append(
            Switch(
                action=action,
                source_position=source_position,
                target_position=target_position,
                from_token=from_token,
                to_token=to_token,
                cost=cost,
                reason=_reason(action, from_token, to_token),
            )
        )
        if action in {"preserve", "substitute", "delete"}:
            source_position += 1
        if action in {"preserve", "substitute", "insert"}:
            target_position += 1
    return EditScript(
        source_graph_hash=graph_hash(source_graph),
        target_graph_hash=graph_hash(target_graph),
        source_unit_count=len(source),
        target_unit_count=len(target),
        switches=switches,
        total_cost=sum(item.cost for item in switches),
        preserved_unit_count=sum(item.action == "preserve" for item in switches),
    )


def levenshtein_distance(source: Sequence[GraphToken], target: Sequence[GraphToken]) -> int:
    previous = list(range(len(target) + 1))
    for source_token in source:
        current = [previous[0] + 1]
        for column, target_token in enumerate(target, start=1):
            substitution = previous[column - 1] + (source_token != target_token)
            deletion = previous[column] + 1
            insertion = current[column - 1] + 1
            current.append(min(substitution, deletion, insertion))
        previous = current
    return previous[-1]


def alignment_metrics(source: Sequence, target: Sequence) -> Tuple[int, int]:
    """Return minimum edit cost and preserved units using the contract backtrack.

    This is the lightweight exhaustive-ranking counterpart of ``_minimum_edits``:
    it intentionally applies the same tie-breaking rules without allocating the
    full Switch objects needed only for finalist replay.
    """
    rows = len(source) + 1
    columns = len(target) + 1
    costs = [[0] * columns for _ in range(rows)]
    for row in range(rows):
        costs[row][0] = row
    for column in range(columns):
        costs[0][column] = column
    for row in range(1, rows):
        for column in range(1, columns):
            substitution = costs[row - 1][column - 1] + (
                source[row - 1] != target[column - 1]
            )
            costs[row][column] = min(
                substitution,
                costs[row - 1][column] + 1,
                costs[row][column - 1] + 1,
            )

    preserved = 0
    row = len(source)
    column = len(target)
    while row or column:
        if (
            row
            and column
            and source[row - 1] == target[column - 1]
            and costs[row][column] == costs[row - 1][column - 1]
        ):
            preserved += 1
            row -= 1
            column -= 1
            continue
        if row and column and costs[row][column] == costs[row - 1][column - 1] + 1:
            row -= 1
            column -= 1
            continue
        if row and costs[row][column] == costs[row - 1][column] + 1:
            row -= 1
            continue
        if column and costs[row][column] == costs[row][column - 1] + 1:
            column -= 1
            continue
        raise RuntimeError("cannot backtrack minimum Levenshtein metrics")
    return costs[-1][-1], preserved


def _minimum_edits(
    source: Sequence[GraphToken], target: Sequence[GraphToken]
) -> List[Tuple[str, GraphToken | None, GraphToken | None]]:
    rows = len(source) + 1
    columns = len(target) + 1
    costs = [[0] * columns for _ in range(rows)]
    for row in range(rows):
        costs[row][0] = row
    for column in range(columns):
        costs[0][column] = column
    for row in range(1, rows):
        for column in range(1, columns):
            substitution = costs[row - 1][column - 1] + (source[row - 1] != target[column - 1])
            costs[row][column] = min(
                substitution,
                costs[row - 1][column] + 1,
                costs[row][column - 1] + 1,
            )

    reversed_edits: List[Tuple[str, GraphToken | None, GraphToken | None]] = []
    row = len(source)
    column = len(target)
    while row or column:
        candidates = []
        if row and column:
            left = source[row - 1]
            right = target[column - 1]
            if left == right and costs[row][column] == costs[row - 1][column - 1]:
                candidates.append((0, "preserve", left, right, row - 1, column - 1))
            elif costs[row][column] == costs[row - 1][column - 1] + 1:
                priority = 1 if left.unit_kind == right.unit_kind else 2
                candidates.append((priority, "substitute", left, right, row - 1, column - 1))
        if row and costs[row][column] == costs[row - 1][column] + 1:
            candidates.append((3, "delete", source[row - 1], None, row - 1, column))
        if column and costs[row][column] == costs[row][column - 1] + 1:
            candidates.append((4, "insert", None, target[column - 1], row, column - 1))
        if not candidates:
            raise RuntimeError("cannot backtrack minimum Levenshtein path")
        _, action, from_token, to_token, next_row, next_column = min(candidates, key=lambda item: item[0])
        reversed_edits.append((action, from_token, to_token))
        row, column = next_row, next_column
    reversed_edits.reverse()
    return reversed_edits


def _reason(action: str, from_token: GraphToken | None, to_token: GraphToken | None) -> str:
    if action == "preserve":
        return "identical_canonical_graph_unit"
    if action == "insert":
        return f"insert_target_{to_token.unit_kind}"
    if action == "delete":
        return f"delete_source_{from_token.unit_kind}"
    if from_token and to_token and from_token.unit_kind == to_token.unit_kind:
        return f"substitute_{from_token.unit_kind}"
    return "substitute_conceptual_graph_unit"
