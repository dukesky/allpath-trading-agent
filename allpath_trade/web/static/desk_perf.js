/* The Desk's Performance panel: the account's equity over time next to the
   S&P 500 (SPY) and Nasdaq 100 (QQQ), as percent change since the first day
   of the range. Data: GET /api/v1/portfolio/benchmarks (the same call the
   Dashboard's "Compare with" chips use). The range and the lines switched
   on are kept in this browser's localStorage. Display only: nothing here
   can place or change an order. */
(function () {
  "use strict";
  var root = document.getElementById("perf");
  if (!root || !window.V2) return;
  var V = window.V2;
  var KEY = "allpath.desk.perf";
  var RANGES = ["1w", "1m", "ytd", "1y"];
  var SYMBOLS = ["SPY", "QQQ"];
  var NAMES = { SPY: "S&P 500", QQQ: "Nasdaq 100" };
  var DASH = ["", "6 3", "2 3"];
  var SVGNS = "http://www.w3.org/2000/svg";
  var box = document.getElementById("perf-chart");
  var summary = document.getElementById("perf-summary");
  var readout = document.getElementById("perf-readout");
  var more = document.getElementById("perf-more");
  var seq = 0;

  var st = { range: "ytd", on: SYMBOLS.slice() };
  try {
    var saved = JSON.parse(localStorage.getItem(KEY) || "null");
    if (saved && RANGES.indexOf(saved.range) >= 0) st.range = saved.range;
    if (saved && Array.isArray(saved.on)) st.on = SYMBOLS.filter(function (s) { return saved.on.indexOf(s) >= 0; });
  } catch (e) { /* private mode */ }
  function save() {
    try { localStorage.setItem(KEY, JSON.stringify(st)); } catch (e) { /* private mode */ }
  }

  function fmtPct(v) {
    if (v == null) return "\u2014";
    return (v < 0 ? "-" : "+") + Math.abs(v).toFixed(2) + "%";
  }
  function fmtDate(iso) {
    var p = iso.split("-");
    var m = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    return m[+p[1] - 1] + " " + (+p[2]) + ", " + p[0];
  }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function note(text) {
    box.textContent = "";
    box.appendChild(el("p", "v-empty", text));
    summary.textContent = "";
    readout.textContent = "";
  }

  function sync() {
    root.querySelectorAll("[data-range]").forEach(function (b) {
      b.classList.toggle("on", b.getAttribute("data-range") === st.range);
      b.setAttribute("aria-pressed", b.getAttribute("data-range") === st.range ? "true" : "false");
    });
    root.querySelectorAll("[data-symbol]").forEach(function (b) {
      b.setAttribute("aria-pressed", st.on.indexOf(b.getAttribute("data-symbol")) >= 0 ? "true" : "false");
    });
    more.setAttribute("href", "/dashboard?range=" + st.range + (st.on.length ? "&compare=" + st.on.join(",") : ""));
  }

  root.addEventListener("click", function (ev) {
    var b = ev.target.closest("button");
    if (!b) return;
    var r = b.getAttribute("data-range"), s = b.getAttribute("data-symbol");
    if (r) st.range = r;
    else if (s) {
      if (st.on.indexOf(s) >= 0) st.on = st.on.filter(function (k) { return k !== s; });
      else st.on = SYMBOLS.filter(function (k) { return k === s || st.on.indexOf(k) >= 0; });
    } else return;
    save(); sync(); refresh();
  });

  function refresh() {
    var mine = ++seq;
    var path = "/portfolio/benchmarks?range=" + encodeURIComponent(st.range) +
      "&symbols=" + encodeURIComponent(st.on.join(","));  // empty = your line only
    V.api(path).then(function (d) {
      if (mine !== seq) return;
      draw(d);
    }).catch(function () {
      if (mine !== seq) return;
      note("The equity history is not available right now.");
    });
  }

  function draw(d) {
    var acct = d.account_line;
    if (!acct || !acct.points || acct.points.length < 2) {
      note("There is not enough account history in this range yet.");
      return;
    }
    var lines = [{ name: "You", pts: acct.points, change: acct.change_pct, i: 0 }];
    var missing = [];
    d.benchmarks.forEach(function (b) {
      var i = SYMBOLS.indexOf(b.symbol) + 1;
      if (b.status === "ok") lines.push({ name: NAMES[b.symbol] || b.symbol, pts: b.points, change: b.change_pct, i: i });
      else missing.push(NAMES[b.symbol] || b.symbol);
    });

    summary.textContent = "";
    lines.forEach(function (ln) {
      var it = el("span", "item");
      var sw = el("i", "sw s" + ln.i);
      it.appendChild(sw);
      it.appendChild(document.createTextNode(ln.name + " "));
      it.appendChild(el("b", ln.change < 0 ? "down" : "up", fmtPct(ln.change)));
      summary.appendChild(it);
    });
    if (missing.length) summary.appendChild(el("span", "item mute", missing.join(", ") + ": no data right now"));

    var W = 300, H = 130, L = 6, R = 6, T = 14, B = 18;
    var dates = acct.points.map(function (p) { return p.date; });
    var n = dates.length, idx = {};
    dates.forEach(function (dt, i) { idx[dt] = i; });
    var lo = 0, hi = 0;
    lines.forEach(function (ln) {
      ln.pts.forEach(function (p) { if (p.pct < lo) lo = p.pct; if (p.pct > hi) hi = p.pct; });
    });
    if (hi - lo < 0.5) { hi += 0.25; lo -= 0.25; }
    var pw = W - L - R, ph = H - T - B;
    function x(i) { return L + pw * i / (n - 1); }
    function y(v) { return T + ph * (1 - (v - lo) / (hi - lo)); }

    var svg = document.createElementNS(SVGNS, "svg");
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    svg.setAttribute("width", "100%");
    svg.setAttribute("role", "img");
    svg.setAttribute("tabindex", "0");
    svg.setAttribute("aria-label", "Percent change since " + fmtDate(dates[0]) + ": " +
      lines.map(function (ln) { return ln.name + " " + fmtPct(ln.change); }).join(", ") +
      ". Use the left and right arrow keys to read each day.");
    function add(tag, attrs, text) {
      var e = document.createElementNS(SVGNS, tag);
      for (var k in attrs) e.setAttribute(k, attrs[k]);
      if (text != null) e.textContent = text;
      svg.appendChild(e);
      return e;
    }
    add("line", { x1: L, x2: W - R, y1: y(0).toFixed(1), y2: y(0).toFixed(1), "class": "zero" });
    add("text", { x: L, y: 10, "text-anchor": "start" }, fmtPct(hi));
    if (lo < 0) add("text", { x: L, y: H - B - 2, "text-anchor": "start" }, fmtPct(lo));
    add("text", { x: L, y: H - 4, "text-anchor": "start" }, fmtDate(dates[0]));
    add("text", { x: W - R, y: H - 4, "text-anchor": "end" }, fmtDate(dates[n - 1]));
    lines.slice(1).concat([lines[0]]).forEach(function (ln) {
      var pts = ln.pts.filter(function (p) { return idx[p.date] != null; })
        .map(function (p) { return x(idx[p.date]).toFixed(1) + "," + y(p.pct).toFixed(1); });
      var a = { points: pts.join(" "), fill: "none", "class": "s" + ln.i,
                "stroke-width": ln.i === 0 ? "2.2" : "1.5",
                "stroke-linejoin": "round", "stroke-linecap": "round" };
      if (DASH[ln.i]) a["stroke-dasharray"] = DASH[ln.i];
      add("polyline", a);
    });
    var cursor = add("line", { x1: 0, x2: 0, y1: T - 2, y2: H - B + 2, "class": "cursor", visibility: "hidden" });

    var byDate = lines.map(function (ln) {
      var m = {};
      ln.pts.forEach(function (p) { m[p.date] = p.pct; });
      return m;
    });
    var at = n - 1;
    function show(i) {
      at = Math.max(0, Math.min(n - 1, i));
      var xx = x(at).toFixed(1);
      cursor.setAttribute("x1", xx); cursor.setAttribute("x2", xx);
      cursor.setAttribute("visibility", "visible");
      readout.textContent = fmtDate(dates[at]) + ": " + lines.map(function (ln, k) {
        var v = byDate[k][dates[at]];
        return ln.name + " " + (v == null ? "\u2014" : fmtPct(v));
      }).join(" \u00b7 ");
    }
    function fromEvent(ev) {
      var r = svg.getBoundingClientRect();
      show(Math.round(((ev.clientX - r.left) / r.width * W - L) / pw * (n - 1)));
    }
    svg.addEventListener("pointermove", fromEvent);
    svg.addEventListener("pointerdown", fromEvent);
    svg.addEventListener("keydown", function (ev) {
      if (ev.key === "ArrowLeft") { show(at - 1); ev.preventDefault(); }
      else if (ev.key === "ArrowRight") { show(at + 1); ev.preventDefault(); }
      else if (ev.key === "Home") { show(0); ev.preventDefault(); }
      else if (ev.key === "End") { show(n - 1); ev.preventDefault(); }
    });

    box.textContent = "";
    box.appendChild(svg);
    readout.textContent = "Percent change since " + fmtDate(d.start) + ".";
  }

  sync();
  refresh();
  // Keep it current while the Desk stays open (the server caches the data).
  setInterval(function () { if (!document.hidden) refresh(); }, 5 * 60 * 1000);
})();
