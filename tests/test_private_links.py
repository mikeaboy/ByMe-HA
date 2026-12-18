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
                            {"Authorization":"Bearer "+token,"Content-Type":"application/json"})[1])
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
                    send("hidden",other)
                    send("hello")
                    mid=p.events[key].get(timeout=4)
                    self.assertIn("hello",str(p.tool(key,"read_message",id=mid)))
                    p.tool(key,"send_message",reply_to=mid,text="reply")
                    for _ in range(40):
                        rows=api("messages?after=0")
                        if rows[-1]["body"]=="reply":break
                        time.sleep(.05)
                    self.assertEqual((rows[-1]["room"],rows[-1]["body"]),(room,"reply"))
                    self.assertTrue(p.events[key].empty())
                    links.close()
                    links=Subscriptions(directory,host,p.receive)
                    server.bindings[key]=links.links[room]
                    self.assertEqual(api("directory")["presence"][room],"online")
                    links.clear_messages(room)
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
                    api("directory",dict(op="unlink",room=other))
                    self.assertNotIn(other,links.links)
                finally:
                    server.shutdown()
                    worker.join()
                    links.close()
