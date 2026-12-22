import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


MODULE_ROOT = Path(__file__).parents[1] / "scripts" / "python"
sys.path.insert(0, str(MODULE_ROOT))

from hvenvloader import tools


class LocalPackageManagementTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        temporary_root = Path(self.temporary_directory.name)
        self.project_root = temporary_root / "project"
        self.project_root.mkdir()
        self.source_dir = temporary_root / "source" / "SomePackage"
        self.source_dir.mkdir(parents=True)
        self.source_json = self.source_dir / "SomePackage.json"
        self.package_json_text = json.dumps(
            {
                "env": [
                    {
                        "SOMEPACKAGE": "$HOUDINI_PACKAGE_PATH/SomePackage",
                    }
                ],
                "path": "$SOMEPACKAGE",
            },
            indent=4,
        ) + "\n"
        self.source_json.write_text(self.package_json_text, encoding="utf-8")

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_detect_json_prioritizes_package_name_then_hpackage(self):
        (self.source_dir / "another.json").write_text("{}\n", encoding="utf-8")
        (self.source_dir / "hpackage.json").write_text("{}\n", encoding="utf-8")

        detected = tools.detect_houdini_package_jsons(self.source_dir)

        self.assertEqual(detected[0], self.source_json)
        self.assertEqual(detected[1], self.source_dir / "hpackage.json")

    def test_copy_install_update_and_remove(self):
        (self.source_dir / "old.txt").write_text("old", encoding="utf-8")

        result = tools.install_local_houdini_package(
            self.project_root,
            self.source_dir,
            self.source_json,
            directory_mode="copy",
        )

        self.assertEqual(
            result["package_json"].read_text(encoding="utf-8"),
            self.package_json_text,
        )
        self.assertTrue((result["package_dir"] / "old.txt").is_file())
        self.assertTrue(tools.local_package_status(
            self.project_root, "SomePackage"
        )["managed"])

        (self.source_dir / "old.txt").unlink()
        (self.source_dir / "new.txt").write_text("new", encoding="utf-8")
        tools.install_local_houdini_package(
            self.project_root,
            self.source_dir,
            self.source_json,
            directory_mode="copy",
            replace=True,
        )

        self.assertFalse((result["package_dir"] / "old.txt").exists())
        self.assertTrue((result["package_dir"] / "new.txt").is_file())

        tools.remove_local_houdini_package(self.project_root, "SomePackage")

        self.assertFalse(result["package_dir"].exists())
        self.assertFalse(result["package_json"].exists())
        self.assertFalse(
            tools._local_package_state_path(self.project_root).exists()
        )

    @unittest.skipUnless(os.name == "nt", "Windows case-insensitive path lookup")
    def test_copy_cannot_alias_none_mode_or_hide_a_legacy_duplicate(self):
        result = tools.install_local_houdini_package(
            self.project_root, self.source_dir, self.source_json, directory_mode="copy"
        )
        with self.assertRaisesRegex(ValueError, "conflicts"):
            tools.install_local_houdini_package(
                self.project_root, self.source_dir, self.source_json,
                package_name="somepackage", directory_mode="none", replace=True
            )
        state = tools._read_local_package_state(self.project_root)
        self.assertEqual(list(state["packages"]), ["SomePackage"])
        state["packages"]["somepackage"] = {"directory_mode": "none"}
        tools._write_local_package_state(self.project_root, state)
        with self.assertRaisesRegex(ValueError, "conflicts"):
            tools.remove_local_houdini_package(self.project_root, "SomePackage", force=True)
        self.assertTrue(result["package_dir"].is_dir())
        self.assertTrue(result["package_json"].is_file())

    def _install_copy(self):
        return tools.install_local_houdini_package(
            self.project_root, self.source_dir, self.source_json, directory_mode="copy", replace=True
        )["package_dir"]

    def test_changed_copy_is_never_removed_or_replaced_even_with_force(self):
        (self.source_dir / "scripts").mkdir()
        (self.source_dir / "scripts/tool.py").write_text("original")
        installed = self._install_copy()
        edited = installed / "scripts/tool.py"
        edited.write_text("new code")
        with self.assertRaisesRegex(ValueError, "differs"):
            self._install_copy()
        with self.assertRaisesRegex(ValueError, "differs"):
            tools.remove_local_houdini_package(self.project_root, "SomePackage", force=True)
        self.assertEqual(edited.read_text(), "new code")
        self.assertTrue(tools.local_package_status(self.project_root, "SomePackage")["managed"])
        edited.write_text("original")
        cache = installed / "scripts/__pycache__"
        cache.mkdir()
        (cache / "tool.cpython-313.pyc").touch()
        tools.remove_local_houdini_package(self.project_root, "SomePackage")
        self.assertFalse(installed.exists())

    @unittest.skipUnless(os.name == "nt", "Windows volume ID width")
    def test_windows_identity_is_stable_between_python_versions(self):
        with patch.object(Path, "stat") as info:
            info.return_value.st_dev = 0x123456789a
            info.return_value.st_ino = 42
            identity = tools._copy_identity(self.project_root)
            info.return_value.st_dev = 0x3456789a
            self.assertEqual(tools._copy_identity(self.project_root), identity)

    def test_replaced_directory_and_new_links_are_protected(self):
        installed = self._install_copy()
        link = installed / "external"
        tools._create_directory_junction(self.source_dir, link)
        with self.assertRaisesRegex(ValueError, "linked path"):
            tools.remove_local_houdini_package(self.project_root, "SomePackage")
        tools._remove_directory_link(link)
        installed.rename(installed.with_name("old"))
        self.source_dir.rename(installed)
        marker = installed / "keep.py"
        marker.touch()
        with self.assertRaisesRegex(ValueError, "replaced|differs"):
            tools.remove_local_houdini_package(self.project_root, "SomePackage", force=True)
        self.assertTrue(marker.exists())

    def test_legacy_copy_requires_a_match_to_the_original_source(self):
        (self.source_dir / ".git").mkdir()
        installed = self._install_copy()
        state = tools._read_local_package_state(self.project_root)
        record = state["packages"]["SomePackage"]
        del record["copy_sha256"]
        record.pop("copy_identity", None)
        tools._write_local_package_state(self.project_root, state)
        extra = installed / "new.hda"
        extra.touch()
        with self.assertRaisesRegex(ValueError, "differs"):
            tools.remove_local_houdini_package(self.project_root, "SomePackage")
        extra.unlink()
        tools.remove_local_houdini_package(self.project_root, "SomePackage")
        self.assertFalse(installed.exists())

    def test_none_mode_uses_and_preserves_existing_directory(self):
        installed_dir = self.project_root / "packages" / "SomePackage"
        installed_dir.mkdir(parents=True)
        marker = installed_dir / "keep.txt"
        marker.write_text("keep", encoding="utf-8")

        tools.install_local_houdini_package(
            self.project_root,
            installed_dir,
            self.source_json,
            directory_mode="none",
        )
        tools.remove_local_houdini_package(self.project_root, "SomePackage")

        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")
        self.assertFalse(
            (self.project_root / "packages" / "SomePackage.json").exists()
        )

    def test_none_mode_requires_existing_package_directory(self):
        with self.assertRaisesRegex(ValueError, "requires an existing package directory"):
            tools.install_local_houdini_package(
                self.project_root,
                self.source_dir,
                self.source_json,
                directory_mode="none",
            )

    def test_install_refuses_to_replace_unmanaged_directory_by_default(self):
        installed_dir = self.project_root / "packages" / "SomePackage"
        installed_dir.mkdir(parents=True)

        with self.assertRaises(FileExistsError):
            tools.install_local_houdini_package(
                self.project_root,
                self.source_dir,
                self.source_json,
                directory_mode="copy",
            )

        self.assertTrue(installed_dir.is_dir())

    def test_remove_detects_modified_installed_json(self):
        installed_dir = self.project_root / "packages" / "SomePackage"
        installed_dir.mkdir(parents=True)
        tools.install_local_houdini_package(
            self.project_root,
            installed_dir,
            self.source_json,
            directory_mode="none",
        )
        installed_json = self.project_root / "packages" / "SomePackage.json"
        installed_json.write_text('{"modified": true}\n', encoding="utf-8")

        with self.assertRaisesRegex(RuntimeError, "modified after installation"):
            tools.remove_local_houdini_package(self.project_root, "SomePackage")

        tools.remove_local_houdini_package(
            self.project_root, "SomePackage", force=True
        )
        self.assertTrue(installed_dir.is_dir())
        self.assertFalse(installed_json.exists())

    def test_replace_cannot_delete_source_inside_destination_or_via_junction(self):
        parent = self.project_root / "packages" / "SomePackage"
        source = parent / "src"
        source.mkdir(parents=True)
        marker = source / "keep"
        marker.touch()
        alias = self.project_root / "alias"
        tools._create_directory_junction(source, alias)
        for directory in (source, alias):
            for mode in ("junction", "copy"):
                with self.subTest(directory=directory, mode=mode), self.assertRaises(ValueError):
                    tools.install_local_houdini_package(
                        self.project_root, directory, self.source_json, directory_mode=mode, replace=True
                    )
                self.assertTrue(marker.is_file())

    def test_replace_rolls_back_directory_and_json_when_record_cannot_be_written(self):
        marker = self.source_dir / "original"
        marker.touch()
        installed = tools.install_local_houdini_package(
            self.project_root, self.source_dir, self.source_json, directory_mode="copy"
        )
        marker.unlink()
        self.source_json.write_text("{}")
        with patch.object(tools, "_write_local_package_state", side_effect=OSError), self.assertRaises(OSError):
            tools.install_local_houdini_package(
                self.project_root, self.source_dir, self.source_json, directory_mode="junction", replace=True
            )
        self.assertTrue((installed["package_dir"] / "original").is_file())
        self.assertEqual(installed["package_json"].read_text(), self.package_json_text)
        self.assertTrue(self.source_dir.is_dir())

    def test_remove_restores_package_if_record_update_fails(self):
        for mode in ("copy", "junction"):
            with self.subTest(mode=mode):
                installed = tools.install_local_houdini_package(
                    self.project_root, self.source_dir, self.source_json, directory_mode=mode
                )
                with patch.object(tools, "_write_local_package_state", side_effect=OSError):
                    with self.assertRaises(OSError):
                        tools.remove_local_houdini_package(self.project_root, "SomePackage")
                self.assertTrue(installed["package_dir"].is_dir())
                self.assertEqual(installed["package_json"].read_text(), self.package_json_text)
                self.assertTrue(tools.local_package_status(self.project_root, "SomePackage")["managed"])
                tools.remove_local_houdini_package(self.project_root, "SomePackage")
                self.assertTrue(self.source_json.is_file())

    def test_package_parent_redirect_cannot_delete_originals(self):
        source_json = self.source_dir.parent / self.source_json.name
        self.source_json.rename(source_json)
        installed = tools.install_local_houdini_package(
            self.project_root, self.source_dir, source_json, directory_mode="copy"
        )
        packages = installed["packages_dir"]
        packages.rename(packages.with_name("old"))
        tools._create_directory_junction(self.source_dir.parent, packages)
        with self.assertRaisesRegex(ValueError, "changed location"):
            tools.remove_local_houdini_package(self.project_root, "SomePackage", force=True)
        self.assertTrue(self.source_dir.is_dir())
        self.assertTrue(source_json.is_file())

    def test_legacy_shared_package_can_be_confirmed_updated_and_removed(self):
        shared = self.project_root.parent / "shared"
        shared.mkdir()
        tools._create_directory_junction(shared, self.project_root / "packages")
        installed = self._install_copy()
        state = tools._read_local_package_state(self.project_root)
        record = state["packages"]["SomePackage"]
        for key in ("packages_link_target", "copy_sha256", "copy_identity"):
            del record[key]
        tools._write_local_package_state(self.project_root, state)
        status = tools.local_package_status(self.project_root, "SomePackage")
        self.assertEqual(status["unconfirmed_target"], shared.resolve())
        with self.assertRaisesRegex(ValueError, "Confirm Location"):
            tools.remove_local_houdini_package(self.project_root, "SomePackage")
        with self.assertRaisesRegex(ValueError, "Confirm Location"):
            self._install_copy()
        with self.assertRaisesRegex(ValueError, "changed"):
            tools.confirm_local_package_location(self.project_root, "SomePackage", self.source_dir)
        installed_json = shared / self.source_json.name
        installed_json.write_text("{}")
        with self.assertRaisesRegex(ValueError, "verify"):
            tools.confirm_local_package_location(self.project_root, "SomePackage", shared.resolve())
        self.assertEqual(tools._read_local_package_state(self.project_root), state)
        installed_json.write_text(self.package_json_text)
        tools.confirm_local_package_location(self.project_root, "SomePackage", status["unconfirmed_target"])
        self.assertIsNone(tools.local_package_status(self.project_root, "SomePackage")["unconfirmed_target"])
        self.assertTrue(installed.is_dir())
        (self.source_dir / "updated").touch()
        self._install_copy()
        self.assertTrue((installed / "updated").is_file())
        tools.remove_local_houdini_package(self.project_root, "SomePackage")
        self.assertEqual(list(shared.iterdir()), [])

    def test_new_installation_cannot_be_rebound_as_legacy(self):
        self._install_copy()
        packages = self.project_root / "packages"
        shared = packages.with_name("moved")
        packages.rename(shared)
        tools._create_directory_junction(shared, packages)
        with self.assertRaises(ValueError):
            tools.confirm_local_package_location(self.project_root, "SomePackage", shared.resolve())
        self.assertTrue((shared / "SomePackage").is_dir())

    def test_intentionally_linked_packages_directory_is_supported(self):
        shared = self.project_root.parent / "shared"
        shared.mkdir()
        tools._create_directory_junction(shared, self.project_root / "packages")
        tools.install_local_houdini_package(
            self.project_root, self.source_dir, self.source_json, directory_mode="copy"
        )
        self.assertTrue((shared / "SomePackage.json").is_file())
        tools.remove_local_houdini_package(self.project_root, "SomePackage")
        self.assertEqual(list(shared.iterdir()), [])
        self.assertTrue(self.source_json.is_file())

    def test_existing_source_json_cannot_be_claimed_as_a_copy(self):
        packages = self.project_root / "packages"
        packages.mkdir()
        original = packages / "SomePackage.json"
        self.source_json.rename(original)
        with self.assertRaisesRegex(ValueError, "original package JSON"):
            tools.install_local_houdini_package(self.project_root, self.source_dir, original, replace=True)
        self.assertTrue(original.is_file())
        self.assertFalse(tools._local_package_state_path(self.project_root).exists())

    def test_moved_source_leaves_a_removable_managed_link(self):
        result = tools.install_local_houdini_package(
            self.project_root, self.source_dir, self.source_json
        )
        moved = self.source_dir.with_name("moved")
        self.source_dir.rename(moved)
        status = tools.local_package_status(self.project_root, "SomePackage")
        self.assertIn(status["directory_state"], ("junction", "symlink"))
        self.assertEqual(status["link_target"], self.source_dir.resolve())
        with self.assertRaises(FileExistsError):
            tools.install_local_houdini_package(
                self.project_root, moved, moved / self.source_json.name
            )
        tools.remove_local_houdini_package(self.project_root, "SomePackage")
        self.assertFalse(os.path.lexists(result["package_dir"]))
        self.assertTrue((moved / self.source_json.name).is_file())

    def test_junction_install_and_remove_preserves_source(self):
        result = tools.install_local_houdini_package(
            self.project_root,
            self.source_dir,
            self.source_json,
            directory_mode="junction",
        )

        self.assertTrue(tools._is_directory_link(result["package_dir"]))
        self.assertEqual(result["package_dir"].resolve(), self.source_dir.resolve())

        tools.install_local_houdini_package(
            self.project_root,
            self.source_dir,
            self.source_json,
            directory_mode="junction",
        )

        tools.remove_local_houdini_package(self.project_root, "SomePackage")

        self.assertFalse(result["package_dir"].exists())
        self.assertTrue(self.source_dir.is_dir())
        self.assertTrue(self.source_json.is_file())


if __name__ == "__main__":
    unittest.main()
