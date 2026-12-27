"""Cross-cohort resumption, admission and scientific export regression."""
import csv
import io
import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from fastapi.testclient import TestClient
from deploy.chart import research_release, source_first_release
from pzt_experiment.example_summary import summarize
from pzt_experiment.cloud import BASE, PARTICIPANT_COOKIE, create_cloud
from pzt_experiment.configuration import SOURCE_FIRST_QUESTION
from pzt_experiment.io import read_json, write_json, digest, instrument_hash
from pzt_experiment.shared_access import SharedAccess
from tests.test_chart_research_release import fixture
from tests import test_pzt_shared_access


class SourceFirstReleaseTests(unittest.TestCase):
    def test_interrupted_and_new_participation_use_separate_questions_and_exports(self):
        with fixture(test_pzt_shared_access.SharedAccessTests) as f:
            qa, _ = f.campaign()
            access = SharedAccess(f.store, f.config)
            access.create("tester", dict(study=qa, days=None, capacity=None, public_entry=True), True)
            f.config.update(collection_mode="research", research_controller="Synthetic institution",
                            research_contact="test@example.invalid")
            governance = dict(approved=True, controller=f.config["research_controller"], contact=f.config["research_contact"],
                              consent_text="Synthetic consent", ethics_review="Synthetic review", corpus_rights_review="Synthetic corpus",
                              lawful_basis="Synthetic fixture", retention_justification="Synthetic fixture", retention_years=3)
            draft_path = f.data / "workbench/experience.json"
            draft = read_json(draft_path)
            draft["journey"] = "example-v4"
            draft["settings"].update(phases=["ingredients", "full"], delays_seconds=dict(titles=0, ingredients=0, full=0))
            write_json(draft_path, draft)
            old = research_release.prepare(f.data, f.store, f.config, qa, governance,
                                           (datetime.now(timezone.utc)+timedelta(days=30)).isoformat(), digest(draft))
            source = old["target"]
            old_login = access.join_public(old["public_campaign"], "returning-browser", "", False)
            host = urlparse(BASE).hostname

            def participant(app, login):
                client = TestClient(app, base_url=BASE)
                client.cookies.set(PARTICIPANT_COOKIE, login["cookie"], domain=host, path="/")
                return client

            def rate(client, sid):
                url = "/etudes/"+sid+"/api/"
                headers = {"Origin": BASE, "X-Chart-CSRF":client.get("/api/account?participant=1").json()["csrf"]}
                def post(path, value):
                    res = client.post(url+path, json=value, headers=headers)
                    self.assertEqual(res.status_code, 200, res.text)
                post("sessions", dict(consent=True,adult=True,english=True))
                q = client.get(url+"questionnaire").json()
                post("questionnaire/profile", dict(answers={v["id"]:dict(status="declined",value=None) for v in q["instrument"]["fields"]},complete=True))
                post("instructions/acknowledge", {})
                trial = client.get(url+"trial").json()
                post("responses", dict(trial_id=trial["trial_id"],rating=4,confidence=5))

            with participant(create_cloud(f.config, f.store, f.provider), old_login) as client:
                rate(client, source)
            receipt = source_first_release.prepare(f.data, f.config, source, old["protocol_hash"], instrument_hash(), governance)
            target = receipt["target"]
            app = create_cloud(f.config, f.store, f.provider)
            recovered = access.join_public(receipt["campaign"], "returning-browser", "", False)
            self.assertEqual(recovered["study"], source)
            with participant(app, recovered) as returning:
                self.assertEqual(returning.get("/api/account?participant=1").json()["resume_study"], source)
                state = returning.get("/etudes/"+source+"/api/trial").json()
                self.assertEqual((state["completed"],state["phase"]), (1,"full"))
                self.assertEqual(returning.get("/etudes/"+target+"/api/config").status_code,403)
            new = access.join_public(receipt["campaign"], "new-browser", "", False)
            self.assertEqual(new["study"], target)
            with participant(app, new) as fresh:
                self.assertEqual(fresh.get("/etudes/"+target+"/api/config").json()["question"], SOURCE_FIRST_QUESTION)
                rate(fresh, target)
                api = "/etudes/"+target+"/api/"
                headers = {"Origin": BASE, "X-Chart-CSRF":fresh.get("/api/account?participant=1").json()["csrf"]}
                while True:
                    trial = fresh.get(api+"trial").json()
                    if trial["done"]:
                        break
                    result = fresh.post(api+"responses", json=dict(trial_id=trial["trial_id"],rating=3,confidence=5), headers=headers)
                    self.assertEqual(result.status_code, 200, result.text)
                familiarity_ids = [r["recipe_id"] for r in fresh.get(api+"questionnaire").json()["recipes"]]
                remembered = familiarity_ids[0]
                result = fresh.post(api+"questionnaire/familiarity", json=dict(recipe_id=remembered,answer="never"), headers=headers)
                self.assertEqual(result.status_code, 200, result.text)
            with TestClient(app, base_url=BASE) as admin:
                admin.cookies.update(f.client.cookies)
                for sid, campaign, direction, role_a in [(source,old["public_campaign"],"B_to_A","target"),(target,receipt["campaign"],"A_to_B","source")]:
                    data = admin.get("/etudes/"+sid+"/api/admin/export").json()
                    self.assertEqual(len(data["sessions"]), 1)
                    self.assertEqual(len(data["responses"]), 1 if sid == source else len(data["protocol"]["lists"][0])*2)
                    exported = admin.get("/etudes/"+sid+"/api/admin/export?format=csv")
                    csv_rows = list(csv.DictReader(io.StringIO(exported.text)))
                    self.assertEqual({r["campaign_id"] for r in csv_rows}, {campaign})
                    if sid == source:
                        old_pairs = {p["pair_id"]:p for p in data["stimuli"]}
                        original_lists = data["protocol"]["lists"]
                    if sid == target:
                        assigned = original_lists[data["sessions"][0]["list_index"]]
                        original_order = dict.fromkeys(old_pairs[p][r]["recipe_id"] for p in assigned for r in ("source","target"))
                        self.assertEqual(familiarity_ids, list(original_order))
                        for role in ("source","target"):
                            for item in csv_rows:
                                self.assertEqual(item["familiarity_"+role], "never" if item[role+"_recipe_id"] == remembered else "")
                    summary = summarize(data)
                    self.assertEqual(summary["phases"]["ingredients"]["ratings"], 1 if sid == source else len(data["protocol"]["lists"][0]))
                    self.assertEqual(summary["direction"], direction)
                    row = data["responses"][0]
                    self.assertEqual((row["study_id"],row["campaign_id"],row["direction"]), (sid,campaign,direction))
                    self.assertEqual(row["recipe_a_id"],row[role_a+"_recipe_id"])
                    row["direction"] = "opposite"
                    with self.assertRaisesRegex(ValueError, "different study"):
                        summarize(data)
