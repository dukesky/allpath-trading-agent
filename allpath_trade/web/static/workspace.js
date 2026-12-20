/* The strategy workspace: /strategies/{id}. Data from /api/v1. Editing a
   threshold never writes the strategy: it asks the agent, which proposes a
   normal revision for approval. */
(function () {
  "use strict";
  var V = window.V2, h = V.h, $ = function (id) { return document.getElementById(id); };
  var S = { id: null, d: null, days: 180, live: null };
  var AUTH = { confirm: "You approve each order", auto: "Orders run without asking", notify: "Alerts only, no orders" };

  function load() {
    return V.api("/strategies/" + encodeURIComponent(S.id)).then(function (d) {
      S.d = d; head(); rules(); fires(); thesis(); pending(); versions(); chart();
    }).catch(function (e) { V.clear($("ws-rules")).appendChild(h("p", { class: "v-flash err", text: "Could not load this strategy: " + e.message })); });
  }
  function chart() {
    V.api("/chart/" + encodeURIComponent(S.d.ticker) + "?days=" + S.days + "&strategy_id=" + encodeURIComponent(S.id))
      .then(function (c) { V.chart($("chart"), c); V.legend($("legend"), c); });
  }
  function head() {
    var d = S.d, pct = d.price && d.previous_close ? (d.price - d.previous_close) / d.previous_close * 100 : null;
    var root = V.clear($("ws-head"));
    root.appendChild(h("div", { style: "display:flex;gap:10px;align-items:baseline;flex-wrap:wrap" },
      h("h1", { text: d.ticker }), h("span", { class: "px v-num", text: V.price(d.price) }),
      h("span", { class: "v-num " + V.tone(pct), text: V.pct(pct, true) + " today" })));
    var chips = V.clear($("ws-chips"));
    chips.appendChild(h("span", { class: "v-chip" + (d.status === "active" ? " up" : ""), text: d.status.charAt(0).toUpperCase() + d.status.slice(1) }));
    chips.appendChild(h("span", { class: "v-chip" + (d.authorization === "auto" ? " you" : ""), text: AUTH[d.authorization] || d.authorization }));
    chips.appendChild(h("span", { class: "v-chip", text: "Version " + d.version }));
  }
  function ask(text) {
    var input = $("ask-input");
    input.value = text; input.focus();
    $("ws-ask").scrollIntoView({ behavior: "smooth", block: "center" });
  }
  function thresholdChip(r, t) {
    var label = t.var.replace(/_/g, " ") + " " + t.op + " " + t.value;
    return h("span", { class: "thr" }, label, h("button", { type: "button", title: "Ask the agent to change this number",
      "aria-label": "Change " + label, text: "Change", onclick: function () {
        ask("In " + S.id + ", rule " + r.id + ": change " + t.var + " " + t.op + " " + t.value + " to " + t.var + " " + t.op + " ___. Propose it as a revision for me to approve.");
      } }));
  }
  function rules() {
    var root = V.clear($("ws-rules")), d = S.d;
    if (!d.rules.length) { root.appendChild(h("p", { class: "v-empty", text: "No rules yet. Ask the agent to add one." })); return; }
    var tb = h("tbody");
    d.rules.forEach(function (r) {
      var rearm = null;
      if (r.state !== "armed") {
        rearm = h("form", { method: "post", action: "/strategies/" + encodeURIComponent(d.id) + "/rules/" + encodeURIComponent(r.id) + "/rearm",
          onsubmit: function (e) { if (!confirm("Re-arm " + r.id + "? It becomes eligible to fire, and place an order, again.")) e.preventDefault(); } },
          h("button", { type: "submit", class: "v-btn small", text: "Re-arm" }));
      }
      tb.appendChild(h("tr", null,
        h("td", null, h("b", { text: r.id }), h("div", { class: "mute", style: "font-size:11.5px", title: r.type === "hard" ? "Precise term: hard rule" : "Precise term: soft rule", text: (r.type === "hard" ? "Acts directly" : "Agent reviews first") + (r.rearm_minutes ? ", re-arms after " + r.rearm_minutes + "m" : ", fires once") })),
        h("td", null, h("div", { class: "v-code", style: "font-size:12px", text: r.condition }),
          h("div", { style: "margin-top:3px" }, r.thresholds.map(function (t) { return thresholdChip(r, t); }))),
        h("td", { text: r.action }),
        h("td", null, h("span", { class: "rule-state " + r.state, text: r.state }), rearm),
        h("td", { class: "mute" }, r.last_fire ? V.when(r.last_fire) : "Never", r.fires_today ? h("div", { text: r.fires_today + " today" }) : null)));
    });
    root.appendChild(h("div", { style: "overflow-x:auto" }, h("table", { class: "v-table" },
      h("thead", null, h("tr", null, ["Rule", "When", "Then", "State", "Last triggered"].map(function (x) { return h("th", { text: x }); }))), tb)));
  }
  function fires() {
    var root = V.clear($("ws-fires")), f = S.d.fires;
    $("fires-count").textContent = f.length ? f.length + " fires" : "";
    if (!f.length) { root.appendChild(h("p", { class: "v-empty", text: "No rule has fired yet." })); return; }
    root.appendChild(h("ul", { class: "feed" }, f.slice(0, 50).map(function (x) {
      var dayIso = new Date(x.ts).toLocaleDateString("en-CA", { timeZone: "America/New_York" });
      return h("li", null, h("span", { class: "tm", text: V.day(x.ts) }),
        h("div", null, h("div", { class: "ti", text: x.rule_id + " fired at " + V.clock(x.ts) }),
          h("div", { class: "de" }, h("a", { href: "/day/" + dayIso, style: "color:var(--v-focus)", text: "What happened that day" }))));
    })));
  }
  function thesis() {
    var d = S.d, root = V.clear($("ws-thesis"));
    root.appendChild(h("div", { class: "v-agent-voice", text: d.thesis || "No thesis written yet." }));
    if (d.review && d.review.invalidation) root.appendChild(h("p", { style: "font-size:12.5px;margin:8px 0 0" }, h("b", { text: "Invalidation: " }), d.review.invalidation));
    var p = d.position_plan, plan = V.clear($("ws-plan")), bits = [];
    if (p.target_weight) bits.push("target " + V.pct(p.target_weight * 100) + " of equity");
    if (p.target_value) bits.push("target " + V.money(p.target_value, 0));
    if (p.max_weight) bits.push("never above " + V.pct(p.max_weight * 100));
    if (p.max_value) bits.push("never above " + V.money(p.max_value, 0));
    plan.appendChild(h("div", { class: "ink2", style: "font-size:12.5px", text: "Position plan: " + (bits.join(", ") || "none") + "." + (d.review && d.review.cadence ? " Reviewed " + d.review.cadence + "." : "") }));
  }
  function pending() {
    var root = V.clear($("ws-pending")), p = S.d.pending;
    if (!p.length) { root.appendChild(h("p", { class: "v-empty", text: "Nothing pending for this strategy." })); return; }
    root.appendChild(h("ul", { class: "feed" }, p.map(function (x) {
      return h("li", null, h("span", { class: "tm", text: "#" + x.id }),
        h("div", null, h("div", { class: "ti", text: x.kind === "strategy_revision" ? "Revision from " + x.source : x.action + " (" + x.rule_id + ")" }),
          h("div", { class: "de" }, h("a", { href: "/#tab=pending", style: "color:var(--v-focus)", text: "Decide on the Desk" }))));
    })));
  }
  function versions() {
    var root = V.clear($("ws-versions")), v = S.d.versions;
    if (!v.length) { root.appendChild(h("p", { class: "v-empty", text: "No saved versions yet." })); return; }
    root.appendChild(h("ul", { class: "feed" }, v.map(function (x) {
      return h("li", null, h("span", { class: "tm", text: V.day(x.ts) }),
        h("div", null, h("div", { class: "ti" }, h("a", { href: "#", text: x.reason || "Saved", onclick: function (e) { e.preventDefault(); showVersion(x.id); } })),
          h("div", { class: "de", text: V.clock(x.ts) + ", file version " + x.version })));
    })));
  }
  function showVersion(row) {
    V.api("/strategies/" + encodeURIComponent(S.id) + "/versions/" + row).then(function (v) {
      var root = V.clear($("ws-version-diff"));
      root.appendChild(h("div", { style: "font-size:12.5px;font-weight:600;margin-top:6px", text: "Version " + v.version + (v.first ? " (first saved version)" : ": what changed") }));
      var lines = v.first ? v.content.split("\n").map(function (l) { return { text: l, op: " " }; }) : v.diff;
      root.appendChild(h("div", { class: "diff" }, lines.length ? lines.map(function (l) {
        return h("div", { class: l.op === "+" ? "add" : l.op === "-" ? "del" : l.op === "@" ? "op-at" : "", text: l.text });
      }) : h("div", { text: "No change in the file text." })));
    });
  }

  /* ask-the-agent: a compact live chat about this strategy */
  function send() {
    var input = $("ask-input"), text = input.value.trim();
    if (!text || S.live) return;
    $("ask-send").disabled = true;
    V.api("/chat", { body: { text: text, context: { ticker: S.d.ticker, strategy_id: S.id } }, allowError: true }).then(function (r) {
      if (r._status !== 202) { $("ask-send").disabled = false; out("err", r.detail || r.error || "Not sent."); return; }
      input.value = "";
      var steps = h("div", { class: "steps" }, h("div", { class: "step run" }, h("i"), "Thinking"));
      var body = h("div", { style: "white-space:pre-wrap" });
      var box = V.clear($("ask-out"));
      box.appendChild(h("div", { class: "msg-u", style: "margin-bottom:8px", text: text }));
      box.appendChild(h("div", { class: "msg-a" }, steps, body));
      S.live = { id: r.turn_id, steps: steps, body: body, text: "" };
    }).catch(function (e) { $("ask-send").disabled = false; out("err", e.message); });
  }
  function out(kind, text) { V.clear($("ask-out")).appendChild(h("div", { class: "v-flash " + kind, text: text })); }
  function done() { if (S.live) S.live.steps.querySelectorAll(".step.run").forEach(function (s) { s.className = "step done"; }); }
  V.on("chat.tool", function (e) { if (S.live && e.turn_id === S.live.id) { done(); S.live.steps.appendChild(h("div", { class: "step run" }, h("i"), e.name.replace(/_/g, " "))); S.live.text = ""; } });
  V.on("chat.thinking", function (e) { if (S.live && e.turn_id === S.live.id) done(); });
  V.on("chat.delta", function (e) { if (S.live && e.turn_id === S.live.id) { S.live.text += e.text; S.live.body.textContent = S.live.text; } });
  V.on("chat.done", function (e) {
    if (!S.live || e.turn_id !== S.live.id) return;
    done(); var live = S.live; S.live = null; $("ask-send").disabled = false;
    V.api("/chat/history?limit=1").then(function (d) {
      var m = d.messages[d.messages.length - 1];
      if (m && m.html) { V.clear(live.body).appendChild(h("div", { class: "v-md", html: m.html })); live.body.style.whiteSpace = "normal"; }
      live.body.parentNode.appendChild(h("a", { href: "/#tab=chat", style: "color:var(--v-focus);font-size:12.5px", text: "Continue on the Desk" }));
    });
    load();
  });
  V.on("chat.error", function (e) { if (S.live && e.turn_id === S.live.id) { S.live = null; $("ask-send").disabled = false; out("err", "The agent could not answer: " + e.message); } });
  V.on("activity", function () { load(); });
  V.on("reviews", function () { load(); });

  document.addEventListener("DOMContentLoaded", function () {
    S.id = $("ws").getAttribute("data-strategy");
    document.querySelectorAll("#range button").forEach(function (b) {
      b.addEventListener("click", function () {
        document.querySelectorAll("#range button").forEach(function (x) { x.classList.toggle("on", x === b); });
        S.days = +b.getAttribute("data-days"); chart();
      });
    });
    $("ask-form").addEventListener("submit", function (e) { e.preventDefault(); send(); });
    $("ask-input").addEventListener("keydown", function (e) { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } });
    load();
  });
})();
