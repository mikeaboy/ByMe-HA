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
        page = (Path(__file__).parent/"server/web/app.js").read_text()
        self.assertIn('password.minLength=8',page)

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
        self.assertIn("fetch('/v1/account'",script)
        self.assertIn("登入 ByMe",script)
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


class UnifiedAccountTests(unittest.TestCase):
    setUp=MemberTests.setUp
    add=MemberTests.add

    def start(self):
        self.server=make_server(self.root/"home",self.devices,{"group:room":"客廳"},tunnel_host="test.invalid",tunnel_port=0)
        self.server.directory.home=object()
        self.addCleanup(self.server.server_close)
        Thread(target=self.server.serve_forever,daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def http(self,route="/v1/account",data=None,token="",browser=False,cookie=""):
        headers={"Host":"test.invalid","X-Forwarded-Proto":"https","Content-Type":"application/json",
                 "X-ByMe-Client":"mobile" if browser else "desktop"}
        if browser:headers.update({"Origin":"https://test.invalid","X-ByMe-Session":"browser","Cookie":cookie})
        if token:headers["Authorization"]="Bearer "+token
        with closing(HTTPConnection(*self.server.server_address,timeout=6)) as c:
            c.request("POST" if data is not None else "GET",route,json.dumps(data) if data is not None else None,headers)
            response=c.getresponse()
            cookies="; ".join(x.split(";")[0] for x in response.headers.get_all("Set-Cookie",[]))
            return response.status,json.loads(response.read()),cookies

    def test_upgrade_and_cross_device(self):
        import sqlite3
        original=self.devices.redeem(self.devices.invite())["token"]
        sibling=self.devices.redeem(self.devices.invite())["token"]
        readonly=self.devices.redeem(self.devices.invite(readonly=True))["token"]
        self.start()
        with closing(sqlite3.connect(self.root/"home")) as db,db:
            db.execute("INSERT INTO messages(id,room,body) VALUES('old','group:room','old history')")
        code=self.m.manage("owner","Kai").split()[-1]
        login=dict(action="login",name="Kai",password=PW,ticket=code)
        self.assertEqual(self.http(data=login,token=readonly)[0],409)
        response=self.http(data=login,token=original)
        self.assertEqual(response[0],200)
        self.assertTrue(response[1]["reused"])
        self.assertTrue(self.devices.valid(original))
        self.assertTrue(self.devices.valid(sibling))
        self.assertTrue(self.devices.access(readonly)[0])
        self.assertEqual(self.http("/v1/directory",token=original)[1]["account"]["name"],"Kai")
        self.assertIsNone(self.http("/v1/directory",token=sibling)[1]["account"])
        with self.assertRaises(ValueError):self.devices.invite()
        with self.assertRaises(ValueError):self.m.manage("owner","NotKai")
        status,info,cookies=self.http(data=dict(login,ticket=""),browser=True)
        self.assertEqual(status,200)
        self.assertNotIn("token",info)
        self.assertIn("__Host-byme-device=",cookies)
        self.assertEqual(self.http("/v1/messages?after=0",browser=True,cookie=cookies)[1][0]["body"],"old history")
        self.assertEqual(self.http("/mobile/members",dict(action="read"),browser=True,cookie=cookies)[0],200)
        self.assertEqual(self.http(data=dict(login,ticket="",password="wrong-key"),token=original)[0],401)
        self.assertTrue(self.devices.valid(original))
        self.assertEqual(self.http("/v1/messages?after=0",token=original)[1][0]["body"],"old history")
        self.assertEqual(self.http("/v1/logout",{},browser=True,cookie=cookies)[0],200)
        self.assertEqual(self.http("/v1/rooms",browser=True,cookie=cookies)[0],401)
        self.assertTrue(self.devices.valid(original))

    def test_separation_and_reset(self):
        old=self.devices.redeem(self.devices.invite())["token"]
        self.start()
        old_member=self.add("owner","A")
        self.assertEqual(self.http("/v1/rooms",token=old_member)[0],401)
        for role in ("family","friend"):
            ticket=self.m.manage(role,role).split()[-1]
            auth=dict(action="login",name=role,password=PW,ticket=ticket)
            self.assertEqual(self.http(data=auth,token=old)[0],409)
            status,info,_=self.http(data=auth)
            self.assertEqual(status,200)
            self.assertFalse(info["home"])
            token=info["token"]
            self.assertEqual(self.http("/v1/directory",token=token)[0],401)
            self.assertEqual(self.http("/v1/messages?after=0",token=token)[0],401)
            self.assertEqual(self.http(data=dict(action="read"),token=token)[1]["name"],role)
            self.assertEqual(self.http(data=dict(action="send",message="test"),token=token)[0],200)
            status,_,cookies=self.http(data=dict(auth,ticket=""),browser=True)
            self.assertEqual(status,200)
            self.assertNotIn("__Host-byme-device",cookies)
            self.assertEqual(self.http("/mobile/members",dict(action="read"),browser=True,cookie=cookies)[0],200)
        owner=dict(action="login",name="A",password=PW)
        fresh=self.http(data=owner)[1]["token"]
        self.assertTrue(self.devices.valid(fresh))
        self.http(data=owner,token=old)
        self.m.manage("reset",self.m.roster()[0][0])
        self.assertFalse(self.devices.valid(fresh))
        self.assertTrue(self.devices.valid(old))
        self.assertIsNone(self.http("/v1/directory",token=old)[1]["account"])

    def test_restart_and_expiry(self):
        from server.accounts import identity
        old=self.devices.redeem(self.devices.invite())["token"]
        self.start()
        ticket=self.m.manage("owner","A").split()[-1]
        login=dict(action="login",name="A",password=PW,ticket=ticket)
        status,data,cookies=self.http(data=login,browser=True,cookie="__Host-byme-device="+old)
        self.assertEqual(status,200)
        self.assertTrue(data["reused"])
        self.assertNotIn("__Host-byme-device=",cookies)
        self.assertTrue(identity(Members(self.devices),old)["legacy"])
        login["ticket"]=""
        new=self.http(data=login)[1]["token"]
        device_store=Devices(self.root/"devices")
        self.assertEqual(identity(Members(device_store),new)["name"],"A")
        temporary=self.m.visit(self.m.login("A",PW),action="code")["code"]
        code_session=self.http(data=dict(action="redeem",code=temporary))[1]["token"]
        self.assertFalse(device_store.valid(code_session))
        self.assertEqual(self.http(data=dict(action="redeem",code=temporary))[0],401)
        with patch("time.time",return_value=9999999999):
            self.assertFalse(device_store.valid(new))
            self.assertTrue(device_store.valid(old))
            self.assertIsNone(identity(self.m,old))

    def test_signup_and_review(self):
        self.start()
        ticket=self.m.manage("owner","A").split()[-1]
        def call(action,token="",**kw):
            return self.http(data=dict(action=action,**kw),token=token)[:2]
        owner=call("login",name="A",password=PW,ticket=ticket)[1]["token"]
        self.assertFalse(call("policy")[1]["enabled"])
        self.assertEqual(call("apply",name="B")[0],403)
        self.assertEqual(call("invite",owner,role="owner")[0],400)
        link=call("invite",owner,role="friend")[1]["code"]
        guest=call("register",name="C",password=PW,ticket=link)[1]["token"]
        self.assertEqual(call("register",name="D",password=PW,ticket=link)[0],401)
        self.assertEqual(call("admin",guest)[0],403)
        self.assertEqual(self.http("/v1/rooms",token=guest)[0],401)
        self.assertNotIn("家庭客廳",call("chats",guest)[1]["rooms"].values())
        self.assertEqual(call("set_policy",owner,enabled="1")[0],200)
        self.assertEqual(call("apply",name="B")[0],200)
        target=call("admin",owner)[1]["requests"][0]["id"]
        activation=call("approve",owner,target=target,role="family")[1]["code"]
        family=call("login",name="B",password=PW,ticket=activation)[1]["token"]
        rooms=call("chats",family)[1]["rooms"]
        self.assertIn("家庭客廳",rooms.values())
        lounge=next(k for k,v in rooms.items() if v=="家庭客廳")
        self.assertNotEqual(call("send",guest,room=lounge[6:],message="hi")[0],200)
        person=call("chats",guest)[1]["identity"]
        self.assertEqual(call("disable",owner,target=person)[0],200)
        self.assertEqual(call("chats",guest)[0],401)
        link=call("invite",owner)[1]["code"]
        target=call("admin",owner)[1]["links"][0]["id"]
        call("cancel_invite",owner,target=target)
        self.assertEqual(call("register",name="D",password=PW,ticket=link)[0],401)

    def test_browser_invitation_isolation(self):
        self.start()
        ticket=self.m.manage("owner","A").split()[-1]
        def call(action,cookie="",**kw):
            return self.http(data=dict(action=action,**kw),browser=True,cookie=cookie)
        owner=call("login",name="A",password=PW,ticket=ticket)[2]
        link=call("invite",owner)[1]["code"]
        self.assertEqual(call("register",owner,name="B",password=PW,ticket=link)[0],409)
        self.assertEqual(call("register",name="",password=PW,ticket=link)[0],401)
        guest=call("register",name="B",password=PW,ticket=link)[2]
        me=call("chats",guest)[1]["identity"]
        self.assertEqual(call("send",guest,room=me,identity=me,message="私人\n筆記")[0],200)
        self.assertEqual(call("chats",guest)[1]["posts"][0]["body"],"私人\n筆記")
        self.assertEqual(call("chats",owner)[1]["posts"],[])
        mixed="; ".join([x for x in owner.split("; ") if x.startswith("__Host-byme-device=")]+[guest])
        self.assertEqual(call("chats",mixed)[0],401)
        self.assertEqual(call("admin",mixed)[0],401)
        new=call("reissue",owner,target=me)[1]["code"]
        self.assertEqual(call("chats",guest)[0],401)
        restored=call("login",name="B",password=PW,ticket=new)[2]
        self.assertEqual(call("chats",restored)[1]["posts"][0]["body"],"私人\n筆記")
        link=call("invite",owner)[1]["code"]
        with patch("time.time",return_value=9999999999):
            self.assertEqual(call("register",name="D",password=PW,ticket=link)[0],401)
