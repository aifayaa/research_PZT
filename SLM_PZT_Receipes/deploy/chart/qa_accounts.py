"""Explicit synthetic AWS QA users. No email is sent; never use as email-delivery proof."""
import argparse
import json
import os
import secrets
import tempfile

import boto3

parser = argparse.ArgumentParser()
parser.add_argument("--create", action="store_true", required=True)
parser.add_argument("--user-pool", required=True)
parser.add_argument("--region", default="eu-west-3")
args = parser.parse_args()
aws = boto3.client("cognito-idp", region_name=args.region)
pool = args.user_pool
users = []
for role in ("admin", "ordinary"):
    email = "qa-chart-" + role + "-" + secrets.token_hex(4) + "@example.invalid"
    password = "Qa9!" + secrets.token_urlsafe(30)
    user = aws.admin_create_user(UserPoolId=pool, Username=email, MessageAction="SUPPRESS", UserAttributes=[{"Name":"email", "Value":email}, {"Name":"email_verified", "Value":"true"}])["User"]
    aws.admin_set_user_password(UserPoolId=pool, Username=user["Username"], Password=password, Permanent=True)
    if role == "admin":
        aws.admin_add_user_to_group(UserPoolId=pool, Username=user["Username"], GroupName="administrators")
    users.append(dict(role=role, email=email, username=user["Username"], password=password))
fd, path = tempfile.mkstemp(prefix="chart-synthetic-credentials-", suffix=".json")
with os.fdopen(fd, "w") as handle:
    json.dump(users, handle)
print(path)
