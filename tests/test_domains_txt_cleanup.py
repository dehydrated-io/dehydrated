"""Exercise domains.txt handling when an ACME request fails."""

import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer


SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "dehydrated"


class MockACME(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append(("GET", self.path))
        if self.path == "/directory":
            base = "http://127.0.0.1:%d" % self.server.server_port
            if self.server.directory_status == 200:
                body = json.dumps({
                    "newOrder": base + "/order",
                    "newNonce": base + "/nonce",
                    "newAccount": base + "/account",
                    "revokeCert": base + "/revoke",
                    "meta": {"termsOfService": base + "/terms"},
                }).encode()
            else:
                body = b'{"detail":"temporarily unavailable"}'
            self.send_response(self.server.directory_status)
        else:
            body = b'{"detail":"temporarily unavailable"}'
            self.send_response(503)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        self.server.requests.append(("HEAD", self.path))
        self.send_response(self.server.nonce_status)
        self.send_header("Replay-Nonce", "mock-nonce")
        self.end_headers()

    def log_message(self, *args):
        pass


class DomainsTxtTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = pathlib.Path(self.temp.name)
        self.domains = self.directory / "domains.txt"
        self.original = b"example.invalid\nother.invalid\n"
        self.domains.write_bytes(self.original)

        self.server = HTTPServer(("127.0.0.1", 0), MockACME)
        self.server.requests = []
        self.server.directory_status = 200
        self.server.nonce_status = 503
        self.endpoint = "http://127.0.0.1:%d" % self.server.server_port
        thread = threading.Thread(target=self.server.serve_forever)
        thread.daemon = True
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

        self.config = self.directory / "config"
        self.wellknown = self.directory / "wellknown"
        self.wellknown.mkdir()
        self.config.write_text(
            "CA='%s/directory'\nWELLKNOWN='%s'\n" % (self.endpoint, self.wellknown))

        self.bin = self.directory / "bin"
        self.bin.mkdir()
        if shutil.which("hexdump") is None:
            shim = self.bin / "hexdump"
            shim.write_text("#!/bin/sh\nexec xxd -p\n")
            shim.chmod(0o755)

    def run_dehydrated(self, *args):
        env = {key: value for key, value in os.environ.items()
               if "proxy" not in key.lower()}
        env.update(HOME=str(self.directory), TMPDIR=str(self.directory))
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", "")
        return subprocess.run(
            ["bash", str(SCRIPT), "--config", str(self.config)] + list(args),
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=30)

    def temp_files(self):
        return sorted(path.name for path in self.directory.glob("dehydrated-*"))

    def test_directory_failure_keeps_domains_txt(self):
        self.server.directory_status = 503
        result = self.run_dehydrated("--cron", "--domain", "example.invalid")

        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(b"Status 503", result.stderr)
        self.assertEqual(self.server.requests, [("GET", "/directory")])
        self.assertTrue(self.domains.exists(),
                        "domains.txt was removed after a failed directory request")
        self.assertEqual(self.domains.read_bytes(), self.original)

    def test_failure_with_temporary_domains_txt_keeps_domains_txt(self):
        key = self.directory / "account.key"
        subprocess.run(
            ["openssl", "genrsa", "-out", str(key), "2048"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        key.with_name("account.key.json").write_text("{}")
        key.with_name("account.key_id.json").write_text(
            json.dumps({"url": self.endpoint + "/account"}))

        result = self.run_dehydrated(
            "--cron", "--domain", "example.invalid", "--privkey", str(key))

        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(b"Status 503", result.stderr)
        self.assertIn(("HEAD", "/nonce"), self.server.requests)
        self.assertTrue(self.domains.exists(),
                        "domains.txt was removed after a failed nonce request")
        self.assertEqual(self.domains.read_bytes(), self.original)
        self.assertEqual(self.temp_files(), [])


if __name__ == "__main__":
    unittest.main()
