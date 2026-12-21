"""Verify the fourth UI amendment preserves prior receipts and participant access."""
import contextlib
import io
import json
import runpy
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from deploy.chart import access_entry_release as amendment
from deploy.chart.persistent_experience_release import prepare as permanent
from pzt_experiment.cloud import BASE, PARTICIPANT_COOKIE, create_cloud
from pzt_experiment.io import read_json
from tests import test_pzt_shared_access as shared

class ParticipantHomeReleaseTests(unittest.TestCase):
    def test_cli_fourth_amendment_keeps_session_code_and_previous_receipts(self):
        fixture = type('ParticipantPageFixture', (shared.SharedAccessTests,), {})
        fixture.setUpClass()
        f = fixture()
        f.setUp()
        reason, receipt = amendment.REASON, amendment.RECEIPT
        try:
            source, campaign = f.campaign()
            with TestClient(f.app, base_url=BASE) as participant:
                self.assertEqual(f.join(participant, campaign['code'])[0].status_code, 200)
                cookie = participant.cookies.get(PARTICIPANT_COOKIE)
            f.config['persistent_experience'] = True
            first = permanent(f.data, f.store, f.config, source)['target']
            second = amendment.prepare(f.data, f.store, f.config, first)['target']
            amendment.REASON = 'Synthetic prior participant page'
            amendment.RECEIPT = 'participant-entry-migration.json'
            second = amendment.prepare(f.data, f.store, f.config, second)['target']
            receipts = {name:(f.data/name).read_bytes() for name in ('persistent-experience-migration.json','access-entry-migration.json','participant-entry-migration.json')}
            output=io.StringIO()
            with patch('sys.argv',['participant_home_release','--source',second]), patch.object(amendment,'load_config',return_value=f.config), contextlib.redirect_stdout(output):
                runpy.run_module('deploy.chart.participant_home_release',run_name='__main__')
            result=json.loads(output.getvalue());target=result['target']
            self.assertEqual(result['source'],second)
            self.assertTrue((f.data/'participant-home-migration.json').is_file())
            self.assertTrue(all((f.data/name).read_bytes()==content for name,content in receipts.items()))
            self.assertEqual(read_json(f.data/'workbench/versions.json')['active'],target)
            self.assertEqual(f.store.participant_identity(cookie)['study'],target)
            app=create_cloud(f.config,f.store,f.provider)
            with TestClient(app,base_url=BASE) as participant:
                participant.cookies.set(PARTICIPANT_COOKIE,cookie)
                response=participant.get('/etudes/'+source+'/api/config')
                self.assertEqual(response.status_code,200,response.text)
                self.assertEqual(len(response.history),4)
                self.assertEqual(f.join(participant,campaign['code'])[0].status_code,200)
        finally:
            amendment.REASON,amendment.RECEIPT=reason,receipt
            f.tearDown()
            fixture.tearDownClass()

if __name__=='__main__':unittest.main()
