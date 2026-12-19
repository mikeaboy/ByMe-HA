import json
import unittest
from unittest.mock import patch
from uuid import uuid4
import test_remote
from server import realtime
from websockets.sync.client import connect
from websockets.exceptions import InvalidStatus

class Signals(test_remote.TunnelTest):
    test_device_info = test_boundaries = test_pair_revoke = test_panel_matches_store_version = test_cleanup_review_and_single_use = None
    def setUp(self):
        super().setUp()
        result=self.devices.redeem(self.devices.invite())
        self.token=result["token"]
        self.device=result["device"]
        self.auth=self.headers(self.token)

    def test_owner_restriction(self):
        viewer=self.devices.redeem(self.devices.invite(readonly=True))
        self.assertTrue(self.devices.access(viewer["token"])[0])
        self.devices.readonly(self.device,True)
        self.assertTrue(json.loads(self.call(self.api,"/v1/directory",headers=self.auth))["readonly"])
        self.call(self.api,"/v1/directory",b'{"op":"invite"}',self.auth,403)
        msg=json.dumps(dict(id=str(uuid4()),room="group:room",body="hello")).encode()
        self.call(self.api,"/v1/messages",msg,self.auth,403)
        self.devices.readonly(self.device,False)
        self.call(self.api,"/v1/messages",msg,self.auth)

    def test_push_enrollment(self):
        push=realtime.Push(self.devices,self.host)
        self.assertEqual(push.public(),realtime.Push(self.devices,self.host).public())
        for endpoint in ["http://localhost/x","https://fcm.googleapis.com.example.org/x","https://evil.example/"]:
            with self.assertRaises(ValueError):realtime.endpoint(endpoint)
        url="https://fcm.googleapis.com/fcm/send/test"
        self.call(self.api,"/v1/push",b'{}',self.auth,403)
        headers={**self.auth,"Origin":"https://"+self.host,"X-ByMe-Session":"browser"}
        self.call(self.api,"/v1/push",json.dumps(dict(endpoint=url)).encode(),headers)
        self.assertTrue(self.devices.access(self.token)[1])
        with patch("server.realtime.http.client.HTTPSConnection") as http:
            http.return_value.getresponse.return_value.status=410
            push.dispatch()
            self.assertEqual(http.return_value.request.call_args.kwargs["body"],b"")
        self.assertFalse(self.devices.access(self.token)[1])

    def test_signals(self):
        uri="ws://"+self.host+"/v1/events"
        headers={"X-Forwarded-Proto":"https","Authorization":"Bearer "+self.token}
        def open_ws(headers,origin=None):
            return connect(uri,sock=__import__("socket").create_connection(("127.0.0.1",self.api)),proxy=None,additional_headers=headers,origin=origin,close_timeout=1)
        self.call(self.api,"/v1/events",headers={**self.auth,"Origin":"https://evil.example"},status=404)
        with open_ws(headers) as ws:
            self.assertEqual(ws.recv(timeout=2),"change")
            msg=json.dumps(dict(id=str(uuid4()),room="group:room",body="hello")).encode()
            self.call(self.api,"/v1/messages",msg,self.auth)
            self.assertEqual(ws.recv(timeout=2),"change")
        with open_ws({"X-Forwarded-Proto":"https","Cookie":"__Host-byme-device="+self.token},"https://"+self.host) as ws:
            self.assertEqual(ws.recv(timeout=2),"change")
