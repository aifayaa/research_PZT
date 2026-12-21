"""Real outbox/HTTP ledger; only provider IO is replaced, never production identity."""
import base64
import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime, timezone
from unittest.mock import Mock

from fastapi import HTTPException
from fastapi.testclient import TestClient

from pzt_experiment.cloud import BASE, create_cloud
from pzt_experiment.cloud_ops import backup_all, delete_subject, restore
from pzt_experiment.invitation_delivery import InvitationDelivery, WINDOW
from tests.test_pzt_cloud import CloudTests


class InvitationDeliveryTests(CloudTests):
    def setUp(self):
        super().setUp()
        self.sender=Mock(return_value={'status':'accepted','message_id':str(uuid.uuid4())})
        self.config.update(participant_access='invitation',auth_mode='email_otp_review',
            review_recipients=['admin@example.invalid'],invitation_sender=self.sender,
            invitation_delivery={'mode':'qa','function_arn':'arn:aws:lambda:eu-west-3:123456789012:function:chart-invitation-sender:qa','from':'Chart <no-reply@example.invalid>','reply_to':'owner@example.invalid'},
            invitation_webhook_secret='whsec_'+base64.b64encode(b'SYNTHETIC_WEBHOOK_SECRET_32_BYTES!!').decode())
        self.client.close();self.app=create_cloud(self.config,self.store,self.provider)
        self.client=TestClient(self.app,base_url=BASE);self.authenticate('admin')
        self.delivery=self.app.state.invitation_delivery

    def prepare(self, sid, email='guest@example.invalid'):
        response=self.client.post('/api/management/invitation-emails/preview',json=dict(study=sid,email=email,days=1),headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def confirm(self, preview, request_id=None):
        value=dict(draft=preview['draft'],request_id=request_id or str(uuid.uuid4()))
        response=self.client.post('/api/management/invitation-emails/confirm',json=value,headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        return response.json(),value

    def token(self, identity):
        with self.store.db() as db:
            return self.store.decrypt(db.execute('SELECT payload FROM invitation_outbox WHERE id=?',(identity,)).fetchone()[0])['token']

    def test_preview_cancel_are_pure_and_confirmation_deduplicates(self):
        sid=self.publish();self.open(sid);preview=self.prepare(sid)
        with self.store.db() as db:
            for table in ('participant_access','direct_invitations','invitation_outbox'):
                self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0],0)
        self.sender.assert_not_called();self.assertNotIn('#invitation=',preview['message'])
        result,value=self.confirm(preview);again=self.client.post('/api/management/invitation-emails/confirm',json=value,headers=self.headers)
        self.assertEqual(again.json()['id'],result['id'])
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM direct_invitations').fetchone()[0],1)
        token=self.token(result['id'])
        self.assertNotIn(token,json.dumps(result));self.assertNotIn(token,self.store.path.read_bytes().decode(errors='ignore'))
        with self.assertRaises(HTTPException):self.store.activate_invitation(token,qa_only=True)
        self.assertTrue(self.delivery.process_one());self.assertFalse(self.delivery.process_one())
        self.assertEqual(self.delivery.status(result['id'])['delivery'],'accepted')
        self.assertEqual(self.store.activate_invitation(token,qa_only=True)['study'],sid)
        with self.store.db() as db:self.assertEqual(db.execute('SELECT payload FROM invitation_outbox').fetchone()[0],'')

    def test_failure_retry_keeps_link_and_old_active_session_until_acceptance(self):
        sid=self.publish();self.open(sid)
        old=self.store.direct_invite('admin',sid,'guest@example.invalid',time.time()+600)
        old_login=self.store.activate_invitation(old['token'],qa_only=True)
        first_sub=self.store.participant_identity(old_login['cookie'])['sub']
        result,_=self.confirm(self.prepare(sid));token=self.token(result['id'])
        self.sender.side_effect=TimeoutError('synthetic secret must never reach logs')
        self.delivery.process_one();self.assertTrue(self.delivery.status(result['id'])['retry_allowed'])
        self.assertEqual(self.store.participant_identity(old_login['cookie'])['sub'],first_sub)
        self.delivery.retry('admin',result['id']);self.assertEqual(self.token(result['id']),token)
        self.sender.side_effect=None;self.delivery.process_one()
        self.assertEqual(self.sender.call_args_list[0],self.sender.call_args_list[1])
        with self.assertRaises(HTTPException):self.store.participant_identity(old_login['cookie'])
        with self.assertRaises(HTTPException):self.store.activate_invitation(old['token'],qa_only=True)
        new_login=self.store.activate_invitation(token,qa_only=True)
        self.assertEqual(self.store.participant_identity(new_login['cookie'])['sub'],first_sub)

    def test_stale_lease_recovery_and_retry_window_limit(self):
        sid=self.publish();self.open(sid);result,_=self.confirm(self.prepare(sid))
        with self.store.db() as db:db.execute("UPDATE invitation_outbox SET state='sending',lease=?,first_attempt=?",(time.time()-100,time.time()-100))
        self.delivery.process_one();self.assertEqual(self.sender.call_count,1)
        second,_=self.confirm(self.prepare(sid,'another@example.invalid'))
        with self.store.db() as db:db.execute("UPDATE invitation_outbox SET state='retryable',first_attempt=? WHERE id=?",(time.time()-WINDOW-1,second['id']))
        self.delivery.process_one();self.assertEqual(self.delivery.status(second['id'])['state'],'expired')
        self.assertFalse(self.delivery.status(second['id'])['retry_allowed'])

    def test_draft_expired_different_actor_research_and_admin_recent_csrf(self):
        sid=self.publish();self.open(sid);preview=self.prepare(sid)
        draft=self.store.decrypt(preview['draft']);draft['until']=0
        with self.assertRaises(HTTPException):self.delivery.confirm('admin',dict(draft=self.store.encrypt(draft),request_id=str(uuid.uuid4())))
        with self.assertRaises(HTTPException):self.delivery.confirm('another',dict(draft=preview['draft'],request_id=str(uuid.uuid4())))
        with self.store.db() as db:db.execute('UPDATE logins SET authenticated_at=0')
        self.assertEqual(self.client.post('/api/management/invitation-emails/preview',json=dict(study=sid,email='guest@example.invalid',days=1),headers=self.headers).status_code,200)
        self.assertEqual(self.client.post('/api/management/invitation-emails/confirm',json={},headers=self.headers).status_code,428)
        self.authenticate('admin');self.assertEqual(self.client.post('/api/management/invitation-emails/preview',json={},headers={'Origin':BASE}).status_code,403)
        self.authenticate('tester');self.assertEqual(self.client.post('/api/management/invitation-emails/preview',json={},headers=self.headers).status_code,403)
        self.authenticate('admin')
        with self.store.db() as db:db.execute("UPDATE studies SET kind='research' WHERE id=?",(sid,))
        self.assertEqual(self.client.post('/api/management/invitation-emails/preview',json=dict(study=sid,email='guest@example.invalid',days=1),headers=self.headers).status_code,409)

    def webhook(self, message_id, kind='email.delivered', occurred=None, identity=None):
        body=json.dumps(dict(type=kind,created_at=datetime.fromtimestamp(occurred or time.time(),timezone.utc).isoformat(),data=dict(email_id=message_id))).encode()
        identity=identity or 'msg_'+uuid.uuid4().hex;timestamp=str(int(time.time()))
        key=base64.b64decode(self.config['invitation_webhook_secret'][6:])
        signature=base64.b64encode(hmac.new(key,identity.encode()+b'.'+timestamp.encode()+b'.'+body,hashlib.sha256).digest()).decode()
        headers={'svix-id':identity,'svix-timestamp':timestamp,'svix-signature':'v1,'+signature,'Content-Type':'application/json'}
        return body,headers

    def test_verified_webhook_before_acceptance_duplicates_order_and_bad_signature(self):
        sid=self.publish();self.open(sid);result,_=self.confirm(self.prepare(sid))
        mid=self.sender.return_value['message_id'];body,headers=self.webhook(mid)
        self.assertEqual(self.client.post('/webhooks/invitations',content=body,headers=headers).status_code,200)
        self.delivery.process_one();self.assertEqual(self.delivery.status(result['id'])['delivery'],'delivered')
        self.client.post('/webhooks/invitations',content=body,headers=headers)
        with self.store.db() as db:self.assertEqual(db.execute('SELECT count(*) FROM invitation_events').fetchone()[0],1)
        body,headers=self.webhook(mid,'email.sent',time.time()-60)
        self.client.post('/webhooks/invitations',content=body,headers=headers)
        self.assertEqual(self.delivery.status(result['id'])['delivery'],'delivered')
        headers['svix-signature']='v1,bad';self.assertEqual(self.client.post('/webhooks/invitations',content=body,headers=headers).status_code,401)
        self.assertEqual(self.client.post('/api/management/maintenance',json={}).status_code,403)

    def test_revoke_during_send_and_deletion_restore_never_resurrect_outbox(self):
        sid=self.publish();self.open(sid);result,_=self.confirm(self.prepare(sid))
        token=self.token(result['id'])
        def network(identity,payload):
            self.store.revoke_direct_invitation('admin',self.store.digest(token))
            return {'status':'accepted','message_id':str(uuid.uuid4())}
        self.sender.side_effect=network;self.delivery.process_one()
        with self.assertRaises(HTTPException):self.store.activate_invitation(token,qa_only=True)
        pending,_=self.confirm(self.prepare(sid,'pending@example.invalid'))
        backup=backup_all(self.store,self.config)
        destination=self.data.parent/'restored-email';restore(self.config,backup['key'],destination)
        import sqlite3
        with sqlite3.connect(destination/'identity.sqlite3') as db:
            self.assertEqual(db.execute('SELECT payload,state FROM invitation_outbox WHERE id=?',(pending['id'],)).fetchone(),('','cancelled'))
        with self.store.db() as db:sub=db.execute('SELECT sub FROM participant_access WHERE email=?',('pending@example.invalid',)).fetchone()[0]
        delete_subject(self.store,self.config,self.provider,sub)
        with self.store.db() as db:self.assertFalse(db.execute('SELECT 1 FROM invitation_outbox WHERE id=?',(pending['id'],)).fetchone())

    def test_closed_study_after_preview_and_duplicate_pending_address_are_refused(self):
        sid=self.publish();self.open(sid);preview=self.prepare(sid);self.confirm(preview)
        with self.assertRaises(HTTPException):self.delivery.confirm('admin',dict(draft=preview['draft'],request_id=str(uuid.uuid4())))
        with self.store.db() as db:db.execute("UPDATE studies SET state='closed' WHERE id=?",(sid,))
        self.delivery.process_one();self.sender.assert_not_called()

    def test_email_release_archives_original_manifests_and_keeps_research_closed(self):
        from deploy.chart.amend_release import amend
        sid=self.publish();self.open(sid)
        original=self.data/'workbench'/'versions'/sid/'pool'/'manifest.json'
        before=original.read_bytes()
        result=amend(self.data,self.store,self.baseline,self.verification,'admin',True,True,True)
        self.assertEqual(original.read_bytes(),before)
        self.assertEqual(self.store.study(result['review_study'])['kind'],'qa')
        with self.store.db() as db:self.assertEqual(db.execute("SELECT count(*) FROM studies WHERE kind='research' AND state='open'").fetchone()[0],0)

    def test_ui_release_is_distinct_preserves_scientific_settings_and_old_manifests(self):
        from deploy.chart.amend_release import amend
        from pzt_experiment.io import read_json
        sid=self.publish();self.open(sid)
        first=amend(self.data,self.store,self.baseline,self.verification,'admin',True,True,True)
        workspace=self.data/'workbench'
        before=read_json(workspace/'experience.json')
        manifests={p:p.read_bytes() for p in (workspace/'versions').glob('*/pool/manifest.json')}
        result=amend(self.data,self.store,self.baseline,self.verification,'admin',True,True,True,True)
        self.assertIn('-ui-v1',result['study'])
        self.assertNotEqual(first['study'],result['study'])
        self.assertEqual(before,read_json(workspace/'experience.json'))
        for path,value in manifests.items():self.assertEqual(path.read_bytes(),value)
        with self.store.db() as db:self.assertEqual(db.execute("SELECT count(*) FROM studies WHERE kind='research' AND state='open'").fetchone()[0],0)
        with self.assertRaises(ValueError):amend(self.data,self.store,self.baseline,self.verification,'admin',True,True,True,True)
        second=amend(self.data,self.store,self.baseline,self.verification,'admin',True,True,True,True,2)
        self.assertIn('-ui-v2',second['study'])
        self.assertEqual(before,read_json(workspace/'experience.json'))
        for path,value in manifests.items():self.assertEqual(path.read_bytes(),value)
        third=amend(self.data,self.store,self.baseline,self.verification,'admin',True,True,True,True,3)
        self.assertIn('-ui-v3',third['study'])
        self.assertEqual(before,read_json(workspace/'experience.json'))
        for path,value in manifests.items():self.assertEqual(path.read_bytes(),value)

    def test_pair_blocked_two_phase_release_is_distinct_and_has_six_review_trials(self):
        from deploy.chart.amend_release import amend
        from pzt_experiment.io import read_json
        sid=self.publish();self.open(sid)
        workspace=self.data/'workbench'
        manifests={p:p.read_bytes() for p in (workspace/'versions').glob('*/pool/manifest.json')}
        result=amend(self.data,self.store,self.baseline,self.verification,'admin',True,True,True,True,8,True)
        self.assertEqual(result['review_trials'],6)
        self.assertIn('-ui-v8',result['study'])
        self.assertEqual(read_json(workspace/'experience.json')['settings']['phases'],['ingredients','full'])
        research=read_json(workspace/'versions'/result['study']/'pool'/'protocol.json')
        review=read_json(workspace/'versions'/result['review_study']/'pool'/'protocol.json')
        for protocol in (research,review):
            self.assertEqual(protocol['phases'],['ingredients','full'])
            self.assertEqual(protocol['trial_order'],'pair-major/1.0')
            self.assertEqual(protocol['version'],'pzt-human-ratings/4.2.0')
            self.assertEqual(protocol['task']['version'],'explanatory-example-fr/2.1')
        for path,value in manifests.items():self.assertEqual(path.read_bytes(),value)
        with self.store.db() as db:self.assertEqual(db.execute("SELECT count(*) FROM studies WHERE kind='research' AND state='open'").fetchone()[0],0)

    def test_expired_admin_cookie_returns_to_login_but_api_remains_unauthorized(self):
        from pzt_experiment.cloud import COOKIE
        self.client.cookies.clear()
        self.client.cookies.set(COOKIE,'expired-local-cookie')
        page=self.client.get('/admin/operations',follow_redirects=False)
        self.assertEqual(page.status_code,303)
        self.assertTrue(page.headers['location'].startswith('/auth/login?next='))
        self.assertEqual(self.client.get('/api/management').status_code,401)
