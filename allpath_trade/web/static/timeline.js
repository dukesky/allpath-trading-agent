/* The timeline: newest first, grouped by New York day. One order is one
   entry with its steps inside. Windows of two weeks; "Earlier" jumps to the
   next days that have something. Data: GET /api/v1/events?grouped=1. */
(function () {
  "use strict";
  var V = window.V2, h = V.h, $ = function (id) { return document.getElementById(id); };
  var DAYS = 14, WIDE = 366, RUN = { memory: "memory changes", observation: "notes" };
  var S = { kinds: "", q: "", ticker: "", date: "", minor: false, groups: [], older: null, seq: 0 };

  function today() { return new Date().toLocaleDateString("en-CA", { timeZone: "America/New_York" }); }
  function dayLabel(iso) {
    var d = new Date(iso + "T12:00:00"), o = { weekday: "long", month: "long", day: "numeric" };
    if (iso.slice(0, 4) !== today().slice(0, 4)) o.year = "numeric";
    return d.toLocaleDateString("en-US", o);
  }
  function tm(e) { return h("span", { class: "tm", text: V.clock(e.ts).replace(" ET", "") }); }
  function title(e) { var t = V.eventTitle(e); return e.link ? h("a", { href: e.link, text: t }) : t; }
  function row(g) {
    if (g.type !== "order") return h("li", null, tm(g), h("div", null, h("div", { class: "ti" }, title(g)), g.detail ? h("div", { class: "de", text: g.detail }) : null));
    var last = g.steps[g.steps.length - 1];
    return h("li", null, tm(g), h("div", null,
      h("div", { class: "ti" }, title(g), h("span", { class: "out" + (g.outcome === "waiting" ? " wait" : ""), text: V.OUTCOME[g.outcome] || g.outcome || "" })),
      g.outcome_note ? h("div", { class: "de", text: V.cap(g.outcome_note) + "." }) : last.step === "filled" && g.steps.length > 1 ? h("div", { class: "de", text: V.eventTitle(last) }) : null,
      g.detail ? h("div", { class: "de", text: g.detail }) : null,
      g.steps.length > 1 ? h("details", null, h("summary", { text: g.steps.length + " steps" }), h("ul", null, g.steps.map(function (s) {
        return h("li", null, V.eventTitle(s), h("span", { class: "s mute", style: "margin-left:8px", text: V.day(s.ts) + ", " + V.clock(s.ts) }));
      }))) : null));
  }
  function rows(evts) {
    var out = [];
    for (var i = 0; i < evts.length;) {
      var k = evts[i].kind, j = i + 1;
      while (RUN[k] && j < evts.length && evts[j].kind === k) j++;
      if (j - i < 3) { for (; i < j; i++) out.push(row(evts[i])); continue; }
      var run = evts.slice(i, j); i = j;
      out.push(h("li", null, tm(run[0]), h("details", { class: "run" }, h("summary", { text: run.length + " " + RUN[k] }),
        h("ul", null, run.map(function (e) { return h("li", null, title(e), e.detail ? h("div", { class: "s mute", text: e.detail }) : null); })))));
    }
    return out;
  }
  function render(d) {
    var body = V.clear($("tl-body")), days = {}, order = [];
    if (d.next_newer) body.appendChild(h("p", { style: "margin-bottom:18px" }, h("button", { type: "button", class: "btn small", text: "Newer: " + dayLabel(d.next_newer.date), onclick: function () { S.date = shift(d.next_newer.date, span() - 1); load(); } }),
      " ", h("button", { type: "button", class: "link", text: "Back to today", onclick: function () { S.date = ""; load(); } })));
    if (!S.groups.length) {
      var narrowed = S.q || S.ticker || S.kinds;
      body.appendChild(h("p", { class: "empty" }, h("b", { text: narrowed ? "Nothing matches. " : "Nothing in these days. " }),
        S.older ? "The next earlier entry is from " + dayLabel(S.older.date) + "." : narrowed ? "Try other words, or show everything." : "Rule fires, proposals, fills and nightly reviews will show up here.",
        S.minor ? "" : " Small changes (memory notes, strategy saves) are hidden."));
    }
    S.groups.forEach(function (g) { if (!days[g.et_date]) { days[g.et_date] = []; order.push(g.et_date); } days[g.et_date].push(g); });
    order.forEach(function (x) {
      body.appendChild(h("div", { class: "dayh" }, h("h2", { text: dayLabel(x) }), h("a", { class: "s", href: "/day/" + x, text: "Open the day" })));
      body.appendChild(h("ul", { class: "feed" }, rows(days[x])));
    });
    if (d.truncated) body.appendChild(h("p", { class: "hint", text: "There is more in these days than fits here. Search, or open a single day." }));
    if (order.length) body.appendChild(h("p", { class: "hint", style: "margin-top:20px", text: "Times are US Eastern." }));
    $("tl-more").hidden = !S.older;
    if (S.older) $("tl-more").textContent = "Earlier: " + dayLabel(S.older.date);
  }
  function shift(iso, n) {
    var d = new Date(iso + "T12:00:00Z"); d.setUTCDate(d.getUTCDate() + n);
    var out = d.toISOString().slice(0, 10); return out > today() ? today() : out;
  }
  function span() { return S.q || S.ticker ? WIDE : DAYS; }
  /* `end`: the last day of the window to add below; none starts over. */
  function load(end) {
    var mine = ++S.seq, more = typeof end === "string";
    var q = new URLSearchParams({ grouped: "1", limit: "1000", minor: S.minor ? "1" : "0", days: String(span()), date: more ? end : S.date || today() });
    if (S.kinds) q.set("kinds", S.kinds);
    if (S.q) q.set("q", S.q);
    if (S.ticker) q.set("ticker", S.ticker);
    $("tl-date").value = S.date;
    return V.api("/events?" + q).then(function (d) {
      if (mine !== S.seq) return;
      var seen = {};
      S.groups = (more ? S.groups : []).concat(d.groups).filter(function (g) { if (seen[g.id]) return false; seen[g.id] = true; return true; });
      S.older = d.next_older; if (more) d.next_newer = S.newer; else S.newer = d.next_newer;
      render(d);
    }).catch(function (e) {
      if (mine !== S.seq) return;
      V.clear($("tl-body")).appendChild(h("p", { class: "flash-err", role: "alert", text: e.status === 400 ? "That did not work: " + e.message + "." : "Could not load the timeline: " + e.message }));
      $("tl-more").hidden = true;
    });
  }
  document.addEventListener("DOMContentLoaded", function () {
    S.ticker = (new URLSearchParams(location.search).get("ticker") || "").toUpperCase(); $("tl-ticker").value = S.ticker;
    document.querySelectorAll("[data-filter]").forEach(function (b) {
      b.addEventListener("click", function () {
        document.querySelectorAll("[data-filter]").forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
        S.kinds = b.getAttribute("data-filter"); load();
      });
    });
    $("tl-find").addEventListener("submit", function (e) {
      e.preventDefault(); S.q = $("tl-q").value.trim(); S.ticker = $("tl-ticker").value.trim().toUpperCase(); $("tl-ticker").value = S.ticker; S.date = $("tl-date").value;
      history.replaceState(null, "", location.pathname + (S.ticker ? "?ticker=" + encodeURIComponent(S.ticker) : "")); load();
    });
    ["tl-q", "tl-ticker"].forEach(function (id) { $(id).addEventListener("search", function () { if (!this.value) $("tl-find").requestSubmit(); }); });
    $("tl-date").addEventListener("change", function () { if (!this.value || this.value.length === 10) { S.date = this.value; load(); } });
    $("tl-minor").addEventListener("change", function () { S.minor = this.checked; load(); });
    $("tl-more").addEventListener("click", function () { load(S.older.date); });
    load();
    // live updates only while the newest page is what is on screen
    V.on("activity", function () { if (!S.date && window.scrollY < 400) load(); });
  });
})();
