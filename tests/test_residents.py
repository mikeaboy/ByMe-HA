from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from uuid import uuid4
import json
import time
import unittest

from server.__main__ import run
from server.residents import build, DEMO, Resident
from resident_peer import Peers


class Residents(unittest.TestCase):
    def test_collisions(self):
        a, b = DEMO
        with TemporaryDirectory() as d, ExitStack() as stack:
            for second in (a, Resident(b.key, b.name, a.route)):
                with self.assertRaises(ValueError):
                    build(stack, Path(d), (a, second), None)
            with self.assertRaises(ValueError):
                Resident("../escape", "bad", a.route)

    def test_two_residents(self):
        a, b = DEMO
        peers = Peers(DEMO)
        stop = Event()

        def ready(rpc, sync, devices):
            peers.rpc = rpc
            peers.http("/mcp/unknown",expected=404)
            for r in DEMO:
                peers.authorize(r.key)
                peers.subscribe(r.key)
            peers.call(a.key, "ping", {}, as_key=b.key, expected=401)
            peers.call(b.key, "ping", {}, as_key=a.key, expected=401)
            from http.client import HTTPConnection
            token = devices.redeem(devices.invite())["token"]

            def client(room=None):
                conn = HTTPConnection("127.0.0.1", sync.server_port, timeout=3)
                try:
                    body = json.dumps(dict(id=str(uuid4()),room=room,body=room)) if room else None
                    conn.request("POST" if body else "GET", "/v1/messages" if body else "/v1/messages?after=0",
                                 body, {"Authorization":"Bearer "+token})
                    response = conn.getresponse()
                    self.assertEqual(response.status,200)
                    return json.loads(response.read())
                finally:
                    conn.close()

            for room in (a.room,b.room,"group:room"):
                client(room)
            for r, other in ((a,b),(b,a)):
                mid = peers.events[r.key].get(timeout=5)
                denied = peers.call(other.key,"tools/call",dict(name="read_message",arguments={"id":mid}))
                self.assertNotIn("result",denied)
                self.assertEqual(denied["error"]["code"],-32602)
                read = peers.tool(r.key,"read_message",id=mid)
                self.assertEqual(read["content"][0]["text"],r.room)
                for _ in range(2):
                    peers.tool(r.key,"send_message",reply_to=mid,text=r.name)
            deadline = time.monotonic()+5
            while time.monotonic()<deadline and len(client())<5:
                time.sleep(.05)
            rows = client()
            self.assertEqual(len(rows),5)
            self.assertEqual({(x["room"],x["body"]) for x in rows if x["id"].startswith("reply:")},
                             {(a.room,a.name),(b.room,b.name)})
            for resident in DEMO:
                peers.tool(resident.key,"notify_user",request_id="shared",text="通知"+resident.name)
            deadline = time.monotonic()+5
            while time.monotonic()<deadline and len(client())<7:
                time.sleep(.05)
            self.assertEqual({(x["room"],x["body"]) for x in client()[5:]},
                             {(r.room,"通知"+r.name) for r in DEMO})
            peers.subscribe(a.key,cancel=True)
            client(a.room)
            client(b.room)
            peers.events[b.key].get(timeout=4)
            self.assertTrue(peers.events[a.key].empty())
            stop.set()

        def restart(rpc,sync,devices):
            peers.rpc = rpc
            for r in DEMO:
                self.assertEqual(peers.call(r.key,"ping",{})["result"],{})
            import sqlite3
            from contextlib import closing
            for r, count in ((a,0),(b,1)):
                with closing(sqlite3.connect(rpc.bindings[r.key].path)) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM subs").fetchone()[0],count)
            stop.set()

        with TemporaryDirectory() as d:
            run(Path(d),stop,ready,test_transport=peers.receive)
            stop.clear()
            run(Path(d),stop,restart,test_transport=peers.receive)
