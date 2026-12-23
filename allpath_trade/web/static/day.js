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
      h("h3", null, s.say || s.title, s.status === "pending" ? [" ", h("a", { class: "wait s", href: "/reviews", text: "Waiting for you" })] : null),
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
      h("p", null, h("a", { href: "/strategies/" + encodeURIComponent(d.strategy_id), text: V.cap(d.say) }),
        " ", h("span", { class: "s mute", style: "margin-left:10px", text: V.clock(d.ts) }), d.reason ? h("span", { class: "s mute", style: "display:block", text: d.reason }) : null),
      d.first ? h("p", { class: "s mute", text: "First saved version." }) :
        d.lines.length ? h("details", { class: "fold" }, h("summary", { text: "See the exact change" }), h("div", { class: "diff" }, d.lines.map(function (l) {
          return h("div", { class: l.op === "+" ? "add" : l.op === "-" ? "del" : l.op === "@" ? "op-at" : "", text: l.text });
        }))) : h("p", { class: "s mute", text: "No change in the file text." }));
  }
  function render(d) {
    var body = V.clear(document.getElementById("day-body")), left = h("div"), right = h("div", { class: "side-col" });
    var sum = h("section", { class: "sec" });
    if (d.report) sum.appendChild(h("p", { class: "prose", style: "font-size:16px;color:var(--ink)", text: d.report.summary }));
    if (d.events.length) sum.appendChild(h("p", { class: d.report ? "s mute" : "", style: "margin-top:8px", text: d.summary.sentence.replace("daily reflection", "nightly review").replace(/rule fire(s?)\b/, "rule$1 fired") + " on this day." }));
    if (!d.report) sum.appendChild(h("p", { class: "s mute", text: "No nightly review was written for this day." }));
    left.appendChild(sum);
    if (d.report) left.appendChild(sec("The nightly review", "",
      h("div", { class: "md prose", style: "margin-top:10px", html: d.report.body_html }),
      h("p", { class: "row s", style: "margin-top:12px" }, h("a", { href: "/reports/" + d.date, text: "Open it on its own page" }),
        d.report.conversation_id ? h("a", { href: "/reports/" + d.date + "/transcript", text: "Replay what it looked up" }) : null)));
    var dec = sec("Decisions", "");
    if (d.stories.length) d.stories.forEach(function (s) { dec.appendChild(story(s)); });
    else dec.appendChild(h("p", { class: "empty", text: "No orders or strategy changes were proposed on this day." }));
    left.appendChild(dec);
    /* each thing once: what the decisions, strategy changes and memory notes do not tell */
    if (d.rest.length) right.appendChild(sec("Also on this day", "", feed(d.rest)));
    else if (!d.events.length && !d.report) right.appendChild(sec("On this day", "", feed([])));
    if (d.diffs.length) { var dp = sec("Strategy changes", ""); d.diffs.forEach(function (x) { dp.appendChild(diffBlock(x)); }); right.appendChild(dp); }
    if (d.memory.length) right.appendChild(sec("What the agent remembered", "", feed(d.memory.map(function (m) { return { ts: m.ts, say: m.say, title: m.title, detail: m.detail, kind: "memory" }; }))));
    body.appendChild(h("div", { class: "two" }, left, right));
  }
  function load() {
    V.api("/day/" + document.getElementById("day").getAttribute("data-date")).then(render).catch(function (e) {
      V.clear(document.getElementById("day-body")).appendChild(h("p", { class: "flash-err", text: "Could not load this day: " + e.message }));
    });
  }
  document.addEventListener("DOMContentLoaded", function () { load(); V.on("activity", load); });
})();
