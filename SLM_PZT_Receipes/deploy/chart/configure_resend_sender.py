"""Read-only activation/rollback planner. Never deploys or changes a Cognito pool.

Output goes to stdout: non-secret writable pool settings only. Application client,
user identities, groups, passwords, MFA and SES configuration are not changed.
"""
import argparse
import copy
import json
import re

import boto3


def plan_pool_update(pool, cognito, function_arn, key_arn):
    key = re.fullmatch(r'arn:aws:kms:([^:]+):(\d{12}):key/[\w-]+', key_arn)
    function = re.fullmatch(r'arn:aws:lambda:([^:]+):(\d{12}):function:[\w-]+:([\w-]+)', function_arn)
    if (not key or not function or (key[1], key[2]) != (function[1], function[2])
            or not pool['Id'].startswith(key[1]+'_') or function[3] == '$LATEST'):
        raise ValueError('A same-account/region KMS key and qualified Lambda alias/version are required')
    fields = cognito.meta.service_model.operation_model('UpdateUserPool').input_shape.members
    before = {name:copy.deepcopy(value) for name,value in pool.items() if name in fields}
    before.update(UserPoolId=pool['Id'], PoolName=pool['Name'])
    # Omission preserves tags; resending a partial map can remove AWS-managed tags.
    before.pop('UserPoolTags', None)
    after = copy.deepcopy(before)
    after.setdefault('LambdaConfig', {}).update(
        CustomEmailSender={'LambdaVersion':'V1_0', 'LambdaArn':function_arn}, KMSKeyID=key_arn)
    return before, after


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--region', default='eu-west-3')
    parser.add_argument('--pool', required=True)
    parser.add_argument('--function-arn', required=True)
    parser.add_argument('--key-arn', required=True)
    args = parser.parse_args()
    cognito = boto3.client('cognito-idp', region_name=args.region)
    pool = cognito.describe_user_pool(UserPoolId=args.pool)['UserPool']
    before, after = plan_pool_update(pool, cognito, args.function_arn, args.key_arn)
    print(json.dumps({'status':'PLAN_ONLY', 'rollback_pool':before, 'planned_pool':after,
                      'non_claims':['No AWS configuration changed', 'No email sent',
                                    'No provider/DNS/delivery readiness established',
                                    'Fresh approval and CloudFormation drift reconciliation required before activation']}, indent=2))


if __name__ == '__main__': main()
