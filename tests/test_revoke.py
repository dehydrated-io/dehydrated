"""Exercise certificate revocation against a local mock ACME endpoint."""

import json
import os
import pathlib
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer


SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "dehydrated"

class MockACME(BaseHTTPRequestHandler):
    def do_GET(self):
        base = "http://127.0.0.1:%d" % self.server.server_port
        body = json.dumps({
            "newOrder": base + "/order",
            "newNonce": base + "/nonce",
            "newAccount": base + "/new-account",
            "revokeCert": base + "/revoke",
        }).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Replay-Nonce", "mock-nonce")
        self.end_headers()

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.posts.append(self.path)
        status, body = self.server.responses.pop(0)
        self.send_response(status)
        self.send_header("Replay-Nonce", "mock-next-nonce")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class RevokeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = pathlib.Path(self.temp.name)
        self.key = self.directory / "key.pem"
        self.cert = self.directory / "cert.pem"
        self.revoked = self.directory / "cert.pem-revoked"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-subj", "/CN=example.invalid", "-keyout", str(self.key),
             "-out", str(self.cert), "-days", "1"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.original = self.cert.read_bytes()
        self.server = HTTPServer(("127.0.0.1", 0), MockACME)
        self.server.posts = []
        self.endpoint = "http://127.0.0.1:%d" % self.server.server_port
        self.config = self.directory / "config"
        self.config.write_text("CA='%s/directory'\n" % self.endpoint)
        (self.directory / "key.pem.json").write_text("{}")
        (self.directory / "key.pem_id.json").write_text(
            json.dumps({"url": self.endpoint + "/account"}))
        thread = threading.Thread(target=self.server.serve_forever)
        thread.daemon = True
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, command, responses):
        self.server.responses = responses
        env = {key: value for key, value in os.environ.items()
               if "proxy" not in key.lower()}
        env.update(HOME=str(self.directory), TMPDIR=str(self.directory))
        return subprocess.run(
            ["bash", str(SCRIPT), "--config", str(self.config),
             "--privkey", str(self.key)] + command,
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)

    def revoke(self, status, detail=None):
        body = b"" if detail is None else json.dumps({"detail": detail}).encode()
        return self.request(["--revoke", str(self.cert)], [(status, body)])

    def assert_failure(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.server.posts, ["/revoke"])
        self.assertEqual(self.cert.read_bytes(), self.original)
        self.assertFalse(self.revoked.exists())
        self.assertNotIn(b"Renaming certificate", result.stdout)

    def assert_success(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("/revoke", self.server.posts)
        self.assertFalse(self.cert.exists())
        self.assertEqual(self.revoked.read_bytes(), self.original)

    def test_failed_revocation_keeps_certificate(self):
        result = self.revoke(400, "Certificate not found")
        self.assert_failure(result)
        self.assertIn(b"Status 400", result.stderr)

    def test_wrong_ca_keeps_relative_certificate_symlink(self):
        issued = self.directory / "cert-1234567890.pem"
        self.cert.rename(issued)
        self.cert.symlink_to(issued.name)
        body = json.dumps({
            "type": "urn:ietf:params:acme:error:malformed",
            "detail": "No such certificate",
        }).encode()
        result = self.request(["--revoke", str(self.cert)], [(404, body)])

        self.assert_failure(result)
        self.assertIn(b"Status 404", result.stderr)
        self.assertTrue(self.cert.is_symlink())
        self.assertEqual(os.readlink(self.cert), issued.name)
        self.assertEqual(issued.read_bytes(), self.original)
        self.assertFalse(issued.with_name(issued.name + "-revoked").exists())

    def test_unrelated_conflict_keeps_certificate(self):
        result = self.revoke(409, "Other conflict")
        self.assert_failure(result)
        self.assertIn(b"Status 409", result.stderr)

    def test_successful_revocation_renames_certificate(self):
        self.assert_success(self.revoke(200))

    def test_already_revoked_renames_certificate(self):
        self.assert_success(self.revoke(409, "Certificate already revoked"))

    def test_acmev2_already_revoked_renames_certificate(self):
        body = json.dumps({
            "type": "urn:ietf:params:acme:error:alreadyRevoked",
            "detail": "Already revoked",
        }).encode()
        result = self.request(["--revoke", str(self.cert)], [(400, body)])
        self.assert_success(result)

    def test_bad_nonce_retries_revocation(self):
        body = json.dumps({"type": "urn:ietf:params:acme:error:badNonce"}).encode()
        result = self.request(["--revoke", str(self.cert)], [(400, body), (200, b"")])
        self.assert_success(result)
        self.assertEqual(self.server.posts, ["/revoke", "/revoke"])

    def test_deactivation_failure_propagates(self):
        result = self.request(["--deactivate"], [(403, b'{"detail":"Denied"}')])
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(b"Status 403", result.stderr)
        self.assertEqual(self.server.posts, ["/account"])

    def test_deactivation_success(self):
        result = self.request(["--deactivate"], [(200, b'{"status":"deactivated"}')])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.server.posts, ["/account"])


if __name__ == "__main__":
    unittest.main()
