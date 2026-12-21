"""Real SQLite admission controls; only the external Turnstile provider is mocked."""
import secrets
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from fastapi import HTTPException

from deploy.chart.public_entry_release import enable_public_entry
from pzt_experiment.cloud_store import CloudStore
from pzt_experiment.shared_access import SharedAccess


class PublicAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CloudStore(Path(self.temp.name), 'synthetic-test-only-secret')
        self.config = {'shared_access': {'site_key': 'synthetic', 'hostname': 'example.invalid'},
                       'turnstile_secret': 'synthetic-secret'}
        self.access = SharedAccess(self.store, self.config)
        self.store.register_study('qa-one', 'qa')
        with self.store.db() as db:
            db.execute("UPDATE studies SET state='open' WHERE id='qa-one'")

    def tearDown(self):
        self.temp.cleanup()

    def campaign(self, public=True, capacity=None, study='qa-one'):
        return self.access.create('admin', {'study': study, 'days': None,
                                          'capacity': capacity, 'public_entry': public}, True)

    def join(self, campaign, browser=None, cookie=''):
        return self.access.join_public(campaign['id'], browser or secrets.token_urlsafe(32), cookie, True)

    def count(self, table):
        with self.store.db() as db:
            return db.execute('SELECT count(*) FROM '+table).fetchone()[0]

    def test_existing_private_campaign_is_never_published_implicitly(self):
        private = self.campaign(public=False)
        with self.assertRaises(HTTPException):
            self.access.public_configuration(True)
        with self.assertRaises(HTTPException):
            self.join(private)
        SharedAccess(self.store, self.config)
        self.assertFalse(self.access.list()[0]['public_entry'])
        self.assertEqual(self.count('accounts'), 0)

    def test_public_admission_is_individual_non_admin_and_has_no_email(self):
        campaign = self.campaign()
        self.assertNotIn('code', campaign)
        self.assertEqual(self.access.public_configuration(True), {'campaign': campaign['id']})
        a, b = self.join(campaign), self.join(campaign)
        first = self.store.participant_identity(a['cookie'])
        second = self.store.participant_identity(b['cookie'])
        self.assertNotEqual(first['sub'], second['sub'])
        self.assertFalse(first['admin'])
        self.assertEqual(first['email'], '')
        self.assertEqual(first['study'], 'qa-one')
        self.assertEqual(self.count('shared_members'), 2)
        self.assertFalse((Path(self.temp.name)/'workbench').exists(), 'Admission does not create experiment responses or consent')

    def test_same_browser_resumes_after_participant_cookie_loss_even_at_capacity(self):
        campaign = self.campaign(capacity=1)
        browser = secrets.token_urlsafe(32)
        first = self.join(campaign, browser)
        second = self.join(campaign, browser, first['cookie'])
        self.assertEqual(first['cookie'], second['cookie'])
        original_sub = self.store.participant_identity(second['cookie'])['sub']
        third = self.join(campaign, browser)
        self.assertEqual(original_sub, self.store.participant_identity(third['cookie'])['sub'])
        self.assertEqual(self.access.list()[0]['admitted'], 1)
        with self.assertRaises(HTTPException):
            self.join(campaign)

    def test_closing_admissions_preserves_existing_identity(self):
        campaign = self.campaign()
        first = self.join(campaign)
        self.access.close('admin', campaign['id'])
        with self.assertRaises(HTTPException): self.join(campaign)
        with self.assertRaises(HTTPException): self.access.public_configuration(True)
        self.assertEqual(self.store.participant_identity(first['cookie'])['study'], 'qa-one')

    def test_rotation_requires_reloading_campaign_and_preserves_browser_identity(self):
        original = self.campaign()
        browser = secrets.token_urlsafe(32)
        first = self.join(original, browser)
        sub = self.store.participant_identity(first['cookie'])['sub']
        replacement = self.campaign()
        with self.assertRaises(HTTPException): self.join(original)
        resumed = self.join(replacement, browser)
        self.assertEqual(self.store.participant_identity(resumed['cookie'])['sub'], sub)
        self.assertEqual(self.count('accounts'), 1)

    def test_expired_campaign_closed_study_and_research_are_rejected(self):
        campaign = self.campaign()
        with self.store.db() as db: db.execute('UPDATE shared_campaigns SET expires=0')
        with self.assertRaises(HTTPException): self.join(campaign)
        with self.store.db() as db:
            db.execute('UPDATE shared_campaigns SET expires=-1')
            db.execute("UPDATE studies SET state='closed'")
        with self.assertRaises(HTTPException): self.join(campaign)
        with self.store.db() as db: db.execute("UPDATE studies SET state='open',kind='research'")
        with self.assertRaises(HTTPException): self.join(campaign)
        self.assertEqual(self.count('accounts'), 0)

    def test_multiple_public_campaigns_are_rejected_without_selecting_latest(self):
        original = self.campaign()
        self.store.register_study('qa-two', 'qa')
        with self.store.db() as db: db.execute("UPDATE studies SET state='open' WHERE id='qa-two'")
        with self.assertRaises(HTTPException) as error: self.campaign(study='qa-two')
        self.assertEqual(error.exception.status_code, 409)
        private = self.campaign(public=False, study='qa-two')
        with self.store.db() as db: db.execute('UPDATE shared_campaigns SET public_entry=1 WHERE id=?', (private['id'],))
        with self.assertRaises(HTTPException): self.join(original)
        self.assertEqual(self.count('accounts'), 0)

    def test_tampered_campaign_and_malformed_mode_are_rejected(self):
        self.campaign()
        for invalid in (None, '', [], '0'*32):
            with self.assertRaises(HTTPException): self.access.join_public(invalid, 'browser', '', True)
        for invalid in ('false', 0, 1, None):
            with self.assertRaises(HTTPException):
                self.access.create('admin', {'study': 'qa-one', 'days': None, 'capacity': None, 'public_entry': invalid}, True)
        self.assertEqual(self.count('accounts'), 0)

    def test_concurrent_admissions_enforce_capacity(self):
        campaign = self.campaign(capacity=1)
        def attempt(_):
            try:
                self.join(campaign)
                return 200
            except HTTPException as error:
                return error.status_code
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(attempt, range(4)))
        self.assertEqual(sorted(results), [200, 403, 403, 403])
        self.assertEqual(self.access.list()[0]['admitted'], 1)

    def test_antibot_checks_binding_provider_success_and_replay(self):
        browser = secrets.token_urlsafe(32)
        valid = dict(success=True, hostname='chart.example.invalid', action='chart_join', cdata=self.access.keyed(browser))
        for forged in ({'success': False}, {'hostname': 'other.invalid'}, {'action': 'other'}, {'cdata': 'other-browser'}):
            with patch('pzt_experiment.shared_access.httpx.post', return_value=Mock(json=lambda: dict(valid, **forged))):
                with self.assertRaises(HTTPException): self.access.verify(secrets.token_urlsafe(32), browser)
        proof = secrets.token_urlsafe(32)
        with patch('pzt_experiment.shared_access.httpx.post', return_value=Mock(json=lambda: valid)) as provider:
            self.access.verify(proof, browser)
            with self.assertRaises(HTTPException): self.access.verify(proof, browser)
            self.assertEqual(provider.call_count, 1)
        with patch('pzt_experiment.shared_access.httpx.post', side_effect=httpx.ReadTimeout('outage')):
            with self.assertRaises(HTTPException) as error: self.access.verify('new-proof', browser)
            self.assertEqual(error.exception.status_code, 503)

    def test_rate_limit_survives_access_object_restart(self):
        for _ in range(10): self.access.throttle('browser', 'peer')
        with self.assertRaises(HTTPException) as error:
            SharedAccess(self.store, self.config).throttle('browser', 'peer')
        self.assertEqual(error.exception.status_code, 429)

    def test_explicit_upgrade_preserves_existing_identity_counters_and_code(self):
        private = self.campaign(public=False, capacity=3)
        browser = secrets.token_urlsafe(32)
        first = self.access.join(private['code'], browser, '', True)
        with self.store.db() as db:
            before = dict(db.execute('SELECT * FROM shared_campaigns').fetchone())
            members = [tuple(row) for row in db.execute('SELECT * FROM shared_members')]
        result = enable_public_entry(self.store, private['id'], 'qa-one')
        self.assertEqual(result['admitted'], 1)
        self.assertEqual(result['capacity'], 3)
        with self.store.db() as db:
            self.assertEqual(dict(db.execute('SELECT * FROM shared_campaigns').fetchone()), dict(before, public_entry=1))
            self.assertEqual([tuple(row) for row in db.execute('SELECT * FROM shared_members')], members)
        resumed = self.join(private, browser, first['cookie'])
        self.assertEqual(resumed['cookie'], first['cookie'])
        self.assertEqual(self.access.join(private['code'], browser, first['cookie'], True)['cookie'], first['cookie'])

    def test_upgrade_rejects_wrong_campaign_or_research_without_changes(self):
        private = self.campaign(public=False)
        with self.assertRaises(ValueError): enable_public_entry(self.store, private['id'], 'wrong-study')
        with self.store.db() as db: db.execute("UPDATE studies SET kind='research'")
        with self.assertRaises(ValueError): enable_public_entry(self.store, private['id'], 'qa-one')
        self.assertFalse(self.access.list()[0]['public_entry'])

    def test_legacy_database_migration_defaults_all_campaigns_to_private(self):
        private = self.campaign(public=False)
        with self.store.db() as db: db.execute('ALTER TABLE shared_campaigns DROP COLUMN public_entry')
        upgraded = SharedAccess(self.store, self.config)
        self.assertFalse(upgraded.list()[0]['public_entry'])
        with self.assertRaises(HTTPException): upgraded.public_configuration(True)
        self.assertEqual(upgraded.join(private['code'], 'existing-browser', '', True)['study'], 'qa-one')


if __name__ == '__main__':
    unittest.main()
