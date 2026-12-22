import unittest

from server.home import catalog
from server.appliance_types import group_devices


class ApplianceTypes(unittest.TestCase):
    def groups(self, *rows):
        registry = [dict(entity_id=eid, device_id=device, original_device_class=kind)
                    for eid, device, kind in rows]
        states = [dict(entity_id=eid, state="on", attributes={}) for eid, _, _ in rows]
        return group_devices(catalog(registry, states, "test").values())

    def test_group_by_device_not_by_sensor(self):
        groups = self.groups(("sensor.watts", "p", "power"), ("switch.desk", "p", "outlet"),
                             ("sensor.other", "q", "power"))
        self.assertEqual(set(groups), {"插座", "功率計"})
        self.assertEqual([e.eid for _,e in groups["插座"]], ["switch.desk", "sensor.watts"])
        self.assertEqual(groups["插座"][1][0].eid, "switch.desk")

    def test_classes_and_missing_registry(self):
        groups = self.groups(("media_player.a", None, "tv"), ("media_player.b", None, "speaker"),
                             ("binary_sensor.c", None, "door"), ("cover.d", None, "garage"),
                             ("switch.e", None, None), ("sensor.foo", None, "custom_kind"))
        self.assertEqual(set(groups), {"電視", "喇叭", "門磁", "車庫門", "開關", "其他感測器 · custom_kind"})

    def test_ambiguous_device(self):
        groups = self.groups(("lock.door", "bridge", None), ("light.desk", "bridge", None),
                             ("sensor.other", "bridge", "temperature"))
        self.assertEqual(set(groups), {"門鎖", "燈具", "溫度感測器"})
