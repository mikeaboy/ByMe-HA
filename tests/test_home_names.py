import json
import unittest
from server import home, mcp
import test_home_permissions as fixtures


class Names(unittest.TestCase):
    def test_resident_mcp_names_and_isolation(self):
        f = fixtures.PolicyTest()
        self.addCleanup(f.doCleanups)
        f.setUp()
        registry = [dict(entity_id="light.a", device_id="d", aliases=["房間燈", "床頭燈"]),
                    dict(entity_id="light.b", device_id="other", aliases=["不公開"])]
        states = [dict(entity_id="light.a", state="on", attributes={"friendly_name": "主燈"}),
                  dict(entity_id="light.b", state="off", attributes={"friendly_name": "書房燈"})]
        devices = [dict(id="d", area_id="bed", name="LED", name_by_user="天花板燈"),
                   dict(id="other", area_id="study", name="私人設備")]
        areas = [dict(area_id="bed", name="房間"), dict(area_id="study", name="書房")]
        f.live = home.catalog(registry, states, "source", areas, devices)
        f.h.refresh()
        key = next(iter(f.live))
        f.h.admin(f.form("grants", w=key))
        p = mcp.Probe(f.directory.path.parent/"private.sqlite")
        self.addCleanup(p.db.close)
        p.home, p.room, p.guard = f.h, fixtures.ROOM, f.guard
        def listing():
            result = p.rpc("tools/call", dict(name="ha_list_entities", arguments={}))
            return json.loads(result["content"][0]["text"])
        self.assertEqual(listing(), [dict(entity_id="light.a", friendly_name="主燈",
            area_name="房間", device_name="天花板燈", aliases=["房間燈","床頭燈"],
            domain="light", read=False, request=True, actions=["on","off"])])
        self.assertTrue(p.rpc("tools/call",dict(name="ha_get_state",arguments={"entity_id":"light.a"}))["isError"])
        states[0]["attributes"]["friendly_name"] = "臥室大燈"
        f.live = home.catalog(registry, states, "source", areas, devices)
        f.h.refresh()
        self.assertEqual(listing()[0]["friendly_name"],"臥室大燈")
        f.h.admin(f.form("grants"))
        self.assertEqual(listing(), [])

    def test_name_fallback(self):
        states = [dict(entity_id="light.x", state="off")]
        row = dict(entity_id="light.x", name="房間燈", aliases=None)
        e = next(iter(home.catalog([row], states, "source").values()))
        self.assertEqual((e.name,e.device_name,e.area_name,e.aliases), ("房間燈","","",()))
