/* The day page: /day/{date}, rendered from /api/v1/day/{date}. */
(function () {
  "use strict";
  var V = window.V2, h = V.h;
  function time(ts) { return h("span", { class: "tm", text: ts ? V.clock(ts).replace(" ET", "") : "" }); }
  function sec(title, aside) {
    var s = h("section", { class: "sec" }, h("div", { class: "sech" }, h("h2", { text: title }), aside ? h("span", { class: "s mute", text: aside }) : null));
    for (var i = 2; i < arguments.length; i++) if (arguments[i]) s.appendChild(arguments[i]);
    return s;
  }
  function story(s) {
    return h("article", { class: "story" },
      h("h3", null, s.title, s.status === "pending" ? h("a", { class: "wait s", href: "/reviews", text: " Waiting for you" }) : null),
      h("ol", { class: "chain feed" }, s.steps.map(function (st) {
        return h("li", null, time(st.ts), h("div", null, h("span", { class: "ti", text: st.title }), st.detail ? h("div", { class: "de", text: st.detail }) : null));
      })));
  }
  function feed(evts) {
    if (!evts.length) return h("p", { class: "empty", text: "Nothing was recorded on this day." });
    return h("ul", { class: "feed" }, evts.map(function (e) {
      var t = V.eventTitle(e);
      return h("li", null, time(e.ts), h("div", null, h("div", { class: "ti" }, e.link ? h("a", { href: e.link, text: t }) : t), e.detail ? h("div", { class: "de", text: e.detail }) : null));
    }));
  }
  function diffBlock(d) {
    return h("div", { style: "margin-top:12px" },
      h("p", null, h("a", { href: "/strategies/" + encodeURIComponent(d.strategy_id), text: V.words(d.strategy_id) }), " version " + d.version,
        h("span", { class: "s mute", text: "  " + V.clock(d.ts) + (d.reason ? " · " + d.reason : "") })),
      d.first ? h("p", { class: "s mute", text: "First saved version." }) :
        d.lines.length ? h("details", { class: "fold" }, h("summary", { text: "See the exact change" }), h("div", { class: "diff" }, d.lines.map(function (l) {
          return h("div", { class: l.op === "+" ? "add" : l.op === "-" ? "del" : l.op === "@" ? "op-at" : "", text: l.text });
        }))) : h("p", { class: "s mute", text: "No change in the file text." }));
  }
  function render(d) {
    var body = V.clear(document.getElementById("day-body")), left = h("div"), right = h("div", { class: "side-col" });
    var sum = h("section", { class: "sec" });
    if (d.report) sum.appendChild(h("p", { class: "prose", style: "font-size:16px;color:var(--ink)", text: d.report.summary }));
    sum.appendChild(h("p", { class: d.report ? "s mute" : "", style: "margin-top:8px", text: d.summary.sentence.replace("daily reflection", "nightly review") + " on this day." }));
    if (!d.report) sum.appendChild(h("p", { class: "s mute", text: "No nightly review was written for this day." }));
    left.appendChild(sum);
    var dec = sec("Decisions", "");
    if (d.stories.length) d.stories.forEach(function (s) { dec.appendChild(story(s)); });
    else dec.appendChild(h("p", { class: "empty", text: "No orders or strategy changes were proposed on this day." }));
    left.appendChild(dec);
    if (d.report) left.appendChild(sec("The nightly review", "", h("details", { class: "fold", style: "margin-top:8px" }, h("summary", { text: "Read the full reasoning" }),
      h("div", { class: "md prose", style: "margin-top:10px;font-size:14px", html: d.report.body_html }),
      d.report.conversation_id ? h("p", null, h("a", { href: "/reports/" + d.date + "/transcript", text: "Replay what it looked up" })) : null)));
    right.appendChild(sec("Everything, in order", d.events.length + " events", feed(d.events)));
    if (d.diffs.length) { var dp = sec("Strategy changes", ""); d.diffs.forEach(function (x) { dp.appendChild(diffBlock(x)); }); right.appendChild(dp); }
    if (d.memory.length) right.appendChild(sec("What the agent remembered", "", feed(d.memory.map(function (m) { return { ts: m.ts, title: m.title, detail: m.detail, kind: "memory" }; }))));
    body.appendChild(h("div", { class: "two" }, left, right));
  }
  function load() {
    V.api("/day/" + document.getElementById("day").getAttribute("data-date")).then(render).catch(function (e) {
      V.clear(document.getElementById("day-body")).appendChild(h("p", { class: "flash-err", text: "Could not load this day: " + e.message }));
    });
  }
  document.addEventListener("DOMContentLoaded", function () { load(); V.on("activity", load); });
})();
