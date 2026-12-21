"""Translate a selected pool once; cache provider output, preserve originals and line order.

Operator-only utility, never called from a participant request. AWS charges may apply.
No human review is claimed. Numeric discrepancies stop delivery for inspection.
"""
import argparse
import concurrent.futures
import json
import re
from pathlib import Path

import boto3
from botocore.config import Config
from pzt_experiment.io import digest, read_json, write_json


def numbers(text):
    return re.findall(r"\d+(?:[.,]\d+)?", text.replace(",", "."))


def expand_units(text):
    # Expand unambiguous US recipe abbreviations; do not convert quantities.
    for pattern, replacement in ((r"\bc\.", "cups"), (r"\btsp\.", "teaspoons"), (r"\bTbsp\.|\btbsp\.", "tablespoons"), (r"\bqt\.", "US quarts"), (r"\bpt\.", "US pints"), (r"\boleo\b", "margarine")):
        text = re.sub(pattern, replacement, text)
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--overrides", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output exists; use a new translation version")
    recipes = {r["recipe_id"]: r for p in read_json(args.pool / "stimuli.json") for r in (p["source"], p["target"])}
    lines = sorted({s for r in recipes.values() for s in [r["title"], *r["ingredients"], *r["instructions"]]})
    cache = read_json(args.cache) if args.cache.exists() else {}
    client = boto3.client("translate", region_name="eu-west-3", config=Config(retries={"mode": "standard", "max_attempts": 5}))

    def translate(line):
        if len(line.encode()) > 10000:
            raise ValueError("Source line exceeds provider limit")
        result = client.translate_text(Text=expand_units(line), SourceLanguageCode="en", TargetLanguageCode="fr")
        text = result["TranslatedText"]
        if not text.strip():
            raise ValueError("Empty provider translation")
        return line, text

    args.cache.parent.mkdir(parents=True, exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        for i, (line, text) in enumerate(executor.map(translate, [s for s in lines if s not in cache]), 1):
            cache[line] = text
            if i % 25 == 0:
                write_json(args.cache, cache)
                print("Translated", len(cache), "/", len(lines), flush=True)
    write_json(args.cache, cache)
    overrides = {}
    if args.overrides:
        overrides = read_json(args.overrides)
        if set(overrides) - set(lines):
            raise ValueError("Override refers to an unknown source line")
        cache.update(overrides)
    mismatches = [{"source": s, "translation": cache[s]} for s in lines if numbers(s) != numbers(cache[s])]
    translations = {}
    for identity, recipe in recipes.items():
        translations[identity] = dict(title=cache[recipe["title"]], ingredients=[cache[s] for s in recipe["ingredients"]], instructions=[cache[s] for s in recipe["instructions"]], reviewed_by="", translated_by="Amazon Translate en→fr (eu-west-3), 2026-09-13; corrections techniques Codex (IA); relecture humaine en attente", source_sha256=digest(recipe))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    pack = dict(schema_version="chart-translations/1.0", language="fr", originals=recipes, translations=translations, numeric_discrepancies=mismatches, human_reviewed=False, corrected_lines=len(overrides), source_preprocessing="US recipe abbreviations expanded, no quantity/unit conversion", non_claims=["No human or scientific validation of translation equivalence", "Malformed source quantities and incomplete source lines preserved, not silently repaired"])
    args.output.write_text(json.dumps(pack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print({"recipes": len(recipes), "unique_lines": len(lines), "numeric_discrepancies": len(mismatches)})
    if mismatches:
        raise SystemExit("Inspect numeric discrepancies before deployment")


if __name__ == "__main__":
    main()
