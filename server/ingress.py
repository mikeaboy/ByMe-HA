"""Supervisor Ingress panel. No request or session logging."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.client import HTTPConnection
from html import escape
from datetime import datetime, timezone, timedelta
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


def panel(rpc, sync, address=None, *, vault=None, imported=False, devices=None, host="", cleanup=None):
    if address is None:
        # Bind only to the Supervisor-facing interface on the HA app network.
        import ipaddress
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as probe:
            probe.connect((SUPERVISOR,8099))
            internal = probe.getsockname()[0]
        if ipaddress.ip_address(internal) not in ipaddress.ip_network("172.30.32.0/23"):
            raise RuntimeError("HA Supervisor network unavailable")
        address = (internal,8099)
    csrf = secrets.token_hex(32)
    enabled = bool(devices and host and not imported)

    home = getattr(getattr(sync, "directory", None), "home", None) if enabled else None

    def is_owner(request):
        return bool(home and request.headers.get_all("X-Remote-User-Id") == [home.credentials.owner])

    def home_panel(request):
        if not home:
            ident = request.headers.get("X-Remote-User-Id","")
            hint = f"<p>目前 HA 使用者 ID　<code>{ident}</code></p>" if re.fullmatch("[0-9a-f]{32}",ident) else ""
            return hint+"<h2>智慧家庭權限</h2><p>"+escape(getattr(sync,"home_error","未啟用。請設定 home_owner_id 與 home_tls_host。"))+"</p>"
        try:
            return home.render(csrf, sync.directory.snapshot()["cards"])
        except Exception:
            return "<p>無法載入設備權限，請檢查服務。</p>"

    def button(action, label, password=False):
        field = ('<label>清除專用密碼 <input required type="password" name="password" '
                 'autocomplete="off" maxlength="64"></label><br>') if password else ''
        return (f'<form method="post" action="./"><input type="hidden" name="csrf" value="{csrf}">'
                f'{field}<button name="action" value="{escape(action)}">{escape(label)}</button></form>')

    def cleanup_controls(files, result):
        if not cleanup:
            return ""
        title = "<h2>住戶與連線管理</h2>"
        if imported:
            return title+"<p>請先關閉 isolated_import_preview 並重新啟動，避免清除正在使用的資料。</p>"
        if not cleanup.enabled:
            return title+"<p>清除功能已鎖定。請在 App 設定填入 16–64 字的獨立 cleanup_password，儲存並重啟。</p>"
        choices = cleanup.choices(files)
        options = "".join(f'<option value="{escape(k)}">{escape(v)}</option>' for k,v in choices.items())
        return (title + result + '<form method="post" action="./">'
                f'<input type="hidden" name="csrf" value="{csrf}">'
                '<select required name="selection"><option value="">請選擇來源與住戶</option>'
                +options+'</select><br><button name="action" value="review">清除紀錄（保留住戶）</button> '
                '<button name="action" value="remove">移除住戶與配對</button></form>'
                '<p>只處理選定來源。移除住戶也會撤銷該戶授權。共用裝置配對、群組及其他住戶保留。</p>')

    def naming(action,name="",place=""):
        role='<label><input type="checkbox" name="readonly" value="1">僅閱覽所有聊天室（未勾選為屋主）</label>' if action=="invite" else ""
        caption="產生一次性配對碼" if action=="invite" else "儲存變更"
        return (f'<form class="naming" method="post" action="./"><input type="hidden" name="csrf" value="{csrf}">'
                f'<label>裝置名稱<input name="name" maxlength="32" value="{escape(name)}" placeholder="留空自動辨識類型"></label>'
                f'<label>裝置備註<input name="place" maxlength="32" value="{escape(place)}" placeholder="選填，例如家裡、公司"></label>'
                f'{role}<button name="action" value="{escape(action)}">{caption}</button></form>')

    def controls(note):
        if not enabled:
            return "<p>Mac 測試入口未啟用。須關閉匯入預覽並設定 mac_test_host。</p>"
        origin = escape(socket.gethostname().replace("_","-"))
        lines = [f'<p>手機版　<a target="_blank" rel="noreferrer" href="https://{escape(host)}/mobile/">開啟 ByMe 手機版</a><br>手機網址　https://{escape(host)}/mobile/<br>Mac 網址　https://{escape(host)}<br>Tunnel 內部目的地　http://{origin}:8100</p>',
                 "<p>Mac v0.8.0 以上已配對時會自動重連，無需重發配對碼。僅限合成資料，配對後可查看全部測試房間，僅屋主可管理。</p>",note,
                 naming("invite"),"<h3>已配對裝置</h3>"]
        paired=devices.paired()
        for device,name,place,stamp,kind,ip,location in paired:
            view=devices.readonly(device)
            title=name or kind or "未命名裝置"
            when=(datetime.fromtimestamp(stamp,timezone(timedelta(hours=8))).strftime("%Y/%m/%d %H:%M:%S")+"（台灣時間）"
                  if stamp is not None else "未記錄")
            subtitle=(escape(kind)+" · " if name and kind and name!=kind else "")+device[:12]
            lines.append(f'<section class="device"><strong>{escape(title)}</strong> <small>{subtitle}</small>'
                         f'<p>配對時間　{when}<br>配對 IP　{escape(ip) if ip else "未記錄"}<br>配對地點（IP 推估）　{escape(location) if location else "無法判定"}</p>'
                         +(f'<p>備註　{escape(place)}</p>' if place else "")
                         +'<details><summary>編輯名稱與備註</summary>'+naming("rename-"+device,name,place)+'</details>'
                         +button(("owner-" if view else "view-")+device,"僅閱覽 · 改為屋主" if view else "屋主 · 改為僅閱覽")
                         +button("revoke-"+device,"撤銷裝置")+"</section>")
        directory=getattr(sync,"directory",None)
        if directory:
            snap=directory.snapshot()
            if snap["cards"]:lines.append("<h3>住戶權限</h3><p>改為僅聊天會取消待辦任務並停用主動通知。無法中止已啟動的外部操作。</p>")
            for room,card in snap["cards"].items():
                locked=room in snap["chat_only"]
                lines.append("<section class='device'>"+escape(card["name"])+button(("allowwork-" if locked else "chatonly-")+room[7:],"僅聊天 · 允許接任務" if locked else "可接任務 · 改為僅聊天")+"</section>")
        if not paired:
            lines.append("<p>尚未配對</p>")
        return "".join(lines)

    class Ingress(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.client_address[0] != SUPERVISOR or self.path != "/" or (home and not is_owner(self)):
                return self.send_error(403)
            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get_all("Transfer-Encoding") or len(lengths)!=1 or
                    not re.fullmatch("[0-9]{1,4}",lengths[0]) or int(lengths[0])>4096 or
                    self.headers.get_content_type()!="application/x-www-form-urlencoded"):
                return self.send_error(400)
            fields = parse_qs(self.rfile.read(int(lengths[0])).decode("ascii","replace"))
            if fields.get("csrf") != [csrf] or len(fields.get("action",[]))!=1:
                return self.send_error(403)
            action = fields["action"][0]
            if int(lengths[0])>999 and action!="ha-create":
                return self.send_error(400)
            if cleanup and action in ("review","remove") and len(fields.get("selection",[]))==1:
                selection = fields["selection"][0]
                try:
                    token,label = cleanup.confirm(selection,remove=action=="remove")
                except Exception:
                    return self.send_error(400)
                detail = ("永久清除 HA 內部移轉副本及已安裝預覽的授權、訂閱、私聊、通知和工作日誌。"
                          "外部原始封存檔仍保留。" if selection.startswith("import-") else
                          "永久清除此測試房間的私聊時間軸。清除後房間仍保留，Mac v0.8.2 會在同步時更新。")
                caption = "確認清除這位住戶的紀錄"
                if action=="remove":
                    caption = "永久移除這位住戶與配對"
                    detail = ("刪除此來源的住戶、通道、OAuth 配對、訂閱和私聊紀錄，重啟後也不會恢復。"
                              "同名的其他來源、Mac 裝置配對、外部原始備份仍保留。")
                return self.render("", "<h3>"+escape(label)+"</h3><p>"+detail+"</p>"+
                    button("erase-"+token,caption,password=True)+' <a href="./">取消</a>')
            if cleanup and re.fullmatch("erase-[a-f0-9]{48}",action):
                try:
                    label = cleanup.execute(action[6:],fields.get("password",[""])[0])
                except PermissionError:
                    return self.render("", "<p>清除未授權，請等五秒再重新選擇並輸入清除專用密碼。</p>")
                except KeyError:
                    return self.render("", "<p>確認已失效，請重新選擇。</p>")
                except Exception:
                    return self.render("", "<p>清除未完成，請檢查副本及儲存空間後重試。</p>")
                return self.render("", "<p>"+escape(label)+"</p>")
            if not enabled:
                return self.send_error(403)
            name=fields.get("name",[""])[0]
            place=fields.get("place",[""])[0]
            if action.startswith("ha-"):
                if not home:
                    return self.send_error(403)
                try:
                    message = home.admin(fields)
                except Exception:
                    return self.render("", home_note="操作未完成，請重新整理並檢查確認文字、權杖格式與權限。")
                if action in ("ha-create","ha-forget","ha-reset"):
                    self.send_response(303)
                    self.send_header("Location","./#home")
                    self.send_header("Cache-Control","no-store")
                    self.end_headers()
                    return
                return self.render("", home_note=message)
            if action=="invite":
                try:code = devices.invite(name,place,fields.get("readonly")==["1"])
                except ValueError:return self.render("<p>名稱與備註各限 32 個可顯示字元。</p>")
                note = f"<p>三分鐘內限用一次，請勿分享。<br><code>{escape(code)}</code></p>"
            elif re.fullmatch("rename-[a-f0-9]{32}",action):
                try:updated=devices.describe(action[7:],name,place)
                except ValueError:return self.render("<p>名稱與備註各限 32 個可顯示字元。</p>")
                note="<p>裝置資料已更新。</p>" if updated else "<p>找不到這台裝置。</p>"
            elif re.fullmatch("(chatonly|allowwork)-[a-f0-9]{24}",action):
                try:sync.directory.restrict("direct:"+action.split("-")[1],action.startswith("chatonly-"))
                except ValueError:return self.send_error(400)
                note="<p>已更新住戶權限。</p>"
            elif re.fullmatch("(owner|view)-[a-f0-9]{32}",action):
                devices.readonly(action.split("-")[1],action.startswith("view-"))
                note="<p>已更新裝置權限。</p>"
            elif re.fullmatch("revoke-[a-f0-9]{32}",action):
                devices.revoke(action[7:])
                note = "<p>裝置已撤銷。</p>"
            else:
                return self.send_error(400)
            self.render(note)

        def do_GET(self):
            self.render("")

        def render(self, result, cleanup_result="", home_note=""):
            if self.client_address[0] != SUPERVISOR or (home and not is_owner(self)):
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
            active = [b for b in rpc.bindings.values() if not b.guard.stopped]
            auth = status(all(healthy(rpc.server_port, b.guard.auth_meta, 200)
                              for b in active)) if active else "無住戶"
            files = None
            note = "尚未指定加密副本"
            if vault and vault.approved:
                try:
                    from .vault import verify
                    files = vault.load_approved()
                    c = verify(files)
                    note = (f"已驗證 {c['residents']} 戶 · 有效授權 {c['grants']} · 有效訂閱 {c['subscriptions']}"
                            f"<br>時間軸 {c['messages']} 筆（含通知 {c['notices']} 筆） · 工作日誌 {c['journal']} 筆")
                except Exception:
                    note = "副本驗證失敗，未啟用正式服務"
            body = f"""<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ByMe Server</title>
<style>body{{font:17px system-ui;margin:3em auto;padding:0 1em;max-width:34em;
background:#f3f6f5;color:#143f41}}article{{background:white;padding:1.5em;border-radius:18px}}
.naming{{display:grid;gap:.65em;padding:.8em 0}}.naming input{{box-sizing:border-box;width:100%;font:inherit;padding:.55em;margin-top:.25em;border-radius:.45em;border:1px solid #aec8c6}}
.device{{border-top:1px solid #c3dad8;padding:1em 0;overflow-wrap:anywhere}}.device summary{{cursor:pointer;color:#156461}}.device>form button{{color:#9c3026;background:white;border:1px solid #e6c4bf;border-radius:.5em;margin-top:.8em}}
select{{max-width:100%;font:inherit;padding:.5em}}button{{font:inherit;padding:.6em;margin:.2em 0}}code{{overflow-wrap:anywhere;user-select:all}}p{{line-height:1.65;overflow-wrap:anywhere}}a{{color:#156461}}small{{color:#7e5028}}</style>
<article><small>HA 商店安裝 · 0.8.0-dev.52</small><h1>ByMe Server</h1>
<p>訊息服務　{chat}</p><p>本機測試 MCP 端點（{len(active)} 戶）　{auth}</p>
<h2>手機與 Mac 連線</h2>{controls(result)}
<div id="home"><strong>{escape(home_note)}</strong>{home_panel(self)}</div>
{cleanup_controls(files,cleanup_result)}
<h2>加密副本</h2><p>{note}</p><p>移轉副本不派送訊息。</p>
<p>版本更新　由 HA 應用程式商店管理</p><hr><p>{'已載入住戶副本至本機隔離路由；外部訊息派送及 Tunnel 尚未啟用。' if imported else '新住戶可在私聊中設定 MCP 訂閱。已訂閱的成員可收到新版私訊與群聊。智慧家庭另行授權。'}</p>
<a href="./">重新檢查服務狀態</a></article></html>""".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'; form-action 'self'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

    return ThreadingHTTPServer(address, Ingress)
