"""Synthetic QA of the ordered v4 instrument; never human scientific evidence."""
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from pzt_experiment.configuration import freeze, EXAMPLE_QUESTION_FR
from pzt_experiment.server import create_app
from pzt_experiment.io import read_json, write_json
from pzt_experiment.analyze import analyze
from tests.test_pzt_configuration import corpus
from tests import test_pzt_cloud as cloud_tests
from pzt_experiment.cloud import create_cloud, BASE


class ExampleJourneyTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.root=Path(self.temp.name)
        base,verification,draft=corpus(self.root)
        draft['journey']='example-v4'; draft['settings'].update(question=EXAMPLE_QUESTION_FR,phases=['ingredients','full'])
        self.pool=self.root/'pool';freeze(draft,base,verification,self.pool,reason='Synthetic v4 test')
        self.app=create_app(self.pool,self.root/'responses.sqlite3','x'*32,debug_delay=0)
        self.client=TestClient(self.app)
        self.client.post('/api/sessions',json=dict(consent=True,adult=True,english=True))

    def tearDown(self):
        self.client.close();self.temp.cleanup()

    def profile(self):
        q=self.client.get('/api/questionnaire').json()
        self.assertEqual(q['recipes'],[])
        answers={f['id']:{'status':'declined','value':None} for f in q['instrument']['fields']}
        return self.client.post('/api/questionnaire/profile',json={'answers':answers,'complete':True})

    def test_order_resume_exposure_acknowledgement_and_erasure(self):
        self.assertEqual(self.client.get('/api/journey').json()['stage'],'profile')
        self.assertEqual(self.client.get('/api/trial').status_code,409)
        self.assertEqual(self.client.post('/api/instructions/acknowledge',json={}).status_code,409)
        self.assertEqual(self.profile().status_code,200)
        self.assertEqual(self.client.get('/api/journey').json()['stage'],'instructions')
        self.assertEqual(self.client.get('/api/trial').status_code,409)
        self.assertEqual(self.client.post('/api/questionnaire/familiarity',json={'recipe_id':'any','answer':'never'}).status_code,409)
        self.assertEqual(self.client.post('/api/instructions/acknowledge',json={}).status_code,200)
        self.assertEqual(self.client.post('/api/instructions/acknowledge',json={}).status_code,200)
        cookies=self.client.cookies
        self.client.close();self.client=TestClient(self.app);self.client.cookies.update(cookies)
        self.assertEqual(self.client.get('/api/journey').json()['stage'],'ratings')
        trials=[]
        for _ in range(6):
            t=self.client.get('/api/trial').json()
            self.assertFalse(t['done'])
            trials.append(t)
            self.assertEqual(self.client.post('/api/responses',json=dict(trial_id=t['trial_id'],rating=4,confidence=5)).status_code,200)
        self.assertEqual([trial['phase'] for trial in trials],['ingredients','full']*3)
        for index in range(0,len(trials),2):
            self.assertEqual(trials[index]['pair_id'],trials[index+1]['pair_id'])
            self.assertEqual(set(trials[index]['stimulus']['source']),{'title','ingredients'})
            self.assertEqual(set(trials[index+1]['stimulus']['source']),{'title','ingredients','instructions'})
        self.assertTrue(self.client.get('/api/trial').json()['done'])
        q=self.client.get('/api/questionnaire').json()
        self.assertTrue(q['profile_complete']);self.assertTrue(q['recipes'])
        for recipe in q['recipes']:
            self.assertEqual(self.client.post('/api/questionnaire/familiarity',json=dict(recipe_id=recipe['recipe_id'],answer='declined')).status_code,200)
        self.assertTrue(self.client.get('/api/questionnaire').json()['done'])
        export=self.client.get('/api/admin/export',headers={'Authorization':'Bearer '+'x'*32}).json()
        self.assertEqual(len(export['task_acknowledgements']),1)
        self.assertEqual(export['protocol']['primary_outcome'],'full_phase_example_suitability_mean_rating')
        path=self.root/'export.json';write_json(path,export)
        with self.assertRaisesRegex(ValueError,'plan d’analyse distinct'):analyze(path,self.root/'analysis')
        self.assertEqual(self.client.delete('/api/session').status_code,200)
        export=self.client.get('/api/admin/export',headers={'Authorization':'Bearer '+'x'*32}).json()
        self.assertFalse(export['task_acknowledgements']);self.assertFalse(export['questionnaires'])

    def test_validated_trials_cannot_be_changed_or_revisited(self):
        self.assertEqual(self.profile().status_code, 200)
        self.client.post('/api/instructions/acknowledge', json={})
        past = []
        for completed in range(6):
            trial = self.client.get('/api/trial').json()
            self.assertEqual(trial['completed'], completed)
            value = dict(trial_id=trial['trial_id'], rating=4, confidence=5)
            self.assertEqual(self.client.post('/api/responses', json=value).status_code, 200)
            past.append(value)
            for old in past:
                self.assertEqual(self.client.post('/api/responses', json={**old, 'rating': 1}).status_code, 409)
                self.assertTrue(self.client.post('/api/responses', json=old).json()['duplicate'])
            cookies = self.client.cookies
            self.client.close()
            self.client = TestClient(self.app)
            self.client.cookies.update(cookies)
            resumed = self.client.get('/api/trial')
            self.assertEqual(resumed.headers['cache-control'], 'no-store')
            state = resumed.json()
            self.assertEqual(state['completed'], completed + 1)
            if not state['done']:
                self.assertNotIn(state['trial_id'], [old['trial_id'] for old in past])
        self.assertTrue(state['done'])
        export = self.client.get('/api/admin/export', headers={'Authorization': 'Bearer ' + 'x'*32}).json()
        self.assertEqual(len(export['responses']), 6)
        self.assertTrue(all(row['rating'] == 4 for row in export['responses']))

    def test_protocol_and_profile_are_versioned(self):
        config=self.client.get('/api/config').json()
        self.assertEqual(config['question'],EXAMPLE_QUESTION_FR)
        self.assertIn('tarte Tatin (recette A)',config['task']['example'])
        self.assertIn('tarte aux pommes (recette B)',config['task']['example'])
        self.assertEqual(config['task']['version'],'explanatory-example-fr/2.1')
        self.assertEqual(config['task']['presentation_roles'],{'A':'target','B':'source'})
        self.assertIn('nom et les ingrédients',config['task']['sequence'])
        self.assertEqual(config['total_trials'],6)
        self.assertEqual(config['phases'],['ingredients','full'])
        self.assertEqual(config['trial_order'],'pair-major/1.0')
        self.assertEqual(read_json(self.pool/'protocol.json')['version'],'pzt-human-ratings/4.2.0')
        self.assertEqual(self.client.post('/api/questionnaire/profile',json={'complete':True}).status_code,422)
        self.assertEqual(self.client.post('/api/responses',json={'trial_id':'fake','rating':4,'confidence':4}).status_code,409)


class SandboxReviewTests(cloud_tests.CloudTests):
    def test_only_allowlisted_email_can_request_code_and_research_cannot_open(self):
        self.client.close();self.config.update(auth_mode='email_otp_review',review_recipients=['admin@example.invalid'])
        self.app=create_cloud(self.config,self.store,self.provider);self.client=TestClient(self.app,base_url=BASE)
        self.provider.begin_email.return_value={'kind':'login','username':'admin','session':'PRIVATE'}
        headers={'Origin':BASE}
        self.assertEqual(self.client.post('/auth/email/start',json={'email':'outside@example.invalid'},headers=headers).status_code,403)
        self.provider.begin_email.assert_not_called()
        self.assertEqual(self.client.post('/auth/email/start',json={'email':'admin@example.invalid'},headers=headers).status_code,200)
        self.authenticate('admin');sid=self.publish('research')
        self.assertEqual(self.client.post('/api/management/studies/'+sid+'/state',json={'state':'open'},headers=self.headers).status_code,409)
        with self.store.db() as db:db.execute("UPDATE studies SET state='open' WHERE id=?",(sid,))
        with self.assertRaises(ValueError):create_cloud(self.config,self.store,self.provider)

    def test_allowlist_required(self):
        self.config['auth_mode']='email_otp_review'
        with self.assertRaises(ValueError):create_cloud(self.config,self.store,self.provider)
