"""Review mode uses real OAuth semantics; no production auth bypass is introduced."""
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException

from fastapi.testclient import TestClient

from pzt_experiment.cloud import BASE, COOKIE, STATE_COOKIE, create_cloud
from pzt_experiment.cloud_auth import Cognito
from pzt_experiment.io import read_json, file_hash
from tests import test_pzt_cloud as fixtures
from deploy.chart.deployment_preflight import review_checks
from deploy.chart.amend_release import amend


class HostedReviewTests(fixtures.CloudTests):
    def setUp(self):
        super().setUp()
        self.client.close()
        self.config['auth_mode']='hosted_review'
        self.app=create_cloud(self.config,self.store,self.provider)
        self.client=TestClient(self.app,base_url=BASE)
        self.authenticate('admin')

    def begin(self):
        response=self.client.get('/auth/login?next=/admin',follow_redirects=False)
        self.assertEqual(response.status_code,303)
        self.assertEqual(response.headers['location'],'https://example.invalid/login')
        state=self.client.cookies.get(STATE_COOKIE)
        args=self.provider.authorization_url.call_args.args
        self.assertEqual(state,args[0])
        self.assertGreaterEqual(len(args[1]),43)
        self.assertGreaterEqual(len(args[2]),32)
        return state

    def test_hosted_callback_session_and_replay(self):
        self.client.cookies.clear()
        state=self.begin()
        self.provider.exchange.return_value=({'sub':'admin','email':'admin@example.invalid','cognito:username':'admin','exp':time.time()+3600,'auth_time':time.time()}, {'id_token':'PRIVATE_SYNTHETIC_TOKEN'})
        response=self.client.get('/auth/callback',params={'state':state,'code':'SYNTHETIC'},follow_redirects=False)
        self.assertEqual(response.headers['location'],'/admin')
        self.assertNotIn('PRIVATE',response.text)
        self.assertTrue(self.client.get('/api/account').json()['admin'])
        self.assertEqual(self.client.get('/api/account').json()['auth_mode'],'hosted_review')
        self.assertEqual(self.client.get('/api/settings').status_code,200)
        self.client.cookies.set(STATE_COOKIE,state)
        response=self.client.get('/auth/callback',params={'state':state,'code':'SYNTHETIC'},follow_redirects=False)
        self.assertIn('expired=1',response.headers['location'])
        self.assertEqual(self.provider.exchange.call_count,1)

    def test_callback_wrong_state_and_expiry_do_not_exchange(self):
        self.client.cookies.clear()
        state=self.begin()
        self.client.get('/auth/callback',params={'state':'wrong','code':'SYNTHETIC'},follow_redirects=False)
        self.provider.exchange.assert_not_called()
        self.client.cookies.set(STATE_COOKIE,state)
        with self.store.db() as db:db.execute('UPDATE oauth SET expires=0')
        self.client.get('/auth/callback',params={'state':state,'code':'SYNTHETIC'},follow_redirects=False)
        self.provider.exchange.assert_not_called()
        self.assertFalse(self.client.get('/api/account').json()['authenticated'])

    def test_reauth_cannot_switch_account(self):
        state=self.begin()
        self.provider.exchange.return_value=({'sub':'ordinary'}, {})
        response=self.client.get('/auth/callback',params={'state':state,'code':'SYNTHETIC'},follow_redirects=False)
        self.assertIn('expired=1',response.headers['location'])
        self.assertEqual(self.client.get('/api/account').json()['email'],'admin@example.invalid')

    def test_native_email_endpoints_disabled(self):
        for endpoint in ('start','resend','verify'):
            self.assertEqual(self.client.post('/auth/email/'+endpoint,json={'code':'123456','email':'x@example.invalid'},headers=self.headers).status_code,409)
        self.provider.begin_email.assert_not_called()
        self.provider.verify_email.assert_not_called()

    def test_open_research_refused_at_startup_and_runtime(self):
        sid=self.publish('research')
        response=self.client.post('/api/management/studies/'+sid+'/state',json={'state':'open','governance':{'approved':True}},headers=self.headers)
        self.assertEqual(response.status_code,409)
        with self.store.db() as db:db.execute("UPDATE studies SET state='open' WHERE id=?",(sid,))
        with self.assertRaises(ValueError):create_cloud(self.config,self.store,self.provider)
        self.assertEqual(self.client.get('/etudes/'+sid+'/api/config').status_code,403)

    def test_review_migration_grants_existing_owner_and_preserves_original(self):
        sid=self.publish('research')
        original=file_hash(self.data/'workbench'/'versions'/sid/'pool'/'manifest.json')
        result=amend(self.data,self.store,self.baseline,self.verification,review_sub='admin')
        self.assertEqual(file_hash(self.data/'workbench'/'versions'/sid/'pool'/'manifest.json'),original)
        self.assertEqual(self.store.study(result['study'])['state'],'draft')
        self.assertEqual(self.store.permitted('admin',result['review_study'])['kind'],'qa')
        self.assertEqual(result['review_trials'],9)
        protocol=read_json(self.data/'workbench'/'versions'/result['review_study']/'pool'/'protocol.json')
        self.assertTrue(all(len(items)==3 for items in protocol['lists']))
        self.assertIsNotNone(protocol['questionnaire'])
        self.assertEqual(read_json(self.data/'workbench'/'experience.json')['settings']['total_pairs'],self.draft['settings']['total_pairs'])

    def test_review_preflight_is_explicit_and_checks_callback(self):
        client=dict(AllowedOAuthFlows=['code'],AllowedOAuthFlowsUserPoolClient=True,CallbackURLs=[BASE+'/auth/callback'],AllowedOAuthScopes=['openid','email','aws.cognito.signin.user.admin'])
        config=dict(auth_mode='hosted_review',domain='https://example.invalid')
        self.assertTrue(all(review_checks(config,client).values()))
        config['auth_mode']='synthetic'
        self.assertFalse(all(review_checks(config,client).values()))
        client['CallbackURLs']=['https://example.invalid']
        self.assertFalse(review_checks(config,client)['registered_callback'])


class HostedTokenTests(unittest.TestCase):
    def test_real_signature_nonce_auth_time_and_exchange_arguments(self):
        provider=Cognito.__new__(Cognito)
        provider.client='synthetic-client';provider.client_secret='synthetic-secret'
        provider.domain='https://example.invalid';provider.issuer='https://issuer.example.invalid'
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        provider.jwks=Mock()
        provider.jwks.get_signing_key_from_jwt.return_value=SimpleNamespace(key=key.public_key())
        claims=dict(iss=provider.issuer,aud=provider.client,sub='synthetic',email='qa@example.invalid',email_verified=True,nonce='expected-nonce',token_use='id',exp=int(time.time())+3600,iat=int(time.time()),auth_time=int(time.time()),**{'cognito:username':'synthetic'})
        for invalid in (None,'nonce','auth_time','email_verified'):
            value=dict(claims)
            if invalid=='auth_time':value.pop('auth_time')
            elif invalid=='nonce':value['nonce']='incorrect'
            elif invalid=='email_verified':value['email_verified']=False
            token=jwt.encode(value,key,algorithm='RS256')
            with patch('pzt_experiment.cloud_auth.httpx.post',return_value=SimpleNamespace(status_code=200,json=lambda:{'id_token':token})) as post:
                if invalid:
                    with self.assertRaises(HTTPException):provider.exchange('synthetic-code','verifier','expected-nonce',BASE)
                else:
                    result,_=provider.exchange('synthetic-code','verifier','expected-nonce',BASE)
                    self.assertEqual(result['sub'],'synthetic')
                    self.assertEqual(post.call_args.kwargs['data']['code_verifier'],'verifier')
                    self.assertEqual(post.call_args.kwargs['data']['redirect_uri'],BASE+'/auth/callback')
