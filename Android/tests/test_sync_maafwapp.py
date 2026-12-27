import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sync_maafwapp as sync  # noqa: E402


class SyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.android = Path(tmp.name)
        self.upstream = self.android / "MaaFwApp"
        self.upstream.mkdir()
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        self.setup = self.upstream / "scripts/setup_maa_framework.py"
        self.setup.parent.mkdir()
        self.setup.write_bytes(b"MIN_VERSION = (6, 0, 0)\n")
        self.source = self.upstream / "config"
        self.source.write_bytes(b"width=1280\n")
        self.old = self.commit()
        self.source.write_bytes(b"width=720\n")
        self.patch = self.android / "patches/maafwapp-maalysk.patch"
        self.patch.parent.mkdir()
        self.original = b"# Aliothmoon/MaaFwApp " + self.old + b"\n" + self.git("diff")
        self.patch.write_bytes(self.original)
        self.source.write_bytes(b"width=1280\n")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.upstream), *args])

    def commit(self):
        self.git("add", ".")
        self.git("-c", "user.name=test", "-c", "user.email=test@example.org",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD").strip()

    def test_refresh_and_repeat_preserve_staging(self):
        self.setup.write_bytes(b"MIN_VERSION = (6, 0, 0)  # updated\n")
        new = self.commit()
        self.source.write_bytes(b"local edit\n")
        self.git("add", "config")
        staged = self.git("diff", "--cached")
        self.assertTrue(sync.sync(self.android))
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), new)
        self.assertIn(new, self.patch.read_bytes())
        self.assertEqual(self.git("diff", "--cached"), staged)
        self.assertFalse(sync.sync(self.android))

    def test_conflict_preserves_patch(self):
        self.source.write_bytes(b"width=1920\n")
        self.commit()
        with self.assertRaises(subprocess.CalledProcessError):
            sync.sync(self.android)
        self.assertEqual(self.git("status", "--porcelain"), b"")
        self.assertEqual(self.patch.read_bytes(), self.original)

    def test_incompatible_minimum(self):
        self.setup.write_bytes(b"MIN_VERSION = (99, 0, 0)\n")
        self.commit()
        with self.assertRaisesRegex(ValueError, "99.0.0"):
            sync.sync(self.android)
        self.assertEqual(self.git("status", "--porcelain"), b"")

    def test_unknown_minimum_fails_closed(self):
        with self.assertRaises(ValueError):
            sync.minimum_version("MIN_VERSION = get_version()")
