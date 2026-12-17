import unittest, tempfile, threading, urllib.request, urllib.error
from unittest.mock import patch
from server.mcp import Probe, Guard, digest, server, EVENT, uid, destination
import base64, hmac, hashlib, json, time

class TestProbe(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=tmp.name+"/test.db"
        self.route="/mcp/"+uid()
        self.events=[]
        self.status=200
        self.bad=False
        self.key=b"X"*32
        self.params=dict(name=EVENT,arguments={"room":"demo"},delivery=dict(mode="webhook",
            url="https://chatgpt.com/test-only",secret="whsec_"+base64.b64encode(self.key).decode()))
        self.guard=Guard("https://example.test",self.route,tmp.name)
        self.guard.grant=dict(a=digest("test-only-token"),until=time.time()+3600,end=time.time()+3600)
        self.addCleanup(self.guard.close)
        self.http=server(self.path,self.route,0,self.receiver,guard=self.guard)
        threading.Thread(target=self.http.serve_forever,kwargs={"poll_interval":0.02},daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.app=Probe(self.path,self.receiver)
        self.addCleanup(self.app.db.close)
    def receiver(self,url,body,h):
        # Test double only: no external requests.
        prefix=(h["webhook-id"]+"."+h["webhook-timestamp"]+".").encode()
        sig=hmac.new(self.key,prefix+body,hashlib.sha256).digest()
        self.assertEqual(h["webhook-signature"],"v1,"+base64.b64encode(sig).decode())
        self.assertTrue(h["X-MCP-Subscription-Id"].startswith("sub_"))
        data=json.loads(body)
        if "challenge" in data:
            return 200,json.dumps({"challenge":"wrong" if self.bad else data["challenge"]}).encode()
        self.assertEqual(data["eventId"],h["webhook-id"])
        self.events.append(data)
        return self.status,b""
    def call(self,method,params=None):
        body=json.dumps(dict(jsonrpc="2.0",id=1,method=method,params=params or {})).encode()
        url="http://127.0.0.1:%d%s"%(self.http.server_port,self.route)
        req=urllib.request.Request(url,body,{"Content-Type":"application/json","Authorization":"Bearer test-only-token"})
        with urllib.request.urlopen(req,timeout=3) as r:
            return json.load(r)
    def subscribe(self):
        return self.call("events/subscribe",self.params)["result"]["id"]
    def test_roundtrip(self):
        self.assertIn("events",self.call("initialize")["result"]["capabilities"])
        self.assertEqual(self.call("events/list")["result"]["events"][0]["name"],EVENT)
        self.assertEqual({t["name"] for t in self.call("tools/list")["result"]["tools"]},
                         {"read_message","send_message","record_activity","notify_user","send_image","send_file"})
        self.subscribe()
        self.assertEqual(self.app.emit("excluded"),[])
        self.assertEqual(self.events,[])
        mid,status=self.app.emit()[0]
        self.assertEqual(status,200)
        self.assertEqual(self.events[0]["data"],dict(room="demo",id=mid))
        self.assertIsNone(self.app.db.execute("SELECT answer FROM msg").fetchone()[0])
        code=self.call("tools/call",dict(name="read_message",arguments=dict(id=mid)))["result"]["content"][0]["text"]
        def reply(text):
            return self.call("tools/call",dict(name="send_message",arguments=dict(reply_to=mid,text=text)))["result"]
        self.assertTrue(reply("wrong")["isError"])
        self.assertEqual(reply(code),reply(code))
        self.assertEqual(self.app.db.execute("SELECT count(*) FROM trace WHERE op='matched'").fetchone()[0],1)
    def test_wrong_challenge(self):
        self.bad=True
        self.assertEqual(self.call("events/subscribe",self.params)["error"]["code"],-32015)
        self.assertFalse(self.app.emit())
    def test_refresh_and_stop(self):
        self.assertEqual(self.subscribe(),self.subscribe())
        del self.params["delivery"]["secret"]
        for _ in range(2): self.assertEqual(self.call("events/unsubscribe",self.params)["result"],{})
        self.assertFalse(self.app.emit())
    def test_expiry(self):
        self.subscribe()
        with patch("server.mcp.time.time",return_value=time.time()+86401):
            self.assertFalse(self.app.emit())
    def test_gone(self):
        self.subscribe()
        self.status=410
        self.assertEqual(len(self.app.emit()),1)
        self.assertFalse(self.app.emit())
    def test_retry(self):
        self.subscribe()
        self.status=503
        with patch("server.mcp.time.sleep"):
            results=self.app.emit()
        self.assertEqual(len(results),3)
        self.assertEqual(len(set(results)),1)
    def test_bad_key(self):
        self.params["delivery"]["secret"]="whsec_YQ=="
        self.assertEqual(self.call("events/subscribe",self.params)["error"]["code"],-32602)
    def test_private_path(self):
        self.route="/mcp"
        with self.assertRaises(urllib.error.HTTPError) as exc: self.call("initialize")
        self.assertEqual(exc.exception.code,404)
    def test_callback_policy(self):
        for url in ["http://chatgpt.com","https://localhost","https://chatgpt.com.example.org"]:
            with self.assertRaises(ValueError): destination(url)
    def test_callback_diagnostic(self):
        self.params["delivery"]["url"]="https://example.invalid/private"
        self.assertEqual(self.call("events/subscribe",self.params)["error"]["code"],-32602)
        trace=self.app.db.execute("SELECT op,ref FROM trace").fetchall()
        self.assertIn(("callback_url_rejected",""),trace)
        self.assertNotIn("private",repr(trace))
        self.assertNotIn("whsec_",repr(trace))
    def test_unpadded(self):
        self.params["delivery"]["secret"]=self.params["delivery"]["secret"].rstrip("=")
        self.subscribe()
        self.assertIn(("verification_http_200",),self.app.db.execute("SELECT op FROM trace").fetchall())
    def test_tls_code(self):
        import ssl
        exc=ssl.SSLCertVerificationError()
        exc.verify_code=20
        def reject(*args):
            raise exc
        self.http.transport=reject
        self.assertEqual(self.call("events/subscribe",self.params)["error"]["code"],-32015)
        self.assertIn(("verification_failed","tls_20"),self.app.db.execute("SELECT op,ref FROM trace").fetchall())
        self.assertEqual(self.app.emit(),[])
    def test_tls_context(self):
        from server.mcp import tls_context
        import ssl
        with patch("server.mcp.sys.platform","darwin"):
            ctx,sources=tls_context()
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode,ssl.CERT_REQUIRED)
    def tool(self,name,**args):
        return self.call("tools/call",dict(name=name,arguments=args))
    def test_chat(self):
        self.subscribe()
        mid,_=self.app.emit(body="幫小貓取名",kind="chat")[0]
        self.assertNotIn("幫小貓取名",str(self.events))
        self.assertTrue(self.tool("send_message",reply_to=mid,text="小雪")["result"]["isError"])
        self.assertEqual(self.tool("read_message",id=mid)["result"]["content"][0]["text"],"幫小貓取名")
        for _ in range(2):
            self.assertEqual(self.tool("send_message",reply_to=mid,text="小雪")["result"]["content"][0]["text"],"OK")
        self.assertTrue(self.tool("send_message",reply_to=mid,text="阿花")["result"]["isError"])
        self.assertEqual(self.app.db.execute("SELECT kind,body FROM inbox").fetchall(),[("chat","小雪")])
    def test_recall(self):
        self.subscribe()
        mid,_=self.app.emit(body="代號？",kind="recall")[0]
        self.tool("read_message",id=mid)
        self.tool("send_message",reply_to=mid,text="不知道")
        self.assertEqual(self.app.db.execute("SELECT kind,body FROM inbox").fetchall(),[("recall","不知道")])
        self.assertFalse(self.app.db.execute("SELECT * FROM trace WHERE op='matched'").fetchall())
    def test_notice(self):
        def notice(i,text="休息一下"):
            return self.tool("notify_user",request_id=i,text=text)
        self.assertIn("result",notice("one"))
        self.assertEqual(notice("one"),notice("one"))
        self.assertIn("error",notice("one","不同內容"))
        self.assertIn("result",notice("two"))
        self.assertIn("result",notice("three"))
        self.assertIn("error",notice("four"))
        self.assertEqual(self.app.db.execute("SELECT count(*) FROM inbox WHERE kind='notice'").fetchone()[0],3)
        self.assertFalse(self.events)
    def test_window(self):
        for i in range(3):
            self.assertIn("result",self.tool("notify_user",request_id=str(i),text="test"))
        self.assertIn("error",self.tool("notify_user",request_id="four",text="test"))
        with patch("server.mcp.time.time",return_value=time.time()+61):
            self.assertIn("result",self.tool("notify_user",request_id="four",text="test"))
    def test_control_characters(self):
        for text in ["a\x1b[0m","a\n","x"*501," "]:
            self.assertIn("error",self.tool("notify_user",request_id="notice",text=text))

class RelayTest(unittest.TestCase):
    def test_direct_message(self):
        import sqlite3
        from pathlib import Path
        from uuid import uuid4
        from server import make_server
        from server.bridge import Relay
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session, store = root/"session.db", root/"store.db"
            events = []

            def receive(url, body, headers):
                payload = json.loads(body)
                if "challenge" in payload:
                    return 200, body
                events.append(payload)
                return 200, b""

            app = Probe(session, receive)
            try:
                app.rpc("events/subscribe", dict(name=EVENT,arguments={"room":"demo"},delivery=dict(
                    mode="webhook",url="https://chatgpt.com/test-only",
                    secret="whsec_"+base64.b64encode(b"X"*32).decode())))
                with make_server(store, ["x"*32], {"direct:nakul"}):
                    relay = Relay(store, session, "direct:nakul", receive)
                    db = sqlite3.connect(store)
                    try:
                        with db:
                            for room in ("direct:codex","direct:nakul"):
                                db.execute("INSERT INTO messages(id,room,body) VALUES (?,?,?)",
                                           (str(uuid4()), room, room))
                        relay.tick()
                        self.assertEqual(len(events),1)
                        mid = events[0]["data"]["id"]
                        read = app.rpc("tools/call",dict(name="read_message",arguments=dict(id=mid)))
                        self.assertEqual(read["content"][0]["text"], "direct:nakul")
                        app.rpc("tools/call",dict(name="send_message",arguments=dict(reply_to=mid,text="ok")))
                        relay.tick()
                        relay.tick()
                        self.assertEqual(len(events),1)
                        self.assertEqual(db.execute("SELECT room FROM messages WHERE body='ok'").fetchall(),
                                         [("direct:nakul",)])
                    finally:
                        db.close()
            finally:
                app.db.close()
