# -*- coding: utf-8 -*-
"""Portable PC bootstrap: map the old D:/bdl and D:/bdlrev paths to the
package's app/assets and app/data directories, then run a server script."""
import builtins
import io
import os
import runpy
import sys

APP = os.path.dirname(os.path.abspath(__file__)).replace("\\", "/")
_MAP = []
_DATA_EXT = os.environ.get("BDL_DATA_DIR")
if _DATA_EXT:
    _MAP.append(("D:/bdlrev/data", _DATA_EXT.replace("\\", "/")))
_MAP += [("D:/bdlrev", APP), ("D:/bdl", APP + "/assets")]


def _tr(p):
    try:
        s = os.fspath(p)
    except TypeError:
        return p
    if isinstance(s, bytes):
        return p
    s2 = s.replace("\\", "/")
    if s2 == APP or s2.startswith(APP + "/"):
        return p
    for old, new in _MAP:
        if s2 == old or s2.startswith(old + "/"):
            return new + s2[len(old):]
    return p


def _wrap1(fn):
    def inner(path, *args, **kwargs):
        return fn(_tr(path), *args, **kwargs)
    return inner


def _wrap2(fn):
    def inner(a, b, *args, **kwargs):
        return fn(_tr(a), _tr(b), *args, **kwargs)
    return inner


def install():
    _open = builtins.open

    def _open_tr(file, *args, **kwargs):
        return _open(_tr(file), *args, **kwargs)

    builtins.open = _open_tr
    io.open = _open_tr

    for name in ("stat", "listdir", "makedirs", "remove", "unlink",
                 "rmdir", "chmod", "utime", "scandir", "access", "mkdir"):
        orig = getattr(os, name, None)
        if orig is not None:
            setattr(os, name, _wrap1(orig))
    for name in ("rename", "replace"):
        orig = getattr(os, name, None)
        if orig is not None:
            setattr(os, name, _wrap2(orig))

    import pathlib
    real_path = pathlib.Path

    def _Path(*args, **kwargs):
        if args:
            args = (_tr(args[0]),) + args[1:]
        return real_path(*args, **kwargs)

    pathlib.Path = _Path


def main():
    install()
    if len(sys.argv) < 2:
        print("usage: pc_bootstrap.py <server-script> [args...]")
        return 2
    script = sys.argv[1]
    args = sys.argv[2:]
    sys.argv = [script] + args
    sys.path.insert(0, os.path.join(APP, "vendor"))
    sys.path.insert(0, os.path.join(APP, "server"))
    runpy.run_path(os.path.join(APP, "server", script), run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main())
