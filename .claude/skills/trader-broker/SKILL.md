---
name: trader-broker
description: >-
  Order Executor for NSE India. Sends approved orders to your broker, paper
  trading by default (a local journal, no broker called), never without your
  yes. Shows each order as a plain ticket (a bracket shows its SL stop-loss
  leg, target, flat-by and the max loss at the stop including Indian charges)
  plus the exact JSON for Zerodha's Kite MCP tool `orders` (or `gtt` for a
  CNC GTT OCO; legacy place_order / place_gtt_order), records your yes word
  for word, then Claude's own Allow once / Deny card asks again, and Kite may
  ask for its own approval. Places the stop right after the fill, moves it to
  the target or flattens by modifying it (one exit order, never two), builds
  the sell ticket that closes a day trade by the flat-by (15:15 IST; 15:05
  before 7-Dec-2026), records fills in rupees, and logs each trade's max loss
  so trader-risk can hold the daily limit. Covers connecting Zerodha's
  official Kite MCP server (https://mcp.kite.trade/mcp, OAuth in the browser,
  no keys in chat) to Claude Desktop or Claude Code, the Needs approval /
  permissions.ask settings, and Dhan or FYERS as alternatives. Use when the
  user says "place the order", "buy it", "execute", "send it to Zerodha",
  "close my position", "square off", "flatten", "get me out", "connect Kite",
  "set up paper trading", or after /trader-risk passes.
argument-hint: "[order number]"
---

# trader-broker

The Order Executor is the only skill in this pack that can lead to a real
order, so it is the strictest. An order reaches the market only after three
separate gates, every time, for every order (and every leg):

1. **trader-risk passed this exact order today** (matched by fingerprint).
2. **The user typed an explicit yes for this one order** in the chat.
3. **The user clicked Allow once** on Claude's own permission card, which
   appears because the Kite order tools are set to "Needs approval" (Claude
   Code: an `ask` rule).

On a live Kite account there is often a fourth: Kite's own approval form or
browser link for `orders`. It cannot be given in chat. `gtt` has no Kite
approval, so gate 3 is its last check. No yes, no order.

**Paper is the default** (`"paper": true`, `"broker": "paper"`). Zerodha has
no paper account or API sandbox, so paper trading is a local journal: the
same tickets, the same JSON, the same yes, and then `ticket.py paper` fills
the order from delayed NSE prices instead of calling any Kite tool. Gates 1
and 2 apply; nothing reaches a broker, so there is no card to click.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/ticket.py" show                     # every ticket, READY or not
python3 "${CLAUDE_SKILL_DIR}/ticket.py" approve --index 1 --reply "yes"
python3 "${CLAUDE_SKILL_DIR}/ticket.py" paper --index 1          # PAPER: fill it in the journal (or --price P)
python3 "${CLAUDE_SKILL_DIR}/ticket.py" paper                    # PAPER: check open paper trades (stop, target, flat-by)
python3 "${CLAUDE_SKILL_DIR}/ticket.py" result --index 1 --status placed --broker-id ID --filled-qty 23 --filled-price 3405.20
python3 "${CLAUDE_SKILL_DIR}/ticket.py" protect --symbol 'M&M.NS'  # LIVE: the SL stop (MIS) or GTT OCO (CNC) after the fill
python3 "${CLAUDE_SKILL_DIR}/ticket.py" target --symbol 'M&M.NS' --stop-order-id ID
python3 "${CLAUDE_SKILL_DIR}/ticket.py" flatten --symbol 'M&M.NS' --stop-order-id ID   # or --qty 23 --price 3501.40
python3 "${CLAUDE_SKILL_DIR}/ticket.py" fill --symbol 'M&M.NS' --side sell --qty 23 --price 3458.80
python3 "${CLAUDE_SKILL_DIR}/ticket.py" log
```

`ticket.py` never talks to a broker. It renders tickets, checks that a reply
is a real yes for that order, builds the protect / target / flatten tickets,
keeps the log in `trader/state/broker.json` and the paper journal in
`trader/state/paper.json`. Quotes and bars come from `nsetrader.data`
(Moneycontrol, then NSE), delayed. `--now "2026-11-19 09:36"`
pins the clock (IST; `$NSETRADER_NOW` works too).

## What it reads and writes

| file | what |
| --- | --- |
| `trader/orders.json` | the proposed orders (trader-budget writes it; protect / target / flatten replace it) |
| `trader/state/risk.json` | trader-risk's verdicts; only a PASS from today is READY |
| `trader/state/broker.json` | every yes, no, placed, approval_required, failed and filled, with each entry's max loss and legs |
| `trader/state/paper.json` | the paper journal: paper orders (Kite-like statuses) and trades (entry, stop, target, flat-by, exit, P&L) |
| `trader/portfolio.json` | cash and shares in rupees, updated by `fill`, `result --filled-qty` and paper fills (paper also pays the charges); a new one starts from the config's `budget`, else the order's `plan.budget` |
| `trader/plan.json`, `trader/prices.json` | the flat-by for `flatten`; a fresh last price |

## Setup: Zerodha Kite MCP (official, hosted)

Zerodha's own server is github.com/zerodha/kite-mcp-server (MIT); the hosted
endpoint is `https://mcp.kite.trade/mcp`. It is free with a Zerodha account,
needs no Kite Connect subscription and **no API keys**: you sign in on Kite's
own page (OAuth, password + TOTP there, never in the chat). It is not in
Claude's connector directory, so it is added as a custom connector. Checked
against its source and docs on 2026-11-24 (`docs/research/brokers-india.md`).

**Claude Desktop / claude.ai (recommended, no Node.js needed):**

1. Customize > Connectors > **+ Add** > **Add custom connector** (older builds: Settings > Connectors).
2. Name `kite`, URL `https://mcp.kite.trade/mcp`, Continue.
3. Authentication: **Sign in now**, OAuth client **Use Claude's published identity (Recommended)**, Add.
   Kite's consent page names the client; then you log in on Kite's page.
4. Turn it on per conversation with **+** > **Connectors**. The login lasts up to 7 days; Kite's own
   token ends at 06:00 IST the next day, so expect to sign in again.
5. **Tool permissions** (open the connector, set each tool):

| tool (grouped / legacy names) | paper (default) | live |
| --- | --- | --- |
| `orders` / `place_order`, `modify_order`, `cancel_order` | **Blocked** | **Needs approval** (never Always allow; this also prompts for order-book reads, by design) |
| `gtt` / `place_gtt_order`, `modify_gtt_order`, `delete_gtt_order` | **Blocked** | **Needs approval** (Kite itself does not ask here) |
| `alerts` | **Blocked** | **Blocked** (ATO alerts place baskets with no Kite approval) |
| `portfolio`, `market`, `mutual_funds`, `help`, `session`, `get_*`, `search_instruments` | Always allow | Always allow |

   Never run Research mode with the Kite connector on: it can call connector tools without asking.
   On Claude's card always pick **Allow once**, never "Allow always".

Only if Node.js is installed, the local bridge works too: Settings > Developer
> Edit Config, add the block in `claude_desktop_config.example.json` here
(`npx -y mcp-remote https://mcp.kite.trade/mcp`), restart.

**Claude Code:**

```bash
claude mcp add --transport http kite https://mcp.kite.trade/mcp    # local scope (this project only)
claude mcp list
# inside Claude Code: /mcp -> kite -> Authenticate (opens the browser for the Kite login)
```

Keep the default local scope (`--scope project` would write `.mcp.json` into
the repo). Merge `settings.paper.example.json` (paper: every write tool in
`deny`) or `settings.live.example.json` (live: `orders` and `gtt` in `ask`,
`alerts` in `deny`) into `.claude/settings.json`. Both turn bypass mode off.
Never put `mcp__kite__orders`, `mcp__kite__gtt` or `mcp__kite__*` in `allow`.
A connector added through claude.ai shows up as `mcp__claude_ai_<name>__...`
instead of `mcp__kite__...`; adjust the names. In a background or `-p` run an
`ask` rule with nobody to answer is denied, which is safe.

**Tool names.** The hosted server (develop build) has 8 grouped tools with a
`mode`: `portfolio`, `orders` (list, history, trades, place, modify, cancel,
approval_status, permissions), `gtt` (list, place, modify, delete), `market`,
`alerts`, `mutual_funds`, `session`, `help`. Older servers use `place_order`,
`modify_order`, `cancel_order`, `place_gtt_order`, `get_orders`, ... with the
same arguments minus `mode`. Every ticket prints both.

**Live start-up, every session:**

1. List the tools. Neither `orders` nor `place_order` present: placement is unavailable on this
   connection (Zerodha's support page still calls hosted Kite MCP read-only except GTT). Say so and stay
   on paper. `gtt` without `orders`: GTT is the only order path.
2. Call `orders` with `mode: "permissions"`. If `future_orders_allowed` is true, STOP: show the revoke
   link ("Ask me before every order") and wait until the user revokes it. Never suggest ticking "Let
   this client place, modify, and cancel orders without asking".
3. Tell the user: "Kite will also ask you to approve each order; that approval cannot be given in chat."
4. The first live order is a small one. An error such as "Insufficient permission" or
   `approval_failure: unsupported_client` means placement is unavailable: never retry.

Going live is the user's own edit of `trader/config.json` (`"paper": false`,
`"broker": "kite"`). This skill never flips it.

**Other Indian brokers with official MCP servers (custom connectors too):**
Dhan (`https://mcp.dhan.co/mcp`) and FYERS (`https://mcp.fyers.in/mcp`) can
place orders; Upstox and Kotak Neo are read-only. The tickets here are in
Kite's shape; for another broker, map the fields by hand and keep all three
gates. No Indian broker is in Claude's connector directory.

## Steps: the entry

1. `ticket.py show`. Only READY tickets go to the user. A ticket that is NOT
   READY or BLOCKED goes back to `/trader-risk`. A PASS does not outlive its
   entry: an intraday ticket is NOT READY once the plan's `valid_until` time or
   the 14:30 entry cutoff has passed, or on another day; a swing ticket once
   it would reach NSE after the plan's `valid_until` / `hold_until`. Then the
   answer is a new plan, not a new check.
2. Show ONE ticket and ask: "Place this order? Reply yes or no." One order
   per question. Never offer "yes to all".
3. Run `ticket.py approve --index N --reply "<the user's reply, word for word>"`.
   If it prints "Not recorded", the reply was not an explicit yes for this
   order (for example "sure", "haan", "yes to all", or a yes that names a
   different stock, quantity or price). Every stock the reply names (any NSE
   code, `.NS` or `.BO`) must be this order's, every number one of its amounts
   (shares, prices, the max loss, the value; "order 1" / "#1" for its ticket
   number), and no word may contradict it: sell or short for a buy, buy for a
   sell (an intraday SHORT SALE ticket takes "short" or "sell" and refuses "buy"),
   CNC / delivery / swing for MIS, MIS / intraday for CNC, market for a
   LIMIT, margin / MTF / F&O ever, amounts in k / lakh / %. This holds with one
   order in the batch too. Ask again. Never turn a reply into a yes yourself.
4. **Paper:** `ticket.py paper --index N`. It fills a LIMIT buy if the delayed
   last price is at or under the limit (an SL buy once its trigger trades, inside
   its limit), records it as placed and filled, and arms the stop, the target
   and the flat-by. Otherwise the order rests and `ticket.py paper` checks it
   again; an intraday entry not filled by 14:30 is cancelled. A CNC **AMO**
   (trader-budget `--amo`, in Kite's AMO hours 16:00-08:58 IST) is never filled
   on the evening it is placed: it rests as "AMO REQ RECEIVED" for its session
   (the next trading day, or today before 09:00) and fills from that session's
   5-minute bars; it is cancelled only if it has not filled by that session's
   15:30. The evening's yes counts for `paper --index N` until 08:58 the next
   morning; in market hours an AMO is refused (size a regular CNC order).
   **Live:** only after "Recorded your yes", call `orders` with exactly the
   JSON the ticket printed. Claude's card appears: Allow once or Deny. If Kite
   answers `approval_required`, show the `approval_url`, record
   `ticket.py result --index N --status approval_required --approval-id ID`
   and do NOT call the tool again; after the user reviews it, check
   `orders` `mode=approval_status`. Then record what happened:
   `ticket.py result --index N --status placed --broker-id <order_id>
   --filled-qty Q --filled-price P` (from `orders` `mode=history`: COMPLETE,
   `filled_quantity`, `average_price`), or `--status denied`, or
   `--status failed --note ...`. A failed or timed-out order is never retried
   without checking `orders` list / history and a new check and a new yes.

## Steps: while it is open, and out by the flat-by

- **Paper:** run `ticket.py paper` (no index) whenever the user asks how it is
  going. It reads the 5-minute bars since the fill and applies the same rules
  as `nsetrader.simulate`: a bar that touches both the stop and the target
  counts as the stop; a gap through a level fills at the open (a gap through
  the stop's limit at the bar's low); an intraday trade still open at the
  flat-by exits at the close of the bar ending then. Charges come from
  `nsetrader.costs`. The bar in progress at the fill is skipped.
- **Live, MIS (intraday):**
  1. Right after the fill: `ticket.py protect --symbol 'M&M.NS'` writes the SL
     sell for the filled quantity (never before the fill: a sell stop that
     triggers first opens a short). `/trader-risk` (an exit, it passes), then
     show, yes, Allow once, `result`.
  2. Target: there is no resting target order at Kite for MIS. When
     trader-alerts rings the target (its `check` says "move the exit now"),
     send it at once: `ticket.py target --symbol 'M&M.NS' --stop-order-id ID`
     MODIFIES the stop into a LIMIT sell at the target, then `/trader-risk`,
     show, yes, Allow once, `result`. Waiting for a fill that was never sent
     can turn a winner into a stop. If Kite rejects the modify, cancel the
     stop and place a SELL LIMIT; the position is unprotected for those seconds,
     so say so.
  3. Flat-by: start 10 minutes early (each order may need three approvals).
     `ticket.py flatten --symbol 'M&M.NS' --stop-order-id ID` modifies the stop
     into a marketable LIMIT (last price x 0.995, rounded down to the tick);
     without an open stop, `flatten --qty 23` writes a fresh SELL LIMIT. Then
     `/trader-risk`, show, yes, Allow once, `result`, and check `portfolio`
     `mode=positions` (the net row must show 0). Never rely on Zerodha's auto
     square-off (15:12 for F&O stocks, ₹50 + GST an order, and it may fail).
- **Live, CNC (swing):** after the fill, `ticket.py protect` writes one GTT
  OCO (stop leg + target leg, both LIMIT, triggers at least 0.25% from the
  last price) for the `gtt` tool. Tell the user every time: without DDPI/POA
  they must authorise the sell in CDSL TPIN each trading day after 07:00 or a
  triggered leg is rejected; the shares reach the demat at T+1, so a stop on
  the buy day may be rejected (trader-alerts watches it); if they sell by hand
  they must delete the GTT (`gtt` `mode=delete` with its `trigger_id`). The
  time exit at the end of the swing is `flatten --product CNC`.
- After any exit: list open orders and GTTs for the symbol and remove
  leftovers. One live exit order per position, always.
- Record every fill: `ticket.py fill --symbol 'M&M.NS' --side sell --qty 23 --price 3458.80`.

## Example: M&M.NS on Thu 2026-11-19 (paper)

```
ORDER 1 of 1, PAPER (local journal, no broker call), Zerodha Kite (NSE)
  BUY 23 M&M.NS (NSE:M&M), MIS intraday, limit ₹3,408.50, good for today
  stop-loss after the fill: SL sell, trigger ₹3,378.10, limit ₹3,369.60
  target ₹3,458.80: the stop is modified into a limit sell there
  flat by 15:05 IST: whatever is still open is sold before then
  max loss about ₹968.74 including ₹74.04 charges if the stop fills at ₹3,369.60 (it can fill worse in a fast market or a gap)
  READY: trader-risk PASS, waiting for your yes
  PAPER: no Kite tool is called. After your yes: ticket.py paper --index 1 fills it in
  trader/state/paper.json from a delayed quote. Live, Claude would call `orders` with:
    {"mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": "M&M",
     "transaction_type": "BUY", "quantity": 23, "product": "MIS", "order_type": "LIMIT",
     "price": 3408.5, "validity": "DAY", "tag": "tr26111901e"}
```

The user replies "yes 23 M&M.NS". `paper --index 1` at 09:36 fills it at the
09:35 last price, ₹3,405.00, and arms the stop ₹3,378.10 (limit ₹3,369.60),
the target ₹3,458.80 and the 15:05 flat-by. `paper` at 10:05 reads the bars:
the 09:55 bar's high ₹3,464.50 reaches the target, so the journal sells 23 at
₹3,458.80: ₹1,237.40 before charges, ₹1,162.29 after ₹75.11 charges. Live,
the same ticket's JSON goes to `orders` after the yes and Allow once; the
`why`, the plan and the legs stay in the file and are never sent.

## What it never does

- Never places an order without all three gates, and never two orders (or two legs) on one yes.
- Never places orders from a scheduled or background task: nobody is there to say yes.
- Never asks for, reads, stores or repeats passwords, TOTPs, API keys or tokens; Kite's login is OAuth in the browser.
- Never switches `"paper"` to false or `"broker"` to kite. The user does that themselves.
- Never calls `orders` or `gtt` (or a legacy write tool) while the config is paper.
- Never uses Kite `alerts` (ATO), never ticks or suggests "allow future orders", never sets a tool to Always allow.
- Never retries after a timeout or an unclear result: reconcile with `orders` list / history first.
- Never uses MARKET or SL-M without market protection, bracket or cover orders, MTF or NRML.
- Never relies on the broker's auto square-off, and never promises a fill price: a LIMIT may not fill, and a stop can fill worse in a gap.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation. Not a
  SEBI-registered adviser.
- Paper trading by default (`"paper": true`, `"broker": "paper"`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions; in Claude Code an `ask` rule). Never set an order tool to
  "Always allow".
- No F&O, margin (MTF, MIS leverage) or crypto unless the config allows it and the user confirms. Short selling only as an
  intraday (MIS) short from a short plan (SELL first, then ONE SL BUY stop); never a delivery or swing short.
- Broker logins happen in the broker's own page (Kite uses OAuth in the browser); passwords, TOTPs and
  API keys never go in the chat. If the user pastes one anyway, tell them to delete that message and
  change it at the broker.
