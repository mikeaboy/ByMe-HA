import json
import re
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

from server import Devices, make_server
from server.ingress import panel
from server.remote import test_host as configured_host


class TunnelTest(unittest.TestCase):
    def serve(self, server):
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever,args=(.02,),daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server.server_port

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name)
        self.devices=Devices(self.home/"devices.sqlite")
        self.host="mac.example.invalid"
        rooms=self.rooms={"direct:a":"A","group:room":"Group"}
        local=make_server(self.home/"messages.sqlite",self.devices,rooms)
        self.serve(local)
        self.api=self.serve(make_server(self.home/"messages.sqlite",self.devices,rooms,
                                        tunnel_host=self.host,tunnel_port=0))
        self.admin=self.serve(panel(SimpleNamespace(bindings={}),local,("127.0.0.1",0),
                                    devices=self.devices,host=self.host))

    def call(self,port,path="/",body=None,headers=None,status=200):
        conn=HTTPConnection("127.0.0.1",port,timeout=3)
        try:
            conn.request("POST" if body is not None else "GET",path,body,headers or {})
            res=conn.getresponse()
            data=res.read().decode()
            self.assertEqual(res.status,status)
            return data
        finally:
            conn.close()

    def form(self,action,csrf,status=200):
        return self.call(self.admin,body=urlencode(dict(action=action,csrf=csrf)),
                         headers={"Content-Type":"application/x-www-form-urlencoded"},status=status)

    def invite(self):
        page=self.call(self.admin)
        self.csrf=re.search('name="csrf" value="([^"]+)"',page)[1]
        return re.search('<code>([^<]+)</code>',self.form("invite",self.csrf))[1]

    def headers(self,token):
        return {"Host":self.host,"X-Forwarded-Proto":"https","Authorization":"Bearer "+token,
                "Content-Type":"application/json"}

    @patch("server.ingress.SUPERVISOR","127.0.0.1")
    def test_pair_revoke(self):
        self.form("invite","wrong",403)
        code=self.invite()
        res=json.loads(self.call(self.api,"/v1/pair","{}",self.headers(code)))
        self.call(self.api,"/v1/pair","{}",self.headers(code),401)
        headers=self.headers(res["token"])
        self.assertEqual(len(json.loads(self.call(self.api,"/v1/rooms",headers=headers))),2)
        self.assertIn(res["device"][:12],self.call(self.admin))
        self.form("revoke-"+res["device"],self.csrf)
        self.call(self.api,"/v1/rooms",headers=headers,status=401)

    @patch("server.ingress.SUPERVISOR","127.0.0.1")
    def test_device_info(self):
        self.invite()
        def save(action,name,place):
            return self.call(self.admin,body=urlencode(dict(action=action,csrf=self.csrf,name=name,place=place)),
                headers={"Content-Type":"application/x-www-form-urlencoded"})
        code=re.search('<code>([^<]+)</code>',save("invite","凱的手機","台北"))[1]
        with patch("server.devices.time.time",return_value=1704067200):
            res=json.loads(self.call(self.api,"/v1/pair","{}",dict(self.headers(code),**{"User-Agent":"Mozilla Android 15","CF-Connecting-IP":"1.1.1.1","CF-IPCountry":"TW","CF-IPCity":"Taipei"})))
        self.assertNotIn("1.1.1.1",str(res))
        def own(token):
            return json.loads(self.call(self.api,"/v1/directory",headers=self.headers(token)))["this_device"]
        self.assertEqual(own(res["token"])["location"],"台灣 · Taipei")
        self.assertNotIn("台北",str(own(res["token"])))
        another=self.devices.redeem(self.devices.invite())
        self.assertIsNone(own(another["token"])["location"])
        self.assertIsNone(own(another["token"])["ip"])
        self.devices.logout(another["token"])
        self.call(self.api,"/v1/rooms",headers={**self.headers(res["token"]),"CF-Connecting-IP":"8.8.8.8"})
        page=self.call(self.admin)
        self.assertNotIn("8.8.8.8",page)
        for value in ["1.1.1.1","凱的手機","台北","2024/01/01 08:00:00","Android"]:self.assertIn(value,page)
        self.assertNotIn(res["token"],page)
        self.assertNotIn("Mozilla Android 15",page)
        renamed=save("rename-"+res["device"],"<手機>","新竹")
        self.assertIn("&lt;手機&gt;",renamed)
        self.assertIn("新竹",renamed)
        self.assertIn("台灣 · Taipei",renamed)
        self.assertIn("2024/01/01 08:00:00",renamed)
        self.assertTrue(self.devices.valid(res["token"]))
        self.form("rename-"+res["device"],"bad",403)
        self.form("revoke-"+res["device"],self.csrf)
        self.assertFalse(self.devices.paired())

    def test_device_upgrade(self):
        import sqlite3
        from contextlib import closing
        from server.devices import digest
        path=self.home/"old.sqlite"
        with closing(sqlite3.connect(path)) as db,db:
            db.execute("CREATE TABLE devices(id TEXT PRIMARY KEY,fingerprint BLOB UNIQUE)")
            db.execute("INSERT INTO devices VALUES(?,?)",("1"*32,digest("existing")))
        dev=Devices(path)
        self.assertTrue(dev.valid("existing","Mac"))
        self.assertEqual(dev.paired(),[("1"*32,"","",None,"Mac",None,None)])
        dev.describe("1"*32,"書房電腦","家裡")
        self.assertEqual(Devices(path).paired(),[("1"*32,"書房電腦","家裡",None,"Mac",None,None)])

    def test_boundaries(self):
        self.call(self.admin,status=403)
        headers=self.headers("test")
        for path in ["/","/recipient.der","/v1/pair","/app.js","/mcp","/v1/messages?after=-1"]:
            self.call(self.api,path,headers=headers,status=404)
        for extra in [{"Host":"other.invalid"},{"X-Forwarded-Proto":"http"},{"Origin":"https://other.invalid"}]:
            self.call(self.api,"/v1/rooms",headers={**headers,**extra},status=404)
        self.assertFalse(configured_host({},False))
        self.assertFalse(configured_host({"mac_test_host":self.host},True))
        with self.assertRaises(ValueError):
            configured_host({"mac_test_host":"https://bad.invalid/path"},False)

    @patch("server.ingress.SUPERVISOR","127.0.0.1")
    def test_panel_matches_store_version(self):
        config = (Path(__file__).resolve().parents[1]/"server"/"config.yaml").read_text()
        version = re.search(r'^version: "([^"]+)"$', config, re.M)[1]
        self.assertIn("HA 商店安裝 · " + version, self.call(self.admin))

    @patch("server.ingress.SUPERVISOR","127.0.0.1")
    def test_cleanup_review_and_single_use(self):
        from server.cleanup import Cleanup
        import sqlite3
        from contextlib import closing
        root=self.home/"isolated-multi"
        root.mkdir()
        store=root/"messages.sqlite"
        rooms={"direct:nakul":"<Nakul>","direct:codex":"Codex"}
        local=make_server(store,self.devices,rooms)
        self.serve(local)
        cleanup=Cleanup(None,self.home,rooms,False,"demo-only-secret-123")
        self.admin=self.serve(panel(SimpleNamespace(bindings={}),local,("127.0.0.1",0),cleanup=cleanup))
        page=self.call(self.admin)
        self.assertIn("&lt;Nakul&gt;",page)
        csrf=re.search('name="csrf" value="([^"]+)"',page)[1]
        with closing(sqlite3.connect(store)) as db:
            db.execute("INSERT INTO messages(id,room,body) VALUES('a','direct:nakul','one')")
            db.commit()
            page=self.call(self.admin,body=urlencode(dict(action="review",selection="test-nakul",csrf=csrf)),
                headers={"Content-Type":"application/x-www-form-urlencoded"})
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0],1)
            token=re.search('value="(erase-[a-f0-9]+)"',page)[1]
            self.form(token,"wrong",403)
            self.assertIn('type="password"',page)
            self.assertNotIn('demo-only-secret-123',page)
            self.assertIn("已清除紀錄",self.call(self.admin,body=urlencode(dict(
                csrf=csrf,action=token,password="demo-only-secret-123")),
                headers={"Content-Type":"application/x-www-form-urlencoded"}))
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0],0)
            self.assertIn("確認已失效",self.form(token,csrf))


class PairingAddress(unittest.TestCase):
    def test_client_location(self):
        from email.message import Message
        from server.devices import pairing_location
        h=Message()
        h["CF-IPCountry"]="TW"
        self.assertIsNone(pairing_location(h))
        h["CF-Connecting-IP"]="2606:4700:4700::1111"
        self.assertEqual(pairing_location(h),"台灣")
        h["CF-IPCity"]="新竹".encode().decode("latin1")
        self.assertEqual(pairing_location(h),"台灣 · 新竹")
        h["CF-IPCountry"]="US"
        self.assertIsNone(pairing_location(h))

    def test_header_validation(self):
        from email.message import Message
        from server.devices import pairing_ip
        headers=Message()
        headers["X-Forwarded-For"]="8.8.8.8"
        self.assertIsNone(pairing_ip(headers))
        for bad in ("127.0.0.1","172.30.32.2","::1","1.1.1.1, 8.8.8.8","::ffff:192.168.1.1","invalid"):
            headers["CF-Connecting-IP"]=bad
            self.assertIsNone(pairing_ip(headers))
            del headers["CF-Connecting-IP"]
        headers["CF-Connecting-IP"]="2606:4700:4700:0::1111"
        self.assertEqual(pairing_ip(headers),"2606:4700:4700::1111")
        headers["CF-Connecting-IP"]="1.1.1.1"
        self.assertIsNone(pairing_ip(headers))
