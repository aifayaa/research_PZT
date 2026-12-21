"""Public entry must stay participant-only, independently of team credentials."""
import unittest
from unittest.mock import patch
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pzt_experiment.cloud import BASE, COOKIE, PARTICIPANT_COOKIE
from tests import test_pzt_shared_access as shared


class ParticipantHomeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = type('ParticipantHomeFixture', (shared.SharedAccessTests,), {})
        cls.fixture.setUpClass()

    @classmethod
    def tearDownClass(cls):
        cls.fixture.tearDownClass()

    def setUp(self):
        self.f = self.fixture()
        self.f.setUp()

    def tearDown(self):
        self.f.tearDown()

    def test_public_home_redirects_without_team_identity_or_query_forwarding(self):
        with TestClient(self.f.app, base_url=BASE) as client:
            for cookie in (None, 'expired-team-cookie', self.f.client.cookies.get(COOKIE)):
                client.cookies.clear()
                if cookie:
                    client.cookies.set(COOKIE, cookie)
                with patch.object(self.f.provider, 'identity', side_effect=HTTPException(503, 'Synthetic outage')) as identity:
                    for method in ('GET', 'HEAD'):
                        response = client.request(method, '/?next=/admin&login=1', follow_redirects=False)
                        self.assertEqual(response.status_code, 303)
                        self.assertEqual(response.headers['location'], '/participer')
                        self.assertEqual(response.headers['cache-control'], 'no-store')
                    response = client.get('/')
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.url.path, '/participer')
                    self.assertEqual(len(response.history), 1)
                    self.assertIn('frame-src https://challenges.cloudflare.com', response.headers['content-security-policy'])
                    self.assertEqual(client.head('/').status_code, 200)
                    identity.assert_not_called()
            self.assertEqual(client.get('/', headers={'Host': 'evil.invalid'}).status_code, 400)

    def test_existing_participant_session_and_separate_admin_entry(self):
        sid, campaign = self.f.campaign()
        with TestClient(self.f.app, base_url=BASE) as client:
            self.assertEqual(self.f.join(client, campaign['code'])[0].status_code, 200)
            cookie = client.cookies.get(PARTICIPANT_COOKIE)
            before = self.f.store.participant_identity(cookie)
            client.cookies.set(COOKIE, 'expired-team-cookie')
            self.assertEqual(client.get('/').url.path, '/participer')
            self.assertEqual(client.cookies.get(PARTICIPANT_COOKIE), cookie)
            self.assertTrue(client.get('/api/account?participant=1').json()['authenticated'])
            self.assertEqual(self.f.store.participant_identity(cookie)['sub'], before['sub'])
            self.assertFalse(before['admin'])
            client.cookies.clear()
            response = client.get('/admin')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.url.path, '/compte')
            self.assertEqual(response.url.params['next'], '/admin')
            self.assertEqual(client.get('/compte', follow_redirects=False).status_code, 200)


if __name__ == '__main__':
    unittest.main()
