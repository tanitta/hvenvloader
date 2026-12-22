import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path


MODULE_ROOT = Path(__file__).parents[1] / "scripts" / "python"
sys.path.insert(0, str(MODULE_ROOT))

from hvenvloader import package_sync, tools


class PackageSyncTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root_path = Path(self.temporary_directory.name) / "project"
        self.site_packages_path = (
            self.root_path / ".venv" / "Lib" / "site-packages"
        )
        self.site_packages_path.mkdir(parents=True)
        self.editable_package_path = (
            self.root_path / ".hvenvloader" / "editable_packages"
        )

    def tearDown(self):
        self.temporary_directory.cleanup()

    def _add_editable_package(self, package_name="SomePackage"):
        source_root = Path(self.temporary_directory.name) / "source"
        package_dir = source_root / "src" / package_name
        package_dir.mkdir(parents=True)
        package_json = (
            '{\n'
            '  "env": [{"SOMEPACKAGE": '
            '"$HOUDINI_PACKAGE_PATH/SomePackage"}],\n'
            '  "hpath": "$SOMEPACKAGE"\n'
            '}\n'
        )
        (package_dir / "hpackage.json").write_text(package_json, encoding="utf-8")

        dist_info_path = self.site_packages_path / "somepackage-1.0.dist-info"
        dist_info_path.mkdir()
        (dist_info_path / "top_level.txt").write_text(
            package_name + "\n",
            encoding="utf-8",
        )
        (dist_info_path / "direct_url.json").write_text(
            json.dumps(
                {
                    "url": source_root.as_uri(),
                    "dir_info": {"editable": True},
                }
            ),
            encoding="utf-8",
        )
        return package_dir, package_json, dist_info_path

    @unittest.skipUnless(os.name == "nt", "Windows ACL inheritance")
    def test_sync_inherits_project_permissions_on_windows(self):
        self._add_editable_package()
        site = self.site_packages_path
        overlay = self.editable_package_path
        # Give only the current user a recognizable ACE in the test project.
        # The surrounding TemporaryDirectory already has a private ACL.
        sid = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-Command",
             "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value"]
        ).decode("ascii").strip()
        subprocess.run(
            ["icacls", self.root_path, "/grant", f"*{sid}:(OI)(CI)(M)"],
            check=True, capture_output=True,
        )
        for _ in range(2):
            package_sync.sync_houdini_package_jsons(site, overlay)
        for path in (overlay, overlay / "SomePackage.json", site / package_sync.PYTHON_PATHS_NAME):
            with self.subTest(path=path):
                inherited = subprocess.check_output(
                    ["powershell.exe", "-NoProfile", "-Command",
                     "(Get-Acl -LiteralPath $env:TEST_ACL_PATH).GetAccessRules("
                     "$false, $true, [Security.Principal.SecurityIdentifier]).IdentityReference.Value"],
                    env=dict(os.environ, TEST_ACL_PATH=str(path)),
                )
                self.assertIn(sid, inherited.decode("ascii").splitlines())

    def test_regular_package_json_stays_next_to_installed_package(self):
        package_dir = self.site_packages_path / "SomePackage"
        package_dir.mkdir()
        package_json = '{"hpath": "$HOUDINI_PACKAGE_PATH/SomePackage"}\n'
        (package_dir / "hpackage.json").write_text(package_json, encoding="utf-8")

        package_sync.sync_houdini_package_jsons(
            self.site_packages_path,
            self.editable_package_path,
        )

        self.assertEqual(
            (self.site_packages_path / "SomePackage.json").read_text(
                encoding="utf-8"
            ),
            package_json,
        )
        self.assertFalse(self.editable_package_path.exists())
        self.assertFalse((self.root_path / "packages").exists())

    def test_regular_update_switch_to_editable_then_remove(self):
        site = self.site_packages_path
        overlay = self.editable_package_path
        package = site / "SomePackage"
        package.mkdir()
        other = site / "unrelated.json"
        other.write_text("keep")
        for data in ("{}", '{"updated":true}'):
            (package / "hpackage.json").write_text(data)
            package_sync.sync_houdini_package_jsons(site, overlay)
            self.assertEqual((site / "SomePackage.json").read_text(), data)
        shutil.rmtree(package)
        _, data, dist = self._add_editable_package()
        package_sync.sync_houdini_package_jsons(site, overlay)
        self.assertFalse((site / "SomePackage.json").exists())
        self.assertFalse((site / package_sync.REGULAR_STATE_NAME).exists())
        self.assertEqual((overlay / "SomePackage.json").read_text(), data)
        shutil.rmtree(dist)
        package_sync.sync_houdini_package_jsons(site, overlay)
        self.assertFalse(overlay.exists())
        self.assertEqual(other.read_text(), "keep")

    def test_editable_does_not_load_alongside_an_unmanaged_regular_json(self):
        _, data, _ = self._add_editable_package()
        site = self.site_packages_path
        stale = site / "SomePackage.json"
        stale.write_text('{"env":[{"OLD":"value"}]}')
        with self.assertRaisesRegex(FileExistsError, "SomePackage.json"):
            package_sync.sync_houdini_package_jsons(site, self.editable_package_path)
        self.assertEqual(stale.read_text(), '{"env":[{"OLD":"value"}]}')
        self.assertFalse(self.editable_package_path.exists())
        stale.rename(stale.with_suffix(".backup"))
        package_sync.sync_houdini_package_jsons(site, self.editable_package_path)
        self.assertEqual((self.editable_package_path / stale.name).read_text(), data)

    def test_regular_sync_preserves_modified_and_unmanaged_files(self):
        site = self.site_packages_path
        package = site / "Widget"
        package.mkdir()
        (package / "hpackage.json").write_text("{}")
        target = site / "Widget.json"
        package_sync.sync_houdini_package_jsons(site)
        target.write_text("modified")
        with self.assertRaises(FileExistsError):
            package_sync.sync_houdini_package_jsons(site)
        shutil.rmtree(package)
        package_sync.sync_houdini_package_jsons(site)
        self.assertEqual(target.read_text(), "modified")
        package.mkdir()
        (package / "hpackage.json").write_text("modified")
        package_sync.sync_houdini_package_jsons(site)
        shutil.rmtree(package)
        package_sync.sync_houdini_package_jsons(site)
        self.assertEqual(target.read_text(), "modified")

    def test_invalid_manifest_cannot_delete_files_outside_site_packages(self):
        site = self.site_packages_path
        keep = site.parent / "keep.json"
        keep.write_bytes(b"{}")
        (site / package_sync.REGULAR_STATE_NAME).write_text(json.dumps({
            "../keep.json": package_sync.hashlib.sha256(b"{}").hexdigest()
        }))
        with self.assertRaises(ValueError):
            package_sync.sync_houdini_package_jsons(site)
        self.assertTrue(keep.is_file())

    def test_directory_at_path_list_is_protected_before_any_sync_writes(self):
        site = self.site_packages_path
        listing = site / package_sync.PYTHON_PATHS_NAME
        listing.mkdir()
        keep = listing / "keep.me"
        keep.write_text("personal")
        self._add_editable_package()
        with self.assertRaisesRegex(ValueError, "regular file"):
            package_sync.sync_houdini_package_jsons(site, self.editable_package_path)
        self.assertEqual(keep.read_text(), "personal")
        self.assertFalse(self.editable_package_path.exists())

    def test_manifest_write_failure_restores_previous_generated_files(self):
        site = self.site_packages_path
        package = site / "Widget"
        package.mkdir()
        (package / "hpackage.json").write_text("{}")
        package_sync.sync_houdini_package_jsons(site)
        manifest = site / package_sync.REGULAR_STATE_NAME
        original = manifest.read_bytes()
        (package / "hpackage.json").write_text('{"update":true}')
        replace = Path.replace

        def fail_manifest(path, target):
            if target == manifest and path.suffix != ".backup":
                raise PermissionError("locked")
            return replace(path, target)

        with patch.object(Path, "replace", fail_manifest), self.assertRaises(PermissionError):
            package_sync.sync_houdini_package_jsons(site)
        self.assertEqual(manifest.read_bytes(), original)
        self.assertEqual((site / "Widget.json").read_text(), "{}")

    def test_editable_package_uses_project_overlay_and_cleans_it_when_removed(self):
        package_dir, package_json, dist_info_path = self._add_editable_package()
        local_packages_path = self.root_path / "packages"
        local_packages_path.mkdir()
        local_package_json_path = local_packages_path / "MyLocalTool.json"
        local_package_json_path.write_text("{}\n", encoding="utf-8")

        package_sync.sync_houdini_package_jsons(
            self.site_packages_path,
            self.editable_package_path,
        )

        copied_json_path = self.editable_package_path / "SomePackage.json"
        link_path = self.editable_package_path / "SomePackage"
        self.assertEqual(copied_json_path.read_text(encoding="utf-8"), package_json)
        self.assertEqual(link_path.resolve(), package_dir.resolve())
        self.assertFalse(
            (
                self.site_packages_path
                / package_sync.LEGACY_EDITABLE_PACKAGE_DIR_NAME
            ).exists()
        )

        shutil.rmtree(dist_info_path)
        package_sync.sync_houdini_package_jsons(
            self.site_packages_path,
            self.editable_package_path,
        )

        self.assertFalse(self.editable_package_path.exists())
        self.assertEqual(
            local_package_json_path.read_text(encoding="utf-8"),
            "{}\n",
        )

    def test_flat_editable_finder_is_importable_without_executing_pth_code(self):
        package, _, dist = self._add_editable_package()
        flat = package.parents[1] / package.name
        package.rename(flat)
        (flat / "__init__.py").touch()
        (flat.parent / "helper.py").touch()
        (dist / "top_level.txt").write_text("SomePackage\nhelper\n")
        site = self.site_packages_path
        (site / "finder.pth").write_text("import missing_finder; missing_finder.install()\n")
        package_sync.sync_houdini_package_jsons(site, self.editable_package_path)
        listing = site / package_sync.PYTHON_PATHS_NAME
        self.assertEqual(listing.read_text(encoding="utf-8").splitlines(), [str(flat.parent)])
        self.assertEqual((self.editable_package_path / flat.name).resolve(), flat.resolve())
        shutil.rmtree(dist)
        package_sync.sync_houdini_package_jsons(site, self.editable_package_path)
        self.assertFalse(listing.exists())

    def test_does_not_duplicate_editable_paths_already_listed_by_pth(self):
        package, _, _ = self._add_editable_package()
        site = self.site_packages_path
        (site / "source.pth").write_text(str(package.parent), encoding="utf-8")
        paths, packages = package_sync._discover_editables(site)
        self.assertEqual(paths, [package.parent])
        self.assertEqual(packages, [package])

    def test_recognized_legacy_overlay_is_removed(self):
        package_dir, _, _ = self._add_editable_package()
        legacy_path = (
            self.site_packages_path
            / package_sync.LEGACY_EDITABLE_PACKAGE_DIR_NAME
        )
        legacy_path.mkdir()
        (legacy_path / "SomePackage.json").write_text("{}\n", encoding="utf-8")
        package_sync._create_directory_link(
            package_dir,
            legacy_path / "SomePackage",
        )

        package_sync.sync_houdini_package_jsons(
            self.site_packages_path,
            self.editable_package_path,
        )

        self.assertFalse(legacy_path.exists())

    def test_unrecognized_legacy_overlay_is_preserved(self):
        legacy_path = (
            self.site_packages_path
            / package_sync.LEGACY_EDITABLE_PACKAGE_DIR_NAME
        )
        legacy_path.mkdir()
        user_file_path = legacy_path / "notes.txt"
        user_file_path.write_text("keep me\n", encoding="utf-8")

        package_sync.sync_houdini_package_jsons(
            self.site_packages_path,
            self.editable_package_path,
        )

        self.assertEqual(user_file_path.read_text(encoding="utf-8"), "keep me\n")

    def test_stale_editable_bootstrap_json_is_removed(self):
        bootstrap_path = (
            self.site_packages_path
            / package_sync.STALE_EDITABLE_BOOTSTRAP_JSON_NAME
        )
        bootstrap_path.write_text("{}\n", encoding="utf-8")

        package_sync.sync_houdini_package_jsons(
            self.site_packages_path,
            self.editable_package_path,
        )

        self.assertFalse(bootstrap_path.exists())

    def test_sync_does_not_follow_overlay_directory_link(self):
        external_path = Path(self.temporary_directory.name) / "user-managed"
        external_path.mkdir()
        sentinel_path = external_path / "keep.txt"
        sentinel_path.write_text("keep me\n", encoding="utf-8")
        package_sync._create_directory_link(
            external_path,
            self.editable_package_path,
        )

        with self.assertRaisesRegex(ValueError, "unmanaged"):
            package_sync.sync_houdini_package_jsons(
                self.site_packages_path,
                self.editable_package_path,
            )
        self.assertEqual(sentinel_path.read_text(encoding="utf-8"), "keep me\n")
        self.assertEqual(
            self.editable_package_path.resolve(),
            external_path.resolve(),
        )

    def test_missing_checkout_fails_without_losing_last_sync_until_removed(self):
        package, data, dist = self._add_editable_package()
        source = package.parents[1]
        site = self.site_packages_path
        overlay = self.editable_package_path
        args = ["sync", str(site), str(overlay)]
        self.assertEqual(package_sync.main(args), 0)
        listing = site / package_sync.PYTHON_PATHS_NAME
        before = listing.read_bytes()
        moved = source.rename(source.with_name("moved"))
        with self.assertRaisesRegex(FileNotFoundError, "Missing editable source") as exc:
            package_sync.sync_houdini_package_jsons(site, overlay)
        self.assertIn(str(source), str(exc.exception))
        self.assertEqual(package_sync.main(args), 1)
        self.assertEqual((overlay / "SomePackage.json").read_text(), data)
        self.assertEqual(listing.read_bytes(), before)
        self.assertEqual(package_sync._editable_package_dirs(dist), [])
        shutil.rmtree(dist)
        self.assertEqual(package_sync.main(args), 0)
        self.assertFalse(overlay.exists())
        self.assertFalse(listing.exists())
        self.assertTrue((moved / "src/SomePackage/hpackage.json").is_file())

    def test_broken_package_link_fails_until_a_replacement_is_discovered(self):
        package, _, _ = self._add_editable_package()
        overlay = self.editable_package_path
        site = self.site_packages_path
        package_sync.sync_houdini_package_jsons(site, overlay)
        moved = package.rename(package.with_name("moved"))
        with self.assertRaisesRegex(FileNotFoundError, "Missing editable NVHP directory"):
            package_sync.sync_houdini_package_jsons(site, overlay)
        flat = moved.rename(package.parents[1] / package.name)
        package_sync.sync_houdini_package_jsons(site, overlay)
        self.assertEqual((overlay / package.name).resolve(), flat.resolve())

    def test_editable_failure_keeps_last_good_overlay_and_returns_nonzero(self):
        source, data, _ = self._add_editable_package()
        overlay = self.editable_package_path
        args = ["sync", str(self.site_packages_path), str(overlay)]
        self.assertEqual(package_sync.main(args), 0)
        (source / "hpackage.json").write_text("{}")
        with patch.object(package_sync, "_create_directory_link", side_effect=OSError("denied")):
            self.assertEqual(package_sync.main(args), 1)
        self.assertEqual((overlay / "SomePackage.json").read_text(), data)
        self.assertEqual((overlay / source.name).resolve(), source.resolve())
        self.assertEqual(package_sync.main(args), 0)
        self.assertEqual((overlay / "SomePackage.json").read_text(), "{}")
        self.assertTrue((source / "hpackage.json").exists())

    def test_unrecognized_overlay_contents_and_missing_venv_stop_sync(self):
        overlay = self.editable_package_path
        overlay.mkdir(parents=True)
        keep = overlay / "unrelated.json"
        keep.touch()
        for site in (self.site_packages_path, self.root_path / "missing"):
            self.assertNotEqual(package_sync.main(["sync", str(site), str(overlay)]), 0)
            self.assertTrue(keep.is_file())

    def test_directory_link_preserves_shell_metacharacters(self):
        source = self.root_path / "source&%PATH%!"
        source.mkdir()
        link = self.root_path / "link&%PATH%!"
        package_sync._create_directory_link(source, link)
        self.assertEqual(link.resolve(), source.resolve())

    def test_launch_rechecks_houdini_python_before_modifying_environment(self):
        executable = self.root_path / "houdini"
        (self.root_path / "hython9.99").touch()
        with patch.dict(os.environ, HVENVLOADER_LAUNCHER="1", HOUDINI_EXE=str(executable)), \
             patch.object(package_sync, "sync_houdini_package_jsons") as sync:
            self.assertEqual(package_sync.main(["sync", str(self.site_packages_path)]), 1)
            sync.assert_not_called()

    def test_uv_remove_keeps_regular_direct_install_in_site_packages(self):
        package_dir = self.site_packages_path / "SomePackage"
        package_dir.mkdir()
        (package_dir / "hpackage.json").write_text("{}\n", encoding="utf-8")

        source_root = Path(self.temporary_directory.name) / "regular-source"
        source_package_dir = source_root / "src" / "SomePackage"
        source_package_dir.mkdir(parents=True)
        (source_package_dir / "hpackage.json").write_text(
            "{}\n",
            encoding="utf-8",
        )

        dist_info_path = self.site_packages_path / "somepackage-1.0.dist-info"
        dist_info_path.mkdir()
        (dist_info_path / "top_level.txt").write_text(
            "SomePackage\n",
            encoding="utf-8",
        )
        (dist_info_path / "direct_url.json").write_text(
            json.dumps(
                {
                    "url": source_root.as_uri(),
                    "dir_info": {"editable": False},
                }
            ),
            encoding="utf-8",
        )

        package_sync.sync_houdini_package_jsons(
            self.site_packages_path,
            self.editable_package_path,
        )

        unloaded_paths = []

        class FakeUi:
            @staticmethod
            def unloadPackage(path):
                unloaded_paths.append(Path(path))

        class FakeHou:
            ui = FakeUi()

        original_hou = tools._hou
        tools._hou = lambda: FakeHou()
        try:
            tools.unload_houdini_packages_for_removed_package(
                self.root_path,
                "SomePackage",
            )
        finally:
            tools._hou = original_hou

        self.assertEqual(
            unloaded_paths,
            [self.site_packages_path / "SomePackage.json"],
        )
        self.assertFalse(self.editable_package_path.exists())
        self.assertTrue(source_package_dir.is_dir())

    def test_uv_remove_cleanup_uses_project_overlay(self):
        package_dir, _, _ = self._add_editable_package()
        package_sync.sync_houdini_package_jsons(
            self.site_packages_path,
            self.editable_package_path,
        )

        unloaded_paths = []

        class FakeUi:
            @staticmethod
            def unloadPackage(path):
                unloaded_paths.append(Path(path))

        class FakeHou:
            ui = FakeUi()

        original_hou = tools._hou
        tools._hou = lambda: FakeHou()
        try:
            messages = tools.unload_houdini_packages_for_removed_package(
                self.root_path,
                "SomePackage",
            )
        finally:
            tools._hou = original_hou

        copied_json_path = self.editable_package_path / "SomePackage.json"
        self.assertEqual(unloaded_paths, [copied_json_path])
        self.assertFalse(copied_json_path.exists())
        self.assertFalse((self.editable_package_path / package_dir.name).exists())
        self.assertFalse(self.editable_package_path.exists())
        self.assertTrue(any("Removed empty editable NVHP overlay" in m for m in messages))

    def test_shelf_unloads_only_after_success_and_actual_removal(self):
        site = self.site_packages_path
        package = site / "SomePackage"
        package.mkdir()
        (package / "hpackage.json").write_text("{}")
        package_sync.sync_houdini_package_jsons(site)
        target = site / "SomePackage.json"
        with patch.object(tools, "_hou") as hou:
            for code in (1, 0):
                run = Mock(return_value=Mock(returncode=code))
                tools.remove_uv_package(self.root_path, "SomePackage", run)
                run.assert_called_once_with(["remove", "SomePackage"])
                hou.return_value.ui.unloadPackage.assert_not_called()
                self.assertTrue(target.exists())

            def remove(args):
                shutil.rmtree(package)
                return Mock(returncode=0)

            tools.remove_uv_package(self.root_path, "SomePackage", remove)
            hou.return_value.ui.unloadPackage.assert_called_once_with(str(target))
            self.assertFalse(target.exists())
            self.assertFalse((site / package_sync.REGULAR_STATE_NAME).exists())


class LauncherTemplateTest(unittest.TestCase):
    def setUp(self):
        self.repository_root = Path(__file__).parents[1]

    def test_windows_launcher_uses_project_package_directory_order(self):
        text = (self.repository_root / "houdini.bat").read_text(encoding="utf-8")

        site_packages = text.index(
            'set "HOUDINI_PACKAGE_DIR=%PYTHON_SITE_PACKAGES%"'
        )
        project_packages = text.index(
            "set \"HOUDINI_PACKAGE_DIR=%HVENVLOADER_PROJECT_PACKAGE_DIR%;"
        )
        editable_overlay = text.index(
            "set \"HOUDINI_PACKAGE_DIR=%HOUDINI_PACKAGE_DIR%;"
            "%HVENVLOADER_EDITABLE_PACKAGE_DIR%\""
        )
        self.assertLess(site_packages, project_packages)
        self.assertLess(project_packages, editable_overlay)
        self.assertIn("%SCRIPT_DIR%packages", text)
        self.assertIn("%SCRIPT_DIR%.hvenvloader\\editable_packages", text)
        self.assertNotIn("_hvenvloader_houdini_packages", text)

    def test_posix_launcher_uses_project_package_directory_order(self):
        text = (self.repository_root / "houdini.sh").read_text(encoding="utf-8")

        site_packages = text.index('HOUDINI_PACKAGE_DIR="$PYTHON_SITE_PACKAGES"')
        project_packages = text.index(
            'HOUDINI_PACKAGE_DIR="$HVENVLOADER_PROJECT_PACKAGE_DIR:'
            '$HOUDINI_PACKAGE_DIR"'
        )
        editable_overlay = text.index(
            'HOUDINI_PACKAGE_DIR="$HOUDINI_PACKAGE_DIR:'
            '$HVENVLOADER_EDITABLE_PACKAGE_DIR"'
        )
        self.assertLess(site_packages, project_packages)
        self.assertLess(project_packages, editable_overlay)
        self.assertIn('$SCRIPT_DIR/packages', text)
        self.assertIn('$SCRIPT_DIR/.hvenvloader/editable_packages', text)
        self.assertNotIn("_hvenvloader_houdini_packages", text)


if __name__ == "__main__":
    unittest.main()
