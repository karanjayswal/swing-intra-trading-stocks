/* Smart Money Concepts overlay for TradingView Lightweight Charts v4.2.3 (series primitives). Plain ES2020, no build.
   Contract: docs/research/smc-spec.md section 9 and Appendix A; DESIGN.md 10.5 and 10.7.

   One primitive draws every SMC object of one chart; it is attached to the candlestick series:
     const o = new NSESmc.Overlay(drawables, NSESmc.colours(tok), { times, labels: true });
     candles.attachPrimitive(o);  candles.setMarkers(NSESmc.markers(drawables, colours, layers));
   `drawables` is the JSON of spec 9.2 ({zones, lines, liquidity, markers, pivots, range}, times in the chart's
   format: daily "YYYY-MM-DD", intraday epoch + 19800). A flat list of items with a "type" is accepted too.
   Zones and the equilibrium sit behind the candles (zOrder "bottom"); structure lines, pools and labels on top.
   Colours are the theme's up / down / neutral ink, never the entry blue. Nothing here touches the DOM. */
(function () {
  "use strict";

  const LAYERS = ["zones", "structure", "liquidity", "range"];

  function cmpTime(a, b) {
    if (typeof a === "number" && typeof b === "number") return a - b;
    const x = String(a), y = String(b);
    return x < y ? -1 : x > y ? 1 : 0;
  }

  // spec 9.2 dict, or a flat list of {type: zone|line|liquidity|marker|pivot|range, ...}
  function normalize(d) {
    const out = { zones: [], lines: [], liquidity: [], markers: [], pivots: [], range: null };
    if (!d) return out;
    if (Array.isArray(d)) {
      d.forEach((x) => {
        if (!x || typeof x !== "object") return;
        const t = String(x.type || x.t || "").toLowerCase();
        if (t === "zone" || t === "box" || (!t && x.top != null && x.bottom != null)) out.zones.push(x);
        else if (t === "line" || t === "bos" || t === "choch" || (!t && (x.kind === "BOS" || x.kind === "CHoCH"))) out.lines.push(x);
        else if (t === "liquidity" || t === "pool" || (!t && x.side && x.label)) out.liquidity.push(x);
        else if (t === "marker" || t === "sweep" || (!t && x.time != null && x.text)) out.markers.push(x);
        else if (t === "pivot" || (!t && x.price != null && x.label)) out.pivots.push(x);
        else if (t === "range" || (!t && x.equilibrium != null)) out.range = x;
      });
      return out;
    }
    ["zones", "lines", "liquidity", "markers", "pivots"].forEach((k) => { if (Array.isArray(d[k])) out[k] = d[k].slice(); });
    if (d.range && typeof d.range === "object") out.range = d.range;
    return out;
  }

  function rgba(colour, alpha) {
    const c = String(colour || "").trim();
    let m = /^#([0-9a-f]{3})$/i.exec(c);
    let hex = m ? m[1].split("").map((x) => x + x).join("") : null;
    m = /^#([0-9a-f]{6})$/i.exec(c);
    if (m) hex = m[1];
    if (hex) {
      const n = parseInt(hex, 16);
      return "rgba(" + ((n >> 16) & 255) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + alpha + ")";
    }
    m = /^rgba?\(([^)]+)\)$/i.exec(c);
    if (m) {
      const p = m[1].split(",").map((x) => x.trim());
      return "rgba(" + p[0] + "," + p[1] + "," + p[2] + "," + alpha + ")";
    }
    return c || "rgba(128,128,128," + alpha + ")";
  }

  // colours from the CSS tokens (DESIGN 7): up / down for direction, the muted ink for pools, sweeps and the range
  function colours(tok) {
    const up = tok("--up"), down = tok("--down"), neutral = tok("--ink-3");
    return {
      up, down, neutral, text: tok("--ink-2"), plate: rgba(tok("--surface"), 0.82),
      upWash: rgba(up, 0.13), downWash: rgba(down, 0.13), upWash2: rgba(up, 0.07), downWash2: rgba(down, 0.07),
      neutralWash: rgba(neutral, 0.07),
    };
  }

  class Overlay {
    constructor(data, c, opts) {
      const o = opts || {};
      this._data = normalize(data);
      this._c = c;
      this._layers = { zones: true, structure: true, liquidity: true, range: true };
      if (o.layers) Object.assign(this._layers, o.layers);
      this._labels = o.labels !== false;
      this._endInset = o.endInset || 0;      // px kept clear at the right edge for the chart's own price-line titles
      this._times = (o.times || []).slice();
      this._chart = null; this._series = null; this._req = null;
      this._views = [new PaneView(this, "bottom"), new PaneView(this, "top")];
    }
    attached(p) { this._chart = p.chart; this._series = p.series; this._req = p.requestUpdate; }
    detached() { this._chart = null; this._series = null; this._req = null; }
    setData(d, times) { this._data = normalize(d); if (times) this._times = times.slice(); this._update(); }
    setLayers(l) { Object.assign(this._layers, l || {}); this._update(); }
    setLabels(on) { this._labels = !!on; this._update(); }
    _update() { if (this._req) this._req(); }
    updateAllViews() { this._views.forEach((v) => v.update()); }
    paneViews() { return this._views; }
    // x of a bar time. A time before the first loaded bar is clipped to it, one after the last goes to the right
    // edge, one between bars (a holiday, a gap) snaps to the next bar; null when there is no chart yet.
    x(time) {
      if (time == null || !this._chart) return null;
      const ts = this._chart.timeScale();
      const v = ts.timeToCoordinate(time);
      if (v != null) return v;
      const t = this._times;
      if (!t.length) return null;
      if (cmpTime(time, t[0]) < 0) return ts.timeToCoordinate(t[0]);
      if (cmpTime(time, t[t.length - 1]) > 0) return ts.width();
      let lo = 0, hi = t.length - 1;
      while (lo < hi) { const mid = (lo + hi) >> 1; if (cmpTime(t[mid], time) < 0) lo = mid + 1; else hi = mid; }
      return ts.timeToCoordinate(t[lo]);
    }
  }

  class PaneView {
    constructor(src, layer) { this._src = src; this._layer = layer; this._items = []; }
    zOrder() { return this._layer; }
    update() {
      const s = this._src, d = s._data, L = s._layers, c = s._c, out = [];
      if (!s._series || !s._chart) { this._items = out; return; }
      const y = (p) => (p == null ? null : s._series.priceToCoordinate(p));
      const right = s._chart.timeScale().width();
      const xr = (t) => (t == null ? right : (s.x(t) == null ? right : s.x(t)));
      const labels = s._labels;
      if (this._layer === "bottom") {
        if (L.zones) {
          d.zones.forEach((z) => {
            const x1 = s.x(z.from), x2 = xr(z.to), y1 = y(z.top), y2 = y(z.bottom);
            if (x1 == null || y1 == null || y2 == null || x2 < x1) return;
            const fvg = z.kind === "fvg" || z.kind === "ifvg";
            const col = z.colour === "down" ? "down" : "up";
            const live = z.status === "fresh" || z.status === "open";
            out.push({ t: "box", x1, x2, y1, y2, fill: c[col + (fvg ? "Wash2" : "Wash")], edge: fvg ? null : c[col], dash: !live });
            if (!fvg && Math.abs(y2 - y1) > 8 && z.mid != null) {
              const ym = y(z.mid);
              if (ym != null) out.push({ t: "line", x1, x2, y: ym, edge: c[col], dash: [1, 3], w: 1, alpha: 0.7 });
            }
          });
        }
        if (L.range && d.range) {
          const r = d.range, x1 = s.x(r.from) == null ? 0 : s.x(r.from), ye = y(r.equilibrium);
          if (ye != null) out.push({ t: "line", x1, x2: right, y: ye, edge: c.neutral, dash: [6, 4], w: 1, label: labels ? "EQ" : null, at: "end" });
          if (r.dir > 0 && Array.isArray(r.ote) && r.ote.length === 2) {
            const yo1 = y(r.ote[0]), yo2 = y(r.ote[1]);
            if (yo1 != null && yo2 != null) out.push({ t: "box", x1: Math.max(x1, right * 0.8), x2: right, y1: yo1, y2: yo2, fill: c.neutralWash, edge: null });
          }
        }
      } else {
        if (L.structure) {
          d.lines.forEach((l) => {
            const x1 = s.x(l.from), x2 = s.x(l.to), yy = y(l.level);
            if (x1 == null || x2 == null || yy == null) return;
            const swing = l.scope !== "internal";
            out.push({ t: "line", x1, x2, y: yy, edge: c[l.dir > 0 ? "up" : "down"], dash: swing ? null : [4, 3], w: swing ? 2 : 1,
              label: labels ? l.kind : null, at: "mid", above: l.dir > 0, minLabel: swing ? 22 : 56 });
          });
          if (labels) {
            (d.pivots || []).forEach((p) => {
              const xx = s.x(p.time), yy = y(p.price);
              if (xx == null || yy == null || !p.label) return;
              out.push({ t: "text", x: xx, y: yy + (p.kind === "low" ? 12 : -6), text: p.label, colour: c.neutral });
            });
          }
        }
        if (L.liquidity) {
          d.liquidity.forEach((q) => {
            const x1 = s.x(q.from), x2 = xr(q.to), yy = y(q.level);
            if (x1 == null || yy == null || x2 < x1) return;
            const gone = q.status && q.status !== "active";
            // a swept or taken pool is history: fainter, no label; the live ones carry BSL / SSL / EQH / EQL
            out.push({ t: "line", x1, x2, y: yy, edge: c.neutral, dash: gone ? [2, 4] : [5, 4], w: 1, alpha: gone ? 0.45 : 1,
              label: labels && !gone ? q.label : null, at: "end", above: q.side !== "ssl" });
          });
        }
      }
      this._items = out;
    }
    renderer() {
      const items = this._items, c = this._src._c, inset = this._src._endInset || 0;
      return {
        draw(target) {
          target.useBitmapCoordinateSpace((scope) => {
            const ctx = scope.context, hr = scope.horizontalPixelRatio, vr = scope.verticalPixelRatio;
            const placed = [];
            const fits = (r) => !placed.some((p) => r.x1 < p.x2 && p.x1 < r.x2 && r.y1 < p.y2 && p.y1 < r.y2);
            const label = (text, x, yy, align, colour) => {
              ctx.font = "600 " + Math.round(10 * vr) + "px system-ui, -apple-system, Segoe UI, sans-serif";
              const w = ctx.measureText(text).width + 6 * hr, hgt = 13 * vr;
              let x1 = align === "right" ? x - w : align === "center" ? x - w / 2 : x;
              const r = { x1, x2: x1 + w, y1: yy - hgt, y2: yy };
              if (!fits(r)) return;
              placed.push(r);
              ctx.fillStyle = c.plate;
              ctx.fillRect(r.x1, r.y1, w, hgt);
              ctx.fillStyle = colour || c.text;
              ctx.textAlign = "left";
              ctx.textBaseline = "middle";
              ctx.fillText(text, r.x1 + 3 * hr, r.y1 + hgt / 2 + 0.5);
            };
            items.forEach((it) => {
              ctx.globalAlpha = it.alpha == null ? 1 : it.alpha;
              if (it.t === "box") {
                const x1 = Math.round(it.x1 * hr), x2 = Math.round(it.x2 * hr);
                const top = Math.round(Math.min(it.y1, it.y2) * vr), h = Math.max(1, Math.round(Math.abs(it.y2 - it.y1) * vr));
                ctx.fillStyle = it.fill;
                ctx.fillRect(x1, top, Math.max(1, x2 - x1), h);
                if (it.edge) {
                  ctx.strokeStyle = it.edge;
                  ctx.lineWidth = Math.max(1, Math.floor(hr));
                  ctx.setLineDash(it.dash ? [4 * hr, 3 * hr] : []);
                  ctx.strokeRect(x1 + 0.5, top + 0.5, Math.max(1, x2 - x1 - 1), Math.max(1, h - 1));
                }
              } else if (it.t === "line") {
                const x1 = Math.round(it.x1 * hr), x2 = Math.round(it.x2 * hr), yy = Math.round(it.y * vr) + 0.5;
                ctx.strokeStyle = it.edge;
                ctx.lineWidth = Math.max(1, Math.floor((it.w || 1) * hr));
                ctx.setLineDash(it.dash ? it.dash.map((v) => v * hr) : []);
                ctx.beginPath(); ctx.moveTo(x1, yy); ctx.lineTo(x2, yy); ctx.stroke();
                ctx.setLineDash([]);
                ctx.globalAlpha = 1;
                if (it.label && x2 - x1 > (it.minLabel || 22) * hr) {
                  const ly = it.above === false ? yy + 15 * vr : yy - 2 * vr;
                  if (it.at === "end") label(it.label, x2 - (2 + (x2 >= Math.round(scope.bitmapSize.width) - 2 ? inset : 0)) * hr, ly, "right");
                  else label(it.label, (x1 + x2) / 2, ly, "center");
                }
              } else if (it.t === "text") {
                ctx.globalAlpha = 1;
                ctx.font = "600 " + Math.round(9.5 * vr) + "px system-ui, -apple-system, Segoe UI, sans-serif";
                const w = ctx.measureText(it.text).width, x = it.x * hr - w / 2, yy = it.y * vr;
                const r = { x1: x - 2, x2: x + w + 2, y1: yy - 10 * vr, y2: yy + 1 };
                if (fits(r)) {
                  placed.push(r);
                  ctx.fillStyle = it.colour;
                  ctx.textAlign = "left";
                  ctx.textBaseline = "alphabetic";
                  ctx.fillText(it.text, x, yy);
                }
              }
            });
            ctx.globalAlpha = 1;
            ctx.setLineDash([]);
          });
        },
      };
    }
  }

  // sweeps as series markers, sorted by time as setMarkers requires (spec 9.3: neutral ink, arrows)
  function markers(data, c, layers, labels) {
    const d = normalize(data);
    if (layers && layers.liquidity === false) return [];
    return d.markers.filter((m) => m && m.time != null).slice().sort((a, b) => cmpTime(a.time, b.time)).map((m) => ({
      time: m.time,
      position: m.side === "ssl" ? "belowBar" : "aboveBar",
      shape: m.side === "ssl" ? "arrowUp" : "arrowDown",
      color: c.neutral,
      size: m.major ? 1 : 0.6,
      // text only for a sweep of an equal or swing pool (major); minor sweeps are small arrows
      text: labels === false || !m.major ? "" : (m.text || (m.side === "ssl" ? "SSL swept" : "BSL swept")),
    }));
  }

  // the same objects as rows for the chart's table view (screen readers), nearest the close first
  function rows(data) {
    const d = normalize(data);
    const out = [];
    const zoneName = (z) => (z.kind === "fvg" ? "Fair value gap" : z.kind === "ifvg" ? "Inverse FVG" : z.kind === "breaker" ? "Breaker" : "Order block") +
      (z.colour === "down" ? " (bearish)" : " (bullish)") + (z.scope ? ", " + z.scope : "");
    d.zones.forEach((z) => out.push({ group: "Zone", what: zoneName(z), lo: z.bottom, hi: z.top, from: z.created || z.from, status: z.status || "" }));
    d.lines.forEach((l) => out.push({ group: "Structure", what: l.kind + (l.dir > 0 ? " up" : " down") + (l.scope === "internal" ? " (internal)" : " (swing)"), lo: l.level, hi: null, from: l.to, status: "" }));
    d.liquidity.forEach((q) => out.push({ group: "Liquidity", what: ({ BSL: "Buy-side liquidity", SSL: "Sell-side liquidity", EQH: "Equal highs", EQL: "Equal lows" })[q.label] || q.label, lo: q.level, hi: null, from: q.from, status: q.status || "" }));
    d.markers.forEach((m) => out.push({ group: "Sweep", what: m.text || "Sweep", lo: m.level, hi: null, from: m.time, status: m.major ? "major" : "" }));
    if (d.range) out.push({ group: "Range", what: "Equilibrium of the dealing range", lo: d.range.equilibrium, hi: null, from: d.range.from, status: d.range.dir > 0 ? "bullish range" : "bearish range" });
    return out;
  }

  function counts(data) {
    const d = normalize(data);
    return { zones: d.zones.length, structure: d.lines.length, liquidity: d.liquidity.length + d.markers.length, range: d.range ? 1 : 0 };
  }

  window.NSESmc = { Overlay, markers, normalize, colours, rows, counts, rgba, LAYERS,
    EVIDENCE: "SMC levels are descriptive. On NSE history they did not improve the odds of a rise beyond chance (see docs/research/smc-spec.md)." };
})();
