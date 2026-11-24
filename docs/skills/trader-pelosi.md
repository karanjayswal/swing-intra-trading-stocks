# trader-pelosi: US only, kept for reference

The Pelosi Tracker reads US Congress (House Clerk) Periodic Transaction Reports of US-listed
securities under the US STOCK Act. There is no NSE equivalent (Indian MPs file no trade reports;
promoter and insider trades in NSE stocks are SEBI PIT disclosures, which appear in NSE's corporate
announcements and so in `/trader-news`). The skill is therefore **not converted**: it is kept for
reference and says plainly that it is US only and not applicable to NSE.

## What changed

| place | change |
| --- | --- |
| `SKILL.md` frontmatter `description` | rewritten: "US ONLY, kept for reference: it covers US politicians ... and US-listed stocks and options, and is not applicable to NSE India or to .NS symbols"; triggers limited to explicit US-Congress requests; "Not for Indian MPs, SEBI insider disclosures or NSE stocks". Frontmatter format unchanged (`name`, `description: >-`, `argument-hint`) |
| `SKILL.md` body | a "US only. Not applicable to NSE" notice at the top, a note that `.NS` portfolio symbols never match US tickers, that downloads go through `nsetrader.net`, that the NSE skills do not take US tickers; every safety rule kept, plus "US only and kept for reference" |
| `ptr.py` docstring | "US ONLY, KEPT FOR REFERENCE" paragraph |
| `ptr.py --help` (2026-11-24) | the description reads "... US ONLY, KEPT FOR REFERENCE: US Congress disclosures of US-listed securities (STOCK Act). Not applicable to NSE ..." and the same `US_ONLY` line is the epilog, so `--help` and a bare run's usage say it |
| `ptr.py` `download()` | goes through `nsetrader.net.fetch` (proxy CA bundle, never unverified; same `User-Agent`) when the project's `nsetrader` is importable, plain `urllib` otherwise. Errors map to `PtrError` as before |
| `ptr.py` output | `US_ONLY` line added to `render_report()` and to `new` (text mode): "US Congress disclosures of US-listed securities (STOCK Act). Not applicable to NSE: no row here is an Indian (.NS) trade." |

Command line, file shapes (`trader/state/pelosi.json`: `seen`, `last_check`; `trader/state/ptr-pdfs/`),
parsing, dates (US), amounts (US dollar ranges) and exit codes are unchanged. No keys added.

## Tests

`python3 -m unittest tests.skills.test_pelosi` (22 tests, offline; `--help` checked for the US-only line): the original US suite on the
original House Clerk fixtures (copied to `tests/fixtures/skills/trader-pelosi/`), plus the US-only
wording in SKILL.md and in the output, `.NS` portfolio symbols never matching, and `download()` going
through `nsetrader.net`. Live (`NSETRADER_LIVE=1`): the yearly index from disclosures-clerk.house.gov.
