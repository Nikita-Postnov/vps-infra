import io
import json
import sqlite3
import tarfile
import tempfile
import unittest
from pathlib import Path
from scripts.backup_coverage import REQUIRED, PREFIX, inspect_archive

class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        db = self.root / 'reminders.db'
        dbconn = sqlite3.connect(db)
        dbconn.execute('create table reminders (id integer)')
        dbconn.commit(); dbconn.close()
        self.db = db.read_bytes()
    def archive(self, missing=(), malformed=(), wrong_prefix=(), duplicate=False):
        dest = self.root / 'archive.tar.gz'
        with tarfile.open(dest, 'w:gz') as tar:
            for n in REQUIRED:
                if n in missing: continue
                payload = self.db if n.endswith('.db') else json.dumps([{'name':'Дом'}]).encode()
                if n in malformed: payload = b'junk'
                name = ('other/Data/' if n in wrong_prefix else PREFIX) + n
                info = tarfile.TarInfo(name);info.size=len(payload)
                tar.addfile(info,io.BytesIO(payload))
        return dest
    def test_complete(self):self.assertEqual(inspect_archive(self.archive()), [])
    def test_missing(self):self.assertTrue(any('map_places.json' in e for e in inspect_archive(self.archive(missing={'map_places.json'}))))
    def test_wrong_dir(self):self.assertTrue(any('notes.json' in e for e in inspect_archive(self.archive(wrong_prefix={'notes.json'}))))
    def test_bad_json(self):self.assertTrue(any('JSON' in e for e in inspect_archive(self.archive(malformed={'notes.json'}))))
    def test_bad_sqlite(self):self.assertTrue(any('SQLite' in e for e in inspect_archive(self.archive(malformed={'reminders.db'}))))
    def test_corrupt_tar(self):
        p=self.root/'bad.tar.gz';p.write_bytes(b'junk')
        with self.assertRaises(tarfile.TarError):inspect_archive(p)
if __name__=='__main__':unittest.main()
