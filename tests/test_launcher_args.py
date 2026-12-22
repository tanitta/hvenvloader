import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import venv
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts' / 'python'))

from hvenvloader import tools


class LauncherArgsTests(unittest.TestCase):
    def _prepare_launcher(self, root, name):
        venv.EnvBuilder(with_pip=False).create(root / ".venv")
        text = (ROOT / name).read_text(encoding='utf-8')
        text = text.replace('@HOUDINI_EXE@', sys.executable)
        text = text.replace('@HOUDINI_USER_PREF_DIR@', str(root))
        text = text.replace('@HVENVLOADER@', str(ROOT))
        launcher = root / name
        launcher.write_text(text, encoding='utf-8', newline='\r\n' if name.endswith('.bat') else '\n')
        writer = root / 'capture.py'
        writer.write_text(
            'import json, os, pathlib, sys\n'
            'pathlib.Path(os.environ["RESULT"]).write_text(json.dumps(sys.argv[1:]))\n',
            encoding='utf-8',
        )
        return launcher, writer

    @unittest.skipUnless(os.name == 'nt', 'Windows launcher')
    def test_windows_arguments(self):
        with tempfile.TemporaryDirectory(prefix='launcher args & ') as directory:
            root = Path(directory)
            launcher, writer = self._prepare_launcher(root, 'houdini.bat')
            result_path = root / 'result.json'
            env = os.environ.copy()
            env.update(TEST_LAUNCHER=str(launcher), TEST_WRITER=str(writer),
                       RESULT=str(result_path))
            command = '""%TEST_LAUNCHER%" "%TEST_WRITER%" -n "scene with spaces.hip" "a&b" "a!b""'
            expected = ['-n', 'scene with spaces.hip', 'a&b', 'a!b']
            env.pop('HVENVLOADER_RESTART_HIP', None)
            completed = subprocess.run(
                'cmd.exe /d /v:off /s /c ' + command,
                env=env, capture_output=True, timeout=10,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(json.loads(result_path.read_text()), expected)

    @unittest.skipUnless(os.name == 'nt', 'Windows launcher')
    def test_windows_environment_preserves_literal_paths(self):
        with tempfile.TemporaryDirectory(prefix='hv 日本語 ! & ') as directory:
            root = Path(directory)
            launcher, writer = self._prepare_launcher(root, 'houdini.bat')
            site = root / '.venv/Lib/site-packages'
            source = root / '開発!環境 %PATH% & (one)'
            source.mkdir()
            second = root / '二番目!'
            second.mkdir()
            (site / 'extra.pth').write_text(f'{source}\n{second}\n', encoding='utf-8')
            folder = root / 'packages'
            folder.mkdir()
            writer.write_text(
                'import os, json\n'
                'print(json.dumps([os.environ[k] for k in ("PYTHONPATH", "HOUDINI_PACKAGE_DIR", '
                '"HVENVLOADER_LAUNCHER_PATH", "HOUDINI_USER_PREF_DIR")]))\n'
            )
            env = dict(os.environ, TEST_LAUNCHER=str(launcher), TEST_WRITER=str(writer), PYTHONPATH='base!path')
            env.pop('HVENVLOADER_RESTART_HIP', None)
            result = subprocess.run(
                'cmd.exe /d /v:off /s /c ""%TEST_LAUNCHER%" "%TEST_WRITER%""',
                env=env, capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), [
                ';'.join(map(str, [site, source, second, 'base!path'])),
                f'{folder};{site}', str(launcher), str(root),
            ])

    def test_failed_sync_and_missing_environment_do_not_start_houdini(self):
        with tempfile.TemporaryDirectory(prefix='hv sync ') as directory:
            root = Path(directory)
            launcher, writer = self._prepare_launcher(root, tools.launcher_name())
            site = next((root / '.venv').rglob('site-packages'))
            (site / 'Broken').mkdir()
            (site / 'Broken/hpackage.json').write_text('{}')
            (site / 'Broken.json').mkdir()
            result = root / 'result.json'
            env = dict(os.environ, TEST_LAUNCHER=str(launcher), TEST_WRITER=str(writer), RESULT=str(result))
            env.pop('HVENVLOADER_RESTART_HIP', None)
            command = ('cmd.exe /d /v:off /s /c ""%TEST_LAUNCHER%" "%TEST_WRITER%""'
                       if os.name == 'nt' else ['bash', str(launcher), str(writer)])
            for missing in (False, True):
                if missing:
                    (root / '.venv').rename(root / 'missing')
                completed = subprocess.run(command, env=env, capture_output=True, timeout=10)
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn(b'hvenvloader:', completed.stderr)
                self.assertFalse(result.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows launcher')
    def test_windows_launcher_job_can_be_saved_and_replaced(self):
        with tempfile.TemporaryDirectory(prefix='launcher job ') as directory:
            root = Path(directory)
            templates = root / 'templates'
            templates.mkdir()
            venv.EnvBuilder(with_pip=False).create(root / ".venv")
            sync = Path("scripts/python/hvenvloader/package_sync.py")
            (templates / sync.parent).mkdir(parents=True)
            shutil.copy(ROOT / sync, templates / sync)
            template = templates / 'houdini.bat'
            template.write_bytes((ROOT / template.name).read_bytes())
            writer = root / 'capture_job.py'
            writer.write_text(
                'import json, os\n'
                'print(json.dumps([os.environ.get("JOB"), os.environ.get("TEST_TEMPLATE")]))\n',
                encoding='utf-8',
            )
            env = os.environ.copy()
            inherited_job = 'D:/inherited'
            env.update(JOB=inherited_job, TEST_WRITER=str(writer),
                       TEST_LAUNCHER=str(root / 'houdini.bat'))
            env.pop('HVENVLOADER_RESTART_HIP', None)
            env.pop('TEST_TEMPLATE', None)
            command = 'cmd.exe /d /v:on /s /c ""%TEST_LAUNCHER%" "%TEST_WRITER%""'

            hou = Mock()
            original_job = 'D:/日本語 📌 & 100% ^ %PATH% !PATH! (assets)'
            new_job = 'D:/replacement assets'
            cases = (
                (True, original_job, original_job),
                (True, new_job, new_job),
                (True, None, inherited_job),
                (True, new_job, new_job),
                (False, new_job, inherited_job),
                (True, '', inherited_job),
            )
            with patch.object(tools, '_hvenvloader_root', return_value=templates), \
                 patch.object(tools, '_hou', return_value=hou):
                for custom in (False, True):
                    if custom:
                        (templates / 'houdini.user.bat').write_text(
                            '@echo off\nsetlocal EnableDelayedExpansion\n'
                            'set "TEST_TEMPLATE=custom"\n'
                            'setlocal DisableDelayedExpansion\n"@HOUDINI_EXE@" %*\n',
                            encoding='utf-8',
                        )
                    for include_job, job, expected in cases:
                        with self.subTest(custom=custom, include_job=include_job, job=job):
                            hou.getenv.side_effect = {'JOB': job}.get
                            tools.generate_launcher(root, include_job=include_job, overwrite=True)

                            completed = subprocess.run(
                                command, env=env, capture_output=True, timeout=10,
                                creationflags=subprocess.CREATE_NO_WINDOW,
                            )
                            self.assertEqual(completed.returncode, 0, completed.stderr)
                            self.assertEqual(
                                json.loads(completed.stdout),
                                [expected, 'custom' if custom else None],
                            )
                            if include_job and job:
                                restarted = subprocess.run(
                                    command, env=dict(env, HVENVLOADER_RESTART_HIP="saved.hip"),
                                    capture_output=True, timeout=10,
                                    creationflags=subprocess.CREATE_NO_WINDOW,
                                )
                                self.assertEqual(restarted.returncode, 0, restarted.stderr)
                                self.assertEqual(json.loads(restarted.stdout)[0], inherited_job)

    @unittest.skipIf(os.name == 'nt', 'Unix launcher')
    def test_unix_arguments(self):
        with tempfile.TemporaryDirectory(prefix='launcher args ') as directory:
            root = Path(directory)
            launcher, writer = self._prepare_launcher(root, 'houdini.sh')
            result_path = root / 'result.json'
            env = os.environ.copy()
            env['RESULT'] = str(result_path)
            args = ['-n', 'scene with spaces.hip', 'a&b', '']
            completed = subprocess.run(
                ['bash', str(launcher), str(writer), *args],
                env=env, capture_output=True, timeout=10,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(json.loads(result_path.read_text()), args)


if __name__ == '__main__':
    unittest.main()
