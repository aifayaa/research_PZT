from __future__ import annotations

import argparse
import hashlib
import heapq
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import List

from pzt_core.canonicalization_pipeline import canonicalize_recipe_extraction
from pzt_core.extraction_pipeline import extract_recipe_candidates
from pzt_core.parsing import parse_recipe_object

from .decision import evaluate_transfer
from .representation import represent_canonical_recipe
from .schema import TransferDecision, TransferRecipe


KNOWN_V1_FALSE_POSITIVES = {
    ("Corn Muffins(6)", "White Cake"),
    ("Lemon Cheese Pie", "Chili Cheese Dip"),
    ("Kool-Aid Punch", "Homemade Bubbles(For Children)"),
    ("Toxic Waste", "Glycerin Soap Bubbles"),
    ("Dill Weed Dip", "Cake in a Mug"),
    ("Five Cup Salad", "Campers' Hot Chocolate"),
    ("Blowing Bubbles", "Cajun Dry Rub (Spieler) Recipe"),
    ("Mint and Lime Tequila Refresher", "Holland Health Soup"),
    ("Salad", "Mama'S Pink Salad"),
    ("Yellow Cake Shot", "Cream Cheese Sandwich (Variation No I)"),
}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Evaluate precision-first ingredient/transformation PZT V2."
    )
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--sample-size", type=int, default=1000)
    parser.add_argument("--candidate-factor", type=int, default=2)
    parser.add_argument("--seed", default="pzt-sweet-spot-v1")
    parser.add_argument("--progress-every", type=int, default=100000)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    recipes, sampling = sample_representations(
        args.input,
        sample_size=args.sample_size,
        candidate_factor=args.candidate_factor,
        seed=args.seed,
    )
    pair_count = len(recipes) * (len(recipes) - 1) // 2
    abstention_reasons: Counter[str] = Counter()
    transferables: List[dict] = []
    examined = 0
    known_false_positive_results: dict[str, str] = {}
    for left_index, source in enumerate(recipes):
        for right_index in range(left_index + 1, len(recipes)):
            target = recipes[right_index]
            decision = evaluate_transfer(source, target)
            examined += 1
            if decision.transferable:
                transferables.append(_pair_record(source, target, decision))
            else:
                abstention_reasons.update(decision.reasons)
            title_pair = (source.title, target.title)
            reverse_pair = (target.title, source.title)
            if title_pair in KNOWN_V1_FALSE_POSITIVES or reverse_pair in KNOWN_V1_FALSE_POSITIVES:
                key = f"{source.title} -> {target.title}"
                known_false_positive_results[key] = decision.verdict
            if args.progress_every and examined % args.progress_every == 0:
                print(f"examined {examined}/{pair_count}", flush=True)

    transferables.sort(
        key=lambda item: (
            item["decision"]["switch_count"],
            -item["decision"]["ingredient_overlap"],
            -item["decision"]["transformation_conservation"],
            item["source"]["recipe_id"],
            item["target"]["recipe_id"],
        )
    )
    top = transferables[:10]
    transferables_path = args.output_dir / "transferable_pairs.jsonl"
    with transferables_path.open("w", encoding="utf-8") as handle:
        for record in transferables:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    top_path = args.output_dir / "top10.json"
    top_path.write_text(
        json.dumps(top, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    known_false_positive_failures = sorted(
        key for key, verdict in known_false_positive_results.items() if verdict != "ABSTAIN"
    )
    unknown_ingredient_counts = Counter(
        value for recipe in recipes for value in recipe.unknown_ingredients
    )
    unknown_operation_counts = Counter(
        value for recipe in recipes for value in recipe.unknown_operations
    )
    report = {
        "contract_version": "pzt-ingredient-transform/v2.0.0",
        "sampling": sampling,
        "recipes": len(recipes),
        "recipes_without_unknown_ingredients": sum(
            not item.unknown_ingredients for item in recipes
        ),
        "recipes_without_unknown_operations": sum(
            not item.unknown_operations for item in recipes
        ),
        "unknown_ingredient_occurrences": sum(unknown_ingredient_counts.values()),
        "unknown_ingredient_unique": len(unknown_ingredient_counts),
        "top_unknown_ingredients": dict(unknown_ingredient_counts.most_common(50)),
        "unknown_operation_occurrences": sum(unknown_operation_counts.values()),
        "unknown_operation_unique": len(unknown_operation_counts),
        "top_unknown_operations": dict(unknown_operation_counts.most_common(50)),
        "pairs_expected": pair_count,
        "pairs_examined": examined,
        "transferable_pairs": len(transferables),
        "abstained_pairs": pair_count - len(transferables),
        "abstention_reasons": dict(abstention_reasons.most_common()),
        "top_count": len(top),
        "all_transferable_replays_exact": all(
            item["decision"]["replay_equivalent"] for item in transferables
        ),
        "known_v1_false_positive_results": known_false_positive_results,
        "known_v1_false_positive_failures": known_false_positive_failures,
        "top10_sha256": _file_hash(top_path),
        "transferables_sha256": _file_hash(transferables_path),
    }
    report_path = args.output_dir / "evaluation_report.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    markdown_path = args.output_dir / "top10.md"
    markdown_path.write_text(render_markdown(top, report), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


def sample_representations(
    path: Path, *, sample_size: int, candidate_factor: int, seed: str
) -> tuple[List[TransferRecipe], dict]:
    candidate_count = sample_size * candidate_factor
    heap: list[tuple[int, int, int, str]] = []
    scanned = 0
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            scanned += 1
            rank = int.from_bytes(
                hashlib.sha256(
                    f"{seed}:{line_number}:".encode("utf-8") + line.encode("utf-8")
                ).digest(),
                "big",
            )
            item = (-rank, -line_number, line_number, line)
            if len(heap) < candidate_count:
                heapq.heappush(heap, item)
            elif item > heap[0]:
                heapq.heapreplace(heap, item)
    candidates = sorted(
        ((-rank, line_number, line) for rank, _, line_number, line in heap),
        key=lambda item: (item[0], item[1]),
    )
    recipes: List[TransferRecipe] = []
    failures: List[str] = []
    for _, line_number, line in candidates:
        try:
            parsed = parse_recipe_object(json.loads(line), source_line_number=line_number)
            canonical = canonicalize_recipe_extraction(extract_recipe_candidates(parsed))
            recipes.append(represent_canonical_recipe(canonical))
        except Exception as exc:
            failures.append(f"line_{line_number}:{type(exc).__name__}:{exc}")
        if len(recipes) == sample_size:
            break
    if len(recipes) != sample_size:
        raise RuntimeError(f"only {len(recipes)} valid recipes selected")
    return recipes, {
        "method": "bottom_sha256_over_seed_line_number_and_raw_line",
        "seed": seed,
        "input_lines_scanned": scanned,
        "candidate_count": candidate_count,
        "failures": failures,
    }


def _pair_record(
    source: TransferRecipe, target: TransferRecipe, decision: TransferDecision
) -> dict:
    return {
        "source": _recipe_record(source),
        "target": _recipe_record(target),
        "decision": asdict(decision),
    }


def _recipe_record(recipe: TransferRecipe) -> dict:
    return {
        "recipe_id": recipe.recipe_id,
        "title": recipe.title,
        "ingredients": list(recipe.ingredients),
        "transformations": [asdict(item) for item in recipe.transformations],
        "unknown_ingredients": list(recipe.unknown_ingredients),
        "unknown_operations": list(recipe.unknown_operations),
    }


def render_markdown(top: List[dict], report: dict) -> str:
    lines = [
        "# PZT V2 ingredient/transformation corpus evaluation",
        "",
        f"- Recipes: {report['recipes']}",
        f"- Pairs examined: {report['pairs_examined']}",
        f"- Transferable pairs: {report['transferable_pairs']}",
        f"- Abstained pairs: {report['abstained_pairs']}",
        "",
    ]
    for index, item in enumerate(top, start=1):
        decision = item["decision"]
        lines.extend(
            [
                f"## {index}. {item['source']['title']} -> {item['target']['title']}",
                "",
                f"- Ingredients A: {', '.join(item['source']['ingredients'])}",
                f"- Ingredients B: {', '.join(item['target']['ingredients'])}",
                f"- Switches: {decision['switch_count']}",
                f"- Ingredient overlap: {decision['ingredient_overlap']:.4f}",
                f"- Transformation conservation: {decision['transformation_conservation']:.4f}",
                "- Replay: exact",
                "- Human review: pending",
                "",
            ]
        )
    return "\n".join(lines) + "\n"


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    main()
