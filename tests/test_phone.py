import json
from unittest.mock import patch
import test_remote
from server.directory import Directory


class Phone(test_remote.TunnelTest):
    test_boundaries = test_pair_revoke = test_panel_matches_store_version = test_cleanup_review_and_single_use = None

    def request(self,path,body=None,status=200):
        return json.loads(self.call(self.api,"/v1/"+path,
            None if body is None else json.dumps(body,ensure_ascii=False).encode(),self.mobile,status))

    def op(self,action,status=200,**data):
        return self.request("directory",dict(op=action,**data),status)

    def pair_phone(self):
        self.mobile=self.headers(self.devices.invite())
        self.mobile["Origin"]="https://"+self.host
        token=self.request("pair",{})["token"]
        self.mobile["Authorization"]="Bearer "+token

    def test_mode_conflict(self):
        self.pair_phone()
        room="group:room"
        old=self.request("directory")["modes"][room]
        args=dict(room=room,previous="",rules="",previous_settings=old)
        self.op("group_rules",400,mode_settings=dict(old,late=1),**args)
        new=dict(old,mode="discussion",parallel=False)
        self.op("group_rules",mode_settings=new,**args)
        self.op("group_rules",400,mode_settings=old,**args)
        self.assertEqual(self.request("directory")["modes"][room],new)

    def test_shell_origin_and_revoke(self):
        headers={"Host":self.host,"X-Forwarded-Proto":"https"}
        for filename in ("","app.js","style.css","icon.svg","manifest.webmanifest"):
            self.assertTrue(self.call(self.api,"/mobile/"+filename,headers=headers))
        self.call(self.api,"/v1/directory",headers=headers,status=400)
        self.call(self.api,"/mobile/../recipient.der",headers=headers,status=404)
        self.pair_phone()
        original=self.mobile.copy()
        self.mobile["Origin"]="https://elsewhere.invalid"
        self.call(self.api,"/v1/directory",b'{"op":"invite"}',self.mobile,404)
        self.pair_phone()
        self.request("logout",{})
        self.request("directory",status=401)
        self.mobile=original
        self.assertEqual(self.request("directory")["pending"],[])

    def test_brand_icon_assets(self):
        from io import BytesIO
        from PIL import Image
        headers={"Host":self.host,"X-Forwarded-Proto":"https"}
        manifest=json.loads(self.call(self.api,"/mobile/manifest.webmanifest",headers=headers))
        self.assertEqual(manifest["description"],"Made by me, to stand by me.")
        self.assertEqual({item["sizes"] for item in manifest["icons"]},{"192x192","512x512"})
        from http.client import HTTPConnection
        for size in (180,192,512):
            conn=HTTPConnection("127.0.0.1",self.api,timeout=3)
            try:
                conn.request("GET",f"/mobile/icon-{size}.png",headers=headers)
                response=conn.getresponse()
                self.assertEqual(response.status,200)
                self.assertEqual(response.getheader("Content-Type"),"image/png")
                with Image.open(BytesIO(response.read())) as image:
                    self.assertEqual(image.size,(size,size))
                    self.assertEqual(image.format,"PNG")
                    self.assertEqual(image.mode,"RGBA")
                    self.assertEqual(image.getpixel((0,0))[3],0)
                    self.assertGreater(image.getchannel("A").getextrema()[1],240)
            finally:
                conn.close()

    def test_invite_cancel_admit_group_restart_unlink(self):
        self.pair_phone()
        ticket=self.op("invite")["ticket"]
        self.op("cancel",ticket=ticket)
        self.op("admit",400,ticket=ticket,card={"ticket":ticket})
        def admit(name):
            ticket=self.op("invite")["ticket"]
            card={"ticket":ticket,"name":name,"icon":"🎈"}
            self.op("admit",400,ticket=ticket,card={**card,"ticket":"wrong"})
            r=self.op("admit",ticket=ticket,card=card)
            self.op("admit",400,ticket=ticket,card=card)
            return r["room"]
        a,b=admit("來賓甲"),admit("來賓乙")
        for ids in ([],[a,a],[a,"group:room"],[b,"missing"]):
            self.op("group",400,name="錯誤",members=ids)
        solo=self.op("group",name="單人",members=[a])["room"]
        self.op("group_remove",400,room=solo,member=a)
        self.op("group_add",400,room="group:room",member=b)
        self.op("group_add",room=solo,member=b)
        self.op("group_add",400,room=solo,member=b)
        self.op("group_remove",room=solo,member=a)
        self.assertEqual(self.request("directory")["groups"][solo],[b])
        notices=[m for m in self.request("messages?after=0") if m["room"]==solo]
        self.assertEqual(len(notices),3)
        self.assertIn("移出",notices[-1]["body"])
        g=self.op("group",name="只選兩人",members=[a,b])["room"]
        rooms={"direct:a":"A","group:room":"Group"}
        restored=Directory(self.home/"messages.sqlite",rooms).snapshot()
        self.assertEqual(restored["groups"][g],[a,b])
        self.assertNotIn("direct:a",restored["groups"][g])
        self.op("unlink",400,room="direct:a")
        self.op("unlink",room=a)
        result=self.request("directory")
        self.assertNotIn(a,result["rooms"])
        self.assertIn(b,result["rooms"])
        self.assertEqual(result["groups"][g],[b])
        self.assertNotIn(a,Directory(self.home/"messages.sqlite",{}).snapshot()["rooms"])

    def test_rules_at_creation(self):
        self.pair_phone()
        params=dict(name="主題",members=["direct:a"])
        self.op("group_with_rules",400,**params,rules="x"*1001)
        k=self.op("group_with_rules",**params,rules="先聽\n再說")["room"]
        self.assertEqual(self.request("directory")["rules"][k],"先聽\n再說")
        self.op("group_rules",room=k,previous="先聽\n再說",rules="新規")
        self.assertEqual(self.request("directory")["rules"][k],"新規")

    def test_owner_rules(self):
        self.pair_phone()
        room="group:room"
        def save(previous,rules,status=200):
            self.op("group_rules",status,room=room,previous=previous,rules=rules)
        save("","一行\n二行")
        save("","stale",400)
        self.assertEqual(Directory(self.home/"messages.sqlite",self.rooms).snapshot()["rules"],{room:"一行\n二行"})
        save("一行\n二行","")
        self.assertFalse(self.request("directory")["rules"][room])
        save("","x"*1001,400)
        self.op("group_rules",400,room="direct:a",previous="",rules="no")

    def test_read_cursor_shared_and_monotonic(self):
        from uuid import uuid4
        self.pair_phone()
        def post(k):
            return self.request("messages",dict(room=k,id=str(uuid4()),body="test"))["seq"]
        k="direct:a"
        older=post(k)
        newest=post(k)
        other=post("group:room")
        self.op("mark_read",room=k,seq=newest)
        self.pair_phone()
        self.op("mark_read",room=k,seq=older)
        self.op("mark_read",400,room=k,seq=other)
        self.op("mark_read",400,room=k,seq=True)
        self.assertEqual(self.request("directory")["reads"],{k:newest})
        self.assertEqual(Directory(self.home/"messages.sqlite",self.rooms).snapshot()["reads"],{k:newest})
        self.assertGreater(post(k),self.request("directory")["reads"][k])

    def test_expired(self):
        self.pair_phone()
        with patch("server.directory.time.time",return_value=1):
            ticket=self.op("invite")["ticket"]
        self.op("admit",400,ticket=ticket,card={"ticket":ticket,"name":"過期","icon":"🐭"})


class BrowserPairing(test_remote.TunnelTest):
    test_boundaries = test_pair_revoke = test_panel_matches_store_version = test_cleanup_review_and_single_use = None

    def browser(self,path,auth=None,cookie=None,expected=200,origin=True,port=None):
        from http.client import HTTPConnection
        headers={"Host":self.host,"X-Forwarded-Proto":"https","Content-Type":"application/json",
                 "X-ByMe-Session":"browser"}
        if auth:headers["Authorization"]="Bearer "+auth
        if cookie:headers["Cookie"]=cookie
        if origin:headers["Origin"]="https://"+self.host
        conn=HTTPConnection("127.0.0.1",port or self.api,timeout=3)
        try:
            post=path not in ("rooms","directory")
            conn.request("POST" if post else "GET","/v1/"+path,"{}" if post else None,headers)
            response=conn.getresponse()
            data=json.loads(response.read())
            self.assertEqual(response.status,expected)
            self.assertNotIn("token",data)
            return response.getheader("Set-Cookie","")
        finally:conn.close()

    def test_persistence_restart_and_logout(self):
        from server import Devices,make_server
        self.browser("session",expected=401)
        result=self.browser("pair",auth=self.devices.invite())
        for attr in ["__Host-byme-device=","Path=/","HttpOnly","Secure","SameSite=Strict","Max-Age=15552000"]:
            self.assertIn(attr,result)
        cookie=result.split(";")[0]
        self.browser("directory",cookie=cookie,origin=False)
        reopened=Devices(self.home/"devices.sqlite")
        port=self.serve(make_server(self.home/"messages.sqlite",reopened,self.rooms,
                                    tunnel_host=self.host,tunnel_port=0))
        self.assertEqual(self.browser("session",cookie=cookie,port=port),result)
        self.browser("logout",cookie=cookie,origin=False,expected=403)
        self.assertIn("Max-Age=0",self.browser("logout",cookie=cookie))
        self.browser("session",cookie=cookie,port=port,expected=401)

    def test_migrate_and_remote_revoke(self):
        device=self.devices.redeem(self.devices.invite())
        cookie=self.browser("session",auth=device["token"]).split(";")[0]
        self.assertEqual(self.devices.ids(),[device["device"]])
        self.browser("rooms",cookie=cookie)
        self.call(self.api,"/v1/rooms",headers={"Host":self.host,"X-Forwarded-Proto":"https","Cookie":cookie},status=400)
        self.devices.revoke(device["device"])
        self.browser("directory",cookie=cookie,expected=401)
        self.browser("session",auth=device["token"],expected=401)

