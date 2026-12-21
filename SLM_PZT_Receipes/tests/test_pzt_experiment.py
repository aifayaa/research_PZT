"""Synthetic fixtures exercise the instrument; they are never human evidence."""

import json
import tempfile
import unittest
from unittest.mock import patch
from collections import Counter
from pathlib import Path

from fastapi.testclient import TestClient

from pzt_experiment.analyze import analyze, primary
from pzt_experiment.build_pool import balanced_lists, distinct, eligible
from pzt_experiment.io import digest, file_hash, instrument_hash, read_json, write_json
from pzt_experiment.schema import ExperimentProtocol, PairModelEvidence
from pzt_experiment.server import create_app, load_pool, schedule


TOKEN = "synthetic-test-key-not-a-real-secret-123456789"
GOVERNANCE = dict(
    approved=True,
    controller="TEST ONLY",
    contact="test.invalid",
    retention_days=7,
    consent_text="Synthetic fixture",
    ethics_review="TEST",
    corpus_rights_review="TEST",
)


def fixture_pool(path):
    path.mkdir()
    stimuli, evidence = [], []
    for i in range(90):
        pair_id = f"fixture-{i:03d}"
        stimuli.append(
            dict(
                pair_id=pair_id,
                source=dict(
                    recipe_id=f"a{i}",
                    title=f"Synthetic source {i}",
                    ingredients=["source ingredient"],
                    instructions=["Mix source."],
                ),
                target=dict(
                    recipe_id=f"b{i}",
                    title=f"Synthetic target {i}",
                    ingredients=["target ingredient"],
                    instructions=["Bake target."],
                ),
            )
        )
        evidence.append(
            PairModelEvidence(
                pair_id=pair_id,
                bucket=["strong", "low", "random"][i // 30],
                structural_switch_count=i + 1,
                structural_switch_ratio=(i + 1) / 90,
                parameter_change_count=1,
                preserved_elements=1,
                low_confidence_projections=0,
                replay_equivalent=True,
                v5_ranking_key=[i + 1],
                retrieved_rank_percentile=None if i >= 60 else i / 60,
                script={},
                formulation="Synthetic test script; not model evidence.",
            ).model_dump()
        )
    protocol = ExperimentProtocol(
        lists=balanced_lists(evidence, "fixture")
    ).model_dump()
    for name, value in (
        ("stimuli.json", stimuli),
        ("evidence.private.json", evidence),
        ("protocol.json", protocol),
    ):
        write_json(path / name, value)
    manifest = dict(
        protocol_hash=digest(protocol),
        baseline_report_sha256="fixture",
        baseline_reproducible=True,
        instrument_sha256=instrument_hash(),
        artifacts={
            n: file_hash(path / n)
            for n in ("stimuli.json", "evidence.private.json", "protocol.json")
        },
    )
    write_json(path / "manifest.json", manifest)
    return protocol


class InstrumentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.pool = self.root / "pool"
        self.protocol = fixture_pool(self.pool)
        self.clock = 1000.0
        self.database = self.root / "debug.sqlite3"
        self.app = create_app(self.pool, self.database, TOKEN, now=lambda: self.clock)
        self.client = TestClient(self.app)
        self.headers = {"Authorization": "Bearer " + TOKEN}

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def enroll(self, client=None):
        response = (client or self.client).post(
            "/api/sessions",
            json=dict(consent=True, adult=True, english=True, cooking_experience=3),
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def answer(self):
        trial = self.client.get("/api/trial").json()
        self.clock += 1
        value = dict(trial_id=trial["trial_id"], rating=4, confidence=5, comment="")
        response = self.client.post("/api/responses", json=value)
        self.assertEqual(response.status_code, 200, response.text)
        return value

    def test_balanced_deterministic_schedule(self):
        _, protocol, _, evidence = load_pool(self.pool)
        for i in range(6):
            trials = schedule(protocol, i, "same-seed")
            self.assertEqual(trials, schedule(protocol, i, "same-seed"))
            self.assertEqual(len({r["trial_id"] for r in trials}), 45)
            for phase in protocol["phases"]:
                self.assertEqual(
                    Counter(
                        evidence[r["pair_id"]]["bucket"]
                        for r in trials
                        if r["phase"] == phase
                    ),
                    dict(strong=5, low=5, random=5),
                )
        self.assertNotEqual(schedule(protocol, 0, "one"), schedule(protocol, 0, "two"))

    def test_pair_major_schedule_keeps_each_information_sequence_together(self):
        protocol = {
            **self.protocol,
            "phases": ["ingredients", "full"],
            "trial_order": "pair-major/1.0",
        }
        trials = schedule(protocol, 0, "same-seed")
        self.assertEqual(len(trials), 30)
        self.assertEqual(trials, schedule(protocol, 0, "same-seed"))
        self.assertNotEqual(trials, schedule(protocol, 0, "other-seed"))
        for index in range(0, len(trials), 2):
            self.assertEqual(trials[index]["phase"], "ingredients")
            self.assertEqual(trials[index + 1]["phase"], "full")
            self.assertEqual(trials[index]["pair_id"], trials[index + 1]["pair_id"])
        self.assertEqual({trial["phase"] for trial in trials}, {"ingredients", "full"})

    def test_unknown_schedule_strategy_fails_early(self):
        with self.assertRaisesRegex(ValueError, "Unknown trial order"):
            schedule({**self.protocol, "trial_order": "invented"}, 0, "seed")

    def test_tamper_fails_closed(self):
        (self.pool / "stimuli.json").write_text("[]")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            load_pool(self.pool)

    def test_no_private_data_or_future_phase_in_participant_api(self):
        self.enroll()
        value = self.client.get("/api/trial").json()
        self.assertEqual(set(value["stimulus"]["source"]), {"title"})
        self.assertNotIn("bucket", json.dumps(value))
        self.assertNotIn("structural_switch", json.dumps(value))
        for path in [
            "/api/admin/export",
            "/api/admin/pool",
            "/api/admin/recipes",
            "/assets/../evidence.private.json",
        ]:
            self.assertIn(self.client.get(path).status_code, (401, 404))
        self.assertNotIn("lists", self.client.get("/api/config").json())

    def test_timing_idempotence_and_conflict(self):
        self.enroll()
        trial = self.client.get("/api/trial").json()
        value = dict(trial_id=trial["trial_id"], rating=3, confidence=4)
        self.assertEqual(
            self.client.post("/api/responses", json=value).status_code, 425
        )
        self.clock += 0.2
        self.assertEqual(
            self.client.post("/api/responses", json=value).status_code, 200
        )
        self.assertTrue(
            self.client.post("/api/responses", json=value).json()["duplicate"]
        )
        self.assertEqual(
            self.client.post("/api/responses", json={**value, "rating": 2}).status_code,
            409,
        )
        self.assertEqual(self.client.get("/api/session").json()["completed"], 1)

    def test_reload_does_not_reset_timing_or_skip_trial(self):
        self.enroll()
        a = self.client.get("/api/trial").json()
        self.clock += 0.2
        b = self.client.get("/api/trial").json()
        self.assertEqual(a["trial_id"], b["trial_id"])
        self.assertEqual(b["remaining_delay_ms"], 0)
        self.assertEqual(
            self.client.post(
                "/api/responses",
                json=dict(trial_id="full:fixture-001", rating=3, confidence=3),
            ).status_code,
            409,
        )

    def test_recovery_and_withdrawal(self):
        session = self.enroll()
        self.answer()
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/session").status_code, 401)
        self.assertEqual(
            self.client.post(
                "/api/recover", json=dict(recovery_code=session["recovery_code"])
            ).status_code,
            200,
        )
        self.assertEqual(self.client.get("/api/session").json()["completed"], 1)
        self.assertTrue(self.client.delete("/api/session").json()["responses_deleted"])
        self.assertEqual(
            self.client.get("/api/admin/export", headers=self.headers).json()[
                "responses"
            ],
            [],
        )
        self.assertEqual(
            self.client.post(
                "/api/recover", json=dict(recovery_code=session["recovery_code"])
            ).status_code,
            401,
        )

    def test_enrollment_eligibility_and_no_client_debug_override(self):
        for field in ("consent", "adult", "english"):
            value = dict(consent=True, adult=True, english=True, cooking_experience=3)
            value[field] = False
            self.assertEqual(
                self.client.post("/api/sessions", json=value).status_code, 422
            )
        self.assertEqual(
            self.client.post(
                "/api/sessions",
                json=dict(
                    consent=True,
                    adult=True,
                    english=True,
                    cooking_experience=3,
                    mode="experiment",
                ),
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.get("/api/config?debug=0&mode=experiment").json()["mode"],
            "debug",
        )

    def test_strict_ratings(self):
        self.enroll()
        trial = self.client.get("/api/trial").json()
        self.clock += 1
        for rating in (0, 7, True, "3", 3.5):
            self.assertEqual(
                self.client.post(
                    "/api/responses",
                    json=dict(trial_id=trial["trial_id"], rating=rating, confidence=4),
                ).status_code,
                422,
            )

    def test_complete_45_trials_blinding_and_export(self):
        self.enroll()
        for i in range(45):
            trial = self.client.get("/api/trial").json()
            fields = set(trial["stimulus"]["source"])
            self.assertEqual(
                fields,
                (
                    {"title"}
                    if i < 15
                    else (
                        {"title", "ingredients"}
                        if i < 30
                        else {"title", "ingredients", "instructions"}
                    )
                ),
            )
            self.answer()
        self.assertTrue(self.client.get("/api/trial").json()["done"])
        export = self.client.get("/api/admin/export", headers=self.headers).json()
        self.assertEqual(len(export["responses"]), 45)
        self.assertNotIn("token_hash", json.dumps(export))
        csv = self.client.get("/api/admin/export?format=csv", headers=self.headers).text
        for key in (
            "profile",
            "mode",
            "protocol_hash",
            "consent_at",
            "structural_switch_ratio",
        ):
            self.assertIn(key, csv.splitlines()[0])
        path = self.root / "export.json"
        write_json(path, export)
        report = analyze(path, self.root / "analysis", 100)
        self.assertEqual(report["status"], "INSUFFICIENT_HUMAN_DATA")
        self.assertEqual(report["exclusions"]["debug_or_nonexperiment"], 1)

    def test_balanced_enrollment_and_duplicate_cookie(self):
        self.enroll()
        self.assertEqual(
            self.client.post(
                "/api/sessions",
                json=dict(consent=True, adult=True, english=True, cooking_experience=3),
            ).status_code,
            409,
        )
        for i in range(11):
            with TestClient(self.app) as client:
                self.enroll(client)
        status = self.client.get("/api/admin/status", headers=self.headers).json()
        self.assertEqual(status["list_counts"], [2] * 6)
        self.assertEqual(status["complete_list_counts"], [0] * 6)

    def test_restart_binding_and_experiment_governance(self):
        self.enroll()
        self.answer()
        create_app(self.pool, self.database, TOKEN, now=lambda: self.clock)
        with self.assertRaisesRegex(ValueError, "governance"):
            create_app(self.pool, self.root / "real.sqlite3", TOKEN, mode="experiment")
        with self.assertRaisesRegex(ValueError, "different mode"):
            create_app(
                self.pool,
                self.database,
                TOKEN,
                mode="experiment",
                governance=GOVERNANCE,
            )

    def test_experiment_delay_cannot_be_bypassed_in_url(self):
        client = TestClient(
            create_app(
                self.pool,
                self.root / "real.sqlite3",
                TOKEN,
                mode="experiment",
                governance=GOVERNANCE,
                now=lambda: self.clock,
            )
        )
        self.enroll(client)
        trial = client.get("/api/trial?debug=1").json()
        self.assertEqual(trial["remaining_delay_ms"], 2000)
        self.clock += 0.2
        self.assertEqual(
            client.post(
                "/api/responses",
                json=dict(trial_id=trial["trial_id"], rating=4, confidence=4),
            ).status_code,
            425,
        )
        client.close()

    def test_cross_origin_write_refused(self):
        response = self.client.post(
            "/api/sessions",
            headers={"Origin": "https://untrusted.invalid"},
            json=dict(consent=True, adult=True, english=True, cooking_experience=3),
        )
        self.assertEqual(response.status_code, 403)

    def test_database_private_permissions(self):
        self.assertEqual(self.database.stat().st_mode & 0o777, 0o600)

    def test_code_change_requires_new_pool(self):
        with patch(
            "pzt_experiment.server.instrument_hash", return_value="changed-code"
        ):
            with self.assertRaisesRegex(ValueError, "Instrument code changed"):
                load_pool(self.pool)

    def test_running_server_uses_frozen_asset_bytes(self):
        expected = self.client.get("/assets/app.js").content
        with patch.object(
            Path, "read_bytes", side_effect=AssertionError("Unexpected live asset read")
        ):
            self.assertEqual(self.client.get("/assets/app.js").content, expected)
            self.assertEqual(self.client.get("/").status_code, 200)


class AnalysisTests(unittest.TestCase):
    def test_complete_synthetic_export_exercises_analysis_without_claiming_humans(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pool = root / "pool"
            protocol = fixture_pool(pool)
            sessions = []
            rows = []
            for i in range(24):
                pid = f"SYNTHETIC-{i}"
                seed = f"fixture-{i}"
                clock = 1000 + i * 1000
                sessions.append(
                    dict(
                        participant_id=pid,
                        list_index=i % 6,
                        seed=seed,
                        mode="experiment",
                        protocol_hash=digest(protocol),
                        consent_version=protocol["consent_version"],
                        consent_at=clock,
                        profile=dict(
                            consent=True, adult=True, english=True, cooking_experience=3
                        ),
                    )
                )
                for trial in schedule(protocol, i % 6, seed):
                    clock += 20
                    rows.append(
                        dict(
                            participant_id=pid,
                            **trial,
                            rating=6 - int(trial["pair_id"].split("-")[1]) // 18,
                            confidence=4,
                            comment="SYNTHETIC TEST ONLY",
                            opened_at=clock - 15,
                            submitted_at=clock,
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
            path = root / "synthetic-export.json"
            write_json(path, export)
            with patch("pzt_experiment.analyze.shutil.which", return_value=None):
                report = analyze(path, root / "analysis", 100)
            self.assertEqual(report["status"], "PARTIAL_ANALYSIS_ORDINAL_BLOCKED")
            self.assertEqual(report["included_complete_experiment_participants"], 24)
            self.assertTrue(report["primary_direction_supported"])
            self.assertEqual(
                report["ordinal_bucket_test"]["status"], "BLOCKED_MISSING_R"
            )
            export["responses"].append(dict(rows[0]))
            write_json(root / "duplicate.json", export)
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                analyze(root / "duplicate.json", root / "bad-analysis", 100)

    def test_crossed_bootstrap_direction_and_determinism(self):
        rows = []
        sessions = {}
        evidence = {f"p{i}": dict(structural_switch_ratio=i / 90) for i in range(90)}
        for participant in range(24):
            pid = f"s{participant}"
            list_index = participant % 6
            sessions[pid] = dict(list_index=list_index)
            for pair in range(list_index * 15, (list_index + 1) * 15):
                rows.append(
                    dict(participant_id=pid, pair_id=f"p{pair}", rating=6 - pair // 18)
                )
        a = primary(rows, evidence, sessions, iterations=100)
        b = primary(rows, evidence, sessions, iterations=100)
        self.assertEqual(a, b)
        self.assertLess(a["spearman_rho"], -0.9)
        self.assertLess(a["cluster_bootstrap_95_interval"][1], 0)

    def test_constant_outcome_is_not_significance(self):
        rows = [dict(participant_id="s", pair_id=f"p{i}", rating=3) for i in range(15)]
        evidence = {f"p{i}": dict(structural_switch_ratio=i / 15) for i in range(15)}
        result = primary(rows, evidence, {"s": dict(list_index=0)}, iterations=100)
        self.assertIsNone(result["spearman_rho"])
        self.assertIsNone(result["cluster_bootstrap_95_interval"])


if __name__ == "__main__":
    unittest.main()
