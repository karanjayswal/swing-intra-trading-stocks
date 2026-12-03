"""HTTPS for nsetrader: CA bundle, retries, per-host rate limits, NSE cookie session, disk cache.

Every HTTPS request in the package goes through fetch(). Certificate verification is never turned off.

CA bundle (ssl_context), first that exists and loads:
    1. $NSETRADER_CA_BUNDLE
    2. $SSL_CERT_FILE
    3. PROJECT_ROOT/cacert.pem
    4. Python's default context. If that fails certificate verification on macOS, the System and
       SystemRootCertificates keychains are exported once (`security find-certificate -a -p ...`) to
       .cache/ca-macos.pem and used instead.
  An environment variable that points at a missing or unreadable file is skipped with a warning.

fetch(): a generic desktop-browser User-Agent (no personal details), gzip/deflate decoding, exponential
backoff with jitter on HTTP 5xx, timeouts and connection errors (`retries` extra attempts), a per-host
minimum interval between requests that is shared by all threads (slots are reserved under a lock and
slept outside it), and RateLimited on HTTP 429 with no retry. After a 429 the host cools down for
Retry-After seconds (30 s when absent, at most 15 min): calls in that window raise RateLimited at once
without touching the network, so a burst of threads cannot turn one 429 into a retry storm.

Session: a cookie jar plus default headers. nse_session() is primed with GET https://www.nseindia.com/
(and https://www.nseindia.in/) before the first API call, re-primed every 10 minutes, and re-primed once
and retried when an API call answers 401 or 403.

Disk cache: cache_path() is under PROJECT_ROOT/.cache/ (or $NSETRADER_CACHE when set, which the tests
use); cached(key, max_age_s, producer) keeps bytes there with atomic writes and one producer per key.

Verified from this network on 2026-11-24 (behind a TLS-intercepting proxy):
  - Python's bundled OpenSSL does not trust the proxy CA; ./cacert.pem does.
  - query1/query2.finance.yahoo.com /v8/finance/chart/... answer HTTP 429 "Too Many Requests" (IP
    rate-limited; not a TLS problem).
  - https://www.nseindia.com/ answers 403 but sets Akamai cookies (_abck, bm_sz, AKA_A2).
    https://www.nseindia.com/api/* answers 301 -> https://www.nseindia.in/api/*; urllib follows it and
    the cookie jar keeps the two domains apart. /api/marketStatus, /api/holiday-master,
    /api/event-calendar, /api/corporate-board-meetings, /api/corporates-corporateActions and
    /api/allIndices answered 200 even without cookies. /api/quote-equity answers 403 "Access Denied"
    even with primed cookies (bot manager); /api/historical/indicesHistory answers an HTML page.
  - archives.nseindia.com needs no cookies.
"""

import gzip
import hashlib
import http.client
import http.cookiejar
import json
import os
import random
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import defaultdict

from nsetrader import PROJECT_ROOT

__all__ = ["NetError", "RateLimited", "ssl_context", "ca_info", "resolve_ca_bundle", "fetch", "fetch_json",
           "Session", "nse_session", "cache_path", "cached", "write_atomic", "set_min_interval",
           "min_interval", "USER_AGENT", "NSE_HOME", "NSE_API"]

USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
}

NSE_HOME = "https://www.nseindia.com/"
NSE_API = "https://www.nseindia.com/api/"

MACOS_KEYCHAINS = ("/Library/Keychains/System.keychain",
                   "/System/Library/Keychains/SystemRootCertificates.keychain")


ERROR_BODY_MAX = 2048


class NetError(Exception):
    """A request failed. .status is the HTTP status (None for network/TLS errors), .url, .host, and .body: the
    first ERROR_BODY_MAX bytes of a 4xx answer (an API's own reason, e.g. Gemini's "Invalid JSON payload"), or None.
    The body is never put in the message: callers decide what of it is safe to show."""

    def __init__(self, message, status=None, url=None, host=None, body=None):
        super().__init__(message)
        self.status = status
        self.url = url
        self.host = host
        self.body = body


class RateLimited(NetError):
    """HTTP 429 (or the host is still cooling down after one). .retry_after is seconds or None."""

    def __init__(self, message, status=429, url=None, host=None, retry_after=None):
        super().__init__(message, status=status, url=url, host=host)
        self.retry_after = retry_after


def _warn(msg):
    try:
        sys.stderr.write("nsetrader: %s\n" % msg)
    except Exception:
        pass


# ------------------------------------------------------------------ TLS

_CTX_LOCK = threading.Lock()
_CTX = None
_CTX_INFO = {}


def resolve_ca_bundle(environ=None, root=None):
    """(path, source, skipped) for the CA bundle to use, or (None, "default", skipped).

    Order: $NSETRADER_CA_BUNDLE, $SSL_CERT_FILE, <root>/cacert.pem. `skipped` lists the candidates that
    were set but missing, as (source, path). Pure function of `environ` and `root` (testable)."""
    env = os.environ if environ is None else environ
    root = PROJECT_ROOT if root is None else root
    candidates = [("NSETRADER_CA_BUNDLE", env.get("NSETRADER_CA_BUNDLE")),
                  ("SSL_CERT_FILE", env.get("SSL_CERT_FILE")),
                  ("cacert.pem", os.path.join(root, "cacert.pem"))]
    skipped = []
    for source, path in candidates:
        if not path:
            continue
        if os.path.isfile(path):
            return path, source, skipped
        if source != "cacert.pem":
            skipped.append((source, path))
    return None, "default", skipped


def _context_from(path):
    ctx = ssl.create_default_context(cafile=path)
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def ssl_context():
    """The shared SSLContext (cached). See the module docstring for the resolution order."""
    global _CTX, _CTX_INFO
    with _CTX_LOCK:
        if _CTX is not None:
            return _CTX
        env = dict(os.environ)
        while True:
            path, source, skipped = resolve_ca_bundle(env)
            for s, p in skipped:
                _warn("$%s points to %s, which does not exist; ignoring it" % (s, p))
                env.pop(s, None)
            if path is None:
                _CTX = ssl.create_default_context()
                _CTX_INFO = {"path": None, "source": "default"}
                return _CTX
            try:
                _CTX = _context_from(path)
                _CTX_INFO = {"path": path, "source": source}
                return _CTX
            except (ssl.SSLError, OSError, ValueError) as e:
                _warn("could not load CA bundle %s (%s): %s; trying the next one" % (path, source, e))
                if source == "cacert.pem":
                    _CTX = ssl.create_default_context()
                    _CTX_INFO = {"path": None, "source": "default"}
                    return _CTX
                env.pop(source, None)


def ca_info():
    """{"path": str|None, "source": "NSETRADER_CA_BUNDLE"|"SSL_CERT_FILE"|"cacert.pem"|"default"|"macos-keychain"}"""
    ssl_context()
    return dict(_CTX_INFO)


def reset_ssl_context():
    """Forget the cached context (tests, or after changing the environment)."""
    global _CTX, _CTX_INFO
    with _CTX_LOCK:
        _CTX = None
        _CTX_INFO = {}
    _OPENERS.clear()


def _export_macos_keychain():
    out = cache_path("ca-macos.pem")
    try:
        fresh = os.path.getsize(out) > 1000 and time.time() - os.path.getmtime(out) < 7 * 86400
    except OSError:
        fresh = False
    if not fresh:
        keychains = [k for k in MACOS_KEYCHAINS if os.path.exists(k)]
        if not keychains:
            return None
        pem = subprocess.run(["security", "find-certificate", "-a", "-p"] + keychains,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60, check=False).stdout
        if b"BEGIN CERTIFICATE" not in pem:
            return None
        write_atomic(out, pem)
    return out


def _switch_to_keychain():
    """Called after a verification failure with the default context. True if a new context is in place."""
    global _CTX, _CTX_INFO
    if sys.platform != "darwin":
        return False
    with _CTX_LOCK:
        if _CTX_INFO.get("source") == "macos-keychain":
            return True
        if _CTX_INFO.get("source") not in (None, "default"):
            return False
        try:
            path = _export_macos_keychain()
            if not path:
                return False
            _CTX = _context_from(path)
            _CTX_INFO = {"path": path, "source": "macos-keychain"}
        except Exception as e:  # pragma: no cover - depends on the machine
            _warn("could not export the macOS keychain roots: %s" % e)
            return False
    _OPENERS.clear()
    return True


_OPENERS = {}


def _default_opener():
    ctx = ssl_context()
    op = _OPENERS.get(id(ctx))
    if op is None:
        op = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx))
        _OPENERS.clear()
        _OPENERS[id(ctx)] = op
    return op


# ------------------------------------------------------------------ per-host rate limits

HOST_MIN_INTERVAL = {
    "query1.finance.yahoo.com": 1.0,
    "query2.finance.yahoo.com": 1.0,
    "priceapi.moneycontrol.com": 0.15,
    "www.nseindia.com": 0.4,
    "www.nseindia.in": 0.4,
    "archives.nseindia.com": 0.15,
    "nsearchives.nseindia.com": 0.15,
    "127.0.0.1": 0.0,
    "localhost": 0.0,
}
DEFAULT_MIN_INTERVAL = 0.25
COOLDOWN_DEFAULT_S = 30.0
COOLDOWN_MAX_S = 900.0

_RL_LOCK = threading.Lock()
_NEXT_SLOT = {}
_COOLDOWN_UNTIL = {}


def set_min_interval(host, seconds):
    """Minimum seconds between two requests to `host`, across all threads."""
    with _RL_LOCK:
        HOST_MIN_INTERVAL[host] = float(seconds)


def min_interval(host):
    return HOST_MIN_INTERVAL.get(host, DEFAULT_MIN_INTERVAL)


def _wait_turn(host):
    gap = min_interval(host)
    if gap <= 0:
        return 0.0
    with _RL_LOCK:
        now = time.monotonic()
        slot = max(now, _NEXT_SLOT.get(host, 0.0))
        _NEXT_SLOT[host] = slot + gap
    wait = slot - now
    if wait > 0:
        time.sleep(wait)
    return wait


def _check_cooldown(host, url):
    with _RL_LOCK:
        until = _COOLDOWN_UNTIL.get(host, 0.0)
    left = until - time.time()
    if left > 0:
        raise RateLimited("%s is cooling down after HTTP 429 (%d s left)" % (host, int(left) + 1),
                          url=url, host=host, retry_after=left)


def _start_cooldown(host, retry_after):
    try:
        secs = float(retry_after)
    except (TypeError, ValueError):
        secs = COOLDOWN_DEFAULT_S
    secs = max(1.0, min(secs, COOLDOWN_MAX_S))
    with _RL_LOCK:
        _COOLDOWN_UNTIL[host] = max(_COOLDOWN_UNTIL.get(host, 0.0), time.time() + secs)
    return secs


# A host that refused with HTTP 403 even after the session re-primed its cookies is remembered for REFUSED_S:
# www.nseindia.com/api refuses every automated request since 2026-12-03 (Akamai), and each refusal used to cost a
# re-prime (two home-page fetches) plus a retry, several times per analysis, which pushed the news block past its
# 30 s budget on Vercel. While remembered, requests to that host fail at once with the same 403. Archive hosts
# (archives.nseindia.com, nsearchives.nseindia.com) are separate hosts and unaffected.
REFUSED_S = 1800
_REFUSED_UNTIL = {}


def _check_refused(host, url):
    with _RL_LOCK:
        until = _REFUSED_UNTIL.get(host, 0.0)
    left = until - time.time()
    if left > 0:
        raise NetError("HTTP 403 from %s (it refused automated requests; not asking again for %d min)"
                       % (host, int(left // 60) + 1), status=403, url=url, host=host)


def _mark_refused(host):
    with _RL_LOCK:
        _REFUSED_UNTIL[host] = time.time() + REFUSED_S


def refused_hosts():
    """{host: seconds left} for the hosts remembered as refusing (for status pages and tests)."""
    now = time.time()
    with _RL_LOCK:
        return {h: int(u - now) for h, u in _REFUSED_UNTIL.items() if u > now}


def clear_cooldowns():
    with _RL_LOCK:
        _COOLDOWN_UNTIL.clear()
        _NEXT_SLOT.clear()
        _REFUSED_UNTIL.clear()


def _backoff(attempt):
    time.sleep(min(8.0, 0.5 * (2 ** (attempt - 1))) * (0.75 + random.random() * 0.5))


# ------------------------------------------------------------------ fetch

def _decode(raw, encoding):
    enc = (encoding or "").lower()
    try:
        if "gzip" in enc:
            return gzip.decompress(raw)
        if "deflate" in enc:
            try:
                return zlib.decompress(raw)
            except zlib.error:
                return zlib.decompress(raw, -zlib.MAX_WBITS)
    except (OSError, EOFError, zlib.error):
        return raw  # mislabelled body: hand back what we got
    return raw


def _is_cert_error(err):
    reason = getattr(err, "reason", err)
    return isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(reason)


def fetch(url, *, headers=None, data=None, timeout=20, retries=2, session=None):
    """GET (or POST when `data` is given) `url` and return the body as bytes.

    Raises RateLimited on HTTP 429 (no retry) and NetError for anything else that fails after
    `retries` extra attempts (5xx, timeouts, connection errors). Other 4xx fail at once, except that
    a `session` with reprime_on_auth re-primes its cookies once on 401/403 and retries."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    hdrs = dict(DEFAULT_HEADERS)
    if session is not None:
        hdrs.update(session.headers)
    if headers:
        hdrs.update(headers)
    body = data
    if isinstance(data, dict):
        body = urllib.parse.urlencode(data).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif isinstance(data, str):
        body = data.encode("utf-8")
    _check_refused(host, url)
    if session is not None:
        session.ensure_primed()

    attempt = 0
    reprimed = False
    tls_switched = False
    while True:
        _check_cooldown(host, url)
        if _wait_turn(host) > 0:
            _check_cooldown(host, url)  # a 429 may have arrived while this thread waited for its slot
        req = urllib.request.Request(url, data=body, headers=hdrs)
        try:
            opener = session.opener() if session is not None else _default_opener()
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
                enc = resp.headers.get("Content-Encoding", "")
            return _decode(raw, enc)
        except urllib.error.HTTPError as e:
            status = e.code
            retry_after = e.headers.get("Retry-After") if e.headers else None
            err_body = None
            if 400 <= status < 500 and status != 429:
                try:
                    # the error body is compressed like any answer (we ask for gzip): decode it the same way
                    err_body = _decode(e.read(), e.headers.get("Content-Encoding", "") if e.headers else "")
                    err_body = err_body[:ERROR_BODY_MAX]
                except Exception:
                    err_body = None
            try:
                e.close()
            except Exception:
                pass
            if status == 429:
                secs = _start_cooldown(host, retry_after)
                raise RateLimited("HTTP 429 (rate limited) from %s; not retrying for %d s" % (host, int(secs)),
                                  url=url, host=host, retry_after=secs)
            if status in (401, 403) and session is not None and session.reprime_on_auth and not reprimed:
                reprimed = True
                session.prime(force=True)
                continue
            if status == 403 and session is not None and reprimed:
                _mark_refused(host)                    # fresh cookies did not help: stop asking for a while
            if status >= 500 and attempt < retries:
                attempt += 1
                _backoff(attempt)
                continue
            raise NetError("HTTP %d from %s" % (status, host), status=status, url=url, host=host, body=err_body)
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError,
                http.client.HTTPException, ssl.SSLError, OSError) as e:
            if _is_cert_error(e):
                if not tls_switched and _switch_to_keychain():
                    tls_switched = True
                    continue
                raise NetError("TLS certificate verification failed for %s. Point $NSETRADER_CA_BUNDLE at "
                               "the proxy's CA bundle (certificate checks are never disabled)" % host,
                               url=url, host=host)
            if attempt < retries:
                attempt += 1
                _backoff(attempt)
                continue
            reason = getattr(e, "reason", None) or e
            raise NetError("could not reach %s: %s" % (host, reason), url=url, host=host)


def fetch_json(url, **kw):
    """fetch() and parse JSON. A non-JSON answer (NSE serves HTML for dead endpoints) is a NetError."""
    raw = fetch(url, **kw)
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        host = (urllib.parse.urlsplit(url).hostname or "")
        snippet = raw[:60].decode("utf-8", "replace").strip().replace("\n", " ")
        raise NetError("expected JSON from %s, got %r" % (host, snippet), status=200, url=url, host=host)


# ------------------------------------------------------------------ sessions

class Session:
    """A cookie jar plus default headers, optionally primed by GETting `prime_urls` first.

    Priming ignores HTTP errors (NSE answers 403 to the home page but still sets its cookies)."""

    def __init__(self, headers=None, prime_urls=None, prime_headers=None, reprime_on_auth=True,
                 prime_max_age=600):
        self.headers = dict(headers or {})
        if isinstance(prime_urls, str):
            prime_urls = [prime_urls]
        self.prime_urls = list(prime_urls or [])
        self.prime_headers = dict(prime_headers or {})
        self.reprime_on_auth = reprime_on_auth
        self.prime_max_age = prime_max_age
        self.jar = http.cookiejar.CookieJar()
        self.primed_at = 0.0
        self.prime_count = 0
        self._lock = threading.Lock()
        self._opener = None
        self._ctx = None

    def opener(self):
        ctx = ssl_context()
        if self._opener is None or self._ctx is not ctx:
            self._opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx),
                                                       urllib.request.HTTPCookieProcessor(self.jar))
            self._ctx = ctx
        return self._opener

    def prime(self, force=False):
        with self._lock:
            if not force and self.primed_at and time.time() - self.primed_at < self.prime_max_age:
                return
            hdrs = dict(DEFAULT_HEADERS)
            hdrs["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            hdrs.update(self.prime_headers)
            for url in self.prime_urls:
                host = (urllib.parse.urlsplit(url).hostname or "").lower()
                try:
                    _check_cooldown(host, url)
                    _wait_turn(host)
                    with self.opener().open(urllib.request.Request(url, headers=hdrs), timeout=15) as r:
                        r.read(1 << 16)
                except urllib.error.HTTPError as e:
                    try:
                        e.close()
                    except Exception:
                        pass
                except Exception:
                    pass  # priming is best effort; the API call reports the real error
            self.primed_at = time.time()
            self.prime_count += 1

    def ensure_primed(self):
        if not self.prime_urls:
            return
        if not self.primed_at or time.time() - self.primed_at >= self.prime_max_age:
            self.prime()

    def cookies(self):
        return {c.name: c.value for c in self.jar}


_NSE_LOCK = threading.Lock()
_NSE_SESSION = None


def nse_session():
    """The shared NSE session: primed with https://www.nseindia.com/ cookies, Referer set,
    re-primed on 401/403."""
    global _NSE_SESSION
    with _NSE_LOCK:
        if _NSE_SESSION is None:
            _NSE_SESSION = Session(
                headers={"Referer": NSE_HOME, "Accept": "application/json, text/plain, */*"},
                prime_urls=[NSE_HOME, "https://www.nseindia.in/"],
                reprime_on_auth=True)
        return _NSE_SESSION


# ------------------------------------------------------------------ disk cache

def cache_root():
    return os.environ.get("NSETRADER_CACHE") or os.path.join(PROJECT_ROOT, ".cache")


def cache_path(*parts):
    """A path under PROJECT_ROOT/.cache/ (or $NSETRADER_CACHE); parent folders are created."""
    root = cache_root()
    if not parts:
        os.makedirs(root, exist_ok=True)
        return root
    clean = []
    for p in parts:
        for seg in str(p).replace("\\", "/").split("/"):
            if seg in ("", ".", ".."):
                continue
            clean.append(seg)
    path = os.path.join(root, *clean) if clean else root
    os.makedirs(os.path.dirname(path) if clean else path, exist_ok=True)
    return path


def write_atomic(path, data):
    """Write bytes (or str) to `path` through a temp file + os.replace."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = "%s.tmp-%d-%d" % (path, os.getpid(), threading.get_ident())
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


_SAFE = re.compile(r"[^A-Za-z0-9._\-/]")
_KEY_LOCKS = defaultdict(threading.Lock)
_KEY_LOCKS_GUARD = threading.Lock()


def _key_path(key):
    k = _SAFE.sub("_", str(key)).strip("/")
    k = "/".join(seg for seg in k.split("/") if seg not in ("", ".", ".."))
    if not k or len(k) > 180:
        k = (k[:80] + "-" if k else "") + hashlib.sha1(str(key).encode("utf-8")).hexdigest()
    return cache_path("http", k)


def cached(key, max_age_s, producer, *, stale_on_error=False):
    """Bytes for `key` from the disk cache when younger than `max_age_s` (None = forever), else
    producer() (whose bytes are then stored). With stale_on_error, an old copy is returned when the
    producer raises. One producer runs per key at a time."""
    path = _key_path(key)
    with _KEY_LOCKS_GUARD:
        lock = _KEY_LOCKS[path]
    with lock:
        try:
            age = time.time() - os.path.getmtime(path)
            have = True
        except OSError:
            age, have = None, False
        if have and (max_age_s is None or age <= max_age_s):
            with open(path, "rb") as fh:
                return fh.read()
        try:
            data = producer()
        except Exception:
            if stale_on_error and have:
                with open(path, "rb") as fh:
                    return fh.read()
            raise
        if isinstance(data, str):
            data = data.encode("utf-8")
        write_atomic(path, data)
        return data
