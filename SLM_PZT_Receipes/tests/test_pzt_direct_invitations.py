"""Real access ledger/HTTP/instrument; no email provider is involved in bearer access."""
import copy
import json
import sqlite3
import time
from pathlib import Path

from fastapi.testclient import TestClient

from pzt_experiment.cloud import BASE, COOKIE, PARTICIPANT_COOKIE, create_cloud
from pzt_experiment.cloud_ops import backup_all, delete_subject, maintain, restore
from pzt_experiment.cloud_store import CloudStore
from pzt_experiment.configuration import EXAMPLE_QUESTION_FR
from pzt_experiment.io import write_json
from tests.test_pzt_cloud import CloudTests


class DirectInvitationTests(CloudTests):
    def setUp(self):
        super().setUp()
        self.config.update(participant_access='invitation',auth_mode='email_otp_review',review_recipients=['admin@example.invalid'])
        self.client.close()
        self.app = create_cloud(self.config,self.store,self.provider)
        self.client = TestClient(self.app,base_url=BASE)
        self.authenticate('admin')

    def direct(self,sid,email='guest@example.invalid'):
        r=self.client.post('/api/management/direct-invitations',json=dict(study=sid,email=email,days=7),headers=self.headers)
        self.assertEqual(r.status_code,200,r.text)
        self.assertFalse(r.json()['sent'])
        self.assertNotIn(email,r.json()['url'])
        return r.json()['url'].split('invitation=')[1]

    def activate(self,token,client=None):
        client=client or self.client
        user=client.get('/api/account?participant=1').json()
        headers={'Origin':BASE}
        if user.get('csrf'):headers['X-Chart-CSRF']=user['csrf']
        return client.post('/participer/activer',json={'token':token},headers=headers)

    def guest(self,sid,email='guest@example.invalid'):
        token=self.direct(sid,email)
        self.client.cookies.clear()
        r=self.activate(token)
        self.assertEqual(r.status_code,200,r.text)
        user=self.client.get('/api/account?participant=1').json()
        self.headers={'Origin':BASE,'X-Chart-CSRF':user['csrf']}
        return token

    def test_no_cognito_or_ses_no_admin_no_other_study(self):
        sid=self.publish();self.open(sid)
        token=self.direct(sid,'admin@example.invalid')
        self.client.cookies.clear();self.provider.reset_mock()
        self.assertEqual(self.client.get('/participer').status_code,200)
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT redeemed FROM direct_invitations').fetchone()[0],0)
        r=self.activate(token);self.assertEqual(r.status_code,200,r.text)
        cookie=r.headers['set-cookie']
        for flag in ('HttpOnly','Secure','SameSite=lax','Path=/'):self.assertIn(flag,cookie)
        user=self.client.get('/api/account?participant=1').json()
        self.assertFalse(user['admin']);self.assertEqual(user['auth_kind'],'invitation')
        self.headers={'Origin':BASE,'X-Chart-CSRF':user['csrf']}
        self.enroll(sid)
        self.assertEqual(self.client.get('/etudes/'+sid+'/api/config').status_code,200)
        self.assertIn(self.client.get('/api/management').status_code,(401,403))
        denied=self.client.get('/etudes/'+sid+'/admin',follow_redirects=False)
        self.assertEqual(denied.status_code,303)
        self.assertTrue(denied.headers['location'].startswith('/auth/login?'))
        self.assertEqual(self.client.get('/etudes/another-study/api/config').status_code,403)
        self.provider.identity.assert_not_called();self.provider.begin_email.assert_not_called();self.provider.verify_email.assert_not_called()
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT identity_kind FROM accounts WHERE email='admin@example.invalid' AND sub!='admin'").fetchone()[0],'invitation')

    def test_personal_link_resumes_one_session_and_rotates_browser_login(self):
        sid=self.publish();self.open(sid);token=self.guest(sid);self.enroll(sid)
        first_sub=self.store.participant_identity(self.client.cookies.get(PARTICIPANT_COOKIE))['sub']
        self.assertTrue(self.client.get('/etudes/'+sid+'/api/config').json()['has_session'])
        self.assertEqual(self.activate(token).status_code,200)  # Same-browser retry is idempotent.
        with TestClient(self.app,base_url=BASE) as stranger:
            self.assertEqual(self.activate(token,stranger).status_code,200)
            second_sub=self.store.participant_identity(stranger.cookies.get(PARTICIPANT_COOKIE))['sub']
            self.assertEqual(second_sub,first_sub)
            self.assertTrue(stranger.get('/etudes/'+sid+'/api/config').json()['has_session'])
            self.assertEqual(stranger.post('/participer/activer',json={'token':token}).status_code,403)
        self.assertFalse(self.client.get('/api/account?participant=1').json()['authenticated'])
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM participant_access').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM participant_logins').fetchone()[0],1)
        with sqlite3.connect(self.data/'workbench'/'versions'/sid/'responses.sqlite3') as db:
            self.assertEqual(db.execute('SELECT count(*) FROM sessions').fetchone()[0],1)
        self.assertEqual(self.activate(token).status_code,200)
        self.assertEqual(self.store.participant_identity(self.client.cookies.get(PARTICIPANT_COOKIE))['sub'],first_sub)
        self.assertEqual(self.activate('not-a-token').status_code,403)

    def test_renewal_preserves_participation_and_invalidates_old_session(self):
        sid=self.publish();self.open(sid);old=self.guest(sid);self.enroll(sid)
        first=self.store.participant_identity(self.client.cookies.get(PARTICIPANT_COOKIE))['sub']
        self.authenticate('admin')
        new=self.direct(sid,' GUEST@example.invalid ')
        self.client.cookies.delete(COOKIE)
        self.assertEqual(self.client.get('/api/account?participant=1').json()['authenticated'],False)
        self.assertEqual(self.activate(old).status_code,403)
        self.assertEqual(self.activate(new).status_code,200)
        second=self.store.participant_identity(self.client.cookies.get(PARTICIPANT_COOKIE))['sub']
        self.assertEqual(first,second)
        self.assertTrue(self.client.get('/etudes/'+sid+'/api/config').json()['has_session'])
        with self.store.db() as db:self.assertEqual(db.execute('SELECT count(*) FROM participant_access').fetchone()[0],1)

    def test_revocation_rejects_active_session_and_link(self):
        sid=self.publish();self.open(sid);token=self.guest(sid)
        self.authenticate('admin')
        r=self.client.delete('/api/management/direct-invitations/'+self.store.digest(token),headers=self.headers)
        self.assertEqual(r.status_code,200,r.text)
        self.client.cookies.delete(COOKIE)
        self.assertFalse(self.client.get('/api/account?participant=1').json()['authenticated'])
        self.assertEqual(self.activate(token).status_code,403)

    def test_expiry_and_research_gates_and_recent_admin(self):
        sid=self.publish();self.open(sid);token=self.direct(sid)
        with self.store.db() as db:db.execute('UPDATE direct_invitations SET expires=0')
        self.client.cookies.clear()
        self.assertEqual(self.activate(token).status_code,403)
        self.authenticate('admin')
        with self.store.db() as db:db.execute('UPDATE logins SET authenticated_at=0')
        self.assertEqual(self.client.post('/api/management/direct-invitations',json=dict(study=sid,email='guest@example.invalid',days=1),headers=self.headers).status_code,428)
        self.authenticate('admin')
        with self.store.db() as db:db.execute("UPDATE studies SET kind='research' WHERE id=?",(sid,))
        self.assertEqual(self.client.post('/api/management/direct-invitations',json=dict(study=sid,email='guest@example.invalid',days=1),headers=self.headers).status_code,409)

    def test_deletion_and_restore_do_not_call_cognito_or_revive_links(self):
        sid=self.publish();self.open(sid);token=self.guest(sid);self.enroll(sid)
        user=self.store.participant_identity(self.client.cookies.get(PARTICIPANT_COOKIE))
        backup=backup_all(self.store,self.config)
        self.provider.reset_mock()
        r=self.client.request('DELETE','/api/account?participant=1',json={'confirmation':'SUPPRIMER'},headers=self.headers)
        self.assertEqual(r.status_code,200,r.text)
        self.provider.aws.admin_delete_user.assert_not_called()
        restored=Path(self.case.name)/'restored-direct'
        restore(self.config,backup['key'],restored)
        with sqlite3.connect(restored/'identity.sqlite3') as db:
            for table in ('participant_access','participant_logins','direct_invitations'):
                self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0],0)
        with self.store.db() as db:
            self.assertIsNone(db.execute('SELECT sub FROM accounts WHERE sub=?',(user['sub'],)).fetchone())

    def test_restore_invalidates_unconsumed_bearer_links(self):
        sid=self.publish();self.open(sid);self.direct(sid)
        backup=backup_all(self.store,self.config)
        restored=Path(self.case.name)/'restored-unused'
        restore(self.config,backup['key'],restored)
        with sqlite3.connect(restored/'identity.sqlite3') as db:
            self.assertEqual(db.execute('SELECT revoked FROM direct_invitations').fetchone()[0],1)

    def test_withdrawal_and_retention_include_pending_invitees(self):
        sid=self.publish();self.open(sid);token=self.guest(sid);self.enroll(sid)
        self.provider.reset_mock()
        self.assertEqual(self.client.delete('/etudes/'+sid+'/api/session',headers=self.headers).status_code,200)
        self.assertEqual(self.activate(token).status_code,403)
        self.authenticate('admin');self.direct(sid,'never-activated@example.invalid')
        with self.store.db() as db:db.execute("UPDATE studies SET closes_at='2020-01-01T00:00:00+00:00'")
        self.provider.reset_mock()
        maintain(self.store,self.config,self.provider)
        self.provider.aws.admin_delete_user.assert_not_called()
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM participant_access').fetchone()[0],0)

    def test_v4_complete_journey_and_both_cookies_remain_separate(self):
        draft=copy.deepcopy(self.draft);draft['journey']='example-v4'
        draft['settings'].update(question=EXAMPLE_QUESTION_FR,phases=['titles','ingredients','full'])
        write_json(self.data/'workbench'/'experience.json',draft)
        sid=self.publish();self.open(sid)
        token=self.direct(sid,'admin@example.invalid')
        admin_headers=dict(self.headers)
        self.assertEqual(self.activate(token).status_code,200)
        user=self.client.get('/api/account?participant=1').json()
        self.assertFalse(user['admin'])
        self.assertTrue(self.client.get('/api/account').json()['admin'])
        self.headers={'Origin':BASE,'X-Chart-CSRF':user['csrf']}
        self.enroll(sid)
        url='/etudes/'+sid
        self.assertEqual(self.client.get(url+'/api/trial').status_code,409)
        q=self.client.get(url+'/api/questionnaire').json();self.assertEqual(q['recipes'],[])
        answers={f['id']:{'status':'declined','value':None} for f in q['instrument']['fields']}
        self.assertEqual(self.client.post(url+'/api/questionnaire/profile',json={'answers':answers,'complete':True},headers=self.headers).status_code,200)
        self.assertEqual(self.client.get(url+'/api/journey').json()['stage'],'instructions')
        self.assertEqual(self.client.post(url+'/api/instructions/acknowledge',json={},headers=self.headers).status_code,200)
        for _ in range(9):
            trial=self.client.get(url+'/api/trial').json()
            time.sleep(0.12)  # Honor the real QA reading gate; never disable it in production.
            self.assertEqual(self.client.post(url+'/api/responses',json=dict(trial_id=trial['trial_id'],rating=4,confidence=5),headers=self.headers).status_code,200)
        for recipe in self.client.get(url+'/api/questionnaire').json()['recipes']:
            self.assertEqual(self.client.post(url+'/api/questionnaire/familiarity',json=dict(recipe_id=recipe['recipe_id'],answer='declined'),headers=self.headers).status_code,200)
        self.assertTrue(self.client.get(url+'/api/questionnaire').json()['done'])
        export=self.client.get(url+'/api/admin/export',headers=admin_headers)
        self.assertEqual(export.status_code,200,export.text)
        self.assertNotIn('admin@example.invalid',export.text)
        self.assertNotIn(token,export.text)
        self.assertEqual(export.json()['privacy']['classification'], 'pseudonymized')
        self.assertIs(export.json()['privacy']['anonymous'], False)
        for key in ('token_hash', 'recovery_code', 'redeemed_by', 'username'):
            self.assertNotIn('"'+key+'"', export.text)
        for fmt in ('csv', 'participants', 'familiarity'):
            exported = self.client.get(url+'/api/admin/export?format='+fmt, headers=admin_headers)
            self.assertEqual(exported.status_code, 200, exported.text)
            self.assertNotIn('admin@example.invalid', exported.text)
            self.assertNotIn(token, exported.text)
            self.assertNotIn('token_hash', exported.text)
        self.assertEqual(self.client.post('/api/management/direct-invitations',json={},headers=self.headers).status_code,403)
