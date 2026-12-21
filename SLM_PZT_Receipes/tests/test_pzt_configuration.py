"""Synthetic test corpus, never empirical evidence: exercise actual freeze and HTTP logic."""

import copy
from dataclasses import replace
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from pzt_experiment.configuration import (
    Draft,
    Settings,
    freeze,
    preview,
    selected_pairs,
)
from pzt_experiment.analyze import analyze
from pzt_experiment.server import schedule
from pzt_experiment.io import canonical, digest, file_hash, read_json, write_json
from pzt_experiment.server import create_app, load_pool
from pzt_experiment.workbench import atomic_json, create_workbench
from pzt_experiment.validate_pool import validate
from tests.test_pzt_detailed_v5 import ingredient, operation, recipe
from tests.test_pzt_experiment import TOKEN


def corpus(root):
    baseline = root / "baseline"
    baseline.mkdir()
    recipes = [
        replace(
            recipe(
                "synthetic-" + str(i),
                (ingredient("ingredient-" + str(i), "ING_FLOUR"),),
                (operation("OP_MIX"),),
            ),
            title="Synthetic " + chr(97 + i),
        )
        for i in range(12)
    ]
    (baseline / "detailed_recipes.jsonl").write_bytes(
        b"".join(canonical(r.to_dict()) + b"\n" for r in recipes)
    )
    (baseline / "detailed_top3_by_recipe.jsonl").write_bytes(b"")
    report = dict(
        validation=dict(failed_gates=0),
        artifacts=dict(
            detailed_recipes_sha256=file_hash(baseline / "detailed_recipes.jsonl"),
            top3_sha256=file_hash(baseline / "detailed_top3_by_recipe.jsonl"),
        ),
    )
    write_json(baseline / "detailed_evaluation_report.json", report)
    verification = root / "verification.json"
    write_json(
        verification,
        dict(
            status="MATCH",
            validation=dict(failed_gates=0),
            artifacts={
                "detailed_evaluation_report.json": {
                    "first": file_hash(baseline / "detailed_evaluation_report.json")
                }
            },
            corpus=dict(sha256="SYNTHETIC_TEST_CORPUS"),
        ),
    )
    pairs = [
        dict(
            source_id=recipes[i * 2].recipe_id,
            target_id=recipes[i * 2 + 1].recipe_id,
            bucket=("strong", "low", "random")[i // 2],
        )
        for i in range(6)
    ]
    draft = Draft(
        settings=Settings(
            total_pairs=6,
            pairs_per_participant=3,
            phases=["titles", "full"],
            minimum_per_list=1,
            target_per_list=2,
        ),
        pairs=pairs,
    ).model_dump()
    return baseline, verification, draft


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.baseline, self.verification, self.draft = corpus(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_settings_reject_inconsistent_counts_types_and_phases(self):
        for change in (
            dict(total_pairs=5),
            dict(total_pairs=9, pairs_per_participant=6),
            dict(total_pairs=True),
            dict(phases=[]),
            dict(phases=["full", "titles"]),
            dict(phases=["full", "full"]),
            dict(minimum_per_list=7),
            dict(delays_seconds={"full": 4}),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                Settings(**change)

    def test_preview_and_duplicate_rejection(self):
        self.assertEqual(preview(self.draft)["trials_per_participant"], 6)
        self.assertEqual(preview(self.draft)["target_participants"], 4)
        value = copy.deepcopy(self.draft)
        value["pairs"][1] = dict(value["pairs"][0])
        with self.assertRaises(ValueError):
            preview(value)

    def test_manual_selection_uses_file_order_and_requires_enough_pairs(self):
        value = copy.deepcopy(self.draft)
        value["settings"]["total_pairs"] = 3
        selected = selected_pairs(Draft.model_validate(value))
        self.assertEqual(
            [p.source_id for p in selected],
            ["synthetic-0", "synthetic-4", "synthetic-8"],
        )
        value["pairs"] = value["pairs"][:3]
        with self.assertRaises(ValueError):
            preview(value)

    def test_freeze_recomputes_scripts_and_dynamic_validator(self):
        out = self.root / "pool"
        freeze(
            self.draft, self.baseline, self.verification, out, reason="Synthetic test"
        )
        m, p, s, e = load_pool(out)
        self.assertEqual(len(p["lists"]), 2)
        self.assertEqual(len(s), 6)
        self.assertTrue(all(v["replay_equivalent"] for v in e.values()))
        self.assertTrue(all(v["retrieved_rank_percentile"] is None for v in e.values()))
        self.assertEqual(p["analysis_plan"], "exploratory-configurable")
        self.assertEqual(validate(out, self.baseline)["pairs_checked"], 6)
        self.assertEqual(validate(out, self.baseline)["trials_per_participant"], 6)
        with self.assertRaises(ValueError):
            freeze(
                self.draft,
                self.baseline,
                self.verification,
                out,
                reason="Cannot overwrite",
            )

    def test_unknown_recipe_and_changed_source_are_refused(self):
        value = copy.deepcopy(self.draft)
        value["pairs"][0]["source_id"] = "missing"
        with self.assertRaisesRegex(ValueError, "absent"):
            freeze(
                value,
                self.baseline,
                self.verification,
                self.root / "bad",
                reason="Test invalid",
            )
        (self.baseline / "detailed_recipes.jsonl").write_text("[]\n")
        with self.assertRaisesRegex(ValueError, "modifiées"):
            freeze(
                self.draft,
                self.baseline,
                self.verification,
                self.root / "bad2",
                reason="Test invalid",
            )

    def machine_french(self):
        seed = self.root / "translation-source"
        freeze(self.draft, self.baseline, self.verification, seed, reason="Synthetic originals")
        value = copy.deepcopy(self.draft)
        value["settings"]["recipe_language"] = "fr"
        value["translations"] = {
            r["recipe_id"]: dict(title="Recette synthétique", ingredients=["Ingrédient synthétique" for _ in r["ingredients"]], instructions=["Mélanger." for _ in r["instructions"]], translated_by="SYNTHETIC MACHINE", reviewed_by="", source_sha256=digest(r))
            for p in read_json(seed / "originals.private.json") for r in (p["source"], p["target"])
        }
        return value

    def test_automatic_french_preview_does_not_claim_human_review(self):
        value = self.machine_french()
        out = self.root / "machine-fr"
        freeze(value, self.baseline, self.verification, out, reason="Synthetic automatic translation")
        self.assertEqual(validate(out, self.baseline)["exact_replays"], 6)
        client = TestClient(create_app(out, self.root / "machine.sqlite", TOKEN))
        self.assertEqual(client.get("/api/config").json()["recipe_language"], "fr")
        governance = dict(approved=True, controller="SYNTHETIC", contact="synthetic@example.invalid", retention_days=10, consent_text="SYNTHETIC", ethics_review="SYNTHETIC", corpus_rights_review="SYNTHETIC")
        with self.assertRaisesRegex(ValueError, "Relecture humaine"):
            create_app(out, self.root / "research.sqlite", TOKEN, mode="experiment", governance=governance)
        self.assertFalse((self.root / "research.sqlite").exists())
        for translation in value["translations"].values():
            translation["reviewed_by"] = "SYNTHETIC HUMAN FIXTURE"
        reviewed = self.root / "reviewed-fr"
        freeze(value, self.baseline, self.verification, reviewed, reason="Synthetic reviewed positive control")
        create_app(reviewed, self.root / "reviewed.sqlite", TOKEN, mode="experiment", governance=governance)

    def test_translation_bound_to_original_and_line_counts(self):
        value = self.machine_french()
        identity = next(iter(value["translations"]))
        fingerprint = value["translations"][identity]["source_sha256"]
        value["translations"][identity]["source_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "correspond plus"):
            freeze(value, self.baseline, self.verification, self.root / "stale", reason="Synthetic stale source")
        value["translations"][identity]["source_sha256"] = fingerprint
        value["translations"][identity]["instructions"].append("Ligne en trop.")
        with self.assertRaisesRegex(ValueError, "nombre de lignes"):
            freeze(value, self.baseline, self.verification, self.root / "extra", reason="Synthetic extra step")

    def test_french_translation_required_and_source_preserved(self):
        value = copy.deepcopy(self.draft)
        value["settings"]["recipe_language"] = "fr"
        with self.assertRaisesRegex(ValueError, "manquante"):
            freeze(
                value,
                self.baseline,
                self.verification,
                self.root / "missing-fr",
                reason="Test français",
            )
        value["translations"] = {
            "synthetic-"
            + str(i): dict(
                title="Recette de test " + str(i),
                ingredients=["Ingrédient de test"],
                instructions=["Mélanger."],
                reviewed_by="FIXTURE SYNTHÉTIQUE",
            )
            for i in range(12)
        }
        out = self.root / "fr"
        freeze(value, self.baseline, self.verification, out, reason="Test français")
        self.assertEqual(validate(out, self.baseline)["exact_replays"], 6)
        self.assertEqual(
            read_json(out / "originals.private.json")[0]["source"]["title"],
            "Synthetic a",
        )
        client = TestClient(create_app(out, self.root / "fr.sqlite", TOKEN))
        self.assertEqual(
            client.post(
                "/api/sessions",
                json=dict(consent=True, adult=True, english=True),
            ).status_code,
            422,
        )
        self.assertEqual(
            client.post(
                "/api/sessions",
                json=dict(consent=True, adult=True, french=True),
            ).status_code,
            200,
        )
        self.assertTrue(
            client.get("/api/trial")
            .json()["stimulus"]["source"]["title"]
            .startswith("Recette de test")
        )
        client.close()

    def test_custom_analysis_counts_and_missing_full_phase(self):
        for phases in (["full"], ["titles"]):
            with self.subTest(phases=phases):
                value = copy.deepcopy(self.draft)
                value["settings"]["phases"] = phases
                pool = self.root / phases[0]
                freeze(
                    value,
                    self.baseline,
                    self.verification,
                    pool,
                    reason="Synthetic analysis test",
                )
                protocol = read_json(pool / "protocol.json")
                sessions, rows = [], []
                for i in range(2):
                    pid = "SYNTHETIC-" + str(i)
                    sessions.append(
                        dict(
                            participant_id=pid,
                            list_index=i,
                            seed=pid,
                            mode="experiment",
                            protocol_hash=digest(protocol),
                            consent_version=protocol["consent_version"],
                            profile=dict(consent=True, adult=True, english=True),
                        )
                    )
                    for j, trial in enumerate(schedule(protocol, i, pid)):
                        rows.append(
                            dict(
                                participant_id=pid,
                                **trial,
                                rating=j + 1,
                                confidence=4,
                                comment="SYNTHETIC TEST ONLY",
                                opened_at=j * 20,
                                submitted_at=j * 20 + 15
                            )
                        )
                export = dict(
                    schema="pzt-export/1.0",
                    manifest=read_json(pool / "manifest.json"),
                    protocol=protocol,
                    sessions=sessions,
                    responses=rows,
                    evidence=read_json(pool / "evidence.private.json"),
                )
                source = self.root / (phases[0] + ".json")
                write_json(source, export)
                with patch("pzt_experiment.analyze.shutil.which", return_value=None):
                    report = analyze(source, self.root / (phases[0] + "-analysis"), 100)
                self.assertEqual(report["list_counts"], [1, 1])
                self.assertEqual(report["minimum_analysis_participants"], 2)
                self.assertIsNone(report["minimum_confirmatory_participants"])
                self.assertTrue(report["status"].startswith("EXPLORATORY_"))
                self.assertEqual("primary" in report, "full" in phases)


class WorkbenchTests(unittest.TestCase):
    setUp = ConfigurationTests.setUp
    tearDown = ConfigurationTests.tearDown

    def test_auth_draft_conflict_publish_and_old_session_resume(self):
        workspace = self.root / "workbench"
        workspace.mkdir()
        atomic_json(workspace / "experience.json", self.draft)
        app = create_workbench(workspace, self.baseline, self.verification, TOKEN)
        headers = {"Authorization": "Bearer " + TOKEN}
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/settings").status_code, 401)
            state = client.get("/api/settings", headers=headers).json()
            self.assertEqual(
                client.post(
                    "/api/settings/publish",
                    headers=headers,
                    json=dict(revision="wrong", reason="Test version"),
                ).status_code,
                409,
            )
            first = client.post(
                "/api/settings/publish",
                headers=headers,
                json=dict(revision=state["revision"], reason="Première version test"),
            )
            self.assertEqual(first.status_code, 200, first.text)
            path1 = first.json()["participant_url"].rstrip("/")
            self.assertEqual(
                client.get(path1 + "/api/config").json()["total_trials"], 6
            )
            self.assertEqual(client.get(path1 + "/").status_code, 200)
            self.assertEqual(client.get(path1 + "/assets/app.js").status_code, 200)
            self.assertEqual(
                client.post(
                    path1 + "/api/sessions",
                    headers={"Origin": "http://testserver"},
                    json=dict(
                        consent=True, adult=True, english=True
                    ),
                ).status_code,
                200,
            )
            trial1 = client.get(path1 + "/api/trial").json()
            changed = copy.deepcopy(state["draft"])
            changed["settings"]["total_pairs"] = 3
            changed["settings"]["phases"] = ["full"]
            saved = client.put(
                "/api/settings",
                headers=headers,
                json=dict(revision=state["revision"], draft=changed),
            )
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(
                client.put(
                    "/api/settings",
                    headers=headers,
                    json=dict(revision=state["revision"], draft=changed),
                ).status_code,
                409,
            )
            self.assertEqual(
                client.get(path1 + "/api/config").json()["total_trials"], 6
            )
            second = client.post(
                "/api/settings/publish",
                headers=headers,
                json=dict(
                    revision=saved.json()["revision"], reason="Deuxième version test"
                ),
            )
            self.assertEqual(second.status_code, 200, second.text)
            path2 = second.json()["participant_url"].rstrip("/")
            self.assertEqual(
                client.get(path2 + "/api/config").json()["total_trials"], 3
            )
            self.assertFalse(client.get(path2 + "/api/config").json()["has_session"])
            self.assertEqual(
                client.post(
                    path2 + "/api/sessions",
                    json=dict(
                        consent=True, adult=True, english=True
                    ),
                ).status_code,
                200,
            )
            self.assertEqual(
                client.get(path1 + "/api/trial").json()["trial_id"], trial1["trial_id"]
            )
            self.assertEqual(
                client.get(path1 + "/api/admin/status", headers=headers).json()[
                    "sessions"
                ],
                1,
            )
            self.assertEqual(
                client.get(path2 + "/api/admin/status", headers=headers).json()[
                    "sessions"
                ],
                1,
            )
            with TestClient(
                create_workbench(workspace, self.baseline, self.verification, TOKEN)
            ) as restarted:
                self.assertEqual(
                    restarted.get(path1 + "/api/admin/status", headers=headers).json()[
                        "sessions"
                    ],
                    1,
                )

    def test_external_file_edit_and_cross_origin(self):
        workspace = self.root / "files"
        workspace.mkdir()
        atomic_json(workspace / "experience.json", self.draft)
        with TestClient(
            create_workbench(workspace, self.baseline, self.verification, TOKEN)
        ) as client:
            headers = {"Authorization": "Bearer " + TOKEN}
            previous = client.get("/api/settings", headers=headers).json()["revision"]
            self.draft["settings"]["title"] = "Modification depuis le fichier"
            atomic_json(workspace / "experience.json", self.draft)
            current = client.get("/api/settings", headers=headers).json()
            self.assertNotEqual(previous, current["revision"])
            self.assertEqual(
                current["draft"]["settings"]["title"], "Modification depuis le fichier"
            )
            self.assertEqual(
                client.put(
                    "/api/settings",
                    headers={**headers, "Origin": "https://untrusted.invalid"},
                    json={},
                ).status_code,
                403,
            )


if __name__ == "__main__":
    unittest.main()
