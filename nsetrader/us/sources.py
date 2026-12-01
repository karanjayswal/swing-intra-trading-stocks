"""HTTP for nsetrader.us: every request goes through nsetrader.net (CA bundle, retries, 429 cooldowns).

    Source(offline=None)        .get(url, headers=None, name=None, timeout=20) -> bytes
                                offline=DIR reads DIR/<name> instead of the network (tests, demos)
    sec_headers() -> dict       SEC EDGAR wants a declared User-Agent: a generic one by default
    cache_read(*parts) / cache_write(*parts, data)   best-effort disk cache under net.cache_path("us", ...)

Pacing (per host, shared by all threads, set once on import):
    data.sec.gov, www.sec.gov   0.3 s each, so at most ~6.7 requests a second in all, well under SEC's
                                10 a second (https://www.sec.gov/os/accessing-edgar-data)
    api.nasdaq.com 0.15 s, ts-api.cnbc.com 0.2 s, www.nasdaq.com (RSS) 0.4 s

SEC User-Agent: "nsetrader-research research@example.com" unless $NSETRADER_SEC_USER_AGENT (read with
nsetrader.env.get, so a Vercel environment variable or .env works) says otherwise. Nothing about the
user, the machine or the employer is ever sent.

The cache is optional: on a read-only filesystem (Vercel outside /tmp) every write is skipped quietly.
"""

import os

from nsetrader import env, net

__all__ = ["Source", "OfflineMissing", "sec_headers", "SEC_USER_AGENT_DEFAULT", "cache_read", "cache_write",
           "cache_age"]

SEC_USER_AGENT_DEFAULT = "nsetrader-research research@example.com"

for _host, _gap in (("data.sec.gov", 0.3), ("www.sec.gov", 0.3), ("efts.sec.gov", 0.3),
                    ("api.nasdaq.com", 0.15), ("ts-api.cnbc.com", 0.2), ("www.nasdaq.com", 0.4)):
    if net.min_interval(_host) == net.DEFAULT_MIN_INTERVAL:
        net.set_min_interval(_host, _gap)


class OfflineMissing(net.NetError):
    """Offline mode has no file for this request."""


def sec_headers():
    ua = env.get("NSETRADER_SEC_USER_AGENT", "") or SEC_USER_AGENT_DEFAULT
    return {"User-Agent": ua, "Accept": "application/json, text/xml, */*", "Accept-Encoding": "gzip, deflate"}


class Source:
    """Live (nsetrader.net.fetch) or offline (files in a folder) bytes for a URL."""

    def __init__(self, offline=None):
        self.offline = offline
        self.calls = 0

    @property
    def live(self):
        return not self.offline

    def get(self, url, headers=None, name=None, timeout=20, retries=1):
        if self.offline:
            path = os.path.join(self.offline, name or "")
            if not name or not os.path.isfile(path):
                raise OfflineMissing("offline: no file %s for %s" % (name, url), url=url)
            with open(path, "rb") as fh:
                return fh.read()
        self.calls += 1
        return net.fetch(url, headers=headers, timeout=timeout, retries=retries)


# ------------------------------------------------------------------ best-effort disk cache

def _path(parts):
    return net.cache_path("us", *parts)


def cache_read(*parts):
    """Bytes of a cached file, or None."""
    try:
        with open(_path(parts), "rb") as fh:
            return fh.read()
    except OSError:
        return None


def cache_age(*parts):
    """Seconds since the cached file was written, or None."""
    import time
    try:
        return time.time() - os.path.getmtime(_path(parts))
    except OSError:
        return None


def cache_write(*parts_and_data):
    """cache_write("prices", "nasdaq-AAPL.csv", data). Never raises."""
    *parts, data = parts_and_data
    try:
        net.write_atomic(_path(parts), data)
        return True
    except OSError:
        return False
