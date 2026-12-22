import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/python"))
from hvenvloader import cli, project, tools


class UvTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name).resolve()
        self.child = self.parent / "child"
        self.child.mkdir()
        for path in (self.parent, self.child):
            (path / "pyproject.toml").write_text(
                '[project]\nname="{}"\nversion="1"\nrequires-python=">=3.11"\n'.format(
                    "parent" if path == self.parent else "child"
                ) + ('[tool.uv.workspace]\nmembers=["child"]\n' if path == self.parent else "")
            )
        self.enterContext(patch.dict(os.environ, UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never"))
        for key in ("UV_PROJECT", "UV_PYTHON", "UV_PROJECT_ENVIRONMENT", "VIRTUAL_ENV"):
            os.environ.pop(key, None)

    def _env(self, args):
        with patch.object(tools.subprocess, "run") as run:
            run.return_value.stdout = run.return_value.stderr = b""
            tools.run_uv(args, self.child, managed=False)
            self.assertEqual(run.call_args.args[0], ["uv", *args])
            return run.call_args.kwargs["env"]

    def test_distinguishes_uv_options_from_command_arguments(self):
        cases = [
            (["run", "python", "demo.py", "--project", "alpha"], True),
            (["run", "-p", "3.13", "--no-sync", "tool", "--directory=assets"], True),
            (["--color", "never", "run", "--with=dep", "tool", "--active"], True),
            (["run", "--", "python", "-s", "demo.py", "--script"], True),
            (["run", "--with", "dep", "--project=other", "python"], False),
            (["--directory", "other", "run", "python"], False),
            (["run", "--isolated", "python"], False),
            (["run", "-s", "demo.py"], False),
        ]
        for args, local in cases:
            with self.subTest(args=args):
                expected = str(self.child / ".venv") if local else None
                self.assertEqual(self._env(args).get("UV_PROJECT_ENVIRONMENT"), expected)

    def test_local_pin_respects_explicit_uv_overrides(self):
        (self.child / ".python-version").write_text("# Houdini\n3.13\n")
        for command in ("add", "remove", "sync", "lock", "tree", "run"):
            self.assertEqual(self._env([command])["UV_PYTHON"], "3.13")
        self.assertEqual(self._env(["run", "tool", "--python", "other"])["UV_PYTHON"], "3.13")
        for args in (["sync", "--python=3.11"], ["run", "-p", "3.12", "python"],
                     ["run", "--project", "elsewhere", "tool"], ["pip", "list"]):
            self.assertNotIn("UV_PYTHON", self._env(args))
        with patch.dict(os.environ, UV_PYTHON="3.12"):
            self.assertEqual(self._env(["run", "python"])["UV_PYTHON"], "3.12")

    @unittest.skipUnless(shutil.which("uv"), "requires uv")
    def test_workspace_pin_cannot_recreate_child_venv(self):
        version = project.python_version_tag()
        # Deliberately unavailable, so following the parent's pin always fails,
        # even on machines without a second Python installation.
        (self.parent / ".python-version").write_text("3.99")
        pin = self.child / ".python-version"
        pin.write_text(version)
        self.assertEqual(cli.main(["init", str(self.child), "--sync"]), 0)
        marker = self.child / ".venv/keep"
        marker.touch()
        for has_pin in (True, False):
            with self.subTest(has_pin=has_pin):
                if not has_pin:
                    pin.unlink()
                self.assertEqual(cli.main(["init", str(self.child), "--sync"]), 0)
                self.assertEqual(cli.main(["uv", str(self.child), "run", "python", "-V"]), 0)
                self.assertEqual(project.check_venv(self.child), version)
                self.assertTrue(marker.is_file())
        self.assertFalse((self.parent / ".venv").exists())

    @unittest.skipUnless(shutil.which("uv"), "requires uv")
    def test_run_program_receives_project_argument_in_child_venv(self):
        version = project.python_version_tag()
        (self.parent / ".python-version").write_text(version)
        result = cli.main([
            "uv", str(self.child), "run", "python", "-I", "-c",
            "import sys; from pathlib import Path; "
            "assert sys.argv[1:] == ['--project', 'demo']; "
            "assert Path(sys.prefix).resolve() == Path('.venv').resolve()",
            "--project", "demo",
        ])
        self.assertEqual(result, 0)
        self.assertFalse((self.parent / ".venv").exists())
