import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/python"))
from hvenvloader import tools


class ExportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "Widget/src/Widget"
        self.output = self.root / "dist"
        self.source.mkdir(parents=True)
        (self.source / "__init__.py").write_text("original")
        (self.source / "hpackage.json").write_text("{}")
        (self.source / "otls").mkdir()
        (self.source / "otls/asset.hda").touch()

    def test_refuses_to_overwrite_source_or_ancestors_before_writing_json(self):
        for target in (self.root, self.source.parent, self.source, self.source / "dist"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                tools.export_nvhp(self.source, target, overwrite=True)
            self.assertFalse((target / "Widget.json").exists())
            self.assertEqual((self.source / "__init__.py").read_text(), "original")
        self.assertFalse((self.source / "dist").exists())

    def test_dot_resolves_package_name_and_preserves_unrelated_files(self):
        self.output.mkdir()
        keep = self.output / "keep.txt"
        keep.touch()
        old = os.getcwd()
        try:
            os.chdir(self.source)
            result = tools.export_nvhp(".", self.output, overwrite=True)
        finally:
            os.chdir(old)
        self.assertTrue(keep.is_file())
        self.assertEqual(result["package_json"], self.output / "Widget.json")
        self.assertTrue((self.output / "Widget/scripts/python/Widget/__init__.py").is_file())
        self.assertTrue((self.output / "Widget/otls/asset.hda").is_file())

    def test_refuses_unknown_or_linked_output_even_with_force(self):
        for target in (self.output / "Widget", self.output / "Widget.json"):
            target.mkdir(parents=True)
            with self.assertRaises(ValueError):
                tools.export_nvhp(self.source, self.output, overwrite=True)
            target.rmdir()
        tools._create_directory_junction(self.source, self.output / "Widget")
        with self.assertRaises(ValueError):
            tools.export_nvhp(self.source, self.output, overwrite=True)
        self.assertTrue((self.source / "__init__.py").is_file())

    def test_replace_and_rollback(self):
        result = tools.export_nvhp(self.source, self.output)
        with self.assertRaises(FileExistsError):
            tools.export_nvhp(self.source, self.output)
        (self.source / "__init__.py").write_text("updated")
        (self.source / "hpackage.json").write_text('{"new":true}')
        (self.source / "otls/asset.hda").unlink()
        original_rename = Path.rename

        def fail_json(path, target):
            if path.name == "Widget.json" and target == result["package_json"]:
                raise PermissionError("locked")
            return original_rename(path, target)

        with patch.object(Path, "rename", fail_json), self.assertRaises(PermissionError):
            tools.export_nvhp(self.source, self.output, overwrite=True)
        with patch.object(tools.shutil, "copytree", side_effect=OSError), self.assertRaises(OSError):
            tools.export_nvhp(self.source, self.output, overwrite=True)
        self.assertEqual(result["package_json"].read_text(), "{}")
        self.assertEqual((result["python_package_dir"] / "__init__.py").read_text(), "original")
        self.assertTrue((self.output / "Widget/otls/asset.hda").is_file())
        tools.export_nvhp(self.source, self.output, overwrite=True)
        self.assertEqual(result["package_json"].read_text(), '{"new":true}')
        self.assertFalse((self.output / "Widget/otls/asset.hda").exists())
        self.assertEqual(set(self.output.iterdir()), {result["package_dir"], result["package_json"]})
