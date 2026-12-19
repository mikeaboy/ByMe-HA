"""Authenticated change signals only. Message bodies stay on the device API."""
import base64
from contextlib import closing
import http.client
from pathlib import Path
import re
import select
import sqlite3
import threading
import time
from urllib.parse import urlsplit

def socket_stream(handler,devices,token,store):
    from websockets.server import ServerProtocol
    from websockets.frames import Opcode
    from websockets.protocol import OPEN
    if handler.headers.get("Content-Length") or handler.request_version!="HTTP/1.1":
        return handler.respond(400,{})
    ws=ServerProtocol(max_size=128,extensions=[])
    ws.receive_data(handler.raw_requestline+handler.headers.as_bytes().replace(b"\n",b"\r\n"))
    events=ws.events_received()
    if not events:return handler.respond(400,{})
    response=ws.accept(events[0])
    if response.status_code!=101:return handler.respond(400,{})
    ws.send_response(response)
    handler.close_connection=True
    sock=handler.connection
    def flush():
        for data in ws.data_to_send():
            if data:sock.sendall(data)
    try:
        flush()
        with closing(sqlite3.connect(store)) as db:
            version=None
            ping=0
            seen=time.monotonic()
            while ws.state==OPEN and not handler.server.finished.is_set():
                now=time.monotonic()
                current=db.execute("PRAGMA data_version").fetchone()[0]
                if current!=version or now>=ping:
                    if not devices.valid(token) or now-seen>55:
                        ws.send_close(1008);flush();return
                    if current!=version:
                        ws.send_text(b"change")
                        version=current
                    if now>=ping:
                        ws.send_ping(b"byme")
                        ping=now+20
                    flush()
                if select.select([sock],[],[],.5)[0]:
                    data=sock.recv(1024)
                    if not data:return
                    ws.receive_data(data)
                    for frame in ws.events_received():
                        if frame.opcode==Opcode.PONG:seen=now
                        elif frame.opcode!=Opcode.CLOSE and ws.state==OPEN:ws.send_close(1003)
                    flush()
    except (OSError,sqlite3.Error):return

def endpoint(value):
    if not isinstance(value,str) or not 20<len(value)<2048 or not re.fullmatch(
            r"https://(?:fcm\.googleapis\.com|updates\.push\.services\.mozilla\.com|web\.push\.apple\.com)/[A-Za-z0-9._~%:/?=&+-]+",value):
        raise ValueError("這個瀏覽器的推播服務尚未支援。")
    return value

class Push:
    def __init__(self,devices,host):
        self.devices=devices
        self.host=host
        self.lock=threading.Lock()
        self.key=None

    def public(self):
        from cryptography.hazmat.primitives import serialization as ser
        from cryptography.hazmat.primitives.asymmetric import ec
        with self.lock:
            if self.key is None:
                with self.devices.transaction() as db:
                    db.execute("BEGIN IMMEDIATE")
                    row=db.execute("SELECT pem FROM push_identity LIMIT 1").fetchone()
                    if row:key=ser.load_pem_private_key(row[0],None)
                    else:
                        key=ec.generate_private_key(ec.SECP256R1())
                        db.execute("INSERT INTO push_identity VALUES(?)",(key.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.NoEncryption()),))
                self.key=key
        data=self.key.public_key().public_bytes(ser.Encoding.X962,ser.PublicFormat.UncompressedPoint)
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    def send(self,url):
        import jwt
        dest=urlsplit(endpoint(url))
        key=self.public()
        claims={"aud":"https://"+dest.hostname,"exp":int(time.time())+3600,"sub":"https://"+self.host+"/mobile/"}
        auth=jwt.encode(claims,self.key,algorithm="ES256")
        with closing(http.client.HTTPSConnection(dest.hostname,timeout=5)) as conn:
            conn.request("POST",dest.path+("?"+dest.query if dest.query else ""),body=b"",
                         headers={"TTL":"120","Topic":"byme","Authorization":f"vapid t={auth}, k={key}"})
            return conn.getresponse().status

    def dispatch(self):
        with self.devices.transaction() as db:
            rows=db.execute("SELECT DISTINCT push_url FROM devices WHERE push_url IS NOT NULL").fetchall()
        for url, in rows:
            try:
                status=self.send(url)
                if status in (404,410):
                    with self.devices.transaction() as db:
                        db.execute("UPDATE devices SET push_url=NULL WHERE push_url=?",(url,))
            except Exception:
                import logging
                logging.warning("ByMe push delivery unavailable")

    def watch(self,store,stop):
        with closing(sqlite3.connect(store)) as db:
            last=db.execute("SELECT coalesce(max(seq),0) FROM messages").fetchone()[0]
            while not stop.wait(2):
                try:
                    rows=db.execute("SELECT seq,id FROM messages WHERE seq>? ORDER BY seq LIMIT 500",(last,)).fetchall()
                    if rows:last=rows[-1][0]
                    if any(mid.startswith("reply:") and not mid.startswith("reply:membership:") for _,mid in rows):
                        self.dispatch()
                except sqlite3.Error:continue
