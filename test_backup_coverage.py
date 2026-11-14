import io
import tarfile
import tempfile
import unittest
from pathlib import Path

from scripts.backup_coverage import REQUIRED, inspect_archive


class BackupCoverageTests(unittest.TestCase):
    def make_archive(self, names):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / "test.tar.gz"
        with tarfile.open(path, "w:gz") as archive:
            for name in names:
                data = b"test"
                member = tarfile.TarInfo("telegram_bot/Data/" + name)
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
        return path

    def test_complete_archive(self):
        archive = self.make_archive(REQUIRED)
        self.assertEqual(inspect_archive(archive), [])

    def test_missing_map_places(self):
        archive = self.make_archive(
            [name for name in REQUIRED if name != "map_places.json"]
        )
        self.assertEqual(inspect_archive(archive), ["map_places.json"])

    def test_unrelated_files_do_not_satisfy_required(self):
        archive = self.make_archive(["random.json"])
        self.assertEqual(set(inspect_archive(archive)), set(REQUIRED))


if __name__ == "__main__":
    unittest.main()
