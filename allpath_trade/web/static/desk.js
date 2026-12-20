/* The Desk (V2 home). Draws everything from /api/v1 and keeps it live from
   /api/v1/stream. Approve/Reject post to the existing /reviews endpoints. */
(function () {
  "use strict";
  var V = window.V2, h = V.h;
  var S = { ticker: null, strategy: null, days: 180, snap: null, strategies: [], detail: null,
            reviews: [], pendingIds: "", live: null, busy: false, ctxOn: true, ctxShare: false };
  var $ = function (id) { return document.getElementById(id); };

  var AUTH_WORDS = { confirm: "You approve each order", auto: "Orders run without asking",
                     notify: "Alerts only, no orders" };

  /* ---- selection, persisted in the URL hash ---------------------------- */
  function readHash() {
    var q = new URLSearchParams(location.hash.slice(1));
    if (q.get("t")) S.ticker = q.get("t").toUpperCase();
    if (q.get("s")) S.strategy = q.get("s");
    if (q.get("tab")) setTab(q.get("tab"), true);
  }
  function writeHash() {
    var q = new URLSearchParams();
    if (S.ticker) q.set("t", S.ticker);
    if (S.strategy) q.set("s", S.strategy);
    var tab = $("desk").getAttribute("data-tab");
    if (tab && tab !== "chart") q.set("tab", tab);
    history.replaceState(null, "", "#" + q.toString());
  }
  function select(ticker, strategy) {
    var changed = ticker !== S.ticker || strategy !== S.strategy;
    S.ticker = ticker; S.strategy = strategy || null;
    writeHash();
    if (changed) { renderBook(); loadFocus(); renderCtx(); }
  }
  function setTab(tab, silent) {
    $("desk").setAttribute("data-tab", tab);
    document.querySelectorAll("[data-tabbtn]").forEach(function (b) {
      var on = b.getAttribute("data-tabbtn") === tab;
      b.classList.toggle("on", on); b.setAttribute("aria-pressed", on ? "true" : "false");
    });
    if (!silent) { writeHash(); window.scrollTo(0, 0); }
    if (tab === "chart" && $("chart")._data) V.chart($("chart"), $("chart")._data);
    if (tab === "chat") {
      scrollChat();
      if (isPhone()) fitPhoneChat();
    }
  }

  /* ---- portfolio strip -------------------------------------------------- */
  function renderStrip(p) {
    S.snap = p;
    $("s-equity").textContent = V.money(p.equity);
    var day = $("s-day");
    day.textContent = p.day_pl === null ? "—" : V.signedMoney(p.day_pl) + (p.day_pl_pct !== null ? "  " + V.pct(p.day_pl_pct, true) : "");
    day.className = "v v-num " + V.tone(p.day_pl);
    $("s-cash").textContent = V.money(p.cash);
    $("s-bp").textContent = V.money(p.buying_power);
    var sen = $("s-sentinel");
    var parts = [];
    document.querySelector("#strip .big .k").textContent = p.practice ? "Practice equity" : "Equity";
    if (p.practice) parts.push("Practice account: virtual money, orders fill at the latest quote");
    if (p.broker_error) parts.push(p.broker_error);
    if (p.sentinel) parts.push(p.sentinel.text);
    parts.push(p.market_open ? "Market open" : "Market closed");
    sen.textContent = parts.map(function (x) { return x.replace(/[.\s]+$/, ""); }).join(". ") + ".";
    sen.style.color = (p.broker_error || (p.sentinel && p.sentinel.warn)) ? "var(--v-you-ink)" : "";
  }

  /* ---- the book: positions and strategies in one list -------------------- */
  function bookItems() {
    var byT = {}, order = [];
    function slot(t) { if (!byT[t]) { byT[t] = { ticker: t, pos: null, strats: [] }; order.push(t); } return byT[t]; }
    ((S.snap && S.snap.positions) || []).forEach(function (p) { slot(p.ticker).pos = p; });
    S.strategies.forEach(function (s) { if (s.status !== "archived") slot(s.ticker).strats.push(s); });
    return order.map(function (t) { return byT[t]; });
  }
  function quoteFor(t) {
    var it = bookItems().filter(function (x) { return x.ticker === t; })[0];
    if (it && it.pos) return { price: it.pos.price, pct: it.pos.day_change_pct };
    var s = S.strategies.filter(function (x) { return x.ticker === t; })[0];
    return s ? { price: s.price, pct: s.day_change_pct } : { price: null, pct: null };
  }
  function renderBook() {
    var root = V.clear($("book"));
    var items = bookItems();
    if (!items.length) { root.appendChild(h("p", { class: "v-empty", text: "Nothing here yet. Tell the agent, on the right, which stock you are thinking about and why. It will write a plan for you to approve." })); return; }
    var held = items.filter(function (i) { return i.pos; }), watch = items.filter(function (i) { return !i.pos; });
    [["Holdings", held], ["Watching", watch]].forEach(function (g) {
      if (!g[1].length) return;
      root.appendChild(h("div", { class: "book-group", text: g[0] }));
      var ul = h("ul", { class: "book-list" });
      g[1].forEach(function (it) { ul.appendChild(bookRow(it)); });
      root.appendChild(ul);
    });
  }
  function bookRow(it) {
    var s = it.strats[0] || null, q = quoteFor(it.ticker);
    var flag = it.strats.some(function (x) { return x.pending_count || (x.triggered_rules || []).length; });
    var sub = s ? s.name.replace(/^[A-Z.]+\s+-\s+/, "") : "No strategy";
    if (it.strats.length > 1) sub += " (+" + (it.strats.length - 1) + ")";
    if (s && s.status !== "active") sub = s.status.charAt(0).toUpperCase() + s.status.slice(1) + ": " + sub;
    var sel = it.ticker === S.ticker;
    var li = h("li", { class: "book-item" + (sel ? " sel" : ""), tabindex: 0, role: "button",
      "aria-pressed": sel ? "true" : "false", "aria-label": it.ticker + (s ? ", " + s.name : ""),
      onclick: function () { select(it.ticker, s ? s.id : null); if (isPhone()) setTab("chart"); },
      onkeydown: function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); li.click(); } } },
      h("span", { class: "t" }, it.ticker, flag ? h("span", { class: "flag", title: "Needs you: a rule fired or something is waiting under Action needed" }) : null),
      h("span", { class: "p v-num", text: V.price(q.price) }),
      h("span", { class: "s", text: sub, title: s ? s.name : "" }),
      h("span", { class: "d v-num " + V.tone(q.pct), text: V.pct(q.pct, true) }));
    if (it.pos || (s && s.target_weight_pct)) {
      var w = it.pos ? it.pos.weight_pct : 0, target = s ? s.target_weight_pct : null;
      var scale = Math.max(15, (target || 0) * 1.4, w || 0);
      var bar = h("span", { class: "weightbar", title: "Weight " + V.pct(w) + (target ? ", target " + V.pct(target) : "") },
        h("i", { style: "width:" + Math.min(100, (w || 0) / scale * 100) + "%" }),
        target ? h("b", { style: "left:" + Math.min(99, target / scale * 100) + "%" }) : null);
      li.appendChild(bar);
      li.appendChild(h("span", { class: "s", style: "grid-column:1/-1;font-size:11.5px",
        text: (it.pos ? V.pct(w) + " of equity" : "Not held") + (target ? ", target " + V.pct(target) : "") }));
    }
    return li;
  }

  /* ---- focus: chart + rules -------------------------------------------- */
  function loadFocus() {
    var focus = document.querySelector('[data-pane="chart"]');
    focus.classList.toggle("is-empty", !S.ticker);
    if (!S.ticker) {
      V.clear($("chart")); V.clear($("legend")); V.clear($("rules")); V.clear($("thesis"));
      renderEmpty();
      return;
    }
    var t = S.ticker;
    V.api("/chart/" + encodeURIComponent(t) + "?days=" + S.days + (S.strategy ? "&strategy_id=" + encodeURIComponent(S.strategy) : ""))
      .then(function (c) {
        if (t !== S.ticker) return;
        V.chart($("chart"), c); V.legend($("legend"), c);
        $("chart-note").textContent = c.error ? "Some overlays could not be drawn." : "";
        S.chartData = c; renderHead();
      }).catch(function (e) { V.clear($("chart")).appendChild(h("p", { class: "v-empty", text: "Chart unavailable: " + e.message })); });
    if (S.strategy) {
      V.api("/strategies/" + encodeURIComponent(S.strategy)).then(function (d) {
        if (d.id !== S.strategy) return; S.detail = d; renderHead(); renderRules();
      }).catch(function () { S.detail = null; renderHead(); renderRules(); });
    } else { S.detail = null; renderHead(); renderRules(); }
  }
  /* No positions and no strategies: say what to do first instead of an
     empty chart frame. The example prompts fill the chat box; the owner
     sends them. */
  var EXAMPLES = ["I'm new to this. Where should I start?",
                  "Help me write a simple plan for a broad index fund.",
                  "Which well-known stock could I watch first, and why?"];
  function fillChat(text) {
    if (isPhone()) setTab("chat");
    var input = $("chat-input"); input.value = text; autosize(); input.focus();
  }
  function renderEmpty() {
    var root = V.clear($("focus-head"));
    var setupOpen = S.onboarding && S.onboarding.show && !S.onboarding.required_all_done;
    root.appendChild(h("div", { class: "desk-empty" },
      h("h1", { text: "Nothing to show yet" }),
      h("p", { class: "name", text: "This account holds no stocks and has no strategies. A strategy is a short written plan for one stock: why you would own it, and what to do when the price moves. Your advisor drafts it with you; nothing happens until you approve it." }),
      h("ol", { class: "first-steps" },
        setupOpen ? h("li", null, h("b", { text: "Finish setting up. " }), "The list above shows what is left.") : null,
        h("li", null, h("b", { text: "Talk to your advisor. " }), isPhone() ? "Open the Agent tab below." : "The chat is on the right."),
        h("li", null, h("b", { text: "Approve its first draft. " }), "It shows up under Action needed.")),
      h("div", { class: "examples" }, h("div", { class: "mute", style: "font-size:12px", text: "Or start with one of these:" }),
        EXAMPLES.map(function (x) { return h("button", { type: "button", class: "v-btn ghost small", text: x, onclick: function () { fillChat(x); } }); }))));
  }
  function renderHead() {
    var root = V.clear($("focus-head")), q = quoteFor(S.ticker), d = S.detail;
    var price = (S.chartData && S.chartData.price) || q.price, pc = S.chartData && S.chartData.previous_close;
    var pct = price && pc ? (price - pc) / pc * 100 : q.pct;
    var pos = ((S.snap && S.snap.positions) || []).filter(function (p) { return p.ticker === S.ticker; })[0];
    root.appendChild(h("div", null,
      h("div", { style: "display:flex;gap:10px;align-items:baseline;flex-wrap:wrap" },
        h("h1", { text: S.ticker }), h("span", { class: "px v-num", text: V.price(price) }),
        h("span", { class: "v-num " + V.tone(pct), text: V.pct(pct, true) + " today" })),
      h("div", { class: "name", text: d ? d.name : "No strategy for this ticker" })));
    root.appendChild(h("span", { class: "grow" }));
    var chips = h("div", { style: "display:flex;gap:6px;flex-wrap:wrap;align-items:center" });
    if (d) {
      chips.appendChild(h("span", { class: "v-chip" + (d.status === "active" ? " up" : ""), text: d.status.charAt(0).toUpperCase() + d.status.slice(1) }));
      chips.appendChild(h("span", { class: "v-chip" + (d.authorization === "auto" ? " you" : ""), text: AUTH_WORDS[d.authorization] || d.authorization }));
      if (d.pending.length) chips.appendChild(h("span", { class: "v-chip you", text: "Action needed: " + d.pending.length }));
    }
    root.appendChild(chips);
    if (pos) {
      root.appendChild(h("div", { class: "ink2", style: "flex-basis:100%;font-size:12.5px" },
        V.qty(pos.qty) + " shares at " + V.price(pos.avg_entry_price) + " average. ",
        h("span", { class: V.tone(pos.unrealized_pl), text: V.signedMoney(pos.unrealized_pl) + " (" + V.pct(pos.unrealized_pl_pct, true) + ")" }),
        " unrealized. " + V.pct(pos.weight_pct) + " of equity" + (d && d.position_plan.target_weight ? ", target " + V.pct(d.position_plan.target_weight * 100) : "") + "."));
    }
    $("ws-link").href = d ? "/strategies/" + encodeURIComponent(d.id) : "/strategies";
    $("ws-link").textContent = d ? "Open the strategy" : "All strategies";
  }
  function renderRules() {
    var root = V.clear($("rules")), d = S.detail;
    $("rules-title").textContent = d ? "Rules" : "Rules";
    if (!d) { root.appendChild(h("p", { class: "v-empty", text: "You have no strategy for " + S.ticker + " yet. Ask the agent to draft one." })); V.clear($("thesis")); return; }
    if (!d.rules.length) { root.appendChild(h("p", { class: "v-empty", text: "This strategy has no rules yet." })); }
    else {
      var tb = h("tbody");
      d.rules.forEach(function (r) {
        tb.appendChild(h("tr", null,
          h("td", null, h("b", { text: r.id }), h("div", { class: "mute", style: "font-size:11.5px", title: r.type === "hard" ? "Precise term: hard rule. When this becomes true the action goes straight to the approval step; no AI model is asked." : "Precise term: soft rule. When this becomes true the agent first gives its view, then the action goes to the approval step.", text: r.type === "hard" ? "Acts directly" : "Agent reviews first" })),
          h("td", null, h("span", { class: "v-code", text: r.condition })),
          h("td", { text: r.action }),
          h("td", null, h("span", { class: "rule-state " + r.state, text: r.state })),
          h("td", { class: "mute", text: r.last_fire ? V.when(r.last_fire) : "Never" })));
      });
      root.appendChild(h("div", { class: "table-scroll" }, h("table", { class: "v-table" },
        h("thead", null, h("tr", null, ["Rule", "When", "Then", "State", "Last triggered"].map(function (x) { return h("th", { text: x }); }))), tb)));
    }
    var th = V.clear($("thesis"));
    if (d.thesis) th.appendChild(h("div", { class: "v-agent-voice" }, h("div", { class: "who", text: "Thesis" }), h("div", { text: d.thesis })));
  }

  /* ---- action needed queue --------------------------------------------- */
  function title(r) {
    if (r.compact && r.compact.title) return r.compact.title;
    if (r.kind === "strategy_revision") return (r.is_new ? "New strategy " : "Change ") + r.strategy_id;
    if (r.kind === "shadow_edit") return r.action;
    var it = r.intent || {};
    if (r.kind === "order" && it.side) {
      var size = it.notional ? V.money(+it.notional, 0) : V.qty(it.qty) + " sh";
      return (it.side === "buy" ? "Buy " : "Sell ") + size + " " + r.ticker;
    }
    return r.action + " " + r.ticker;
  }
  var SOURCE = { sentinel: "Rule fired", reflection: "Nightly review", chat: "From chat" };
  /* Order cards, paused orders and plan edits are numbered separately: say which. */
  var KIND_WORD = { order: "Order card", option_order: "Option order card",
                    strategy_revision: "Strategy draft", shadow_edit: "Ledger change" };
  var PLAN_TONE = { fits: "fits", stretches: "stretches", breaks: "breaks" };
  /* An order paused for a second look (IMPULSE_GUARD): it is not queued;
     the owner confirms it (an order card is then created) or drops it. */
  var COOLOFF_NOTICE = { order_made: "Order card created. Approve or reject it below.",
                         dropped: "Dropped. No order card was made.",
                         gone: "That paused order is no longer open.",
                         order_failed: "No order card was made: the paused order could not be read.",
                         queue_failed: "No order card was made: something went wrong. The paused order is still open, so you can try again.",
                         not_queued: "No order card was made: the order was refused. The paused order is still open, so you can try again; the chat says why." };
  var COOLOFF_BAD = { order_failed: 1, queue_failed: 1, not_queued: 1 };
  function cooloffCard(k) {
    var what = (k.side === "buy" ? "Buy " : "Sell ") + (k.size_label ? k.size_label + " " : "") + k.ticker;
    var c = h("article", { class: "card-you cooloff", "aria-label": "Paused: " + what },
      h("div", { class: "top" }, h("b", { text: what }), h("span", { class: "grow" }),
        h("span", { class: "mute", style: "font-size:11.5px", text: "Paused order " + k.id + ", " + V.when(k.ts) })),
      h("div", { class: "plan-line breaks", text: "Paused for a second look, so no order card was made yet. Why it paused:" }),
      h("ul", { class: "cooloff-why" }, (k.shown || []).map(function (x) { return h("li", { text: x }); })),
      /* The reasons first, then the safety limits, with the link said once. */
      k.safety_head ? h("div", { class: "warnline safety-block" }, k.safety_head + " Make it smaller, or ",
        h("a", { href: "/settings#brokerage", text: "see your safety limits in Settings" }), ".")
        : k.safety ? h("div", { class: "warnline safety-block", text: k.safety }) : null);
    var yes = h("button", { type: "button", class: "v-btn small", text: "I still want it" });
    var no = h("button", { type: "button", class: "v-btn ghost small", text: "Drop it" });
    function act(url, btn) {
      yes.disabled = no.disabled = true; btn.textContent = "Working…";
      V.resolveReview(url).then(function (res) {
        flash(res.error || COOLOFF_BAD[res.notice] ? "err" : "ok", COOLOFF_NOTICE[res.notice] || res.error || "Done.");
        loadQueue(); loadPlan();
      }).catch(function (e) { flash("err", "Could not reach the server: " + e.message); yes.disabled = no.disabled = false; });
    }
    /* ?from=desk: the chat note then says where the owner pressed it. */
    yes.addEventListener("click", function () { act(k.actions.confirm.url + "?from=desk", yes); });
    no.addEventListener("click", function () { act(k.actions.drop.url + "?from=desk", no); });
    c.appendChild(h("div", { class: "acts" }, yes, no,
      h("span", { class: "mute", style: "font-size:11.5px", text: "Confirming creates the order card; you still approve it." })));
    return c;
  }
  function card(r) {
    var c = h("article", { class: "card-you", "aria-label": title(r) });
    c.appendChild(h("div", { class: "top" },
      h("b", { text: title(r) }), h("span", { class: "grow" }),
      h("span", { class: "mute", style: "font-size:11.5px", text: (KIND_WORD[r.kind] || "Item") + " " + r.id + " · " + (SOURCE[r.source] || r.source) + ", " + V.when(r.ts) })));
    var meta = [];
    if (r.strategy_id) meta.push(r.strategy_id + (r.rule_id && r.kind === "order" ? " / " + r.rule_id : ""));
    if (meta.length) c.appendChild(h("div", { class: "mute", style: "font-size:12px" },
      h("a", { href: "#", text: meta[0], onclick: function (e) { e.preventDefault(); select(r.ticker, r.strategy_id); if (isPhone()) setTab("chart"); } })));
    var pc = r.price_context;
    if (pc) {
      var facts = h("div", { class: "facts" });
      if (pc.trigger_price) facts.appendChild(h("span", { text: "Triggered at " + V.price(pc.trigger_price) }));
      if (pc.current_price) facts.appendChild(h("span", { class: "v-num" }, "Now " + V.price(pc.current_price) + " ",
        h("span", { class: V.tone(pc.day_change_pct), text: V.pct(pc.day_change_pct, true) })));
      if (pc.deviation_pct !== null && pc.deviation_pct !== undefined) facts.appendChild(h("span", { text: V.pct(pc.deviation_pct, true) + " since trigger" }));
      if (pc.est_shares) facts.appendChild(h("span", { text: "About " + V.qty(Math.round(pc.est_shares * 100) / 100) + " shares" }));
      c.appendChild(facts);
    }
    if (r.condition && r.kind === "order") {
      /* Plain words when the server could read the rule with certainty
         (rule_words.py); the exact rule folds out. Else the exact rule. */
      if (r.condition_words) c.appendChild(h("div", { class: "mute", style: "font-size:11.5px" },
        "When " + r.condition_words + " ",
        h("details", { class: "exact-rule" }, h("summary", { text: "exact rule" }), h("code", { class: "v-code", text: r.condition }))));
      else c.appendChild(h("div", { class: "mute v-code", style: "font-size:11.5px", text: "When " + r.condition }));
    }
    // V2 integration: present only for an account with PLAN_PROFILE / IMPULSE_GUARD on.
    if (r.plan_check_line) c.appendChild(h("div", { class: "plan-line " + (PLAN_TONE[r.plan_check_verdict] || ""), text: r.plan_check_line }));
    if (r.cooloff_note) c.appendChild(h("div", { class: "warnline", text: r.cooloff_note }));
    var brief = r.decision_brief || [];
    var why = r.compact ? r.compact.why : "", risk = r.compact ? r.compact.risk : "";
    var analysis = r.agent_analysis && !r.analysis_unparseable ? r.agent_analysis : null;
    var voice = h("div", { class: "v-agent-voice why" });
    if (brief.length) brief.forEach(function (b) { voice.appendChild(h("div", null, h("b", { text: b[0] + ": " }), b[1])); });
    else if (why || risk) { if (why) voice.appendChild(h("div", { text: why })); if (risk) voice.appendChild(h("div", null, h("b", { text: "Risk: " }), risk)); }
    else if (analysis) {
      voice.appendChild(h("div", { class: "who", text: "Agent recommends " + (analysis.recommendation || "no view") }));
      if (analysis.reasoning) voice.appendChild(h("div", { text: analysis.reasoning }));
    } else if (r.kind === "strategy_revision" && r.snapshot && r.snapshot.rationale) voice.appendChild(h("div", { text: r.snapshot.rationale }));
    else if (r.analysis_unparseable) voice.appendChild(h("div", { text: "The agent's analysis could not be read. Decide from the facts above." }));
    if (voice.childNodes.length) c.appendChild(voice);
    if (r.compact && r.compact.changes && r.compact.changes.length) {
      c.appendChild(h("ul", { style: "margin:4px 0;padding-left:18px;font-size:12.5px" },
        r.compact.changes.map(function (x) { return h("li", { text: typeof x === "string" ? x : (x.text || JSON.stringify(x)) }); })));
    }
    [[r.stop_warning, r.stop_warning], [r.auth_becomes_auto, "Approving this lets the strategy place orders without asking you."],
     [r.status_regresses, "Approving this takes the strategy out of active."],
     [r.lands_as_draft, "This lands as a draft: activate it afterwards to start monitoring."],
     [r.hold_reason, r.hold_reason], [r.revision_diff && r.revision_diff.stale, "The strategy file changed since this was proposed; approving will fail re-validation."]]
      .forEach(function (w) { if (w[0]) c.appendChild(h("div", { class: "warnline", text: w[1] })); });
    if (r.actions) {
      var note = h("input", { type: "text", placeholder: "Reason (optional, for reject)", "aria-label": "Reject reason" });
      var ok = h("button", { type: "button", class: "v-btn go small", text: "Approve" });
      var no = h("button", { type: "button", class: "v-btn stop small", text: "Reject" });
      function act(url, n, btn) {
        ok.disabled = no.disabled = true; btn.textContent = "Working…";
        V.resolveReview(url, n).then(function (res) {
          flash(res.error ? "err" : "ok", res.error || res.notice || ((btn === no ? "Rejected: " : "Done: ") + title(r)), res.error ? null : res.next);
          loadQueue(); loadStrategies(); if (r.ticker === S.ticker) loadFocus();
        }).catch(function (e) { flash("err", "Could not reach the server: " + e.message); ok.disabled = no.disabled = false; });
      }
      ok.addEventListener("click", function () { act(r.actions.approve.url, undefined, ok); });
      no.addEventListener("click", function () { act(r.actions.reject.url, note.value, no); });
      /* The stored risk pre-check says the safety limits would stop it:
         say so before Approve, with the way forward (safety_words.py). */
      var sb = r.safety_block;
      if (sb) {
        c.appendChild(h("div", { class: "warnline safety-block", text: sb.text }));
        c.appendChild(h("div", { class: "mute", style: "font-size:12px" },
          "Approving would not place it. Make the order smaller (ask the agent), or ",
          h("a", { href: sb.settings_href, text: "see your safety limits in Settings" }), "."));
        ok.textContent = "Approve anyway";
        ok.className = "v-btn ghost small";
      }
      c.appendChild(h("div", { class: "acts" }, ok, no, note));
    }
    if (r.revision_diff && r.revision_diff.rows) {
      var lines = [];
      r.revision_diff.rows.forEach(function (row) {
        if (row.kind === "none") { lines.push(h("div", { text: row.text })); return; }
        if (row.kind !== "row") { lines.push(h("div", { class: "op-at", text: row.text || "…" })); return; }
        if (row.ctx) { lines.push(h("div", { text: "  " + row.left.text })); return; }
        if (row.left && row.left.cls === "del") lines.push(h("div", { class: "del", text: "- " + row.left.text }));
        if (row.right && row.right.cls === "add") lines.push(h("div", { class: "add", text: "+ " + row.right.text }));
      });
      c.appendChild(h("details", null, h("summary", { text: "See the exact change" }), h("div", { class: "diff" }, lines)));
    }
    return c;
  }
  function flash(kind, text, next) {
    var f = V.clear($("q-flash"));
    var box = h("div", { class: "v-flash " + kind, style: "margin:0 10px 8px", role: "status", text: text });
    /* A strategy draft just approved: the next step is its page (Activate). */
    if (next && /^\/strategies\/[A-Za-z0-9][A-Za-z0-9_-]*$/.test(next)) box.appendChild(h("span", null, " ", h("a", { href: next, text: "Open its strategy page" })));
    f.appendChild(box);
    clearTimeout(flash._t); flash._t = setTimeout(function () { V.clear(f); }, 9000);
  }
  function loadQueue() {
    return V.api("/reviews").then(function (d) {
      S.reviews = d.reviews; S.pendingIds = d.reviews.map(function (r) { return r.id; }).join(",");
      var root = V.clear($("queue"));
      var paused = d.cooloffs || [], n = d.count + paused.length;
      S.paused = paused.length;
      $("q-count").textContent = n ? String(n) : "";
      $("queue-panel").classList.toggle("empty-q", !n);
      if (!n) { root.appendChild(h("p", { class: "v-empty", text: "Nothing needs you right now. When the agent proposes an order or a change to a strategy, it shows up here. Nothing happens until you approve it." })); return; }
      paused.forEach(function (k) { root.appendChild(cooloffCard(k)); });
      d.reviews.forEach(function (r) { root.appendChild(card(r)); });
    }).catch(function (e) { V.clear($("queue")).appendChild(h("p", { class: "v-flash err", text: "Could not load Action needed: " + e.message })); });
  }

  /* ---- chat ------------------------------------------------------------- */
  function scrollChat() { var l = $("chat-log"); l.scrollTop = l.scrollHeight; }
  function renderCtx() {
    var root = V.clear($("chat-ctx"));
    if (!S.ticker || !S.ctxShare) return;  // the server ignores context for this account
    if (S.ctxOn) {
      root.appendChild(h("span", { text: "The agent sees you are looking at" }));
      root.appendChild(h("span", { class: "v-chip agent", text: S.ticker + (S.strategy ? ", " + S.strategy : "") }));
      root.appendChild(h("button", { type: "button", class: "v-btn ghost small", text: "Don't share", onclick: function () { S.ctxOn = false; renderCtx(); } }));
    } else {
      root.appendChild(h("button", { type: "button", class: "v-btn ghost small", text: "Share " + S.ticker + " with the agent", onclick: function () { S.ctxOn = true; renderCtx(); } }));
    }
  }
  function msgEl(m) {
    if (m.role === "user") return h("div", { class: "msg-u" }, m.text,
      m.context && m.context.ticker ? h("span", { class: "ctx", text: "while viewing " + m.context.ticker }) : null);
    if (m.role === "system") return h("div", { class: "msg-s", text: m.text });
    var el = h("div", { class: "msg-a v-md" + (m.interim ? " interim" : "") });
    if (m.tools && m.tools.length) el.appendChild(h("div", { class: "steps" }, m.tools.map(function (t) { return h("div", { class: "step done" }, h("i"), t.replace(/_/g, " ")); })));
    el.appendChild(h("div", { html: m.html || null, text: m.html ? null : m.text }));
    return el;
  }
  function loadChat() {
    return V.api("/chat/history?limit=60").then(function (d) {
      var log = V.clear($("chat-log"));
      S.ctxShare = d.context_sharing === true; renderCtx();
      if (d.llm_error) log.appendChild(h("div", { class: "v-flash err", title: d.llm_error, text: "The agent has no AI model to think with yet. Connect one in Setup, step 1, or in Settings." }));
      if (!d.messages.length && !d.llm_error) log.appendChild(h("p", { class: "v-empty", text: "This is your advisor. Ask it anything: about a stock you are thinking about, what you hold, or why it proposed something." }));
      d.messages.forEach(function (m) { log.appendChild(msgEl(m)); });
      var pr = V.clear($("chat-prompts"));
      (d.demo_prompts || []).forEach(function (p) {
        pr.appendChild(h("button", { type: "button", text: p, onclick: function () { $("chat-input").value = p; send(); } }));
      });
      S.live = null;
      if (d.in_flight) startLive({ turn_id: d.in_flight.id, text: d.in_flight.text }, true);
      scrollChat();
      if (isPhone()) fitPhoneChat();
    });
  }
  function startLive(ev, fromHistory) {
    if (S.live && S.live.id === ev.turn_id) return;
    var log = $("chat-log");
    var empty = log.querySelector(".v-empty"); if (empty) empty.remove();
    if (!fromHistory || !S.live) {
      if (!S.pendingUser || S.pendingUser !== ev.turn_id) log.appendChild(h("div", { class: "msg-u", text: ev.text }));
    }
    var steps = h("div", { class: "steps" }), body = h("div", { style: "white-space:pre-wrap" });
    var wrap = h("div", { class: "msg-a" }, steps, body);
    steps.appendChild(h("div", { class: "step run" }, h("i"), "Thinking"));
    log.appendChild(wrap);
    S.live = { id: ev.turn_id, steps: steps, body: body, text: "" };
    setBusy(true); scrollChat();
  }
  function setBusy(b) {
    S.busy = b; $("chat-send").disabled = b;
    $("chat-send").textContent = b ? "Answering…" : "Send";
  }
  function markStepsDone() { if (S.live) S.live.steps.querySelectorAll(".step.run").forEach(function (s) { s.className = "step done"; }); }
  function send() {
    var input = $("chat-input"), text = input.value.trim();
    if (!text || S.busy) return;
    var body = { text: text };
    if (S.ctxShare && S.ctxOn && S.ticker) body.context = { ticker: S.ticker, strategy_id: S.strategy };
    setBusy(true);
    V.api("/chat", { body: body, allowError: true }).then(function (r) {
      if (r._status === 202) {
        input.value = ""; autosize();
        if (!(S.live && S.live.id === r.turn_id)) {  // the stream may have beaten us here
          S.pendingUser = r.turn_id;
          $("chat-log").appendChild(h("div", { class: "msg-u" }, text, body.context ? h("span", { class: "ctx", text: "while viewing " + body.context.ticker }) : null));
          startLive({ turn_id: r.turn_id, text: text }, false);
        }
        // If the stream is down, fall back to polling for the answer.
        if (!document.getElementById("v-live").classList.contains("on")) pollUntilDone();
      } else {
        setBusy(false);
        flashChat(r.detail || r.error || "The message was not sent.");
      }
    }).catch(function (e) { setBusy(false); flashChat("The message was not sent: " + e.message); });
  }
  function pollUntilDone() {
    var tries = 0;
    (function tick() {
      V.api("/chat/history?limit=2").then(function (d) {
        if (!d.in_flight || ++tries > 90) { setBusy(false); loadChat(); } else setTimeout(tick, 2000);
      });
    })();
  }
  function flashChat(text) { $("chat-log").appendChild(h("div", { class: "v-flash err", text: text })); scrollChat(); }
  function autosize() { var t = $("chat-input"); t.style.height = "auto"; t.style.height = Math.min(140, t.scrollHeight) + "px"; }

  V.on("chat.start", function (e) { startLive(e, false); });
  V.on("chat.thinking", function (e) {
    if (!S.live || S.live.id !== e.turn_id) return;
    markStepsDone();
    if (e.step > 1) S.live.steps.appendChild(h("div", { class: "step run" }, h("i"), "Reading the results"));
  });
  V.on("chat.tool", function (e) {
    if (!S.live || S.live.id !== e.turn_id) return;
    markStepsDone();
    S.live.steps.appendChild(h("div", { class: "step run" }, h("i"), e.name.replace(/_/g, " ") + (e.summary ? " (" + e.summary + ")" : "")));
    S.live.text = ""; S.live.body.textContent = ""; scrollChat();
  });
  V.on("chat.delta", function (e) {
    if (!S.live || S.live.id !== e.turn_id) return;
    S.live.text += e.text; S.live.body.textContent = S.live.text; scrollChat();
  });
  V.on("chat.done", function () { markStepsDone(); setBusy(false); S.pendingUser = null; loadChat(); loadQueue(); loadOnboarding(); loadPlan(); });
  V.on("plan", function () { loadPlan(); });
  V.on("chat.error", function (e) { setBusy(false); flashChat("The agent could not answer: " + e.message); });
  V.on("chat.note", function () { if (!S.busy) loadChat(); });

  /* ---- finish setting up (V2 track C) ---------------------------------- */
  function startInterview() {
    return V.api("/onboarding/interview/start", { body: {}, allowError: true }).then(function (r) {
      if (r && r.started) { setTab("chat"); pollUntilDone(); }
      else if (r && r.detail) { setTab("chat"); flashChat(r.detail); }
      loadOnboarding();
    }).catch(function () {});
  }
  /* "Your plan" (PLAN_PROFILE): refetch the read-only fragment when the
     plan may have changed (a chat turn, a button on the Plan page or the
     Desk, coming back to this tab). Only when the Desk shows one. */
  var planSeq = 0;
  function loadPlan() {
    var old = $("your-plan");
    if (!old || !$("desk-plan")) return;
    var seq = ++planSeq;
    fetch("/partials/plan", { credentials: "same-origin" }).then(function (r) {
      return r.ok ? r.text() : null;
    }).then(function (html) {
      if (html === null || seq !== planSeq) return;
      var box = document.createElement("div");
      box.innerHTML = html;
      var fresh = box.querySelector("#your-plan"), cur = $("your-plan");
      if (fresh && cur) cur.replaceWith(fresh);
    }).catch(function () {});
  }
  function loadOnboarding() {
    V.api("/onboarding").then(function (o) {
      var was = S.onboarding && S.onboarding.show && !S.onboarding.required_all_done;
      S.onboarding = o;
      if (!S.ticker && was !== (o.show && !o.required_all_done)) renderEmpty();
      var box = V.clear($("setup-list"));
      box.hidden = !o.show;
      // The wizard's "Start the conversation" leaves the interview pending:
      // the first Desk load opens it, once (the server refuses a second start).
      if (o.interview === "pending" && !S.kicked) { S.kicked = true; startInterview(); }
      if (!o.show) return;
      function row(it) {
        var action = null;
        if (it.action === "interview") action = h("button", { type: "button", class: "v-btn small", text: "Start now", onclick: startInterview });
        if (it.action === "skip") action = h("button", { type: "button", class: "v-btn ghost small", text: "Stop the questions", onclick: function () { V.api("/onboarding/interview/skip", { body: {} }).then(loadOnboarding); } });
        return h("li", { class: it.done ? "done" : "" },
          h("span", { class: "mark", "aria-hidden": "true", text: it.done ? "✓" : "" }),
          h("div", { class: "what" },
            h("a", { href: it.href, text: it.label }), h("span", { class: "sr", text: it.done ? " (done)" : " (to do)" }),
            h("div", { class: "why", text: it.detail })),
          action);
      }
      var first = o.items.filter(function (i) { return !i.optional; });
      var later = o.items.filter(function (i) { return i.optional; });
      box.appendChild(h("div", { class: "v-panel setup-list" },
        h("div", { class: "v-h" }, h("h2", { text: o.required_all_done ? "You are set up" : "Finish setting up" }),
          h("span", { class: "aside", text: o.required_all_done ? "the rest is optional" : o.required_done + " of " + o.required_total + " done" }), h("span", { class: "grow" }),
          h("button", { type: "button", class: "v-btn ghost small", text: "Hide this list", onclick: function () { V.api("/onboarding/dismiss", { body: {} }).then(loadOnboarding); } })),
        h("ul", null, first.map(row)),
        h("details", null, h("summary", { text: "Optional, whenever you like (" + later.filter(function (i) { return i.done; }).length + " of " + later.length + " done)" }),
          h("ul", null, later.map(row))),
        h("p", { style: "margin:0;padding:0 14px 10px;font-size:12.5px" }, h("a", { href: "/help/words", style: "color:var(--v-focus)", text: "What do these words mean?" }))));
    }).catch(function () {});
  }

  /* ---- catch-up --------------------------------------------------------- */
  function loadCatchup() {
    V.api("/catchup").then(function (d) {
      var box = $("catchup"), c = d.catchup;
      V.clear(box);
      if (!c) { box.hidden = true; return; }
      box.hidden = false;
      var away = c.away_hours >= 48 ? Math.round(c.away_hours / 24) + " days" : Math.round(c.away_hours) + " hours";
      var panel = h("div", { class: "v-panel catchup" },
        h("div", { class: "v-h" }, h("h2", { text: "Since you last looked, " + away + " ago" }), h("span", { class: "grow" }),
          h("button", { type: "button", class: "v-btn ghost small", text: "Dismiss", onclick: function () { V.api("/catchup/dismiss", { body: {} }).then(loadCatchup); } })),
        h("div", { class: "body" },
          h("div", { text: c.sentence + "." + (c.pending_now ? " " + c.pending_now + " waiting for you now." : "") }),
          c.headlines.length ? h("ul", null, c.headlines.slice(0, 4).map(function (e) { return h("li", null, e.link ? h("a", { href: e.link, text: e.title }) : e.title); })) : null,
          h("a", { href: "/timeline", style: "color:var(--v-focus);font-size:12.5px", text: "See everything on the timeline" })));
      box.appendChild(panel);
    }).catch(function () {});
  }

  /* ---- loading + live --------------------------------------------------- */
  function loadStrategies() {
    return V.api("/strategies").then(function (d) { S.strategies = d.strategies; renderBook(); });
  }
  function pickDefault() {
    if (S.ticker) return;
    var r = S.reviews[0];
    if (r && r.ticker) { S.ticker = r.ticker; S.strategy = r.strategy_id || null; return; }
    var pos = (S.snap && S.snap.positions) || [];
    if (pos.length) {
      S.ticker = pos[0].ticker; S.strategy = pos[0].strategy ? pos[0].strategy.id : null; return;
    }
    var s = S.strategies.filter(function (x) { return x.status === "active"; })[0] || S.strategies[0];
    if (s) { S.ticker = s.ticker; S.strategy = s.id; }
  }
  /* Phone Agent tab: the chat pane fills exactly the space between where it
     starts and the tab bar, so the input is always on screen and the log
     scrolls inside it. */
  function fitPhoneChat() {
    var pane = document.querySelector('[data-pane="chat"]');
    pane.style.height = "";
    if (!isPhone() || $("desk").getAttribute("data-tab") !== "chat") return;
    window.scrollTo(0, 0);
    var bar = document.querySelector("nav.tabbar").getBoundingClientRect().height;
    var top = pane.getBoundingClientRect().top;
    pane.style.height = Math.max(260, window.innerHeight - top - bar - 8) + "px";
    scrollChat();
  }
  window.addEventListener("resize", function () { fitPhoneChat(); });
  function isPhone() { return window.matchMedia("(max-width: 860px)").matches; }

  V.on("tick", function (p) {
    if (!p.positions) return;
    renderStrip(p);
    if (p.quotes) S.strategies.forEach(function (s) {
      var q = p.quotes[s.ticker]; if (q) { s.price = q.price; s.day_change_pct = q.day_change_pct; }
    });
    renderBook(); if (S.ticker) renderHead();
  });
  V.on("reviews", function (d) { loadOnboarding();
    var ids = d.pending_ids.slice().sort(function (a, b) { return b - a; }).join(",");
    var n = d.pending_count + (S.paused || 0);
    $("q-count").textContent = n ? String(n) : "";
    if (ids !== S.pendingIds) { loadQueue(); loadStrategies(); loadFocus(); loadCatchup(); }
  });
  V.on("activity", function () { loadStrategies(); loadFocus(); loadCatchup(); loadOnboarding(); });

  document.addEventListener("DOMContentLoaded", function () {
    readHash();
    var plan = $("desk-plan");
    if (plan) plan.open = !isPhone();
    document.addEventListener("visibilitychange", function () { if (!document.hidden) loadPlan(); });
    window.addEventListener("pageshow", function (e) { if (e.persisted) loadPlan(); });
    window.addEventListener("hashchange", function () {
      var t = S.ticker, st = S.strategy;
      readHash();
      if (t !== S.ticker || st !== S.strategy) { renderBook(); loadFocus(); renderCtx(); }
    });
    document.querySelectorAll("[data-tabbtn]").forEach(function (b) {
      b.addEventListener("click", function () { setTab(b.getAttribute("data-tabbtn")); });
    });
    document.querySelectorAll("#range button").forEach(function (b) {
      b.addEventListener("click", function () {
        document.querySelectorAll("#range button").forEach(function (x) { x.classList.toggle("on", x === b); });
        S.days = +b.getAttribute("data-days"); loadFocus();
      });
    });
    $("chat-form").addEventListener("submit", function (e) { e.preventDefault(); send(); });
    $("chat-input").addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
    });
    $("chat-input").addEventListener("input", autosize);
    Promise.all([
      V.api("/positions").then(function (pos) { return V.api("/portfolio").then(function (p) { p.positions = pos.positions; renderStrip(p); }); }),
      loadStrategies(), loadQueue()
    ]).then(function () { pickDefault(); writeHash(); renderBook(); renderCtx(); loadFocus(); })
      .catch(function (e) { V.clear($("book")).appendChild(h("p", { class: "v-flash err", text: "Could not load the desk: " + e.message })); });
    loadChat(); loadCatchup(); loadOnboarding();
  });
})();
