"""Full image integration: migration, public HTTP admission and preserved sessions."""
import secrets
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from deploy.chart.persistent_experience_release import prepare as permanent
from deploy.chart.public_entry_release import prepare
from pzt_experiment.cloud import BASE, PARTICIPANT_COOKIE, create_cloud
from tests import test_pzt_shared_access as shared


class PublicEntryReleaseTests(unittest.TestCase):
    def test_migration_preserves_old_access_and_requires_proof_without_code(self):
        fixture = type('PublicEntryFixture', (shared.SharedAccessTests,), {})
        fixture.setUpClass()
        f = fixture()
        try:
            f.setUp()
            try:
                source, campaign = f.campaign()
                with TestClient(f.app, base_url=BASE) as previous:
                    self.assertEqual(f.join(previous, campaign['code'])[0].status_code, 200)
                    cookie = previous.cookies.get(PARTICIPANT_COOKIE)
                f.config['persistent_experience'] = True
                source = permanent(f.data, f.store, f.config, source)['target']
                previous_receipt = (f.data/'persistent-experience-migration.json').read_bytes()
                result = prepare(f.data, f.store, f.config, source)
                target = result['target']
                self.assertEqual((f.data/'persistent-experience-migration.json').read_bytes(), previous_receipt)
                self.assertTrue(result['scientific_artifacts_identical'])
                self.assertTrue(result['public_access']['public_entry'])
                self.assertEqual(f.store.participant_identity(cookie)['study'], target)
                with f.store.db() as db:
                    self.assertFalse(db.execute("SELECT 1 FROM studies WHERE kind='research' AND state='open'").fetchone())
                app = create_cloud(f.config, f.store, f.provider)
                with TestClient(app, base_url=BASE) as visitor:
                    settings_response = visitor.get('/participer/acces')
                    self.assertEqual(settings_response.status_code, 200, settings_response.text)
                    settings = settings_response.json()
                    self.assertNotIn('code', settings)
                    self.assertEqual(settings['campaign'], campaign['id'])
                    payload = {'campaign': campaign['id'], 'proof': secrets.token_urlsafe(32)}
                    self.assertEqual(visitor.post('/participer/acces', json=payload).status_code, 403)
                    self.assertEqual(visitor.post('/participer/acces', json={'campaign': campaign['id']}, headers={'Origin': BASE}).status_code, 403)
                    verified = dict(success=True, hostname='chart.example.invalid', action='chart_join', cdata=settings['cdata'])
                    with patch('pzt_experiment.shared_access.httpx.post', return_value=Mock(json=lambda: verified)):
                        response = visitor.post('/participer/acces', json=payload, headers={'Origin': BASE})
                        self.assertEqual(response.status_code, 200, response.text)
                    self.assertIn('HttpOnly', response.headers['set-cookie'])
                    self.assertEqual(response.json()['url'], '/etudes/'+target+'/')
                    self.assertFalse(visitor.get('/etudes/'+target+'/api/config').json()['has_session'])
                    self.assertIn(visitor.get('/api/management').status_code, (401, 403))
                with TestClient(app, base_url=BASE) as previous:
                    previous.cookies.set(PARTICIPANT_COOKIE, cookie)
                    self.assertEqual(previous.get('/etudes/'+source+'/api/config').status_code, 200)
                    self.assertEqual(f.join(previous, campaign['code'])[0].status_code, 200)
            finally:
                f.tearDown()
        finally:
            fixture.tearDownClass()


if __name__ == '__main__':
    unittest.main()
