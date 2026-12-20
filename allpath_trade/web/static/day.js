/* The day page: /day/{date}, rendered from /api/v1/day/{date}. */
(function () {
  "use strict";
  var V = window.V2, h = V.h;
  var KIND = { rule_fire: "Rule fired", review_created: "Proposed", review_resolved: "Decided",
    order: "Order", fill: "Fill", report: "Reflection", memory: "Memory",
    strategy_version: "Strategy saved", observation: "Note", plan_edit: "Plan" };

  function story(s) {
    return h("div", { class: "story" },
      h("h3", null, h("span", { text: s.title }),
        s.status === "pending" ? h("span", { class: "v-chip you", text: "Action needed" }) : null,
        s.strategy_id ? h("a", { class: "mute", href: "/strategies/" + encodeURIComponent(s.strategy_id), text: s.strategy_id, style: "font-weight:400;font-size:12px" }) : null),
      h("ol", { class: "chain" }, s.steps.map(function (st) {
        var cls = (st.step === "analysis" ? "analysis " : "") + (st.tone ? "tone-" + st.tone : "");
        return h("li", { class: cls },
          h("div", null, h("span", { class: "st", text: st.title }), st.ts ? h("span", { class: "when", text: V.clock(st.ts) }) : null),
          st.detail ? h("div", { class: "dt", text: st.detail }) : null);
      })));
  }

  function feed(evts) {
    if (!evts.length) return h("p", { class: "v-empty", text: "Nothing was recorded on this day." });
    return h("ul", { class: "feed" }, evts.map(function (e) {
      var title = e.link ? h("a", { href: e.link, text: e.title }) : e.title;
      return h("li", null, h("span", { class: "tm", text: V.clock(e.ts) }),
        h("div", null, h("div", { class: "ti" }, h("span", { class: "k " + e.kind, title: KIND[e.kind] || e.kind }), title),
          e.detail ? h("div", { class: "de", text: e.detail }) : null));
    }));
  }

  function diffBlock(d) {
    return h("div", { style: "padding:0 14px 12px" },
      h("div", { style: "font-size:13px;font-weight:600;margin:8px 0 2px" },
        h("a", { href: "/strategies/" + encodeURIComponent(d.strategy_id), text: d.strategy_id }), " v" + d.version,
        h("span", { class: "mute", style: "font-weight:400", text: "  " + V.clock(d.ts) + (d.reason ? " · " + d.reason : "") })),
      d.first ? h("div", { class: "mute", style: "font-size:12px", text: "First saved version." }) :
        d.lines.length ? h("div", { class: "diff" }, d.lines.map(function (l) {
          return h("div", { class: l.op === "+" ? "add" : l.op === "-" ? "del" : l.op === "@" ? "op-at" : "", text: l.text });
        })) : h("div", { class: "mute", style: "font-size:12px", text: "No change in the file text." }));
  }

  function render(d) {
    var body = document.getElementById("day-body");
    V.clear(body);
    var left = h("div", { class: "stack" }), right = h("div", { class: "stack" });
    var sum = h("div", { class: "v-panel summary-card" });
    if (d.report) {
      sum.appendChild(h("div", { class: "v-agent-voice" },
        h("div", { class: "who", text: "The agent's summary" }),
        h("p", { class: "lead", text: d.report.summary })));
      sum.appendChild(h("p", { class: "mute", style: "margin:6px 0 0;font-size:12.5px", text: d.summary.sentence + " on this day." }));
    } else {
      sum.appendChild(h("p", { class: "lead", text: d.summary.sentence + " on this day." }));
      sum.appendChild(h("p", { class: "mute", style: "margin:0;font-size:12.5px", text: "No daily reflection was written for this day." }));
    }
    left.appendChild(sum);
    var stories = h("div", { class: "v-panel" }, h("div", { class: "v-h" }, h("h2", { text: "Decisions" }),
      h("span", { class: "aside", text: "trigger, agent analysis, your decision, the fill" })));
    if (d.stories.length) d.stories.forEach(function (s) { stories.appendChild(story(s)); });
    else stories.appendChild(h("p", { class: "v-empty", text: "No orders or revisions were proposed on this day." }));
    left.appendChild(stories);
    if (d.report) {
      var rp = h("div", { class: "v-panel" });
      var det = h("details", { class: "reason" }, h("summary", { text: "The reflection's full reasoning" }),
        h("div", { class: "v-md v-agent-voice", html: d.report.body_html }),
        d.report.conversation_id ? h("p", { style: "font-size:12.5px" }, h("a", { href: "/reports/" + d.date + "/transcript", style: "color:var(--v-focus)", text: "Replay the reflection's tool calls" })) : null);
      rp.appendChild(det);
      left.appendChild(rp);
    }
    right.appendChild(h("div", { class: "v-panel" }, h("div", { class: "v-h" }, h("h2", { text: "Everything, in order" }),
      h("span", { class: "aside", text: d.events.length + " events" })), feed(d.events)));
    if (d.diffs.length) {
      var dp = h("div", { class: "v-panel" }, h("div", { class: "v-h" }, h("h2", { text: "Strategy changes" })));
      d.diffs.forEach(function (x) { dp.appendChild(diffBlock(x)); });
      right.appendChild(dp);
    }
    if (d.memory.length) {
      right.appendChild(h("div", { class: "v-panel" }, h("div", { class: "v-h" }, h("h2", { text: "What the agent remembered" })),
        h("ul", { class: "feed" }, d.memory.map(function (m) {
          return h("li", null, h("span", { class: "tm", text: V.clock(m.ts) }),
            h("div", null, h("div", { class: "ti", text: m.title }), h("div", { class: "de", text: m.detail }))); }))));
    }
    body.appendChild(h("div", { class: "two" }, left, right));
  }

  function load() {
    var root = document.getElementById("day");
    V.api("/day/" + root.getAttribute("data-date")).then(render).catch(function (e) {
      V.clear(document.getElementById("day-body")).appendChild(h("p", { class: "v-flash err", text: "Could not load this day: " + e.message }));
    });
  }
  document.addEventListener("DOMContentLoaded", function () { load(); V.on("activity", load); });
})();
