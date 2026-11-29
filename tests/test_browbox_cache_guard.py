"""Isolated tests: no VPN, real profile, or systemd access."""
import importlib.util
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "scripts/browbox_cache_guard.py"
spec = importlib.util.spec_from_file_location("guard", SOURCE)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


@unittest.skipUnless(os.geteuid() == 0, "requires root for synthetic UID/GID")
class CacheGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name) / "profile"
        self.directory.mkdir()
        os.chown(self.directory, 65534, 0)
        self.directory.chmod(0o2730)
        self.cache = self.directory / "browbox-cache.db"

    def make(self, path=None, owner=65534, group=65534, mode=0o660):
        path = self.cache if path is None else path
        path.write_bytes(b"synthetic cache")
        os.chown(path, owner, group)
        path.chmod(mode)
        return path

    def repair(self):
        guard.repair_cache(str(self.directory))

    def test_repairs_group_preserves_inode_content_mode_owner(self):
        self.make()
        before = self.cache.stat()
        self.repair()
        after = self.cache.stat()
        self.assertEqual((after.st_uid, after.st_gid), (65534, 0))
        self.assertEqual(stat.S_IMODE(after.st_mode), 0o660)
        self.assertEqual(before.st_ino, after.st_ino)
        self.assertEqual(self.cache.read_bytes(), b"synthetic cache")
        self.repair()

    def test_missing_is_not_created(self):
        self.repair()
        self.assertFalse(self.cache.exists())

    def test_refuses_symlink(self):
        target = self.make(self.directory / "unrelated")
        self.cache.symlink_to(target)
        with self.assertRaises(PermissionError):
            self.repair()
        self.assertEqual(target.stat().st_gid, 65534)

    def test_refuses_hardlink(self):
        target = self.make(self.directory / "unrelated")
        os.link(target, self.cache)
        with self.assertRaises(PermissionError):
            self.repair()
        self.assertEqual(target.stat().st_gid, 65534)

    def test_refuses_wrong_mode_before_mutating_any_file(self):
        self.make()
        self.make(self.directory / "browbox-cache.db-wal", mode=0o644)
        with self.assertRaises(PermissionError):
            self.repair()
        self.assertEqual(self.cache.stat().st_gid, 65534)

    def test_refuses_wrong_owner(self):
        self.make(owner=0)
        with self.assertRaises(PermissionError):
            self.repair()

    def test_refuses_symlink_directory(self):
        link = Path(self.tmp.name) / "link"
        link.symlink_to(self.directory, target_is_directory=True)
        with self.assertRaises(OSError):
            guard.repair_cache(str(link))

    def test_repairs_sidecars(self):
        for suffix in guard.SUFFIXES:
            self.make(self.directory / ("browbox-cache.db" + suffix))
        self.repair()
        for suffix in guard.SUFFIXES:
            self.assertEqual((self.directory / ("browbox-cache.db" + suffix)).stat().st_gid, 0)


class LaunchTests(unittest.TestCase):
    def test_guard_before_exec(self):
        with patch.object(sys, "argv", ["browbox", *guard.RUN_ARGS]), \
             patch.object(os, "geteuid", return_value=0), \
             patch.object(guard, "repair_cache") as repair, \
             patch.object(os, "execv") as execute:
            guard.main()
            repair.assert_called_once_with(os.path.dirname(guard.CONFIG))
            execute.assert_called_once_with(guard.REAL, [guard.REAL, *guard.RUN_ARGS])

    def test_unknown_root_run_is_blocked(self):
        with patch.object(sys, "argv", ["browbox", "run"]), \
             patch.object(os, "geteuid", return_value=0), \
             patch.object(os, "execv") as execute:
            self.assertEqual(guard.main(), 1)
            execute.assert_not_called()

    def test_failed_guard_does_not_launch(self):
        with patch.object(sys, "argv", ["browbox", *guard.RUN_ARGS]), \
             patch.object(os, "geteuid", return_value=0), \
             patch.object(guard, "repair_cache", side_effect=PermissionError), \
             patch.object(os, "execv") as execute:
            self.assertEqual(guard.main(), 1)
            execute.assert_not_called()

    def test_non_run_command_passes_through(self):
        with patch.object(sys, "argv", ["browbox", "version"]), \
             patch.object(os, "geteuid", return_value=0), \
             patch.object(guard, "repair_cache") as repair, \
             patch.object(os, "execv") as execute:
            guard.main()
            repair.assert_not_called()
            execute.assert_called_once_with(guard.REAL, [guard.REAL, "version"])


if __name__ == "__main__":
    unittest.main()
