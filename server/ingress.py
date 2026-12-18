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


def panel(rpc, sync, address=("0.0.0.0", 8099)):
    class Ingress(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.client_address[0] != "172.30.32.2":
                self.send_error(403)
                return
            if self.path.partition("?")[0] != "/":
                self.send_error(404)
                return
            status = lambda ok: "正常" if ok else "無回應"
            chat = status(healthy(sync.server_port, "/", 200))
            auth = status(all(healthy(rpc.server_port, b.guard.auth_meta, 200)
                              for b in rpc.bindings.values()))
            body = f"""<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ByMe Server</title>
<style>body{{font:17px system-ui;margin:3em auto;padding:0 1em;max-width:34em;
background:#f3f6f5;color:#143f41}}article{{background:white;padding:1.5em;border-radius:18px}}
p{{line-height:1.65}}a{{color:#156461}}small{{color:#7e5028}}</style>
<article><small>HA 商店安裝 · 0.8.0-dev.5</small><h1>ByMe Server</h1>
<p>訊息服務　{chat}</p><p>MCP 授權端點（{len(rpc.bindings)} 戶）　{auth}</p>
<p>版本更新　由 HA 應用程式商店管理</p><hr><p>目前為隔離測試模式，尚未連接正式住戶、AI 或智慧家庭設備。</p>
<a href="./">重新檢查服務狀態</a></article></html>""".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'")
            self.end_headers()
            self.wfile.write(body)

    return ThreadingHTTPServer(address, Ingress)
