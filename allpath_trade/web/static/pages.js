/* The Strategies page: each strategy's rules on a price scale, and its
   weight in the account. Read-only: GETs to the JSON API, text into the
   DOM. Needs v2.js (window.V2). */
(function () {
  "use strict";
  var V = window.V2;
  if (!V) return;
  document.addEventListener("DOMContentLoaded", function () {
    var rows = document.querySelectorAll("#slist .srow");
    if (!rows.length) return;
    Promise.all([V.api("/strategies"), V.api("/positions").catch(function () { return { positions: [] }; })]).then(function (x) {
      var strat = {}, pos = {};
      x[0].strategies.forEach(function (s) { strat[s.id] = s; });
      (x[1].positions || []).forEach(function (p) { pos[p.ticker] = p; });
      rows.forEach(function (row) {
        var s = strat[row.getAttribute("data-id")], p = pos[row.getAttribute("data-ticker")];
        if (!s) return;
        var w = row.querySelector("[data-weight]"), target = s.target_weight_pct;
        w.textContent = (p ? V.pct(p.weight_pct) : "Not held") + (target ? ", target " + V.pct(target) : "");
        var price = (p && p.price) || s.price, lv = V.levels((s.rules || []).filter(function (r) { return r.state !== "disabled"; }), V.cost(p));
        row.querySelector("[data-nearest]").textContent = V.nearest(lv, price) || ((s.rules || []).some(function (r) { return r.uses_price; }) ? "No fixed level" : "None on price");
        if (!price || !lv.length || s.status === "archived") return;
        var box = row.querySelector("[data-lane]");
        box.appendChild(V.lane(lv, price));
      });
    }).catch(function () { /* the list itself is server-drawn and complete */ });
  });
})();
