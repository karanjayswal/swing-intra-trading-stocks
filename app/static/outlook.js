/* Levels by time frame and the long-term record (nsetrader.outlook), drawn the same way on the Holdings and Analyze
   tabs (docs/design/holdings.md §5 "Levels and long term", DESIGN §10.11). Descriptive only: frequencies from the
   past and the stock's record, never a recommendation; every API value is inserted as text.

     window.NSEOutlook.nearPart(levelsBlock, lines, money)   the levels table, extra sentences (lines), the reasons;
                                                      money(x, dec) formats the prices (rupees when left out)
     window.NSEOutlook.longPart(longTermBlock)        the Strong / Mixed / Weak chip, the summary, the reasons
     window.NSEOutlook.levelsTable / reasonList / longChip   the pieces */
(function () {
  "use strict";

  const A = window.NSEApp;
  if (!A) return;
  const { h, icon, inr, nf } = A;
  const ok = (x) => typeof x === "number" && isFinite(x);

  function pctCell(pct, price, sign, money) {
    return h("td", { class: "num" },
      h("span", { class: "ol-lv__v", text: ok(pct) ? (sign < 0 ? "−" : "+") + nf(1).format(Math.abs(pct)) + "%" : "—" }),
      h("span", { class: "ol-lv__p", text: (money || inr)(price, 0) }));
  }
  function levelsTable(o, money) {
    return h("table", { class: "ol-lv" },
      h("caption", { class: "sr-only", text: "Price levels similar past cases touched, by time frame" }),
      h("thead", null, h("tr", null, h("th", { scope: "col", text: "Within" }), h("th", { scope: "col", class: "num", text: "Half touched" }),
        h("th", { scope: "col", class: "num", text: "1 in 5 reached" }), h("th", { scope: "col", class: "num", text: "Half dipped" }))),
      h("tbody", null, ((o && o.levels) || []).map((x) => h("tr", null, h("th", { scope: "row", text: x.label }),
        pctCell(x.up_50_pct, x.up_50_price, 1, money), pctCell(x.up_20_pct, x.up_20_price, 1, money), pctCell(x.down_50_pct, x.down_50_price, -1, money)))));
  }
  function reasonList(items) {
    if (!items || !items.length) return null;
    return h("ul", { class: "ol-reasons" }, items.map((x) => {
      const tone = x.tone === "warn" ? "warn" : x.tone === "good" ? "good" : "info";
      return h("li", { class: "ol-reason ol-reason--" + tone },
        h("span", { class: "ol-reason__mark", "aria-hidden": "true", text: tone === "warn" ? "−" : tone === "good" ? "+" : "·" }),
        h("span", { class: "sr-only", text: tone === "warn" ? "Unfavourable: " : tone === "good" ? "Favourable: " : "" }),
        h("span", { text: x.text }));
    }));
  }
  function longChip(lt) {
    const label = (lt && lt.label) || "Not enough data";
    const dir = /strong/i.test(label) ? "up" : /weak/i.test(label) ? "down" : "flat";
    return h("span", { class: "ol-chip ol-chip--" + dir + (label === "Not enough data" ? " is-na" : ""),
      title: "The stock's record over years (fundamentals, long-term trend, returns against NIFTY 50), not a forecast and not a recommendation" },
    icon(dir === "up" ? "up" : dir === "down" ? "down" : "minus"), h("span", { text: label }));
  }
  function nearPart(o, lines, money) {
    if (!o || !o.available) return [h("p", { class: "ol-text muted", text: "Levels: " + ((o && o.reason) || "not available") })];
    return [levelsTable(o, money)].concat((lines || []).filter(Boolean).map((t) => h("p", { class: "ol-text", text: t })), [reasonList(o.reasons)]);
  }
  function longPart(lt) {
    if (!lt) return [];
    return [longChip(lt), lt.summary ? h("p", { class: "ol-summary", text: lt.summary }) : null, reasonList(lt.reasons)];
  }

  window.NSEOutlook = { nearPart, longPart, levelsTable, reasonList, longChip };
})();
