from __future__ import annotations

import hashlib
import unittest

import numpy as np

from pzt_core.canonicalization_pipeline import canonicalize_recipe_extraction
from pzt_core.extraction_pipeline import extract_recipe_candidates
from pzt_core.parsing import parse_recipe_object
from pzt_exploratory.pipeline import build_exploratory_registry
from pzt_exploratory.projector import PermissiveSemanticProjector
from pzt_exploratory.ranking import ExhaustiveTopKRanker, _fast_switch_count, _score_candidate
from pzt_exploratory.representation import represent_exploratory_recipe
from pzt_exploratory.schema import ExploratoryRecipe
from pzt_transfer_v2.schema import TransferRecipe, TransformationEvent
from pzt_transfer_v2.switches import scientific_hash


class FakeEmbeddingBackend:
    model_id = "fake-embedding"
    model_revision = "test-v1"
    dimension = 16

    def encode(self, texts, *, batch_size=128):
        vectors = []
        for text in texts:
            digest = hashlib.sha256(text.encode("utf-8")).digest()
            vector = np.frombuffer(digest[: self.dimension], dtype=np.uint8).astype(np.float32)
            vector -= vector.mean()
            norm = np.linalg.norm(vector)
            vectors.append(vector / norm if norm else vector)
        return np.asarray(vectors, dtype=np.float32)

    def evidence(self):
        return {
            "model_id": self.model_id,
            "model_revision": self.model_revision,
            "dimension": self.dimension,
        }


def exploratory(recipe_id, ingredients, operations):
    return ExploratoryRecipe(
        scientific=TransferRecipe(
            recipe_id=recipe_id,
            title=recipe_id,
            ingredients=tuple(sorted(ingredients)),
            transformations=tuple(TransformationEvent(item) for item in operations),
        ),
        ingredient_traces=(),
        operation_traces=(),
    )


class PZTExploratoryProjectionTests(unittest.TestCase):
    def setUp(self):
        self.projector = PermissiveSemanticProjector(backend=FakeEmbeddingBackend())

    def test_flour_subtypes_are_fully_fused_to_flour(self):
        decisions = self.projector.project_many(
            "ingredient",
            ["all-purpose flour", "white flour", "almond flour", "special baking flour"],
        )

        self.assertEqual({item.concept_id for item in decisions}, {"ING_FLOUR"})
        self.assertTrue(all(item.status == "AUTO_ACCEPTED" for item in decisions))

    def test_unknown_operation_is_projected_without_abstention(self):
        decision = self.projector.project("operation", "whirl aggressively")

        self.assertEqual(decision.status, "AUTO_ACCEPTED")
        self.assertIsNotNone(decision.concept_id)
        self.assertTrue(decision.candidates)

    def test_recipe_representation_has_no_unknown_blockers(self):
        raw = (
            "Exploratory Bread\n\nIngredients:\n- special baking flour\n- water\n\n"
            "Directions:\n- Whirl aggressively.\n- Bake the preparation."
        )
        parsed = parse_recipe_object({"input": raw})
        canonical = canonicalize_recipe_extraction(extract_recipe_candidates(parsed))
        registry, decisions, _ = build_exploratory_registry(
            [canonical], projector=self.projector, version="test-v4"
        )

        represented = represent_exploratory_recipe(
            canonical, registry=registry, decisions=decisions
        )

        self.assertIn("ING_FLOUR", represented.scientific.ingredients)
        self.assertEqual(represented.scientific.unknown_ingredients, ())
        self.assertEqual(represented.scientific.unknown_operations, ())
        self.assertTrue(
            any("whirl aggressively" in item.normalized for item in represented.operation_traces)
        )


class PZTExploratoryRankingTests(unittest.TestCase):
    def setUp(self):
        self.recipes = [
            exploratory("a", ("ING_FLOUR", "ING_WATER"), ("OP_MIX", "OP_BAKE")),
            exploratory("a-duplicate", ("ING_FLOUR", "ING_WATER"), ("OP_MIX", "OP_BAKE")),
            exploratory("b", ("ING_FLOUR", "ING_WATER"), ("OP_MIX", "OP_FLIP", "OP_BAKE")),
            exploratory("c", ("ING_FLOUR", "ING_MILK"), ("OP_MIX", "OP_BAKE")),
            exploratory("d", ("ING_APPLE",), ("OP_CHOP", "OP_MIX", "OP_BAKE")),
        ]
        ingredient = np.eye(len(self.recipes), dtype=np.float32)
        transformation = np.flipud(ingredient.copy())
        self.ranker = ExhaustiveTopKRanker(
            self.recipes,
            ingredient_vectors=ingredient,
            transformation_vectors=transformation,
        )

    def test_duplicate_is_separate_from_top_neighbors(self):
        rankings, evidence = self.ranker.rank(top_k=2)

        self.assertNotIn(1, [item.target_index for item in rankings[0]])
        self.assertIn([0, 1], self.ranker.duplicate_groups())
        self.assertEqual(
            evidence.directed_candidates_possible,
            evidence.exact_pairs_evaluated
            + evidence.lower_bound_pairs_pruned
            + evidence.duplicate_pairs_skipped,
        )

    def test_pruned_topk_matches_brute_force_exactly(self):
        rankings, _ = self.ranker.rank(top_k=2)

        for source_index, source in enumerate(self.recipes):
            brute = []
            for target_index, target in enumerate(self.recipes):
                if source_index == target_index:
                    continue
                if scientific_hash(source.scientific) == scientific_hash(target.scientific):
                    continue
                semantic = float(
                    0.65 * (self.ranker.ingredient_vectors[target_index] @ self.ranker.ingredient_vectors[source_index])
                    + 0.35 * (self.ranker.transformation_vectors[target_index] @ self.ranker.transformation_vectors[source_index])
                )
                brute.append(
                    _score_candidate(
                        source,
                        target,
                        source_index=source_index,
                        target_index=target_index,
                        semantic_similarity=semantic,
                    )
                )
            brute.sort(
                key=lambda item: item.ranking_key(self.recipes[item.target_index].recipe_id)
            )
            self.assertEqual(
                [item.target_index for item in rankings[source_index]],
                [item.target_index for item in brute[:2]],
            )
            self.assertTrue(all(item.replay_equivalent for item in rankings[source_index]))

    def test_fast_switch_count_matches_generated_script(self):
        for source in self.recipes:
            for target in self.recipes:
                expected = _score_candidate(
                    source,
                    target,
                    source_index=0,
                    target_index=0,
                    semantic_similarity=0.0,
                ).switch_count
                self.assertEqual(
                    _fast_switch_count(source.scientific, target.scientific),
                    expected,
                )

    def test_scored_candidate_runs_exact_replay(self):
        candidate = _score_candidate(
            self.recipes[0],
            self.recipes[2],
            source_index=0,
            target_index=2,
            semantic_similarity=0.0,
        )
        self.assertTrue(candidate.replay_equivalent)


if __name__ == "__main__":
    unittest.main()
