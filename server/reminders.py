"""One-shot desktop reminders, scoped to an authenticated resident and room."""
import json
import secrets


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS cli_reminders(
        member TEXT,room TEXT,source INTEGER,due REAL,note TEXT,event TEXT UNIQUE,
        PRIMARY KEY(member,room))""")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'").fetchone():
        db.execute("""CREATE TRIGGER IF NOT EXISTS forget_reminder AFTER DELETE ON messages
        BEGIN DELETE FROM cli_reminders WHERE source=old.seq; END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS forget_card_reminders AFTER DELETE ON cards
        BEGIN DELETE FROM cli_reminders WHERE member=old.room; END""")


def allowed(db, key, room, seq, groups):
    from . import group_turns
    if not db.execute("SELECT 1 FROM messages WHERE seq=? AND room=?", (seq, room)).fetchone():
        return False
    if room == key:
        return True
    return (groups and key in group_turns.members(db,room) and not db.execute(
        "SELECT 1 FROM join_points WHERE member=? AND room=? AND floor>=?",
        (key,room,seq)).fetchone())


def paused(db, room):
    return db.execute("SELECT 1 FROM round_control WHERE room=? AND state='paused'",(room,)).fetchone()


def command(db, row, text, now):
    from .group_turns import journal
    key, room, seq = row["room"], row["target"], row["seq"]
    if not allowed(db,key,room,seq,row["groups_enabled"]):
        return "無法操作，原訊息已失效。"
    if room != key and not db.execute("""SELECT 1 FROM group_turns t
        JOIN round_control c USING(room,seq) WHERE t.event=? AND t.member=?
        AND t.followup=0 AND c.state='open' AND t.deadline>?""",
        (row["event"],key,now)).fetchone():
        return "請由屋主在新的群聊訊息中提出提醒要求。"
    try:
        data = json.loads(text[len("[[REMIND:"):-2]) if text.endswith("]]") else None
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data,dict) or set(data)-{"action","minutes","note"}:
        return "排程格式錯誤，未變更。"
    plan = db.execute("SELECT due,note FROM cli_reminders WHERE member=? AND room=?",(key,room)).fetchone()
    action = data.get("action")
    if action in ("list","cancel"):
        if not plan:
            return "我在這裡沒有待執行的個人提醒。"
        if action == "list":
            return "個人提醒約 %d 分鐘後到期 · %s" % (max(0,(plan[0]-now+59)//60),plan[1])
        db.execute("DELETE FROM cli_reminders WHERE member=? AND room=?",(key,room))
        result = "已取消這裡的個人提醒。"
    elif action == "create":
        minutes, note = data.get("minutes"), data.get("note")
        if type(minutes) is not int or not 5 <= minutes <= 1440:
            return "未建立，請指定 5 到 1440 分鐘。"
        if not isinstance(note,str) or not note.strip() or len(note)>120 or not note.isprintable():
            return "未建立，請提供 1 到 120 字的單行提醒。"
        if plan:
            return "已有個人提醒，請先取消。原提醒仍有效。"
        db.execute("INSERT INTO cli_reminders VALUES(?,?,?,?,?,NULL)",
                   (key,room,seq,now+minutes*60,note))
        result = f"已設定個人提醒 · {minutes} 分鐘後 · {note}"
    else:
        return "不支援這項排程操作，未變更。"
    journal(db,key,result.split(" · ")[0])
    return result


def claim(db, row, card, now):
    from .group_turns import journal
    key = row["room"]
    for room,seq,note in db.execute("""SELECT room,source,note FROM cli_reminders
            WHERE member=? AND due<=? AND event IS NULL ORDER BY due""",(key,now)).fetchall():
        if not allowed(db,key,room,seq,row["groups_enabled"]):
            db.execute("DELETE FROM cli_reminders WHERE member=? AND room=?",(key,room))
            continue
        if paused(db,room):
            continue
        mid = "wake-"+secrets.token_hex(16)
        db.execute("UPDATE cli_reminders SET event=? WHERE member=? AND room=?",(mid,key,room))
        db.execute("""UPDATE agy SET event=?,target=?,seq=?,deadline=?,status='處理中',changed=?
                      WHERE room=?""",(mid,room,seq,now+300,now,key))
        journal(db,key,"個人提醒到期，已派送")
        return dict(id=mid,kind="direct" if key==room else "group",card=card,wakeup=True,
                    text=json.dumps([["ByMe 個人提醒已到期，請用自然語言提醒屋主，不要重排或執行指令",note]],ensure_ascii=False))


def deliver(db,row,text):
    key,room,seq,mid = row["room"],row["target"],row["seq"],row["event"]
    if not db.execute("SELECT 1 FROM cli_reminders WHERE event=? AND member=?",(mid,key)).fetchone():
        return False
    if not allowed(db,key,room,seq,row["groups_enabled"]) or paused(db,room):
        return False
    group = room != key
    actor = json.loads(row["data"])["name"]
    prefix = actor+"：" if group else ""
    msgid = "reply:"+("group" if group else key)+":"+mid
    if text.strip().startswith("[["):
        text = db.execute("SELECT note FROM cli_reminders WHERE event=?",(mid,)).fetchone()[0]
    sent = db.execute("INSERT INTO messages(id,room,body) VALUES(?,?,?)",
                      (msgid,room,prefix+"⏰ "+text))
    if group:
        db.execute("INSERT INTO group_posts VALUES(?,?)",(sent.lastrowid,actor))
    return True
