"""Manage the explicit CHART Cognito administrator group.

This tool never creates or confirms a Cognito user and never changes the email
allowlist. A future administrator must first prove ownership of their address
through CHART's email-code flow. Promotion is then an explicit, auditable step.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

import boto3
from botocore.exceptions import ClientError


ACCOUNT = os.environ.get("AWS_ACCOUNT_ID", "123456789012")
REGION = os.environ.get("AWS_REGION", "eu-west-3")
POOL = os.environ.get("CHART_USER_POOL_ID", "eu-west-3_SYNTHETIC")
GROUP = "administrators"
EMAIL = re.compile(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+")


class Refused(RuntimeError):
    """A named safety precondition was not satisfied."""


def normalize_email(value: str) -> str:
    email = value.strip().lower()
    if len(email) > 254 or not EMAIL.fullmatch(email):
        raise Refused("invalid_email")
    return email


def attributes(user: dict) -> dict:
    return {item["Name"]: item["Value"] for item in user.get("Attributes", [])}


def find_user(client, email: str) -> dict | None:
    email = normalize_email(email)
    response = client.list_users(UserPoolId=POOL, Filter=f'email = "{email}"', Limit=2)
    matches = [
        user
        for user in response.get("Users", [])
        if attributes(user).get("email", "").casefold() == email.casefold()
    ]
    if len(matches) > 1:
        raise Refused("multiple_users_for_email")
    return matches[0] if matches else None


def group_names(client, username: str) -> set[str]:
    response = client.admin_list_groups_for_user(UserPoolId=POOL, Username=username)
    return {item["GroupName"] for item in response.get("Groups", [])}


def user_summary(client, user: dict) -> dict:
    attrs = attributes(user)
    groups = group_names(client, user["Username"])
    return {
        "email": attrs.get("email"),
        "username": user["Username"],
        "enabled": user.get("Enabled") is True,
        "status": user.get("UserStatus"),
        "email_verified": attrs.get("email_verified") == "true",
        "administrator": GROUP in groups,
    }


def list_administrators(client) -> list[dict]:
    users = []
    token = None
    while True:
        args = {"UserPoolId": POOL, "GroupName": GROUP, "Limit": 60}
        if token:
            args["NextToken"] = token
        response = client.list_users_in_group(**args)
        users.extend(user_summary(client, user) for user in response.get("Users", []))
        token = response.get("NextToken")
        if not token:
            return sorted(users, key=lambda item: (item.get("email") or "", item["username"]))


def plan_add(client, email: str) -> dict:
    email = normalize_email(email)
    user = find_user(client, email)
    if user is None:
        return {
            "email": email,
            "ready_to_promote": False,
            "next_action": "allowlist_then_email_code_login",
            "reason": "no_confirmed_cognito_identity",
        }
    summary = user_summary(client, user)
    ready = summary["enabled"] and summary["status"] == "CONFIRMED" and summary["email_verified"]
    return {
        **summary,
        "ready_to_promote": ready,
        "next_action": "already_administrator" if summary["administrator"] else "grant" if ready else "complete_email_verification",
    }


def grant(client, email: str, confirmation: str) -> dict:
    email = normalize_email(email)
    if normalize_email(confirmation) != email:
        raise Refused("confirmation_email_mismatch")
    plan = plan_add(client, email)
    if not plan.get("ready_to_promote"):
        raise Refused(plan.get("reason") or plan.get("next_action") or "identity_not_ready")
    if not plan["administrator"]:
        client.admin_add_user_to_group(UserPoolId=POOL, Username=plan["username"], GroupName=GROUP)
    result = plan_add(client, email)
    if not result["administrator"]:
        raise Refused("postcondition_group_membership_missing")
    return {"changed": not plan["administrator"], **result}


def revoke(client, email: str, confirmation: str) -> dict:
    email = normalize_email(email)
    if normalize_email(confirmation) != email:
        raise Refused("confirmation_email_mismatch")
    user = find_user(client, email)
    if user is None:
        raise Refused("user_not_found")
    before = user_summary(client, user)
    if not before["administrator"]:
        return {"changed": False, **before}
    active = [item for item in list_administrators(client) if item["enabled"] and item["status"] == "CONFIRMED"]
    if len(active) <= 1:
        raise Refused("last_active_administrator")
    client.admin_remove_user_from_group(UserPoolId=POOL, Username=before["username"], GroupName=GROUP)
    after = user_summary(client, user)
    if after["administrator"]:
        raise Refused("postcondition_group_membership_present")
    return {"changed": True, **after}


def checked_clients():
    session = boto3.Session(region_name=REGION)
    identity = session.client("sts").get_caller_identity()
    if identity.get("Account") != ACCOUNT:
        raise Refused("wrong_aws_account")
    return session.client("cognito-idp", region_name=REGION)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="List current explicit administrators; read-only")
    plan = commands.add_parser("plan-add", help="Check whether an email-verified user can be promoted")
    plan.add_argument("--email", required=True)
    for name in ("grant", "revoke"):
        command = commands.add_parser(name)
        command.add_argument("--email", required=True)
        command.add_argument("--confirm-email", required=True, help="Must exactly repeat --email")
    args = parser.parse_args()
    try:
        client = checked_clients()
        if args.command == "list":
            result = {"administrators": list_administrators(client)}
        elif args.command == "plan-add":
            result = plan_add(client, args.email)
        elif args.command == "grant":
            result = grant(client, args.email, args.confirm_email)
        else:
            result = revoke(client, args.email, args.confirm_email)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except Refused as error:
        print(json.dumps({"ok": False, "refused": str(error)}), file=sys.stderr)
        return 2
    except ClientError as error:
        print(json.dumps({"ok": False, "aws_error": error.response["Error"]["Code"]}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
