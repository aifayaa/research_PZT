from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from pzt_exploratory.pipeline import build_exploratory_registry
from pzt_exploratory.projector import PermissiveSemanticProjector
from pzt_exploratory.ranking import ExhaustiveTopKRanker
from pzt_exploratory.representation import represent_exploratory_recipe
from pzt_semantic.backend import LocalEmbeddingBackend
from pzt_semantic.pipeline import sample_canonical_recipes
from pzt_semantic.recipe_index import RecipeSemanticIndex

from .ranking import (
    AbstractCandidateRetriever,
    RetrievalEvidence,
    rerank_detailed,
)
from .representation import build_detailed_recipe
from .schema import AbstractNeighbor, CONTRACT_VERSION, DetailedCandidate
from .validation import (
    validate_abstract_rows,
    validate_detailed_candidate,
    validate_detailed_recipe,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run PZT V5 detailed switch reranking and automated audit."
    )
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--sample-size", type=int, default=10000)
    parser.add_argument("--candidate-factor", type=int, default=2)
    parser.add_argument("--seed", default="pzt-exploratory-v4")
    parser.add_argument("--abstract-candidate-k", type=int, default=50)
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--audit-size", type=int, default=100)
    parser.add_argument("--review-size", type=int, default=20)
    parser.add_argument("--ingredient-weight", type=float, default=0.65)
    parser.add_argument("--progress-every", type=int, default=100)
    parser.add_argument(
        "--resume-abstract-checkpoint",
        type=Path,
        help="Validated V5 abstract checkpoint metadata to reuse.",
    )
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    canonical, sampling = sample_canonical_recipes(
        args.input,
        sample_size=args.sample_size,
        candidate_factor=args.candidate_factor,
        seed=args.seed,
    )
    backend = LocalEmbeddingBackend()
    projector = PermissiveSemanticProjector(backend=backend)
    registry, decisions, registry_audit = build_exploratory_registry(
        canonical,
        projector=projector,
        version=f"detailed-registry-{args.seed}-{args.sample_size}",
    )
    registry_path = args.output_dir / "projection_registry_v5.json"
    registry.write(registry_path)
    decisions_path = args.output_dir / "projection_decisions_v5.jsonl"
    with decisions_path.open("w", encoding="utf-8") as handle:
        for key in sorted(decisions):
            handle.write(
                json.dumps(
                    decisions[key].to_dict(),
                    ensure_ascii=False,
                    sort_keys=True,
                )
                + "\n"
            )

    exploratory = [
        represent_exploratory_recipe(
            item,
            registry=registry,
            decisions=decisions,
            low_confidence_score=projector.policy.low_confidence_score,
        )
        for item in canonical
    ]
    detailed = [
        build_detailed_recipe(item, projected)
        for item, projected in zip(canonical, exploratory)
    ]
    recipe_validations = [
        validate_detailed_recipe(recipe) for recipe in detailed
    ]
    _require_valid("detailed recipe provenance", recipe_validations)
    detailed_path = args.output_dir / "detailed_recipes.jsonl"
    with detailed_path.open("w", encoding="utf-8") as handle:
        for recipe in detailed:
            handle.write(
                json.dumps(
                    recipe.to_dict(), ensure_ascii=False, sort_keys=True
                )
                + "\n"
            )

    index = RecipeSemanticIndex(
        [item.scientific for item in exploratory],
        backend=backend,
        ingredient_weight=args.ingredient_weight,
        concept_labels=registry.concept_labels(),
    )
    index_evidence = index.write(args.output_dir)
    base_ranker = ExhaustiveTopKRanker(
        exploratory,
        ingredient_vectors=index.ingredient_vectors,
        transformation_vectors=index.transformation_vectors,
        ingredient_weight=args.ingredient_weight,
    )

    def abstract_progress(done: int, total: int) -> None:
        if args.progress_every and (done % args.progress_every == 0 or done == total):
            print(f"abstract {done}/{total}", flush=True)

    exploratory_hash = _ordered_hash(base_ranker._hashes)
    if args.resume_abstract_checkpoint:
        abstract_rows, retrieval_evidence = _load_abstract_checkpoint(
            args.resume_abstract_checkpoint,
            seed=args.seed,
            sample_size=args.sample_size,
            abstract_candidate_k=args.abstract_candidate_k,
            exploratory_hash=exploratory_hash,
        )
    else:
        abstract_rows, retrieval_evidence = AbstractCandidateRetriever(
            base_ranker
        ).retrieve(
            top_k=args.abstract_candidate_k,
            progress=abstract_progress,
        )
    abstract_validation = validate_abstract_rows(
        abstract_rows,
        exploratory,
        requested_top_k=args.abstract_candidate_k,
    )
    _require_valid("abstract candidate retrieval", [abstract_validation])
    abstract_checkpoint_path = (
        args.output_dir / "abstract_top50_checkpoint.json"
    )
    abstract_neighbors_path = (
        args.output_dir / "abstract_top50_neighbors.jsonl"
    )
    _write_abstract_checkpoint(
        abstract_rows,
        retrieval_evidence,
        metadata_path=abstract_checkpoint_path,
        neighbors_path=abstract_neighbors_path,
        seed=args.seed,
        sample_size=args.sample_size,
        abstract_candidate_k=args.abstract_candidate_k,
        exploratory_hash=exploratory_hash,
    )

    def detailed_progress(done: int, total: int) -> None:
        if args.progress_every and (done % args.progress_every == 0 or done == total):
            print(f"detailed {done}/{total}", flush=True)

    rankings, ranking_evidence = rerank_detailed(
        detailed,
        abstract_rows,
        top_k=args.top_k,
        progress=detailed_progress,
    )
    candidate_validations = {
        (candidate.source_index, candidate.target_index):
        validate_detailed_candidate(
            candidate,
            detailed[candidate.source_index],
            detailed[candidate.target_index],
        )
        for row in rankings
        for candidate in row
    }
    _require_valid(
        "detailed candidate replay and rendering",
        candidate_validations.values(),
    )
    top3_path = args.output_dir / "detailed_top3_by_recipe.jsonl"
    with top3_path.open("w", encoding="utf-8") as handle:
        for source_index, candidates in enumerate(rankings):
            payload = {
                "source": {
                    "recipe_id": detailed[source_index].recipe_id,
                    "title": detailed[source_index].title,
                    "completeness": detailed[source_index].completeness,
                },
                "neighbors": [
                    _candidate_payload(item, detailed) for item in candidates
                ],
            }
            handle.write(
                json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n"
            )

    audit_candidates = _select_audit(
        rankings, detailed, size=args.audit_size
    )
    audit_path = args.output_dir / "detailed_audit_100.jsonl"
    with audit_path.open("w", encoding="utf-8") as handle:
        for bucket, candidate in audit_candidates:
            payload = _candidate_payload(candidate, detailed)
            payload["audit_bucket"] = bucket
            payload["source"] = {
                "recipe_id": detailed[candidate.source_index].recipe_id,
                "title": detailed[candidate.source_index].title,
                "completeness": detailed[candidate.source_index].completeness,
            }
            payload["automated_validation"] = candidate_validations[
                (candidate.source_index, candidate.target_index)
            ].to_dict()
            handle.write(
                json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n"
            )

    review_candidates = _select_review(
        rankings, detailed, size=args.review_size
    )
    review_path = args.output_dir / "top20_chef_review.md"
    review_path.write_text(
        _render_review(review_candidates, detailed), encoding="utf-8"
    )

    completeness = Counter(item.completeness for item in detailed)
    switch_histogram = Counter(
        candidate.structural_switch_count
        for row in rankings
        for candidate in row
    )
    report = {
        "contract_version": CONTRACT_VERSION,
        "status": "DETAILED_NEIGHBOR_CANDIDATE",
        "sampling": sampling,
        "registry": registry_audit,
        "index": index_evidence,
        "retrieval": asdict(retrieval_evidence),
        "ranking": asdict(ranking_evidence),
        "abstract_candidate_k": args.abstract_candidate_k,
        "top_k": args.top_k,
        "audit_size": len(audit_candidates),
        "review_size": len(review_candidates),
        "completeness": dict(sorted(completeness.items())),
        "switch_count_histogram": dict(sorted(switch_histogram.items())),
        "all_published_replays_exact": ranking_evidence.all_replays_exact,
        "validation": {
            "detailed_recipes_checked": len(recipe_validations),
            "detailed_recipes_passed": sum(
                item.passed for item in recipe_validations
            ),
            "abstract_retrieval": abstract_validation.to_dict(),
            "published_candidates_checked": len(candidate_validations),
            "published_candidates_passed": sum(
                item.passed for item in candidate_validations.values()
            ),
            "failed_gates": 0,
        },
        "artifacts": {
            "registry_sha256": _hash(registry_path),
            "decisions_sha256": _hash(decisions_path),
            "detailed_recipes_sha256": _hash(detailed_path),
            "top3_sha256": _hash(top3_path),
            "audit_sha256": _hash(audit_path),
            "review_sha256": _hash(review_path),
            "abstract_checkpoint_sha256": _hash(
                abstract_checkpoint_path
            ),
            "abstract_neighbors_sha256": _hash(
                abstract_neighbors_path
            ),
        },
    }
    report_path = args.output_dir / "detailed_evaluation_report.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


def _candidate_payload(candidate: DetailedCandidate, recipes) -> dict:
    target = recipes[candidate.target_index]
    return {
        "status": candidate.status,
        "target": {
            "recipe_id": target.recipe_id,
            "title": target.title,
            "completeness": target.completeness,
        },
        "structural_switch_count": candidate.structural_switch_count,
        "structural_switch_ratio": candidate.structural_switch_ratio,
        "preserved_elements": candidate.preserved_elements,
        "low_confidence_projections": candidate.low_confidence_projections,
        "replay_equivalent": candidate.replay_equivalent,
        "abstract_neighbor": asdict(candidate.abstract_neighbor),
        "script": candidate.script.to_dict(),
        "formulation": candidate.formulation,
    }


def _all_unique(rankings, recipes, *, dedupe_titles: bool = False):
    candidates = [item for row in rankings for item in row]
    candidates.sort(
        key=lambda item: (
            *item.ranking_key(recipes[item.target_index].recipe_id),
            recipes[item.source_index].recipe_id,
        )
    )
    seen = set()
    seen_titles = set()
    for candidate in candidates:
        pair = tuple(sorted((candidate.source_index, candidate.target_index)))
        if pair in seen:
            continue
        title_pair = tuple(
            sorted(
                (
                    recipes[candidate.source_index].title.casefold(),
                    recipes[candidate.target_index].title.casefold(),
                )
            )
        )
        if dedupe_titles and title_pair in seen_titles:
            continue
        seen.add(pair)
        seen_titles.add(title_pair)
        yield candidate


def _select_audit(rankings, recipes, *, size: int):
    candidates = list(_all_unique(rankings, recipes))
    buckets = [
        (
            "strong",
            [
                item
                for item in candidates
                if item.low_confidence_projections == 0
                and recipes[item.source_index].completeness == "SOURCE_COMPLETE"
                and recipes[item.target_index].completeness == "SOURCE_COMPLETE"
            ],
            min(50, size),
        ),
        (
            "fragile",
            [item for item in candidates if item.low_confidence_projections > 0],
            min(25, max(0, size - 50)),
        ),
        (
            "incomplete_or_adversarial",
            [
                item
                for item in candidates
                if recipes[item.source_index].completeness == "SOURCE_INCOMPLETE"
                or recipes[item.target_index].completeness == "SOURCE_INCOMPLETE"
            ],
            min(25, max(0, size - 75)),
        ),
    ]
    return _fill_buckets(buckets, candidates, size)


def _select_review(rankings, recipes, *, size: int):
    candidates = list(
        _all_unique(rankings, recipes, dedupe_titles=True)
    )
    buckets = [
        (
            "strong",
            [
                item
                for item in candidates
                if item.low_confidence_projections == 0
                and recipes[item.source_index].completeness == "SOURCE_COMPLETE"
                and recipes[item.target_index].completeness == "SOURCE_COMPLETE"
            ],
            min(10, size),
        ),
        (
            "fragile",
            [item for item in candidates if item.low_confidence_projections > 0],
            min(5, max(0, size - 10)),
        ),
        (
            "incomplete_or_adversarial",
            [
                item
                for item in candidates
                if recipes[item.source_index].completeness == "SOURCE_INCOMPLETE"
                or recipes[item.target_index].completeness == "SOURCE_INCOMPLETE"
            ],
            min(5, max(0, size - 15)),
        ),
    ]
    return _fill_buckets(buckets, candidates, size)


def _fill_buckets(buckets, candidates, size: int):
    selected = []
    seen = set()
    for label, values, quota in buckets:
        for candidate in values:
            key = (candidate.source_index, candidate.target_index)
            if key in seen:
                continue
            selected.append((label, candidate))
            seen.add(key)
            if sum(item_label == label for item_label, _ in selected) == quota:
                break
    for candidate in candidates:
        if len(selected) >= size:
            break
        key = (candidate.source_index, candidate.target_index)
        if key in seen:
            continue
        selected.append(("fill", candidate))
        seen.add(key)
    return selected[:size]


def _render_review(candidates, recipes) -> str:
    lines = [
        "# PZT V5 — 20 detailed chef candidates",
        "",
        "Automated evidence only. These candidates are not validated culinary transfers.",
        "",
    ]
    for rank, (bucket, candidate) in enumerate(candidates, start=1):
        source = recipes[candidate.source_index]
        target = recipes[candidate.target_index]
        lines.extend(
            [
                f"## {rank}. {source.title} → {target.title}",
                "",
                f"- Audit bucket: `{bucket}`",
                f"- Structural switches: {candidate.structural_switch_count}",
                f"- Parameter changes: {len(candidate.script.parameter_changes)}",
                f"- Preserved elements: {candidate.preserved_elements}",
                f"- Projection uncertainty: {candidate.low_confidence_projections}",
                f"- Completeness: {source.completeness} → {target.completeness}",
                f"- Replay exact: `{str(candidate.replay_equivalent).lower()}`",
                "",
                candidate.formulation,
                "",
                "```json",
                json.dumps(
                    {
                        "structural_switches": [
                            item.to_dict()
                            for item in candidate.script.structural_switches
                        ],
                        "parameter_changes": [
                            item.to_dict()
                            for item in candidate.script.parameter_changes
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                ),
                "```",
                "",
            ]
        )
    return "\n".join(lines) + "\n"


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _ordered_hash(values) -> str:
    encoded = json.dumps(
        list(values), ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _write_abstract_checkpoint(
    rows,
    evidence: RetrievalEvidence,
    *,
    metadata_path: Path,
    neighbors_path: Path,
    seed: str,
    sample_size: int,
    abstract_candidate_k: int,
    exploratory_hash: str,
) -> None:
    with neighbors_path.open("w", encoding="utf-8") as handle:
        for source_index, row in enumerate(rows):
            handle.write(
                json.dumps(
                    {
                        "source_index": source_index,
                        "neighbors": [asdict(item) for item in row],
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
                + "\n"
            )
    metadata = {
        "contract_version": CONTRACT_VERSION,
        "seed": seed,
        "sample_size": sample_size,
        "abstract_candidate_k": abstract_candidate_k,
        "exploratory_hashes_sha256": exploratory_hash,
        "neighbors_file": neighbors_path.name,
        "neighbors_sha256": _hash(neighbors_path),
        "retrieval": asdict(evidence),
    }
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )


def _load_abstract_checkpoint(
    metadata_path: Path,
    *,
    seed: str,
    sample_size: int,
    abstract_candidate_k: int,
    exploratory_hash: str,
):
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    expected = {
        "contract_version": CONTRACT_VERSION,
        "seed": seed,
        "sample_size": sample_size,
        "abstract_candidate_k": abstract_candidate_k,
        "exploratory_hashes_sha256": exploratory_hash,
    }
    mismatches = [
        key
        for key, value in expected.items()
        if metadata.get(key) != value
    ]
    if mismatches:
        raise RuntimeError(
            "abstract checkpoint metadata mismatch: "
            + ",".join(mismatches)
        )
    neighbors_path = metadata_path.parent / metadata["neighbors_file"]
    if _hash(neighbors_path) != metadata.get("neighbors_sha256"):
        raise RuntimeError("abstract checkpoint neighbor hash mismatch")
    rows = []
    with neighbors_path.open("r", encoding="utf-8") as handle:
        for expected_source_index, line in enumerate(handle):
            payload = json.loads(line)
            if payload.get("source_index") != expected_source_index:
                raise RuntimeError(
                    "abstract checkpoint source index mismatch"
                )
            rows.append(
                [
                    AbstractNeighbor(**item)
                    for item in payload.get("neighbors", ())
                ]
            )
    return rows, RetrievalEvidence(**metadata["retrieval"])


def _require_valid(label: str, results) -> None:
    failures = [item for item in results if not item.passed]
    if not failures:
        return
    details = "; ".join(
        ",".join(item.violations) for item in failures[:5]
    )
    raise RuntimeError(f"{label} validation failed: {details}")


if __name__ == "__main__":
    main()
