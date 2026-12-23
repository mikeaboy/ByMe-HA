"""Owner-only resident permission checklist."""
from collections import defaultdict
from .appliance_types import group_devices
from html import escape
from .appliance_actions import actions
from .control_test import dialog


def choice(entity, flag, title, mode, editable):
    checked = " checked" if flag in mode else ""
    disabled = "" if editable or checked else " disabled"
    return (f'<label><input type="checkbox" name="{flag}" value="{entity.key}"'
            f'{checked}{disabled}>{title}</label>')


def area_groups(items):
    zones = defaultdict(list)
    for e in items:
        zones[(e.area_id, e.area_name)].append(e)
    ordered = sorted(zones, key=lambda key: (not key[0], key[1], key[0]))
    return [(name or "未分區", group_devices(zones[(key, name)])) for key, name in ordered]


def heading(title, count, level, scope):
    return (f'<details class="group {level}"><summary>{escape(title)} <span>（{count}）</span></summary>'
            f'<div class="bulk"><label><input type="checkbox" data-all="r">{scope}讀取</label>'
            f'<label><input type="checkbox" data-all="w">{scope}申請控制</label></div>')


def checklist(groups, modes, fresh):
    rows = ['<input type="search" aria-label="搜尋家電" placeholder="搜尋分區、類型、名稱或實體 ID">',
            '<p class="empty" hidden>找不到符合的家電</p>']
    for area, types in groups:
        rows.append(heading(area, sum(len({(bool(e.device_id), e.device_id or e.eid) for _, e in entries}) for entries in types.values()), "area", "全區"))
        rows.append(device_rows(types, modes, fresh))
        rows.append('</details>')
    return "".join(rows)


def entity_row(e, modes, fresh, compact=False):
    mode = modes.get(e.key, "")
    label = e.name
    if compact and e.device_name and e.name == e.eid:
        label = e.device_name
    status = " · 狀態未知" if not e.state else ""
    if not actions(e):
        status += " · 人工處理"
    identifier = f'<small>{escape(e.eid)}</small>' if not compact and label != e.eid else ""
    keywords = escape(" ".join([e.name, e.device_name, e.eid, *e.aliases]))
    return (f'<div class="appliance" data-search="{keywords}"><div>{escape(label)}{status}{identifier}</div>'
            + choice(e, "r", "讀取", mode, fresh) + choice(e, "w", "申請控制", mode, fresh) + '</div>')


def device_rows(types, modes, fresh):
    rows = []
    for title, entities in types.items():
        devices = defaultdict(list)
        for root, e in entities:
            devices[(bool(e.device_id), e.device_id or e.eid)].append((root, e))
        rows.append(heading(title, len(devices), "kind", "全類"))
        for entries in devices.values():
            root, first = entries[0]
            if len(entries) == 1:
                rows.append(entity_row(first, modes, fresh, compact=True))
                continue
            label = root.device_name or root.name
            rows.append(f'<details class="unit"><summary>{escape(label)} <span></span></summary>')
            rows.extend(entity_row(e, modes, fresh) for _, e in entries)
            rows.append('</details>')
        rows.append('</details>')
    return "".join(rows)


def permissions(home, db, cards, csrf, status):
    fresh = home.fresh()
    groups = area_groups(home.items.values())
    test = dialog(home, csrf, groups) if fresh else ""
    out = [f'<header><span>{status}</span>{test}<a href="#settings">連線設定 ›</a></header>',
           '<article><h2>住戶家電權限</h2>']
    if not cards:
        out.append('<p>尚無住戶，請先完成入住。</p>')
    elif not groups:
        out.append('<p>尚無可授權的家電，請檢查連線與同步結果。</p>')
    else:
        out.append('<p class="muted">選擇住戶，依 HA 分區勾選家電後儲存。控制須由屋主逐次核准，人工處理項目不會送出設備指令。</p>')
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
