"""Owner-only resident permission checklist."""
from collections import defaultdict
from html import escape
from .appliance_actions import actions


def category(entity):
    if entity.kind == "light":
        return "燈具"
    if entity.kind == "sensor":
        return {"temperature": "溫度感測器", "humidity": "濕度感測器"}.get(entity.device_class, "感測器")
    domain = entity.eid.partition(".")[0]
    types = {"switch": "開關", "lock": "門鎖", "camera": "攝影機", "cover": "窗簾與遮蔽",
             "sensor": "其他感測器", "binary_sensor": "二元感測器", "light": "其他燈具",
             "climate": "空調", "fan": "風扇", "media_player": "影音設備", "person": "人員位置",
             "device_tracker": "裝置追蹤", "alarm_control_panel": "警報", "automation": "自動化",
             "scene": "情境", "script": "腳本", "vacuum": "掃地機器人", "humidifier": "加濕器",
             "water_heater": "熱水器", "valve": "閥門", "weather": "天氣", "button": "按鈕"}
    return types.get(domain, domain)


def choice(entity, flag, title, mode, editable):
    checked = " checked" if flag in mode else ""
    disabled = "" if editable or checked else " disabled"
    return (f'<label><input type="checkbox" name="{flag}" value="{entity.key}"'
            f'{checked}{disabled}>{title}</label>')


def checklist(groups, modes, fresh):
    rows = ['<input type="search" aria-label="搜尋家電" placeholder="搜尋家電名稱或實體 ID">',
            '<p class="empty" hidden>找不到符合的家電</p>']
    for title, entities in groups.items():
        rows.append(f'<details class="group"><summary>{escape(title)} <span>（{len(entities)}）</span></summary>')
        rows.append('<div class="bulk"><label><input type="checkbox" data-all="r">全選讀取</label>')
        rows.append('<label><input type="checkbox" data-all="w">全選申請控制</label>')
        rows.append('</div>')
        for e in entities:
            mode = modes.get(e.key, "")
            editable = fresh
            status = "" if e.state else " · 狀態未知"
            if not actions(e):
                status += " · 人工處理"
            identifier = f'<small>{escape(e.eid)}</small>' if e.name != e.eid else ""
            rows.append(f'<div class="appliance"><div>{escape(e.name)}{status}{identifier}</div>')
            rows.append(choice(e, "r", "讀取", mode, editable))
            rows.append(choice(e, "w", "申請控制", mode, editable))
            rows.append('</div>')
        rows.append('</details>')
    return "".join(rows)


def permissions(home, db, cards, csrf, status):
    fresh = home.fresh()
    groups = defaultdict(list)
    for e in sorted(home.items.values(), key=lambda item: (item.name, item.eid)):
        title = category(e)
        if title:
            groups[title].append(e)
    out = [f'<header><span>{status}</span><a href="#settings">連線設定 ›</a></header>',
           '<article><h2>住戶家電權限</h2>']
    if not cards:
        out.append('<p>尚無住戶，請先完成入住。</p>')
    elif not groups:
        out.append('<p>尚無可授權的家電，請檢查連線與同步結果。</p>')
    else:
        out.append('<p class="muted">選擇住戶，勾選家電後儲存。控制須由屋主逐次核准，人工處理項目不會送出設備指令。</p>')
    templates = list(db.execute("SELECT name,modes FROM ha_templates ORDER BY name"))
    options = "".join(f'<option value="{escape(name)}" data-modes="{escape(modes)}">{escape(name)}</option>'
                      for name, modes in templates)
    out.append('<p class="muted">讀取可能將位置、門鎖等狀態傳至雲端。搜尋時全選只影響符合的項目。</p>')
    names = [card["name"] for card in cards.values()]
    for room, card in cards.items():
        binding = home.identity(db, room)
        modes = dict(db.execute("SELECT k,mode FROM ha_grants JOIN ha_open USING(k) WHERE room=? AND binding=?",
                                (room, binding)))
        label = f"已授權 {len(modes)} 項" if binding else "尚無權限"
        suffix = " · " + escape(room[-8:]) if names.count(card["name"]) > 1 else ""
        out.append(f'<details class="resident" name="resident"><summary>{escape(card["name"])}'
                   f'{suffix} <small>{label}</small></summary>')
        if not binding:
            out.append('<p>此住戶僅能聊天或尚未完成通道授權。</p>')
        elif groups:
            hidden = dict(csrf=csrf, revision=home.revision, room=room, binding=binding)
            out.append('<form class="grants" method="post" action="./#home">')
            out.extend(f'<input type="hidden" name="{k}" value="{escape(v)}">' for k,v in hidden.items())
            if options:
                out.append('<div class="bulk"><select aria-label="自訂範本"><option value="">選擇範本</option>'
                           + options + '</select><button type="button" class="apply">套用範本</button></div>'
                           '<small class="feedback" role="status">套用會取代目前勾選，儲存後才生效。</small>')
            out.append(checklist(groups, modes, fresh))
            out.append('<small>同步失效時只能撤銷。變更權限會取消待核准請求。</small>'
                       '<div class="actions"><button type="reset">還原</button>'
                       '<button name="action" value="ha-grants">儲存權限</button></div>'
                       '<details><summary>將勾選項目另存為範本</summary>'
                       '<input name="template_name" maxlength="32" aria-label="範本名稱" placeholder="例如：客廳照明">'
                       '<button name="action" value="ha-template">新增範本</button></details></form>')
        out.append('</details>')
    out.append('</article><article>')
    if templates:
        out.append('<details><summary>管理自訂範本</summary>')
        for name, modes in templates:
            out.append(f'<details><summary>{escape(name)}</summary><form method="post" action="./#home">'
                       f'<input type="hidden" name="csrf" value="{csrf}">'
                       f'<input type="hidden" name="revision" value="{home.revision}">'
                       f'<input type="hidden" name="template" value="{escape(name)}">'
                       f'<input type="hidden" name="snapshot" value="{escape(modes)}">'
                       '<button name="action" value="ha-template-delete">確認刪除範本</button></form></details>')
        out.append('</details>')
    return "".join(out)
