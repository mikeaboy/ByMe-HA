"""Group the owner's synced entities for display, independently of grant keys."""
from collections import defaultdict

DOMAINS = {
    "switch": "開關", "lock": "門鎖", "camera": "攝影機", "cover": "窗簾與遮蔽",
    "sensor": "其他感測器", "binary_sensor": "二元感測器", "light": "燈具",
    "climate": "空調", "fan": "風扇", "media_player": "影音設備", "person": "人員位置",
    "device_tracker": "裝置追蹤", "alarm_control_panel": "警報", "automation": "自動化",
    "scene": "情境", "script": "腳本", "vacuum": "掃地機器人", "humidifier": "加濕器",
    "water_heater": "熱水器", "valve": "閥門", "weather": "天氣", "button": "按鈕",
    "number": "數值設定", "select": "選項", "update": "更新", "remote": "遙控器",
    "siren": "警報器", "event": "事件", "text": "文字", "calendar": "行事曆",
    "input_boolean": "虛擬開關", "input_button": "虛擬按鈕", "input_number": "虛擬數值",
    "input_select": "虛擬選項", "input_text": "虛擬文字", "timer": "計時器",
    "zone": "區域", "image": "影像", "lawn_mower": "割草機", "air_quality": "空氣品質",
}
TYPES = {
    "switch": {"outlet": "插座"},
    "media_player": {"tv": "電視", "speaker": "喇叭", "receiver": "影音接收器"},
    "humidifier": {"dehumidifier": "除濕機"},
    "cover": {"garage": "車庫門", "gate": "大門", "door": "電動門", "window": "電動窗",
              "blind": "百葉窗", "curtain": "窗簾", "shade": "遮陽簾", "shutter": "捲門"},
    "binary_sensor": {"door": "門磁", "window": "窗磁", "motion": "動作感測器",
                      "occupancy": "占用感測器", "presence": "存在感測器", "smoke": "煙霧警報",
                      "gas": "氣體警報", "moisture": "漏水感測器", "opening": "開合感測器",
                      "vibration": "震動感測器", "connectivity": "連線狀態", "battery": "電池狀態"},
    "sensor": {"temperature": "溫度感測器", "humidity": "濕度感測器", "power": "功率計",
               "energy": "電量計", "battery": "電池狀態", "illuminance": "照度感測器",
               "current": "電流計", "voltage": "電壓計", "carbon_dioxide": "二氧化碳感測器",
               "pm25": "細懸浮微粒感測器", "aqi": "空氣品質", "water": "水表", "gas": "瓦斯表"},
}
PRIMARY = set("climate vacuum fan humidifier media_player water_heater camera lock cover valve alarm_control_panel lawn_mower".split())
SECONDARY = {"switch", "light", "siren", "remote", "button"}


def domain(e):
    return e.eid.partition(".")[0]


def category(e):
    family = domain(e)
    kind = e.device_class
    if kind in TYPES.get(family, {}):
        return TYPES[family][kind]
    if kind and family in ("sensor", "binary_sensor", "cover"):
        return f"{DOMAINS[family]} · {kind}"
    return DOMAINS.get(family, family)


def main_entity(items):
    # Never guess one primary type for a bridge exposing unrelated appliances.
    regular = [e for e in items if not e.entity_category]
    if len({domain(e) for e in regular if domain(e) in PRIMARY | {"light", "switch"}}) > 1:
        return None
    for domains in (PRIMARY, SECONDARY, {"binary_sensor", "sensor"}):
        candidates = [e for e in regular if domain(e) in domains]
        if candidates:
            return candidates[0] if len(candidates) == 1 else None
    return None


def group_devices(entities):
    devices = defaultdict(list)
    for e in entities:
        devices[(bool(e.device_id), e.device_id or e.eid)].append(e)
    groups = defaultdict(list)
    for items in devices.values():
        main = main_entity(items)
        if not main and len(items) > 1 and items[0].device_name:
            regular = [e for e in items if not e.entity_category]
            primary = [e for e in regular if domain(e) in PRIMARY]
            base = primary or [e for e in regular if domain(e) in SECONDARY] or regular or items
            labels = {category(e) for e in base}
            label = labels.pop() if len(labels) == 1 else "多功能裝置"
            root = min(base, key=lambda e: e.eid)
            groups[label].extend((root, e) for e in items)
        else:
            for e in items:
                root = main or e
                groups[category(root)].append((root, e))
    for entries in groups.values():
        entries.sort(key=lambda pair: (pair[0].name, pair[0].eid, pair[0] != pair[1], pair[1].name))
    return dict(sorted(groups.items()))
