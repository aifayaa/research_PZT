from __future__ import annotations

import argparse
import importlib.metadata
import platform
from pathlib import Path

from .io import file_hash, read_json, write_json


def verify(first, second, corpus, output, second_retrieval):
    if second_retrieval not in ("independent", "validated-checkpoint"):
        raise ValueError("Declare how the second retrieval was executed")
    if output.exists():
        raise ValueError("Verification report already exists")
    names = sorted(p.name for p in first.iterdir() if p.is_file())
    if names != sorted(p.name for p in second.iterdir() if p.is_file()):
        raise ValueError("Baseline artifact sets differ")
    matches = {
        n: {"first": file_hash(first / n), "second": file_hash(second / n)}
        for n in names
    }
    report = read_json(first / "detailed_evaluation_report.json")
    root = Path(__file__).resolve().parents[1]
    source_hashes = {
        str(p.relative_to(root)): file_hash(p)
        for directory in (
            "pzt_core",
            "pzt_transfer_v2",
            "pzt_semantic",
            "pzt_exploratory",
            "pzt_detailed",
            "pzt_experiment",
        )
        for p in sorted((root / directory).glob("*.py"))
    }
    result = {
        "status": (
            "MATCH"
            if all(v["first"] == v["second"] for v in matches.values())
            else "MISMATCH"
        ),
        "method": (
            "independent full runs; no reused retrieval checkpoints"
            if second_retrieval == "independent"
            else "complete V5 rerun with validated abstract retrieval checkpoint"
        ),
        "independent_preprocessing": True,
        "independent_abstract_retrieval": second_retrieval == "independent",
        "detailed_script_replay_runs": 2,
        "retrieval_counts_scope": "one original full retrieval, not the sum of execution attempts",
        "artifacts": matches,
        "corpus": {
            "sha256": file_hash(corpus),
            "bytes": corpus.stat().st_size,
            "lines_scanned": report["sampling"]["input_lines_scanned"],
        },
        "baseline_contract": report["contract_version"],
        "baseline_scientific_origin": "d01b09374c715aa025def5695b647eca1158fafa",
        "verification_time_source_sha256": source_hashes,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "packages": {
                n: importlib.metadata.version(n)
                for n in (
                    "numpy",
                    "scipy",
                    "torch",
                    "sentence-transformers",
                    "transformers",
                    "huggingface-hub",
                    "scikit-learn",
                    "fastapi",
                    "pydantic",
                )
            },
        },
        "validation": report["validation"],
        "ranking": report["ranking"],
        "retrieval": report["retrieval"],
        "completeness": report["completeness"],
        "non_claims": [
            "Not human validation",
            "Two identical executions do not establish model validity",
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    write_json(output, result)
    if result["status"] != "MATCH" or report["validation"]["failed_gates"]:
        raise ValueError(
            "Baseline reproducibility/validation failed; see " + str(output)
        )
    print(result["status"], len(matches), "byte-identical artifacts", flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(
        description="Hash and compare V5 runs, explicitly declaring checkpoint reuse"
    )
    for name in ("first", "second", "corpus", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument(
        "--second-retrieval",
        choices=("independent", "validated-checkpoint"),
        required=True,
    )
    args = parser.parse_args()
    verify(args.first, args.second, args.corpus, args.output, args.second_retrieval)


if __name__ == "__main__":
    main()
