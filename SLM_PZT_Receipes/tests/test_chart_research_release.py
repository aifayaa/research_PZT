"""Full-image integration, synthetic data only; no research approval is implied."""
import csv
import io
import secrets
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from deploy.chart.research_release import prepare
from pzt_experiment.cloud import BASE, PARTICIPANT_COOKIE, create_cloud
from pzt_experiment.io import digest, read_json
from tests import test_pzt_shared_access as shared
from tests import test_pzt_example_journey as journey


@contextmanager
def fixture(base):
    cls=type('SyntheticResearchFixture',(base,),{})
    cls.setUpClass();f=cls()
    try:
        f.setUp()
        try:yield f
        finally:f.tearDown()
    finally:cls.tearDownClass()


class ResearchReleaseTests(unittest.TestCase):
    def test_offline_release_is_fresh_and_admin_otp_allowlist_is_preserved(self):
        with fixture(shared.SharedAccessTests) as f:
            source,private=f.campaign()
            from pzt_experiment.shared_access import SharedAccess
            access=SharedAccess(f.store,f.config)
            qa=access.create('operator',dict(study=source,days=None,capacity=None,public_entry=True),True)
            old=access.join_public(qa['id'],'synthetic-browser','',True)
            old_cookie=old['cookie'];old_sub=f.store.participant_identity(old_cookie)['sub']
            f.config.update(collection_mode='research',research_controller='Synthetic test institution',research_contact='test@example.invalid')
            governance=dict(approved=True,controller='Synthetic test institution',contact='test@example.invalid',
                consent_text='Synthetic test consent only.',ethics_review='Synthetic fixture, not a real ethics approval.',
                corpus_rights_review='Synthetic generated test corpus.',lawful_basis='Synthetic fixture only.',
                retention_justification='Synthetic retention verification.',retention_years=3)
            closing=(datetime.now(timezone.utc)+timedelta(days=90)).isoformat()
            result=prepare(f.data,f.store,f.config,source,governance,closing,digest(read_json(f.data/'workbench/experience.json')))
            self.assertFalse(result['qa_data_imported']);self.assertEqual(result['research_sessions'],0)
            self.assertEqual(f.store.participant_identity(old_cookie)['sub'],old_sub)
            self.assertEqual(f.store.participant_identity(old_cookie)['study'],source)
            f.app=create_cloud(f.config,f.store,f.provider)
            with TestClient(f.app,base_url=BASE) as participant:
                participant.cookies.set(PARTICIPANT_COOKIE,old_cookie,domain='example.invalid',path='/')
                account=participant.get('/api/account?participant=1').json()
                self.assertEqual(account['public_study'],result['target'])
                self.assertEqual(account['auth_mode'],'email_otp_review')
                # Admission uses the real route, with only external Turnstile mocked.
                settings=participant.get('/participer/acces').json()
                verified=dict(success=True,hostname='example.invalid',action='chart_join',cdata=settings['cdata'])
                with patch('pzt_experiment.shared_access.httpx.post',return_value=Mock(json=lambda:verified)):
                    response=participant.post('/participer/acces',json={'campaign':settings['campaign'],'proof':secrets.token_urlsafe(32)},headers={'Origin':BASE,'X-Chart-CSRF':account['csrf']})
                self.assertEqual(response.status_code,200,response.text)
                new_identity=f.store.participant_identity(participant.cookies.get(PARTICIPANT_COOKIE))
                self.assertNotEqual(new_identity['sub'],old_sub)
                cfg=participant.get('/etudes/'+result['target']+'/api/config').json()
                self.assertFalse(cfg['technical_test']);self.assertFalse(cfg['has_session'])
                self.assertIn('trois ans',cfg['retention_notice'])
                self.assertEqual(cfg['governance']['controller'],'Synthetic test institution')
                self.assertIn(participant.get('/api/management').status_code,(401,403))
            # Existing email allowlist remains in force even though collection is open.
            with TestClient(f.app,base_url=BASE) as outsider:
                with patch.object(f.provider,'begin_email') as send:
                    response=outsider.post('/auth/email/start',json={'email':'outsider@example.invalid'},headers={'Origin':BASE})
                    self.assertNotEqual(response.status_code,200)
                    send.assert_not_called()

    def test_completion_status_and_exports_require_final_answers(self):
        with fixture(journey.ExampleJourneyTests) as f:
            cfg=f.client.get('/api/config').json()
            self.assertFalse(cfg['participation_complete']);self.assertEqual(cfg['workload']['profile_min'],7)
            self.assertEqual(f.profile().status_code,200)
            f.client.post('/api/instructions/acknowledge',json={})
            for _ in range(cfg['total_trials']):
                trial=f.client.get('/api/trial').json()
                self.assertEqual(f.client.post('/api/responses',json=dict(trial_id=trial['trial_id'],rating=4,confidence=5)).status_code,200)
            auth={'Authorization':'Bearer '+'x'*32}
            status=f.client.get('/api/admin/status',headers=auth).json()
            self.assertEqual(status['evaluations_complete_sessions'],1);self.assertEqual(status['complete_sessions'],0)
            self.assertFalse(f.client.get('/api/config').json()['participation_complete'])
            for recipe in f.client.get('/api/questionnaire').json()['recipes']:
                f.client.post('/api/questionnaire/familiarity',json={'recipe_id':recipe['recipe_id'],'answer':'never'})
            self.assertTrue(f.client.get('/api/config').json()['participation_complete'])
            self.assertEqual(f.client.get('/api/admin/status',headers=auth).json()['complete_sessions'],1)
            rows=list(csv.DictReader(io.StringIO(f.client.get('/api/admin/export?format=participants',headers=auth).text)))
            self.assertEqual(rows[0]['mode'],'debug');self.assertEqual(rows[0]['participation_complete'],'True')
            self.assertEqual(int(rows[0]['evaluations_recorded']),cfg['total_trials'])


if __name__=='__main__':unittest.main()
