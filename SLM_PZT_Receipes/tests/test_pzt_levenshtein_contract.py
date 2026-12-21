from __future__ import annotations

import json
import unittest
from dataclasses import replace
from pathlib import Path

from pzt_levenshtein.distance import generate_switches
from pzt_levenshtein.program import graph_hash, graph_to_program
from pzt_levenshtein.replay import ReplayValidationError, apply_switches
from pzt_levenshtein.schema import EditScript
from pzt_levenshtein.scoring import score_transfer
from pzt_core.graph_schema import RecipeEdge, RecipeGraph, RecipeNode


FIXTURES = Path(__file__).parent / "fixtures" / "pzt_graph_cases"


def load_graph(case_name: str, side: str) -> RecipeGraph:
    data = json.loads((FIXTURES / case_name).read_text(encoding="utf-8"))
    recipe = data[f"{side}_recipe"]
    graph = dict(recipe["graph"])
    graph.setdefault("recipe_id", recipe["recipe_id"])
    graph.setdefault("title", recipe["title"])
    return RecipeGraph.from_dict(graph)


class PZTLevenshteinContractTests(unittest.TestCase):
    def test_every_authoritative_fixture_replays_exactly(self):
        for path in sorted(FIXTURES.glob("*.json")):
            with self.subTest(path=path.name):
                source = load_graph(path.name, "source")
                target = load_graph(path.name, "target")
                script = generate_switches(source, target)
                replay = apply_switches(source, script, expected_target_graph=target)
                self.assertTrue(replay.equivalent)
                self.assertEqual(replay.graph_hash, graph_hash(target))

    def test_identity_has_zero_edits_max_raw_and_zero_pzt(self):
        source = load_graph("05_identity_banana_bread.json", "source")
        target = load_graph("05_identity_banana_bread.json", "target")
        result = score_transfer(source, target)
        self.assertEqual(result.d_edit, 0)
        self.assertEqual(result.d_norm, 0.0)
        self.assertEqual(result.t_raw, 1.0)
        self.assertEqual(result.pzt_score, 0.0)

    def test_lexical_variation_costs_zero_after_canonicalization(self):
        source = load_graph("01_lexical_variation_mix_combine.json", "source")
        target = load_graph("01_lexical_variation_mix_combine.json", "target")
        result = score_transfer(source, target)
        self.assertEqual(result.d_edit, 0)

    def test_banana_to_zucchini_emits_word_contract_substitutions(self):
        source = load_graph("06_banana_bread_vs_zucchini_bread.json", "source")
        target = load_graph("06_banana_bread_vs_zucchini_bread.json", "target")
        result = score_transfer(source, target)
        substitutions = [
            switch
            for switch in result.edit_script.switches
            if switch.action == "substitute" and switch.from_token and switch.to_token
        ]
        changed_pairs = {
            (
                switch.from_token.payload.get("canonical_id"),
                switch.to_token.payload.get("canonical_id"),
            )
            for switch in substitutions
            if switch.from_token.token_type == "node" and switch.to_token.token_type == "node"
        }
        self.assertIn(("ING_BANANA", "ING_ZUCCHINI"), changed_pairs)
        self.assertIn(("OP_MASH", "OP_GRATE"), changed_pairs)
        self.assertIn(("STATE_MASHED_BANANA", "STATE_GRATED_ZUCCHINI"), changed_pairs)
        self.assertIn(("RESULT_BANANA_BREAD", "RESULT_ZUCCHINI_BREAD"), changed_pairs)
        self.assertEqual(result.d_edit, 4)

    def test_chicken_to_tofu_has_two_conceptual_switches(self):
        source = load_graph("03_chicken_stir_fry_vs_tofu_stir_fry.json", "source")
        target = load_graph("03_chicken_stir_fry_vs_tofu_stir_fry.json", "target")
        result = score_transfer(source, target)
        self.assertEqual(result.d_edit, 2)

    def test_same_ingredient_different_procedure_costs_more_than_protein_swap(self):
        boiled = load_graph("04_boiled_egg_vs_scrambled_eggs.json", "source")
        scrambled = load_graph("04_boiled_egg_vs_scrambled_eggs.json", "target")
        chicken = load_graph("03_chicken_stir_fry_vs_tofu_stir_fry.json", "source")
        tofu = load_graph("03_chicken_stir_fry_vs_tofu_stir_fry.json", "target")
        self.assertGreater(score_transfer(boiled, scrambled).d_edit, score_transfer(chicken, tofu).d_edit)

    def test_internal_id_renaming_does_not_change_program(self):
        graph = load_graph("06_banana_bread_vs_zucchini_bread.json", "source")
        id_map = {node.id: f"renamed_{index}" for index, node in enumerate(graph.nodes)}
        renamed = RecipeGraph(
            recipe_id="renamed",
            title=graph.title,
            nodes=[replace(node, id=id_map[node.id]) for node in graph.nodes],
            edges=[
                replace(edge, source=id_map[edge.source], target=id_map[edge.target])
                for edge in graph.edges
            ],
            steps=[],
        )
        self.assertEqual(graph_to_program(graph), graph_to_program(renamed))
        self.assertEqual(graph_hash(graph), graph_hash(renamed))

    def test_missing_switch_is_refuted(self):
        source = load_graph("06_banana_bread_vs_zucchini_bread.json", "source")
        target = load_graph("06_banana_bread_vs_zucchini_bread.json", "target")
        script = generate_switches(source, target)
        removed = next(index for index, switch in enumerate(script.switches) if switch.cost == 1)
        tampered = replace(script, switches=script.switches[:removed] + script.switches[removed + 1 :])
        with self.assertRaises(ReplayValidationError):
            apply_switches(source, tampered, expected_target_graph=target)

    def test_forged_target_hash_is_refuted(self):
        source = load_graph("03_chicken_stir_fry_vs_tofu_stir_fry.json", "source")
        target = load_graph("03_chicken_stir_fry_vs_tofu_stir_fry.json", "target")
        script = replace(generate_switches(source, target), target_graph_hash="0" * 64)
        with self.assertRaises(ReplayValidationError):
            apply_switches(source, script, expected_target_graph=target)

    def test_script_round_trip_is_stable(self):
        source = load_graph("03_chicken_stir_fry_vs_tofu_stir_fry.json", "source")
        target = load_graph("03_chicken_stir_fry_vs_tofu_stir_fry.json", "target")
        script = generate_switches(source, target)
        restored = EditScript.from_dict(script.to_dict())
        self.assertEqual(script, restored)
        self.assertEqual(script, generate_switches(source, target))


if __name__ == "__main__":
    unittest.main()
