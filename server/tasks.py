"""Private owner assignments. Only HA creates task events or authorizes resumption."""
import secrets
import sqlite3
import time
import unicodedata
from contextlib import closing

LABELS={"queued":"待接手","working":"進行中","waiting":"等待授權","done":"已完成","failed":"未完成","cancelled":"已取消"}
FINAL={"done","failed","cancelled"}

def install(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS dispatch(id TEXT PRIMARY KEY,state TEXT);
        CREATE TABLE IF NOT EXISTS assignments(
            id TEXT PRIMARY KEY,room TEXT NOT NULL,title TEXT NOT NULL,event TEXT UNIQUE,
            state TEXT NOT NULL,note TEXT NOT NULL,updated REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS task_room ON assignments(room,updated);
        CREATE TRIGGER IF NOT EXISTS remove_task AFTER DELETE ON messages
            WHEN old.id LIKE 'task:%' BEGIN
            DELETE FROM assignments WHERE event=substr(old.id,6);
        END;
    """)

def line(value,limit):
    if not isinstance(value,str) or not value.strip() or len(value)>limit or any((unicodedata.category(c) in ("Cc","Cs") or c in "\u202e\u202d") and c!='\n'  for c in value):
        raise ValueError("請檢查任務文字與長度。")
    return value.strip()

def notice(db,room,title,state,note):
    db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",
        ("reply:task:"+secrets.token_hex(16),room,"任務 · "+LABELS[state]+"｜"+title+"\n"+note))

def owner(db,body):
    room,op=body["room"],body["op"]
    db.row_factory=sqlite3.Row
    if op=="tasks":
        rows=db.execute("""SELECT * FROM assignments WHERE room=?
            ORDER BY state IN ('done','failed','cancelled'),updated DESC LIMIT 100""",(room,))
        return {"tasks":[dict(r,label=LABELS[r["state"]]) for r in rows]}
    event=secrets.token_hex(16)
    if op=="task_create":
        title=line(body.get("title"),500)
        tid=line(body.get("id"),64)
        existing=db.execute("SELECT room,title FROM assignments WHERE id=?",(tid,)).fetchone()
        if existing:
            if tuple(existing)!=(room,title):raise ValueError("任務代號重複")
            return {"ok":True}
        if db.execute("SELECT count(*) FROM assignments WHERE room=? AND state NOT IN ('done','failed','cancelled')",(room,)).fetchone()[0]>=50:
            raise ValueError("此住戶已有 50 項進行中的任務。")
        db.execute("INSERT INTO assignments VALUES(?,?,?,?,?,?,?)",(tid,room,title,event,"queued","等待住戶回報",time.time()))
        text="交辦任務｜"+title
    else:
        if not isinstance(body.get("id"),str) or not isinstance(body.get("event"),str):
            raise ValueError("缺少任務代號。")
        row=db.execute("SELECT * FROM assignments WHERE room=? AND id=? AND event=?",(room,body.get("id"),body.get("event"))).fetchone()
        if not row or row["state"] in FINAL:raise ValueError("任務已變動，請重新整理。")
        title=row["title"]
        if op=="task_cancel":
            db.execute("UPDATE assignments SET state='cancelled',updated=? WHERE id=?",(time.time(),row["id"]))
            notice(db,room,title,"cancelled","屋主已取消。外部操作可能仍在執行。"+body.get("feedback",""))
            if db.execute("SELECT 1 FROM dispatch WHERE id=?",("task:"+row["event"],)).fetchone():
                db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",(secrets.token_hex(16),room,
                    "屋主取消任務 "+row["event"]+"，請停止後續工作並回報已執行項目。"+body.get("feedback","")))
            return {"ok":True}
        if row["state"]!="waiting":raise ValueError("這項任務沒有等待授權。")
        text="任務｜"+title+"\n屋主同意以下單一請求，仍須遵守平台權限及確認流程。\n"+row["note"]
        db.execute("UPDATE assignments SET state='queued',event=?,updated=? WHERE id=?",(event,time.time(),row["id"]))
    db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",("task:"+event,room,text))
    return {"ok":True}

def report(path,room,event,state,note):
    with closing(sqlite3.connect(path)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT title,state,note FROM assignments WHERE room=? AND event=?",(room,event)).fetchone()
        if not row:return None
        if state=="check":return LABELS[row[1]] if row[1] in ("queued","working") else None
        if state not in ("working","waiting","done","failed"):return None
        note=line(note,500 if state=="waiting" else 2000)
        if row[1:]==(state,note):return LABELS[state]
        if row[1] in FINAL or row[1]=="waiting":return None
        db.execute("UPDATE assignments SET state=?,note=?,updated=? WHERE event=?",(state,note,time.time(),event))
        notice(db,room,row[0],state,note)
        if state=="waiting" and db.execute("SELECT 1 FROM sqlite_master WHERE name='review_origins'").fetchone():
            db.execute("INSERT OR REPLACE INTO review_origins VALUES(?,last_insert_rowid())",(event,))
        return LABELS[state]
