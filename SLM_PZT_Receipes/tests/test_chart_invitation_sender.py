import base64
import contextlib
import hashlib
import io
import json
import os
import time
import unittest
from unittest.mock import Mock, patch
import uuid

from cryptography.fernet import Fernet
from deploy.chart import invitation_sender as relay
from pzt_experiment.invitation_delivery import message


class InvitationSenderTests(unittest.TestCase):
    def setUp(self):
        self.app_secret='SYNTHETIC_PRIVATE_APP_SECRET_NOT_LIVE'
        self.token='a'*43
        self.payload=dict(kind='qa',expires=time.time()+100,email='guest@example.invalid',
            sender='Chart <no-reply@example.invalid>',reply_to='owner@example.invalid',
            subject='Votre invitation personnelle · Chart',token=self.token,
            text=message('https://example.invalid/participer#invitation='+self.token))
        self.sm=Mock();self.sm.get_secret_value.side_effect=lambda SecretId:dict(SecretString=self.app_secret if SecretId=='app' else json.dumps(dict(api_key='SYNTHETIC_SENDING_KEY')))
        self.env=patch.dict(os.environ,dict(APP_SECRET_ARN='app',RESEND_SECRET_ARN='resend'))
        self.env.start();self.addCleanup(self.env.stop)
        self.mid=str(uuid.uuid4())
        self.response=Mock();self.response.__enter__=Mock(return_value=self.response);self.response.__exit__=Mock(return_value=False)
        self.response.read.return_value=json.dumps(dict(id=self.mid)).encode()
        self.opener=Mock();self.opener.open.return_value=self.response

    def event(self,payload=None):
        cipher=Fernet(base64.urlsafe_b64encode(hashlib.sha256(self.app_secret.encode()).digest()))
        return dict(job_id='b'*32,payload=cipher.encrypt(json.dumps(payload or self.payload).encode()).decode())

    def test_acceptance_exact_sender_idempotency_plaintext_only_and_redacted_log(self):
        output=io.StringIO()
        with patch.object(relay.boto3,'client',return_value=self.sm),patch.object(relay.urllib.request,'build_opener',return_value=self.opener),contextlib.redirect_stdout(output):
            result=relay.handler(self.event(),None)
        self.assertEqual(result,dict(status='accepted',message_id=self.mid))
        request=self.opener.open.call_args[0][0];body=json.loads(request.data)
        self.assertEqual(body['from'],self.payload['sender']);self.assertNotIn('html',body)
        self.assertEqual(request.get_header('Idempotency-key'),'chart-invitation/'+'b'*32)
        for private in (self.app_secret,self.token,self.payload['email'],'SYNTHETIC_SENDING_KEY'):
            self.assertNotIn(private,output.getvalue())

    def test_cognito_event_rejected_before_secret_or_send(self):
        with patch.object(relay.boto3,'client',return_value=self.sm):
            self.assertEqual(relay.handler({'triggerSource':'CustomEmailSender_Authentication'},None)['status'],'rejected')
        self.sm.get_secret_value.assert_not_called()

    def test_wrong_sender_expired_research_and_tampered_cipher_are_rejected(self):
        for field,value in [('sender','Chart <no-reply@example.invalid>'),('kind','research'),('expires',0),('token','bad')]:
            payload=dict(self.payload);payload[field]=value
            with patch.object(relay.boto3,'client',return_value=self.sm),patch.object(relay.urllib.request,'build_opener',return_value=self.opener):
                self.assertEqual(relay.handler(self.event(payload),None)['status'],'rejected')
        self.opener.open.assert_not_called()
        with patch.object(relay.boto3,'client',return_value=self.sm):
            self.assertEqual(relay.handler(dict(job_id='b'*32,payload='tampered'),None)['status'],'rejected')

    def test_network_failure_never_claims_acceptance(self):
        self.opener.open.side_effect=TimeoutError('PRIVATE_SENSITIVE_PROVIDER_TEXT')
        with patch.object(relay.boto3,'client',return_value=self.sm),patch.object(relay.urllib.request,'build_opener',return_value=self.opener):
            self.assertEqual(relay.handler(self.event(),None)['status'],'retryable')
