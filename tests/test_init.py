import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/python"))
from hvenvloader import cli, project, tools


class InitTests(unittest.TestCase):
    def test_step_selection(self):
        cases = [
            ([], (True, True, True)),
            (["--no-init"], (False, True, True)),
            (["--no-sync"], (True, False, True)),
            (["--no-launcher"], (True, True, False)),
            (["--no-sync", "--no-launcher"], (True, False, False)),
            (["--launcher"], (False, False, True)),
            (["--sync", "--no-launcher"], (False, True, False)),
            (["--no-sync", "--no-launcher", "--no-init"], (False, False, False)),
        ]
        for switches, expected in cases:
            with self.subTest(switches=switches), patch.object(cli, "_cmd_init", return_value=0) as cmd:
                cli.main(["init", *switches])
                args = cmd.call_args.args[0]
                self.assertEqual((args.init, args.sync, args.launcher), expected)

    def test_skipping_everything_is_an_error(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(cli.main(["init", root, "--no-init", "--no-sync", "--no-launcher"]), 2)
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_launcher_commands_require_explicit_replacement(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, HVENVLOADER_HOUDINI_EXE=sys.executable
        ):
            output = tools.launcher_path(directory)
            for command in (["init", directory, "--launcher"], ["launcher", "write", directory]):
                output.write_text("custom")
                self.assertEqual(cli.main(command), 1)
                self.assertEqual(output.read_text(), "custom")
                self.assertEqual(cli.main(command + ["--force"]), 0)
                self.assertIn(sys.executable, output.read_text(encoding="utf-8"))

    def test_preflight_failure_leaves_new_project_untouched(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(cli, "_run_uv_cli") as run:
            for invalid in ("", str(Path(directory) / "missing.exe")):
                with patch.dict(os.environ, HVENVLOADER_HOUDINI_EXE=invalid):
                    self.assertEqual(cli.main(["init", directory]), 1)
            self.assertEqual(list(Path(directory).iterdir()), [])
            run.assert_not_called()

    def test_rejects_python_mismatch_before_uv_runs(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(cli, "_run_uv_cli") as run:
            executable = Path(directory) / "houdini.exe"
            executable.touch(mode=0o755)
            (Path(directory) / "hython3.13.exe").touch()
            with patch.dict(os.environ, HVENVLOADER_HOUDINI_EXE=str(executable)):
                self.assertEqual(cli.main(["init", directory, "--python", "3.11"]), 1)
            run.assert_not_called()
            self.assertFalse(tools.launcher_path(directory).exists())

    @unittest.skipUnless(shutil.which("uv"), "requires uv")
    def test_nested_init_and_workspace_sync_use_local_python(self):
        version = project.python_version_tag()
        for workspace in (False, True):
            with self.subTest(workspace=workspace), tempfile.TemporaryDirectory() as directory:
                parent = Path(directory)
                child = parent / "child"
                child.mkdir()
                contents = '[project]\nname="parent"\nversion="1"\nrequires-python=">=3.11"\n'
                if workspace:
                    contents += '[tool.uv.workspace]\nmembers=["child"]\n'
                config = parent / "pyproject.toml"
                config.write_text(contents)
                with patch.dict(os.environ, UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never",
                                UV_PROJECT_ENVIRONMENT=str(parent / ".other")):
                    code = cli.main(["init", str(child), "--no-package", "--no-launcher", "--python", version])
                    self.assertEqual(code, 0)
                    code = cli.main([
                        "uv", str(child), "run", "--no-sync", "python", "-I", "-c",
                        "import sys; from pathlib import Path; "
                        "assert Path(sys.prefix).resolve() == Path('.venv').resolve()",
                    ])
                self.assertEqual(code, 0)
                self.assertEqual(config.read_text(), contents)
                self.assertFalse((parent / ".venv").exists())
                self.assertFalse((parent / ".other").exists())
                self.assertEqual(project.check_venv(child), version)

    def test_sync_rejects_missing_or_incompatible_environment(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(tools.subprocess, "run") as run:
            root = Path(directory)
            run.return_value.returncode = 0
            with self.assertRaisesRegex(ValueError, "uv sync"):
                tools.run_uv(["sync"], root)
            python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            python.parent.mkdir(parents=True)
            python.touch()
            (root / ".venv/pyvenv.cfg").write_text("version = 3.11.1\n")
            with self.assertRaisesRegex(ValueError, "expected 3.13"):
                tools.run_uv(project.uv_sync_args("3.13"), root)
