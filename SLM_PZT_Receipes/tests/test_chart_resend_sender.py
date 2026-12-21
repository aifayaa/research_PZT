"""Local boundary tests; no AWS writes, Resend calls or real email delivery."""
import base64
import copy
import io
import json
import os
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock, patch

from deploy.chart import resend_sender as sender
from deploy.chart.configure_resend_sender import plan_pool_update
from deploy.chart.resend_review_preflight import review_checks, inspect as inspect_review


POOL = 'eu-west-3_test'
KEY = 'arn:aws:kms:eu-west-3:123456789012:key/12345678-1234-1234-1234-123456789012'
ALIAS = 'arn:aws:lambda:eu-west-3:123456789012:function:chart-auth-email:review'
ENV = {
    'AWS_REGION': 'eu-west-3', 'USER_POOL_ID': POOL, 'KMS_KEY_ARN': KEY,
    'RESEND_SECRET_ARN': 'arn:aws:secretsmanager:eu-west-3:123456789012:secret:chart/resend-test-abcdef',
    'EMAIL_FROM': 'Chart <no-reply@example.invalid>',
    'DELIVERY_MODE': 'review', 'REVIEW_RECIPIENTS': '["owner@example.invalid"]',
}


def event(source='Authentication'):
    return dict(version='1', region='eu-west-3', userPoolId=POOL,
                triggerSource='CustomEmailSender_'+source,
                request=dict(type='customEmailSenderRequestV1',
                             code=base64.b64encode(b'SYNTHETIC_CIPHERTEXT').decode(),
                             userAttributes={'email':'owner@example.invalid'}))


class SenderTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ENV, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        output = redirect_stdout(io.StringIO())
        output.__enter__(); self.addCleanup(output.__exit__, None, None, None)
        self.decrypt = patch.object(sender, 'decrypt_code', return_value='123456').start()
        self.secret = patch.object(sender, 'api_key', return_value='re_SYNTHETIC').start()
        self.send = patch.object(sender, 'send_email', return_value='synthetic-message-id').start()
        self.addCleanup(patch.stopall)

    def test_every_code_trigger_sends_and_returns_no_code(self):
        for source in sender.CODE_SUBJECTS:
            with self.subTest(source=source):
                self.send.reset_mock()
                result = sender.handler(event(source), None)
                self.assertIsNone(result)
                payload, key, dedup = self.send.call_args.args
                self.assertEqual(payload['to'], ['owner@example.invalid'])
                self.assertEqual(payload['from'], ENV['EMAIL_FROM'])
                self.assertIn('123456', payload['text'])
                self.assertEqual(key, 're_SYNTHETIC')
                self.assertTrue(dedup.startswith('chart-cognito/'))
                self.assertNotIn('owner', dedup)
                self.assertRegex(dedup, r'^chart-cognito/[a-f0-9]{64}$')

    def test_dedup_stable_for_retry_but_not_new_code_or_recipient(self):
        original = event()
        sender.handler(original, None)
        first = self.send.call_args.args[2]
        sender.handler(copy.deepcopy(original), None)
        self.assertEqual(first, self.send.call_args.args[2])
        original['request']['code'] = base64.b64encode(b'NEW_CIPHERTEXT').decode()
        sender.handler(original, None)
        self.assertNotEqual(first, self.send.call_args.args[2])

    def test_takeover_notification_without_code(self):
        notice = event('AccountTakeOverNotification')
        notice['request'].pop('code')
        sender.handler(notice, SimpleNamespace(aws_request_id='synthetic-invocation'))
        self.decrypt.assert_not_called()
        self.assertIn('sécurité', self.send.call_args.args[0]['subject'])
        self.assertNotIn('None', self.send.call_args.args[0]['text'])

    def test_temporary_password_unescaped_once_and_html_escaped(self):
        self.decrypt.return_value = 'Temp&lt;&amp;&gt;Pass!'
        sender.handler(event('AdminCreateUser'), None)
        payload = self.send.call_args.args[0]
        self.assertIn('Temp<&>Pass!', payload['text'])
        self.assertIn('Temp&lt;&amp;&gt;Pass!', payload['html'])

    def test_invalid_event_fails_before_decryption_or_send(self):
        variants = []
        for field, value in [('region','eu-west-1'), ('userPoolId','other'),
                             ('version','2'), ('triggerSource','unknown')]:
            item = event(); item[field] = value; variants.append(item)
        item = event(); item['request']['type'] = 'unknown'; variants.append(item)
        item = event(); item['request']['code'] = ''; variants.append(item)
        item = event(); item['request']['userAttributes']['email'] = 'bad\r\n@example.invalid'; variants.append(item)
        variants.extend([{}, None])
        for item in variants:
            with self.subTest(item=item), self.assertRaises(sender.SenderError):
                sender.handler(item, None)
        self.decrypt.assert_not_called()
        self.send.assert_not_called()

    def test_review_blocks_any_unlisted_address(self):
        item = event(); item['request']['userAttributes']['email'] = 'participant@example.invalid'
        with self.assertRaisesRegex(sender.SenderError, 'recipient_not_allowed'):
            sender.handler(item, None)
        self.decrypt.assert_not_called()
        self.secret.assert_not_called()
        self.send.assert_not_called()

    def test_missing_or_invalid_review_configuration_never_falls_back(self):
        for value in ['', '[]', 'null', '"owner@example.invalid"', '["bad"]']:
            with self.subTest(value=value), patch.dict(os.environ, REVIEW_RECIPIENTS=value):
                with self.assertRaises(sender.SenderError): sender.handler(event(), None)
        with patch.dict(os.environ, DELIVERY_MODE=''):
            with self.assertRaises(sender.SenderError): sender.handler(event(), None)
        self.send.assert_not_called()

    def test_only_verified_root_sender_domain_is_accepted(self):
        for value in ('Chart <connexion@example.invalid>', 'Chart <x@other.invalid>'):
            with patch.dict(os.environ, EMAIL_FROM=value):
                with self.assertRaises(sender.SenderError):
                    sender.handler(event(), None)
        self.send.assert_not_called()

    def test_production_requires_explicit_mode_and_no_review_list(self):
        with patch.dict(os.environ, DELIVERY_MODE='production', REVIEW_RECIPIENTS='[]'):
            sender.handler(event(), None)
        self.send.assert_called_once()
        with patch.dict(os.environ, DELIVERY_MODE='production'):
            with self.assertRaises(sender.SenderError): sender.handler(event(), None)

    def test_bad_plaintext_code_is_not_sent(self):
        for code in ['not-a-code', '', '123456\n', '<123456>']:
            self.decrypt.return_value = code
            with self.subTest(code=code), self.assertRaises(sender.SenderError):
                sender.handler(event(), None)
        self.send.assert_not_called()

    def test_errors_and_success_logs_do_not_expose_secrets(self):
        output = io.StringIO()
        with redirect_stdout(output): sender.handler(event(), None)
        for secret in ['123456', 're_SYNTHETIC', 'owner@example.invalid', 'SYNTHETIC_CIPHERTEXT']:
            self.assertNotIn(secret, output.getvalue())
        self.send.side_effect = RuntimeError('PRIVATE_BODY owner@example.invalid 123456 re_SYNTHETIC')
        with self.assertRaises(sender.SenderError) as caught: sender.handler(event(), None)
        self.assertNotIn('PRIVATE_BODY', str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)


class SecretTests(unittest.TestCase):
    def test_real_secret_parsing_with_only_aws_read_boundary_mocked(self):
        aws = Mock(); aws.get_secret_value.return_value = {'SecretString':'{"api_key":"re_SYNTHETIC"}'}
        with patch.object(sender.boto3, 'client', return_value=aws):
            self.assertEqual(sender.api_key(ENV['RESEND_SECRET_ARN'],'eu-west-3'), 're_SYNTHETIC')
        aws.get_secret_value.assert_called_once_with(SecretId=ENV['RESEND_SECRET_ARN'])

    def test_bad_secrets_or_read_errors_are_sanitized(self):
        aws = Mock()
        for raw in ['not-json', '{}', '{"api_key":"wrong-key"}', '{"api_key":"re_BAD\\nHEADER"}']:
            aws.get_secret_value.return_value = {'SecretString':raw}
            with patch.object(sender.boto3,'client',return_value=aws), self.assertRaisesRegex(sender.SenderError,'provider_secret_unavailable'):
                sender.api_key(ENV['RESEND_SECRET_ARN'],'eu-west-3')
        aws.get_secret_value.side_effect = RuntimeError('PRIVATE_SECRET')
        with patch.object(sender.boto3,'client',return_value=aws), self.assertRaises(sender.SenderError) as caught:
            sender.api_key(ENV['RESEND_SECRET_ARN'],'eu-west-3')
        self.assertNotIn('PRIVATE_SECRET', str(caught.exception))


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.status, self.response = 200, {'id':'local-message-id'}
        owner = self
        class Endpoint(BaseHTTPRequestHandler):
            def do_POST(self):
                owner.requests.append((self.path, self.headers, json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                self.send_response(owner.status)
                if owner.status == 307: self.send_header('Location', '/redirected')
                self.end_headers()
                self.wfile.write(json.dumps(owner.response).encode())
            def log_message(self, *args): pass
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Endpoint)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True); thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = patch.object(sender, 'EMAIL_API_URL', f'http://127.0.0.1:{self.server.server_port}/emails')
        self.url.start(); self.addCleanup(self.url.stop)

    def test_real_http_request_has_auth_dedup_and_json(self):
        payload = {'from':'test@example.invalid', 'to':['owner@example.invalid'], 'text':'SYNTHETIC'}
        self.assertEqual(sender.send_email(payload, 're_LOCAL', 'test/retry'), 'local-message-id')
        path, headers, body = self.requests[0]
        self.assertEqual(path, '/emails')
        self.assertEqual(headers['Authorization'], 'Bearer re_LOCAL')
        self.assertEqual(headers['Idempotency-Key'], 'test/retry')
        self.assertEqual(body, payload)

    def test_provider_errors_are_failures_not_success_or_plaintext_errors(self):
        for status in [401, 403, 429, 500]:
            self.status, self.response = status, {'message':'PRIVATE_CODE 123456'}
            with self.subTest(status=status), self.assertRaises(sender.SenderError) as caught:
                sender.send_email({}, 're_LOCAL', 'test/retry')
            self.assertNotIn('123456', str(caught.exception))

    def test_redirect_is_not_followed_with_credentials(self):
        self.status = 307
        with self.assertRaises(sender.SenderError): sender.send_email({}, 're_LOCAL', 'test/retry')
        self.assertEqual(len(self.requests), 1)

    def test_success_without_message_id_is_refused(self):
        self.response = {}
        with self.assertRaises(sender.SenderError): sender.send_email({}, 're_LOCAL', 'test/retry')


class PoolPlanTests(unittest.TestCase):
    def test_preserves_writable_settings_tags_and_other_triggers(self):
        import boto3
        client = boto3.client('cognito-idp', region_name='eu-west-3', aws_access_key_id='synthetic', aws_secret_access_key='synthetic')
        pool = dict(Id=POOL, Name='existing', UserPoolTier='ESSENTIALS',
                    Policies={'SignInPolicy':{'AllowedFirstAuthFactors':['PASSWORD','EMAIL_OTP']}},
                    LambdaConfig={'PreSignUp':'existing-trigger'}, MfaConfiguration='OPTIONAL',
                    EmailConfiguration={'EmailSendingAccount':'DEVELOPER', 'SourceArn':'existing-ses'},
                    UserPoolTags={'existing':'keep'}, AutoVerifiedAttributes=['email'])
        original = copy.deepcopy(pool)
        before, after = plan_pool_update(pool, client, ALIAS, KEY)
        self.assertEqual(pool, original)
        self.assertNotIn('UserPoolTags', before)  # AWS-managed tags must not be reset.
        self.assertEqual(after['PoolName'], 'existing')
        self.assertEqual(after['LambdaConfig']['PreSignUp'], 'existing-trigger')
        self.assertEqual(after['LambdaConfig']['CustomEmailSender'], {'LambdaArn':ALIAS, 'LambdaVersion':'V1_0'})
        self.assertEqual(after['LambdaConfig']['KMSKeyID'], KEY)
        for name in ['Policies','MfaConfiguration','EmailConfiguration','AutoVerifiedAttributes']:
            self.assertEqual(after[name], pool[name])
        client._endpoint.http_session.close()

    def test_rejects_cross_account_region_or_unqualified_function(self):
        client = Mock()
        for alias in [ALIAS.rsplit(':',1)[0], ALIAS.replace('eu-west-3','eu-west-1'), ALIAS.replace('123456789012','999999999999')]:
            with self.subTest(alias=alias), self.assertRaises(ValueError):
                plan_pool_update({'Id':POOL,'Name':'existing'}, client, alias, KEY)


class ReviewPreflightTests(unittest.TestCase):
    def setUp(self):
        self.config = {'auth_mode':'email_otp_review', 'region':'eu-west-3', 'pool':POOL,
                       'client':'test-client',
                       'email_delivery':{'provider':'resend', 'function_arn':ALIAS, 'key_arn':KEY,
                                         'image_uri':'123456789012.dkr.ecr.eu-west-3.amazonaws.com/chart-preprod@sha256:'+'a'*64},
                       'review_recipients':['owner@example.invalid']}
        self.pool = {'UserPoolTier':'ESSENTIALS', 'MfaConfiguration':'OPTIONAL',
                     'Policies':{'SignInPolicy':{'AllowedFirstAuthFactors':['EMAIL_OTP','PASSWORD']}},
                     'LambdaConfig':{'CustomEmailSender':{'LambdaVersion':'V1_0','LambdaArn':ALIAS}, 'KMSKeyID':KEY}}
        self.client = {'ExplicitAuthFlows':['ALLOW_USER_AUTH']}
        self.alias = {'AliasArn':ALIAS,'Name':'review','FunctionVersion':'1'}
        self.function = {'Version':'1','State':'Active','Environment':{'Variables':ENV}}
        self.policy = {'Statement':[{'Effect':'Allow', 'Action':'lambda:InvokeFunction', 'Resource':ALIAS,
                                     'Principal':{'Service':'cognito-idp.amazonaws.com'},
                                     'Condition':{'StringEquals':{'AWS:SourceAccount':'123456789012'},
                                                  'ArnLike':{'AWS:SourceArn':f'arn:aws:cognito-idp:eu-west-3:123456789012:userpool/{POOL}'}}}]}

    def checks(self):
        return review_checks(self.config,self.pool,self.client,self.alias,self.function,self.policy,self.config['email_delivery']['image_uri'])

    def test_configured_private_relay_does_not_require_ses_production(self):
        self.assertTrue(all(self.checks().values()))
        self.assertNotIn('ses_production_access', self.checks())

    def test_production_or_weighted_alias_is_not_private_review(self):
        self.config['auth_mode'] = 'email_otp'
        self.assertFalse(all(self.checks().values()))
        self.config['auth_mode'] = 'email_otp_review'
        self.alias['RoutingConfig'] = {'AdditionalVersionWeights':{'2':0.1}}
        self.assertFalse(self.checks()['alias_has_no_weighted_routing'])

    def test_wrong_recipient_key_pool_or_unpublished_version_blocks(self):
        for field, value, check in [('REVIEW_RECIPIENTS','["other@example.invalid"]','allowlists_match'),
                                    ('REVIEW_RECIPIENTS','null','allowlists_match'),
                                    ('DELIVERY_MODE','production','relay_is_review_only'),
                                    ('USER_POOL_ID','other','relay_targets_expected_pool'),
                                    ('KMS_KEY_ARN','other','relay_uses_expected_code_key')]:
            with self.subTest(field=field), patch.dict(self.function['Environment']['Variables'], {field:value}):
                self.assertFalse(self.checks()[check])
        self.function['Version'] = '$LATEST'
        self.assertFalse(self.checks()['published_version_matches'])

    def test_wildcard_or_unscoped_invocation_permission_blocks(self):
        self.policy['Statement'][0]['Condition']['ArnLike']['AWS:SourceArn'] = '*'
        self.assertFalse(self.checks()['cognito_invocation_is_scoped'])

    def test_invalid_alias_blocks(self):
        self.config['email_delivery']['function_arn'] = ALIAS.rsplit(':',1)[0]
        self.assertFalse(all(self.checks().values()))

    def test_read_only_inspection_never_invokes_lambda_or_reads_provider_secret(self):
        cognito, functions = Mock(), Mock()
        cognito.describe_user_pool.return_value = {'UserPool':self.pool}
        cognito.describe_user_pool_client.return_value = {'UserPoolClient':self.client}
        functions.get_alias.return_value = self.alias
        functions.get_function.return_value = {'Configuration':self.function,
                                               'Code':{'ResolvedImageUri':self.config['email_delivery']['image_uri']}}
        functions.get_policy.return_value = {'Policy':json.dumps(self.policy)}
        def clients(service, **kwargs):
            return {'cognito-idp':cognito, 'lambda':functions}[service]
        with patch('deploy.chart.resend_review_preflight.boto3.client', side_effect=clients):
            report = inspect_review(self.config)
        self.assertEqual(report['status'], 'READY')
        self.assertEqual(report['readiness_scope'], 'PRIVATE_RELAY_CONFIGURATION_ONLY')
        functions.invoke.assert_not_called()
        functions.get_function.assert_called_once_with(FunctionName=ALIAS.rsplit(':',1)[0],Qualifier='1')
        self.assertTrue(any('No inbox delivery' in item for item in report['non_claims']))

    def test_wrong_image_digest_is_refused(self):
        checks = review_checks(self.config,self.pool,self.client,self.alias,self.function,self.policy,'unexpected-image')
        self.assertFalse(checks['reviewed_image_digest_matches'])


if __name__ == '__main__': unittest.main()
