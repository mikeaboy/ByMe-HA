"""Read-only Supervisor Ingress panel. No request or session logging."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.client import HTTPConnection


def healthy(port, path, expected):
    client = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        client.request("GET", path)
        return client.getresponse().status == expected
    except OSError:
        return False
    finally:
        client.close()


def panel(rpc, sync, address=("0.0.0.0", 8099), *, vault=None, imported=False):
    class Ingress(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.client_address[0] != "172.30.32.2":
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
p{{line-height:1.65}}a{{color:#156461}}small{{color:#7e5028}}</style>
<article><small>HA 商店安裝 · 0.8.0-dev.6</small><h1>ByMe Server</h1>
<p>訊息服務　{chat}</p><p>MCP 授權端點（{len(rpc.bindings)} 戶）　{auth}</p>
<h2>加密副本</h2><p>{note}</p><p>僅驗證，不派送訊息。</p>
<p>版本更新　由 HA 應用程式商店管理</p><hr><p>{'已載入住戶副本至本機隔離路由；外部訊息派送及 Tunnel 尚未啟用。' if imported else '目前為隔離測試模式，尚未連接正式住戶、AI 或智慧家庭設備。'}</p>
<a href="./">重新檢查服務狀態</a></article></html>""".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'")
            self.end_headers()
            self.wfile.write(body)

    return ThreadingHTTPServer(address, Ingress)
