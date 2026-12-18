import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from server.mcp import Probe
from server.bridge import Relay
from migration.history import prepare


class History(unittest.TestCase):
    def test_no_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = Probe(root/"session.db",archive=root/"history.sqlite")
            db = src.db
            db.execute("INSERT INTO subs VALUES('https://chatgpt.com/test','sid',x'01',9999999999)")
            for mid,kind in (("1","chat"),("2","group")):
                db.execute("INSERT INTO msg VALUES(?, 'test', NULL)",(mid,))
                db.execute("INSERT INTO kinds VALUES(?,?)",(mid,kind))
                db.execute("INSERT INTO trace VALUES('2026-01-01T00:00:00Z','created_chat',?)",(mid,))
            db.close()
            files = {"nakul/endpoint.json":json.dumps(dict(host="test.invalid",route="/mcp/"+"x"*43)),
                     "nakul/grant.json":b"{}",
                     "nakul/history.sqlite":(root/"history.sqlite").read_bytes(),
                     "nakul/legacy/t/session.db":(root/"session.db").read_bytes()}
            target = sqlite3.connect(root/"store.sqlite")
            try:
                stats = prepare(files,target)
                self.assertEqual(stats["sent"],1)
                self.assertEqual(stats["excluded_group_jobs"],1)
                with self.assertRaises(sqlite3.OperationalError):
                    prepare(files,target)
                with target:
                    target.execute("DELETE FROM dispatch")
                delivery = Mock()
                Relay(root/"store.sqlite",root/"session.db","direct:nakul",delivery).tick()
                delivery.assert_not_called()
            finally:
                target.close()
