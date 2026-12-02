"""Source-level guards for the "What analysts say" / summary cards and the US half of "Analyze a stock"
(docs/design/analysts.md): app/static/analysts.js, us-analyze.js, and the market switch in analyze.js / index.html.

Offline, no browser: the scripts must parse (JavaScriptCore, when present), insert API text as text only, carry the
honesty wording, and the US page must never print rupees. The mock samples they render are checked for the keys the
cards read.
"""

import json
import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "app", "static")
MOCK = os.path.join(ROOT, "app", "mock")
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"


def _read(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
        return fh.read()


class AnalystsFrontEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.an, cls.us, cls.az, cls.html, cls.css = (_read("analysts.js"), _read("us-analyze.js"), _read("analyze.js"),
                                                     _read("index.html"), _read("styles.css"))

    def test_scripts_parse(self):
        if not os.path.exists(JSC):
            self.skipTest("JavaScriptCore jsc not available")
        for name in ("analysts.js", "us-analyze.js", "analyze.js"):
            out = subprocess.run([JSC, "-e", 'checkSyntax("%s")' % os.path.join(STATIC, name)],
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 0, (name, out.stdout, out.stderr))

    def test_text_only_and_safe_links(self):
        for src in (self.an, self.us):
            self.assertNotIn("innerHTML", src)
            self.assertNotIn("outerHTML", src)
            self.assertNotIn("insertAdjacentHTML", src)
            self.assertNotIn("eval(", src)
            self.assertNotIn("new Function", src)
            self.assertIn('rel: "noopener noreferrer"', src)
            self.assertIn("/^https:\\/\\//i.test(url)", src)          # only https links become anchors

    def test_load_order(self):
        h = self.html
        for name in ("app.js", "analysts.js", "us-analyze.js", "analyze.js"):
            self.assertIn('<script src="/static/%s"></script>' % name, h)
        self.assertLess(h.index("/static/app.js"), h.index("/static/analysts.js"))
        self.assertLess(h.index("/static/analysts.js"), h.index("/static/analyze.js"))
        self.assertLess(h.index("/static/us-analyze.js"), h.index("/static/analyze.js"))
        self.assertIn("window.NSEAnalysts = {", self.an)
        self.assertIn("window.NSEUSAnalyze = {", self.us)
        # analyze.js reads them when a result is drawn, not at load
        self.assertIn("const AN = window.NSEAnalysts;", self.az)
        self.assertIn("window.NSEUSAnalyze.render(r,", self.az)

    def test_market_switch_and_routes(self):
        h = self.html
        self.assertIn('id="az-market"', h)
        self.assertIn('role="group" aria-label="Market"', h)
        self.assertIn('data-market="nse" aria-pressed="true"', h)
        self.assertIn('data-market="us" aria-pressed="false"', h)
        for needle in ('"/api/us-analyze"', '"/api/us-search?q="', '"#analyze/us/" + encSym(', '"#analyze/us"',
                       '"Analysts"', '"Summary"', '"13F"', 'r.kind === "us-analysis"', 'market: "us"'):
            self.assertIn(needle, self.az, needle)
        # the NSE stages gain Analysts (after Big money) and Summary (after Verdict), as nsetrader.analyze.STAGES
        m = re.search(r"const STAGES_NSE = \[([^\]]+)\]", self.az)
        stages = re.findall(r'"([^"]+)"', m.group(1))
        self.assertEqual(stages, ["Search", "Prices", "Technical", "SMC", "Odds", "Fundamentals", "News", "Big money",
                                  "Analysts", "Verdict", "Summary"])
        m = re.search(r"const STAGES_US = \[([^\]]+)\]", self.az)
        self.assertEqual(re.findall(r'"([^"]+)"', m.group(1)),
                         ["Search", "Prices", "Technical", "SMC", "Odds", "Fundamentals", "Analysts", "13F", "News", "Verdict",
                          "Summary"])
        try:
            from nsetrader import analyze as A
            self.assertEqual(tuple(stages), A.STAGES)
        except ImportError:
            pass
        try:
            from nsetrader.us import analyze as UA
            self.assertEqual(tuple(re.findall(r'"([^"]+)"', m.group(1))), UA.STAGES)
        except ImportError:
            pass
        # recent searches keep NSE entries and mark US ones
        self.assertIn('market: "us" }', self.az)
        self.assertIn('x.market === "us" ? US_TICKER_RE.test(x.symbol) : SYMBOL_RE.test(x.symbol)', self.az)

    def test_honesty_wording(self):
        for text in ("never changes a probability", "not a full consensus", "not a forecast"):
            self.assertIn(text, self.an, text)
        for text in ("How far could it go? (from its own history, not a forecast)", "Not yet back-tested on US history",
                     "about ", "under 3%", "over 97%", "never change them", "Base rate", "is a 50/50 move"):
            self.assertIn(text, self.us, text)
        for src in (self.an, self.us):
            low = src.lower()
            self.assertNotIn("will rise", low)
            self.assertNotIn("guarantee", low)
            self.assertNotIn("p_touch * 100).toFixed", src)
        # the engine chip says who wrote the words, and how to get Gemini
        self.assertIn("Summed up by Gemini", self.an)
        self.assertIn("Summed up by rules — set GEMINI_API_KEY for Gemini", self.an)

    def test_us_page_is_dollars_only(self):
        self.assertNotIn("₹", self.us)
        self.assertNotIn("inr(", self.us)
        self.assertIn("Money.usd(", self.us)
        self.assertIn('"en-US"', self.us)                       # US digit grouping, not lakh / crore
        self.assertIn("US only · NYSE / Nasdaq · US dollars", self.us)
        self.assertIn("ET (", self.us)                           # New York time with IST beside it

    def test_us_page_ids_do_not_clash_with_the_us_tab(self):
        # the US stocks tab (us.js) stays in the DOM while hidden: the analysis page uses its own "usa-" names
        us_tab_ids = set(re.findall(r'id: "(us-[a-z0-9-]+)"', _read("us.js"))) | set(re.findall(r'id="(us-[a-z0-9-]+)"', self.html))
        mine = set(re.findall(r'id: "([a-z0-9-]+)"', self.us))
        self.assertFalse(mine & us_tab_ids, mine & us_tab_ids)
        self.assertFalse([i for i in mine if i.startswith("us-")], mine)
        for cls in re.findall(r'class: "([^"]+)"', self.us):
            for c in cls.split():
                self.assertFalse(c.startswith("us-"), c)

    def test_styles_use_existing_tokens(self):
        css = self.css
        i = css.index('/* ------------------------------------------------------------------ "What analysts say"')
        block = css[i:]
        dark = css[css.index(':root[data-theme="dark"]'):css.index(':root[data-theme="light"]')]
        light = css[css.index(':root[data-theme="light"]'):css.index("@media (prefers-color-scheme: light)")]
        for name in set(re.findall(r"var\((--[a-z0-9-]+)\)", block)):
            self.assertIn(name + ":", dark, name)
            self.assertIn(name + ":", light, name)
        for name in set(re.findall(r'tok\("(--[a-z0-9-]+)"\)', self.us)):
            self.assertIn(name + ":", dark, name)
            self.assertIn(name + ":", light, name)
        self.assertNotRegex(block, r"#[0-9a-fA-F]{3,6}\b")      # no raw colours

    def test_cards_read_fields_the_samples_have(self):
        with open(os.path.join(MOCK, "us_analysis_AAPL.json"), encoding="utf-8") as fh:
            us = json.load(fh)
        self.assertEqual(us["kind"], "us-analysis")
        for k in ("price", "summary", "analysts", "odds", "technical", "fundamentals", "copycat", "news", "verdict",
                  "chart", "notes", "disclaimer"):
            self.assertIn(k, us)
        o = us["odds"]
        for k in ("thresholds", "horizons", "touch_up", "close_up", "touch_down", "confidence_upside", "query"):
            self.assertIn(k, o)
        self.assertTrue(set(o["thresholds"]) >= {1, 5, 10})
        self.assertTrue(us["chart"]["bars"])
        for k in ("time", "open", "high", "low", "close", "volume", "ema20", "ema50", "ema200"):
            self.assertIn(k, us["chart"]["bars"][-1])
        self.assertIn("as_of_text", us["price"])
        for name in ("analysis_RELIANCE.json", "analysis_M_and_M.json"):
            with open(os.path.join(MOCK, name), encoding="utf-8") as fh:
                r = json.load(fh)
            for blk in (r["analysts"], us["analysts"]):
                for k in ("available", "indicator", "views", "consensus", "targets", "summary", "sources", "note"):
                    self.assertIn(k, blk)
                for k in ("n", "favor", "label", "tone", "text", "basis", "enough"):
                    self.assertIn(k, blk["indicator"])
            for k in ("text", "points", "about", "engine", "note"):
                self.assertIn(k, r["summary"])


if __name__ == "__main__":
    unittest.main()
