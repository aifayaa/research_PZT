"""Independently check each frozen stimulus against its source and replay script."""

import argparse
from collections import Counter
from pathlib import Path

from pzt_detailed.alignment import detailed_hash
from pzt_detailed.rendering import render_chef_formulation
from pzt_detailed.replay import apply_detailed_script
from pzt_detailed.schema import DetailedRecipe, DetailedSwitch, DetailedTransferScript

from .build_pool import distinct, eligible
from .configuration import Draft
from .io import digest, file_hash, read_json, read_lines, write_json
from .server import load_pool


def validate(pool, baseline):
    manifest, protocol, stimuli, evidence = load_pool(pool)
    originals = (
        {p["pair_id"]: p for p in read_json(pool / "originals.private.json")}
        if "originals.private.json" in manifest["artifacts"]
        else stimuli
    )
    draft = (
        read_json(pool / "experience.json")
        if "experience.json" in manifest["artifacts"]
        else None
    )
    if draft:
        Draft.model_validate(draft)
    if (
        file_hash(baseline / "detailed_evaluation_report.json")
        != manifest["baseline_report_sha256"]
    ):
        raise ValueError("Wrong baseline")
    recipes = {
        r.recipe_id: r
        for r in (
            DetailedRecipe.from_dict(v)
            for v in read_lines(baseline / "detailed_recipes.jsonl")
        )
    }
    seen = set()
    usage = Counter()
    summary = {}
    for pair_id, pair in stimuli.items():
        a, b = (recipes[pair[role]["recipe_id"]] for role in ("source", "target"))
        if not eligible(a) or not eligible(b) or not distinct(a, b):
            raise ValueError("Pair eligibility violated: " + pair_id)
        if pair_id != digest([a.recipe_id, b.recipe_id])[:20]:
            raise ValueError("Directed pair identity mismatch")
        unordered = tuple(sorted((a.recipe_id, b.recipe_id)))
        if unordered in seen:
            raise ValueError("Repeated unordered pair")
        seen.add(unordered)
        usage.update(unordered)
        for role, recipe in (("source", a), ("target", b)):
            if originals[pair_id][role] != dict(
                recipe_id=recipe.recipe_id,
                title=recipe.title,
                ingredients=list(recipe.raw_ingredients),
                instructions=list(recipe.raw_instructions),
            ):
                raise ValueError("Stimulus differs from raw baseline provenance")
            expected = originals[pair_id][role]
            if protocol.get("recipe_language") == "fr":
                translation = draft["translations"][recipe.recipe_id]
                if translation.get("source_sha256") and translation["source_sha256"] != digest(expected):
                    raise ValueError("Translation source fingerprint mismatch")
                if len(translation["ingredients"]) != len(expected["ingredients"]) or len(translation["instructions"]) != len(expected["instructions"]):
                    raise ValueError("Translation line count mismatch")
                expected = dict(
                    recipe_id=recipe.recipe_id,
                    **{
                        k: translation[k]
                        for k in ("title", "ingredients", "instructions")
                    }
                )
            if pair[role] != expected:
                raise ValueError(
                    "Presented stimulus differs from frozen language declaration"
                )
        e = evidence[pair_id]
        value = e["script"]
        script = DetailedTransferScript(
            **{
                **value,
                "structural_switches": tuple(
                    DetailedSwitch(**s) for s in value["structural_switches"]
                ),
                "parameter_changes": tuple(
                    DetailedSwitch(**s) for s in value["parameter_changes"]
                ),
            }
        )
        if (
            script.source_hash != detailed_hash(a)
            or script.target_hash != detailed_hash(b)
            or not apply_detailed_script(a, script).equivalent
        ):
            raise ValueError("Script does not reconstruct intended B from A")
        count = len(script.structural_switches)
        ratio = count / max(
            1,
            len(a.ingredients) + len(a.operations),
            len(b.ingredients) + len(b.operations),
        )
        if (
            count == 0
            or count != e["structural_switch_count"]
            or ratio != e["structural_switch_ratio"]
            or len(script.parameter_changes) != e["parameter_change_count"]
        ):
            raise ValueError("Stored model counts/cost differ from script")
        if not e["replay_equivalent"] or e["low_confidence_projections"] != 0:
            raise ValueError("Invalid evidence flag")
        if e["formulation"] != render_chef_formulation(a, b, script):
            raise ValueError("Explanation differs from deterministic script rendering")
    for bucket in ("strong", "low", "random"):
        rows = [e for e in evidence.values() if e["bucket"] == bucket]
        summary[bucket] = dict(
            pairs=len(rows),
            switch_count_min=min(e["structural_switch_count"] for e in rows),
            switch_count_max=max(e["structural_switch_count"] for e in rows),
            switch_ratio_min=min(e["structural_switch_ratio"] for e in rows),
            switch_ratio_max=max(e["structural_switch_ratio"] for e in rows),
        )
    return dict(
        status="PASS",
        pairs_checked=len(stimuli),
        exact_replays=len(stimuli),
        lists=len(protocol["lists"]),
        trials_per_participant=len(protocol["lists"][0]) * len(protocol["phases"]),
        manifest_sha256=file_hash(pool / "manifest.json"),
        groups=summary,
        unique_recipes=len(usage),
        max_pairs_sharing_one_recipe=max(usage.values()),
        non_claims=[
            "Not human validation",
            "Completeness heuristic can miss truncated source recipes",
            "Pairs can share recipes; pair bootstrap does not fully model recipe-level dependence",
        ],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("pool", "baseline", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Validation output exists; use a new report path")
    result = validate(args.pool, args.baseline)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_json(args.output, result)
    print(result)


if __name__ == "__main__":
    main()
