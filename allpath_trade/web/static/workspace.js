/* The strategy workspace: /strategies/{id}. Data from /api/v1. Editing a
   threshold never writes the strategy: it asks the agent, which proposes a
   normal revision for approval. */
(function () {
  "use strict";
  var V = window.V2, h = V.h, $ = function (id) { return document.getElementById(id); };
  var S = { id: null, d: null, live: null };

  function load() {
    return V.api("/strategies/" + encodeURIComponent(S.id)).then(function (d) {
      S.d = d; d.who_error = S.whoError; S.whoError = null; who(); head(); rules(); fires(); thesis(); pending(); versions(); held();
    }).catch(function (e) { V.clear($("ws-rules")).appendChild(h("p", { class: "flash-err", text: "Could not load this strategy: " + e.message })); });
  }
  function who() { V.clear($("who")).appendChild(V.whoDecides(S.d, function (err) { S.whoError = err; load(); })); }
  /* what is held, and the rules on a scale; the price chart is on the Desk */
  function held() {
    V.api("/positions").then(function (x) {
      S.pos = (x.positions || []).filter(function (p) { return p.ticker === S.d.ticker; })[0] || null; S.held = true; head();
    }).catch(function () {});
  }
  function lane() {
    var d = S.d, price = (S.pos && S.pos.price) || d.price, lv = V.levels(d.rules.filter(function (r) { return r.state !== "disabled"; }), V.cost(S.pos));
    $("ws-chart").href = "/#t=" + encodeURIComponent(d.ticker) + "&s=" + encodeURIComponent(d.id);
    $("ws-levels").hidden = !price || !lv.length;
    if (!$("ws-levels").hidden) V.clear($("ws-lane")).appendChild(V.lane(lv, price));
  }
  function head() {
    var d = S.d, pct = d.price && d.previous_close ? (d.price - d.previous_close) / d.previous_close * 100 : null;
    var p = S.pos, facts = [["Price", h("span", null, V.price(d.price) + " ", V.delta(null, pct))], ["Status", V.cap(d.status)]];
    if (p) facts.push(["Shares", V.qty(p.qty)], ["Value", V.money(p.market_value)], ["Total gain", p.cost_known === false ? h("span", { class: "mute", text: "Cost not known" }) : V.delta(p.total_pl, p.total_pl_pct)]);
    else if (S.held) facts.push(["Shares", "None held"]);
    facts.push(["Nearest rule", V.nearest(V.levels(d.rules, V.cost(S.pos)), d.price) || "None on price"]);
    lane();
    V.clear($("ws-head")).appendChild(h("dl", { class: "facts", style: "margin-top:0" }, facts.map(function (f) { return h("div", null, h("dt", { text: f[0] }), h("dd", null, f[1])); })));
  }
  /* "Change" opens a small field and sends the request to the agent, which
     answers with a proposal to approve. Nothing here writes the strategy. */
  var NAMES = { price: "Price", pnl_pct: "Gain in %", position_weight: "Weight in the account", position_qty: "Shares" };
  function change(r) {
    var t = r.thresholds.filter(function (x) { return x.op !== "=="; });
    if (!t.length) return null;
    var btn = h("button", { type: "button", class: "link s", "aria-expanded": "false", text: "Change" }), form = null;
    btn.addEventListener("click", function () {
      if (form) { form.remove(); form = null; btn.setAttribute("aria-expanded", "false"); return; }
      btn.setAttribute("aria-expanded", "true");
      var pick = t.length > 1 ? h("select", { "aria-label": "Which number" }, t.map(function (x, i) { return h("option", { value: i, text: (NAMES[x.var] || V.words(x.var)) + (x.op.charAt(0) === "<" ? " below " : " above ") + x.value }); })) : null;
      var input = h("input", { type: "number", step: "any", "aria-label": "New number", placeholder: "New number, now " + t[0].value, required: true });
      form = h("form", { class: "change", onsubmit: function (e) {
        e.preventDefault();
        var x = t[pick ? +pick.value : 0], was = x.var + " " + x.op + " " + x.value;
        $("ask-input").value = "In " + S.id + ", rule " + r.id + ": change " + was + " to " + x.var + " " + x.op + " " + input.value + ". Propose it as a revision for me to approve.";
        form.remove(); form = null; btn.setAttribute("aria-expanded", "false");
        $("ws-ask").scrollIntoView({ block: "center" }); send();
      } }, pick, input, h("button", { type: "submit", class: "btn small", text: "Ask the agent" }));
      if (pick) pick.addEventListener("change", function () { input.placeholder = "New number, now " + t[+pick.value].value; });
      btn.closest("li").appendChild(form); input.focus();
    });
    return btn;
  }
  function rules() {
    var root = V.clear($("ws-rules")), d = S.d;
    if (!d.rules.length) { root.appendChild(h("p", { class: "empty", text: "No rules yet. Ask the agent to add one." })); return; }
    root.appendChild(h("ul", { class: "rows" }, d.rules.map(function (r) {
      var rearm = null;
      if (r.state !== "armed") {
        rearm = h("form", { method: "post", action: "/strategies/" + encodeURIComponent(d.id) + "/rules/" + encodeURIComponent(r.id) + "/rearm",
          "data-ask": "Re-arm \"" + V.words(r.id) + "\"?", "data-ask-text": "It can then fire, and place an order, again.", "data-ask-yes": "Re-arm" },
          h("button", { type: "submit", class: "link s", text: "Re-arm" }));
      }
      var how = V.ruleHow(d, r) + (r.rearm_minutes ? ", re-arms after " + r.rearm_minutes + " minutes" : ", fires once");
      return h("li", null,
        h("div", null, V.sentence(r), r.sentence ? h("details", null, h("summary", { text: how }), h("p", null, "Exact rule, " + r.id + ": ", h("code", { text: r.condition }), " → " + r.action)) : h("p", { class: "s mute", text: how })),
        h("div", { class: "r" }, h("div", { class: "st" + (r.state === "triggered" ? " fired" : ""), text: V.ruleState(d, r) }),
          r.last_fire ? h("div", { class: "s mute", text: "Last triggered " + V.when(r.last_fire) + (r.fires_today > 1 ? ", " + r.fires_today + " today" : "") }) : null, h("div", { class: "row", style: "justify-content:flex-end" }, rearm, change(r))));
    })));
  }
  function fires() {
    var root = V.clear($("ws-fires")), f = S.d.fires;
    $("fires-count").textContent = f.length ? String(f.length) : "";
    if (!f.length) { root.appendChild(h("p", { class: "empty", text: "No rule has fired yet." })); return; }
    root.appendChild(h("ul", { class: "rows" }, f.slice(0, 50).map(function (x) {
      var dayIso = new Date(x.ts).toLocaleDateString("en-CA", { timeZone: "America/New_York" });
      return h("li", null, h("div", { text: V.words(x.rule_id) }), h("a", { class: "s", href: "/day/" + dayIso, title: "What happened that day", text: V.day(x.ts) + ", " + V.clock(x.ts) }));
    })));
  }
  function thesis() {
    var d = S.d, root = V.clear($("ws-thesis")), inv = d.review && d.review.invalidation;
    root.appendChild(h("p", { class: "prose pre", text: d.thesis || "No thesis written yet." }));
    if (inv && (d.thesis || "").indexOf(inv) < 0) root.appendChild(h("p", { class: "prose", style: "margin-top:8px" }, h("b", { text: "What would change this: " }), inv));
    var p = d.position_plan, plan = V.clear($("ws-plan")), bits = [];
    if (p.target_weight) bits.push("target " + V.pct(p.target_weight * 100) + " of the account");
    if (p.target_value) bits.push("target " + V.money(p.target_value, 0));
    if (p.max_weight) bits.push("never above " + V.pct(p.max_weight * 100));
    if (p.max_value) bits.push("never above " + V.money(p.max_value, 0));
    plan.textContent = "Position plan: " + (bits.join(", ") || "none") + "." + (d.review && d.review.cadence ? " Reviewed " + d.review.cadence + "." : "");
  }
  function pending() {
    var root = V.clear($("ws-pending")), p = S.d.pending;
    p.forEach(function (x) {
      root.appendChild(h("a", { class: "card-row", href: "/reviews#review-" + x.id },
        h("span", { class: "t", text: x.cannot_apply ? "A proposed change can no longer be applied. It has to be proposed again." : x.kind === "strategy_revision" ? "A change to this strategy waits for you" : "An order waits for you: " + String(x.action).replace(/\$(\d{4,})/g, function (_, n) { return "$" + Number(n).toLocaleString("en-US"); }) }), h("span", { class: "w", text: x.cannot_apply ? "Read or reject it" : "Decide" })));
    });
  }
  function versions() {
    var root = V.clear($("ws-versions")), v = S.d.versions;
    if (!v.length) { root.appendChild(h("p", { class: "empty", text: "No saved versions yet." })); return; }
    root.appendChild(h("ul", { class: "rows" }, v.map(function (x) {
      return h("li", null, h("div", null, h("button", { type: "button", class: "link", style: "text-align:left;justify-content:flex-start;padding:0", text: x.say || "Saved", onclick: function () { showVersion(x); } })),
        h("div", { class: "r s mute", title: V.clock(x.ts), text: x.same_version ? V.day(x.ts) + ", " + V.clock(x.ts) : "Version " + x.version + ", " + V.day(x.ts) }));
    })));
  }
  function showVersion(x) {
    V.api("/strategies/" + encodeURIComponent(S.id) + "/versions/" + x.id).then(function (v) {
      var root = V.clear($("ws-version-diff"));
      root.appendChild(h("h3", { style: "margin:10px 0 6px", text: (x.same_version ? (x.say || "Saved") + ", " + V.day(x.ts) : "Version " + v.version) + (v.first ? " (first saved version)" : ": what changed") }));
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
      box.appendChild(h("div", { class: "msg-u", text: text }));
      box.appendChild(h("div", { class: "msg-a" }, steps, body));
      S.live = { id: r.turn_id, steps: steps, body: body, text: "" };
    }).catch(function (e) { $("ask-send").disabled = false; out("err", e.message); });
  }
  function out(kind, text) { V.clear($("ask-out")).appendChild(h("div", { class: "flash-" + kind, text: text })); }
  function done() { if (S.live) S.live.steps.querySelectorAll(".step.run").forEach(function (s) { s.className = "step done"; }); }
  V.on("chat.tool", function (e) { if (S.live && e.turn_id === S.live.id) { done(); S.live.steps.appendChild(h("div", { class: "step run" }, h("i"), e.name.replace(/_/g, " "))); S.live.text = ""; } });
  V.on("chat.thinking", function (e) { if (S.live && e.turn_id === S.live.id) done(); });
  V.on("chat.delta", function (e) { if (S.live && e.turn_id === S.live.id) { S.live.text += e.text; S.live.body.textContent = S.live.text; } });
  V.on("chat.done", function (e) {
    if (!S.live || e.turn_id !== S.live.id) return;
    done(); var live = S.live; S.live = null; $("ask-send").disabled = false;
    V.api("/chat/history?limit=1").then(function (d) {
      var m = d.messages[d.messages.length - 1];
      if (m && m.html) { V.clear(live.body).appendChild(h("div", { class: "md", html: m.html })); live.body.style.whiteSpace = "normal"; }
      live.body.parentNode.appendChild(h("a", { href: "/#tab=chat", class: "s", text: "Continue on the Desk" }));
    });
    load();
  });
  V.on("chat.error", function (e) { if (S.live && e.turn_id === S.live.id) { S.live = null; $("ask-send").disabled = false; out("err", "The agent could not answer: " + e.message); } });
  V.on("activity", function () { load(); });
  V.on("reviews", function () { load(); });

  document.addEventListener("DOMContentLoaded", function () {
    S.id = $("ws").getAttribute("data-strategy");
    $("ask-form").addEventListener("submit", function (e) { e.preventDefault(); send(); });
    $("ask-input").addEventListener("keydown", function (e) { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } });
    load();
  });
})();
