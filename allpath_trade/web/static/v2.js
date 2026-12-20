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
      return r.json().then(function (j) { if (!r.ok && !opts.allowError) { var e = new Error(j.detail || j.error || ("HTTP " + r.status)); e.status = r.status; e.body = j; throw e; } j._status = r.status; return j; });
    });
  }
  /* Approve/reject go through the EXISTING form endpoints, unchanged. They
     answer with a 303 to /reviews?notice=... or ?error=...; fetch follows
     it and we read the outcome off the final URL. */
  function resolveReview(url, note) {
    var body = new URLSearchParams();
    if (note !== undefined) body.set("note", note);
    return fetch(url, { method: "POST", credentials: "same-origin", body: body,
      headers: { "Content-Type": "application/x-www-form-urlencoded" } }).then(function (r) {
      var u = new URL(r.url, location.href);
      return { ok: r.ok && !u.searchParams.get("error"), error: u.searchParams.get("error"),
               notice: u.searchParams.get("notice"), next: u.searchParams.get("next") };
    });
  }

  /* ---- live stream ---------------------------------------------------- */
  var handlers = {}, source = null, liveEl = null, retry = 0;
  function on(type, fn) { (handlers[type] = handlers[type] || []).push(fn); }
  function fire(type, data) { (handlers[type] || []).forEach(function (fn) { try { fn(data); } catch (e) { console.error(e); } }); }
  function setLive(state) {
    liveEl = liveEl || document.getElementById("v-live");
    if (!liveEl) return;
    liveEl.className = "v-live " + state;
    var label = liveEl.querySelector("span");
    if (label) label.textContent = state === "on" ? "Live" : state === "off" ? "Reconnecting" : "Connecting";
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
  on("reviews", function (d) {
    document.querySelectorAll("[data-pending-count]").forEach(function (el) {
      el.textContent = d.pending_count ? String(d.pending_count) : "";
      el.hidden = !d.pending_count;
    });
  });

  /* ---- chart ------------------------------------------------------------ */
  var NS = "http://www.w3.org/2000/svg";
  function s(tag, attrs, parent) {
    var el = document.createElementNS(NS, tag);
    for (var k in attrs) el.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(el);
    return el;
  }
  var LEVEL_STYLE = {
    stop: { cls: "down", dash: "5 4" }, exit: { cls: "down", dash: "2 4" },
    target: { cls: "up", dash: "5 4" }, add: { cls: "you", dash: "5 4" },
    entry: { cls: "you", dash: "2 4" }, trigger: { cls: "mute", dash: "2 4" }
  };
  function cssVar(name) { return getComputedStyle(document.body).getPropertyValue(name).trim(); }

  function chart(wrap, data, opts) {
    opts = opts || {};
    clear(wrap);
    var bars = (data && data.bars) || [];
    var tip = h("div", { class: "chart-tip", role: "status" });
    if (bars.length < 2) {
      wrap.appendChild(h("div", { class: "v-empty", text: "No price history for this ticker." }));
      return;
    }
    var W = wrap.clientWidth || 600, H = wrap.clientHeight || 300;
    var padL = 8, padR = 74, padT = 12, padB = 22;
    var col = { line: cssVar("--v-ink"), grid: cssVar("--v-line-2"), mute: cssVar("--v-mute"),
      up: cssVar("--v-up"), down: cssVar("--v-down"), you: cssVar("--v-you"), agent: cssVar("--v-agent"),
      panel: cssVar("--v-panel") };
    var closes = bars.map(function (b) { return b.c; });
    var lo = Math.min.apply(null, bars.map(function (b) { return b.l; }));
    var hi = Math.max.apply(null, bars.map(function (b) { return b.h; }));
    var span = hi - lo || hi * 0.05;
    var levels = (data.levels || []).filter(function (l) { return l.price > 0; });
    var near = levels.filter(function (l) { return l.price >= lo - span * 0.6 && l.price <= hi + span * 0.6; });
    near.forEach(function (l) { lo = Math.min(lo, l.price); hi = Math.max(hi, l.price); });
    var avg = data.position && data.position.avg_entry_price;
    if (avg && avg >= lo - span && avg <= hi + span) { lo = Math.min(lo, avg); hi = Math.max(hi, avg); }
    var pad = (hi - lo) * 0.06; lo -= pad; hi += pad;
    var t0 = new Date(bars[0].t).getTime(), t1 = new Date(bars[bars.length - 1].t).getTime();
    function x(t) { return padL + (W - padL - padR) * ((t - t0) / ((t1 - t0) || 1)); }
    function y(p) { return padT + (H - padT - padB) * (1 - (p - lo) / ((hi - lo) || 1)); }

    var svg = s("svg", { viewBox: "0 0 " + W + " " + H, role: "img",
      "aria-label": (data.ticker || "") + " price chart with strategy levels" });
    /* grid + axis */
    var ticks = 4;
    for (var i = 0; i <= ticks; i++) {
      var p = lo + (hi - lo) * i / ticks, yy = y(p);
      s("line", { x1: padL, x2: W - padR, y1: yy, y2: yy, stroke: col.grid, "stroke-width": 1 }, svg);
      var tx = s("text", { x: W - padR + 6, y: yy + 4, fill: col.mute, "font-size": 11 }, svg);
      tx.textContent = p >= 1000 ? p.toFixed(0) : p.toFixed(2);
    }
    var months = {};
    bars.forEach(function (b) {
      var d = new Date(b.t), key = d.getFullYear() + "-" + d.getMonth();
      if (!months[key]) {
        months[key] = 1;
        var xx = x(d.getTime());
        if (xx > padL + 20 && xx < W - padR - 20) {
          var mt = s("text", { x: xx, y: H - 6, fill: col.mute, "font-size": 11, "text-anchor": "middle" }, svg);
          mt.textContent = d.toLocaleDateString("en-US", { month: "short" });
        }
      }
    });
    /* price area + line */
    var path = bars.map(function (b, i) { return (i ? "L" : "M") + x(new Date(b.t).getTime()).toFixed(1) + " " + y(b.c).toFixed(1); }).join(" ");
    var up = closes[closes.length - 1] >= closes[0];
    var gid = "g" + Math.random().toString(36).slice(2, 8);
    var defs = s("defs", {}, svg), grad = s("linearGradient", { id: gid, x1: 0, x2: 0, y1: 0, y2: 1 }, defs);
    s("stop", { offset: "0%", "stop-color": up ? col.up : col.down, "stop-opacity": 0.16 }, grad);
    s("stop", { offset: "100%", "stop-color": up ? col.up : col.down, "stop-opacity": 0 }, grad);
    s("path", { d: path + " L" + x(t1) + " " + (H - padB) + " L" + x(t0) + " " + (H - padB) + " Z", fill: "url(#" + gid + ")" }, svg);
    s("path", { d: path, fill: "none", stroke: col.line, "stroke-width": 1.6, "stroke-linejoin": "round" }, svg);

    /* levels */
    var labelYs = [];
    function placeLabel(yy) {
      for (var k = 0; k < 8; k++) {
        var clash = labelYs.some(function (v) { return Math.abs(v - yy) < 14; });
        if (!clash) break; yy += 14;
      }
      labelYs.push(yy); return yy;
    }
    levels.forEach(function (l) {
      var st = LEVEL_STYLE[l.kind] || LEVEL_STYLE.trigger;
      var c = st.cls === "up" ? col.up : st.cls === "down" ? col.down : st.cls === "you" ? col.you : col.mute;
      var off = l.price < lo || l.price > hi;
      var yy = off ? (l.price < lo ? H - padB - 2 : padT + 2) : y(l.price);
      if (!off) s("line", { x1: padL, x2: W - padR, y1: yy, y2: yy, stroke: c, "stroke-width": l.state === "triggered" ? 1.8 : 1.2,
        "stroke-dasharray": st.dash, opacity: l.state === "disabled" ? 0.35 : 0.95 }, svg);
      var ly = placeLabel(yy);
      var g = s("g", {}, svg);
      s("rect", { x: W - padR + 2, y: ly - 9, width: padR - 4, height: 17, rx: 3, fill: col.panel, stroke: c, "stroke-width": 1 }, g);
      var lt = s("text", { x: W - padR + 6, y: ly + 4, fill: c, "font-size": 10.5, "font-weight": 600 }, g);
      lt.textContent = (off ? (l.price < lo ? "↓ " : "↑ ") : "") + l.kind + " " + (l.price >= 1000 ? l.price.toFixed(0) : l.price.toFixed(l.price % 1 ? 2 : 0));
      var tt = s("title", {}, g); tt.textContent = (l.strategy_id ? l.strategy_id + " / " : "") + l.rule_id + ": price " + l.op + " " + l.price + (l.state !== "armed" ? " (" + l.state + ")" : "");
    });
    if (avg && avg >= lo && avg <= hi) {
      s("line", { x1: padL, x2: W - padR, y1: y(avg), y2: y(avg), stroke: col.agent, "stroke-width": 1, "stroke-dasharray": "1 3" }, svg);
    }
    /* markers */
    function nearestClose(t) {
      var best = bars[0], bd = Infinity;
      bars.forEach(function (b) { var d = Math.abs(new Date(b.t).getTime() - t); if (d < bd) { bd = d; best = b; } });
      return best.c;
    }
    var marks = [];
    (data.fills || []).forEach(function (f) {
      var t = new Date(f.t).getTime(); if (isNaN(t) || t < t0 - 864e5 || t > t1 + 864e5 * 3) return;
      var xx = Math.min(x(t), W - padR - 4), yy = y(f.price), buy = (f.side || "").toLowerCase() === "buy";
      s("path", { d: buy ? "M" + xx + " " + (yy - 1) + " l-5 9 h10 z" : "M" + xx + " " + (yy + 1) + " l-5 -9 h10 z",
        fill: buy ? col.up : col.down, stroke: col.panel, "stroke-width": 1 }, svg);
      marks.push({ t: t, text: (buy ? "Bought " : "Sold ") + qty(f.qty) + " at " + price(f.price) });
    });
    (data.fires || []).forEach(function (f) {
      var t = new Date(f.t).getTime(); if (isNaN(t) || t < t0 - 864e5 || t > t1 + 864e5 * 3) return;
      var p = f.price || nearestClose(t), xx = Math.min(x(t), W - padR - 5), yy = y(p);
      s("path", { d: "M" + xx + " " + (yy - 6) + " l6 6 l-6 6 l-6 -6 z", fill: col.you, stroke: col.panel, "stroke-width": 1.2 }, svg);
      marks.push({ t: t, text: "Rule fired: " + f.rule_id + (f.price ? " at " + price(f.price) : "") });
    });
    /* hover */
    var cross = s("line", { x1: 0, x2: 0, y1: padT, y2: H - padB, stroke: col.mute, "stroke-width": 1, opacity: 0 }, svg);
    var dot = s("circle", { r: 3.5, fill: col.line, opacity: 0 }, svg);
    var hit = s("rect", { x: padL, y: padT, width: W - padL - padR, height: H - padT - padB, fill: "transparent" }, svg);
    function move(clientX) {
      var r = svg.getBoundingClientRect(), px = (clientX - r.left) * (W / r.width);
      var t = t0 + (t1 - t0) * ((px - padL) / (W - padL - padR));
      var bi = 0, bd = Infinity;
      bars.forEach(function (b, i) { var d = Math.abs(new Date(b.t).getTime() - t); if (d < bd) { bd = d; bi = i; } });
      var b = bars[bi], bx = x(new Date(b.t).getTime());
      cross.setAttribute("x1", bx); cross.setAttribute("x2", bx); cross.setAttribute("opacity", 0.5);
      dot.setAttribute("cx", bx); dot.setAttribute("cy", y(b.c)); dot.setAttribute("opacity", 1);
      var dayMs = 864e5, here = marks.filter(function (m) { return Math.abs(m.t - new Date(b.t).getTime()) < dayMs * 0.75; });
      clear(tip);
      tip.appendChild(h("div", null, h("b", { text: day(b.t) }), "  ", price(b.c)));
      tip.appendChild(h("div", { class: "mute", text: "H " + price(b.h) + "  L " + price(b.l) }));
      here.forEach(function (m) { tip.appendChild(h("div", { text: m.text })); });
      tip.style.display = "block";
      var left = bx * (r.width / W) + 12;
      if (left + tip.offsetWidth > r.width) left = bx * (r.width / W) - tip.offsetWidth - 12;
      tip.style.left = Math.max(0, left) + "px"; tip.style.top = "8px";
    }
    hit.addEventListener("mousemove", function (e) { move(e.clientX); });
    hit.addEventListener("touchmove", function (e) { if (e.touches[0]) move(e.touches[0].clientX); }, { passive: true });
    hit.addEventListener("mouseleave", function () { tip.style.display = "none"; cross.setAttribute("opacity", 0); dot.setAttribute("opacity", 0); });
    wrap.appendChild(svg); wrap.appendChild(tip);
    if (!wrap._ro && window.ResizeObserver) {
      var last = W;
      wrap._ro = new ResizeObserver(function () {
        if (Math.abs((wrap.clientWidth || 0) - last) > 4 && wrap._data) { last = wrap.clientWidth; chart(wrap, wrap._data, wrap._opts); }
      });
      wrap._ro.observe(wrap);
    }
    wrap._data = data; wrap._opts = opts;
  }

  function legend(el, data) {
    clear(el);
    var kinds = {};
    (data.levels || []).forEach(function (l) { kinds[l.kind] = 1; });
    var names = { stop: ["down", "Stop"], exit: ["down", "Exit"], target: ["up", "Target"], add: ["you", "Add zone"], entry: ["you", "Entry"], trigger: ["mute", "Trigger"] };
    var vars = { up: "--v-up", down: "--v-down", you: "--v-you", mute: "--v-mute" };
    Object.keys(kinds).forEach(function (k) {
      var n = names[k] || names.trigger;
      el.appendChild(h("span", null, h("i", { class: "dash", style: "border-color:var(" + vars[n[0]] + ")" }), n[1]));
    });
    if ((data.fires || []).length) el.appendChild(h("span", null, h("i", { class: "dot", style: "background:var(--v-you)" }), "Rule fired"));
    if ((data.fills || []).length) el.appendChild(h("span", null, h("i", { class: "dot", style: "background:var(--v-up)" }), "Fill"));
    if (data.position && data.position.avg_entry_price) el.appendChild(h("span", null, h("i", { class: "dash", style: "border-color:var(--v-agent);border-top-style:dotted" }), "Your average cost " + price(data.position.avg_entry_price)));
  }

  window.V2 = { h: h, clear: clear, money: money, signedMoney: signedMoney, pct: pct, price: price,
    tone: tone, qty: qty, when: when, clock: clock, day: day, api: api, resolveReview: resolveReview,
    on: on, connect: connect, chart: chart, legend: legend, account: account };
  document.addEventListener("DOMContentLoaded", function () {
    if (document.body.getAttribute("data-live") !== "off") connect();
  });
})();
