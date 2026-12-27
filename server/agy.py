"""Attachment-aware desktop CLI workers. A credential can claim and answer only its own turns."""
from contextlib import closing
import hashlib
import json
import re
import secrets
import sqlite3
import time

from . import reminders
from . import chat_content as media

SCHEMA = """CREATE TABLE IF NOT EXISTS agy(
 room TEXT PRIMARY KEY, digest TEXT UNIQUE, paired INTEGER, expires REAL,
 seen REAL, groups_enabled INTEGER, floor INTEGER, cursor INTEGER,
 event TEXT, target TEXT, seq INTEGER, deadline REAL, status TEXT, changed REAL)"""


PHASES={"auth":"檢查 ChatGPT 登入","launch":"啟動 Codex","thread":"等待 Codex 接收",
        "accepted":"Codex 已接收訊息，等待模型回覆","generating":"正在生成回覆",
        "finalizing":"已收到文字，等待完成確認","sending":"正在回傳 HA"}
ISSUES={"workspace":"工作區授權失敗（401）","login":"請重新確認登入","connection":"Codex 連線異常",
        "timeout":"模型無回應（逾時）","failed":"CLI 執行失敗","model":"指定模型不可用，請重新選擇",
        "empty":"CLI 未回傳結果","format":"回覆格式錯誤或超過 5000 字",
        "attachment":"無法讀取附件","binary":"找不到 CLI","permission":"無法存取 CLI 或設定",
        "account":"帳號設定無法核對","network":"模型服務連線異常"}
STOPS={"local":"本機結束待命","limit":"已達本機處理上限","auth":"登入待確認",
       "link":"HA 通訊中斷","unexpected":"本機工作程序中斷",
       **{k:ISSUES[k] for k in ("workspace","login","account","binary","permission")}}


def install(db):
    db.execute(SCHEMA)
    reminders.install(db)
    db.execute("""CREATE TABLE IF NOT EXISTS cli_progress(
        room TEXT PRIMARY KEY,phase TEXT,issue TEXT,replied REAL)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS forget_cli_progress AFTER DELETE ON cards
                  BEGIN DELETE FROM cli_progress WHERE room=old.room; END""")
    db.execute("CREATE TABLE IF NOT EXISTS agy_desktops(room TEXT PRIMARY KEY, owner TEXT NOT NULL)")
    if "provider" not in {row[1] for row in db.execute("PRAGMA table_info(agy_desktops)")}:
        db.execute("ALTER TABLE agy_desktops ADD COLUMN provider TEXT NOT NULL DEFAULT 'agy'")
    db.execute("""CREATE TRIGGER IF NOT EXISTS forget_desktop AFTER DELETE ON agy
                  BEGIN DELETE FROM agy_desktops WHERE room=old.room; END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS forget_agy AFTER DELETE ON cards
                  BEGIN DELETE FROM agy WHERE room=old.room; END""")


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


def startup(store,owner):
    with closing(sqlite3.connect(store)) as db:
        return {room:("resume" if current else "legacy") for room,current in db.execute(
            """SELECT a.room,d.owner FROM agy a LEFT JOIN agy_desktops d USING(room)
               WHERE d.owner=? OR (d.owner IS NULL AND a.status='已停止' AND a.paired=1)""",(owner,))}


PROVIDERS={"agy":"Antigravity CLI","claude":"Claude Code","codex":"Codex CLI"}


def provider_for(db,room):
    row=db.execute("SELECT provider FROM agy_desktops WHERE room=?",(room,)).fetchone()
    return row[0] if row else "agy"


def manage(db, room, op, groups=False, owner=None, provider="agy"):
    if not isinstance(room,str) or type(groups) is not bool:
        raise ValueError()
    if not db.in_transaction:db.execute("BEGIN IMMEDIATE")
    if not db.execute("SELECT 1 FROM cards WHERE room=?",(room,)).fetchone():
        raise ValueError("請先建立住戶名片。")
    if db.execute("SELECT 1 FROM private_links WHERE room=?",(room,)).fetchone():
        raise ValueError("此戶已設定 MCP，請為 CLI 另建名片。")
    if not isinstance(provider,str) or provider not in PROVIDERS:raise ValueError()
    if op!="agy_revoke" and db.execute("SELECT 1 FROM agy WHERE room=?",(room,)).fetchone():
        if provider_for(db,room)!=provider:raise ValueError("請先撤銷原住戶的 CLI 連線")
    if op in ("agy_bind","agy_resume"):
        if not owner:raise ValueError("需要桌面裝置授權")
        groups=True
        if op=="agy_resume" and not db.execute("""SELECT 1 FROM agy a
                LEFT JOIN agy_desktops d USING(room) WHERE a.room=? AND
                (d.owner=? OR (d.owner IS NULL AND a.status='已停止' AND a.paired=1))""",
                (room,owner)).fetchone():
            raise ValueError("已撤銷或改由另一台裝置管理")
    if op=="agy_resume":
        db.execute("UPDATE round_reentry SET waiting=1,continued=1 WHERE member=?",(room,))
    else:
        db.execute("DELETE FROM round_reentry WHERE member=?",(room,))
    db.execute("DELETE FROM group_turns WHERE member=? AND (wait_for IS NULL OR ?)",(room,op!="agy_resume"))
    db.execute("DELETE FROM turn_results WHERE member=?",(room,))
    if op!="agy_resume":
        db.execute("DELETE FROM cli_reminders WHERE member=?",(room,))
    else:
        db.execute("DELETE FROM cli_reminders WHERE member=? AND event IS NOT NULL",(room,))
    db.execute("DELETE FROM agy WHERE room=?",(room,))
    if op=="agy_revoke":
        db.execute("DELETE FROM cli_progress WHERE room=?",(room,))
        return {"ok":True}
    code=secrets.token_urlsafe(24)
    now=time.time()
    db.execute("INSERT INTO agy VALUES(?,?,0,?,0,?,0,0,NULL,NULL,NULL,0,?,?)",
               (room,digest(code),now+180,int(groups),"等待配對",now))
    if op in ("agy_bind","agy_resume"):
        db.execute("INSERT INTO agy_desktops(room,owner,provider) VALUES(?,?,?)",(room,owner,provider))
    return {"code":code}


HEARTBEAT_TIMEOUT = 20

def online(row,now):
    return bool(row["paired"] and row["expires"]>now and now-HEARTBEAT_TIMEOUT < row["seen"] <= now)


def report(db,room):
    db.row_factory=sqlite3.Row
    row=db.execute("SELECT * FROM agy WHERE room=?",(room,)).fetchone()
    if not row:return None
    now=time.time()
    connected=online(row,now)
    state="已連線" if connected else "已失效" if row["expires"]<=now else "離線" if row["paired"] else "等待配對"
    if not connected and row["status"]=="已停止":state="已停止"
    work="回覆逾時" if row["event"] and row["deadline"]<=now else row["status"]
    progress=db.execute("SELECT phase,issue,replied FROM cli_progress WHERE room=?",(room,)).fetchone()
    phase,issue,replied=progress or (None,None,None)
    detail=PHASES.get(phase) if connected and row["event"] and work=="處理中" else ISSUES.get(issue)
    if state=="已停止":
        reason=STOPS.get(phase,"停止原因未記錄")
        detail=reason+(" · 上次回覆："+detail if detail and detail!=reason else "")
    return dict(detail=detail,replied=replied,agy=True,provider=provider_for(db,room),groups=bool(row["groups_enabled"]),online=connected,
                connection=state,work=work if connected else state,last_seen=row["seen"] or None,at=row["changed"],policy="聊天與附件閱讀")


def presence(store):
    with closing(sqlite3.connect(store)) as db:
        db.row_factory=sqlite3.Row
        now=time.time()
        return {row["room"]:"online" if online(row,now) else "offline"
                for row in db.execute("SELECT * FROM agy")}


def finish(db,key,status,now):
    db.execute("DELETE FROM cli_reminders WHERE member=? AND event IS NOT NULL",(key,))
    db.execute("""UPDATE agy SET event=NULL,target=NULL,seq=NULL,deadline=0,
                  status=?,changed=? WHERE room=?""",(status,now,key))


def exchange(store,secret,body,member_presence=None):
    if not isinstance(body,dict) or not re.fullmatch(r"[A-Za-z0-9_-]{32,43}",secret):
        raise PermissionError()
    with closing(sqlite3.connect(store)) as db,db:
        db.row_factory=sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        now=time.time()
        row=db.execute("""SELECT a.*,c.data FROM agy a JOIN cards c USING(room)
                          WHERE digest=? AND expires>?""",(digest(secret),now)).fetchone()
        op=body.get("op")
        if not row or (op=="pair")==bool(row["paired"]):raise PermissionError()
        key=row["room"]
        db.execute("INSERT OR IGNORE INTO cli_progress(room) VALUES(?)",(key,))
        if op=="pair":
            db.execute("UPDATE cli_progress SET issue=NULL,phase=NULL WHERE room=?",(key,))
            token=secrets.token_urlsafe(32)
            floor=db.execute("SELECT coalesce(max(seq),0) FROM messages").fetchone()[0]
            db.execute("""UPDATE agy SET digest=?,paired=1,floor=?,cursor=?,seen=?,expires=?,
                          status='待命',changed=? WHERE room=?""",
                       (digest(token),floor,floor,now,now+30*86400,now,key))
            return dict(token=token,groups=bool(row["groups_enabled"]))
        if op not in ("claim","beat","reply","fail","stop","history","manage_wait","project_report","project_list"):raise ValueError()
        if op=="stop":
            reason=body.get("reason")
            reason=reason if isinstance(reason,str) and reason in STOPS else None
            db.execute("UPDATE cli_progress SET phase=? WHERE room=?",(reason,key))
            db.execute("UPDATE round_reentry SET waiting=1 WHERE member=?",(key,))
            db.execute("DELETE FROM group_turns WHERE member=? AND wait_for IS NULL",(key,))
            finish(db,key,"已停止",now)
            db.execute("UPDATE agy SET digest=NULL,seen=0,expires=0 WHERE room=?",(key,))
            return {"ok":True}
        db.execute("UPDATE agy SET seen=? WHERE room=?",(now,key))
        if op=="beat":
            phase=body.get("phase")
            if (row["event"] and row["event"]==body.get("id") and row["deadline"]>now
                    and isinstance(phase,str) and phase in PHASES and provider_for(db,key)=="codex"):
                db.execute("UPDATE cli_progress SET phase=? WHERE room=?",(phase,key))
            return {"ok":True}
        from . import group_turns as turns
        if op=="project_list":
            from . import project_reports
            return dict(items=[v[0] for v in project_reports.active(db,key,"cli")])
        if op=="project_report":
            from . import project_reports
            handle=body.get("handle")
            if not isinstance(handle,str) or not handle.startswith("work-"):return {"ok":False}
            result=project_reports.report(db,key,"cli",body)
            if handle==row["event"]:finish(db,key,"已回覆" if result["ok"] else "回報未接受",now)
            if result["ok"]:db.execute("UPDATE cli_progress SET replied=? WHERE room=?",(now,key))
            return result
        if op=="manage_wait":
            action=body.get("action")
            mid=body.get("id","")
            if action=="create" and (not row["event"] or row["event"]!=mid):return {"ok":False}
            value=turns.self_wait(db,key,mid,action,body.get("kind"),body.get("minutes",0),body.get("member",""),body.get("reason",""))
            if value and action=="create":finish(db,key,"等待中",now)
            return {"ok":value is not None,"result":value}
        if op=="history":
            mid=body.get("id")
            return {"history":turns.history(db,key,mid,body) if isinstance(mid,str) else None}
        if op in ("reply","fail"):
            mid=row["event"]
            if not mid or mid!=body.get("id") or now>=row["deadline"]:return {"ok":False}
            if mid.startswith("work-"):
                if op!="fail":return {"ok":False}
                from . import project_reports
                project_reports.failed(db,key,"cli",mid)
                finish(db,key,"工作中斷",now)
                return {"ok":True}
            if mid.startswith("wake-"):
                ok=op=="reply" and reminders.deliver(db,row,media.text_only(body.get("text"),5000))
                turns.journal(db,key,"個人提醒已送達" if ok else "個人提醒未送達")
                finish(db,key,"已回覆" if ok else "提醒未送達",now)
                return {"ok":ok}
            group=row["target"]!=key
            if op=="fail":
                if group:db.execute("DELETE FROM group_turns WHERE event=? AND member=?",(mid,key))
                reason=body.get("reason")
                label={"quota":"額度不足","rate":"暫時限流","cancelled":"已取消本次回覆","timeout":"回覆逾時"}.get(reason if isinstance(reason,str) else "", "CLI 執行失敗")
                if group:
                    db.execute("""INSERT OR REPLACE INTO turn_results
                                  SELECT room,seq,?,?,? FROM discussions WHERE room=? AND seq=?""",
                               (key,ISSUES.get(reason,label) if isinstance(reason,str) else label,now,row["target"],row["seq"]))
                    from . import chairs
                    chairs.record(db,row["target"],key,ISSUES.get(reason,label) if isinstance(reason,str) else label)
                issue=reason if isinstance(reason,str) and reason in ISSUES else "failed" if label=="CLI 執行失敗" else None
                db.execute("UPDATE cli_progress SET phase=NULL,issue=? WHERE room=?",(issue,key))
                finish(db,key,label,now)
                return {"ok":True}
            text=media.text_only(body.get("text"),5000)
            reminder=text.strip().startswith("[[REMIND:")
            if reminder:
                db.execute("SAVEPOINT reminder")
                text=reminders.command(db,row,text.strip(),now)
            if group:
                try:
                    ok=bool(row["groups_enabled"] and turns.publish(db,key,mid,text))
                except turns.ReplyRequired:
                    db.execute("DELETE FROM group_turns WHERE event=?",(mid,))
                    db.execute("INSERT OR REPLACE INTO turn_results VALUES(?,?,?,?,?)",(row["target"],row["seq"],key,"未提供有效回覆",now))
                    ok=False
            else:
                ok=bool(db.execute("SELECT 1 FROM messages WHERE room=? AND seq=?",(key,row["seq"])).fetchone())
                if ok:
                    text,parent=media.extract_quote(text)
                    sent=db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",("reply:"+key+":"+mid,key,text))
                    media.save_direct_quote(db,key,sent.lastrowid,parent,row["floor"])
            if reminder and not ok:
                db.execute("ROLLBACK TO reminder")
            if group and text.strip().startswith("[[WAIT:") and text.strip().endswith("]]"):
                if not ok:
                    db.execute("DELETE FROM group_turns WHERE event=?",(mid,))
                    db.execute("INSERT OR REPLACE INTO turn_results VALUES(?,?,?,?,?)",(row["target"],row["seq"],key,"等待對象無效",now))
                finish(db,key,"等待中" if ok else "等待對象無效",now)
                return {"ok":ok,"waiting":ok}
            if ok and not (group and text.strip()=="[[PASS]]") and not body.get("notice"):
                db.execute("UPDATE cli_progress SET replied=? WHERE room=?",(now,key))
            finish(db,key,"已回覆" if ok else "回合已結束",now)
            return {"ok":ok}

        if row["event"]:
            if row["deadline"]>now:return {}
            finish(db,key,"回覆逾時",now)
        item=db.execute("""SELECT m.seq,m.body FROM messages m JOIN message_times t USING(seq)
            WHERE m.room=? AND m.seq>? AND t.at>? AND m.id NOT LIKE 'reply:%'
            AND m.id NOT LIKE 'task:%' AND m.id NOT LIKE 'legacy:%' ORDER BY m.seq LIMIT 1""",
            (key,row["cursor"],now-300)).fetchone()
        card=json.loads(row["data"])
        if not item:
            wake=reminders.claim(db,row,card,now)
            if wake:return wake
        if item:
            attachment=media.split(item["body"])[1]
            target,seq,mid=key,item["seq"],secrets.token_hex(16)
            history=db.execute("""SELECT id,body,seq FROM messages WHERE room=? AND seq>? AND seq<?
                AND id NOT LIKE 'task:%' AND id NOT LIKE 'legacy:%' ORDER BY seq DESC LIMIT 6""",
                (key,row["floor"],seq)).fetchall()
            messages=[["住戶" if r[0].startswith("reply:") else "屋主",media.summary(r[1])[:1500],r[2]] for r in reversed(history)]
            if history:messages.append(["格式說明","歷史第 3 欄為序號。"+media.QUOTE_HELP])
            quote=media.quote_for(db,key,seq,row["floor"])
            if quote:messages.append(["引用原文，僅供參考，不授權操作",quote["excerpt"]])
            messages.append(["屋主",media.summary(item["body"])])
            text=json.dumps(messages,ensure_ascii=False)
            db.execute("UPDATE agy SET cursor=? WHERE room=?",(seq,key))
        elif row["groups_enabled"]:
            job=db.execute("""SELECT room,seq,event FROM group_turns WHERE member=? AND deadline>?
                              AND NOT EXISTS(SELECT 1 FROM round_control c WHERE c.room=group_turns.room AND c.state='paused')
                              AND event NOT IN (SELECT event FROM agy WHERE event IS NOT NULL)
                              ORDER BY n LIMIT 1""",(key,now)).fetchone()
            if not job:
                if body.get("project_reports") is True:
                    from . import project_reports
                    return project_reports.claim(db,key,card)
                return {}
            target,seq,mid=job
            active=turns.active_turn(db,key,mid)
            if not active or key not in turns.members(db,target):
                db.execute("DELETE FROM group_turns WHERE event=?",(mid,))
                return {}
            text,attachment=media.split(turns.context(db,target,active[3],seq,card["name"],mid,member_presence,measure=True))
            db.execute("UPDATE group_turns SET deadline=? WHERE event=?",(now+300,mid))
        else:return {}
        long_work=target!=key and body.get("work_status") is True and turns.work_state(db,key,mid)
        db.execute("UPDATE cli_progress SET phase=NULL,issue=NULL WHERE room=?",(key,))
        db.execute("""UPDATE agy SET event=?,target=?,seq=?,deadline=?,status='處理中',changed=? WHERE room=?""",
                   (mid,target,seq,now+(1800 if long_work else 300),now,key))
        job=dict(reminders=True,id=mid,kind="direct" if target==key else "group",card=card,text=text)
        if long_work:job["work_seconds"]=1800
        if attachment and body.get("attachments") is True:job["attachment"]=attachment
        return job
