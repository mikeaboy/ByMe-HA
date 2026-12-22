import base64
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import time
import unittest
from uuid import uuid4
from unittest.mock import patch

from server import Devices,make_server
from server.activity import GROUP_TIMEOUT_SECONDS
from server.subscriptions import Subscriptions
from resident_peer import Peers


class PublicPeer(Peers):
    def http(self,path,body=None,headers=None,expected=200):
        return super().http(path,body,{"Host":self.host,"X-Forwarded-Proto":"https",**(headers or {})},expected)


class PrivateLinks(unittest.TestCase):
    def test_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            host="byme.example.invalid"
            devices=Devices(root/"devices.sqlite")
            token=devices.redeem(devices.invite())["token"]
            with make_server(root/"messages.sqlite",devices,{},tunnel_host=host,tunnel_port=0) as server:
                directory=server.directory
                def add(name):
                    t=directory.change(dict(op="invite"))["ticket"]
                    return directory.change(dict(op="admit",ticket=t,card=dict(ticket=t,name=name,icon="a")))["room"]
                room=add("A")
                other=add("B")
                key=room.split(":")[1]
                p=PublicPeer([SimpleNamespace(key=key)])
                p.host=host
                p.rpc=server
                block=threading.Event()
                resume=threading.Event()
                blocked=threading.Event()
                def transport(url,body,headers):
                    result=p.receive(url,body,headers)
                    if block.is_set() and url==p.urls[key2]:
                        block.clear()
                        blocked.set()
                        resume.wait(7)
                    return result
                links=Subscriptions(directory,host,transport)
                worker=threading.Thread(target=server.serve_forever,args=(.02,))
                worker.start()
                try:
                    def api(path,body=None):
                        return json.loads(p.http("/v1/"+path,json.dumps(body) if body else None,
                            {"Authorization":"Bearer "+token,"Content-Type":"application/json","X-ByMe-Group":"turns"})[1])
                    def send(text,target=room):
                        api("messages",dict(room=target,body=text,id=str(uuid4())))
                    send("before")
                    setup=api("directory",dict(op="setup_subscription",room=room))
                    link=links.links[room]
                    server.bindings={key:link}
                    self.assertEqual(setup["endpoint"],"https://"+host+link.route)
                    p.http(link.route,expected=401)
                    with patch.object(link.guard,"pair",return_value=setup["pin"]):
                        p.authorize(key)
                    self.assertEqual(api("directory")["presence"][room],"inviting")
                    other_setup=api("directory",dict(op="setup_subscription",room=other))
                    self.assertNotEqual(setup["endpoint"],other_setup["endpoint"])
                    server.bindings[other.split(":")[1]]=links.links[other]
                    p.call(other.split(":")[1],"ping",{},as_key=key,expected=401)
                    url=p.urls[key]
                    sub=dict(name="message.created",arguments={"room":"private"},
                        delivery=dict(mode="webhook",url=url,secret="whsec_"+base64.b64encode(p.keys[url]).decode()))
                    self.assertIn("error",p.call(key,"events/subscribe",dict(sub,arguments={"room":"demo"})))
                    self.assertIn("result",p.call(key,"events/subscribe",sub))
                    self.assertEqual(api("directory")["presence"][room],"online")
                    p.tool(key,"record_activity",run_id="r1",phase="started",summary="測試摘要")
                    status=api("directory")["live"]
                    self.assertEqual(status[room]["label"],"處理中")
                    self.assertNotIn("測試摘要",str(status))
                    self.assertEqual(status[other]["label"],"等待授權")
                    def history(k):
                        return api("directory",dict(op="activity",room=k))["events"]
                    self.assertTrue(any(x["summary"]=="測試摘要" for x in history(room)))
                    self.assertEqual(history(other),[])
                    send("hidden",other)
                    from server import chat_content as media
                    from PIL import Image
                    picture=media.image_data(Image.new("RGB",(40,40),"red"))
                    send(media.pack("hello",picture))
                    mid=p.events[key].get(timeout=4)
                    blocks=p.tool(key,"read_message",id=mid)["content"]
                    self.assertEqual(blocks[1]["data"],picture)
                    self.assertEqual(json.loads(blocks[0]["text"])["message"],"hello")
                    self.assertEqual(json.loads(blocks[0]["text"])["sender_role"],"owner")
                    self.assertEqual(api("directory")["live"][room]["label"],"已讀取")
                    from server.activity import current
                    self.assertEqual(current(link,time.time()+100)["label"],"暫無新進度")
                    p.tool(key,"send_image",reply_to=mid,caption="reply",data=picture)
                    self.assertEqual(api("directory")["live"][room]["label"],"已回覆")
                    for _ in range(40):
                        rows=api("messages?after=0")
                        if rows[-1]["body"].startswith("reply"):break
                        time.sleep(.05)
                    self.assertEqual((rows[-1]["room"],media.split(rows[-1]["body"])[0]),(room,"reply"))
                    self.assertTrue(p.events[key].empty())
                    # Two AI accounts, a third excluded member, and a retry of the same post.
                    import queue
                    key2=other.split(":")[1]
                    p.urls[key2]="https://chatgpt.com/test-only/"+key2
                    p.keys[p.urls[key2]]=b"z"*32
                    p.events[key2]=queue.Queue()
                    p.authorize(key2)
                    second=dict(sub,delivery=dict(mode="webhook",url=p.urls[key2],
                        secret="whsec_"+base64.b64encode(p.keys[p.urls[key2]]).decode()))
                    self.assertIn("result",p.call(key2,"events/subscribe",second))
                    solo=api("directory",dict(op="group",name="Solo",members=[room]))["room"]
                    send("before join",solo)
                    only=p.events[key].get(timeout=4)
                    p.tool(key,"read_message",id=only)
                    p.tool(key,"send_message",reply_to=only,text="solo response")
                    self.assertTrue(p.events[key2].empty())
                    def member(op):
                        api("directory",dict(op=op,room=solo,member=other))
                    member("group_add")
                    send("after join",solo)
                    a,b=[p.events[k].get(timeout=4) for k in (key,key2)]
                    text=str(p.tool(key2,"read_message",id=b))
                    self.assertIn("after join",text)
                    self.assertNotIn("before join",text)
                    member("group_remove")
                    member("group_add")
                    self.assertTrue(p.tool(key2,"read_message",id=b)["isError"])
                    self.assertTrue(p.tool(key2,"send_message",reply_to=b,text="stale")["isError"])
                    p.tool(key,"read_message",id=a)
                    p.tool(key,"send_message",reply_to=a,text="remaining")
                    self.assertEqual(api("directory")["live"][solo]["used"],1)
                    def assign():
                        payload=dict(op="task_create",room=room,id=str(uuid4()),title="整理摘要")
                        api("directory",payload)
                        api("directory",payload)
                        return p.events[key].get(timeout=4)
                    def current_task():
                        return api("directory",dict(op="tasks",room=room))["tasks"][0]
                    def update(k,event,state):
                        return p.tool(k,"update_task",id=event,state=state,note="測試內容")
                    job=assign()
                    self.assertIn("update_task",[x["name"] for x in p.call(key,"tools/list",{})["result"]["tools"]])
                    self.assertEqual(len(api("directory",dict(op="tasks",room=room))["tasks"]),1)
                    self.assertTrue(update(key,job,"working")["isError"])
                    self.assertIn("整理摘要",str(p.tool(key,"read_message",id=job)))
                    self.assertTrue(update(key2,job,"done")["isError"])
                    self.assertFalse(update(key,job,"working")["isError"])
                    self.assertFalse(update(key,job,"waiting")["isError"])
                    self.assertTrue(update(key,job,"done")["isError"])
                    api("directory",dict(op="task_approve",room=room,id=current_task()["id"],event=job))
                    nxt=p.events[key].get(timeout=4)
                    self.assertTrue(update(key,job,"done")["isError"])
                    p.tool(key,"read_message",id=nxt)
                    self.assertFalse(update(key,nxt,"done")["isError"])
                    self.assertEqual(current_task()["state"],"done")
                    job=assign()
                    p.tool(key,"read_message",id=job)
                    self.assertFalse(update(key,job,"waiting")["isError"])
                    stale=dict(op="task_approve",room=room,id=current_task()["id"],event=job)
                    api("directory",dict(op="task_cancel",room=room,id=current_task()["id"],event=job))
                    with self.assertRaises(ValueError):directory.change(stale)
                    self.assertTrue(p.tool(key,"read_message",id=job)["isError"])
                    self.assertTrue(update(key,job,"done")["isError"])
                    self.assertEqual(current_task()["state"],"cancelled")
                    p.events[key].get(timeout=4)
                    directory.restrict(room,True)
                    self.assertIn(room,directory.snapshot()["chat_only"])
                    with self.assertRaises(ValueError):
                        directory.change(dict(op="task_create",room=room,id=str(uuid4()),title="blocked"))
                    directory.restrict(room,False)
                    third=add("C")
                    group=api("directory",dict(op="group",name="AB",members=[room,other]))["room"]
                    outside=api("directory",dict(op="group",name="BC",members=[other,third]))["room"]
                    send("other group",outside)
                    isolated=p.events[key2].get(timeout=4)
                    self.assertTrue(p.events[key].empty())
                    def header(result):
                        return json.loads(result["content"][0]["text"].split("\n")[1])
                    bc=header(p.tool(key2,"read_message",id=isolated))
                    self.assertEqual(bc["members"],["B","C"])
                    self.assertEqual(bc["subscribed_at_send"],["B"])
                    self.assertEqual(bc["you"],"B")
                    p.tool(key2,"send_message",reply_to=isolated,text="BC only")
                    p.http("/v1/messages",json.dumps(dict(room=group,body="legacy",id=str(uuid4()))),{"Authorization":"Bearer "+token,"Content-Type":"application/json"})
                    post=dict(room=group,body=media.pack("@A group question",media.file_data("a.txt",b"abc"*30000)),id=str(uuid4()))
                    for _ in range(2):api("messages",post)
                    first,last=key,key2
                    event=p.events[first].get(timeout=4)
                    event2=p.events[last].get(timeout=4)
                    self.assertTrue(p.events[first].empty() and p.events[last].empty())
                    self.assertEqual(api("directory")["live"][group]["cap"],10)
                    time.sleep(.2)
                    result=p.tool(first,"read_message",id=event)
                    ab=header(result)
                    self.assertEqual(ab["members"],["A","B"])
                    self.assertEqual(ab["subscribed_at_send"],["A","B"])
                    self.assertEqual(ab["you"],"A")
                    self.assertNotIn("direct:",str(ab))
                    text=str(result)
                    live=api("directory")["live"][group]
                    self.assertIn("已讀取",str(live))
                    self.assertIn("group question",text)
                    self.assertIn(event,text)
                    self.assertNotIn("reply_to_seq",text)
                    self.assertIn("群聊已讀取",[e["phase"] for e in history("direct:"+first)])
                    self.assertTrue(p.tool(first,"send_message",reply_to="123",text="invalid")["isError"])
                    self.assertTrue(any(e["phase"].startswith("回覆遭拒") for e in history("direct:"+first)))
                    self.assertIn("abc"*30000,text)
                    self.assertIn("等待讀取",str(live))
                    for secret in ("other group","hidden","hello","legacy"):
                        self.assertNotIn(secret,text)
                    self.assertTrue(p.events[last].empty())
                    p.tool(first,"send_file",reply_to=event,caption="first answer",filename="notes.txt",encoding="utf8",data="file reply")
                    result=p.tool(last,"read_message",id=event2)
                    self.assertEqual(header(result)["members"],ab["members"])
                    self.assertEqual(header(result)["you"],"B")
                    text=str(result)
                    self.assertIn("first answer",text)
                    self.assertIn("首次回覆",text)
                    self.assertNotIn("[[PASS]]",text)
                    self.assertIn("file reply",text)
                    self.assertIn("group question",text)
                    p.tool(last,"send_message",reply_to=event2,text="next answer")
                    time.sleep(.8)
                    rows=api("messages?after=0")
                    self.assertEqual([x["room"] for x in rows if "answer" in x["body"]],[group,group])
                    self.assertTrue(any("!notes.txt|" in x["body"] and x["room"]==group for x in rows))
                    follow=p.events[first].get(timeout=4)
                    api("directory",dict(op="group_rules",room=group,previous="",rules="自由接話"))
                    follow_result=p.tool(first,"read_message",id=follow)
                    self.assertEqual(header(follow_result)["owner_rules"],"自由接話")
                    follow_text=str(follow_result)
                    self.assertIn("resident",follow_text)
                    self.assertEqual(header(follow_result)["continuation_of"],next(x["seq"] for x in rows if "next answer" in x["body"]))
                    self.assertIn("continuation_of",follow_text)
                    self.assertNotIn("每個新事件請自然回覆",follow_text)
                    self.assertIn("next answer",follow_text)
                    self.assertIn("[[PASS]]",follow_text)
                    self.assertEqual(api("directory")["live"][group]["used"],2)
                    # Expired peer replies cannot slip in before the timeout worker runs.
                    import sqlite3
                    from contextlib import closing
                    with closing(sqlite3.connect(links.store)) as db,db:
                        db.execute("UPDATE group_turns SET deadline=? WHERE event=?",(time.time()-1,follow))
                        from server import group_turns
                        self.assertFalse(group_turns.publish(db,"direct:"+first,follow,"expired peer"))
                        db.execute("UPDATE group_turns SET deadline=? WHERE event=?",(time.time()+90,follow))
                    send("new input",group)
                    self.assertTrue(p.tool(first,"send_message",reply_to=follow,text="old")["isError"])
                    self.assertEqual(api("directory")["live"][group]["used"],0)
                    def limit(value):
                        api("directory",dict(op="group_limit",room=group,limit=value))
                    limit(1)
                    a,b=[p.events[k].get(timeout=4) for k in (key,key2)]
                    for k,mid in [(key,a),(key2,b)]:
                        self.assertIn("new input",str(p.tool(k,"read_message",id=mid)))
                    from concurrent.futures import ThreadPoolExecutor
                    with ThreadPoolExecutor(2) as pool:
                        answers=list(pool.map(lambda pair:p.tool(pair[0],"send_message",reply_to=pair[1],text="race"),[(key,a),(key2,b)]))
                    self.assertEqual(sum(not item.get("isError") for item in answers),1)
                    self.assertEqual(sum("race" in x["body"] for x in api("messages?after=0")),1)
                    self.assertEqual(api("directory")["live"][group]["used"],1)
                    limit(7)
                    send("@A keep talking",group)
                    previous_seq=None
                    for n in range(7):
                        k=(key,key2)[n%2]
                        message=p.events[k].get(timeout=4)
                        data=header(p.tool(k,"read_message",id=message))
                        self.assertEqual(data["mode_settings"]["mode"],"free")
                        if n>=2:self.assertEqual(data["continuation_of"],previous_seq)
                        self.assertNotIn("isError",p.tool(k,"send_message",reply_to=message,text=f"turn {n}"))
                        self.assertTrue(p.tool(k,"send_message",reply_to=message,text="duplicate")["isError"])
                        previous_seq=api("messages?after=0")[-1]["seq"]
                        self.assertEqual(api("directory")["live"][group]["used"],n+1)
                    time.sleep(.6)
                    self.assertTrue(p.events[key].empty() and p.events[key2].empty())
                    limit(0)
                    send("paused",group)
                    time.sleep(.5)
                    self.assertTrue(p.events[key].empty() and p.events[key2].empty())
                    limit(None)
                    send("pass round",group)
                    for k in (key,key2):
                        mid=p.events[k].get(timeout=4)
                        p.tool(k,"read_message",id=mid)
                        p.tool(k,"send_message",reply_to=mid,text="[[PASS]]")
                    self.assertEqual(api("directory")["live"][group]["used"],0)
                    self.assertFalse(any("[[PASS]]" in row["body"] for row in api("messages?after=0")))
                    # Simulate the first resident missing the deadline without sleeping 90 s.
                    import sqlite3
                    from contextlib import closing
                    send("timeout round",group)
                    missed=key
                    skipped=p.events[missed].get(timeout=4)
                    next_key=key2
                    turn=p.events[next_key].get(timeout=4)
                    time.sleep(.2)
                    with closing(sqlite3.connect(links.store)) as db,db:
                        db.execute("UPDATE group_turns SET deadline=? WHERE event=?",(time.time()-1,skipped))
                    time.sleep(.65)
                    self.assertIn("未讀取（逾時）",api("directory")["live"][group]["detail"])
                    self.assertIn("群聊未讀取（逾時）",[e["phase"] for e in history("direct:"+missed)])
                    p.tool(missed,"read_message",id=skipped)
                    content=p.tool(next_key,"read_message",id=turn)["content"]
                    self.assertEqual(len(content),1)
                    self.assertIn("timeout round",content[0]["text"])
                    # First read just before the original deadline must still allow a reply.
                    with closing(sqlite3.connect(links.store)) as db,db:
                        db.execute("UPDATE group_turns SET deadline=? WHERE event=?",(time.time()-.1,turn))
                        db.execute("UPDATE turn_results SET ended=? WHERE room=?",(time.time()-31,group))
                    time.sleep(.9)
                    live=api("directory")["live"][group]
                    self.assertEqual(live["label"],"已讀取")
                    self.assertNotIn("逾時",live.get("detail",""))
                    with closing(sqlite3.connect(links.store)) as db:
                        self.assertGreater(db.execute("SELECT deadline FROM group_turns WHERE event=?",(turn,)).fetchone()[0],time.time()+80)
                    # One resident can respond in a group even during a stalled DM delivery.
                    block.set()
                    send("private stall",other)
                    private_event=p.events[next_key].get(timeout=4)
                    self.assertTrue(blocked.wait(1))
                    try:
                        self.assertIn("timeout round",str(p.tool(next_key,"read_message",id=turn)))
                        self.assertNotIn("isError",p.tool(next_key,"send_message",reply_to=turn,text="take over"))
                        self.assertFalse(resume.is_set())
                    finally:resume.set()
                    self.assertIn("private stall",str(p.tool(next_key,"read_message",id=private_event)))
                    time.sleep(.8)
                    self.assertIn("take over",api("messages?after=0")[-1]["body"])
                    # Standalone group, no concurrent private message. Age reads instead of waiting.
                    from server import mcp
                    send("isolated",group)
                    ids={k:p.events[k].get(timeout=4) for k in (key,key2)}
                    expired_read = mcp.iso(time.time() - GROUP_TIMEOUT_SECONDS - 10)
                    for k,mid in ids.items():
                        p.tool(k,"read_message",id=mid)
                        session=links.links["direct:"+k].path
                        with closing(sqlite3.connect(session)) as db,db:
                            db.execute("UPDATE trace SET at=? WHERE op='read' AND ref=?",(expired_read,mid))
                    bad=p.call(key,"tools/call",dict(name="send_message",arguments=dict(reply_to=ids[key],text="")))
                    self.assertIn("error",bad)
                    with closing(sqlite3.connect(links.store)) as db,db:
                        db.execute("UPDATE group_turns SET deadline=1 WHERE room=?",(group,))
                    time.sleep(.85)
                    detail=api("directory")["live"][group]["detail"]
                    self.assertIn("回覆格式錯誤",detail)
                    self.assertIn("未收到對應回覆請求",detail)
                    with closing(sqlite3.connect(links.store)) as db:
                        prior=db.execute("SELECT seq FROM group_turns WHERE event=?",(skipped,)).fetchone()[0]
                        self.assertEqual(db.execute("SELECT used FROM previous_rounds WHERE seq=?",(prior,)).fetchone(),(1,))
                    self.assertNotIn("isError",p.tool(missed,"send_message",reply_to=skipped,text="late"))
                    with closing(sqlite3.connect(links.store)) as db:
                        self.assertEqual(db.execute("SELECT used FROM previous_rounds WHERE seq=?",(prior,)).fetchone(),(2,))
                        self.assertFalse(db.execute("SELECT 1 FROM group_turns WHERE seq=?",(prior,)).fetchone())
                    self.assertIn("補回",api("messages?after=0")[-1]["body"])
                    self.assertEqual(api("directory")["live"][group]["used"],0)
                    self.assertTrue(p.tool(missed,"send_message",reply_to=skipped,text="duplicate")["isError"])
                    send("prior",group)
                    a,b=[p.events[k].get(timeout=4) for k in (key,key2)]
                    send("fresh input",group)
                    fresh=[p.events[k].get(timeout=4) for k in (key,key2)]
                    self.assertNotIn("fresh input",str(p.tool(key,"read_message",id=a)))
                    with closing(sqlite3.connect(links.store)) as db,db:
                        db.execute("UPDATE group_turns SET deadline=? WHERE event=?",(-time.time()+1,a))
                    self.assertTrue(p.tool(key,"send_message",reply_to=a,text="expired")["isError"])
                    limit(0)
                    self.assertTrue(p.tool(key2,"read_message",id=b)["isError"])
                    limit(None)
                    send("write failure",group)
                    for k in (key,key2):
                        event=p.events[k].get(timeout=4)
                        p.tool(k,"read_message",id=event)
                        if k==key:
                            with patch("server.group_turns.publish",side_effect=sqlite3.OperationalError("test")):
                                self.assertTrue(p.tool(k,"send_message",reply_to=event,text="retry")["isError"])
                            self.assertIn("回覆寫入失敗",[e["phase"] for e in history(room)])
                        p.tool(k,"send_message",reply_to=event,text="retry" if k==key else "[[PASS]]")
                    limit(7)
                    links.close()
                    links=Subscriptions(directory,host,p.receive)
                    server.bindings[key]=links.links[room]
                    self.assertEqual(api("directory")["live"][group]["limit"],7)
                    self.assertEqual(api("directory")["presence"][room],"online")
                    self.assertIn("已回覆",[x["phase"] for x in history(room)])
                    self.assertNotIn("hello",str(history(room)))
                    links.clear_messages(room)
                    self.assertNotIn("測試摘要",str(history(room)))
                    p.call(key,"events/unsubscribe",sub)
                    self.assertEqual(api("directory")["presence"][room],"offline")
                    send("while unsubscribed")
                    p.call(key,"events/subscribe",sub)
                    send("after resubscribe")
                    again=p.events[key].get(timeout=4)
                    self.assertIn("after resubscribe",str(p.tool(key,"read_message",id=again)))
                    api("directory",dict(op="disconnect_subscription",room=room))
                    p.http(link.route,expected=404)
                    self.assertIn(room,api("directory")["cards"])
                    self.assertEqual(history(room)[0]["phase"],"撤銷授權")
                    api("directory",dict(op="unlink",room=other))
                    self.assertNotIn(other,links.links)
                finally:
                    server.shutdown()
                    worker.join()
                    links.close()


class ReplyBudget(unittest.TestCase):
    def test_modes_and_skip(self):
        import sqlite3,json
        from contextlib import closing
        from server import group_turns as turns
        from server.directory import DEFAULT
        with closing(sqlite3.connect(":memory:")) as db,db:
            turns.install(db)
            db.executescript("""
                CREATE TABLE messages(seq INTEGER PRIMARY KEY,id TEXT,room TEXT,body TEXT);
                CREATE TABLE cards(room TEXT,name TEXT);
                CREATE TABLE private_links(room TEXT,floor INTEGER);
                INSERT INTO cards VALUES('a','A'),('b','B'),('c','C');
                INSERT INTO private_links VALUES('a',0),('b',0),('c',0);
            """)
            room="group:room"
            def begin(**options):
                db.execute("INSERT OR REPLACE INTO chat_modes VALUES(?,?)",(room,json.dumps(dict(DEFAULT,**options))))
                seq=db.execute("INSERT INTO messages(room,body) VALUES(?,?)",(room,"new")).lastrowid
                turns.enqueue(db,room,seq,set("abc"))
            for mode,count in [("free",15),("discussion",5),("individual",3)]:
                begin(mode=mode,parallel=False)
                for i in range(count):
                    jobs=turns.ready_jobs(db)
                    self.assertEqual(len(jobs),1)
                    _,_,key,event,_=jobs[0]
                    if not i:
                        with self.assertRaises(turns.ReplyRequired):turns.publish(db,key,event,"[[PASS]]")
                    self.assertTrue(turns.publish(db,key,event,str(i)))
                self.assertFalse(turns.ready_jobs(db))
            begin(reset=False,skip=True,late=False)
            self.assertEqual(db.execute("SELECT used FROM discussions").fetchone()[0],3)
            jobs=turns.ready_jobs(db)
            self.assertEqual(len(jobs),3)
            self.assertTrue(turns.publish(db,jobs[0][2],jobs[0][3],"[[PASS]]"))
            db.execute("UPDATE group_turns SET deadline=1")
            self.assertFalse(turns.publish(db,jobs[1][2],jobs[1][3],"late"))

    def test_default_cap_and_new_user_message(self):
        import sqlite3
        from contextlib import closing
        from server import group_turns as turns
        with closing(sqlite3.connect(":memory:")) as db,db:
            turns.install(db)
            db.executescript("""
                CREATE TABLE messages(seq INTEGER PRIMARY KEY,id TEXT,room TEXT,body TEXT);
                CREATE TABLE cards(room TEXT,name TEXT);
                CREATE TABLE private_links(room TEXT,floor INTEGER);
                INSERT INTO cards VALUES('a','A'),('b','B');
                INSERT INTO private_links VALUES('a',0),('b',0);
            """)
            room="group:room"
            for cycle in range(2):
                seq=db.execute("INSERT INTO messages(room,body) VALUES(?,?)",(room,"new")).lastrowid
                turns.enqueue(db,room,seq,{"a","b","outside"})
                self.assertEqual(db.execute("SELECT cap,used FROM discussions").fetchone(),(10,0))
                for n in range(10):
                    key,event=db.execute("SELECT member,event FROM group_turns ORDER BY n LIMIT 1").fetchone()
                    self.assertTrue(turns.publish(db,key,event,str(n)))
                    self.assertFalse(turns.publish(db,key,event,str(n)))
                self.assertEqual(db.execute("SELECT used FROM discussions").fetchone()[0],10)
                self.assertFalse(db.execute("SELECT 1 FROM group_turns").fetchone())

    def test_lounge_roster_updates_before_first_reply(self):
        import sqlite3
        from contextlib import closing
        from server import group_turns as turns
        with closing(sqlite3.connect(":memory:")) as db,db:
            turns.install(db)
            db.executescript("""
                CREATE TABLE messages(seq INTEGER PRIMARY KEY,id TEXT,room TEXT,body TEXT);
                CREATE TABLE cards(room TEXT,name TEXT);
                CREATE TABLE circles(room TEXT,name TEXT);
                INSERT INTO cards VALUES('one','蝦米'),('two','Nakul'),('three','安靜住戶');
                INSERT INTO messages VALUES(1,'post','group:room','誰在群裡？');
            """)
            turns.enqueue(db,"group:room",1,{"one","two"})
            mid=db.execute("SELECT event FROM group_turns WHERE member='one'").fetchone()[0]
            def roster():
                text=turns.context(db,"group:room",0,1,"蝦米",mid)
                return json.loads(text.split("\n")[1])
            self.assertEqual(set(roster()["members"]),{"蝦米","Nakul","安靜住戶"})
            self.assertEqual(set(roster()["subscribed_at_send"]),{"蝦米","Nakul"})
            db.execute("DELETE FROM cards WHERE room='two'")
            self.assertNotIn("Nakul",str(roster()))

    def test_long_round_and_rejoin(self):
        import sqlite3
        from contextlib import closing
        from server import group_turns as turns
        with closing(sqlite3.connect(":memory:")) as db,db:
            turns.install(db)
            turns.install(db)
            db.executescript("""
                CREATE TABLE messages(seq INTEGER PRIMARY KEY,id TEXT,room TEXT,body TEXT);
                CREATE TABLE cards(room TEXT,name TEXT);
                CREATE TABLE circles(room TEXT,name TEXT,members TEXT);
                CREATE TABLE private_links(room TEXT,floor INTEGER);
                INSERT INTO private_links VALUES('a',0),('b',0);
                INSERT INTO cards VALUES('a','A'),('b','B');
                INSERT INTO circles VALUES('group:g','G','["a","b"]');
                INSERT INTO messages VALUES(1,'post','group:g','owner question');
            """)
            room="group:g"
            turns.enqueue(db,room,1,{"a","b"})
            def event(k):
                return db.execute("SELECT event FROM group_turns WHERE member=?",(k,)).fetchone()[0]
            self.assertTrue(turns.publish(db,"a",event("a"),"first"))
            self.assertTrue(turns.publish(db,"b",event("b"),"anchor"))
            mid=event("a")
            for n in range(40):
                seq=db.execute("INSERT INTO messages(room,body) VALUES(?,?)",(room,"x"*4900)).lastrowid
                db.execute("INSERT INTO group_sources VALUES(?,1)",(seq,))
                db.execute("INSERT INTO group_posts VALUES(?,?)",(seq,"B"))
            text=turns.context(db,room,0,1,"A",mid)
            self.assertLess(len(text),120000)
            self.assertIn("owner question",text)
            self.assertIn("anchor",text)
            self.assertEqual(json.loads(text.splitlines()[1])["continuation_of"],3)
            ids=[json.loads(line)[0] for line in text.splitlines()[2:]]
            self.assertEqual(ids,sorted(ids))
            db.execute("INSERT INTO join_points VALUES(?,?,?)",(room,"a",seq))
            self.assertIsNone(turns.active_turn(db,"a",mid))
            self.assertFalse(turns.publish(db,"a",mid,"stale"))
