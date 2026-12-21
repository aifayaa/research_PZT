"""Synthetic QA only. Actual instrument/SQLite; provider and S3 isolated at I/O boundary."""
import base64
import copy
import io
import json
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import HTTPException
from fastapi.testclient import TestClient

from pzt_experiment.cloud import BASE, COOKIE, STATE_COOKIE, create_cloud, safe_next
from pzt_experiment.cloud_auth import setup_mfa, totp, verify_mfa
from pzt_experiment.cloud_ops import backup_all, deadline, delete_subject, restore
from pzt_experiment.cloud_store import CloudStore
from pzt_experiment.configuration import freeze
from pzt_experiment.io import write_json
from tests.test_pzt_configuration import corpus


class MemoryS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **kwargs):
        self.objects[Key] = Body.read() if hasattr(Body, "read") else Body

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}

    def get_paginator(self, name):
        return self

    def paginate(self, Bucket, Prefix):
        return [{"Contents": [{"Key": key} for key in self.objects if key.startswith(Prefix)]}]


class CloudTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.baseline, cls.verification, cls.draft = corpus(cls.root)
        cls.seed = cls.root / "seed"
        freeze(cls.draft, cls.baseline, cls.verification, cls.seed, reason="Synthetic QA")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.case = tempfile.TemporaryDirectory(dir=self.root)
        self.data = Path(self.case.name) / "data"
        self.s3 = MemoryS3()
        self.config = dict(data=str(self.data), secret="synthetic-test-secret-not-production-0001", region="eu-west-3", pool="synthetic", client="synthetic", domain="https://example.invalid", client_secret="synthetic", admin_email="owner@example.invalid", bucket="synthetic", baseline=str(self.baseline), verification=str(self.verification), seed_pool=str(self.seed), s3_client=self.s3)
        self.store = CloudStore(self.data, self.config["secret"])
        self.provider = Mock()
        self.provider.identity.side_effect = lambda u: dict(u, admin=u["sub"] == "admin", tester=u["sub"] in ("admin", "tester", "tester2"))
        self.provider.authorization_url.return_value = "https://example.invalid/login"
        self.provider.domain = "https://example.invalid"
        self.provider.cache = {}
        self.provider.pool = "synthetic"
        self.app = create_cloud(self.config, self.store, self.provider)
        write_json(self.data / "workbench" / "experience.json", self.draft)
        self.client = TestClient(self.app, base_url=BASE)
        self.authenticate("admin", mfa=True)

    def tearDown(self):
        self.client.close()
        self.case.cleanup()

    def authenticate(self, sub, mfa=False):
        cookie = self.store.issue_login({"sub":sub,"cognito:username":sub,"email":sub+"@example.invalid","exp":time.time()+3600}, {"refresh_token":"SYNTHETIC"})
        if mfa:
            with self.store.db() as db:
                db.execute("UPDATE logins SET mfa_verified=1 WHERE hash=?", (self.store.digest(cookie),))
        self.client.cookies.set(COOKIE, cookie)
        self.user = self.store.login(cookie)
        self.headers = {"Origin":BASE,"X-Chart-CSRF":self.user["csrf"]}
        return cookie

    def publish(self, kind="qa"):
        state = self.client.get("/api/settings").json()
        result = self.client.post("/api/settings/publish", json={"revision":state["revision"],"reason":"Synthetic QA boundary test", "kind":kind}, headers=self.headers)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()["version"]["id"]

    def open(self, sid):
        result = self.client.post("/api/management/studies/"+sid+"/state", json={"state":"open","closes_at":datetime.fromtimestamp(time.time()+3600, timezone.utc).isoformat()}, headers=self.headers)
        self.assertEqual(result.status_code, 200, result.text)

    def invite(self, sid):
        return self.client.post("/api/management/invitations", json={"study":sid,"days":1}, headers=self.headers).json()["code"]

    def redeem(self, code):
        return self.client.post("/api/invitations/redeem", json={"code":code}, headers=self.headers)

    def enroll(self, sid):
        result = self.client.post("/etudes/"+sid+"/api/sessions", json=dict(consent=True,adult=True,english=True), headers=self.headers)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["account_resume"])

    def test_public_private_host_and_csrf_boundaries(self):
        self.assertEqual(self.client.get("/", headers={"Host":"evil.invalid"}).status_code,400)
        self.assertEqual(self.client.put("/api/settings", json={}).status_code,403)
        self.assertEqual(self.client.put("/api/settings", json={}, headers={"Origin":BASE}).status_code,403)
        self.client.cookies.clear()
        for url in ("/", "/compte", "/confidentialite", "/assets/cloud-client.js", "/assets/icons.js"):
            self.assertEqual(self.client.get(url).status_code,200)
        for url in ("/api/settings", "/api/management"):
            self.assertEqual(self.client.get(url,headers={"Authorization":"Bearer "+self.config["secret"]}).status_code,401)
        self.assertEqual(self.client.request("DELETE", "/api/account", json={"confirmation":"SUPPRIMER"}, headers={"Origin":BASE}).status_code,401)
        self.assertEqual(self.client.post("/internal/maintenance", headers={"Origin":BASE,"X-Chart-Ops":self.config["secret"]}).status_code,404)

    def test_admin_email_access_bundle_and_recent_auth(self):
        self.authenticate("ordinary")
        self.assertEqual(self.client.get("/api/settings").status_code,403)
        self.assertEqual(self.client.get("/assets/settings.js").status_code,403)
        self.authenticate("admin")
        self.assertEqual(self.client.get("/api/settings").status_code,200)
        self.assertEqual(self.client.get("/assets/settings.js").status_code,200)
        self.assertEqual(self.client.post("/api/account/mfa/setup",headers=self.headers).status_code,404)
        with self.store.db() as db:
            db.execute("UPDATE logins SET authenticated_at=0")
        self.assertEqual(self.client.get("/api/settings").status_code,200)
        self.assertEqual(self.client.post("/api/management/backup",json={},headers=self.headers).status_code,428)

    def test_totp_rfc6238_vector(self):
        self.assertEqual(totp(base64.b32encode(b"12345678901234567890").decode(), 1), "287082")

    def test_oauth_state_nonce_storage_one_use(self):
        self.assertEqual(safe_next("//evil.invalid"), "/compte")
        self.assertEqual(safe_next("/admin?next=https://evil.invalid"), "/compte")
        state = self.store.issue_oauth({"nonce":"SYNTHETIC","verifier":"SYNTHETIC"})
        self.client.cookies.set(STATE_COOKIE, state)
        self.assertEqual(self.client.get("/auth/callback?code=x&state=wrong", follow_redirects=False).status_code,303)
        self.assertEqual(self.store.consume_oauth(state)["nonce"],"SYNTHETIC")
        with self.assertRaises(HTTPException):
            self.store.consume_oauth(state)

    def test_real_collection_closed_without_governance(self):
        sid = self.publish("research")
        self.assertEqual(self.client.get("/etudes/"+sid+"/api/config").status_code,403)
        result = self.client.post("/api/management/studies/"+sid+"/state", json={"state":"open","closes_at":datetime.fromtimestamp(time.time()+3600,timezone.utc).isoformat(),"governance":{"approved":True}},headers=self.headers)
        self.assertEqual(result.status_code,409)
        self.assertEqual(self.store.study(sid)["state"],"draft")

    def test_invitation_is_account_bound_qa_excludes_public_and_withdraws(self):
        sid = self.publish()
        self.open(sid)
        code = self.invite(sid)
        self.authenticate("ordinary")
        self.assertEqual(self.redeem(code).status_code,403)
        self.authenticate("tester")
        self.assertEqual(self.redeem(code).status_code,200)
        self.enroll(sid)
        self.assertEqual(self.client.get("/etudes/"+sid+"/api/config").json()["has_session"],True)
        self.authenticate("tester2")
        self.assertEqual(self.redeem(code).status_code,403)
        self.assertEqual(self.client.get("/etudes/"+sid+"/api/session").status_code,403)
        self.authenticate("tester")
        self.assertEqual(self.client.get("/etudes/"+sid+"/api/config").json()["has_session"],True)
        result = self.client.delete("/etudes/"+sid+"/api/session",headers=self.headers)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.client.get("/etudes/"+sid+"/api/config").status_code,403)
        with sqlite3.connect(self.data/"workbench"/"versions"/sid/"responses.sqlite3") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sessions").fetchone()[0],0)
        self.assertEqual(self.redeem(code).status_code,403)

    def test_backup_restore_replays_deletions_and_drops_logins(self):
        sid = self.publish()
        self.open(sid)
        code = self.invite(sid)
        self.authenticate("tester")
        self.redeem(code)
        self.enroll(sid)
        backup = backup_all(self.store, self.config)
        delete_subject(self.store,self.config,self.provider,"tester",sid)
        destination = Path(self.case.name)/"restored"
        report = restore(self.config,backup["key"],destination)
        self.assertEqual(report["deletions_replayed"],1)
        with sqlite3.connect(destination/"workbench"/"versions"/sid/"responses.sqlite3") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sessions").fetchone()[0],0)
        with sqlite3.connect(destination/"identity.sqlite3") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM logins").fetchone()[0],0)
        with self.assertRaises(ValueError):
            restore(self.config,backup["key"],destination)

    def test_retention_calendar_years(self):
        self.assertEqual(datetime.fromtimestamp(deadline("2028-02-29T00:00:00+00:00","research"),timezone.utc).isoformat(),"2031-02-28T00:00:00+00:00")

    def test_participant_surface_has_no_model_or_hypothesis(self):
        sid=self.publish()
        self.open(sid)
        self.redeem(self.invite(sid))
        value=self.client.get("/etudes/"+sid+"/api/config").json()
        self.assertNotIn("protocol_hash",value)
        self.assertNotIn("mode",value)
        html=self.client.get("/etudes/"+sid+"/").text
        self.assertNotIn("PZT",html)
        self.assertNotIn("transférabilité",html)
        self.assertIn("cloud-client.js",html)
        self.assertIn("icons.js",html)
        self.assertEqual(self.client.get("/etudes/"+sid+"/assets/icons.js").status_code,200)
        self.assertEqual(self.client.get("/etudes/"+sid+"/assets/settings.js").status_code,404)


if __name__ == "__main__":
    unittest.main()
