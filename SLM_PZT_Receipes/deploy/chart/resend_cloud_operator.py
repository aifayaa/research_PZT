"""Explicit AWS operator actions; credentials never appear in stdout or argv.

The CloudFormation stacks are deployed separately. This tool does not open studies.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import boto3
from botocore.exceptions import ClientError

from deploy.chart.configure_resend_sender import plan_pool_update
from deploy.chart.manage_resend_key import DEFAULT_STORE, load_key
from deploy.chart.resend_review_preflight import inspect

ACCOUNT = os.environ.get('AWS_ACCOUNT_ID', '123456789012')
REGION = os.environ.get('AWS_REGION', 'eu-west-3')
POOL = os.environ.get('CHART_USER_POOL_ID', 'eu-west-3_SYNTHETIC')


def checked_identity():
    identity = boto3.client('sts').get_caller_identity()
    if identity['Account'] != ACCOUNT:
        raise RuntimeError('wrong_aws_account')
    return identity


def private_json(path, value):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, 'w') as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write('\n')
        handle.flush()
        os.fsync(handle.fileno())


def publish(args):
    if args.repository not in ('chart-resend-review', 'chart-invitations', 'chart-preprod'):
        raise RuntimeError('repository_out_of_scope')
    ecr = boto3.client('ecr', region_name=REGION)
    try:
        repository = ecr.describe_repositories(repositoryNames=[args.repository])['repositories'][0]
    except ecr.exceptions.RepositoryNotFoundException:
        if args.repository not in ('chart-resend-review', 'chart-invitations'):
            raise
        repository = ecr.create_repository(repositoryName=args.repository,
            imageTagMutability='IMMUTABLE', imageScanningConfiguration={'scanOnPush':True},
            encryptionConfiguration={'encryptionType':'AES256'},
            tags=[{'Key':'Application','Value':'Chart'}])['repository']
    auth = ecr.get_authorization_token()['authorizationData'][0]
    user, password = base64.b64decode(auth['authorizationToken']).decode().split(':', 1)
    registry = repository['repositoryUri'].split('/')[0]
    result = subprocess.run(['docker', 'login', '--username', user, '--password-stdin', registry],
                            input=password, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError('docker_login_failed')
    image = repository['repositoryUri'] + ':' + args.tag
    for command in (['docker','tag',args.local_image,image], ['docker','push',image]):
        if subprocess.run(command, capture_output=True).returncode:
            raise RuntimeError('docker_publish_failed')
    digest = ecr.describe_images(repositoryName=args.repository, imageIds=[{'imageTag':args.tag}])['imageDetails'][0]['imageDigest']
    print(json.dumps({'image_uri':repository['repositoryUri']+'@'+digest}))


def provision_secret(args):
    key = load_key(args.store)
    secrets = boto3.client('secretsmanager', region_name=REGION)
    name = 'chart/preprod/resend-review'
    try:
        metadata = secrets.describe_secret(SecretId=name)
        if {'Key':'Application','Value':'Chart'} not in metadata.get('Tags', []):
            raise RuntimeError('existing_secret_not_owned_by_chart')
        existing = json.loads(secrets.get_secret_value(SecretId=name)['SecretString'])
        if existing != {'api_key':key}:
            raise RuntimeError('existing_cloud_key_differs_explicit_rotation_required')
        arn = metadata['ARN']
    except secrets.exceptions.ResourceNotFoundException:
        arn = secrets.create_secret(Name=name, SecretString=json.dumps({'api_key':key}),
            Description='Chart private Cognito email sender; operator-configured domain',
            Tags=[{'Key':'Application','Value':'Chart'}, {'Key':'Purpose','Value':'PrivateAuthReview'}])['ARN']
    print(json.dumps({'secret_arn':arn, 'value_printed':False}))


def activate(args):
    if not re.fullmatch(r'arn:aws:iam::'+ACCOUNT+r':role/[\w-]+', args.role_arn):
        raise RuntimeError('invalid_activation_role')
    config = json.loads(args.config.read_text())
    if (config.get('auth_mode') != 'email_otp_review'
            or not isinstance(config.get('pool'), str) or not config.get('pool')
            or not isinstance(config.get('review_recipients'), list) or not config.get('review_recipients')
            or config.get('email_delivery', {}).get('provider') != 'resend'):
        raise RuntimeError('only_chart_owner_private_review_allowed')
    if not args.rollback:
        preliminary = inspect(config)
        expected_changes = {'pool_uses_expected_sender', 'pool_uses_expected_code_key'}
        if not all(value for name, value in preliminary['checks'].items() if name not in expected_changes):
            raise RuntimeError('relay_pre_activation_gate_failed')
    cognito = boto3.client('cognito-idp', region_name=REGION)
    pool = cognito.describe_user_pool(UserPoolId=config['pool'])['UserPool']
    delivery = config['email_delivery']
    before, after = plan_pool_update(pool, cognito, delivery['function_arn'], delivery['key_arn'])
    private_json(args.plan, {'rollback_pool':before, 'planned_pool':after,
                             'before_sha256':hashlib.sha256(json.dumps(before, sort_keys=True).encode()).hexdigest()})
    if args.rollback:
        saved = json.loads(args.rollback.read_text())
        update = saved['rollback_pool']
        if update['UserPoolId'] != config['pool']:
            raise RuntimeError('rollback_pool_out_of_scope')
    else:
        update = after
    assumed = boto3.client('sts').assume_role(RoleArn=args.role_arn,
        RoleSessionName='chart-resend-explicit-operator', DurationSeconds=900)['Credentials']
    session = boto3.Session(aws_access_key_id=assumed['AccessKeyId'],
        aws_secret_access_key=assumed['SecretAccessKey'], aws_session_token=assumed['SessionToken'])
    scoped = session.client('cognito-idp', region_name=REGION)
    fresh = scoped.describe_user_pool(UserPoolId=config['pool'])['UserPool']
    latest, _ = plan_pool_update(fresh, scoped, delivery['function_arn'], delivery['key_arn'])
    if latest != before:
        raise RuntimeError('pool_changed_since_snapshot_activation_refused')
    scoped.update_user_pool(**update)
    actual = scoped.describe_user_pool(UserPoolId=config['pool'])['UserPool']
    normalized, _ = plan_pool_update(actual, scoped, delivery['function_arn'], delivery['key_arn'])
    if normalized != update:
        private_json(args.plan.with_suffix('.verification.json'), {'expected':update,'actual':normalized})
        raise RuntimeError('pool_post_update_drift_inspect_private_verification')
    if args.rollback:
        print(json.dumps({'rollback_verified':True}))
    else:
        report = inspect(config)
        private_json(args.plan.with_suffix('.verification.json'), report)
        print(json.dumps(report))
        if report['status'] != 'READY':
            raise RuntimeError('post_activation_configuration_gate_failed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--confirm-aws-write', action='store_true', required=True)
    commands = parser.add_subparsers(dest='command', required=True)
    image = commands.add_parser('publish')
    image.add_argument('--repository', required=True)
    image.add_argument('--local-image', required=True)
    image.add_argument('--tag', required=True)
    secret = commands.add_parser('secret')
    secret.add_argument('--store', type=Path, default=DEFAULT_STORE)
    activation = commands.add_parser('activate')
    activation.add_argument('--config', type=Path, required=True)
    activation.add_argument('--role-arn', required=True)
    activation.add_argument('--plan', type=Path, required=True, help='NEW private snapshot file; never overwritten')
    activation.add_argument('--rollback', type=Path)
    args = parser.parse_args()
    try:
        checked_identity()
        {'publish':publish,'secret':provision_secret,'activate':activate}[args.command](args)
        return 0
    except ClientError as error:
        print(json.dumps({'ok':False,'aws_error':error.response['Error']['Code']}), file=sys.stderr)
        return 1
    except Exception as error:
        # Never emit external exception messages, payloads, credentials or tracebacks.
        safe = str(error) if isinstance(error, RuntimeError) else type(error).__name__
        print(json.dumps({'ok':False,'error':safe}), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
