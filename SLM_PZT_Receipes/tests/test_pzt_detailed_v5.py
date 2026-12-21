from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from pzt_core.canonicalization_pipeline import canonicalize_recipe_extraction
from pzt_core.extraction_pipeline import extract_recipe_candidates
from pzt_core.parsing import parse_recipe_object
from pzt_detailed.alignment import generate_detailed_script
from pzt_detailed.ranking import (
    AbstractCandidateRetriever,
    RetrievalEvidence,
)
from pzt_detailed.rendering import render_chef_formulation
from pzt_detailed.replay import apply_detailed_script
from pzt_detailed.representation import (
    build_detailed_recipe,
    extract_operation_parameters,
)
from pzt_detailed.run_detailed_evaluation import (
    _load_abstract_checkpoint,
    _write_abstract_checkpoint,
)
from pzt_detailed.schema import (
    AbstractNeighbor,
    DetailedCandidate,
    DetailedIngredient,
    DetailedOperation,
    DetailedRecipe,
    OperationParameters,
)
from pzt_detailed.validation import validate_detailed_candidate
from pzt_exploratory.pipeline import build_exploratory_registry
from pzt_exploratory.projector import PermissiveSemanticProjector
from pzt_exploratory.ranking import ExhaustiveTopKRanker
from pzt_exploratory.representation import represent_exploratory_recipe
from pzt_exploratory.schema import ExploratoryRecipe
from pzt_transfer_v2.schema import TransferRecipe, TransformationEvent


LEMON_CAKE = """Lemon Cake

Ingredients:
- 1 lemon cake mix
- 1 lemon instant pudding
- 1 1/3 c. water
- 1/3 c. oil
- 4 eggs

Directions:
- Mix all.
- Pour in 9 x 14-inch pan.
- Bake at 350° for 35 to 40 minutes."""

SEVEN_UP_CAKE = """7-Up Cake

Ingredients:
- 1 box lemon or pineapple cake mix
- 1 box lemon or pineapple instant pudding mix
- 4 eggs
- 3/4 c. Wesson oil
- 1 (10 oz.) bottle 7-Up

Directions:
- Grease and flour 3 cake pans. Mix all ingredients and pour into pans. Bake at 325° for 20 minutes or until toothpick comes out clean."""

CHEESE_DIP = """Cheese Dip

Ingredients:
- 1 c. chopped onion
- 1 c. mayonnaise
- 1 c. grated Cheddar cheese

Directions:
- Mix all ingredients together.
- Bake at 325° for 30 minutes, until bubbly.
- Good served on Shredded Wheat squares."""

VIDALIA_DIP = """Baked Vidalia Onion Dip

Ingredients:
- 1 cup chopped vidalia onions or 1 cup other sweet onion
- 1 cup grated parmesan cheese
- 1 cup light mayonnaise
- 1 garlic clove, minced (optional)
- hot sauce (optional)

Directions:
- Stir together onion, cheese and mayonnaise, and if desired, garlic and hot sauce in a bowl; spoon into a 1 quart baking dish.
- Bake at 300 degrees for 30 minutes or until golden brown.
- Serve with chips or crackers."""

SEPARATOR_RECIPE = """Separator Ingredient

Ingredients:
- 1 c. sugar
- _____

Directions:
- Mix sugar."""

KNOWN_PAIR_FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "pzt_detailed_v5"
    / "known_original_pairs.json"
)


class DetailedAlignmentUnitTests(unittest.TestCase):
    def test_parameter_extraction_preserves_explicit_cooking_details(self):
        parameters = extract_operation_parameters(
            "Bake at 325° for 20 minutes or until toothpick comes out clean",
            fallback="Bake at 325° for 20 minutes or until toothpick comes out clean.",
        )
        self.assertEqual(parameters.temperature, "325 °F")
        self.assertEqual(parameters.duration, "20 minutes")
        self.assertEqual(parameters.outcome, "toothpick comes out clean")

    def test_fractional_duration_is_not_truncated_to_denominator(self):
        parameters = extract_operation_parameters("Bake at 350° for 1/2 hour.")
        self.assertEqual(parameters.duration, "1/2 hour")

    def test_concrete_replacement_and_parameters_replay_exactly(self):
        source = recipe(
            "a",
            (
                ingredient("water", "ING_WATER", quantity="1", unit="cup"),
            ),
            (
                operation("OP_BAKE", temperature="350 °F", duration="40 minutes"),
            ),
        )
        target = recipe(
            "b",
            (
                ingredient("7 up", "ING_WATER", quantity="10", unit="oz"),
            ),
            (
                operation("OP_BAKE", temperature="325 °F", duration="20 minutes"),
            ),
        )
        script = generate_detailed_script(source, target)
        actions = [item.action for item in script.structural_switches]
        fields = [item.field for item in script.parameter_changes]

        self.assertIn("REPLACE_INGREDIENT", actions)
        self.assertNotIn("REPLACE_OPERATION", actions)
        self.assertEqual(
            sorted(fields), ["duration", "quantity", "temperature", "unit"]
        )
        self.assertTrue(apply_detailed_script(source, script).equivalent)

    def test_operation_insertion_is_not_confused_with_parameter_change(self):
        source = recipe("a", (), (operation("OP_MIX"), operation("OP_BAKE")))
        target = recipe(
            "b",
            (),
            (operation("OP_MIX"), operation("OP_POUR"), operation("OP_BAKE")),
        )
        script = generate_detailed_script(source, target)
        self.assertEqual(
            [item.action for item in script.structural_switches],
            ["INSERT_OPERATION"],
        )
        self.assertTrue(apply_detailed_script(source, script).equivalent)

    def test_duplicate_source_names_use_the_same_final_target_mapping_as_alignment(self):
        source = recipe(
            "source",
            (
                ingredient("butter", "ING_BUTTER", occurrence="butter_1"),
                ingredient("butter", "ING_BUTTER", occurrence="butter_2"),
            ),
            (operation("OP_MELT", target="butter"),),
        )
        target = recipe(
            "target",
            (
                ingredient("cool whip", "ING_BUTTER"),
                ingredient("margarine", "ING_BUTTER"),
            ),
            (operation("OP_MELT", target="margarine"),),
        )
        script = generate_detailed_script(source, target)
        self.assertTrue(apply_detailed_script(source, script).equivalent)

    def test_preserved_duplicate_prevents_ambiguous_global_target_rewrite(self):
        source = recipe(
            "source",
            (
                ingredient("eggs", "ING_EGG", occurrence="eggs_1"),
                ingredient("eggs", "ING_EGG", occurrence="eggs_2"),
            ),
            (operation("OP_BEAT", target="eggs"),),
        )
        target = recipe(
            "target",
            (
                ingredient("eggs", "ING_EGG"),
                ingredient("meat", "ING_CHICKEN"),
            ),
            (operation("OP_BEAT", target="eggs"),),
        )
        script = generate_detailed_script(source, target)
        self.assertTrue(apply_detailed_script(source, script).equivalent)

    def test_candidate_validation_refutes_a_tampered_formulation(self):
        source = recipe(
            "source",
            (ingredient("water", "ING_WATER"),),
            (operation("OP_MIX"),),
        )
        target = recipe(
            "target",
            (ingredient("milk", "ING_LIQUID"),),
            (operation("OP_MIX"),),
        )
        script = generate_detailed_script(source, target)
        abstract = AbstractNeighbor(0, 1, 1, 0.5, 0.5, 1.0, 0.5)
        formulation = render_chef_formulation(source, target, script)
        candidate = DetailedCandidate(
            source_index=0,
            target_index=1,
            structural_switch_count=len(script.structural_switches),
            structural_switch_ratio=0.5,
            preserved_elements=script.preserved_operations,
            low_confidence_projections=0,
            replay_equivalent=True,
            script=script,
            abstract_neighbor=abstract,
            formulation=formulation,
        )
        self.assertTrue(
            validate_detailed_candidate(candidate, source, target).passed
        )
        tampered = replace(candidate, formulation="résumé incomplet")
        validation = validate_detailed_candidate(tampered, source, target)
        self.assertFalse(validation.passed)
        self.assertIn("formulation_not_deterministic", validation.violations)

    def test_renderer_exposes_state_and_operation_target_changes(self):
        source = recipe(
            "source",
            (
                replace(
                    ingredient("nuts", "ING_NUT"),
                    preparation_states=("STATE_CHOPPED",),
                ),
            ),
            (operation("OP_ADD", target="bowl"),),
        )
        target = recipe(
            "target",
            (
                replace(
                    ingredient("nuts", "ING_NUT"),
                    preparation_states=("STATE_TOASTED",),
                ),
            ),
            (operation("OP_ADD", target="mixture"),),
        )
        script = generate_detailed_script(source, target)
        formulation = render_chef_formulation(source, target, script)
        self.assertIn(
            "remplace la préparation `chopped` par `toasted`",
            formulation,
        )
        self.assertIn(
            "fais passer la cible de `bowl` à `mixture`",
            formulation,
        )
        self.assertNotIn("remplace `nuts` par `nuts`", formulation)


class DetailedOriginalRecipeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.canonical = [
            canonical(raw)
            for raw in (
                LEMON_CAKE,
                SEVEN_UP_CAKE,
                CHEESE_DIP,
                VIDALIA_DIP,
                SEPARATOR_RECIPE,
            )
        ]
        projector = PermissiveSemanticProjector()
        registry, decisions, _ = build_exploratory_registry(
            cls.canonical, projector=projector, version="test-detailed-v5"
        )
        exploratory = [
            represent_exploratory_recipe(
                item, registry=registry, decisions=decisions
            )
            for item in cls.canonical
        ]
        cls.detailed = [
            build_detailed_recipe(item, projected)
            for item, projected in zip(cls.canonical, exploratory)
        ]

    def test_lemon_to_seven_up_recovers_central_liquid_substitution(self):
        script = generate_detailed_script(self.detailed[0], self.detailed[1])
        replacements = [
            item
            for item in script.structural_switches
            if item.action == "REPLACE_INGREDIENT"
        ]
        surfaces = {
            (
                item.from_value["normalized_name"],
                item.to_value["normalized_name"],
            )
            for item in replacements
        }
        self.assertTrue(any("water" in left and "7 up" in right for left, right in surfaces))
        self.assertTrue(apply_detailed_script(self.detailed[0], script).equivalent)

    def test_cheese_dip_pair_does_not_add_a_second_bake(self):
        script = generate_detailed_script(self.detailed[2], self.detailed[3])
        inserted_operations = [
            item.to_value["operation_id"]
            for item in script.structural_switches
            if item.action == "INSERT_OPERATION"
        ]
        replacements = [
            (
                item.from_value["normalized_name"],
                item.to_value["normalized_name"],
            )
            for item in script.structural_switches
            if item.action == "REPLACE_INGREDIENT"
        ]
        self.assertNotIn("OP_BAKE", inserted_operations)
        self.assertTrue(any("cheddar" in left and "parmesan" in right for left, right in replacements))
        self.assertEqual(
            [item.operation_id for item in self.detailed[3].operations],
            ["OP_MIX", "OP_BAKE", "OP_SERVE"],
        )
        bake = self.detailed[3].operations[1]
        self.assertEqual(bake.parameters.outcome, "golden brown")
        self.assertTrue(apply_detailed_script(self.detailed[2], script).equivalent)

    def test_separator_line_is_provenance_not_a_scientific_ingredient(self):
        detailed = self.detailed[4]
        self.assertEqual(
            [item.normalized_name for item in detailed.ingredients],
            ["sugar"],
        )
        self.assertEqual(detailed.completeness, "SOURCE_INCOMPLETE")
        self.assertIn(
            "unresolved_ingredient_lines:1",
            detailed.completeness_reasons,
        )


class DetailedRetrievalParityTests(unittest.TestCase):
    def test_source_partition_preserves_exact_rows_and_counters(self):
        recipes = [exploratory(str(i), ("ING_FLOUR", f"ING_{i}"), ("OP_MIX", "OP_BAKE")) for i in range(8)]
        vectors = np.eye(len(recipes), dtype=np.float32)
        ranker = ExhaustiveTopKRanker(recipes, ingredient_vectors=vectors, transformation_vectors=vectors)
        retriever = AbstractCandidateRetriever(ranker)
        all_rows, whole = retriever.retrieve(top_k=3)
        first, a = retriever.retrieve(top_k=3, source_indices=range(4))
        second, b = retriever.retrieve(top_k=3, source_indices=range(4, 8))
        self.assertEqual(all_rows, first + second)
        self.assertEqual(whole.exact_pairs_evaluated, a.exact_pairs_evaluated + b.exact_pairs_evaluated)
        self.assertEqual(whole.duplicate_pairs_skipped, a.duplicate_pairs_skipped + b.duplicate_pairs_skipped)
        for indices in ([0, 0], [-1], [8]):
            with self.assertRaises(ValueError):
                retriever.retrieve(top_k=3, source_indices=indices)

    def test_abstract_retriever_is_exactly_v4_top_k(self):
        recipes = [
            exploratory("a", ("ING_FLOUR", "ING_WATER"), ("OP_MIX", "OP_BAKE")),
            exploratory("a-copy", ("ING_FLOUR", "ING_WATER"), ("OP_MIX", "OP_BAKE")),
            exploratory("b", ("ING_FLOUR", "ING_WATER"), ("OP_MIX", "OP_POUR", "OP_BAKE")),
            exploratory("c", ("ING_FLOUR", "ING_MILK"), ("OP_MIX", "OP_BAKE")),
            exploratory("d", ("ING_APPLE",), ("OP_CHOP", "OP_BAKE")),
        ]
        ingredient_vectors = np.eye(len(recipes), dtype=np.float32)
        operation_vectors = np.flipud(ingredient_vectors.copy())
        ranker = ExhaustiveTopKRanker(
            recipes,
            ingredient_vectors=ingredient_vectors,
            transformation_vectors=operation_vectors,
        )
        expected, _ = ranker.rank(top_k=2)
        actual, evidence = AbstractCandidateRetriever(ranker).retrieve(top_k=2)

        self.assertEqual(evidence.candidates_retrieved, 10)
        for expected_row, actual_row in zip(expected, actual):
            self.assertEqual(
                [item.target_index for item in expected_row],
                [item.target_index for item in actual_row],
            )

    def test_abstract_retriever_preserves_v4_order_at_top_50(self):
        recipes = [
            exploratory(
                str(index),
                ("ING_COMMON", f"ING_{index}"),
                ("OP_MIX", f"OP_{index % 7}"),
            )
            for index in range(55)
        ]
        vectors = np.eye(len(recipes), dtype=np.float32)
        ranker = ExhaustiveTopKRanker(
            recipes,
            ingredient_vectors=vectors,
            transformation_vectors=np.flipud(vectors.copy()),
        )
        expected, _ = ranker.rank(top_k=50)
        actual, _ = AbstractCandidateRetriever(ranker).retrieve(top_k=50)

        self.assertEqual(
            [[item.target_index for item in row] for row in expected],
            [[item.target_index for item in row] for row in actual],
        )

    def test_abstract_checkpoint_round_trip_is_hashed_and_exact(self):
        rows = [
            [AbstractNeighbor(0, 1, 2, 0.5, 0.8, 1.0, 0.7)],
            [AbstractNeighbor(1, 0, 2, 0.5, 0.8, 1.0, 0.7)],
        ]
        evidence = RetrievalEvidence(2, 1, 2, 2, 0)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            metadata_path = root / "checkpoint.json"
            neighbors_path = root / "neighbors.jsonl"
            _write_abstract_checkpoint(
                rows,
                evidence,
                metadata_path=metadata_path,
                neighbors_path=neighbors_path,
                seed="seed",
                sample_size=2,
                abstract_candidate_k=1,
                exploratory_hash="hash",
            )
            loaded_rows, loaded_evidence = _load_abstract_checkpoint(
                metadata_path,
                seed="seed",
                sample_size=2,
                abstract_candidate_k=1,
                exploratory_hash="hash",
            )
        self.assertEqual(loaded_rows, rows)
        self.assertEqual(loaded_evidence, evidence)


class DetailedKnownOriginalPairFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(
            KNOWN_PAIR_FIXTURE.read_text(encoding="utf-8")
        )
        cls.canonical = {
            key: canonical(raw)
            for key, raw in cls.fixture["recipes"].items()
        }
        projector = PermissiveSemanticProjector()
        registry, decisions, _ = build_exploratory_registry(
            list(cls.canonical.values()),
            projector=projector,
            version="test-detailed-v5-known-pairs",
        )
        cls.detailed = {}
        for key, item in cls.canonical.items():
            projected = represent_exploratory_recipe(
                item,
                registry=registry,
                decisions=decisions,
            )
            cls.detailed[key] = build_detailed_recipe(item, projected)

    def test_ten_original_pair_scripts_replay_exactly(self):
        self.assertEqual(len(self.fixture["pairs"]), 10)
        for pair in self.fixture["pairs"]:
            with self.subTest(pair=pair["id"]):
                source = self.detailed[pair["source"]]
                target = self.detailed[pair["target"]]
                script = generate_detailed_script(source, target)
                replay = apply_detailed_script(source, script)
                self.assertTrue(replay.equivalent)
                formulation = render_chef_formulation(
                    source, target, script
                )
                self.assertIn(source.title, formulation)
                self.assertIn(target.title, formulation)

    def test_corrupted_camper_instructions_are_explicitly_incomplete(self):
        camper = self.detailed["campers_hot_chocolate"]
        self.assertEqual(camper.completeness, "SOURCE_INCOMPLETE")
        self.assertIn(
            "ingredient_instruction_disconnect",
            camper.completeness_reasons,
        )


def canonical(raw: str):
    return canonicalize_recipe_extraction(
        extract_recipe_candidates(parse_recipe_object({"input": raw}))
    )


def ingredient(
    name: str,
    abstract_id: str,
    *,
    quantity: str | None = None,
    unit: str | None = None,
    occurrence: str | None = None,
) -> DetailedIngredient:
    return DetailedIngredient(
        occurrence_id=f"ingredient_{occurrence or name}",
        raw_line=name,
        precise_name=name,
        normalized_name=name,
        abstract_id=abstract_id,
        quantity=quantity,
        unit=unit,
    )


def operation(
    operation_id: str,
    *,
    temperature: str | None = None,
    duration: str | None = None,
    target: str = "PREPARATION",
) -> DetailedOperation:
    return DetailedOperation(
        occurrence_id=f"operation_{operation_id}_{temperature}_{duration}",
        step_index=0,
        raw_instruction=operation_id,
        raw_span=operation_id,
        operation_id=operation_id,
        target=target,
        parameters=OperationParameters(
            temperature=temperature,
            duration=duration,
        ),
    )


def recipe(
    title: str,
    ingredients: tuple[DetailedIngredient, ...],
    operations: tuple[DetailedOperation, ...],
) -> DetailedRecipe:
    return DetailedRecipe(
        recipe_id=title,
        title=title,
        raw_ingredients=tuple(item.raw_line for item in ingredients),
        raw_instructions=tuple(item.raw_instruction for item in operations),
        ingredients=ingredients,
        operations=operations,
        completeness="SOURCE_COMPLETE",
    )


def exploratory(recipe_id, ingredients, operations):
    return ExploratoryRecipe(
        scientific=TransferRecipe(
            recipe_id=recipe_id,
            title=recipe_id,
            ingredients=tuple(sorted(ingredients)),
            transformations=tuple(
                TransformationEvent(item) for item in operations
            ),
        ),
        ingredient_traces=(),
        operation_traces=(),
    )


if __name__ == "__main__":
    unittest.main()
