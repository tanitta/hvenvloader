from contextlib import ExitStack
import hashlib
import json
import locale
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlparse


LEGACY_EDITABLE_PACKAGE_DIR_NAME = "_hvenvloader_houdini_packages"
STALE_EDITABLE_BOOTSTRAP_JSON_NAME = "_hvenvloader_editable_packages.json"
PYTHON_PATHS_NAME = "_hvenvloader_python_paths.txt"
# Houdini scans *.json in site-packages, so the manifest must not end in .json.
REGULAR_STATE_NAME = "_hvenvloader_regular_packages.state"


def _read_text(path):
    return Path(path).read_text(encoding="utf-8", errors="replace")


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


def _path_from_file_url(url):
    parsed = urlparse(url)
    if parsed.scheme != "file":
        return None

    path = unquote(parsed.path)
    if path.startswith("/") and len(path) > 2 and path[2] == ":":
        path = path[1:]
    if parsed.netloc:
        path = "//{}/{}".format(parsed.netloc, path.lstrip("/"))
    return Path(path)


def _direct_url_data(dist_info_path):
    direct_url_path = dist_info_path / "direct_url.json"
    if not direct_url_path.is_file():
        return {}

    try:
        return json.loads(_read_text(direct_url_path))
    except ValueError:
        return {}


def _top_level_packages(dist_info_path):
    top_level_path = dist_info_path / "top_level.txt"
    if not top_level_path.is_file():
        return []

    packages = []
    for line in _read_text(top_level_path).splitlines():
        line = line.strip()
        if line.isidentifier():
            packages.append(line)
    return packages


def _editable_source_root(dist_info_path):
    data = _direct_url_data(dist_info_path)
    if not data.get("dir_info", {}).get("editable"):
        return None

    url = data.get("url")
    if not url:
        return None

    return _path_from_file_url(url)


def _editable_candidates(dist_info_path):
    source_root = _editable_source_root(dist_info_path)
    if not source_root:
        return []

    package_dirs = []
    top_level_packages = _top_level_packages(dist_info_path)
    for package_name in top_level_packages:
        package_dirs.append(source_root / "src" / package_name)
        package_dirs.append(source_root / package_name)

    if not top_level_packages:
        package_dirs.extend(path.parent for path in (source_root / "src").glob("*/hpackage.json"))
        package_dirs.extend(path.parent for path in source_root.glob("*/hpackage.json"))

    return package_dirs


def _editable_package_dirs(dist_info_path):
    return [path for path in _editable_candidates(dist_info_path) if (path / "hpackage.json").is_file()]


def _update_files(directory, changes):
    """Stage each write beside its destination, rolling back the set on error."""
    if not changes:
        return
    with tempfile.TemporaryDirectory(dir=directory, prefix=".hvenv-") as staging, ExitStack() as undo:
        for index, (path, data) in enumerate(changes.items()):
            staged = Path(staging) / str(index)
            if data is not None:
                staged.write_bytes(data)
            if path.exists():
                backup = staged.with_suffix(".backup")
                path.rename(backup)
                undo.callback(backup.replace, path)
            if data is not None:
                staged.replace(path)
                undo.callback(path.unlink, missing_ok=True)
        undo.pop_all()


def _regular_state(site):
    path = site / REGULAR_STATE_NAME
    if _is_directory_link(path):
        raise ValueError("Refusing a linked NVHP manifest: {}".format(path))
    if not path.exists():
        return {}
    state = json.loads(path.read_bytes())
    if not isinstance(state, dict) or not all(
        Path(name).name == name and name.endswith(".json") and isinstance(digest, str)
        for name, digest in state.items()
    ):
        raise ValueError("Invalid NVHP manifest: {}".format(path))
    return state


def _sync_regular_packages(site):
    """Reconcile only the JSON files that we wrote into this environment."""
    previous = _regular_state(site)
    sources = {
        package.name + ".json": package / "hpackage.json"
        for package in site.iterdir()
        if package.name != LEGACY_EDITABLE_PACKAGE_DIR_NAME
        and package.is_dir() and (package / "hpackage.json").is_file()
    }
    current = {}
    changes = {}
    for name in sorted(previous.keys() | sources.keys()):
        path = site / name
        if _is_directory_link(path) or (path.exists() and not path.is_file()):
            raise ValueError("Unsafe NVHP JSON destination: {}".format(path))
        installed = path.read_bytes() if path.is_file() else None
        owned = installed is not None and previous.get(name) == hashlib.sha256(installed).hexdigest()
        if name not in sources:
            if owned:
                changes[path] = None
            elif installed is not None:
                print("hvenvloader: keeping modified NVHP JSON: {}".format(path), file=sys.stderr)
            continue
        data = sources[name].read_bytes()
        if installed is not None and not owned:
            # An older installation may have an identical, untracked copy.
            # Matching content alone is not permission to remove it later.
            if installed == data:
                continue
            raise FileExistsError("Refusing to overwrite an unmanaged or modified NVHP JSON: {}".format(path))
        current[name] = hashlib.sha256(data).hexdigest()
        if data != installed:
            changes[path] = data

    if current != previous or changes:
        _update_regular_files(site, changes, current)


def _update_regular_files(site, changes, state):
    changes[site / REGULAR_STATE_NAME] = (
        json.dumps(state, sort_keys=True).encode("utf-8") if state else None
    )
    _update_files(site, changes)


def _is_directory_link(path):
    if path.is_symlink():
        return True

    try:
        file_attributes = path.lstat().st_file_attributes
    except (AttributeError, OSError):
        return False
    return bool(file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _clear_editable_package_dir(editable_package_path):
    if editable_package_path.exists() or editable_package_path.is_symlink():
        if _is_directory_link(editable_package_path) or not editable_package_path.is_dir():
            print(
                "hvenvloader: refusing to clear editable package path because "
                "it is not a managed directory: {}".format(editable_package_path),
                file=sys.stderr,
            )
            return False
    else:
        editable_package_path.mkdir(parents=True)

    for child in editable_package_path.iterdir():
        try:
            if child.is_dir() and not child.is_symlink():
                child.rmdir()
            else:
                child.unlink()
        except OSError as exc:
            print(
                "hvenvloader: failed to remove generated editable package entry {}: {}".format(
                    child,
                    exc,
                ),
                file=sys.stderr,
            )
    return True


def _remove_legacy_editable_package_dir(site_packages_path):
    legacy_path = site_packages_path / LEGACY_EDITABLE_PACKAGE_DIR_NAME
    if not legacy_path.is_dir() or _is_directory_link(legacy_path):
        return

    children = list(legacy_path.iterdir())
    if any(
        not (child.is_file() and child.suffix == ".json")
        and not _is_directory_link(child)
        for child in children
    ):
        print(
            "hvenvloader: not removing legacy editable package directory because "
            "it contains an unrecognized entry: {}".format(legacy_path),
            file=sys.stderr,
        )
        return

    if not _clear_editable_package_dir(legacy_path):
        return
    try:
        legacy_path.rmdir()
    except OSError as exc:
        print(
            "hvenvloader: failed to remove legacy editable package directory {}: {}".format(
                legacy_path,
                exc,
            ),
            file=sys.stderr,
        )


def _same_resolved_path(left, right):
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return False


def _create_windows_directory_link(source_path, link_path):
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link_path), str(source_path)],
        capture_output=True,
        check=False,
    )
    if result.returncode == 0:
        return

    try:
        os.symlink(str(source_path), str(link_path), target_is_directory=True)
    except OSError as symlink_exc:
        output = _decode_subprocess_output(result.stdout) + _decode_subprocess_output(
            result.stderr
        )
        detail = output.strip() or str(symlink_exc)
        raise OSError(detail)


def _create_directory_link(source_path, link_path):
    source_path = Path(source_path)
    link_path = Path(link_path)

    if link_path.exists() or link_path.is_symlink():
        if _same_resolved_path(link_path, source_path):
            return
        raise FileExistsError("{} already exists and points somewhere else.".format(link_path))

    link_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        _create_windows_directory_link(source_path, link_path)
    else:
        os.symlink(str(source_path), str(link_path), target_is_directory=True)


def _sync_editable_package(editable_package_path, package_dir):
    source_json_path = package_dir / "hpackage.json"
    if not source_json_path.is_file():
        return

    link_path = editable_package_path / package_dir.name
    _create_directory_link(package_dir, link_path)

    destination_json_path = editable_package_path / "{}.json".format(package_dir.name)
    shutil.copyfile(str(source_json_path), str(destination_json_path))


def _remove_stale_editable_bootstrap_json(site_packages_path):
    bootstrap_json_path = site_packages_path / STALE_EDITABLE_BOOTSTRAP_JSON_NAME
    if bootstrap_json_path.is_file():
        bootstrap_json_path.unlink()


def _is_absolute_path_text(text):
    return (
        Path(text).is_absolute()
        or text.startswith("\\\\")
        or (len(text) > 2 and text[1] == ":" and text[2] in ("\\", "/"))
    )


def _pth_python_paths(site_packages_path):
    paths = []
    seen = set()

    for pth_path in sorted(site_packages_path.glob("*.pth")):
        for raw_line in _read_text(pth_path).splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("#", "import ", "import\t")):
                continue

            path = Path(line)
            if not _is_absolute_path_text(line):
                path = site_packages_path / line
            if not path.exists():
                continue

            key = str(path.resolve())
            if key in seen:
                continue
            seen.add(key)
            paths.append(path)

    return paths


def _write_python_paths_file(site_packages_path, paths):
    python_paths_path = site_packages_path / PYTHON_PATHS_NAME
    if _is_directory_link(python_paths_path):
        raise ValueError("Refusing a linked Python path list: {}".format(python_paths_path))
    if not paths:
        if python_paths_path.is_file():
            python_paths_path.unlink()
        return

    text = "\n".join(str(path) for path in paths) + "\n"
    _update_files(site_packages_path, {python_paths_path: text.encode("utf-8")})


def _discover_editables(site):
    # setuptools can install a finder via an import-only .pth instead of listing
    # the checkout. Resolve conventional flat and src layouts from metadata.
    paths = {path.resolve(): path for path in _pth_python_paths(site)}
    packages = {}
    for dist in sorted(site.glob("*.dist-info")):
        for candidate in _editable_candidates(dist):
            if (candidate / "hpackage.json").is_file():
                packages.setdefault(candidate.resolve(), candidate)
            elif not (candidate / "__init__.py").is_file() and not candidate.with_suffix(".py").is_file():
                continue
            paths.setdefault(candidate.parent.resolve(), candidate.parent)
    return list(paths.values()), list(packages.values())


def sync_houdini_package_jsons(site_packages_path, editable_package_path=None):
    site_packages_path = Path(site_packages_path)
    if not site_packages_path.is_dir():
        return

    paths, editable_package_dirs = _discover_editables(site_packages_path)
    _write_python_paths_file(site_packages_path, paths)
    _remove_legacy_editable_package_dir(site_packages_path)

    _sync_regular_packages(site_packages_path)

    if editable_package_path is None:
        return

    editable_package_path = Path(editable_package_path)
    if not editable_package_dirs:
        if editable_package_path.exists() or editable_package_path.is_symlink():
            if not _clear_editable_package_dir(editable_package_path):
                _remove_stale_editable_bootstrap_json(site_packages_path)
                return
            try:
                editable_package_path.rmdir()
            except OSError:
                pass
        _remove_stale_editable_bootstrap_json(site_packages_path)
        return

    _remove_stale_editable_bootstrap_json(site_packages_path)
    if not _clear_editable_package_dir(editable_package_path):
        return

    synced_count = 0
    for package_dir in editable_package_dirs:
        try:
            _sync_editable_package(editable_package_path, package_dir)
            synced_count += 1
        except OSError as exc:
            print(
                "hvenvloader: failed to sync editable NVHP {}: {}".format(
                    package_dir,
                    exc,
                ),
                file=sys.stderr,
            )
    if not synced_count:
        try:
            editable_package_path.rmdir()
        except OSError:
            pass


def main(argv):
    if len(argv) not in (2, 3):
        return 2

    editable_package_path = None
    if len(argv) == 3:
        editable_package_path = argv[2]

    sync_houdini_package_jsons(argv[1], editable_package_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
