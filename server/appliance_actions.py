"""Single-entity actions. No resident-supplied service or target payload."""
import re

class DuplicateControl(PermissionError):
    """The same HA endpoint and action were already dispatched."""


POWER = {"on": ("turn_on", "開啟"), "off": ("turn_off", "關閉")}
ACTIONS = {domain: POWER for domain in (
    "light", "switch", "input_boolean", "fan", "climate", "humidifier", "water_heater",
    "media_player", "siren", "remote", "automation")}
ACTIONS.update({
    "lock": {"lock": ("lock", "上鎖"), "unlock": ("unlock", "解鎖")},
    "cover": {"open": ("open_cover", "打開"), "close": ("close_cover", "關閉"),
              "stop": ("stop_cover", "停止")},
    "valve": {"open": ("open_valve", "打開閥門"), "close": ("close_valve", "關閉閥門")},
    "vacuum": {"start": ("start", "開始清掃"), "stop": ("stop", "停止清掃"),
               "return": ("return_to_base", "返回充電座")},
    "button": {"press": ("press", "按下按鈕")},
    "input_button": {"press": ("press", "按下按鈕")},
    "scene": {"activate": ("turn_on", "啟用情境")},
    "script": {"run": ("turn_on", "執行腳本")},
    "camera": POWER,
    "media_player": {**POWER, "play": ("media_play", "播放"), "pause": ("media_pause", "暫停")},
})


def actions(entity):
    if not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", entity.eid):
        return {}
    return ACTIONS.get(entity.eid.partition(".")[0], {})


def manual(op):
    return (isinstance(op, str) and op.startswith("manual:") and op.isprintable()
            and 0 < len(op[7:].strip()) and len(op) <= 107)


def describe(entity, op):
    if manual(op):
        return "人工處理（不送出指令） · " + op[7:]
    service, title = actions(entity)[op]
    return f"{title} · {entity.eid.partition('.')[0]}.{service}"
