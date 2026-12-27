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

    def test_resident_chooses_quote(self):
        self.start_round(6,False)
        private=self.message("secret","direct:unrelated")
        self.answer(self.other,f"[[QUOTE:{private}]] 沒有引用")
        self.assertFalse(self.db.execute("SELECT 1 FROM chat_replies").fetchone())
        self.answer(self.key,f"[[QUOTE:{self.round_id}]] 原文回覆")
        row=self.db.execute("SELECT parent,body FROM chat_replies JOIN messages USING(seq)").fetchone()
        self.assertEqual(row,(self.round_id,"A：原文回覆"))
        from server import chat_content
        with self.db:
            chat_content.save_direct_quote(self.db,self.key,private+20,private,0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM chat_replies").fetchone()[0],1)

    def test_private_quote(self):
        a=self.pair()
        first=self.message("old")
        self.post(a,"reply",id=self.post(a)["id"],text="好")
        self.message("請引用")
        job=self.post(a)
        self.assertIn("QUOTE",job["text"])
        self.post(a,"reply",id=job["id"],text=f"[[QUOTE:{first}]] 回覆")
        self.assertEqual(self.db.execute("SELECT parent,body FROM chat_replies JOIN messages USING(seq)").fetchone(),(first,"回覆"))

    def test_reply_api(self):
        import uuid
        token=self.pair(groups=True)
        self.pair(self.other,groups=True)
        parent=self.message("first","group:room")
        private=self.message("secret",self.other)
        api=make_server(self.path,["x"*40],self.d.rooms,directory=self.d)
        self.addCleanup(api.server_close)
        Thread(target=api.serve_forever,daemon=True).start()
        self.addCleanup(api.shutdown)
        headers={"Authorization":"Bearer "+"x"*40,"X-ByMe-Group":"turns"}
        mid=str(uuid.uuid4())
        def send(target):
            with closing(HTTPConnection(*api.server_address,timeout=3)) as conn:
                conn.request("POST","/v1/messages",json.dumps(dict(room="group:room",id=mid,body="next",reply_seq=target)),headers)
                res=conn.getresponse()
                return res.status,json.loads(res.read())
        self.assertEqual(send(private)[0],409)
        self.assertEqual(send(True)[0],400)
        status,row=send(parent)
        self.assertEqual(status,200)
        self.assertEqual(row["reply_seq"],parent)
        self.assertEqual(send(parent)[1],row)
        self.assertEqual(send(row["seq"])[0],409)
        with closing(HTTPConnection(*api.server_address,timeout=3)) as conn:
            conn.request("GET","/v1/messages?after=0",headers=headers)
            self.assertEqual(json.loads(conn.getresponse().read())[-1]["reply_seq"],parent)
        for job in group_turns.ready_jobs(self.db):
            if job[1]==row["seq"]:group_turns.advance(self.links,job)
        text=self.post(token)["text"]
        self.assertIn('"excerpt": "first"',text)
        self.assertNotIn("secret",text)
        from server import chat_content
        self.assertIsNone(chat_content.quote_for(self.db,"group:room",row["seq"],parent))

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
        self.assertIn("member_status",job["text"])
        self.assertIn("線上",job["text"])
        self.assertTrue(self.post(a,"reply",id=job["id"],text="reply")["ok"])
        api=make_server(self.path,["x"*40],self.d.rooms,directory=self.d)
        self.addCleanup(api.server_close)
        Thread(target=api.serve_forever,daemon=True).start()
        self.addCleanup(api.shutdown)
        with closing(HTTPConnection(*api.server_address,timeout=3)) as conn:
            conn.request("GET","/v1/messages?after=0",headers={"Authorization":"Bearer "+"x"*40})
            rows=json.loads(conn.getresponse().read())
            self.assertEqual(rows[-1]["speaker"],"A")
            self.assertEqual(rows[-1]["body"],"A：reply")
            self.assertNotIn("speaker",rows[-2])
            conn.request("GET","/v1/messages?after=0",headers={"Authorization":"Bearer "+"x"*40,"X-ByMe-Client":"desktop"})
            self.assertTrue(all(r["at"]>0 for r in json.loads(conn.getresponse().read())))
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

    def test_round_snapshot(self):
        a=self.pair(groups=True)
        b=self.pair(self.other,groups=True)
        self.db.execute("INSERT INTO group_limits VALUES('group:room',3)")
        self.message("hi","group:room")
        def live():
            return self.d.snapshot()["live"]["group:room"]
        for actor in (a,b,a):
            for job in group_turns.ready_jobs(self.db):
                group_turns.advance(self.links,job)
            self.assertIn("等待讀取",str(live()))
            task=self.post(actor)
            self.assertIn("處理中",str(live()))
            self.assertTrue(self.post(actor,"reply",id=task["id"],text="hi")["ok"])
        self.assertEqual(live()["round_counts"],{"A":2,"B":1})
        self.message("next","group:room")
        self.assertEqual(live()["round_counts"],{})

    def test_old_reply_excluded_from_round(self):
        a=self.pair(groups=True)
        self.message("first","group:room")
        for job in group_turns.ready_jobs(self.db):group_turns.advance(self.links,job)
        old=self.post(a)
        self.message("second","group:room")
        self.assertTrue(self.post(a,"reply",id=old["id"],text="late")["ok"])
        self.assertEqual(self.d.snapshot()["live"]["group:room"]["round_counts"],{})

    def test_delete_custom_group(self):
        a=self.pair(groups=True)
        key=self.d.change(dict(op="group",name="Circle",members=[self.key],rules="hello",limit=3))["room"]
        for bad in ("group:room",self.key,None):
            with self.assertRaises(ValueError):
                self.d.change(dict(op="group_delete",room=bad))
        self.message("private")
        task=self.post(a)
        self.post(a,"reply",id=task["id"],text="yes")
        with self.db:
            seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES('test',?,'hello')",(key,)).lastrowid
            group_turns.enqueue(self.db,key,seq,{self.key})
        group_turns.advance(self.links,group_turns.ready_jobs(self.db)[0])
        job=self.post(a)
        self.d.change(dict(op="group_delete",room=key))
        self.assertNotIn(key,self.d.snapshot()["rooms"])
        self.assertFalse(self.post(a,"reply",id=job["id"],text="late")["ok"])
        for table in ("circles","group_turns","group_rules","group_limits","messages","discussions"):
            self.assertFalse(self.db.execute("SELECT 1 FROM "+table+" WHERE room=?",(key,)).fetchone())
        self.assertIn(self.key,self.d.snapshot()["cards"])
        self.assertTrue(self.db.execute("SELECT 1 FROM messages WHERE room=?",(self.key,)).fetchone())

    def test_codex_group_phase(self):
        a=self.pair(groups=True)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO agy_desktops(room,owner,provider) VALUES(?,'test','codex')",(self.key,))
        self.message("hi","group:room")
        for job in group_turns.ready_jobs(self.db):group_turns.advance(self.links,job)
        task=self.post(a)
        self.post(a,"beat",id=task["id"],phase="generating")
        live=self.d.snapshot()["live"]["group:room"]
        self.assertIn("正在生成回覆",str(live))
        self.post(a,"fail",id=task["id"],reason="quota")
        live=self.d.snapshot()["live"]["group:room"]
        self.assertIn("額度不足",str(live))
        self.assertEqual(live["round_counts"],{})

    def reconnect(self):
        with self.db:
            group_turns.reconnect(self.db,self.links.presence())
        for job in group_turns.ready_jobs(self.db):
            group_turns.advance(self.links,job)

    def test_return_to_quiet_round(self):
        a,b=self.pair(groups=True),self.pair(self.other,groups=True)
        with self.db:
            self.db.execute("UPDATE agy SET seen=0 WHERE room=?",(self.other,))
            seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES('hi','group:room','question')").lastrowid
            group_turns.enqueue(self.db,"group:room",seq,{self.key})
        self.reconnect()
        first=self.post(a)
        self.post(a,"reply",id=first["id"],text="latest")
        self.assertFalse(group_turns.ready_jobs(self.db))
        self.post(b,"beat")
        self.reconnect()
        self.reconnect()
        job=self.post(b)
        self.assertIn("重新加入討論",str(self.d.snapshot()["live"]["group:room"]))
        self.assertIn("latest",job["text"])
        self.assertIn("重新上線",job["text"])
        self.assertEqual(self.db.execute("SELECT cap,used FROM discussions").fetchone(),(5,1))
        self.assertTrue(self.post(b,"reply",id=job["id"],text="back")["ok"])
        self.assertEqual(self.db.execute("SELECT cap,used FROM discussions").fetchone(),(5,2))
        with self.db:self.db.execute("UPDATE agy SET seen=0 WHERE room=?",(self.other,))
        self.reconnect()
        self.post(b,"beat")
        self.reconnect()
        self.assertEqual(self.post(b),{})

    def test_desktop_resume_current_round_only(self):
        def connect(op):
            with self.db:
                code=agy.manage(self.db,self.key,op,owner="same-device")["code"]
            return self.post(code,"pair")["token"]
        a=connect("agy_bind")
        self.message("old question","group:room")
        self.post(a,"stop")
        self.message("private-secret")
        with self.db:
            self.db.execute("INSERT INTO group_limits VALUES('group:room',4)")
            seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES('hi','group:room','latest question')").lastrowid
            group_turns.enqueue(self.db,"group:room",seq,set())
        a=connect("agy_resume")
        self.reconnect()
        job=self.post(a)
        self.assertIn("latest question",job["text"])
        self.assertNotIn("old question",job["text"])
        self.assertNotIn("private-secret",job["text"])
        self.assertTrue(self.post(a,"reply",id=job["id"],text="ready")["ok"])
        a=connect("agy_resume")
        self.reconnect()
        self.assertEqual(self.post(a),{})

    def test_no_return_after_removal_or_pause(self):
        a=self.pair(groups=True)
        b=self.pair(self.other,groups=True)
        key=self.d.change(dict(op="group",name="Test",members=[self.key,self.other]))["room"]
        with self.db:
            for room in (key,"group:room"):
                seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,'test')",(room,room)).lastrowid
                group_turns.enqueue(self.db,room,seq,{self.other})
        self.d.change(dict(op="group_remove",room=key,member=self.key))
        self.d.change(dict(op="group_add",room=key,member=self.key))
        self.d.change(dict(op="group_limit",room="group:room",limit=0))
        self.reconnect()
        self.assertEqual(self.post(a),{})

    def test_mcp_rejoin_dispatch_once(self):
        from server import mcp
        from dataclasses import replace
        events=[]
        def transport(url,body,headers):
            events.append(json.loads(body)["data"]["id"])
            return 202,b""
        with patch("threading.Thread.start"):
            self.d.change(dict(op="setup_subscription",room=self.key))
        link=self.links.links[self.key]
        self.addCleanup(link.guard.close)
        self.links.links[self.key]=replace(link,transport=transport)
        link.guard.grant={"end":time.time()+3600}
        probe=mcp.Probe(link.path,transport,link.archive)
        self.addCleanup(probe.db.close)
        with self.db:
            self.db.execute("UPDATE private_links SET floor=0 WHERE room=?",(self.key,))
            self.db.execute("INSERT INTO group_limits VALUES('group:room',3)")
            seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES('m','group:room','hello')").lastrowid
            group_turns.enqueue(self.db,"group:room",seq,set())
        self.reconnect()
        self.assertFalse(events)
        with probe.db:
            probe.db.execute("INSERT INTO subs VALUES(?,?,?,?)",("https://example.openai.com/test","abc",b"x"*32,time.time()+3600))
        self.reconnect()
        self.reconnect()
        self.assertEqual(len(events),1)
        self.assertIn("hello",group_turns.refresh(self.path,self.key,events[0]))
        probe.store,probe.room,probe.guard=self.path,self.key,link.guard
        read=probe.rpc("tools/call",dict(name="read_message",arguments=dict(id=events[0])))
        self.assertFalse(read.get("isError"))
        start=probe.rpc("tools/call",dict(name="group_work",arguments=dict(id=events[0],state="working",member="")))
        self.assertFalse(start.get("isError"))
        reply=probe.rpc("tools/call",dict(name="send_message",arguments=dict(reply_to=events[0],text="back")))
        history=probe.rpc("tools/call",dict(name="read_group_history",arguments=dict(id=events[0])))
        self.assertIn("back",history["content"][0]["text"])
        again=probe.rpc("tools/call",dict(name="read_message",arguments=dict(id=events[0])))
        self.assertFalse(json.loads(again["content"][0]["text"])["reply_allowed"])
        self.assertFalse(reply.get("isError"))
        self.assertEqual(self.db.execute("SELECT used FROM discussions").fetchone()[0],1)

    def test_return_after_server_restart_newest_only(self):
        self.pair(groups=True)
        b=self.pair(self.other,groups=True)
        with self.db:
            for name in ("one","two"):
                seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES(?,'group:room',?)",(name,name+"-topic")).lastrowid
                group_turns.enqueue(self.db,"group:room",seq,{self.key})
        with closing(sqlite3.connect(self.path)) as reopened,reopened:
            group_turns.install(reopened)
            group_turns.reconnect(reopened,self.links.presence())
        self.reconnect()
        job=self.post(b)
        self.assertIn("two-topic",job["text"])
        self.assertNotIn("one-topic",job["text"])
        self.assertEqual(self.post(b),{})

    def test_reconnect_does_not_extend_limit(self):
        a=self.pair(groups=True)
        b=self.pair(self.other,groups=True)
        with self.db:
            self.db.execute("INSERT INTO group_limits VALUES('group:room',1)")
            seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES('q','group:room','test')").lastrowid
            group_turns.enqueue(self.db,"group:room",seq,{self.key})
        group_turns.advance(self.links,group_turns.ready_jobs(self.db)[0])
        job=self.post(a)
        self.post(a,"reply",id=job["id"],text="last")
        self.reconnect()
        self.assertEqual(self.post(b),{})
        self.assertEqual(self.db.execute("SELECT used,cap FROM discussions").fetchone(),(1,1))

    def test_rebind_does_not_inherit_group_context(self):
        self.pair(groups=True)
        self.pair(self.other,groups=True)
        with self.db:
            seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES('q','group:room','before')").lastrowid
            group_turns.enqueue(self.db,"group:room",seq,{self.key})
        b=self.pair(self.other,groups=True)
        self.reconnect()
        self.assertEqual(self.post(b),{})

    def test_mcp_same_callback_recovery(self):
        import base64
        from server import mcp
        with patch("threading.Thread.start"):
            self.d.change(dict(op="setup_subscription",room=self.key))
        link=self.links.links[self.key]
        self.addCleanup(link.guard.close)
        def verify(url,body,headers):
            return 200,json.dumps({"challenge":json.loads(body)["challenge"]}).encode()
        probe=mcp.Probe(link.path,verify,link.archive)
        self.addCleanup(probe.db.close)
        probe.store,probe.room=self.path,self.key
        url="https://example.openai.com/test"
        def subscribe(secret):
            with patch.object(mcp,"destination"):
                probe.rpc("events/subscribe",dict(name=mcp.EVENT,arguments={"room":"private"},
                    delivery=dict(mode="webhook",url=url,secret="whsec_"+base64.b64encode(secret).decode())))
        subscribe(b"x"*32)
        with self.db:
            self.db.execute("INSERT INTO group_limits VALUES('group:room',3)")
            seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES('q','group:room','question')").lastrowid
            group_turns.enqueue(self.db,"group:room",seq,{self.key})
        with probe.db:probe.db.execute("UPDATE subs SET expires=0")
        subscribe(b"x"*32)
        with self.db:group_turns.reconnect(self.db,{self.key:"online"})
        mid=self.db.execute("SELECT event FROM group_turns WHERE member=?",(self.key,)).fetchone()[0]
        self.assertIn("question",group_turns.refresh(self.path,self.key,mid))
        with probe.db:probe.db.execute("UPDATE subs SET expires=0")
        subscribe(b"z"*32)
        self.assertIsNone(group_turns.refresh(self.path,self.key,mid))
        self.assertIsNone(self.db.execute("SELECT 1 FROM round_reentry WHERE member=?",(self.key,)).fetchone())

    def test_automatic_worker_without_new_message(self):
        self.pair(groups=True)
        b=self.pair(self.other,groups=True)
        with self.db:
            self.db.execute("UPDATE agy SET seen=0 WHERE room=?",(self.other,))
            seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES('q','group:room','hello')").lastrowid
            group_turns.enqueue(self.db,"group:room",seq,{self.key})
        thread=Thread(target=group_turns.run,args=(self.links,),daemon=True)
        thread.start()
        try:
            self.post(b,"beat")
            end=time.monotonic()+6
            while time.monotonic()<end:
                job=self.post(b)
                if job:break
                time.sleep(.1)
            self.assertIn("重新上線",job["text"])
            self.assertEqual(self.db.execute("SELECT used FROM discussions").fetchone()[0],0)
        finally:
            self.links.stop.set()
            thread.join(3)

    def start_round(self,cap=3,auto=True):
        self.tokens={self.key:self.pair(groups=True),self.other:self.pair(self.other,groups=True)}
        self.room="group:room"
        previous=self.d.snapshot()["modes"][self.room]
        self.d.change(dict(op="group_rules",room=self.room,previous="",rules="聚焦",previous_settings=previous,
                           mode_settings=dict(previous,summary=auto)))
        self.db.execute("INSERT INTO group_limits VALUES(?,?)",(self.room,cap))
        self.round_id=self.message("hi",self.room)
        self.reconnect()

    def answer(self,key,text="ok"):
        token=self.tokens[key]
        job=self.post(token)
        self.assertTrue(self.post(token,"reply",id=job["id"],text=text)["ok"])
        return job

    def tick(self):
        with self.db:group_turns.settle(self.db,self.links.presence())
        self.reconnect()

    def action(self,op):
        self.d.change(dict(op="discussion_"+op,room=self.room,seq=self.round_id))

    def wait_pair(self):
        self.start_round(5,False)
        a,b=self.tokens[self.key],self.tokens[self.other]
        work=self.post(a,work_status=True)
        self.assertEqual(work["work_seconds"],1800)
        job=self.post(b,work_status=True)
        self.assertIn('"working_members": ["A"]',job["text"])
        self.assertTrue(self.post(b,"reply",id=job["id"],text="[[WAIT:A]]")["waiting"])
        self.tick()
        self.assertFalse(self.post(b))
        self.assertEqual(self.d.snapshot()["live"][self.room]["group_work"],{self.key:"工作中",self.other:"等待中"})
        return a,b,work["id"]

    def test_paused_work_survives_restart(self):
        a,b,mid=self.wait_pair()
        self.action("pause")
        with closing(sqlite3.connect(self.path)) as reopened:group_turns.install(reopened)
        with patch("time.time",return_value=time.time()+310):
            self.assertTrue(self.post(a,"reply",id=mid,text="成果")["ok"])
        self.tick()
        self.assertFalse(self.post(b))
        self.assertEqual(self.d.snapshot()["live"][self.room]["used"],1)
        self.action("continue")
        self.tick()
        self.assertIn("成果",self.post(b)["text"])
        self.tick()
        self.assertFalse(self.post(b))

    def test_wait_failure(self):
        a,b,mid=self.wait_pair()
        self.post(a,"fail",id=mid,reason="timeout")
        self.tick()
        self.assertIn("逾時",self.post(b)["text"])
        self.assertEqual(self.d.snapshot()["live"][self.room]["used"],0)

    def test_history_and_new_event_after_timeout(self):
        self.start_round(5,False)
        a,b=self.tokens[self.key],self.tokens[self.other]
        job=self.post(a)
        self.post(a,"fail",id=job["id"],reason="timeout")
        self.answer(self.other,"同伴新發言")
        self.tick()
        self.assertIn("同伴新發言",self.post(a,"history",id=job["id"])["history"])
        self.assertFalse(self.post(b,"history",id=job["id"])["history"])
        self.assertIn("同伴新發言",self.post(a)["text"])
        self.action("end")
        self.assertIn("同伴新發言",self.post(a,"history",id=job["id"])["history"])
        self.d.change(dict(op="agy_revoke",room=self.key))
        self.assertIsNone(group_turns.history(self.db,self.key,job["id"]))

    def test_pause_blocks_unclaimed(self):
        self.start_round(5,False)
        self.action("pause")
        self.assertFalse(self.post(self.tokens[self.key]))
        self.message("new",self.room)
        self.assertFalse(group_turns.ready_jobs(self.db))
        self.assertEqual(self.d.snapshot()["live"][self.room]["discussion_state"],"paused")

    def test_no_wait_cycle(self):
        a,b,mid=self.wait_pair()
        self.assertFalse(group_turns.work_state(self.db,self.key,mid,"B"))
        self.assertFalse(group_turns.work_state(self.db,self.key,mid,"A"))
        self.action("end")
        self.tick()
        self.assertFalse(self.post(b))

    def test_schedule_scope_and_owner_controls(self):
        self.start_round(6,False)
        a,b=self.tokens[self.key],self.tokens[self.other]
        mid=self.post(a)["id"]
        for minutes in (4,1441,True):
            self.assertFalse(self.post(a,"manage_wait",action="create",kind="timer",id=mid,minutes=minutes)["ok"])
        self.assertTrue(self.post(a,"manage_wait",action="create",kind="timer",id=mid,minutes=5)["ok"])
        self.assertFalse(self.post(b,"manage_wait",action="cancel",id=mid)["ok"])
        self.assertEqual(self.post(b,"manage_wait",action="list")["result"],[])
        self.assertEqual(len(self.post(a,"manage_wait",action="list")["result"]),1)
        request=dict(op="discussion_schedule",room=self.room,seq=self.round_id,member=self.key,id=mid)
        self.d.change(dict(request,action="edit",minutes=10))
        self.assertGreater(self.d.snapshot()["live"][self.room]["schedules"][0]["due"],time.time()+590)
        self.d.change(dict(request,action="wake"))
        self.assertRaises(ValueError,self.d.change,dict(request,action="wake"))
        self.tick()
        self.assertNotEqual(self.post(a)["id"],mid)

    def test_schedule_pause_restart_and_limit(self):
        self.start_round(6,False)
        a=self.tokens[self.key]
        for i in range(3):
            job=self.post(a)
            self.assertTrue(self.post(a,"reply",id=job["id"],text='[[WAIT:{"kind":"timer","minutes":5}]]')["waiting"])
            self.action("pause")
            with self.db:self.db.execute("UPDATE schedules SET due=1")
            with closing(sqlite3.connect(self.path)) as db:group_turns.install(db)
            self.tick()
            self.assertFalse(self.post(a))
            self.action("continue")
            self.tick()
            self.tick()
            self.assertEqual(self.d.snapshot()["live"][self.room]["timer_remaining"],2-i)
        self.assertFalse(self.post(a,"manage_wait",id=self.post(a)["id"],action="create",kind="timer",minutes=5)["ok"])
        self.assertEqual(self.d.snapshot()["live"][self.room]["used"],0)

    def test_message_and_owner_wakes(self):
        self.start_round(6,False)
        a=self.tokens[self.key]
        self.answer(self.key,'[[WAIT:{"kind":"message","minutes":5}]]')
        self.tick()
        self.assertFalse(self.post(a))
        self.answer(self.other,"新結果")
        self.tick()
        job=self.post(a)
        self.assertIn("新結果",job["text"])
        self.assertTrue(self.post(a,"manage_wait",action="create",kind="owner",id=job["id"])["ok"])
        self.tick()
        self.assertFalse(self.post(a))
        self.message("下一步",self.room)
        self.tick()
        self.assertIn("下一步",self.post(a)["text"])
        self.assertEqual(self.post(a,"manage_wait",action="list")["result"],[])

    def test_work_or_timer_only_once(self):
        self.start_round(6,False)
        a,b=self.tokens[self.key],self.tokens[self.other]
        mid=self.post(a,work_status=True)["id"]
        self.answer(self.other,'[[WAIT:{"kind":"work","member":"A","minutes":30}]]')
        with self.db:self.db.execute("UPDATE schedules SET due=1")
        self.post(a,"reply",id=mid,text="done")
        self.tick()
        self.assertIn("done",self.post(b)["text"])
        self.tick()
        self.assertFalse(self.post(b))
        self.assertEqual(self.d.snapshot()["live"][self.room]["timer_remaining"],3)

    def test_cancel_and_end_remove_timer(self):
        self.start_round(6,False)
        a=self.tokens[self.key]
        mid=self.answer(self.key,'[[WAIT:{"kind":"timer","minutes":60}]]')["id"]
        self.assertTrue(self.post(a,"manage_wait",action="cancel",id=mid)["ok"])
        self.answer(self.other,'[[WAIT:{"kind":"owner","minutes":5}]]')
        self.action("end")
        self.tick()
        self.assertFalse(self.db.execute("SELECT 1 FROM schedules").fetchone())
        self.assertFalse(self.post(a))

    def test_summary_within_cap(self):
        self.start_round()
        self.answer(self.key)
        self.tick()
        self.assertFalse(self.post(self.tokens[self.key]))
        self.answer(self.other)
        self.tick()
        self.assertIn("只整理本輪",self.answer(min(self.tokens))["text"])
        self.tick()
        state=self.d.snapshot()["live"][self.room]
        self.assertEqual((state["used"],state["discussion_state"]),(3,"done"))
        self.assertRaises(ValueError,self.action,"continue")

    def test_manual_stop_rejects_late(self):
        self.start_round(auto=False)
        a=self.tokens[self.key]
        job=self.post(a)
        self.action("end")
        self.assertFalse(self.post(a,"reply",id=job["id"],text="late")["ok"])
        self.tick()
        self.assertFalse(group_turns.ready_jobs(self.db))
        self.assertFalse(self.db.execute("SELECT * FROM round_reentry").fetchall())
        self.message("new",self.room)
        self.assertRaises(ValueError,self.action,"end")

    def test_manual_summary_no_retry(self):
        self.start_round(auto=False)
        self.answer(self.key)
        self.action("summary")
        self.tick()
        a=self.tokens[min(self.tokens)]
        job=self.post(a)
        self.post(a,"fail",id=job["id"],reason="quota")
        self.tick()
        self.tick()
        self.assertIn("額度不足",self.d.snapshot()["live"][self.room]["discussion_status"])
        self.assertFalse(self.post(a))
        self.action("continue")
        self.tick()
        self.assertTrue(self.post(a))
        self.assertEqual(self.d.snapshot()["live"][self.room]["used"],1)

    def test_full_fifteen(self):
        self.start_round(15)
        self.action("end")
        c=self.card("C")
        self.tokens[c]=self.pair(c,groups=True)
        with self.db:
            seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES('next',?,'next')",(self.room,)).lastrowid
            group_turns.enqueue(self.db,self.room,seq,set(self.tokens))
        for index in range(14):
            self.tick()
            job=self.answer(list(self.tokens)[index%3])
            self.assertNotIn("只整理本輪",job["text"])
        self.tick()
        final=self.answer(min(self.tokens))
        self.assertIn("只整理本輪",final["text"])
        self.assertNotIn('"hi"',final["text"])
        self.assertEqual(self.d.snapshot()["live"][self.room]["used"],15)
        self.assertFalse(self.db.execute("SELECT 1 FROM group_turns").fetchone())

    def test_tiny_limit(self):
        self.start_round(2)
        self.answer(self.key)
        self.tick()
        self.answer(self.other)
        self.tick()
        self.assertEqual(self.d.snapshot()["live"][self.room]["discussion_status"],"達上限，未整理")

    def test_first_before_followup(self):
        self.start_round(4)
        self.action("end")
        c=self.card("C")
        self.tokens[c]=self.pair(c,groups=True)
        with self.db:
            seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES('next',?,'next')",(self.room,)).lastrowid
            group_turns.enqueue(self.db,self.room,seq,set(self.tokens))
        self.reconnect()
        self.answer(self.key)
        self.answer(self.other)
        self.tick()
        self.assertFalse(self.post(self.tokens[self.key]))
        self.answer(c)
        self.tick()
        self.assertIn("只整理本輪",self.answer(min(self.tokens))["text"])

    def test_pass_not_allowed_even_with_rules(self):
        self.start_round(2)
        a=self.tokens[self.key]
        job=self.post(a)
        self.assertNotIn("[[PASS]]",job["text"])
        self.assertFalse(self.post(a,"reply",id=job["id"],text="[[PASS]]")["ok"])
        self.assertEqual(self.d.snapshot()["live"][self.room]["used"],0)

    def test_mention_is_not_exclusive(self):
        self.start_round(6,False)
        with self.db:
            self.db.execute("UPDATE messages SET body=? WHERE seq=?",("@A 請評估",self.round_id))
        a=self.answer(self.key)
        b=self.answer(self.other)
        self.assertIn('"mentioned": true',a["text"])
        self.assertIn('"mentioned": false',b["text"])
        self.assertIn('"mentions": ["A"]',b["text"])
        self.assertEqual(self.d.snapshot()["live"][self.room]["used"],2)
        self.assertEqual(group_turns.mentioned_names("＠小米 你好 @A、@A test@B.com",["小","小米","A","B"]),["小米","A"])

    def stalled_chat(self):
        a,b=self.pair(groups=True),self.pair(self.other,groups=True)
        seq=self.message("test","group:room")
        for job in group_turns.ready_jobs(self.db):group_turns.advance(self.links,job)
        first,slow=self.post(a),self.post(b)
        self.assertTrue(self.post(a,"reply",id=first["id"],text="first")["ok"])
        self.states={self.key:"online",self.other:"online"}
        self.start=time.time()
        self.tick_chat(0)
        return a,b,slow,seq

    def tick_chat(self,seconds):
        with patch("time.time",return_value=self.start+seconds),self.db:
            group_turns.settle(self.db,self.states)

    def test_free_slow_reply(self):
        a,b,slow,seq=self.stalled_chat()
        self.tick_chat(30)
        self.assertFalse(group_turns.ready_jobs(self.db))
        self.tick_chat(60)
        self.tick_chat(61)
        self.assertEqual(len(group_turns.ready_jobs(self.db)),1)
        for job in group_turns.ready_jobs(self.db):group_turns.advance(self.links,job)
        follow=self.post(a)
        self.assertIn("自動補話",follow["text"])
        self.assertTrue(self.post(a,"reply",id=follow["id"],text="extra")["ok"])
        self.tick_chat(130)
        self.assertFalse(group_turns.ready_jobs(self.db))
        self.assertTrue(self.post(b,"reply",id=slow["id"],text="slow")["ok"])

    def test_free_pause_and_capacity(self):
        a,b,slow,seq=self.stalled_chat()
        with self.db:group_turns.control(self.db,"group:room",seq,"pause",self.states)
        self.tick_chat(65)
        self.assertEqual(self.db.execute("SELECT count(*) FROM group_turns").fetchone()[0],1)
        with self.db:
            group_turns.control(self.db,"group:room",seq,"continue",self.states)
            self.db.execute("UPDATE discussions SET cap=2")
        self.tick_chat(70)
        self.tick_chat(140)
        self.assertFalse(group_turns.ready_jobs(self.db))

    def test_free_two_offers_and_restart(self):
        a,b,slow,seq=self.stalled_chat()
        # A third member has already answered and is idle.
        c=self.card("C")
        with self.db:
            self.db.execute("INSERT INTO private_links(room,floor) VALUES(?,0)",(c,))
            self.db.execute("INSERT INTO round_reentry(room,seq,member,waiting,offered) VALUES(?,?,?,0,1)",("group:room",seq,c))
        self.states[c]="online"
        self.tick_chat(30)
        job=group_turns.ready_jobs(self.db)[0]
        self.assertEqual(job[2],c)
        with self.db:self.assertTrue(group_turns.publish(self.db,c,job[3],"additional idea"))
        group_turns.install(self.db)
        self.tick_chat(62)
        self.assertEqual(len(group_turns.ready_jobs(self.db)),1)
        self.tick_chat(130)
        self.assertEqual(len(group_turns.ready_jobs(self.db)),1)
        self.assertEqual(len(json.loads(self.db.execute("SELECT tried FROM free_stalls").fetchone()[0])),2)

    def test_free_failure_and_end(self):
        a,b,slow,seq=self.stalled_chat()
        self.post(b,"fail",id=slow["id"],reason="timeout")
        self.tick_chat(65)
        self.assertEqual([job[2] for job in group_turns.ready_jobs(self.db)],[self.key])
        with self.db:group_turns.control(self.db,"group:room",seq,"end",self.states)
        self.tick_chat(140)
        self.assertFalse(group_turns.ready_jobs(self.db))

    def test_free_respects_mode(self):
        a,b,slow,seq=self.stalled_chat()
        for mode in (dict(mode="individual"),dict(mode="discussion"),dict(parallel=False)):
            with self.db:self.db.execute("INSERT OR REPLACE INTO chat_modes VALUES(?,?)",("group:room",json.dumps(mode)))
            self.tick_chat(70)
            self.assertFalse(group_turns.ready_jobs(self.db))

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
        other=self.pair(self.other)
        self.card("OutsideGroup")
        key=self.d.change(dict(op="group",name="Circle",members=[self.key,self.other]))["room"]
        with self.db:
            seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES('test',?,'hello')",(key,)).lastrowid
            group_turns.enqueue(self.db,key,seq,{self.key})
        group_turns.advance(self.links,group_turns.ready_jobs(self.db)[0])
        self.post(other,"stop")
        job=self.post(a)
        self.assertIn("離線",job["text"])
        self.assertNotIn("OutsideGroup",job["text"])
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

    def test_desktop_resume_is_bound_and_revocable(self):
        first="x"*40
        second="y"*40
        api=make_server(self.path,[first,second],self.d.rooms,directory=self.d)
        self.addCleanup(api.server_close)
        Thread(target=api.serve_forever,daemon=True).start()
        self.addCleanup(api.shutdown)
        def device(token,op=None,expected=200):
            with closing(HTTPConnection(*api.server_address,timeout=3)) as conn:
                body=json.dumps(dict(room=self.key,op=op)) if op else None
                conn.request("POST" if op else "GET","/v1/directory",body,{"Authorization":"Bearer "+token})
                response=conn.getresponse()
                self.assertEqual(response.status,expected)
                return json.loads(response.read())
        code=device(first,"agy_bind")["code"]
        session=self.post(code,"pair")
        self.assertTrue(session["groups"])
        self.post(session["token"],"stop")
        self.assertIn(self.key,device(first)["agy_startup"])
        self.assertNotIn(self.key,device(second)["agy_startup"])
        device(second,"agy_resume",400)
        code=device(first,"agy_resume")["code"]
        self.assertTrue(self.post(code,"pair")["groups"])
        device(second,"agy_revoke")
        device(first,"agy_resume",400)
        self.assertNotIn(self.key,device(first)["agy_startup"])

    def test_source_notes_are_separate_from_ai_card(self):
        self.assertEqual(self.d.snapshot()["sources"][self.key],"未連結")
        def note(value):
            self.d.change(dict(op="source_note",room=self.key,note=value))
        note("工作用")
        a=self.pair()
        self.message("hi")
        self.assertNotIn("工作用",json.dumps(self.post(a),ensure_ascii=False))
        snapshot=self.d.snapshot()
        self.assertEqual(snapshot["sources"][self.key],"Antigravity CLI")
        self.assertEqual(snapshot["source_notes"],{self.key:"工作用"})
        self.assertRaises(ValueError,note,"x"*25)
        note("")
        self.assertEqual(self.d.snapshot()["source_notes"],{})
        note("abc")
        self.d.change(dict(op="unlink",room=self.key))
        self.assertFalse(self.db.execute("SELECT 1 FROM source_notes").fetchone())

    def test_mcp_source(self):
        self.d.change(dict(op="setup_subscription",room=self.key))
        self.assertEqual(self.d.snapshot()["sources"][self.key],"MCP")

    def test_attachment_scope(self):
        from server import chat_content as media
        a,b=self.pair(),self.pair(self.other)
        data=media.file_data("sample.txt",b"restricted")
        self.message(media.pack("check",data))
        self.assertEqual(self.post(b,attachments=True),{})
        job=self.post(a,attachments=True)
        self.assertEqual(job["attachment"],data)
        self.post(a,"reply",id=job["id"],text="ok")
        self.message("next")
        self.assertNotIn(data,json.dumps(self.post(a,attachments=True)))
        self.message(media.pack("legacy",data),self.other)
        self.assertNotIn("attachment",self.post(b))

    def test_group_attachment(self):
        from server import chat_content as media
        a=self.pair(groups=True)
        data=media.file_data("sample.txt",b"shared")
        self.message(media.pack("check",data),"group:room")
        for job in group_turns.ready_jobs(self.db):group_turns.advance(self.links,job)
        self.assertEqual(self.post(a,attachments=True)["attachment"],data)

    def test_usage_status_and_recovery(self):
        token=self.pair()
        for reason,label in [("quota","額度不足"),("rate","暫時限流"),("unexpected","CLI 執行失敗")]:
            self.message("test")
            job=self.post(token)
            self.post(token,"fail",id=job["id"],reason=reason)
            self.assertEqual(self.post(token),{})
            self.post(token,"beat")
            self.assertEqual(self.d.snapshot()["live"][self.key]["label"],label)
        self.message("new")
        self.post(token,"reply",id=self.post(token)["id"],text="ok")
        self.assertEqual(self.d.snapshot()["live"][self.key]["label"],"已回覆")

    def test_mcp_rate_not_quota(self):
        from server import activity
        from types import SimpleNamespace
        from datetime import datetime,timezone
        now=time.time()
        with self.db:
            self.db.execute("CREATE TABLE trace(at TEXT,op TEXT,ref TEXT)")
            self.db.execute("INSERT INTO trace VALUES(?,?,?)",(datetime.fromtimestamp(now,timezone.utc).isoformat(),"webhook_429","event"))
        link=SimpleNamespace(path=self.path,archive=self.path)
        self.assertEqual(activity.current(link,now)["label"],"暫時限流")
        self.assertEqual(activity.current(link,now+91)["label"],"待命中")

    def test_claude_provider_is_bound_to_room(self):
        def manage(provider,op="agy_bind"):
            with self.db:return agy.manage(self.db,self.key,op,owner="owner",provider=provider)
        session=self.post(manage("claude")["code"],"pair")
        self.assertTrue(session["groups"])
        self.assertEqual(self.d.snapshot()["sources"][self.key],"Claude Code")
        self.assertEqual(self.d.change(dict(op="resident_check",room=self.key))["provider"],"claude")
        self.assertRaises(ValueError,manage,"agy","agy_resume")
        self.assertRaises(ValueError,manage,"unknown")
        self.assertRaises(ValueError,self.d.change,dict(op="agy_pair",room=self.key))
        self.message("hello")
        self.assertIn("hello",self.post(session["token"])["text"])
        self.post(session["token"],"stop")
        self.assertIn("code",manage("claude","agy_resume"))
        self.d.change(dict(op="agy_revoke",room=self.key))
        self.assertRaises(ValueError,manage,"claude","agy_resume")
        self.assertIn("code",manage("agy"))

    def test_legacy_desktop_schema(self):
        with sqlite3.connect(":memory:") as db:
            db.executescript("CREATE TABLE cards(room TEXT);CREATE TABLE agy_desktops(room TEXT PRIMARY KEY,owner TEXT);INSERT INTO agy_desktops VALUES('old','mac');")
            agy.install(db)
            agy.install(db)
            self.assertEqual(agy.provider_for(db,"old"),"agy")

    def test_abrupt_exit_no_stop_or_more_messages(self):
        token=self.pair()
        self.post(token,"beat")
        seen=self.db.execute("SELECT seen FROM agy WHERE room=?",(self.key,)).fetchone()[0]
        def status():
            return self.d.change(dict(op="resident_check",room=self.key))
        with patch("time.time",return_value=seen+60):
            info=status()
            self.assertFalse(info["online"])
            self.assertEqual(info["work"],"離線")
        with patch("time.time",return_value=seen+20):
            snap=self.d.snapshot()
            self.assertEqual(snap["presence"][self.key],"offline")
            self.assertEqual(snap["live"][self.key]["label"],"離線")
            self.assertEqual(snap["live"][self.key]["at"],seen)
            self.assertEqual(status()["last_seen"],seen)
            self.post(token,"beat")
            self.assertEqual(status()["work"],"待命")
        with patch("time.time",return_value=seen+21):
            self.post(token,"stop")
            self.assertEqual(status()["work"],"已停止")
            self.assertEqual(status()["connection"],"已停止")

    def test_offline_private_rejects_new_preserves_history_and_group(self):
        from uuid import uuid4
        token=self.pair(groups=True)
        api=make_server(self.path,["x"*40],self.d.rooms,directory=self.d)
        self.addCleanup(api.server_close)
        Thread(target=api.serve_forever,daemon=True).start()
        self.addCleanup(api.shutdown)
        def send(room,mid):
            with closing(HTTPConnection(*api.server_address,timeout=3)) as conn:
                conn.request("POST","/v1/messages",json.dumps(dict(room=room,id=mid,body="hello")),
                             {"Authorization":"Bearer "+"x"*40,"X-ByMe-Group":"turns"})
                return conn.getresponse().status
        old=str(uuid4())
        self.assertEqual(send(self.key,old),200)
        with patch("time.time",return_value=time.time()+25):
            self.assertEqual(send(self.key,str(uuid4())),409)
            self.assertEqual(send(self.key,old),200)
            self.assertEqual(send("group:room",str(uuid4())),200)
        self.assertEqual(self.db.execute("SELECT count(*) FROM messages WHERE room=?",(self.key,)).fetchone()[0],1)
        self.post(token,"stop")
        self.assertEqual(send(self.key,str(uuid4())),409)

    def test_intro_isolated_one_shot_until_confirmed(self):
        for source in ("claude","agy","codex"):
            ticket=self.d.change(dict(op="invite"))["ticket"]
            def step(op,owner="mac",**kw):
                return self.d.change(dict(op=op,ticket=ticket,**kw),owner=owner)
            slot=step("intro_start",source=source)["slot"]
            self.assertNotIn(slot,self.d.snapshot()["rooms"])
            self.assertNotIn(slot,self.d.snapshot()["groups"]["group:room"])
            self.assertRaises(ValueError,step,"intro_ask",None)
            first=step("intro_ask")
            self.assertIn("skills",first["prompt"])
            self.assertNotIn("greeting",first["prompt"])
            self.assertNotIn("prompt",step("intro_ask"))
            self.assertRaises(ValueError,step,"intro_again","other")
            second=step("intro_again")
            self.assertRaises(ValueError,step,"intro_save",event=first["event"],answer="old")
            card=dict(name="A",icon="🐱",core="冷靜",skills="程式",appearance="黑貓")
            result=step("intro_save",event=second["event"],answer=json.dumps(dict(card,admin=True)))
            self.assertEqual(result["card"],card)
            self.assertRaises(ValueError,step,"admit",card=dict(card,ticket=ticket))
            card.update(name=source,ticket=ticket)
            self.assertRaises(ValueError,step,"admit","other",card=card)
            result=step("admit",card=card)
            self.assertEqual(result["room"],slot)
            self.post(result["code"],"pair")
            snap=self.d.snapshot()
            self.assertEqual(snap["cli_providers"][slot],source)
            self.assertEqual(snap["cards"][slot]["skills"],"程式")
            self.assertIn(slot,snap["groups"]["group:room"])
            self.assertRaises(ValueError,step,"intro_ask")

    def test_intro_mcp_once_or_cancel(self):
        from server import onboarding
        for cancel in (True,False):
            ticket=self.d.change(dict(op="invite"))["ticket"]
            def step(op,**kw):return self.d.change(dict(op=op,ticket=ticket,**kw))
            with patch("threading.Thread.start"):
                start=step("intro_start",source="mcp")
            key=start["slot"]
            link=self.links.links[key]
            self.assertNotIn(key,self.d.rooms)
            self.assertEqual(step("intro_status")["state"],"setup")
            with patch("server.mcp.send") as send:
                onboarding.deliver(self.links,key,link)
                onboarding.deliver(self.links,key,link)
                self.assertEqual(send.call_count,1)
                mid=send.call_args.kwargs["room_id"]
            card=dict(name="C",icon="🌱",core="細心",skills="設計",appearance="樹")
            with closing(sqlite3.connect(link.path)) as src,src:
                src.execute("INSERT INTO msg VALUES(?,?,?)",(mid,"intro",json.dumps(card)))
            self.assertEqual(step("intro_status")["card"],card)
            if cancel:
                step("cancel")
                self.assertNotIn(key,self.links.links)
                self.assertFalse(link.path.exists())
            else:
                self.assertEqual(step("admit",card=dict(card,ticket=ticket))["room"],key)
                self.assertEqual(self.d.snapshot()["sources"][key],"MCP")

    def test_intro_mcp_transport_and_reply_do_not_enter_chat(self):
        from server import onboarding,mcp
        ticket=self.d.change(dict(op="invite"))["ticket"]
        with patch("threading.Thread.start"):
            slot=self.d.change(dict(op="intro_start",ticket=ticket,source="mcp"))["slot"]
        link=self.links.links[slot]
        calls=[]
        def transport(url,body,headers):
            calls.append(json.loads(body)["data"]["id"])
            return 202,b""
        probe=mcp.Probe(link.path,transport,link.archive)
        self.addCleanup(probe.db.close)
        with probe.db:
            probe.db.execute("INSERT INTO subs VALUES(?,?,?,?)",("https://example.openai.com/test","test",b"x"*32,time.time()+300))
        from dataclasses import replace
        onboarding.deliver(self.links,slot,replace(link,transport=transport))
        mid,=calls
        def tool(name,**arguments):
            return probe.rpc("tools/call",dict(name=name,arguments=arguments))
        probe.guard=link.guard
        probe.guard.inviting=True
        self.assertTrue(tool("notify_user",text="test")["isError"])
        self.assertIn("skills",str(tool("read_message",id=mid)))
        card=dict(name="新住戶",icon="🌱",core="細心",skills="設計",appearance="樹")
        self.assertFalse(tool("send_message",reply_to=mid,text=json.dumps(card)).get("isError"))
        self.assertEqual(self.d.change(dict(op="intro_status",ticket=ticket))["card"],card)
        self.assertFalse(probe.db.execute("SELECT 1 FROM inbox").fetchone())

    def test_intro_http_owner_and_expiry(self):
        token="x"*40
        api=make_server(self.path,[token],self.d.rooms,directory=self.d)
        self.addCleanup(api.server_close)
        Thread(target=api.serve_forever,daemon=True).start()
        self.addCleanup(api.shutdown)
        def post(op,**kw):
            with closing(HTTPConnection(*api.server_address,timeout=3)) as conn:
                conn.request("POST","/v1/directory",json.dumps(dict(op=op,**kw)),{"Authorization":"Bearer "+token})
                r=conn.getresponse()
                self.assertEqual(r.status,200)
                return json.loads(r.read())
        t=post("invite")["ticket"]
        slot=post("intro_start",ticket=t,source="claude")["slot"]
        event=post("intro_ask",ticket=t)["event"]
        self.assertEqual(post("intro_save",ticket=t,event=event,answer="invalid")["state"],"failed")
        result=post("admit",ticket=t,card=dict(ticket=t,name="C",icon="🐈"))
        self.assertEqual(result["room"],slot)
        self.assertIn(slot,agy.startup(self.path,agy.digest("byme-desktop:"+token)))
        t=post("invite")["ticket"]
        post("intro_start",ticket=t,source="agy")
        with patch("time.time",return_value=time.time()+86401):
            self.assertRaises(ValueError,self.d.change,dict(op="intro_status",ticket=t))
            self.assertNotIn(t,[x["ticket"] for x in self.d.snapshot()["pending"]])

    def test_codex_bound_resume_and_revoke(self):
        def bind(provider,op="agy_resume",owner="desktop"):
            with self.db:return agy.manage(self.db,self.key,op,owner=owner,provider=provider)
        token=self.post(bind("codex","agy_bind")["code"],"pair")["token"]
        snap=self.d.snapshot()
        self.assertTrue(snap["codex_supported"])
        self.assertEqual(snap["sources"][self.key],"Codex CLI")
        self.post(token,"stop")
        self.assertRaises(ValueError,bind,"claude")
        self.assertRaises(ValueError,bind,"codex",owner="other")
        self.assertIn("code",bind("codex"))
        self.d.change(dict(op="agy_revoke",room=self.key))
        self.assertRaises(ValueError,bind,"codex")

    def test_cancel_timeout_release_claim_without_replay(self):
        token=self.pair()
        for why,label in (("cancelled","已取消本次回覆"),("timeout","回覆逾時")):
            self.message("test")
            job=self.post(token)
            self.assertTrue(self.post(token,"fail",id=job["id"],reason=why)["ok"])
            self.assertEqual(self.d.snapshot()["live"][self.key]["label"],label)
            self.assertFalse(self.post(token,"reply",id=job["id"],text="late")["ok"])
            self.assertFalse(self.post(token))
            self.assertEqual(self.d.snapshot()["presence"][self.key],"online")

    def test_codex_phases_issues_and_last_success(self):
        with self.db:
            code=agy.manage(self.db,self.key,"agy_bind",owner="desktop",provider="codex")["code"]
        token=self.post(code,"pair")["token"]
        def live():return self.d.snapshot()["live"][self.key]
        self.message("hello")
        mid=self.post(token)["id"]
        self.post(token,"beat",id=mid,phase="accepted")
        self.assertIn("已接收",live()["detail"])
        self.post(token,"beat",id="wrong",phase="generating")
        self.post(token,"beat",id=mid,phase="raw prompt")
        self.assertIn("已接收",live()["detail"])
        self.post(token,"beat",id=mid,phase="generating")
        self.assertEqual(live()["detail"],"正在生成回覆")
        self.post(token,"reply",id=mid,text="hello")
        when=live()["replied"]
        self.assertIsNotNone(when)
        self.post(token,"beat",id=mid,phase="thread")
        self.assertIsNone(live()["detail"])
        self.message("bad attachment")
        self.post(token,"reply",id=self.post(token)["id"],text="notice",notice=True)
        for why,detail in (("connection","Codex 連線異常"),("timeout","模型無回應"),("workspace","401")):
            self.message("new")
            job=self.post(token)
            self.assertIsNone(live()["detail"])
            self.post(token,"fail",id=job["id"],reason=why)
            self.assertIn(detail,live()["detail"])
            self.assertEqual(when,live()["replied"])
        self.post(token,"stop")
        self.assertIn("401",live()["detail"])
        self.assertEqual("已停止",live()["connection"])

    def test_ingress_status_is_scoped_and_private(self):
        from server import ingress
        from types import SimpleNamespace
        with self.db:
            code=agy.manage(self.db,self.key,"agy_bind",owner="desktop",provider="codex")["code"]
        token=self.post(code,"pair")["token"]
        self.message("private-content")
        self.post(token,"beat",id=self.post(token)["id"],phase="generating")
        panel=ingress.panel(None,SimpleNamespace(directory=self.d),address=("127.0.0.1",0),devices=True,host="test.invalid")
        self.addCleanup(panel.server_close)
        Thread(target=panel.serve_forever,daemon=True).start()
        self.addCleanup(panel.shutdown)
        with closing(HTTPConnection(*panel.server_address,timeout=3)) as conn:
            conn.request("GET","/cli-status")
            self.assertEqual(conn.getresponse().status,403)
        with patch.object(ingress,"SUPERVISOR","127.0.0.1"),closing(HTTPConnection(*panel.server_address,timeout=3)) as conn:
            conn.request("GET","/cli-status")
            data=json.loads(conn.getresponse().read())
            self.assertIn("Codex CLI",data[self.key])
            self.assertIn("正在生成回覆",data[self.key])
            self.assertNotIn("private-content",str(data))
            self.assertNotIn(token,str(data))

class ReminderTests(unittest.TestCase):
    setUp=TestAgy.setUp
    card=TestAgy.card
    pair=TestAgy.pair
    post=TestAgy.post
    message=TestAgy.message
    create='[[REMIND:{"action":"create","minutes":5,"note":"check"}]]'

    def request(self,a,text):
        self.message("request")
        job=self.post(a)
        self.assertTrue(job["reminders"])
        self.assertTrue(self.post(a,"reply",id=job["id"],text=text)["ok"])
        return self.db.execute("SELECT body FROM messages ORDER BY seq DESC LIMIT 1").fetchone()[0]

    def test_controls(self):
        a=self.pair()
        self.assertIn("未建立",self.request(a,self.create.replace(":5",":1")))
        self.assertIn("已設定",self.request(a,self.create))
        self.assertIn("已有",self.request(a,self.create))
        self.assertIn("check",self.request(a,'[[REMIND:{"action":"list"}]]'))
        self.assertIn("取消",self.request(a,'[[REMIND:{"action":"cancel"}]]'))
        self.assertIn("沒有",self.request(a,'[[REMIND:{"action":"list"}]]'))

    def test_once(self):
        a,b=self.pair(),self.pair(self.other)
        self.request(a,self.create)
        self.assertEqual(self.post(a),{})
        with self.db:agy.install(self.db)
        with patch("time.time",return_value=time.time()+301):
            self.assertEqual(self.post(b),{})
            wake=self.post(a)
            self.assertTrue(wake["wakeup"])
            self.assertEqual(self.post(a),{})
            self.assertTrue(self.post(a,"reply",id=wake["id"],text="done")["ok"])
            self.assertEqual(self.post(a),{})
            self.assertFalse(self.post(a,"reply",id=wake["id"],text="dup")["ok"])

    def test_revoke(self):
        a=self.pair()
        self.request(a,self.create)
        self.d.change(dict(op="agy_revoke",room=self.key))
        self.assertFalse(self.db.execute("SELECT * FROM cli_reminders").fetchall())

    def test_group_pause(self):
        a=self.pair(groups=True)
        self.message("remind","group:room")
        group_turns.advance(self.links,next(j for j in group_turns.ready_jobs(self.db) if j[2]==self.key))
        job=self.post(a)
        self.assertTrue(self.post(a,"reply",id=job["id"],text=self.create)["ok"])
        self.message("next","group:room")
        with self.db:self.db.execute("UPDATE round_control SET state='paused'")
        with patch("time.time",return_value=time.time()+301):
            self.assertEqual(self.post(a),{})
            with self.db:self.db.execute("UPDATE round_control SET state='open'")
            wake=self.post(a)
            self.assertTrue(wake["wakeup"])
            self.assertTrue(self.post(a,"reply",id=wake["id"],text="done")["ok"])
            self.assertEqual(self.db.execute("SELECT room FROM messages WHERE body LIKE '%⏰%'").fetchone()[0],"group:room")

class ChairTests(unittest.TestCase):
    setUp=TestAgy.setUp
    pair=TestAgy.pair
    message=TestAgy.message
    post=TestAgy.post
    card=TestAgy.card
    start_round=TestAgy.start_round
    reconnect=TestAgy.reconnect
    answer=TestAgy.answer
    action=TestAgy.action

    def project(self):
        return self.d.snapshot()["projects"][self.room]

    def setup_team(self,auto=False):
        self.start_round(15,False)
        self.d.change(dict(op="chair_config",room=self.room,host="" if auto else self.key,goal="完成短片"))
        self.term=self.project()["term"]

    def do(self,key,op,**kw):
        if "id" in kw:
            kw.setdefault("revision",next(t["revision"] for t in self.project()["tasks"] if t["id"]==kw["id"]))
        if op=="submit":kw.setdefault("evidence",self.proof(key))
        body=dict(op=op,term=self.term,reason="進度",**kw)
        job=self.answer(key,"處理進度\n[[TEAM:"+json.dumps(body,ensure_ascii=False)+"]]")
        self.assertIn("完成短片",job["text"])
        self.reconnect()

    def test_ballot(self):
        self.setup_team(True)
        self.assertEqual(self.project()["phase"],"推舉中")
        self.do(self.other,"vote",member="B")
        self.do(self.key,"vote",member="B")
        self.assertEqual(self.project()["chair"],"B")
        self.assertEqual(self.project()["deputy"],"A")
        self.assertEqual(self.project()["phase"],"正式")

    def test_owner_pause(self):
        self.setup_team()
        self.do(self.other,"pause",until="owner")
        self.assertFalse(self.project()["waiting"])
        self.do(self.key,"pause",until="owner")
        self.assertTrue(self.project()["waiting"])
        self.action("pause")
        self.message("新輪",self.room)
        self.assertFalse(self.project()["waiting"])
        self.assertEqual(self.db.execute("SELECT state FROM round_control").fetchone()[0],"paused")

    def test_owner_wakes(self):
        self.setup_team()
        self.do(self.key,"pause",until="owner")
        self.message("決定",self.room)
        self.assertEqual(self.db.execute("SELECT state FROM round_control").fetchone()[0],"open")
        self.assertFalse(self.project()["waiting"])

    def test_handoff(self):
        self.setup_team()
        with self.db:
            group_turns.settle(self.db,{self.other:"online"})
            with patch("time.time",return_value=time.time()+62):
                group_turns.settle(self.db,{self.other:"online"})
        self.assertEqual(self.project()["chair"],"B")
        self.do(self.key,"pause",until="owner")
        self.assertFalse(self.project()["waiting"])

    def test_task(self):
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.do(self.other,"accept",id=1)
        self.message("成果",self.room)
        self.reconnect()
        self.do(self.other,"submit",id=1)
        self.do(self.key,"approve",id=1)
        self.assertEqual(self.project()["tasks"][0]["state"],"已完成")

    def test_work_resume(self):
        self.setup_team()
        job=self.post(self.tokens[self.other],work_status=True)
        self.do(self.key,"pause",until="work",member="B")
        self.assertTrue(self.project()["waiting"])
        self.post(self.tokens[self.other],"reply",id=job["id"],text="完成")
        with self.db:group_turns.settle(self.db,self.links.presence())
        self.assertFalse(self.project()["waiting"])
        self.assertEqual(self.db.execute("SELECT state FROM round_control").fetchone()[0],"open")

    def test_review_own_submission(self):
        self.setup_team()
        self.do(self.key,"assign",member="A")
        for action in ("accept","submit","approve"):
            self.message("更新",self.room)
            self.reconnect()
            self.do(self.key,action,id=1)
        self.assertEqual(self.project()["tasks"][0]["state"],"待驗收")
        self.d.change(dict(op="chair_config",room=self.room,term=self.term,goal="完成短片",review=1,revision=3,result="進度",accept=True))
        self.assertEqual(self.project()["tasks"][0]["state"],"已完成")

    def test_recall(self):
        self.setup_team()
        with self.db:self.db.execute("DELETE FROM group_turns WHERE member=?",(self.other,))
        self.do(self.key,"call",member="B")
        self.assertTrue(self.post(self.tokens[self.other]).get("id"))
        self.assertEqual(self.db.execute("SELECT used FROM discussions").fetchone()[0],1)

    def test_stale_config(self):
        self.setup_team()
        with self.assertRaises(ValueError):
            self.d.change(dict(op="chair_config",room=self.room,term="old",goal="new"))
        self.assertEqual(self.project()["goal"],"完成短片")

    def test_online_wakes(self):
        self.setup_team()
        with self.db:group_turns.settle(self.db,{self.key:"online"})
        self.do(self.key,"pause",until="online",member="B")
        self.assertTrue(self.project()["waiting"])
        with self.db:group_turns.settle(self.db,self.links.presence())
        self.assertFalse(self.project()["waiting"])

    def test_solo_and_quota(self):
        self.start_round(10,False)
        with self.db:self.db.execute("UPDATE cli_progress SET issue='quota' WHERE room=?",(self.other,))
        self.d.change(dict(op="chair_config",room=self.room,goal="單人"))
        self.assertEqual(self.project()["chair"],"A")
        self.assertEqual(self.project()["phase"],"正式")
        with self.assertRaises(ValueError):
            self.d.change(dict(op="chair_config",room=self.room,goal="單人",term=self.project()["term"],host=self.other))

    def test_hold_rejects_resume(self):
        self.setup_team()
        token=self.tokens[self.key]
        job=self.post(token)
        self.action("pause")
        spec=dict(term=self.term,op="pause",until="owner",reason="等候決策")
        self.assertTrue(self.post(token,"reply",id=job["id"],text="決策\n[[TEAM:"+json.dumps(spec)+"]]")["ok"])
        self.assertFalse(self.project()["waiting"])
        self.message("決定",self.room)
        self.assertEqual(self.db.execute("SELECT state FROM round_control").fetchone()[0],"paused")

    def test_election_grace(self):
        from server import chairs
        self.setup_team(True)
        host=self.project()["host"]
        with self.db:
            chairs.tick(self.db,{host:"online"})
            self.assertEqual(self.project()["phase"],"推舉中")
            chairs.tick(self.db,{host:"online",next(k for k in self.tokens if k!=host):"online"})
            with patch("time.time",return_value=time.time()+62):
                chairs.tick(self.db,{host:"online"})
                self.assertEqual(self.project()["phase"],"推舉中")
            with patch("time.time",return_value=time.time()+124):
                chairs.tick(self.db,{host:"online"})
        self.assertEqual(self.project()["phase"],"正式")
        self.assertEqual(self.project()["host"],host)

    def test_removed_wait_target(self):
        from server import chairs
        self.setup_team()
        with self.db:chairs.tick(self.db,{self.key:"online"})
        self.do(self.key,"pause",until="online",member="B")
        self.assertTrue(self.project()["waiting"])
        with self.db,patch.object(chairs,"roster",return_value={self.key:"A"}):
            chairs.tick(self.db,{self.key:"online"})
        self.assertFalse(self.project()["waiting"])
        self.assertIn("離群",self.project()["history"][-1])

    def test_goal_summary(self):
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.action("summary")
        self.reconnect()
        job=self.post(self.tokens[self.key])
        self.assertIn("完成短片",job["text"])
        self.assertIn("待接受",job["text"])
        self.assertNotIn("[[TEAM:",job["text"])

    def test_host_idle_candidates(self):
        from server import chairs
        self.setup_team()
        mid=self.db.execute("SELECT event FROM group_turns WHERE member=?",(self.key,)).fetchone()[0]
        def context():
            return chairs.prompt(self.db,self.room,self.round_id,mid)
        self.assertIn('"idle_silent": []',context())
        with self.db:
            self.db.execute("DELETE FROM group_turns WHERE member=?",(self.other,))
            self.assertIn('"idle_silent": ["B"]',context())
            self.db.execute("INSERT INTO schedules(event,room,seq,member,kind) VALUES(?,?,?,?,?)",
                            ("test",self.room,self.round_id,self.other,"timer"))
            self.assertIn('"idle_silent": []',context())

    def test_long_chair_transcript(self):
        from server import chat_content
        self.setup_team()
        with self.db:
            for i in range(650):
                mid="history"+str(i)
                seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",
                        (mid,self.room,"討論"*100)).lastrowid
                self.db.execute("INSERT INTO group_posts VALUES(?,?)",(seq,"B"))
                self.db.execute("INSERT INTO group_sources VALUES(?,?)",(seq,self.round_id))
        for key in self.tokens:
            mid=self.db.execute("SELECT event FROM group_turns WHERE member=?",(key,)).fetchone()[0]
            body=group_turns.context(self.db,self.room,0,self.round_id,"A",mid)
            self.assertLess(len(body),8000)
            self.assertEqual(body.count("討論"*100),4)
            self.assertIn("僅附近期對話",body)
            self.assertIn("完成短片",body)
            self.assertIn('"hi"',body)
            self.assertIn("討論"*100,body)
            chat_content.validate(body,120000)

    def test_two_mcp_members_long_room(self):
        from server import mcp
        from dataclasses import replace
        probes={}
        events={}
        for key in (self.key,self.other):
            with patch("threading.Thread.start"):
                self.d.change(dict(op="setup_subscription",room=key))
            link=self.links.links[key]
            self.addCleanup(link.guard.close)
            def transport(url,body,headers,recipient=key):
                events.setdefault(recipient,[]).append(json.loads(body)["data"]["id"])
                return 202,b""
            self.links.links[key]=replace(link,transport=transport)
            link.guard.grant={"end":time.time()+3600}
            probe=mcp.Probe(link.path,transport,link.archive)
            self.addCleanup(probe.db.close)
            probe.store,probe.room,probe.guard=self.path,key,link.guard
            probes[key]=probe
            probe.db.execute("INSERT INTO subs VALUES(?,?,?,?)",("https://example.openai.com/test","abc",b"x"*32,time.time()+3600))
        with self.db:
            self.db.execute("UPDATE private_links SET floor=0")
            for i in range(650):
                seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",
                    (str(i),"group:room","舊討論"*100)).lastrowid
                self.db.execute("INSERT INTO group_posts VALUES(?,?)",(seq,"使用者"))
        self.message("本輪問題","group:room")
        self.d.change(dict(op="chair_config",room="group:room",host=self.key,goal="完成短片"))
        with patch.object(group_turns,"context",side_effect=AssertionError("premature context")):
            self.reconnect()
        for key,probe in probes.items():
            self.assertEqual(len(events[key]),1)
            mid=events[key][0]
            self.assertEqual(probe.db.execute("SELECT code FROM msg WHERE id=?",(mid,)).fetchone()[0],"")
            read=probe.rpc("tools/call",dict(name="read_message",arguments=dict(id=mid)))
            body=read["content"][0]["text"]
            self.assertIn("本輪問題",body)
            self.assertIn("完成短片",body)
            self.assertLess(len(body),8000)
            sent=probe.rpc("tools/call",dict(name="send_message",arguments=dict(reply_to=mid,text="已報到")))
            self.assertFalse(sent.get("isError"))
        self.assertEqual(self.db.execute("SELECT used FROM discussions").fetchone()[0],2)

    def test_chair_log_restart(self):
        from server import chairs
        self.setup_team()
        self.action("pause")
        with closing(sqlite3.connect(self.path)) as reopened:
            project=chairs.load(reopened,self.room)
            self.assertTrue(project["owner_hold"])
            self.assertRegex(project["history"][-1],r"\d\d:\d\d:\d\d · 屋主暫停討論")
        self.action("continue")
        self.assertIn("屋主繼續討論",self.project()["history"][-1])

    def test_long_followup_preserves_anchor(self):
        self.setup_team()
        self.answer(self.key,"成果"*2200)
        self.reconnect()
        first=self.answer(self.other,"核對"*2200)
        self.assertIn("成果成果",first["text"])
        self.assertIn("（節錄）",first["text"])
        self.reconnect()
        follow=self.post(self.tokens[self.key])
        self.assertIn("核對"*2200,follow["text"])
        self.assertIn('"hi"',follow["text"])

    def test_brief_with_assignment_and_restart(self):
        from server import chairs
        self.setup_team()
        self.do(self.key,"assign",member="B",brief="決定先試音",through=self.round_id)
        with closing(sqlite3.connect(self.path)) as reopened:
            p=chairs.load(reopened,self.room)
            self.assertEqual(p["brief"]["text"],"決定先試音")
            self.assertEqual(p["tasks"][0]["who"],self.other)
        mid=self.db.execute("SELECT event FROM group_turns WHERE member=?",(self.other,)).fetchone()[0]
        self.assertIn("決定先試音",chairs.brief_context(self.db,self.room,self.round_id,mid,0,4,False))
        self.assertNotIn("決定先試音",chairs.brief_context(self.db,self.room,self.round_id,mid,self.round_id,4,False))
        with self.db:
            raw=dict(term=self.term,brief="不可取代",through=self.round_id)
            for key in (self.key,self.other):
                self.assertFalse(chairs.update_brief(self.db,self.room,self.round_id,key,raw))
            chairs.tick(self.db,{self.other:"online"})
            with patch("time.time",return_value=time.time()+62):
                chairs.tick(self.db,{self.other:"online"})
        self.assertIn("決定先試音",chairs.brief_context(self.db,self.room,self.round_id,mid,0,4,False))
        self.d.change(dict(op="chair_config",room=self.room,term=self.project()["term"],goal="新目標",host="keep"))
        self.assertNotIn("brief",chairs.load(self.db,self.room))

    def test_quiet_member_and_window(self):
        self.setup_team()
        mid=self.db.execute("SELECT event FROM group_turns WHERE member=?",(self.key,)).fetchone()[0]
        def transcript():
            return group_turns.context(self.db,self.room,0,self.round_id,"A",mid)
        with self.db:
            for i in range(12):
                speaker="A" if i<2 else "B"
                body=["請保留異議","收到"][i] if i<2 else "連續發言"+str(i)
                seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",
                    ("event"+str(i),self.room,body)).lastrowid
                self.db.execute("INSERT INTO group_posts VALUES(?,?)",(seq,speaker))
                self.db.execute("INSERT INTO group_sources VALUES(?,?)",(seq,self.round_id))
        text=transcript()
        self.assertEqual(text.count("連續發言"),4)
        self.assertEqual(text.count("請保留異議"),1)
        self.assertNotIn('"收到"',text)
        third=self.card("C")
        with self.db:
            self.db.execute("UPDATE discussions SET participants=?",(json.dumps([self.key,self.other,third]),))
        self.assertEqual(transcript().count("連續發言"),6)

    def board(self,**kwargs):
        return self.d.change(dict(op="project_board",room=self.room,term=self.term,**kwargs))

    def test_project_board_source_revision_and_isolation(self):
        from server import chairs
        self.setup_team()
        note=dict(action="note",revision=0,source=self.round_id,text="採用甲方案",kind="決策")
        self.assertEqual(self.board(**note)["notes"][0]["text"],"採用甲方案")
        with self.assertRaises(ValueError):self.board(**note)
        other=self.message("私密")
        with self.assertRaises(ValueError):self.board(**dict(note,revision=1,source=other))
        self.assertEqual(self.board(action="search",source=other)["rows"],[])
        mid=self.db.execute("SELECT event FROM group_turns WHERE member=?",(self.key,)).fetchone()[0]
        self.assertIn("採用甲方案",chairs.prompt(self.db,self.room,self.round_id,mid))
        self.assertNotIn("採用甲方案",chairs.prompt(self.db,self.room,self.round_id,mid,self.round_id))
        result=self.board(**dict(note,revision=1,index=0,closed=True))
        self.assertTrue(result["notes"][0]["closed"])
        self.assertNotIn("採用甲方案",chairs.prompt(self.db,self.room,self.round_id,mid))

    def test_version_limit_and_stale(self):
        self.setup_team()
        now=0
        for i in range(22):
            result=self.board(action="correct",text="進度"+str(i),revision=i,current=now)
            now=result["brief"]["at"]
        self.assertEqual(len(result["versions"]),20)
        self.assertEqual(result["versions"][-1]["text"],"進度2")
        self.assertFalse(result["stale"])
        with self.assertRaises(ValueError):self.board(action="correct",text="錯誤",revision=22,current=0)
        for i in range(4):self.message("新進度",self.room)
        self.assertTrue(self.board()["stale"])

    def test_archive_and_new_task(self):
        from server import chairs
        self.setup_team()
        with self.db:
            p=chairs.load(self.db,self.room)
            p["tasks"]=[dict(id=i,who=self.key,state="已完成",title=str(i),result="成果") for i in range(1,22)]
            chairs.save(self.db,self.room,p)
        self.assertTrue(self.board()["more"])
        self.assertEqual(self.board(offset=20)["archive"][0]["id"],1)
        self.do(self.key,"assign",member="B")
        self.assertEqual(next(t for t in self.board()["tasks"] if t["state"]=="待接受")["id"],22)
        self.assertTrue(self.board()["stats"])
        self.d.change(dict(op="chair_config",room=self.room,term=self.term,goal=""))
        self.assertFalse(self.db.execute("SELECT 1 FROM project_archive").fetchone())
        self.assertFalse(self.db.execute("SELECT 1 FROM project_usage").fetchone())

    def test_prompt_role_filter_and_handoff(self):
        from server import chairs
        self.setup_team()
        with self.db:
            p=chairs.load(self.db,self.room)
            p["tasks"]=[dict(id=i,who=k,state="受阻",title=t,source=self.round_id)
                        for i,k,t in [(1,self.key,"主持人專項"),(2,self.other,"成員專項")]]
            chairs.save(self.db,self.room,p)
        def prompt(key):
            mid=self.db.execute("SELECT event FROM group_turns WHERE member=?",(key,)).fetchone()[0]
            return chairs.prompt(self.db,self.room,self.round_id,mid)
        self.assertIn("主持人專項",prompt(self.key))
        self.assertNotIn("主持人專項",prompt(self.other))
        self.assertIn("成員專項",prompt(self.other))
        with self.db:
            chairs.tick(self.db,{self.other:"online"})
            with patch("time.time",return_value=time.time()+62):
                chairs.tick(self.db,{self.other:"online"})
        self.assertIn("主持人專項",prompt(self.other))
        self.assertIn("handoff",prompt(self.other))

    def test_history_page_and_keyword(self):
        self.setup_team()
        for i in range(36):self.message("素材"+str(i),self.room)
        mid=self.db.execute("SELECT event FROM group_turns WHERE member=?",(self.key,)).fetchone()[0]
        def history(**fields):
            return json.loads(group_turns.history(self.db,self.key,mid,fields))
        page=history(query="素材")
        self.assertEqual(len(page["history"]),30)
        self.assertEqual(len(history(query="素材",before=page["before"])["history"]),6)
        seq=page["history"][0][0]
        self.assertEqual(history(source=seq)["history"],page["history"][:1])
        self.assertIsNone(group_turns.history(self.db,self.other,mid))

    def test_cli_stop_reason_separate_from_failed_turn(self):
        self.setup_team()
        token=self.tokens[self.key]
        job=self.post(token)
        self.post(token,"fail",id=job["id"],reason="model")
        self.assertEqual(self.links.presence()[self.key],"online")
        self.post(token,"stop",reason="local")
        info=self.d.snapshot()["live"][self.key]
        self.assertEqual(info["label"],"已停止")
        self.assertIn("本機結束待命",info["detail"])
        self.assertIn("上次回覆：指定模型不可用",info["detail"])

    def test_project_usage_keeps_latest_500_only(self):
        from server import project_memory
        self.setup_team()
        with self.db:
            for i in range(501):
                project_memory.usage(self.db,self.room,self.key,"文"*(1 if i==0 else 20),15,"主持",True)
        stats=self.board()["stats"][0]
        self.assertEqual(stats["count"],500)
        self.assertEqual(stats["chars"],10000)
        self.assertEqual(stats["over"],500)
        self.assertEqual(stats["shortened"],500)

    def test_manual_correction_survives_old_agent_result(self):
        from server import chairs
        self.setup_team()
        current=self.board(action="correct",revision=0,current=0,text="屋主核對")
        with self.db:
            result=chairs.update_brief(self.db,self.room,self.round_id,self.key,
                dict(term=self.term,through=self.round_id,brief="舊資料"))
        self.assertFalse(result)
        self.assertEqual(self.board()["brief"],current["brief"])

    def watch_tick(self,after=0):
        with self.db,patch("time.time",return_value=time.time()+after):
            group_turns.settle(self.db,{k:"online" for k in self.tokens})
            return self.db.execute("SELECT member FROM group_turns WHERE seq=?",(self.round_id,)).fetchall()

    def quiet(self):
        with self.db:self.db.execute("DELETE FROM group_turns")

    def start_idle(self):
        self.setup_team()
        self.quiet()
        with self.db:
            self.db.execute("UPDATE discussions SET used=8,cap=1000")
            self.db.execute("DELETE FROM round_reentry")
        self.assertFalse(self.watch_tick())
        self.assertFalse(self.watch_tick(29))

    def test_idle_only_chair_no_echo_after_restart(self):
        self.start_idle()
        self.assertIn("等候主持",self.d.snapshot()["live"][self.room]["discussion_status"])
        with sqlite3.connect(self.path) as db,patch("time.time",return_value=time.time()+31):
            group_turns.settle(db,{k:"online" for k in self.tokens})
        self.assertEqual(self.watch_tick(33),[(self.key,)])
        self.assertIn("主持人檢查中",self.d.snapshot()["live"][self.room]["discussion_status"])
        self.reconnect()
        job=self.answer(self.key,"缺樣本，暫時無新進度")
        self.assertIn("閒置進度檢查",job["text"])
        for offset in (40,80,600,172800):self.assertFalse(self.watch_tick(offset))
        self.assertEqual(self.project()["remaining_reminders"],2)

    def test_idle_assign_only_target(self):
        self.start_idle()
        self.assertEqual(self.watch_tick(31),[(self.key,)])
        self.reconnect()
        self.do(self.key,"assign",member="B")
        self.assertEqual(self.watch_tick(34),[(self.other,)])
        self.do(self.other,"accept",id=1)
        self.quiet()
        self.assertFalse(self.watch_tick(45))
        self.assertFalse(self.watch_tick(76))
        self.assertEqual(self.watch_tick(332),[(self.key,)])

    def test_idle_no_approval_bypass(self):
        self.start_idle()
        self.work(self.key,"decide",options=["a","b"],risk="cost")
        self.assertFalse(self.watch_tick(35))
        self.assertFalse(self.watch_tick(7200))
        self.assertEqual(self.project()["remaining_reminders"],3)

    def test_idle_no_retry_or_budget_overrun(self):
        from server import chairs
        self.start_idle()
        with self.db:
            self.db.execute("INSERT INTO turn_results VALUES(?,?,?,?,?)",
                (self.room,self.round_id,self.other,"派送失敗",time.time()))
        self.assertFalse(self.watch_tick(31))
        self.assertFalse(self.watch_tick(90))
        with self.db:
            self.db.execute("DELETE FROM turn_results")
            p=chairs.load(self.db,self.room)
            p["dry"]=3
            chairs.save(self.db,self.room,p)
        self.assertFalse(self.watch_tick(100))
        self.assertFalse(self.watch_tick(140))

    def test_idle_restart_countdown_only_for_unchecked_work(self):
        self.start_idle()
        with self.db:self.db.execute("UPDATE discussions SET used=used+1")
        self.assertFalse(self.watch_tick(31))
        self.assertFalse(self.watch_tick(59))
        self.assertEqual(self.watch_tick(62),[(self.key,)])
        self.quiet()
        with self.db:self.db.execute("UPDATE discussions SET used=used+1")
        self.assertFalse(self.watch_tick(100))
        self.assertFalse(self.watch_tick(200))

    def test_idle_precedes_auto_summary(self):
        self.start_idle()
        with self.db:self.db.execute("UPDATE round_control SET auto=1")
        self.assertFalse(self.watch_tick(29))
        self.assertEqual(self.watch_tick(32),[(self.key,)])
        self.assertEqual(self.db.execute("SELECT state FROM round_control").fetchone()[0],"open")

    def test_idle_manual_pause_during_countdown(self):
        self.start_idle()
        self.action("pause")
        self.assertFalse(self.watch_tick(50))
        self.assertFalse(self.watch_tick(500))

    def test_idle_without_new_progress_does_not_spend(self):
        self.setup_team()
        self.quiet()
        self.assertFalse(self.watch_tick())
        self.assertFalse(self.watch_tick(58))
        self.assertFalse(self.watch_tick(61))
        self.quiet()
        self.assertFalse(self.watch_tick(180))

    def test_idle_respects_manual_pause(self):
        self.setup_team()
        self.action("pause")
        self.quiet()
        self.assertFalse(self.watch_tick())
        self.assertFalse(self.watch_tick(500))
        self.assertEqual(self.db.execute("SELECT state FROM round_control").fetchone()[0],"paused")

    def test_progress_overdue_then_delivery(self):
        from server import chairs
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.do(self.other,"accept",id=1)
        self.quiet()
        self.assertFalse(self.watch_tick())
        self.assertFalse(self.watch_tick(29))
        self.assertEqual(self.watch_tick(31),[(self.key,)])
        self.assertEqual(self.project()["remaining_reminders"],2)
        self.assertEqual(self.watch_tick(301),[(self.key,)])
        self.quiet()
        self.assertFalse(self.watch_tick(620))
        with self.db:
            result=chairs.operate(self.db,self.room,self.round_id,self.other,
                dict(term=self.term,op="submit",id=1,revision=2,evidence=self.proof(),reason="驗收資料"))
            self.assertIn("已執行",result)
        self.assertEqual(self.watch_tick(),[(self.key,)])
        self.quiet()
        self.assertFalse(self.watch_tick(700))

    def test_failed_online_chair_yields(self):
        self.setup_team()
        self.quiet()
        with self.db:self.db.execute("INSERT INTO turn_results VALUES(?,?,?,?,?)",
            (self.room,self.round_id,self.key,"派送失敗 · 連線或儲存異常",time.time()))
        self.assertFalse(self.watch_tick())
        self.assertEqual(self.watch_tick(62),[(self.other,)])
        self.assertEqual(self.project()["chair"],"B")

    def test_reserve_last_reply(self):
        self.setup_team()
        self.quiet()
        with self.db:self.db.execute("UPDATE discussions SET used=cap-1")
        self.assertFalse(self.watch_tick())
        self.assertFalse(self.watch_tick(400))

    def test_summary_follows_progress_check(self):
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.quiet()
        with self.db:self.db.execute("UPDATE round_control SET auto=1")
        self.assertFalse(self.watch_tick())
        self.assertEqual(self.watch_tick(310),[(self.key,)])
        self.assertEqual(self.db.execute("SELECT state FROM round_control").fetchone()[0],"open")
        self.quiet()
        self.watch_tick(320)
        self.assertEqual(self.db.execute("SELECT state FROM round_control").fetchone()[0],"summary")

    def test_waiting_timer_prevents_extra_chair_call(self):
        self.setup_team()
        self.answer(self.other,'[[WAIT:{"kind":"timer","minutes":30,"reason":"等待資料"}]]')
        with self.db:self.db.execute("DELETE FROM group_turns WHERE member=?",(self.key,))
        self.assertEqual(self.db.execute("SELECT count(*) FROM schedules").fetchone()[0],1)
        self.assertEqual(self.watch_tick(),[(self.other,)])
        self.assertEqual(self.watch_tick(400),[(self.other,)])

    def proof(self,key=None,text="可核對的成果"):
        with self.db:
            n=self.db.execute("INSERT INTO messages(room,id,body) VALUES(?,?,?)",
                              (self.room,"reply:group:"+str(time.time_ns()),text)).lastrowid
            self.db.execute("INSERT INTO group_posts VALUES(?,?)",(n,"A" if key==self.key else "B"))
            self.db.execute("INSERT INTO project_authors VALUES(?,?)",(n,key or self.other))
        return n

    def work(self,key,op,**data):
        from server import chairs
        with self.db:
            return chairs.operate(self.db,self.room,self.round_id,key,dict(term=self.term,op=op,reason="更新",**data))

    def test_task_revision_heartbeat_and_deadline(self):
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.assertIn("已指派",
                      self.duplicate_assignment())
        self.do(self.other,"accept",id=1)
        self.assertIn("版本",self.work(self.other,"progress",id=1,revision=1,percent=20,minutes=15))
        self.assertIn("已執行",self.work(self.other,"progress",id=1,revision=2,percent=20,minutes=15))
        self.assertIn("進度",self.work(self.other,"progress",id=1,revision=3,percent=20,minutes=25))
        self.assertEqual(self.board()["project_state"],"執行中")
        self.assertEqual(self.board()["tasks"][0]["percent"],20)
        self.quiet()
        self.assertFalse(self.watch_tick(305))
        self.assertEqual(self.watch_tick(905),[(self.key,)])

    def duplicate_assignment(self):
        from server import chairs
        with self.db:
            return chairs.operate(self.db,self.room,self.round_id,self.key,
                                  dict(term=self.term,op="assign",member="A",reason=" 進 度 "))

    def test_evidence_and_stale_approval(self):
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.do(self.other,"accept",id=1)
        self.assertIn("原文",self.work(self.other,"submit",id=1,revision=2,evidence=self.round_id))
        n=self.proof()
        self.assertIn("已執行",self.work(self.other,"submit",id=1,revision=2,evidence=n))
        self.assertIn("可核對",self.d.change(dict(op="reviews"))["projects"][self.room]["tasks"][0]["preview"])
        self.assertEqual(self.board()["project_state"],"待審核")
        with self.db:self.db.execute("DELETE FROM messages WHERE seq=?",(n,))
        self.assertIn("核對",self.work(self.key,"approve",id=1,revision=3))
        self.assertIn("已執行",self.work(self.key,"return",id=1,revision=3))
        self.assertIn("已執行",self.work(self.other,"submit",id=1,revision=4,evidence=self.proof(text="可核對的成果第二版")))
        with self.assertRaises(ValueError):
            self.d.change(dict(op="chair_config",room=self.room,term=self.term,goal="完成短片",review=1,revision=3,result="更新",accept=True))
        self.assertIn("已執行",self.work(self.key,"approve",id=1,revision=5))
        self.assertEqual(self.board()["project_state"],"待結案確認")

    def test_paused_discussion_keeps_project_work(self):
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.do(self.other,"accept",id=1)
        self.action("pause")
        board=self.board()
        self.assertEqual(board["project_state"],"執行中")
        self.assertEqual(board["discussion_state"],"已暫停")
        self.quiet()
        self.assertFalse(self.watch_tick(310))

    def test_evidence_outside_group_is_rejected(self):
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.do(self.other,"accept",id=1)
        n=self.proof()
        with self.db:self.db.execute("UPDATE messages SET room=? WHERE seq=?",(self.key,n))
        self.assertIn("原文",self.work(self.other,"submit",id=1,revision=2,evidence=n))
        self.assertEqual(self.project()["tasks"][0]["state"],"執行中")

    def test_closed_project_recovery_and_ack(self):
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.action("end")
        with closing(sqlite3.connect(self.path)) as db:
            group_turns.install(db)
            with db,patch("time.time",return_value=time.time()+310):
                group_turns.settle(db,{k:"online" for k in self.tokens})
        alert=self.d.change(dict(op="reviews"))["projects"][self.room]["alerts"][0]
        self.assertEqual(self.d.snapshot()["review_count"],1)
        self.assertFalse(self.watch_tick(610))
        req=dict(op="chair_config",room=self.room,term=self.term,goal="完成短片",
                 resolve_alert=alert["key"],revision=alert["revision"])
        self.d.change(req)
        with self.assertRaises(ValueError):self.d.change(req)
        self.assertFalse(self.watch_tick(920))
        self.assertEqual(self.d.snapshot()["review_count"],0)
        self.assertEqual(self.project()["tasks"][0]["state"],"待接受")

    def test_scheduled_peer_does_not_block_other_work(self):
        self.setup_team()
        self.do(self.key,"assign",member="A")
        self.answer(self.other,'[[WAIT:{"kind":"timer","minutes":30,"reason":"等候"}]]')
        with self.db:self.db.execute("DELETE FROM group_turns WHERE member=?",(self.key,))
        self.assertCountEqual(self.watch_tick(310),[(self.key,),(self.other,)])
        self.assertEqual(self.db.execute("SELECT count(*) FROM schedules").fetchone()[0],1)
        self.assertEqual(self.project()["remaining_reminders"],2)

    def test_durable_reminder_and_escalation(self):
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.quiet()
        self.assertEqual(self.watch_tick(301),[(self.key,)])
        self.quiet()
        with closing(sqlite3.connect(self.path)) as db:
            group_turns.install(db)
            with db,patch("time.time",return_value=time.time()+610):
                group_turns.settle(db,{k:"online" for k in self.tokens})
        self.assertEqual(self.project()["remaining_reminders"],2)
        self.assertEqual(len(self.project()["alerts"]),1)
        self.assertFalse(self.watch_tick(620))
        self.assertIn("已執行",self.work(self.other,"accept",id=1,revision=1))
        self.assertFalse(self.project()["alerts"])

    def test_project_limit_requires_owner_refill(self):
        from server import chairs
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.quiet()
        with self.db:
            p=chairs.load(self.db,self.room)
            p["dry"]=3
            chairs.save(self.db,self.room,p)
        self.assertFalse(self.watch_tick(305))
        a=self.project()["alerts"][0]
        self.assertTrue(a["refill"])
        self.d.change(dict(op="chair_config",goal="完成短片",room=self.room,term=self.term,
                           resolve_alert=a["key"],revision=a["revision"],refill=True))
        self.assertEqual(self.watch_tick(315),[(self.key,)])
        self.assertEqual(self.project()["remaining_reminders"],2)

    def test_reconnected_assignee_only_once(self):
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.quiet()
        with self.db:group_turns.settle(self.db,{self.key:"online"})
        self.assertEqual(self.watch_tick(),[(self.key,)])
        self.quiet()
        with self.db:group_turns.settle(self.db,{self.key:"online"})
        self.assertFalse(self.watch_tick())

    def test_coalesce_work_across_monitor_restart(self):
        from server import chairs
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.quiet()
        with self.db:
            p=chairs.load(self.db,self.room)
            p["tasks"].append(dict(p["tasks"][0],id=2,title="另一工作"))
            chairs.save(self.db,self.room,p)
        self.assertEqual(self.watch_tick(320),[(self.key,)])
        self.assertEqual(self.project()["remaining_reminders"],2)
        with closing(sqlite3.connect(self.path)) as db,db:
            group_turns.install(db)
            group_turns.settle(db,{k:"online" for k in self.tokens})
            self.assertEqual(db.execute("SELECT count(*) FROM group_turns").fetchone()[0],1)
        self.assertEqual(self.project()["remaining_reminders"],2)

    def flow_action(self,action,**fields):
        p=self.project()
        return self.d.change(dict(op="chair_config",room=self.room,term=p["term"],goal=p["goal"],
                                  flow=action,rev=p["flow_rev"],**fields))

    def test_flow_dependencies_and_unlock(self):
        from server import chairs
        self.setup_team()
        def assign(reason,deps):
            with self.db:
                return chairs.operate(self.db,self.room,self.round_id,self.key,
                        dict(term=self.term,op="assign",member="B",reason=reason,depends=deps,milestone="製作",criteria="可播放"))
        self.assertIn("前置",assign("循環",[1]))
        self.assertIn("已執行",assign("錄音",[]))
        self.assertIn("已執行",assign("混音",[1]))
        self.assertIn("已執行",assign("配樂",[]))
        self.assertIn("狀態",self.work(self.other,"accept",id=2,revision=1))
        self.assertIn("已執行",self.work(self.other,"accept",id=1,revision=1))
        self.assertIn("已執行",self.work(self.other,"submit",id=1,revision=2,evidence=self.proof()))
        self.assertEqual(self.project()["tasks"][1]["state"],"等前置")
        self.assertIn("已執行",self.work(self.key,"approve",id=1,revision=3))
        self.assertEqual(self.board()["flow"]["milestones"]["製作"],[1,2])
        self.assertEqual(next(t for t in self.project()["tasks"] if t["id"]==2)["state"],"待接受")

    def test_card_origin_decision_and_race(self):
        self.setup_team()
        self.do(self.key,"decide",options=["短","長"],risk="用量",recommend=1,why="便宜")
        item=self.d.change(dict(op="reviews"))["cards"][0]
        self.assertIn("便宜",item["detail"])
        self.assertGreater(item["source"],self.round_id)
        query=dict(op="review_context",room=self.room,source=item["source"])
        self.assertIn(item["source"],[m["seq"] for m in self.d.change(query)["rows"]])
        with self.assertRaises(ValueError):self.d.change(dict(query,room="direct:else"))
        self.assertFalse(self.d.snapshot()["review_cards"])
        self.assertEqual(self.d.snapshot(with_reviews=True)["review_cards"][0],item)
        def choose(i):
            try:self.d.change(item["actions"][i][1]);return True
            except ValueError:return False
        with ThreadPoolExecutor(2) as pool:self.assertEqual(sum(pool.map(choose,[0,1])),1)
        data=self.d.change(dict(op="reviews"))
        self.assertEqual(len(data["history"]),1)
        self.assertFalse(data["cards"])

    def test_card_return_feedback_and_missing_source(self):
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.do(self.other,"accept",id=1)
        proof=self.proof()
        self.work(self.other,"submit",id=1,revision=2,evidence=proof)
        card=self.d.change(dict(op="reviews"))["cards"][0]
        self.assertEqual(card["proof"],proof)
        with self.db:self.db.execute("DELETE FROM messages WHERE seq=?",(proof,))
        with self.assertRaises(ValueError):self.d.change(card["actions"][0][1])
        self.d.change(dict(card["actions"][1][1],feedback="補來源"))
        self.assertEqual(self.project()["tasks"][0]["report"],"補來源")
        self.assertEqual(self.d.change(dict(op="reviews"))["history"][0]["feedback"],"補來源")

    def test_card_block_scope(self):
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.assertIn("已執行",self.work(self.key,"assign",member="B"))
        self.work(self.key,"decide",options=["甲","乙"],risk="費用",blocks=[1])
        self.assertIn("等待屋主",self.work(self.other,"accept",id=1,revision=1))
        self.assertIn("已執行",self.work(self.other,"accept",id=2,revision=1))
        self.assertEqual(self.d.change(dict(op="reviews"))["cards"][0]["blocked"],1)

    def test_idle_advice(self):
        from server import review_center
        live=dict(idle=True,discussion_state="open",discussion_status="等待接話",used=8,cap=1000)
        self.assertIn("繼續討論",review_center.advice({},live,{}))
        self.assertIn("手動暫停",review_center.advice({},dict(live,discussion_state="paused"),{}))

    def test_reject_foreign_proof(self):
        self.setup_team()
        with self.db:
            n=self.db.execute("INSERT INTO messages(room,id,body) VALUES('direct:else','hidden','secret')").lastrowid
        self.assertIn("找不到",self.work(self.key,"decide",options=["甲","乙"],risk="費用",proof=n))
        self.assertFalse(self.d.change(dict(op="reviews"))["cards"])

    def test_quiet_room_can_continue_but_pause_wins(self):
        self.setup_team()
        self.quiet()
        with self.db:
            self.db.execute("UPDATE discussions SET used=8,cap=1000")
            self.db.execute("DELETE FROM round_reentry")
        live=self.d.snapshot()["live"][self.room]
        self.assertTrue(live["can_continue"],live)
        self.assertIn("等待接話",live["next_step"])
        self.action("pause")
        live=self.d.snapshot()["live"][self.room]
        self.assertFalse(live["can_continue"])
        self.assertIn("手動暫停",live["next_step"])

    def test_review_hold_does_not_wake(self):
        self.setup_team()
        self.flow_action("budget",limit=1)
        self.work(self.key,"decide",options=["a","b"],risk="none")
        self.quiet()
        self.action("pause")
        c=self.d.change(dict(op="reviews"))["cards"][0]
        self.d.change(c["actions"][0][1],reviewer="Kai")
        self.assertFalse(self.watch_tick())
        self.assertEqual(self.board()["flow"]["budget"],1)
        self.assertEqual(self.d.change(dict(op="reviews"))["history"][0]["actor"],"Kai")

    def test_private_result_follows_approved_event(self):
        from server import tasks
        with patch.object(self.links,"presence",return_value={self.key:"online"}):
            self.d.change(dict(op="task_create",room=self.key,id="task1",title="測試"))
            event=self.db.execute("SELECT event FROM assignments").fetchone()[0]
            tasks.report(self.path,self.key,event,"waiting","核准一次")
            tasks.report(self.path,self.key,event,"waiting","核准一次")
            inbox=self.d.change(dict(op="reviews"))
            self.assertEqual(len(inbox["cards"]),1)
            c=inbox["cards"][0]
            self.assertIn("核准一次",self.db.execute("SELECT body FROM messages WHERE seq=?",(c["source"],)).fetchone()[0])
            self.d.change(c["actions"][0][1])
            with self.assertRaises(ValueError):self.d.change(c["actions"][0][1])
            new=self.db.execute("SELECT event FROM assignments").fetchone()[0]
            tasks.report(self.path,self.key,new,"failed","無連線")
            result=self.d.change(dict(op="reviews"))
            self.assertFalse(result["cards"])
            self.assertIn("無連線",result["history"][0]["status"])
            self.assertEqual(self.db.execute("SELECT event FROM assignments").fetchone()[0],new)

    def test_flow_decision_once(self):
        self.setup_team()
        options=dict(options=["甲","乙"],risk="可能延期")
        self.assertIn("僅主持",self.work(self.other,"decide",**options))
        self.assertIn("已執行",self.work(self.key,"decide",**options))
        r=self.d.change(dict(op="reviews"))["projects"][self.room]
        self.assertEqual(r["request"]["detail"],"可能延期")
        self.flow_action("resolve",key=r["request"]["key"],choice=1)
        with self.assertRaises(ValueError):self.flow_action("resolve",key=r["request"]["key"],choice=0)
        self.assertIn("乙",self.board()["flow"]["decisions"][0]["text"])

    def test_flow_archive_and_reopen(self):
        self.setup_team()
        self.assertIn("缺少",self.work(self.key,"close",lesson="記錄"))
        self.do(self.key,"assign",member="B")
        self.do(self.other,"accept",id=1)
        self.work(self.other,"submit",id=1,revision=2,evidence=self.proof())
        self.work(self.key,"approve",id=1,revision=3)
        self.assertIn("已執行",self.work(self.key,"close",lesson="先核對格式"))
        self.flow_action("resolve",key=self.project()["request"]["key"],choice=0)
        self.assertEqual(self.project()["project_state"],"已封存")
        self.assertFalse(self.watch_tick(350))
        with self.assertRaises(ValueError):self.flow_action("budget",limit=2)
        self.flow_action("reopen")
        self.term=self.project()["term"]
        self.assertEqual(self.board()["flow"]["lessons"],["先核對格式"])
        self.assertEqual(self.board()["flow"]["summary"]["count"],1)

    def test_continuation_budget_and_provenance(self):
        self.setup_team()
        self.flow_action("budget",limit=2)
        self.assertIn("已執行",self.work(self.key,"check",minutes=5))
        self.assertIn("只能",self.work(self.key,"check",minutes=6))
        self.quiet()
        with self.db:self.db.execute("UPDATE discussions SET used=cap")
        self.assertFalse(self.watch_tick(290))
        with closing(sqlite3.connect(self.path)) as db,db,patch("time.time",return_value=time.time()+310):
            group_turns.install(db)
            group_turns.settle(db,{k:"online" for k in self.tokens})
        self.assertEqual(self.board()["flow"]["budget"],1)
        self.reconnect()
        job=self.post(self.tokens[self.key])
        self.assertIn('"system"',job["text"])
        self.assertNotIn('不新增操作授權。", "owner"',job["text"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM group_turns").fetchone()[0],1)
        self.watch_tick(380)
        self.assertEqual(self.board()["flow"]["budget"],1)

    def test_manual_stop_is_final_for_timers(self):
        self.setup_team()
        self.flow_action("budget",limit=3)
        self.work(self.key,"check",minutes=5)
        self.action("end")
        self.assertFalse(self.watch_tick(720))
        self.assertEqual(self.board()["flow"]["budget"],3)
        self.assertFalse(self.board()["flow"]["checkpoint"])

    def test_owner_answer_resumes_once(self):
        self.setup_team()
        self.flow_action("budget",limit=1)
        self.work(self.key,"decide",options=["快速","完整"],risk="風險")
        self.quiet()
        with self.db:self.db.execute("UPDATE discussions SET used=cap")
        self.assertFalse(self.watch_tick())
        self.flow_action("resolve",key=self.project()["request"]["key"],choice=1)
        self.watch_tick()
        self.assertEqual(self.board()["flow"]["budget"],0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM group_turns").fetchone()[0],1)
        self.reconnect()
        self.assertIn("完整",self.post(self.tokens[self.key])["text"])

    def test_repeated_discussion_halts(self):
        from server import project_flow
        self.setup_team()
        with self.db:
            for i in range(3):
                stopped=project_flow.observe(self.db,self.room,self.key,self.round_id,"同樣的發言重複出現")
        self.assertTrue(stopped)
        self.assertEqual(self.board()["flow"]["health"][0],"注意")
        self.flow_action("elect")
        self.assertEqual(self.project()["phase"],"推舉中")

    def test_multi_room_load_and_profile(self):
        self.setup_team()
        self.flow_action("profile",member=self.other,text="驗收影片")
        self.do(self.key,"assign",member="B")
        other=self.d.change(dict(op="group",name="第二專案",members=[self.other,self.key]))["room"]
        self.d.change(dict(op="chair_config",room=other,goal="獨立目標",host=self.key))
        foreign=self.d.snapshot()["projects"][other]
        result=self.d.change(dict(op="project_board",room=other,term=foreign["term"]))
        self.assertEqual(next(t for t in result["flow"]["team"] if t["who"]=="B")["load"],1)
        self.assertNotIn("驗收影片",str(result))

    def test_mcp_chair_to_owner_review(self):
        from server import mcp
        from dataclasses import replace
        events=[]
        def transport(url,body,headers):
            events.append(json.loads(body)["data"]["id"])
            return 202,b""
        self.room="group:room"
        with patch("threading.Thread.start"):
            self.d.change(dict(op="setup_subscription",room=self.key))
        link=self.links.links[self.key]
        self.addCleanup(link.guard.close)
        self.links.links[self.key]=replace(link,transport=transport)
        link.guard.grant={"end":time.time()+3600}
        probe=mcp.Probe(link.path,transport,link.archive)
        self.addCleanup(probe.db.close)
        probe.store,probe.room,probe.guard=self.path,self.key,link.guard
        with probe.db:
            probe.db.execute("INSERT INTO subs VALUES(?,?,?,?)",("https://example.openai.com/test","abc",b"x"*32,time.time()+3600))
        with self.db:
            self.db.execute("UPDATE private_links SET floor=0 WHERE room=?",(self.key,))
            seq=self.db.execute("INSERT INTO messages(id,room,body) VALUES('m','group:room','hello')").lastrowid
            group_turns.enqueue(self.db,self.room,seq,{self.key})
        self.d.change(dict(op="chair_config",room=self.room,host=self.key,goal="核對音檔"))
        self.reconnect()
        msg=probe.rpc("tools/call",dict(name="read_message",arguments=dict(id=events[0])))
        self.assertIn("decide",str(msg))
        op=dict(term=self.project()["term"],op="decide",reason="選擇聲音",options=["A","B"],risk="時程")
        response=probe.rpc("tools/call",dict(name="send_message",arguments=dict(reply_to=events[0],text="決策\n[[TEAM:"+json.dumps(op)+"]]")))
        self.assertFalse(response.get("isError"))
        self.assertEqual(self.project()["request"]["title"],"選擇聲音")

    def test_codex_and_agy_use_same_protocol(self):
        self.setup_team()
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO agy_desktops(room,owner,provider) VALUES(?,'test','codex')",(self.key,))
        self.do(self.key,"assign",member="B",milestone="旁白",criteria="五秒")
        self.do(self.other,"accept",id=1)
        self.assertEqual(self.project()["tasks"][0]["milestone"],"旁白")
        self.assertEqual(self.project()["tasks"][0]["state"],"執行中")

    def test_plan_reject_cycle_older_version_and_foreign_member(self):
        self.setup_team()
        self.do(self.key,"assign",member="B")
        with self.assertRaises(ValueError):self.flow_action("plan",id=1,revision=1,depends=[1])
        self.flow_action("plan",id=1,revision=1,depends=[],criteria="交付檔案")
        with self.assertRaises(ValueError):self.flow_action("plan",id=1,revision=1,depends=[])
        with self.assertRaises(ValueError):self.flow_action("profile",member="direct:outside",text="無")
        self.assertEqual(self.project()["tasks"][0]["criteria"],"交付檔案")

    def exhausted_assignment(self):
        self.setup_team()
        self.flow_action("budget",limit=0,autonomous=True)
        self.quiet()
        with self.db:self.db.execute("UPDATE discussions SET used=cap")
        self.watch_tick(1)
        self.watch_tick(32)
        self.reconnect()
        self.do(self.key,"assign",member="B")
        self.do(self.other,"accept",id=1,minutes=5)
        self.answer(self.key,"等你回報短片成果")
        self.reconnect()
        self.assertEqual(self.db.execute("SELECT used,cap FROM discussions").fetchone(),(3,3))
        self.watch_tick(310)
        self.assertFalse(self.db.execute("SELECT member FROM group_turns").fetchall())
        self.watch_tick(350)
        self.assertEqual(self.db.execute("SELECT member FROM group_turns").fetchall(),[(self.key,)])
        self.reconnect()

    def test_cross_round_assignment_recovers_without_owner(self):
        self.exhausted_assignment()
        self.do(self.key,"call",member="B")
        self.do(self.other,"submit",id=1)
        self.assertEqual(self.project()["tasks"][0]["state"],"待驗收")
        self.assertEqual(self.board()["flow"]["quota"]["remaining"],3)

    def test_cross_round_reminder_once_without_progress(self):
        self.exhausted_assignment()
        self.answer(self.key,"仍然在等待短片")
        self.reconnect()
        seq=self.db.execute("SELECT seq FROM discussions").fetchone()
        for n in range(1,49):
            self.watch_tick(n*3600)
            self.assertFalse(self.db.execute("SELECT member FROM group_turns").fetchall())
        self.assertEqual(self.db.execute("SELECT seq FROM discussions").fetchone(),seq)
        from server import chairs
        self.assertTrue(chairs.load(self.db,self.room)["tasks"][0]["alert"])

    def test_autonomous_round_is_opt_in_and_does_not_loop(self):
        self.setup_team()
        self.quiet()
        with self.db:self.db.execute("UPDATE discussions SET used=cap")
        self.watch_tick(90)
        self.assertEqual(self.db.execute("SELECT seq FROM discussions").fetchone()[0],self.round_id)
        self.flow_action("budget",limit=0,autonomous=True)
        self.watch_tick(100)
        self.watch_tick(131)
        new,cap=self.db.execute("SELECT seq,cap FROM discussions").fetchone()
        self.assertNotEqual(new,self.round_id)
        self.assertLessEqual(cap,3)
        self.assertEqual(self.board()["flow"]["budget"],0)
        self.quiet()
        with self.db:self.db.execute("UPDATE discussions SET used=cap")
        for n in range(48):self.watch_tick(200+n*3600)
        self.assertEqual(self.db.execute("SELECT seq FROM discussions").fetchone()[0],new)

    def test_real_work_quota_and_no_repost_credit(self):
        from server import chairs,project_flow as f
        self.setup_team()
        self.do(self.key,"assign",member="B")
        self.do(self.other,"accept",id=1)
        def spend():
            with self.db:
                p=chairs.load(self.db,self.room)
                f.charge(p,time.time())
                chairs.save(self.db,self.room,p)
        spend()
        self.work(self.other,"progress",id=1,revision=2,percent=20,minutes=5)
        self.assertEqual(self.project()["remaining_reminders"],2)
        self.work(self.other,"submit",id=1,revision=3,evidence=self.proof())
        self.assertEqual(self.project()["remaining_reminders"],3)
        self.work(self.key,"return",id=1,revision=4)
        spend()
        self.assertIn("重複",self.work(self.other,"submit",id=1,revision=5,evidence=self.proof()))
        self.assertEqual(self.project()["remaining_reminders"],2)
        self.work(self.other,"submit",id=1,revision=5,evidence=self.proof(text="重新製作的短片版本"))
        self.work(self.key,"approve",id=1,revision=6)
        self.assertEqual(self.project()["remaining_reminders"],3)
        self.assertEqual(self.board()["flow"]["quota"]["hour"],2)

    def test_block_credit_requires_fresh_proof(self):
        from server import chairs,project_flow as f
        self.setup_team()
        self.do(self.key,"assign",member="B")
        old=self.proof()
        self.work(self.other,"block",id=1,revision=1)
        with self.db:
            p=chairs.load(self.db,self.room)
            f.charge(p,time.time())
            chairs.save(self.db,self.room,p)
        self.assertIn("新依據",self.work(self.other,"accept",id=1,revision=2,evidence=old))
        self.assertEqual(self.project()["remaining_reminders"],2)
        self.assertIn("已執行",self.work(self.other,"accept",id=1,revision=2,evidence=self.proof()))
        self.assertEqual(self.project()["remaining_reminders"],3)

    def test_autonomous_rate_limit_waits_then_recovers(self):
        from server import chairs
        self.setup_team()
        self.flow_action("budget",limit=0,autonomous=True)
        self.quiet()
        with self.db:
            self.db.execute("UPDATE discussions SET used=cap")
            p=chairs.load(self.db,self.room)
            p["wake_times"]=[time.time()]*12
            chairs.save(self.db,self.room,p)
        self.watch_tick(1)
        self.watch_tick(3599)
        self.assertEqual(self.db.execute("SELECT seq FROM discussions").fetchone()[0],self.round_id)
        with closing(sqlite3.connect(self.path)) as db,db,patch("time.time",return_value=time.time()+3601):
            group_turns.settle(db,{k:"online" for k in self.tokens})
        self.assertNotEqual(self.db.execute("SELECT seq FROM discussions").fetchone()[0],self.round_id)

    def test_rolling_caps_survive_earned_progress(self):
        from server import project_flow as f
        p=dict(tasks=[],history=[])
        for h in range(5):
            now=h*3600
            for i in range(12):
                self.assertFalse(f.quota(p,now)["reason"])
                f.charge(p,now)
                f.earned(p,"成果")
            self.assertTrue(f.quota(p,now+3599)["reason"])
        self.assertEqual(f.quota(p,6*3600)["until"],86400)
        self.assertFalse(f.quota(p,86400)["reason"])

    def test_cooldown_restart_and_decision(self):
        from server import chairs,project_flow as f
        self.setup_team()
        self.quiet()
        now=time.time()
        with self.db:
            p=chairs.load(self.db,self.room)
            f.charge(p,now)
            f.signal(p,"檢查")
            chairs.save(self.db,self.room,p)
        self.assertFalse(self.watch_tick(299))
        self.assertEqual(self.watch_tick(301),[(self.key,)])
        self.quiet()
        with self.db:
            p=chairs.load(self.db,self.room)
            f.signal(p,"檢查")
            chairs.save(self.db,self.room,p)
        self.assertFalse(self.watch_tick(1199))
        self.assertEqual(self.watch_tick(1202),[(self.key,)])
        self.quiet()
        self.assertFalse(self.watch_tick(90000))
        self.assertEqual(self.project()["remaining_reminders"],0)
        self.work(self.key,"decide",options=["甲","乙"],risk="費用")
        self.flow_action("resolve",key=self.project()["request"]["key"],choice=0)
        self.assertEqual(self.project()["remaining_reminders"],3)

    def test_autonomy_cannot_override_manual_controls(self):
        self.setup_team()
        self.flow_action("budget",limit=0,autonomous=True)
        self.action("end")
        self.quiet()
        self.watch_tick(1)
        self.watch_tick(3600)
        self.assertEqual(self.db.execute("SELECT state FROM round_control").fetchone()[0],"ended")
        self.flow_action("budget",limit=2)
        self.assertFalse(self.board()["flow"]["autonomous"])
        with self.assertRaises(ValueError):self.flow_action("budget",limit=1,autonomous=True)

    def test_budget_is_not_agent_controlled(self):
        self.setup_team()
        self.assertIn("不支援",self.work(self.key,"budget",limit=6))
        with self.assertRaises(ValueError):self.flow_action("budget",limit=7)
        self.assertIn("已執行",self.work(self.key,"check",minutes=5))
        self.quiet()
        with self.db:self.db.execute("UPDATE discussions SET used=cap")
        self.assertFalse(self.watch_tick(350))
        self.assertEqual(self.db.execute("SELECT seq FROM discussions").fetchone()[0],self.round_id)

    def test_simulated_long_idle_does_not_chain(self):
        self.setup_team()
        self.flow_action("budget",limit=6)
        self.work(self.key,"check",minutes=5)
        self.quiet()
        with self.db:self.db.execute("UPDATE discussions SET used=cap")
        self.watch_tick(301)
        self.quiet()
        for i in range(48):self.watch_tick(3600*(i+1))
        self.assertEqual(self.db.execute("SELECT count(*) FROM messages WHERE id LIKE 'reply:group:project:%'").fetchone()[0],1)
        self.assertEqual(self.board()["flow"]["budget"],5)
