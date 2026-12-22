"""Real loopback TLS with a temporary test certificate and simulated Core."""
import json
import logging
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from websockets.exceptions import InvalidStatus
from websockets.sync.server import serve

from server.home import session


@unittest.skipUnless(shutil.which("openssl"), "requires openssl for ephemeral TLS certificate")
class CoreTransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = tempfile.TemporaryDirectory()
        cls.addClassCleanup(root.cleanup)
        cls.cert = Path(root.name) / "test.crt"
        key = Path(root.name) / "test.key"
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
            "-keyout", str(key), "-out", str(cls.cert)
        ], check=True, capture_output=True)
        cls.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.ctx.load_cert_chain(cls.cert, key)

    def setUp(self):
        self.auth = []
        self.paths = []
        def route(connection, request):
            self.paths.append(request.path)
            if request.path == "/redirect":
                response = connection.respond(302, "Moved")
                response.headers["Location"] = "/api/websocket"
                return response
            return None

        def core(ws):
            ws.send('{"type":"auth_required"}')
            self.auth.append(json.loads(ws.recv()))
            ws.send('{"type":"auth_ok"}')
            for data in ws:
                req = json.loads(data)
                result = {"auth/current_user": {"id": "fixture", "is_admin": False},
                          "config/entity_registry/list": [], "get_states": []}[req["type"]]
                ws.send(json.dumps(dict(type="result", id=req["id"], success=True, result=result)))

        logger = logging.Logger("test_core")
        logger.addHandler(logging.NullHandler())
        server = serve(core, "127.0.0.1", 0, ssl=self.ctx, process_request=route, logger=logger)
        self.url = f"wss://127.0.0.1:{server.socket.getsockname()[1]}"
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(server.shutdown)

    def test_repeated_tls_sessions(self):
        with patch.dict(os.environ, SSL_CERT_FILE=str(self.cert)):
            for _ in range(100):
                with session("fixture", self.url+"/api/websocket") as (items, _):
                    self.assertEqual(items, {})
        self.assertEqual(self.auth, [{"type": "auth", "access_token": "fixture"}]*100)

    def test_reject_redirect_before_auth(self):
        with patch.dict(os.environ, SSL_CERT_FILE=str(self.cert)):
            with self.assertRaises(InvalidStatus):
                with session("fixture", self.url+"/redirect"):
                    self.fail()
        self.assertEqual(self.paths, ["/redirect"])
        self.assertFalse(self.auth)

    def test_untrusted_certificate_before_auth(self):
        with self.assertRaises(ssl.SSLCertVerificationError):
            with session("fixture", self.url+"/api/websocket"):
                self.fail()
        self.assertFalse(self.auth)
