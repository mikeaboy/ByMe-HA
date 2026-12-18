"""Owner-only activity history. Never expose credentials, raw traces or message bodies."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import re
import sqlite3
import time

PHASES={"started":"開始工作","progress":"處理中","finished":"已完成"}
EVENTS={"verified":"訂閱成功","renewed":"訂閱續期","unsubscribed":"取消訂閱",
        "verification_failed":"訂閱驗證失敗","created_chat":"準備派送私訊","created_group":"輪到群聊發言","group_timeout":"群聊回覆逾時","group_failed":"群聊派送失敗","read":"已讀取",
        "replied":"已回覆","notice":"發出通知"}


def read(path,sql,params=()):
    if not path.is_file():return []
    with closing(sqlite3.connect(path.absolute().as_uri()+"?mode=ro",uri=True)) as db:
        try:return db.execute(sql,params).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):return []
            raise


def entries(link):
    n=600
    items=[(at,PHASES[phase],text) for at,phase,text in read(link.archive,
        "SELECT at,phase,summary FROM work_journal ORDER BY at DESC LIMIT ?",(n,)) if phase in PHASES]
    args=tuple(EVENTS)
    sql="SELECT at,op FROM trace WHERE op IN ("+",".join("?"*len(args))+") ORDER BY rowid DESC LIMIT ?"
    for stamp,op in read(link.path,sql,(*args,n)):
        items.append((datetime.fromisoformat(stamp.replace("Z","+00:00")).timestamp(),EVENTS[op],""))
    return sorted(items,reverse=True)


def archive(db,room,link):
    data=entries(link)+[(time.time(),"撤銷授權","")]
    db.executemany("INSERT INTO resident_events VALUES(?,?,?,?)",[(room,*item) for item in data])
    db.execute("DELETE FROM resident_events WHERE room=? AND rowid NOT IN (SELECT rowid FROM resident_events WHERE room=? ORDER BY at DESC LIMIT 1200)",(room,room))


def history(directory,room):
    if not isinstance(room,str) or room not in directory.rooms or not room.startswith("direct:"):
        raise ValueError("請選擇仍在通訊錄中的住戶。")
    items=read(Path(directory.path),"SELECT at,phase,summary FROM resident_events WHERE room=?",(room,))
    link=directory.links.links.get(room) if directory.links else None
    if link:items.extend(entries(link))
    elif not read(Path(directory.path),"SELECT 1 FROM cards WHERE room=?",(room,)):
        key=room[7:]
        if re.fullmatch("nakul|[a-f0-9]{24}",key):
            path=Path(directory.path).parent/key/"history.sqlite"
            items.extend((at,PHASES[p],s) for at,p,s in read(path,
                "SELECT at,phase,summary FROM work_journal ORDER BY at DESC LIMIT 600") if p in PHASES)
    return {"events":[dict(at=at,phase=p,summary=s) for at,p,s in sorted(items,reverse=True)[:1200]]}
