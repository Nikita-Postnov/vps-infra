import importlib.util
import io
import json
import sqlite3
import tarfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "backup_verify", Path(__file__).resolve().parents[1] / "ai_ops" / "backup_verify.py"
)
bv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bv)


class BackupVerification(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.now = time.time()
        self.status = self.root / "offsite.json"
        mocks = patch.multiple(
            bv, ROOT=str(self.root), DATA=str(self.root), OFFSITE=str(self.status),
            STATUS=str(self.root / "backup_status.json"), NOW=self.now, fails=[], notes=[]
        )
        mocks.start()
        self.addCleanup(mocks.stop)
        stdout = redirect_stdout(io.StringIO())
        stdout.__enter__()
        self.addCleanup(stdout.__exit__, None, None, None)

    def db(self, table="reminders"):
        p = self.root / "reminders.db"
        with sqlite3.connect(p) as c:
            c.execute(f"CREATE TABLE {table} (id INTEGER)")
        return p

    def archive(self, db):
        p = self.root / "telegram_bot_backup_fixture.tar.gz"
        with tarfile.open(p, "w:gz") as t:
            t.add(db, arcname="telegram_bot/Data/reminders.db")
        return p

    def verify_archive(self):
        bv.check_archive("telegram_bot_backup", 0, [])

    def test_valid_empty_reminders_table(self):
        self.archive(self.db())
        self.verify_archive()
        self.assertFalse(bv.fails)
        self.assertEqual(len(bv.notes), 1)

    def test_corrupt_gzip_footer(self):
        p = self.archive(self.db())
        raw = bytearray(p.read_bytes())
        raw[-8] ^= 0xFF
        p.write_bytes(raw)
        self.verify_archive()
        self.assertTrue(bv.fails)
        self.assertFalse(bv.notes)

    def test_truncated_gzip_footer(self):
        p = self.archive(self.db())
        p.write_bytes(p.read_bytes()[:-4])
        self.verify_archive()
        self.assertTrue(bv.fails)

    def test_missing_table(self):
        p = self.db("unrelated")
        self.assertNotEqual(bv.db_check(p)[0], "ok")
        self.assertEqual(bv.db_check(p, table=None), ("ok", None))
        self.archive(p)
        self.verify_archive()
        self.assertTrue(bv.fails)

    def test_invalid_offsite_status(self):
        for st in ([], None, {"ok": "false", "ts": self.now},
                   {"ok": True, "ts": "yesterday"}, {"ok": True, "ts": float("nan")},
                   {"ok": True, "ts": float("inf")}, {"ok": True, "ts": self.now + 86400},
                   {"ok": True, "ts": True}):
            with self.subTest(st=st):
                bv.fails.clear()
                self.status.write_text(json.dumps(st))
                bv.check_offsite()
                self.assertTrue(bv.fails)

    def test_valid_offsite_and_stale_or_failed_status(self):
        for ok, ts, failure in ((True, self.now, False), (True, self.now - 9*86400, True),
                                (False, self.now, True)):
            with self.subTest(ok=ok, ts=ts):
                bv.fails.clear()
                self.status.write_text(json.dumps({"ok": ok, "ts": ts}))
                bv.check_offsite()
                self.assertEqual(bool(bv.fails), failure)

    def test_main_writes_failed_current_status_on_bad_offsite(self):
        self.status.write_text(json.dumps({"ok": True, "ts": "not-a-number"}))
        with patch.multiple(bv, live_count=lambda: 0, check_daily=lambda _: None,
                            check_archive=lambda *_: None, check_hourly=lambda: None), patch.object(bv, "tg_alert"):
            self.assertEqual(bv.main(), 1)
        self.assertIs(json.loads(Path(bv.STATUS).read_text())["ok"], False)
