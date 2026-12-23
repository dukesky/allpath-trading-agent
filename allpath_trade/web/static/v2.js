/* AllPath V2 shared front-end: DOM helpers, formatting, the JSON API,
   the live SSE stream and the price chart. No build step, no framework.
   Every string from the server goes into the DOM as text (textContent);
   the only HTML inserted is `*_html` fields the server rendered through
   its own escape-first markdown renderer (web/markdown.py). */
(function () {
  "use strict";

  function h(tag, attrs) {
    var el = document.createElement(tag);
    if (attrs) {
      for (var k in attrs) {
        var v = attrs[k];
        if (v === null || v === undefined || v === false) continue;
        if (k === "class") el.className = v;
        else if (k === "text") el.textContent = v;
        else if (k === "html") el.innerHTML = v;
        else if (k.slice(0, 2) === "on") el.addEventListener(k.slice(2), v);
        else el.setAttribute(k, v === true ? "" : v);
      }
    }
    for (var i = 2; i < arguments.length; i++) add(el, arguments[i]);
    return el;
  }
  function add(el, c) {
    if (c === null || c === undefined || c === false) return;
    if (Array.isArray(c)) { c.forEach(function (x) { add(el, x); }); return; }
    el.appendChild(typeof c === "object" ? c : document.createTextNode(String(c)));
  }
  function clear(el) { while (el && el.firstChild) el.removeChild(el.firstChild); return el; }

  var money0 = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
  var money2 = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 });
  function money(v, dp) {
    if (v === null || v === undefined || isNaN(v)) return "—";
    return (dp === 0 ? money0 : money2).format(v);
  }
  function signedMoney(v) {
    if (v === null || v === undefined || isNaN(v)) return "—";
    return (v > 0 ? "+" : v < 0 ? "−" : "") + money2.format(Math.abs(v));
  }
  function pct(v, signed) {
    if (v === null || v === undefined || isNaN(v)) return "—";
    var s = Math.abs(v).toFixed(Math.abs(v) < 10 ? 2 : 1) + "%";
    if (!signed) return (v < 0 ? "−" : "") + s;
    return (v > 0 ? "+" : v < 0 ? "−" : "") + s;
  }
  function price(v) { return v === null || v === undefined ? "—" : money2.format(v); }
  function tone(v) { return v > 0 ? "up" : v < 0 ? "down" : "flat"; }
  function qty(v) { return v === null || v === undefined ? "—" : (+v).toLocaleString("en-US", { maximumFractionDigits: 4 }); }
  function when(ts) {
    if (!ts) return "";
    var d = new Date(ts); if (isNaN(d)) return "";
    var s = (Date.now() - d.getTime()) / 1000;
    if (s < 60) return "just now";
    if (s < 3600) return Math.floor(s / 60) + "m ago";
    if (s < 86400) return Math.floor(s / 3600) + "h ago";
    if (s < 86400 * 7) return Math.floor(s / 86400) + "d ago";
    return d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  }
  function clock(ts) {
    var d = new Date(ts); if (isNaN(d)) return "";
    // Days are cut in US Eastern time (the market's day), so times are too.
    return d.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", timeZone: "America/New_York" }) + " ET";
  }
  function day(ts) {
    var d = new Date(ts); if (isNaN(d)) return "";
    return d.toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "America/New_York" });
  }

  function account() { return document.body.getAttribute("data-account") || "paper"; }
  function api(path, opts) {
    var sep = path.indexOf("?") >= 0 ? "&" : "?";
    var url = "/api/v1" + path + sep + "account=" + encodeURIComponent(account());
    opts = opts || {};
    var init = { credentials: "same-origin", headers: { "Accept": "application/json" } };
    if (opts.body !== undefined) {
      init.method = "POST"; init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    } else if (opts.method) { init.method = opts.method; }
    return fetch(url, init).then(function (r) {
      if (r.status === 401) { location.href = "/login?next=" + encodeURIComponent(location.pathname + location.search); throw new Error("signed out"); }
      return r.json().catch(function () { return { detail: "the server had an error (" + r.status + ")" }; }).then(function (j) { if (!r.ok && !opts.allowError) { var e = new Error(j.detail || j.error || ("HTTP " + r.status)); e.status = r.status; e.body = j; throw e; } j._status = r.status; return j; });
    });
  }
  /* Approve and reject go through the form endpoints. Approve answers with
     what really happened when JSON is asked for (web/approval_result.py; a
     409 is an answer too). The others answer with a redirect to
     /reviews?notice=... or ?error=..., read off the final URL. */
  function resolveReview(url, note) {
    var body = new URLSearchParams();
    if (note !== undefined) body.set("note", note);
    return fetch(url, { method: "POST", credentials: "same-origin", body: body,
      headers: { "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json" } }).then(function (r) {
      if (r.status === 401) { location.href = "/login?next=" + encodeURIComponent(location.pathname + location.search); throw new Error("signed out"); }
      if ((r.headers.get("Content-Type") || "").indexOf("application/json") >= 0) return r.json().then(function (j) {
        var said = j.say || j.message || j.detail || "";
        return { ok: j.ok === true, outcome: j.outcome || null, message: said, error: j.ok === true ? null : plainRefusal(said), next: j.next || null };
      });
      var u = new URL(r.url, location.href), q = u.searchParams;
      return { ok: r.ok && !q.get("error"), outcome: null, message: q.get("notice") || "", error: q.get("error") ? plainRefusal(q.get("error")) : (r.ok ? null : "The server answered with an error (" + r.status + ")."),
               notice: q.get("notice"), next: q.get("next") };
    });
  }

  var ELSEWHERE = "That item was already decided elsewhere.";
  function plainRefusal(text) {
    var was = /review \d+ is (\w+), not pending/.exec(text || "");
    if (was) return was[1] === "superseded" ? "That item is closed: a newer proposal replaced it." : was[1] === "expired" ? "That item is closed: it expired unanswered." : ELSEWHERE;
    return String(text || "Not processed.").replace(/^Not processed: (.)/, function (_, c) { return "Not done. " + c.toUpperCase(); });
  }
  /* What a decision led to, in the words the card then shows. */
  var SETTLED = { filled: "Done", applied: "Done", partially_filled: "Partly filled", queued: "Sent, not filled yet", refused: "Not placed",
                  failed: "Something went wrong", left_pending: "Not done, still waiting", not_processed: "Not done", not_found: "Not done" };
  function settled(res, rejected) {
    return { text: res.error || (rejected ? "Nothing was placed or changed." : res.message || "Done."), bad: !res.ok && res.error !== ELSEWHERE, outcome: res.outcome,
      label: res.ok && rejected ? "Rejected" : res.error === ELSEWHERE ? "Already decided" : SETTLED[res.outcome] || (res.ok ? "Done" : "Not done"),
      /* A strategy draft just approved: the next step is its page (Activate). */
      next: res.ok && res.next && /^\/strategies\/[A-Za-z0-9][A-Za-z0-9_-]*$/.test(res.next) ? res.next : null };
  }
  /* The result takes the place of the buttons, and the focus. */
  function resultBox(d) {
    return h("div", { class: "result" + (d.bad ? " bad" : ""), role: d.bad ? "alert" : "status", tabindex: -1 },
      h("b", { text: d.label }), h("p", { text: d.text }), d.next ? h("p", null, h("a", { href: d.next, text: "Open its strategy page to activate it" })) : null);
  }

  /* ---- who decides ------------------------------------------------------
     The owner's switch for one strategy. `d` is a strategy from the API;
     `after(error)` runs once the server has answered, `again()` when the
     owner tries once more, so an old error goes away. */
  var DECIDES = { notify: "Alerts only", confirm: "Ask me each time", auto: "Runs by itself" };
  var DECIDES_MORE = { notify: "You hear about it when a rule fires. No order is made.",
                       confirm: "A rule that fires makes an order card. Nothing is placed until you approve it.",
                       auto: "Rules place orders without asking you. The safety limits still apply." };
  var STALE = "A change to this strategy is waiting for you. Changing who decides makes it out of date for good: it could not be approved any more, and the agent would have to propose it again.";
  function whoDecides(d, after, again) {
    var c = d.authorization_control, now = d.authorization;
    var root = h("div", { class: "who", role: "group", "aria-label": "When a rule fires" });
    root.appendChild(h("span", { class: "who-k", text: "When a rule fires" }));
    if (!c || !c.editable) {
      root.appendChild(h("b", { text: DECIDES[now] || now }));
      if (c && c.locked_reason) root.appendChild(h("p", { class: "s mute", text: c.locked_reason }));
      return root;
    }
    var waits = (d.pending || []).some(function (x) { return x.kind === "strategy_revision" && !x.cannot_apply; });
    var said = h("p", { class: "s", role: "alert" }), seg = h("div", { class: "seg" });
    c.choices.forEach(function (x) {
      var blocked = x === "auto" && now !== "auto" && c.auto_blocked_reason;
      seg.appendChild(h("button", { type: "button", "aria-pressed": String(x === now), disabled: !!blocked, text: DECIDES[x] || x, onclick: function () {
        if (x === now) return;
        said.remove(); d.who_error = null; if (again) again();
        var ask = [];
        if (x === "auto") ask.push(c.auto_warning.replace('With "auto", this', "This"));
        if (waits) ask.push(STALE);
        (ask.length ? window.Ask.ask({ title: "Change to \"" + DECIDES[x] + "\"?", text: ask.join("\n"), yes: "Change it" }) : Promise.resolve(true)).then(function (sure) {
          if (!sure) return;
          seg.querySelectorAll("button").forEach(function (b) { b.disabled = true; });
          return api("/strategies/" + encodeURIComponent(d.id) + "/authorization", { body: { authorization: x, confirm: x === "auto" ? "auto" : "", expected: now } })
            .then(function () { after(null); }).catch(function (e) { after(e.message); });
        });
      } }));
    });
    root.appendChild(seg);
    root.appendChild(h("p", { class: "s mute", text: DECIDES_MORE[now] || "" }));
    if (c.auto_blocked_reason && now !== "auto") root.appendChild(h("p", { class: "s mute", text: "\"Runs by itself\" is not available: " + c.auto_blocked_reason }));
    if (waits) root.appendChild(h("p", { class: "s", text: STALE }));
    if (d.who_error) { said.className = "flash-err"; said.textContent = "Not changed. " + d.who_error; root.appendChild(said); }
    return root;
  }

  /* one order in the grouped timeline */
  var OUTCOME = { filled: "Filled", partially_filled: "Partly filled", placed: "Sent, no fill recorded", not_placed: "Not placed",
                  waiting: "Waiting for you", rejected: "Rejected", expired: "Expired unanswered", superseded: "Replaced by a newer one" };

  /* ---- live stream ---------------------------------------------------- */
  var handlers = {}, source = null, liveEl = null, retry = 0;
  function on(type, fn) { (handlers[type] = handlers[type] || []).push(fn); }
  function fire(type, data) { (handlers[type] || []).forEach(function (fn) { try { fn(data); } catch (e) { console.error(e); } }); }
  function setLive(state) {
    liveEl = liveEl || document.getElementById("v-live");
    if (!liveEl) return;
    liveEl.className = "v-live " + state;
    var label = liveEl.querySelector("span");
    if (label) label.textContent = state === "on" ? "Live updates on" : state === "off" ? "Reconnecting" : "Connecting";
  }
  var TYPES = ["hello", "tick", "reviews", "activity", "chat.start", "chat.thinking", "chat.tool",
               "chat.delta", "chat.done", "chat.error", "chat.note", "plan"];
  function connect() {
    if (!window.EventSource) return;
    setLive("");
    source = new EventSource("/api/v1/stream?account=" + encodeURIComponent(account()));
    source.onopen = function () { retry = 0; setLive("on"); };
    source.onerror = function () {
      setLive("off");
      if (source.readyState === 2) { source = null; retry++; setTimeout(connect, Math.min(30000, 1500 * retry)); }
    };
    TYPES.forEach(function (t) {
      source.addEventListener(t, function (ev) {
        var data; try { data = JSON.parse(ev.data); } catch (e) { return; }
        fire(t, data);
      });
    });
  }
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible" && !source &&
        document.body.getAttribute("data-live") !== "off") connect();
  });

  /* nav pending badge follows the stream on every V2 page */
  function badge(n) {
    document.querySelectorAll("[data-pending-count]").forEach(function (el) {
      el.textContent = n ? String(n) : ""; el.hidden = !n; el.title = n ? n + " need your action" : "";
    });
  }
  on("reviews", function (d) { badge(d.pending_count); });

  /* ---- words and marks shared by the pages ------------------------------- */
  /* A gain or a loss: an arrow, the size, and the colour. Never colour alone. */
  function delta(amount, percent) {
    var v = amount !== null && amount !== undefined ? amount : percent;
    if (v === null || v === undefined || isNaN(v)) return h("span", { class: "mute", text: "—" });
    var pc = percent === null || percent === undefined || isNaN(percent) ? null : Math.abs(percent).toFixed(Math.abs(percent) < 10 ? 2 : 1) + "%";
    var both = amount !== null && amount !== undefined;
    return h("span", { class: "nowrap " + (v > 0 ? "up" : v < 0 ? "down" : "mute") }, (v > 0 ? "▲ " : v < 0 ? "▼ " : "") + (both ? money(Math.abs(amount)) : pc),
      both && pc ? h("span", { class: "pc", text: " (" + pc + ")" }) : null);
  }
  function cap(t) { t = String(t || ""); return t.charAt(0).toUpperCase() + t.slice(1); }
  /* A rule as a sentence; the exact rule when it cannot be put into words. */
  function sentence(r) {
    if (r.sentence) return document.createTextNode(r.sentence + ".");
    return h("span", null, cap(r.action) + " when ", h("code", { text: r.condition }));
  }
  /* The price levels in a strategy's rules. A gain or loss rule becomes a
     price through the average cost, when there is one. When one rule needs
     two of them at once, the level is where both hold. */
  function levels(rules, avg) {
    var out = [];
    (rules || []).forEach(function (r) {
      var mine = {}, either = /\bor\b/.test(r.condition || "");
      if (/\bnot\b/.test(r.condition || "")) return;  // no single price says when it fires
      var cost = /^\s*price\s*([<>]=?)\s*avg_entry_price\s*$/.exec(r.condition || "");
      (cost && avg ? [{ var: "price", op: cost[1], value: avg }] : r.thresholds || []).forEach(function (t) {
        var price = t.var === "price" ? t.value : t.var === "pnl_pct" && avg ? avg * (1 + t.value / 100) : null;
        if (!(price > 0) || t.op === "==") return;
        var below = t.op.charAt(0) === "<", act = String(r.action).toLowerCase();
        var kind = act.indexOf("sell") === 0 ? (below ? "stop" : "take") : act.indexOf("buy") === 0 ? "buy" : "note";
        var name = kind === "stop" ? "Stop" : kind === "take" ? "Take profit" : kind === "buy" ? (below ? "Buy below" : "Buy above") : (below ? "Below" : "Above");
        var was = mine[below];
        if (was && !either) { was.price = below ? Math.min(was.price, price) : Math.max(was.price, price); return; }
        out.push(mine[below] = { kind: kind, below: below, price: price, name: name, rule: r.id, state: r.state });
      });
    });
    return out;
  }
  /* a level the way it was written: $480, $187.50, $1,234.50 */
  function short(v) { var x = Math.round(v * 100) / 100; return x.toLocaleString("en-US", { minimumFractionDigits: x % 1 ? 2 : 0, maximumFractionDigits: 2 }); }
  function met(l, price) { return l.below ? price < l.price : price > l.price; }
  var LEVEL = { stop: "Stop at $", take: "Takes profit above $" };
  function levelWords(l) { return (LEVEL[l.kind] || (l.kind === "buy" ? "Buys " : "Alerts ") + (l.below ? "below $" : "above $")) + short(l.price); }
  /* "Buys below $480, 5.0% away", for the level nearest to the price. */
  function nearest(lv, price) {
    if (!lv.length || !price) return "";
    var hit = lv.filter(function (l) { return l.state !== "disabled" && met(l, price); })[0];
    if (hit) return levelWords(hit) + ", reached";
    var l = lv.slice().sort(function (a, b) { return Math.abs(a.price - price) - Math.abs(b.price - price); })[0];
    return levelWords(l) + ", " + (Math.abs(l.price / price - 1) * 100).toFixed(1) + "% away";
  }
  /* the average cost, when it is really known */
  function cost(p) { return p && p.cost_known !== false ? p.avg_entry_price : null; }
  /* One stock's rules on a scale of 25% either side of today's price. */
  function lane(lv, price) {
    var RANGE = 25, box = h("span", { class: "lane" }), bed = h("span", { class: "bed" });
    function at(v) { return Math.max(0, Math.min(100, ((v / price - 1) * 100 + RANGE) / (2 * RANGE) * 100)); }
    box.appendChild(bed);
    lv.forEach(function (l) {
      var x = at(l.price);
      bed.appendChild(h("i", { class: "z " + l.kind + " " + (l.below ? "below" : "above"), style: "width:" + (l.below ? x : 100 - x).toFixed(2) + "%" }));
    });
    box.appendChild(h("i", { class: "now" }));
    var last = -100, gap = window.matchMedia("(max-width: 860px)").matches ? 32 : 17;
    lv.slice().sort(function (a, b) { return a.price - b.price; }).forEach(function (l) {
      var x = at(l.price), off = Math.abs(l.price / price - 1) * 100 > RANGE;
      var edge = x < 14 ? "a0" : x > 84 ? "a1" : "", pos = edge === "a0" ? 0 : edge === "a1" ? 100 : x;
      if (pos - last < gap) return;  // a label that would sit on the one before it; the list below has every rule
      last = pos;
      box.appendChild(h("span", { class: "lb " + edge, style: "left:" + pos + "%", text: (off && x < 50 ? "← " : "") + l.name + " " + short(l.price) + (off && x > 50 ? " →" : "") }));
    });
    return box;
  }

  /* The server's plain title; the stored one is a fallback. */
  function eventTitle(e) { return e.type === "event" ? eventTitle(e.steps[0]) : e.say || e.title; }

  /* What a rule does when it fires, and whether anything watches it. */
  function ruleHow(d, r) {
    if (d.authorization === "notify") return "Alerts you only";
    if (r.type !== "hard") return "The agent reviews it first";
    return d.authorization === "auto" ? "Places the order itself" : "Asks you straight away";
  }
  function ruleState(d, r) {
    if (r.state === "armed" && d.status !== "active") return d.status === "paused" ? "Paused" : d.status === "archived" ? "Not watched" : "Not watching yet";
    return r.state === "armed" ? "Watching" : r.state === "triggered" ? "Fired" : cap(r.state);
  }

  /* ---- charts -------------------------------------------------------------
     One drawing routine for every line chart: round ticks in the left gutter,
     names at the line ends or level words on the right, never on each other. */
  var NS = "http://www.w3.org/2000/svg";
  function s(tag, attrs, parent) {
    var el = document.createElementNS(NS, tag);
    for (var k in attrs) if (attrs[k] !== null && attrs[k] !== undefined) el.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(el);
    return el;
  }
  function ticks(lo, hi, n) {
    var raw = (hi - lo) / n, p = Math.pow(10, Math.floor(Math.log(raw) / Math.LN10));
    var m = [1, 2, 2.5, 5, 10].filter(function (k) { return k * p >= raw; })[0] * p, out = [];
    for (var v = Math.ceil(lo / m) * m; v <= hi + m * 1e-6; v += m) out.push(+v.toFixed(8));
    return out;
  }
  var pen = null;
  function width(text) {
    pen = pen || document.createElement("canvas").getContext("2d");
    pen.font = "500 12px " + (getComputedStyle(document.body).fontFamily || "sans-serif");
    return pen.measureText(text).width;
  }
  function dayLabel(t, year) {
    var o = { month: "short", day: "numeric", timeZone: "America/New_York" }; if (year) o.year = "numeric";
    return new Date(t).toLocaleDateString("en-US", o);
  }
  /* o: series [{name, color, dash, points:[[ms, value]], end}], pct, levels
     [{value, text, brief, color}], quiet (a dotted level), marks [{t, value,
     text, kind}], label, fill, endColor. Redraws itself when its box changes. */
  function plot(el, o) {
    el._plot = o;
    if (!el._ro && window.ResizeObserver) {
      el._w = el.clientWidth;
      el._ro = new ResizeObserver(function () { if (el._plot && el.clientWidth && Math.abs(el.clientWidth - el._w) > 2) plot(el, el._plot); });
      el._ro.observe(el);
    }
    var W = el.clientWidth, H = el.clientHeight; el._w = W;
    if (!W || !H) return;
    clear(el);
    var main = o.series[0].points, t0 = main[0][0], t1 = main[main.length - 1][0], top = 10, bottom = 24;
    var vals = [];
    o.series.forEach(function (x) { x.points.forEach(function (p) { vals.push(p[1]); }); });
    var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals), span = (hi - lo) || Math.abs(hi) * .05 || 1;
    /* a level far outside the price range would flatten the line: name it at the edge instead */
    var lv = (o.levels || []).map(function (l) { return { v: l.value, text: l.text, brief: l.brief, color: l.color, dots: l.dots, far: l.value < lo - span * .9 || l.value > hi + span * .9 }; });
    lv.forEach(function (l) { if (!l.far) { lo = Math.min(lo, l.v); hi = Math.max(hi, l.v); } });
    var pad = ((hi - lo) || 1) * .07; lo -= pad; hi += pad;
    var tk = ticks(lo, hi, H < 210 ? 3 : 4).filter(function (v) { return v >= lo && v <= hi; });
    function num(v) { return o.pct ? (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v) + "%" : o.money ? "$" + v.toLocaleString("en-US") : v.toLocaleString("en-US"); }
    var L = Math.ceil(Math.max.apply(null, tk.map(function (v) { return width(num(v)); }).concat([20]))) + 12;
    var labs = lv.map(function (l) { return { l: l, text: l.text, brief: l.brief || l.text }; })
      .concat(o.series.filter(function (x) { return x.end; }).map(function (x, i) { return { s: x, text: x.end, brief: x.brief || x.end, hi: !i }; }));
    var R = Math.max.apply(null, labs.map(function (x) { return width(x.text); }).concat([0]));
    if (R > W * .3) { labs.forEach(function (x) { x.text = x.brief; }); R = Math.max.apply(null, labs.map(function (x) { return width(x.text); }).concat([0])); }
    R = R ? Math.ceil(R) + 14 : 10;
    function X(t) { return L + (W - R - L) * ((t - t0) / ((t1 - t0) || 1)); }
    function Y(v) { return top + (H - top - bottom) * (1 - (v - lo) / (hi - lo)); }
    var svg = s("svg", { viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": o.label, tabindex: 0 });
    tk.forEach(function (v) {
      s("line", { x1: L, x2: W - R, y1: Y(v), y2: Y(v), stroke: "var(--line)" }, svg);
      s("text", { x: 0, y: Y(v) + 4 }, svg).textContent = num(v);
    });
    var n = W - L - R < 300 ? 2 : W < 560 ? 3 : 5;
    for (var i = 0; i <= n; i++) {
      var tt = t0 + (t1 - t0) * i / n;
      s("text", { x: X(tt), y: H - 4, "text-anchor": i === 0 ? "start" : i === n ? "end" : "middle" }, svg).textContent = dayLabel(tt);
    }
    lv.forEach(function (l) {
      if (!l.far) s("line", { x1: L, x2: W - R, y1: Y(l.v), y2: Y(l.v), stroke: "var(" + l.color + ")", "stroke-width": 1.5,
        "stroke-linecap": "round", "stroke-dasharray": l.dots ? "1 4" : "6 4" }, svg);
    });
    o.series.slice().reverse().forEach(function (x) {
      var d = x.points.map(function (p, j) { return (j ? "L" : "M") + X(p[0]).toFixed(1) + " " + Y(p[1]).toFixed(1); }).join("");
      if (o.fill && x === o.series[0]) s("path", { d: d + "L" + X(t1) + " " + (H - bottom) + "L" + L + " " + (H - bottom) + "Z", fill: "var(--ink)", opacity: .05 }, svg);
      s("path", { d: d, fill: "none", stroke: "var(" + x.color + ")", "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round", "stroke-dasharray": x.dash ? "5 4" : null }, svg);
    });
    (o.marks || []).forEach(function (m) {
      if (m.t < t0 || m.t > t1 + 3 * 864e5) return;
      var cx = Math.min(X(m.t), W - R), cy = Y(m.value), g;
      if (m.kind === "fire") g = s("path", { d: "M" + cx + " " + (cy - 6) + "l6 6l-6 6l-6-6z", fill: "var(--ink)", stroke: "var(--sheet)", "stroke-width": 1.5 }, svg);
      else g = s("circle", { cx: cx, cy: cy, r: 5, fill: m.kind === "buy" ? "var(--sheet)" : "var(--ink)", stroke: "var(--ink)", "stroke-width": 2 }, svg);
      s("title", {}, g).textContent = m.text;
    });
    labs.forEach(function (x) { x.y = x.l ? (x.l.far ? (x.l.v < lo ? H - bottom : top) : Y(x.l.v)) : Y(x.s.points[x.s.points.length - 1][1]); });
    labs.sort(function (a, b) { return a.y - b.y; });
    for (i = 1; i < labs.length; i++) if (labs[i].y - labs[i - 1].y < 17) labs[i].y = labs[i - 1].y + 17;
    if (labs.length && labs[labs.length - 1].y > H - bottom + 4) {
      labs[labs.length - 1].y = H - bottom + 4;
      for (i = labs.length - 2; i >= 0; i--) labs[i].y = Math.min(labs[i].y, labs[i + 1].y - 17);
    }
    labs.forEach(function (x) { s("text", { x: W - R + 10, y: x.y + 4, "class": x.l ? (x.l.dots ? "" : "hi") : x.hi ? "hi" : "" }, svg).textContent = x.text + (x.l && x.l.far ? (x.l.v < lo ? " ↓" : " ↑") : ""); });

    var cross = s("line", { y1: top, y2: H - bottom, stroke: "var(--ink-3)", opacity: 0 }, svg);
    var tip = h("div", { class: "tip", role: "status" }), at = main.length - 1;
    function hide() { tip.style.display = "none"; cross.setAttribute("opacity", 0); }
    function show(k) {
      at = Math.max(0, Math.min(main.length - 1, k));
      var t = main[at][0], x = X(t);
      cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("opacity", 1);
      clear(tip).appendChild(h("div", { class: "mute", text: dayLabel(t, true) }));
      o.series.forEach(function (q) {
        var p = q.points === main ? main[at] : q.points.filter(function (z) { return z[0] === t; })[0];
        if (p) tip.appendChild(h("div", null, q.name + " ", h("b", { text: o.pct ? (p[1] < 0 ? "−" : "+") + Math.abs(p[1]).toFixed(2) + "%" : money(p[1]) })));
      });
      (o.marks || []).forEach(function (m) { if (Math.abs(m.t - t) < 864e5 * .75) tip.appendChild(h("div", { text: m.text })); });
      tip.style.display = "block";
      tip.style.left = Math.max(0, x + 12 + tip.offsetWidth > W ? x - 12 - tip.offsetWidth : x + 12) + "px";
    }
    function from(e) {
      var px = e.clientX - svg.getBoundingClientRect().left;
      if (px > W - R + 6) { hide(); return; }
      var t = t0 + (t1 - t0) * (px - L) / (W - R - L), best = 0, bd = Infinity;
      main.forEach(function (p, j) { var d = Math.abs(p[0] - t); if (d < bd) { bd = d; best = j; } });
      show(best);
    }
    svg.style.touchAction = "pan-y";
    svg.addEventListener("pointermove", from); svg.addEventListener("pointerdown", from);
    svg.addEventListener("pointerleave", hide); svg.addEventListener("blur", hide);
    svg.addEventListener("keydown", function (e) {
      var k = { ArrowLeft: at - 1, ArrowRight: at + 1, Home: 0, End: main.length - 1 }[e.key];
      if (k !== undefined) { e.preventDefault(); show(k); }
    });
    el.appendChild(svg); el.appendChild(tip);
  }

  /* A stock's price with its rule levels, your cost, and what you bought.
     `data` is /api/v1/chart/{ticker}; `lv` comes from levels(). */
  var COLOR = { stop: "--down", take: "--up", buy: "--series", note: "--ink-3" };
  function chart(el, data, lv) {
    var bars = (data && data.bars) || [], avg = data && cost(data.position);
    if (bars.length < 2) { el._plot = null; clear(el).appendChild(h("p", { class: "empty", text: "No price history for this ticker yet." })); return; }
    var pts = bars.map(function (b) { return [new Date(b.t).getTime(), b.c]; });
    function close(t) { return pts.reduce(function (a, b) { return Math.abs(b[0] - t) < Math.abs(a[0] - t) ? b : a; })[1]; }
    var marks = (data.fills || []).map(function (f) {
      var buy = String(f.side).toLowerCase() === "buy";
      return { t: new Date(f.t).getTime(), value: f.price, kind: buy ? "buy" : "sell", text: (buy ? "Bought " : "Sold ") + qty(f.qty) + " at " + price(f.price) };
    }).concat((data.fires || []).map(function (f) {
      var t = new Date(f.t).getTime();
      return { t: t, value: f.price || close(t), kind: "fire", text: words(f.rule_id) + " rule fired" + (f.price ? " at " + price(f.price) : "") };
    }));
    var lines = (lv || []).map(function (l) { return { value: l.price, text: l.name + " " + short(l.price), color: COLOR[l.kind] }; });
    if (avg) lines.push({ value: avg, text: "Your cost " + short(avg), color: "--ink-3", dots: true });
    plot(el, { series: [{ name: data.ticker, color: "--ink", points: pts }], levels: lines, marks: marks, fill: true,
      label: data.ticker + " price, " + dayLabel(pts[0][0], true) + " to " + dayLabel(pts[pts.length - 1][0], true) + ", from " + price(pts[0][1]) + " to " + price(pts[pts.length - 1][1]) +
        (lines.length ? ". Levels: " + lines.map(function (l) { return l.text; }).join(", ") : "") + ". Use the left and right arrow keys to read each day." });
  }
  function words(id) { return cap(String(id || "").replace(/[-_]+/g, " ")); }
  /* What the marks on a price chart mean; only the ones it has. */
  function legend(el, data) {
    clear(el);
    function key(kind, text) {
      var g = s("svg", { viewBox: "0 0 12 12", "aria-hidden": "true" });
      if (kind === "fire") s("path", { d: "M6 0l6 6l-6 6l-6-6z", fill: "var(--ink)" }, g);
      else s("circle", { cx: 6, cy: 6, r: 4.5, fill: kind === "buy" ? "none" : "var(--ink)", stroke: "var(--ink)", "stroke-width": 2 }, g);
      el.appendChild(h("span", null, g, text));
    }
    var sides = {}; (data.fills || []).forEach(function (f) { sides[String(f.side).toLowerCase()] = 1; });
    if (sides.buy) key("buy", "You bought");
    if (sides.sell) key("sell", "You sold");
    if ((data.fires || []).length) key("fire", "A rule fired");
  }

  window.V2 = { h: h, clear: clear, money: money, signedMoney: signedMoney, pct: pct, price: price,
    tone: tone, qty: qty, when: when, clock: clock, day: day, api: api, resolveReview: resolveReview, settled: settled, resultBox: resultBox, badge: badge, ELSEWHERE: ELSEWHERE, whoDecides: whoDecides, DECIDES: DECIDES, OUTCOME: OUTCOME,
    on: on, connect: connect, chart: chart, legend: legend, account: account, plot: plot, delta: delta,
    sentence: sentence, levels: levels, nearest: nearest, cost: cost, ruleHow: ruleHow, ruleState: ruleState, lane: lane, words: words, cap: cap, eventTitle: eventTitle };
  document.addEventListener("DOMContentLoaded", function () {
    if (document.body.getAttribute("data-live") !== "off") connect();
  });
})();
