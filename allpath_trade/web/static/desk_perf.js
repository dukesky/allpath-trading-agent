/* The Desk's Performance section: the account's equity over time next to the
   S&P 500 (SPY) and Nasdaq 100 (QQQ), as percent change since the first day
   of the range, plus the "since" figures at the top of the page. Data: GET
   /api/v1/portfolio/benchmarks. The range and the lines switched on are kept
   in this browser's localStorage. Display only. */
(function () {
  "use strict";
  var root = document.getElementById("perf");
  if (!root || !window.V2) return;
  var V = window.V2, KEY = "allpath.desk.perf";
  var RANGES = ["1w", "1m", "ytd", "1y"], SYMBOLS = ["SPY", "QQQ"];
  var LOOK = { SPY: ["S&P 500", "S&P", "--series"], QQQ: ["Nasdaq 100", "Nasdaq", "--ink-3"] };
  var box = document.getElementById("perf-chart"), note = document.getElementById("perf-note"), more = document.getElementById("perf-more");
  var seq = 0, st = { range: "ytd", on: SYMBOLS.slice() };
  try {
    var saved = JSON.parse(localStorage.getItem(KEY) || "null");
    if (saved && RANGES.indexOf(saved.range) >= 0) st.range = saved.range;
    if (saved && Array.isArray(saved.on)) st.on = SYMBOLS.filter(function (x) { return saved.on.indexOf(x) >= 0; });
  } catch (e) { /* private mode */ }
  function save() { try { localStorage.setItem(KEY, JSON.stringify(st)); } catch (e) { /* private mode */ } }
  function pct(v) { return (v < 0 ? "−" : "+") + Math.abs(v).toFixed(2) + "%"; }
  /* a market day, at noon UTC so no time zone moves it */
  function ms(d) { return Date.parse(d + "T16:00:00Z"); }
  function date(d) { return new Date(ms(d)).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" }); }

  function sync() {
    root.querySelectorAll("[data-range]").forEach(function (b) { b.setAttribute("aria-pressed", String(b.getAttribute("data-range") === st.range)); });
    root.querySelectorAll("[data-symbol]").forEach(function (b) { b.setAttribute("aria-pressed", String(st.on.indexOf(b.getAttribute("data-symbol")) >= 0)); });
    more.setAttribute("href", "/dashboard?range=" + st.range + (st.on.length ? "&compare=" + st.on.join(",") : ""));
  }
  root.addEventListener("click", function (ev) {
    var b = ev.target.closest("button"); if (!b) return;
    var r = b.getAttribute("data-range"), x = b.getAttribute("data-symbol");
    if (r) st.range = r;
    else if (x) st.on = SYMBOLS.filter(function (k) { return (st.on.indexOf(k) >= 0) !== (k === x); });
    else return;
    save(); sync(); refresh();
  });
  function say(text) { box._plot = null; V.clear(box).appendChild(V.h("p", { class: "empty", text: text })); note.textContent = ""; }
  function refresh() {
    var mine = ++seq;
    V.api("/portfolio/benchmarks?range=" + st.range + "&symbols=" + encodeURIComponent(st.on.join(",")))
      .then(function (d) { if (mine === seq) draw(d); })
      .catch(function () { if (mine === seq) say("The account history is not available right now."); });
  }
  function draw(d) {
    var a = d.account_line;
    if (!a || !a.points || a.points.length < 2) { say("There is not enough account history in this range yet. The line starts once there are two days to join."); return; }
    function line(p) { return [ms(p.date), p.pct]; }
    var series = [{ name: "You", color: "--ink", points: a.points.map(line), end: "You " + pct(a.change_pct) }], missing = [];
    d.benchmarks.forEach(function (b) {
      var k = LOOK[b.symbol] || [b.symbol, b.symbol, "--ink-3"];
      if (b.status !== "ok") { missing.push(k[0]); return; }
      series.push({ name: k[0], color: k[2], dash: b.symbol === "QQQ", points: b.points.map(line), end: k[0] + " " + pct(b.change_pct), brief: k[1] + " " + pct(b.change_pct) });
    });
    V.plot(box, { pct: true, series: series, label: "Percent change since " + date(d.start) + ": " + series.map(function (x) { return x.end; }).join(", ") + ". Use the left and right arrow keys to read each day." });
    note.textContent = "Percent change since " + date(d.start) + "." + (missing.length ? " No data right now for " + missing.join(" and ") + "." : "");
  }

  /* The longest history the account has (up to a year), for the figures at the
     top. Shown only when there is one, always with its first day. */
  function since() {
    V.api("/portfolio/benchmarks?range=1y&symbols=SPY").then(function (d) {
      var a = d.account_line;
      if (!a || !a.start_value || !a.points || a.points.length < 2) return;
      document.dispatchEvent(new CustomEvent("desk:since", { detail: { start: date(d.start), value: a.start_value, end: a.end_value,
        flows: d.cash_flows.status, bench: d.benchmarks[0] && d.benchmarks[0].status === "ok" && !d.benchmarks[0].starts_late ? d.benchmarks[0].change_pct : null } }));
    }).catch(function () {});
  }
  sync(); refresh(); since();
  setInterval(function () { if (!document.hidden) { refresh(); since(); } }, 5 * 60 * 1000);
})();
