"""Check the shipped language pack independently of provider availability."""
from pathlib import Path
import unittest

from deploy.chart.translate_recipes import expand_units, numbers
from pzt_experiment.configuration import Translation
from pzt_experiment.io import digest, read_json


class FrenchPackTests(unittest.TestCase):
    def test_cloud_privacy_uses_french_eligibility(self):
        text = (Path(__file__).parents[1] / "pzt_experiment/web/assets/cloud-portal.js").read_text()
        self.assertIn("pouvant lire les recettes en français", text)
        self.assertNotIn("pouvant lire les recettes en anglais", text)

    def test_all_selected_recipes_preserve_sources_numbers_and_order(self):
        pack = read_json(Path(__file__).parents[1] / "deploy/chart/translations-fr.json")
        self.assertEqual(len(pack["originals"]), 131)
        self.assertEqual(set(pack["originals"]), set(pack["translations"]))
        self.assertEqual(pack["numeric_discrepancies"], [])
        self.assertFalse(pack["human_reviewed"])
        for identity, original in pack["originals"].items():
            translated = Translation.model_validate(pack["translations"][identity])
            self.assertEqual(translated.source_sha256, digest(original))
            self.assertFalse(translated.reviewed_by)
            self.assertEqual(numbers(original["title"]), numbers(translated.title))
            for field in ("ingredients", "instructions"):
                self.assertEqual(len(original[field]), len(getattr(translated, field)))
                for source, shown in zip(original[field], getattr(translated, field)):
                    self.assertEqual(numbers(source), numbers(shown), source)

    def test_culinary_regressions_are_corrected_without_changing_values(self):
        pack = read_json(Path(__file__).parents[1] / "deploy/chart/translations-fr.json")
        lines = {s: t for identity, original in pack["originals"].items() for field in ("ingredients", "instructions") for s, t in zip(original[field], pack["translations"][identity][field])}
        self.assertEqual(lines["- Cool."], "- Laisser refroidir.")
        self.assertIn("tasse", lines["- 1 c. sugar"])
        self.assertNotIn("soupe", lines["- 1 c. sugar"])
        self.assertEqual(lines["- Have eggs and butter at room temperature."], "- Utiliser des œufs et du beurre à température ambiante.")
        self.assertEqual(expand_units("1 c. flour, 1 tsp. salt"), "1 cups flour, 1 teaspoons salt")
