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


# Only options with a separate value affect where the program starts in
# "uv [global flags] run [flags] program ...". uv itself still parses the argv.
_UV_VALUE_OPTIONS = frozenset("""
    --cache-dir --color --allow-insecure-host --config-file --project --directory
    --extra --no-extra --group --no-group --only-group --env-file --package
    -w --with --with-editable --with-requirements -p --python --python-platform
    --index --default-index -i --index-url --extra-index-url -f --find-links
    --index-strategy --keyring-provider -P --upgrade-package --resolution
    --prerelease --fork-strategy --exclude-newer --exclude-newer-package
    --reinstall-package --link-mode -C --config-setting --config-settings-package
    --no-build-isolation-package --no-build-package --no-binary-package --refresh-package
""".split())


def uv_command_options(args):
    command = None
    options = set()
    tokens = iter(map(str, args))
    for token in tokens:
        if token == "--":
            break
        if not token.startswith("-") or token == "-":
            if command is None:
                command = token
            elif command == "run":
                break
            continue
        option, separator, _ = token.partition("=")
        options.add(option)
        if not separator and option in _UV_VALUE_OPTIONS:
            next(tokens, None)
    return command, options


def local_python_request(root):
    """Keep uv from selecting the workspace root's interpreter for a member."""
    root = Path(root)
    pin = root / ".python-version"
    if pin.is_file():
        for line in pin.read_text(encoding="utf-8-sig").splitlines():
            request = line.strip()
            if request and not request.startswith("#"):
                return request

    # Existing projects may have been initialized without a pin. Preserve
    # their ABI, but let uv select an interpreter when creating a fresh venv.
    config = root / ".venv" / "pyvenv.cfg"
    if config.is_file():
        return _config_version(config)
    return None


def _config_version(config):
    match = re.search(
        r"^version(?:_info)?\s*=\s*(\d+\.\d+)\b",
        config.read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    )
    return match[1] if match else None


def check_venv(root, expected=None):
    """Verify the environment the launcher will actually use, without importing it."""
    venv = Path(root) / ".venv"
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    config = venv / "pyvenv.cfg"
    if not python.is_file() or not config.is_file():
        raise ValueError("No working Python environment at {}. Run uv sync for this project.".format(venv))
    version = _config_version(config)
    if not version:
        raise ValueError("Cannot determine the Python version from {}".format(config))
    requested = re.fullmatch(r"(\d+\.\d+)(?:\.\d+)?", expected or "")
    if requested and requested[1] != version:
        raise ValueError(
            "{} uses Python {}, expected {}. Sync the project with the matching Python version.".format(
                venv, version, requested[1]
            )
        )
    return version
