/* The Desk (home). Draws everything from /api/v1 and keeps it live from
   /api/v1/stream. Approve/Reject post to the existing /reviews endpoints.

   Two views share the main sheet: the portfolio (no ticker chosen) and one
   stock (#t=NVDA). The right column has two tabs, Action needed and Agent. */
(function () {
  "use strict";
  var V = window.V2, h = V.h;
  var S = { ticker: null, strategy: null, days: 180, snap: null, strategies: [], detail: null, open: null, done: [],
            reviews: [], paused: [], pendingIds: "", live: null, busy: false, ctxOn: true, ctxShare: false, prompts: [], ret: null, all: {} };
  var $ = function (id) { return document.getElementById(id); };
  var phone = window.matchMedia("(max-width: 860px)");
  function isPhone() { return phone.matches; }

  var SOURCE = { sentinel: "Rule fired", reflection: "Nightly review", chat: "Proposed by the agent in chat" };
  var KIND_WORD = { order: "Order card", option_order: "Option order card", strategy_revision: "Strategy draft", shadow_edit: "Ledger change" };

  /* ---- selection and tab, kept in the URL hash --------------------------- */
  function readHash() {
    var q = new URLSearchParams(location.hash.slice(1));
    S.ticker = q.get("t") ? q.get("t").toUpperCase() : null;
    S.strategy = q.get("s");
    setTab(q.get("tab") === "chat" ? "chat" : q.get("tab") === "pending" ? "pending" : "chart", true);
  }
  function writeHash(push) {
    var q = new URLSearchParams();
    if (S.ticker) q.set("t", S.ticker);
    if (S.strategy) q.set("s", S.strategy);
    var tab = $("desk").getAttribute("data-tab");
    if (tab !== "chart") q.set("tab", tab);
    var url = location.pathname + (q.toString() ? "#" + q.toString() : "");
    history[push ? "pushState" : "replaceState"](null, "", url);
  }
  function select(ticker, strategy) {
    var changed = ticker !== S.ticker || (strategy || null) !== S.strategy;
    S.ticker = ticker; S.strategy = strategy || null; S.open = null;
    if (isPhone() && $("desk").getAttribute("data-tab") !== "chart") setTab("chart", true);
    if (!changed) return;
    writeHash(true); show();
    if (isPhone()) window.scrollTo(0, 0); else $("sheet").scrollTop = 0;
  }
  /* "chart" is the page itself with the waiting cards beside it; "pending"
     is the same view (kept for links); "chat" shows the conversation. */
  function setTab(tab, silent) {
    $("desk").setAttribute("data-tab", tab);
    var chat = tab === "chat";
    document.body.classList.toggle("agent", chat);
    $("tab-chat").setAttribute("aria-selected", String(chat)); $("tab-pending").setAttribute("aria-selected", String(!chat));
    $("agent").hidden = !chat; $("queue-panel").hidden = chat && !isPhone();
    $("rail-more").setAttribute("href", chat ? "/chat" : "/reviews");
    if (!silent) writeHash();
    if (chat) scrollChat();
    else if (tab === "pending" && isPhone()) $("queue-panel").scrollIntoView();
  }
  /* On a phone the waiting cards belong in the page, above the charts. The
     node itself moves, so reading and focus order match what is on screen. */
  function place() {
    var q = $("queue-panel"), home = isPhone() ? $(S.ticker ? "slot-asset" : "slot-port") : document.querySelector(".rail");
    if (q.parentNode === home) return;
    if (isPhone()) home.appendChild(q); else home.insertBefore(q, $("agent"));
    q.hidden = !isPhone() && $("desk").getAttribute("data-tab") === "chat";
  }

  /* ---- data the views share ------------------------------------------------ */
  function positions() { return (S.snap && S.snap.positions) || []; }
  function position(t) { return positions().filter(function (p) { return p.ticker === t; })[0] || null; }
  function items() {
    var by = {}, order = [];
    function slot(t) { if (!by[t]) { by[t] = { ticker: t, pos: null, strats: [] }; order.push(t); } return by[t]; }
    positions().forEach(function (p) { slot(p.ticker).pos = p; });
    S.strategies.concat(S.drafts || []).forEach(function (s) { if (s.status !== "archived") slot(s.ticker).strats.push(s); });
    return order.map(function (t) { return by[t]; });
  }
  function shortName(s) { return s ? s.name.replace(/^[A-Z.]+\s+[-–—]\s+/, "") : "No strategy"; }
  function quoteFor(it) {
    if (it.pos && it.pos.price) return { price: it.pos.price, pct: it.pos.day_change_pct };
    var s = it.strats[0]; return s ? { price: s.price, pct: s.day_change_pct } : { price: null, pct: null };
  }
  /* a strategy the agent proposed and nobody has approved yet */
  function statusWord(st) { return st === "proposed" ? "Draft to approve" : V.cap(st); }
  function waiting(t) { return S.reviews.concat(S.paused).some(function (r) { return r.ticker === t; }); }

  /* a holding synced without its cost has no gain to show */
  function totalGain(p) { return p.cost_known === false ? h("span", { class: "mute", title: "What you paid for these shares is not recorded", text: "Cost not known" }) : V.delta(p.total_pl, p.total_pl_pct); }

  /* ---- portfolio: figures ----------------------------------------------------- */
  function renderHero(p) {
    S.snap = p;
    $("s-equity-k").textContent = p.practice ? "Practice equity" : "Equity";
    $("s-equity").textContent = V.money(p.equity);
    var d = V.clear($("s-day"));
    if (p.day_pl !== null && p.day_pl !== undefined) { d.appendChild(V.delta(p.day_pl, p.day_pl_pct)); d.appendChild(document.createTextNode(" today")); }
    var dl = V.clear($("s-more")), x = S.ret, notes = [];
    function fig(name, value) { dl.appendChild(h("div", null, h("dt", null, name), h("dd", null, value))); }
    if (x && x.available) {
      var vs = x.sp500;
      fig([h("span", { class: "wide", text: x.cash_flows === "unknown" ? "Change since " : "Total return since " }), h("span", { class: "phone", text: "Since " }), isoDate(x.start)], V.delta(x.return_amount, x.return_pct));
      if (vs) fig([h("span", { class: "wide", text: "Against the " }), h("span", { class: "phone", text: "vs " }), "S&P 500"],
        h("span", { class: vs.diff_pts > 0 ? "up" : vs.diff_pts < 0 ? "down" : "", title: "You " + V.pct(vs.account_change_pct, true) + ", S&P 500 " + V.pct(vs.change_pct, true) + ", " + isoDate(vs.start) + " to " + isoDate(vs.end), text: (vs.diff_pts > 0 ? "▲ " : vs.diff_pts < 0 ? "▼ " : "") + Math.abs(vs.diff_pts).toFixed(1) + " points" }));
      if (x.note) notes.push(x.cash_flows === "unknown" ? "Deposits and withdrawals would count here as gains or losses." : x.note);
      if (!vs) notes.push("No S&P 500 prices for these dates.");
    } else if (x && x.reason && !p.broker_error) notes.push("No total return yet: " + x.reason.charAt(0).toLowerCase() + x.reason.slice(1));
    $("s-note").textContent = notes.join(" "); $("s-note").title = x && x.available ? [x.note, x.sp500_note].join(" ").trim() : ""; $("s-note").hidden = !notes.length;
    if (p.cash !== null && p.cash !== undefined) fig("Cash", V.money(p.cash));
    if (p.buying_power !== null && p.buying_power !== undefined && p.cash !== null && Math.abs(p.buying_power - p.cash) >= 1) fig("Buying power", V.money(p.buying_power));
    var err = $("s-broker"); err.hidden = !p.broker_error; V.clear(err);
    if (p.broker_error) {
      err.appendChild(document.createTextNode(p.broker_error + " "));
      if (p.broker_unconfigured) err.appendChild(h("a", { href: "/setup?step=2", text: "Connect an account" }));
    }
    $("s-sentinel").className = p.sentinel && p.sentinel.warn ? "warn" : "s mute";
    $("s-sentinel").textContent = (p.sentinel ? p.sentinel.text.replace(/[.\s]+$/, "") + ". " : "") + (p.market_open ? "Market open." : "Market closed.");
  }
  function isoDate(d) { return new Date(d + "T16:00:00Z").toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" }); }
  function loadReturn() {
    return V.api("/portfolio/return").then(function (d) { S.ret = d; if (S.snap) renderHero(S.snap); }).catch(function () {});
  }

  /* ---- sidebar list --------------------------------------------------------------- */
  function renderBook() {
    var root = V.clear($("book")), list = items();
    [["Holdings", list.filter(function (i) { return i.pos; })], ["Watching", list.filter(function (i) { return !i.pos; })]].forEach(function (g) {
      if (!g[1].length) return;
      root.appendChild(h("div", { class: "lh" }, h("span", { text: g[0] }), h("span", { text: g[0] === "Holdings" ? "Today" : "" })));
      g[1].forEach(function (it) {
        var s = it.strats[0], q = quoteFor(it), sel = it.ticker === S.ticker;
        root.appendChild(h("button", { type: "button", class: "brow", "aria-pressed": String(sel), title: s ? s.name : it.ticker,
          onclick: function () { if (sel) select(null, null); else select(it.ticker, s ? s.id : null); } },
          h("span", { class: "t" }, it.ticker, waiting(it.ticker) ? h("i", { title: "Something is waiting for you" }) : null, waiting(it.ticker) ? h("span", { class: "sr", text: " (waiting for you)" }) : null),
          h("span", { class: "rr", text: V.price(q.price) }),
          h("span", { class: "n", text: s && s.status !== "active" ? statusWord(s.status) + ": " + shortName(s) : shortName(s) }),
          h("span", { class: "rr d" }, V.delta(null, q.pct))));
      });
    });
  }

  /* ---- holdings and rule tracks ----------------------------------------------------- */
  function more(btn, key, total, shown, what, redraw) {
    btn.hidden = total <= shown && !S.all[key];
    btn.textContent = S.all[key] ? "Show fewer" : "Show all " + total + " " + what;
    btn.onclick = function () { S.all[key] = !S.all[key]; redraw(); };
  }
  function openIt(it) { return function (e) { if (e && e.target.closest("a")) return; select(it.ticker, it.strats[0] ? it.strats[0].id : null); }; }
  function renderHoldings() {
    var held = items().filter(function (i) { return i.pos; }), LIMIT = 10;
    $("holdings").hidden = !held.length;
    if (!held.length) return;
    held.sort(function (a, b) { return (b.pos.market_value || 0) - (a.pos.market_value || 0); });
    $("hold-count").textContent = String(held.length);
    var tb = h("tbody");
    held.slice(0, S.all.hold ? held.length : LIMIT).forEach(function (it) {
      var p = it.pos, s = it.strats[0], target = s && s.target_weight_pct;
      tb.appendChild(h("tr", { onclick: openIt(it) },
        h("td", { class: "c-tk" }, h("button", { type: "button", class: "tk", text: it.ticker }), h("span", { class: "nm", text: shortName(s) })),
        h("td", { class: "num opt", text: V.qty(p.qty) }),
        h("td", { class: "num opt", text: V.price(p.price) }),
        h("td", { class: "num c-val", text: V.money(p.market_value) }),
        h("td", { class: "num c-day" }, V.delta(p.day_change, p.day_change_pct)),
        h("td", { class: "num c-tot" }, h("span", { class: "phone mute", hidden: true, text: V.qty(p.qty) + " shares at " + V.price(p.price) + ". Total gain " }), totalGain(p)),
        h("td", { class: "num opt" }, V.pct(p.weight_pct), target ? h("small", { class: "mute", text: "target " + V.pct(target) }) : null)));
    });
    var t = V.clear($("hold-table"));
    t.appendChild(h("thead", null, h("tr", null, h("th", { text: "Stock" }), ["Shares", "Price"].map(function (x) { return h("th", { class: "num opt", text: x }); }),
      ["Value", "Today", "Total gain"].map(function (x) { return h("th", { class: "num", text: x }); }), h("th", { class: "num opt", text: "Weight" }))));
    t.appendChild(tb);
    t.querySelectorAll(".phone").forEach(function (x) { x.removeAttribute("hidden"); });
    more($("hold-all"), "hold", held.length, LIMIT, "holdings", renderHoldings);
  }
  function renderTracks() {
    var LIMIT = 8, rows = [];
    items().forEach(function (it) {
      it.strats.forEach(function (s) {
        if (s.status === "proposed") return;
        var price = quoteFor(it).price, lv = V.levels((s.rules || []).filter(function (r) { return r.state !== "disabled"; }), it.pos && it.pos.avg_entry_price);
        var d = price && lv.length ? Math.min.apply(null, lv.map(function (l) { return Math.abs(l.price / price - 1); })) : 9;
        rows.push({ it: it, s: s, price: price, lv: lv, d: d });
      });
    });
    $("tracks-sec").hidden = !rows.length;
    if (!rows.length) return;
    rows.sort(function (a, b) { return a.d - b.d; });
    var root = V.clear($("tracks"));
    rows.slice(0, S.all.tracks ? rows.length : LIMIT).forEach(function (r) {
      var ok = r.price && r.lv.length;
      root.appendChild(h("button", { type: "button", class: "track", onclick: function () { select(r.it.ticker, r.s.id); } },
        h("span", null, h("span", { class: "t", text: r.it.ticker }), r.s.status !== "active" ? h("span", { class: "s mute", text: " " + r.s.status }) : null),
        ok ? V.lane(r.lv, r.price) : h("span", { class: "lane txt", text: !(r.s.rules || []).length ? "No rules yet" : !r.price ? "No price right now" : "No rule depends on the price" }),
        h("span", { class: "rr" }, h("span", { class: "near", text: V.price(r.price) }), h("span", { class: "s mute", style: "display:block", text: V.nearest(r.lv, r.price) }))));
    });
    document.querySelector("#tracks-sec .scale").hidden = !rows.some(function (r) { return r.price && r.lv.length; });
    more($("tracks-all"), "tracks", rows.length, LIMIT, "strategies", renderTracks);
  }
  /* No holdings and no strategies: what to do first. The examples fill the
     chat box; the owner sends them. */
  var EXAMPLES = ["I'm new to this. Where should I start?", "Help me write a simple plan for a broad index fund.",
                  "Which well-known stock could I watch first, and why?"];
  function fillChat(text) {
    setTab("chat");
    var input = $("chat-input"); input.value = text; autosize(); input.focus();
  }
  function renderEmpty() {
    var box = V.clear($("desk-empty")), none = S.loaded && !items().length && !(S.snap && S.snap.broker_error);
    box.hidden = !none; $("perf").hidden = none || !!(S.snap && S.snap.broker_error && !items().length);
    if (!none) return;
    var setupOpen = S.onboarding && S.onboarding.show && !S.onboarding.required_all_done;
    box.appendChild(h("section", { class: "sec" }, h("h2", { text: "Start here" }),
      h("p", { class: "prose", style: "margin-top:8px", text: "This account holds no stocks and has no strategies. A strategy is a short written plan for one stock: why you would own it, and what to do when the price moves. The agent drafts it with you; nothing happens until you approve it." }),
      h("ol", { class: "first-steps" },
        setupOpen ? h("li", null, h("b", { text: "Finish setting up. " }), "The list above shows what is left.") : null,
        h("li", null, h("b", { text: "Talk to the agent. " }), "Say which stock you are thinking about and why."),
        h("li", null, h("b", { text: "Approve its first draft. " }), "It shows up under Action needed.")),
      h("p", { class: "s mute", text: "Or start with one of these:" }),
      h("div", { class: "examples" }, EXAMPLES.map(function (x) { return h("button", { type: "button", class: "example", text: x, onclick: function () { fillChat(x); } }); }))));
  }

  /* ---- one stock ------------------------------------------------------------------------ */
  function loadFocus() {
    if (!S.ticker) return;
    var t = S.ticker, st = S.strategy;
    if (!st) { var own = S.strategies.concat(S.drafts || []).filter(function (x) { return x.ticker === t && x.status !== "archived"; })[0]; if (own) st = S.strategy = own.id; }
    if (S.shown !== t + "/" + st) { S.shown = t + "/" + st; S.detail = S.chartData = null; $("chart")._plot = null; V.clear($("chart")); V.clear($("rules")); V.clear($("who")); V.clear($("legend")); $("thesis").hidden = $("recent").hidden = true; }
    renderHead();
    var chart = V.api("/chart/" + encodeURIComponent(t) + "?days=" + S.days + (st ? "&strategy_id=" + encodeURIComponent(st) : ""))
      .catch(function (e) { if (t === S.ticker) { $("chart")._plot = null; V.clear($("chart")).appendChild(h("p", { class: "empty", text: "Chart unavailable: " + e.message })); } return null; });
    var detail = st ? V.api("/strategies/" + encodeURIComponent(st)).catch(function () { return null; }) : Promise.resolve(null);
    Promise.all([chart, detail]).then(function (x) {
      if (t !== S.ticker || st !== S.strategy) return;
      S.chartData = x[0]; S.detail = x[1]; if (S.detail) S.detail.who_error = S.whoError; S.whoError = null;
      renderHead(); renderRules(); loadRecent();
      if (x[0]) {
        var avg = x[0].position && x[0].position.avg_entry_price;
        V.chart($("chart"), x[0], V.levels(x[1] ? x[1].rules : [], avg)); V.legend($("legend"), x[0]);
      }
    });
  }
  function renderHead() {
    var root = V.clear($("focus-head")), d = S.detail, it = items().filter(function (i) { return i.ticker === S.ticker; })[0] || { strats: [] };
    var q = quoteFor(it), c = S.chartData, price = (c && c.price) || q.price, pc = c && c.previous_close, pos = position(S.ticker);
    var pct = price && pc ? (price - pc) / pc * 100 : q.pct;
    root.appendChild(h("div", { class: "asset-head" }, h("h1", { text: S.ticker }), h("span", { class: "px", text: V.price(price) }), h("span", null, V.delta(null, pct), " today")));
    root.appendChild(h("p", { class: "asset-name", text: d ? V.cap(shortName(d)) + ". " + (d.waiting_review_id ? "A draft waiting for your answer" : V.cap(d.status)) + "." : S.strategy ? "" : "You have no strategy for " + S.ticker + "." }));
    var facts = [];
    if (pos) {
      facts.push(["Shares", V.qty(pos.qty)], ["Average cost", pos.cost_known === false ? "Not known" : V.price(pos.avg_entry_price)], ["Value", V.money(pos.market_value)], ["Total gain", totalGain(pos)]);
      var tw = d && d.position_plan.target_weight; facts.push(["Weight", V.pct(pos.weight_pct) + (tw ? " of " + V.pct(tw * 100) + " target" : "")]);
    }
    if (d) facts.push(["Nearest rule", V.nearest(V.levels(d.rules, pos && pos.avg_entry_price), price) || "None on price"]);
    root.appendChild(h("dl", { class: "facts" }, facts.map(function (f) { return h("div", null, h("dt", { text: f[0] }), h("dd", null, f[1])); })));
    if (isPhone()) root.appendChild(h("button", { type: "button", class: "btn small phone", text: "Ask about " + S.ticker, onclick: function () { setTab("chat"); $("chat-input").focus(); } }));
    var draft = d && d.waiting_review_id;
    $("ws-link").href = draft ? "/reviews#review-" + draft : d ? "/strategies/" + encodeURIComponent(d.id) : "/strategies";
    $("ws-link").textContent = draft ? "Read and answer the draft" : d ? "Open the strategy" : "All strategies";
  }
  function renderRules() {
    var root = V.clear($("rules")), d = S.detail, th = V.clear($("thesis"));
    th.hidden = !d || !d.thesis; V.clear($("who"));
    if (d) $("who").appendChild(V.whoDecides(d, function (err) { S.whoError = err; loadStrategies(); loadFocus(); loadQueue(); }));
    if (!d) {
      root.appendChild(h("p", { class: "empty" }, "No strategy for " + S.ticker + " yet. ",
        h("button", { type: "button", class: "link", text: "Ask the agent to draft one", onclick: function () { fillChat("Draft a strategy for " + S.ticker + "."); } })));
      return;
    }
    if (!d.rules.length) root.appendChild(h("p", { class: "empty", text: "This strategy has no rules yet." }));
    else root.appendChild(h("ul", { class: "rows" }, d.rules.map(function (r) {
      return h("li", null,
        h("div", null, V.sentence(r), r.sentence ? h("details", null, h("summary", { text: r.type === "hard" ? "Acts directly" : "The agent reviews it first" }),
          h("p", null, "Exact rule, " + r.id + ": ", h("code", { text: r.condition }), " → " + r.action)) : h("p", { class: "s mute", text: r.type === "hard" ? "Acts directly" : "The agent reviews it first" })),
        h("div", { class: "r" }, h("div", { class: "st" + (r.state === "triggered" ? " fired" : ""), text: V.cap(r.state) }), r.last_fire ? h("div", { class: "s mute", text: "Last triggered" + " " + V.when(r.last_fire) }) : null));
    })));
    if (d.thesis) {
      var inv = d.review && d.review.invalidation;
      th.appendChild(h("div", { class: "sech" }, h("h2", { text: "Why you own it" })));
      th.appendChild(h("p", { class: "prose pre", style: "margin-top:8px", text: d.thesis }));
      if (inv && d.thesis.indexOf(inv) < 0) th.appendChild(h("p", { class: "prose", style: "margin-top:8px" }, h("b", { text: "What would change this: " }), inv));
    }
  }
  function loadRecent() {
    var t = S.ticker;
    V.api("/events?ticker=" + encodeURIComponent(t) + "&limit=10&grouped=1").then(function (d) {
      if (t !== S.ticker) return;
      var mine = d.groups, box = V.clear($("recent"));
      box.hidden = !mine.length;
      if (!mine.length) return;
      box.appendChild(h("div", { class: "sech" }, h("h2", { text: "Recent events" }), h("span", { class: "grow" }), h("a", { class: "s", href: "/timeline?ticker=" + encodeURIComponent(t), text: "All " + t + " events" })));
      box.appendChild(h("ul", { class: "rows" }, mine.map(function (e) {
        var last = e.steps[e.steps.length - 1];
        return h("li", null, h("div", null, h("div", null, V.eventTitle(e), e.outcome ? h("span", { class: "s mute", text: " · " + (V.OUTCOME[e.outcome] || e.outcome) }) : null),
          e.outcome === "filled" && last.title !== e.title ? h("div", { class: "s mute", text: last.title }) : e.detail ? h("div", { class: "s mute", text: e.detail }) : null),
          h("a", { class: "s r", href: "/day/" + e.et_date, title: "What happened that day", text: V.when(e.ts) }));
      })));
    }).catch(function () {});
  }

  /* ---- action needed ------------------------------------------------------------------------- */
  /* An order paused for a second look (IMPULSE_GUARD): it is not queued;
     the owner confirms it (an order card is then created) or drops it. */
  var COOLOFF_NOTICE = { order_made: "Order card created. Approve or reject it below.",
                         dropped: "Dropped. No order card was made.",
                         gone: "That paused order is no longer open.",
                         order_failed: "No order card was made: the paused order could not be read.",
                         queue_failed: "No order card was made: something went wrong. The paused order is still open, so you can try again.",
                         not_queued: "No order card was made: the order was refused. The paused order is still open, so you can try again; the chat says why." };
  var COOLOFF_BAD = { order_failed: 1, queue_failed: 1, not_queued: 1 };
  function cooloffTitle(k) { return (k.side === "buy" ? "Buy " : "Sell ") + (k.size_label ? k.size_label + " " : "") + k.ticker; }
  function cooloffCard(k) {
    var what = cooloffTitle(k);
    var c = h("article", { class: "card cooloff", "aria-label": "Paused: " + what },
      h("div", { class: "src", title: "Paused order " + k.id, text: "Paused order · " + V.when(k.ts) }),
      h("h3", { text: what }),
      h("p", { text: "Paused for a second look, so no order card was made yet. Why it paused:" }),
      h("ul", { class: "changes cooloff-why" }, (k.shown || []).map(function (x) { return h("li", { text: x }); })),
      /* The reasons first, then the safety limits, with the link said once. */
      k.safety_head ? h("div", { class: "caution safety-block" }, k.safety_head + " Make it smaller, or ",
        h("a", { href: "/settings#brokerage", text: "see your safety limits in Settings" }), ".")
        : k.safety ? h("div", { class: "caution safety-block", text: k.safety }) : null);
    var yes = h("button", { type: "button", class: "btn pri", text: "I still want it" });
    var no = h("button", { type: "button", class: "btn", text: "Drop it" });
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
    c.appendChild(h("div", { class: "acts" }, yes, no));
    c.appendChild(h("p", { class: "note", text: "Confirming creates the order card; you still approve it." }));
    return c;
  }
  var AUTO = "This proposal sets authorization: auto — once approved, hard rules can place orders without asking you.";
  function whyOf(r) {
    var out = [], brief = r.decision_brief || [], a = r.agent_analysis && !r.analysis_unparseable ? r.agent_analysis : null, cc = r.compact;
    function line(label, text) { out.push(h("p", null, label ? h("strong", { text: label + ": " }) : null, text)); }
    if (cc && (cc.effect || cc.why || cc.risk)) { if (cc.verdict) line(null, "Agent: " + cc.verdict); if (cc.effect) line("Effect now", cc.effect); if (cc.why) line("Why", cc.why); if (cc.risk) line("Risk", cc.risk); }
    else if (brief.length) brief.forEach(function (b) { line(b[0], b[1]); });
    else if (a) { line("Agent recommends", a.recommendation || "no recommendation"); if (a.reasoning) out.push(h("p", { class: "pre", text: a.reasoning })); }
    else if (r.kind === "strategy_revision" && r.snapshot && r.snapshot.rationale) out.push(h("p", { class: "pre", text: r.snapshot.rationale }));
    else if (r.source === "chat" && r.kind !== "shadow_edit" && r.action) out.push(h("p", { class: "pre", text: r.action }));
    if (r.analysis_unparseable) out.push(h("div", { class: "caution", text: "No agent analysis: the agent's reply could not be parsed. Check this order yourself before approving." }));
    else if (!r.agent_analysis && r.source !== "chat" && (r.kind === "order" || r.kind === "option_order")) out.push(h("div", { class: "caution", text: "No agent analysis: LLM unavailable. Check this order yourself before approving." }));
    return out;
  }
  function fill(pc) {
    if (S.snap && S.snap.practice) return "At once";
    return pc.market_open ? "Market open" : "Next open";
  }
  function card(r) {
    var c = h("article", { class: "card", "aria-label": r.headline });
    c.appendChild(h("div", { class: "src", title: (KIND_WORD[r.kind] || "Item") + " " + r.id, text: (SOURCE[r.source] || r.source) + " · " + V.when(r.ts) }));
    c.appendChild(h("h3", { text: r.headline }));
    if (r.changes && r.changes.length > (r.is_new ? 0 : 1)) c.appendChild(h("ul", { class: "changes" }, r.changes.map(function (x) { return h("li", { text: x }); })));
    if (r.condition && r.kind === "order" && r.source !== "chat") c.appendChild(h("p", { class: "note" }, r.condition_words ? "Your rule: when " + r.condition_words + "." : ["Your rule: ", h("code", { text: r.condition })]));
    whyOf(r).forEach(function (x) { c.appendChild(x); });
    var pc = r.price_context;
    if (pc) {
      var f = [];
      if (pc.current_price) f.push(["Price now", h("span", null, V.price(pc.current_price) + " ", V.delta(null, pc.day_change_pct))]);
      if (pc.trigger_price && (!pc.current_price || Math.abs(pc.deviation_pct || 0) >= .05)) f.push(["When it fired", V.price(pc.trigger_price)]);
      if (pc.est_shares) f.push(["About", V.qty(Math.round(pc.est_shares * 100) / 100) + " shares"]);
      f.push(["Fills", fill(pc)]);
      c.appendChild(h("dl", { class: "facts" }, f.map(function (x) { return h("div", null, h("dt", { text: x[0] }), h("dd", null, x[1])); })));
    }
    // Present only for an account with PLAN_PROFILE / IMPULSE_GUARD on.
    if (r.plan_check_line) c.appendChild(h("div", { class: "plan-line " + (r.plan_check_verdict || ""), text: r.plan_check_line }));
    if (r.cooloff_note) c.appendChild(h("p", { class: "note", text: r.cooloff_note }));
    [[r.stop_warning, r.stop_warning], [r.auth_becomes_auto, AUTO],
     [r.status_regresses, "This proposal takes the strategy out of active — the sentinel will stop monitoring it."],
     [r.hold_reason, "Held for human: " + r.hold_reason],
     [r.revision_diff && r.revision_diff.stale, "The strategy file has changed since this proposal — approving will fail safely; re-propose or reject."]]
      .forEach(function (w) { if (w[0]) c.appendChild(h("div", { class: "caution", text: w[1] })); });
    if (r.lands_as_draft) c.appendChild(h("p", { class: "note", text: "This strategy will be draft after approval — activate it on the strategy page to arm its rules." }));
    /* The stored risk pre-check says the safety limits would stop it: say
       so before Approve, with the way forward (safety_words.py). */
    var sb = r.safety_block;
    if (sb) c.appendChild(h("div", { class: "caution safety-block" }, sb.text + " Approving would not place it. Make the order smaller (ask the agent), or ",
      h("a", { href: sb.settings_href, text: "see your safety limits in Settings" }), "."));
    if (r.actions) {
      var note = h("input", { type: "text", id: "note-" + r.id, placeholder: "Reason (optional)", "aria-label": "Reason for rejecting", maxlength: 300 });
      var ok = h("button", { type: "button", class: sb ? "btn" : "btn pri", text: sb ? "Approve anyway" : "Approve" });
      var no = h("button", { type: "button", class: "btn", text: "Reject" });
      var act = function (url, n, btn) {
        ok.disabled = no.disabled = true; btn.textContent = "Working…";
        V.resolveReview(url, n).then(function (res) { return settled(r, res, btn === no); })
          .catch(function (e) { flash("err", "Could not reach the server: " + e.message); loadQueue(); });
      };
      ok.addEventListener("click", function () { if (!r.auth_becomes_auto || confirm(AUTO + " Approve anyway?")) act(r.actions.approve.url, undefined, ok); });
      no.addEventListener("click", function () { act(r.actions.reject.url, note.value, no); });
      c.appendChild(h("div", { class: "acts" }, ok, no));
      c.appendChild(h("details", { class: "fold" }, h("summary", { text: "Add a reason for rejecting" }), h("div", null, note)));
    }
    var det = [];
    if (r.strategy_id) det.push(h("p", null, "Strategy: ", h("a", { href: "/strategies/" + encodeURIComponent(r.strategy_id), text: r.strategy_id }), r.rule_id && r.kind === "order" ? ", rule " + r.rule_id : ""));
    if (r.condition && r.condition_words && r.source !== "chat") det.push(h("p", null, "Exact rule: ", h("code", { text: r.condition })));
    if (r.source === "chat" && r.kind === "order" && r.action && (r.decision_brief || r.compact)) det.push(h("p", { class: "pre", text: r.action }));
    var a = r.agent_analysis;
    if (a && a.reasoning && (r.analysis_unparseable || r.compact || r.decision_brief)) det.push(h("p", { class: "pre" }, h("b", { text: r.analysis_unparseable ? "Raw agent reply: " : "Full analysis: " }), a.reasoning));
    if (a && a.sources && a.sources.length) det.push(h("p", null, "Sources: ", a.sources.map(function (x, i) { return [i ? ", " : "", /^https?:\/\//.test(x) ? h("a", { href: x, target: "_blank", rel: "noopener noreferrer", text: x }) : x]; })));
    det.push(h("p", { class: "mute", text: (KIND_WORD[r.kind] || "Item") + " " + r.id }));
    c.appendChild(h("details", { class: "fold" }, h("summary", { text: "Details" }), h("div", null, det)));
    if (r.revision_diff && r.revision_diff.rows) c.appendChild(h("details", { class: "fold" }, h("summary", { text: "See the exact change" }), h("div", { class: "diff" }, diffLines(r.revision_diff.rows))));
    return c;
  }
  function diffLines(rows) {
    var lines = [];
    rows.forEach(function (row) {
      if (row.kind === "none") { lines.push(h("div", { text: row.text })); return; }
      if (row.kind !== "row") { lines.push(h("div", { class: "op-at", text: row.text || "…" })); return; }
      if (row.ctx) { lines.push(h("div", { text: "  " + row.left.text })); return; }
      if (row.left && row.left.cls === "del") lines.push(h("div", { class: "del", text: "- " + row.left.text }));
      if (row.right && row.right.cls === "add") lines.push(h("div", { class: "add", text: "+ " + row.right.text }));
    });
    return lines;
  }
  /* After a decision: leave what really happened on the desk (filled at a
     price, sent and not filled yet, or not placed and why) until dismissed. */
  var SETTLED = { filled: "Done", applied: "Done", partially_filled: "Partly filled", queued: "Sent, not filled yet", refused: "Not placed",
                  failed: "Something went wrong", left_pending: "Not done, still waiting", not_processed: "Not done", not_found: "Not done" };
  function settled(r, res, rejected) {
    var text = res.error || (rejected ? "Rejected. Nothing was placed or changed." : res.message || "Done.");
    S.done = S.done.filter(function (d) { return d.id !== r.id; });
    S.done.unshift({ id: r.id, title: r.headline, text: text, bad: !res.ok, outcome: res.outcome, label: SETTLED[res.outcome] || (res.ok ? "Done" : "Not done"),
      /* A strategy draft just approved: the next step is its page (Activate). */
      next: res.ok && res.next && /^\/strategies\/[A-Za-z0-9][A-Za-z0-9_-]*$/.test(res.next) ? res.next : null });
    S.done = S.done.slice(0, 3); S.open = null;
    loadQueue(); loadStrategies(); loadPortfolio(); loadReturn(); if (S.ticker) loadFocus(); loadChat(); loadCatchup();
  }
  /* an order that was sent may have filled since */
  function refreshDone() {
    S.done.filter(function (d) { return d.outcome === "queued" || d.outcome === "partially_filled"; }).forEach(function (d) {
      V.api("/reviews/" + d.id).then(function (x) {
        var o = x.result; if (!o || (o.outcome === d.outcome && o.message === d.text)) return;
        d.outcome = o.outcome; d.text = o.message; d.label = SETTLED[o.outcome] || d.label; d.bad = o.outcome === "refused" || o.outcome === "failed";
        renderQueue();
      }).catch(function () {});
    });
  }
  function doneCard(d) {
    return h("article", { class: "card done" + (d.bad ? " bad" : ""), role: d.bad ? "alert" : "status" },
      h("div", { class: "src", text: d.label }), h("h3", { text: d.title }), h("p", { class: d.bad ? "error" : "", text: d.text }),
      h("div", { class: "row", style: "margin-top:10px" }, d.next ? h("a", { href: d.next, text: "Open its strategy page to activate it" }) : null,
        h("button", { type: "button", class: "link", text: "Dismiss", onclick: function () { S.done = S.done.filter(function (x) { return x !== d; }); renderQueue(); } })));
  }
  function flash(kind, text) {
    var f = V.clear($("q-flash"));
    f.appendChild(h("div", { class: "flash-" + kind, role: "status", text: text }));
    clearTimeout(flash._t); flash._t = setTimeout(function () { V.clear(f); }, 9000);
  }
  function renderQueue() {
    var root = V.clear($("queue")), list = S.paused.map(function (k) { return { key: "k" + k.id, ticker: k.ticker, title: "Paused: " + cooloffTitle(k), ts: k.ts, draw: function () { return cooloffCard(k); } }; })
      .concat(S.reviews.map(function (r) { return { key: "r" + r.id, ticker: r.ticker, title: r.headline, ts: r.ts, draw: function () { return card(r); } }; }));
    var n = list.length;
    $("q-count").textContent = n ? String(n) : "";
    S.done.forEach(function (d) { root.appendChild(doneCard(d)); });
    if (!n) {
      if (!S.done.length) root.appendChild(h("p", { class: "empty" }, h("b", { text: "Nothing needs you right now. " }), "When the agent proposes an order or a change to a strategy, it shows up here. Nothing happens until you approve it."));
      place(); return;
    }
    // the chosen stock's cards come first; one card is open, the rest are a line each
    if (S.ticker) list = list.filter(function (x) { return x.ticker === S.ticker; }).concat(list.filter(function (x) { return x.ticker !== S.ticker; }));
    if (!list.some(function (x) { return x.key === S.open; })) S.open = list[0].key;
    list.forEach(function (x) {
      if (x.key === S.open) { var c = x.draw(); c.setAttribute("tabindex", "-1"); root.appendChild(c); return; }
      root.appendChild(h("button", { type: "button", class: "card-row", "aria-expanded": "false", onclick: function () {
        S.open = x.key; renderQueue();
        var c = root.querySelector("article.card:not(.done)"); if (c) { c.focus({ preventScroll: true }); c.scrollIntoView({ block: "nearest" }); }
      } }, h("span", { class: "t", text: x.title }), h("span", { class: "w", text: V.when(x.ts) })));
    });
    place();
  }
  function loadQueue() {
    return V.api("/reviews").then(function (d) {
      S.reviews = d.reviews; S.paused = d.cooloffs || [];
      S.pendingIds = d.reviews.map(function (r) { return r.id; }).join(",");
      // keep a half-typed reason: leave the open card alone while its field has text
      var typing = document.activeElement && document.activeElement.closest && document.activeElement.closest("#queue") && document.activeElement.value;
      if (!typing) renderQueue();
      renderBook(); renderPrompts();
    }).catch(function (e) { V.clear($("queue")).appendChild(h("p", { class: "flash-err", text: "Could not load Action needed: " + e.message })); });
  }

  /* ---- chat ------------------------------------------------------------------------------------- */
  function scrollChat() { var l = $("agent"); l.scrollTop = l.scrollHeight; }
  function renderCtx() {
    var root = V.clear($("chat-ctx")), on = !!(S.ticker && S.ctxShare);  // the server ignores context for other accounts
    $("chat-input").setAttribute("placeholder", on && S.ctxOn ? "Ask about " + S.ticker : "Ask your agent");
    if (!on) return;
    root.appendChild(h("span", { text: S.ctxOn ? "It is told you are looking at " + S.ticker + "." : "It is not told what you are looking at." }));
    root.appendChild(h("button", { type: "button", class: "link", text: S.ctxOn ? "Don't share" : "Share " + S.ticker, onclick: function () { S.ctxOn = !S.ctxOn; renderCtx(); } }));
  }
  /* Suggestions follow the stock on screen. The demo's scripted questions are
     sent as they are; the others fill the box so the owner can change them. */
  function renderPrompts() {
    var pr = V.clear($("chat-prompts")), list;
    if (S.prompts.length) {
      var known = items().map(function (i) { return i.ticker; });
      list = S.prompts.filter(function (p) {
        var about = known.filter(function (t) { return new RegExp("\\b" + t + "\\b").test(p); })[0];
        if (about && S.ticker && about !== S.ticker) return false;
        if (about && /\b(waiting|order|proposed)\b/i.test(p) && !waiting(about)) return false;
        return true;
      });
    } else if (S.ticker) {
      var t = S.ticker, d = items().some(function (i) { return i.ticker === t && i.strats.length; });
      list = [waiting(t) ? "Why did you propose this for " + t + "?" : "What changed for " + t + " this week?", d ? "Is my " + t + " stop still right?" : "Draft a strategy for " + t + ".", "What would make you sell " + t + "?"];
    } else list = items().length ? ["How is my portfolio doing against my plan?", "Which holding needs attention first?", "Draft a strategy for a stock I am watching."] : [];
    list.forEach(function (p) {
      pr.appendChild(h("button", { type: "button", class: "link", text: p, onclick: function () { if (S.prompts.length) { $("chat-input").value = p; send(); } else fillChat(p); } }));
    });
  }
  function msgEl(m) {
    if (m.role === "user") return h("div", { class: "msg-u" }, m.text,
      m.context && m.context.ticker ? h("span", { class: "ctx", text: "while viewing " + m.context.ticker }) : null);
    if (m.role === "system") return h("div", { class: "msg-s", text: m.text });
    var el = h("div", { class: "msg-a md" + (m.interim ? " interim" : "") });
    if (m.tools && m.tools.length) el.appendChild(h("div", { class: "step" }, h("i"), "Looked up: " + m.tools.map(function (t) { return t.replace(/_/g, " "); }).join(", ")));
    el.appendChild(h("div", { class: "md", html: m.html || null, text: m.html ? null : m.text }));
    return el;
  }
  function loadChat() {
    return V.api("/chat/history?limit=60").then(function (d) {
      var log = V.clear($("chat-log"));
      S.ctxShare = d.context_sharing === true; renderCtx();
      if (d.llm_error) log.appendChild(h("div", { class: "flash-err", title: d.llm_error, text: "The agent has no AI model to think with yet. Connect one in Setup, step 1, or in Settings." }));
      if (!d.messages.length && !d.llm_error) log.appendChild(h("p", { class: "empty", text: "Ask about a stock you are thinking about, what you hold, or why something was proposed. The agent can propose orders and strategy changes; you approve them." }));
      d.messages.forEach(function (m) { log.appendChild(msgEl(m)); });
      S.prompts = d.demo_prompts || []; renderPrompts();
      S.live = null;
      if (d.in_flight) startLive({ turn_id: d.in_flight.id, text: d.in_flight.text }, true);
      scrollChat();
    }).catch(function (e) { V.clear($("chat-log")).appendChild(h("p", { class: "flash-err", text: "Could not load the conversation: " + e.message + "." })); });
  }
  function startLive(ev, fromHistory) {
    if (S.live && S.live.id === ev.turn_id) return;
    var log = $("chat-log");
    var empty = log.querySelector(".empty"); if (empty) empty.remove();
    if (!fromHistory || !S.live) {
      if (!S.pendingUser || S.pendingUser !== ev.turn_id) log.appendChild(h("div", { class: "msg-u", text: ev.text }));
    }
    var steps = h("div", { class: "steps" }), body = h("div", { class: "pre" });
    steps.appendChild(h("div", { class: "step run" }, h("i"), "Thinking"));
    log.appendChild(h("div", { class: "msg-a" }, steps, body));
    S.live = { id: ev.turn_id, steps: steps, body: body, text: "" };
    setBusy(true); scrollChat();
  }
  function setBusy(b) { S.busy = b; $("chat-send").disabled = b; $("chat-send").textContent = b ? "Answering…" : "Send"; }
  function markStepsDone() { if (S.live) S.live.steps.querySelectorAll(".step.run").forEach(function (s) { s.className = "step done"; }); }
  function send() {
    var input = $("chat-input"), text = input.value.trim();
    if (!text || S.busy) return;
    var body = { text: text };
    if (S.ctxShare && S.ctxOn && S.ticker) body.context = { ticker: S.ticker, strategy_id: S.strategy };
    setTab("chat"); setBusy(true);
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
  function flashChat(text) { $("chat-log").appendChild(h("div", { class: "flash-err", text: text })); scrollChat(); }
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

  /* ---- finish setting up -------------------------------------------------------------------------- */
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
    if (!$("your-plan") || !$("desk-plan")) return;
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
      S.onboarding = o; renderEmpty();
      var box = $("setup-list"), wasOpen = box.querySelector("details[open]"); V.clear(box);
      box.hidden = !o.show;
      // The wizard's "Start the conversation" leaves the interview pending:
      // the first Desk load opens it, once (the server refuses a second start).
      if (o.interview === "pending" && !S.kicked) { S.kicked = true; startInterview(); }
      if (!o.show) return;
      function row(it) {
        var action = null;
        if (it.action === "interview") action = h("button", { type: "button", class: "btn small", text: "Start now", onclick: startInterview });
        if (it.action === "skip") action = h("button", { type: "button", class: "btn small", text: "Stop the questions", onclick: function () { V.api("/onboarding/interview/skip", { body: {} }).then(loadOnboarding); } });
        return h("li", { class: it.done ? "done" : "" }, h("span", { class: "mark", "aria-hidden": "true", text: it.done ? "✓" : "" }),
          h("div", { class: "what" }, h("a", { href: it.href, text: it.label }), h("span", { class: "sr", text: it.done ? " (done)" : " (to do)" }), h("div", { class: "why", text: it.detail })), action);
      }
      var first = o.items.filter(function (i) { return !i.optional; }), later = o.items.filter(function (i) { return i.optional; });
      box.appendChild(h("div", { class: "sech" }, h("h2", { text: o.required_all_done ? "You are set up" : "Finish setting up" }),
        h("span", { class: "s mute", text: o.required_all_done ? "The rest is optional." : o.required_done + " of " + o.required_total + " done" }), h("span", { class: "grow" }),
        h("button", { type: "button", class: "link", text: "Hide this list", onclick: function () { V.api("/onboarding/dismiss", { body: {} }).then(loadOnboarding); } })));
      if (!o.required_all_done) box.appendChild(h("ul", null, first.map(row)));
      box.appendChild(h("details", { class: "fold", open: !!wasOpen }, h("summary", { text: "Optional, whenever you like (" + later.filter(function (i) { return i.done; }).length + " of " + later.length + " done)" }),
        h("ul", null, later.map(row)), h("p", null, h("a", { href: "/help/words", text: "What do these words mean?" }))));
    }).catch(function () {});
  }

  /* ---- since you last looked ------------------------------------------------------------------------ */
  function loadCatchup() {
    V.api("/catchup").then(function (d) {
      var box = V.clear($("catchup")), c = d.catchup;
      box.hidden = !c;
      if (!c) return;
      var away = c.away_hours >= 48 ? Math.round(c.away_hours / 24) + " days" : Math.round(c.away_hours) + " hours";
      var report = c.headlines.filter(function (e) { return e.kind === "report"; })[0];
      /* the nightly review in the sentence is the link to it */
      var said = [], parts = c.sentence.split(", ");
      parts.forEach(function (x, i) {
        x = x.replace("daily reflection", "nightly review").replace(/rule fire(s?)$/, "rule$1 fired");
        said.push(i ? ", " : "", report && x.indexOf("nightly review") >= 0 ? h("a", { href: report.link, text: x }) : x);
      });
      var list = h("ul", { hidden: true, class: "s" }, c.headlines.map(function (e) { return h("li", null, e.link ? h("a", { href: e.link, text: V.eventTitle(e) }) : V.eventTitle(e)); }), h("li", null, h("a", { href: "/timeline", text: "Everything, on the timeline" })));
      box.appendChild(h("p", { "aria-label": "Since you last looked" }, h("b", { text: isPhone() ? away + " away: " : "Since you last looked, " + away + " ago: " }), said, "."));
      box.appendChild(h("button", { type: "button", class: "link", "aria-expanded": "false", text: "What happened", onclick: function (e) { list.hidden = !list.hidden; e.currentTarget.setAttribute("aria-expanded", String(!list.hidden)); } }));
      box.appendChild(h("button", { type: "button", class: "link", text: "Dismiss", onclick: function () { V.api("/catchup/dismiss", { body: {} }).then(loadCatchup); } }));
      box.appendChild(list);
    }).catch(function () {});
  }

  /* ---- loading and live updates ------------------------------------------------------------------------ */
  function renderLists() { renderBook(); if (!S.ticker) { renderHoldings(); renderTracks(); } renderEmpty(); }
  function loadStrategies() { return V.api("/strategies").then(function (d) { S.strategies = d.strategies; S.drafts = (d.waiting_drafts || []).map(function (x) { return { id: x.id, ticker: x.ticker, name: x.name, status: "proposed", rules: [], review_id: x.review_id }; }); if (S.loaded) renderLists(); }); }
  function loadPortfolio() {
    return Promise.all([V.api("/positions"), V.api("/portfolio")]).then(function (x) { x[1].positions = x[0].positions; renderHero(x[1]); if (S.loaded) renderLists(); });
  }
  /* Draw the chosen view. */
  function show() {
    $("v-port").hidden = !!S.ticker; $("v-asset").hidden = !S.ticker;
    $("setup-list").classList.toggle("sr", !!S.ticker);
    place(); renderLists(); renderCtx(); renderPrompts();
    if (S.loaded) renderQueue();
    loadFocus();
  }

  V.on("tick", function (p) {
    if (!p.positions) return;
    renderHero(p);
    if (p.quotes) S.strategies.forEach(function (s) {
      var q = p.quotes[s.ticker]; if (q) { s.price = q.price; s.day_change_pct = q.day_change_pct; }
    });
    // redrawing under the keyboard would drop the focus
    var a = document.activeElement;
    if (!a || !a.closest("#book, #hold-table, #tracks")) renderLists();
    if (S.ticker && !(a && a.closest("#focus-head"))) renderHead();
  });
  V.on("reviews", function (d) { loadOnboarding();
    var ids = d.pending_ids.slice().sort(function (a, b) { return b - a; }).join(",");
    if (ids !== S.pendingIds) { loadQueue(); loadStrategies(); loadFocus(); loadCatchup(); }
  });
  V.on("activity", function () { refreshDone(); loadStrategies(); loadFocus(); loadCatchup(); loadOnboarding(); });

  document.addEventListener("DOMContentLoaded", function () {
    readHash(); place();
    document.addEventListener("visibilitychange", function () { if (!document.hidden) loadPlan(); });
    window.addEventListener("pageshow", function (e) { if (e.persisted) loadPlan(); });
    function moved() { var t = S.ticker, st = S.strategy; readHash(); if (t !== S.ticker || st !== S.strategy) { S.open = null; show(); } }
    window.addEventListener("hashchange", moved); window.addEventListener("popstate", moved);
    phone.addEventListener("change", function () { place(); setTab($("desk").getAttribute("data-tab"), true); });
    document.querySelectorAll("[data-tabbtn]").forEach(function (b, i, all) {
      b.addEventListener("click", function () { setTab(b.getAttribute("data-tabbtn")); });
      b.addEventListener("keydown", function (e) { if (e.key === "ArrowLeft" || e.key === "ArrowRight") { var o = all[1 - i]; o.focus(); o.click(); } });
    });
    $("back").addEventListener("click", function () { select(null, null); });
    $("chat-back").addEventListener("click", function () { setTab("chart"); });
    document.querySelectorAll("#range button").forEach(function (b) {
      b.addEventListener("click", function () {
        document.querySelectorAll("#range button").forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
        S.days = +b.getAttribute("data-days"); loadFocus();
      });
    });
    $("chat-form").addEventListener("submit", function (e) { e.preventDefault(); send(); });
    $("chat-input").addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
    });
    $("chat-input").addEventListener("input", autosize);
    Promise.all([loadPortfolio(), loadStrategies(), loadQueue()]).then(function () { S.loaded = true; show(); })
      .catch(function (e) { $("s-broker").hidden = false; $("s-broker").textContent = "Could not load the desk: " + e.message; });
    loadChat(); loadCatchup(); loadOnboarding(); loadReturn();
    setInterval(function () { if (!document.hidden) loadReturn(); }, 5 * 60 * 1000);
  });
})();
