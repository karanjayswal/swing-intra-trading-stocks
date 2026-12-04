"""A short summary of one stock for the analysis pages, NSE and US (docs/design/analysts.md §6).

    summarize(*, company, ticker, market, currency, facts, about=None, timeout=20, timeframe=None) -> dict

`facts` is an ordered dict of short plain sentences the page already shows (price and 52-week range, the odds
answer with its base rate, the technical reading, fundamentals, what analysts say, news, big money / 13F, the
verdict). `about` is the company description from a free profile ({"text", "source", "url"}: Tickertape for NSE,
Nasdaq for US). Gemini (nsetrader.gemini, the same key, cache, hourly cap and breaker as the news) turns them into
three to five plain sentences and up to four key points; it is told to use only those facts, add no number, make
no forecast and never say "will". Without a key, or on any failure, the rules join the facts (engine "rules").

`timeframe` (optional, DESIGN §10.12) is the time frame the reader picked: {"key", "label", "odds_cover", "order",
"focus", "tones"}. The summary then leads with what matters over that time (`focus`), the rules read the facts in
`order` and take their key points from the `tones` facts,
and beyond 3 months (`odds_cover` false) it says the page has no chance for that time frame. Without it the summary
is the one it always was (the US page passes none).

The same call writes the **final analysis** (`conclusion`, shown first on the page, owner's request 2026-12-04):
three or four sentences weighing what favours the stock against what argues against it for the time frame, which
way the readings lean and how strongly, and the one thing to watch. It is told never to advise (buy, sell, hold),
add numbers or say "will"; an answer that advises anyway is replaced by the rules' conclusion (ADVICE). The rules
write it from the verdict, the toned key facts and `facts["caution"]`.

Market-neutral: it imports only nsetrader.gemini (net, env), so the US package may use it. A summary of the page's
readings, not advice: it never changes a probability, a score or the verdict.
"""

import re

from nsetrader import gemini

__all__ = ["summarize", "NOTE"]

NOTE = "A summary of the readings on this page, not advice or a forecast. It never changes a probability."
CONCLUSION_NOTE = ("The final analysis weighs the readings on this page; it is not advice to buy, sell or hold, and "
                   "not a forecast. It never changes a probability.")
SYSTEM = ("You write a short, plain summary of one listed company's stock for retail investors, for a research "
          "tool. Use only the facts you are given: no outside knowledge, no new numbers, no price predictions, no "
          "advice to buy or sell, and never the word 'will' about the price. Keep every number exactly as given. "
          "Reply with JSON that matches the schema exactly.")
PROMPT = """Company: {company} ({ticker}, {market}; prices in {currency}).

What the company does (from {about_source}):
{about}

Facts from the analysis page:
{facts}

{timeframe}Write:
- summary: three to five plain sentences: what the company does (one sentence, from the description above), then what the price, the chart, the results and the analysts say right now, and the main caution. Quote the chance exactly as given ("about N%") with its horizon if you mention it.
- points: up to four short points (max 18 words each), each with tone "positive", "negative" or "neutral".
- conclusion: the final analysis, three or four plain sentences{tf_name}: what favours the stock, what argues against it, which way the readings lean and how strongly (use the overall reading and its agreement exactly as given), and the one thing to watch. No advice to buy, sell or hold, no new numbers, never the word 'will'."""
TIMEFRAME_PROMPT = """The reader picked a time frame of {label}. After the one sentence about the company, lead with {focus}. Name the time frame ("for {label}") once.{nochance}

"""
NO_CHANCE = (" The chances on this page reach 3 months at most: do not give or invent a chance for {label}, and say "
             "the past figures describe what happened, not what comes next.")
SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "summary": {"type": "STRING"},
        "points": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "tone": {"type": "STRING", "enum": ["positive", "negative", "neutral"]},
            "text": {"type": "STRING"}}, "required": ["tone", "text"]}},
        "conclusion": {"type": "STRING"}},
    "required": ["summary", "points", "conclusion"]}
_WILL = re.compile(r"\bwill\b", re.I)
# advice the final analysis must never give (then the rules' conclusion stands in)
ADVICE = re.compile(r"\b(should|must|ought to|recommend(?:ed)?|advis(?:e|able))\b[^.]{0,40}\b(buy|sell|hold|exit|"
                    r"accumulate|book profits?|invest)\b|\b(strong )?(buy|sell|accumulate)\s+(it|now|the stock|rating)\b|"
                    r"\bgood time to (buy|sell|invest)\b", re.I)


def _first_sentences(text, n=2, cap=320):
    parts = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    out = " ".join(parts[:n]).strip()
    return out if len(out) <= cap else out[:cap].rsplit(" ", 1)[0] + "…"


ORDER = ("price", "verdict", "analysts", "odds", "technical", "fundamentals", "news", "big_money", "copycat")


def _rules(company, facts, about, timeframe=None):
    bits = []
    if about and about.get("text"):
        bits.append(_first_sentences(about["text"], 1))
    order = tuple((timeframe or {}).get("order") or ORDER)
    cap = 7 if timeframe else 6                             # the time frame adds one sentence
    for k in order:
        if facts.get(k):
            bits.append(facts[k].rstrip(".") + ".")
        if len(bits) >= cap:
            break
    points = []
    tone_keys = ("analysts_tone", "technical_tone", "fundamentals_tone")
    if timeframe:
        tone_keys = tuple(timeframe.get("tones") or ("timeframe_tone",) + tone_keys)
    for k in tone_keys:
        v = facts.get(k)
        if isinstance(v, (list, tuple)) and len(v) == 2 and v[1]:
            points.append({"tone": v[0], "text": v[1]})
    return " ".join(bits) or "No summary: the page has no readings for %s yet." % company, points[:4]


def _rules_conclusion(company, facts, timeframe=None):
    """The final analysis without Gemini: the overall reading, what favours and argues against (the toned key
    facts), and the caution."""
    plain = facts or {}
    span = (" in the general view" if timeframe and timeframe.get("key") == "general" else
            " over %s" % timeframe["label"] if timeframe and timeframe.get("label") else "")
    bits = []
    if plain.get("verdict"):
        vt = plain["verdict"].rstrip(".")
        bits.append("Final reading for %s%s: %s." % (company, span, vt[0].lower() + vt[1:]))
    pos, neg = [], []
    for k in ("timeframe_tone", "fundamentals_tone", "technical_tone", "analysts_tone"):
        v = plain.get(k)
        if isinstance(v, (list, tuple)) and len(v) == 2 and v[1]:
            (pos if v[0] == "positive" else neg if v[0] == "negative" else []).append(v[1])
    if pos:
        bits.append("In favour: %s." % "; ".join(x[0].lower() + x[1:] for x in pos[:3]))
    if neg:
        bits.append("Against: %s." % "; ".join(x[0].lower() + x[1:] for x in neg[:3]))
    caution = (plain.get("caution") or "").strip().rstrip(".")
    if caution:
        bits.append("To watch: %s." % (caution[0].lower() + caution[1:]))
    return " ".join(bits) or None


def _tf_out(timeframe):
    return {"key": timeframe.get("key"), "label": timeframe.get("label")} if timeframe else None


def summarize(*, company, ticker, market, currency, facts, about=None, timeout=20, timeframe=None):
    """{"text", "points", "about", "engine": "gemini" | "rules", "model", "reason", "cached", "note", "timeframe",
    "conclusion", "conclusion_engine", "conclusion_note"}."""
    plain = {k: v for k, v in (facts or {}).items() if isinstance(v, str) and v.strip()}
    if timeframe:
        order = list(timeframe.get("order") or ORDER)
        plain = dict(sorted(plain.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else len(order)))
    tf_text = ""
    if timeframe and timeframe.get("label"):
        tf_text = TIMEFRAME_PROMPT.format(
            label=timeframe["label"], focus=timeframe.get("focus") or "what matters over that time",
            nochance="" if timeframe.get("odds_cover", True) else NO_CHANCE.format(label=timeframe["label"]))
    tf_name = (" for the general view (near and long term)" if timeframe and timeframe.get("key") == "general" else
               " for %s" % timeframe["label"] if timeframe and timeframe.get("label") else "")
    if gemini.available() and plain:
        try:
            prompt = PROMPT.format(
                company=company, ticker=ticker, market=market, currency=currency,
                about_source=(about or {}).get("source") or "no profile",
                about=gemini.scrub((about or {}).get("text") or "(no description)")[:900],
                facts="\n".join("- %s: %s" % (k.replace("_", " "), gemini.scrub(v)[:400]) for k, v in plain.items()),
                timeframe=tf_text, tf_name=tf_name)
            obj, meta = gemini.generate_json_meta(prompt, SCHEMA, timeout=timeout, system=SYSTEM)
            text = re.sub(r"\s+", " ", str((obj or {}).get("summary") or "")).strip()
            if text:
                text = _WILL.sub("could", text)
                pts = []
                for p in (obj or {}).get("points") or []:
                    if isinstance(p, dict) and p.get("text") and p.get("tone") in ("positive", "negative", "neutral"):
                        pts.append({"tone": p["tone"], "text": _WILL.sub("could", str(p["text"]))[:160]})
                concl = re.sub(r"\s+", " ", str((obj or {}).get("conclusion") or "")).strip()
                concl_engine = "gemini"
                if not concl or ADVICE.search(concl):
                    concl, concl_engine = _rules_conclusion(company, facts or {}, timeframe), "rules"
                else:
                    concl = _WILL.sub("could", concl)
                return {"text": text, "points": pts[:4], "about": about, "engine": "gemini",
                        "model": meta.get("model"), "reason": None, "cached": meta.get("cached"), "note": NOTE,
                        "timeframe": _tf_out(timeframe), "conclusion": concl, "conclusion_engine": concl_engine,
                        "conclusion_note": CONCLUSION_NOTE}
            reason = "Gemini gave an empty summary"
        except gemini.GeminiError as exc:
            reason = exc.reason
        except Exception as exc:  # noqa: BLE001
            reason = "Gemini's summary could not be used (%s)" % type(exc).__name__
    else:
        reason = gemini.status().get("reason") if not gemini.available() else "no facts to sum up"
    text, points = _rules(company, facts or {}, about, timeframe)
    return {"text": text, "points": points, "about": about, "engine": "rules", "model": None, "reason": reason,
            "cached": False, "note": NOTE, "timeframe": _tf_out(timeframe),
            "conclusion": _rules_conclusion(company, facts or {}, timeframe), "conclusion_engine": "rules",
            "conclusion_note": CONCLUSION_NOTE}
