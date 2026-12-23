import json
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Thread
from http.client import HTTPConnection
from unittest.mock import patch
from server import agy,group_turns,make_server
from server.directory import Directory
from server.subscriptions import Subscriptions


class TestAgy(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.path=self.root/"db"
        self.db=sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript("""CREATE TABLE removed_rooms(room TEXT PRIMARY KEY);
            CREATE TABLE messages(seq INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT UNIQUE,room TEXT,body TEXT);""")
        self.d=Directory(self.path,{"group:room":"客廳"})
        with patch("threading.Thread.start"):
            self.links=Subscriptions(self.d,"test.invalid")
        self.key=self.card("A")
        self.other=self.card("B")

    def card(self,name):
        ticket=self.d.change(dict(op="invite"))["ticket"]
        return self.d.change(dict(op="admit",ticket=ticket,card=dict(ticket=ticket,name=name,icon="🌱")))["room"]

    def pair(self,key=None,groups=False):
        self.code=self.d.change(dict(op="agy_pair",room=key or self.key,groups=groups))["code"]
        return agy.exchange(self.path,self.code,dict(op="pair"))["token"]

    def post(self,token,op="claim",**kw):
        return agy.exchange(self.path,token,dict(op=op,**kw))

    def message(self,body,room=None):
        with self.db:
            seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",(str(time.time_ns()),room or self.key,body)).lastrowid
            if room=="group:room":
                group_turns.enqueue(self.db,room,seq,{self.key,self.other})
        return seq

    def test_isolation(self):
        self.message("before")
        a,b=self.pair(),self.pair(self.other)
        self.message("secret",self.other)
        self.message("hello")
        job=self.post(a)
        self.assertEqual(json.loads(job["text"]),[["屋主","hello"]])
        self.assertFalse(self.post(b,"reply",id=job["id"],text="spoof")["ok"])
        self.assertTrue(self.post(a,"reply",id=job["id"],text="yes")["ok"])
        self.assertFalse(self.post(a,"reply",id=job["id"],text="dup")["ok"])
        self.assertEqual(self.post(a),{})
        self.assertNotIn(a,json.dumps(self.d.snapshot()))
        self.assertEqual(self.d.snapshot()["presence"][self.key],"online")

    def test_single_claim(self):
        a=self.pair()
        self.message("test")
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(v) for v in pool.map(self.post,[a,a])),1)

    def test_expiry(self):
        a=self.pair()
        self.message("hi")
        job=self.post(a)
        with patch("time.time",return_value=time.time()+301):
            self.assertFalse(self.post(a,"reply",id=job["id"],text="late")["ok"])
            self.assertEqual(self.post(a),{})

    def test_private_only(self):
        self.pair()
        self.pair(self.other)
        self.message("group","group:room")
        self.assertEqual(group_turns.ready_jobs(self.db),[])

    def test_group(self):
        a=self.pair(groups=True)
        self.pair(self.other)
        self.db.execute("INSERT INTO group_limits VALUES('group:room',1)")
        self.message("group","group:room")
        jobs=group_turns.ready_jobs(self.db)
        self.assertEqual(len(jobs),1)
        group_turns.advance(self.links,jobs[0])
        job=self.post(a)
        self.assertEqual(job["kind"],"group")
        self.assertIn("group",job["text"])
        self.assertTrue(self.post(a,"reply",id=job["id"],text="reply")["ok"])
        self.assertEqual(self.db.execute("SELECT used FROM discussions").fetchone()[0],1)
        self.assertEqual(group_turns.ready_jobs(self.db),[])

    def test_revoke_and_pair(self):
        a=self.pair()
        self.assertRaises(PermissionError,self.post,self.code,"pair")
        self.assertRaises(ValueError,self.d.change,dict(op="setup_subscription",room=self.key))
        self.assertRaises(ValueError,self.d.change,dict(op="task_create",room=self.key))
        self.d.change(dict(op="agy_revoke",room=self.key))
        self.assertRaises(PermissionError,self.post,a)

    def test_unlink(self):
        a=self.pair()
        self.d.change(dict(op="unlink",room=self.key))
        self.assertRaises(PermissionError,self.post,a)

    def test_http(self):
        api=make_server(self.path,["x"*40],self.d.rooms,directory=self.d)
        self.addCleanup(api.server_close)
        Thread(target=api.serve_forever,daemon=True).start()
        self.addCleanup(api.shutdown)
        a=self.pair()
        self.message("test")
        for path,code in [("agy",200),("directory",401)]:
            with closing(HTTPConnection(*api.server_address,timeout=3)) as conn:
                conn.request("POST","/v1/"+path,'{"op":"claim"}',{"Authorization":"Bearer "+a,"Content-Type":"application/json"})
                res=conn.getresponse()
                self.assertEqual(res.status,code)
                if code==200:self.assertIn("test",json.loads(res.read())["text"])

    def test_group_followup_limit(self):
        a=self.pair(groups=True)
        b=self.pair(self.other,groups=True)
        self.db.execute("INSERT INTO group_limits VALUES('group:room',3)")
        self.message("hi","group:room")
        for actor in (a,b,a):
            for job in group_turns.ready_jobs(self.db):
                group_turns.advance(self.links,job)
            job=self.post(actor)
            self.assertTrue(self.post(actor,"reply",id=job["id"],text="hi")["ok"])
        self.assertEqual(self.db.execute("SELECT used FROM discussions").fetchone()[0],3)
        self.assertEqual(group_turns.ready_jobs(self.db),[])

    def test_session_stop(self):
        a=self.pair()
        self.post(a,"stop")
        self.assertRaises(PermissionError,self.post,a)

    def test_expired_pair(self):
        code=self.d.change(dict(op="agy_pair",room=self.key))["code"]
        with patch("time.time",return_value=time.time()+181):
            self.assertRaises(PermissionError,self.post,code,"pair")

    def test_group_kick(self):
        a=self.pair(groups=True)
        self.pair(self.other)
        key=self.d.change(dict(op="group",name="Circle",members=[self.key,self.other]))["room"]
        with self.db:
            seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES('test',?,'hello')",(key,)).lastrowid
            group_turns.enqueue(self.db,key,seq,{self.key})
        group_turns.advance(self.links,group_turns.ready_jobs(self.db)[0])
        job=self.post(a)
        self.d.change(dict(op="group_remove",room=key,member=self.key))
        self.assertFalse(self.post(a,"reply",id=job["id"],text="stale")["ok"])

    def test_ready_without_chat(self):
        directory=self.d
        key=self.key
        code=directory.change(dict(op="agy_pair",room=key))["code"]
        self.assertEqual(directory.snapshot()["live"][key]["label"],"等待配對")
        token=self.post(code,"pair")["token"]
        snapshot=directory.snapshot()
        self.assertEqual(snapshot["presence"][key],"online")
        self.assertEqual(snapshot["live"][key]["label"],"待命")
        self.post(token,"stop")
        self.assertEqual(directory.snapshot()["live"][key]["label"],"已停止")
