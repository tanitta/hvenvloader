import json
import hashlib
import locale
import os
import platform
import re
import shutil
import shlex
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from . import package_sync
from .launcher import launcher_name, launcher_path, write_launcher
from .launcher import launcher_template_path as launcher_template_path
from .project import (
    check_venv, local_python_request, python_version_tag, uv_command_options, uv_init_args, uv_sync_args,
)


DEFAULT_HOUDINI_SUBDIRS = (
    "otls",
    "scripts",
    "toolbar",
    "python_panels",
    "desktop",
)
VANILLA_HOUDINI_PACKAGE_DIRS = frozenset(
    DEFAULT_HOUDINI_SUBDIRS
    + (
        "config",
        "dso",
        "gallery",
        "help",
        "hda",
        "icons",
        "packages",
        "pdg",
        "radialmenu",
        "soho",
        "usd",
        "vex",
        "viewer_states",
    )
)
HVENVLOADER_MANAGED_DIR_NAME = ".hvenvloader"
EDITABLE_HOUDINI_PACKAGE_DIR_NAME = "editable_packages"
STALE_EDITABLE_HOUDINI_BOOTSTRAP_JSON_NAME = "_hvenvloader_editable_packages.json"
LOCAL_PACKAGE_STATE_NAME = "local_packages.json"
LOCAL_PACKAGE_DIRECTORY_MODES = ("junction", "copy", "none")


def _hou():
    import hou

    return hou


def _qt_modules():
    try:
        from PySide6 import QtCore, QtWidgets
    except ImportError:
        from PySide2 import QtCore, QtWidgets

    return QtCore, QtWidgets


def _dialog_parent():
    try:
        hou = _hou()
        return hou.qt.mainWindow()
    except Exception:
        return None


def _exec_dialog(dialog):
    if hasattr(dialog, "exec"):
        return dialog.exec()
    return dialog.exec_()


def _dialog_button(QtWidgets, name):
    standard_button = getattr(QtWidgets.QDialogButtonBox, "StandardButton", None)
    if standard_button is not None and hasattr(standard_button, name):
        return getattr(standard_button, name)
    return getattr(QtWidgets.QDialogButtonBox, name)


def _dialog_button_role(QtWidgets, name):
    button_role = getattr(QtWidgets.QDialogButtonBox, "ButtonRole", None)
    if button_role is not None and hasattr(button_role, name):
        return getattr(button_role, name)
    return getattr(QtWidgets.QDialogButtonBox, name)


def _message_box_button(QtWidgets, name):
    standard_button = getattr(QtWidgets.QMessageBox, "StandardButton", None)
    if standard_button is not None and hasattr(standard_button, name):
        return getattr(standard_button, name)
    return getattr(QtWidgets.QMessageBox, name)


def _display_message(message, severity=None):
    hou = _hou()
    if severity is None:
        severity = hou.severityType.Message
    hou.ui.displayMessage(message, severity=severity)


def _display_error(message):
    hou = _hou()
    _display_message(message, severity=hou.severityType.Error)


def _project_root_from_job():
    hou = _hou()
    job = hou.getenv("JOB")
    if not job:
        raise RuntimeError("$JOB is not set.")
    return Path(hou.text.expandString("$JOB"))


def _default_project_root():
    try:
        return _project_root_from_job()
    except Exception:
        return Path.home()


def _hvenvloader_root():
    hou = _hou()
    package_path = hou.getenv("HVENVLOADER")
    if not package_path:
        raise RuntimeError("HVENVLOADER is not set.")
    return Path(hou.text.expandString(package_path))


def generate_launcher(root_path, *, include_job=False, overwrite=False):
    hou = _hou()
    return write_launcher(
        root_path, _hvenvloader_root(), sys.executable, hou.getenv("HOUDINI_USER_PREF_DIR"),
        job=hou.getenv("JOB") if include_job else None,
        version=python_version_tag(), overwrite=overwrite,
    )


def _uv_subprocess_env():
    env = os.environ.copy()

    if platform.system() == "Windows" and "GIT_CONFIG_GLOBAL" not in env:
        user_profile = env.get("USERPROFILE")
        if not user_profile and env.get("HOMEDRIVE") and env.get("HOMEPATH"):
            user_profile = env["HOMEDRIVE"] + env["HOMEPATH"]

        if user_profile:
            env["HOME"] = user_profile
            git_config = Path(user_profile) / ".gitconfig"
            if git_config.is_file():
                env["GIT_CONFIG_GLOBAL"] = str(git_config)

    return env


def _subprocess_output_encodings():
    encodings = ["utf-8"]
    seen = {"utf-8"}

    for encoding in (
        locale.getpreferredencoding(False),
        getattr(locale, "getencoding", lambda: None)(),
        sys.getfilesystemencoding(),
    ):
        if encoding and encoding.lower() not in seen:
            encodings.append(encoding)
            seen.add(encoding.lower())

    if os.name == "nt":
        for encoding in ("mbcs", "oem"):
            if encoding not in seen:
                encodings.append(encoding)
                seen.add(encoding)

    return encodings


def _decode_subprocess_output(data):
    if not data:
        return ""

    for encoding in _subprocess_output_encodings():
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            pass

    return data.decode("utf-8", errors="replace")


def _decode_completed_process_output(result):
    result.stdout = _decode_subprocess_output(result.stdout)
    result.stderr = _decode_subprocess_output(result.stderr)
    return result


def run_uv(args, cwd, *, managed=True):
    env = _uv_subprocess_env()
    # Keep ordinary CLI operations on the same environment as the shelf. Allow
    # an explicit uv project or script selection to control its own environment.
    command, options = uv_command_options(args)
    redirect = {
        "--project", "--directory", "--script", "-s", "--gui-script", "--active", "--no-project", "--isolated",
    }
    version = None
    if managed or ((Path(cwd) / "pyproject.toml").is_file() and options.isdisjoint(redirect)):
        env.pop("UV_PROJECT", None)
        # uv otherwise resolves a relative .venv against the workspace root.
        env["UV_PROJECT_ENVIRONMENT"] = str(Path(cwd).resolve() / ".venv")
        if command in {"sync", "add", "remove", "run", "lock", "tree"}:
            if options.isdisjoint({"--python", "-p"}) and (managed or not env.get("UV_PYTHON")):
                version = local_python_request(cwd)
                if version:
                    env["UV_PYTHON"] = version
    result = subprocess.run(
        ["uv"] + list(args),
        cwd=str(cwd),
        env=env,
        capture_output=True,
        check=False,
    )
    if managed and args and args[0] == "sync" and result.returncode == 0:
        if "--python" in args:
            version = args[args.index("--python") + 1]
        check_venv(cwd, version)
    return _decode_completed_process_output(result)


def run_uv_checked(args, cwd):
    result = run_uv(args, cwd)
    if result.returncode != 0:
        output = (result.stdout or "") + (result.stderr or "")
        raise RuntimeError(output.strip() or "uv command failed.")
    return result


def _format_command(args):
    return " ".join(shlex.quote(str(arg)) for arg in args)


def _uv_failure_hint(output):
    if "detected dubious ownership" not in output or "safe.directory" not in output:
        return ""

    path_match = re.search(r"repository at\s+'([^']+)'", output)
    if not path_match:
        path_match = re.search(r"safe\.directory\s+[\r\n]+\s*([^\s\r\n]+)", output)
    if not path_match:
        return (
            "Hint: Git rejected the local package repository because of dubious ownership.\n"
            "This tool does not modify Git safe.directory settings. If you trust this "
            "repository, run the suggested `git config --global --add safe.directory ...` "
            "command yourself, then retry."
        )

    repository_path = path_match.group(1)
    return (
        "Hint: Git rejected the local package repository because of dubious ownership.\n"
        "This tool does not modify Git safe.directory settings. If you trust this "
        "repository, run this yourself, then retry:\n"
        'git config --global --add safe.directory "{}"'.format(
            repository_path.replace('"', '\\"')
        )
    )


def _site_packages_paths(root_path):
    root_path = Path(root_path)
    version = "{}.{}".format(sys.version_info.major, sys.version_info.minor)
    candidates = [
        root_path / ".venv" / "Lib" / "site-packages",
        root_path / ".venv" / "lib" / "python{}".format(version) / "site-packages",
        root_path / ".venv" / "lib" / "site-packages",
    ]
    return [path for path in candidates if path.is_dir()]


def _normalize_distribution_name(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _package_name_from_requirement(requirement):
    name = requirement.strip()
    name = re.split(r"\s|<|>|=|!|~|;|,|\[", name, maxsplit=1)[0]
    return name.strip()


def _metadata_name(dist_info_path):
    metadata_path = dist_info_path / "METADATA"
    if not metadata_path.is_file():
        return ""

    for line in metadata_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.lower().startswith("name:"):
            return line.split(":", 1)[1].strip()
    return ""


def _dist_info_matches(dist_info_path, package_name):
    package_key = _normalize_distribution_name(package_name)
    metadata_name = _metadata_name(dist_info_path)
    if metadata_name and _normalize_distribution_name(metadata_name) == package_key:
        return True

    dist_info_name = dist_info_path.name
    if dist_info_name.endswith(".dist-info"):
        dist_info_name = dist_info_name[:-10]
    dist_name = dist_info_name.split("-", 1)[0]
    return _normalize_distribution_name(dist_name) == package_key


def _candidate_houdini_package_dirs(site_packages_path, package_name):
    package_key = _normalize_distribution_name(package_name)
    package_dirs = set()

    for dist_info_path in site_packages_path.glob("*.dist-info"):
        if not _dist_info_matches(dist_info_path, package_name):
            continue

        for top_level in package_sync._top_level_packages(dist_info_path):
            package_dirs.add(site_packages_path / top_level)
        package_dirs.update(package_sync._editable_package_dirs(dist_info_path))

    for child in site_packages_path.iterdir():
        if child.is_dir() and _normalize_distribution_name(child.name) == package_key:
            package_dirs.add(child)

    return [path for path in package_dirs if (path / "hpackage.json").is_file()]


def _is_relative_to(path, parent):
    try:
        Path(path).resolve().relative_to(Path(parent).resolve())
        return True
    except (OSError, ValueError):
        return False


def _absolute_path_without_links(path):
    return Path(os.path.abspath(os.path.expanduser(str(path))))


def _is_relative_to_without_links(path, parent):
    try:
        _absolute_path_without_links(path).relative_to(
            _absolute_path_without_links(parent)
        )
        return True
    except ValueError:
        return False


def _editable_overlay_path(root_path):
    return (
        Path(root_path)
        / HVENVLOADER_MANAGED_DIR_NAME
        / EDITABLE_HOUDINI_PACKAGE_DIR_NAME
    )


def _copied_json_path_for_package(root_path, site_packages_path, package_dir):
    if _is_relative_to(package_dir, site_packages_path):
        return site_packages_path / "{}.json".format(package_dir.name)
    return _editable_overlay_path(root_path) / "{}.json".format(package_dir.name)


def _editable_link_path_for_package(root_path, site_packages_path, package_dir):
    if _is_relative_to(package_dir, site_packages_path):
        return None
    return _editable_overlay_path(root_path) / package_dir.name


def _stale_editable_bootstrap_json_path(site_packages_path):
    return site_packages_path / STALE_EDITABLE_HOUDINI_BOOTSTRAP_JSON_NAME


def _remove_generated_package_link(link_path, package_dir):
    if link_path is None or not _is_directory_link(link_path):
        return False

    try:
        if link_path.resolve() != package_dir.resolve():
            return False
    except OSError:
        return False

    _remove_directory_link(link_path)
    return True


def _remove_editable_overlay_if_empty(root_path, site_packages_path, hou):
    overlay_path = _editable_overlay_path(root_path)
    if not overlay_path.is_dir():
        return []

    try:
        next(overlay_path.iterdir())
        return []
    except StopIteration:
        pass

    messages = []
    overlay_path.rmdir()
    messages.append("Removed empty editable NVHP overlay: {}".format(overlay_path))

    bootstrap_json_path = _stale_editable_bootstrap_json_path(site_packages_path)
    if bootstrap_json_path.is_file():
        hou.ui.unloadPackage(str(bootstrap_json_path))
        messages.append(
            "Unloaded stale editable NVHP overlay bootstrap: {}".format(
                bootstrap_json_path
            )
        )
        bootstrap_json_path.unlink()
        messages.append(
            "Removed stale editable NVHP overlay bootstrap: {}".format(
                bootstrap_json_path
            )
        )
    return messages


def _houdini_package_entries_for_package(root_path, package_requirement):
    package_name = _package_name_from_requirement(package_requirement)
    if not package_name:
        return []

    entries = []
    seen = set()
    for site_packages_path in _site_packages_paths(root_path):
        for package_dir in _candidate_houdini_package_dirs(site_packages_path, package_name):
            source_json_path = package_dir / "hpackage.json"
            copied_json_path = _copied_json_path_for_package(
                root_path,
                site_packages_path,
                package_dir,
            )
            link_path = _editable_link_path_for_package(
                root_path,
                site_packages_path,
                package_dir,
            )
            key = (str(source_json_path), str(copied_json_path))
            if key in seen:
                continue
            seen.add(key)
            entries.append(
                {
                    "site_packages_path": site_packages_path,
                    "package_dir": package_dir,
                    "source_json_path": source_json_path,
                    "copied_json_path": copied_json_path,
                    "link_path": link_path,
                }
            )
    return entries


def remove_uv_package(root_path, package_requirement, run):
    # uv removes the distribution metadata we need to identify the copied JSON.
    entries = _houdini_package_entries_for_package(root_path, package_requirement)
    result = run(["remove", package_requirement])
    if result is None or result.returncode != 0 or not entries:
        return []
    # uv may retain the distribution as a transitive dependency.
    remaining = {
        entry["copied_json_path"]
        for entry in _houdini_package_entries_for_package(root_path, package_requirement)
    }
    removed = [item for item in entries if item["copied_json_path"] not in remaining]
    return _unload_generated_entries(root_path, removed)


def unload_houdini_packages_for_removed_package(root_path, package_requirement):
    entries = _houdini_package_entries_for_package(root_path, package_requirement)
    return _unload_generated_entries(root_path, entries)


def _unload_generated_entries(root_path, entries):
    if not entries:
        return []

    hou = _hou()
    messages = []
    for entry in entries:
        copied_json_path = entry["copied_json_path"]
        site_packages_path = entry["site_packages_path"]
        source_json_path = entry["source_json_path"]
        package_dir = entry["package_dir"]
        link_path = entry["link_path"]
        if not copied_json_path.is_file():
            messages.append(
                "Detected NVHP source, but no copied package JSON was found: {}".format(
                    source_json_path
                )
            )
            continue

        if link_path is None:
            state = package_sync._regular_state(site_packages_path)
            if state.get(copied_json_path.name) != _file_sha256(copied_json_path):
                messages.append("Keeping unmanaged or modified package JSON: {}".format(copied_json_path))
                continue
        elif (
            _is_directory_link(link_path.parent) or not _is_directory_link(link_path)
            or link_path.resolve() != package_dir.resolve()
        ):
            messages.append("Keeping unrecognized package overlay: {}".format(copied_json_path))
            continue

        hou.ui.unloadPackage(str(copied_json_path))
        messages.append("Unloaded NVHP: {}".format(copied_json_path))
        if link_path is None:
            del state[copied_json_path.name]
            package_sync._update_regular_files(site_packages_path, {copied_json_path: None}, state)
        else:
            copied_json_path.unlink()
        messages.append("Removed copied NVHP JSON: {}".format(copied_json_path))
        if _remove_generated_package_link(link_path, package_dir):
            messages.append("Removed editable NVHP link: {}".format(link_path))
            messages.extend(
                _remove_editable_overlay_if_empty(root_path, site_packages_path, hou)
            )

    return messages


def init_python_project(root_path, install_project=True):
    run_uv_checked(uv_init_args(install_project), root_path)
    run_uv_checked(uv_sync_args(python_version_tag()), root_path)


def init_project_tool():
    QtCore, QtWidgets = _qt_modules()

    class Dialog(QtWidgets.QDialog):
        def __init__(self, parent=None):
            super(Dialog, self).__init__(parent)
            self.setWindowTitle("Init Project")
            self.setMinimumSize(680, 360)

            layout = QtWidgets.QVBoxLayout(self)

            form = QtWidgets.QFormLayout()
            layout.addLayout(form)

            self.root_edit = QtWidgets.QLineEdit(str(_default_project_root()))
            self.root_edit.editingFinished.connect(self._refresh)
            browse_button = QtWidgets.QPushButton("...")
            browse_button.clicked.connect(self._browse_root)
            refresh_button = QtWidgets.QPushButton("Refresh")
            refresh_button.clicked.connect(self._refresh)

            root_layout = QtWidgets.QHBoxLayout()
            root_layout.addWidget(self.root_edit)
            root_layout.addWidget(browse_button)
            root_layout.addWidget(refresh_button)
            form.addRow("Project Root", root_layout)

            actions_group = QtWidgets.QGroupBox("Actions")
            actions_layout = QtWidgets.QGridLayout(actions_group)
            actions_layout.addWidget(QtWidgets.QLabel("Run"), 0, 0)
            actions_layout.addWidget(QtWidgets.QLabel("Status"), 0, 1)

            self.init_check = QtWidgets.QCheckBox("uv init")
            self.init_status = QtWidgets.QLabel()
            actions_layout.addWidget(self.init_check, 1, 0)
            actions_layout.addWidget(self.init_status, 1, 1)

            self.install_project_check = QtWidgets.QCheckBox(
                "Install this project into the venv (--package)"
            )
            self.install_project_check.setChecked(True)
            self.install_project_check.setToolTip(
                "Create an installable src-layout setuptools package. "
                "uv sync will install this project into .venv."
            )
            self.init_check.toggled.connect(self.install_project_check.setEnabled)
            actions_layout.addWidget(self.install_project_check, 2, 0, 1, 2)

            self.sync_check = QtWidgets.QCheckBox("uv sync")
            self.sync_status = QtWidgets.QLabel()
            actions_layout.addWidget(self.sync_check, 3, 0)
            actions_layout.addWidget(self.sync_status, 3, 1)

            self.launcher_check = QtWidgets.QCheckBox("Write launcher")
            self.launcher_status = QtWidgets.QLabel()
            actions_layout.addWidget(self.launcher_check, 4, 0)
            actions_layout.addWidget(self.launcher_status, 4, 1)

            self.include_job_check = QtWidgets.QCheckBox("Save current $JOB in launcher")
            self.include_job_check.setChecked(True)
            self.include_job_check.setEnabled(False)
            self.include_job_check.setToolTip(
                "Write the current Houdini session's $JOB to houdini.bat when it is set."
            )
            self.launcher_check.toggled.connect(self.include_job_check.setEnabled)
            actions_layout.addWidget(self.include_job_check, 5, 0, 1, 2)
            self.include_job_check.setVisible(launcher_name() == "houdini.bat")
            actions_layout.setColumnStretch(1, 1)
            layout.addWidget(actions_group)

            self.output_edit = QtWidgets.QPlainTextEdit()
            self.output_edit.setReadOnly(True)
            layout.addWidget(self.output_edit)

            buttons = QtWidgets.QDialogButtonBox()
            run_button = buttons.addButton(
                "Run Selected",
                _dialog_button_role(QtWidgets, "AcceptRole"),
            )
            run_button.clicked.connect(self._run_selected)
            close_button = buttons.addButton(_dialog_button(QtWidgets, "Close"))
            close_button.clicked.connect(self.reject)
            layout.addWidget(buttons)

            self._refresh()

        def _browse_root(self):
            selected = QtWidgets.QFileDialog.getExistingDirectory(
                self,
                "Select Project Root",
                self.root_edit.text(),
            )
            if selected:
                self.root_edit.setText(selected)
                self._refresh()

        def _project_root(self):
            return Path(self.root_edit.text())

        def _status_text(self, label, path):
            if path.exists():
                return "{}: Exists ({})".format(label, path)
            return "{}: New ({})".format(label, path)

        def _refresh(self):
            root_path = self._project_root()
            pyproject_path = root_path / "pyproject.toml"
            venv_path = root_path / ".venv"
            output_launcher_path = launcher_path(root_path)

            self.init_status.setText(self._status_text("pyproject.toml", pyproject_path))
            self.sync_status.setText(self._status_text(".venv", venv_path))
            self.launcher_status.setText(
                self._status_text(output_launcher_path.name, output_launcher_path)
            )

            self.init_check.setChecked(not pyproject_path.exists())
            self.sync_check.setChecked(not venv_path.exists())
            self.launcher_check.setChecked(not output_launcher_path.exists())

        def _append_output(self, text):
            self.output_edit.appendPlainText(text.rstrip())
            self.output_edit.verticalScrollBar().setValue(
                self.output_edit.verticalScrollBar().maximum()
            )

        def _run_uv(self, args, root_path):
            self._append_output("$ uv {}".format(_format_command(args)))
            result = run_uv(args, root_path)
            output = (result.stdout or "") + (result.stderr or "")
            if output.strip():
                self._append_output(output)
            hint = _uv_failure_hint(output)
            if result.returncode != 0 and hint:
                self._append_output(hint)
            self._append_output("exit code: {}\n".format(result.returncode))
            return result.returncode == 0

        def _run_selected(self):
            root_path = self._project_root()
            if not root_path.is_dir():
                QtWidgets.QMessageBox.warning(
                    self,
                    "Init Project",
                    "Project root does not exist:\n{}".format(root_path),
                )
                return

            run_init = self.init_check.isChecked()
            run_sync = self.sync_check.isChecked()
            write_launcher = self.launcher_check.isChecked()
            if not (run_init or run_sync or write_launcher):
                QtWidgets.QMessageBox.information(
                    self,
                    "Init Project",
                    "No actions are selected.",
                )
                return

            pyproject_path = root_path / "pyproject.toml"
            if run_init and pyproject_path.exists():
                answer = QtWidgets.QMessageBox.question(
                    self,
                    "Init Project",
                    "pyproject.toml already exists. Run uv init anyway?\n{}".format(
                        pyproject_path
                    ),
                )
                if answer != _message_box_button(QtWidgets, "Yes"):
                    return

            if run_sync and not run_init and not pyproject_path.is_file():
                QtWidgets.QMessageBox.warning(
                    self,
                    "Init Project",
                    "uv sync needs pyproject.toml. Select uv init or create pyproject.toml first.",
                )
                return

            output_launcher_path = launcher_path(root_path)
            overwrite = write_launcher and output_launcher_path.exists()
            if overwrite:
                answer = QtWidgets.QMessageBox.question(
                    self,
                    "Init Project",
                    "Overwrite existing launcher?\n{}".format(output_launcher_path),
                )
                if answer != _message_box_button(QtWidgets, "Yes"):
                    return

            try:
                if run_init and not self._run_uv(
                    uv_init_args(self.install_project_check.isChecked()), root_path
                ):
                    self._refresh()
                    return
                if run_sync and not self._run_uv(uv_sync_args(python_version_tag()), root_path):
                    self._refresh()
                    return
                if write_launcher:
                    written_launcher_path = generate_launcher(
                        root_path, include_job=self.include_job_check.isChecked(), overwrite=overwrite
                    )
                    self._append_output("Wrote launcher: {}\n".format(written_launcher_path))
            except Exception as exc:
                self._append_output(str(exc))
                QtWidgets.QMessageBox.critical(self, "Init Project", str(exc))
                self._refresh()
                return

            self._refresh()
            QtWidgets.QMessageBox.information(
                self,
                "Init Project",
                "Selected actions completed.",
            )

    _exec_dialog(Dialog(_dialog_parent()))


def _safe_import_package_name(name):
    value = re.sub(r"\W+", "_", name.strip())
    value = value.strip("_")
    if not value:
        value = "houdini_package"
    if value[0].isdigit():
        value = "_" + value
    return value


def _safe_env_var(name):
    value = re.sub(r"[^0-9A-Za-z]+", "_", name).strip("_").upper()
    if not value:
        value = "HOUDINI_PACKAGE"
    if value[0].isdigit():
        value = "_" + value
    return value


def _toml_string(value):
    # TOML basic strings accept UTF-8, but not JSON's UTF-16 surrogate escapes.
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _write_nvhp_scaffold(root, files, overwrite):
    # Validate the whole layout before changing even the first file. The parent
    # was chosen by the user, but no part of the generated tree may redirect us.
    if _is_directory_link(root) or (root.exists() and not root.is_dir()):
        raise ValueError("Unsafe NVHP project directory: {}".format(root))
    if not overwrite and root.exists() and any(root.iterdir()):
        raise FileExistsError("{} already exists and is not empty.".format(root))
    for path in files:
        parent = root
        for part in path.relative_to(root).parts[:-1]:
            parent /= part
            if _is_directory_link(parent) or (parent.exists() and not parent.is_dir()):
                raise ValueError("Unsafe NVHP directory: {}".format(parent))
        if _is_directory_link(path) or (path.exists() and not path.is_file()):
            raise ValueError("Unsafe NVHP file: {}".format(path))

    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix=".create-") as staging:
        replacements = []
        for index, (path, text) in enumerate(files.items()):
            # Empty scaffolding is only a placeholder, never a reason to erase code.
            if not text and path.exists():
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            staged = Path(staging) / str(index)
            staged.write_text(text, encoding="utf-8")
            replacements.append((staged, path))
        _publish_staged_paths(replacements)


def _pyproject_text(project_name, package_name, version, description, requires_python, subdirs):
    package_data = ['"hpackage.json"']
    package_data.extend('"{}"'.format(subdir.rstrip("/") + "/**/*") for subdir in subdirs)
    package_data_text = ",\n  ".join(package_data)

    return """[build-system]
requires = ["setuptools"]
build-backend = "setuptools.build_meta"

[project]
name = {project_name}
version = {version}
description = {description}
requires-python = {requires_python}
dependencies = []

[tool.setuptools]
package-dir = {{"" = "src"}}

[tool.setuptools.packages.find]
where = ["src"]

[tool.setuptools.package-data]
{package_name} = [
  {package_data}
]
""".format(
        project_name=_toml_string(project_name),
        version=_toml_string(version),
        description=_toml_string(description),
        requires_python=_toml_string(requires_python),
        package_name=_toml_string(package_name),
        package_data=package_data_text,
    )


def _readme_text(project_name, package_name):
    return """# {project_name}

Native venvloader Houdini Package (NVHP) distributed as a Python package.

This package uses the hvenvloader-native package layout. Install it into a
project `.venv` and launch Houdini with the generated hvenvloader launcher.
It is not a standalone vanilla Houdini Package source layout.

## Layout

- `src/{package_name}/__init__.py` is the Python import package root.
- `src/{package_name}/hpackage.json` registers the installed package as an NVHP.
- Houdini assets can be placed under package subdirectories such as `otls`, `scripts`, `toolbar`, and `python_panels`.
""".format(
        project_name=project_name,
        package_name=package_name,
    )


def create_houdini_package(
    save_dir,
    project_name,
    package_name,
    env_var,
    version,
    description,
    requires_python,
    subdirs,
    include_readme=True,
    overwrite=False,
):
    save_dir = Path(save_dir)
    project_name = project_name.strip()
    package_name = _safe_import_package_name(package_name)
    env_var = _safe_env_var(env_var)
    root_path = save_dir / project_name
    package_path = root_path / "src" / package_name

    if not project_name:
        raise ValueError("Project name is required.")
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", project_name):
        raise ValueError("Project name can contain letters, numbers, '.', '_', and '-' only.")
    subdirs = list(subdirs)
    for name in subdirs:
        if not Path(name).parts or Path(name).anchor or ".." in Path(name).parts:
            raise ValueError("Invalid NVHP subdirectory: {}".format(name))

    houdini_package = {
        "hpath": "${}".format(env_var),
        "env": [
            {
                env_var: "$HOUDINI_PACKAGE_PATH/{}".format(package_name),
            }
        ],
    }
    files = {
        root_path / "pyproject.toml": _pyproject_text(
            project_name, package_name, version.strip() or "0.1.0",
            description.strip(), requires_python.strip() or ">=3.10", subdirs,
        ),
        package_path / "__init__.py": "",
        package_path / "hpackage.json": json.dumps(houdini_package, indent=4) + "\n",
    }
    for subdir in subdirs:
        files[package_path / subdir / ".gitkeep"] = ""

    if include_readme:
        files[root_path / "README.md"] = _readme_text(project_name, package_name)
    _write_nvhp_scaffold(root_path, files, overwrite)
    return root_path


def create_houdini_package_tool():
    QtCore, QtWidgets = _qt_modules()

    class Dialog(QtWidgets.QDialog):
        def __init__(self, parent=None):
            super(Dialog, self).__init__(parent)
            self.setWindowTitle("Create NVHP")
            self.setMinimumWidth(560)
            self._auto_package_name = True
            self._auto_env_var = True

            layout = QtWidgets.QVBoxLayout(self)
            form = QtWidgets.QFormLayout()
            layout.addLayout(form)

            self.save_dir_edit = QtWidgets.QLineEdit(str(_default_project_root()))
            self.save_dir_edit.setToolTip(
                "Parent directory where the new NVHP project folder will be created."
            )
            browse_button = QtWidgets.QPushButton("...")
            browse_button.setToolTip("Select the parent directory for the new project.")
            browse_button.clicked.connect(self._browse_save_dir)
            save_dir_layout = QtWidgets.QHBoxLayout()
            save_dir_layout.addWidget(self.save_dir_edit)
            save_dir_layout.addWidget(browse_button)
            form.addRow("Save Directory", save_dir_layout)

            self.generated_folder_edit = QtWidgets.QLineEdit()
            self.generated_folder_edit.setReadOnly(True)
            self.generated_folder_edit.setToolTip(
                "Preview of the project folder created from Save Directory and Project Name."
            )
            form.addRow("Generated Folder", self.generated_folder_edit)

            self.project_name_edit = QtWidgets.QLineEdit("MyHoudiniPackage")
            self.project_name_edit.setToolTip(
                "Name of the project folder and the Python distribution in pyproject.toml. "
                "This name may contain letters, numbers, '.', '_', and '-'."
            )
            self.package_name_edit = QtWidgets.QLineEdit("MyHoudiniPackage")
            self.package_name_edit.setToolTip(
                "Python import name used for src/<name>/ and statements such as "
                "'import MyHoudiniPackage'."
            )
            self.env_var_edit = QtWidgets.QLineEdit("MYHOUDINIPACKAGE")
            self.env_var_edit.setToolTip(
                "Houdini environment variable defined by hpackage.json for the installed "
                "package root."
            )
            self.version_edit = QtWidgets.QLineEdit("0.1.0")
            self.version_edit.setToolTip(
                "Initial Python distribution version written to pyproject.toml."
            )
            self.description_edit = QtWidgets.QLineEdit("My native venvloader Houdini package.")
            self.description_edit.setToolTip(
                "Short Python distribution description written to pyproject.toml."
            )
            self.requires_python_edit = QtWidgets.QLineEdit(">={}".format(python_version_tag()))
            self.requires_python_edit.setToolTip(
                "Python version requirement written to pyproject.toml, for example '>=3.11'. "
                "It should be compatible with Houdini's Python version."
            )

            self.save_dir_edit.textChanged.connect(self._update_generated_folder)
            self.project_name_edit.textChanged.connect(self._sync_generated_names)
            self.package_name_edit.textEdited.connect(self._package_name_edited)
            self.env_var_edit.textEdited.connect(self._env_var_edited)

            form.addRow("Project Name", self.project_name_edit)
            form.addRow("Python Import Name", self.package_name_edit)
            form.addRow("Houdini Env Var", self.env_var_edit)
            form.addRow("Version", self.version_edit)
            form.addRow("Description", self.description_edit)
            form.addRow("Requires Python", self.requires_python_edit)

            group = QtWidgets.QGroupBox("Houdini Directories")
            group.setToolTip(
                "Select the standard Houdini asset directories to create inside the Python "
                "import package."
            )
            group_layout = QtWidgets.QGridLayout(group)
            self.subdir_checks = []
            for index, subdir in enumerate(DEFAULT_HOUDINI_SUBDIRS):
                checkbox = QtWidgets.QCheckBox(subdir)
                checkbox.setToolTip(
                    "Create src/<Python Import Name>/{} and include its contents in the "
                    "Python distribution.".format(subdir)
                )
                checkbox.setChecked(subdir in ("otls", "scripts", "toolbar", "python_panels"))
                self.subdir_checks.append(checkbox)
                group_layout.addWidget(checkbox, index // 2, index % 2)
            layout.addWidget(group)

            self.include_readme_check = QtWidgets.QCheckBox("Create README.md")
            self.include_readme_check.setToolTip(
                "Create a README.md describing the generated NVHP layout."
            )
            self.include_readme_check.setChecked(True)
            self.overwrite_check = QtWidgets.QCheckBox("Overwrite existing files")
            self.overwrite_check.setToolTip(
                "Replace pyproject.toml, hpackage.json and the selected README. "
                "Preserve existing __init__.py and .gitkeep files."
            )
            layout.addWidget(self.include_readme_check)
            layout.addWidget(self.overwrite_check)

            ok_button = _dialog_button(QtWidgets, "Ok")
            cancel_button = _dialog_button(QtWidgets, "Cancel")
            buttons = QtWidgets.QDialogButtonBox(ok_button | cancel_button)
            buttons.button(ok_button).setText("Create")
            buttons.accepted.connect(self._create)
            buttons.rejected.connect(self.reject)
            layout.addWidget(buttons)
            self._update_generated_folder()

        def _browse_save_dir(self):
            selected = QtWidgets.QFileDialog.getExistingDirectory(
                self,
                "Select Save Directory",
                self.save_dir_edit.text(),
            )
            if selected:
                self.save_dir_edit.setText(selected)

        def _package_name_edited(self):
            self._auto_package_name = False
            if self._auto_env_var:
                self.env_var_edit.setText(_safe_env_var(self.package_name_edit.text()))

        def _env_var_edited(self):
            self._auto_env_var = False

        def _sync_generated_names(self, text):
            if self._auto_package_name:
                self.package_name_edit.setText(_safe_import_package_name(text))
            if self._auto_env_var:
                self.env_var_edit.setText(_safe_env_var(self.package_name_edit.text()))
            self._update_generated_folder()

        def _update_generated_folder(self):
            project_name = self.project_name_edit.text().strip()
            if not project_name:
                self.generated_folder_edit.clear()
                return
            self.generated_folder_edit.setText(str(Path(self.save_dir_edit.text()) / project_name))

        def _create(self):
            subdirs = [
                checkbox.text()
                for checkbox in self.subdir_checks
                if checkbox.isChecked()
            ]
            try:
                root_path = create_houdini_package(
                    save_dir=self.save_dir_edit.text(),
                    project_name=self.project_name_edit.text(),
                    package_name=self.package_name_edit.text(),
                    env_var=self.env_var_edit.text(),
                    version=self.version_edit.text(),
                    description=self.description_edit.text(),
                    requires_python=self.requires_python_edit.text(),
                    subdirs=subdirs,
                    include_readme=self.include_readme_check.isChecked(),
                    overwrite=self.overwrite_check.isChecked(),
                )
            except Exception as exc:
                QtWidgets.QMessageBox.critical(self, "Create NVHP", str(exc))
                return

            QtWidgets.QMessageBox.information(
                self,
                "Create NVHP",
                "Created:\n{}".format(root_path),
            )
            self.accept()

    _exec_dialog(Dialog(_dialog_parent()))


def _copy_export_path(source_path, destination_path):
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    if source_path.is_dir():
        shutil.copytree(
            str(source_path),
            str(destination_path),
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
        )
    else:
        shutil.copy2(str(source_path), str(destination_path))


def _export_reserved_name_conflicts(package_dir):
    conflicts = []
    for child in Path(package_dir).iterdir():
        if (
            child.is_dir()
            and child.name in VANILLA_HOUDINI_PACKAGE_DIRS
            and (child / "__init__.py").is_file()
        ):
            conflicts.append(child)
    return conflicts


def _copy_python_sources_for_export(source_root, destination_root):
    source_root = Path(source_root)
    destination_root = Path(destination_root)
    for source_path in source_root.rglob("*.py"):
        relative_path = source_path.relative_to(source_root)
        if "__pycache__" in relative_path.parts:
            continue
        if relative_path.parts and relative_path.parts[0] in VANILLA_HOUDINI_PACKAGE_DIRS:
            continue
        _copy_export_path(source_path, destination_root / relative_path)


def _publish_staged_paths(replacements, finalize=None):
    """Replace or remove (staged=None) paths, keeping backups until finalize succeeds."""
    backups = []
    installed = []
    try:
        for staged, destination in replacements:
            if os.path.lexists(destination):
                backup = destination.with_name(".{}.{}.backup".format(destination.name, uuid.uuid4().hex))
                destination.rename(backup)
                backups.append((backup, destination))
            if staged is not None:
                staged.rename(destination)
                installed.append((staged, destination))
        if finalize is not None:
            finalize()
    except Exception:
        # Backups are outside the temporary directory, even if rollback itself fails.
        for staged, destination in reversed(installed):
            destination.rename(staged)
        for backup, destination in reversed(backups):
            backup.rename(destination)
        raise
    for backup, _ in backups:
        _remove_local_package_path(backup)


def export_nvhp(package_dir, export_dir, overwrite=False):
    if not package_dir or not export_dir:
        raise ValueError("Both the NVHP package and export directories are required.")
    package_dir = Path(package_dir).resolve()
    export_dir = Path(export_dir).resolve()
    if not package_dir.is_dir():
        raise ValueError("NVHP package directory does not exist: {}".format(package_dir))
    if not (package_dir / "hpackage.json").is_file():
        raise ValueError("NVHP package directory must contain hpackage.json: {}".format(package_dir))
    if not (package_dir / "__init__.py").is_file():
        raise ValueError("NVHP package directory must contain __init__.py: {}".format(package_dir))

    package_name = package_dir.name
    if not package_name:
        raise ValueError("The filesystem root cannot be an NVHP package.")
    conflicts = _export_reserved_name_conflicts(package_dir)
    if conflicts:
        raise ValueError(
            "Reserved Houdini directory names cannot also be Python subpackages:\n{}".format(
                "\n".join(str(path) for path in conflicts)
            )
        )
    legacy_python_package_dir = package_dir / "scripts" / "python" / package_name
    if legacy_python_package_dir.exists():
        raise ValueError(
            "NVHP package directory already contains a vanilla scripts/python package path: {}".format(
                legacy_python_package_dir
            )
        )

    if export_dir.is_relative_to(package_dir):
        raise ValueError("Export directory must not be inside the source package directory.")

    exported_package_dir = export_dir / package_name
    exported_json_path = export_dir / "{}.json".format(package_name)
    python_subdir = Path("scripts") / "python" / package_name
    for target in (exported_package_dir, exported_json_path):
        if _is_directory_link(target) or package_dir.is_relative_to(target):
            raise ValueError("Unsafe export destination: {}".format(target))
        if target.exists() and not overwrite:
            raise FileExistsError("{} already exists.".format(target))

    if exported_package_dir.exists() or exported_json_path.exists():
        if not (
            exported_json_path.is_file()
            and (exported_package_dir / python_subdir / "__init__.py").is_file()
            and not (exported_package_dir / ".git").exists()
        ):
            raise ValueError("Refusing to overwrite an unrecognized export: {}".format(exported_package_dir))

    export_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=export_dir, prefix=".nvhp-") as staging:
        staged_package = Path(staging) / package_name
        staged_json = Path(staging) / exported_json_path.name
        _copy_export_path(package_dir / "hpackage.json", staged_json)
        for child in package_dir.iterdir():
            if child.name in VANILLA_HOUDINI_PACKAGE_DIRS:
                _copy_export_path(child, staged_package / child.name)
        _copy_python_sources_for_export(package_dir, staged_package / python_subdir)
        _publish_staged_paths([
            (staged_package, exported_package_dir),
            (staged_json, exported_json_path),
        ])

    return {
        "export_dir": export_dir,
        "package_json": exported_json_path,
        "package_dir": exported_package_dir,
        "python_package_dir": exported_package_dir / python_subdir,
    }


def export_nvhp_tool():
    QtCore, QtWidgets = _qt_modules()

    class Dialog(QtWidgets.QDialog):
        def __init__(self, parent=None):
            super(Dialog, self).__init__(parent)
            self.setWindowTitle("Export NVHP")
            self.setMinimumWidth(620)

            layout = QtWidgets.QVBoxLayout(self)
            form = QtWidgets.QFormLayout()
            layout.addLayout(form)

            self.package_dir_edit = QtWidgets.QLineEdit(str(_default_project_root()))
            package_browse_button = QtWidgets.QPushButton("...")
            package_browse_button.clicked.connect(self._browse_package_dir)
            package_dir_layout = QtWidgets.QHBoxLayout()
            package_dir_layout.addWidget(self.package_dir_edit)
            package_dir_layout.addWidget(package_browse_button)
            form.addRow("NVHP Package Directory", package_dir_layout)

            self.export_dir_edit = QtWidgets.QLineEdit(str(_default_project_root() / "export"))
            export_browse_button = QtWidgets.QPushButton("...")
            export_browse_button.clicked.connect(self._browse_export_dir)
            export_dir_layout = QtWidgets.QHBoxLayout()
            export_dir_layout.addWidget(self.export_dir_edit)
            export_dir_layout.addWidget(export_browse_button)
            form.addRow("Export Directory", export_dir_layout)

            self.output_json_edit = QtWidgets.QLineEdit()
            self.output_json_edit.setReadOnly(True)
            form.addRow("Package JSON", self.output_json_edit)

            self.output_folder_edit = QtWidgets.QLineEdit()
            self.output_folder_edit.setReadOnly(True)
            form.addRow("Package Folder", self.output_folder_edit)

            self.overwrite_check = QtWidgets.QCheckBox("Overwrite existing exported package")
            layout.addWidget(self.overwrite_check)

            self.package_dir_edit.textChanged.connect(self._update_preview)
            self.export_dir_edit.textChanged.connect(self._update_preview)

            ok_button = _dialog_button(QtWidgets, "Ok")
            cancel_button = _dialog_button(QtWidgets, "Cancel")
            buttons = QtWidgets.QDialogButtonBox(ok_button | cancel_button)
            buttons.button(ok_button).setText("Export")
            buttons.accepted.connect(self._export)
            buttons.rejected.connect(self.reject)
            layout.addWidget(buttons)
            self._update_preview()

        def _browse_package_dir(self):
            selected = QtWidgets.QFileDialog.getExistingDirectory(
                self,
                "Select NVHP Package Directory",
                self.package_dir_edit.text(),
            )
            if selected:
                self.package_dir_edit.setText(selected)

        def _browse_export_dir(self):
            selected = QtWidgets.QFileDialog.getExistingDirectory(
                self,
                "Select Export Directory",
                self.export_dir_edit.text(),
            )
            if selected:
                self.export_dir_edit.setText(selected)

        def _update_preview(self):
            source = self.package_dir_edit.text()
            package_name = Path(source).resolve().name if source else ""
            if not package_name or not self.export_dir_edit.text():
                self.output_json_edit.clear()
                self.output_folder_edit.clear()
                return
            export_dir = Path(self.export_dir_edit.text())
            self.output_json_edit.setText(str(export_dir / "{}.json".format(package_name)))
            self.output_folder_edit.setText(str(export_dir / package_name))

        def _export(self):
            try:
                result = export_nvhp(
                    self.package_dir_edit.text(),
                    self.export_dir_edit.text(),
                    overwrite=self.overwrite_check.isChecked(),
                )
            except Exception as exc:
                QtWidgets.QMessageBox.critical(self, "Export NVHP", str(exc))
                return

            QtWidgets.QMessageBox.information(
                self,
                "Export NVHP",
                "Exported:\n{}\n\nPackage JSON:\n{}".format(
                    result["package_dir"],
                    result["package_json"],
                ),
            )
            self.accept()

    _exec_dialog(Dialog(_dialog_parent()))


def _local_package_state_path(project_root):
    return (
        Path(project_root)
        / HVENVLOADER_MANAGED_DIR_NAME
        / LOCAL_PACKAGE_STATE_NAME
    )


def _read_local_package_state(project_root):
    state_path = _local_package_state_path(project_root)
    if _is_directory_link(state_path.parent) or _is_directory_link(state_path):
        raise ValueError("Refusing to use linked local package records: {}".format(state_path))
    if not state_path.is_file():
        return {"version": 1, "packages": {}}

    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("Could not read local package state: {}".format(exc))

    if not isinstance(state, dict) or not isinstance(state.get("packages"), dict):
        raise ValueError("Invalid local package state: {}".format(state_path))
    return state


def _write_local_package_state(project_root, state):
    state_path = _local_package_state_path(project_root)
    packages = state.get("packages", {})
    if not packages:
        if state_path.is_file():
            state_path.unlink()
        try:
            state_path.parent.rmdir()
        except OSError:
            pass
        return

    state_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = state_path.with_name(
        ".{}.{}.tmp".format(state_path.name, uuid.uuid4().hex)
    )
    try:
        temporary_path.write_text(
            json.dumps(state, indent=4, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(str(temporary_path), str(state_path))
    finally:
        temporary_path.unlink(missing_ok=True)


def _validate_local_package_name(package_name):
    package_name = str(package_name).strip()
    if not package_name:
        raise ValueError("Package name is required.")
    if package_name.endswith(".") or Path(package_name).name != package_name:
        raise ValueError("Package name must be a single directory name.")
    if any(character in package_name for character in '<>:"/\\|?*'):
        raise ValueError("Package name contains characters that are not valid on Windows.")
    return package_name


def _local_package_paths(project_root, package_name):
    project_root = Path(project_root)
    package_name = _validate_local_package_name(package_name)
    packages_dir = project_root / "packages"
    return {
        "packages_dir": packages_dir,
        "package_dir": packages_dir / package_name,
        "package_json": packages_dir / "{}.json".format(package_name),
    }


def _managed_package_record(state, name):
    # Windows resolves Widget and widget to one destination. Never let a second
    # spelling bypass the checks on an existing record, including legacy data.
    for other in state["packages"]:
        if name != other and Path(name) == Path(other):
            raise ValueError(
                "Package name {!r} conflicts with managed name {!r}. "
                "Use the recorded spelling and check for duplicate entries.".format(name, other)
            )
    return state["packages"].get(name)


def _unconfirmed_target(packages_dir, record):
    # Legacy records did not distinguish a local directory from an unknown
    # link target. A new, explicitly local installation records null.
    if record and "packages_link_target" not in record and _is_directory_link(packages_dir):
        return packages_dir.resolve()
    return None


def _check_managed_package_parent(packages_dir, record):
    # Normal project directories can be moved as a unit. For a shared packages
    # junction, only the target selected at installation time is managed.
    if _unconfirmed_target(packages_dir, record) is not None:
        raise ValueError("Use Confirm Location in Manage Regular Packages for this legacy installation.")
    target = record.get("packages_link_target")
    expected = Path(target) if target else packages_dir.parent.resolve() / packages_dir.name
    if packages_dir.resolve() != expected:
        raise ValueError("Managed package directory changed location: {}".format(packages_dir))


def _is_directory_link(path):
    path = Path(path)
    if path.is_symlink():
        return True
    try:
        attributes = os.lstat(str(path)).st_file_attributes
        reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        return bool(attributes & reparse_point)
    except (AttributeError, OSError):
        return False


def _remove_directory_link(path):
    path = Path(path)
    if path.is_symlink():
        path.unlink()
    else:
        # Windows junctions require rmdir even after the target has moved.
        path.rmdir()


def _remove_local_package_path(path):
    path = Path(path)
    if not os.path.lexists(path):
        return
    if _is_directory_link(path):
        _remove_directory_link(path)
    elif path.is_dir():
        shutil.rmtree(str(path))
    else:
        path.unlink()


def _create_directory_junction(source_dir, destination_dir):
    source_dir = Path(source_dir).resolve()
    destination_dir = Path(destination_dir)
    destination_dir.parent.mkdir(parents=True, exist_ok=True)
    package_sync._create_directory_link(source_dir, destination_dir)


def _validate_houdini_package_json(package_json):
    package_json = Path(package_json)
    if not package_json.is_file():
        raise ValueError("Package JSON does not exist: {}".format(package_json))
    try:
        value = json.loads(package_json.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("Invalid package JSON {}: {}".format(package_json, exc))
    if not isinstance(value, dict):
        raise ValueError("Package JSON must contain a JSON object: {}".format(package_json))
    return value


def detect_houdini_package_jsons(source_dir):
    source_dir = Path(source_dir)
    if not source_dir.is_dir():
        return []

    candidates = list(source_dir.glob("*.json"))
    priorities = {
        "{}.json".format(source_dir.name).lower(): 0,
        "hpackage.json": 1,
    }

    def sort_key(path):
        return (priorities.get(path.name.lower(), 2), path.name.lower())

    valid_candidates = []
    for candidate in sorted(candidates, key=sort_key):
        try:
            _validate_houdini_package_json(candidate)
        except ValueError:
            continue
        valid_candidates.append(candidate)
    return valid_candidates


def _file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def local_package_status(project_root, package_name, source_dir=None, package_json=None):
    paths = _local_package_paths(project_root, package_name)
    package_dir = paths["package_dir"]
    installed_json = paths["package_json"]
    state = _read_local_package_state(project_root)
    record = _managed_package_record(state, package_dir.name)

    if not os.path.lexists(package_dir):
        directory_state = "missing"
        link_target = None
    elif _is_directory_link(package_dir):
        directory_state = "junction" if os.name == "nt" else "symlink"
        try:
            link_target = package_dir.resolve()
        except OSError:
            link_target = None
    elif package_dir.is_dir():
        directory_state = "directory"
        link_target = None
    else:
        directory_state = "file"
        link_target = None

    json_matches_source = None
    if package_json and Path(package_json).is_file() and installed_json.is_file():
        json_matches_source = _file_sha256(package_json) == _file_sha256(installed_json)

    source_matches_link = None
    if source_dir and link_target is not None:
        try:
            source_matches_link = link_target == Path(source_dir).resolve()
        except OSError:
            source_matches_link = False

    return {
        **paths,
        "managed": record is not None,
        "record": record,
        "unconfirmed_target": _unconfirmed_target(paths["packages_dir"], record),
        "directory_state": directory_state,
        "link_target": link_target,
        "source_matches_link": source_matches_link,
        "json_exists": installed_json.is_file(),
        "json_matches_source": json_matches_source,
    }


_copy_ignore = shutil.ignore_patterns(".git", ".venv", "__pycache__", "*.pyc", "*.pyo")


def _copy_local_package_tree(source_dir, destination_dir):
    shutil.copytree(source_dir, destination_dir, ignore=_copy_ignore)


def _copy_digest(directory, *, source=False):
    """Hash names, kinds and contents without following links in an installed copy."""
    digest = hashlib.sha256()
    children = sorted(directory.iterdir(), key=lambda child: child.name)
    ignored = _copy_ignore(directory, [p.name for p in children]) if source else set()
    for child in children:
        if child.name in ignored:
            continue
        if _is_directory_link(child):
            raise ValueError("Cannot verify a linked path in a package copy: {}".format(child))
        if child.is_dir():
            content = _copy_digest(child, source=source)
            # Imports create disposable bytecode. Still protect user files in that directory.
            if child.name == "__pycache__" and content == hashlib.sha256().hexdigest():
                continue
            digest.update(b"D")
        elif child.is_file():
            if directory.name == "__pycache__" and child.suffix in (".pyc", ".pyo"):
                continue
            content = _file_sha256(child)
            digest.update(b"F")
        else:
            raise ValueError("Cannot verify special file: {}".format(child))
        digest.update(os.fsencode(child.name) + b"\0" + content.encode("ascii"))
    return digest.hexdigest()


def _copy_identity(directory):
    info = directory.stat()
    # On Windows Python 3.11 returns only the low 32 bits of the volume ID.
    device = info.st_dev & 0xffffffff if os.name == "nt" else info.st_dev
    return [device, info.st_ino] if info.st_ino else None


def _check_installed_directory(package_dir, record):
    """Verify ownership before removing an installed directory, including on update."""
    mode = record["directory_mode"]
    if mode == "junction":
        if not _is_directory_link(package_dir) or package_dir.resolve() != Path(record["source_dir"]).resolve():
            raise ValueError("Managed junction has been replaced or redirected: {}".format(package_dir))
    elif mode == "copy":
        if _is_directory_link(package_dir) or not package_dir.is_dir():
            raise ValueError("Managed copy is no longer a real directory: {}".format(package_dir))
        identity = record.get("copy_identity")
        if identity and identity != _copy_identity(package_dir):
            raise ValueError("Managed copy was replaced. Move it aside first: {}".format(package_dir))
        expected = record.get("copy_sha256")
        if not expected:
            # Old records tracked only the JSON. Compare against the original
            # copy inputs, never trust the current destination as its own baseline.
            source = Path(record["source_dir"]).resolve()
            if not source.is_dir() or source.is_relative_to(package_dir.resolve()):
                raise ValueError("Cannot verify legacy copy. Move it aside first: {}".format(package_dir))
            expected = _copy_digest(source, source=True)
        if _copy_digest(package_dir) != expected:
            raise ValueError("Managed copy differs from its original. Move it aside first: {}".format(package_dir))
        return expected
    elif mode != "none":
        raise ValueError("Unknown managed package directory mode: {}".format(mode))


def confirm_local_package_location(project_root, package_name, expected_target):
    """Bind one pre-tracking installation to the shared location shown to the user."""
    package_name = _validate_local_package_name(package_name)
    paths = _local_package_paths(project_root, package_name)
    state = _read_local_package_state(project_root)
    record = _managed_package_record(state, package_name)
    target = _unconfirmed_target(paths["packages_dir"], record)
    if target is None or target != Path(expected_target) or not target.is_dir():
        raise ValueError("The legacy package location is missing or has changed. Refresh and retry.")

    installed_json = target / paths["package_json"].name
    if (_is_directory_link(installed_json) or not installed_json.is_file()
            or installed_json == Path(record["source_json"])
            or _file_sha256(installed_json) != record.get("json_sha256")):
        raise ValueError("Cannot verify the managed package JSON: {}".format(installed_json))
    directory = target / package_name
    if os.path.lexists(directory):
        verified_digest = _check_installed_directory(directory, record)
        if record["directory_mode"] == "copy":
            record["copy_sha256"] = verified_digest
            record["copy_identity"] = _copy_identity(directory)
    record["packages_link_target"] = str(target)
    _check_managed_package_parent(paths["packages_dir"], record)
    _write_local_package_state(project_root, state)


def install_local_houdini_package(
    project_root,
    source_dir,
    package_json,
    package_name=None,
    directory_mode="junction",
    replace=False,
):
    project_root = Path(project_root)
    source_dir = Path(source_dir)
    package_json = Path(package_json)
    if not project_root.is_dir():
        raise ValueError("Project root does not exist: {}".format(project_root))
    if not source_dir.is_dir():
        raise ValueError("Package source directory does not exist: {}".format(source_dir))
    _validate_houdini_package_json(package_json)

    if directory_mode not in LOCAL_PACKAGE_DIRECTORY_MODES:
        raise ValueError("Unknown package directory mode: {}".format(directory_mode))
    if package_name is None:
        package_name = package_json.stem if package_json.name != "hpackage.json" else source_dir.name
    package_name = _validate_local_package_name(package_name)
    paths = _local_package_paths(project_root, package_name)
    packages_dir = paths["packages_dir"]
    destination_dir = paths["package_dir"]
    destination_json = paths["package_json"]

    if _is_directory_link(destination_json) or (
        destination_json.exists() and not destination_json.is_file()
    ):
        raise ValueError("Package JSON destination must be a regular file.")
    if package_json.resolve() == destination_json.resolve():
        raise ValueError("The original package JSON cannot also be the managed copy.")

    state = _read_local_package_state(project_root)
    record = _managed_package_record(state, package_name)
    if record is not None:
        _check_managed_package_parent(packages_dir, record)

    if directory_mode in ("junction", "copy"):
        # Resolve the parent only: replacing an existing junction removes the
        # link, not its target. Check both the input path and its real location.
        destination = packages_dir.resolve() / package_name
        if _is_relative_to_without_links(destination_dir, source_dir) or destination.is_relative_to(source_dir.resolve()):
            raise ValueError("Package destination must not be inside the source directory.")
        for source in (source_dir, package_json):
            if _is_relative_to_without_links(source, destination_dir) or source.resolve().is_relative_to(destination):
                raise ValueError("Package destination would replace its own source: {}".format(source))

    packages_dir.mkdir(parents=True, exist_ok=True)
    destination_exists = os.path.lexists(destination_dir)
    json_exists = destination_json.exists()

    same_junction = False
    if directory_mode == "junction" and destination_exists and _is_directory_link(destination_dir):
        try:
            same_junction = destination_dir.resolve() == source_dir.resolve()
        except OSError:
            same_junction = False

    if directory_mode == "none":
        if not destination_dir.is_dir():
            raise ValueError(
                "None mode requires an existing package directory: {}".format(destination_dir)
            )
    elif destination_exists and not same_junction and not replace:
        raise FileExistsError(
            "Package destination already exists; enable Replace to update it: {}".format(
                destination_dir
            )
        )
    elif destination_exists and not same_junction and record is not None:
        _check_installed_directory(destination_dir, record)

    json_is_same = json_exists and destination_json.is_file() and (
        _file_sha256(package_json) == _file_sha256(destination_json)
    )
    if json_exists and not json_is_same and not replace:
        raise FileExistsError(
            "Package JSON already exists; enable Replace to update it: {}".format(
                destination_json
            )
        )

    with tempfile.TemporaryDirectory(dir=packages_dir, prefix=".install-") as staging:
        replacements = []
        if directory_mode in ("junction", "copy") and not same_junction:
            staged_dir = Path(staging) / package_name
            if directory_mode == "junction":
                _create_directory_junction(source_dir, staged_dir)
            else:
                _copy_local_package_tree(source_dir, staged_dir)
            replacements.append((staged_dir, destination_dir))
        staged_json = destination_json
        if not json_is_same:
            staged_json = Path(staging) / destination_json.name
            shutil.copy2(package_json, staged_json)
            replacements.append((staged_json, destination_json))
        new_record = {
            "directory_mode": directory_mode,
            "source_dir": str(source_dir.resolve()),
            "source_json": str(package_json.resolve()),
            "json_sha256": _file_sha256(staged_json),
        }
        if directory_mode == "copy":
            new_record["copy_sha256"] = _copy_digest(staged_dir)
            new_record["copy_identity"] = _copy_identity(staged_dir)
        new_record["packages_link_target"] = (
            str(packages_dir.resolve()) if _is_directory_link(packages_dir) else None
        )
        state["packages"][package_name] = new_record
        _publish_staged_paths(replacements, lambda: _write_local_package_state(project_root, state))

    return {
        **paths,
        "package_name": package_name,
        "directory_mode": directory_mode,
    }


def remove_local_houdini_package(project_root, package_name, force=False):
    package_name = _validate_local_package_name(package_name)
    paths = _local_package_paths(project_root, package_name)
    state = _read_local_package_state(project_root)
    record = _managed_package_record(state, package_name)
    if record is None:
        raise ValueError(
            "Package is not recorded as managed by hvenvloader: {}".format(package_name)
        )

    package_dir = paths["package_dir"]
    package_json = paths["package_json"]
    _check_managed_package_parent(paths["packages_dir"], record)
    if _is_directory_link(package_json) or (package_json.exists() and not package_json.is_file()):
        raise ValueError("Managed package JSON must be a regular file: {}".format(package_json))
    if record.get("source_json") and Path(record["source_json"]) == package_json.resolve():
        raise ValueError("Refusing to delete the original package JSON: {}".format(package_json))
    mode = record.get("directory_mode")
    if package_json.is_file() and not force:
        installed_hash = _file_sha256(package_json)
        if installed_hash != record.get("json_sha256"):
            raise RuntimeError(
                "Installed package JSON was modified after installation; use force to remove it."
            )

    if mode not in LOCAL_PACKAGE_DIRECTORY_MODES:
        raise RuntimeError("Unknown managed package directory mode: {}".format(mode))
    if os.path.lexists(package_dir):
        _check_installed_directory(package_dir, record)

    removals = [(None, package_json)]
    if mode in ("copy", "junction"):
        removals.append((None, package_dir))
    del state["packages"][package_name]
    _publish_staged_paths(removals, lambda: _write_local_package_state(project_root, state))
    return paths


def manage_local_packages_tool():
    QtCore, QtWidgets = _qt_modules()

    class Dialog(QtWidgets.QDialog):
        def __init__(self, parent=None):
            super(Dialog, self).__init__(parent)
            self.setWindowTitle("Manage Regular Packages")
            self.setMinimumSize(760, 560)

            layout = QtWidgets.QVBoxLayout(self)
            form = QtWidgets.QFormLayout()
            layout.addLayout(form)

            self.root_edit = QtWidgets.QLineEdit(str(_default_project_root()))
            root_browse = QtWidgets.QPushButton("...")
            root_browse.clicked.connect(self._browse_root)
            root_layout = QtWidgets.QHBoxLayout()
            root_layout.addWidget(self.root_edit)
            root_layout.addWidget(root_browse)
            form.addRow("Project Root", root_layout)

            self.managed_combo = QtWidgets.QComboBox()
            form.addRow("Managed Package", self.managed_combo)

            self.source_edit = QtWidgets.QLineEdit()
            source_browse = QtWidgets.QPushButton("...")
            source_browse.clicked.connect(self._browse_source)
            source_layout = QtWidgets.QHBoxLayout()
            source_layout.addWidget(self.source_edit)
            source_layout.addWidget(source_browse)
            form.addRow("Package Directory", source_layout)

            self.json_edit = QtWidgets.QLineEdit()
            json_browse = QtWidgets.QPushButton("...")
            json_browse.clicked.connect(self._browse_json)
            json_layout = QtWidgets.QHBoxLayout()
            json_layout.addWidget(self.json_edit)
            json_layout.addWidget(json_browse)
            form.addRow("Package JSON", json_layout)

            self.name_edit = QtWidgets.QLineEdit()
            form.addRow("Package Name", self.name_edit)

            self.mode_combo = QtWidgets.QComboBox()
            self.mode_combo.addItem("Junction (development)", "junction")
            self.mode_combo.addItem("Copy", "copy")
            self.mode_combo.addItem("None (use existing directory)", "none")
            form.addRow("Directory Mode", self.mode_combo)

            self.replace_check = QtWidgets.QCheckBox(
                "Replace an existing package directory or JSON when installing"
            )
            layout.addWidget(self.replace_check)

            self.status_text = QtWidgets.QPlainTextEdit()
            self.status_text.setReadOnly(True)
            layout.addWidget(self.status_text, 1)

            actions = QtWidgets.QDialogButtonBox()
            self.install_button = actions.addButton(
                "Install / Update", _dialog_button_role(QtWidgets, "ActionRole")
            )
            self.confirm_button = actions.addButton(
                "Confirm Location", _dialog_button_role(QtWidgets, "ActionRole")
            )
            self.confirm_button.clicked.connect(self._confirm_location)
            self.remove_button = actions.addButton(
                "Remove Managed", _dialog_button_role(QtWidgets, "DestructiveRole")
            )
            refresh_button = actions.addButton(
                "Refresh", _dialog_button_role(QtWidgets, "ActionRole")
            )
            close_button = actions.addButton(_dialog_button(QtWidgets, "Close"))
            self.install_button.clicked.connect(self._install)
            self.remove_button.clicked.connect(self._remove)
            refresh_button.clicked.connect(self._refresh)
            close_button.clicked.connect(self.reject)
            layout.addWidget(actions)

            self.root_edit.textChanged.connect(self._refresh)
            self.root_edit.editingFinished.connect(self._reload_managed_packages)
            self.managed_combo.currentIndexChanged.connect(self._managed_package_selected)
            self.source_edit.textChanged.connect(self._source_changed)
            self.json_edit.textChanged.connect(self._json_changed)
            self.name_edit.textChanged.connect(self._refresh)
            self.mode_combo.currentIndexChanged.connect(self._refresh)
            self._reload_managed_packages()
            self._refresh()

        def _browse_root(self):
            selected = QtWidgets.QFileDialog.getExistingDirectory(
                self, "Select Project Root", self.root_edit.text()
            )
            if selected:
                self.root_edit.setText(selected)
                self._reload_managed_packages()

        def _reload_managed_packages(self):
            current_name = self.name_edit.text().strip()
            self.managed_combo.blockSignals(True)
            self.managed_combo.clear()
            self.managed_combo.addItem("Select a managed package...", None)
            try:
                package_names = sorted(
                    _read_local_package_state(self.root_edit.text())["packages"]
                )
            except Exception:
                package_names = []
            selected_index = 0
            for package_name in package_names:
                self.managed_combo.addItem(package_name, package_name)
                if package_name == current_name:
                    selected_index = self.managed_combo.count() - 1
            self.managed_combo.setCurrentIndex(selected_index)
            self.managed_combo.blockSignals(False)

        def _managed_package_selected(self):
            package_name = self.managed_combo.currentData()
            if not package_name:
                return
            try:
                record = _read_local_package_state(
                    self.root_edit.text()
                )["packages"][package_name]
            except (KeyError, ValueError):
                return
            self.name_edit.setText(package_name)
            self.source_edit.setText(record.get("source_dir", ""))
            self.json_edit.setText(record.get("source_json", ""))
            mode_index = self.mode_combo.findData(record.get("directory_mode"))
            if mode_index >= 0:
                self.mode_combo.setCurrentIndex(mode_index)
            self._refresh()

        def _browse_source(self):
            selected = QtWidgets.QFileDialog.getExistingDirectory(
                self, "Select Houdini Package Directory", self.source_edit.text()
            )
            if selected:
                self.source_edit.setText(selected)

        def _browse_json(self):
            selected, _ = QtWidgets.QFileDialog.getOpenFileName(
                self,
                "Select Houdini Package JSON",
                self.json_edit.text() or self.source_edit.text(),
                "JSON Files (*.json);;All Files (*)",
            )
            if selected:
                self.json_edit.setText(selected)

        def _source_changed(self):
            candidates = detect_houdini_package_jsons(self.source_edit.text())
            if candidates:
                self.json_edit.setText(str(candidates[0]))
            elif not self.source_edit.text():
                self.json_edit.clear()
            if self.source_edit.text() and not self.name_edit.text():
                self.name_edit.setText(Path(self.source_edit.text()).name)
            self._refresh()

        def _json_changed(self):
            json_path = Path(self.json_edit.text())
            if json_path.name and json_path.name != "hpackage.json":
                self.name_edit.setText(json_path.stem)
            self._refresh()

        def _refresh(self):
            package_name = self.name_edit.text().strip()
            self.confirm_button.setVisible(False)
            self.install_button.setEnabled(True)
            self.unconfirmed_target = None
            if not package_name:
                self.status_text.setPlainText(
                    "Select a package directory. Valid package JSON files in its root are detected automatically."
                )
                self.remove_button.setEnabled(False)
                return
            try:
                status = local_package_status(
                    self.root_edit.text(),
                    package_name,
                    self.source_edit.text() or None,
                    self.json_edit.text() or None,
                )
            except Exception as exc:
                self.status_text.setPlainText(str(exc))
                self.remove_button.setEnabled(False)
                return

            lines = [
                "Package directory: {}".format(status["package_dir"]),
                "Directory status: {}".format(status["directory_state"]),
                "Package JSON: {}".format(status["package_json"]),
                "JSON status: {}".format("present" if status["json_exists"] else "missing"),
                "Managed by hvenvloader: {}".format("yes" if status["managed"] else "no"),
            ]
            if status["link_target"] is not None:
                lines.append("Link target: {}".format(status["link_target"]))
            if status["json_matches_source"] is not None:
                lines.append(
                    "JSON matches source: {}".format(
                        "yes" if status["json_matches_source"] else "no"
                    )
                )
            if self.mode_combo.currentData() == "none" and status["directory_state"] == "missing":
                lines.append("WARNING: None mode requires the package directory to exist.")
            self.unconfirmed_target = status["unconfirmed_target"]
            if self.unconfirmed_target is not None:
                lines.append("Confirm the original shared packages directory: {}".format(self.unconfirmed_target))
                self.confirm_button.setVisible(True)
                self.install_button.setEnabled(False)
            self.status_text.setPlainText("\n".join(lines))
            self.remove_button.setEnabled(status["managed"] and self.unconfirmed_target is None)

        def _confirm_location(self):
            target = self.unconfirmed_target
            if target is None:
                return
            name = self.name_edit.text().strip()
            yes = _message_box_button(QtWidgets, "Yes")
            no = _message_box_button(QtWidgets, "No")
            answer = QtWidgets.QMessageBox.question(
                self, "Manage Regular Packages",
                "Was {} originally installed in this shared directory?\n\n{}\n\n"
                "Confirmation allows future updates and removal at this location.".format(name, target),
                yes | no, no,
            )
            if answer != yes:
                return
            try:
                confirm_local_package_location(self.root_edit.text(), name, target)
            except Exception as exc:
                QtWidgets.QMessageBox.critical(self, "Manage Regular Packages", str(exc))
            self._refresh()

        def _install(self):
            try:
                result = install_local_houdini_package(
                    self.root_edit.text(),
                    self.source_edit.text(),
                    self.json_edit.text(),
                    package_name=self.name_edit.text(),
                    directory_mode=self.mode_combo.currentData(),
                    replace=self.replace_check.isChecked(),
                )
            except Exception as exc:
                QtWidgets.QMessageBox.critical(
                    self, "Manage Regular Packages", str(exc)
                )
                return
            QtWidgets.QMessageBox.information(
                self,
                "Manage Regular Packages",
                "Installed {}.\n\nRestart Houdini to load the package.".format(
                    result["package_name"]
                ),
            )
            self._reload_managed_packages()
            self._refresh()

        def _remove(self):
            package_name = self.name_edit.text().strip()
            status = local_package_status(self.root_edit.text(), package_name)
            mode = (status.get("record") or {}).get("directory_mode", "unknown")
            message = "Remove the managed JSON"
            if mode == "junction":
                message += " and junction"
            elif mode == "copy":
                message += " and copied package directory"
            message += " for {}?".format(package_name)
            yes = _message_box_button(QtWidgets, "Yes")
            no = _message_box_button(QtWidgets, "No")
            answer = QtWidgets.QMessageBox.question(
                self,
                "Manage Regular Packages",
                message,
                yes | no,
                no,
            )
            if answer != yes:
                return
            try:
                remove_local_houdini_package(
                    self.root_edit.text(), package_name, force=False
                )
            except RuntimeError as exc:
                force_answer = QtWidgets.QMessageBox.question(
                    self,
                    "Manage Regular Packages",
                    "{}\n\nForce removal?".format(exc),
                    yes | no,
                    no,
                )
                if force_answer != yes:
                    return
                try:
                    remove_local_houdini_package(
                        self.root_edit.text(), package_name, force=True
                    )
                except Exception as force_exc:
                    QtWidgets.QMessageBox.critical(
                        self, "Manage Regular Packages", str(force_exc)
                    )
                    return
            except Exception as exc:
                QtWidgets.QMessageBox.critical(
                    self, "Manage Regular Packages", str(exc)
                )
                return
            QtWidgets.QMessageBox.information(
                self,
                "Manage Regular Packages",
                "Removed {}.\n\nRestart Houdini to unload the package completely.".format(
                    package_name
                ),
            )
            self._reload_managed_packages()
            self._refresh()

    _exec_dialog(Dialog(_dialog_parent()))


def uv_tool():
    QtCore, QtWidgets = _qt_modules()

    class Dialog(QtWidgets.QDialog):
        def __init__(self, parent=None):
            super(Dialog, self).__init__(parent)
            self.setWindowTitle("uv")
            self.setMinimumSize(720, 460)

            layout = QtWidgets.QVBoxLayout(self)
            form = QtWidgets.QFormLayout()
            layout.addLayout(form)

            self.root_edit = QtWidgets.QLineEdit(str(_default_project_root()))
            browse_button = QtWidgets.QPushButton("...")
            browse_button.clicked.connect(self._browse_root)
            root_layout = QtWidgets.QHBoxLayout()
            root_layout.addWidget(self.root_edit)
            root_layout.addWidget(browse_button)
            form.addRow("Project Root", root_layout)

            project_group = QtWidgets.QGroupBox("Project")
            project_layout = QtWidgets.QGridLayout(project_group)
            self.install_project_check = QtWidgets.QCheckBox(
                "Install this project into the venv (--package)"
            )
            self.install_project_check.setChecked(True)
            self.install_project_check.setToolTip(
                "Create an installable src-layout setuptools package. "
                "uv sync will install this project into .venv."
            )
            project_layout.addWidget(self.install_project_check, 0, 0, 1, 2)
            project_actions = [
                ("Create project (uv init)", self._init),
                ("Sync venv (uv sync)", lambda: self._run(uv_sync_args(python_version_tag()))),
                ("Update lockfile (uv lock)", lambda: self._run(["lock"])),
                ("Show dependency tree (uv tree)", lambda: self._run(["tree"])),
                ("Write Houdini launcher", self._write_launcher),
            ]
            for index, (label, callback) in enumerate(project_actions):
                button = QtWidgets.QPushButton(label)
                button.clicked.connect(callback)
                project_layout.addWidget(button, index // 2 + 1, index % 2)
            layout.addWidget(project_group)

            package_group = QtWidgets.QGroupBox("Package")
            package_layout = QtWidgets.QGridLayout(package_group)

            self.package_edit = QtWidgets.QLineEdit()
            self.package_edit.setPlaceholderText("Package name, requirement, or local path")
            local_button = QtWidgets.QPushButton("Local...")
            local_button.clicked.connect(self._browse_package_path)
            add_button = QtWidgets.QPushButton("Install package (uv add)")
            add_button.clicked.connect(self._add)
            remove_button = QtWidgets.QPushButton("Remove package (uv remove)")
            remove_button.clicked.connect(self._remove)
            self.editable_check = QtWidgets.QCheckBox("Install as editable (--editable)")
            package_layout.addWidget(QtWidgets.QLabel("Package"), 0, 0)
            package_layout.addWidget(self.package_edit, 0, 1)
            package_layout.addWidget(local_button, 0, 2)
            package_layout.addWidget(self.editable_check, 1, 1)
            package_layout.addWidget(add_button, 1, 2)
            package_layout.addWidget(remove_button, 1, 3)

            package_layout.setColumnStretch(1, 1)
            layout.addWidget(package_group)

            self.output_edit = QtWidgets.QPlainTextEdit()
            self.output_edit.setReadOnly(True)
            layout.addWidget(self.output_edit)

            bottom_layout = QtWidgets.QHBoxLayout()
            clear_log_button = QtWidgets.QPushButton("Clear Log")
            clear_log_button.clicked.connect(self.output_edit.clear)
            bottom_layout.addWidget(clear_log_button)
            bottom_layout.addStretch()

            close_button = QtWidgets.QDialogButtonBox(_dialog_button(QtWidgets, "Close"))
            close_button.rejected.connect(self.reject)
            bottom_layout.addWidget(close_button)
            layout.addLayout(bottom_layout)

        def _browse_root(self):
            selected = QtWidgets.QFileDialog.getExistingDirectory(
                self,
                "Select Project Root",
                self.root_edit.text(),
            )
            if selected:
                self.root_edit.setText(selected)

        def _project_root(self):
            return Path(self.root_edit.text())

        def _browse_package_path(self):
            selected = QtWidgets.QFileDialog.getExistingDirectory(
                self,
                "Select Local Package Directory",
                str(self._project_root()),
            )
            if selected:
                self.package_edit.setText(self._package_path_text(Path(selected)))

        def _package_path_text(self, package_path):
            root = self._project_root()
            try:
                relative_path = package_path.resolve().relative_to(root.resolve())
            except ValueError:
                return str(package_path)

            text = relative_path.as_posix()
            if text == ".":
                return "."
            if not text.startswith("."):
                text = "./" + text
            return text

        def _append_output(self, text):
            self.output_edit.appendPlainText(text.rstrip())
            self.output_edit.verticalScrollBar().setValue(
                self.output_edit.verticalScrollBar().maximum()
            )

        def _run(self, args):
            root = self._project_root()
            self._append_output("$ uv {}".format(_format_command(args)))
            try:
                result = run_uv(args, root)
            except Exception as exc:
                self._append_output(str(exc))
                return

            output = (result.stdout or "") + (result.stderr or "")
            if output.strip():
                self._append_output(output)
            hint = _uv_failure_hint(output)
            if result.returncode != 0 and hint:
                self._append_output(hint)
            self._append_output("exit code: {}\n".format(result.returncode))
            return result

        def _init(self):
            self._run(uv_init_args(self.install_project_check.isChecked()))

        def _add(self):
            package = self.package_edit.text().strip()
            if not package:
                QtWidgets.QMessageBox.warning(self, "uv", "Package requirement is required.")
                return
            args = ["add"]
            if self.editable_check.isChecked():
                args.append("--editable")
            args.append(package)
            self._run(args)

        def _remove(self):
            package = self.package_edit.text().strip()
            if not package:
                QtWidgets.QMessageBox.warning(self, "uv", "Installed package name is required.")
                return
            try:
                messages = remove_uv_package(self._project_root(), package, self._run)
            except Exception as exc:
                self._append_output("Failed to reconcile NVHPs for uv remove: {}".format(exc))
                QtWidgets.QMessageBox.critical(
                    self,
                    "uv remove",
                    "Failed to reconcile NVHPs for uv remove.\n\n{}".format(exc),
                )
                return

            for message in messages:
                self._append_output(message)

        def _write_launcher(self):
            try:
                root = self._project_root()
                output = launcher_path(root)
                overwrite = output.exists()
                if overwrite:
                    answer = QtWidgets.QMessageBox.question(
                        self, "uv", "Overwrite existing launcher?\n{}".format(output)
                    )
                    if answer != _message_box_button(QtWidgets, "Yes"):
                        return
                written = generate_launcher(root, overwrite=overwrite)
            except Exception as exc:
                self._append_output(str(exc))
                return
            self._append_output("Wrote launcher: {}\n".format(written))

    _exec_dialog(Dialog(_dialog_parent()))
