"""Owner-only activity history. Never expose credentials, raw traces or message bodies."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import re
import sqlite3
import time

GROUP_TIMEOUT_SECONDS = 5 * 60

PHASES={"started":"開始工作","progress":"處理中","finished":"已完成"}
EVENTS={"group_retry":"群聊逾時，單獨重試一次","verified":"訂閱成功","renewed":"訂閱續期","unsubscribed":"取消訂閱",
        "verification_failed":"訂閱驗證失敗","created_chat":"準備派送私訊","created_group":"群聊通知","group_timeout":"群聊回覆逾時","group_unread":"群聊未讀取（逾時）","group_no_reply":"群聊已讀未回覆（逾時）","group_failed":"群聊派送失敗","read":"已讀取",
        "reply_attempt":"收到回覆請求","reply_invalid":"回覆格式錯誤","reply_storage":"回覆寫入失敗",
        "reply_closed":"回覆已失效（新訊息或已達上限）","reply_rejected":"回覆遭拒，請核對事件 ID 或重複回覆","late_reply":"回覆晚於群聊期限","group_pass":"暫不接話","group_read":"群聊已讀取","group_replied":"群聊已回覆",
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
    sql="SELECT at,CASE WHEN op IN ('read','replied') AND EXISTS (SELECT 1 FROM kinds WHERE id=trace.ref AND kind='group') THEN 'group_'||op ELSE op END FROM trace WHERE op IN ("+",".join("?"*len(args))+") ORDER BY rowid DESC LIMIT ?"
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


def current(link, now, event=None):
    """Return a label and timestamp only. A webhook receipt is not a model read."""
    labels={"webhook_429":"暫時限流","group_pass":"暫不接話","created_task":"派送中","created_chat":"派送中","created_group":"派送中","read":"已讀取","replied":"已回覆",
            "notice":"已發通知","group_timeout":"群聊回覆逾時","group_unread":"群聊未讀取（逾時）","group_no_reply":"群聊已讀未回覆（逾時）","group_failed":"群聊派送失敗"}
    query="SELECT at,op FROM trace WHERE (op IN ("+",".join("?"*len(labels))+") OR op LIKE 'webhook_%')"
    args=tuple(labels)
    if event:
        query+=" AND ref=?"
        args+=(event,)
    rows=read(link.path,query+" ORDER BY rowid DESC LIMIT 1",args)
    stamp=0
    label="等待讀取" if event else "待命中"
    focused=bool(event)
    if rows:
        raw,op=rows[0]
        stamp=datetime.fromisoformat(raw.replace("Z","+00:00")).timestamp()
        label=labels.get(op,"等待讀取" if op.startswith("webhook_2") else "派送未確認")
    if rows and op.startswith("webhook_") and not event:
        recent=read(link.path,"SELECT ref FROM trace WHERE op=? AND at=? ORDER BY rowid DESC LIMIT 1",(op,raw))
        if recent:event=recent[0][0]
    if event and rows and op.startswith("webhook_"):
        actions=read(link.path,"SELECT at,op FROM trace WHERE ref=? AND op IN ('read','replied') ORDER BY rowid DESC LIMIT 1",(event,))
        if actions:
            raw,op=actions[0]
            stamp=datetime.fromisoformat(raw.replace("Z","+00:00")).timestamp()
            label=labels[op]
    if not focused:
        jobs=read(link.archive,"SELECT at,phase FROM work_journal ORDER BY rowid DESC LIMIT 1")
        if jobs and jobs[0][0]>stamp:
            stamp,phase=jobs[0]
            label="已完成" if phase=="finished" else "處理中"
    if label=="暫時限流" and now-stamp>=90:return dict(label="待命中",at=None)
    if stamp and now-stamp>=30 and label.startswith("群聊"):
        return dict(label="待命中",at=None)
    if stamp and now-stamp>=(GROUP_TIMEOUT_SECONDS if focused else 90) and label in ("等待讀取","處理中","派送中","已讀取"):
        label="暫無新進度"
    return dict(label=label,at=stamp or None)


def live(links,states):
    now=time.time()
    result={}
    for key,link in links.links.items():
        if states.get(key)=="online":
            result[key]=current(link,now)
        elif key in links.directory.rooms:
            authorized=link.guard.grant.get("end",0)>now
            if states.get(key)=="offline":
                label="訂閱失效" if authorized else "授權失效"
            else:
                label="等待訂閱" if authorized else "等待授權"
            result[key]=dict(label=label,at=None)
    detail={}
    for room,key,status in read(links.store,"SELECT room,member,status FROM turn_results WHERE ended>?",(now-30,)):
        if key in links.directory.rooms:
            detail.setdefault(room,[]).append(links.directory.rooms[key]+" "+status)
    for room,key,returning in read(links.store,"SELECT room,member,rejoined FROM group_turns JOIN discussions USING(room,seq) WHERE deadline IS NULL ORDER BY n"):
        if key in links.directory.rooms:
            label=links.directory.rooms[key]+(" 重新加入討論中" if returning else " 派送中")
            if label not in detail.setdefault(room,[]):detail[room].append(label)
    from . import agy
    for room,key,event,deadline,cli,active,changed,phase,paired,expires,seen,returning in read(links.store,
            """SELECT t.room,t.member,t.event,t.deadline,a.room,a.event,a.changed,p.phase,a.paired,a.expires,a.seen,t.rejoined
               FROM group_turns t JOIN discussions d USING(room,seq)
               LEFT JOIN agy a ON a.room=t.member LEFT JOIN cli_progress p ON p.room=t.member
               WHERE t.deadline>? ORDER BY t.n""",(now,)):
        if key not in links.directory.rooms:
            continue
        if cli:
            connected=agy.online(dict(paired=paired,expires=expires,seen=seen),now)
            label="離線" if not connected else "等待讀取"
            if connected and active==event:
                label=agy.PHASES.get(phase,"處理中")
            action=dict(label=label,at=changed if active==event else None)
        elif key in links.links and states.get(key)=="online":
            action=current(links.links[key],now,event)
        else:
            continue
        if returning:action["label"]="重新加入討論 · "+action["label"]
        if room in result:
            detail.setdefault(room,[]).append(links.directory.rooms[key]+" "+action["label"])
        else:
            result[room]=dict(action,member=key)
    for room,items in detail.items():
        item=result.setdefault(room,dict(label="",at=None))
        item["detail"]="、".join(items)
    for room,cap in read(links.store,"SELECT room,cap FROM group_limits"):
        result.setdefault(room,dict(label="",at=None))["limit"]=cap
    # A carried budget and a late reply are independent of this message's round.
    for room,cap,used,speaker,count in read(links.store,
            """SELECT d.room,d.cap,d.used,p.speaker,count(p.seq) FROM discussions d
               LEFT JOIN group_sources s ON s.target=d.seq
               LEFT JOIN group_posts p ON p.seq=s.reply GROUP BY d.room,p.speaker"""):
        item=result.setdefault(room,dict(label="",at=None))
        item.update(cap=cap,used=used)
        counts=item.setdefault("round_counts",{})
        if speaker is not None:
            counts[speaker]=count
    return result
