"""One-shot owner control through the authenticated Ingress only."""
from html import escape
import json
import secrets
from .appliance_actions import actions, describe


def dialog(home, csrf, groups):
    options = []
    zones = []
    for i, (area, types) in enumerate(groups):
        before = len(options)
        for entities in types.values():
            for _, e in entities:
                if not actions(e) or not e.state:
                    continue
                labels = {op: describe(e, op) for op in actions(e)}
                packed = escape(json.dumps(labels, ensure_ascii=False))
                options.append(f'<option value="{e.key}" data-zone="{i}" data-state="{escape(e.state)}" '
                               f'data-ops="{packed}">{escape(e.name)} · {escape(e.eid)}</option>')
        if len(options) > before:
            zones.append(f'<option value="{i}">{escape(area)}</option>')
    if not options:
        return '<small>目前沒有可測試的設備</small>'
    return f"""<button type="button" id="try-device">測試控制</button>
    <dialog id="control" aria-labelledby="control-title">
    <h2 id="control-title">測試控制</h2>
    <form method="post" action="./#home">
    <input type="hidden" name="csrf" value="{csrf}">
    <input type="hidden" name="revision" value="{home.revision}">
    <input type="hidden" name="ticket" value="{home.test_ticket}">
    <input type="hidden" name="action" value="ha-test">
    <label>分區<select id="zone">{''.join(zones)}</select></label>
    <label>家電<select name="key" required><option value="">請選擇家電</option>{''.join(options)}</select></label>
    <label>動作<select name="op" required></select></label>
    <p class="target"></p>
    <small>這會操作真實設備，可能觸發連動。請先核對家電及動作。</small>
    <p role="status" aria-live="polite"></p>
    <div class="actions"><button type="button" id="dismiss">關閉</button>
    <button disabled type="submit">確認執行一次</button></div>
    </form></dialog>"""


def execute(home, one):
    key, op = one("key"), one("op")
    with home.lock:
        cached = home.items.get(key)
        if (one("revision") != home.revision or one("ticket") != home.test_ticket
                or not cached or not home.fresh() or not cached.state or op not in actions(cached)):
            raise PermissionError()
        home.test_ticket = secrets.token_hex(24)
    try:
        with home.test_connection() as (live, send):
            with home.lock, home.db() as db:
                target = live.get(key)
                if (one("revision") != home.revision or not home.fresh() or not target
                        or not target.state or op not in actions(target) or target.name != cached.name
                        or (target.area_id, target.area_name) != (cached.area_id, cached.area_name)):
                    return "設備或設定已變更，未送出。請重新整理。"
                send(target, op)
                home.updated = 0
                home.record(db, "-", target.eid, "屋主測試 " + op)
        home.refresh()
        with home.lock:
            current = home.items.get(key)
            state = current.state if home.fresh() and current else ""
            return "HA 已接收。最新狀態為 " + (state or "未知") + "，請核對實際效果。"
    except Exception:
        return "無法確認執行結果。請先檢查設備，勿直接重送。"
