"""Synthetic tests: real HTTP/state/storage; Cognito mocked only at its boundary."""
import copy
import csv
import io
import json
import tempfile
import time
import unittest
import os
import random
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

import boto3
from botocore.stub import Stubber, ANY
from fastapi import HTTPException
from fastapi.testclient import TestClient

from pzt_experiment.cloud import BASE, COOKIE, EMAIL_COOKIE
from pzt_experiment.cloud_auth import Cognito
from pzt_experiment.configuration import freeze
from pzt_experiment.questionnaire import Questionnaire, merge_profile
from pzt_experiment.profile_analysis import profile_rows
from pzt_experiment.server import create_app
from tests import test_pzt_cloud as cloud_tests
from tests.test_pzt_configuration import corpus


class EmailTests(cloud_tests.CloudTests):
    def test_release_amendment_preserves_identity_data_and_old_manifests(self):
        from deploy.chart.amend_release import amend
        from pzt_experiment.cloud_ops import backup_all, restore
        from pzt_experiment.cloud_store import CloudStore
        from pzt_experiment.io import file_hash, read_json
        sid=self.publish()
        self.open(sid)
        self.redeem(self.invite(sid))
        self.enroll(sid)
        original=file_hash(self.data/'workbench'/'versions'/sid/'pool'/'manifest.json')
        snapshot=backup_all(self.store,self.config)
        destination=Path(self.case.name)/'amended'
        restore(self.config,snapshot['key'],destination)
        migrated=CloudStore(destination,self.config['secret'])
        result=amend(destination,migrated,self.baseline,self.verification)
        self.assertEqual(migrated.study(result['study'])['state'],'draft')
        self.assertEqual(file_hash(destination/'workbench'/'versions'/sid/'pool'/'manifest.json'),original)
        self.assertTrue(read_json(destination/'workbench'/'versions.json')['versions'][0]['archived'])
        with migrated.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM accounts').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM logins').fetchone()[0],0)
        import sqlite3
        with sqlite3.connect(destination/'workbench'/'versions'/sid/'responses.sqlite3') as db:
            self.assertEqual(db.execute('SELECT count(*) FROM sessions').fetchone()[0],1)

    def start_email(self):
        self.client.cookies.clear()
        self.provider.begin_email.return_value = dict(kind="login", username="synthetic",session="PRIVATE_PROVIDER_SESSION")
        return self.client.post('/auth/email/start',json={"email":"person@example.invalid","next":"/admin"},headers={"Origin":BASE})

    def test_email_success_no_totp_one_use_and_no_token_leak(self):
        self.assertEqual(self.start_email().status_code,200)
        status=self.client.get('/auth/email').json()
        self.assertEqual(status['email'],'person@example.invalid')
        self.assertNotIn('session',status)
        self.provider.verify_email.return_value=({"sub":"ordinary","cognito:username":"synthetic","email":"person@example.invalid","exp":time.time()+3600,"auth_time":time.time()},{"id_token":"PRIVATE_ID_TOKEN"})
        r=self.client.post('/auth/email/verify',json={"code":"123456"},headers={"Origin":BASE})
        self.assertEqual(r.status_code,200,r.text)
        self.assertNotIn('PRIVATE',r.text)
        self.assertTrue(self.client.get('/api/account').json()['authenticated'])
        user=self.client.get('/api/account').json()
        self.assertFalse(user['admin'])
        self.assertEqual(self.client.post('/auth/email/verify',json={"code":"123456"},headers={"Origin":BASE,"X-Chart-CSRF":user['csrf']}).status_code,400)
        self.assertEqual(self.client.get('/api/settings').status_code,403)

    def test_email_expiry_reload_resend_and_attempt_budget(self):
        self.assertEqual(self.start_email().status_code,200)
        old=self.client.cookies.get(EMAIL_COOKIE)
        self.assertEqual(self.client.post('/auth/email/resend',json={},headers={"Origin":BASE}).status_code,429)
        self.provider.verify_email.side_effect=HTTPException(400,"Code incorrect")
        for _ in range(5):
            self.assertEqual(self.client.post('/auth/email/verify',json={'code':'123456'},headers={'Origin':BASE}).status_code,400)
        self.assertEqual(self.provider.verify_email.call_count,5)
        self.client.post('/auth/email/verify',json={'code':'123456'},headers={'Origin':BASE})
        self.assertEqual(self.provider.verify_email.call_count,5)
        with self.store.db() as db:
            db.execute('UPDATE email_flows SET expires=0,sent_at=sent_at-61')
            db.execute('UPDATE email_limits SET at=at-61')
        self.assertTrue(self.client.get('/auth/email').json()['expired'])
        self.assertEqual(self.client.post('/auth/email/resend',json={},headers={'Origin':BASE}).status_code,200)
        self.assertNotEqual(old,self.client.cookies.get(EMAIL_COOKIE))
        with self.assertRaises(HTTPException):self.store.email_flow(old)

    def test_auth_origin_email_validation_and_persistent_limits(self):
        self.client.cookies.clear()
        self.assertEqual(self.client.post('/auth/email/start',json={'email':'person@example.invalid'}).status_code,403)
        for email in ('bad', 12, 'a@b.invalid\r\nInjected: x'):
            self.assertEqual(self.client.post('/auth/email/start',json={'email':email},headers={'Origin':BASE}).status_code,422)
        self.start_email()
        self.client.cookies.clear()
        self.assertEqual(self.client.post('/auth/email/start',json={'email':'person@example.invalid'},headers={'Origin':BASE}).status_code,429)
        self.assertFalse(self.client.get('/auth/email').json()['pending'])

    def test_reauthentication_cannot_switch_identity(self):
        self.provider.begin_email.return_value=dict(kind='login',username='admin',session='PRIVATE')
        self.assertEqual(self.client.post('/auth/email/start',json={'email':'other@example.invalid'},headers=self.headers).status_code,409)
        self.assertEqual(self.client.post('/auth/email/start',json={'email':'admin@example.invalid'},headers=self.headers).status_code,200)
        self.provider.verify_email.return_value=({'sub':'other'}, {})
        self.assertEqual(self.client.post('/auth/email/verify',json={'code':'123456'},headers=self.headers).status_code,403)


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        baseline,verification,draft=corpus(self.root)
        self.pool=self.root/'pool'
        freeze(draft,baseline,verification,self.pool,reason='Synthetic questionnaire tests')
        self.client=TestClient(create_app(self.pool,self.root/'responses.sqlite3','x'*32,debug_delay=0))
        self.admin={'Authorization':'Bearer '+'x'*32}
        self.assertEqual(self.client.post('/api/sessions',json={'consent':True,'adult':True,'english':True}).status_code,200)

    def tearDown(self):self.client.close();self.temp.cleanup()

    def ratings(self):
        while True:
            trial=self.client.get('/api/trial').json()
            if trial['done']:break
            r=self.client.post('/api/responses',json=dict(trial_id=trial['trial_id'],rating=4,confidence=3))
            self.assertEqual(r.status_code,200)

    def export(self):return self.client.get('/api/admin/export',headers=self.admin).json()

    def test_questionnaire_is_after_ratings_and_does_not_gate_outcome(self):
        self.assertEqual(self.client.get('/api/questionnaire').status_code,409)
        self.ratings()
        data=self.export()
        self.assertEqual(data['schema'],'pzt-export/2.0')
        self.assertEqual(len(data['responses']),6)
        self.assertFalse(data['questionnaires'])
        self.assertNotIn('cooking_experience',data['sessions'][0]['profile'])
        accepted={s['participant_id']:s for s in data['sessions']}
        rows=profile_rows(data,[r for r in data['responses'] if r['phase']=='full'],accepted)
        self.assertEqual(len(rows),3)
        self.assertTrue(all(r['home_preparations']=='' for r in rows))

    def test_profile_progressive_validation_familiarity_exports_and_erasure(self):
        self.ratings()
        first=self.client.get('/api/questionnaire').json()
        self.assertNotIn('professional_days',[f['id'] for f in first['instrument']['fields']])
        self.assertEqual(self.client.post('/api/questionnaire/profile',json={'complete':True}).status_code,422)
        p={'status':'answered','value':'current'}
        self.assertEqual(self.client.post('/api/questionnaire/profile',json={'answers':{'professional':p}}).status_code,200)
        refreshed=self.client.get('/api/questionnaire').json()
        self.assertIn('professional_days',[f['id'] for f in refreshed['instrument']['fields']])
        self.assertEqual(refreshed['answers']['professional'],p)
        self.assertEqual(self.client.post('/api/questionnaire/profile',json={'answers':{'professional_days':{'status':'answered','value':8}}}).status_code,422)
        answers={f['id']:{'status':'declined','value':None} for f in refreshed['instrument']['fields'] if f['id']!='professional'}
        answers['home_preparations']={'status':'answered','value':0}
        answers['professional_years']={'status':'answered','value':0.5}
        self.assertEqual(self.client.post('/api/questionnaire/profile',json={'answers':answers,'complete':True}).status_code,200)
        recipes=refreshed['recipes']
        self.assertEqual(len({r['recipe_id'] for r in recipes}),len(recipes))
        self.assertEqual(self.client.post('/api/questionnaire/familiarity',json={'recipe_id':'unassigned','answer':'never'}).status_code,422)
        for r in recipes:
            self.assertEqual(self.client.post('/api/questionnaire/familiarity',json={'recipe_id':r['recipe_id'],'answer':'declined'}).status_code,200)
        self.assertTrue(self.client.get('/api/questionnaire').json()['done'])
        self.assertEqual(self.client.post('/api/questionnaire/familiarity',json={'recipe_id':recipes[0]['recipe_id'],'answer':'never'}).status_code,409)
        data=self.export()
        self.assertEqual(data['questionnaires'][0]['answers']['home_preparations']['value'],0)
        participants=list(csv.DictReader(io.StringIO(self.client.get('/api/admin/export?format=participants',headers=self.admin).text)))
        self.assertEqual(participants[0]['home_preparations'],'0')
        self.assertEqual(participants[0]['training_status'],'declined')
        self.assertNotIn('email',participants[0])
        self.client.delete('/api/session')
        data=self.export()
        self.assertFalse(data['questionnaires']);self.assertFalse(data['responses'])

    def test_profile_input_edge_cases_and_conditional_reset(self):
        for value in (True,-1,float('nan'),float('inf'),'5'):
            with self.assertRaises(ValueError):merge_profile({}, {'regular_years':{'status':'answered','value':value}})
        p=merge_profile({}, {'professional':{'status':'answered','value':'current'},'professional_years':{'status':'answered','value':3}})
        p=merge_profile(p,{'professional':{'status':'answered','value':'never'}})
        self.assertNotIn('professional_years',p)
        with self.assertRaises(ValueError):merge_profile({}, {'unrecognized':{'status':'declined','value':None}})
        with self.assertRaises(ValueError):merge_profile({}, {'self_skill':{'status':'declined','value':0}})
        with self.assertRaises(ValueError):Questionnaire(labels={'arbitrary':'Invalid labels'})

    def test_ordinal_profile_real_r_runtime_synthetic_only(self):
        from pzt_experiment.profile_analysis import PREDICTORS
        executable=shutil.which('Rscript')
        if not executable:self.skipTest('Rscript unavailable')
        library=Path(__file__).resolve().parents[1]/'output_experiment'/'R-library'
        env=dict(os.environ,R_LIBS_USER=str(library))
        probe=subprocess.run([executable,'-e','stopifnot(requireNamespace("ordinal",quietly=TRUE))'],env=env,capture_output=True)
        if probe.returncode:self.skipTest('Pinned ordinal library unavailable')
        path=self.root/'synthetic-profile.csv';output=self.root/'models.csv'
        rng=random.Random(4512)
        with path.open('w',newline='') as handle:
            writer=csv.DictWriter(handle,fieldnames=['participant_id','pair_id','rating','distance',*PREDICTORS,'familiarity_source','familiarity_target'])
            writer.writeheader()
            for participant in range(36):
                profile=dict(occupation=['employed','student','retired'][participant%3],professional=['current','past','never'][participant%3],professional_years=participant%9,regular_years=participant%13,home_preparations=participant%7,professional_days=participant%6,training=['none','leisure','completed'][participant%3],self_skill=1+participant%7)
                for pair in range(15):
                    writer.writerow(dict(participant_id=participant,pair_id=pair,rating=rng.randint(1,6),distance=pair/10,**profile,familiarity_source=['never','once_twice','three_plus'][rng.randrange(3)],familiarity_target=['never','once_twice','three_plus'][rng.randrange(3)]))
        script=Path(__file__).resolve().parents[1]/'pzt_experiment'/'profile_analysis.R'
        result=subprocess.run([executable,str(script),str(path),str(output)],env=env,capture_output=True,text=True,timeout=90)
        self.assertEqual(result.returncode,0,result.stderr)
        with output.open() as handle:models=list(csv.DictReader(handle))
        self.assertEqual({r['model'] for r in models},set(PREDICTORS)|{'familiarity'})
        self.assertTrue(any(r['status']=='FIT_COMPLETED' for r in models))
        self.assertNotIn('p_value',models[0])


class CognitoWireTests(unittest.TestCase):
    def setUp(self):
        self.p=Cognito.__new__(Cognito)
        self.p.client='client123';self.p.pool='eu-west-3_example';self.p.client_secret='synthetic-secret'
        self.p.aws=boto3.client('cognito-idp',region_name='eu-west-3',aws_access_key_id='synthetic',aws_secret_access_key='synthetic')
        self.stub=Stubber(self.p.aws);self.stub.activate()

    def tearDown(self):self.stub.assert_no_pending_responses();self.stub.deactivate()

    def signed_result(self,email='person@example.invalid'):
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        self.p.issuer='https://cognito-idp.eu-west-3.amazonaws.com/'+self.p.pool
        self.p.jwks=Mock()
        self.p.jwks.get_signing_key_from_jwt.return_value=SimpleNamespace(key=key.public_key())
        claims=dict(iss=self.p.issuer,aud=self.p.client,exp=int(time.time())+3600,iat=int(time.time()),auth_time=int(time.time()),sub='11111111-1111-1111-1111-111111111111',email=email,email_verified=True,token_use='id',**{'cognito:username':'person'})
        return {'AuthenticationResult':{'IdToken':jwt.encode(claims,key,algorithm='RS256'),'AccessToken':'synthetic-access','RefreshToken':'synthetic-refresh'}}

    def test_signup_confirmation_opens_login_with_same_code(self):
        self.stub.add_response('confirm_sign_up',{'Session':'c'*24},{'ClientId':self.p.client,'Username':'person','SecretHash':self.p.secret_hash('person'),'ConfirmationCode':'123456','ForceAliasCreation':False,'Session':'s'*24})
        self.stub.add_response('initiate_auth',self.signed_result(),{'ClientId':self.p.client,'AuthFlow':'USER_AUTH','Session':'c'*24,'AuthParameters':{'USERNAME':'person','SECRET_HASH':self.p.secret_hash('person'),'PREFERRED_CHALLENGE':'EMAIL_OTP'}})
        claims,tokens=self.p.verify_email(dict(kind='signup',username='person',email='person@example.invalid',session='s'*24),'123456')
        self.assertEqual(claims['email'],'person@example.invalid')
        self.assertIn('refresh_token',tokens)

    def test_signed_token_for_different_email_is_rejected(self):
        self.stub.add_response('respond_to_auth_challenge',self.signed_result(email='other@example.invalid'))
        with self.assertRaises(HTTPException) as caught:
            self.p.verify_email(dict(kind='login',username='person',email='person@example.invalid',session='s'*24),'123456')
        self.assertEqual(caught.exception.status_code,401)

    def test_existing_account_email_otp_parameters(self):
        self.stub.add_response('admin_get_user',{'Username':'existing','Enabled':True,'UserStatus':'CONFIRMED'}, {'UserPoolId':self.p.pool,'Username':'person@example.invalid'})
        self.stub.add_response('initiate_auth',{'ChallengeName':'EMAIL_OTP','Session':'s'*24},{'ClientId':self.p.client,'AuthFlow':'USER_AUTH','AuthParameters':{'USERNAME':'existing','SECRET_HASH':self.p.secret_hash('existing'),'PREFERRED_CHALLENGE':'EMAIL_OTP'}})
        result=self.p.begin_email('person@example.invalid')
        self.assertEqual(result['kind'],'login')

    def test_unconfirmed_resends_without_admin_confirmation(self):
        self.stub.add_response('admin_get_user',{'Username':'pending','Enabled':True,'UserStatus':'UNCONFIRMED'})
        self.stub.add_response('resend_confirmation_code',{}, {'ClientId':self.p.client,'Username':'pending','SecretHash':self.p.secret_hash('pending')})
        self.assertEqual(self.p.begin_email('person@example.invalid')['kind'],'signup')

    def test_new_account_signup_has_no_password(self):
        self.stub.add_client_error('admin_get_user','UserNotFoundException')
        self.stub.add_response('sign_up',{'UserConfirmed':False,'UserSub':'11111111-1111-1111-1111-111111111111','Session':'s'*24},{'ClientId':self.p.client,'Username':'person@example.invalid','SecretHash':self.p.secret_hash('person@example.invalid'),'UserAttributes':[{'Name':'email','Value':'person@example.invalid'}]})
        self.assertEqual(self.p.begin_email('person@example.invalid')['kind'],'signup')

    def test_bad_otp_is_safe_provider_error(self):
        self.stub.add_client_error('respond_to_auth_challenge','CodeMismatchException',service_message='PRIVATE_PROVIDER_ERROR')
        with self.assertRaises(HTTPException) as caught:self.p.verify_email({'username':'person','kind':'login','session':'s'*24},'123456')
        self.assertEqual(caught.exception.status_code,400)
        self.assertNotIn('PRIVATE',caught.exception.detail)
