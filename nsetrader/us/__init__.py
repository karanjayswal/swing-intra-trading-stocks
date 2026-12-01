"""nsetrader.us: US stock recommendations (NYSE/Nasdaq), kept apart from the NSE package.

US-only rules live here and nowhere else: America/New_York time (shown with IST beside it), the NYSE
regular session 09:30-16:00 ET with NYSE holidays and 13:00 early closes (data/nyse_calendar.json),
dollars ($1,234.56), whole shares, long only, no leverage, no shorting. NSE modules never import this
package, and nothing here changes an NSE rule or constant.

    recommend(capital_usd=10000, target_pct=5, horizon="2w", risk_usd=None, risk_pct=None, top=5,
              universe="sp100", symbols=None, now=None, progress=None, *, deadline_s=None,
              signals=("fundamentals", "copycat", "news"), offline=None, workers=12, sim_n=2000) -> dict
    format_text(result) -> str
    python3 -m nsetrader.us --help

Method ported in part from trader-skill (https://github.com/Jakeschincariol/trader-skill, MIT; see
LICENSE-trader-skill.txt in this folder). Contract: docs/design/us.md. Not investment advice.
"""

from nsetrader.us.pick import (DISCLAIMER_US, FEES_NOTE, LRS_NOTE, US_DISCLAIMER, format_text, load_universe,
                                    recommend, universes)

__all__ = ["recommend", "format_text", "load_universe", "universes", "DISCLAIMER_US", "US_DISCLAIMER", "LRS_NOTE",
           "FEES_NOTE"]
