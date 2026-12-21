from __future__ import annotations

import unittest
from pathlib import Path

from pzt_transfer_v2.run_corpus_evaluation import sample_representations


CORPUS = Path(__file__).parent / "fixtures" / "synthetic_recipes.ndjson"


class PZTTransferV2CorpusRunnerTests(unittest.TestCase):
    def test_sampling_is_deterministic(self):
        first, first_audit = sample_representations(
            CORPUS, sample_size=10, candidate_factor=2, seed="test-seed"
        )
        second, second_audit = sample_representations(
            CORPUS, sample_size=10, candidate_factor=2, seed="test-seed"
        )
        self.assertEqual(first, second)
        self.assertEqual(first_audit, second_audit)
        self.assertEqual(len(first), 10)


if __name__ == "__main__":
    unittest.main()
