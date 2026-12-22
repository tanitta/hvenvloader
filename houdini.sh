#!/bin/bash
HOUDINI_EXE="@HOUDINI_EXE@"
HOUDINI_USER_PREF_DIR="@HOUDINI_USER_PREF_DIR@"
HVENVLOADER="@HVENVLOADER@"
export HOUDINI_USER_PREF_DIR HVENVLOADER
export HVENVLOADER_LAUNCHER=1

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 1
VENV_PYTHON="$SCRIPT_DIR/.venv/bin/python"
if [ -x "$VENV_PYTHON" ]; then
    VERSION="$("$VENV_PYTHON" -I -S -c 'import sys; print("%d.%d" % sys.version_info[:2])')" || exit 1
    PYTHON_SITE_PACKAGES="$SCRIPT_DIR/.venv/lib/python$VERSION/site-packages"
elif [ -x "$SCRIPT_DIR/.venv/Scripts/python.exe" ]; then
    VENV_PYTHON="$SCRIPT_DIR/.venv/Scripts/python.exe"
    PYTHON_SITE_PACKAGES="$SCRIPT_DIR/.venv/Lib/site-packages"
else
    echo "hvenvloader: missing project Python in $SCRIPT_DIR/.venv. Run uv sync first." >&2
    exit 1
fi

HVENVLOADER_PROJECT_PACKAGE_DIR="$SCRIPT_DIR/packages"
HVENVLOADER_EDITABLE_PACKAGE_DIR="$SCRIPT_DIR/.hvenvloader/editable_packages"
HVENVLOADER_PYTHON_PATHS="$PYTHON_SITE_PACKAGES/_hvenvloader_python_paths.txt"
PACKAGE_SYNC="$HVENVLOADER/scripts/python/hvenvloader/package_sync.py"
HOUDINI_EXE="$HOUDINI_EXE" "$VENV_PYTHON" -I -S "$PACKAGE_SYNC" "$PYTHON_SITE_PACKAGES" "$HVENVLOADER_EDITABLE_PACKAGE_DIR" || exit 1

HVENVLOADER_PYTHONPATH="$PYTHON_SITE_PACKAGES"
if [ -f "$HVENVLOADER_PYTHON_PATHS" ]; then
    while IFS= read -r python_path || [ -n "$python_path" ]; do
        if [ -n "$python_path" ]; then
            HVENVLOADER_PYTHONPATH="$HVENVLOADER_PYTHONPATH:$python_path"
        fi
    done < "$HVENVLOADER_PYTHON_PATHS"
fi
export PYTHONPATH="$HVENVLOADER_PYTHONPATH${PYTHONPATH:+:$PYTHONPATH}"

HOUDINI_PACKAGE_DIR="$PYTHON_SITE_PACKAGES"
if [ -d "$HVENVLOADER_PROJECT_PACKAGE_DIR" ]; then
    HOUDINI_PACKAGE_DIR="$HVENVLOADER_PROJECT_PACKAGE_DIR:$HOUDINI_PACKAGE_DIR"
fi
if [ -d "$HVENVLOADER_EDITABLE_PACKAGE_DIR" ]; then
    HOUDINI_PACKAGE_DIR="$HOUDINI_PACKAGE_DIR:$HVENVLOADER_EDITABLE_PACKAGE_DIR"
fi
export HOUDINI_PACKAGE_DIR

exec "$HOUDINI_EXE" "$@"
