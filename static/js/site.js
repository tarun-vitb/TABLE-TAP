// TableTap site behaviour: progressive enhancement only.
// 1) Page-to-page: a short fade on internal link clicks.
// 2) Back/Forward: pages restored from the browser's back-forward cache are
//    shown again (previously they came back blank, still faded out).
// 3) In-place actions (Add/Remove, status buttons...): forms marked
//    data-tt-replace update the page WITHOUT adding a history entry, so
//    Back goes to the previous page instead of stepping through every click.
// 4) Reveal: landing sections fade/slide in once when scrolled into view.
// If JavaScript is off, everything still works as plain links and forms.
(function () {
  var body = document.body;
  body.classList.add("tt-page-in");

  // --- 2) Back/Forward cache restore
  window.addEventListener("pageshow", function (e) {
    body.classList.remove("tt-page-leaving");
    if (e.persisted) {
      // Restored from bfcache: re-run the entrance so it doesn't look frozen.
      body.classList.remove("tt-page-in");
      void body.offsetWidth;
      body.classList.add("tt-page-in");
    }
  });

  // --- 1) Fade on internal link clicks
  document.addEventListener("click", function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest("a");
    if (!a || a.target === "_blank" || a.hasAttribute("download")) return;
    var href = a.getAttribute("href");
    if (!href || href.charAt(0) === "#" || href.indexOf("://") !== -1 || href.indexOf("mailto:") === 0) return;
    e.preventDefault();
    body.classList.add("tt-page-leaving");
    setTimeout(function () { window.location.href = href; }, 160);
  });

  // --- 3) In-place form actions without history growth
  if (window.fetch && window.FormData) {
    document.addEventListener("submit", function (e) {
      var form = e.target;
      if (!form.hasAttribute("data-tt-replace") || e.defaultPrevented) return;
      e.preventDefault();
      var data = new FormData(form);
      var btn = e.submitter;
      if (btn && btn.name) data.append(btn.name, btn.value);
      var buttons = form.querySelectorAll("button");
      buttons.forEach(function (b) { b.disabled = true; });
      // getAttribute, not form.action: these forms have buttons named
      // "action", which shadow the form's .action property.
      fetch(new URL(form.getAttribute("action") || "", location.href).href, {
        method: "POST", body: data, credentials: "same-origin",
        headers: { "X-TT-Replace": "1" }
      }).then(function (r) {
        var type = r.headers.get("Content-Type") || "";
        if (r.ok && type.indexOf("application/json") !== -1) return r.json();
        throw new Error("not a redirect");
      }).then(function (json) {
        // replace(): swap the current history entry instead of pushing one.
        var target = new URL(json.location, location.href);
        var samePage = target.href.split("#")[0] === location.href.split("#")[0];
        location.replace(target.href);
        // Only the #fragment differs: replace() would just scroll, so reload.
        if (samePage && target.hash) location.reload();
      }).catch(function () {
        // Anything unexpected: fall back to a normal form submit.
        buttons.forEach(function (b) { b.disabled = false; });
        if (btn && btn.name) {
          var hidden = document.createElement("input");
          hidden.type = "hidden"; hidden.name = btn.name; hidden.value = btn.value;
          form.appendChild(hidden);
        }
        form.removeAttribute("data-tt-replace");
        HTMLFormElement.prototype.submit.call(form);
      });
    });
  }

  // --- 4) Reveal on scroll
  var reveal = document.querySelectorAll(".reveal");
  if (reveal.length && "IntersectionObserver" in window) {
    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) { entry.target.classList.add("is-visible"); observer.unobserve(entry.target); }
      });
    }, { threshold: 0.12 });
    reveal.forEach(function (el) { observer.observe(el); });
  } else {
    reveal.forEach(function (el) { el.classList.add("is-visible"); });
  }
})();
