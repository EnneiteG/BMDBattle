"""Portable packaging tests: no game files, bpy or archived test results."""
from pathlib import Path
import re
import shutil
import tempfile
import unittest
import zipfile

from tools import build_extension as package


class DistributionTests(unittest.TestCase):
    def setUp(self):
        scratch = package.ROOT / ".test-tmp"
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)

    def test_build_reproduces_every_source_member_in_fresh_locations(self):
        source = package.sources(package.SOURCE)
        a = package.build(output=self.work / "a")
        b = package.build(output=self.work / "b")
        self.assertEqual(a.read_bytes(), b.read_bytes())
        with zipfile.ZipFile(a) as z:
            self.assertEqual(set(z.namelist()), set(source))
            self.assertEqual(len(z.namelist()), len(source))
            self.assertIn("blender_manifest.toml", z.namelist())
            for name, data in source.items():
                self.assertEqual(z.read(name), data)
        self.assertEqual(package.build(output=self.work / "a"), a)

    def test_game_resource_is_refused_not_silently_distributed(self):
        source = self.work / "source"
        shutil.copytree(package.SOURCE, source, ignore=shutil.ignore_patterns("__pycache__"))
        (source / "bmd" / "example.bmd").write_bytes(b"synthetic unwanted resource")
        with self.assertRaisesRegex(ValueError, "Unexpected extension file"):
            package.build(source=source, output=self.work / "dist")
        self.assertFalse((self.work / "dist").exists())

    def test_version_disagreement_and_existing_archive_are_preserved(self):
        files = package.sources(package.SOURCE)
        files["metadata.py"] = re.sub(rb"ADDON_VERSION = [^\r\n]+",
                                      b"ADDON_VERSION = (999, 0, 0)", files["metadata.py"])
        with self.assertRaisesRegex(ValueError, "Manifest and metadata disagree"):
            package.validate(files)
        archive = package.build(output=self.work / "dist")
        archive.write_bytes(b"existing user artifact")
        with self.assertRaises(FileExistsError):
            package.build(output=self.work / "dist")
        self.assertEqual(archive.read_bytes(), b"existing user artifact")


if __name__ == "__main__":
    unittest.main()
