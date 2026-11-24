# Letting Claude place NSE orders safely: Indian brokers, Kite MCP and the order model

Research for `trader-broker` and `trader-budget` (DESIGN.md §8). It replaces the pack's Alpaca and
Interactive Brokers instructions for an NSE cash-market, long-only, no-leverage trader.

- **Checked:** 2026-11-24 (IST). Tool names and parameters were read from source code at pinned
  commits. Endpoints were probed live from this machine with `curl --cacert cacert.pem`. No login
  to any broker was made, and no order was placed.
- **How to read the tags:** every fact ends with `(source ID · confidence)`. The source IDs are listed
  in [Sources](#sources) at the end, each with its URL.
  - **High:** read today in a primary source (code at a pinned commit, an official doc page, or a live
    probe).
  - **Medium:** a primary source that may be stale or indirect, for example a support article that
    disagrees with the code, a forum reply from broker staff, or behaviour inferred from a related
    documented case.
  - **Low:** inference, or absence of evidence after a search.
- Not investment advice. Paper trading stays the default.

---

## 0. Summary

1. **Zerodha's official Kite MCP server** is `zerodha/kite-mcp-server` (MIT, written in Go). The hosted
   endpoint is `https://mcp.kite.trade/mcp` (K1 · High). The hosted server now runs the new
   OAuth build from the `develop` branch (pre-release v0.4.0-dev3x). It has **8 grouped tools that take
   a `mode` parameter**: `portfolio`, `orders`, `gtt`, `market`, `alerts`, `mutual_funds`, `session`,
   `help`. They replace the 22 older `get_*` / `place_order` names (K5, K6, K11, K15 · High for the
   code; Medium-High that this build is the one deployed).
2. **Order placement on the hosted server is not settled.** The deployed code and the docs the server
   publishes say that `orders` `mode=place|modify|cancel` works, but only after the user approves each
   order in a Kite form or a browser link (K6, K9, K12, K13 · High). Zerodha's own support article,
   last edited 2026-11-04, still says *"All operations are read-only. Order placement is not available
   except for GTT orders"* (K20 · High that it says this). Treat placement as **unknown until
   `tools/list` and one real call show it**. The skill must detect this at run time (§1.6).
3. **GTT and Alerts/ATO sit outside Kite's approval step** (K12, K13 · High). On Kite, Claude's own
   "Needs approval" setting is the only machine gate in front of `gtt`, so it must never be set to
   Always allow.
4. **Claude permissions cannot tell reads from writes inside `orders`.** One tool does both, so setting
   `orders` to "Needs approval" also prompts for every order-book read. That is acceptable. In Claude
   Code, `--disallowedTools "mcp__kite__orders(mode:place)"` can block single modes from the
   command line; settings.json cannot (A3 · High).
5. **Closing Auction Session (CAS), live since 2026-08-03:** for F&O stocks such as RELIANCE,
   continuous trading stops at **15:15**. The exchange drops open stop-loss orders at 15:15, and
   **Zerodha auto-squares MIS at 15:12**, charging ₹50 + GST per order (Z1, Z2 · High). The contract's
   flat-by of 15:15 is too late for these stocks at Zerodha. See §7.
6. **Order model:** bracket orders are not offered (C1, C5 · High). SL-M is still allowed on NSE
   equity, but MARKET and SL-M orders sent through the API now need `market_protection` (C1, C6 ·
   Medium). GTT is available for CNC, NRML and MTF, **not MIS** (Z9 · High). The skill should use
   LIMIT entries, SL (stop-limit) stops for intraday, and a two-leg GTT (OCO) for swing.
7. **Other brokers:**
   - Dhan (`https://mcp.dhan.co/mcp`) and FYERS (`https://mcp.fyers.in/mcp`) run official hosted MCP
     servers that **place orders**.
   - Upstox (`https://mcp.upstox.com/mcp`) and Kotak Neo are **read-only**.
   - Groww has a live OAuth MCP endpoint, but I found no documentation for it.
   - I found no official MCP for Angel One or ICICI Direct.
   - **No Indian broker is in Claude's connector directory.** It does list IBKR, Webull, Questrade and
     Schwab Advisor Services. (B1-B8, A5 · Medium-High)
8. **Paper trading:** Zerodha has no paper account and no API sandbox (Z14, Z15 · High). Dhan and
   Upstox sandboxes exist for their REST APIs only, not through MCP. Recommendation: a **local paper
   journal is the default**, and the broker is never called while `"paper": true`.

---

## 1. Zerodha Kite MCP server

### 1.1 What it is and which version is live

| fact | value | src · conf |
| --- | --- | --- |
| repo | github.com/zerodha/kite-mcp-server, MIT, homepage `https://mcp.kite.trade`, last push 2026-11-23 | K1 · High |
| branches | `master` (last commit 2026-07-10, 22 flat tools, no OAuth) and `develop` (93 commits ahead, OAuth, grouped tools, order approvals) | K2, K5 · High |
| releases | only pre-releases cut from `develop`: v0.4.0-dev37 (2026-11-19), dev36 (2026-11-11), and earlier | K16 · High |
| hosted server's build | **develop line.** Unauthenticated `POST /mcp` returns `401` with `WWW-Authenticate: Bearer resource_metadata=…/.well-known/oauth-protected-resource`, the OAuth discovery documents exist, `/sse` returns 404 (master served `/sse`), and `/order-approvals/<64 hex>` renders Kite's "Approval unavailable" page, a handler only develop has | K15 · High (probe), Medium-High (inference) |
| what changed when | issues show the hosted server still used the legacy `login` tool and the old names (`delete_gtt_order`, `get_gtts`) on 2026-10-15, 2026-10-30 and 2026-11-02. The hosted docs now describe "Approve for later", added on develop 2026-11-09. So the switch happened between 2026-11-02 and 2026-11-24 | K18, K12 · Medium |
| cost | the hosted connection is free and needs a Zerodha account. It does not need a Kite Connect subscription or API keys | K13, K20 · High |
| self-hosting | needs your own Kite Connect app. The free "Personal" plan includes orders, GTT and alerts but no market data; ₹500/month adds quotes and historical data. **API order placement requires a whitelisted static IP from 1 April 2026** | Z16, Z17 · High |

The skill must handle **both name sets**, because a client or a self-hosted server may still serve the
legacy names. §1.4 maps one set to the other.

### 1.2 Adding it to Claude Desktop and to Claude Code

**Claude Desktop, remote connector (recommended; no Node.js, which this machine does not have):**

1. Customize > Connectors > **+ Add** > **Add custom connector** (A1 · High). Older builds call
   this Settings > Connectors.
2. Name: `kite`. Remote MCP server URL: `https://mcp.kite.trade/mcp`. Click Continue (K10, K20 · High).
   Zerodha's own guide uses the name "Kite MCP". A short name keeps the Claude Code tool names
   predictable (§6.2).
3. Authentication: **Sign in now**. OAuth client: **Use Claude's published identity (Recommended)**.
   Then Add (A1, K20 · High).
4. Turn it on per conversation with **+** > **Connectors** (A1 · High).
5. Remote connectors connect from Anthropic's cloud, not from this computer (A1 · High). The local TLS
   proxy therefore does not affect the server link. The Kite login itself happens in your browser.

**Claude Desktop, local bridge (only if Node.js is installed):** Settings > Developer > Edit Config, then
restart (K10 · High):

```json
{
  "mcpServers": {
    "kite": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://mcp.kite.trade/mcp"]
    }
  }
}
```

**Claude Code** (K10, A4 · High):

```bash
claude mcp add --transport http kite https://mcp.kite.trade/mcp    # local scope, this project only (default)
claude mcp list
# inside Claude Code: /mcp -> kite -> Authenticate (opens the browser for Kite login)
claude mcp remove kite                                             # to undo
```

Add `--scope user` to make it available in every project (K10 · High). Keep the default local scope for
a trading account. `--scope project` would write `.mcp.json` into the repo for everyone who opens it
(A4 · High).

If you add Kite as a claude.ai connector instead, Claude Code shows its tools as
`mcp__claude_ai_<connector name>__<tool>`. Spaces and dots in the name become `_`, so a connector named
`Kite MCP` gives `mcp__claude_ai_Kite_MCP__orders` (A3 · Medium: the naming rule is documented, but
this exact name was not observed).

### 1.3 Login and session

| step | src · conf |
| --- | --- |
| The client registers itself with OAuth (dynamic client registration at `/register`, PKCE S256) and opens a browser. Zerodha first shows a consent page naming the client and its return address. You then sign in on Kite's own page with password plus TOTP or app code. Your Zerodha password never reaches Claude | K5, K14, K15, K20 · High |
| The grant lasts up to **7 days** from login. Logging out (`session` `mode=logout`) ends it at once. A server restart also ends it, because sessions are kept in memory. Note: the code now persists approvals in SQLite, so this README line may be stale | K5 · High (as documented) |
| Kite's own access token expires at the **next 06:00 IST**. The server renews it only when Kite issued a refresh token. Otherwise you sign in again. A request that places or modifies an order is **never replayed automatically** | K5 · High |
| Legacy builds (`master`) used a `login` tool instead. It returns a link to `https://mcp.kite.trade/authorize?session_id=…`, and you open it yourself | K4, K18 · High |

### 1.4 Exact tool names and parameters

**Current hosted tool set (develop, `RegisterTools`)** (K5, K6, K7, K8, K11 · High):

| tool | modes | annotation | what can change |
| --- | --- | --- | --- |
| `portfolio` | `profile`, `margins`, `holdings` (`type`: full / summary / compact), `positions` | readOnlyHint | nothing |
| `market` | `quote`, `ltp`, `ohlc`, `historical`, `search`, `option_chain` | readOnlyHint | nothing |
| `orders` | `list`, `history`, `trades`, `all_trades`, **`place`, `modify`, `cancel`**, `approval_status`, `permissions` | none (it changes the account) | orders, behind Kite's approval step |
| `gtt` | `list`, **`place`, `modify`, `delete`** | none | GTT triggers. **Kite does not ask for approval here** |
| `alerts` | `get`, **`create`, `modify`, `delete`** (`alert_type` simple or **`ato`**, alert-to-order basket) | none | alerts, and ATO baskets that **place orders**. **Kite does not ask for approval here** |
| `mutual_funds` | `holdings` | none | nothing |
| `session` | `status`, `logout` | none | ends the login |
| `help` | `key` (for example `/orders/prepare`) | readOnly, idempotent | nothing |
| `open_kite_view`, `kite_explorer` | read-only widgets. Listed only for clients that support MCP Apps | readOnlyHint | nothing |
| `orders_read`, `gtt_read` | app-only widget reads, hidden from the model (`ui.visibility: ["app"]`) | readOnlyHint | nothing |

**`orders` parameters**, from `ordersSchema` in `mcp/orders_tool.go` (K6 · High):

| parameter | type / values | used by |
| --- | --- | --- |
| `mode` | required; one of the modes above | all |
| `variety` | `regular` (default), `co`, `amo`, `iceberg`, `auction` | place, modify, cancel |
| `exchange` | `NSE` (default), `BSE`, `MCX`, `NFO`, `BFO` | place |
| `tradingsymbol` | string, ≤ 200 bytes, for example `RELIANCE` | place |
| `transaction_type` | `BUY`, `SELL` | place |
| `quantity` | integer 1 to 2147483647, in units (not lots) | place, modify |
| `product` | `CNC`, `MIS`, `NRML`, `MTF` | place |
| `order_type` | `MARKET`, `LIMIT`, `SL`, `SL-M`; **required for modify too** | place, modify |
| `price` | number ≥ 0; the limit price for LIMIT and SL | place, modify |
| `trigger_price` | number ≥ 0; for SL and SL-M | place, modify |
| `validity` | `DAY` (the server default), `IOC`, `TTL` | place, modify |
| `validity_ttl` | integer minutes; required when validity is TTL | place, modify |
| `disclosed_quantity` | integer ≥ 0 | place, modify |
| `iceberg_legs`, `iceberg_quantity` | integers | place |
| `tag` | string ≤ 20; Kite says alphanumeric | place |
| `market_protection` | number: `-1` auto, `0` off, `1`-`100` percent; for MARKET and SL-M. **Accepted on place only, not on modify** | place |
| `autoslice` | boolean | place |
| `approval_method` | `auto` (default) or `browser` | place, modify, cancel |
| `approval_id` | string ≤ 64; required for `approval_status` | approval_status |
| `order_id` | string; letters, digits, `-` and `_` only | history, trades, modify, cancel |
| `from`, `limit` | integers; limit 1 to 500, default 100 | list, all_trades |

Modify sends only the fields you supply, plus `order_type`, which is always required. Cancel and modify
first read the current order so it can be shown for approval (K6 · High).

**`gtt` parameters** (K7 · High):

- `mode`; `trigger_id` (integer, for modify and delete); `exchange`; `tradingsymbol`; `last_price`
  (required); `transaction_type`; `product` (required for place); `trigger_type` (`single` or
  `two-leg`).
- Single leg: `trigger_value`, `quantity`, `limit_price`.
- Two leg: `upper_trigger_value`, `upper_quantity`, `upper_limit_price`, `lower_trigger_value`,
  `lower_quantity`, `lower_limit_price`.
- `from`, `limit` for list.

The resulting Kite orders are always **LIMIT**: the Go client hard-codes `OrderTypeLimit`. It sends
`trigger_values` as `[lower, upper]` and the orders in the same order (C4 · High). Always send
`product` on modify. If it is left out, the client falls back to CNC; on master this was a known bug
(K19 · High).

**`market` parameters** (K11 · High):

- `quote`, `ltp`, `ohlc`: `instruments` as an array of 1 to 500 `"EXCHANGE:SYMBOL"` strings, for
  example `["NSE:RELIANCE"]`. Missing symbols are listed in `meta.missing_instruments`. `ltp` and
  `ohlc` carry **no timestamp**; use `quote` for `timestamp` and `last_trade_time`.
- `historical`: `instrument_token` (from `search`), `interval` (`minute`, `3minute`, `5minute`,
  `10minute`, `15minute`, `30minute`, `60minute`, `day`), `from_date` and `to_date` in IST
  (`YYYY-MM-DD HH:MM:SS`), and optional `continuous` and `oi`.
- `search`: `search_mode` (`search`, `get_by_id`, `get_by_tradingsymbol`, …), `query`,
  `filter_on` (`id`, `name`, `isin`, `tradingsymbol`, `underlying`), `exchange`, `tradingsymbol`,
  `include_live_quote`, `from`, `limit`.

**`portfolio`:** `mode`, `type` (holdings only), `from`, `limit`. Position rows carry
`view: "day" | "net"`. Use `net` for exposure and never add the two views together (K11 · High).

**Legacy names** (master, `mcp/mcp.go`, `get_tools.go`, `market_tools.go`, `post_tools.go`)
(K3, K4 · High). `*` marks a required parameter.

| grouped call | legacy tool | legacy parameters |
| --- | --- | --- |
| `orders` place / modify / cancel | `place_order`, `modify_order`, `cancel_order` | same names as above, **without** `mode`, `market_protection`, `autoslice`, `approval_*`. `variety*` must be sent explicitly (issue #69) |
| `orders` list / history / trades / all_trades | `get_orders`, `get_order_history`, `get_order_trades`, `get_trades` | `order_id*` for history and trades; `from`, `limit` |
| `gtt` place / modify / delete / list | `place_gtt_order`, `modify_gtt_order` (no `product`), `delete_gtt_order`, `get_gtts` | same leg fields |
| `portfolio` | `get_profile`, `get_margins`, `get_holdings`, `get_positions` | `from`, `limit` |
| `market` | `get_quotes`, `get_ltp`, `get_ohlc` (`instruments*`), `get_historical_data` (`instrument_token*`, `from_date*`, `to_date*`, `interval*`, `continuous`, `oi`), `search_instruments` (`query*`, `filter_on`) | |
| `mutual_funds` | `get_mf_holdings` | |
| sign-in | `login` | none |

### 1.5 Is order placement enabled? The evidence

| source | says | src · conf |
| --- | --- | --- |
| maintainer, issue #25, 2025-06-11 | "In the hosted version, we only provide operations that are read-only – order placement is not available." | K17 · High (as of then) |
| master README | "The hosted version at mcp.kite.trade excludes potentially destructive trading operations" | K2 · High (stale) |
| issue #94, 2026-10-15 | on the hosted server, `place_gtt_order` and `delete_gtt_order` worked; GTT changes were allowed | K18 · Medium |
| Zerodha support, modified **2026-11-04** | "Read-only operations: All operations are read-only. Order placement is not available except for GTT orders." | K20 · High that it says this |
| Zerodha product page | "Read-only access." | K21 · High that it says this |
| hosted docs served by `mcp.kite.trade` | placement, modification and cancellation go through a native form or browser approval; "Tool availability depends on the deployment. Check `tools/list`" | K11-K14 · High |
| develop code | `orders` place, modify and cancel run through `withTradeApproval`. The browser-approval handler is mounted on every develop build and answers on the hosted host | K6, K9, K15 · High |

**Conclusion (Medium):** Zerodha officially still says hosted Kite MCP is read-only apart from GTT.
The approval-gated order code is deployed, and the docs say it works. Whether `orders` is in the hosted
`tools/list` today, and whether `mode=place` succeeds, could not be checked without a Zerodha login.
`trader-broker` must decide at run time:

1. List the tools. Neither `orders` nor `place_order` → **placement unavailable**; say so and stay on
   paper.
2. One of them is present → make the first live use a small, explicitly approved order. Treat an
   error such as "Insufficient permission for that call" (the 2025 wording, K17) or
   `approval_failure: unsupported_client` as "placement unavailable on this connection". **Never
   retry.**
3. `gtt` (or `place_gtt_order`) can be present while `orders` is not. In that case GTT is the only
   order path.

### 1.6 Kite's own approval step (develop build)

All rows: K6, K9, K12, K13 · High unless stated.

- **Native form.** Placement, modification and cancellation through `orders` need approval in an MCP
  form when the client supports form elicitation. Claude Code declares `elicitation: {form:{}, url:{}}`
  on HTTP servers (A4 · High), so the form can appear in the terminal.
- **Browser link.** Otherwise the server returns `status: approval_required`, `approval_url`,
  `approval_id` and `expires_at`, and **nothing has been sent to Kite**. The user opens the link, signs
  in to the same Kite account again, checks the account, client, symbol, exchange, side, quantity,
  product, order type, price and validity, then clicks **Place this order**, **Apply these changes**
  or **Cancel this order**.
- **After a browser review.** Call `orders` `mode=approval_status` with the `approval_id`. **Do not
  repeat the order call.** Links expire after **5 minutes**. Outcomes are kept for up to 15 minutes.
  One approval allows **one** submission attempt.
- **Typing "yes" in chat does not replace** the form or the browser review.
- **"Approve for later. Do not place now"** saves an approval for that exact order for later use.
  Limits: up to 8 pending or saved approvals per connection, 32 per Kite account.
- **The optional checkbox "Let this client place, modify, and cancel orders without asking".** It is
  unchecked by default. When ticked, orders skip review until it expires, the user logs out, or the
  user revokes it. `orders` `mode=permissions` returns `future_orders_allowed` and a revoke link
  ("Ask me before every order"). **The skill must never suggest ticking it, and must warn when it is
  true.**
- **GTT and Alerts/ATO changes are outside this approval step**, and Zerodha warns they "can create
  future trades". Approval means the order was authorised, not that it was accepted or filled.
- A pending call after a client timeout must not be retried. Reconcile with `orders` `list` and
  `history` first (`help` `/orders/reconcile`).

### 1.7 Limits

| limit | value | src · conf |
| --- | --- | --- |
| order rate | 10 per second and 400 per minute. Above 10 per second, an algo needs exchange approval | C3, Z18 · High |
| orders per day | 5,000 per user or API key, across all segments. Rejected attempts also count | C3 · High |
| modifications | at most **25 per order**. After that, cancel and place a new order | C3 · High |
| quote endpoint | 1 request per second; historical candles 3 per second | C3 · High |
| active GTTs | at most 500 per account | Z9 · High |
| list pages | `limit` 1 to 500, default 100; follow `pagination.has_more` | K11 · High |
| market orders through the API | "As per the new Algo requirement, MARKET orders placed through the Kite Connect API must have market protection enabled" (Zerodha forum reply, 2026-11-19). The docs say `market_protection` applies to MARKET and SL-M | C1, C6 · Medium |
| `algo_id` | added to pykiteconnect 2026-07-23 for the SEBI algo framework. Not exposed by Kite MCP, and not needed at our order rates | C5 · Medium |
| static IP | needed for API orders **from your own API key** since 2026-04-01. Unknown whether it applies to hosted MCP orders (Zerodha's servers send them) | Z16 · High / Low |
| GTT trigger hours | F&O stocks (CAS) trigger until 15:15, other stocks until 15:30. Triggers fire only during market hours | Z2, Z9 · High |

---

## 2. Kite Connect order model for a long-only equity trader

| field | values | use here | src · conf |
| --- | --- | --- | --- |
| `variety` | `regular`, `amo`, `co`, `iceberg`, `auction` | **`regular`**. Use `amo` only to queue a swing entry outside market hours. Never `co`, `iceberg` or `auction` | C1, K6 · High |
| `product` | `CNC` delivery, `MIS` intraday, `NRML` F&O overnight, `MTF` margin funding | **`MIS`** intraday, **`CNC`** swing. Never `MTF` (that is leverage) or `NRML` | C1, Z20 · High |
| `order_type` | `MARKET`, `LIMIT`, `SL` (stop-limit), `SL-M` (stop-market) | entries: `LIMIT`, or `SL` BUY for "buy above". Stops: `SL` SELL with a small gap. Avoid `MARKET` and `SL-M` (they need `market_protection`; see below) | C1, C6 · High / Medium |
| `validity` | `DAY`, `IOC`, `TTL` (+ `validity_ttl` minutes) | **`DAY`** | C1 · High |
| `trigger_price` | required for SL and SL-M. A **sell** SL needs trigger ≥ price; a **buy** SL needs trigger ≤ price | stop trigger | Z5, Z-err · High |
| `price` | limit price for LIMIT and SL | — | C1 · High |
| `tag` | optional, alphanumeric, ≤ 20 characters, returned in the order book | ticket id, for example `tr26112501e` | C1 · High |
| `market_protection` | `-1` auto, `1`-`100` percent; MARKET and SL-M only. It turns the order into a limit order inside the exchange's price-protection band | only if a MARKET or SL-M order is ever used, and then always `-1` | C1, C6 · High / Medium |

**SL-M on NSE equity cash: still allowed.**
- NSE stopped SL-M only for **options**, from 27 Sep 2021 (Z4 · High). BSE has blocked SL-M in all
  segments (Z3 · High). Zerodha's SL-M examples for stocks are current, edited 2026-07-03 (Z5 · High).
- Through the API, an SL-M order needs `market_protection` (C1, C6 · Medium). The legacy
  `place_order` tool has no such field, so an SL-M sent through it may be rejected (K3 · Medium).
- **Default for the skill:** SL (stop-limit) with the limit 0.25% to 0.5% below the trigger. Zerodha
  documents this as "using SL like SL-M" (Z4 · High).
- The SL can stay open without filling if price gaps through the limit (Z5 · High). trader-alerts
  must watch it.

**Bracket orders (BO): not available.**
- `bo` is missing from Kite Connect's `variety` list and from every MCP enum (C1, K3, K6 · High).
- pykiteconnect removed its BO parameters on 2023-01-05 ("depreciating all BO properties")
  (C5 · High).
- There is no single "entry plus stop plus target" order at Zerodha.

**Cover orders (CO): exist, but do not use them.**
- A CO is intraday only (NSE equity, not F&O or BSE). It is a market or limit entry with a
  **compulsory** stop within 10%; the stop **cannot be cancelled**; you exit only from the order book
  (Z6 · High, edited 2026-11-20).
- The MCP `product` enum has no `CO`, so whether a CO can be placed through MCP is unverified
  (K6 · Low).

**GTT (Good Till Triggered)** (Z9-Z13, C2, C4, C6 · High unless stated):

- **Products:** CNC, NRML and MTF only. **Not available for MIS** (Z9).
- **Types:** single trigger, and **two-leg OCO** with one stop and one target; when one leg
  triggers, the other is cancelled. On equity, an OCO can only be a SELL; a BUY OCO exists only for
  F&O (Z9).
- **Validity:** 1 year. A trigger fires **once**, even if the resulting order does not fill. The
  triggered order is a **CNC LIMIT DAY** order and is cancelled at the close if it does not fill
  (Z10, Z13).
- **Distance:** a GTT is disabled when its trigger is less than **0.25% from the last price**
  (Z11 · High).
- GTTs are cancelled by corporate actions worth more than 2% (bonus, split, rights and others) and by
  a series or category change (Z9, Z11).
- **Selling holdings with a GTT** needs **CDSL TPIN authorisation every trading day after 07:00**,
  unless the account has DDPI or POA. Without it, the triggered sell is rejected (Z12 · High).
- **The shares must already be in holdings when the GTT triggers.** CNC shares bought today arrive in
  holdings at T+1, so a stop hit on the buy day may be rejected (C6 · Medium).
- A GTT stays active after you exit the position by hand: **delete it yourself.** Zerodha: "Ensure to
  cancel any open GTT stoploss orders when directly exiting the positions" (Z-gtt-sl · High).

**MIS auto square-off at Zerodha (equity)** (Z1, Z2, Z7 · High):

| stocks | auto square-off | notes |
| --- | --- | --- |
| **CAS stocks = F&O stocks** (RELIANCE, for example) | **15:12** | continuous trading ends at 15:15 (CAS since 2026-08-03) |
| non-F&O stocks | 15:25 | unchanged |
| F&O contracts | 15:26 | not used here |

- Each order Zerodha squares off costs **₹50 + 18% GST**. No new MIS orders are accepted after the
  cut-off. Zerodha "may" square off but has no duty to: if the square-off fails, for example because
  of a circuit or a link failure, the position is carried forward as CNC (Z21 · High).
- During the CAS window from 15:15 to 15:20, Kite collects orders as AMOs and sends them at 15:20.
  The 15:20-15:25 session takes market and limit orders; 15:25-15:30 takes limit orders only and
  closes at a random moment between 15:28 and 15:30 (Z2 · High).

**What happens to a stop-loss order after the position is closed:**

1. **You exit some other way** (the target LIMIT fills, or you sell by hand). The SELL SL or SL-M MIS
   order **stays live**. If it later triggers, it sells shares you no longer hold and **opens a short
   MIS position**, because equity shorting is allowed in MIS. Zerodha's own guidance: "remember to
   cancel your stoploss order if your target order is executed" (Z8, Z-short · Medium; documented for
   futures, applied here to equity MIS).
2. **Zerodha's auto square-off.** It cancels the open limit order linked to the position and squares
   the position off; you are charged once (Z7 · High).
3. **F&O (CAS) stocks at 15:15.** The exchange **does not carry stop-loss orders** into the auction,
   so a resting SL on RELIANCE disappears at 15:15 (Z2 · High).
4. **CNC.** Zerodha says the "target and stop-loss at the same time" approach is "not applicable for
   stocks using CNC product type". Use a GTT OCO for CNC (Z8 · Medium).
5. **GTT OCO.** When one leg fires, the other is cancelled automatically. An exit made outside the
   GTT leaves the GTT active (Z9, Z-gtt-sl · High).

**Rule for the skill:** at most **one live exit order per position**. After any fill, list open orders
and GTTs for the symbol and remove anything left over.

**AMO timings for NSE equity** (Z19 · High):
- Place, modify or cancel AMOs from 16:00 to 08:58; nothing between 01:00 and 05:30.
- MARKET and LIMIT AMOs go to the exchange at 09:00; SL and SL-M AMOs at 09:15.

---

## 3. The exact JSON for trader-budget and trader-broker

### 3.1 Conventions

- **Symbol:** `tradingsymbol` is the bare NSE code (`symbols.nse_code("RELIANCE.NS")` → `"RELIANCE"`),
  with `exchange: "NSE"`. Keep `.NS` everywhere else (CLAUDE.md).
- **Types:** quantities are JSON integers; prices are JSON numbers. This differs from Alpaca's
  strings.
- **Prices:** rounded with `market.round_to_tick`: entry and buy limits **up**; stops, stop limits and
  targets **down** (DESIGN.md §3). The examples use multiples of ₹0.10, which are valid under both a
  ₹0.05 and a ₹0.10 tick. The real tick comes from `tick_sizes.json`.
- **Tag:** `tr` + `YYMMDD` + two-digit ticket number + role, where role is `e` entry, `s` stop,
  `t` target, `x` flatten. Example: `tr26112501e`. Alphanumeric, ≤ 20 characters.
- **Sizing on the worst case:** pass trader-budget the **entry limit price** and the **stop's limit
  price**, not the trigger, so the loss stays within the risk budget even when the SL fills at its
  limit. It is the same `costs.size_position(...)` call with different inputs, so no contract change
  is needed.
- **Examples:** the session is Wed 2026-11-25 (2026-11-24 is an NSE holiday). RELIANCE closed at
  ₹1,377.50 on 2026-11-20 (D1). Capital ₹1,00,000, risk 1%, so at most ₹1,000 at risk. The prices are
  illustrative, not a recommendation.
- **Two tool sets:** each leg names the grouped tool (`orders` / `gtt`) and the legacy tool. The legacy
  arguments are the same minus `mode`, `market_protection`, `autoslice` and `approval_method`.

### 3.2 (a) Intraday: MIS buy, protective SL after the fill, then the target

Plan: entry buy limit 1,386.00; stop trigger 1,377.00 (−0.65%, inside the 0.3% to 2% band); stop
limit 1,373.50; target +1% → 1,399.86, rounded down to **1,399.80**. Worst case per share:
1,386.00 − 1,373.50 = 12.50. Size: risk allows ⌊1,000 / 12.50⌋ = 80, capital allows ⌊1,00,000 / 1,386⌋
= 72, so **72 shares** (limited by capital). Loss at the trigger: ₹648. Worst case at the stop limit:
₹900. Profit at the target: ₹993.60 before charges. RELIANCE is an F&O stock, hence a CAS stock:
**flat by 15:10** (§7).

**Leg 1, entry (now, inside 09:30 to 14:30):** a marketable LIMIT, not MARKET.

```json
{"mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": "RELIANCE",
 "transaction_type": "BUY", "quantity": 72, "product": "MIS", "order_type": "LIMIT",
 "price": 1386.00, "validity": "DAY", "tag": "tr26112501e"}
```

For a "buy above the trigger" entry (setup `entry.type == "stop"`), use a buy stop-limit with
trigger ≤ price:
`"order_type": "SL", "trigger_price": 1385.00, "price": 1386.00`.

**Check the fill:** call `{"mode": "history", "order_id": "<entry id>"}`. Wait until the last row has
`"status": "COMPLETE"` and read `filled_quantity` and `average_price`. `OPEN` or `TRIGGER PENDING`
means not filled yet; `REJECTED` or `CANCELLED` means stop here (C1 · High). If the order is only
partly filled, size the stop to the filled quantity.

**Leg 2, protective stop (only after the entry has filled):** the quantity equals the filled
quantity.

```json
{"mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": "RELIANCE",
 "transaction_type": "SELL", "quantity": 72, "product": "MIS", "order_type": "SL",
 "trigger_price": 1377.00, "price": 1373.50, "validity": "DAY", "tag": "tr26112501s"}
```

An SL-M alternative works only with the grouped `orders` tool:
`"order_type": "SL-M", "trigger_price": 1377.00, "market_protection": -1` (no `price`).

Placing the SELL stop before the BUY fills is wrong: if it triggered first, it would open a short.

**Leg 3, target (when trader-alerts sees a last price ≥ 1,399.80):** **modify the stop** into a
limit sell. That way only one exit order ever exists, and none is left behind to open a short.

```json
{"mode": "modify", "variety": "regular", "order_id": "<stop order id>",
 "order_type": "LIMIT", "price": 1399.80}
```

Kite's own API example changes `order_type` in a modify call (C1 · High). The MCP modify passes
`order_type` and `price` through (K6 · High). If a modify is rejected, cancel the stop
(`{"mode": "cancel", "variety": "regular", "order_id": "<stop id>"}`) and then place a SELL LIMIT at
1,399.80 tagged `tr26112501t`. The position is unprotected for those seconds, so say so on the
ticket.

**Leg 4, flatten by 15:10 IST** (start the routine at 15:00, because each order needs up to three
approvals). Modify the same stop order into a **marketable limit**: last price × 0.995, rounded down.
With a last price of 1,389.90 that gives 1,382.90. Modify does not accept `market_protection`
(K6 · High), so a modify to MARKET could be rejected.

```json
{"mode": "modify", "variety": "regular", "order_id": "<stop order id>",
 "order_type": "LIMIT", "price": 1382.90}
```

Then check `{"mode": "positions"}` on `portfolio`: the `net` row for RELIANCE MIS must show quantity
0. If the stop order has already gone (filled or cancelled) and shares remain, place a fresh SELL
LIMIT for the remaining quantity, tagged `tr26112501x`.

**For reference:** the Kite REST request behind Leg 2 is
`POST /orders/regular` with `tradingsymbol=RELIANCE&exchange=NSE&transaction_type=SELL&order_type=SL&quantity=72&product=MIS&price=1373.5&trigger_price=1377&validity=DAY&tag=tr26112501s`
(C1 · High).

### 3.3 (b) Swing: CNC buy, then a GTT OCO (stop + target)

Plan: buy above 1,380.00 using a stop-limit (trigger 1,380.00, limit 1,382.00); stop trigger 1,352.00
with leg limit 1,348.00; target +3% on 1,380.00 → **1,421.40** with leg limit 1,419.00. Worst case per
share: 1,382.00 − 1,348.00 = 34.00 → ⌊1,000 / 34⌋ = **29 shares** (limited by risk; the plain
entry-minus-stop formula would give 35). Value ₹40,078. Worst-case loss: ₹986. Profit at the planned
target: ₹1,200.60 before charges.

**Leg 1, entry:**

```json
{"mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": "RELIANCE",
 "transaction_type": "BUY", "quantity": 29, "product": "CNC", "order_type": "SL",
 "trigger_price": 1380.00, "price": 1382.00, "validity": "DAY", "tag": "tr26112502e"}
```

A DAY order expires at the close. If `valid_until` is a later date, trader-broker places it again on
the next session after a new risk check. Outside market hours, use `"variety": "amo"`.

**Leg 2, GTT OCO (after the fill; `last_price` taken from a fresh `market` `ltp`):**

```json
{"mode": "place", "exchange": "NSE", "tradingsymbol": "RELIANCE", "transaction_type": "SELL",
 "product": "CNC", "trigger_type": "two-leg", "last_price": 1384.60,
 "lower_trigger_value": 1352.00, "lower_quantity": 29, "lower_limit_price": 1348.00,
 "upper_trigger_value": 1421.40, "upper_quantity": 29, "upper_limit_price": 1419.00}
```

Check before sending: both triggers are at least 0.25% from `last_price`. Here they are 2.35% and
2.66% (Z11). The legacy tool is `place_gtt_order` with the same arguments minus `mode`.

Kite receives (C2, C4 · High):
- `type=two-leg`
- `condition={"exchange":"NSE","tradingsymbol":"RELIANCE","trigger_values":[1352.0,1421.4],"last_price":1384.6}`
- `orders=[{SELL 29 LIMIT CNC price 1348.0},{SELL 29 LIMIT CNC price 1419.0}]`

**Tell the user every time:**
1. Without DDPI or POA, they must authorise the sell through CDSL TPIN **each trading day after
   07:00**, or a triggered leg is rejected (Z12).
2. On the buy day the shares are not yet in holdings, so a stop that triggers that day may be rejected
   (C6 · Medium). trader-alerts watches the stop on day 1.
3. If they sell by hand, they must delete the GTT with
   `{"mode": "delete", "trigger_id": 123456}`, using the integer `trigger_id` returned when the GTT
   was placed (legacy: `delete_gtt_order`).

### 3.4 Proposed shape of `trader/orders.json` (replaces Alpaca's `place_stock_order` shape)

DESIGN.md §8 leaves the Indian order JSON to this research, so this is a proposal, not a contract
change.

```json
{
  "broker": "kite", "paper": true, "created_at": "2026-11-25T10:02:00+05:30",
  "symbol": "RELIANCE.NS", "style": "intraday", "flat_by": "15:10", "fingerprint": "<sha256 of legs>",
  "legs": [
    {"role": "entry",  "when": "now",                 "tool": "orders", "legacy_tool": "place_order",
     "args": {"mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": "RELIANCE",
              "transaction_type": "BUY", "quantity": 72, "product": "MIS", "order_type": "LIMIT",
              "price": 1386.00, "validity": "DAY", "tag": "tr26112501e"}},
    {"role": "stop",   "when": "after_entry_fill",    "qty_from": "entry.filled_quantity",
     "tool": "orders", "legacy_tool": "place_order",
     "args": {"mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": "RELIANCE",
              "transaction_type": "SELL", "quantity": 72, "product": "MIS", "order_type": "SL",
              "trigger_price": 1377.00, "price": 1373.50, "validity": "DAY", "tag": "tr26112501s"}},
    {"role": "target", "when": "ltp >= 1399.80",      "tool": "orders", "legacy_tool": "modify_order",
     "args": {"mode": "modify", "variety": "regular", "order_id": "{stop.order_id}",
              "order_type": "LIMIT", "price": 1399.80}},
    {"role": "flatten","when": "at 15:10 IST",        "tool": "orders", "legacy_tool": "modify_order",
     "args": {"mode": "modify", "variety": "regular", "order_id": "{stop.order_id}",
              "order_type": "LIMIT", "price": "{ltp_x_0.995_rounded_down}"}}
  ],
  "why": "opening-range breakout on RELIANCE.NS: 72 shares, bound by capital (₹99,792); worst-case loss ₹900 at the stop limit",
  "plan": {"entry": 1386.00, "stop": 1377.00, "stop_limit": 1373.50, "target": 1399.80,
           "risk_per_share_worst": 12.50, "max_loss": 900.00, "product": "MIS", "setup": "orb_breakout"}
}
```

For swing, `"style": "swing"`, `"flat_by": null`, and `legs` holds `entry` plus a `gtt_oco` leg
(`"tool": "gtt"`, `"legacy_tool": "place_gtt_order"`, `"when": "after_entry_fill"`). `why` and `plan`
are never sent to the broker. trader-risk fingerprints `legs`.

---

## 4. Other Indian brokers with official MCP servers or Claude connectors (as of 2026-11-24)

| broker | official MCP / connector | places orders? | src · conf |
| --- | --- | --- | --- |
| **Zerodha** | Kite MCP, `https://mcp.kite.trade/mcp`, github.com/zerodha/kite-mcp-server | GTT yes; regular orders approval-gated in code, but Zerodha support says read-only (§1.5) | K1-K21 · High / Medium |
| **Dhan** | Dhan MCP, `https://mcp.dhan.co/mcp` (OAuth). Docs: docs.dhanhq.co/mcp. Claude: Settings > Connectors > Add custom connector; Claude Code: `claude mcp add --transport http dhan https://mcp.dhan.co/mcp`. Also a skill pack, `skills add dhan-oss/dhanhq-skills --skill dhanhq` | **Yes.** `trading_agent_tool` places, modifies and cancels **live** orders, including Super Orders (entry + target + stop + trailing). Other tools: `orderbook_agent_tool`, `tradebook_agent_tool`, plus alerts, margin, market-data and search tools | B4 · High |
| **FYERS** | FYERS MCP, `https://mcp.fyers.in/mcp` (OAuth; "MCP over SSE", 38 tools). Mac and Windows installer for Claude Desktop | **Yes.** `create_order`, `modify_order`, `cancel_order`, `create_multi_order`, `modify_multi_order`, `create_gtt_order`, `modify_gtt_order`, `cancel_gtt_order`, `convert_position`, `exit_positions`; also `logout_user` | B3 · High |
| **Upstox** | Upstox MCP, `https://mcp.upstox.com/mcp`. Claude plugin marketplace `upstox/upstox-plugin-marketplace` (`/plugin install upstox-mcp@upstox-plugins-official`). Source: github.com/upstox/mcp-server-upstox-api | **No.** "read-only… You cannot place orders". A separate Claude Code skill, `upstox-skill`, trades through the Python SDK, outside MCP. Daily re-authorisation | B1, B2 · High |
| **Kotak Neo** | Kotak Neo MCP, `https://neo.kotaksecurities.com/mcp-server/mcp` through `npx mcp-remote` | **No.** "order placement and modification are not available through MCP" | B5 · High |
| **Groww** | a live endpoint, `https://mcp.groww.in/mcp/`, answers 401 with a Groww OAuth challenge (authorisation server `api.groww.in`) | **unknown.** No Groww documentation found. Community "groww-mcp" repos are not official | B6 · Low |
| **5paisa** | github.com/5paisa/5Paisa_MCP: local, Node + Python, last push 2025-07-03 | yes (`Place_Order`, modify, cancel), but it **takes the TOTP as a tool argument**. Not recommended | B7 · Medium |
| **Angel One** | none found (GitHub org `angel-one` has SmartAPI SDKs only; no `mcp.*` host) | — | B8 · Low (absence) |
| **ICICI Direct** | none found (Breeze API docs contain no "MCP"; only community wrappers) | — | B8 · Low (absence) |

**Claude's connector directory:**
- None of these brokers is listed. Claude's marketplace sitemap (1,209 connector pages, fetched
  2026-11-24) includes `interactive-brokers`, `webull`, `questrade` and `schwab-advisor-services`, but
  no Zerodha, Kite, Upstox, Dhan, Groww, FYERS, Angel One, ICICI Direct, Kotak or 5paisa. Note:
  `kiteworks-mcp-server` is a different company, and `paytm-for-business` is payments, not Paytm Money
  (A5 · Medium-High; a sitemap can lag the live directory).
- Every Indian broker above is added as a **custom connector** (or, for Upstox, a GitHub plugin
  marketplace).

---

## 5. Paper trading for Indian equities

| option | what it is | through Claude? | src · conf |
| --- | --- | --- | --- |
| Zerodha | **no** demo or paper accounts; `kite-demo.zerodha.com` only shows dummy data | no | Z14 · High |
| Kite Connect | **no** API sandbox | no | Z15 · High |
| Dhan | REST sandbox `https://sandbox.dhan.co/v2` (place, modify, cancel, order book, holdings, positions, funds…) with a separate sandbox token | not through Dhan MCP | B9 · High |
| Upstox | sandbox app for place, modify and cancel order APIs; 30-day token | not through Upstox MCP | B10 · High |

**Recommendation: paper is the default, and it is a local journal** (Medium; this is a design choice):

- While `trader/config.json` has `"paper": true` (the default), **trader-broker never calls a
  broker tool that can change anything.** It shows the same tickets and the same JSON, records the
  user's "yes", and then **simulates the fill** in `trader/state/paper.json`. Kite's read-only tools
  are optional.
- Fill model, conservative and in line with `simulate.py`:
  - A buy LIMIT fills only if a later quote or 5-minute bar trades at or below its price; a buy SL
    only after the trigger trades.
  - A sell SL fills at its limit, or at the bar's low if price gapped through it.
  - A bar that touches both stop and target counts as the **stop**.
  - Charges come from `costs.charges`.
  - Anything open at `flat_by` exits at that bar's close.
  - Quotes come from `nsetrader.data` and are delayed; say so.
- Paper fills update `trader/portfolio.json` and the daily-loss log exactly as live fills do, so
  trader-risk behaves the same.
- Going live is the user's own edit (`"paper": false`, `"broker": "kite"`). The skill never flips it.

---

## 6. Recommended safety settings

### 6.1 Claude Desktop and claude.ai (Customize > Connectors > kite > tool permissions)

Anthropic documents three settings per tool: **Always allow**, **Needs approval** and **Blocked**
(A2 · High at the org level). The same per-tool control for individual accounts is what the existing
trader-broker skill describes (Medium). Also:
- Claude's approval card offers "Allow always" — click **Allow once** (A1 · High).
- **Research mode "can invoke tools from your connectors automatically without further approval"**.
  Never run Research with the Kite connector on (A1 · High).

| tool (grouped / legacy) | paper (default) | live |
| --- | --- | --- |
| `orders` / `place_order`, `modify_order`, `cancel_order` | **Blocked** | **Needs approval** (never Always allow). This also prompts for order-book reads, by design |
| `gtt` / `place_gtt_order`, `modify_gtt_order`, `delete_gtt_order` | **Blocked** | **Needs approval**. Kite itself does not ask for approval here |
| `alerts` | **Blocked** | **Blocked** (ATO alerts place baskets with no Kite approval) |
| `portfolio`, `market`, `mutual_funds`, `help`, `open_kite_view`, `kite_explorer` / `get_*`, `search_instruments` | Always allow | Always allow |
| `session` / `login` | Always allow | Always allow |
| legacy `get_orders`, `get_order_history`, `get_order_trades`, `get_trades`, `get_gtts` | Always allow | Always allow |

In Kite's own browser approval page, **leave "Let this client place, modify, and cancel orders without
asking" unticked**. If `orders` `mode=permissions` returns `future_orders_allowed: true`, show the
revoke link ("Ask me before every order") and stop until the user revokes it (K12 · High).

### 6.2 Claude Code (`.claude/settings.json`, server added as `kite`)

Facts from the Claude Code docs (A3 · High):
- The rule form is `mcp__<server>__<tool>`. Precedence is deny > ask > allow, and a matching `ask`
  rule prompts even when a narrower `allow` rule also matches.
- Rules with an `_` in the tool name are exempt from the "matches no tool" startup warning, so the
  grouped and legacy names can both be listed.
- `bypassPermissions` mode skips prompts, so turn it off.
- In a `-p` or background run, an `ask` rule with nobody to answer is **denied**, which is safe.

**Paper (default):** reads allowed, every write denied.

```json
{
  "permissions": {
    "disableBypassPermissionsMode": "disable",
    "deny": [
      "mcp__kite__orders", "mcp__kite__gtt", "mcp__kite__alerts",
      "mcp__kite__place_order", "mcp__kite__modify_order", "mcp__kite__cancel_order",
      "mcp__kite__place_gtt_order", "mcp__kite__modify_gtt_order", "mcp__kite__delete_gtt_order"
    ],
    "allow": [
      "mcp__kite__portfolio", "mcp__kite__market", "mcp__kite__help",
      "mcp__kite__get_holdings", "mcp__kite__get_positions", "mcp__kite__get_margins",
      "mcp__kite__get_ltp", "mcp__kite__get_quotes", "mcp__kite__get_ohlc"
    ]
  }
}
```

**Live:** order and GTT tools ask every time; alerts stay denied.

```json
{
  "permissions": {
    "disableBypassPermissionsMode": "disable",
    "ask": [
      "mcp__kite__orders", "mcp__kite__gtt",
      "mcp__kite__place_order", "mcp__kite__modify_order", "mcp__kite__cancel_order",
      "mcp__kite__place_gtt_order", "mcp__kite__modify_gtt_order", "mcp__kite__delete_gtt_order"
    ],
    "deny": ["mcp__kite__alerts"],
    "allow": ["mcp__kite__portfolio", "mcp__kite__market", "mcp__kite__help"]
  }
}
```

Rules:
- Never put `mcp__kite__orders`, `mcp__kite__gtt` or `mcp__kite__*` in `allow`.
- For a connector added through claude.ai instead of `claude mcp add`, replace `mcp__kite__` with
  `mcp__claude_ai_<name>__` (§1.2).

**Read-only order book without writes.** The command line can deny single modes; settings.json skips
any `mcp__` rule with parentheses (A3 · High):

```bash
claude --disallowedTools "mcp__kite__orders(mode:place)" "mcp__kite__orders(mode:modify)" \
  "mcp__kite__orders(mode:cancel)" "mcp__kite__gtt(mode:place)" "mcp__kite__gtt(mode:modify)" \
  "mcp__kite__gtt(mode:delete)" "mcp__kite__alerts"
```

**Gates for a live Kite order:**
1. trader-risk PASS for this exact fingerprint.
2. The user's typed "yes" for this one order.
3. Claude's **Allow once**.
4. Kite's own form or browser approval. This gate applies to `orders` only; for `gtt` there is no
   Kite gate, so step 3 is the last check.

---

## 7. Contract notes and open issues

1. **CAS versus the contract's flat-by 15:15 (proposed change; DESIGN.md not edited).**
   - What the contract says: DESIGN.md §3 and CLAUDE.md say "every day trade is flat by 15:15
     (configurable earlier, never later)".
   - What Zerodha does: for F&O (CAS) stocks, continuous trading stops at 15:15, open SL orders are
     dropped, and Zerodha squares MIS at 15:12 (Z1, Z2 · High).
   - The rule already allows an earlier time, so trader-broker can use
     `broker_flat_by = min(config.flat_by, 15:10)` for F&O stocks without a contract change.
   - Two things still need the DESIGN.md owner:
     - (a) the **default** flat-by for F&O stocks, or for all stocks, should be **15:10**;
     - (b) `simulate.py` and `data.py` should treat bars after 15:15 for CAS stocks as auction, not
       continuous trading. The DESIGN.md §2 note about a "15:30 stamp" on Moneycontrol bars may be
       related.
   - An F&O-membership flag per symbol is needed. NSE's `fo_mktlots.csv` now redirects to a circular
     PDF, so the source still has to be found.
2. **Whether hosted Kite MCP can place orders** (§1.5) cannot be settled without a login. The first
   live session must check `tools/list` and handle "placement unavailable".
3. **Modifying an SL order into a LIMIT order** is shown in Kite's API docs (C1) but was not run
   through MCP. The cancel-then-place fallback is documented in §3.2.
4. **Claude Desktop per-tool permissions for individual accounts** are documented by Anthropic only for
   org admins (A2). Check the screen names during setup.
5. **Groww MCP** exists but is undocumented. Angel One and ICICI Direct have no official MCP that I
   could find (search engines are blocked from this network; checked through the brokers' own sites
   and GitHub).

---

## 8. What trader-broker and trader-budget should do

**trader-budget**

1. Write `trader/orders.json` in the Kite shape of §3.4: `legs` with grouped and legacy tool names,
   integer quantities, tick-rounded prices, a bare `tradingsymbol`, `exchange: "NSE"`, the `tr…` tags,
   and `product` `MIS` for intraday or `CNC` for swing.
2. Choose the order type from `Pick.entry.type`:
   - `market` → a marketable `LIMIT`, last price + at most 0.2%, rounded up;
   - `stop` → a buy `SL` (trigger = entry, limit = entry + a small buffer);
   - `limit` → `LIMIT`.
   - Never `MARKET` or `SL-M`, unless the grouped `orders` tool is in use and `market_protection: -1`
     is set.
3. Size on the **worst-case prices** (entry limit and stop limit) with the existing
   `costs.size_position`, and name the binding limit.
4. Intraday: emit `entry` → `stop` (after the fill, quantity = filled quantity) → `target` (modify the
   stop into a LIMIT) → `flatten` (modify the stop into a marketable LIMIT at `broker_flat_by`, which
   is 15:10 for F&O/CAS stocks).
5. Swing: emit `entry` → `gtt_oco` (two-leg SELL CNC, LIMIT legs, both triggers at least 0.25% from
   the last price).
6. Refuse the trade:
   - MIS outside 09:30 to 14:30, or after the broker cut-off;
   - a GTT on MIS;
   - `MTF`, `NRML`, `co`, `iceberg`, `auction` or `autoslice`;
   - quantity 0.
7. Keep `"paper": true` and `"broker": "paper"` as defaults. Nothing is placed.

**trader-broker**

1. **Paper (default):** never call `orders`, `gtt`, `alerts` or any legacy write tool. Run the same
   ticket, take the user's yes, then fill it in the local paper journal (§5).
2. **Setup text:** replace the Alpaca and IBKR sections with Kite (§1.2), and the permission tables in
   §6 (paper: deny or Blocked; live: ask or Needs approval; alerts always Blocked; bypass mode off; no
   Research mode with Kite on). Mention Dhan and FYERS as the documented alternatives that can place
   orders.
3. **Live start-up:**
   - Detect the tool set (grouped `orders`, legacy `place_order`, or neither).
   - Call `orders` `mode=permissions`; if `future_orders_allowed` is true, stop and show the revoke
     link.
   - Tell the user: "Kite will also ask you to approve each order; that approval cannot be given in
     chat."
4. **For each leg:**
   - Show one ticket, record the yes word for word, and call the tool with exactly the leg's `args`.
   - On `approval_required`: show `approval_url`, record `approval_id`, **do not call again**, and
     check `approval_status` once the user says they reviewed it.
   - Record `order_id`, `approval_id` and the tag in `trader/state/broker.json`.
5. **After the entry fills:**
   - confirm with `orders` `history`;
   - place the stop at once;
   - keep **one live exit order per position**;
   - handle the target and the flatten by **modifying** that order;
   - after any exit, list open orders and GTTs for the symbol and remove leftovers.
   - For swing, place the GTT OCO and remind the user about TPIN and day-1 holdings.
6. **Never:**
   - retry after a timeout or an unclear result: reconcile with `orders` `list` and `history`;
   - place from a scheduled or background task;
   - use `alerts`;
   - tick or suggest "allow future orders";
   - ask for passwords, TOTP or API keys;
   - rely on Zerodha's 15:12 or 15:25 auto square-off;
   - promise a fill price.

---

## Sources

All fetched on 2026-11-24. Commit-pinned code links point at the exact files read.

| ID | source |
| --- | --- |
| K1 | https://github.com/zerodha/kite-mcp-server (repo metadata: MIT, homepage https://mcp.kite.trade, pushed 2026-11-23) |
| K2 | master README @5e044dc: https://github.com/zerodha/kite-mcp-server/blob/5e044dc11c0846794af1a3f1e74bf50701cf44e3/README.md |
| K3 | master `mcp/post_tools.go`: https://github.com/zerodha/kite-mcp-server/blob/5e044dc11c0846794af1a3f1e74bf50701cf44e3/mcp/post_tools.go |
| K4 | master `mcp/mcp.go`, `get_tools.go`, `market_tools.go`, `setup_tools.go`: https://github.com/zerodha/kite-mcp-server/tree/5e044dc11c0846794af1a3f1e74bf50701cf44e3/mcp |
| K5 | develop README @93a173b: https://github.com/zerodha/kite-mcp-server/blob/93a173bfac70e1a5a7a461a79b7a5169d385d52a/README.md |
| K6 | develop `mcp/orders_tool.go`, `mcp/validation.go`: https://github.com/zerodha/kite-mcp-server/blob/93a173bfac70e1a5a7a461a79b7a5169d385d52a/mcp/orders_tool.go |
| K7 | develop `mcp/gtt_tool.go`: https://github.com/zerodha/kite-mcp-server/blob/93a173bfac70e1a5a7a461a79b7a5169d385d52a/mcp/gtt_tool.go |
| K8 | develop `mcp/mcp.go`, `mcp/apps.go`, `mcp/view_launcher.go` (tool list, annotations, app-only tools): https://github.com/zerodha/kite-mcp-server/tree/93a173bfac70e1a5a7a461a79b7a5169d385d52a/mcp |
| K9 | develop `mcp/approval.go`, `mcp/approval_browser.go`, `app/app.go`: https://github.com/zerodha/kite-mcp-server/blob/93a173bfac70e1a5a7a461a79b7a5169d385d52a/mcp/approval.go |
| K10 | develop client docs: https://github.com/zerodha/kite-mcp-server/blob/93a173bfac70e1a5a7a461a79b7a5169d385d52a/docs/02-clients/03-claude-desktop.md and `04-claude-code.md`; hosted copies at https://mcp.kite.trade/clients/claude-desktop/ and https://mcp.kite.trade/clients/claude-code/ |
| K11 | hosted tools reference: https://mcp.kite.trade/reference/tools/ |
| K12 | hosted order approvals: https://mcp.kite.trade/reference/order-approvals/ |
| K13 | hosted FAQ: https://mcp.kite.trade/reference/faq/ |
| K14 | hosted quick start: https://mcp.kite.trade/guide/getting-started/ |
| K15 | live probes: `POST https://mcp.kite.trade/mcp` → 401 Bearer; https://mcp.kite.trade/.well-known/oauth-authorization-server ; https://mcp.kite.trade/.well-known/oauth-protected-resource ; `/sse` → 404; `/order-approvals/<64 hex>` → "Approval unavailable" page |
| K16 | releases: https://github.com/zerodha/kite-mcp-server/releases (v0.4.0-dev37, 2026-11-19, pre-release from develop); compare https://github.com/zerodha/kite-mcp-server/compare/master...develop |
| K17 | issue #25 (maintainer reply, 2025-06-11): https://github.com/zerodha/kite-mcp-server/issues/25 |
| K18 | issues #94, #98, #100, #69: https://github.com/zerodha/kite-mcp-server/issues/94 , https://github.com/zerodha/kite-mcp-server/issues/98 , https://github.com/zerodha/kite-mcp-server/issues/100 , https://github.com/zerodha/kite-mcp-server/issues/69 |
| K19 | PR #108 (modify GTT drops `product` on master): https://github.com/zerodha/kite-mcp-server/pull/108 |
| K20 | Zerodha support, "How to connect your Zerodha account to AI assistants with Kite MCP?" (published 2025-07-17, modified 2026-11-04): https://support.zerodha.com/category/trading-and-markets/general-kite/others-kite/articles/connect-zerodha-ai-assistant |
| K21 | Zerodha product page: https://zerodha.com/products/mcp/ |
| C1 | Kite Connect v3, Orders (varieties, constants, market protection, modify example, statuses, tags): https://kite.trade/docs/connect/v3/orders/ |
| C2 | Kite Connect v3, GTT: https://kite.trade/docs/connect/v3/gtt/ |
| C3 | Kite Connect v3, Exceptions and rate limits: https://kite.trade/docs/connect/v3/exceptions/ |
| C4 | gokiteconnect v4.4.2 `gtt.go` (LIMIT legs, `[lower, upper]` order): https://github.com/zerodha/gokiteconnect/blob/v4.4.2/gtt.go |
| C5 | pykiteconnect commits (BO removed 2023-01-05; `market_protection` 2026-03-27; `algo_id` 2026-07-23): https://github.com/zerodha/pykiteconnect/commits/master |
| C6 | Kite forum, "SELL OCO GTT rejected … MARKET stop-loss" (Zerodha reply 2026-11-19): https://kite.trade/forum/discussion/16403/kite-connect-api-sell-oco-gtt-rejected-with-invalid-trigger-data-when-using-market-stop-loss |
| Z1 | auto square-off timings (modified 2026-08-20): https://support.zerodha.com/category/trading-and-markets/trading-faqs/market-sessions/articles/intraday-auto-square-off-timings |
| Z2 | Closing Auction Session (modified 2026-11-20): https://support.zerodha.com/category/trading-and-markets/trading-faqs/general/articles/closing-auction-session |
| Z3 | SL-M blocked on BSE: https://support.zerodha.com/category/trading-and-markets/alerts-and-nudges/kite-error-messages/articles/slm-discontinued-by-bse |
| Z4 | using SL like SL-M (NSE stopped SL-M for options on 2021-09-27): https://support.zerodha.com/category/trading-and-markets/charts-and-orders/order/articles/how-to-use-sl-l-order-like-a-sl-m-order |
| Z5 | stop-loss orders: https://support.zerodha.com/category/trading-and-markets/charts-and-orders/order/articles/what-are-stop-loss-orders-and-how-to-use-them |
| Z-err | trigger versus price errors: https://support.zerodha.com/category/trading-and-markets/alerts-and-nudges/kite-error-messages/articles/im-trying-to-place-a-stop-loss-order-but-im-getting-the-error-limit-price-is-worse-than-the-trigger |
| Z6 | cover orders (modified 2026-11-20): https://support.zerodha.com/category/trading-and-markets/charts-and-orders/order/articles/what-are-cover-orders-and-how-to-use-them |
| Z7 | call and trade / auto square-off charges: https://support.zerodha.com/category/account-opening/resident-individual/ri-charges/articles/auto-square-off |
| Z8 | target and stop-loss together: https://support.zerodha.com/category/trading-and-markets/charts-and-orders/order/articles/target-and-stop-loss-simultaneously-futures |
| Z-short | short selling in equity is MIS only: https://support.zerodha.com/category/trading-and-markets/trading-faqs/general/articles/short-sell-shares-in-eq-and-f-o-segments |
| Z9 | GTT feature (products, OCO, trigger hours, TPIN, 500 limit): https://support.zerodha.com/category/trading-and-markets/charts-and-orders/gtt/articles/what-is-the-good-till-triggered-gtt-feature |
| Z10 | GTT validity: https://support.zerodha.com/category/trading-and-markets/charts-and-orders/gtt/articles/what-is-the-validity-of-a-gtt-order |
| Z11 | GTT disabled, cancelled, expired: https://support.zerodha.com/category/trading-and-markets/charts-and-orders/gtt/articles/gtts-disabled-cancelled-expired |
| Z12 | sell GTT rejected (TPIN, holdings): https://support.zerodha.com/category/trading-and-markets/charts-and-orders/gtt/articles/why-was-my-sell-gtt-order-rejected |
| Z13 | triggered GTT pending becomes a CNC LIMIT DAY order: https://support.zerodha.com/category/trading-and-markets/charts-and-orders/gtt/articles/why-can-t-i-see-my-gtt-order-after-it-was-triggered-but-not-executed-till-the-eod |
| Z-gtt-sl | cancel GTT stop-loss when exiting directly: https://support.zerodha.com/category/trading-and-markets/charts-and-orders/gtt/articles/gtt-stoploss-is-invalid |
| Z14 | no demo or paper accounts: https://support.zerodha.com/category/trading-and-markets/trading-faqs/general/articles/does-zerodha-offer-demo-accounts-for-paper-trading |
| Z15 | no API sandbox: https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/api-sandbox |
| Z16 | static IP from 2026-04-01: https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip |
| Z17 | Kite API plans (Personal free; Connect ₹500/month): https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/what-are-the-charges-for-kite-apis |
| Z18 | algo trading rules (static IP, 10 orders per second): https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/what-is-algo-trading |
| Z19 | AMO timings: https://support.zerodha.com/category/trading-and-markets/charts-and-orders/order/articles/auto-amo |
| Z20 | CNC, MIS, NRML: https://support.zerodha.com/category/trading-and-markets/charts-and-orders/order/articles/what-does-cnc-mis-and-nrml-mean |
| Z21 | when MIS is not auto squared off: https://support.zerodha.com/category/trading-and-markets/charts-and-orders/order/articles/auto-square-off-policy |
| B1 | Upstox MCP docs: https://upstox.com/developer/api-documentation/mcp-integration/ |
| B2 | https://github.com/upstox/mcp-server-upstox-api (tools: `get-*` only) |
| B3 | FYERS MCP: https://fyers.in/mcp , https://fyers.in/api-docs/ai/mcp/safety-and-controls/ , https://fyers.in/api-docs/ai/mcp/installation/ |
| B4 | Dhan MCP: https://docs.dhanhq.co/mcp/ , https://docs.dhanhq.co/markdown/mcp/getting-started/installation.md , https://docs.dhanhq.co/markdown/mcp/tools/orders.md , https://docs.dhanhq.co/llms.txt |
| B5 | Kotak Neo MCP: https://www.kotakneo.com/platform/kotak-neo-mcp/ |
| B6 | Groww endpoint probe: `POST https://mcp.groww.in/mcp/` → 401; https://mcp.groww.in/.well-known/oauth-protected-resource ; https://api.groww.in/.well-known/oauth-authorization-server |
| B7 | https://github.com/5paisa/5Paisa_MCP (`src/tools/place-order.ts`) |
| B8 | absence checks: https://github.com/angel-one , https://smartapi.angelone.in/ , https://api.icicidirect.com/breezeapi/documents/index.html |
| B9 | Dhan sandbox: https://docs.dhanhq.co/api/v2/sandbox |
| B10 | Upstox sandbox: https://upstox.com/developer/api-documentation/sandbox/ |
| A1 | Anthropic, custom connectors via remote MCP: https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp |
| A2 | Anthropic, use connectors (Always allow / Needs approval / Blocked): https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities |
| A3 | Claude Code permissions (MCP rules, parameter rules, precedence, modes): https://code.claude.com/docs/en/permissions |
| A4 | Claude Code MCP (`claude mcp add`, scopes, claude.ai connectors, elicitation): https://code.claude.com/docs/en/mcp |
| A5 | Claude marketplace sitemap and the IBKR listing: https://claude.com/sitemap.xml , https://claude.com/marketplace/connectors/interactive-brokers |
| D1 | RELIANCE daily bars (example prices only): https://priceapi.moneycontrol.com/techCharts/indianMarket/stock/history?symbol=RELIANCE&resolution=1D |
