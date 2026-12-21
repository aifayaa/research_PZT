"""Read-only configuration gate for a PRIVATE Resend relay, never production.

Does not read the provider API key or invoke the function. Domain verification and
real inbox/authentication proof are separate operator gates, explicitly unclaimed.
"""
import json
import re

import boto3


def review_checks(config, pool, client, alias, function, policy, image_uri):
    delivery = config['email_delivery']
    arn = delivery['function_arn']
    match = re.fullmatch(r'arn:aws:lambda:([^:]+):(\d{12}):function:[\w-]+:review', arn)
    if not match:
        return {'qualified_private_review_alias':False}
    env = function.get('Environment', {}).get('Variables', {})
    try:
        recipients = json.loads(env.get('REVIEW_RECIPIENTS', 'null'))
    except (ValueError, TypeError):
        recipients = None
    configured = config.get('review_recipients')
    valid_list = (isinstance(recipients, list) and bool(recipients)
                  and all(isinstance(item, str) and '@' in item for item in recipients)
                  and isinstance(configured, list) and bool(configured)
                  and all(isinstance(item, str) for item in configured))
    pool_arn = f"arn:aws:cognito-idp:{config['region']}:{match[2]}:userpool/{config['pool']}"
    key_prefix = f"arn:aws:kms:{config['region']}:{match[2]}:key/"
    secret_prefix = f"arn:aws:secretsmanager:{config['region']}:{match[2]}:secret:"
    expected_image = delivery.get('image_uri')
    image_pattern = re.escape(f"{match[2]}.dkr.ecr.{config['region']}.amazonaws.com/")+r'[a-z0-9/-]+@sha256:[a-f0-9]{64}'
    permitted = False
    for statement in policy.get('Statement', []):
        conditions = statement.get('Condition', {})
        source = conditions.get('ArnLike', {}).get('AWS:SourceArn') or conditions.get('ArnEquals', {}).get('AWS:SourceArn')
        if (statement.get('Effect') == 'Allow' and statement.get('Action') == 'lambda:InvokeFunction'
                and statement.get('Principal') == {'Service':'cognito-idp.amazonaws.com'}
                and statement.get('Resource') == arn and source == pool_arn
                and conditions.get('StringEquals', {}).get('AWS:SourceAccount') == match[2]):
            permitted = True
    return {
        'explicit_private_mode':config.get('auth_mode') == 'email_otp_review',
        'same_region':match[1] == config['region'],
        'essentials_or_plus':pool.get('UserPoolTier') in ('ESSENTIALS','PLUS'),
        'email_otp_enabled':'EMAIL_OTP' in pool.get('Policies',{}).get('SignInPolicy',{}).get('AllowedFirstAuthFactors',[]),
        'choice_auth_enabled':'ALLOW_USER_AUTH' in client.get('ExplicitAuthFlows',[]),
        'mfa_not_required':pool.get('MfaConfiguration') != 'ON',
        'pool_uses_expected_sender':pool.get('LambdaConfig',{}).get('CustomEmailSender') == {'LambdaVersion':'V1_0','LambdaArn':arn},
        'pool_uses_expected_code_key':pool.get('LambdaConfig',{}).get('KMSKeyID') == delivery['key_arn'],
        'code_key_same_account_region':delivery['key_arn'].startswith(key_prefix),
        'review_alias_matches':alias.get('AliasArn') == arn and alias.get('Name') == 'review',
        'alias_has_no_weighted_routing':not alias.get('RoutingConfig',{}).get('AdditionalVersionWeights'),
        'published_version_matches':function.get('Version') == alias.get('FunctionVersion') and function.get('Version') not in (None,'$LATEST'),
        'function_active':function.get('State') == 'Active',
        'reviewed_image_digest_matches':isinstance(expected_image,str) and bool(re.fullmatch(image_pattern,expected_image)) and image_uri == expected_image,
        'relay_is_review_only':env.get('DELIVERY_MODE') == 'review',
        'relay_targets_expected_pool':env.get('USER_POOL_ID') == config['pool'],
        'relay_uses_expected_code_key':env.get('KMS_KEY_ARN') == delivery['key_arn'],
        'provider_secret_is_scoped':env.get('RESEND_SECRET_ARN','').startswith(secret_prefix),
        'sender_domain_is_configured':bool(re.fullmatch(r'Chart <[^<>\s@]+@[^<>\s@]+>',env.get('EMAIL_FROM',''))) and bool(config.get('verified_sender_domain')) and env.get('EMAIL_FROM','').endswith('@'+config.get('verified_sender_domain','')+'>'),
        'allowlists_match':valid_list and set(item.lower() for item in recipients) == set(item.lower() for item in configured),
        'cognito_invocation_is_scoped':permitted,
    }


def inspect(config):
    delivery = config['email_delivery']
    if config.get('auth_mode') != 'email_otp_review' or delivery.get('provider') != 'resend':
        raise ValueError('Only explicit private Resend review is supported; no production fallback')
    arn = delivery['function_arn']
    match = re.fullmatch(r'(arn:aws:lambda:[^:]+:\d{12}:function:[\w-]+):review', arn)
    if not match:
        raise ValueError('A concrete qualified review Lambda ARN is required')
    cognito = boto3.client('cognito-idp', region_name=config['region'])
    functions = boto3.client('lambda', region_name=config['region'])
    pool = cognito.describe_user_pool(UserPoolId=config['pool'])['UserPool']
    client = cognito.describe_user_pool_client(UserPoolId=config['pool'], ClientId=config['client'])['UserPoolClient']
    alias = functions.get_alias(FunctionName=match[1], Name='review')
    deployed = functions.get_function(FunctionName=match[1], Qualifier=alias['FunctionVersion'])
    function = deployed['Configuration']
    policy = json.loads(functions.get_policy(FunctionName=match[1], Qualifier='review')['Policy'])
    checks = review_checks(config, pool, client, alias, function, policy, deployed.get('Code',{}).get('ResolvedImageUri'))
    return dict(status='READY' if all(checks.values()) else 'BLOCKED', checks=checks,
                readiness_scope='PRIVATE_RELAY_CONFIGURATION_ONLY', non_claims=[
                    'No message sent; no function invoked; no configuration changed',
                    'No Resend domain verification or provider account approval proven',
                    'No inbox delivery or successful human authentication proven',
                    'Research collection and general production email readiness are not claimed'])
