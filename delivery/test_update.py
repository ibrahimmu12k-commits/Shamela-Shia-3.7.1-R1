"""Run from the patched source tree on a temporary simulated installation."""
from pathlib import Path
import unittest, tempfile, hashlib, shutil
from unittest.mock import patch
import update


class Upgrade(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(prefix="مكتبة ")
        self.addCleanup(d.cleanup)
        self.root = Path(d.name) / "target"
        self.pkg = Path(d.name) / "package"
        import build

        build.build(self.pkg)
        self.files = update.manifest(self.pkg)
        for rel, entry in self.files.items():
            if entry["old"]:
                path = self.root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(build.original(rel))
        for rel in [
            "shamela.exe",
            "database/user/data.db",
            "database/store/page/fixture",
            "database/book/fixture",
            "pdf/user.pdf",
            "database/abl/bridge.db",
            "other.py",
        ]:
            path = self.root / rel
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b"isolated-fixture")
        self.before = self.snapshot()

    def snapshot(self):
        return {
            p.relative_to(self.root).as_posix(): update.digest(p)
            for p in self.root.rglob("*")
            if p.is_file()
        }

    def test_T21_update_and_rollback(self):
        update.install(self.root, self.pkg)
        for k, v in self.before.items():
            if k not in self.files:
                self.assertEqual(update.digest(self.root / k), v)
        for k, e in self.files.items():
            self.assertEqual(update.digest(self.root / k), e["new"])
        update.rollback(self.root, self.pkg)
        self.assertEqual(self.before, self.snapshot())

    def test_T21_write_failure(self):
        old = update.atomic

        def fail(path, data):
            if path.name == "ui_cloud.py":
                raise OSError("ENOSPC")
            old(path, data)

        with patch.object(update, "atomic", fail), self.assertRaises(OSError):
            update.install(self.root, self.pkg)
        self.assertEqual(self.before, self.snapshot())

    def test_T21_changed_payload_or_install(self):
        file = next(k for k, e in self.files.items() if e["old"])
        (self.root / file).write_bytes(b"owner changes")
        with self.assertRaises(ValueError):
            update.install(self.root, self.pkg)
        self.assertEqual((self.root / file).read_bytes(), b"owner changes")
        (self.root / file).write_bytes(__import__("build").original(file))
        (self.pkg / "payload" / file).write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            update.install(self.root, self.pkg)
        self.assertEqual(self.before, self.snapshot())

    def test_T21_rollback_conflict(self):
        update.install(self.root, self.pkg)
        file = next(k for k, e in self.files.items() if not e["old"])
        (self.root / file).write_bytes(b"user change")
        before = self.snapshot()
        with self.assertRaises(ValueError):
            update.rollback(self.root, self.pkg)
        self.assertEqual(before, self.snapshot())


if __name__ == "__main__":
    unittest.main(verbosity=2)
