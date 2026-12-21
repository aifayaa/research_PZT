"""Cognito CustomEmailSender -> Resend. Delivery only; never validates identities.

All external errors are sanitized: never log an event, address, code or API key.
Python >=3.11 and the separate requirements-resend.lock are needed for decryption.
"""
import base64
import hashlib
import html
import json
import os
import re
from email.utils import parseaddr
from functools import lru_cache
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import boto3
from botocore.config import Config

EMAIL_API_URL = 'https://api.resend.com/emails'
PORTAL = os.environ.get('CHART_PORTAL_URL', 'https://example.invalid/compte')
CODE_SUBJECTS = {
    'Authentication': 'Chart — votre code de connexion',
    'SignUp': 'Chart — confirmez votre adresse email',
    'ResendCode': 'Chart — votre nouveau code de confirmation',
    'ForgotPassword': 'Chart — réinitialisez votre mot de passe',
    'UpdateUserAttribute': 'Chart — confirmez votre nouvelle adresse',
    'VerifyUserAttribute': 'Chart — vérifiez votre adresse email',
    'AdminCreateUser': 'Chart — votre accès initial',
}
AWS_CONFIG = Config(connect_timeout=2, read_timeout=3, retries={'total_max_attempts':1})


class SenderError(RuntimeError):
    """Only a fixed, non-personal reason may cross the Lambda logging boundary."""


def address(value):
    if not isinstance(value, str) or len(value) > 254 or re.search(r'[\s\x00-\x1f\x7f<>]', value):
        raise SenderError('invalid_email_address')
    if not re.fullmatch(r'[^@]+@[^@.]+(?:\.[^@.]+)+', value):
        raise SenderError('invalid_email_address')
    return value.lower()


def configuration():
    try:
        pool, region = os.environ['USER_POOL_ID'], os.environ['AWS_REGION']
        key, secret = os.environ['KMS_KEY_ARN'], os.environ['RESEND_SECRET_ARN']
        if not pool.startswith(region+'_'):
            raise ValueError()
        match = re.fullmatch(r'arn:aws:kms:([^:]+):(\d{12}):key/([\w-]+)', key)
        if not match or match[1] != region:
            raise ValueError()
        if not secret.startswith('arn:aws:secretsmanager:'+region+':'+match[2]+':secret:'):
            raise ValueError()
        from_header = os.environ['EMAIL_FROM']
        if any(ord(c) < 32 or ord(c) == 127 for c in from_header):
            raise ValueError()
        sender = address(parseaddr(from_header)[1])
        if sender.split('@')[1] != os.environ.get('CHART_EMAIL_DOMAIN', 'example.invalid'):
            raise ValueError()
        mode = os.environ['DELIVERY_MODE']
        recipients = json.loads(os.environ['REVIEW_RECIPIENTS'])
        if not isinstance(recipients, list):
            raise ValueError()
        allowed = {address(item) for item in recipients}
        if mode not in ('review','production') or (mode == 'review' and not allowed) or (mode == 'production' and allowed):
            raise ValueError()
        return dict(pool=pool, region=region, key=key, secret=secret,
                    sender=from_header, mode=mode, allowed=allowed)
    except Exception:
        raise SenderError('invalid_sender_configuration') from None


@lru_cache(maxsize=4)
def kms_keyring(key_arn, region):
    from aws_cryptographic_material_providers.mpl import AwsCryptographicMaterialProviders
    from aws_cryptographic_material_providers.mpl.config import MaterialProvidersConfig
    from aws_cryptographic_material_providers.mpl.models import CreateAwsKmsKeyringInput
    provider = AwsCryptographicMaterialProviders(config=MaterialProvidersConfig())
    return provider.create_aws_kms_keyring(input=CreateAwsKmsKeyringInput(
        kms_key_id=key_arn, kms_client=boto3.client('kms', region_name=region, config=AWS_CONFIG)))


def decrypt_code(encoded, key_arn, pool, region):
    """Use the envelope SDK, not kms.decrypt on the Cognito event code itself."""
    try:
        import aws_encryption_sdk
        ciphertext = base64.b64decode(encoded, validate=True)
        if not ciphertext or len(ciphertext) > 16384:
            raise ValueError()
        # Cognito's documented policy accepts legacy non-committing ciphertexts.
        client = aws_encryption_sdk.EncryptionSDKClient(
            commitment_policy=aws_encryption_sdk.CommitmentPolicy.REQUIRE_ENCRYPT_ALLOW_DECRYPT)
        plaintext, header = client.decrypt(source=ciphertext, keyring=kms_keyring(key_arn, region))
        if header.encryption_context.get('userpool-id') != pool:
            raise ValueError()
        return plaintext.decode('utf-8')
    except Exception:
        raise SenderError('code_decryption_failed') from None


def api_key(secret_arn, region):
    # Read each invocation so a rotation/revocation is not hidden by a warm cache.
    try:
        raw = boto3.client('secretsmanager', region_name=region, config=AWS_CONFIG).get_secret_value(SecretId=secret_arn)['SecretString']
        key = json.loads(raw)['api_key']
        if not isinstance(key, str) or not re.fullmatch(r're_[A-Za-z0-9_-]+', key):
            raise ValueError()
        return key
    except Exception:
        raise SenderError('provider_secret_unavailable') from None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward the authorization header to another URL.


def send_email(payload, key, dedup):
    try:
        request = Request(EMAIL_API_URL, data=json.dumps(payload, ensure_ascii=False).encode(), method='POST', headers={
            'Authorization':'Bearer '+key, 'Content-Type':'application/json',
            'Idempotency-Key':dedup, 'User-Agent':'chart-cognito-email/1.0',
        })
        with build_opener(NoRedirect()).open(request, timeout=3) as response:
            if not 200 <= response.status < 300:
                raise ValueError()
            raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError()
            identifier = json.loads(raw)['id']
            if not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', identifier):
                raise ValueError()
            return identifier
    except HTTPError as error:
        try:
            error.close()
        finally:
            raise SenderError('provider_send_failed') from None
    except Exception:
        # Do not include provider error bodies: they can contain recipient data.
        raise SenderError('provider_send_failed') from None


def handler(event, context):
    try:
        config = configuration()
        if (not isinstance(event, dict) or event.get('version') != '1'
                or event.get('userPoolId') != config['pool'] or event.get('region') != config['region']):
            raise SenderError('invalid_cognito_event')
        trigger = event.get('triggerSource', '')
        source = trigger.removeprefix('CustomEmailSender_') if hasattr(trigger, 'removeprefix') else ''
        if trigger != 'CustomEmailSender_'+source or source not in (*CODE_SUBJECTS, 'AccountTakeOverNotification'):
            raise SenderError('unsupported_trigger')
        request = event.get('request', {})
        if request.get('type') != 'customEmailSenderRequestV1':
            raise SenderError('unsupported_request_version')
        recipient = address(request.get('userAttributes', {}).get('email'))
        if config['mode'] == 'review' and recipient not in config['allowed']:
            raise SenderError('recipient_not_allowed')
        encoded = request.get('code')
        if source == 'AccountTakeOverNotification':
            # Unlike code events, these notifications have no unique ciphertext.
            # Do not suppress distinct security alerts with the same body for 24h.
            notification_id = getattr(context, 'aws_request_id', None)
            if not notification_id:
                raise SenderError('missing_notification_invocation_id')
            subject = 'Chart — alerte de sécurité'
            text = 'Une tentative de prise de contrôle de votre compte a été signalée. Consultez votre compte : '+PORTAL
        else:
            notification_id = None
            if not isinstance(encoded, str) or not encoded or len(encoded) > 24000:
                raise SenderError('missing_encrypted_code')
            code = decrypt_code(encoded, config['key'], config['pool'], config['region'])
            if source == 'AdminCreateUser':
                code = html.unescape(code)  # Only temporary passwords are escaped by Cognito.
                if not code or len(code) > 1024 or any(ord(c) < 32 or ord(c) == 127 for c in code):
                    raise SenderError('invalid_temporary_password')
                text = 'Votre mot de passe temporaire est : '+code
            else:
                if not re.fullmatch(r'[0-9]{4,12}', code):
                    raise SenderError('invalid_plaintext_code')
                text = 'Votre code est : '+code
            subject = CODE_SUBJECTS[source]
            text += '\n\nNe partagez jamais ce code ou mot de passe. Si vous n’avez pas demandé cet email, ignorez-le.\n'+PORTAL
        payload = dict(from_=config['sender'], to=[recipient], subject=subject, text=text,
                       html='<p>'+html.escape(text).replace('\n','<br>')+'</p>')
        payload['from'] = payload.pop('from_')
        # Encrypted code, not short plaintext OTP: no offline OTP guessing via the hash.
        # Including content prevents reuse of a key with a changed email template.
        dedup = 'chart-cognito/'+hashlib.sha256(json.dumps(
            [config['pool'], source, encoded, notification_id, payload], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        identifier = send_email(payload, api_key(config['secret'], config['region']), dedup)
        print(json.dumps({'event':'email_provider_accepted', 'trigger':source, 'message_id':identifier}))
        return None  # Cognito ignores the response; do not echo its secret-bearing event.
    except SenderError:
        raise
    except Exception:
        raise SenderError('email_delivery_failed') from None
