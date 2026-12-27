"""Shared HA device API and explicitly authorized private MCP routes."""
from pathlib import Path
import hmac
import re
import hashlib
import json
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from uuid import UUID
from .chat_content import validate, split, decode, named, install_replies
from .devices import Devices, device_type, pairing_ip, pairing_location
from . import mcp


def make_server(path, devices, rooms, *, tunnel_host="", tunnel_port=8100, directory=None):
    from .remote import allowed, test_host
    if tunnel_host:
        test_host({"mac_test_host":tunnel_host}, False)
        if not isinstance(devices, Devices):
            raise ValueError("device store required")
    persistent = isinstance(devices, Devices)
    if not persistent and (not devices or any(not t.isascii() or len(t) < 32 for t in devices)):
        raise ValueError("invalid test credentials")
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS removed_rooms(room TEXT PRIMARY KEY)")
        db.execute("""CREATE TABLE IF NOT EXISTS messages(
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT UNIQUE NOT NULL, room TEXT NOT NULL, body TEXT NOT NULL)""")

        install_replies(db)

    if directory is None and persistent and isinstance(rooms,dict):
        from .directory import Directory
        directory = Directory(path,rooms)

    from . import realtime
    import threading
    push=realtime.Push(devices,tunnel_host)
    slots=threading.BoundedSemaphore(24)

    from .members import Members
    from . import member_web,accounts
    members = Members(devices) if tunnel_host else None

    class Handler(mcp.Handler):
        def setup(self):
            self.request.settimeout(10)
            super().setup()

        def log_message(self, *args):
            pass

        def respond(self, code, value, prior=None, *, session=None, member=None):
            data = json.dumps(value).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            if member is not None:
                age = 2592000 if member else 0
                self.send_header("Set-Cookie",f"__Host-byme-member={member}; Path=/; Max-Age={age}; Secure; HttpOnly; SameSite=Strict")
            if session is not None:
                age=15552000 if session else 0
                self.send_header("Set-Cookie",f"__Host-byme-device={session}; Path=/; Max-Age={age}; Secure; HttpOnly; SameSite=Strict")
            if prior is not None:
                self.send_header("ByMe-Prior-Count", str(prior))
                self.send_header("ByMe-Room-Count", str(len(rooms)))
                if directory:
                    self.send_header("ByMe-Directory",hashlib.sha256(
                        json.dumps([directory.snapshot(),self.readonly],sort_keys=True).encode()).hexdigest()[:20])
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def handle_messages(self):
            if tunnel_host and directory and directory.links and self.path.partition("?")[0] in directory.links.routes:
                if (self.headers.get_all("Host")!=[tunnel_host] or
                    self.headers.get_all("X-Forwarded-Proto")!=["https"] or
                    self.headers.get_all("Transfer-Encoding")):
                    return self.respond(404,{})
                return directory.links.dispatch(self)
            if tunnel_host and not allowed(self, tunnel_host):
                return self.respond(404, {})
            if members and self.path == "/v1/account":
                if not getattr(directory,"home",None):return self.respond(404,{})
                return accounts.serve(self,members,tunnel_host)
            if members and self.path == "/mobile/members":
                if not getattr(directory, "home", None):
                    return self.respond(404,{})
                return member_web.serve(self,members,tunnel_host)
            if self.command=="GET" and self.path=="/mobile":
                self.send_response(308)
                self.send_header("Location","/mobile/")
                self.send_header("Content-Length","0")
                self.end_headers()
                return
            assets = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
                      "/style.css": ("style.css","text/css"), "/sw.js": ("sw.js","text/javascript"),
                      "/icon.svg": ("icon.svg", "image/svg+xml"),
                      "/icon-180.png": ("icon-180.png", "image/png"),
                      "/icon-192.png": ("icon-192.png", "image/png"),
                      "/icon-512.png": ("icon-512.png", "image/png"),
                      "/manifest.webmanifest": ("manifest.webmanifest","application/manifest+json")}
            asset = self.path.removeprefix("/mobile") if self.path.startswith("/mobile/") else self.path
            if self.command == "GET" and asset in assets:
                name, mime = assets[asset]
                data = (Path(__file__).parent / "web" / name).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", mime if mime == "image/png" else mime + "; charset=utf-8")
                connect_src="connect-src 'self' wss://"+tunnel_host+"; " if tunnel_host else ""
                self.send_header("Content-Security-Policy", "default-src 'self'; "+connect_src+"img-src 'self' data: blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
                self.send_header("Cache-Control","no-store")
                self.send_header("X-Content-Type-Options","nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if self.command == "POST" and len(self.headers.get_all("Content-Length", [])) != 1:
                return self.respond(400, {})
            browser = bool(tunnel_host and self.headers.get_all("X-ByMe-Session")==["browser"])
            if browser and self.command=="POST" and self.headers.get_all("Origin")!=["https://"+tunnel_host]:
                return self.respond(403,{})
            if tunnel_host and self.path=="/v1/events" and self.headers.get_all("Origin"):
                if self.headers.get_all("Origin")!=["https://"+tunnel_host]:return self.respond(403,{})
                browser=True
            auth=self.headers.get_all("Authorization",[])
            if self.headers.get("Transfer-Encoding") or len(auth)>1:
                return self.respond(400,{})
            if browser and not auth and self.path!="/v1/pair":
                cookies=re.findall(r"(?:^|;\s*)__Host-byme-device=([A-Za-z0-9_-]{43})(?=;|$)",
                                   "; ".join(self.headers.get_all("Cookie",[])))
                if len(cookies)!=1:return self.respond(401,{})
                token=cookies[0]
            else:
                if not auth:return self.respond(400,{})
                if not auth[0].isascii() or not auth[0].startswith("Bearer "):
                    return self.respond(401,{})
                token=auth[0][7:]
            kind=device_type(self.headers.get("User-Agent",""),browser)
            if self.command=="POST" and self.path=="/v1/agy" and directory and directory.links:
                from .agy import exchange
                size=int(self.headers["Content-Length"])
                if not 0<size<=65536 or browser or self.headers.get("Origin"):
                    return self.respond(400,{})
                try:
                    result=exchange(path,token,json.loads(self.rfile.read(size)),directory.links.member_presence)
                except PermissionError:
                    return self.respond(401,{})
                return self.respond(200,result)
            if persistent and self.command == "POST" and self.path == "/v1/pair":
                if tunnel_host:
                    size = int(self.headers["Content-Length"])
                    if size > 64 or json.loads(self.rfile.read(size)) != {}:
                        return self.respond(400, {})
                issued = devices.redeem(token,kind,pairing_ip(self.headers) if tunnel_host else None,
                                        pairing_location(self.headers) if tunnel_host else None)
                if browser and issued:
                    return self.respond(200,{"ok":True},session=issued["token"])
                return self.respond(200 if issued else 401, issued or {})
            valid = devices.valid(token,kind) if persistent else any(
                hmac.compare_digest(token, item) for item in devices)
            if not valid:
                return self.respond(401, {})
            readonly,pushed=devices.access(token) if persistent else (False,False)
            self.readonly=readonly
            if tunnel_host and self.path=="/v1/events":
                if browser and self.headers.get_all("Origin")!=["https://"+tunnel_host]:return self.respond(403,{})
                if not slots.acquire(False):return self.respond(503,{})
                try:return realtime.socket_stream(self,devices,token,path)
                finally:slots.release()
            if tunnel_host and self.path=="/v1/push":
                if not browser or self.headers.get_all("Origin")!=["https://"+tunnel_host]:return self.respond(403,{})
                payload=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if payload=={"key":True}:return self.respond(200,{"key":push.public()})
                if not isinstance(payload,dict) or "endpoint" not in payload:return self.respond(400,{})
                value=payload["endpoint"]
                if value is not None:realtime.endpoint(value)
                devices.push(token,value)
                return self.respond(200,{"ok":True})
            if readonly and self.command=="POST" and self.path=="/v1/messages":
                return self.respond(403,{"error":"此裝置僅供閱覽"})
            if browser and self.command=="POST" and self.path=="/v1/session":
                size=int(self.headers["Content-Length"])
                if size>64 or json.loads(self.rfile.read(size))!={} or not re.fullmatch(r"[A-Za-z0-9_-]{43}",token):
                    return self.respond(400,{})
                return self.respond(200,{"ok":True},session=token)
            if self.command == "GET" and self.path == "/v1/rooms":
                return self.respond(200, rooms if isinstance(rooms, dict) else {k:k for k in rooms})
            if self.command=="POST" and self.path=="/v1/logout" and persistent:
                devices.logout(token)
                return self.respond(200,{"ok":True},session="" if browser else None)
            if self.path == "/v1/directory" and directory:
                desktop=not browser and not readonly and directory.links
                if desktop:
                    from . import agy
                    owner=agy.digest("byme-desktop:"+token)
                if self.command == "GET":
                    snapshot=directory.snapshot(with_reviews=True) if not readonly else directory.snapshot()
                    if members:snapshot["account"]=accounts.identity(members,token)
                    if desktop:snapshot["agy_startup"]=agy.startup(path,owner)
                    snapshot.update(readonly=readonly,push_enabled=pushed)
                    if readonly:snapshot["pending"]=[]
                    if persistent:snapshot["this_device"]=devices.own_pairing(token)
                    return self.respond(200,snapshot)
                size=int(self.headers.get("Content-Length",0))
                if not 0<size<=8192:
                    return self.respond(413,{})
                body=json.loads(self.rfile.read(size))
                try:
                    if readonly and (not isinstance(body,dict) or body.get("op") not in ("tasks","activity")):
                        return self.respond(403,{"error":"此裝置僅供閱覽"})
                    if isinstance(body,dict) and body.get("op") in ("agy_bind","agy_resume"):
                        if not desktop:return self.respond(403,{})
                        with directory.lock, closing(sqlite3.connect(path)) as db,db:
                            result=agy.manage(db,body.get("room"),body["op"],owner=owner,provider=body.get("provider","agy"))
                    else:
                        actor=accounts.identity(members,token) if members and isinstance(body,dict) and body.get("op") in ("chair_config","task_approve","task_cancel") else None
                        result=directory.change(body,owner=owner if desktop else None,reviewer=(actor or {}).get("name") or "屋主")
                except ValueError as exc:
                    return self.respond(400,{"error":str(exc) or "請檢查輸入內容。"})
                return self.respond(200,result)
            url = urlsplit(self.path)
            if url.path != "/v1/messages":
                return self.respond(404, {})
            with closing(sqlite3.connect(path)) as db, db:
                db.row_factory = sqlite3.Row
                if self.command == "GET":
                    prefix, _, cursor = url.query.partition("=")
                    if prefix != "after" or not cursor.isdecimal() or int(cursor) >= 2**63:
                        return self.respond(400, {})
                    db.execute("BEGIN")
                    visible = "room NOT IN (SELECT room FROM removed_rooms)"
                    prior = db.execute("SELECT count(*) FROM messages WHERE seq<=? AND "+visible,(int(cursor),)).fetchone()[0]
                    rows = db.execute("SELECT m.*,r.parent AS reply_seq FROM messages m LEFT JOIN chat_replies r USING(seq) WHERE seq>? AND "+visible+" ORDER BY seq LIMIT 100",
                                      (int(cursor),))
                    result = [dict(r) for r in rows]
                    for item in result:
                        if item["reply_seq"] is None:item.pop("reply_seq")
                    if directory and directory.links:
                        for item in result:
                            if item["id"].startswith("reply:group:"):
                                author=db.execute("SELECT speaker FROM group_posts WHERE seq=?",(item["seq"],)).fetchone()
                                if author and author[0]:item["speaker"]=author[0]
                    if directory and self.headers.get("X-ByMe-Client") in ("mobile","desktop"):
                        for item in result:
                            stamp=db.execute("SELECT at FROM message_times WHERE seq=?",(item["seq"],)).fetchone()
                            item["at"]=stamp[0] if stamp else None
                    db.commit()
                    return self.respond(200, result, prior)
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 640000:
                    return self.respond(413, {})
                msg = json.loads(self.rfile.read(size).decode())
                parent=msg.pop("reply_seq",None) if isinstance(msg,dict) else None
                if parent is not None and (type(parent) is not int or not 0<parent<2**63):
                    return self.respond(400,{})
                if not isinstance(msg, dict) or set(msg) != {"id", "room", "body"}:
                    return self.respond(400, {})
                mid, room, body = msg["id"], msg["room"], msg["body"]
                if not all(isinstance(v, str) for v in msg.values()) or not body.strip():
                    return self.respond(400, {})
                validate(body)
                data=split(body)[1]
                if data and not named(data):
                    import io
                    from PIL import Image
                    try:
                        with Image.open(io.BytesIO(decode(data)),formats=("JPEG",)) as photo:
                            if max(photo.size)>1600:raise ValueError()
                            photo.load()
                    except (OSError,SyntaxError,Image.DecompressionBombError) as exc:
                        raise ValueError("invalid image") from exc
                if room not in rooms or str(UUID(mid)) != mid:
                    return self.respond(400, {})
                group=(room.startswith("group:") and directory and directory.links
                       and self.headers.get("X-ByMe-Group")=="turns")
                if group:
                    eligible={k for k,state in directory.links.presence().items() if state=="online"}
                private=directory and directory.links and room.startswith("direct:")
                connected=private and directory.links.presence().get(room)=="online"
                db.execute("BEGIN IMMEDIATE")
                if private and db.execute("SELECT 1 FROM cards WHERE room=?",(room,)).fetchone():
                    from .agy import online
                    cli=db.execute("SELECT * FROM agy WHERE room=?",(room,)).fetchone()
                    if cli is not None:
                        import time as clock
                        connected=online(cli,clock.time())
                    if not connected and not db.execute("SELECT 1 FROM messages WHERE id=?",(mid,)).fetchone():
                        return self.respond(409,{"error":"住戶未連線，無法傳送私訊"})
                if db.execute("SELECT 1 FROM removed_rooms WHERE room=?",(room,)).fetchone():
                    return self.respond(400,{})
                if parent is not None and not db.execute("SELECT 1 FROM messages WHERE room=? AND seq=?",(room,parent)).fetchone():
                    return self.respond(409,{"error":"找不到本聊天室的原訊息"})
                inserted=db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?) ON CONFLICT(id) DO NOTHING",
                           (mid, room, body))
                row = dict(db.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone())
                if any(row[k] != v for k, v in msg.items()):
                    return self.respond(409, {})
                if inserted.rowcount and parent is not None:
                    db.execute("INSERT INTO chat_replies VALUES(?,?)",(row["seq"],parent))
                previous=db.execute("SELECT parent FROM chat_replies WHERE seq=?",(row["seq"],)).fetchone()
                if parent!=(previous[0] if previous else None):return self.respond(409,{})
                if parent is not None:row["reply_seq"]=parent
                if group and inserted.rowcount:
                    from .group_turns import enqueue
                    enqueue(db,room,row["seq"],eligible)
                db.commit()
                self.respond(200, row)

        def do_GET(self):
            try:
                self.handle_messages()
            except (ValueError, RecursionError):
                self.respond(400, {})

        do_POST = do_GET

    listener = ThreadingHTTPServer(("0.0.0.0", tunnel_port) if tunnel_host else ("127.0.0.1", 0), Handler)
    listener.finished=threading.Event()
    listener.push=push
    close_server=listener.server_close
    def finish():
        listener.finished.set()
        close_server()
    listener.server_close=finish
    listener.directory = directory
    return listener
