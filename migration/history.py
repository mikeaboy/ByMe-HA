"""Prepare a replay-safe device timeline from an authenticated Mac snapshot."""
import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from urllib.parse import urlsplit

from server.residents import Resident


def open_db(data):
    db = sqlite3.connect(":memory:")
    db.deserialize(data)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")
    return db


def prepare(files, target):
    """Use a new offline database. A failed check must never reach the relay."""
    endpoints = [p for p in files if p.endswith("/endpoint.json")]
    residents, hosts, rows = {}, set(), {}
    stats = dict(residents=0, grants=0, subscriptions=0, journal=0, notices=0,
                 sent=0, received=0, excluded_group_jobs=0)

    def add(room, mid, kind, at, body):
        if not body or kind not in ("out","in","notice"):
            raise ValueError("invalid timeline row")
        prefix = "legacy:" if kind=="out" else "reply:"
        ident = prefix + room + ":" + mid
        if ident in rows and rows[ident][2:] != (room, body):
            raise ValueError("conflicting history")
        rows.setdefault(ident, (at, ident, room, body))

    for path in endpoints:
        key = path.split("/")[0]
        if path != key + "/endpoint.json":
            raise ValueError("invalid endpoint")
        cfg = json.loads(files[path])
        profile = json.loads(files.get(key+"/profile.json",b'{}'))
        if key != "nakul" and profile.get("id") != key:
            raise ValueError("profile mismatch")
        resident = Resident(key,profile.get("name","Nakul"),cfg["route"])
        residents[key] = resident
        host = cfg["host"]
        if not re.fullmatch(r"[A-Za-z0-9.-]+",host) or urlsplit("https://"+host).hostname != host.lower():
            raise ValueError("invalid host")
        hosts.add(host)
        room = resident.room
        grant = json.loads(files[key+"/grant.json"])
        now = time.time()
        stats["grants"] += int(grant.get("end",0)>now and bool(grant.get("r")))
        with closing(open_db(files[key+"/history.sqlite"])) as db:
            stats["subscriptions"] += int(db.execute("SELECT count(*) FROM renewals WHERE expires>?",(now,)).fetchone()[0]==1)
            stats["journal"] += db.execute("SELECT count(*) FROM work_journal").fetchone()[0]
            for row in db.execute("SELECT id,kind,at,body FROM direct"):
                add(room,*row)
            for mid,at,body in db.execute("SELECT id,at,body FROM notices"):
                add(room,mid,"notice",at,body)
                stats["notices"] += 1
        for name,data in files.items():
            if not name.startswith(key+"/legacy/") or not name.endswith("/session.db"):
                continue
            with closing(open_db(data)) as db:
                stats["excluded_group_jobs"] += db.execute("SELECT count(*) FROM kinds WHERE kind='group'").fetchone()[0]
                for mid,op,at,question,answer in db.execute("""
                    SELECT msg.id,trace.op,trace.at,msg.code,msg.answer FROM trace
                    JOIN msg ON msg.id=trace.ref JOIN kinds ON kinds.id=msg.id
                    WHERE kinds.kind='chat' AND trace.op IN ('created_chat','replied')
                    ORDER BY trace.rowid"""):
                    outgoing = op == "created_chat"
                    add(room,mid,"out" if outgoing else "in",
                        datetime.fromisoformat(at).timestamp(),question if outgoing else answer)
    stats["residents"] = len(residents)
    if not residents or len(hosts)!=1 or len({r.route for r in residents.values()})!=len(residents):
        raise ValueError("invalid resident registry")
    stats["sent"] = sum(mid.startswith("legacy:") for mid in rows)
    stats["received"] = len(rows)-stats["sent"]-stats["notices"]
    with target:
        target.execute("BEGIN IMMEDIATE")
        target.execute("""CREATE TABLE messages(seq INTEGER PRIMARY KEY AUTOINCREMENT,
                       id TEXT UNIQUE NOT NULL, room TEXT NOT NULL, body TEXT NOT NULL)""")
        target.execute("CREATE TABLE dispatch(id TEXT PRIMARY KEY, state TEXT)")
        for at, mid, room, body in sorted(rows.values()):
            target.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",(mid,room,body))
            target.execute("INSERT INTO dispatch VALUES(?, 'historical')",(mid,))
    return stats
