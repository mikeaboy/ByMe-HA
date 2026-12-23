"""Owner-only resident permission checklist."""
from collections import defaultdict
from .appliance_types import group_devices, category, main_entity
from html import escape
from .appliance_actions import actions
from .control_test import dialog


def device_key(e):
    return (bool(e.device_id), e.device_id or e.eid)


def permission_groups(items):
    devices = defaultdict(list)
    for e in items:
        devices[device_key(e)].append(e)
    zones = defaultdict(lambda: defaultdict(list))
    for members in devices.values():
        members.sort(key=lambda e: (bool(e.entity_category), e.eid))
        root = main_entity(members)
        labels = {category(e) for e in members if not e.entity_category}
        title = category(root) if root else next(iter(labels)) if len(labels)==1 else "多功能裝置"
        root = root or members[0]
        areas = {e.area_name for e in members if e.area_name}
        area = "跨分區" if len(areas)>1 else root.area_name or next(iter(areas), "未分區")
        zones[area][title].append((root, members))
    return [(area,dict(sorted(types.items()))) for area,types in sorted(zones.items())]


def choice(members, flag, title, modes, fresh):
    keys = [e.key for e in members]
    selected = [k for k in keys if flag in modes.get(k, "")]
    partial = 0 < len(selected) < len(keys)
    checked = " checked" if selected else ""
    disabled = "" if fresh or selected else " disabled"
    text = "部分" if partial else ""
    return (f'<label><input type="checkbox" name="{flag}" value="{",".join(selected or keys)}"'
            f' data-keys="{",".join(keys)}" data-initial="{",".join(selected)}"{checked}{disabled}>'
            f'{title}<small>{text}</small></label>')


def area_groups(items):
    zones = defaultdict(list)
    for e in items:
        zones[(e.area_id, e.area_name)].append(e)
    ordered = sorted(zones, key=lambda key: (not key[0], key[1], key[0]))
    return [(name or "未分區", group_devices(zones[(key, name)])) for key, name in ordered]


def heading(title, count, level, scope):
    return (f'<details class="group {level}"><summary>{escape(title)} <span>（{count}）</span></summary>'
            f'<div class="bulk"><label><input type="checkbox" data-all="r">{scope}讀取</label>'
            f'<label><input type="checkbox" data-all="w">{scope}直接控制</label></div>')


def checklist(groups, modes, fresh):
    rows = ['<input type="search" aria-label="搜尋家電" placeholder="搜尋分區、類型、名稱或實體 ID">',
            '<p class="empty" hidden>找不到符合的家電</p>']
    for area, types in groups:
        rows.append(heading(area, sum(map(len, types.values())), "area", "全區"))
        rows.append(device_rows(types, modes, fresh))
        rows.append('</details>')
    return "".join(rows)


def device_rows(types, modes, fresh):
    rows = []
    for title, devices in types.items():
        rows.append(heading(title, len(devices), "kind", "全類"))
        for root, members in sorted(devices, key=lambda pair: pair[0].device_name or pair[0].name):
            label = root.device_name or root.name
            status = "" if any(e.state for e in members) else " · 狀態未知"
            if not any(actions(e) for e in members):
                status += " · 人工處理"
            words = [word for e in members for word in (e.name,e.device_name,e.eid,*e.aliases)]
            rows.append(f'<div class="appliance" data-search="{escape(" ".join(words))}">'
                        f'<div>{escape(label)}{status}</div>'
                        + choice(members, "r", "讀取", modes, fresh)
                        + choice(members, "w", "直接控制", modes, fresh) + '</div>')
        rows.append('</details>')
    return "".join(rows)


def permissions(home, db, cards, csrf, status):
    fresh = home.fresh()
    groups = permission_groups(home.items.values())
    test = dialog(home, csrf, area_groups(home.items.values())) if fresh else ""
    out = [f'<header><span>{status}</span>{test}<a href="#settings">連線設定 ›</a></header>',
           '<article><h2>住戶家電權限</h2>']
    if not cards:
        out.append('<p>尚無住戶，請先完成入住。</p>')
    elif not groups:
        out.append('<p>尚無可授權的家電，請檢查連線與同步結果。</p>')
    else:
        out.append('<p class="muted">直接控制免逐次核准，包含解鎖及執行腳本。勾選會涵蓋整台裝置目前的功能。</p>')
    templates = list(db.execute("SELECT name,modes FROM ha_templates ORDER BY name"))
    options = "".join(f'<option value="{escape(name)}" data-modes="{escape(modes)}">{escape(name)}</option>'
                      for name, modes in templates)
    out.append('<p class="muted">讀取可能將位置、門鎖等狀態傳至雲端。搜尋時全選只影響符合的項目。</p>')
    names = [card["name"] for card in cards.values()]
    for room, card in cards.items():
        binding = home.identity(db, room)
        modes = dict(db.execute("SELECT k,mode FROM ha_grants JOIN ha_open USING(k) WHERE room=? AND binding=?",
                                (room, binding)))
        count = len({device_key(home.items[k]) for k in modes if k in home.items})
        label = f"已授權 {count} 台" if binding else "尚無權限"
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
            out.append('<small>「部分」沿用舊權限。勾選改為整台，取消勾選會撤銷整台權限。</small>'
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
