"""Local SQLite and MCP integration without external connections or personal data."""
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from server import mcp
from server.directory import Directory
from server.subscriptions import Subscriptions
from server.bridge import Relay


class ResidentCenter(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Path(tmp.name)/"ha.sqlite"
        with closing(sqlite3.connect(self.store)) as db:
            db.executescript("""CREATE TABLE removed_rooms(room TEXT PRIMARY KEY);
                CREATE TABLE messages(seq INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT UNIQUE,room TEXT,body TEXT);""")
        self.directory=Directory(self.store,{})
        ticket=self.directory.change(dict(op="invite"))["ticket"]
        self.room=self.directory.change(dict(op="admit",ticket=ticket,card=dict(ticket=ticket,name="Test",icon="🌱")))["room"]
        self.events=[]
        def transport(url,body,headers):
            self.events.append(json.loads(body))
            return self.status,b""
        self.status=202
        with patch("threading.Thread.start"):
            self.links=Subscriptions(self.directory,"byme.invalid",transport)
            self.action("setup_subscription")
        self.link=self.links.links[self.room]
        self.addCleanup(self.link.guard.close)
        self.probe=mcp.Probe(self.link.path,transport,self.link.archive)
        self.addCleanup(self.probe.db.close)
        self.probe.store=self.store
        self.probe.room=self.room
        self.link.guard.grant={"end":time.time()+3600}
        self.probe.db.execute("INSERT INTO subs VALUES(?,?,?,?)",("https://chatgpt.com/example","abc",b"key",time.time()+3600))
        with closing(sqlite3.connect(self.store)) as db,db:
            db.execute("UPDATE private_links SET floor=0")
        self.relay=Relay(self.store,self.link.path,self.room,transport,self.link.archive)

    def action(self,op="resident_check",**extra):
        return self.directory.change(dict(op=op,room=self.room,**extra))

    def call(self,name,**args):
        return self.probe.rpc("tools/call",dict(name=name,arguments=args))

    def start(self):
        self.action("resident_test")
        self.relay.tick()
        return self.events[0]["eventId"]

    def test_roundtrip(self):
        mid=self.start()
        self.assertIn("等待讀取",self.action()["test"])
        self.call("read_message",id=mid)
        self.assertIn("已讀取",self.action()["test"])
        self.call("send_message",reply_to=mid,text="收到")
        self.relay.tick()
        report=self.action()
        self.assertEqual(report["test"],"雙向通訊成功")
        self.assertEqual(report["capabilities"]["私聊回覆"],"已驗證")
        self.assertEqual(report["capabilities"]["背景喚醒"],"未知")
        self.assertNotIn(mid,json.dumps(report))
        self.assertNotIn("chatgpt.com",json.dumps(report))
        self.assertEqual(len(self.events),1)

    def test_unrelated_reply(self):
        self.start()
        mcp.send(self.link.path,"hi",self.link.transport,archive=self.link.archive)
        mid=self.events[-1]["eventId"]
        self.call("read_message",id=mid)
        self.call("send_message",reply_to=mid,text="ok")
        self.assertIn("等待讀取",self.action()["test"])

    def test_single_send_failure(self):
        self.status=503
        self.start()
        self.relay.tick()
        self.assertEqual(len(self.events),1)
        self.assertIn("未確認送達",self.action()["test"])
        self.assertRaises(ValueError,self.action,"resident_test")

    def test_manual_reminder(self):
        self.start()
        self.assertNotIn("reminder",self.action())
        with patch("time.time",return_value=time.time()+20):
            ref=self.action()["reminder"]
            self.assertRaises(ValueError,self.action,"resident_remind",event="invalid")
            self.action("resident_remind",event=ref)
            self.assertEqual(self.events[0],self.events[1])
            self.assertRaises(ValueError,self.action,"resident_remind",event=ref)
            self.assertEqual(len(self.events),2)

    def test_read_blocks_stale_button(self):
        mid=self.start()
        with patch("time.time",return_value=time.time()+20):
            ref=self.action()["reminder"]
            self.call("read_message",id=mid)
            self.assertRaises(ValueError,self.action,"resident_remind",event=ref)

    def test_expired(self):
        self.action("resident_test")
        with patch("time.time",return_value=time.time()+301):
            self.assertIn("逾時",self.action()["test"])
            self.assertNotIn("reminder",self.action())

    def test_offline(self):
        self.link.guard.grant.clear()
        self.assertFalse(self.action()["online"])
        self.assertRaises(ValueError,self.start)
        self.assertRaises(ValueError,self.directory.change,dict(op="resident_check",room="group:room"))

    def test_file_evidence(self):
        mid=self.start()
        self.call("read_message",id=mid)
        self.call("send_file",reply_to=mid,filename="hello.txt",encoding="utf8",data="hello")
        self.assertEqual(self.action()["capabilities"]["傳送檔案"],"已驗證")
        self.assertEqual(self.action()["capabilities"]["傳送圖片"],"未知")

    def test_capability_evidence(self):
        note=dict(capability="背景喚醒",status="已驗證（屋主實測）")
        self.assertRaises(ValueError,self.action,"resident_note",**note)
        mid=self.start()
        self.call("read_message",id=mid)
        self.call("send_message",reply_to=mid,text="ok")
        self.action("resident_note",tested=self.action()["tested"],**note)
        self.assertEqual(self.action()["capabilities"]["背景喚醒"],note["status"])
        self.action("resident_note",capability="私聊回覆",status="確認不支援")
        self.assertEqual(self.action()["capabilities"]["私聊回覆"],"已驗證")
        self.assertRaises(ValueError,self.action,"resident_note",capability="群聊回覆",status="已驗證")

    def test_replaced_subscription(self):
        self.start()
        with patch("time.time",return_value=time.time()+20):
            ref=self.action()["reminder"]
            self.probe.log("verified","new")
            self.assertRaises(ValueError,self.action,"resident_remind",event=ref)

    def test_concurrent_reminder(self):
        from concurrent.futures import ThreadPoolExecutor
        self.start()
        with patch("time.time",return_value=time.time()+20):
            ref=self.action()["reminder"]
            with ThreadPoolExecutor(max_workers=2) as pool:
                jobs=[pool.submit(self.action,"resident_remind",event=ref) for _ in range(2)]
                self.assertEqual(sum(job.exception() is None for job in jobs),1)
            self.assertEqual(len(self.events),2)
        self.call("read_message",id=self.events[0]["eventId"])
        self.call("send_message",reply_to=self.events[0]["eventId"],text="ok")
        self.assertFalse(self.action()["can_witness"])

    def test_device_permissions(self):
        from server import make_server, Devices
        from threading import Thread
        from http.client import HTTPConnection
        devices=Devices(self.store.parent/"devices.sqlite")
        server=make_server(self.store,devices,self.directory.rooms,directory=self.directory)
        self.addCleanup(server.server_close)
        thread=Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        for readonly in (True,False):
            auth=devices.redeem(devices.invite(readonly=readonly))["token"]
            for op in (("resident_test","resident_note","resident_remind","resident_check","reviews") if readonly else ("resident_check",)):
                with closing(HTTPConnection(*server.server_address,timeout=3)) as http:
                    http.request("POST","/v1/directory",json.dumps(dict(op=op,room=self.room)),{"Authorization":"Bearer "+auth})
                    response=http.getresponse()
                    self.assertEqual(response.status,403 if readonly else 200)
                    if not readonly:self.assertTrue(json.loads(response.read())["online"])

    def test_reviews_include_only_actionable_visible_items(self):
        k=self.directory.change(dict(op="group",name="Review",members=[self.room]))["room"]
        project=dict(goal="Check",term="v1",host=self.room,deputy="",phase="正式",history=[],
                     wait=dict(reason="Question",until="owner"),tasks=[
                         dict(id=1,who=self.room,title="Sample",state="待驗收",result="Ready"),
                         dict(id=2,who=self.room,title="Old",state="已完成")])
        with closing(sqlite3.connect(self.store)) as db,db:
            db.execute("INSERT INTO chairs VALUES(?,?)",(k,json.dumps(project)))
            for key,room,state in [("1",self.room,"waiting"),("2",self.room,"working"),("3","direct:removed","waiting")]:
                db.execute("INSERT INTO assignments VALUES(?,?,?,?,?,?,?)",(key,room,"Task","e"+key,state,"Confirm",1))
        result=self.directory.change(dict(op="reviews"))
        self.assertEqual(self.directory.snapshot()["review_count"],3)
        self.assertEqual([t["id"] for t in result["tasks"]],["1"])
        self.assertEqual(result["projects"][k]["until"],"屋主發言")
        self.assertEqual([t["id"] for t in result["projects"][k]["tasks"]],[1])
        self.assertNotIn("direct:removed",result["rooms"])
        self.directory.change(dict(op="task_cancel",room=self.room,id="1",event="e1"))
        self.assertFalse(self.directory.change(dict(op="reviews"))["tasks"])
        self.assertEqual(self.directory.snapshot()["review_count"],2)
