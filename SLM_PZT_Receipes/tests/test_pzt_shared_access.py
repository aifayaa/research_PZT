"""Synthetic shared-code admissions; Turnstile HTTP is isolated at provider boundary."""
import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

from pzt_experiment.cloud import BASE, COOKIE, PARTICIPANT_COOKIE, create_cloud
from pzt_experiment.cloud_ops import backup_all, restore
from pzt_experiment.shared_access import SharedAccess, BROWSER_COOKIE
from tests.test_pzt_cloud import CloudTests


class SharedAccessTests(CloudTests):
    def setUp(self):
        super().setUp()
        self.config.update(participant_access='invitation',auth_mode='email_otp_review',review_recipients=['admin@example.invalid'],
                           shared_access={'site_key':'synthetic-site','hostname':'example.invalid'},turnstile_secret='synthetic-secret')
        self.client.close()
        self.app=create_cloud(self.config,self.store,self.provider)
        self.client=TestClient(self.app,base_url=BASE)
        self.authenticate('admin')

    def campaign(self,capacity=200):
        sid=self.publish();self.open(sid)
        response=self.client.post('/api/management/shared-campaigns',json={'study':sid,'days':1,'capacity':capacity},headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        return sid,response.json()

    def join(self,client,code,proof=None,provider_result=None):
        settings=client.get('/participer/code').json()
        user=client.get('/api/account?participant=1').json()
        headers={'Origin':BASE}
        if user.get('csrf'):headers['X-Chart-CSRF']=user['csrf']
        result=dict(success=True,hostname='example.invalid',action='chart_join',cdata=settings['cdata'])
        if provider_result is not None:result.update(provider_result)
        with patch('pzt_experiment.shared_access.httpx.post',return_value=Mock(json=lambda:result)) as verify:
            response=client.post('/participer/code',json={'code':code,'proof':proof or secrets.token_urlsafe(32)},headers=headers)
        return response,verify

    def test_shared_code_isolates_users_resumes_and_keeps_consent(self):
        sid,campaign=self.campaign()
        with TestClient(self.app,base_url=BASE) as a,TestClient(self.app,base_url=BASE) as b:
            r,_=self.join(a,campaign['code']);self.assertEqual(r.status_code,200,r.text)
            self.assertIn('HttpOnly',r.headers['set-cookie'])
            first=self.store.participant_identity(a.cookies.get(PARTICIPANT_COOKIE))
            self.assertFalse(first['admin']);self.assertEqual(first['email'],'')
            self.assertFalse(a.get('/etudes/'+sid+'/api/config').json()['has_session'])
            self.assertIn(a.get('/api/management').status_code,(401,403))
            self.assertEqual(a.get('/etudes/other/api/config').status_code,403)
            self.assertEqual(self.join(b,campaign['code'])[0].status_code,200)
            second=self.store.participant_identity(b.cookies.get(PARTICIPANT_COOKIE))
            self.assertNotEqual(first['sub'],second['sub'])
            a.cookies.delete(PARTICIPANT_COOKIE)
            self.assertEqual(self.join(a,campaign['code'])[0].status_code,200)
            self.assertEqual(self.store.participant_identity(a.cookies.get(PARTICIPANT_COOKIE))['sub'],first['sub'])
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM shared_members').fetchone()[0],2)
            self.assertNotIn(campaign['code'],str([tuple(r) for r in db.execute('SELECT * FROM shared_campaigns')]))
        self.assertNotIn(campaign['code'],self.client.get('/api/management').text)

    def test_closed_admissions_preserve_sessions_and_rotation_preserves_identity(self):
        sid,campaign=self.campaign()
        with TestClient(self.app,base_url=BASE) as a,TestClient(self.app,base_url=BASE) as b:
            self.assertEqual(self.join(a,campaign['code'])[0].status_code,200)
            first=self.store.participant_identity(a.cookies.get(PARTICIPANT_COOKIE))['sub']
            closed=self.client.delete('/api/management/shared-campaigns/'+campaign['id'],headers=self.headers)
            self.assertEqual(closed.status_code,200)
            self.assertEqual(self.join(b,campaign['code'])[0].status_code,403)
            self.assertEqual(a.get('/etudes/'+sid+'/api/config').status_code,200)
            new=self.client.post('/api/management/shared-campaigns',json={'study':sid,'days':1,'capacity':2},headers=self.headers).json()
            self.assertEqual(self.join(a,new['code'])[0].status_code,200)
            self.assertEqual(self.store.participant_identity(a.cookies.get(PARTICIPANT_COOKIE))['sub'],first)
            with self.store.db() as db:db.execute("UPDATE studies SET state='closed' WHERE id=?",(sid,))
            self.assertEqual(a.get('/etudes/'+sid+'/api/config').status_code,403)

    def test_fail_closed_forged_proofs_and_replay(self):
        sid,campaign=self.campaign()
        with TestClient(self.app,base_url=BASE) as a:
            for result in ({'success':False},{'hostname':'evil.invalid'},{'action':'other'},{'cdata':'another-browser'}):
                self.assertEqual(self.join(a,campaign['code'],provider_result=result)[0].status_code,403)
            proof=secrets.token_urlsafe(32)
            self.assertEqual(self.join(a,campaign['code'],proof=proof)[0].status_code,200)
            r,verify=self.join(a,campaign['code'],proof=proof)
            self.assertEqual(r.status_code,403);verify.assert_not_called()
        with self.store.db() as db:self.assertEqual(db.execute('SELECT count(*) FROM shared_members').fetchone()[0],1)

    def test_timeout_no_proof_wrong_code_origin_and_cookie(self):
        sid,campaign=self.campaign()
        with TestClient(self.app,base_url=BASE) as a:
            self.assertEqual(a.post('/participer/code',json={},headers={'Origin':BASE}).status_code,403)
            a.get('/participer/code')
            self.assertEqual(a.post('/participer/code',json={},headers={'Origin':BASE}).status_code,403)
            self.assertEqual(a.post('/participer/code',json={}).status_code,403)
            with patch('pzt_experiment.shared_access.httpx.post',side_effect=httpx.ReadTimeout('synthetic outage')):
                self.assertEqual(a.post('/participer/code',json={'code':campaign['code'],'proof':'outage'},headers={'Origin':BASE}).status_code,503)
            self.assertEqual(self.join(a,'WRONG-CODE')[0].status_code,403)
        with self.store.db() as db:self.assertEqual(db.execute('SELECT count(*) FROM shared_members').fetchone()[0],0)

    def test_capacity_is_atomic_and_shared_network_allows_classroom(self):
        sid,campaign=self.campaign(capacity=1)
        shared=SharedAccess(self.store,self.config)
        def join_once(_):
            try: shared.join(campaign['code'],secrets.token_urlsafe(32),'',True);return 200
            except HTTPException as e:return e.status_code
        with ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(join_once,range(4)))
        self.assertEqual(sorted(results),[200,403,403,403])
        for i in range(100):shared.throttle('browser-'+str(i),'same-campus-ip')
        for _ in range(10):shared.throttle('abusive-browser','same-campus-ip')
        with self.assertRaises(HTTPException) as error:shared.throttle('abusive-browser','same-campus-ip')
        self.assertEqual(error.exception.status_code,429)
        restarted=SharedAccess(self.store,self.config)
        with self.assertRaises(HTTPException):restarted.throttle('abusive-browser','same-campus-ip')

    def test_recent_admin_expiration_review_and_backup_restore(self):
        sid,campaign=self.campaign()
        with self.store.db() as db:db.execute('UPDATE logins SET authenticated_at=0')
        r=self.client.post('/api/management/shared-campaigns',json={'study':sid,'days':1,'capacity':1},headers=self.headers)
        self.assertEqual(r.status_code,428)
        self.authenticate('admin')
        with self.store.db() as db:db.execute('UPDATE shared_campaigns SET expires=0')
        with TestClient(self.app,base_url=BASE) as a:self.assertEqual(self.join(a,campaign['code'])[0].status_code,403)
        backup=backup_all(self.store,self.config)
        destination=Path(self.case.name)/'restored-shared'
        restore(self.config,backup['key'],destination)
        import sqlite3
        with sqlite3.connect(destination/'identity.sqlite3') as db:self.assertEqual(db.execute('SELECT enabled FROM shared_campaigns').fetchone()[0],0)
        with self.store.db() as db:db.execute("UPDATE studies SET kind='research' WHERE id=?",(sid,))
        self.assertEqual(self.client.post('/api/management/shared-campaigns',json={'study':sid,'days':1,'capacity':1},headers=self.headers).status_code,403)

    def test_missing_configuration_and_test_keys_rejected(self):
        config=dict(self.config);config.pop('turnstile_secret')
        with self.assertRaises(ValueError):create_cloud(config,self.store,self.provider)
        config=dict(self.config,turnstile_secret='1x0000000000000000000000000000000AA')
        with self.assertRaises(ValueError):create_cloud(config,self.store,self.provider)
        page=self.client.get('/participer')
        self.assertIn('frame-src https://challenges.cloudflare.com',page.headers['content-security-policy'])
        self.assertNotIn('challenges.cloudflare.com',self.client.get('/compte').headers['content-security-policy'])

    def test_withdrawal_does_not_reset_capacity_or_leave_identity(self):
        sid,campaign=self.campaign(capacity=1)
        with TestClient(self.app,base_url=BASE) as a:
            self.assertEqual(self.join(a,campaign['code'])[0].status_code,200)
            user=a.get('/api/account?participant=1').json()
            headers={'Origin':BASE,'X-Chart-CSRF':user['csrf']}
            self.assertEqual(a.post('/etudes/'+sid+'/api/sessions',json=dict(consent=True,adult=True,english=True),headers=headers).status_code,200)
            self.assertTrue(a.get('/etudes/'+sid+'/api/config').json()['has_session'])
            self.assertEqual(a.request('DELETE','/api/account?participant=1',json={'confirmation':'SUPPRIMER'},headers=headers).status_code,200)
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM shared_members').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT admitted FROM shared_campaigns').fetchone()[0],1)
        with TestClient(self.app,base_url=BASE) as b:self.assertEqual(self.join(b,campaign['code'])[0].status_code,403)

    def test_disabled_feature_does_not_expose_entry_or_campaign_management(self):
        config=dict(self.config);config.pop('shared_access')
        app=create_cloud(config,self.store,self.provider)
        with TestClient(app,base_url=BASE) as client:
            self.assertEqual(client.get('/participer/code').status_code,404)
            self.assertFalse(client.get('/api/account').json()['shared_access'])
            self.assertEqual(client.post('/participer/code',json={},headers={'Origin':BASE}).status_code,404)
            self.assertEqual(client.post('/api/management/shared-campaigns',json={},headers={'Origin':BASE}).status_code,401)

    def test_permanent_access_survives_years_and_explicit_logout(self):
        from pzt_experiment.cloud_ops import maintain
        self.config['persistent_experience']=True
        self.store.persistent_experience=True
        sid=self.publish()
        self.store.set_study_state('admin',sid,'open',None)
        shared=SharedAccess(self.store,self.config)
        campaign=shared.create('admin',{'study':sid,'days':None,'capacity':None},True)
        self.assertEqual((campaign['expires'],campaign['capacity']),(-1,0))
        with TestClient(self.app,base_url=BASE) as a:
            self.assertEqual(self.join(a,campaign['code'])[0].status_code,200)
            cookie=a.cookies.get(PARTICIPANT_COOKIE)
            identity=self.store.participant_identity(cookie)
            with self.store.db() as db:db.execute('UPDATE shared_campaigns SET admitted=1000000')
            future=self.store.now()+10*366*86400
            with patch.object(self.store,'now',return_value=future):
                shared.join(campaign['code'],secrets.token_urlsafe(32),'',True)
                self.assertEqual(self.store.participant_identity(cookie)['sub'],identity['sub'])
                maintain(self.store,self.config,self.provider)
                self.assertEqual(self.store.participant_identity(cookie)['sub'],identity['sub'])
            user=a.get('/api/account?participant=1').json()
            r=a.post('/participer/quitter',headers={'Origin':BASE,'X-Chart-CSRF':user['csrf']})
            self.assertEqual(r.status_code,200)
            self.assertNotIn(PARTICIPANT_COOKIE,a.cookies)
            self.assertNotIn('__Host-chart_admission',a.cookies)
            with self.assertRaises(HTTPException):self.store.participant_identity(cookie)

    def test_permanent_policy_preserves_expired_data_but_honors_manual_erasure(self):
        from pzt_experiment.cloud_ops import maintain, delete_subject
        sid,campaign=self.campaign()
        shared=SharedAccess(self.store,self.config)
        login=shared.join(campaign['code'],secrets.token_urlsafe(32),'',True)
        sub=self.store.participant_identity(login['cookie'])['sub']
        with self.store.db() as db:db.execute("UPDATE studies SET state='closed',closes_at='2020-01-01T00:00:00+00:00' WHERE id=?",(sid,))
        result=maintain(self.store,dict(self.config,persistent_experience=True),self.provider)
        self.assertEqual(result['expired_participations'],0)
        with self.store.db() as db:self.assertIsNotNone(db.execute('SELECT 1 FROM accounts WHERE sub=?',(sub,)).fetchone())
        delete_subject(self.store,self.config,self.provider,sub,sid)
        with self.store.db() as db:self.assertIsNone(db.execute('SELECT 1 FROM participant_access WHERE sub=?',(sub,)).fetchone())

    def test_protocol_identical_migration_preserves_progress_code_cookies_and_withdrawal(self):
        from deploy.chart.persistent_experience_release import prepare
        from pzt_experiment.cloud_ops import erase_local, record_deletion
        from pzt_experiment.io import read_json
        import sqlite3
        sid,campaign=self.campaign()
        with TestClient(self.app,base_url=BASE) as a:
            self.assertEqual(self.join(a,campaign['code'])[0].status_code,200)
            user=a.get('/api/account?participant=1').json()
            headers={'Origin':BASE,'X-Chart-CSRF':user['csrf']}
            self.assertEqual(a.post('/etudes/'+sid+'/api/sessions',json=dict(consent=True,adult=True,english=True),headers=headers).status_code,200)
            cookie=a.cookies.get(PARTICIPANT_COOKIE)
            sub=self.store.participant_identity(cookie)['sub']
            before_token=self.store.token(sub,sid)
            self.config['persistent_experience']=True
            receipt=prepare(self.data,self.store,self.config,sid)
            target=receipt['target']
            self.assertEqual(self.store.token(sub,target),before_token)
            self.assertEqual(self.store.participant_identity(cookie)['study'],target)
            self.assertEqual(self.store.participant_identity(cookie)['expires'],-1)
            app=create_cloud(self.config,self.store,self.provider)
            with TestClient(app,base_url=BASE) as b:
                b.cookies.set(PARTICIPANT_COOKIE,cookie)
                result=b.get('/etudes/'+sid+'/api/config')
                self.assertEqual(result.status_code,200,result.text)
                self.assertTrue(result.json()['has_session'])
                self.assertIn('sans échéance',result.json()['retention_notice'])
                self.assertIn('Max-Age=34560000',result.headers['set-cookie'])
                self.assertTrue(b.get('/api/account').json()['persistent_experience'])
            shared=SharedAccess(self.store,self.config)
            result=shared.join(campaign['code'],secrets.token_urlsafe(32),'',True)
            self.assertEqual(result['study'],target)
            self.assertEqual(shared.list()[0]['capacity'],0)
            record_deletion(self.store,self.config,sub,target)
            tombstones=[self.store.decrypt(x.decode()) for k,x in self.s3.objects.items() if k.startswith('deletions/')]
            self.assertEqual({x['study'] for x in tombstones},{sid,target})
            erase_local(self.store,sub,target)
            for version in (sid,target):
                with sqlite3.connect(self.data/'workbench/versions'/version/'responses.sqlite3') as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM sessions').fetchone()[0],0)
