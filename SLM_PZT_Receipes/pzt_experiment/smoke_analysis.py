"""Synthetic software test of the R runtime. Never a human study or data source."""

import argparse
from pathlib import Path

import numpy as np

from .analyze import run_ordinal
from .io import write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output directory")
    args.output.mkdir(parents=True)
    rng = np.random.default_rng(314159)
    rows = []
    evidence = {
        f"SYNTHETIC-PAIR-{i}": dict(bucket=("strong", "low", "random")[i // 30])
        for i in range(90)
    }
    pair_effect = rng.normal(0, 0.4, 90)
    for person in range(36):
        person_effect = rng.normal(0, 0.5)
        for pair in range(person % 6, 90, 6):
            eta = (
                (1.2 if pair < 30 else 0 if pair < 60 else -0.3)
                + person_effect
                + pair_effect[pair]
            )
            latent = eta + rng.logistic()
            rating = int(np.searchsorted([-2, -1, 0, 1, 2], latent) + 1)
            rows.append(
                dict(
                    participant_id=f"SYNTHETIC-PERSON-{person}",
                    pair_id=f"SYNTHETIC-PAIR-{pair}",
                    rating=rating,
                )
            )
    result = run_ordinal(rows, evidence, args.output)
    result["provenance"] = "SYNTHETIC_RUNTIME_CHECK_NOT_HUMAN_EVIDENCE"
    result["seed"] = 314159
    write_json(args.output / "synthetic-runtime-report.json", result)
    print(result)
    if result["status"] != "FIT_COMPLETED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
