from __future__ import annotations

import unittest
from pathlib import Path

from pzt_levenshtein.distance import alignment_metrics, generate_switches
from pzt_core.graph_schema import load_fixture_case
from pzt_levenshtein.program import graph_to_program


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "pzt_graph_cases"


class PZTSweetSpotEvaluationTests(unittest.TestCase):
    def test_lightweight_alignment_matches_full_switch_script(self):
        for path in sorted(FIXTURE_DIR.glob("*.json")):
            case = load_fixture_case(path)
            source = graph_to_program(case.source_recipe.graph)
            target = graph_to_program(case.target_recipe.graph)
            cost, preserved = alignment_metrics(source, target)
            script = generate_switches(case.source_recipe.graph, case.target_recipe.graph)
            self.assertEqual(cost, script.total_cost, case.case_id)
            self.assertEqual(preserved, script.preserved_unit_count, case.case_id)

    def test_alignment_metrics_handles_insert_delete_and_identity(self):
        self.assertEqual(alignment_metrics(("a", "b"), ("a", "b")), (0, 2))
        self.assertEqual(alignment_metrics(("a",), ("a", "b")), (1, 1))
        self.assertEqual(alignment_metrics(("a", "b"), ("b",)), (1, 1))


if __name__ == "__main__":
    unittest.main()
