import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from server.mcp import Probe
from server.vault import Vault, package, unpack
from migration.history import prepare
from cryptography.exceptions import InvalidTag


class VaultTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = root = Path(temp.name)
        self.v = Vault(root/"vault",root,None)
        probe = Probe(root/"session.db",archive=root/"history.sqlite")
        probe.db.close()
        self.files = {"nakul/endpoint.json":json.dumps(dict(host="test.invalid",route="/mcp/"+"x"*43)).encode(),
                      "nakul/grant.json":b'{"end":0}',
                      "nakul/history.sqlite":(root/"history.sqlite").read_bytes()}
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        prepare(self.files,self.db)

    def stage(self):
        self.files["messages.sqlite"] = self.db.serialize()
        blob = package(self.files,self.v.public)
        self.v.approved = hashlib.sha256(blob).hexdigest()
        path = self.path/(self.v.approved+".sealed")
        path.write_bytes(blob)
        return path

    def test_restart_without_source(self):
        self.assertIsNone(self.v.restore())
        path = self.stage()
        self.assertEqual(self.v.restore()["residents"],1)
        path.unlink()
        self.assertEqual(Vault(self.v.root,self.path,self.v.approved).restore()["grants"],0)
        self.assertEqual((self.v.root/"recipient.pem").stat().st_mode & 0o777,0o600)

    def test_open_approved_bundle_in_memory(self):
        self.stage()
        self.assertEqual(self.v.load_approved(),self.files)
        self.assertEqual({p.suffix for p in self.v.root.iterdir() if p.is_file()},
                         {".pem", ".sealed"})

    def test_wrong_key_and_tamper(self):
        path = self.stage()
        other = Vault(self.path/"other",self.path,self.v.approved)
        with self.assertRaises(ValueError):
            other.restore()
        data = path.read_bytes()
        bad = data[:-1] + bytes([data[-1]^1])
        with self.assertRaises(InvalidTag):
            unpack(bad,self.v.private)
        path.write_bytes(bad)
        with self.assertRaises(ValueError):
            self.v.restore()
        self.assertFalse((self.v.root/path.name).exists())

    def test_no_outbox(self):
        self.db.execute("INSERT INTO messages(id,room,body) VALUES ('new','direct:nakul','synthetic')")
        self.db.commit()
        self.stage()
        with self.assertRaises(ValueError):
            self.v.restore()
