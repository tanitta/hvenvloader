import os
import sys
from pathlib import Path

import hou

from . import package_sync
from .project import check_venv, python_version_tag


MESSAGE_HEADER = "hvenvloader"
# The interpreter and sys.path survive a scene load, but hou.session may not.
_active_site_packages = ""
_initial_site_packages = ""
_blocked_site_packages = ""
_added_paths = []
_preloaded_modules = set()


def _is_launcher_mode():
    return os.environ.get("HVENVLOADER_LAUNCHER") == "1"


def _normalize_path(path):
    return os.path.normcase(os.path.abspath(path))


def _same_path(left, right):
    try:
        return _normalize_path(left) == _normalize_path(right)
    except (TypeError, ValueError):
        return left == right


def _remove_modules_in_directory(directory):
    directory = _normalize_path(directory)
    prefix = directory + os.sep
    modules_to_remove = []

    for name, module in list(sys.modules.items()):
        if name in _preloaded_modules:
            continue
        module_file = getattr(module, "__file__", None)
        if not module_file:
            continue

        try:
            module_file = _normalize_path(module_file)
        except (TypeError, ValueError):
            continue

        if module_file == directory or module_file.startswith(prefix):
            modules_to_remove.append(name)

    for name in modules_to_remove:
        del sys.modules[name]


def _venv_root():
    job = hou.getenv("JOB")
    if not job:
        return None

    expanded_job = hou.text.expandString("$JOB")
    if not expanded_job:
        return None

    return Path(expanded_job) / ".venv"


def _site_packages_candidates(venv_root):
    version = python_version_tag()
    return [
        venv_root / "Lib" / "site-packages",
        venv_root / "lib" / "python{}".format(version) / "site-packages",
        venv_root / "lib" / "site-packages",
    ]


def _find_site_packages_path():
    venv_root = _venv_root()
    if not venv_root:
        return ""

    if (venv_root / "pyvenv.cfg").is_file():
        try:
            check_venv(venv_root.parent, python_version_tag())
        except (OSError, ValueError) as exc:
            print("[{}] {}".format(MESSAGE_HEADER, exc), file=sys.stderr)
            return ""

    for path in _site_packages_candidates(venv_root):
        if path.is_dir():
            return str(path.resolve())

    return ""


def unload_python_packages():
    global _active_site_packages
    sys.path[:] = [
        path for path in sys.path
        if not any(_same_path(path, added) for added in _added_paths)
    ]
    for added in _added_paths:
        _remove_modules_in_directory(added)
    _added_paths.clear()
    _preloaded_modules.clear()
    _active_site_packages = ""


def _warn(message):
    text = "[{}] {}".format(MESSAGE_HEADER, message)
    print(text, file=sys.stderr)
    if getattr(hou, "isUIAvailable", lambda: False)():
        hou.ui.setStatusMessage(text, severity=hou.severityType.Warning)


def load_python_packages():
    global _active_site_packages, _initial_site_packages, _blocked_site_packages
    site_packages_path = _find_site_packages_path()
    if _active_site_packages:
        if site_packages_path and _same_path(_active_site_packages, site_packages_path):
            return True
        unload_python_packages()

    if not site_packages_path:
        return False

    # Native extensions and references retained by Houdini cannot be reliably
    # unloaded. Never activate two different project environments in one process.
    if _initial_site_packages and not _same_path(_initial_site_packages, site_packages_path):
        if _blocked_site_packages != site_packages_path:
            _warn("Project environment changed. Restart Houdini to use {}.".format(site_packages_path))
        _blocked_site_packages = site_packages_path
        return False

    # Use the launcher's static paths. site.addsitedir also executes .pth code,
    # which can register process-wide finders that survive a change of $JOB.
    try:
        paths, _ = package_sync._discover_editables(Path(site_packages_path))
    except (OSError, ValueError) as exc:
        _warn(str(exc))
        return False

    present = {_normalize_path(path) for path in sys.path if isinstance(path, str)}
    _preloaded_modules.update(sys.modules)
    for path in [site_packages_path, *paths]:
        key = _normalize_path(path)
        if key not in present:
            sys.path.append(str(path))
            _added_paths.append(str(path))
            present.add(key)
    _initial_site_packages = site_packages_path
    _blocked_site_packages = ""
    _active_site_packages = site_packages_path
    return True


def _event_types(*names):
    event_types = []
    for name in names:
        event_type = getattr(hou.hipFileEventType, name, None)
        if event_type is not None:
            event_types.append(event_type)
    return tuple(event_types)


def hvenvloader_scene_event_callback(event_type):
    if event_type in _event_types("AfterSave", "AfterClear", "AfterLoad"):
        load_python_packages()


def _is_callback_registered():
    callback_name = hvenvloader_scene_event_callback.__name__
    return callback_name in [
        getattr(callback, "__name__", "")
        for callback in hou.hipFile.eventCallbacks()
    ]


def install():
    if _is_launcher_mode():
        print("[{}] Launcher mode detected. ready.py fallback skipped.".format(MESSAGE_HEADER))
        return

    if not _is_callback_registered():
        hou.hipFile.addEventCallback(hvenvloader_scene_event_callback)
    load_python_packages()
