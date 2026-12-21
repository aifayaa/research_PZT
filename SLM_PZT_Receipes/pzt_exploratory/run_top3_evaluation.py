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
from pzt_semantic.backend import LocalEmbeddingBackend
from pzt_semantic.pipeline import sample_canonical_recipes
from pzt_semantic.recipe_index import RecipeSemanticIndex
from pzt_transfer_v2.run_corpus_evaluation import KNOWN_V1_FALSE_POSITIVES
from pzt_transfer_v2.switches import scientific_hash

from .pipeline import build_exploratory_registry
from .projector import PermissiveSemanticProjector
from .ranking import ExhaustiveTopKRanker, _fast_switch_count, _score_candidate
from .representation import represent_exploratory_recipe
from .schema import CONTRACT_VERSION, RankedCandidate


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run permissive PZT V4 and exhaustive top-3 switch ranking."
    )
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--sample-size", type=int, default=10000)
    parser.add_argument("--candidate-factor", type=int, default=2)
    parser.add_argument("--seed", default="pzt-exploratory-v4")
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--ingredient-weight", type=float, default=0.65)
    parser.add_argument("--progress-every", type=int, default=100)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    canonical, sampling = sample_canonical_recipes(
        args.input,
        sample_size=args.sample_size,
        candidate_factor=args.candidate_factor,
        seed=args.seed,
    )
    hard_negative_canonical, hard_negative_load_audit = _load_hard_negative_canonical(
        args.input
    )
    backend = LocalEmbeddingBackend()
    projector = PermissiveSemanticProjector(backend=backend)
    registry, decisions, registry_audit = build_exploratory_registry(
        [*canonical, *hard_negative_canonical],
        projector=projector,
        version=f"exploratory-registry-{args.seed}-{args.sample_size}",
    )
    registry_path = args.output_dir / "projection_registry_v4.json"
    registry.write(registry_path)
    projection_path = args.output_dir / "projection_decisions_v4.jsonl"
    with projection_path.open("w", encoding="utf-8") as handle:
        for key in sorted(decisions):
            handle.write(
                json.dumps(decisions[key].to_dict(), ensure_ascii=False, sort_keys=True)
                + "\n"
            )

    recipes = [
        represent_exploratory_recipe(
            item,
            registry=registry,
            decisions=decisions,
            low_confidence_score=projector.policy.low_confidence_score,
        )
        for item in canonical
    ]
    hard_negative_recipes = [
        represent_exploratory_recipe(
            item,
            registry=registry,
            decisions=decisions,
            low_confidence_score=projector.policy.low_confidence_score,
        )
        for item in hard_negative_canonical
    ]
    recipes_path = args.output_dir / "exploratory_recipes.jsonl"
    with recipes_path.open("w", encoding="utf-8") as handle:
        for recipe in recipes:
            handle.write(json.dumps(recipe.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")

    index = RecipeSemanticIndex(
        [item.scientific for item in recipes],
        backend=backend,
        ingredient_weight=args.ingredient_weight,
        concept_labels=registry.concept_labels(),
    )
    index_evidence = index.write(args.output_dir)
    ranker = ExhaustiveTopKRanker(
        recipes,
        ingredient_vectors=index.ingredient_vectors,
        transformation_vectors=index.transformation_vectors,
        ingredient_weight=args.ingredient_weight,
    )

    def progress(done: int, total: int) -> None:
        if args.progress_every and (done % args.progress_every == 0 or done == total):
            print(f"ranked {done}/{total} recipes", flush=True)

    rankings, ranking_evidence = ranker.rank(top_k=args.top_k, progress=progress)
    top3_path = args.output_dir / "top3_by_recipe.jsonl"
    with top3_path.open("w", encoding="utf-8") as handle:
        for source_index, candidates in enumerate(rankings):
            source = recipes[source_index]
            payload = {
                "source": {"recipe_id": source.recipe_id, "title": source.title},
                "neighbors": [
                    _candidate_payload(candidate, recipes) for candidate in candidates
                ],
            }
            handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")

    duplicate_groups = ranker.duplicate_groups()
    duplicate_path = args.output_dir / "duplicate_groups.jsonl"
    with duplicate_path.open("w", encoding="utf-8") as handle:
        for group in duplicate_groups:
            handle.write(
                json.dumps(
                    [
                        {"recipe_id": recipes[index].recipe_id, "title": recipes[index].title}
                        for index in group
                    ],
                    ensure_ascii=False,
                    sort_keys=True,
                )
                + "\n"
            )

    unique = _top_unique(rankings, recipes, limit=30)
    review_path = args.output_dir / "top30_unique_review.md"
    review_path.write_text(_render_review(unique, recipes), encoding="utf-8")
    hard_negative_diagnostics = _hard_negative_diagnostics(
        hard_negative_recipes, recipes
    )
    hard_negative_path = args.output_dir / "hard_negative_diagnostics.json"
    hard_negative_path.write_text(
        json.dumps(
            {
                "load_audit": hard_negative_load_audit,
                "pairs": hard_negative_diagnostics,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    switch_histogram = Counter(
        candidate.switch_count for candidates in rankings for candidate in candidates
    )
    low_confidence_traces = sum(
        trace.low_confidence
        for recipe in recipes
        for trace in (*recipe.ingredient_traces, *recipe.operation_traces)
    )
    report = {
        "contract_version": CONTRACT_VERSION,
        "mode": "exploratory_non_blocking",
        "sampling": sampling,
        "registry": registry_audit,
        "index": index_evidence,
        "ranking": asdict(ranking_evidence),
        "top_k": args.top_k,
        "duplicate_groups": len(duplicate_groups),
        "recipes_in_duplicate_groups": sum(len(group) for group in duplicate_groups),
        "ranked_candidates": sum(len(items) for items in rankings),
        "switch_count_histogram": dict(sorted(switch_histogram.items())),
        "all_ranked_replays_exact": all(
            candidate.replay_equivalent
            for candidates in rankings
            for candidate in candidates
        ),
        "low_confidence_projection_traces": low_confidence_traces,
        "hard_negative_diagnostics": hard_negative_diagnostics,
        "artifacts": {
            "registry_sha256": _hash(registry_path),
            "projections_sha256": _hash(projection_path),
            "recipes_sha256": _hash(recipes_path),
            "top3_sha256": _hash(top3_path),
            "duplicates_sha256": _hash(duplicate_path),
            "review_sha256": _hash(review_path),
            "hard_negatives_sha256": _hash(hard_negative_path),
        },
    }
    report_path = args.output_dir / "exploratory_report.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


def _candidate_payload(candidate: RankedCandidate, recipes) -> dict:
    target = recipes[candidate.target_index]
    return {
        "status": "NEIGHBOR_CANDIDATE",
        "target": {"recipe_id": target.recipe_id, "title": target.title},
        "switch_count": candidate.switch_count,
        "switch_ratio": candidate.switch_ratio,
        "ingredient_overlap": candidate.ingredient_overlap,
        "transformation_conservation": candidate.transformation_conservation,
        "semantic_similarity": candidate.semantic_similarity,
        "replay_equivalent": candidate.replay_equivalent,
        "source_low_confidence_projections": candidate.source_low_confidence_projections,
        "target_low_confidence_projections": candidate.target_low_confidence_projections,
        "script": asdict(candidate.script),
    }


def _top_unique(rankings, recipes, *, limit: int) -> list[RankedCandidate]:
    candidates = [item for row in rankings for item in row]
    candidates.sort(
        key=lambda item: (
            *item.ranking_key(recipes[item.target_index].recipe_id),
            recipes[item.source_index].recipe_id,
        )
    )
    selected = []
    seen = set()
    for candidate in candidates:
        pair = tuple(sorted((candidate.source_index, candidate.target_index)))
        if pair in seen:
            continue
        seen.add(pair)
        selected.append(candidate)
        if len(selected) == limit:
            break
    return selected


def _render_review(candidates, recipes) -> str:
    lines = [
        "# PZT V4 exploratory top 30",
        "",
        "These are non-blocking neighbor candidates, not validated scientific transfers.",
        "",
    ]
    for rank, candidate in enumerate(candidates, start=1):
        source = recipes[candidate.source_index]
        target = recipes[candidate.target_index]
        lines.extend(
            [
                f"## {rank}. {source.title} -> {target.title}",
                "",
                f"- Switches: {candidate.switch_count}",
                f"- Switch ratio: {candidate.switch_ratio:.3f}",
                f"- Ingredient overlap: {candidate.ingredient_overlap:.3f}",
                f"- Transformation conservation: {candidate.transformation_conservation:.3f}",
                f"- Semantic similarity: {candidate.semantic_similarity:.3f}",
                f"- Low-confidence projections: {candidate.source_low_confidence_projections} + {candidate.target_low_confidence_projections}",
                f"- Source ingredients: {', '.join(source.scientific.ingredients)}",
                f"- Target ingredients: {', '.join(target.scientific.ingredients)}",
                "- Switch script:",
                "",
                "```json",
                json.dumps([asdict(item) for item in candidate.script.switches], ensure_ascii=False, indent=2),
                "```",
                "",
            ]
        )
    return "\n".join(lines) + "\n"


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_hard_negative_canonical(path: Path):
    titles = {title for pair in KNOWN_V1_FALSE_POSITIVES for title in pair}
    recipes = []
    failures = []
    counts: Counter[str] = Counter()
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not any(title in line for title in titles):
                continue
            try:
                parsed = parse_recipe_object(json.loads(line), source_line_number=line_number)
                if parsed.title not in titles:
                    continue
                recipes.append(
                    canonicalize_recipe_extraction(extract_recipe_candidates(parsed))
                )
                counts[parsed.title] += 1
            except Exception as exc:
                failures.append(f"line_{line_number}:{type(exc).__name__}:{exc}")
    return recipes, {
        "expected_titles": len(titles),
        "found_titles": dict(sorted(counts.items())),
        "missing_titles": sorted(titles - set(counts)),
        "failures": failures,
    }


def _hard_negative_diagnostics(hard_negative_recipes, corpus_recipes) -> dict:
    by_title = {}
    variant_counts: Counter[str] = Counter()
    for recipe in hard_negative_recipes:
        variant_counts[recipe.title] += 1
        current = by_title.get(recipe.title)
        if current is None or recipe.recipe_id < current.recipe_id:
            by_title[recipe.title] = recipe
    diagnostics = {}
    corpus_hash_list = [scientific_hash(item.scientific) for item in corpus_recipes]
    corpus_hashes = set(corpus_hash_list)
    for source_title, target_title in sorted(KNOWN_V1_FALSE_POSITIVES):
        source = by_title[source_title]
        target = by_title[target_title]
        target_switches = _fast_switch_count(source.scientific, target.scientific)
        denominator = max(
            1,
            len(source.scientific.ingredients) + len(source.scientific.transformations),
            len(target.scientific.ingredients) + len(target.scientific.transformations),
        )
        target_key = (target_switches, target_switches / denominator)
        better = 0
        equal = 0
        source_hash = scientific_hash(source.scientific)
        for candidate, candidate_hash in zip(corpus_recipes, corpus_hash_list):
            if candidate_hash == source_hash:
                continue
            count = _fast_switch_count(source.scientific, candidate.scientific)
            candidate_denominator = max(
                1,
                len(source.scientific.ingredients)
                + len(source.scientific.transformations),
                len(candidate.scientific.ingredients)
                + len(candidate.scientific.transformations),
            )
            key = (count, count / candidate_denominator)
            better += key < target_key
            equal += key == target_key
        scored = _score_candidate(
            source,
            target,
            source_index=0,
            target_index=0,
            semantic_similarity=0.0,
            source_hash=source_hash,
            target_hash=scientific_hash(target.scientific),
        )
        diagnostics[f"{source_title} -> {target_title}"] = {
            "source_variants": variant_counts[source_title],
            "target_variants": variant_counts[target_title],
            "representative_source_id": source.recipe_id,
            "representative_target_id": target.recipe_id,
            "switch_count": scored.switch_count,
            "switch_ratio": scored.switch_ratio,
            "ingredient_overlap": scored.ingredient_overlap,
            "transformation_conservation": scored.transformation_conservation,
            "replay_equivalent": scored.replay_equivalent,
            "primary_rank_lower_bound_in_sample": better + 1,
            "sample_candidates_with_equal_primary_key": equal,
            "target_representation_present_in_sample": scientific_hash(target.scientific)
            in corpus_hashes,
        }
    return diagnostics


if __name__ == "__main__":
    main()
