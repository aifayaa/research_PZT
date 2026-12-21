from __future__ import annotations

import unittest
from dataclasses import replace

from pzt_core.canonicalization_pipeline import canonicalize_recipe_extraction
from pzt_core.extraction_pipeline import extract_recipe_candidates
from pzt_core.parsing import parse_recipe_object
from pzt_transfer_v2 import apply_switches, evaluate_transfer, generate_switches
from pzt_transfer_v2.replay import TransferReplayError
from pzt_transfer_v2.representation import represent_canonical_recipe
from pzt_transfer_v2.schema import (
    PREPARATION,
    TransferRecipe,
    TransformationEvent,
)


def recipe(
    recipe_id: str,
    ingredients: tuple[str, ...],
    transformations: tuple[TransformationEvent, ...],
    *,
    unknown_ingredients: tuple[str, ...] = (),
    unknown_operations: tuple[str, ...] = (),
) -> TransferRecipe:
    return TransferRecipe(
        recipe_id=recipe_id,
        title=recipe_id,
        ingredients=tuple(sorted(ingredients)),
        transformations=transformations,
        unknown_ingredients=unknown_ingredients,
        unknown_operations=unknown_operations,
    )


def represent(raw: str) -> TransferRecipe:
    parsed = parse_recipe_object({"input": raw})
    canonical = canonicalize_recipe_extraction(extract_recipe_candidates(parsed))
    return represent_canonical_recipe(canonical)


class PZTTransferV2ContractTests(unittest.TestCase):
    def test_tatin_is_one_flip_inserted_before_bake(self):
        apple_pie = recipe(
            "apple-pie",
            ("ING_APPLE", "ING_PIE_CRUST"),
            (
                TransformationEvent("OP_ASSEMBLE"),
                TransformationEvent("OP_BAKE"),
            ),
        )
        tatin = recipe(
            "tatin",
            ("ING_APPLE", "ING_PIE_CRUST"),
            (
                TransformationEvent("OP_ASSEMBLE"),
                TransformationEvent("OP_FLIP"),
                TransformationEvent("OP_BAKE"),
            ),
        )
        decision = evaluate_transfer(apple_pie, tatin)
        self.assertTrue(decision.transferable)
        self.assertEqual(decision.switch_count, 1)
        switch = decision.script.switches[0]
        self.assertEqual(switch.action, "INSERT_OPERATION")
        self.assertEqual(switch.to_value, TransformationEvent("OP_FLIP"))
        self.assertEqual(switch.before, TransformationEvent("OP_BAKE"))
        self.assertTrue(apply_switches(apple_pie, decision.script).equivalent)

    def test_text_recipes_produce_the_normative_tatin_switch(self):
        apple_pie = represent(
            "Apple Pie\n\nIngredients:\n- 4 apples\n- 1 pie crust\n- sugar\n- butter\n\n"
            "Directions:\n- Arrange apples.\n- Bake the preparation."
        )
        tatin = represent(
            "Tarte Tatin\n\nIngredients:\n- 8 apples\n- 2 pie crusts\n- sugar\n- butter\n\n"
            "Directions:\n- Arrange apples.\n- Turn it over.\n- Bake the preparation."
        )
        decision = evaluate_transfer(apple_pie, tatin)
        self.assertTrue(decision.transferable, decision.reasons)
        self.assertEqual(decision.switch_count, 1)
        self.assertEqual(decision.script.switches[0].action, "INSERT_OPERATION")
        self.assertEqual(
            decision.script.switches[0].to_value,
            TransformationEvent("OP_FLIP", PREPARATION),
        )

    def test_protein_replacement_rewrites_operation_targets(self):
        chicken = recipe(
            "chicken",
            ("ING_CHICKEN", "ING_OIL", "ING_VEGETABLE"),
            (
                TransformationEvent("OP_STIR_FRY", "ING_CHICKEN"),
                TransformationEvent("OP_SERVE"),
            ),
        )
        tofu = recipe(
            "tofu",
            ("ING_TOFU", "ING_OIL", "ING_VEGETABLE"),
            (
                TransformationEvent("OP_STIR_FRY", "ING_TOFU"),
                TransformationEvent("OP_SERVE"),
            ),
        )
        decision = evaluate_transfer(chicken, tofu)
        self.assertTrue(decision.transferable)
        self.assertEqual(decision.switch_count, 1)
        self.assertEqual(decision.script.switches[0].action, "REPLACE_INGREDIENT")
        replay = apply_switches(chicken, decision.script)
        self.assertTrue(replay.equivalent)
        self.assertEqual(replay.recipe.transformations, tofu.transformations)

    def test_unrelated_ingredients_are_never_substituted(self):
        source = recipe(
            "oil",
            ("ING_APPLE", "ING_OIL"),
            (TransformationEvent("OP_MIX"),),
        )
        target = recipe(
            "egg-white",
            ("ING_APPLE", "ING_EGG_WHITE"),
            (TransformationEvent("OP_MIX"),),
        )
        script = generate_switches(source, target)
        actions = [item.action for item in script.switches]
        self.assertNotIn("REPLACE_INGREDIENT", actions)
        self.assertIn("REMOVE_INGREDIENT", actions)
        self.assertIn("ADD_INGREDIENT", actions)

    def test_quantity_time_and_temperature_do_not_change_representation(self):
        first = represent(
            "Apple Pie\n\nIngredients:\n- 2 apples\n- 1 pie crust\n\n"
            "Directions:\n- Bake apples for 20 minutes at 350 degrees."
        )
        second = represent(
            "Apple Pie\n\nIngredients:\n- 8 apples\n- 2 pie crusts\n\n"
            "Directions:\n- Bake apples for 60 minutes at 425 degrees."
        )
        self.assertEqual(first.ingredients, second.ingredients)
        self.assertEqual(first.transformations, second.transformations)

    def test_minor_ingredients_are_completely_ignored(self):
        base = represent(
            "Apple Pie\n\nIngredients:\n- apples\n- pie crust\n\nDirections:\n- Bake apples."
        )
        seasoned = represent(
            "Apple Pie\n\nIngredients:\n- apples\n- pie crust\n- salt\n- cinnamon\n"
            "- parsley, optional\n\nDirections:\n- Bake apples."
        )
        self.assertEqual(base.ingredients, seasoned.ingredients)
        self.assertEqual(base.transformations, seasoned.transformations)
        self.assertTrue(seasoned.ignored_minor_ingredients)

    def test_different_unknowns_force_abstention(self):
        source = recipe(
            "source",
            ("ING_APPLE", "RAW_ING:MYSTERY_A"),
            (TransformationEvent("OP_MIX"),),
            unknown_ingredients=("RAW_ING:MYSTERY_A",),
        )
        target = recipe(
            "target",
            ("ING_APPLE", "RAW_ING:MYSTERY_B"),
            (TransformationEvent("OP_MIX"),),
            unknown_ingredients=("RAW_ING:MYSTERY_B",),
        )
        decision = evaluate_transfer(source, target)
        self.assertFalse(decision.transferable)
        self.assertIn("different_unknown_ingredients", decision.reasons)

    def test_identical_unknown_can_be_preserved(self):
        common = "RAW_ING:VALIDATED_LATER"
        source = recipe(
            "source",
            ("ING_APPLE", common),
            (TransformationEvent("OP_MIX"), TransformationEvent("OP_BAKE")),
            unknown_ingredients=(common,),
        )
        target = recipe(
            "target",
            ("ING_APPLE", common),
            (
                TransformationEvent("OP_MIX"),
                TransformationEvent("OP_FLIP"),
                TransformationEvent("OP_BAKE"),
            ),
            unknown_ingredients=(common,),
        )
        self.assertTrue(evaluate_transfer(source, target).transferable)

    def test_flip_order_is_scientific_and_replayed_as_move(self):
        after_bake = recipe(
            "after",
            ("ING_APPLE", "ING_PIE_CRUST"),
            (
                TransformationEvent("OP_ASSEMBLE"),
                TransformationEvent("OP_BAKE"),
                TransformationEvent("OP_FLIP"),
            ),
        )
        before_bake = recipe(
            "before",
            ("ING_APPLE", "ING_PIE_CRUST"),
            (
                TransformationEvent("OP_ASSEMBLE"),
                TransformationEvent("OP_FLIP"),
                TransformationEvent("OP_BAKE"),
            ),
        )
        decision = evaluate_transfer(after_bake, before_bake)
        self.assertTrue(decision.transferable)
        self.assertEqual(decision.script.switches[0].action, "MOVE_OPERATION")
        self.assertTrue(apply_switches(after_bake, decision.script).equivalent)

    def test_missing_or_forged_switch_fails_replay(self):
        source = recipe(
            "source",
            ("ING_APPLE", "ING_PIE_CRUST"),
            (TransformationEvent("OP_ASSEMBLE"), TransformationEvent("OP_BAKE")),
        )
        target = recipe(
            "target",
            ("ING_APPLE", "ING_PIE_CRUST"),
            (
                TransformationEvent("OP_ASSEMBLE"),
                TransformationEvent("OP_FLIP"),
                TransformationEvent("OP_BAKE"),
            ),
        )
        script = generate_switches(source, target)
        missing = replace(script, switches=())
        self.assertFalse(apply_switches(source, missing).equivalent)
        forged = replace(script, source_hash="forged")
        with self.assertRaises(TransferReplayError):
            apply_switches(source, forged)

    def test_known_v1_false_positive_abstains(self):
        drink = recipe(
            "kool-aid",
            ("ING_SUGAR", "RAW_ING:KOOL_AID"),
            (TransformationEvent("OP_MIX"),),
            unknown_ingredients=("RAW_ING:KOOL_AID",),
        )
        bubbles = recipe(
            "bubbles",
            ("ING_SUGAR", "RAW_ING:DISH_DETERGENT"),
            (TransformationEvent("OP_MIX"),),
            unknown_ingredients=("RAW_ING:DISH_DETERGENT",),
        )
        decision = evaluate_transfer(drink, bubbles)
        self.assertFalse(decision.transferable)
        self.assertIn("different_unknown_ingredients", decision.reasons)


if __name__ == "__main__":
    unittest.main()
