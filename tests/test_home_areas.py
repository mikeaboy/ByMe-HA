import unittest
from server import home, control_test
from server.appliance_view import area_groups
import test_home_permissions as fixtures


class Areas(unittest.TestCase):
    def test_entity_override_and_device_fallback(self):
        rows = [dict(entity_id="switch.a",device_id="d",area_id="a"),
                dict(entity_id="switch.b",device_id="d"),dict(entity_id="switch.c")]
        states = [dict(entity_id=e["entity_id"],state="on") for e in rows]
        areas = [dict(area_id="a",name="書房"),dict(area_id="b",name="客廳")]
        devices = [dict(id="d",area_id="b")]
        items = home.catalog(rows, states, "x", areas, devices)
        self.assertEqual([e.area_name for e in items.values()], ["書房","客廳",""])
        self.assertEqual(area_groups(items.values())[-1][0],"未分區")
        self.assertEqual(items.keys(),home.catalog(rows,states,"x").keys())

    def test_owner_test_once(self):
        f=fixtures.PolicyTest()
        self.addCleanup(f.doCleanups)
        f.setUp()
        data=dict(ticket=f.h.test_ticket,revision=f.h.revision,key=f.key,op="on")
        self.assertRaises(PermissionError,control_test.execute,f.h,dict(data,op="toggle").__getitem__)
        self.assertIn("HA 已接收",control_test.execute(f.h,data.__getitem__))
        self.assertRaises(PermissionError,control_test.execute,f.h,data.__getitem__)
        self.assertEqual(f.sent,[(fixtures.LIGHT,"on")])
        self.assertRaises(KeyError,f.read)
        data.update(ticket=f.h.test_ticket)
        f.live=fixtures.snapshot(device="replacement")
        self.assertIn("未送出",control_test.execute(f.h,data.__getitem__))
        self.assertEqual(len(f.sent),1)
