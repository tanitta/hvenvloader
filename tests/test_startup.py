import importlib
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
        with patch.object(self.startup.site, "addsitedir") as add:
            for event in ("BeforeSave", "AfterSave", "BeforeLoad", "AfterLoad", "BeforeClear", "AfterClear"):
                self.callbacks[0](event)
                self.assertIsInstance(sample, importlib.import_module("hv_example_module").Sample)
            add.assert_not_called()

        self.job /= "another"
        self.callbacks[0]("AfterLoad")
        self.assertNotIn(str(source), sys.path)
        self.assertNotIn(str(self.site), sys.path)
        self.assertNotIn("hv_example_module", sys.modules)

    def test_leaves_preexisting_paths_alone(self):
        sys.path.append(str(self.site))
        self.startup.install()
        self.job /= "other"
        self.callbacks[0]("AfterSave")
        self.assertIn(str(self.site), sys.path)
