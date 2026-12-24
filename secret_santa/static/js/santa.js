// Secret Santa: snow, countdowns, unwrapping, and small form helpers.
(function () {
  "use strict";
  var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function store(key, value) {
    try {
      if (value === undefined) return window.localStorage.getItem(key);
      window.localStorage.setItem(key, value);
    } catch (e) { return null; }
  }

  // ---------------------------------------------------------------- snow
  function snow() {
    var canvas = document.getElementById("snow");
    if (!canvas || reduced) return;
    var ctx = canvas.getContext("2d"), flakes = [], w, h, running = true;
    function size() {
      var dpr = window.devicePixelRatio || 1;
      w = window.innerWidth; h = window.innerHeight;
      canvas.width = w * dpr; canvas.height = h * dpr;
      canvas.style.width = w + "px"; canvas.style.height = h + "px";
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    size();
    window.addEventListener("resize", size);
    var count = Math.min(90, Math.round(w / 14));
    for (var i = 0; i < count; i++) {
      flakes.push({ x: Math.random() * w, y: Math.random() * h, r: Math.random() * 2.4 + .6,
                    s: Math.random() * .6 + .25, d: Math.random() * Math.PI * 2 });
    }
    document.addEventListener("visibilitychange", function () {
      running = !document.hidden; if (running) requestAnimationFrame(draw);
    });
    function draw() {
      if (!running) return;
      ctx.clearRect(0, 0, w, h);
      ctx.fillStyle = "rgba(255,255,255,.75)";
      for (var i = 0; i < flakes.length; i++) {
        var f = flakes[i];
        f.d += .01; f.y += f.s; f.x += Math.sin(f.d) * .35;
        if (f.y > h + 4) { f.y = -4; f.x = Math.random() * w; }
        ctx.beginPath(); ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2); ctx.fill();
      }
      requestAnimationFrame(draw);
    }
    requestAnimationFrame(draw);
  }

  // ---------------------------------------------------------------- countdown
  function countdowns() {
    var els = document.querySelectorAll("[data-countdown]");
    if (!els.length) return;
    function pad(n) { return n < 10 ? "0" + n : "" + n; }
    function tick() {
      els.forEach(function (el) {
        var ms = new Date(el.getAttribute("data-countdown")) - new Date();
        if (ms < 0) ms = 0;
        var d = Math.floor(ms / 864e5), hr = Math.floor(ms / 36e5) % 24, m = Math.floor(ms / 6e4) % 60, s = Math.floor(ms / 1e3) % 60;
        var set = function (k, v) { var n = el.querySelector("[data-u=" + k + "] .n"); if (n) n.textContent = v; };
        set("d", d); set("h", pad(hr)); set("m", pad(m)); set("s", pad(s));
      });
    }
    tick();
    setInterval(tick, 1000);
  }

  // ---------------------------------------------------------------- confetti
  function confetti() {
    if (reduced) return;
    var c = document.createElement("canvas");
    c.className = "confetti";
    document.body.appendChild(c);
    var ctx = c.getContext("2d"), w = c.width = window.innerWidth, h = c.height = window.innerHeight;
    var colours = ["#ff3b4e", "#ffc83d", "#b9f3dc", "#ffffff", "#13573f"], bits = [];
    for (var i = 0; i < 160; i++) {
      bits.push({ x: w / 2, y: h * .45, vx: (Math.random() - .5) * 16, vy: Math.random() * -16 - 4,
                  r: Math.random() * 6 + 4, c: colours[i % colours.length], a: Math.random() * 6, va: (Math.random() - .5) * .4 });
    }
    var frames = 0;
    (function step() {
      ctx.clearRect(0, 0, w, h);
      bits.forEach(function (b) {
        b.vy += .45; b.vx *= .99; b.x += b.vx; b.y += b.vy; b.a += b.va;
        ctx.save(); ctx.translate(b.x, b.y); ctx.rotate(b.a); ctx.fillStyle = b.c;
        ctx.fillRect(-b.r / 2, -b.r / 4, b.r, b.r / 2); ctx.restore();
      });
      if (++frames < 150) requestAnimationFrame(step); else c.remove();
    })();
  }

  // ---------------------------------------------------------------- the present
  function present() {
    var wrap = document.querySelector("[data-present]");
    if (!wrap) return;
    var key = "unwrapped:" + wrap.getAttribute("data-present");
    if (store(key) === "1") { wrap.classList.add("open"); return; }
    var btn = wrap.querySelector(".present");
    btn.addEventListener("click", function () {
      wrap.classList.add("open");
      store(key, "1");
      setTimeout(function () { btn.hidden = true; }, 1000);  // gone, so screen readers don't find it
      confetti();
      var tag = wrap.querySelector(".gift-tag");
      if (tag) setTimeout(function () { tag.focus({ preventScroll: true }); }, 600);
    });
  }

  // ---------------------------------------------------------------- forms
  function deliveryToggle() {
    document.querySelectorAll("[data-delivery]").forEach(function (group) {
      var target = document.getElementById(group.getAttribute("data-delivery"));
      function sync() {
        var home = group.querySelector("input[value=home]:checked");
        target.classList.toggle("on", !!home);
        var ta = target.querySelector("textarea");
        if (ta) ta.required = !!home;
      }
      group.addEventListener("change", sync);
      sync();
    });
  }

  function copyButtons() {
    document.querySelectorAll("[data-copy]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var input = document.getElementById(btn.getAttribute("data-copy"));
        input.select();
        var done = function () { var t = btn.textContent; btn.textContent = "Copied! 🎉"; setTimeout(function () { btn.textContent = t; }, 1800); };
        if (navigator.clipboard) navigator.clipboard.writeText(input.value).then(done, function () { document.execCommand("copy"); done(); });
        else { document.execCommand("copy"); done(); }
      });
    });
  }

  function peopleFilter() {
    var bar = document.querySelector("[data-filter-for]");
    if (!bar) return;
    var rows = document.querySelectorAll("#" + bar.getAttribute("data-filter-for") + " tbody tr");
    bar.addEventListener("click", function (e) {
      var b = e.target.closest("button"); if (!b) return;
      bar.querySelectorAll("button").forEach(function (x) { x.setAttribute("aria-pressed", x === b ? "true" : "false"); });
      var f = b.getAttribute("data-f");
      rows.forEach(function (r) { r.hidden = f !== "all" && (" " + r.getAttribute("data-tags") + " ").indexOf(" " + f + " ") < 0; });
    });
  }

  // Organiser tabs: one panel at a time, chosen by the URL hash so links and
  // redirects (#people, #rules, #organisers...) land on the right tab.
  function tabs() {
    var nav = document.querySelector(".tabs");
    if (!nav) return;
    var links = nav.querySelectorAll("a[role=tab]");
    var panels = document.querySelectorAll(".tab-panel");
    function show(hash, scroll) {
      var target = hash && document.getElementById(hash.slice(1));
      var panel = target && (target.classList.contains("tab-panel") ? target : target.closest(".tab-panel"));
      if (!panel) panel = panels[0];
      panels.forEach(function (p) { p.classList.toggle("active", p === panel); });
      links.forEach(function (a) { a.setAttribute("aria-selected", a.getAttribute("href") === "#" + panel.id ? "true" : "false"); });
      store("tab:" + location.pathname, "#" + panel.id);
      if (scroll && target && target !== panel) target.scrollIntoView({ block: "start" });
    }
    nav.addEventListener("click", function (e) {
      var a = e.target.closest("a[role=tab]"); if (!a) return;
      e.preventDefault();
      history.replaceState(null, "", a.getAttribute("href"));
      show(a.getAttribute("href"), false);
    });
    window.addEventListener("hashchange", function () { show(location.hash, true); });
    show(location.hash || store("tab:" + location.pathname), !!location.hash);
  }

  function confirmClicks() {
    document.querySelectorAll("[data-confirm-click]").forEach(function (b) {
      b.addEventListener("click", function (e) { if (!window.confirm(b.getAttribute("data-confirm-click"))) e.preventDefault(); });
    });
  }

  function confirmForms() {
    document.querySelectorAll("form[data-confirm]").forEach(function (f) {
      f.addEventListener("submit", function (e) { if (!window.confirm(f.getAttribute("data-confirm"))) e.preventDefault(); });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    // The present first, and each on its own: one failure mustn't stop the rest.
    [present, deliveryToggle, confirmForms, confirmClicks, tabs, copyButtons, peopleFilter, countdowns, snow]
      .forEach(function (init, i) {
        try {
          init();
          if (i === 0) window.santaReady = true;  // js-on.js unhides the giftee if this never happens
        } catch (e) { if (window.console) console.error(e); }
      });
  });
})();
