import ssl
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.exceptions import InvalidTag, InvalidKey
from server.home import session
from server.home_secrets import HomeSecrets, endpoint

OWNER = "a"*32
PASSWORD = "temporary-test-value"
TOKEN = "nonproduction_"*16
HOST = "ha.invalid:8123"


class SecretTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = HomeSecrets(self.root, OWNER, HOST)

    def seed(self):
        self.store.create(TOKEN, PASSWORD, PASSWORD)

    def test_private_auto_open_and_verifier(self):
        self.seed()
        self.assertEqual(len(list(self.root.iterdir())), 2)
        for p in self.root.iterdir():
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(TOKEN.encode(), p.read_bytes())
            self.assertNotIn(PASSWORD.encode(), p.read_bytes())
        reboot = HomeSecrets(self.root, OWNER, HOST)
        self.assertEqual(reboot.token(), TOKEN)
        reboot.verify(PASSWORD)
        self.assertRaises(InvalidKey,reboot.verify,"wrong"*6)

    def test_tamper(self):
        self.seed()
        data = bytearray(self.store.path.read_bytes())
        data[-1] ^= 1
        self.store.path.write_bytes(data)
        self.assertRaises(InvalidTag,self.store.token)

    def test_binding(self):
        self.seed()
        for owner,host in [(OWNER,"example.invalid"),("b"*32,HOST)]:
            other = HomeSecrets(self.root, owner, host)
            self.assertRaises(InvalidTag,other.token)

    def test_no_silent_rekey_or_overwrite(self):
        self.seed()
        self.assertRaises(ValueError,self.seed)
        self.store.key.unlink()
        self.assertRaises(FileNotFoundError,self.store.token)
        self.assertRaises(ValueError,self.seed)
        self.assertFalse(self.store.key.exists())

    def test_reject_untrusted_file(self):
        self.seed()
        self.store.key.chmod(0o644)
        self.assertRaises(PermissionError,self.store.token)
        self.store.key.unlink()
        self.store.key.symlink_to(self.store.path)
        self.assertRaises(OSError,self.store.token)

    def test_no_plaintext_or_redirect_destination(self):
        for host in ("ws://invalid","x/path","someone@ha.test","a:65536","a:0","host?foo","x#foo"):
            self.assertRaises(ValueError,endpoint,host)
        with patch("server.home.connect") as connect:
            with self.assertRaises(PermissionError):
                with session(TOKEN,"ws://test.invalid"):
                    self.fail()
            connect.assert_not_called()
            connect.side_effect=ssl.SSLCertVerificationError()
            with self.assertRaises(ssl.SSLCertVerificationError):
                with session(TOKEN, self.store.url):
                    self.fail()
            self.assertEqual(connect.call_count,1)
            ctx = connect.call_args.kwargs["ssl"]
            self.assertTrue(ctx.check_hostname)
            self.assertEqual(ctx.verify_mode,ssl.CERT_REQUIRED)

    def test_mismatch_writes_nothing(self):
        self.assertRaises(ValueError,self.store.create,TOKEN,PASSWORD,"bad")
        self.assertTrue(self.store.empty())
