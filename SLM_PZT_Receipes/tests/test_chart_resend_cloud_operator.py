import argparse
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch

from deploy.chart import resend_cloud_operator as operator


class CloudOperatorTests(unittest.TestCase):
    def test_private_snapshot_is_exclusive_and_0600(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'snapshot.json'
            operator.private_json(path, {'rollback_pool':{'UserPoolId':operator.POOL}})
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            with self.assertRaises(FileExistsError):
                operator.private_json(path, {'different':True})
            self.assertIn('rollback_pool', json.loads(path.read_text()))

    def test_wrong_account_refused(self):
        sts = Mock()
        sts.get_caller_identity.return_value = {'Account':'000000000000'}
        with patch.object(operator.boto3, 'client', return_value=sts):
            with self.assertRaisesRegex(RuntimeError, 'wrong_aws_account'):
                operator.checked_identity()

    def test_publish_other_repository_refused_before_io(self):
        with patch.object(operator.boto3, 'client') as client:
            with self.assertRaisesRegex(RuntimeError, 'repository_out_of_scope'):
                operator.publish(argparse.Namespace(repository='some-other-project'))
            client.assert_not_called()

    def test_existing_cloud_secret_must_match_without_rotation(self):
        secrets = Mock()
        # Exception classes stand at the SDK I/O boundary only.
        secrets.exceptions.ResourceNotFoundException = type('NotFound', (Exception,), {})
        secrets.describe_secret.return_value = {'ARN':'synthetic-arn', 'Tags':[{'Key':'Application','Value':'Chart'}]}
        secrets.get_secret_value.return_value = {'SecretString':json.dumps({'api_key':'re_different_synthetic'})}
        with patch.object(operator, 'load_key', return_value='re_synthetic'), patch.object(operator.boto3, 'client', return_value=secrets):
            with self.assertRaisesRegex(RuntimeError, 'explicit_rotation_required'):
                operator.provision_secret(argparse.Namespace(store=Path('unused')))
        secrets.create_secret.assert_not_called()

    def test_unowned_cloud_secret_refused_before_reading_value(self):
        secrets = Mock()
        secrets.exceptions.ResourceNotFoundException = type('NotFound', (Exception,), {})
        secrets.describe_secret.return_value = {'ARN':'synthetic-arn', 'Tags':[]}
        with patch.object(operator, 'load_key', return_value='re_synthetic'), patch.object(operator.boto3, 'client', return_value=secrets):
            with self.assertRaisesRegex(RuntimeError, 'not_owned_by_chart'):
                operator.provision_secret(argparse.Namespace(store=Path('unused')))
        secrets.get_secret_value.assert_not_called()

    def test_activation_non_private_config_refused_before_cloud_write(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.json'
            path.write_text(json.dumps({'pool':operator.POOL,'region':operator.REGION,'auth_mode':'email_otp'}))
            args = argparse.Namespace(config=path, role_arn='arn:aws:iam::'+operator.ACCOUNT+':role/synthetic-role')
            with patch.object(operator.boto3, 'client') as client:
                with self.assertRaisesRegex(RuntimeError, 'only_chart_owner_private_review'):
                    operator.activate(args)
                client.assert_not_called()

    def test_pre_activation_bad_image_refused_before_snapshot_or_pool_update(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.json'
            path.write_text(json.dumps({'pool':operator.POOL,'region':operator.REGION,
                                        'auth_mode':'email_otp_review','review_recipients':['owner@example.invalid'],
                                        'email_delivery':{'provider':'resend'}}))
            args = argparse.Namespace(config=path, role_arn='arn:aws:iam::'+operator.ACCOUNT+':role/synthetic-role', rollback=None)
            checks = {'pool_uses_expected_sender':False,'pool_uses_expected_code_key':False,'reviewed_image_digest_matches':False}
            with patch.object(operator, 'inspect', return_value={'checks':checks}), patch.object(operator, 'private_json') as snapshot, patch.object(operator.boto3, 'client') as client:
                with self.assertRaisesRegex(RuntimeError, 'pre_activation_gate_failed'):
                    operator.activate(args)
                snapshot.assert_not_called()
                client.assert_not_called()


if __name__ == '__main__':
    unittest.main()
