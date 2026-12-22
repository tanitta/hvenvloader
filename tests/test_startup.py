import importlib
import importlib.util
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/python"))


class StartupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.job = Path(temp.name).resolve()
        self.site = self.job / ".venv/Lib/site-packages"
        self.site.mkdir(parents=True)
        self.callbacks = []
        events = ("BeforeSave", "AfterSave", "BeforeLoad", "AfterLoad", "BeforeClear", "AfterClear")
        self.hou = SimpleNamespace(
            getenv=lambda name: str(self.job) if name == "JOB" else None,
            text=SimpleNamespace(expandString=lambda _: str(self.job)),
            hipFileEventType=SimpleNamespace(**{name: name for name in events}),
            hipFile=SimpleNamespace(eventCallbacks=lambda: self.callbacks, addEventCallback=self.callbacks.append),
        )
        self.enterContext(patch.dict(os.environ, HVENVLOADER_LAUNCHER="0"))
        self.enterContext(patch.dict(sys.modules, hou=self.hou))
        self.enterContext(patch.object(sys, "path", list(sys.path)))
        self.startup = importlib.import_module("hvenvloader.startup")
        self.addCleanup(self.startup.unload_python_packages)

    def test_both_ready_scripts_install_once_and_skip_launcher_mode(self):
        for version in ("3.11", "3.13"):
            ready = ROOT / f"python{version}libs/ready.py"
            with patch.dict(os.environ, HVENVLOADER_LAUNCHER="1"):
                runpy.run_path(str(ready))
            self.assertEqual(self.callbacks, [])
            self.assertNotIn(str(self.site), sys.path)
        for version in ("3.11", "3.13"):
            runpy.run_path(str(ROOT / f"python{version}libs/ready.py"))
        self.assertEqual(len(self.callbacks), 1)
        self.assertEqual(sys.path.count(str(self.site)), 1)

    def test_same_environment_preserves_classes_and_pth_paths_across_events(self):
        source = self.job / "src"
        source.mkdir()
        (self.site / "editable.pth").write_text(str(source) + "\n", encoding="utf-8")
        (source / "hv_example_module.py").write_text("class Sample: pass\n")
        self.startup.install()
        module = importlib.import_module("hv_example_module")
        sample = module.Sample()
        with patch.object(self.startup.package_sync, "_discover_editables") as add:
            for event in ("BeforeSave", "AfterSave", "BeforeLoad", "AfterLoad", "BeforeClear", "AfterClear"):
                self.callbacks[0](event)
                self.assertIsInstance(sample, importlib.import_module("hv_example_module").Sample)
            add.assert_not_called()

        self.job /= "another"
        self.callbacks[0]("AfterLoad")
        self.assertNotIn(str(source), sys.path)
        self.assertNotIn(str(self.site), sys.path)
        self.assertNotIn("hv_example_module", sys.modules)

    def _flat_editable(self, job, value):
        site = job / ".venv/Lib/site-packages"
        dist = site / "hvflat-1.0.dist-info"
        dist.mkdir(parents=True)
        checkout = job / "checkout"
        package = checkout / "hvflat"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("VALUE = {!r}".format(value))
        (dist / "top_level.txt").write_text("hvflat\n")
        (dist / "direct_url.json").write_text(json.dumps({
            "url": checkout.as_uri(), "dir_info": {"editable": True}
        }))
        (site / "finder.pth").write_text("import sys; sys.meta_path.append('test_finder')\n")
        return checkout

    def test_switch_requires_restart_even_if_first_import_would_happen_after_switch(self):
        first = self._flat_editable(self.job, "A")
        second_job = self.job / "second"
        second = self._flat_editable(second_job, "B")
        with patch.object(sys, "meta_path", list(sys.meta_path)):
            self.startup.install()
            self.assertNotIn("test_finder", sys.meta_path)
            self.assertIn(str(first), sys.path)
            self.job = second_job
            with patch.object(self.startup, "_warn") as warning:
                self.callbacks[0]("AfterSave")
                self.callbacks[0]("AfterLoad")
                warning.assert_called_once()
                self.assertIn("Restart Houdini", warning.call_args.args[0])
            self.assertNotIn(str(first), sys.path)
            self.assertNotIn(str(second), sys.path)
            self.assertIsNone(importlib.util.find_spec("hvflat"))

    def test_switch_via_missing_job_does_not_bypass_restart(self):
        self._flat_editable(self.job, "first")
        self.startup.install()
        self.assertEqual(importlib.import_module("hvflat").VALUE, "first")
        self.job /= "empty"
        self.callbacks[0]("AfterClear")
        self.assertNotIn("hvflat", sys.modules)
        self._flat_editable(self.job, "second")
        self.assertFalse(self.startup.load_python_packages())
        self.assertIsNone(importlib.util.find_spec("hvflat"))

    def test_leaves_preexisting_paths_alone(self):
        sys.path.append(str(self.site))
        self.startup.install()
        self.job /= "other"
        self.callbacks[0]("AfterSave")
        self.assertIn(str(self.site), sys.path)

    def test_keeps_existing_modules_below_an_added_path(self):
        original = SimpleNamespace(__file__=str(self.site / "preexisting.py"))
        sys.modules["preexisting"] = original
        self.startup.install()
        self.job /= "empty"
        self.callbacks[0]("AfterClear")
        self.assertIs(sys.modules["preexisting"], original)
