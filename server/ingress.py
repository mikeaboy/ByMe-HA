"""Supervisor Ingress panel. No request or session logging."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.client import HTTPConnection
from html import escape
from urllib.parse import parse_qs
import secrets
import socket
import re

SUPERVISOR = "172.30.32.2"


def healthy(port, path, expected):
    client = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        client.request("GET", path)
        return client.getresponse().status == expected
    except OSError:
        return False
    finally:
        client.close()


def panel(rpc, sync, address=("0.0.0.0", 8099), *, vault=None, imported=False, devices=None, host=""):
    csrf = secrets.token_hex(32)
    enabled = bool(devices and host and not imported)

    def controls(note):
        if not enabled:
            return "<p>Mac 測試入口未啟用。須關閉匯入預覽並設定 mac_test_host。</p>"
        origin = escape(socket.gethostname().replace("_","-"))
        def button(action, label):
            return (f'<form method="post" action="./"><input type="hidden" name="csrf" value="{csrf}">'
                    f'<button name="action" value="{escape(action)}">{escape(label)}</button></form>')
        lines = [f"<p>Mac 網址　https://{escape(host)}<br>Tunnel 內部目的地　http://{origin}:8100</p>",
                 "<p>Mac v0.8.0 已配對時會自動重連，無需重發配對碼。僅限合成資料，配對後可讀寫全部測試房間。</p>",note,
                 button("invite","產生一次性配對碼"),"<h3>已配對裝置</h3>"]
        for device in devices.ids():
            lines.append(button("revoke-"+device,"撤銷裝置 "+device[:12]))
        if len(lines)==5:
            lines.append("<p>尚未配對</p>")
        return "".join(lines)

    class Ingress(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.client_address[0] != SUPERVISOR or not enabled or self.path != "/":
                return self.send_error(403)
            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get_all("Transfer-Encoding") or len(lengths)!=1 or
                    not re.fullmatch("[0-9]{1,3}",lengths[0]) or
                    self.headers.get_content_type()!="application/x-www-form-urlencoded"):
                return self.send_error(400)
            fields = parse_qs(self.rfile.read(int(lengths[0])).decode("ascii","replace"))
            if fields.get("csrf") != [csrf] or len(fields.get("action",[]))!=1:
                return self.send_error(403)
            action = fields["action"][0]
            if action=="invite":
                code = devices.invite()
                note = f"<p>三分鐘內限用一次，請勿分享。<br><code>{escape(code)}</code></p>"
            elif re.fullmatch("revoke-[a-f0-9]{32}",action):
                devices.revoke(action[7:])
                note = "<p>裝置已撤銷。</p>"
            else:
                return self.send_error(400)
            self.render(note)

        def do_GET(self):
            self.render("")

        def render(self, result):
            if self.client_address[0] != SUPERVISOR:
                self.send_error(403)
                return
            if vault and self.path == "/recipient.der":
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(vault.public)))
                self.end_headers()
                self.wfile.write(vault.public)
                return
            if self.path.partition("?")[0] != "/":
                self.send_error(404)
                return
            status = lambda ok: "正常" if ok else "無回應"
            chat = status(healthy(sync.server_port, "/", 200))
            auth = status(all(healthy(rpc.server_port, b.guard.auth_meta, 200)
                              for b in rpc.bindings.values()))
            note = "尚未指定加密副本"
            if vault and vault.approved:
                try:
                    c = vault.restore()
                    note = (f"已驗證 {c['residents']} 戶 · 有效授權 {c['grants']} · 有效訂閱 {c['subscriptions']}"
                            f"<br>時間軸 {c['messages']} 筆（含通知 {c['notices']} 筆） · 工作日誌 {c['journal']} 筆")
                except Exception:
                    note = "副本驗證失敗，未啟用正式服務"
            body = f"""<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ByMe Server</title>
<style>body{{font:17px system-ui;margin:3em auto;padding:0 1em;max-width:34em;
background:#f3f6f5;color:#143f41}}article{{background:white;padding:1.5em;border-radius:18px}}
button{{font:inherit;padding:.6em;margin:.2em 0}}code{{overflow-wrap:anywhere;user-select:all}}p{{line-height:1.65;overflow-wrap:anywhere}}a{{color:#156461}}small{{color:#7e5028}}</style>
<article><small>HA 商店安裝 · 0.8.0-dev.9</small><h1>ByMe Server</h1>
<p>訊息服務　{chat}</p><p>MCP 授權端點（{len(rpc.bindings)} 戶）　{auth}</p>
<h2>Mac 測試連線</h2>{controls(result)}
<h2>加密副本</h2><p>{note}</p><p>僅驗證，不派送訊息。</p>
<p>版本更新　由 HA 應用程式商店管理</p><hr><p>{'已載入住戶副本至本機隔離路由；外部訊息派送及 Tunnel 尚未啟用。' if imported else '目前為隔離測試模式，尚未連接正式住戶、AI 或智慧家庭設備。'}</p>
<a href="./">重新檢查服務狀態</a></article></html>""".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'; form-action 'self'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

    return ThreadingHTTPServer(address, Ingress)
