from __future__ import annotations

import argparse
import gzip
import hashlib
import heapq
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import List, Sequence

from pzt_core.canonicalization_pipeline import canonicalize_recipe_extraction
from pzt_core.extraction_pipeline import extract_recipe_candidates
from pzt_core.graph_builder import build_recipe_graph
from pzt_core.parsing import ParsedRecipe, parse_recipe_object

from .distance import alignment_metrics, generate_switches
from .program import graph_hash, graph_to_program
from .scoring import score_transfer


@dataclass(frozen=True)
class EvaluationRecipe:
    parsed: ParsedRecipe
    graph: object
    graph_hash: str
    program: tuple[str, ...]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Exhaustively rank the PZT sweet spot on a deterministic corpus sample."
    )
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--sample-size", type=int, default=1000)
    parser.add_argument("--candidate-factor", type=int, default=2)
    parser.add_argument("--seed", default="pzt-sweet-spot-v1")
    parser.add_argument("--raw-count", type=int, default=5)
    parser.add_argument("--diverse-count", type=int, default=5)
    parser.add_argument("--progress-every", type=int, default=50000)
    args = parser.parse_args()
    if args.sample_size < 2:
        parser.error("--sample-size must be at least 2")
    if args.candidate_factor < 1:
        parser.error("--candidate-factor must be at least 1")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    recipes, sampling_audit = select_evaluation_recipes(
        args.input,
        sample_size=args.sample_size,
        candidate_factor=args.candidate_factor,
        seed=args.seed,
    )
    pair_count = len(recipes) * (len(recipes) - 1) // 2
    ranking_path = args.output_dir / "pair_ranking.jsonl.gz"
    ranked: List[dict] = []
    identity_pairs = 0
    ranking_content_digest = hashlib.sha256()
    with ranking_path.open("wb") as raw_handle:
        with gzip.GzipFile(
            filename="", mode="wb", fileobj=raw_handle, mtime=0
        ) as compressed_handle:
            with io.TextIOWrapper(compressed_handle, encoding="utf-8") as handle:
                evaluated = 0
                for left_index in range(len(recipes)):
                    left = recipes[left_index]
                    for right_index in range(left_index + 1, len(recipes)):
                        right = recipes[right_index]
                        record = rank_pair(left_index, right_index, left, right)
                        line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
                        handle.write(line)
                        ranking_content_digest.update(line.encode("utf-8"))
                        evaluated += 1
                        if record["d_edit"] == 0:
                            identity_pairs += 1
                        else:
                            ranked.append(record)
                        if args.progress_every and evaluated % args.progress_every == 0:
                            print(f"evaluated {evaluated}/{pair_count}", flush=True)

    ranked.sort(key=_rank_key)
    raw_records, used_recipe_ids = select_raw_finalists(
        ranked, recipes, count=args.raw_count
    )
    diverse_records = select_diverse_finalists(
        ranked,
        recipes,
        count=args.diverse_count,
        excluded_recipe_ids=used_recipe_ids,
        excluded_signatures={switch_signature(item) for item in raw_records},
    )
    finalists = [
        {"selection": "raw", "rank": index, **record}
        for index, record in enumerate(raw_records, start=1)
    ] + [
        {"selection": "diverse", "rank": index, **record}
        for index, record in enumerate(diverse_records, start=1)
    ]
    finalists_path = args.output_dir / "finalists.json"
    finalists_path.write_text(
        json.dumps(finalists, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    report = {
        "contract_version": finalists[0]["transfer"]["contract_version"] if finalists else None,
        "sampling": sampling_audit,
        "sample_size": len(recipes),
        "pairs_expected": pair_count,
        "pairs_evaluated": pair_count,
        "identity_pairs_excluded": identity_pairs,
        "non_identity_pairs_ranked": len(ranked),
        "raw_finalists": len(raw_records),
        "diverse_finalists": len(diverse_records),
        "all_finalists_replay_exact": all(
            item["transfer"]["replay_equivalent"] for item in finalists
        ),
        "ranking_content_sha256": ranking_content_digest.hexdigest(),
        "ranking_gzip_sha256": _file_sha256(ranking_path),
        "finalists_sha256": _file_sha256(finalists_path),
    }
    report_path = args.output_dir / "evaluation_report.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    markdown_path = args.output_dir / "sweet_spot_top10.md"
    markdown_path.write_text(render_markdown(finalists, report), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


def select_evaluation_recipes(
    path: Path, *, sample_size: int, candidate_factor: int, seed: str
) -> tuple[List[EvaluationRecipe], dict]:
    candidate_count = sample_size * candidate_factor
    heap: list[tuple[int, int, int, str]] = []
    scanned = 0
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            scanned += 1
            digest = hashlib.sha256(
                f"{seed}:{line_number}:".encode("utf-8") + line.encode("utf-8")
            ).digest()
            rank = int.from_bytes(digest, "big")
            item = (-rank, -line_number, line_number, line)
            if len(heap) < candidate_count:
                heapq.heappush(heap, item)
            elif item > heap[0]:
                heapq.heapreplace(heap, item)

    selected = sorted(
        ((-negative_rank, line_number, line) for negative_rank, _, line_number, line in heap),
        key=lambda item: (item[0], item[1]),
    )
    valid: List[EvaluationRecipe] = []
    failures: List[str] = []
    for _, line_number, line in selected:
        try:
            parsed = parse_recipe_object(json.loads(line), source_line_number=line_number)
            graph = build_recipe_graph(
                canonicalize_recipe_extraction(extract_recipe_candidates(parsed))
            )
            program = tuple(
                json.dumps(token.to_dict(), sort_keys=True, separators=(",", ":"))
                for token in graph_to_program(graph)
            )
            valid.append(
                EvaluationRecipe(
                    parsed=parsed,
                    graph=graph,
                    graph_hash=graph_hash(graph),
                    program=program,
                )
            )
        except Exception as exc:
            failures.append(f"line_{line_number}:{type(exc).__name__}:{exc}")
        if len(valid) == sample_size:
            break
    if len(valid) != sample_size:
        raise RuntimeError(
            f"only {len(valid)} valid graphs from {candidate_count} sampled candidates; "
            "increase --candidate-factor"
        )
    return valid, {
        "method": "bottom_sha256_over_seed_line_number_and_raw_line",
        "seed": seed,
        "input_lines_scanned": scanned,
        "candidate_count": candidate_count,
        "graph_failures_before_completion": failures,
    }


def rank_pair(
    left_index: int,
    right_index: int,
    left: EvaluationRecipe,
    right: EvaluationRecipe,
) -> dict:
    d_edit, preserved = alignment_metrics(left.program, right.program)
    left_count = len(left.program)
    right_count = len(right.program)
    d_norm = d_edit / max(left_count, right_count)
    conservation = 2.0 * preserved / (left_count + right_count)
    t_raw = _clamp01(conservation * (1.0 - d_norm))
    novelty = _clamp01(d_norm / 0.10)
    return {
        "left_index": left_index,
        "right_index": right_index,
        "source_recipe_id": left.parsed.recipe_id,
        "target_recipe_id": right.parsed.recipe_id,
        "d_edit": d_edit,
        "d_norm": d_norm,
        "preserved_unit_count": preserved,
        "source_unit_count": left_count,
        "target_unit_count": right_count,
        "conservation_score": conservation,
        "t_raw": t_raw,
        "novelty_factor": novelty,
        "pzt_score": _clamp01(t_raw * novelty),
    }


def select_raw_finalists(
    ranked: Sequence[dict], recipes: Sequence[EvaluationRecipe], *, count: int
) -> tuple[List[dict], set[str]]:
    selected: List[dict] = []
    used_recipe_ids: set[str] = set()
    for candidate in ranked:
        finalist = materialize_finalist(candidate, recipes)
        selected.append(finalist)
        used_recipe_ids.update(
            (finalist["source"]["recipe_id"], finalist["target"]["recipe_id"])
        )
        if len(selected) == count:
            break
    return selected, used_recipe_ids


def select_diverse_finalists(
    ranked: Sequence[dict],
    recipes: Sequence[EvaluationRecipe],
    *,
    count: int,
    excluded_recipe_ids: set[str],
    excluded_signatures: set[str],
) -> List[dict]:
    selected: List[dict] = []
    used_recipe_ids = set(excluded_recipe_ids)
    signatures = set(excluded_signatures)
    graph_hashes: set[str] = set()
    for candidate in ranked:
        source = recipes[candidate["left_index"]]
        target = recipes[candidate["right_index"]]
        if source.parsed.recipe_id in used_recipe_ids or target.parsed.recipe_id in used_recipe_ids:
            continue
        if source.graph_hash in graph_hashes or target.graph_hash in graph_hashes:
            continue
        finalist = materialize_finalist(candidate, recipes)
        signature = switch_signature(finalist)
        if signature in signatures:
            continue
        selected.append(finalist)
        used_recipe_ids.update((source.parsed.recipe_id, target.parsed.recipe_id))
        graph_hashes.update((source.graph_hash, target.graph_hash))
        signatures.add(signature)
        if len(selected) == count:
            break
    return selected


def materialize_finalist(candidate: dict, recipes: Sequence[EvaluationRecipe]) -> dict:
    source = recipes[candidate["left_index"]]
    target = recipes[candidate["right_index"]]
    script = generate_switches(source.graph, target.graph)
    transfer = score_transfer(source.graph, target.graph, script)
    if transfer.d_edit != candidate["d_edit"]:
        raise RuntimeError("ranking and replay edit costs disagree")
    if transfer.matched_units_count != candidate["preserved_unit_count"]:
        raise RuntimeError("ranking and replay preservation counts disagree")
    return {
        "pair_id": hashlib.sha256(
            f"{source.parsed.recipe_id}->{target.parsed.recipe_id}".encode("utf-8")
        ).hexdigest()[:20],
        "source": recipe_payload(source),
        "target": recipe_payload(target),
        "transfer": transfer.to_dict(),
    }


def recipe_payload(recipe: EvaluationRecipe) -> dict:
    return {
        "recipe_id": recipe.parsed.recipe_id,
        "title": recipe.parsed.title,
        "ingredients": recipe.parsed.raw_ingredients,
        "operations": [
            node.canonical_id for node in recipe.graph.nodes if node.kind == "operation"
        ],
        "graph_hash": recipe.graph_hash,
    }


def switch_signature(finalist: dict) -> str:
    signature = []
    for switch in finalist["transfer"]["edit_script"]["switches"]:
        if switch["action"] == "preserve":
            continue
        signature.append(
            {
                "action": switch["action"],
                "kind_from": (switch.get("from_token") or {}).get("unit_kind"),
                "kind_to": (switch.get("to_token") or {}).get("unit_kind"),
                "from": ((switch.get("from_token") or {}).get("payload") or {}).get(
                    "canonical_id"
                ),
                "to": ((switch.get("to_token") or {}).get("payload") or {}).get(
                    "canonical_id"
                ),
            }
        )
    return json.dumps(signature, sort_keys=True, separators=(",", ":"))


def render_markdown(finalists: Sequence[dict], report: dict) -> str:
    lines = [
        "# PZT sweet-spot qualitative sample",
        "",
        f"- Recipes: {report['sample_size']}",
        f"- Exhaustive pairs: {report['pairs_evaluated']}",
        f"- Exact replay for every finalist: {report['all_finalists_replay_exact']}",
        "",
    ]
    for item in finalists:
        transfer = item["transfer"]
        lines.extend(
            [
                f"## {item['selection'].title()} {item['rank']}: "
                f"{item['source']['title']} → {item['target']['title']}",
                "",
                f"- PZT: {transfer['pzt_score']:.6f}; d_norm: {transfer['d_norm']:.6f}; "
                f"edit cost: {transfer['d_edit']}",
                f"- A ingredients: {'; '.join(item['source']['ingredients'])}",
                f"- B ingredients: {'; '.join(item['target']['ingredients'])}",
                f"- A operations: {', '.join(item['source']['operations']) or '(none)' }",
                f"- B operations: {', '.join(item['target']['operations']) or '(none)' }",
                "- Switches:",
            ]
        )
        for switch in transfer["edit_script"]["switches"]:
            if switch["action"] != "preserve":
                lines.append(f"  - {format_switch(switch)}")
        lines.extend(["- Replay: exact", "- Qualitative review: pending", ""])
    return "\n".join(lines) + "\n"


def format_switch(switch: dict) -> str:
    left = _token_label(switch.get("from_token"))
    right = _token_label(switch.get("to_token"))
    return f"{switch['action']}: {left} → {right}"


def _token_label(token: dict | None) -> str:
    if not token:
        return "∅"
    payload = token.get("payload") or {}
    return str(payload.get("canonical_id") or payload.get("relation") or token["stable_key"])


def _rank_key(record: dict) -> tuple:
    return (
        -record["pzt_score"],
        record["d_norm"],
        record["d_edit"],
        record["source_recipe_id"],
        record["target_recipe_id"],
    )


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


if __name__ == "__main__":
    main()
