"""Synthetic fixtures exercise a second amendment without contacting providers."""
import copy
import sqlite3
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from deploy.chart.access_entry_release import REASON, RECEIPT, prepare
from deploy.chart.persistent_experience_release import prepare as make_permanent
from pzt_experiment.cloud import BASE, COOKIE, PARTICIPANT_COOKIE, create_cloud
from pzt_experiment.cloud_ops import erase_local, record_deletion
from pzt_experiment.io import digest, read_json, write_json
from pzt_experiment.server import load_pool
from tests import test_pzt_shared_access as shared_fixtures


class AccessEntryReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Reuse the real corpus/HTTP fixture without inheriting its unrelated tests.
        cls.fixture_class = type('AccessReleaseFixture', (shared_fixtures.SharedAccessTests,), {})
        cls.fixture_class.setUpClass()

    @classmethod
    def tearDownClass(cls):
        cls.fixture_class.tearDownClass()

    def setUp(self):
        self.f = self.fixture_class()
        self.f.setUp()

    def tearDown(self):
        self.f.tearDown()

    def permanent(self):
        f = self.f
        sid, campaign = f.campaign()
        f.config['persistent_experience'] = True
        receipt = make_permanent(f.data, f.store, f.config, sid)
        return sid, receipt['target'], campaign

    def test_second_amendment_preserves_progress_access_policies_and_history(self):
        f = self.f
        sid, campaign = f.campaign()
        with TestClient(f.app, base_url=BASE) as participant:
            self.assertEqual(f.join(participant, campaign['code'])[0].status_code, 200)
            identity = participant.get('/api/account?participant=1').json()
            headers = {'Origin': BASE, 'X-Chart-CSRF': identity['csrf']}
            self.assertEqual(participant.post('/etudes/'+sid+'/api/sessions', json=dict(consent=True, adult=True, english=True), headers=headers).status_code, 200)
            trial = participant.get('/etudes/'+sid+'/api/trial').json()
            with sqlite3.connect(f.data/'workbench/versions'/sid/'responses.sqlite3') as db:
                db.execute('UPDATE exposures SET opened_at=opened_at-10')
            saved = participant.post('/etudes/'+sid+'/api/responses', json=dict(trial_id=trial['trial_id'], rating=4, confidence=5), headers=headers)
            self.assertEqual(saved.status_code, 200, saved.text)
            cookie = participant.cookies.get(PARTICIPANT_COOKIE)
            subject = f.store.participant_identity(cookie)['sub']
        personal = f.store.direct_invite('admin', sid, 'personal@example.invalid', f.store.now()+3600)
        personal_login = f.store.activate_invitation(personal['token'], qa_only=True)
        f.store.redeem('admin', f.store.invite('admin', sid, f.store.now()+3600))
        admin_cookie = f.client.cookies.get(COOKIE)
        token = f.store.token(subject, sid)
        f.config['persistent_experience'] = True
        permanent = make_permanent(f.data, f.store, f.config, sid)
        source = permanent['target']
        permanent_receipt = (f.data/'persistent-experience-migration.json').read_bytes()
        # Existing finite policy must stay finite; this UI release cannot reset it.
        with f.store.db() as db:
            db.execute('UPDATE shared_campaigns SET capacity=17,expires=? WHERE id=?', (f.store.now()+900, campaign['id']))
            campaigns_before = [dict(r) for r in db.execute('SELECT * FROM shared_campaigns')]
            sessions_before = [tuple(r) for r in db.execute('SELECT * FROM participant_logins')]
            direct_before = [tuple(r) for r in db.execute('SELECT * FROM direct_invitations')]
        original_catalog = copy.deepcopy(read_json(f.data/'workbench/versions.json'))
        original_manifests = {p:p.read_bytes() for p in (f.data/'workbench/versions').glob('*/pool/manifest.json')}
        new_instrument = 'c'*64
        with patch('pzt_experiment.configuration.instrument_hash', return_value=new_instrument), patch('pzt_experiment.server.instrument_hash', return_value=new_instrument):
            with self.assertRaisesRegex(ValueError, 'Instrument code changed'):
                load_pool(f.data/'workbench/versions'/source/'pool')
            receipt = prepare(f.data, f.store, f.config, source)
            target = receipt['target']
            load_pool(f.data/'workbench/versions'/target/'pool')
            self.assertEqual(receipt['copied_tables']['responses'], 1)
            self.assertEqual(receipt['instrument_sha256'], new_instrument)
            self.assertEqual(f.store.token(subject, target), token)
            self.assertEqual(f.store.participant_identity(cookie)['study'], target)
            self.assertEqual(f.store.participant_identity(personal_login['cookie'])['study'], target)
            self.assertEqual(f.store.login(admin_cookie)['sub'], 'admin')
            self.assertEqual(f.store.permitted('admin', target)['id'], target)
            with f.store.db() as db:
                self.assertEqual([dict(r) for r in db.execute('SELECT * FROM shared_campaigns')], [dict(row, study=target) for row in campaigns_before])
                self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM participant_logins')], sessions_before)
                self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM direct_invitations')], direct_before)
                self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM study_successors')], [(sid, source), (source, target)])
            app = create_cloud(f.config, f.store, f.provider)
            with TestClient(app, base_url=BASE) as resumed:
                resumed.cookies.set(PARTICIPANT_COOKIE, cookie)
                response = resumed.get('/etudes/'+sid+'/api/session')
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()['completed'], 1)
                self.assertEqual(len(response.history), 2)
                self.assertEqual(f.join(resumed, campaign['code'])[0].status_code, 200)
        self.assertEqual((f.data/'persistent-experience-migration.json').read_bytes(), permanent_receipt)
        self.assertTrue((f.data/RECEIPT).exists())
        self.assertTrue(all(path.read_bytes()==contents for path,contents in original_manifests.items()))
        catalog = read_json(f.data/'workbench/versions.json')
        self.assertEqual(catalog['active'], target)
        self.assertEqual(catalog['versions'][:-1], [dict(v, archived=True) if v['id']==source else v for v in original_catalog['versions']])
        with self.assertRaisesRegex(ValueError, 'already exists'):
            prepare(f.data, f.store, f.config, target)
        record_deletion(f.store, f.config, subject, target)
        tombstones = [f.store.decrypt(value.decode()) for key,value in f.s3.objects.items() if key.startswith('deletions/')]
        self.assertEqual({value['study'] for value in tombstones}, {sid, source, target})
        erase_local(f.store, subject, target)
        for version in (sid, source, target):
            with sqlite3.connect(f.data/'workbench/versions'/version/'responses.sqlite3') as db:
                self.assertEqual(db.execute('SELECT count(*) FROM sessions').fetchone()[0], 0)

    def test_pending_legacy_invitation_blocks_before_any_amendment(self):
        f = self.f
        _, source, _ = self.permanent()
        f.store.invite('admin', source, f.store.now()+3600)
        catalog = (f.data/'workbench/versions.json').read_bytes()
        with self.assertRaisesRegex(ValueError, 'Pending legacy'):
            prepare(f.data, f.store, f.config, source)
        self.assertEqual((f.data/'workbench/versions.json').read_bytes(), catalog)
        self.assertFalse((f.data/RECEIPT).exists())

    def test_scientific_draft_change_rejects_carry_forward(self):
        f = self.f
        _, source, _ = self.permanent()
        path = f.data/'workbench/experience.json'
        draft = read_json(path)
        draft['settings']['question'] = 'A different scientific question'
        write_json(path, draft)
        with self.assertRaisesRegex(ValueError, 'Scientific artifacts changed'):
            prepare(f.data, f.store, f.config, source)
        with f.store.db() as db:
            self.assertFalse(db.execute('SELECT 1 FROM study_successors WHERE source=?', (source,)).fetchone())
            self.assertEqual(db.execute('SELECT state FROM studies WHERE id=?', (source,)).fetchone()[0], 'open')
        self.assertFalse((f.data/RECEIPT).exists())

    def test_wrong_source_and_policy_reject_before_mutation(self):
        f = self.f
        _, source, _ = self.permanent()
        catalog = (f.data/'workbench/versions.json').read_bytes()
        with self.assertRaisesRegex(ValueError, 'Unexpected active'):
            prepare(f.data, f.store, f.config, 'wrong-source')
        with self.assertRaisesRegex(ValueError, 'Existing persistent'):
            prepare(f.data, f.store, dict(f.config, persistent_experience=False), source)
        self.assertEqual((f.data/'workbench/versions.json').read_bytes(), catalog)


if __name__ == '__main__':
    unittest.main()
