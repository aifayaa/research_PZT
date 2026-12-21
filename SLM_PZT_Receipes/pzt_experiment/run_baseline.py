"""Same V5 retrieval, partitioned by source across processes; no ranking shortcut.

Pass all run_detailed_evaluation flags after --workers. CPU workers run the
original retriever on disjoint source indices, and results are concatenated in
original source order. The serial default remains unchanged.
"""

from __future__ import annotations

import argparse
import multiprocessing
import sys
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor

from pzt_detailed import run_detailed_evaluation
from pzt_detailed.ranking import AbstractCandidateRetriever, RetrievalEvidence

_ranker = None


def _initialize(ranker):
    global _ranker
    _ranker = ranker


def _chunk(task):
    indices, top_k = task
    return AbstractCandidateRetriever(_ranker).retrieve(
        top_k=top_k, source_indices=indices
    )


class ParallelRetriever:
    workers = 3

    def __init__(self, ranker):
        self.ranker = ranker

    def retrieve(self, *, top_k=50, progress=None):
        count = len(self.ranker.recipes)
        tasks = [
            (list(range(start, min(start + 100, count))), top_k)
            for start in range(0, count, 100)
        ]
        rows, exact, duplicate = [], 0, 0
        with ProcessPoolExecutor(
            max_workers=self.workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_initialize,
            initargs=(self.ranker,),
        ) as executor:
            for chunk, evidence in executor.map(_chunk, tasks):
                rows.extend(chunk)
                exact += evidence.exact_pairs_evaluated
                duplicate += evidence.duplicate_pairs_skipped
                if progress:
                    progress(len(rows), count)
        return rows, RetrievalEvidence(
            count, top_k, sum(map(len, rows)), exact, duplicate
        )


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--workers", type=int, default=3)
    args, rest = parser.parse_known_args()
    if not 1 <= args.workers <= 8:
        parser.error("workers must be between 1 and 8")
    if "--output-dir" in rest:
        output = Path(rest[rest.index("--output-dir") + 1])
        if output.exists() and any(output.iterdir()):
            parser.error("Baseline output is not empty; choose a new run directory")
    ParallelRetriever.workers = args.workers
    run_detailed_evaluation.AbstractCandidateRetriever = ParallelRetriever
    sys.argv = [sys.argv[0], *rest]
    run_detailed_evaluation.main()


if __name__ == "__main__":
    main()
