"""Opt-in HA catalog. Owner tests and explicitly authorized residents may issue service calls."""
from contextlib import contextmanager, closing
from dataclasses import dataclass, replace
from .appliance_actions import actions, describe, manual, DuplicateControl
from hashlib import sha256
import asyncio
import html
import ssl
import socket
from websockets.exceptions import InvalidStatus, InvalidHandshake
import json
import math
import re
import secrets
import sqlite3
import threading
import time

from websockets.asyncio.client import connect as AsyncConnect


class DirectConnect(AsyncConnect):
    """Never forward a Core connection to a redirect destination."""
    def process_redirect(self, exc):
        return exc


@contextmanager
def connect(url, **kwargs):
    """Keep one event loop per WSS session on the calling worker thread."""
    with asyncio.Runner() as runner:
        async def start():
            return await DirectConnect(url, **kwargs)
        ws = runner.run(start())
        class Channel:
            def send(self, message):
                runner.run(ws.send(message))

            def recv(self, timeout):
                return runner.run(asyncio.wait_for(ws.recv(), timeout))
        try:
            yield Channel()
        finally:
            runner.run(ws.close())


def digest(*values):
    return sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Entity:
    key: str
    eid: str
    name: str
    kind: str
    state: str
    device_class: str | None = None
    device_id: str | None = None
    entity_category: str | None = None
    area_id: str = ""
    area_name: str = ""
    device_name: str = ""
    aliases: tuple[str, ...] = ()

    @property
    def available(self):
        return self.kind in ("light", "sensor") and self.state != ""


def entity_aliases(row):
    raw = row.get("aliases")
    if not isinstance(raw, list):
        return ()
    return tuple(dict.fromkeys(a.strip()[:100] for a in raw
                               if isinstance(a, str) and a.strip()))[:20]


def catalog(registry, states, source, areas=(), devices=()):
    names = {a["area_id"]: a["name"] for a in areas if isinstance(a, dict)
             and isinstance(a.get("area_id"), str) and isinstance(a.get("name"), str)}
    device_rows = {d["id"]: d for d in devices if isinstance(d, dict)
                 and isinstance(d.get("id"), str)}
    index = {row["entity_id"]: row for row in registry}
    result = {}
    for item in states:
        eid = item["entity_id"]
        row = index.get(eid, {})
        attrs = item.get("attributes", {})
        domain = eid.partition(".")[0]
        device_class = attrs.get("device_class") or row.get("device_class") or row.get("original_device_class")
        device = device_rows.get(row.get("device_id"), {})
        device_name = str(device.get("name_by_user") or device.get("name") or "")[:100]
        name = str(attrs.get("friendly_name") or row.get("name") or row.get("original_name")
                   or device_name or eid)[:100]
        aliases = entity_aliases(row)
        kind, state = "blocked", ""
        if domain in ("camera", "lock", "alarm_control_panel", "cover", "person", "device_tracker",
                      "media_player", "binary_sensor", "switch", "script", "scene", "automation", "valve"):
            kind = "sensitive"
        elif (row.get("id") and row.get("unique_id") and row.get("device_id")
              and row.get("platform") not in (None, "group", "template", "demo", "switch_as_x")
              and not row.get("disabled_by") and not row.get("hidden_by")
              and not row.get("entity_category") and "entity_id" not in attrs
              and re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", eid)):
            raw = item["state"]
            if domain == "light" and not device_class:
                kind = "light"
                if raw in ("on", "off"):
                    state = raw
            elif domain == "sensor" and device_class in ("temperature", "humidity"):
                kind = "sensor"
                if raw not in ("unknown", "unavailable"):
                    try:
                        if math.isfinite(float(raw)):
                            unit = attrs.get("unit_of_measurement")
                            state = str(float(raw)) + (unit if unit in ("°C", "°F", "%", "K") else "")
                    except (ValueError, TypeError, OverflowError):
                        pass
        if kind in ("sensitive", "blocked"):
            raw = item.get("state")
            if isinstance(raw, str) and raw not in ("unknown", "unavailable"):
                state = raw
        key = digest(source, eid, kind, device_class, *[row.get(k) for k in
                     ("id", "device_id", "config_entry_id", "platform", "unique_id")])
        area = row.get("area_id") or device.get("area_id") or ""
        if not isinstance(area, str):
            area = ""
        result[key] = Entity(key, eid, name, kind, state, device_class,
                             row.get("device_id"), row.get("entity_category"), area, names.get(area, area),
                             device_name, aliases)
    return result


STAGES = ("本機憑證", "DNS、TLS 與 WSS 握手", "HA 交握", "Token 驗證",
          "帳號權限", "實體登錄", "設備狀態", "清單分類", "權限庫同步")


class SyncFailure(PermissionError):
    pass


def diagnosis(step, exc):
    # Never display raw exceptions, server messages, response bodies or headers.
    if isinstance(exc, SyncFailure):
        return exc.args[0]
    if isinstance(exc, socket.gaierror):
        return "DNS · 無法解析 Core 主機，請核對主機名及 App DNS。"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "TLS_CERT · 憑證驗證失敗，請查主機名、憑證鏈與系統時間。"
    if isinstance(exc, ssl.SSLError):
        return "TLS · 請確認目標埠支援 TLS。"
    if isinstance(exc, InvalidStatus):
        status = exc.response.status_code
        if 300 <= status < 400:
            return "WSS_REDIRECT · 入口要求轉址，請確認 Core 直連網址。"
        if status in (401, 403):
            return "WSS_DENIED · WebSocket 升級遭拒，請檢查代理存取規則。"
        return "WSS_HTTP · 入口未接受 WebSocket，請檢查 /api/websocket 路由。"
    if isinstance(exc, InvalidHandshake):
        return "WSS_HANDSHAKE · 請檢查代理是否允許 WebSocket 升級。"
    if isinstance(exc, TimeoutError):
        return "TIMEOUT · 此步驟逾時，請核對網路與 Core 負載。"
    if isinstance(exc, ConnectionRefusedError):
        return "REFUSED · 連線遭拒，請檢查主機及連接埠。"
    return ("LOCAL_KEY", "WSS", "HA_HELLO", "AUTH", "ACCOUNT", "REGISTRY",
            "STATES", "CATALOG", "STORAGE")[step] + " · 此步驟未完成，請核對服務狀態及版本。"


@contextmanager
def session(token, url, progress=lambda n: None, *, include_areas=False, alias_keys=()):
    progress(1)
    if not url.startswith("wss://"):
        raise PermissionError()
    with connect(url, ssl=ssl.create_default_context(), proxy=None, open_timeout=4,
                 close_timeout=1, max_size=16*1024*1024) as ws:
        def receive(expected):
            reply = json.loads(ws.recv(timeout=5))
            if expected == "auth_ok" and reply.get("type") == "auth_invalid":
                raise SyncFailure("AUTH_INVALID · HA 拒絕權杖，請確認權杖由此 HA 核發且未撤銷。可在設定內「解除 Token 綁定」清除後重設。")
            if reply.get("type") != expected:
                raise PermissionError()
            return reply

        progress(2)
        receive("auth_required")
        progress(3)
        ws.send(json.dumps(dict(type="auth", access_token=token)))
        receive("auth_ok")
        seq = 0

        def call(method, **payload):
            nonlocal seq
            seq += 1
            ws.send(json.dumps(dict(type=method, id=seq, **payload)))
            reply = receive("result")
            if reply.get("id") == seq and reply.get("success") is False:
                code = (reply.get("error") or {}).get("code")
                if code == "unauthorized":
                    raise SyncFailure("HA_DENIED · 帳號無此查詢權限，請勿改用管理員權杖。")
                if code == "unknown_command":
                    raise SyncFailure("HA_COMMAND · Core 不支援此查詢，請核對版本。")
            if reply.get("id") != seq or reply.get("success") is not True:
                raise PermissionError()
            return reply["result"]

        progress(4)
        user = call("auth/current_user")
        if user.get("is_admin") or user.get("is_owner"):
            raise SyncFailure("ADMIN_BLOCKED · 請使用非管理員專用帳號。")
        if user.get("is_admin") is not False or not user.get("id"):
            raise PermissionError()
        progress(5)
        registry = call("config/entity_registry/list")
        if not isinstance(registry, list):
            raise ValueError()
        progress(6)
        states = call("get_states")
        if not isinstance(states, list):
            raise ValueError()
        progress(7)
        def optional_registry(method):
            try:
                rows = call(method)
            except SyncFailure:
                return []
            return rows if isinstance(rows, list) else []

        areas, devices = [], []
        if include_areas and states:
            areas = optional_registry("config/area_registry/list")
            devices = optional_registry("config/device_registry/list")
        items = catalog(registry, states, digest(token, user["id"]), areas, devices)

        # HA's compact registry omits aliases. Fetch only granted entities.
        allowed = {items[k].eid: k for k in alias_keys if k in items}
        ids = list(allowed)
        for start in range(0, len(ids), 100):
            batch = ids[start:start+100]
            try:
                details = call("config/entity_registry/get_entries", entity_ids=batch)
            except (PermissionError, KeyError, TimeoutError):
                break
            if not isinstance(details, dict):
                break
            for eid in batch:
                detail = details.get(eid)
                if isinstance(detail, dict) and detail.get("entity_id", eid) == eid:
                    key = allowed[eid]
                    items[key] = replace(items[key], aliases=entity_aliases(detail))

        def control(entity, action):
            if action not in actions(entity) or items.get(entity.key) != entity or not entity.state:
                raise PermissionError()
            service, _ = actions(entity)[action]
            call("call_service", domain=entity.eid.partition(".")[0], service=service,
                 target={"entity_id": entity.eid}, service_data={})

        yield items, control


DUPLICATE_SECONDS = 3


class Home:
    def __init__(self, directory, credentials, connector=session):
        self.directory = directory
        self.credentials = credentials
        self.open = lambda: connector(credentials.token(), credentials.url)
        self.test_connection = (lambda: session(credentials.token(), credentials.url, include_areas=True)
                                ) if connector is session else self.open
        self.connector = connector
        self.last_ok = self.attempt = None
        self.step = -1
        self.failure = ""
        self.manual = False
        self.cooldown = 0
        self.lock = threading.RLock()
        self.sync = threading.Lock()
        self.items = {}
        self.pending = {}
        self.test_ticket = secrets.token_hex(24)
        self.last_controls = {}
        self.updated = 0
        self.revision = secrets.token_hex(12)
        self.path = directory.path
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS ha_templates(name TEXT PRIMARY KEY, modes TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS ha_open(k TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS ha_grants(k TEXT, room TEXT, binding TEXT,
                    mode TEXT, PRIMARY KEY(k,room));
                CREATE TABLE IF NOT EXISTS ha_audit(at INTEGER,room TEXT,eid TEXT,op TEXT);
                CREATE TRIGGER IF NOT EXISTS ha_drop AFTER DELETE ON ha_open
                    BEGIN DELETE FROM ha_grants WHERE k=OLD.k; END;
                CREATE TRIGGER IF NOT EXISTS ha_revoke AFTER DELETE ON private_links
                    BEGIN DELETE FROM ha_grants WHERE room=OLD.room; END;
                CREATE TRIGGER IF NOT EXISTS ha_chat AFTER INSERT ON chat_only
                    BEGIN DELETE FROM ha_grants WHERE room=NEW.room; END;
                CREATE TRIGGER IF NOT EXISTS ha_leave AFTER DELETE ON cards
                    BEGIN DELETE FROM ha_grants WHERE room=OLD.room; END;
            """)

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            yield db

    def identity(self, db, room):
        link = self.directory.links.links.get(room)
        if not link or link.guard.stopped or link.guard.grant.get("end", 0) <= time.time():
            return None
        row = db.execute("""SELECT route FROM private_links JOIN cards USING(room)
                          WHERE room=? AND room NOT IN (SELECT room FROM chat_only)
                          AND room NOT IN (SELECT room FROM removed_rooms)""", (room,)).fetchone()
        if row and row[0] == link.route:
            return digest(room, link.route, link.guard.grant["end"], link.guard.grant.get("client_id"))

    def record(self, db, room, eid, op):
        db.execute("INSERT INTO ha_audit VALUES(?,?,?,?)", (int(time.time()), room, eid, op))
        db.execute("DELETE FROM ha_audit WHERE rowid <= (SELECT max(rowid)-1000 FROM ha_audit)")

    def invalidate(self):
        self.revision = secrets.token_hex(12)
        self.pending.clear()

    def fresh(self):
        if not self.updated or time.monotonic()-self.updated >= 120:
            return False
        try:
            self.credentials.token()
            return True
        except Exception:
            self.updated = 0
            self.invalidate()
            return False

    def refresh(self):
        with self.sync:
            with self.lock:
                if self.credentials.empty():
                    return
                revision = self.revision
                self.attempt = time.time()
                self.step, self.failure = 0, ""

            def progress(n):
                with self.lock:
                    if revision != self.revision:
                        raise PermissionError()
                    self.step = n

            try:
                if self.connector is session:
                    with self.db() as db:
                        keys = {k for k, in db.execute("SELECT DISTINCT k FROM ha_grants")}
                    connection = session(self.credentials.token(), self.credentials.url, progress,
                                         include_areas=True, alias_keys=keys)
                else:
                    connection = self.open()
                with connection as (items, _):
                    progress(8)
                with self.lock:
                    progress(8)
                    with self.db() as db:
                        for k, in db.execute("SELECT k FROM ha_open").fetchall():
                            if k not in items:
                                db.execute("DELETE FROM ha_open WHERE k=?", (k,))
                                self.record(db, "-", k[:10], "設備異動，撤銷")
                    if any((old.name, old.area_id, old.area_name) != (items[k].name, items[k].area_id, items[k].area_name)
                           for k, old in self.items.items() if k in items):
                        self.test_ticket = secrets.token_hex(24)
                    if self.items.keys() != items.keys():
                        self.invalidate()
                    self.items = items
                    self.last_controls = {pair: end for pair, end in self.last_controls.items()
                                          if pair[0] in items}
                    self.updated = time.monotonic()
                    self.last_ok = time.time()
                    self.step = len(STAGES)
            except Exception as exc:
                with self.lock:
                    if revision != self.revision:
                        if self.step >= 0:
                            self.failure = "CHANGED · 設定已變更，請重新同步。"
                        return
                    self.failure = diagnosis(self.step, exc)
                    if self.updated or self.pending:
                        self.invalidate()
                    self.updated = 0

    def manual_refresh(self):
        try:
            self.refresh()
        finally:
            with self.lock:
                self.manual = False

    def diagnostics(self, csrf):
        def stamp(value):
            return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(value)) if value else "本次啟動尚無紀錄"
        lines = [f"<p>最近嘗試　{stamp(self.attempt)}<br>最近成功　{stamp(self.last_ok)}</p><ol>"]
        for i, label in enumerate(STAGES):
            status = "通過" if i < self.step else "待檢查"
            if i == self.step:
                status = "失敗" if self.failure else "進行中"
            lines.append(f"<li>{label}　{status}</li>")
        lines.append("</ol>")
        if self.failure:
            lines.append("<strong>"+html.escape(self.failure)+"</strong>")
        elif self.step == len(STAGES) and not self.items:
            lines.append("<p>EMPTY · HA 已回應，但未傳回任何實體狀態。</p>")
        lines.append(f'<form method="post" action="./#settings"><input type="hidden" name="csrf" value="{csrf}">'
                     f'<input type="hidden" name="revision" value="{self.revision}">'
                     '<button name="action" value="ha-refresh">立即重新同步</button> '
                     f'<a href="./?sync={time.monotonic_ns()}#settings">重新整理結果</a></form>')
        return "".join(lines)

    def watch(self, stop):
        while not stop.is_set():
            self.refresh()
            stop.wait(60)

    def mode(self, db, room, key, binding):
        if not binding or binding != self.identity(db, room):
            return ""
        row = db.execute("""SELECT mode FROM ha_grants JOIN ha_open USING(k)
                         WHERE room=? AND k=? AND binding=?""", (room, key, binding)).fetchone()
        return row[0] if row else ""

    def request(self, room, guard, name, args):
        try:
            return self._request(room, guard, name, args)
        except Exception:
            with self.db() as db:
                self.record(db, room, "-", "拒絕 " + name)
            raise

    def _request(self, room, guard, name, args):
        with self.lock, self.db() as db:
            link = self.directory.links.links.get(room)
            if not link or link.guard is not guard or not self.fresh():
                raise PermissionError()
            binding = self.identity(db, room)
            visible = {}
            for key, mode in db.execute("""SELECT k,mode FROM ha_grants JOIN ha_open USING(k)
                                         WHERE room=? AND binding=?""", (room, binding)):
                e = self.items.get(key)
                if e and (e.state or "w" in mode):
                    visible[e.eid] = (e, mode)
            if name == "ha_list_entities" and args == {} and binding:
                self.record(db, room, "-", "清單")
                return [{"entity_id": eid, "friendly_name": e.name, "area_name": e.area_name,
                         "device_name": e.device_name, "aliases": list(e.aliases),
                         "domain": eid.partition(".")[0],
                         "read": "r" in mode, "request": "w" in mode,
                         "actions": list(actions(e)) if "w" in mode and e.state else []}
                        for eid, (e, mode) in visible.items()]
            e, mode = visible[args["entity_id"]]
            if name == "ha_get_state" and set(args) == {"entity_id"} and "r" in mode and e.state:
                self.record(db, room, e.eid, "讀取")
                return {"state": e.state, "age_seconds": int(time.monotonic()-self.updated)}
            now = time.monotonic()
            op = args.get("action")
            legacy = name == "ha_request_light" and e.kind == "light" and op in ("on", "off")
            if (not (legacy or name == "ha_request_control") or set(args) != {"entity_id", "action"}
                    or "w" not in mode or not isinstance(op, str)
                    or not (manual(op) or (e.state and op in actions(e)))):
                raise PermissionError()
            if manual(op):
                if room in self.pending and now < self.pending[room][-1]:
                    raise PermissionError()
                self.pending[room] = (secrets.token_hex(16), e.key, binding, op, now+60)
                self.record(db, room, e.eid, "人工處理 "+op)
                return {"status": "pending_manual_handling", "expires_in": 60}
            revision = self.revision
            # Distinct endpoints of a multi-gang wall switch operate independently.
            control = (e.key, op)
            if now < self.last_controls.get(control, 0):
                raise DuplicateControl()
            self.record(db, room, e.eid, "直接控制 "+op)
        # MCP dispatch holds link.access. Do not acquire the directory lock in reverse order.
        attempted = False
        try:
            with self.open() as (live, send):
                with self.lock, self.db() as db:
                    db.execute("BEGIN IMMEDIATE")
                    target = live.get(e.key)
                    if (revision != self.revision or time.monotonic() >= now + 60
                            or self.directory.links.links.get(room) is not link
                            or link.guard is not guard or not self.fresh()
                            or not target or target.eid != e.eid or not target.state
                            or op not in actions(target) or "w" not in self.mode(db, room, e.key, binding)):
                        raise PermissionError()
                    # A concurrent request may have sent the action during discovery.
                    # Compare arrival time, so a slow HA lookup cannot defeat deduplication.
                    if now < self.last_controls.get(control, 0):
                        raise DuplicateControl()
                    self.last_controls[control] = time.monotonic() + DUPLICATE_SECONDS
                    attempted = True
                    self.updated = 0
                    send(target, op)
                    self.record(db, room, e.eid, "HA 已接收 "+op)
        except Exception:
            if not attempted:
                raise
            with self.db() as db:
                self.record(db, room, e.eid, "結果未知，勿重送 "+op)
            return {"status": "outcome_unknown", "retry": False}
        self.refresh()
        return {"status": "ha_accepted", "entity_id": e.eid, "action": op, "retry": False}

    def clear_permissions(self):
        self.step, self.failure = -1, ""
        self.last_ok = self.attempt = None
        self.invalidate()
        self.updated = 0
        self.items = {}
        with self.db() as db:
            db.execute("DELETE FROM ha_open")
            db.execute("DELETE FROM ha_grants")
            db.execute("DELETE FROM ha_templates")
            self.record(db, "-", "-", "重設設備憑證與權限")

    def forget(self):
        self.clear_permissions()
        self.credentials.remove()
        return "已移除本機憑證與授權。請另至 HA 撤銷該權杖。"

    def save_grants(self, room, binding, fields, template=None):
        # Caller holds the policy lock and has checked the form revision.
        read = {k for value in fields.get("r", []) for k in value.split(",")}
        write = {k for value in fields.get("w", []) for k in value.split(",")}
        requested = {k: ("r" if k in read else "") + ("w" if k in write else "")
                     for k in read | write}
        fresh = self.fresh()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not binding or binding != self.identity(db, room):
                raise PermissionError()
            previous = dict(db.execute("SELECT k,mode FROM ha_grants WHERE room=? AND binding=?",
                                       (room, binding)))
            for key, mode in requested.items():
                e = self.items.get(key)
                if not e:
                    raise PermissionError()
                if not fresh and set(mode) - set(previous.get(key, "")):
                    raise PermissionError()
            if template is not None:
                name = template.strip()
                if not name or not name.isprintable() or len(name) > 32 or not requested:
                    return "請勾選至少一項權限，並輸入 1 至 32 字的範本名稱。"
                saved = db.execute("INSERT OR IGNORE INTO ha_templates VALUES(?,?)",
                                   (name, json.dumps(requested))).rowcount
                return "已新增範本，住戶權限未變更。" if saved else "同名範本已存在，請換一個名稱。"
            if previous == requested:
                return "權限沒有變更。"
            db.execute("DELETE FROM ha_grants WHERE room=?", (room,))
            for key, mode in requested.items():
                db.execute("INSERT OR IGNORE INTO ha_open VALUES(?)", (key,))
                db.execute("INSERT INTO ha_grants VALUES(?,?,?,?)", (key, room, binding, mode))
            for key in previous.keys() | requested.keys():
                if previous.get(key) != requested.get(key):
                    entity = self.items.get(key)
                    self.record(db, room, entity.eid if entity else "-", "權限 " + requested.get(key, "撤銷"))
        self.invalidate()
        return "已儲存此住戶的家電權限。"

    def admin(self, fields):
        def one(k):
            v, = fields[k]
            return v
        action = one("action")
        with self.lock:
            now = time.monotonic()
            if one("revision") != self.revision:
                raise PermissionError()
            if action == "ha-template":
                return self.save_grants(one("room"), one("binding"), fields, one("template_name"))
            if action == "ha-template-delete":
                with self.db() as db:
                    if not db.execute("DELETE FROM ha_templates WHERE name=? AND modes=?",
                                      (one("template"), one("snapshot"))).rowcount:
                        raise PermissionError()
                return "已刪除範本，既有授權不變。"
            if action == "ha-grants":
                return self.save_grants(one("room"), one("binding"), fields)
            if action == "ha-refresh":
                if self.manual or self.sync.locked() or now < self.cooldown:
                    return "同步中或剛剛已要求同步，請重新整理結果。"
                self.manual = True
                self.cooldown = now + 10
                threading.Thread(target=self.manual_refresh, daemon=True).start()
                return "已開始同步，請稍後重新整理結果。"
            if action == "ha-reset" and one("secret") == "RESET":
                try:
                    self.credentials.token()
                except Exception:
                    return self.forget()
                raise PermissionError()
            if action == "ha-create":
                if not self.credentials.empty():
                    raise PermissionError()
                self.clear_permissions()
                self.credentials.create(one("token").strip())
                threading.Thread(target=self.refresh, daemon=True).start()
                return "已加密儲存。請重新整理確認同步結果。"
            if action == "ha-forget":
                if one("confirm_remove") != "DELETE":
                    raise PermissionError()
                return self.forget()
            if action == "ha-stop":
                self.invalidate()
                with self.db() as db:
                    db.execute("DELETE FROM ha_open")
                    db.execute("DELETE FROM ha_grants")
                    self.record(db, "-", "-", "緊急撤銷全部")
                return "全部設備已關閉授權。"
            if one("revision") != self.revision:
                raise PermissionError()
            if action in ("ha-confirm", "ha-reject"):
                room = one("room")
                rid, key, binding, op, deadline = self.pending[room]
                if one("rid") != rid:
                    raise PermissionError()
                del self.pending[room]
                entity = self.items[key]
                with self.db() as db:
                    if not manual(op) or time.monotonic() >= deadline or "w" not in self.mode(db,room,key,binding):
                        raise PermissionError()
                    if action == "ha-reject":
                        self.record(db, room, entity.eid, "拒絕人工請求")
                        return "已拒絕。"
                    self.record(db, room, entity.eid, "屋主已接手，未送出 HA 指令")
                return "已由屋主接手，請人工處理。ByMe 未送出設備指令。"
            else:
                key = one("key")
                e = self.items[key]
                with self.db() as db:
                    db.execute("BEGIN IMMEDIATE")
                    room = "-"
                    if action == "ha-close":
                        db.execute("DELETE FROM ha_open WHERE k=?", (key,))
                    elif action == "ha-open" and self.fresh() and e.available:
                        db.execute("INSERT OR IGNORE INTO ha_open VALUES(?)", (key,))
                    elif action == "ha-mode":
                        room = one("room")
                        mode = one("mode")
                        db.execute("DELETE FROM ha_grants WHERE room=? AND k=?", (room, key))
                        if mode != "none":
                            current = self.identity(db, room)
                            if (not self.fresh() or not e.available or not current or current != one("binding")
                                    or mode not in (("r","w","rw") if e.kind=="light" else ("r",))
                                    or not db.execute("SELECT 1 FROM ha_open WHERE k=?", (key,)).fetchone()):
                                raise PermissionError()
                            db.execute("INSERT INTO ha_grants VALUES(?,?,?,?)", (key,room,current,mode))
                        action += " "+mode
                    else:
                        raise PermissionError()
                    self.record(db, room, e.eid, action)
                self.invalidate()
                return "權限已更新，舊的人工請求已失效。"

    def render(self, csrf, cards, parts=None):
        from html import escape
        def form(params, buttons, select=""):
            params = dict(params, csrf=csrf, revision=self.revision)
            hidden = "".join(f'<input type="hidden" name="{k}" value="{escape(v)}">' for k,v in params.items())
            submit = "".join(f'<button name="action" value="ha-{k}">{v}</button>' for k,v in buttons)
            return (f'<form method="post" action="./#settings">{hidden}{select}'
                    +submit+'</form>')

        with self.lock, self.db() as db:
            prefix = "<h2>智慧家庭權限</h2><p>HA Core · "+escape(self.credentials.url)+"</p>"
            if self.credentials.empty():
                return prefix + "<p>尚未綁定。請確認上方是自己的 HA，並透過可信 HTTPS 管理頁設定。僅限指定 HA 屋主操作，重啟自動解密。</p>" + form({}, [("create","綁定 Token 並加密儲存")],
                    '<input required type="password" autocomplete="off" name="token" placeholder="非管理員長期權杖"><a href="./#settings">取消</a>')
            try:
                self.credentials.token()
            except Exception:
                return prefix + "<p>LOCAL_KEY · 無法解密，已停止設備操作。請先核對原主機及屋主 ID。如需清除憑證和權限，請先撤銷舊權杖，再於確認欄輸入 RESET。</p>"+form({}, [("reset","清除損壞的憑證與權限")], '<input required name="secret" placeholder="輸入 RESET">')
            status = "清單已同步" if self.fresh() else "同步尚未完成或失效，禁止讀取與控制"
            unbind = (
                '<details class="device"><summary>解除 Token 綁定</summary>'
                '<p>解除後可立即綁定新 Token。ByMe 會刪除本機 Token、設備授權、自訂範本與人工請求，保留聊天紀錄。'
                '如要讓舊 Token 失效，請另至 HA 撤銷。</p>'
                + form({"confirm_remove": "DELETE"}, [("forget", "確認解除綁定")])
                + '<a href="./#settings">取消</a></details>')
            settings = (prefix + '<p>'+status+'</p>' + unbind
                        + '<details id="diagnostics" '+('open' if self.failure else '')+'>'
                        + '<summary>連線診斷</summary>'+self.diagnostics(csrf)+'</details>')
            out = []
            for room, (rid,key,_,op,until) in self.pending.items():
                if until > time.monotonic() and room in cards and key in self.items:
                    device = self.items[key]
                    confirm = "接手處理"
                    out.append(f'<h3>待處理 · {escape(cards[room]["name"])} ({escape(room[-8:])})</h3>'
                               f'<p>{escape(device.name)} · {escape(device.eid)}</p>'
                               f'<p><strong>{escape(describe(device, op))}</strong></p>'
                               '<small>請先核對設備與連動效果，操作可能影響其他設備。</small>'
                               +form(dict(room=room,rid=rid),[("confirm",confirm),("reject","拒絕")]))
            pending = "".join(out)
            from .appliance_view import permissions
            out = [permissions(self, db, cards, csrf, status)]
            out.append("<details><summary>最近 20 筆紀錄 · UTC</summary>")
            for at,room,eid,op in db.execute("SELECT * FROM ha_audit ORDER BY rowid DESC LIMIT 20"):
                out.append("<p>"+escape(f"{time.strftime('%m-%d %H:%M', time.gmtime(at))} {room[-8:]} {eid} {op}")+"</p>")
            out.append('</details><details><summary>⋮ 授權管理</summary>'
                       +form({}, [("stop","緊急撤銷全部授權")])+'</details></article>')
            equipment = "".join(out)
            if parts is None:
                return settings + pending + equipment
            parts.update(state="已同步" if self.fresh() else "待檢查", pending=pending, equipment=equipment)
            return settings
