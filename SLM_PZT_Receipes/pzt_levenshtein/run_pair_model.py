from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import List, Sequence, Tuple

from pzt_core.canonicalization_pipeline import canonicalize_recipe_extraction
from pzt_core.evidence import create_manifest, git_state, write_manifest
from pzt_core.extraction_pipeline import extract_recipe_candidates
from pzt_core.graph_builder import build_recipe_graph
from pzt_core.parsing import parse_ndjson

from . import CONTRACT_VERSION
from .distance import generate_switches
from .program import graph_hash
from .scoring import score_transfer


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the authoritative A + switches = B unit-Levenshtein PZT model."
    )
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--recipe-limit", type=int, default=200)
    parser.add_argument("--pair-count", type=int, required=True)
    parser.add_argument("--seed", default="pzt-levenshtein-unit-v1")
    parser.add_argument("--upstream-manifest", type=Path, action="append", default=[])
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    parsed_recipes = parse_ndjson(args.input, limit=args.recipe_limit)
    recipes = []
    graphs = []
    graph_errors: List[str] = []
    for parsed in parsed_recipes:
        try:
            canonicalized = canonicalize_recipe_extraction(extract_recipe_candidates(parsed))
            graph = build_recipe_graph(canonicalized)
        except Exception as exc:
            graph_errors.append(f"{parsed.recipe_id}:{type(exc).__name__}:{exc}")
            continue
        recipes.append(parsed)
        graphs.append(graph)

    available = len(graphs) * max(0, len(graphs) - 1)
    pair_indices = _select_directional_pairs(
        graphs, min(args.pair_count, available), seed=args.seed
    )
    pairs_path = args.output_dir / "pair_transfers.jsonl"
    pair_errors: List[str] = []
    determinism_errors: List[str] = []
    distances: List[float] = []
    scores: List[float] = []
    written = 0
    replay_passed = 0
    with pairs_path.open("w", encoding="utf-8") as handle:
        for source_index, target_index in pair_indices:
            source_graph = graphs[source_index]
            target_graph = graphs[target_index]
            try:
                first_script = generate_switches(source_graph, target_graph)
                second_script = generate_switches(source_graph, target_graph)
                if first_script != second_script:
                    determinism_errors.append(
                        f"{source_graph.recipe_id}->{target_graph.recipe_id}:script_mismatch"
                    )
                    continue
                result = score_transfer(source_graph, target_graph, first_script)
            except Exception as exc:
                pair_errors.append(
                    f"{source_graph.recipe_id}->{target_graph.recipe_id}:{type(exc).__name__}:{exc}"
                )
                continue
            source_recipe = recipes[source_index]
            target_recipe = recipes[target_index]
            record = {
                "pair_id": _pair_id(source_graph.recipe_id, target_graph.recipe_id),
                "contract_version": CONTRACT_VERSION,
                "direction": {
                    "source_recipe_id": source_graph.recipe_id,
                    "target_recipe_id": target_graph.recipe_id,
                },
                "source": {
                    "title": source_graph.title,
                    "ingredients": source_recipe.raw_ingredients,
                    "instructions": source_recipe.raw_instructions,
                    "graph_hash": graph_hash(source_graph),
                },
                "target": {
                    "title": target_graph.title,
                    "ingredients": target_recipe.raw_ingredients,
                    "instructions": target_recipe.raw_instructions,
                    "graph_hash": graph_hash(target_graph),
                },
                "transfer": result.to_dict(),
            }
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
            distances.append(result.d_norm)
            scores.append(result.pzt_score)
            replay_passed += int(result.replay_equivalent)
            written += 1

    report = {
        "contract_version": CONTRACT_VERSION,
        "recipe_limit": args.recipe_limit,
        "recipes_parsed": len(parsed_recipes),
        "graphs_built": len(graphs),
        "pairs_requested": args.pair_count,
        "pairs_selected": len(pair_indices),
        "pairs_written": written,
        "replay_passed": replay_passed,
        "replay_pass_rate": replay_passed / written if written else 0.0,
        "graph_errors": graph_errors[:50],
        "pair_errors": pair_errors[:50],
        "determinism_errors": determinism_errors[:50],
        "d_norm": _distribution(distances),
        "pzt_score": _distribution(scores),
    }
    report_path = args.output_dir / "pair_model_report.json"
    report_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    failures: List[str] = []
    if graph_errors:
        failures.append(f"graph_errors:{len(graph_errors)}")
    if pair_errors:
        failures.append(f"pair_errors:{len(pair_errors)}")
    if determinism_errors:
        failures.append(f"determinism_errors:{len(determinism_errors)}")
    if args.pair_count > available:
        failures.append(f"insufficient_available_pairs:{available}<{args.pair_count}")
    if written != args.pair_count:
        failures.append(f"pair_count_mismatch:{written}!={args.pair_count}")
    if replay_passed != written or not written:
        failures.append(f"replay_not_exact:{replay_passed}!={written}")
    _, dirty = git_state(Path.cwd())
    if dirty:
        failures.append("dirty_code_state")

    manifest = create_manifest(
        run_id=args.run_id,
        stage="levenshtein_pair_transfer",
        inputs=[args.input],
        outputs=[pairs_path, report_path],
        upstream_manifests=args.upstream_manifest,
        configuration={
            "recipe_limit": args.recipe_limit,
            "pair_count": args.pair_count,
            "seed": args.seed,
            "contract_version": CONTRACT_VERSION,
            "distance": "unit_levenshtein_over_canonical_graph_program",
            "replay_required": True,
        },
        metrics=report,
        thresholds={
            "graph_errors": 0,
            "pair_errors": 0,
            "determinism_errors": 0,
            "pairs_written": args.pair_count,
            "replay_pass_rate": 1.0,
            "code_dirty": False,
        },
        failure_reasons=failures,
        root=Path.cwd(),
    )
    write_manifest(manifest, args.manifest)
    print(json.dumps({"verdict": manifest.verdict, **report}, indent=2))
    if manifest.verdict != "PASS":
        raise SystemExit(2)


def _select_directional_pairs(graphs: Sequence, count: int, *, seed: str) -> List[Tuple[int, int]]:
    candidates = [
        (source, target)
        for source in range(len(graphs))
        for target in range(len(graphs))
        if source != target
    ]
    candidates.sort(
        key=lambda pair: hashlib.sha256(
            f"{seed}:{graphs[pair[0]].recipe_id}:{graphs[pair[1]].recipe_id}".encode("utf-8")
        ).digest()
    )
    return candidates[:count]


def _pair_id(source_recipe_id: str, target_recipe_id: str) -> str:
    return hashlib.sha256(
        f"{source_recipe_id}->{target_recipe_id}".encode("utf-8")
    ).hexdigest()[:20]


def _distribution(values: Sequence[float]) -> dict:
    if not values:
        return {"count": 0}
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "min": ordered[0],
        "median": ordered[(len(ordered) - 1) // 2],
        "max": ordered[-1],
        "mean": sum(ordered) / len(ordered),
    }


if __name__ == "__main__":
    main()
