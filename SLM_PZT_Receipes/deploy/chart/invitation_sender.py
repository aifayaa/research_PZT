"""Dedicated IAM-invoked QA invitation relay. Never accepts Cognito events."""
import base64
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request

import boto3
from cryptography.fernet import Fernet


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def handler(event, context):
    try:
        if set(event) != {'job_id','payload'} or not re.fullmatch(r'[0-9a-f]{32}', event['job_id']):
            raise ValueError()
        secret = boto3.client('secretsmanager')
        app_secret = secret.get_secret_value(SecretId=os.environ['APP_SECRET_ARN'])['SecretString']
        cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(app_secret.encode()).digest()))
        payload = json.loads(cipher.decrypt(event['payload'].encode()))
        if (payload['kind'] != 'qa' or payload['sender'] != os.environ.get('CHART_EMAIL_FROM', 'Chart <no-reply@example.invalid>')
                or payload['reply_to'] != os.environ.get('CHART_REPLY_TO', 'operator@example.invalid')
                or payload['subject'] != 'Votre invitation personnelle · Chart'
                or not time.time() < payload['expires'] <= time.time()+30*86400
                or not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+', payload['email'])
                or len(payload['email'])>254
                or not re.fullmatch(r'[A-Za-z0-9_-]{43}', payload['token'])
                or payload['text'].count(os.environ.get('CHART_PORTAL_URL', 'https://example.invalid')+'/participer#invitation='+payload['token'])!=1
                or len(payload['text'])>4000):
            raise ValueError()
        key = json.loads(secret.get_secret_value(SecretId=os.environ['RESEND_SECRET_ARN'])['SecretString'])['api_key']
    except Exception:
        # No decrypted payload, link, address, code or exception text reaches logs.
        return {'status':'rejected','reason':'invalid_invitation_request'}
    body = json.dumps({'from':payload['sender'],'to':[payload['email']],
                       'reply_to':payload['reply_to'],'subject':payload['subject'],
                       'text':payload['text'], 'tags':[{'name':'chart_invitation','value':event['job_id']}]}).encode()
    request = urllib.request.Request('https://api.resend.com/emails',data=body,method='POST',
        headers={'Authorization':'Bearer '+key,'Content-Type':'application/json',
                 'User-Agent':'Chart-Invitation-Relay/1','Idempotency-Key':'chart-invitation/'+event['job_id']})
    try:
        opener = urllib.request.build_opener(NoRedirect(), urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=8) as response:
            value = json.loads(response.read(65536))
        if not re.fullmatch(r'[0-9a-fA-F-]{36}',value.get('id','')):
            return {'status':'retryable','reason':'delivery_unconfirmed'}
        print(json.dumps({'event':'invitation_provider_accepted','job_id':event['job_id'],'message_id':value['id']}))
        return {'status':'accepted','message_id':value['id']}
    except urllib.error.HTTPError as error:
        return {'status':'retryable' if error.code==429 or error.code>=500 else 'rejected',
                'reason':'provider_unavailable' if error.code==429 or error.code>=500 else 'provider_rejected'}
    except Exception:
        return {'status':'retryable','reason':'delivery_unconfirmed'}
