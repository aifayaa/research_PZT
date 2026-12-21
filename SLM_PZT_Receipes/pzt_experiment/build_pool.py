"""Freeze 30 strong, 30 low retrieved, and 30 uniformly sampled control pairs."""

from __future__ import annotations

import argparse
import json
import random
import re
from pathlib import Path

from pzt_detailed.alignment import detailed_hash, generate_detailed_script
from pzt_detailed.ranking import _low_confidence
from pzt_detailed.rendering import render_chef_formulation
from pzt_detailed.replay import apply_detailed_script
from pzt_detailed.schema import AbstractNeighbor, DetailedCandidate, DetailedRecipe
from pzt_detailed.validation import validate_detailed_recipe

from .io import (
    canonical,
    digest,
    file_hash,
    instrument_hash,
    read_json,
    read_lines,
    write_json,
)
from .schema import ExperimentProtocol, PairModelEvidence, PairStimulus, RecipeStimulus


def title_key(title):
    return " ".join(re.findall(r"[a-z]+", title.casefold()))


def eligible(recipe):
    return (
        recipe.completeness == "SOURCE_COMPLETE"
        and _low_confidence(recipe) == 0
        and bool(recipe.title.strip())
        and bool(recipe.raw_ingredients)
        and bool(recipe.raw_instructions)
        and bool(recipe.ingredients)
        and bool(recipe.operations)
        and validate_detailed_recipe(recipe).passed
    )


def distinct(a, b):
    return (
        a.recipe_id != b.recipe_id
        and title_key(a.title) != title_key(b.title)
        and detailed_hash(a) != detailed_hash(b)
    )


def score(a, b, abstract):
    script = generate_detailed_script(a, b)
    denominator = max(
        1,
        len(a.ingredients) + len(a.operations),
        len(b.ingredients) + len(b.operations),
    )
    return DetailedCandidate(
        abstract.source_index,
        abstract.target_index,
        len(script.structural_switches),
        len(script.structural_switches) / denominator,
        script.preserved_ingredients + script.preserved_operations,
        _low_confidence(a) + _low_confidence(b),
        False,
        script,
        abstract,
        "",
    )


def balanced_lists(evidence, seed):
    rng = random.Random(seed)
    lists = [[] for _ in range(6)]
    for bucket in ("strong", "low", "random"):
        ids = sorted(p["pair_id"] for p in evidence if p["bucket"] == bucket)
        if len(ids) != 30:
            raise ValueError("Protocol requires exactly 30 pairs per bucket")
        rng.shuffle(ids)
        for index in range(6):
            lists[index].extend(ids[index * 5 : (index + 1) * 5])
    return lists


def build_pool(
    baseline: Path,
    output: Path,
    seed="pzt-human-2026-09-10",
    verification: Path | None = None,
):
    if output.exists():
        raise ValueError(
            "Pool output already exists; frozen pools are never overwritten"
        )
    report = read_json(baseline / "detailed_evaluation_report.json")
    if (
        not report["all_published_replays_exact"]
        or report["validation"]["failed_gates"]
    ):
        raise ValueError("Baseline replay/validation gate failed")
    for name, key in (
        ("detailed_recipes.jsonl", "detailed_recipes_sha256"),
        ("abstract_top50_neighbors.jsonl", "abstract_neighbors_sha256"),
    ):
        if file_hash(baseline / name) != report["artifacts"][key]:
            raise ValueError("Baseline artifact hash mismatch: " + name)
    recipes = [
        DetailedRecipe.from_dict(row)
        for row in read_lines(baseline / "detailed_recipes.jsonl")
    ]
    verified = read_json(verification) if verification else None
    if verified and (
        verified["status"] != "MATCH"
        or verified["artifacts"]["detailed_evaluation_report.json"]["first"]
        != file_hash(baseline / "detailed_evaluation_report.json")
    ):
        raise ValueError("Reproducibility report does not match this baseline")
    if len(recipes) >= 10000 and not verified:
        raise ValueError(
            "The full experiment pool requires --verification from two matching baseline runs"
        )
    # One representative per scientific recipe AND normalized title. This is a
    # pre-rating quality gate, not a judgement that a proposed transfer is good.
    valid, hashes, titles = set(), set(), set()
    for index in sorted(range(len(recipes)), key=lambda i: recipes[i].recipe_id):
        recipe = recipes[index]
        h, t = detailed_hash(recipe), title_key(recipe.title)
        if eligible(recipe) and h not in hashes and t not in titles:
            valid.add(index)
            hashes.add(h)
            titles.add(t)
    records = []
    for row in read_lines(baseline / "abstract_top50_neighbors.jsonl"):
        i = row["source_index"]
        if i not in valid:
            continue
        for value in row["neighbors"]:
            j = value["target_index"]
            if j not in valid or not distinct(recipes[i], recipes[j]):
                continue
            candidate = score(recipes[i], recipes[j], AbstractNeighbor(**value))
            if candidate.structural_switch_count == 0:
                continue  # parameter-only/identity excluded identically in all buckets
            records.append(
                (
                    candidate.ranking_key(recipes[j].recipe_id)
                    + (recipes[i].recipe_id,),
                    i,
                    j,
                    value,
                )
            )
        if i % 500 == 0:
            print(
                f"pool scoring {i}/{len(recipes)}; eligible pairs {len(records)}",
                flush=True,
            )
    records.sort()
    selected, seen = [], set()
    for bucket, sequence in (
        ("strong", enumerate(records)),
        ("low", reversed(list(enumerate(records)))),
    ):
        count = 0
        for rank, (_, i, j, abstract) in sequence:
            unordered = tuple(sorted((i, j)))
            if unordered in seen:
                continue
            selected.append((bucket, i, j, abstract, rank / max(1, len(records) - 1)))
            seen.add(unordered)
            count += 1
            if count == 30:
                break
        if count != 30:
            raise ValueError(
                f"Insufficient eligible {bucket} pairs: {count}/30; do not relax gates silently"
            )
    # Rejection sampling is uniform over ordered pairs of eligible sampled recipes,
    # conditional on the same pair gate and exclusion of already selected pairs.
    rng, valid_order = random.Random(seed), sorted(valid)
    attempts = 0
    while len(selected) < 90:
        attempts += 1
        if attempts > 100000:
            raise ValueError("Insufficient random control pairs")
        i, j = rng.sample(valid_order, 2)
        if tuple(sorted((i, j))) in seen or not distinct(recipes[i], recipes[j]):
            continue
        abstract = dict(
            source_index=i,
            target_index=j,
            switch_count=0,
            switch_ratio=0.0,
            ingredient_overlap=0.0,
            transformation_conservation=0.0,
            semantic_similarity=0.0,
        )
        candidate = score(recipes[i], recipes[j], AbstractNeighbor(**abstract))
        if candidate.structural_switch_count == 0:
            continue
        selected.append(("random", i, j, None, None))
        seen.add(tuple(sorted((i, j))))
    stimuli, evidence = [], []
    for bucket, i, j, abstract, percentile in selected:
        a, b = recipes[i], recipes[j]
        placeholder = AbstractNeighbor(i, j, 0, 0.0, 0.0, 0.0, 0.0)
        candidate = score(
            a, b, AbstractNeighbor(**abstract) if abstract else placeholder
        )
        if not apply_detailed_script(a, candidate.script).equivalent:
            raise ValueError("Selected pair replay failed")
        pair_id = digest([a.recipe_id, b.recipe_id])[:20]

        def stimulus(recipe):
            return RecipeStimulus(
                recipe_id=recipe.recipe_id,
                title=recipe.title,
                ingredients=list(recipe.raw_ingredients),
                instructions=list(recipe.raw_instructions),
            )

        stimuli.append(
            PairStimulus(
                pair_id=pair_id, source=stimulus(a), target=stimulus(b)
            ).model_dump()
        )
        # Random controls have no retrieval rank: never invent an abstract score.
        key = (
            list(candidate.ranking_key(b.recipe_id))
            if abstract
            else [
                candidate.structural_switch_count,
                candidate.structural_switch_ratio,
                -candidate.preserved_elements,
                0,
                None,
            ]
        )
        evidence.append(
            PairModelEvidence(
                pair_id=pair_id,
                bucket=bucket,
                structural_switch_count=candidate.structural_switch_count,
                structural_switch_ratio=candidate.structural_switch_ratio,
                parameter_change_count=len(candidate.script.parameter_changes),
                preserved_elements=candidate.preserved_elements,
                low_confidence_projections=0,
                replay_equivalent=True,
                v5_ranking_key=key,
                retrieved_rank_percentile=percentile,
                script=candidate.script.to_dict(),
                formulation=render_chef_formulation(a, b, candidate.script),
            ).model_dump()
        )
    protocol = ExperimentProtocol(
        seed=seed, lists=balanced_lists(evidence, seed)
    ).model_dump()
    output.mkdir(parents=True)
    for name, value in (
        ("stimuli.json", stimuli),
        ("evidence.private.json", evidence),
        ("protocol.json", protocol),
    ):
        write_json(output / name, value)
    manifest = dict(
        status="FROZEN_CANDIDATES_NOT_VALIDATED_TRANSFERS",
        protocol_hash=digest(protocol),
        instrument_sha256=instrument_hash(),
        baseline_reproducible=bool(verified),
        verification_sha256=file_hash(verification) if verification else None,
        corpus_sha256=verified["corpus"]["sha256"] if verified else None,
        seed=seed,
        baseline_report_sha256=file_hash(baseline / "detailed_evaluation_report.json"),
        sampled_recipes=len(recipes),
        eligible_recipes=len(valid),
        eligible_retrieved_pairs=len(records),
        counts={b: 30 for b in ("strong", "low", "random")},
        random_population="eligible deduplicated recipes in frozen corpus sample, not all 2.1m recipes",
        artifacts={
            n: file_hash(output / n)
            for n in ("stimuli.json", "evidence.private.json", "protocol.json")
        },
        non_claims=[
            "Human validity untested",
            "Not minimum graph edit distance",
            "Not a cooking safety recommendation",
            "External corpus redistribution clearance pending",
        ],
    )
    write_json(output / "manifest.json", manifest)
    print(json.dumps(manifest, indent=2))
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", default="pzt-human-2026-09-10")
    parser.add_argument("--verification", type=Path)
    args = parser.parse_args()
    build_pool(args.baseline, args.output, args.seed, args.verification)


if __name__ == "__main__":
    main()
