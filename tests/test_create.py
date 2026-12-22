from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/python"))
from hvenvloader import cli, tools


class CreateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name)
        self.root = self.parent / "Widget"
        self.package = self.root / "src/Widget"
        self.args = ["nvhp", "create", "Widget", str(self.parent)]

    def test_unicode_import_name_and_description_produce_valid_toml(self):
        self.assertEqual(cli.main(self.args + ["--package-name", "ツール", "--description", "道具🔧"]), 0)
        config = tomllib.loads((self.root / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(config["project"]["description"], "道具🔧")
        self.assertIn("hpackage.json", config["tool"]["setuptools"]["package-data"]["ツール"])

    def test_force_preserves_python_and_replaces_generated_config(self):
        self.assertEqual(cli.main(self.args), 0)
        code = self.package / "__init__.py"
        code.write_text("VALUE = 42")
        self.assertEqual(cli.main(self.args + ["--force", "--version", "2.0"]), 0)
        self.assertEqual(code.read_text(), "VALUE = 42")
        self.assertIn('version = "2.0"', (self.root / "pyproject.toml").read_text())

    def test_force_refuses_linked_source_and_assets_before_writing(self):
        self.root.mkdir()
        config = self.root / "pyproject.toml"
        config.write_text("original")
        for name in ("src", "src/Widget/otls"):
            with self.subTest(name=name):
                external = self.parent / "external" / name
                (external / "Widget").mkdir(parents=True)
                code = external / "Widget/__init__.py"
                code.write_text("VALUE = 42")
                link = self.root / name
                tools._create_directory_junction(external, link)
                self.assertEqual(cli.main(self.args + ["--force"]), 1)
                self.assertEqual(config.read_text(), "original")
                self.assertEqual(code.read_text(), "VALUE = 42")
                self.assertFalse((external / ".gitkeep").exists())
                self.assertFalse((self.package / "hpackage.json").exists())
                tools._remove_directory_link(link)

    def test_refuses_linked_root_and_non_file_destinations(self):
        external = self.parent / "external"
        external.mkdir()
        tools._create_directory_junction(external, self.root)
        self.assertEqual(cli.main(self.args + ["--force"]), 1)
        self.assertEqual(list(external.iterdir()), [])
        tools._remove_directory_link(self.root)
        (self.root / "README.md").mkdir(parents=True)
        self.assertEqual(cli.main(self.args + ["--force"]), 1)
        self.assertFalse((self.root / "pyproject.toml").exists())

    def test_partial_write_restores_previous_config(self):
        self.assertEqual(cli.main(self.args), 0)
        config = self.root / "pyproject.toml"
        config.write_text("original")
        original_rename = Path.rename

        def fail_json(path, target):
            if target == self.package / "hpackage.json" and path.parent.name.startswith(".create-"):
                raise PermissionError("locked")
            return original_rename(path, target)

        with patch.object(Path, "rename", fail_json):
            self.assertEqual(cli.main(self.args + ["--force"]), 1)
        self.assertEqual(config.read_text(), "original")
        self.assertTrue((self.package / "hpackage.json").is_file())
