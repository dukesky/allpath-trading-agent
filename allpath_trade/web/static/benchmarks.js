/* Dashboard index comparison: "Compare with" chips over the equity chart.
   Data: GET /api/v1/portfolio/benchmarks (web/api/benchmarks.py). Nothing
   is fetched while no chip is on; the server-drawn dollar chart then stays
   exactly as it was. The choice lives in the URL (?compare=SPY,QQQ, so a
   link reproduces the view) and in this browser's localStorage. Display
   only: nothing here can place or change an order. */
(function () {
  "use strict";
  var root = document.getElementById("bench");
  if (!root) return;
  var KEY = "allpath.compare";
  var MAX = 4;
  var DEFAULTS = ["SPY", "QQQ"];
  var NAMES = { SPY: "S&P 500", QQQ: "Nasdaq 100", DIA: "Dow Jones 30", IWM: "Russell 2000" };
  var DASH = ["", "7 4", "2 3", "10 3 2 3", "4 4"];
  var RE = /^[A-Z][A-Z0-9.\-]{0,9}$/;
  var range = root.getAttribute("data-range");
  var account = root.getAttribute("data-account");
  var chips = root.querySelector(".bench-chips");
  var form = document.getElementById("bench-add");
  var input = document.getElementById("bench-input");
  var msg = document.getElementById("bench-msg");
  var chartBox = document.getElementById("bench-chart");
  var summary = document.getElementById("bench-summary");
  var readout = document.getElementById("bench-readout");
  var notes = document.getElementById("bench-notes");
  var card = chartBox.parentNode;
  var serverSvg = card.querySelector("svg.equity-svg");
  var headline = summary.previousElementSibling;  // the dollar line, when there is one
  var SVGNS = "http://www.w3.org/2000/svg";
  var seq = 0;

  function clean(list) {
    var out = [];
    (list || []).forEach(function (s) {
      s = String(s || "").trim().toUpperCase();
      if (RE.test(s) && out.indexOf(s) < 0 && out.length < MAX) out.push(s);
    });
    return out;
  }
  function load() {
    var q = new URLSearchParams(location.search);
    if (q.has("compare")) return clean(q.get("compare").split(","));
    try { return clean(JSON.parse(localStorage.getItem(KEY) || "[]")); } catch (e) { return []; }
  }
  // `known`: every symbol with a chip (the defaults plus added ones);
  // `on`: the ones switched on, in the order they were switched on.
  var on = load();
  var known = DEFAULTS.concat(on.filter(function (s) { return DEFAULTS.indexOf(s) < 0; }));

  function save() {
    try { localStorage.setItem(KEY, JSON.stringify(on)); } catch (e) { /* private mode */ }
    var q = new URLSearchParams(location.search);
    if (on.length) q.set("compare", on.join(",")); else q.delete("compare");
    var qs = q.toString().replace(/%2C/gi, ",");
    history.replaceState(null, "", location.pathname + (qs ? "?" + qs : "") + location.hash);
    syncTabs();
  }
  function syncTabs() {
    document.querySelectorAll(".dash-page .seg a").forEach(function (a) {
      var u = new URL(a.getAttribute("href"), location.href);
      if (on.length) u.searchParams.set("compare", on.join(","));
      else u.searchParams.delete("compare");
      a.setAttribute("href", u.pathname + u.search.replace(/%2C/gi, ","));
    });
  }
  function say(text) { msg.textContent = text || ""; }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function chipLabel(s) { return NAMES[s] ? NAMES[s] + " (" + s + ")" : s; }

  function renderChips() {
    chips.textContent = "";
    known.forEach(function (s) {
      var b = el("button", "bench-chip");
      b.type = "button";
      b.setAttribute("data-symbol", s);
      b.setAttribute("aria-pressed", on.indexOf(s) >= 0 ? "true" : "false");
      b.appendChild(document.createTextNode(chipLabel(s)));
      chips.appendChild(b);
      if (DEFAULTS.indexOf(s) < 0) {
        var x = el("button", "bench-remove");
        x.type = "button";
        x.setAttribute("data-remove", s);
        x.setAttribute("aria-label", "Remove " + s + " from the list");
        x.textContent = "\u00d7";
        chips.appendChild(x);
      }
    });
  }

  chips.addEventListener("click", function (ev) {
    var b = ev.target.closest("button");
    if (!b) return;
    var rm = b.getAttribute("data-remove");
    var s = b.getAttribute("data-symbol");
    if (rm) {
      known = known.filter(function (k) { return k !== rm; });
      on = on.filter(function (k) { return k !== rm; });
      say(rm + " removed.");
    } else if (s) {
      if (on.indexOf(s) >= 0) on = on.filter(function (k) { return k !== s; });
      else if (on.length >= MAX) { say("Compare with at most " + MAX + " at a time."); return; }
      else on.push(s);
      say("");
    }
    save();
    renderChips();
    var again = chips.querySelector('[data-symbol="' + (s || "") + '"]');
    if (again) again.focus();
    refresh();
  });

  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var s = input.value.trim().toUpperCase();
    if (!s) return;
    if (!RE.test(s)) { say("\u201c" + input.value.trim().slice(0, 12) + "\u201d is not a ticker symbol."); return; }
    if (on.indexOf(s) >= 0) { say(s + " is already on the chart."); input.value = ""; return; }
    if (on.length >= MAX) { say("Compare with at most " + MAX + " at a time. Switch one off first."); return; }
    if (known.indexOf(s) < 0) known.push(s);
    on.push(s);
    input.value = "";
    say("Looking up " + s + "\u2026");
    save();
    renderChips();
    refresh(s);
  });

  function showServerChart() {
    chartBox.hidden = true;
    chartBox.textContent = "";
    if (serverSvg) serverSvg.style.display = "";
    summary.hidden = true;
    if (headline) headline.style.display = "";
    readout.hidden = true;
    notes.hidden = true;
  }

  function refresh(added) {
    var mine = ++seq;
    if (!on.length) { showServerChart(); return; }
    var url = "/api/v1/portfolio/benchmarks?range=" + encodeURIComponent(range) +
      "&symbols=" + encodeURIComponent(on.join(",")) + "&account=" + encodeURIComponent(account);
    fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error(String(r.status)); return r.json(); })
      .then(function (d) {
        if (mine !== seq) return;
        // A ticker the data source does not know comes off again.
        var gone = d.benchmarks.filter(function (b) { return b.status === "unknown"; })
          .map(function (b) { return b.symbol; });
        if (gone.length) {
          on = on.filter(function (s) { return gone.indexOf(s) < 0; });
          known = known.filter(function (s) { return gone.indexOf(s) < 0 || DEFAULTS.indexOf(s) >= 0; });
          save();
          renderChips();
          say("No price data found for " + gone.join(", ") + ".");
        } else if (added) {
          say("");
        }
        draw(d);
      })
      .catch(function () {
        if (mine !== seq) return;
        showServerChart();
        say("Comparison data is not available right now.");
      });
  }

  function fmtPct(v) {
    if (v == null) return "\u2014";
    return (v < 0 ? "-" : "+") + Math.abs(v).toFixed(2) + "%";
  }
  function fmtPts(v) { return (v < 0 ? "-" : "+") + Math.abs(v).toFixed(2) + " pts"; }
  function fmtDate(iso) {
    var p = iso.split("-");
    var m = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    return m[+p[1] - 1] + " " + (+p[2]) + ", " + p[0];
  }
  function swatch(i) {
    var s = document.createElementNS(SVGNS, "svg");
    s.setAttribute("width", "22"); s.setAttribute("height", "8");
    s.setAttribute("aria-hidden", "true");
    s.setAttribute("class", "bench-swatch");
    var l = document.createElementNS(SVGNS, "line");
    l.setAttribute("x1", "1"); l.setAttribute("x2", "21"); l.setAttribute("y1", "4"); l.setAttribute("y2", "4");
    l.setAttribute("stroke-width", i === 0 ? "3" : "2");
    if (DASH[i]) l.setAttribute("stroke-dasharray", DASH[i]);
    l.setAttribute("class", "s" + i);
    s.appendChild(l);
    return s;
  }

  function draw(d) {
    var acct = d.account_line;
    var lines = [{ name: "You", label: "You", pts: acct.points, change: acct.change_pct, i: 0 }];
    var slot = 1;
    d.benchmarks.forEach(function (b) {
      if (b.status !== "ok") return;
      lines.push({ name: b.name, label: b.label, pts: b.points, change: b.change_pct,
                   diff: b.diff_pts, late: b.starts_late, from: b.from, i: slot++ });
    });
    var missing = d.benchmarks.filter(function (b) { return b.status === "unavailable" || b.status === "no_overlap"; });

    if (acct.points.length < 2 || lines.length < 2) {
      showServerChart();
      if (d.message) say(d.message);
      else if (missing.length) say("Comparison data is not available right now.");
      return;
    }

    // Summary row: each line's change, then the gap in points.
    summary.textContent = "";
    var row = el("div", "row");
    lines.forEach(function (ln) {
      var it = el("span", "item");
      it.appendChild(swatch(ln.i));
      it.appendChild(document.createTextNode(ln.name + " "));
      var v = el("b", ln.change < 0 ? "down" : "up", fmtPct(ln.change));
      it.appendChild(v);
      row.appendChild(it);
    });
    summary.appendChild(row);
    var diffs = lines.slice(1).map(function (ln) {
      return fmtPts(ln.diff) + " vs " + ln.name + (ln.late ? " (since " + fmtDate(ln.from) + ")" : "");
    });
    summary.appendChild(el("div", "bench-gap", "You: " + diffs.join(" \u00b7 ")));
    summary.hidden = false;
    if (headline) headline.style.display = "none";

    drawChart(lines, acct.points);

    // Notes under the chart.
    notes.textContent = "";
    var first = "Percent change since " + fmtDate(d.start) + ", all lines starting at 0%. " + d.price_basis;
    notes.appendChild(el("p", "", first));
    lines.forEach(function (ln) {
      if (ln.late) notes.appendChild(el("p", "", ln.label + " data starts " + fmtDate(ln.from) + ", so its line starts there."));
    });
    missing.forEach(function (b) {
      notes.appendChild(el("p", "", b.label + ": comparison data is not available right now."));
    });
    d.notes.forEach(function (t) { notes.appendChild(el("p", "", t)); });
    notes.hidden = false;
  }

  function drawChart(lines, acctPts) {
    var W = 640, H = 200, PX = 12, PY = 22, LEFT = 50;
    var dates = acctPts.map(function (p) { return p.date; });
    var n = dates.length;
    var idx = {};
    dates.forEach(function (dt, i) { idx[dt] = i; });
    var lo = 0, hi = 0;
    lines.forEach(function (ln) {
      ln.pts.forEach(function (p) { if (p.pct < lo) lo = p.pct; if (p.pct > hi) hi = p.pct; });
    });
    if (hi - lo < 0.5) { hi += 0.25; lo -= 0.25; }
    var plotW = W - LEFT - PX, plotH = H - 2 * PY;
    function x(i) { return LEFT + plotW * i / (n - 1); }
    function y(v) { return PY + plotH * (1 - (v - lo) / (hi - lo)); }

    var svg = document.createElementNS(SVGNS, "svg");
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    svg.setAttribute("width", "100%");
    svg.setAttribute("height", String(H));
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
    add("line", { x1: LEFT, x2: W - PX, y1: y(0).toFixed(1), y2: y(0).toFixed(1), "class": "zero" });
    var font = { "font-size": "11", "font-family": "var(--font)" };
    function label(xx, yy, anchor, text) {
      add("text", Object.assign({ x: xx, y: yy, "text-anchor": anchor }, font), text);
    }
    label(LEFT - 6, (y(hi) + 4).toFixed(1), "end", fmtPct(hi));
    label(LEFT - 6, (y(lo) + 4).toFixed(1), "end", fmtPct(lo));
    if (y(0) - y(hi) > 14 && y(lo) - y(0) > 14) label(LEFT - 6, (y(0) + 4).toFixed(1), "end", "0%");
    label(LEFT, H - 4, "start", fmtDate(dates[0]));
    label(W - PX, H - 4, "end", fmtDate(dates[n - 1]));
    // Comparisons first, the account's own line last so it sits on top.
    lines.slice(1).concat([lines[0]]).forEach(function (ln) {
      var pts = ln.pts.map(function (p) { return x(idx[p.date]).toFixed(1) + "," + y(p.pct).toFixed(1); });
      var a = { points: pts.join(" "), fill: "none", "class": "s" + ln.i,
                "stroke-width": ln.i === 0 ? "2.5" : "1.75",
                "stroke-linejoin": "round", "stroke-linecap": "round" };
      if (DASH[ln.i]) a["stroke-dasharray"] = DASH[ln.i];
      add("polyline", a);
    });
    var cursor = add("line", { x1: 0, x2: 0, y1: PY - 6, y2: H - PY + 4, "class": "cursor",
                               visibility: "hidden" });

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
      var parts = lines.map(function (ln, k) {
        var v = byDate[k][dates[at]];
        return ln.name + " " + (v == null ? "\u2014" : fmtPct(v));
      });
      readout.textContent = fmtDate(dates[at]) + ": " + parts.join(" \u00b7 ");
    }
    function fromEvent(ev) {
      var r = svg.getBoundingClientRect();
      var vx = (ev.clientX - r.left) / r.width * W;
      show(Math.round((vx - LEFT) / plotW * (n - 1)));
    }
    svg.addEventListener("pointermove", fromEvent);
    svg.addEventListener("pointerdown", fromEvent);
    svg.addEventListener("keydown", function (ev) {
      if (ev.key === "ArrowLeft") { show(at - 1); ev.preventDefault(); }
      else if (ev.key === "ArrowRight") { show(at + 1); ev.preventDefault(); }
      else if (ev.key === "Home") { show(0); ev.preventDefault(); }
      else if (ev.key === "End") { show(n - 1); ev.preventDefault(); }
    });

    chartBox.textContent = "";
    chartBox.appendChild(svg);
    if (serverSvg) serverSvg.style.display = "none";
    chartBox.hidden = false;
    readout.hidden = false;
    readout.textContent = "Move over the chart, or focus it and use the arrow keys, to read each day.";
  }

  renderChips();
  syncTabs();
  if (on.length) refresh();
})();
