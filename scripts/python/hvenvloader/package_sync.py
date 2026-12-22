from contextlib import ExitStack, contextmanager
import hashlib
import json
import locale
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlparse
from uuid import uuid4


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


def _editable_candidates(dist_info_path, source_root):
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
    # Shelf removal must still work when the user has moved the checkout.
    source = _editable_source_root(dist_info_path)
    if not source or not source.is_dir():
        return []
    return [path for path in _editable_candidates(dist_info_path, source) if (path / "hpackage.json").is_file()]


def _check_file_destination(path):
    if _is_directory_link(path) or (os.path.lexists(path) and not path.is_file()):
        raise ValueError("Expected a regular file at {}".format(path))


@contextmanager
def _staging_directory(parent, prefix):
    if os.name != "nt":
        with tempfile.TemporaryDirectory(dir=parent, prefix=prefix) as staging:
            yield Path(staging)
        return

    # Python 3.13+ creates TemporaryDirectory with a private Windows ACL.
    # Renamed children keep those permissions, so a sync run as administrator
    # can lock out the normal launcher. Inherit the destination ACL instead.
    staging = parent / (prefix + uuid4().hex)
    staging.mkdir()
    try:
        yield staging
    finally:
        shutil.rmtree(staging)


def _update_files(directory, changes):
    """Stage each write beside its destination, rolling back the set on error."""
    if not changes:
        return
    for path in changes:
        _check_file_destination(path)
    with _staging_directory(directory, ".hvenv-") as staging, ExitStack() as undo:
        for index, (path, data) in enumerate(changes.items()):
            staged = staging / str(index)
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


def _sync_regular_packages(site, editable_packages=()):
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

    # Houdini processes both files even when their basenames are identical.
    # Only allow a switch when the previous JSON is absent or queued for removal.
    for package in editable_packages:
        path = site / (package.name + ".json")
        if path in changes and changes[path] is None:
            continue
        if path in changes or os.path.lexists(path):
            raise FileExistsError(
                "Editable NVHP {} conflicts with a regular package JSON at {}. "
                "Check the regular installation or move the old JSON out of site-packages.".format(
                    package, path
                )
            )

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


def _is_generated_overlay(path):
    if _is_directory_link(path) or not path.is_dir():
        return False
    links, json_names = set(), set()
    for child in path.iterdir():
        if _is_directory_link(child):
            links.add(child.name)
        elif child.is_file() and child.suffix == ".json":
            json_names.add(child.stem)
        else:
            return False
    return links == json_names


def _remove_legacy_editable_package_dir(site_packages_path):
    legacy_path = site_packages_path / LEGACY_EDITABLE_PACKAGE_DIR_NAME
    if not legacy_path.exists():
        return
    if not _is_generated_overlay(legacy_path):
        print("hvenvloader: keeping unrecognized legacy overlay: {}".format(legacy_path), file=sys.stderr)
        return
    shutil.rmtree(legacy_path)


def _replace_overlay(path, packages):
    if _is_directory_link(path.parent) or (os.path.lexists(path) and not _is_generated_overlay(path)):
        raise ValueError("Refusing to replace an unmanaged NVHP overlay: {}".format(path))
    if not packages and not path.exists():
        return

    path.parent.mkdir(parents=True, exist_ok=True)
    with _staging_directory(path.parent, ".overlay-") as staging:
        staged = staging / "new"
        previous = staging / "old"
        for package in packages:
            try:
                _sync_editable_package(staged, package)
            except OSError as exc:
                raise OSError("Failed to sync editable NVHP {}: {}".format(package, exc)) from exc
        if path.exists():
            path.rename(previous)
        if packages:
            try:
                staged.rename(path)
            except OSError:
                if previous.exists():
                    previous.rename(path)
                raise


def _same_resolved_path(left, right):
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return False


def _create_windows_directory_link(source_path, link_path):
    result = subprocess.run(
        'cmd.exe /d /v:off /s /c mklink /J "%HV_LINK%" "%HV_SOURCE%"',
        env=dict(os.environ, HV_LINK=str(link_path), HV_SOURCE=str(source_path)),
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
    if not paths:
        _check_file_destination(python_paths_path)
        if python_paths_path.is_file():
            python_paths_path.unlink()
        return

    text = "\n".join(str(path) for path in paths) + "\n"
    _update_files(site_packages_path, {python_paths_path: text.encode("utf-8")})


def _check_broken_overlay_links(overlay, sources, packages):
    if _is_directory_link(overlay.parent) or not _is_generated_overlay(overlay):
        return
    found = {path.name for path in packages}
    for link in overlay.iterdir():
        if link.name in found or not _is_directory_link(link) or link.is_dir():
            continue
        target = link.resolve()
        if target.parent in sources or (target.parent.name == "src" and target.parent.parent in sources):
            raise FileNotFoundError(
                "Missing editable NVHP directory: {}. Restore the package or update the editable install.".format(
                    target
                )
            )


def _discover_editables(site, overlay=None):
    # setuptools can install a finder via an import-only .pth instead of listing
    # the checkout. Resolve conventional flat and src layouts from metadata.
    paths = {path.resolve(): path for path in _pth_python_paths(site)}
    packages = {}
    sources = set()
    for dist in sorted(site.glob("*.dist-info")):
        source = _editable_source_root(dist)
        if source is None:
            continue
        if not source.is_dir():
            raise FileNotFoundError(
                "Missing editable source for {}: {}. Restore it, reinstall from its new location "
                "or remove the dependency with uv remove.".format(dist.name, source)
            )
        sources.add(source.resolve())
        for candidate in _editable_candidates(dist, source):
            if (candidate / "hpackage.json").is_file():
                packages.setdefault(candidate.resolve(), candidate)
            elif not (candidate / "__init__.py").is_file() and not candidate.with_suffix(".py").is_file():
                continue
            paths.setdefault(candidate.parent.resolve(), candidate.parent)
    if overlay is not None and sources:
        _check_broken_overlay_links(Path(overlay), sources, packages.values())
    return list(paths.values()), list(packages.values())


def sync_houdini_package_jsons(site_packages_path, editable_package_path=None):
    site_packages_path = Path(site_packages_path)
    if not site_packages_path.is_dir():
        raise FileNotFoundError("Missing site-packages: {}".format(site_packages_path))

    _check_file_destination(site_packages_path / PYTHON_PATHS_NAME)
    paths, packages = _discover_editables(site_packages_path, editable_package_path)
    _remove_legacy_editable_package_dir(site_packages_path)
    _sync_regular_packages(site_packages_path, packages if editable_package_path is not None else ())
    if editable_package_path is not None:
        _replace_overlay(Path(editable_package_path), packages)
        _remove_stale_editable_bootstrap_json(site_packages_path)
    _write_python_paths_file(site_packages_path, paths)


def houdini_python_version(executable):
    """Look for the versioned hython shipped alongside a Houdini executable."""
    versions = {
        match[1] for path in Path(executable).parent.glob("hython*")
        if (match := re.fullmatch(r"hython(\d+\.\d+)(?:\.exe)?", path.name)) and path.is_file()
    }
    return versions.pop() if len(versions) == 1 else None


def main(argv):
    if len(argv) not in (2, 3):
        return 2

    editable_package_path = None
    if len(argv) == 3:
        editable_package_path = argv[2]

    try:
        executable = os.environ.get("HOUDINI_EXE")
        if executable and os.environ.get("HVENVLOADER_LAUNCHER") == "1":
            expected = houdini_python_version(executable)
            actual = "{}.{}".format(*sys.version_info[:2])
            if expected and actual != expected:
                raise ValueError(
                    "Houdini uses Python {}, but the project uses {}. Run uv sync --python {}.".format(
                        expected, actual, expected
                    )
                )
        sync_houdini_package_jsons(argv[1], editable_package_path)
    except (OSError, ValueError) as exc:
        print("hvenvloader: package sync failed: {}".format(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
