#!/usr/bin/env python3
"""Manage a local Resend credential; never print it or pass it in process arguments.

Storage is permission-protected plaintext, NOT an encrypted vault. Sending tests
only target Resend's documented simulator and do not prove human inbox delivery.
"""

import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import urllib.error
import urllib.request
import uuid


API_URL = "https://api.resend.com/emails"
SIMULATOR = "delivered@resend.dev"
SENDER = os.environ.get("CHART_EMAIL_FROM", "Chart <no-reply@example.invalid>")
DEFAULT_STORE = Path.home() / ".config/epistemik/secrets/chart-resend.json"
KEY_PATTERN = re.compile(r"re_[A-Za-z0-9_-]{20,200}\Z")
ERROR_NAMES = {
    "missing_api_key", "restricted_api_key", "invalid_api_key",
    "invalid_permission", "suspended_api_key", "validation_error",
    "daily_quota_exceeded", "monthly_quota_exceeded", "rate_limit_exceeded",
    "invalid_idempotent_request", "concurrent_idempotent_requests",
    "application_error", "service_unavailable",
}


class ManagementError(Exception):
    """Only fixed, non-sensitive diagnostic codes may be used as messages."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_key(value):
    if not isinstance(value, str) or not KEY_PATTERN.fullmatch(value):
        raise ManagementError("invalid_local_key_format")
    return value


def safe_path(value):
    path = Path(os.path.abspath(os.fspath(value)))
    # Reject symlinks in every existing component, including parent directories.
    for component in reversed((path,) + tuple(path.parents)):
        if component.is_symlink():
            raise ManagementError("symlink_not_allowed")
    return path


def private_read(path, tighten=False):
    path = safe_path(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ManagementError("credential_must_be_owned_regular_file")
        if info.st_size > 4096:
            raise ManagementError("credential_file_too_large")
        if tighten:
            os.fchmod(descriptor, 0o600)
        elif stat.S_IMODE(info.st_mode) != 0o600:
            raise ManagementError("credential_permissions_must_be_0600")
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            content = handle.read(4097)
        if len(content) > 4096:
            raise ManagementError("credential_file_too_large")
        try:
            return content.decode("utf-8").strip()
        except UnicodeError:
            raise ManagementError("invalid_credential_encoding") from None
    finally:
        os.close(descriptor)


def store_path(value, create=False):
    path = safe_path(value)
    if any((parent / ".git").exists() for parent in path.parents):
        raise ManagementError("credential_storage_inside_repository_forbidden")
    if create:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.parent.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ManagementError("credential_directory_must_be_owned")
    if stat.S_IMODE(info.st_mode) != 0o700:
        raise ManagementError("credential_directory_permissions_must_be_0700")
    return path


def import_key(source, store, replace=False):
    source = safe_path(source)
    if source == safe_path(store):
        raise ManagementError("source_and_store_must_differ")
    key = validate_key(private_read(source, tighten=True))
    destination = store_path(store, create=True)
    if destination.exists():
        # Also validate ownership/permissions before replacing an existing file.
        private_read(destination)
        if not replace:
            raise ManagementError("already_configured_use_replace_to_rotate")
    descriptor, temporary = tempfile.mkstemp(prefix=".resend-", dir=destination.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({"api_key": key}, handle)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        if replace:
            os.replace(temporary, destination)
        else:
            # Atomic no-overwrite publication, even with concurrent imports.
            os.link(temporary, destination)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass  # os.replace already moved it into its final location.
    return {"configured": True, "store": str(destination), "permissions": "0600",
            "encrypted_by_script": False, "source_retained": True}


def load_key(store):
    destination = store_path(store)
    try:
        content = json.loads(private_read(destination))
    except (ValueError, TypeError):
        raise ManagementError("invalid_credential_json") from None
    if not isinstance(content, dict) or set(content) != {"api_key"}:
        raise ManagementError("invalid_credential_json")
    return validate_key(content["api_key"])


def simulator_test(key, test_id):
    try:
        identifier = str(uuid.UUID(test_id))
    except (ValueError, TypeError, AttributeError):
        raise ManagementError("test_id_must_be_uuid") from None
    payload = {"from": SENDER, "to": [SIMULATOR],
               "subject": "Epistemik / Chart - Resend simulator test",
               "text": "Synthetic connectivity test. No participant data or login code."}
    request = urllib.request.Request(
        API_URL, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json",
                 "User-Agent": "epistemik-chart-key-manager/1.0",
                 "Idempotency-Key": "chart-key-test/" + identifier})
    # No environment proxies and no redirects that could forward the credential.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=15) as response:
            raw = response.read(4097)
            if response.status not in (200, 201) or len(raw) > 4096:
                raise ManagementError("unexpected_provider_response")
    except urllib.error.HTTPError as error:
        try:
            body = error.read(4097)
            code = "unclassified"
            try:
                parsed = json.loads(body) if len(body) <= 4096 else {}
                if isinstance(parsed, dict) and parsed.get("name") in ERROR_NAMES:
                    code = parsed["name"]
            except (ValueError, TypeError):
                pass
            raise ManagementError("provider_http_%d_%s" % (error.code, code)) from None
        finally:
            error.close()
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ManagementError("network_failure_acceptance_unknown_retry_same_test_id") from None
    try:
        parsed = json.loads(raw)
        message_id = str(uuid.UUID(parsed["id"]))
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ManagementError("invalid_provider_success_response") from None
    return {"provider_accepted": True, "message_id": message_id, "test_id": identifier,
            "sender": SENDER, "recipient": SIMULATOR,
            "human_inbox_delivery_proven": False, "cognito_changed": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE,
                        help="Credential file outside repositories (default: %(default)s)")
    commands = parser.add_subparsers(dest="command", required=True)
    importer = commands.add_parser("import", help="Import a raw key file; tighten its permissions")
    importer.add_argument("--source", type=Path, required=True)
    importer.add_argument("--replace", action="store_true", help="Explicitly replace the stored key")
    commands.add_parser("status", help="Validate local storage only; never contact Resend")
    tester = commands.add_parser("test", help="Send ONE synthetic email to Resend's simulator (uses quota)")
    tester.add_argument("--confirm-simulator", action="store_true", required=True)
    tester.add_argument("--test-id", default=str(uuid.uuid4()),
                        help="UUID; reuse with identical payload after an uncertain result, within 24h")
    args = parser.parse_args(argv)
    try:
        if args.command == "import":
            result = import_key(args.source, args.store, args.replace)
        elif args.command == "status":
            load_key(args.store)
            result = {"configured": True, "store": str(args.store), "permissions": "0600",
                      "encrypted_by_script": False, "authentication_tested": False}
        else:
            print(json.dumps({"test_id": args.test_id, "recipient": SIMULATOR}), file=sys.stderr)
            result = simulator_test(load_key(args.store), args.test_id)
        print(json.dumps(result, sort_keys=True))
        return 0
    except ManagementError as error:
        print(json.dumps({"ok": False, "error": str(error)}), file=sys.stderr)
        return 1
    except OSError:
        print(json.dumps({"ok": False, "error": "local_file_operation_failed"}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
