import json
import socket
import ssl
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from websockets.exceptions import InvalidStatus
from server import home
import test_home_permissions as fixtures


class Diagnostics(unittest.TestCase):
    def setUp(self):
        f = fixtures.PolicyTest()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.f = f
        self.h = home.Home(f.directory, f.vault)
        m = patch.object(home, "connect")
        self.connect = m.start()
        self.addCleanup(m.stop)
        self.ws = self.connect.return_value.__enter__.return_value
        self.secret = "NOT_FOR_THE_BROWSER"
        self.rows = [dict(type="auth_required"),dict(type="auth_ok")]
        for i,value in enumerate([dict(id="abc",is_admin=False),[],[]],1):
            self.rows.append(dict(type="result",success=True,id=i,result=value))

    def run_sync(self):
        self.ws.recv.side_effect = list(map(json.dumps,self.rows))
        self.h.refresh()
        html = self.h.render("csrf",self.f.cards)
        self.assertNotIn(self.secret,html)
        self.assertNotIn("T"*64,html)
        return html

    def test_auth(self):
        self.rows[1] = dict(type="auth_invalid",message=self.secret)
        page = self.run_sync()
        self.assertIn("AUTH_INVALID",page)
        self.assertIn("Token 驗證　失敗",page)
        self.assertIn("實體登錄　待檢查",page)

    def test_account(self):
        self.rows[2]["result"]["is_admin"] = True
        self.assertIn("ADMIN_BLOCKED",self.run_sync())

    def test_registry_and_states(self):
        for idx,label in [(3,"實體登錄"),(4,"設備狀態")]:
            original = self.rows[idx]
            self.rows[idx] = dict(type="result",id=idx-1,success=False,
                                  error=dict(code="unauthorized",message=self.secret))
            page = self.run_sync()
            self.assertIn(label+"　失敗",page)
            self.assertIn("HA_DENIED",page)
            self.rows[idx] = original

    def test_transport(self):
        for exc, code in [(socket.gaierror(self.secret),"DNS"),(TimeoutError(self.secret),"TIMEOUT"),
                          (ssl.SSLCertVerificationError(self.secret),"TLS_CERT"),
                          (ConnectionRefusedError(self.secret),"REFUSED"),
                          (InvalidStatus(SimpleNamespace(status_code=302)),"WSS_REDIRECT"),
                          (InvalidStatus(SimpleNamespace(status_code=403)),"WSS_DENIED")]:
            self.connect.side_effect = exc
            self.assertIn(code,self.run_sync())
            self.assertFalse(self.h.fresh())

    def test_last_success_and_recovery(self):
        self.assertIn("EMPTY",self.run_sync())
        stamp = self.h.last_ok
        self.assertTrue(stamp)
        self.connect.side_effect = ValueError(self.secret)
        self.assertIn("WSS ·",self.run_sync())
        self.assertEqual(self.h.last_ok,stamp)
        self.assertFalse(self.h.fresh())
        self.connect.side_effect = None
        self.assertIn("權限庫同步　通過",self.run_sync())
        self.assertFalse(self.h.failure)

    def test_area_queries(self):
        self.rows[3]["result"] = [dict(entity_id="switch.desk",device_id="plug")]
        self.rows[4]["result"] = [dict(entity_id="switch.desk",state="on")]
        self.rows.extend([dict(type="result",id=4,success=True,result=[dict(area_id="a",name="書房")]),
                          dict(type="result",id=5,success=True,result=[dict(id="plug",area_id="a")])])
        self.assertIn("書房",self.run_sync())
        self.rows[-1] = dict(type="result",id=5,success=False,error=dict(code="unauthorized"))
        self.assertIn("未分區",self.run_sync())
        self.assertTrue(self.h.fresh())

    def test_alias_query_is_grant_scoped(self):
        self.rows[3]["result"] = [dict(entity_id="light.a"), dict(entity_id="light.b")]
        self.rows[4]["result"] = [dict(entity_id=k, state="on") for k in ("light.a","light.b")]
        self.rows.extend([dict(type="result",id=i,success=True,result=[]) for i in (4,5)])
        self.run_sync()
        key = next(iter(self.h.items))
        form = self.f.form("grants",w=key,revision=self.h.revision)
        self.h.admin(form)
        self.rows.append(dict(type="result",id=6,success=True,result={"light.a":{"aliases":[None,"房間燈"]}}))
        self.run_sync()
        self.assertEqual(json.loads(self.ws.send.call_args.args[0])["entity_ids"],["light.a"])
        self.assertEqual(self.h.items[key].aliases,("房間燈",))
        self.rows[-1] = dict(type="result",id=6,success=False,error=dict(code="unknown_command"))
        self.run_sync()
        self.assertTrue(self.h.fresh())

    def test_manual(self):
        self.ws.recv.side_effect = list(map(json.dumps,self.rows))
        fields = dict(action=["ha-refresh"],revision=[self.h.revision])
        with patch.object(home.threading,"Thread") as thread:
            self.h.admin(fields)
            self.h.admin(fields)
            thread.assert_called_once()
            thread.call_args.kwargs["target"]()
        self.assertFalse(self.h.manual)
        self.assertTrue(self.h.fresh())
        self.assertNotIn("call_service",str(self.ws.send.call_args_list))
