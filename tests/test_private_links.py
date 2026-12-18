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
                links=Subscriptions(directory,host,p.receive)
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
                    self.assertEqual(blocks[0]["text"],"hello")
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
                    third=add("C")
                    group=api("directory",dict(op="group",name="AB",members=[room,other]))["room"]
                    outside=api("directory",dict(op="group",name="BC",members=[other,third]))["room"]
                    send("other group",outside)
                    isolated=p.events[key2].get(timeout=4)
                    self.assertTrue(p.events[key].empty())
                    p.tool(key2,"read_message",id=isolated)
                    p.tool(key2,"send_message",reply_to=isolated,text="BC only")
                    p.http("/v1/messages",json.dumps(dict(room=group,body="legacy",id=str(uuid4()))),{"Authorization":"Bearer "+token,"Content-Type":"application/json"})
                    post=dict(room=group,body=media.pack("group question",media.file_data("a.txt",b"abc"*30000)),id=str(uuid4()))
                    for _ in range(2):api("messages",post)
                    time.sleep(.7)
                    order=[k for k in (key,key2) if not p.events[k].empty()]
                    self.assertEqual(len(order),1)
                    first=order[0]
                    last=key if first==key2 else key2
                    event=p.events[first].get(timeout=2)
                    text=str(p.tool(first,"read_message",id=event))
                    live=api("directory")["live"][group]
                    self.assertEqual(live["member"],"direct:"+first)
                    self.assertEqual(live["label"],"已讀取")
                    self.assertIn("group question",text)
                    self.assertIn(event,text)
                    self.assertNotIn("reply_to_seq",text)
                    self.assertIn("群聊已讀取",[e["phase"] for e in history("direct:"+first)])
                    self.assertTrue(p.tool(first,"send_message",reply_to="123",text="invalid")["isError"])
                    self.assertTrue(any(e["phase"].startswith("回覆遭拒") for e in history("direct:"+first)))
                    self.assertIn("abc"*30000,text)
                    self.assertIn("排隊中",live["detail"])
                    for secret in ("other group","hidden","hello","legacy"):
                        self.assertNotIn(secret,text)
                    send("new input",group)
                    self.assertTrue(p.events[last].empty())
                    p.tool(first,"send_file",reply_to=event,caption="first answer",filename="notes.txt",encoding="utf8",data="file reply")
                    event2=p.events[last].get(timeout=4)
                    text=str(p.tool(last,"read_message",id=event2))
                    self.assertIn("first answer",text)
                    self.assertIn("file reply",text)
                    self.assertIn("new input",text)
                    p.tool(last,"send_message",reply_to=event2,text="next answer")
                    time.sleep(.8)
                    rows=api("messages?after=0")
                    self.assertEqual([x["room"] for x in rows if "answer" in x["body"]],[group,group])
                    self.assertTrue(any("!notes.txt|" in x["body"] and x["room"]==group for x in rows))
                    for _ in range(2):
                        for attempt in range(100):
                            jobs=[k for k in (key,key2) if not p.events[k].empty()]
                            if jobs:break
                            time.sleep(.05)
                        self.assertEqual(len(jobs),1)
                        k=jobs[0]
                        job=p.events[k].get(timeout=2)
                        p.tool(k,"read_message",id=job)
                        p.tool(k,"send_message",reply_to=job,text="ok")
                    time.sleep(.6)
                    self.assertTrue(p.events[key].empty() and p.events[key2].empty())
                    # Simulate the first resident missing the deadline without sleeping 90 s.
                    import sqlite3
                    from contextlib import closing
                    send("timeout round",group)
                    for attempt in range(80):
                        jobs=[k for k in (key,key2) if not p.events[k].empty()]
                        if jobs:break
                        time.sleep(.05)
                    self.assertEqual(len(jobs),1)
                    missed=jobs[0]
                    skipped=p.events[missed].get(timeout=2)
                    with closing(sqlite3.connect(links.store)) as db,db:
                        db.execute("UPDATE group_turns SET deadline=1 WHERE event=?",(skipped,))
                    next_key=key if missed==key2 else key2
                    turn=p.events[next_key].get(timeout=4)
                    self.assertIn("未讀取（逾時）",api("directory")["live"][group]["detail"])
                    self.assertIn("群聊未讀取（逾時）",[e["phase"] for e in history("direct:"+missed)])
                    p.tool(missed,"read_message",id=skipped)
                    self.assertTrue(p.tool(missed,"send_message",reply_to=skipped,text="late")["isError"])
                    self.assertIn("回覆晚於群聊期限",[e["phase"] for e in history("direct:"+missed)])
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
                    p.tool(next_key,"send_message",reply_to=turn,text="take over")
                    time.sleep(.8)
                    self.assertIn("take over",api("messages?after=0")[-1]["body"])
                    links.close()
                    links=Subscriptions(directory,host,p.receive)
                    server.bindings[key]=links.links[room]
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
