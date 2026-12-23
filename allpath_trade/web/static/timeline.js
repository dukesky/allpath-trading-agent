/* The timeline: every event, newest first, grouped by ET day. A run of the
   same quiet kind (memory notes, observations) folds into one line. */
(function () {
  "use strict";
  var V = window.V2, h = V.h;
  var weeks = 2, filter = "";
  var RUN = { memory: "memory changes", observation: "notes" };

  function dayLabel(iso) {
    return new Date(iso + "T12:00:00").toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric" });
  }
  function title(e) { var t = V.eventTitle(e); return e.link ? h("a", { href: e.link, text: t }) : t; }
  function row(e) {
    return h("li", null, h("span", { class: "tm", text: V.clock(e.ts).replace(" ET", "") }),
      h("div", null, h("div", { class: "ti" }, title(e)), e.detail ? h("div", { class: "de", text: e.detail }) : null));
  }
  function rows(evts) {
    var out = [];
    for (var i = 0; i < evts.length;) {
      var k = evts[i].kind, j = i + 1;
      while (RUN[k] && j < evts.length && evts[j].kind === k) j++;
      if (j - i < 3) { for (; i < j; i++) out.push(row(evts[i])); continue; }
      var run = evts.slice(i, j); i = j;
      out.push(h("li", null, h("span", { class: "tm", text: V.clock(run[0].ts).replace(" ET", "") }),
        h("details", null, h("summary", { text: run.length + " " + RUN[k] }),
          h("ul", null, run.map(function (e) { return h("li", null, title(e), e.detail ? h("div", { class: "s mute", text: e.detail }) : null); })))));
    }
    return out;
  }
  function render(evts) {
    var body = V.clear(document.getElementById("tl-body"));
    if (!evts.length) { body.appendChild(h("p", { class: "empty", text: "Nothing happened in this window. Rule fires, proposals, fills and nightly reviews will show up here." })); return; }
    var groups = {}, order = [];
    evts.forEach(function (e) { if (!groups[e.et_date]) { groups[e.et_date] = []; order.push(e.et_date); } groups[e.et_date].push(e); });
    order.forEach(function (d) {
      body.appendChild(h("div", { class: "dayh" }, h("h2", { text: dayLabel(d) }), h("a", { class: "s", href: "/day/" + d, text: "Open the day" })));
      body.appendChild(h("ul", { class: "feed" }, rows(groups[d])));
    });
    body.appendChild(h("p", { class: "hint", style: "margin-top:20px", text: "Times are US Eastern." }));
  }
  function load() {
    var since = new Date(Date.now() - weeks * 7 * 864e5).toISOString();
    V.api("/events?limit=1000&since=" + encodeURIComponent(since) + (filter ? "&kinds=" + filter : ""))
      .then(function (d) { render(d.events); })
      .catch(function (e) { V.clear(document.getElementById("tl-body")).appendChild(h("p", { class: "flash-err", text: "Could not load the timeline: " + e.message })); });
  }
  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-filter]").forEach(function (b) {
      b.addEventListener("click", function () {
        document.querySelectorAll("[data-filter]").forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
        filter = b.getAttribute("data-filter"); load();
      });
    });
    document.getElementById("tl-more").addEventListener("click", function () { weeks += 2; load(); });
    load(); V.on("activity", load);
  });
})();
