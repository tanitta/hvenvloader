from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/python"))
from hvenvloader import cli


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
