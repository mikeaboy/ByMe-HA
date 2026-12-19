"""Owner-requested diagnostics. Do not expose transcripts, callback URLs or credentials."""
from contextlib import closing
from datetime import datetime
import hashlib
import http.client
import sqlite3
import time

from . import activity, mcp

TEST = "ByMe 雙向通訊測試。請只回覆「收到」，不要執行其他工作。"
CAPS = ("讀取訊息","私聊回覆","背景喚醒","群聊回覆","主動通知","傳送圖片","傳送檔案","完成任務")


def token(mid):
    return hashlib.sha256(mid.encode()).hexdigest()


def candidate(db):
    # Never skip a newer private message to remind about an older one.
    row = db.execute("""SELECT m.id,t.at,m.answer IS NULL FROM msg m
        JOIN trace t ON t.ref=m.id AND t.op='created_chat'
        ORDER BY t.rowid DESC LIMIT 1""").fetchone()
    if not row or not row[2]:
        return None
    age = time.time() - datetime.fromisoformat(row[1].replace("Z","+00:00")).timestamp()
    if not 15 <= age < 300:
        return None
    if db.execute("SELECT 1 FROM trace WHERE op IN ('verified','unsubscribed') AND at>=?", (row[1],)).fetchone():
        return None
    ops = {r[0] for r in db.execute("SELECT op FROM trace WHERE ref=?", (row[0],))}
    if ops.intersection(("read","replied","manual_reminder")) or not any(o.startswith("webhook_") for o in ops):
        return None
    return row[:2]


def remind(directory, room, expected):
    with directory.lock:
        link = directory.links.links.get(room) if directory.links and isinstance(room,str) else None
        if not link or room not in directory.rooms or not isinstance(expected,str):
            raise ValueError("請重新開啟住戶管理。")
    # Never hold the directory lock across network I/O.
    with link.guard.deliveries.sending():
        if link.guard.stopped or not directory.links.active(link):
            raise ValueError("請先確認授權及訂閱。")
        with closing(sqlite3.connect(link.path)) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                item = candidate(db)
                if not item or token(item[0]) != expected:
                    raise ValueError("訊息已變更、已讀、過期或已提醒，請重新整理。")
                mid, stamp = item
                subs = db.execute("SELECT url,sid,key FROM subs WHERE expires>?",(time.time(),)).fetchall()
                if len(subs)!=1:
                    raise ValueError("請檢查訂閱。")
                url,sid,key = subs[0]
                mcp.destination(url)
                event = dict(eventId=mid,name=mcp.EVENT,timestamp=stamp,
                             data=dict(room="private",id=mid),cursor=None)
                args = mcp.event_signature(db,key,sid,mid,event)
                db.execute("INSERT INTO trace VALUES(?,?,?)",(mcp.iso(time.time()),"manual_reminder",mid))
            try:
                status,_ = link.transport(url,*args)
            except (OSError,http.client.HTTPException,ValueError):
                status = 0
            with db:
                db.execute("INSERT INTO trace VALUES(?,?,?)",(mcp.iso(time.time()),"reminder_"+str(status),mid))
            return {"notice":"提醒已送達接收端，請稍後重新整理。" if 200<=status<300 else "提醒未確認送達，請檢查訂閱。"}


def test_state(db, room, src):
    row = db.execute("""SELECT m.id,t.at,d.state FROM messages m JOIN message_times t USING(seq)
        LEFT JOIN dispatch d ON d.id=m.id WHERE m.room=? AND m.id LIKE 'test:%'
        ORDER BY m.seq DESC LIMIT 1""",(room,)).fetchone()
    if not row:
        return "尚未測試", None
    mid, at, state = row
    ops = {r[0] for r in src.execute("SELECT op FROM trace WHERE ref=?",(mid[5:],))}
    if {"read","replied"} <= ops:
        return "雙向通訊成功", at
    if time.time()-at >= 300:
        return "測試逾時，請檢查訂閱及工具權限", at
    if "read" in ops:
        return "已讀取，等待回覆", at
    if any(o.startswith(("webhook_2","reminder_2")) for o in ops):
        return "已派送，等待讀取", at
    if state and state not in ("pending","事件已送達"):
        return "未確認送達，請檢查訂閱", at
    return "等待派送", at


def declarations(src, result, change):
    # Owner declarations are separate from observed successes and reset with the link.
    if change:
        cap, status = change.get("capability"), change.get("status")
        witnessed = cap=="背景喚醒" and status=="已驗證（屋主實測）" and (
            result["can_witness"] and result["tested"]==change.get("tested"))
        if cap not in CAPS or (status not in ("未知","支援但未驗證","確認不支援") and not witnessed):
            raise ValueError("請重新整理。背景喚醒需要先完成雙向測試，再由屋主確認。")
        with src:
            src.execute("""CREATE TABLE IF NOT EXISTS capability_notes(
                capability TEXT PRIMARY KEY, status TEXT NOT NULL)""")
            src.execute("INSERT OR REPLACE INTO capability_notes VALUES(?,?)",(cap,status))
    if src.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='capability_notes'").fetchone():
        for cap,status in src.execute("SELECT capability,status FROM capability_notes"):
            if cap in CAPS and result["capabilities"][cap]=="未知":
                result["capabilities"][cap]=status


def inspect(directory, db, room, start=False, change=None):
    if not isinstance(room,str) or room not in directory.rooms or not db.execute(
            "SELECT 1 FROM cards WHERE room=?",(room,)).fetchone():
        raise ValueError("請選擇已建立名片的住戶。")
    links = directory.links
    link = links.links.get(room) if links else None
    states = {key:"未知" for key in CAPS}
    result = dict(connection="等待設定" if links else "HA 訂閱入口未啟用",work="尚未連線",
                  capabilities=states,online=False,test="尚未測試",hint="開啟設定訂閱，完成 OAuth 授權。")
    restricted=db.execute("SELECT 1 FROM chat_only WHERE room=?",(room,)).fetchone()
    result["policy"]="僅聊天" if restricted else "聊天與任務"
    if not link:
        if start or change:raise ValueError(result["hint"])
        return result
    result["can_note"]=True
    online = links.active(link) and links.floor(room) is not None
    authorized = link.guard.grant.get("end",0)>time.time()
    if not online:
        result.update(connection=("訂閱失效" if links.floor(room) is not None else "等待訂閱") if authorized
                      else ("授權失效" if links.floor(room) is not None else "等待授權"),
                      hint="請重新確認事件訂閱。" if authorized else "請從設定訂閱完成授權。")
    else:
        result.update(connection="已連線",online=True,work=activity.current(link,time.time())["label"],
                      hint="訂閱有效。測試成功僅代表該次通訊完成，無法判定是否背景喚醒。")
        task=db.execute("SELECT state FROM assignments WHERE room=? AND state IN ('waiting','working') ORDER BY updated DESC LIMIT 1",(room,)).fetchone()
        if task:result["work"]="等待授權" if task[0]=="waiting" else "工作中"
    with closing(sqlite3.connect(link.path)) as src:
        if start:
            if not online:raise ValueError(result["hint"])
            db.execute("BEGIN IMMEDIATE")
            state,at=test_state(db,room,src)
            if at and time.time()-at < (30 if state=="雙向通訊成功" else 300):
                raise ValueError("已有近期測試，請重新整理查看結果。")
            db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",("test:"+mcp.uid(),room,TEST))
            db.commit()
        result["test"],result["tested"]=test_state(db,room,src)
        result["can_witness"]=False
        if result["test"]=="雙向通訊成功":
            mid=db.execute("SELECT id FROM messages WHERE room=? AND id LIKE 'test:%' ORDER BY seq DESC LIMIT 1",(room,)).fetchone()[0]
            result["can_witness"]=not src.execute("SELECT 1 FROM trace WHERE ref=? AND op='manual_reminder'",(mid[5:],)).fetchone()
        declarations(src,result,change)
        item=candidate(src)
        if online and item:
            result.update(reminder=token(item[0]),sent=item[1])
        for op,kind,stamp in src.execute("""SELECT t.op,k.kind,max(t.at) FROM trace t
                LEFT JOIN kinds k ON t.ref=k.id WHERE t.op IN ('read','replied','notice','image_sent','file_sent')
                GROUP BY t.op,k.kind"""):
            label={"read":"讀取訊息","notice":"主動通知","image_sent":"傳送圖片","file_sent":"傳送檔案"}.get(op)
            if op=="replied":
                label={"chat":"私聊回覆","group":"群聊回覆"}.get(kind)
            if label:states[label]="已驗證"
            if op in ("read","replied") and stamp>result.get(op,""):
                result[op]=stamp
        last=src.execute("""SELECT op,at FROM trace WHERE op IN ('verification_failed','reply_invalid',
            'reply_rejected','group_no_reply','group_unread','group_failed','reply_storage')
            OR (op LIKE 'webhook_%' AND op NOT LIKE 'webhook_2%') OR
            (op LIKE 'reminder_%' AND op NOT LIKE 'reminder_2%') ORDER BY rowid DESC LIMIT 1""").fetchone()
        if last:
            advice={"verification_failed":"請確認訂閱指令和 OAuth 授權",
                    "reply_invalid":"請檢查回覆格式及附件",
                    "reply_rejected":"請核對事件 ID 與是否已回覆",
                    "reply_storage":"請檢查 HA 儲存空間",
                    "group_no_reply":"請確認群規及工具執行權限",
                    "group_unread":"請檢查智慧體的事件接收能力"}
            result.update(error=activity.EVENTS.get(last[0],"派送未確認")+" · "+
                          advice.get(last[0],"請檢查連線與訂閱"),failed=last[1])
    if db.execute("SELECT 1 FROM assignments WHERE room=? AND state='done'",(room,)).fetchone():
        states["完成任務"]="已驗證"
    return result
