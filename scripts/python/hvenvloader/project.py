"""Project layout and uv arguments shared by the CLI and Houdini shelf."""

import os
from pathlib import Path
import re
import sys


def python_version_tag():
    return "{}.{}".format(sys.version_info.major, sys.version_info.minor)


def uv_init_args(install_project=True, version=None):
    args = ["init", "--no-workspace"]
    if install_project:
        args.extend(["--package", "--build-backend", "setuptools"])
    else:
        args.append("--no-package")
    return args + ["--python", version or python_version_tag()]


def uv_sync_args(version=None):
    return ["sync", "--python", version] if version else ["sync"]


def check_venv(root, expected=None):
    """Verify the environment the launcher will actually use, without importing it."""
    venv = Path(root) / ".venv"
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    config = venv / "pyvenv.cfg"
    if not python.is_file() or not config.is_file():
        raise ValueError("No working Python environment at {}. Run uv sync for this project.".format(venv))
    version = re.search(
        r"^version(?:_info)?\s*=\s*(\d+\.\d+)\b",
        config.read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    )
    if not version:
        raise ValueError("Cannot determine the Python version from {}".format(config))
    requested = re.fullmatch(r"(\d+\.\d+)(?:\.\d+)?", expected or "")
    if requested and requested[1] != version[1]:
        raise ValueError(
            "{} uses Python {}, expected {}. Sync the project with the matching Python version.".format(
                venv, version[1], requested[1]
            )
        )
    return version[1]
