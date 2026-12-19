"""Loopback interoperability tests with synthetic client credentials."""
import base64
import hashlib
import json
from contextlib import ExitStack, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.parse import parse_qs, urlencode, urlsplit

from resident_peer import Peers
from server.mcp import CALLBACK
from server.residents import DEMO, build

GOOGLE = "https://oauth-redirect.googleusercontent.com/r/synthetic-app"


class GeminiOAuth(unittest.TestCase):
    def setUp(self):
        self.stack = self.enterContext(ExitStack())
        folder = self.stack.enter_context(TemporaryDirectory())
        self.rpc = build(self.stack, Path(folder), DEMO, None)
        self.worker = Thread(target=self.rpc.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.rpc.shutdown)
        self.peers = Peers(DEMO)
        self.peers.rpc = self.rpc
        self.nakul = self.rpc.bindings[DEMO[0].key].guard
        self.gemini = self.rpc.bindings[DEMO[1].key].guard
        self.verifier = "A" * 43
        self.challenge = base64.urlsafe_b64encode(hashlib.sha256(
            self.verifier.encode()).digest()).decode().rstrip("=")

    def register(self, guard, redirect, expected=201):
        _, result = self.peers.http(guard.prefix+"/register", json.dumps({
            "redirect_uris":[redirect], "token_endpoint_auth_method":"none"}), expected=expected)
        return json.loads(result)

    def authorize(self, guard, client, redirect, expected=200, **overrides):
        request = dict(client_id=client, redirect_uri=redirect, response_type="code",
                       code_challenge_method="S256", code_challenge=self.challenge,
                       resource=guard.resource, state="state")
        request.update(overrides)
        return self.peers.http(guard.prefix+"/authorize?"+urlencode(request), expected=expected)

    def approve(self, guard, page):
        cookie = page.getheader("Set-Cookie").split(";")[0]
        response, _ = self.peers.http(guard.prefix+"/approve",
            urlencode(dict(nonce=cookie.split("=",1)[1], pin=guard.pair())),
            {"Origin":guard.base, "Cookie":cookie}, expected=303)
        return response.getheader("Location")

    def token(self, guard, expected=200, **fields):
        return json.loads(self.peers.http(guard.prefix+"/token", urlencode(fields),
                                         expected=expected)[1])

    def test_gemini_discovers_connects_and_refreshes_without_touching_nakul(self):
        self.peers.authorize(DEMO[0].key)
        meta = json.loads(self.peers.http(self.gemini.prefix+
                         "/.well-known/oauth-authorization-server")[1])
        self.assertEqual(meta["registration_endpoint"], self.gemini.issuer+"/register")
        client = self.register(self.gemini, GOOGLE)["client_id"]
        self.assertNotEqual(client, self.gemini.client)
        page, body = self.authorize(self.gemini, client, GOOGLE)
        self.assertIn(b"Gemini", body)
        location = self.approve(self.gemini, page)
        self.assertEqual(location.split("?")[0], GOOGLE)
        code = parse_qs(urlsplit(location).query)["code"][0]
        reply = self.token(self.gemini, grant_type="authorization_code", client_id=client,
                           code=code, redirect_uri=GOOGLE, code_verifier=self.verifier)
        rotated = self.token(self.gemini, grant_type="refresh_token", client_id=client,
                             refresh_token=reply["refresh_token"])
        self.peers.tokens[DEMO[1].key] = rotated["access_token"]
        self.assertEqual(self.peers.call(DEMO[1].key, "ping", {})["result"], {})
        listed = self.peers.call(DEMO[1].key, "tools/list", {})["result"]["tools"]
        self.assertIn("read_message", {tool["name"] for tool in listed})
        self.peers.call(DEMO[0].key, "ping", {}, as_key=DEMO[1].key, expected=401)
        self.assertEqual(self.peers.call(DEMO[0].key, "ping", {})["result"], {})
        self.authorize(self.gemini, self.gemini.client, CALLBACK, expected=400)
        self.token(self.gemini, expected=400, grant_type="refresh_token",
                   client_id=self.gemini.client, refresh_token=rotated["refresh_token"])

    def test_redirect_resource_pkce_and_existing_grant_remain_bound(self):
        self.register(self.nakul, GOOGLE, expected=400)
        self.register(self.gemini, GOOGLE.replace(".com/", ".com.example/"), expected=400)
        self.register(self.gemini, GOOGLE+"?next=https://example.com", expected=400)
        client = self.register(self.gemini, GOOGLE)["client_id"]
        self.authorize(self.gemini, client, GOOGLE+"-other", expected=400)
        self.authorize(self.gemini, client, GOOGLE, expected=400, resource=self.nakul.resource)
        self.authorize(self.gemini, client, GOOGLE, expected=400, code_challenge_method="plain")
        page, _ = self.authorize(self.gemini, client, GOOGLE)
        code = parse_qs(urlsplit(self.approve(self.gemini, page)).query)["code"][0]
        self.token(self.gemini, expected=400, grant_type="authorization_code",
                   client_id=client, code=code, redirect_uri=GOOGLE, code_verifier="B"*43)
        self.peers.authorize(DEMO[1].key)
        self.authorize(self.gemini, client, GOOGLE, expected=400)
        self.assertEqual(self.peers.call(DEMO[1].key, "ping", {})["result"], {})

    def test_registration_rejection_logs_categories_only(self):
        out = StringIO()
        with redirect_stdout(out):
            self.peers.http(self.gemini.prefix+"/register", json.dumps({
                "redirect_uris": [
                    "https://oauth-redirect-sandbox.googleusercontent.com/r/sensitive-marker/extra?opaque-secret=1",
                    "https://private-marker.example/a/keep-me-out"
                ],
                "client_secret": "private-credential"
            }), expected=400)
            self.peers.http(self.gemini.prefix+"/register", "{}", expected=400)
        log = out.getvalue()
        self.assertIn("REGISTER_REDIRECT_DETAIL resident=independent list=2", log)
        self.assertIn("google-sandbox:r:multi:query", log)
        self.assertIn("other:a:single", log)
        self.assertIn("REGISTER_REDIRECT_DETAIL resident=independent list=missing", log)
        for private in ("sensitive-marker", "opaque-secret", "private-marker",
                        "keep-me-out", "private-credential"):
            self.assertNotIn(private, log)

    def test_gemini_six_redirects_are_bound_to_one_client_and_persist(self):
        from contextlib import closing
        from server.mcp import Guard

        urls = [
            f"https://oauth-redirect{suffix}.googleusercontent.com/{path}/synthetic-app"
            for path in ("r", "a") for suffix in ("-sandbox", "-test", "")
        ]
        def register(current, redirects, expected=201):
            _, body = self.peers.http(current.prefix+"/register", json.dumps({
                "redirect_uris":redirects, "token_endpoint_auth_method":"none"
            }), expected=expected)
            return json.loads(body)
        self.peers.authorize(DEMO[0].key)
        register(self.nakul, urls, expected=400)
        register(self.gemini, urls[:-1]+[urls[-1].replace(".com/", ".com.example/")], expected=400)
        register(self.gemini, urls+[urls[0]], expected=400)
        registered = register(self.gemini, urls)
        self.assertEqual(registered["redirect_uris"], urls)
        client = registered["client_id"]
        self.assertEqual(register(self.gemini, list(reversed(urls)))["client_id"], client)
        self.assertNotIn("synthetic-app", self.gemini.file.read_text())
        self.authorize(self.gemini, client, urls[0]+"-not-registered", expected=400)
        with closing(Guard(self.gemini.base, self.rpc.bindings[DEMO[1].key].route,
                           self.gemini.file.parent, self.gemini.prefix)) as reloaded:
            reloaded.begin(dict(client_id=client,redirect_uri=urls[1],response_type="code",
                                code_challenge_method="S256",code_challenge=self.challenge,
                                state="test",resource=reloaded.resource))

        page, _ = self.authorize(self.gemini, client, urls[-1])
        location = self.approve(self.gemini, page)
        self.assertEqual(location.split("?")[0], urls[-1])
        code = parse_qs(urlsplit(location).query)["code"][0]
        self.token(self.gemini, expected=400, grant_type="authorization_code", client_id=client,
                   code=code, redirect_uri=urls[0], code_verifier=self.verifier)
        token = self.token(self.gemini, grant_type="authorization_code", client_id=client,
                           code=code, redirect_uri=urls[-1], code_verifier=self.verifier)
        self.peers.tokens[DEMO[1].key] = token["access_token"]
        self.assertEqual(self.peers.call(DEMO[0].key, "ping", {})["result"], {})
        self.peers.call(DEMO[0].key, "ping", {}, as_key=DEMO[1].key, expected=401)

    def test_consent_csp_allows_only_the_validated_gemini_origin(self):
        sandbox = "https://oauth-redirect-sandbox.googleusercontent.com/r/synthetic"
        urls = [GOOGLE, sandbox]
        _, body = self.peers.http(self.gemini.prefix+"/register", json.dumps({
            "redirect_uris":urls, "token_endpoint_auth_method":"none"
        }), expected=201)
        client = json.loads(body)["client_id"]
        legacy, _ = self.authorize(self.nakul, self.nakul.client, CALLBACK)
        self.assertEqual(legacy.getheader("Content-Security-Policy"),
                         "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; "
                         "form-action 'self' https://chatgpt.com")
        for selected, other in ((GOOGLE, sandbox), (sandbox, GOOGLE)):
            page, _ = self.authorize(self.gemini, client, selected)
            csp = page.getheader("Content-Security-Policy")
            origin = selected.split("/r/")[0]
            self.assertEqual(csp, "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; "
                             "form-action 'self' "+origin+" https://gemini.google.com")
            self.assertNotIn(other.split("/r/")[0], csp)
        denied, _ = self.authorize(self.gemini, client, GOOGLE+"-unregistered", expected=400)
        self.assertNotIn("googleusercontent.com", denied.getheader("Content-Security-Policy"))
        self.assertNotIn("gemini.google.com", denied.getheader("Content-Security-Policy"))
