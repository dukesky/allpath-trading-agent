/* The timeline: every event, newest first, grouped by ET day. */
(function () {
  "use strict";
  var V = window.V2, h = V.h;
  var weeks = 2, filter = "";

  function dayLabel(iso) {
    var d = new Date(iso + "T12:00:00");
    return d.toLocaleDateString("en-US", { weekday: "long", month: "short", day: "numeric" });
  }
  function render(evts) {
    var body = V.clear(document.getElementById("tl-body"));
    if (!evts.length) { body.appendChild(h("p", { class: "v-empty", text: "Nothing happened in this window. Rule fires, proposals, fills and nightly reviews will show up here." })); return; }
    var groups = {}, order = [];
    evts.forEach(function (e) { if (!groups[e.et_date]) { groups[e.et_date] = []; order.push(e.et_date); } groups[e.et_date].push(e); });
    order.forEach(function (d) {
      body.appendChild(h("div", { class: "dayhead" }, h("span", { text: dayLabel(d) }),
        h("span", { class: "mute", style: "font-weight:400;font-size:12px", text: groups[d].length + " events" }),
        h("a", { href: "/day/" + d, text: "Open the day" })));
      body.appendChild(h("ul", { class: "feed" }, groups[d].map(function (e) {
        return h("li", null, h("span", { class: "tm", text: V.clock(e.ts) }),
          h("div", null, h("div", { class: "ti" }, h("span", { class: "k " + e.kind }), e.link ? h("a", { href: e.link, text: e.title }) : e.title),
            e.detail ? h("div", { class: "de", text: e.detail }) : null));
      })));
    });
  }
  function load() {
    var since = new Date(Date.now() - weeks * 7 * 864e5).toISOString();
    V.api("/events?limit=1000&since=" + encodeURIComponent(since) + (filter ? "&kinds=" + filter : ""))
      .then(function (d) { render(d.events); })
      .catch(function (e) { V.clear(document.getElementById("tl-body")).appendChild(h("p", { class: "v-flash err", text: "Could not load the timeline: " + e.message })); });
  }
  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-filter]").forEach(function (b) {
      b.addEventListener("click", function () {
        document.querySelectorAll("[data-filter]").forEach(function (x) { x.classList.toggle("on", x === b); });
        filter = b.getAttribute("data-filter"); load();
      });
    });
    document.getElementById("tl-more").addEventListener("click", function () { weeks += 2; load(); });
    load(); V.on("activity", load);
  });
})();
