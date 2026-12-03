"""Google Gemini for headline sentiment (REST generateContent, JSON output), with a lexicon fallback.

    available() -> bool
    status() -> dict                                  # key set? model, hourly cap, breaker (no secrets)
    generate_json(prompt, schema, *, model=None, timeout=TIMEOUT_S, system=SYSTEM_PROMPT) -> dict | list
    generate_json_meta(...) -> (obj, {"model", "cached", "seconds"})
    score_headlines(items, *, context="", timeout=TIMEOUT_S) -> dict
    macro_digest(world_items, india_items, *, timeout=TIMEOUT_S) -> dict
    lexicon_scores(items, reason) / lexicon_digest(world_items, india_items, reason)   # the fallback

The request (https://ai.google.dev/api/generate-content):
    POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent
    headers: Content-Type: application/json, x-goog-api-key: <key>       (never in the URL)
    body: {"systemInstruction": {"parts": [{"text": ...}]}, "contents": [{"role": "user", "parts": [{"text": prompt}]}],
           "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json",
                                "responseSchema": <OpenAPI subset schema>, "maxOutputTokens": 8192}}
    answer: {"candidates": [{"content": {"parts": [{"text": "<JSON text>"}], "role": "model"},
             "finishReason": "STOP"}], "usageMetadata": {...}, "modelVersion": "..."}

Settings (nsetrader.env.get: the real environment first, then the gitignored .env; on Vercel the
project's environment variables): GEMINI_API_KEY (blank = not available), GEMINI_MODEL (default
gemini-flash-lite-latest; on HTTP 404 / 503 the call is retried once with gemini-flash-latest),
GEMINI_MAX_CALLS_PER_HOUR (default 30 live calls per process; cached answers do not count),
NSETRADER_GEMINI=0 turns Gemini off (tests, offline runs).

Every HTTPS call goes through nsetrader.net.fetch (CA bundle, per-host pacing, the 429 cool-down). On top:
a breaker (a 429 opens it for max(Retry-After, 60 s); 401 / 403 for an hour; three failures in a row for
5 minutes), the hourly cap, and a 24-hour answer cache keyed by sha256(model + schema + prompt) in
<cache>/gemini/ (nsetrader.net.cache_path: .cache/ locally, $NSETRADER_CACHE = /tmp/nsetrader-cache on
Vercel), shared by every user of the process. Writes are best effort. Only public headlines / summaries and
company names are sent: no user data, paths or machine names. No error text ever carries the key or a
header: messages are built here from the HTTP status and scrubbed again (scrub()).

Gemini reads the tone of a headline; it is not a forecast and never changes a probability (DESIGN §10.1).
Without a key, over the cap, with the breaker open or on any failure, the callers get newsscore's
validated lexicon instead, labelled engine "lexicon" with the reason.
"""

import collections
import hashlib
import json
import os
import re
import threading
import time

from nsetrader import env, net

__all__ = ["available", "status", "generate_json", "generate_json_meta", "score_headlines", "macro_digest",
           "lexicon_scores", "lexicon_digest", "scrub", "GeminiError", "SECTOR_INDICES", "API_URL",
           "DEFAULT_MODEL", "FALLBACK_MODEL", "MAX_BATCH", "SYSTEM_PROMPT", "SCORE_PROMPT", "MACRO_PROMPT"]

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"
API_HOST = "generativelanguage.googleapis.com"
DEFAULT_MODEL = "gemini-flash-lite-latest"
FALLBACK_MODEL = "gemini-flash-latest"
TIMEOUT_S = 20
CACHE_TTL_S = 24 * 3600
MAX_BATCH = 40
DEFAULT_MAX_CALLS_PER_HOUR = 30
TEMPERATURE = 0.1
SUMMARY_CHARS = 220
BREAKER_FAILS = 3
BREAKER_OPEN_S = 300
BREAKER_AUTH_S = 3600
BREAKER_429_MIN_S = 60

# NSE sectoral indices the model may name (and newspicks maps the NIFTY list industries onto).
SECTOR_INDICES = ("NIFTY AUTO", "NIFTY BANK", "NIFTY FINANCIAL SERVICES", "NIFTY PSU BANK", "NIFTY IT",
                  "NIFTY PHARMA", "NIFTY HEALTHCARE", "NIFTY FMCG", "NIFTY METAL", "NIFTY ENERGY",
                  "NIFTY OIL & GAS", "NIFTY REALTY", "NIFTY CONSUMER DURABLES", "NIFTY MEDIA",
                  "NIFTY INFRASTRUCTURE", "NIFTY CHEMICALS")
HORIZONS = ("intraday", "days", "weeks", "months", "unclear")

SYSTEM_PROMPT = (
    "You read news headlines for an Indian (NSE) stock research tool. Judge only what each headline and its "
    "summary actually say. Do not use outside knowledge, do not guess prices, do not invent facts, numbers or "
    "companies. If a headline is unclear, opinion, a question or a price narration, keep the sentiment near 0 "
    "and say so. Reply with JSON that matches the schema exactly.")

SCORE_PROMPT = """Rate each numbered headline for Indian equity investors.
{context}
For every headline return:
- i: its number
- sentiment: -1 (clearly bad news for the company or sector named) to +1 (clearly good news); 0 if neutral, mixed or unclear
- label: "bullish" if sentiment >= 0.25, "bearish" if <= -0.25, else "neutral"
- relevance: 0 to 1, how directly the headline is about {about} (1 = it is the subject, 0 = unrelated)
- symbols: NSE codes (like RELIANCE, TCS, M&M, HDFCBANK) of Indian listed companies the headline names explicitly; [] if none or unsure
- sectors: NSE sectoral indices the news is directly about, only from this list: {sectors}
- horizon: how long the news is likely to matter: intraday, days, weeks, months, or unclear
- reason: one short line (max 20 words) quoting what in the headline drives the rating

Headlines:
{lines}"""

MACRO_PROMPT = """Below are today's world and India headlines from The Economic Times.
Summarise what they say for Indian equities (NSE), using only these headlines.
Return:
- risk_score: -1 (clearly risk-off for Indian stocks) to +1 (clearly risk-on); 0 if mixed or unclear
- label: "risk-on" if risk_score >= 0.2, "risk-off" if <= -0.2, else "neutral"
- themes: up to 6 short themes (max 8 words each), each with direction "positive", "negative" or "mixed" for Indian stocks and the numbers of the headlines behind it
- sector_tilts: for NSE sectoral indices the headlines clearly affect (only from this list: {sectors}), a tilt from -1 to +1 and a one-line reason naming the headline numbers; leave out sectors the headlines do not touch
- summary: two sentences at most

World headlines:
{world}

India headlines:
{india}"""

_SCORE_SCHEMA = {
    "type": "OBJECT",
    "properties": {"items": {"type": "ARRAY", "items": {
        "type": "OBJECT",
        "properties": {
            "i": {"type": "INTEGER"},
            "sentiment": {"type": "NUMBER"},
            "label": {"type": "STRING", "enum": ["bullish", "bearish", "neutral"]},
            "relevance": {"type": "NUMBER"},
            "symbols": {"type": "ARRAY", "items": {"type": "STRING"}},
            "sectors": {"type": "ARRAY", "items": {"type": "STRING", "enum": list(SECTOR_INDICES)}},
            "horizon": {"type": "STRING", "enum": list(HORIZONS)},
            "reason": {"type": "STRING"}},
        "required": ["i", "sentiment", "label", "relevance", "symbols", "sectors", "horizon", "reason"]}}},
    "required": ["items"]}

_MACRO_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "risk_score": {"type": "NUMBER"},
        "label": {"type": "STRING", "enum": ["risk-on", "neutral", "risk-off"]},
        "themes": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "theme": {"type": "STRING"},
            "direction": {"type": "STRING", "enum": ["positive", "negative", "mixed"]},
            "headlines": {"type": "ARRAY", "items": {"type": "STRING"}}},
            "required": ["theme", "direction"]}},
        "sector_tilts": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "index": {"type": "STRING", "enum": list(SECTOR_INDICES)},
            "tilt": {"type": "NUMBER"},
            "reason": {"type": "STRING"}},
            "required": ["index", "tilt", "reason"]}},
        "summary": {"type": "STRING"}},
    "required": ["risk_score", "label", "themes", "sector_tilts", "summary"]}


class GeminiError(Exception):
    """A Gemini call that did not give an answer. .reason is short, plain and safe to show."""

    def __init__(self, reason, status=None):
        super().__init__(scrub(reason))
        self.reason = scrub(reason)
        self.status = status


# ====================================================================== settings, secrets

def _key():
    return (env.get("GEMINI_API_KEY", "") or "").strip()


def _model():
    return (env.get("GEMINI_MODEL", DEFAULT_MODEL) or DEFAULT_MODEL).strip()


def _cap():
    try:
        return max(0, int(env.get("GEMINI_MAX_CALLS_PER_HOUR", str(DEFAULT_MAX_CALLS_PER_HOUR))))
    except ValueError:
        return DEFAULT_MAX_CALLS_PER_HOUR


def _disabled():
    return (os.environ.get("NSETRADER_GEMINI", "") or "").strip().lower() in ("0", "off", "false", "no")


_KEYLIKE = re.compile(r"AIza[0-9A-Za-z_\-]{20,}")
_KEYPARAM = re.compile(r"(?i)((?:[?&]|\b)key=)[^&\s\"']+")
_KEYHDR = re.compile(r"(?i)(x-goog-api-key\s*[:=]\s*)[^\s,;\"']+")


def scrub(text):
    """Remove anything that looks like the API key, a ?key= parameter or an x-goog-api-key header."""
    t = str(text or "")
    k = _key()
    if k and len(k) >= 6:
        t = t.replace(k, "[key]")
    t = _KEYLIKE.sub("[key]", t)
    t = _KEYPARAM.sub(r"\1[key]", t)
    t = _KEYHDR.sub(r"\1[key]", t)
    return t


# ====================================================================== cap + breaker (per process)

_LOCK = threading.Lock()
_CALLS = collections.deque()          # monotonic times of live calls in the last hour
_STATE = {"fails": 0, "open_until": 0.0, "open_reason": None}


def _reset():
    """Forget the cap and breaker state (tests)."""
    with _LOCK:
        _CALLS.clear()
        _STATE.update(fails=0, open_until=0.0, open_reason=None)


def _calls_last_hour(now_m=None):
    now_m = time.monotonic() if now_m is None else now_m
    while _CALLS and now_m - _CALLS[0] > 3600:
        _CALLS.popleft()
    return len(_CALLS)


def _admit():
    """Reserve one live call or raise GeminiError (breaker open / hourly cap)."""
    with _LOCK:
        now_m = time.monotonic()
        if _STATE["open_until"] > now_m:
            raise GeminiError("Gemini paused after an error (%s); retrying in %d s"
                              % (_STATE["open_reason"] or "errors", int(_STATE["open_until"] - now_m) + 1))
        cap = _cap()
        if _calls_last_hour(now_m) >= cap:
            raise GeminiError("Gemini hourly cap reached (%d calls per hour)" % cap)
        _CALLS.append(now_m)


def _trip(reason, seconds):
    with _LOCK:
        _STATE["open_until"] = max(_STATE["open_until"], time.monotonic() + seconds)
        _STATE["open_reason"] = scrub(reason)


def _failed(reason):
    with _LOCK:
        _STATE["fails"] += 1
        n = _STATE["fails"]
    if n >= BREAKER_FAILS:
        _trip(reason, BREAKER_OPEN_S)


def _succeeded():
    with _LOCK:
        _STATE["fails"] = 0


def available():
    """True when a key is set and Gemini is not turned off. (The cap / breaker are checked per call.)"""
    return bool(_key()) and not _disabled()


def status():
    """Plain facts for the UI / API, never the key: {"available", "reason", "model", "calls_last_hour",
    "max_calls_per_hour", "paused_s", "paused_reason"}."""
    with _LOCK:
        n = _calls_last_hour()
        left = max(0.0, _STATE["open_until"] - time.monotonic())
        why = _STATE["open_reason"]
    if _disabled():
        reason = "Gemini is turned off (NSETRADER_GEMINI=0)"
    elif not _key():
        reason = "no GEMINI_API_KEY set"
    else:
        reason = None
    return {"available": available(), "reason": reason, "model": _model(), "fallback_model": FALLBACK_MODEL,
            "calls_last_hour": n, "max_calls_per_hour": _cap(), "paused_s": int(left) if left else 0,
            "paused_reason": why if left else None}


# ====================================================================== cache (best effort)

def _cache_file(digest):
    try:
        return net.cache_path("gemini", digest[:2], digest + ".json")
    except OSError:
        return None


def _cache_get(digest, ttl=CACHE_TTL_S):
    p = _cache_file(digest)
    if not p:
        return None
    try:
        if time.time() - os.path.getmtime(p) > ttl:
            return None
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _cache_put(digest, doc):
    p = _cache_file(digest)
    if not p:
        return False
    try:
        net.write_atomic(p, json.dumps(doc, ensure_ascii=False))
        return True
    except OSError:
        return False


# ====================================================================== the call

def _body(prompt, schema, system):
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": TEMPERATURE, "responseMimeType": "application/json",
                                 "responseSchema": schema, "maxOutputTokens": 8192}}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    return body


def parse_response(raw):
    """generateContent answer bytes -> the JSON object in candidates[0].content.parts[*].text."""
    try:
        doc = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except (ValueError, UnicodeDecodeError):
        raise GeminiError("Gemini answered something that is not JSON")
    if not isinstance(doc, dict):
        raise GeminiError("Gemini answered an unexpected shape")
    if doc.get("error"):
        raise GeminiError("Gemini error %s" % (doc["error"].get("code") if isinstance(doc["error"], dict) else ""))
    cands = doc.get("candidates") or []
    if not cands:
        fb = (doc.get("promptFeedback") or {}).get("blockReason")
        raise GeminiError("Gemini gave no answer%s" % (" (blocked: %s)" % fb if fb else ""))
    c = cands[0] or {}
    parts = ((c.get("content") or {}).get("parts")) or []
    text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
    if not text.strip():
        raise GeminiError("Gemini gave an empty answer (finishReason %s)" % c.get("finishReason"))
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except ValueError:
        raise GeminiError("Gemini's answer is not valid JSON (finishReason %s)" % c.get("finishReason"))


def _error_message(body):
    """Gemini's own reason from a 4xx body ({"error": {"message": ...}}), scrubbed of the key, short."""
    if not body:
        return ""
    try:
        doc = json.loads(body.decode("utf-8", "replace") if isinstance(body, bytes) else body, strict=False)
        msg = (doc.get("error") or {}).get("message") if isinstance(doc, dict) else None
    except ValueError:
        msg = None
    if not msg:
        return ""
    return re.sub(r"\s+", " ", scrub(msg)).strip()[:200]


def _post(model, payload, timeout):
    """One POST. Returns the parsed JSON object. Raises GeminiError with a scrubbed reason and the status."""
    url = API_URL % model
    headers = {"Content-Type": "application/json", "x-goog-api-key": _key()}
    try:
        raw = net.fetch(url, data=payload, headers=headers, timeout=timeout, retries=0)
    except net.RateLimited as exc:
        secs = max(BREAKER_429_MIN_S, float(exc.retry_after or 0))
        _trip("HTTP 429 from Gemini", secs)
        raise GeminiError("Gemini rate limit (HTTP 429); paused %d s" % secs, status=429)
    except net.NetError as exc:
        st = exc.status
        if st in (401, 403):
            _trip("the API key was rejected (HTTP %d)" % st, BREAKER_AUTH_S)
            raise GeminiError("Gemini rejected the API key (HTTP %d)" % st, status=st)
        if st == 400:
            why = _error_message(getattr(exc, "body", None))
            if re.search(r"api[ _-]?key", why, re.I):
                _trip("the API key was rejected (HTTP 400)", BREAKER_AUTH_S)
                raise GeminiError("Gemini rejected the API key (HTTP 400: %s)" % why, status=400)
            raise GeminiError("Gemini refused the request (HTTP 400%s)" % (": " + why if why else ""), status=400)
        if st is None:
            raise GeminiError("could not reach Gemini (network error or timeout)", status=None)
        raise GeminiError("Gemini answered HTTP %d" % st, status=st)
    return parse_response(raw)


def generate_json_meta(prompt, schema, *, model=None, timeout=TIMEOUT_S, system=SYSTEM_PROMPT, cache=True):
    """(parsed JSON, {"model", "cached", "seconds"}). Raises GeminiError (never with the key in it)."""
    if not available():
        raise GeminiError(status()["reason"] or "Gemini is not available")
    want = model or _model()
    digest = hashlib.sha256(json.dumps([want, schema, system, prompt], sort_keys=True,
                                       ensure_ascii=False).encode("utf-8")).hexdigest()
    if cache:
        hit = _cache_get(digest)
        if isinstance(hit, dict) and "answer" in hit:
            return hit["answer"], {"model": hit.get("model") or want, "cached": True, "seconds": 0.0}
    payload = json.dumps(_body(prompt, schema, system), ensure_ascii=False)
    t0 = time.time()
    tried = []
    for m in ([want, FALLBACK_MODEL] if want != FALLBACK_MODEL else [want]):
        _admit()
        tried.append(m)
        left = timeout - (time.time() - t0)
        if left < 2:
            raise GeminiError("Gemini time budget used up")
        try:
            obj = _post(m, payload, left)
        except GeminiError as exc:
            if exc.status in (404, 503) and m != FALLBACK_MODEL:
                continue                                  # model gone or overloaded: try the stable alias once
            if exc.status not in (400, 401, 403, 429):
                _failed(exc.reason)
            raise
        _succeeded()
        meta = {"model": m, "cached": False, "seconds": round(time.time() - t0, 2)}
        if cache:
            _cache_put(digest, {"model": m, "saved": time.time(), "answer": obj})
        return obj, meta
    _failed("models %s unavailable" % ", ".join(tried))
    raise GeminiError("Gemini models %s answered 404/503" % " and ".join(tried))


def generate_json(prompt, schema, *, model=None, timeout=TIMEOUT_S, system=SYSTEM_PROMPT):
    """The parsed JSON answer for `prompt` constrained by `schema` (see generate_json_meta)."""
    return generate_json_meta(prompt, schema, model=model, timeout=timeout, system=system)[0]


# ====================================================================== the lexicon fallback

def _clip(x, lo=-1.0, hi=1.0):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return 0.0
    if x != x:
        return 0.0
    return max(lo, min(hi, x))


def _label(s, cut=0.25):
    return "bullish" if s >= cut else "bearish" if s <= -cut else "neutral"


def lexicon_scores(items, reason, company=None):
    """newsscore.score_headline (-4..+4) scaled to -1..+1 per item, engine "lexicon"."""
    from nsetrader import newsscore
    out = []
    for k, it in enumerate(items):
        title = it.get("title") or ""
        sc = newsscore.score_headline(title, company=company or it.get("company"))
        s = _clip(max(-4.0, min(4.0, sc["score"])) / 4.0)
        narration = newsscore.is_narration(sc["hits"])
        if narration:          # the move itself, not news (the pillar weights these 0.3 too)
            s *= 0.3
        why = [h for h in sc["hits"] if h["weight"]][:3]
        out.append({"i": k + 1, "id": it.get("id"), "sentiment": round(s, 3), "label": _label(s),
                    "relevance": None, "symbols": [], "sectors": [], "horizon": "unclear",
                    "reason": ("lexicon%s: " % (" (price narration, x0.3)" if narration else "") +
                               ", ".join("%s (%+g)" % (h["why"], h["weight"]) for h in why))
                    if why else "lexicon: no scored words", "engine": "lexicon"})
    return {"engine": "lexicon", "reason": reason, "model": None, "items": out, "calls": 0, "cached": False}


def lexicon_digest(world_items, india_items, reason):
    """Without Gemini: the mean lexicon tone of the market headlines as the risk score, no sector tilts."""
    w = lexicon_scores(world_items, reason)["items"]
    i = lexicon_scores(india_items, reason)["items"]
    vals = [x["sentiment"] for x in w + i]
    score = round(sum(vals) / len(vals), 3) if vals else 0.0
    label = "risk-on" if score >= 0.2 else "risk-off" if score <= -0.2 else "neutral"
    from nsetrader import newsscore
    tags = collections.Counter()
    for it in list(world_items) + list(india_items):
        for t in newsscore.event_tags(it.get("title") or ""):
            tags[t] += 1
    themes = [{"theme": t, "direction": "mixed", "headlines": []} for t, _ in tags.most_common(4)]
    return {"engine": "lexicon", "reason": reason, "model": None, "risk_score": score, "label": label,
            "themes": themes, "sector_tilts": {}, "summary": "Average headline tone (lexicon) %+.2f over %d "
            "headlines; the lexicon does not attribute news to sectors." % (score, len(vals)),
            "calls": 0, "cached": False}


# ====================================================================== scoring headlines

def _line(k, it):
    title = re.sub(r"\s+", " ", it.get("title") or "").strip()
    summ = re.sub(r"\s+", " ", it.get("summary") or "").strip()
    if summ and summ.lower() != title.lower():
        summ = summ[:SUMMARY_CHARS].rstrip() + ("..." if len(summ) > SUMMARY_CHARS else "")
        return "%s. %s -- %s" % (k, title, summ)
    return "%s. %s" % (k, title)


def _known_codes():
    try:
        from nsetrader import symbols
        return {symbols.nse_code(r["symbol"]) for r in symbols.universe("all")}
    except Exception:
        return set()


def _norm_item(row, it, codes):
    s = _clip(row.get("sentiment"))
    rel = row.get("relevance")
    rel = None if rel is None else round(_clip(rel, 0.0, 1.0), 3)
    syms = []
    for c in row.get("symbols") or []:
        c = str(c).strip().upper().replace(".NS", "")
        if c and (not codes or c in codes) and c not in syms:
            syms.append(c)
    secs = [x for x in (row.get("sectors") or []) if x in SECTOR_INDICES]
    hz = row.get("horizon") if row.get("horizon") in HORIZONS else "unclear"
    reason = scrub(re.sub(r"\s+", " ", str(row.get("reason") or "")).strip())[:200]
    return {"i": row.get("i"), "id": it.get("id"), "sentiment": round(s, 3), "label": _label(s),
            "relevance": rel, "symbols": syms, "sectors": secs, "horizon": hz, "reason": reason,
            "engine": "gemini"}


def _item_digest(model, context, about, it):
    return hashlib.sha256(json.dumps(["item-v1", model, context, about, it.get("title") or "",
                                      it.get("summary") or ""], ensure_ascii=False).encode("utf-8")).hexdigest()


def score_headlines(items, *, context="", about="the company or market it names", company=None,
                    timeout=TIMEOUT_S):
    """Items [{"title", "summary"?, "id"?}] -> {"engine": "gemini"|"lexicon"|"mixed", "reason", "model",
    "items": [{"i", "id", "sentiment" -1..1, "label" bullish|bearish|neutral, "relevance" 0..1 (None from
    the lexicon), "symbols" [NSE codes], "sectors" [SECTOR_INDICES], "horizon", "reason", "engine",
    "cached"}], "calls", "cached"} in the input order. Each headline's reading is cached for 24 h on its own
    (model + context + title + summary), so only headlines not read before are sent, in batches of
    MAX_BATCH; a failed batch falls back to the lexicon for its items only. Never raises."""
    items = list(items or [])
    if not items:
        return {"engine": "lexicon" if not available() else "gemini", "reason": None if available() else
                status()["reason"], "model": None, "items": [], "calls": 0, "cached": False}
    if not available():
        return lexicon_scores(items, status()["reason"], company=company)
    model = _model()
    codes = None
    out = [None] * len(items)
    digests = [_item_digest(model, context, about, it) for it in items]
    todo = []
    for k, it in enumerate(items):
        hit = _cache_get(digests[k])
        if isinstance(hit, dict) and hit.get("engine") == "gemini":
            out[k] = dict(hit, i=k + 1, id=it.get("id"), cached=True)
        else:
            todo.append(k)
    reasons, models, calls = [], [], 0
    t0 = time.time()
    for start in range(0, len(todo), MAX_BATCH):
        idx = todo[start:start + MAX_BATCH]
        batch = [items[k] for k in idx]
        left = timeout - (time.time() - t0)
        try:
            if left < 3:
                raise GeminiError("Gemini time budget used up")
            if codes is None:
                codes = _known_codes()
            prompt = SCORE_PROMPT.format(context=("Context: %s\n" % context) if context else "", about=about,
                                         sectors=", ".join(SECTOR_INDICES),
                                         lines="\n".join(_line(j + 1, it) for j, it in enumerate(batch)))
            obj, meta = generate_json_meta(prompt, _SCORE_SCHEMA, timeout=left)
            rows = {}
            for row in (obj.get("items") if isinstance(obj, dict) else None) or []:
                if isinstance(row, dict) and isinstance(row.get("i"), (int, float)):
                    rows[int(row["i"])] = row
            fallback = None
            for j, k in enumerate(idx):
                row = rows.get(j + 1)
                if row is None:
                    if fallback is None:
                        fallback = lexicon_scores(batch, "Gemini skipped this headline", company=company)["items"]
                    out[k] = dict(fallback[j], i=k + 1, cached=False)
                else:
                    norm = _norm_item(row, items[k], codes)
                    _cache_put(digests[k], dict(norm, model=meta["model"]))
                    out[k] = dict(norm, i=k + 1, cached=meta["cached"])
            models.append(meta["model"])
            calls += 0 if meta["cached"] else 1
        except GeminiError as exc:
            reasons.append(exc.reason)
            lex = lexicon_scores(batch, exc.reason, company=company)["items"]
            for j, k in enumerate(idx):
                out[k] = dict(lex[j], i=k + 1, cached=False)
    for x in out:
        x.pop("model", None)
    engines = {x["engine"] for x in out}
    engine = engines.pop() if len(engines) == 1 else "mixed"
    return {"engine": engine, "reason": "; ".join(sorted(set(reasons))) or None,
            "model": (models[0] if models else model) if engine != "lexicon" else None, "items": out,
            "calls": calls, "cached": calls == 0 and engine == "gemini"}


def macro_digest(world_items, india_items, *, timeout=TIMEOUT_S, limit=MAX_BATCH):
    """World + India market headlines -> {"engine", "reason", "model", "risk_score" -1..1, "label"
    risk-on|neutral|risk-off, "themes": [{"theme", "direction", "headlines": ["W3", "I1"]}],
    "sector_tilts": {"NIFTY IT": {"tilt" -1..1, "reason"}}, "summary", "calls", "cached"}.
    At most `limit` headlines of each list are sent (newest first). Never raises."""
    world_items = list(world_items or [])[:limit]
    india_items = list(india_items or [])[:limit]
    if not available():
        return lexicon_digest(world_items, india_items, status()["reason"])
    if not world_items and not india_items:
        return lexicon_digest([], [], "no headlines to read")
    prompt = MACRO_PROMPT.format(
        sectors=", ".join(SECTOR_INDICES),
        world="\n".join(_line("W%d" % (k + 1), it) for k, it in enumerate(world_items)) or "(none)",
        india="\n".join(_line("I%d" % (k + 1), it) for k, it in enumerate(india_items)) or "(none)")
    try:
        obj, meta = generate_json_meta(prompt, _MACRO_SCHEMA, timeout=timeout)
        if not isinstance(obj, dict):
            raise GeminiError("Gemini's digest has an unexpected shape")
    except GeminiError as exc:
        return lexicon_digest(world_items, india_items, exc.reason)
    score = round(_clip(obj.get("risk_score")), 3)
    tilts = {}
    for row in obj.get("sector_tilts") or []:
        if isinstance(row, dict) and row.get("index") in SECTOR_INDICES:
            tilts[row["index"]] = {"tilt": round(_clip(row.get("tilt")), 3),
                                   "reason": scrub(str(row.get("reason") or ""))[:240]}
    themes = []
    for row in (obj.get("themes") or [])[:6]:
        if isinstance(row, dict) and row.get("theme"):
            themes.append({"theme": scrub(str(row["theme"]))[:80],
                           "direction": row.get("direction") if row.get("direction") in ("positive", "negative", "mixed")
                           else "mixed", "headlines": [str(h) for h in (row.get("headlines") or [])][:8]})
    return {"engine": "gemini", "reason": None, "model": meta["model"], "risk_score": score,
            "label": "risk-on" if score >= 0.2 else "risk-off" if score <= -0.2 else "neutral",
            "themes": themes, "sector_tilts": tilts, "summary": scrub(str(obj.get("summary") or ""))[:400],
            "calls": 0 if meta["cached"] else 1, "cached": meta["cached"]}
