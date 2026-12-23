/* Shared by the app and the approve links: the confirmation dialog, the
   "Reject" button that opens its reason field in place, and the short hold
   after a decision so a second click cannot reach the next item.

   A form with data-ask is confirmed here. Its onsubmit="return confirm(…)"
   covers the moment before this file has loaded, and a required checkbox in
   <noscript> covers a browser without JavaScript. */
(function () {
  "use strict";
  document.documentElement.classList.add("js");

  /* ask({title, text, yes}) resolves to true or false. `text` may hold
     several paragraphs, one per line. Escape and Cancel both mean no. */
  function ask(o) {
    var d = document.createElement("dialog");
    if (!d.showModal) return Promise.resolve(window.confirm(o.title + "\n\n" + o.text));
    function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; }
    d.className = "confirm";
    var head = el("h2", "", o.title), body = el("div"), acts = el("div", "acts");
    head.id = "ask-title"; body.id = "ask-text";
    d.setAttribute("aria-labelledby", "ask-title"); d.setAttribute("aria-describedby", "ask-text");
    String(o.text || "").split("\n").forEach(function (t) { if (t.trim()) body.appendChild(el("p", "", t.trim())); });
    var yes = el("button", "btn pri", o.yes || "Continue"), no = el("button", "btn", "Cancel");
    yes.type = no.type = "button";
    acts.appendChild(yes); acts.appendChild(no);
    d.appendChild(head); d.appendChild(body); d.appendChild(acts);
    document.body.appendChild(d);
    return new Promise(function (resolve) {
      var said = false, from = document.activeElement;
      yes.addEventListener("click", function () { said = true; d.close(); });
      no.addEventListener("click", function () { d.close(); });
      d.addEventListener("keydown", function (e) {
        if (e.key !== "Tab") return;
        e.preventDefault(); (document.activeElement === no ? yes : no).focus();
      });
      d.addEventListener("close", function () { d.remove(); if (from && from.isConnected) from.focus({ preventScroll: true }); resolve(said); });
      d.showModal(); no.focus();
    });
  }
  document.addEventListener("submit", function (e) {
    var f = e.target;
    if (!f.hasAttribute || !f.hasAttribute("data-ask")) return;
    f.onsubmit = null;  // this dialog replaces the browser's box
    if (f._said) { f._said = false; return; }
    e.preventDefault(); e.stopImmediatePropagation();
    var by = e.submitter;
    ask({ title: f.getAttribute("data-ask"), text: f.getAttribute("data-ask-text"), yes: f.getAttribute("data-ask-yes") }).then(function (ok) {
      if (!ok) return;
      /* The page may have redrawn the form while the dialog was open. A
         decision that is gone from its card was answered elsewhere, and the
         card says so; any other form still does what was confirmed. */
      if (!f.isConnected) { if (f.closest(".acts")) return; f.hidden = true; document.body.appendChild(f); }
      f._said = f._sure = true; f.requestSubmit(by && f.contains(by) ? by : undefined); f._sure = false;
    });
  }, true);

  /* skip links: the Desk keeps its state in the hash, so move the focus only */
  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest('a.skip[href^="#"]'), to = a && document.getElementById(a.getAttribute("href").slice(1));
    if (!to) return;
    e.preventDefault(); to.focus({ preventScroll: true }); to.scrollIntoView({ block: "start" });
  });

  /* Reject: the first press opens the reason field where the buttons were,
     with Reject and Cancel under it. The reason is optional. */
  function rejecting(form, open) {
    var acts = form.closest(".acts"), fold = form.querySelector(".reason-fold");
    if (!acts || !fold) return;
    acts.classList.toggle("rejecting", open); fold.open = open;
    var no = form.querySelector(".cancel");
    if (open && !no) {
      no = document.createElement("button"); no.type = "button"; no.className = "btn cancel"; no.textContent = "Cancel";
      no.addEventListener("click", function () { rejecting(form, false); form.querySelector("button[type=submit]").focus(); });
      form.appendChild(no);
    }
    if (open) { var first = fold.querySelector("input"); if (first) first.focus({ preventScroll: true }); acts.scrollIntoView({ block: "nearest" }); }
  }
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("form[data-reject] button[type=submit]");
    if (!b || b.closest(".acts").classList.contains("rejecting")) return;
    e.preventDefault(); rejecting(b.form, true);
  });
  document.addEventListener("keydown", function (e) {
    var f = e.key === "Escape" && e.target.closest && e.target.closest(".rejecting form[data-reject]");
    if (f) { rejecting(f, false); f.querySelector("button[type=submit]").focus(); }
  });

  /* A small editor in a <details>: Cancel and Escape close it and put the
     saved text back. */
  function closeEditor(from) {
    var d = from.closest("details[data-editor]"); if (!d || !d.open) return false;
    var f = d.querySelector("form"); if (f) f.reset();
    d.open = false; d.querySelector("summary").focus(); return true;
  }
  document.addEventListener("click", function (e) { if (e.target.closest && e.target.closest("[data-close]")) closeEditor(e.target); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !e.isComposing && e.target.closest && closeEditor(e.target)) e.preventDefault(); });

  /* hold(panel): for a second after its layout changed, a press on a
     decision (or on a folded card) in that panel does nothing. */
  var HOLD = 1000;
  function hold(panel) {
    panel._until = performance.now() + HOLD;
    if (panel._holds) return;
    panel._holds = true;
    ["click", "submit"].forEach(function (type) {
      panel.addEventListener(type, function (e) {
        if (performance.now() >= panel._until) return;
        if (type === "click" && !e.target.closest(".acts, .card-row")) return;
        if (e.target._sure) return;  // confirmed in the dialog: not a stray press
        e.preventDefault(); e.stopImmediatePropagation();
      }, true);
    });
  }

  window.Ask = { ask: ask, hold: hold, rejecting: rejecting };
})();
