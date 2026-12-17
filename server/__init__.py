"""Local protocol prototype. Bind only to loopback."""
import hmac
import json
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from uuid import UUID


def make_server(path, devices, rooms):
    if not devices or any(not t.isascii() or len(t) < 32 for t in devices):
        raise ValueError("invalid test credentials")
    with closing(sqlite3.connect(path)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS messages(
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT UNIQUE NOT NULL, room TEXT NOT NULL, body TEXT NOT NULL)""")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, code, value):
            data = json.dumps(value).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def handle_messages(self):
            header = self.headers.get("Authorization", "")
            if not header.isascii() or not any(
                hmac.compare_digest(header, "Bearer " + token) for token in devices
            ):
                return self.respond(401, {})
            url = urlsplit(self.path)
            if url.path != "/v1/messages":
                return self.respond(404, {})
            with closing(sqlite3.connect(path)) as db, db:
                db.row_factory = sqlite3.Row
                if self.command == "GET":
                    prefix, _, cursor = url.query.partition("=")
                    if prefix != "after" or not cursor.isdecimal() or int(cursor) >= 2**63:
                        return self.respond(400, {})
                    rows = db.execute("SELECT * FROM messages WHERE seq>? ORDER BY seq LIMIT 100",
                                      (int(cursor),))
                    return self.respond(200, [dict(r) for r in rows])
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 65536:
                    return self.respond(413, {})
                msg = json.loads(self.rfile.read(size).decode())
                if not isinstance(msg, dict) or set(msg) != {"id", "room", "body"}:
                    return self.respond(400, {})
                mid, room, body = msg["id"], msg["room"], msg["body"]
                if not all(isinstance(v, str) for v in msg.values()) or not body.strip():
                    return self.respond(400, {})
                if room not in rooms or str(UUID(mid)) != mid:
                    return self.respond(400, {})
                db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?) ON CONFLICT(id) DO NOTHING",
                           (mid, room, body))
                row = dict(db.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone())
                if any(row[k] != v for k, v in msg.items()):
                    return self.respond(409, {})
                db.commit()
                self.respond(200, row)

        def do_GET(self):
            try:
                self.handle_messages()
            except (ValueError, RecursionError):
                self.respond(400, {})

        do_POST = do_GET

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)
