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
        for ids in ([a],[a,a],[a,"group:room"],[b,"missing"]):
            self.op("group",400,name="錯誤",members=ids)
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

    def test_expired(self):
        self.pair_phone()
        with patch("server.directory.time.time",return_value=1):
            ticket=self.op("invite")["ticket"]
        self.op("admit",400,ticket=ticket,card={"ticket":ticket,"name":"過期","icon":"🐭"})
