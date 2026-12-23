/* Action needed (/reviews): a decision is answered in its own card, so the
   list never moves another item under the pointer. Without this file the
   forms post and the page reloads. Needs ask.js and v2.js. */
(function () {
  "use strict";
  var V = window.V2, list = document.getElementById("waiting");
  if (!V || !list) return;
  var busy = {};
  function count() {
    var n = list.querySelectorAll(".acts[data-review]").length, el = document.getElementById("n-waiting");
    if (el) { el.textContent = n || ""; el.hidden = !n; }
  }
  function finish(acts, d, focus) {
    var card = acts.closest(".card"), box = V.resultBox(d);
    box.style.minHeight = acts.offsetHeight + "px";  // nothing below may move up
    card.classList.add("done"); acts.replaceWith(box);
    window.Ask.hold(list); count();
    if (focus) box.focus({ preventScroll: true });
  }
  document.addEventListener("submit", function (e) {
    var form = e.target, acts = form.closest && form.closest(".acts[data-review]");
    if (!acts || e.defaultPrevented) return;
    e.preventDefault();
    var id = acts.getAttribute("data-review"), no = form.hasAttribute("data-reject");
    if (busy[id]) return;
    busy[id] = true; acts.querySelectorAll("button").forEach(function (b) { b.disabled = true; });
    if (e.submitter) e.submitter.textContent = "Working…";
    V.resolveReview(form.getAttribute("action"), no ? form.elements.note.value : undefined).then(function (res) { return V.settled(res, no); },
      function (err) { return { label: "Not known", bad: true, text: "Could not reach the server: " + err.message + ". Reload the page to see whether it went through." }; })
      .then(function (d) { finish(acts, d, true); });
  });
  V.on("reviews", function (d) {
    var here = {}, fresh = false;
    document.querySelectorAll("[id^=review-]").forEach(function (c) { here[c.id.slice(7)] = true; });
    list.querySelectorAll(".acts[data-review]").forEach(function (acts) {
      var id = acts.getAttribute("data-review");
      if (busy[id] || d.pending_ids.indexOf(+id) >= 0) return;
      finish(acts, { label: "Already decided", text: V.ELSEWHERE }, acts.contains(document.activeElement));
    });
    d.pending_ids.forEach(function (id) { if (!here[id]) fresh = true; });
    document.getElementById("more-waiting").hidden = !fresh;
  });
  document.addEventListener("DOMContentLoaded", function () { window.Ask.hold(list); });
})();
