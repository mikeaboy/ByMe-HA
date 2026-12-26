import json
import tempfile
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch

from server import Devices, make_server
from server.members import Members

PW = "test-password-only"


class MemberTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.devices = Devices(self.root/"devices")
        self.m = Members(self.devices)

    def add(self, role, name):
        code = self.m.manage(role,name).split()[-1]
        token = self.m.login(name,PW,code)
        self.assertTrue(token)
        return token

    def test_password_bounds(self):
        code = self.m.manage("owner","A").split()[-1]
        self.assertIsNone(self.m.login("A","a"*7,code))
        self.assertIsNone(self.m.login("A","a"*129,code))
        self.assertTrue(self.m.login("A","a"*8,code))
        self.assertTrue(self.m.login("A","a"*8))
        self.add("family","B")
        bid = next(row[0] for row in self.m.roster() if row[1]=="B")
        code = self.m.manage("reset",bid).split()[-1]
        self.assertIsNone(self.m.login("B","b"*7,code))
        self.assertTrue(self.m.login("B","b"*8,code))
        self.assertTrue(self.m.login("B","b"*8))
        self.assertTrue(self.m.login("B","b"*128,self.m.manage("reset",bid).split()[-1]))
        page = (Path(__file__).parent/"server/web/members.html").read_text()
        self.assertIn('minlength="8" maxlength="128"',page)

    def test_bootstrap_and_device_separation(self):
        old = self.devices.redeem(self.devices.invite())["token"]
        with self.assertRaises(ValueError):
            self.m.manage("friend","B")
        code = self.m.manage("owner","A").split()[-1]
        self.assertIsNone(self.devices.redeem(code))
        self.assertIsNone(self.m.login("A","short",code))
        user = self.m.login("A",PW,code)
        self.assertIsNone(self.m.login("A",PW,code))
        self.assertFalse(self.devices.valid(user))
        self.assertTrue(self.devices.valid(old))
        self.assertIsNone(self.m.visit(old))
        self.assertEqual(Members(self.devices).visit(user)["name"],"A")
        with self.assertRaises(ValueError):
            self.m.manage("owner","B")
        with self.assertRaises(ValueError):
            self.m.manage("stop",self.m.roster()[0][0])

    def test_visibility_and_history(self):
        a=self.add("owner","A")
        lounge=list(self.m.visit(a)["rooms"])[1]
        self.m.visit(a,lounge,"before","send")
        b=self.add("family","B")
        self.assertEqual(self.m.visit(b,lounge)["posts"],[])
        self.m.visit(a,lounge,"after","send")
        self.assertEqual(self.m.visit(b,lounge)["posts"][0][2],"after")
        c=self.add("friend","C")
        aid,bid,cid=[x[0] for x in self.m.roster()]
        self.assertEqual(set(self.m.visit(c)["rooms"]),{aid,cid})
        for forbidden in (lounge,bid,"group:room","direct:codex"):
            with self.assertRaises(ValueError):
                self.m.visit(c,forbidden,"no","send")
        self.m.visit(c,aid,"private","send")
        self.assertEqual(self.m.visit(a,cid)["posts"][0][2],"private")
        self.assertEqual(self.m.visit(b,aid)["posts"],[])
        self.assertIsNone(self.m.visit(c,aid,"bad","send",bid))
        self.m.manage("tofamily",cid)
        self.assertIsNone(self.m.visit(c))
        self.assertEqual(self.m.visit(self.m.login("C",PW),lounge)["posts"],[])

    def test_revocation(self):
        self.add("owner","A")
        b=self.add("family","B")
        other=self.m.login("B",PW)
        self.m.visit(b,action="logout")
        self.assertIsNone(self.m.visit(b))
        self.assertTrue(self.m.visit(other))
        bid=self.m.roster()[1][0]
        self.m.manage("stop",bid)
        self.assertIsNone(self.m.visit(other))
        self.assertIsNone(self.m.login("B",PW))
        self.m.manage("resume",bid)
        code=self.m.manage("reset",bid).split()[-1]
        self.assertIsNone(self.m.login("B",PW))
        self.assertTrue(self.m.login("B",PW+"2",code))

    def test_expiry(self):
        with patch("server.members.time.time", return_value=1):
            code=self.m.manage("owner","A").split()[-1]
        self.assertIsNone(self.m.login("A",PW,code))

    def test_http(self):
        server=make_server(self.root/"messages",self.devices,{},tunnel_host="test.invalid",tunnel_port=0)
        server.directory.home=object()
        self.addCleanup(server.server_close)
        Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.shutdown)
        def request(body=None,cookie="",origin="https://test.invalid",route="/mobile/members"):
            with closing(HTTPConnection("127.0.0.1",server.server_port,timeout=5)) as conn:
                conn.request("GET" if body is None else "POST",route,json.dumps(body) if body else None,
                    {"Host":"test.invalid","X-Forwarded-Proto":"https","Origin":origin,
                     "Cookie":cookie,"Content-Type":"application/json","X-ByMe-Session":"browser"})
                res=conn.getresponse()
                return res.status,res.getheader("Set-Cookie"),res.read()
        self.assertIn(b"ByMe",request()[2])
        script=request(route="/mobile/app.js")[2].decode()
        self.assertIn("memberLink.href='/mobile/members'",script)
        self.assertIn("啟用成員帳號",script)
        code=self.m.manage("owner","A").split()[-1]
        self.assertIsNone(self.devices.redeem(code))
        payload=dict(action="login",name="A",password=PW,ticket=code)
        self.assertNotEqual(request(payload,origin="https://else.invalid")[0],200)
        self.assertEqual(request(payload,"__Host-byme-device=abc")[0],409)
        status,cookie,_=request(payload)
        self.assertEqual(status,200)
        self.assertIn("Secure; HttpOnly; SameSite=Strict",cookie)
        cookie=cookie.split(";")[0]
        self.assertEqual(request(None,cookie,route="/v1/rooms")[0],401)
        self.assertEqual(request(dict(action="send",message="note"),cookie)[0],200)
        self.assertIn(b"note",request(dict(action="read"),cookie)[2])
        self.assertEqual(request(dict(action="logoutAll"),cookie)[0],200)
        self.assertEqual(request(dict(action="read"),cookie)[0],401)

    def test_ingress_owner_only(self):
        from urllib.parse import urlencode
        from server import ingress
        import re
        home = SimpleNamespace(credentials=SimpleNamespace(owner="admin"))
        directory=SimpleNamespace(home=home,snapshot=lambda:dict(cards={}))
        sync=SimpleNamespace(directory=directory,server_port=1)
        rpc=SimpleNamespace(server_port=1,bindings={})
        with patch.object(ingress,"SUPERVISOR","127.0.0.1"),patch.object(ingress,"healthy",return_value=True):
            panel=ingress.panel(rpc,sync,("127.0.0.1",0),devices=self.devices,host="test.invalid")
            self.addCleanup(panel.server_close)
            Thread(target=panel.serve_forever,daemon=True).start()
            self.addCleanup(panel.shutdown)
            def request(who,fields=None):
                with closing(HTTPConnection(*panel.server_address,timeout=5)) as c:
                    c.request("POST" if fields else "GET","/",urlencode(fields) if fields else None,
                              {"X-Remote-User-Id":who,"Content-Type":"application/x-www-form-urlencoded"})
                    r=c.getresponse()
                    return r.status,r.read().decode()
            status,html=request("admin")
            self.assertEqual(status,200)
            self.assertIn("成員帳號與邀請",html)
            csrf=re.search('name="csrf" value="([^"]+)"',html)[1]
            fields=dict(action="member-new",name="屋主甲",role="owner",csrf=csrf)
            self.assertEqual(request("other",fields)[0],403)
            self.assertEqual(request("admin",dict(fields,csrf="bad"))[0],403)
            status,html=request("admin",fields)
            code=re.search(r'私下交付） ([A-Za-z0-9_-]{43})',html)[1]
            self.assertTrue(self.m.login("屋主甲",PW,code))
            self.assertIn('value="friend"',request("admin")[1])

    def test_one_time_login(self):
        owner = self.add('owner','A')
        code = self.m.visit(owner,action='code')['code']
        self.assertIsNone(self.devices.redeem(code))
        session = self.m.redeem(code)
        self.assertIsNone(self.m.redeem(code))
        self.assertEqual(self.m.visit(owner), self.m.visit(session))
        pending = self.m.visit(session,action='code')['code']
        self.m.visit(owner,action='logoutAll')
        self.assertIsNone(self.m.redeem(pending))
        self.assertIsNone(self.m.visit(session))
