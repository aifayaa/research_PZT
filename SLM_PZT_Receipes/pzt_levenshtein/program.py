from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from typing import Dict, Iterable, List, Sequence, Tuple

from pzt_core.graph_schema import RecipeEdge, RecipeGraph, RecipeNode, RecipeStep, validate_recipe_graph

from .schema import GraphToken


KIND_ORDER = {"ingredient": 0, "operation": 1, "state": 2, "result": 3}


def graph_to_program(graph: RecipeGraph) -> List[GraphToken]:
    validate_recipe_graph(graph)
    ordered_nodes = sorted(enumerate(graph.nodes), key=lambda item: _node_order(item[1], item[0]))
    key_by_original_id: Dict[str, str] = {}
    occurrences: Dict[str, int] = defaultdict(int)
    node_tokens: List[GraphToken] = []
    for _, node in ordered_nodes:
        occurrences[node.kind] += 1
        stable_key = f"{node.kind}:{occurrences[node.kind]:04d}"
        key_by_original_id[node.id] = stable_key
        order = occurrences[node.kind] - 1
        node_tokens.append(
            GraphToken(
                token_type="node",
                unit_kind=node.kind,
                stable_key=stable_key,
                payload={
                    "kind": node.kind,
                    "canonical_id": node.canonical_id,
                    "order": order,
                },
            )
        )

    edge_tokens = [
        GraphToken(
            token_type="edge",
            unit_kind="edge",
            stable_key="",
            payload={
                "relation": edge.relation,
                "source_key": key_by_original_id[edge.source],
                "target_key": key_by_original_id[edge.target],
            },
        )
        for edge in graph.edges
    ]
    edge_tokens.sort(
        key=lambda token: (
            token.payload["relation"],
            token.payload["source_key"],
            token.payload["target_key"],
        )
    )
    edge_tokens = [
        GraphToken(
            token_type=token.token_type,
            unit_kind=token.unit_kind,
            stable_key=f"edge:{index:05d}",
            payload=token.payload,
        )
        for index, token in enumerate(edge_tokens, start=1)
    ]
    return [*node_tokens, *edge_tokens]


def program_to_graph(tokens: Sequence[GraphToken]) -> RecipeGraph:
    node_tokens = [token for token in tokens if token.token_type == "node"]
    edge_tokens = [token for token in tokens if token.token_type == "edge"]
    if len(node_tokens) + len(edge_tokens) != len(tokens):
        raise ValueError("program contains an unsupported token type")
    if not node_tokens:
        raise ValueError("program has no graph nodes")
    stable_keys = [token.stable_key for token in node_tokens]
    if len(stable_keys) != len(set(stable_keys)):
        raise ValueError("program contains duplicate node stable keys")

    id_by_key: Dict[str, str] = {}
    nodes: List[RecipeNode] = []
    for index, token in enumerate(node_tokens, start=1):
        kind = str(token.payload["kind"])
        canonical_id = str(token.payload["canonical_id"])
        node_id = f"{kind}_{index:04d}"
        id_by_key[token.stable_key] = node_id
        nodes.append(
            RecipeNode(
                id=node_id,
                kind=kind,
                label=canonical_id,
                canonical_id=canonical_id,
                source="manual_fixture",
                metadata={"canonical_program_order": int(token.payload.get("order", index - 1))},
            )
        )

    edges: List[RecipeEdge] = []
    for index, token in enumerate(edge_tokens, start=1):
        source_key = str(token.payload["source_key"])
        target_key = str(token.payload["target_key"])
        if source_key not in id_by_key or target_key not in id_by_key:
            raise ValueError(f"edge references missing node: {source_key}->{target_key}")
        edges.append(
            RecipeEdge(
                id=f"edge_{index:05d}",
                source=id_by_key[source_key],
                target=id_by_key[target_key],
                relation=str(token.payload["relation"]),
                metadata={},
            )
        )

    operations = [node.id for node in nodes if node.kind == "operation"]
    steps = [
        RecipeStep(id=f"step_{index:04d}", raw_text="", operation_nodes=[node_id])
        for index, node_id in enumerate(operations)
    ]
    result_ids = [node.canonical_id for node in nodes if node.kind == "result"]
    title = result_ids[0] if result_ids else "REPLAYED_RECIPE"
    graph_hash = program_hash(tokens)
    graph = RecipeGraph(
        recipe_id=f"replayed-{graph_hash[:16]}",
        title=title,
        nodes=nodes,
        edges=edges,
        steps=steps,
    )
    validate_recipe_graph(graph)
    return graph


def program_hash(tokens: Sequence[GraphToken]) -> str:
    payload = [token.to_dict() for token in tokens]
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def graph_hash(graph: RecipeGraph) -> str:
    return program_hash(graph_to_program(graph))


def programs_equal(left: Sequence[GraphToken], right: Sequence[GraphToken]) -> bool:
    return list(left) == list(right)


def _node_order(node: RecipeNode, original_index: int) -> Tuple[int, int, int, int, str, int]:
    metadata = node.metadata or {}
    if node.kind == "ingredient":
        primary = int(metadata.get("ingredient_index", original_index))
        secondary = 0
    elif node.kind in {"operation", "state"} and node.source == "instruction_step":
        primary = int(metadata.get("step_index", original_index))
        secondary = int(metadata.get("operation_index", 0))
    elif node.kind == "state" and node.source == "ingredient_modifier":
        primary = int(metadata.get("ingredient_index", original_index))
        secondary = int(metadata.get("state_index", 0))
    else:
        primary = original_index
        secondary = 0
    return (KIND_ORDER[node.kind], primary, secondary, original_index, node.canonical_id, original_index)
