// TableTap customer UI: progressive enhancement only. Every action below
// (add, remove, search, veg filter, cart, checkout) already works as a plain
// form POST/GET without this file. This file adds:
//  - in-place cart updates: +/−/Add/Remove update just the affected parts
//    of the page (no reload, no jump, no animation); the cart bar pops in
//    only when the first item is added
//  - payment choice gate on "Place order"
//  - category-chip highlight on scroll, veg-toggle auto-submit, toast dismiss
(function () {
  // ---------------------------------------------------------------- toast
  var toast = document.querySelector(".tt-toast");
  if (toast) {
    var close = toast.querySelector("button");
    var dismiss = function () { toast.remove(); };
    if (close) close.addEventListener("click", dismiss);
    setTimeout(dismiss, 2500);
  }

  // No-JS fallback path redirects to "#item-N"; keep that item in view.
  if (location.hash.indexOf("#item-") === 0) {
    var target = document.getElementById(location.hash.slice(1));
    if (target) {
      var jump = function () { target.scrollIntoView({ block: "start" }); };
      requestAnimationFrame(jump);
      window.addEventListener("load", jump, { once: true });
    }
  }

  // ----------------------------------------------------- payment gate
  // "Place order" unlocks only when the payment choice is complete:
  // UPI needs an app or the QR code; card needs type + network; cash is enough.
  function syncPayment() {
    document.querySelectorAll("[data-tt-needs-payment]").forEach(function (btn) {
      var form = btn.form;
      if (!form) return;
      var val = function (name) {
        var el = form.querySelector('input[name="' + name + '"]:checked');
        return el ? el.value : "";
      };
      var mode = val("payment_mode"), upi = val("upi_option");
      form.querySelectorAll("[data-tt-show-for]").forEach(function (panel) {
        panel.hidden = panel.getAttribute("data-tt-show-for") !== mode;
      });
      form.querySelectorAll("[data-tt-for-upi]").forEach(function (el) {
        el.hidden = el.getAttribute("data-tt-for-upi") !== upi;
      });
      var missing = "";
      if (!mode) missing = "Choose a payment method to place your order.";
      else if (mode === "upi" && !upi) missing = "Choose a UPI app or the QR code to continue.";
      else if (mode === "card" && !val("card_type")) missing = "Choose credit or debit card to continue.";
      else if (mode === "card" && !val("card_network")) missing = "Choose your card network to continue.";
      btn.disabled = !!missing;
      var hint = form.querySelector("[data-tt-pay-hint]");
      if (hint) { hint.textContent = missing; hint.hidden = !missing; }
    });
  }
  document.addEventListener("change", function (e) {
    if (["payment_mode", "upi_option", "card_type", "card_network"].indexOf(e.target.name) !== -1) syncPayment();
  });
  syncPayment();

  // ------------------------------------------------ in-place cart updates
  function swapRegions(doc) {
    document.querySelectorAll("[data-tt-region]").forEach(function (old) {
      var key = old.getAttribute("data-tt-region");
      var fresh = doc.querySelector('[data-tt-region="' + key + '"]');
      if (!fresh) return;
      if (old.hasAttribute("data-tt-preserve") &&
          (old.children.length > 0) === (fresh.children.length > 0)) {
        // Keep the customer's payment choice / note; just refresh the totals.
        fresh.querySelectorAll("[data-tt-text]").forEach(function (t) {
          var o = old.querySelector('[data-tt-text="' + t.getAttribute("data-tt-text") + '"]');
          if (o) o.textContent = t.textContent;
        });
        return;
      }
      if (key === "cartbar") {
        var bar = fresh.querySelector(".tt-cartbar");
        // Pop the bar in only when it first appears (first item added).
        if (bar) bar.classList.toggle("tt-cartbar--pop", !old.querySelector(".tt-cartbar"));
      }
      old.replaceWith(document.importNode(fresh, true));
    });
    var page = document.querySelector(".tt-page");
    if (page && document.querySelector('[data-tt-region="cartbar"]')) {
      page.classList.toggle("tt-page--no-bar", !document.querySelector(".tt-cartbar"));
    }
    // Server messages (e.g. "item no longer available").
    var content = document.querySelector(".tt-content");
    if (content) {
      content.querySelectorAll(":scope > .alert").forEach(function (a) { a.remove(); });
      var alerts = doc.querySelectorAll(".tt-content > .alert");
      for (var i = alerts.length - 1; i >= 0; i--) content.prepend(document.importNode(alerts[i], true));
    }
    syncPayment();
  }

  window.ttSwapRegions = swapRegions;  // used by the kitchen display's live refresh
  var busy = false;
  if (window.fetch && window.FormData && window.DOMParser) {
    document.addEventListener("submit", function (e) {
      var form = e.target;
      if (!form.hasAttribute("data-tt-inline")) return;
      e.preventDefault();
      if (busy) return;
      busy = true;
      var btn = e.submitter;
      var data = new FormData(form);
      if (btn && btn.name) data.append(btn.name, btn.value);
      var region = form.closest("[data-tt-region]");
      var regionKey = region && region.getAttribute("data-tt-region");
      // getAttribute: buttons named "action" shadow form.action.
      var postUrl = new URL(form.getAttribute("action") || "", location.href).href;
      fetch(postUrl, { method: "POST", body: data, credentials: "same-origin", headers: { "X-TT-Replace": "1" } })
        .then(function (r) {
          if (r.ok && (r.headers.get("Content-Type") || "").indexOf("application/json") !== -1) return r.json();
          throw new Error("unexpected response");
        })
        .then(function (json) {
          var next = new URL(json.location, location.href);
          next.hash = "";
          return fetch(next.href, { credentials: "same-origin" });
        })
        .then(function (r) { return r.text(); })
        .then(function (html) {
          swapRegions(new DOMParser().parseFromString(html, "text/html"));
          // Keep keyboard focus on the same control after the swap.
          if (btn && regionKey) {
            var again = document.querySelector('[data-tt-region="' + regionKey + '"] button[name="' + btn.name + '"][value="' + btn.value + '"]')
              || document.querySelector('[data-tt-region="' + regionKey + '"] button');
            if (again) again.focus({ preventScroll: true });
          }
          busy = false;
        })
        .catch(function () {
          busy = false;
          // Fall back to a normal form submit.
          if (btn && btn.name) {
            var hidden = document.createElement("input");
            hidden.type = "hidden"; hidden.name = btn.name; hidden.value = btn.value;
            form.appendChild(hidden);
          }
          form.removeAttribute("data-tt-inline");
          HTMLFormElement.prototype.submit.call(form);
        });
    });
  }

  // ------------------------------------------------- filters & chips
  var veg = document.getElementById("tt-veg");
  if (veg) veg.addEventListener("change", function () { veg.form.submit(); });
  var chips = document.querySelectorAll(".tt-cat-chip");
  var sections = document.querySelectorAll(".tt-section");
  if (chips.length && sections.length && "IntersectionObserver" in window) {
    var setActive = function (id) {
      chips.forEach(function (c) {
        c.classList.toggle("is-active", c.getAttribute("href") === "#" + id);
      });
    };
    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (e.isIntersecting) setActive(e.target.id);
      });
    }, { rootMargin: "-140px 0px -60% 0px" });
    sections.forEach(function (s) { observer.observe(s); });
    chips.forEach(function (c) {
      c.addEventListener("click", function () { setActive(c.getAttribute("href").slice(1)); });
    });
  }
})();
