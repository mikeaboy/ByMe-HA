"""Presentation for the private HA Ingress page."""
from pathlib import Path

WEB = Path(__file__).with_name("web")
STYLE = (WEB / "admin.css").read_text(encoding="utf8")
SCRIPT = "\n".join((WEB / name).read_text(encoding="utf8") for name in ("admin.js", "control-test.js"))
PAGES = [
    ("overview", "首頁", "M3 10 12 3l9 7v11h-6v-7H9v7H3Z"),
    ("people", "住戶", "M16 21v-2a7 6 0 0 0-14 0v2 M9 3a4 4 0 1 0 .01 8A4 4 0 0 0 9 3M16 4q6 3 0 6m2 4q4 1 4 7"),
    ("home", "智慧家庭", "M9 17c0-4-4-4-4-9a7 7 0 0 1 14 0c0 5-4 5-4 9Zm1 4h4"),
    ("devices", "裝置", "M7 2h10q2 0 2 2v16q0 2-2 2H7q-2 0-2-2V4q0-2 2-2Zm4 16h2"),
    ("settings", "設定", "M3 6h4m4 0h10M3 18h10m4 0h4M9 4a2 2 0 1 0 .01 4A2 2 0 0 0 9 4m6 12a2 2 0 1 0 .01 4A2 2 0 0 0 15 16"),
]


def fold(label, content, opened=False):
    return f'<details {"open" if opened else ""}><summary>{label}</summary>{content}</details>'


def page(nonce, chat, auth, count, residents, devices, parts, cleanup, note, imported, notice):
    links = "".join(
        f'<a href="#{key}"><svg aria-hidden="true" viewBox="0 0 24 24"><path d="{path}"/></svg>{title}</a>'
        for key, title, path in PAGES)
    state = parts.get("state", "尚未連線")
    pending = parts.get("pending") or '<p class="muted">目前沒有人工請求</p>'
    warning = '<p>隔離預覽中，外部派送及 Tunnel 尚未啟用。</p>' if imported else ''
    overview = f"""
    <header><h1>服務總覽</h1><a href="./">重新整理</a></header>
    <p class="muted">Made by me, to stand by me.</p>{warning}
    <article><h2>服務狀態</h2>
    <p class="line">訊息服務 <span>{chat}</span></p>
    <p class="line">MCP 端點 · {count} 戶 <span>{auth}</span></p>
    <a class="line" href="#settings">智慧家庭 <span>{state} ›</span></a></article>
    <article><h2>待人工處理</h2>{pending}</article>"""
    settings = parts.get("settings", "")
    backup = fold("加密副本", f"<p>{note}</p><p>移轉副本不派送訊息。</p>")
    screens = {
        "overview": overview,
        "people": '<h1>住戶</h1><article>'+residents+'</article>',
        "devices": '<h1>手機與 Mac</h1><article>'+devices+'</article>',
        "home": '<h1>智慧家庭</h1>'+parts.get("equipment", '<article><a href="#settings">前往設定查看連線 ›</a></article>'),
        "settings": f"""<h1>設定</h1><article>{settings}</article>
            <article>{backup}{cleanup}</article><small>HA 商店安裝 · 0.8.0-dev.70</small>"""
    }
    panels = "".join(f'<section id="{key}" tabindex="-1">{content}</section>'
                     for key, content in screens.items())
    return f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>ByMe Server</title><style>{STYLE}</style></head>
<body><aside><b>ByMe</b><nav aria-label="主要導覽">{links}</nav></aside>
<main><div role="status">{notice}</div>{panels}</main>
<script nonce="{nonce}">{SCRIPT}</script></body></html>""".encode()

