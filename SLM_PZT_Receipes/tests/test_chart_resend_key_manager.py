import contextlib
import io
import json
from pathlib import Path
import stat
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from deploy.chart import manage_resend_key as manager


FAKE_KEY = "re_" + "synthetic_test_key_" * 3
TEST_ID = "11111111-1111-4111-8111-111111111111"
MESSAGE_ID = "22222222-2222-4222-8222-222222222222"


class KeyStorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.source = self.root / "download.txt"
        self.source.write_text(FAKE_KEY + "\n", encoding="utf-8")
        self.source.chmod(0o644)
        self.store = self.root / "secrets" / "resend.json"

    def test_import_permissions_and_roundtrip(self):
        result = manager.import_key(self.source, self.store)
        self.assertEqual(manager.load_key(self.store), FAKE_KEY)
        self.assertEqual(stat.S_IMODE(self.source.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.store.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.store.parent.stat().st_mode), 0o700)
        self.assertNotIn(FAKE_KEY, json.dumps(result))
        self.assertTrue(self.source.exists())

    def test_rotation_requires_explicit_replace(self):
        manager.import_key(self.source, self.store)
        self.source.write_text("re_" + "different_synthetic_key" * 2)
        with self.assertRaisesRegex(manager.ManagementError, "already_configured"):
            manager.import_key(self.source, self.store)
        self.assertEqual(manager.load_key(self.store), FAKE_KEY)
        manager.import_key(self.source, self.store, replace=True)
        self.assertNotEqual(manager.load_key(self.store), FAKE_KEY)

    def test_invalid_source_does_not_create_store(self):
        for value in ("hello", FAKE_KEY + "\n" + FAKE_KEY, "x" * 4097):
            self.source.write_text(value)
            with self.assertRaises(manager.ManagementError):
                manager.import_key(self.source, self.store)
            self.assertFalse(self.store.exists())

    def test_symlink_source_and_parent_rejected(self):
        link = self.root / "link"
        link.symlink_to(self.source)
        with self.assertRaisesRegex(manager.ManagementError, "symlink"):
            manager.import_key(link, self.store)
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(manager.ManagementError, "symlink"):
            manager.import_key(alias / "download.txt", self.store)

    def test_storage_inside_repository_rejected(self):
        (self.root / ".git").mkdir()
        with self.assertRaisesRegex(manager.ManagementError, "repository"):
            manager.import_key(self.source, self.store)

    def test_insecure_store_or_directory_rejected(self):
        manager.import_key(self.source, self.store)
        self.store.chmod(0o644)
        with self.assertRaisesRegex(manager.ManagementError, "0600"):
            manager.load_key(self.store)
        self.store.chmod(0o600)
        self.store.parent.chmod(0o755)
        with self.assertRaisesRegex(manager.ManagementError, "0700"):
            manager.load_key(self.store)

    def test_malformed_json_is_sanitized(self):
        manager.import_key(self.source, self.store)
        self.store.write_text(FAKE_KEY)
        with self.assertRaisesRegex(manager.ManagementError, "invalid_credential_json"):
            manager.load_key(self.store)

    def test_cli_never_prints_key(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            self.assertEqual(manager.main(["--store", str(self.store), "import",
                                           "--source", str(self.source)]), 0)
            self.assertEqual(manager.main(["--store", str(self.store), "status"]), 0)
        self.assertNotIn(FAKE_KEY, output.getvalue())
        self.assertIn('"authentication_tested": false', output.getvalue())


class ProviderTransportTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.response_code = 200
        self.response_body = json.dumps({"id": MESSAGE_ID}).encode()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                owner.requests.append((dict(self.headers), json.loads(body)))
                self.send_response(owner.response_code)
                if owner.response_code == 302:
                    self.send_header("Location", "/redirected")
                self.end_headers()
                self.wfile.write(owner.response_body)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        patched = patch.object(manager, "API_URL", "http://127.0.0.1:%d/emails" % self.server.server_port)
        patched.start()
        self.addCleanup(patched.stop)

    def test_real_http_simulator_payload_and_idempotency(self):
        result = manager.simulator_test(FAKE_KEY, TEST_ID)
        self.assertTrue(result["provider_accepted"])
        self.assertFalse(result["human_inbox_delivery_proven"])
        headers, payload = self.requests[0]
        headers = {name.lower(): value for name, value in headers.items()}
        self.assertEqual(headers["authorization"], "Bearer " + FAKE_KEY)
        self.assertEqual(headers["idempotency-key"], "chart-key-test/" + TEST_ID)
        self.assertEqual(payload["to"], ["delivered@resend.dev"])
        self.assertEqual(payload["from"], "Chart <no-reply@example.invalid>")
        self.assertNotIn(FAKE_KEY, json.dumps(payload))

    def test_provider_errors_never_echo_response_or_key(self):
        for code in (401, 403, 429):
            self.response_code = code
            self.response_body = json.dumps({"name": "restricted_api_key", "message": FAKE_KEY}).encode()
            with self.assertRaises(manager.ManagementError) as captured:
                manager.simulator_test(FAKE_KEY, TEST_ID)
            self.assertEqual(str(captured.exception), "provider_http_%d_restricted_api_key" % code)
            self.assertNotIn(FAKE_KEY, str(captured.exception))

    def test_redirect_is_not_followed(self):
        self.response_code = 302
        self.response_body = b""
        with self.assertRaisesRegex(manager.ManagementError, "provider_http_302"):
            manager.simulator_test(FAKE_KEY, TEST_ID)
        self.assertEqual(len(self.requests), 1)

    def test_invalid_success_and_oversized_response_fail(self):
        for body in (b"not json", b"[]", json.dumps({"id": FAKE_KEY}).encode(), b"x" * 4097):
            self.response_body = body
            with self.assertRaises(manager.ManagementError):
                manager.simulator_test(FAKE_KEY, TEST_ID)

    def test_invalid_test_id_makes_no_request(self):
        with self.assertRaisesRegex(manager.ManagementError, "test_id_must_be_uuid"):
            manager.simulator_test(FAKE_KEY, "invalid")
        self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
