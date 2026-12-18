from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from uuid import uuid4
import json
import sqlite3
import time
import unittest

from server.__main__ import run
from server.residents import build, DEMO, Resident, from_bundle
from server.mcp import Probe
from server.importer import install
from resident_peer import Peers


class Residents(unittest.TestCase):
    def test_verified_bundle_imports_into_isolated_resident_routes(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            probe = Probe(root / "session.sqlite", archive=root / "history.sqlite")
            probe.db.close()
            messages = sqlite3.connect(":memory:")
            messages.executescript("CREATE TABLE messages(seq INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT UNIQUE NOT NULL,room TEXT NOT NULL,body TEXT NOT NULL); CREATE TABLE dispatch(id TEXT PRIMARY KEY,state TEXT);")
            messages.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",
                             ("legacy:direct:nakul:old", "direct:nakul", "歷史訊息"))
            messages.execute("INSERT INTO dispatch VALUES(?, 'historical')",
                             ("legacy:direct:nakul:old",))
            files = {"messages.sqlite": messages.serialize()}
            messages.close()
            files["nakul/endpoint.json"] = json.dumps({"host":"one.example.net", "route":"/mcp/"+"a"*43}).encode()
            files["nakul/grant.json"] = b'{"end":0,"r":""}'
            files["nakul/history.sqlite"] = (root / "history.sqlite").read_bytes()
            files["c"*24+"/endpoint.json"] = json.dumps({"host":"one.example.net", "route":"/mcp/"+"b"*43}).encode()
            files["c"*24+"/profile.json"] = json.dumps({"id":"c"*24,"name":"Dot"}).encode()
            files["c"*24+"/grant.json"] = b'{"end":0,"r":""}'
            files["c"*24+"/history.sqlite"] = (root / "history.sqlite").read_bytes()
            resolved = from_bundle(files)
            self.assertEqual([(r.key,r.base,r.route) for r in resolved], [
                ("c"*24,"https://one.example.net","/mcp/"+"b"*43),
                ("nakul","https://one.example.net","/mcp/"+"a"*43)])
            (root / "runtime").mkdir(mode=0o700)
            with ExitStack() as stack:
                listener = build(stack, root / "runtime", resolved, lambda *_: (503,b""))
                self.assertEqual(listener.bindings["nakul"].guard.resource,
                                 "https://one.example.net/mcp/"+"a"*43)
            destination = root / "imported"
            _, digest = install(files, destination)
            self.assertEqual((destination / "import.json").stat().st_mode & 0o777, 0o600)
            self.assertEqual((destination / "residents" / "nakul").stat().st_mode & 0o777, 0o700)
            self.assertEqual((destination / "residents" / "nakul" / "grant.json").stat().st_mode & 0o777, 0o600)
            with sqlite3.connect(destination / "messages.sqlite") as imported:
                self.assertEqual(imported.execute("SELECT state FROM dispatch WHERE id=?",
                                                  ("legacy:direct:nakul:old",)).fetchone(),
                                 ("historical",))
            self.assertEqual(install(files, destination)[1], digest)
            changed = dict(files)
            changed["nakul/grant.json"] = b'{"end":0,"r":"different"}'
            with self.assertRaises(FileExistsError):
                install(changed, destination)

            peers = Peers(resolved)
            stop = Event()

            def ready(rpc, _sync, _devices):
                peers.rpc = rpc
                for resident in resolved:
                    peers.authorize(resident.key)
                first, second = resolved
                self.assertNotIn("result", peers.call(first.key, "ping", {},
                                                       as_key=second.key, expected=401))
                self.assertNotIn("result", peers.call(second.key, "ping", {},
                                                       as_key=first.key, expected=401))
                stop.set()

            run(root / "service", stop, ready, test_transport=peers.receive,
                imported_bundle=files)

    def test_collisions(self):
        a, b = DEMO
        with TemporaryDirectory() as d, ExitStack() as stack:
            for second in (a, Resident(b.key, b.name, a.route)):
                with self.assertRaises(ValueError):
                    build(stack, Path(d), (a, second), None)
            with self.assertRaises(ValueError):
                Resident("../escape", "bad", a.route)
            with self.assertRaises(ValueError):
                Resident("b"*24, "bad", "/mcp/"+"b"*43, "https://user@host.example")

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
