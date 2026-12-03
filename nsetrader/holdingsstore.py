"""Anonymous portfolios: validation and storage (docs/design/holdings.md §2, §3).

    clean(holdings) -> (holdings, merged)      validate and merge lots; raises HoldingsError(field, message)
    merge(rows) -> (rows, merged)              one row per symbol (qty summed, price weighted, earliest date)
    get_store() -> Store                       Upstash (env) > file (local) > none (hosted, not set up)
    set_store(store) / MemoryStore(seed)       mock mode and tests

    store.status() / create(holdings) -> (portfolio, edit_key) / get(pid) / update(pid, key, holdings, version)
    store.delete(pid, key) / verify(pid, key) / list(limit)

A stored document holds only the random id, the alias generated from it, timestamps, a version, the SHA-256
of the edit key and per holding the symbol, quantity, average price and buying date: nothing that names a
person. The edit key itself is returned once by create() and never stored or logged.

Standard library only; Upstash is plain HTTPS through nsetrader.net (CA bundle, never unverified).
"""

import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets
import threading

from nsetrader import PROJECT_ROOT

__all__ = ["clean", "merge", "alias_for", "new_id", "valid_id", "get_store", "set_store", "reset_store",
           "MemoryStore", "FileStore", "UpstashStore", "NoStore", "HoldingsError", "StoreError", "LimitError",
           "BadKey", "VersionConflict", "MAX_HOLDINGS", "ID_RE", "KEY_RE"]

MAX_HOLDINGS = 100
MAX_QTY = 10_000_000
MAX_PRICE = 1_000_000.0
MIN_DATE = dt.date(1990, 1, 1)
DEFAULT_MAX_NEW_PER_HOUR = 20
DEFAULT_MAX_TOTAL = 2000
ID_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"       # no l, o, 0, 1
ID_LEN = 10
ID_RE = re.compile(r"^[a-z2-9]{10}$")
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{20,100}$")
SETUP_HINT = ("Holdings storage is not set up: connect Upstash Redis to the Vercel project "
              "(docs/design/holdings.md §9).")

ADJECTIVES = ("Quiet", "Brave", "Calm", "Swift", "Bright", "Bold", "Clever", "Gentle", "Lucky", "Noble",
              "Patient", "Steady", "Sunny", "Wise", "Witty", "Keen", "Silver", "Golden", "Amber", "Coral",
              "Crimson", "Emerald", "Indigo", "Jade", "Misty", "Rapid", "Royal", "Rustic", "Scarlet", "Silent",
              "Sturdy", "Tidy", "Vivid", "Warm", "Zesty", "Breezy", "Cosmic", "Daring", "Eager", "Fearless",
              "Frosty", "Humble", "Jolly", "Lively", "Mellow", "Nimble", "Plucky", "Proud", "Serene", "Shiny",
              "Smart", "Snowy", "Spry", "Stellar", "Tranquil", "Upbeat", "Valiant", "Velvet", "Wandering",
              "Wild", "Young", "Zen", "Agile", "Placid")
ANIMALS = ("Falcon", "Tiger", "Peacock", "Elephant", "Cheetah", "Leopard", "Panther", "Otter", "Heron", "Kestrel",
           "Mongoose", "Bison", "Gazelle", "Lynx", "Macaque", "Mynah", "Nilgai", "Oriole", "Pangolin", "Parrot",
           "Python", "Rhino", "Robin", "Sambar", "Sparrow", "Stork", "Swan", "Tortoise", "Turtle", "Wolf",
           "Yak", "Zebra", "Badger", "Beaver", "Crane", "Dolphin", "Eagle", "Egret", "Finch", "Fox", "Gaur",
           "Hawk", "Hornbill", "Ibis", "Jackal", "Kingfisher", "Koel", "Langur", "Lion", "Magpie", "Marten",
           "Owl", "Panda", "Pelican", "Puffin", "Quail", "Raven", "Seal", "Shrike", "Squirrel", "Starling",
           "Tern", "Wagtail", "Whale")


class HoldingsError(ValueError):
    """Bad holdings input; `field` is the JSON path (holdings, holdings[3].qty)."""

    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


class StoreError(RuntimeError):
    """The store cannot answer (not set up, unreachable). The message is safe to show."""


class LimitError(StoreError):
    """A public-site cap was reached (new portfolios this hour, portfolios in all)."""


class BadKey(PermissionError):
    """The edit key does not open this portfolio."""


class VersionConflict(RuntimeError):
    """The portfolio changed since the version the edit started from."""

    def __init__(self, current):
        super().__init__("This portfolio was changed elsewhere (now version %d). Reload it and edit again." % current)
        self.current = current


# ------------------------------------------------------------------ validation

def _now():
    from nsetrader import market
    return market.now_ist().replace(microsecond=0)


def _symbol(raw, field):
    from nsetrader import symbols
    if not isinstance(raw, str) or not raw.strip():
        raise HoldingsError(field, "Each holding needs an NSE symbol (for example RELIANCE.NS).")
    try:
        sym = symbols.normalize(raw.strip())
    except ValueError:
        raise HoldingsError(field, "“%s” is not an NSE symbol." % raw.strip()[:30])
    if not symbols.is_valid(sym):
        raise HoldingsError(field, "“%s” is not an NSE symbol." % raw.strip()[:30])
    return sym


def _qty(raw, field):
    if isinstance(raw, bool):
        raise HoldingsError(field, "The quantity must be a whole number of shares.")
    if isinstance(raw, str):
        raw = raw.replace(",", "").strip()
        try:
            raw = float(raw)
        except ValueError:
            raise HoldingsError(field, "The quantity must be a whole number of shares.")
    if not isinstance(raw, (int, float)) or raw != raw or abs(raw - round(raw)) > 1e-9:
        raise HoldingsError(field, "The quantity must be a whole number of shares.")
    q = int(round(raw))
    if not 1 <= q <= MAX_QTY:
        raise HoldingsError(field, "The quantity must be between 1 and %s shares." % format(MAX_QTY, ","))
    return q


def _price(raw, field):
    if isinstance(raw, bool):
        raise HoldingsError(field, "The average price must be a number of rupees.")
    if isinstance(raw, str):
        txt = raw.replace(",", "").replace("₹", "").strip()
        try:
            raw = float(txt)
        except ValueError:
            raise HoldingsError(field, "The average price must be a number of rupees.")
    if not isinstance(raw, (int, float)) or raw != raw:
        raise HoldingsError(field, "The average price must be a number of rupees.")
    p = round(float(raw), 2)
    if not 0.01 <= p <= MAX_PRICE:
        raise HoldingsError(field, "The average price must be between ₹0.01 and ₹10,00,000.")
    return p


def _buy_date(raw, field, today):
    if raw in (None, ""):
        return None
    if not isinstance(raw, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw.strip()):
        raise HoldingsError(field, "The buying date must look like 2025-06-12.")
    try:
        d = dt.date.fromisoformat(raw.strip())
    except ValueError:
        raise HoldingsError(field, "The buying date is not a real date.")
    if d < MIN_DATE or d > today:
        raise HoldingsError(field, "The buying date must be between 1990-01-01 and today.")
    return d.isoformat()


def merge(rows):
    """One row per symbol, in first-seen order: quantity summed, average price weighted by quantity, the
    earliest buying date. Returns (rows, how many rows were folded into an earlier one)."""
    out, by_sym, merged = [], {}, 0
    for r in rows:
        sym = r["symbol"]
        if sym in by_sym:
            m = by_sym[sym]
            q = m["qty"] + r["qty"]
            m["avg_price"] = round((m["avg_price"] * m["qty"] + r["avg_price"] * r["qty"]) / q, 2)
            m["qty"] = q
            dates = [d for d in (m.get("buy_date"), r.get("buy_date")) if d]
            m["buy_date"] = min(dates) if dates else None
            merged += 1
        else:
            m = {"symbol": sym, "qty": r["qty"], "avg_price": r["avg_price"], "buy_date": r.get("buy_date")}
            by_sym[sym] = m
            out.append(m)
    return out, merged


def clean(holdings, today=None):
    """Validated, merged holdings (docs/design/holdings.md §2). Only symbol, qty, avg_price and buy_date are
    kept from each row; anything else a client sends is dropped."""
    today = today or _now().date()
    if not isinstance(holdings, list):
        raise HoldingsError("holdings", "holdings must be a list of {symbol, qty, avg_price, buy_date?}.")
    if not holdings:
        raise HoldingsError("holdings", "Add at least one holding.")
    if len(holdings) > MAX_HOLDINGS * 3:
        raise HoldingsError("holdings", "A portfolio holds at most %d stocks." % MAX_HOLDINGS)
    rows = []
    for i, h in enumerate(holdings):
        f = "holdings[%d]" % i
        if not isinstance(h, dict):
            raise HoldingsError(f, "Each holding must be an object {symbol, qty, avg_price, buy_date?}.")
        rows.append({"symbol": _symbol(h.get("symbol"), f + ".symbol"),
                     "qty": _qty(h.get("qty"), f + ".qty"),
                     "avg_price": _price(h.get("avg_price"), f + ".avg_price"),
                     "buy_date": _buy_date(h.get("buy_date"), f + ".buy_date", today)})
    out, merged = merge(rows)
    for h in out:
        if h["qty"] > MAX_QTY:
            raise HoldingsError("holdings", "%s adds up to %s shares across its rows; the most is %s."
                                % (h["symbol"], format(h["qty"], ","), format(MAX_QTY, ",")))
    if len(out) > MAX_HOLDINGS:
        raise HoldingsError("holdings", "A portfolio holds at most %d stocks (this one has %d)."
                            % (MAX_HOLDINGS, len(out)))
    return out, merged


# ------------------------------------------------------------------ ids, aliases, keys

def new_id():
    return "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LEN))


def valid_id(pid):
    return isinstance(pid, str) and bool(ID_RE.match(pid))


def alias_for(pid):
    """A friendly, generated name ("Quiet Falcon") from the id; never chosen by a person."""
    h = hashlib.sha256(("alias:" + str(pid)).encode("utf-8")).digest()
    return "%s %s" % (ADJECTIVES[h[0] % len(ADJECTIVES)], ANIMALS[h[1] % len(ANIMALS)])


def _hash_key(key):
    return hashlib.sha256(("nsetrader-holdings:" + key).encode("utf-8")).hexdigest()


def _key_ok(doc, key):
    if not isinstance(key, str) or not KEY_RE.match(key) or not doc.get("edit_hash"):
        return False
    return hmac.compare_digest(_hash_key(key), doc["edit_hash"])


def public(doc):
    """The fields anyone may see (never edit_hash)."""
    return {"id": doc["id"], "alias": doc.get("alias") or alias_for(doc["id"]), "created_at": doc.get("created_at"),
            "updated_at": doc.get("updated_at"), "version": int(doc.get("version") or 1),
            "count": len(doc.get("holdings") or []),
            "holdings": [dict(h) for h in (doc.get("holdings") or [])]}


def _list_row(doc):
    p = public(doc)
    return {"id": p["id"], "alias": p["alias"], "count": p["count"], "created_at": p["created_at"],
            "updated_at": p["updated_at"]}


def _epoch(iso):
    try:
        return dt.datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _int_env(name, default):
    from nsetrader import env
    try:
        v = int(env.get(name, str(default)))
        return v if v > 0 else default
    except ValueError:
        return default


# ------------------------------------------------------------------ stores

class Store:
    """The portfolio logic over five primitives each backend implements:
    _load(pid) -> doc|None, _save(doc), _remove(pid), _ids(limit) -> [pid newest first], _total() -> int,
    _bump_hour(hour_key) -> count after this creation."""

    backend = "base"

    def __init__(self):
        self.max_new_per_hour = _int_env("NSETRADER_HOLDINGS_MAX_NEW_PER_HOUR", DEFAULT_MAX_NEW_PER_HOUR)
        self.max_total = _int_env("NSETRADER_HOLDINGS_MAX_TOTAL", DEFAULT_MAX_TOTAL)

    def status(self):
        return {"backend": self.backend, "ready": True, "reason": None}

    def limits(self):
        return {"max_holdings": MAX_HOLDINGS, "max_new_per_hour": self.max_new_per_hour,
                "max_total": self.max_total}

    def create(self, holdings):
        """(public portfolio, edit_key). `holdings` must already be clean()ed."""
        if self._total() >= self.max_total:
            raise LimitError("The site holds its maximum of %d portfolios; no new ones for now." % self.max_total)
        now = _now()
        if self._bump_hour(now.strftime("%Y%m%d%H")) > self.max_new_per_hour:
            raise LimitError("Too many new portfolios this hour on this site (at most %d); try again later."
                             % self.max_new_per_hour)
        for _ in range(5):
            pid = new_id()
            if self._load(pid) is None:
                break
        else:
            raise StoreError("Could not pick a free portfolio id; try again.")
        key = secrets.token_urlsafe(32)
        iso = now.isoformat()
        doc = {"id": pid, "alias": alias_for(pid), "created_at": iso, "updated_at": iso, "version": 1,
               "edit_hash": _hash_key(key), "holdings": holdings}
        self._save(doc)
        return public(doc), key

    def get(self, pid):
        if not valid_id(pid):
            return None
        doc = self._load(pid)
        return public(doc) if doc else None

    def _open(self, pid, key):
        doc = self._load(pid) if valid_id(pid) else None
        if doc is None:
            raise KeyError(pid)
        if not _key_ok(doc, key):
            raise BadKey("This edit key does not open this portfolio.")
        return doc

    def verify(self, pid, key):
        try:
            self._open(pid, key)
            return True
        except (KeyError, BadKey):
            return False

    def update(self, pid, key, holdings, version=None):
        doc = self._open(pid, key)
        cur = int(doc.get("version") or 1)
        if version is not None and int(version) != cur:
            raise VersionConflict(cur)
        doc["holdings"] = holdings
        doc["version"] = cur + 1
        doc["updated_at"] = _now().isoformat()
        self._save(doc)
        return public(doc)

    def delete(self, pid, key):
        self._open(pid, key)
        self._remove(pid)
        return True

    def list(self, limit=50):
        out = []
        for pid in self._ids(max(1, min(int(limit), 100))):
            doc = self._load(pid)
            if doc:
                out.append(_list_row(doc))
        return out


class MemoryStore(Store):
    """Process memory (mock mode, tests). `seed` = full documents (with edit_hash) or public ones."""

    backend = "memory"

    def __init__(self, seed=None):
        super().__init__()
        self._lock = threading.Lock()
        self._docs = {}
        self._hours = {}
        for d in seed or []:
            self._docs[d["id"]] = json.loads(json.dumps(d))

    def _load(self, pid):
        with self._lock:
            d = self._docs.get(pid)
            return json.loads(json.dumps(d)) if d else None

    def _save(self, doc):
        with self._lock:
            self._docs[doc["id"]] = json.loads(json.dumps(doc))

    def _remove(self, pid):
        with self._lock:
            self._docs.pop(pid, None)

    def _ids(self, limit):
        with self._lock:
            docs = sorted(self._docs.values(), key=lambda d: _epoch(d.get("updated_at")), reverse=True)
            return [d["id"] for d in docs[:limit]]

    def _total(self):
        with self._lock:
            return len(self._docs)

    def _bump_hour(self, hour):
        with self._lock:
            self._hours[hour] = self._hours.get(hour, 0) + 1
            return self._hours[hour]


class FileStore(Store):
    """One JSON file per portfolio in a folder (the Mac: trader/holdings/, gitignored)."""

    backend = "file"

    def __init__(self, folder=None):
        super().__init__()
        self.folder = folder or os.environ.get("NSETRADER_HOLDINGS_DIR") or os.path.join(PROJECT_ROOT, "trader",
                                                                                          "holdings")
        self._lock = threading.Lock()
        self._hours = {}

    def _path(self, pid):
        return os.path.join(self.folder, "%s.json" % pid)

    def status(self):
        return {"backend": "file", "ready": True, "reason": None}

    def _load(self, pid):
        try:
            with open(self._path(pid), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None

    def _save(self, doc):
        from nsetrader import net
        os.makedirs(self.folder, exist_ok=True)
        net.write_atomic(self._path(doc["id"]), json.dumps(doc, ensure_ascii=False, indent=1).encode("utf-8"))

    def _remove(self, pid):
        try:
            os.remove(self._path(pid))
        except OSError:
            pass

    def _all(self):
        try:
            names = [n for n in os.listdir(self.folder) if n.endswith(".json") and valid_id(n[:-5])]
        except OSError:
            return []
        docs = []
        for n in names:
            d = self._load(n[:-5])
            if d:
                docs.append(d)
        return docs

    def _ids(self, limit):
        docs = sorted(self._all(), key=lambda d: _epoch(d.get("updated_at")), reverse=True)
        return [d["id"] for d in docs[:limit]]

    def _total(self):
        try:
            return sum(1 for n in os.listdir(self.folder) if n.endswith(".json"))
        except OSError:
            return 0

    def _bump_hour(self, hour):
        with self._lock:
            self._hours[hour] = self._hours.get(hour, 0) + 1
            return self._hours[hour]


class UpstashStore(Store):
    """Upstash Redis over its REST API: POST a JSON command array to the URL, or a list of them to /pipeline.
    Keys: <prefix>pf:<id> (JSON), <prefix>index (sorted set by updated epoch), <prefix>new:<YYYYMMDDHH>."""

    backend = "upstash"

    def __init__(self, url, token, prefix="nsh:"):
        super().__init__()
        self.url = url.rstrip("/")
        self._token = token
        self.prefix = prefix

    def __repr__(self):                       # never print the token
        return "UpstashStore(%r)" % self.url

    def _post(self, path, payload):
        from nsetrader import net
        hdrs = {"Authorization": "Bearer " + self._token, "Content-Type": "application/json",
                "Accept": "application/json"}
        try:
            raw = net.fetch(self.url + path, headers=hdrs, data=json.dumps(payload).encode("utf-8"), timeout=10,
                            retries=1)
            return json.loads(raw.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 (NetError, RateLimited, JSON)
            msg = str(exc).replace(self._token, "***") if self._token else str(exc)
            raise StoreError("The holdings store (Upstash) did not answer: %s" % msg[:160])

    def _cmd(self, *args):
        res = self._post("", list(args))
        if isinstance(res, dict) and res.get("error"):
            raise StoreError("The holdings store (Upstash) refused a command: %s" % str(res["error"])[:120])
        return res.get("result") if isinstance(res, dict) else None

    def _pipe(self, cmds):
        res = self._post("/pipeline", cmds)
        if not isinstance(res, list):
            raise StoreError("The holdings store (Upstash) gave an unexpected answer.")
        out = []
        for r in res:
            if isinstance(r, dict) and r.get("error"):
                raise StoreError("The holdings store (Upstash) refused a command: %s" % str(r["error"])[:120])
            out.append(r.get("result") if isinstance(r, dict) else None)
        return out

    def _k(self, pid):
        return self.prefix + "pf:" + pid

    def _load(self, pid):
        raw = self._cmd("GET", self._k(pid))
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return None

    def _save(self, doc):
        self._pipe([["SET", self._k(doc["id"]), json.dumps(doc, ensure_ascii=False)],
                    ["ZADD", self.prefix + "index", str(_epoch(doc["updated_at"])), doc["id"]]])

    def _remove(self, pid):
        self._pipe([["DEL", self._k(pid)], ["ZREM", self.prefix + "index", pid]])

    def _ids(self, limit):
        return [x for x in (self._cmd("ZREVRANGE", self.prefix + "index", "0", str(limit - 1)) or [])
                if valid_id(x)]

    def list(self, limit=50):
        ids = self._ids(max(1, min(int(limit), 100)))
        if not ids:
            return []
        raws = self._cmd("MGET", *[self._k(i) for i in ids]) or []
        out = []
        for raw in raws:
            try:
                doc = json.loads(raw) if raw else None
            except ValueError:
                doc = None
            if doc:
                out.append(_list_row(doc))
        return out

    def _total(self):
        return int(self._cmd("ZCARD", self.prefix + "index") or 0)

    def _bump_hour(self, hour):
        n, _ = self._pipe([["INCR", self.prefix + "new:" + hour], ["EXPIRE", self.prefix + "new:" + hour, "7200"]])
        return int(n or 0)


class NoStore(Store):
    """Hosted without Upstash: nothing can be saved (an instance's /tmp would lose it)."""

    backend = "none"

    def status(self):
        return {"backend": "none", "ready": False, "reason": SETUP_HINT}

    def create(self, holdings):
        raise StoreError(SETUP_HINT)

    def get(self, pid):
        return None

    def update(self, pid, key, holdings, version=None):
        raise StoreError(SETUP_HINT)

    def delete(self, pid, key):
        raise StoreError(SETUP_HINT)

    def verify(self, pid, key):
        return False

    def list(self, limit=50):
        return []


_STORE = {"store": None}
_STORE_LOCK = threading.Lock()


def _from_env():
    from nsetrader import env
    for url_k, tok_k in (("UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN"), ("KV_REST_API_URL", "KV_REST_API_TOKEN")):
        url, tok = env.get(url_k), env.get(tok_k)
        if url and tok:
            if not url.startswith("https://"):
                continue
            prefix = env.get("NSETRADER_HOLDINGS_PREFIX", "nsh:") or "nsh:"
            return UpstashStore(url, tok, prefix=prefix)
    if os.environ.get("VERCEL"):
        return NoStore()
    return FileStore()


def get_store():
    with _STORE_LOCK:
        if _STORE["store"] is None:
            _STORE["store"] = _from_env()
        return _STORE["store"]


def set_store(store):
    with _STORE_LOCK:
        _STORE["store"] = store


def reset_store():
    set_store(None)
