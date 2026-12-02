"""A short summary of one stock for the analysis pages, NSE and US (docs/design/analysts.md §6).

    summarize(*, company, ticker, market, currency, facts, about=None, timeout=20) -> dict

`facts` is an ordered dict of short plain sentences the page already shows (price and 52-week range, the odds
answer with its base rate, the technical reading, fundamentals, what analysts say, news, big money / 13F, the
verdict). `about` is the company description from a free profile ({"text", "source", "url"}: Tickertape for NSE,
Nasdaq for US). Gemini (nsetrader.gemini, the same key, cache, hourly cap and breaker as the news) turns them into
three to five plain sentences and up to four key points; it is told to use only those facts, add no number, make
no forecast and never say "will". Without a key, or on any failure, the rules join the facts (engine "rules").

Market-neutral: it imports only nsetrader.gemini (net, env), so the US package may use it. A summary of the page's
readings, not advice: it never changes a probability, a score or the verdict.
"""

import re

from nsetrader import gemini

__all__ = ["summarize", "NOTE"]

NOTE = "A summary of the readings on this page, not advice or a forecast. It never changes a probability."
SYSTEM = ("You write a short, plain summary of one listed company's stock for retail investors, for a research "
          "tool. Use only the facts you are given: no outside knowledge, no new numbers, no price predictions, no "
          "advice to buy or sell, and never the word 'will' about the price. Keep every number exactly as given. "
          "Reply with JSON that matches the schema exactly.")
PROMPT = """Company: {company} ({ticker}, {market}; prices in {currency}).

What the company does (from {about_source}):
{about}

Facts from the analysis page:
{facts}

Write:
- summary: three to five plain sentences: what the company does (one sentence, from the description above), then what the price, the chart, the results and the analysts say right now, and the main caution. Quote the chance exactly as given ("about N%") with its horizon if you mention it.
- points: up to four short points (max 18 words each), each with tone "positive", "negative" or "neutral"."""
SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "summary": {"type": "STRING"},
        "points": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "tone": {"type": "STRING", "enum": ["positive", "negative", "neutral"]},
            "text": {"type": "STRING"}}, "required": ["tone", "text"]}}},
    "required": ["summary", "points"]}
_WILL = re.compile(r"\bwill\b", re.I)


def _first_sentences(text, n=2, cap=320):
    parts = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    out = " ".join(parts[:n]).strip()
    return out if len(out) <= cap else out[:cap].rsplit(" ", 1)[0] + "…"


def _rules(company, facts, about):
    bits = []
    if about and about.get("text"):
        bits.append(_first_sentences(about["text"], 1))
    for k in ("price", "verdict", "analysts", "odds", "technical", "fundamentals", "news", "big_money", "copycat"):
        if facts.get(k):
            bits.append(facts[k].rstrip(".") + ".")
        if len(bits) >= 6:
            break
    points = []
    for k, tone in (("analysts_tone", None), ("technical_tone", None), ("fundamentals_tone", None)):
        v = facts.get(k)
        if isinstance(v, (list, tuple)) and len(v) == 2 and v[1]:
            points.append({"tone": v[0], "text": v[1]})
    return " ".join(bits) or "No summary: the page has no readings for %s yet." % company, points


def summarize(*, company, ticker, market, currency, facts, about=None, timeout=20):
    """{"text", "points", "about", "engine": "gemini" | "rules", "model", "reason", "cached", "note"}."""
    plain = {k: v for k, v in (facts or {}).items() if isinstance(v, str) and v.strip()}
    if gemini.available() and plain:
        try:
            prompt = PROMPT.format(
                company=company, ticker=ticker, market=market, currency=currency,
                about_source=(about or {}).get("source") or "no profile",
                about=gemini.scrub((about or {}).get("text") or "(no description)")[:900],
                facts="\n".join("- %s: %s" % (k.replace("_", " "), gemini.scrub(v)[:400]) for k, v in plain.items()))
            obj, meta = gemini.generate_json_meta(prompt, SCHEMA, timeout=timeout, system=SYSTEM)
            text = re.sub(r"\s+", " ", str((obj or {}).get("summary") or "")).strip()
            if text:
                text = _WILL.sub("could", text)
                pts = []
                for p in (obj or {}).get("points") or []:
                    if isinstance(p, dict) and p.get("text") and p.get("tone") in ("positive", "negative", "neutral"):
                        pts.append({"tone": p["tone"], "text": _WILL.sub("could", str(p["text"]))[:160]})
                return {"text": text, "points": pts[:4], "about": about, "engine": "gemini",
                        "model": meta.get("model"), "reason": None, "cached": meta.get("cached"), "note": NOTE}
            reason = "Gemini gave an empty summary"
        except gemini.GeminiError as exc:
            reason = exc.reason
        except Exception as exc:  # noqa: BLE001
            reason = "Gemini's summary could not be used (%s)" % type(exc).__name__
    else:
        reason = gemini.status().get("reason") if not gemini.available() else "no facts to sum up"
    text, points = _rules(company, facts or {}, about)
    return {"text": text, "points": points, "about": about, "engine": "rules", "model": None, "reason": reason,
            "cached": False, "note": NOTE}
