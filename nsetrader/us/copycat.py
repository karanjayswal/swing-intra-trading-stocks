"""Copycat signal for nsetrader.us: what notable 13F-HR filers held more or less of last quarter.

Ported from trader-skill's trader-copycat/edgar13f.py (https://github.com/Jakeschincariol/trader-skill,
MIT, (c) 2026 Jake Schincariol; see nsetrader/us/LICENSE-trader-skill.txt): picking the newest
original 13F-HR and the quarter before it, finding the information table in the filing folder,
parsing infoTable rows (values in dollars from 2023-01-03, thousands before), summing the rows a
holding is split into, matching names to tickers (normalised issuer names, the share-class CUSIP
table) and the NEW / ADDED / TRIMMED / SOLD OUT / UNCHANGED diff by share count.

Sources (SEC EDGAR, declared User-Agent, paced at 0.3 s per host; all verified 200 on 2026-12-01):
  https://data.sec.gov/submissions/CIK##########.json                    filings list (cached 12 h)
  https://www.sec.gov/Archives/edgar/data/<cik>/<accession>/index.json   filing folder
  https://www.sec.gov/Archives/edgar/data/<cik>/<accession>/<table>.xml  information table
A filing never changes, so its parsed positions are cached for good.

What a 13F is not (say it every time): a snapshot of the last day of a quarter, filed up to 45 days
later; long US-listed positions only; filed by the firm, not the person; share counts at two dates,
not trades. A signal beside the probability, never part of it.

    load(filers=None, source=None, universe_rows=None, deadline=None) -> dict
        {"filers": [{"cik","name","person","period","filed","accession","prior_period","error"}],
         "by_ticker": {ticker: [{"filer","person","status","change_pct","pct_of_13f","period","filed"}]},
         "caveat": str}
    signal(copy, ticker) -> {"available","score","items","text","caveat"}
"""

import datetime as _dt
import json
import os
import re
import time
import xml.etree.ElementTree as ET

from nsetrader import net
from nsetrader.us.sources import Source, sec_headers

__all__ = ["load", "signal", "parse_info_table", "aggregate", "diff", "pick_filings", "info_table_name",
           "NameIndex", "CAVEAT", "load_filers"]

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SUBMISSIONS = "https://data.sec.gov/submissions/CIK%s.json"
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/%d/%s/"
DOLLARS_FROM = _dt.date(2023, 1, 3)
CAVEAT = ("13F holdings are a snapshot of the last day of the quarter, filed up to 45 days later: long US-listed "
          "positions only, filed by the firm (not the person), share counts at two dates rather than trades. "
          "A signal only; it never changes the probability.")


def load_filers(path=None):
    with open(path or os.path.join(DATA, "filers.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _share_classes():
    try:
        with open(os.path.join(DATA, "share_classes.json"), encoding="utf-8") as fh:
            return {k.upper(): v for k, v in json.load(fh).get("cusips", {}).items()}
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------ filings

def pick_filings(submissions):
    """(latest original 13F-HR, the original for the quarter before it or None)."""
    rec = submissions.get("filings", {}).get("recent", {})
    rows = []
    for i, form in enumerate(rec.get("form", [])):
        if form != "13F-HR":
            continue
        rows.append({"accession": rec["accessionNumber"][i], "filed": rec["filingDate"][i],
                     "period": (rec.get("reportDate") or [""] * (i + 1))[i]})
    if not rows:
        return None, None
    rows.sort(key=lambda f: (f["period"], f["filed"]), reverse=True)
    latest = rows[0]
    prior = next((f for f in rows if f["period"] < latest["period"]), None)
    return latest, prior


def info_table_name(index_json):
    names = [it["name"] for it in index_json.get("directory", {}).get("item", [])]
    xmls = [n for n in names if n.lower().endswith(".xml") and n.lower() not in ("primary_doc.xml", "filingsummary.xml")]
    if not xmls:
        raise ValueError("no information table XML in this filing")
    for n in xmls:
        if re.search(r"info|table|13f", n, re.I):
            return n
    return xmls[0]


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_info_table(data, multiplier=1):
    root = ET.fromstring(data)
    rows = []
    for el in root.iter():
        if _local(el.tag) != "infoTable":
            continue
        f = {}
        for child in el.iter():
            name = _local(child.tag)
            if name not in f and child.text and child.text.strip():
                f[name] = child.text.strip()
        try:
            value = float(f.get("value", "0").replace(",", "")) * multiplier
            shares = float(f.get("sshPrnamt", "0").replace(",", ""))
        except ValueError:
            continue
        rows.append({"issuer": f.get("nameOfIssuer", ""), "title": f.get("titleOfClass", ""),
                     "cusip": f.get("cusip", "").upper(), "value": value, "shares": shares,
                     "share_type": f.get("sshPrnamtType", "SH").upper(), "put_call": f.get("putCall", "").upper()})
    return rows


def aggregate(rows):
    """One stock position per CUSIP (options and bond rows dropped), with % of the 13F's total value."""
    total = sum(r["value"] for r in rows)
    groups = {}
    for r in rows:
        if r["share_type"] != "SH" or r["put_call"]:
            continue
        g = groups.setdefault(r["cusip"], {"issuer": r["issuer"], "title": r["title"], "cusip": r["cusip"],
                                           "value": 0.0, "shares": 0.0})
        g["value"] += r["value"]
        g["shares"] += r["shares"]
    out = sorted(groups.values(), key=lambda p: (-p["value"], p["cusip"]))
    for p in out:
        p["pct_of_13f"] = round(100.0 * p["value"] / total, 2) if total else 0.0
    return out


def diff(current, prior):
    before = {p["cusip"]: p for p in prior}
    now = {p["cusip"]: p for p in current}
    out = []
    for c, p in now.items():
        q = before.get(c)
        if q is None:
            status, ch = "NEW", None
        elif p["shares"] > q["shares"]:
            status, ch = "ADDED", round(100.0 * (p["shares"] - q["shares"]) / q["shares"], 1) if q["shares"] else None
        elif p["shares"] < q["shares"]:
            status, ch = "TRIMMED", round(100.0 * (p["shares"] - q["shares"]) / q["shares"], 1) if q["shares"] else None
        else:
            status, ch = "UNCHANGED", 0.0
        out.append(dict(p, status=status, change_pct=ch, shares_before=q["shares"] if q else 0.0))
    for c, q in before.items():
        if c not in now:
            out.append(dict(q, status="SOLD OUT", change_pct=-100.0, shares_before=q["shares"], shares=0.0,
                            value=0.0, pct_of_13f=0.0))
    return out


# ------------------------------------------------------------------ names -> tickers

SUFFIX_STATE = re.compile(r"\s*/\s*[A-Z]{2,5}\s*/?\s*$")
ABBREV = {"AMER": "AMERICA", "AMERN": "AMERICAN", "FINL": "FINANCIAL", "FIN": "FINANCIAL", "PETE": "PETROLEUM",
          "HLDGS": "HOLDINGS", "HLDG": "HOLDING", "INTL": "INTERNATIONAL", "GRP": "GROUP", "SVCS": "SERVICES",
          "SYS": "SYSTEMS", "MGMT": "MANAGEMENT", "INDS": "INDUSTRIES", "NATL": "NATIONAL",
          "ENTMT": "ENTERTAINMENT", "PAC": "PACIFIC", "LABS": "LABORATORIES", "TECHS": "TECHNOLOGIES",
          "TECH": "TECHNOLOGY", "COMMNS": "COMMUNICATIONS", "MFG": "MANUFACTURING", "ELEC": "ELECTRIC",
          "PHARMS": "PHARMACEUTICALS", "BANCORPORATION": "BANCORP", "RES": "RESOURCES", "MTRS": "MOTORS",
          "AIRLS": "AIRLINES", "CHEM": "CHEMICAL"}
DROP = {"INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY", "LTD", "LIMITED", "PLC", "LLC", "LP",
        "SA", "NV", "AG", "SE", "THE", "AND", "OF", "NEW", "DEL", "COM"}


def norm_name(name):
    s = (name or "").upper().replace("&", " AND ")
    for _ in range(2):
        s = SUFFIX_STATE.sub("", s)
    s = s.replace("'", "").replace("’", "")
    s = re.sub(r"[^A-Z0-9 ]+", " ", s)
    words = [ABBREV.get(w, w) for w in s.split()]
    return [w for w in words if w not in DROP]


def _keys(name):
    w = norm_name(name)
    return "".join(w), " ".join(sorted(w))


class NameIndex:
    """13F issuer names -> tickers, over (ticker, sec_title, name) rows (the universe)."""

    def __init__(self, rows):
        self.spaceless, self.sorted_words = {}, {}
        for r in rows:
            for title in (r.get("sec_title"), r.get("name")):
                if not title:
                    continue
                a, b = _keys(title)
                if a:
                    self.spaceless.setdefault(a, set()).add(r["ticker"])
                    self.sorted_words.setdefault(b, set()).add(r["ticker"])

    def match(self, issuer):
        a, b = _keys(issuer)
        if not a:
            return None
        for hits in (self.spaceless.get(a), self.sorted_words.get(b)):
            if hits and len(hits) == 1:
                return next(iter(hits))
        best = [(len(k), next(iter(v))) for k, v in self.spaceless.items()
                if len(k) >= 8 and len(v) == 1 and (a.startswith(k) or k.startswith(a))]
        best.sort(reverse=True)
        if best and (len(best) == 1 or best[0][0] > best[1][0]):
            return best[0][1]
        return None


# ------------------------------------------------------------------ loading

def _cached_json(source, key, max_age, url, name, holder_key=None):
    holder = {}

    def produce():
        b = source.get(url, headers=sec_headers(), name=name, timeout=40)
        json.loads(b.decode("utf-8"))  # only cache JSON
        holder["b"] = b
        return b

    if source.offline:
        return json.loads(produce().decode("utf-8"))
    try:
        b = net.cached(key, max_age, produce, stale_on_error=True)
    except OSError:
        b = holder.get("b") or produce()
    return json.loads(b.decode("utf-8"))


def _positions(source, cik, filing):
    """Aggregated stock positions of one filing (cached for good: a filing never changes)."""
    acc = filing["accession"]
    folder = acc.replace("-", "")
    base = ARCHIVE % (int(cik), folder)
    holder = {}

    def produce():
        idx = json.loads(source.get(base + "index.json", headers=sec_headers(), name="sec/%s/index.json" % folder,
                                    timeout=40).decode("utf-8"))
        table = info_table_name(idx)
        xml = source.get(base + table, headers=sec_headers(), name="sec/%s/%s" % (folder, table), timeout=60)
        try:
            filed = _dt.date.fromisoformat(filing["filed"][:10])
        except ValueError:
            filed = DOLLARS_FROM
        rows = parse_info_table(xml, 1 if filed >= DOLLARS_FROM else 1000)
        b = json.dumps({"table": table, "positions": aggregate(rows)}).encode("utf-8")
        holder["b"] = b
        return b

    if source.offline:
        return json.loads(produce().decode("utf-8"))["positions"]
    try:
        b = net.cached("us/13f/positions-%s.json" % folder, None, produce)
    except OSError:
        b = holder.get("b") or produce()
    return json.loads(b.decode("utf-8"))["positions"]


def load(filers=None, source=None, universe_rows=None, deadline=None):
    source = source or Source()
    meta = load_filers()
    by_cik = {f["cik"]: f for f in meta["filers"]}
    wanted = filers or meta.get("default") or list(by_cik)
    index = NameIndex(universe_rows or [])
    classes = _share_classes()
    out = {"filers": [], "by_ticker": {}, "caveat": CAVEAT, "source": "SEC EDGAR 13F-HR"}
    for cik in wanted:
        cik = str(cik).zfill(10)
        f = by_cik.get(cik, {"cik": cik, "name": "CIK %s" % cik})
        row = {"cik": cik, "name": f.get("name"), "person": f.get("person"), "period": None, "filed": None,
               "accession": None, "prior_period": None, "error": None}
        out["filers"].append(row)
        if deadline is not None and time.time() > deadline:
            row["error"] = "skipped: out of time"
            continue
        try:
            subs = _cached_json(source, "us/13f/submissions-CIK%s.json" % cik, 12 * 3600, SUBMISSIONS % cik,
                                "sec/submissions-CIK%s.json" % cik)
            latest, prior = pick_filings(subs)
            if not latest:
                row["error"] = "no 13F-HR filings"
                continue
            row.update(period=latest["period"], filed=latest["filed"], accession=latest["accession"],
                       prior_period=prior["period"] if prior else None)
            cur = _positions(source, cik, latest)
            old = _positions(source, cik, prior) if prior else []
        except (net.NetError, ValueError, ET.ParseError, KeyError) as e:
            row["error"] = str(e)[:200]
            continue
        for p in diff(cur, old) if prior else [dict(p, status="HELD", change_pct=None) for p in cur]:
            t = classes.get(p["cusip"]) or index.match(p["issuer"])
            if not t:
                continue
            out["by_ticker"].setdefault(t, []).append({
                "filer": row["name"], "person": row["person"], "status": p["status"], "change_pct": p.get("change_pct"),
                "pct_of_13f": p.get("pct_of_13f"), "shares": p.get("shares"), "period": row["period"],
                "filed": row["filed"], "issuer": p["issuer"]})
    return out


_SHORT = {"Berkshire Hathaway Inc": "Berkshire Hathaway"}


def signal(copy, ticker):
    """The copycat signal for one ticker: +1 per filer that NEW/ADDED, -1 per TRIMMED/SOLD OUT."""
    if not copy:
        return {"available": False, "score": None, "items": [], "text": "13F data not loaded", "caveat": CAVEAT}
    ok = [f for f in copy.get("filers", []) if not f.get("error")]
    items = copy.get("by_ticker", {}).get(ticker, [])
    if not ok:
        return {"available": False, "score": None, "items": [], "text": "13F data not available", "caveat": CAVEAT}
    sc = 0
    parts = []
    newest = max((f["period"] for f in ok if f.get("period")), default=None)
    for it in items:
        st = it["status"]
        sc += 1 if st in ("NEW", "ADDED") else -1 if st in ("TRIMMED", "SOLD OUT") else 0
        who = _SHORT.get(it["filer"], it["filer"])
        if st == "NEW":
            parts.append("%s opened a position (%.2f%% of its 13F)" % (who, it.get("pct_of_13f") or 0))
        elif st == "ADDED":
            parts.append("%s held %s%% more shares" % (who, it["change_pct"]))
        elif st == "TRIMMED":
            parts.append("%s held %s%% fewer shares" % (who, abs(it["change_pct"] or 0)))
        elif st == "SOLD OUT":
            parts.append("%s sold out" % who)
        else:
            parts.append("%s held it unchanged" % who)
        if newest and it.get("period") and it["period"] < newest:
            parts[-1] += " (its latest 13F is for %s)" % it["period"]
    periods = sorted({f["period"] for f in ok if f.get("period")})
    when = ("holdings at %s vs the quarter before" % periods[-1]) if periods else ""
    if not items:
        text = "none of the %d tracked 13F filers held it (%s)" % (len(ok), when)
    else:
        text = "; ".join(parts) + " (%s)" % when
    return {"available": True, "score": sc, "items": items, "text": text, "filers_checked": len(ok),
            "caveat": CAVEAT}
