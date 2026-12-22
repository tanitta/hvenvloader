"""Render launchers consistently from the shelf or the standalone CLI."""

import os
from pathlib import Path
import platform
import re
import stat
import tempfile

from .project import check_venv


def launcher_name():
    if platform.system() == "Windows":
        return "houdini.bat"
    return "houdini.sh"


def launcher_path(root_path):
    return Path(root_path) / launcher_name()


def launcher_template_path(hvenvloader_root, name):
    root = Path(hvenvloader_root)
    if name in ("houdini.bat", "houdini.sh"):
        custom = root / ("houdini.user" + Path(name).suffix)
        if custom.is_file():
            return custom
    return root / name


def _windows_job_preamble(job):
    if '"' in job or any(ord(character) < 32 for character in job):
        raise ValueError("$JOB contains characters that cannot be written as a Windows path.")

    preamble = "@setlocal EnableExtensions DisableDelayedExpansion\n"
    # Save and Restart supplies the current scene's JOB, which may have changed.
    assignment = '@if not defined HVENVLOADER_RESTART_HIP set "JOB={}"\n'.format(job.replace("%", "%%"))
    if job.isascii():
        return preamble + assignment

    # cmd reads batch lines in the active code page. Switch only for the UTF-8 value.
    chcp = r'"%SystemRoot%\System32\chcp.com"'
    return (
        preamble
        + '@set "HVENVLOADER_JOB_CODE_PAGE="\n'
        + (
            f'''@for /f "tokens=2 delims=:" %%C in ('{chcp}') '''
            'do @set "HVENVLOADER_JOB_CODE_PAGE=%%C"\n'
        )
        + f"@{chcp} 65001 >nul\n"
        + assignment
        + f"@if defined HVENVLOADER_JOB_CODE_PAGE @{chcp} %HVENVLOADER_JOB_CODE_PAGE% >nul\n"
        + '@set "HVENVLOADER_JOB_CODE_PAGE="\n'
    )


def check_launcher_target(root, executable, overwrite, version=None):
    output = launcher_path(root)
    if os.path.lexists(output) and not overwrite:
        raise FileExistsError("{} already exists. Use --force to replace it.".format(output))
    if not executable:
        raise ValueError("Set HVENVLOADER_HOUDINI_EXE to the Houdini executable.")
    executable = Path(executable).expanduser().absolute()
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ValueError("Houdini executable not found or not executable: {}".format(executable))

    # A standard Houdini installation ships a versioned hython alongside Houdini.
    versions = {
        match[1] for path in executable.parent.glob("hython*")
        if (match := re.fullmatch(r"hython(\d+\.\d+)(?:\.exe)?", path.name)) and path.is_file()
    }
    if len(versions) == 1:
        houdini_version = versions.pop()
        if version and re.fullmatch(r"\d+\.\d+(?:\.\d+)?", version):
            if ".".join(version.split(".")[:2]) != houdini_version:
                raise ValueError("Houdini uses Python {}, requested {}.".format(houdini_version, version))
        version = version or houdini_version
    return executable, version


def write_launcher(root, templates, executable, prefs, *, overwrite=False, job=None, version=None):
    executable, version = check_launcher_target(root, executable, overwrite, version)
    if (Path(root) / ".venv").exists():
        check_venv(root, version)
    output = launcher_path(root)
    templates = Path(templates).expanduser().absolute()
    if output.parent.resolve() == templates.resolve():
        raise ValueError("The project launcher would overwrite the hvenvloader template.")
    template = launcher_template_path(templates, output.name)
    windows = output.suffix == ".bat"
    tokens = {
        "@HOUDINI_EXE@": str(executable),
        "@HOUDINI_USER_PREF_DIR@": prefs or "",
        "@HVENVLOADER@": str(templates),
    }

    def substitute(match):
        value = tokens[match[0]]
        if any(ord(char) < 32 for char in value) or (windows and '"' in value):
            raise ValueError("Invalid launcher path for {}".format(match[0]))
        if windows:
            return value.replace("%", "%%")
        # The POSIX template uses double-quoted assignments.
        return re.sub(r'[\\"$\x60]', lambda char: "\\" + char[0], value)

    text = re.sub("|".join(tokens), substitute, template.read_text(encoding="utf-8"))
    if windows and job:
        text = _windows_job_preamble(job) + text

    # Write the complete file first. An interrupted update leaves the previous launcher intact.
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".launcher-") as temp:
        staged = Path(temp) / output.name
        staged.write_text(text, encoding="utf-8", newline="\r\n" if windows else "\n")
        if not windows:
            staged.chmod(staged.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        if not overwrite and os.path.lexists(output):
            raise FileExistsError("{} already exists.".format(output))
        staged.replace(output)
    return output
