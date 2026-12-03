"""Vercel entry point: the local app (app/server.py) as one Vercel Python Function.

Vercel's Python runtime loads a top-level class named `handler` that inherits from
BaseHTTPRequestHandler. vercel.json rewrites every path (/, /static/*, /api/*) to this function, so
the same Handler serves the page and the JSON API exactly as `python3 app/server.py` does locally.

Differences from the local server (all in this file or behind `server.hosted`):
- no background jobs: POST /api/pick, /api/analyze, /api/news-picks and /api/us-pick run inside the request
  and return the finished job (the next request may reach another instance, and nothing runs between
  requests); every stage keeps to the 300 s ceiling (the picker's live check and news read the time left,
  news-picks gives the news 60 s, the US pick 240 s);
- the Host check is skipped (the platform routes by Host) and the CSRF check compares Origin with
  the deployment's own host;
- the cache lives in /tmp (the only writable folder on Vercel) and lasts as long as the instance;
- optional access key: set NSETRADER_ACCESS_KEY in the Vercel project's environment variables to
  require it (HTTP Basic auth, any user name, the key as the password). Without it the site is public.
- Gemini (news sentiment): GEMINI_API_KEY (and optionally GEMINI_MODEL, GEMINI_MAX_CALLS_PER_HOUR) from the
  project's environment variables; without a key the lexicon reads the headlines. The key never appears in
  an answer (GET /api/status shows only gemini.status()).
"""
import os
import sys
import threading
import time
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_DIR = os.path.join(ROOT, "app")

if os.environ.get("VERCEL"):
    # the deployment's files are read-only; /tmp is writable (per instance, not shared)
    os.environ.setdefault("NSETRADER_CACHE", "/tmp/nsetrader-cache")

for p in (ROOT, APP_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

import server as appserver  # noqa: E402  (app/server.py)


class HostedServer:
    """What Handler reads from self.server, for a serverless instance (kept between warm requests)."""

    def __init__(self):
        self.hosted = True
        self.mock = False
        self.mock_delay = 0.0
        self.mock_state = "open"
        self.verbose = bool(os.environ.get("NSETRADER_VERBOSE"))
        self.jobs = appserver.JobRegistry()
        self.started = time.time()
        self.ticker_cache = None
        self.ticker_lock = threading.Lock()
        self.news_cache = {}
        self.news_lock = threading.Lock()
        self.heatmap_cache = {}
        self.heatmap_lock = threading.Lock()
        self.holdings_cache = {}
        self.holdings_lock = threading.Lock()
        self.holdings_store = None
        self.server_address = ("0.0.0.0", 443)


SERVER = HostedServer()


class handler(appserver.Handler):
    """The app's Handler with the hosted server object, one request per connection."""

    def __init__(self, request, client_address, server):
        super().__init__(request, client_address, SERVER)

    def parse_request(self):
        """vercel.json rewrites every path to /api/index?__path=/<original path>. Vercel normally hands
        the function the original URL; if it hands over the rewritten one, restore the original."""
        ok = super().parse_request()
        if ok:
            parts = urllib.parse.urlsplit(self.path)
            if parts.path in ("/api/index", "/api/index.py"):
                pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                orig = [v for k, v in pairs if k == "__path"]
                rest = [(k, v) for k, v in pairs if k != "__path"]
                if orig:
                    path = orig[0] if orig[0].startswith("/") else "/" + orig[0]
                    self.path = urllib.parse.quote(path, safe="/:@!$&'()*+,;=-._~") + (
                        "?" + urllib.parse.urlencode(rest) if rest else "")
        return ok

    def handle(self):
        # serve exactly one request; never wait on a keep-alive connection inside a function
        self.close_connection = True
        self.handle_one_request()
