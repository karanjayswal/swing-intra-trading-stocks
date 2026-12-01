"""Local settings from `<project>/.env` (KEY=VALUE lines), never overriding the real environment.

    get(key, default="") -> str      the value from os.environ, else from .env, else default
    load(path=None) -> dict          parse a .env file (cached per path); {} when it does not exist

`.env` is gitignored: it holds machine-specific settings and secrets (the Gemini API key and model).
On Vercel there is no `.env`: the project's Environment Variables are read from os.environ. Values are
never logged; callers mask them before showing anything.
Standard library only.
"""

import os
import threading

from nsetrader import PROJECT_ROOT

__all__ = ["get", "load", "ENV_FILE"]

ENV_FILE = os.path.join(PROJECT_ROOT, ".env")
_LOCK = threading.Lock()
_CACHE = {}


def load(path=None):
    """{key: value} from a .env file. Blank lines and '#' comments are skipped, quotes stripped."""
    path = path or os.environ.get("NSETRADER_ENV_FILE") or ENV_FILE
    with _LOCK:
        if path in _CACHE:
            return dict(_CACHE[path])
    out = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].lstrip()
                key, value = line.split("=", 1)
                key, value = key.strip(), value.strip().strip("'\"")
                if key:
                    out[key] = value
    except OSError:
        out = {}
    with _LOCK:
        _CACHE[path] = dict(out)
    return out


def get(key, default=""):
    """os.environ[key] if set and non-empty, else the .env value, else `default`."""
    val = os.environ.get(key, "").strip()
    if val:
        return val
    return load().get(key, default) or default


def _reset():
    """Forget parsed files (tests)."""
    with _LOCK:
        _CACHE.clear()
