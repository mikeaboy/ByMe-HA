"""Synthetic OAuth clients and signed webhooks. All HTTP stays on loopback."""
import base64
import hashlib
import hmac
import json
import queue
import secrets
from http.client import HTTPConnection
from urllib.parse import parse_qs, urlencode, urlsplit

from server.mcp import CALLBACK, EVENT


class Peers:
    def __init__(self, residents):
        self.urls = {r.key:"https://chatgpt.com/test-only/"+r.key for r in residents}
        self.keys = {url:secrets.token_bytes(32) for url in self.urls.values()}
        self.events = {key:queue.Queue() for key in self.urls}
        self.tokens = {}

    def receive(self, url, body, headers):
        prefix = (headers["webhook-id"]+"."+headers["webhook-timestamp"]+".").encode()
        signature = hmac.new(self.keys[url], prefix+body, hashlib.sha256).digest()
        if not hmac.compare_digest(headers["webhook-signature"], "v1,"+base64.b64encode(signature).decode()):
            raise ValueError("signature mismatch")
        event = json.loads(body)
        if "challenge" in event:
            return 200, json.dumps({"challenge":event["challenge"]}).encode()
        self.events[url.split("/")[-1]].put(event["data"]["id"])
        return 200, b""

    def http(self, path, body=None, headers=None, expected=200):
        conn = HTTPConnection("127.0.0.1", self.rpc.server_port, timeout=4)
        try:
            conn.request("POST" if body is not None else "GET", path, body, headers or {})
            response = conn.getresponse()
            data = response.read()
            if response.status != expected:
                raise AssertionError(f"HTTP {response.status}, expected {expected}")
            return response, data
        finally:
            conn.close()

    def authorize(self, key):
        g = self.rpc.bindings[key].guard
        meta = json.loads(self.http(g.meta)[1])
        if meta["authorization_servers"] != [g.issuer]:
            raise AssertionError("issuer mismatch")
        verifier = secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        q = urlencode(dict(client_id=g.client, redirect_uri=CALLBACK, response_type="code",
                           code_challenge_method="S256", code_challenge=challenge,
                           resource=g.resource, state="test"))
        page, _ = self.http(g.prefix+"/authorize?"+q)
        cookie = page.getheader("Set-Cookie").split(";")[0]
        approved, _ = self.http(g.prefix+"/approve",
            urlencode(dict(nonce=cookie.split("=",1)[1],pin=g.pair())),
            {"Origin":g.base,"Cookie":cookie}, 303)
        code = parse_qs(urlsplit(approved.getheader("Location")).query)["code"][0]
        _, payload = self.http(g.prefix+"/token", urlencode(dict(client_id=g.client,
            redirect_uri=CALLBACK, grant_type="authorization_code", code=code, code_verifier=verifier)))
        self.tokens[key] = json.loads(payload)["access_token"]

    def call(self, key, method, params, *, as_key=None, expected=200):
        data = json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params))
        _, body = self.http(self.rpc.bindings[key].route, data,
            {"Authorization":"Bearer "+self.tokens[as_key or key],"Content-Type":"application/json"}, expected)
        return json.loads(body)

    def subscribe(self, key, cancel=False):
        url = self.urls[key]
        delivery = dict(mode="webhook",url=url,secret="whsec_"+base64.b64encode(self.keys[url]).decode())
        return self.call(key, "events/unsubscribe" if cancel else "events/subscribe",
                         dict(name=EVENT, arguments={"room":"demo"}, delivery=delivery))["result"]

    def tool(self, key, name, **args):
        return self.call(key, "tools/call", dict(name=name, arguments=args))["result"]
