from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pzt_semantic.backend import MODEL_REVISION
from pzt_semantic.calibration import CalibrationResult, select_zero_false_positive_policy
from pzt_semantic.projector import ProjectionPolicy, SemanticProjector
from pzt_semantic.registry import SemanticRegistry


class PZTSemanticProjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.projector = SemanticProjector()

    def test_high_confidence_flour_aliases_are_accepted(self):
        for surface in ("all-purpose flour", "plain flour"):
            decision = self.projector.project("ingredient", surface)
            self.assertEqual(decision.status, "AUTO_ACCEPTED")
            self.assertEqual(decision.concept_id, "ING_FLOUR")
            self.assertTrue(decision.lexical_support)

    def test_dangerous_ingredient_merges_are_not_accepted(self):
        for surface in (
            "egg whites",
            "pineapple",
            "dish detergent",
            "cream cheese",
            "almond flour",
            "mushroom soup",
            "nutritional yeast",
            "lime juice",
        ):
            with self.subTest(surface=surface):
                decision = self.projector.project("ingredient", surface)
                self.assertNotEqual(decision.status, "AUTO_ACCEPTED")

    def test_operation_alias_is_known_and_neighbor_is_not_merged(self):
        self.assertEqual(
            self.projector.project("operation", "turn over").concept_id, "OP_FLIP"
        )
        bake = self.projector.project("operation", "bake the tart")
        self.assertNotEqual(bake.status, "AUTO_ACCEPTED")

    def test_registry_round_trip_and_revocation_are_reproducible(self):
        decision = self.projector.project("ingredient", "plain flour")
        registry = SemanticRegistry(version="test-v1")
        registry.add_projection(decision)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "registry.json"
            registry.write(path)
            loaded = SemanticRegistry.read(path, expected_model_revision=MODEL_REVISION)
            self.assertEqual(
                loaded.resolve("ingredient", "plain flour").concept_id, "ING_FLOUR"
            )
            loaded.revoke("ingredient", "plain flour", reason="adversarial_test")
            self.assertIsNone(
                loaded.resolve("ingredient", "plain flour").concept_id
            )

    def test_singletons_never_merge_distinct_surfaces(self):
        registry = SemanticRegistry(version="test-v1")
        left = registry.add_singleton("mystery powder A")
        right = registry.add_singleton("mystery powder B")
        self.assertNotEqual(left.concept_id, right.concept_id)

    def test_calibration_selects_zero_false_positive_before_recall(self):
        strict = ProjectionPolicy(ingredient_threshold=0.9)
        loose = ProjectionPolicy(ingredient_threshold=0.7)
        selected = select_zero_false_positive_policy(
            [
                CalibrationResult(loose, 10, 1, 0),
                CalibrationResult(strict, 7, 0, 3),
            ]
        )
        self.assertEqual(selected.policy, strict)


if __name__ == "__main__":
    unittest.main()
