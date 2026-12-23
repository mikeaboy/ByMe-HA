import json
import re
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from urllib.request import urlopen, Request
from urllib.parse import urlencode
from urllib.error import HTTPError

from server import home, ingress, mcp
from server.home_secrets import HomeSecrets

ROOM = 'direct:'+'a'*24
OTHER = 'direct:'+'b'*24
SECRET = 'fake-test-password'
LIGHT = 'light.office'


def snapshot(device="abc", value="off", platform="test"):
    rows, states = [], []
    for eid, state, attrs in [(LIGHT,value,{"friendly_name":"<svg>"}),
                              ("sensor.temp","23",{"device_class":"temperature","unit_of_measurement":"°C"}),
                              ("switch.kettle","off",{}), ("lock.door","locked",{}),
                              ("sensor.address","address",{})]:
        rows.append(dict(entity_id=eid, id=eid, unique_id=eid, device_id=device, platform=platform))
        states.append(dict(entity_id=eid,state=state,attributes=attrs))
    return home.catalog(rows, states, 'source')


class PolicyTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name)/"messages.sqlite"
        db = sqlite3.connect(path)
        db.executescript("""
        CREATE TABLE cards(room PRIMARY KEY);
        CREATE TABLE private_links(room PRIMARY KEY,route);
        CREATE TABLE chat_only(room PRIMARY KEY);
        CREATE TABLE removed_rooms(room PRIMARY KEY);
        """)
        links = {}
        self.cards = {ROOM:dict(name="A"), OTHER:dict(name="B")}
        for room in self.cards:
            db.execute("INSERT INTO cards VALUES(?)",(room,))
            db.execute("INSERT INTO private_links VALUES(?,?)",(room,room))
            links[room] = NS(route=room,access=threading.RLock(),guard=NS(stopped=False,grant={"end":time.time()+600}))
        db.commit()
        db.close()
        self.sent = []
        self.live = snapshot()
        self.directory = NS(path=path, links=NS(links=links), lock=threading.RLock(),
                            snapshot=lambda:dict(cards=self.cards,chat_only=[]))
        self.guard = links[ROOM].guard
        self.vault = HomeSecrets(path.parent, "a"*32, "ha.invalid:8123")
        self.vault.create("T"*64, SECRET, SECRET)
        self.h = home.Home(self.directory, self.vault, self.connection)
        self.directory.home = self.h
        self.h.refresh()
        self.key = next(iter(self.live))

    @contextmanager
    def connection(self, token, url):
        yield self.live, lambda e,op:self.sent.append((e.eid,op))

    def form(self, action, **kw):
        with self.h.db() as db:
            binding = self.h.identity(db, ROOM)
        return {k:[v] for k,v in dict({"action":"ha-"+action,"room":ROOM,"key":self.key,
                    "revision":self.h.revision,"binding":binding}, **kw).items()}

    def allow(self, mode):
        self.h.admin(self.form("open"))
        self.h.admin(self.form("mode",mode=mode))

    def read(self):
        return self.h.request(ROOM,self.guard,"ha_get_state",{"entity_id":LIGHT})

    def ask(self):
        return self.h.request(ROOM,self.guard,"ha_request_light",{"entity_id":LIGHT,"action":"on"})

    def manual_request(self):
        self.h.request(ROOM,self.guard,"ha_request_control",{"entity_id":LIGHT,"action":"manual:檢查燈泡"})
        return self.form("confirm",rid=self.h.pending[ROOM][0])

    def test_default_closed_and_cross_room(self):
        self.assertRaises(KeyError,self.read)
        self.allow("r")
        self.assertEqual(self.read()["state"],"off")
        self.assertRaises(PermissionError,self.ask)
        self.assertRaises(PermissionError,self.h.request,OTHER,self.guard,"ha_list_entities",{})
        self.assertEqual(self.h.request(OTHER,self.directory.links.links[OTHER].guard,"ha_list_entities",{}),[])

    def test_blocked_and_sensor(self):
        for k,e in self.live.items():
            if e.kind in ("blocked","sensitive"):
                self.assertRaises(PermissionError,self.h.admin,self.form("open",key=k))
            if e.kind=="sensor":
                self.h.admin(self.form("open",key=k))
                self.assertRaises(PermissionError,self.h.admin,self.form("mode",key=k,mode="rw"))
        self.assertEqual(next(iter(snapshot(platform="group").values())).kind,"blocked")

    def test_resident_checklist(self):
        sensor = next(k for k,e in self.live.items() if e.kind == "sensor")
        form = self.form("grants")
        form["r"] = [self.key, sensor]
        form["w"] = [self.key]
        self.h.admin(form)
        self.assertEqual(self.read()["state"], "off")
        self.assertEqual(len(self.h.request(ROOM,self.guard,"ha_list_entities",{})), 2)
        self.assertRaises(PermissionError,self.h.admin,form)
        self.h.admin(self.form("grants", w=sensor, r=self.key))
        self.assertRaises(PermissionError,self.h.admin,self.form("grants", binding="bad"))
        self.assertEqual(len(self.h.request(ROOM,self.guard,"ha_list_entities",{})), 2)
        self.assertRaises(PermissionError,self.h.admin,self.form("grants", r="missing"))
        with self.h.db() as db:
            binding = self.h.identity(db, OTHER)
        self.h.admin(self.form("grants", room=OTHER, binding=binding, r=self.key))
        self.h.admin(self.form("grants"))
        self.assertRaises(KeyError,self.read)
        other = self.directory.links.links[OTHER].guard
        self.assertEqual(len(self.h.request(OTHER,other,"ha_list_entities",{})), 1)

    def test_checklist_stale_and_sensitive(self):
        blocked = next(k for k,e in self.live.items() if e.kind == "sensitive")
        self.h.admin(self.form("grants", w=blocked))
        self.h.admin(self.form("grants", r=blocked))
        state = self.h.request(ROOM,self.guard,"ha_get_state",{"entity_id":self.live[blocked].eid})
        self.assertEqual(state["state"], self.live[blocked].state)
        self.h.admin(self.form("grants", r=self.key))
        self.h.updated = 0
        self.assertRaises(PermissionError,self.h.admin,self.form("grants", w=self.key))
        self.h.admin(self.form("grants"))
        with self.h.db() as db:
            self.assertFalse(db.execute("SELECT * FROM ha_grants").fetchall())

    def test_template_is_not_a_grant(self):
        template = self.form("template",template_name="客廳",r=self.key,w=self.key)
        self.h.admin(template)
        self.assertRaises(KeyError,self.read)
        self.assertIn("同名",self.h.admin(template))
        with self.h.db() as db:
            modes, = db.execute("SELECT modes FROM ha_templates").fetchone()
        self.assertEqual(json.loads(modes),{self.key:"rw"})
        self.assertIn('<option value="客廳"',self.h.render("csrf",self.cards))
        self.h.admin(self.form("grants",r=self.key))
        self.h.admin(self.form("template-delete",template="客廳",snapshot=modes))
        self.assertNotIn('<option value="客廳"',self.h.render("csrf",self.cards))
        self.assertEqual(self.read()["state"],"off")

    def test_direct_control_requires_specific_permission(self):
        lock = next(e for e in self.live.values() if e.eid == "lock.door")
        self.h.admin(self.form("grants", r=lock.key))
        args = dict(entity_id=lock.eid, action="unlock")
        request = lambda data: self.h.request(ROOM,self.guard,"ha_request_control",data)
        self.assertRaises(PermissionError,request,args)
        self.h.admin(self.form("grants", w=lock.key))
        for invalid in (dict(args, area_id="all"),dict(args,action="switch.turn_on"),dict(args,action="on")):
            self.assertRaises(PermissionError,request,invalid)
        self.assertIn("unlock",self.h.request(ROOM,self.guard,"ha_list_entities",{})[0]["actions"])
        self.assertEqual(request(args)["status"],"ha_accepted")
        self.assertFalse(self.h.pending)
        self.assertEqual(self.sent,[("lock.door","unlock")])
        self.assertRaises(PermissionError,request,args)

    def test_sensor_manual_request(self):
        sensor = next(e for e in self.live.values() if e.kind == "sensor")
        self.h.admin(self.form("grants",w=sensor.key))
        data = dict(entity_id=sensor.eid,action="on")
        self.assertRaises(PermissionError,self.h.request,ROOM,self.guard,"ha_request_control",data)
        data["action"] = "manual:校正感測器"
        self.h.request(ROOM,self.guard,"ha_request_control",data)
        self.assertIn("接手處理",self.h.render("csrf",self.cards))
        result = self.h.admin(self.form("confirm",rid=self.h.pending[ROOM][0]))
        self.assertIn("未送出",result)
        self.assertFalse(self.sent)

    def test_all_category_template(self):
        fields = self.form("template",template_name="全屋")
        fields["w"] = list(self.live)
        self.h.admin(fields)
        with self.h.db() as db:
            modes = json.loads(db.execute("SELECT modes FROM ha_templates").fetchone()[0])
        self.assertEqual(modes,{k:"w" for k in self.live})
        self.assertEqual(self.h.request(ROOM,self.guard,"ha_list_entities",{}),[])
        fields["action"] = ["ha-grants"]
        self.h.admin(fields)
        result = self.h.request(ROOM,self.guard,"ha_list_entities",{})
        self.assertEqual(len(result),len(self.live))
        self.assertTrue(all(row["request"] and not row["read"] for row in result))

    def test_single_use(self):
        self.allow("w")
        self.assertRaises(PermissionError,self.read)
        self.assertEqual(self.ask()["status"],"ha_accepted")
        self.assertRaises(PermissionError,self.ask)
        self.assertFalse(self.h.pending)
        self.assertEqual(self.sent,[(LIGHT,"on")])

    def test_direct_dedup_by_endpoint_and_action(self):
        switch = next(e for e in self.live.values() if e.eid == "switch.kettle")
        self.h.admin(self.form("grants", w=self.key + "," + switch.key, r=self.key))
        def control(eid, action):
            return self.h.request(ROOM,self.guard,"ha_request_control",dict(entity_id=eid,action=action))
        with patch.object(home.time,"monotonic",return_value=time.monotonic()) as clock:
            self.ask()
            self.assertRaises(PermissionError,control,LIGHT,"on")
            self.assertEqual(self.read()["state"],"off")
            control(switch.eid,"on")
            control(LIGHT,"off")
            start = clock.return_value
            clock.return_value = start + 2.999
            self.assertRaises(PermissionError,control,LIGHT,"off")
            clock.return_value = start + 3
            control(LIGHT,"off")
        self.assertEqual(self.sent, [(LIGHT,"on"),(switch.eid,"on"),(LIGHT,"off"),(LIGHT,"off")])

    def test_manual_pending_does_not_block_control(self):
        self.allow("w")
        self.manual_request()
        self.assertRaises(PermissionError,self.manual_request)
        self.assertEqual(self.ask()["status"],"ha_accepted")
        self.assertIn(ROOM,self.h.pending)

    def test_duplicate_during_discovery(self):
        self.allow("w")
        original = self.h.open
        @contextmanager
        def concurrent():
            self.h.open = original
            self.ask()
            yield self.live, lambda *args:self.sent.append(args)
        self.h.open = concurrent
        self.assertRaises(PermissionError,self.ask)
        self.assertEqual(self.sent,[(LIGHT,"on")])

    def test_revoked_during_live_check(self):
        self.allow("rw")
        @contextmanager
        def changed():
            self.h.admin(self.form("stop"))
            yield self.live, lambda *args:self.sent.append(args)
        self.h.open = changed
        self.assertRaises(PermissionError,self.ask)
        self.assertFalse(self.sent)

    def test_unknown_outcome_not_retried(self):
        self.allow("rw")
        def send(e,op):
            self.sent.append(op)
            raise TimeoutError()
        @contextmanager
        def broken():
            yield self.live, send
        self.h.open = broken
        self.assertEqual(self.ask(),{"status":"outcome_unknown","retry":False})
        self.assertEqual(self.sent,["on"])
        self.assertRaises(PermissionError,self.ask)

    def test_whole_device(self):
        keys = ",".join(self.live)
        self.h.admin(self.form("grants",w=keys))
        enabled = self.h.request(ROOM,self.guard,"ha_list_entities",{})
        self.assertEqual(len(enabled),len(self.live))
        self.assertEqual(len(self.live),5)
        html = self.h.render("csrf",self.cards)
        self.assertEqual(html.count('class="appliance"'),len(self.cards))
        self.assertNotIn('class="unit"',html)
        self.h.admin(self.form("grants"))
        self.assertFalse(self.h.request(ROOM,self.guard,"ha_list_entities",{}))

    def test_untrusted_action(self):
        self.allow("rw")
        for a in ({"action":"toggle"},{"action":"on","area_id":"all"},{"action":"on","room":OTHER}):
            self.assertRaises(PermissionError,self.h.request,ROOM,self.guard,"ha_request_light",
                              dict(entity_id=LIGHT,**a))
        self.assertFalse(self.sent)

    def test_replacement_before_send(self):
        self.allow("rw")
        self.live=snapshot(device="new")
        self.assertRaises(PermissionError,self.ask)
        self.assertFalse(self.sent)
        self.h.refresh()
        self.live=snapshot()
        self.h.refresh()
        self.assertRaises(KeyError,self.read)

    def test_stale_or_unavailable(self):
        self.allow("r")
        self.h.updated-=121
        self.assertRaises(PermissionError,self.read)
        self.live=snapshot(value="unavailable")
        self.h.refresh()
        self.assertRaises(KeyError,self.read)

    def test_close_and_reopen(self):
        self.allow("rw")
        f=self.manual_request()
        self.h.admin(self.form("close"))
        self.h.admin(self.form("open"))
        self.assertRaises(PermissionError,self.h.admin,f)
        self.assertRaises(KeyError,self.read)

    def test_chat_only(self):
        self.allow("rw")
        f=self.manual_request()
        with self.h.db() as db:
            db.execute("INSERT INTO chat_only VALUES(?)",(ROOM,))
            db.execute("DELETE FROM chat_only")
        self.assertRaises(PermissionError,self.h.admin,f)
        self.assertFalse(self.sent)
        self.assertRaises(KeyError,self.read)

    def test_reauth(self):
        self.allow("rw")
        self.guard.grant["end"]+=10
        self.assertRaises(KeyError,self.read)

    def test_stop_and_restart(self):
        self.allow("rw")
        self.h.admin(self.form("stop"))
        self.h=home.Home(self.directory,self.vault,self.connection)
        self.h.refresh()
        self.assertRaises(KeyError,self.read)

    def test_mcp_duplicate_message(self):
        self.allow("w")
        p=mcp.Probe(self.directory.path.parent/"private.sqlite")
        self.addCleanup(p.db.close)
        p.home,p.room,p.guard=self.h,ROOM,self.guard
        self.ask()
        reply=p.rpc("tools/call",dict(name="ha_request_control",arguments=dict(entity_id=LIGHT,action="on")))
        self.assertTrue(reply["isError"])
        self.assertIn("重複控制已攔截",reply["content"][0]["text"])
        self.assertEqual(self.sent,[(LIGHT,"on")])

    def test_mcp(self):
        p=mcp.Probe(self.directory.path.parent/"private.sqlite")
        self.addCleanup(p.db.close)
        self.assertNotIn("ha_get_state",[x["name"] for x in p.rpc("tools/list",{})["tools"]])
        p.home,p.room,p.guard=self.h,ROOM,self.guard
        self.assertIn("ha_request_control",[x["name"] for x in p.rpc("tools/list",{})["tools"]])
        self.assertIn("ha_get_state",[x["name"] for x in p.rpc("tools/list",{})["tools"]])
        args=dict(name="ha_get_state",arguments=dict(entity_id=LIGHT))
        self.assertTrue(p.rpc("tools/call",args)["isError"])
        self.allow("r")
        self.assertEqual(json.loads(p.rpc("tools/call",args)["content"][0]["text"])["state"],"off")

    def test_panel(self):
        with patch.object(ingress,"SUPERVISOR","127.0.0.1"),patch.object(ingress,"healthy",return_value=True):
            with ingress.panel(NS(bindings={}),NS(directory=self.directory,server_port=9),
                               ("127.0.0.1",0),host="test.invalid",devices=NS(paired=lambda:[])) as app:
                t=threading.Thread(target=app.serve_forever,daemon=True)
                t.start()
                try:
                    url=f"http://127.0.0.1:{app.server_port}/"
                    for headers in ({},{"X-Remote-User-Id":"b"*32}):
                        with self.assertRaises(HTTPError) as ex:
                            urlopen(Request(url,headers=headers))
                        self.assertEqual(ex.exception.code,403)
                    public=url
                    url=Request(public,headers={"X-Remote-User-Id":self.vault.owner})
                    page=urlopen(url).read().decode()
                    self.assertIn("&lt;svg&gt;",page)
                    for target in ("overview", "people", "home", "devices", "settings"):
                        self.assertEqual(page.count(f'<section id="{target}"'), 1)
                    self.assertIn('type="search"', page)
                    self.assertIn("多功能裝置", page)
                    self.assertNotIn("加入開放清單", page)
                    self.assertIn('<script nonce="', page)
                    self.assertNotIn(SECRET,page)
                    f=self.form("grants",r=self.key)
                    with self.assertRaises(HTTPError) as ex:
                        urlopen(url,urlencode(f,doseq=True).encode())
                    self.assertEqual(ex.exception.code,403)
                    f["csrf"]=re.search('name="csrf" value="([^"]+)"',page)[1]
                    with self.assertRaises(HTTPError) as ex:
                        urlopen(public,urlencode(f,doseq=True).encode())
                    self.assertEqual(ex.exception.code,403)
                    result=urlopen(url,urlencode(f,doseq=True).encode()).read().decode()
                    self.assertIn("已授權 1 台",result)
                finally:
                    app.shutdown()
                    t.join()

    def test_denied(self):
        self.allow("rw")
        f = self.manual_request()
        self.h.admin(dict(f, action=["ha-reject"]))
        self.assertRaises(KeyError,self.h.admin,f)
        self.assertEqual(self.sent,[])

    def test_expired(self):
        self.allow("rw")
        f = self.manual_request()
        self.h.pending[ROOM] = (*self.h.pending[ROOM][:-1], 0)
        self.assertRaises(PermissionError,self.h.admin,f)
        self.assertFalse(self.sent)

    def test_owner_recovery_after_auth_failure(self):
        self.h.open = lambda: (_ for _ in ()).throw(PermissionError())
        self.h.refresh()
        form = self.form("forget",confirm_remove="DELETE")
        self.h.refresh()
        html = self.h.render("csrf",self.cards)
        self.assertNotIn("管理密碼",html)
        self.assertIn("解除 Token 綁定",html)
        self.assertIn('name="confirm_remove" value="DELETE"',html)
        self.assertIn('value="ha-forget">確認解除綁定',html)
        self.assertRaises(PermissionError,self.h.admin,dict(form,confirm_remove=[""]))
        self.h.admin(form)
        self.assertTrue(self.h.credentials.empty())
        html = self.h.render("csrf",self.cards)
        self.assertNotIn("ha-forget",html)
        self.assertIn("綁定 Token 並加密儲存",html)
        self.assertRaises(PermissionError,self.h.admin,form)
        with patch("threading.Thread.start"):
            self.h.admin(self.form("create",token="  "+"X"*100+"  "))
        self.assertEqual(self.h.credentials.token(),"X"*100)

    def test_stale_revision(self):
        self.assertRaises(PermissionError,self.h.admin,self.form("open",revision="stale"))
        with self.h.db() as db:
            self.assertFalse(db.execute("SELECT * FROM ha_open").fetchall())

    def test_disconnected(self):
        self.allow("r")
        self.h.open = lambda: (_ for _ in ()).throw(TimeoutError())
        self.h.refresh()
        self.assertRaises(PermissionError,self.read)

    def test_admin_account_rejected(self):
        with patch.object(home,'connect') as connect:
            ws=connect.return_value.__enter__.return_value
            ws.recv.side_effect=['{"type":"auth_required"}','{"type":"auth_ok"}',
                                 '{"type":"result","success":true,"id":1,"result":{"is_admin":true}}']
            with self.assertRaises(PermissionError):
                with home.session("fake",self.vault.url):
                    self.fail()
            self.assertEqual(ws.send.call_count,2)

    def test_real_websocket_fake_core(self):
        from websockets.sync.server import serve
        actions=[]
        def handler(ws):
            ws.send('{"type":"auth_required"}')
            if json.loads(ws.recv())!={"type":"auth","access_token":"fake"}:
                return
            ws.send('{"type":"auth_ok"}')
            for data in ws:
                req=json.loads(data)
                if req["type"]=="call_service":
                    actions.append(req)
                result={"auth/current_user":{"id":"test","is_admin":False},
                        "config/entity_registry/list":[dict(entity_id=LIGHT,id="123",platform="test",
                                                            device_id="device",unique_id="abc")],
                        "get_states":[dict(entity_id=LIGHT,attributes={},state="on")],
                        "call_service":{}}[req["type"]]
                ws.send(json.dumps(dict(type="result",id=req["id"],success=True,result=result)))
        with serve(handler,"127.0.0.1",0) as server:
            t=threading.Thread(target=server.serve_forever,daemon=True)
            t.start()
            real=home.connect
            url="ws://127.0.0.1:%d/api/websocket"%server.socket.getsockname()[1]
            try:
                with patch.object(home,"connect",lambda target,ssl,**opts:real(url,**opts)):
                    with home.session("fake",self.vault.url) as (items,send):
                        e=next(iter(items.values()))
                        self.assertEqual(e.state,"on")
                        send(e,"off")
                        self.assertRaises(PermissionError,send,e,"toggle")
            finally:
                server.shutdown()
                t.join()
        self.assertEqual(len(actions),1)
        self.assertEqual(actions[0]["target"],{"entity_id":LIGHT})
        self.assertEqual(actions[0]["service"],"turn_off")

    def test_lost_key_disables_cached_state_and_approval(self):
        self.allow("rw")
        confirm = self.manual_request()
        self.vault.key.unlink()
        self.assertRaises(PermissionError, self.read)
        self.h.refresh()
        self.assertFalse(self.h.pending)
        self.assertFalse(self.sent)
        self.assertIn("RESET",self.h.render("csrf",self.cards))
        self.h.admin(self.form("reset",secret="RESET"))
        self.assertTrue(self.vault.empty())
        self.assertRaises(PermissionError, self.h.admin, confirm)

    def test_restart_without_password(self):
        self.allow("r")
        again = HomeSecrets(self.directory.path.parent,self.vault.owner,"ha.invalid:8123")
        self.h = home.Home(self.directory,again,self.connection)
        self.h.refresh()
        self.assertEqual(self.read()["state"], "off")
        self.assertRaises(PermissionError,self.h.admin,self.form("reset",secret="RESET"))

    def test_remove_then_create(self):
        self.allow("r")
        self.h.admin(self.form("forget",confirm_remove="DELETE"))
        self.assertFalse(self.h.fresh())
        self.assertIn('name="token"',self.h.render("csrf",self.cards))
        with patch.object(home.threading,"Thread"):
            self.h.admin(self.form("create",token="X"*100,confirm=SECRET))
        self.h.refresh()
        self.assertEqual(self.vault.token(),"X"*100)
        self.assertRaises(KeyError,self.read)
        self.assertNotIn("X"*100,self.h.render("csrf",self.cards))
