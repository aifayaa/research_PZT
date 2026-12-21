from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from pzt_core.canonicalization_pipeline import canonicalize_recipe_extraction
from pzt_core.extraction_pipeline import extract_recipe_candidates
from pzt_core.parsing import parse_recipe_object
from pzt_transfer_v2.decision import evaluate_transfer
from pzt_transfer_v2.representation import represent_canonical_recipe
from pzt_transfer_v2.run_corpus_evaluation import KNOWN_V1_FALSE_POSITIVES

from .backend import LocalEmbeddingBackend
from .pipeline import build_semantic_registry, sample_canonical_recipes
from .projector import SemanticProjector
from .recipe_index import RecipeSemanticIndex


def main() -> None:
    parser = argparse.ArgumentParser(description="Run semantic projection plus strict PZT V2.")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--sample-size", type=int, default=10000)
    parser.add_argument("--candidate-factor", type=int, default=2)
    parser.add_argument("--seed", default="pzt-semantic-v1")
    parser.add_argument("--top-k", type=int, default=10)
    parser.add_argument("--ingredient-weight", type=float, default=0.65)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    canonical, sampling = sample_canonical_recipes(
        args.input,
        sample_size=args.sample_size,
        candidate_factor=args.candidate_factor,
        seed=args.seed,
    )
    backend = LocalEmbeddingBackend()
    projector = SemanticProjector(backend=backend)
    registry_version = f"semantic-registry-{args.seed}-{args.sample_size}"
    registry, registry_audit, projections = build_semantic_registry(
        canonical, projector=projector, version=registry_version
    )
    registry_path = args.output_dir / "semantic_registry.json"
    registry.write(registry_path)
    projections_path = args.output_dir / "projection_decisions.jsonl"
    with projections_path.open("w", encoding="utf-8") as handle:
        for record in projections:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")

    recipes = [represent_canonical_recipe(item, resolver=registry) for item in canonical]
    index = RecipeSemanticIndex(
        recipes,
        backend=backend,
        ingredient_weight=args.ingredient_weight,
        concept_labels=registry.concept_labels(),
    )
    index_evidence = index.write(args.output_dir)
    eligible_indices = [
        index
        for index, recipe in enumerate(recipes)
        if not recipe.unknown_ingredients
        and not recipe.unknown_operations
        and recipe.ingredients
        and recipe.transformations
    ]
    neighbor_pairs = index.neighbor_pairs(
        top_k=args.top_k, eligible_indices=eligible_indices
    )
    transferables = []
    abstention_counts: dict[str, int] = {}
    for neighbor in neighbor_pairs:
        source = recipes[neighbor.source_index]
        target = recipes[neighbor.target_index]
        decision = evaluate_transfer(source, target)
        if decision.transferable:
            transferables.append(
                {
                    "source": _recipe_payload(source),
                    "target": _recipe_payload(target),
                    "retrieval": asdict(neighbor),
                    "decision": asdict(decision),
                }
            )
        else:
            for reason in decision.reasons:
                abstention_counts[reason] = abstention_counts.get(reason, 0) + 1
    transferables.sort(
        key=lambda item: (
            item["decision"]["switch_count"],
            -item["decision"]["ingredient_overlap"],
            -item["decision"]["transformation_conservation"],
            -item["retrieval"]["retrieval_score"],
            item["source"]["recipe_id"],
        )
    )
    candidates_path = args.output_dir / "transferable_candidates.jsonl"
    with candidates_path.open("w", encoding="utf-8") as handle:
        for record in transferables:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    top_path = args.output_dir / "top10.json"
    top_path.write_text(
        json.dumps(transferables[:10], ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    hard_negative_recipes, hard_negative_audit = _load_hard_negative_recipes(
        args.input, resolver=registry
    )
    known_false_positive_results = _evaluate_known_false_positives(hard_negative_recipes)
    known_false_positive_failures = sorted(
        pair for pair, result in known_false_positive_results.items() if not result["all_abstain"]
    )
    unknown_operation_counts = Counter(
        value for recipe in recipes for value in recipe.unknown_operations
    )
    report = {
        "contract_version": "pzt-semantic-projection/v3.0.0",
        "sampling": sampling,
        "registry": registry_audit,
        "index": index_evidence,
        "recipes": len(recipes),
        "recipes_without_unknown_ingredients": sum(not item.unknown_ingredients for item in recipes),
        "recipes_without_unknown_operations": sum(not item.unknown_operations for item in recipes),
        "neighbor_pairs": len(neighbor_pairs),
        "retrieval_eligible_recipes": len(eligible_indices),
        "transferable_candidates": len(transferables),
        "top_count": min(10, len(transferables)),
        "all_transferable_replays_exact": all(
            item["decision"]["replay_equivalent"] for item in transferables
        ),
        "known_v1_false_positive_results": known_false_positive_results,
        "known_v1_false_positive_failures": known_false_positive_failures,
        "known_v1_false_positive_audit": hard_negative_audit,
        "unknown_operation_occurrences": sum(unknown_operation_counts.values()),
        "unknown_operation_unique": len(unknown_operation_counts),
        "top_unknown_operations": dict(unknown_operation_counts.most_common(50)),
        "abstention_reasons": dict(sorted(abstention_counts.items())),
        "registry_sha256": _hash(registry_path),
        "projections_sha256": _hash(projections_path),
        "top10_sha256": _hash(top_path),
    }
    report_path = args.output_dir / "semantic_evaluation_report.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


def _recipe_payload(recipe) -> dict:
    return {
        "recipe_id": recipe.recipe_id,
        "title": recipe.title,
        "ingredients": list(recipe.ingredients),
        "transformations": [asdict(item) for item in recipe.transformations],
    }


def _evaluate_known_false_positives(recipes) -> dict[str, dict]:
    """Re-run historical hard negatives whenever both titles are sampled.

    This validation is deliberately independent from semantic retrieval: a
    dangerous pair cannot disappear from the report merely because it was not
    returned in the top-k neighborhood.
    """
    by_title: dict[str, list] = {}
    for recipe in recipes:
        by_title.setdefault(recipe.title, []).append(recipe)
    results: dict[str, dict] = {}
    for left_title, right_title in sorted(KNOWN_V1_FALSE_POSITIVES):
        verdicts: Counter[str] = Counter()
        for left in by_title.get(left_title, []):
            for right in by_title.get(right_title, []):
                verdicts[evaluate_transfer(left, right).verdict] += 1
        key = f"{left_title} -> {right_title}"
        results[key] = {
            "variants_evaluated": sum(verdicts.values()),
            "verdict_counts": dict(sorted(verdicts.items())),
            "all_abstain": bool(verdicts) and set(verdicts) == {"ABSTAIN"},
        }
    return results


def _load_hard_negative_recipes(path: Path, *, resolver) -> tuple[list, dict]:
    """Load historical hard negatives independently from random sampling."""
    titles = {title for pair in KNOWN_V1_FALSE_POSITIVES for title in pair}
    recipes = []
    failures = []
    found_titles: Counter[str] = Counter()
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not any(title in line for title in titles):
                continue
            try:
                parsed = parse_recipe_object(json.loads(line), source_line_number=line_number)
                if parsed.title not in titles:
                    continue
                canonical = canonicalize_recipe_extraction(
                    extract_recipe_candidates(parsed)
                )
                recipes.append(represent_canonical_recipe(canonical, resolver=resolver))
                found_titles[parsed.title] += 1
            except Exception as exc:
                failures.append(f"line_{line_number}:{type(exc).__name__}:{exc}")
    missing_titles = sorted(titles - set(found_titles))
    return recipes, {
        "expected_title_pairs": len(KNOWN_V1_FALSE_POSITIVES),
        "expected_titles": len(titles),
        "found_titles": dict(sorted(found_titles.items())),
        "missing_titles": missing_titles,
        "load_failures": failures,
    }


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    main()
