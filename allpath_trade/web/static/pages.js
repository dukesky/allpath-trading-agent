/* AllPath V2: small read-only helpers for the server-rendered pages
   (Strategies, Agent chat, Dashboard, Action needed, ...). Display only:
   every call is a GET to the JSON API (`/api/v1`), and every string goes
   into the DOM as text. Needs v2.js (window.V2).

   - `[data-side="pending"]`: the Action-needed list, kept current by the
     live stream, each item linking to its card on /reviews.
   - `[data-side="holdings"]`: the account's holdings, each linking to the
     Desk focused on that ticker (chart, rules and the agent at hand).
   - `#slist` (Strategies): weight vs target per row, from the positions. */
(function () {
  "use strict";
  var V = window.V2;
  if (!V) return;
  var h = V.h;

  var SOURCE = { sentinel: "Rule fired", reflection: "Nightly review", chat: "From chat" };
  function title(r) {
    if (r.compact && r.compact.title) return r.compact.title;
    if (r.kind === "strategy_revision") return (r.is_new ? "New strategy " : "Change ") + r.strategy_id;
    if (r.kind === "shadow_edit") return r.action;
    var it = r.intent || {};
    if (r.kind === "order" && it.side) {
      var size = it.notional ? V.money(+it.notional, 0) : V.qty(it.qty) + " sh";
      return (it.side === "buy" ? "Buy " : "Sell ") + size + " " + r.ticker;
    }
    return (r.action || "") + " " + (r.ticker || "");
  }

  function renderPending(box, d) {
    var list = box.querySelector("[data-side-list]");
    var count = box.querySelector("[data-side-count]");
    var items = (d && d.reviews) || [];
    if (count) count.textContent = items.length ? items.length + " waiting" : "";
    V.clear(list);
    if (!items.length) { list.appendChild(h("li", { class: "v-empty", text: "Nothing is waiting for you." })); return; }
    items.slice(0, 12).forEach(function (r) {
      list.appendChild(h("li", null, h("a", { href: "/reviews#review-" + encodeURIComponent(r.id), class: "side-item you" },
        h("span", { class: "t", text: title(r) }),
        h("span", { class: "s mute", text: (SOURCE[r.source] || r.source || "") + (r.ts ? " · " + V.when(r.ts) : "") }))));
    });
    if (items.length > 12) list.appendChild(h("li", { class: "mute", style: "padding:4px 10px;font-size:12px" }, h("a", { href: "/reviews", text: "and " + (items.length - 12) + " more" })));
  }
  function loadPending() {
    var box = document.querySelector('[data-side="pending"]');
    if (!box) return;
    V.api("/reviews").then(function (d) { renderPending(box, d); })
      .catch(function () { V.clear(box.querySelector("[data-side-list]")).appendChild(h("li", { class: "v-empty", text: "Could not load the list." })); });
  }

  function renderHoldings(box, d) {
    var list = box.querySelector("[data-side-list]");
    var count = box.querySelector("[data-side-count]");
    var rows = (d && d.positions) || [];
    if (count) count.textContent = rows.length ? String(rows.length) : "";
    V.clear(list);
    if (d && d.broker_error) list.appendChild(h("li", { class: "mute", style: "padding:4px 10px;font-size:12px", text: d.broker_error }));
    if (!rows.length) { list.appendChild(h("li", { class: "v-empty", text: "No open positions." })); return; }
    rows.forEach(function (p) {
      var hash = "#t=" + encodeURIComponent(p.ticker) + (p.strategy && p.strategy.id ? "&s=" + encodeURIComponent(p.strategy.id) : "");
      list.appendChild(h("li", null, h("a", { href: "/" + hash, class: "side-item", title: "Open " + p.ticker + " on the Desk" },
        h("span", { class: "t", text: p.ticker }),
        h("span", { class: "p v-num", text: V.money(p.market_value, 0) }),
        h("span", { class: "s mute v-num", text: (p.weight_pct !== null && p.weight_pct !== undefined ? V.pct(p.weight_pct) + " of equity" : V.qty(p.qty) + " sh") }),
        h("span", { class: "d v-num " + V.tone(p.unrealized_pl), text: V.signedMoney(p.unrealized_pl) }))));
    });
  }

  function fillStrategyWeights(d) {
    var rows = document.querySelectorAll("#slist .srow");
    if (!rows.length) return;
    var by = {};
    ((d && d.positions) || []).forEach(function (p) { by[p.ticker] = p; });
    var held = 0, seen = {};
    rows.forEach(function (row) {
      var p = by[row.getAttribute("data-ticker")];
      var target = parseFloat(row.getAttribute("data-target"));
      var txt = row.querySelector("[data-weight]");
      var bar = row.querySelector("[data-weightbar]");
      if (p && !seen[p.ticker]) { seen[p.ticker] = true; held++; }  // a position, not a strategy row
      var w = p && p.weight_pct !== null && p.weight_pct !== undefined ? p.weight_pct : (p ? null : 0);
      if (txt) {
        V.clear(txt);
        txt.appendChild(document.createTextNode(p ? (w === null ? V.money(p.market_value, 0) : V.pct(w)) : "Not held"));
        if (!isNaN(target)) txt.appendChild(h("span", { class: "mute", text: " / " + V.pct(target) }));
        if (p && p.unrealized_pl !== null && p.unrealized_pl !== undefined) txt.appendChild(h("span", { class: "pl " + V.tone(p.unrealized_pl), text: " " + V.signedMoney(p.unrealized_pl) }));
      }
      if (bar && !isNaN(target) && target > 0 && w !== null) {
        var scale = Math.max(target * 1.4, w || 0, 1);
        V.clear(bar);
        bar.appendChild(h("i", { style: "width:" + Math.max(0, Math.min(100, (w || 0) / scale * 100)) + "%" }));
        bar.appendChild(h("b", { style: "left:" + Math.min(99, target / scale * 100) + "%" }));
        bar.title = "Weight " + V.pct(w) + ", target " + V.pct(target);
      }
    });
    var heldEl = document.getElementById("sl-held");
    if (heldEl) heldEl.textContent = String(held);
  }

  function loadPositions() {
    var box = document.querySelector('[data-side="holdings"]');
    var needList = !!document.getElementById("slist");
    if (!box && !needList) return;
    V.api("/positions").then(function (d) {
      if (box) renderHoldings(box, d);
      if (needList) fillStrategyWeights(d);
    }).catch(function () {
      if (box) V.clear(box.querySelector("[data-side-list]")).appendChild(h("li", { class: "v-empty", text: "Could not load holdings." }));
    });
  }

  V.on("reviews", function () { loadPending(); });
  document.addEventListener("DOMContentLoaded", function () { loadPending(); loadPositions(); });
})();
