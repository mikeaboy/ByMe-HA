import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch, Mock
from server.devices import Devices
from updater.__main__ import poll


class StageTwo(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_single_winner_and_revoke(self):
        path = self.root / "db.sqlite"
        devices = Devices(path)
        code = devices.invite()
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(devices.redeem, [code, code]))
        self.assertEqual(results.count(None), 1)
        session = next(filter(None, results))
        self.assertTrue(Devices(path).valid(session["token"]))
        self.assertNotIn(session["token"].encode(), path.read_bytes())
        devices.revoke(session["device"])
        self.assertFalse(devices.valid(session["token"]))

    def test_expiry(self):
        devices = Devices(self.root / "db.sqlite")
        with patch("server.devices.time.time", return_value=1):
            code = devices.invite()
        self.assertIsNone(devices.redeem(code))

    def test_update_notice(self):
        opts = self.root / "options.json"
        opts.write_text("{}")
        fetch = Mock(return_value={"version":"v0.9.0","requires_confirmation":True})
        poll(self.root, fetch)
        fetch.assert_not_called()
        opts.write_text(json.dumps(dict(github_token="synthetic", installed_version="0.8.0")))
        poll(self.root, fetch)
        pending = self.root / "pending.json"
        self.assertEqual(json.loads(pending.read_text()), fetch.return_value)
        fetch.return_value = None
        poll(self.root, fetch)
        self.assertFalse(pending.exists())

    def test_policy(self):
        from server.policy import Action, Policy
        light = Action("a", "light.room", "light.turn_on")
        door = Action("a", "lock.entry", "lock.unlock")
        done = []
        policy = Policy([light, door], [("a", "sensor.laundry", "done")], done.append)
        policy.request(light)
        with self.assertRaises(PermissionError):
            policy.request(Action("b", "light.room", "light.turn_on"))
        policy.request(door)
        self.assertEqual(done, [light])
        key = next(iter(policy.pending))
        policy.owner_confirm(key, door)
        self.assertEqual(done, [light, door])
        with self.assertRaises(PermissionError):
            policy.owner_confirm(key, door)
        self.assertEqual(policy.event_targets("sensor.laundry","washing","done"), ["a"])
        self.assertEqual(policy.event_targets("sensor.laundry","done","done"), [])

    def test_oauth(self):
        from server.mcp import Guard, CALLBACK
        from urllib.parse import urlsplit, parse_qs
        import base64, hashlib, secrets
        guard = Guard("https://byme.invalid", "/mcp/test", self.root)
        self.addCleanup(guard.close)
        verifier = secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        nonce = guard.begin(dict(client_id=guard.client, redirect_uri=CALLBACK, response_type="code",
                                 code_challenge_method="S256", code_challenge=challenge,
                                 resource=guard.resource, state="test"))
        redirect = guard.approve(dict(nonce=nonce, pin=guard.pair()))
        pair = guard.exchange(dict(client_id=guard.client, redirect_uri=CALLBACK,
                             grant_type="authorization_code", code_verifier=verifier,
                             code=parse_qs(urlsplit(redirect).query)["code"][0]))
        refresh = dict(client_id=guard.client, grant_type="refresh_token", refresh_token=pair["refresh_token"])
        rotated = guard.exchange(refresh)
        header = "Bearer " + rotated["access_token"]
        self.assertTrue(guard.valid(header))
        with self.assertRaises(ValueError):
            guard.exchange(refresh)
        self.assertFalse(guard.valid(header))

    def test_automation(self):
        from server.automation import Action, Automation
        conn = Mock()
        conn.return_value.getresponse.return_value.status = 200
        notify = Mock()
        gateway = Automation([Action("a","light.room","light.turn_off")],
                             [("a","sensor.dryer","finished")],"synthetic",notify,conn)
        with self.assertRaises(PermissionError):
            gateway.request("b","light.room","light.turn_off")
        conn.assert_not_called()
        self.assertTrue(gateway.request("a","light.room","light.turn_off"))
        args = conn.return_value.request.call_args.args
        self.assertEqual(args[:2], ("POST","/core/api/services/light/turn_off"))
        self.assertEqual(json.loads(args[2]), {"entity_id":"light.room"})
        gateway.on_event(dict(event_type="state_changed",data=dict(entity_id="sensor.dryer",
            old_state={"state":"working"},new_state={"state":"finished","attributes":{"private":1}})))
        notify.assert_called_once_with("a",{"entity_id":"sensor.dryer","state":"finished"})
