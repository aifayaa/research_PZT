"""Read-only deployment preflight for operator-supplied runtime configuration."""
from __future__ import annotations

import argparse
from pathlib import Path
from urllib.parse import urlparse

import boto3

from pzt_experiment.cloud import load_config


def review_checks(config: dict, client: dict) -> dict[str, bool]:
    base = config.get("public_base_url", config.get("domain", ""))
    parsed = urlparse(base)
    callbacks = client.get("CallbackURLs", [])
    scopes = set(client.get("AllowedOAuthScopes", []))
    return {
        "hosted_review": config.get("auth_mode") == "hosted_review",
        "https_public_base": parsed.scheme == "https" and bool(parsed.netloc),
        "registered_callback": base.rstrip("/") + "/auth/callback" in callbacks,
        "oauth_code_flow": "code" in client.get("AllowedOAuthFlows", []) and client.get("AllowedOAuthFlowsUserPoolClient") is True,
        "required_scopes": {"openid", "email"}.issubset(scopes),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    config = load_config(args.config)
    client = boto3.client("cognito-idp", region_name=config["region"]).describe_user_pool_client(
        UserPoolId=config["pool"], ClientId=config["client"])["UserPoolClient"]
    checks = review_checks(config, client)
    print({"checks": checks, "status": "READY" if all(checks.values()) else "BLOCKED"})
    if not all(checks.values()):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
