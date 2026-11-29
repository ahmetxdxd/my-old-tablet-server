/* Web widgets: rss, rates, value, homeassistant. The tablet server fetches and caches; the panel asks. ES5. */
(function () {
  "use strict";
  var P = window.Panel;

  function lines(text) { return String(text || "").split("\n").map(function (x) { return x.trim(); }).filter(function (x) { return x; }); }
  function words(text) { return String(text || "").replace(/,/g, " ").split(/\s+/).filter(function (x) { return x; }); }

  // A widget that loads one URL now and every "every" seconds; w.data holds the last good answer
  function loader(w, url, every) {
    function load() {
      if (document.hidden || document.webkitHidden) return;
      P.get(url(), function (d) { w.data = d || w.data || { error: P.S("failed") }; P.widgetRender(w); });
    }
    load();
    w.loadTimer = setInterval(load, every * 1000);
    w.reload = load;
  }
  function stop(w) { clearInterval(w.loadTimer); }

  P.widget("rss", {
    init: function (w) {
      w.body.innerHTML = P.head(w, "News") + '<div class="list" data-k="list" style="position:absolute;left:.8em;right:.8em;top:2.2em;bottom:.5em"></div>';
      P.bind(w);
      var count = Math.max(1, Math.min(50, parseInt(w.opts.count, 10) || 8));
      loader(w, function () { return "/api/feed?count=" + count + "&urls=" + encodeURIComponent(lines(w.opts.feeds).join("\n")); }, 900);
    },
    destroy: stop,
    render: function (w) {
      var d = w.data;
      if (!d) { P.html(w.k.list, '<div class="sub">' + P.S("loading") + "</div>"); return; }
      if (d.error) { P.html(w.k.list, '<div class="sub">' + P.esc(d.error || d.message) + "</div>"); return; }
      var html = "";
      (d.items || []).forEach(function (it) {
        html += '<div class="row-line"><div class="small">' + P.esc(it.title) + '</div><div class="tiny sub ell">' + P.esc(it.source || "") + "</div></div>";
      });
      (d.errors || []).forEach(function (e) { html += '<div class="tiny bad">' + P.esc(e) + "</div>"; });
      P.html(w.k.list, html || '<div class="sub small">Nothing in these feeds.</div>');
    }
  });

  // ------------------------------------------------------------------------------------------
  function money(v) {
    if (v === null || v === undefined) return "-";
    return v >= 1000 ? Math.round(v).toLocaleString("en-US") : v >= 1 ? v.toFixed(2) : v.toPrecision(3);
  }
  P.widget("rates", {
    init: function (w) {
      w.body.innerHTML = P.head(w, "Rates") + '<div data-k="list" class="list"></div><div class="tiny sub" data-k="info"></div>';
      P.bind(w);
      loader(w, function () {
        return "/api/rates?base=" + encodeURIComponent(String(w.opts.base || "EUR").toUpperCase()) + "&symbols=" + encodeURIComponent(words(w.opts.currencies).join(" ")) +
          "&crypto=" + encodeURIComponent(words(w.opts.crypto).join(" "));
      }, 1800);
    },
    destroy: stop,
    render: function (w) {
      var d = w.data;
      if (!d) { P.html(w.k.list, '<div class="sub">' + P.S("loading") + "</div>"); return; }
      if (d.error || d.message) { P.html(w.k.list, '<div class="sub">' + P.esc(d.error || d.message) + "</div>"); return; }
      var html = "", base = d.base || "";
      (d.prices || []).forEach(function (p) { html += '<div class="kv"><span>' + P.esc(p.code) + "</span><b>" + money(p.price) + " " + P.esc(base) + "</b></div>"; });
      var c = d.crypto || {};
      (c.coins || []).forEach(function (x) {
        var ch = x.change;
        html += '<div class="kv"><span>' + P.esc(x.id) + "</span><b>" + money(x.price) + " " + P.esc(base) +
          (ch === null || ch === undefined ? "" : ' <small class="' + (ch >= 0 ? "ok" : "bad") + '">' + (ch >= 0 ? "+" : "") + ch.toFixed(1) + "%</small>") + "</b></div>";
      });
      if (c.error) html += '<div class="tiny bad">' + P.esc(c.error) + "</div>";
      P.html(w.k.list, html || '<div class="sub small">Choose currencies in the editor.</div>');
      P.txt(w.k.info, d.updated ? "Updated " + P.ago(d.updated) + (d.stale ? " (offline)" : "") : "");
    }
  });

  // ------------------------------------------------------------------------------------------
  // A value pushed from the PC: webhooks, rules or "tablet push value KEY TEXT"
  P.widget("value", {
    init: function (w) {
      w.body.innerHTML = '<div class="center"><div class="sub ell" data-k="label"></div><div class="big ell" data-k="v"></div><div class="tiny sub" data-k="when"></div></div>';
      P.bind(w);
    },
    render: function (w) {
      var all = P.data.values || {}, e = all[w.opts.key || ""];
      P.txt(w.k.label, w.opts.label || (e && e.label) || w.opts.key);
      w.k.v.style.fontSize = Math.min(w.py * 0.34, w.px / Math.max(3, String(e ? e.value : "-").length * 0.6)) + "px";
      P.txt(w.k.v, e ? e.value : "-");
      P.txt(w.k.when, e ? P.ago(e.time) : "Waiting for “" + (w.opts.key || "?") + "”");
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("homeassistant", {
    init: function (w) {
      w.body.innerHTML = P.head(w, "Home") + '<div class="list" data-k="list" style="position:absolute;left:.8em;right:.8em;top:2.2em;bottom:.5em"></div>';
      P.bind(w);
      loader(w, function () { return "/api/ha?ids=" + encodeURIComponent(lines(w.opts.entities).join(" ")); }, 30);
      w.k.list.onclick = function (e) {
        var id = e.target.getAttribute("data-t");
        if (id) P.post("/api/ha/toggle", { entity: id }, function () { setTimeout(w.reload, 800); });
      };
    },
    destroy: stop,
    render: function (w) {
      var d = w.data;
      if (!d) { P.html(w.k.list, '<div class="sub">' + P.S("loading") + "</div>"); return; }
      if (d.error || (d.message && !d.entities)) { P.html(w.k.list, '<div class="sub small">' + P.esc(d.error || d.message) + "</div>"); return; }
      var html = "";
      (d.entities || []).forEach(function (e) {
        var on = e.state === "on" || e.state === "open" || e.state === "unlocked" || e.state === "playing";
        html += '<div class="fx row-line"><span class="f1 ell">' + P.esc(e.name) + "</span>" + (e.toggle
          ? '<button class="btn sm' + (on ? " on" : "") + '" data-t="' + P.esc(e.id) + '">' + P.esc(e.state) + "</button>"
          : "<b>" + P.esc(e.state) + " " + P.esc(e.unit || "") + "</b>") + "</div>";
      });
      P.html(w.k.list, html || '<div class="sub small">Add entity ids in the editor.</div>');
    }
  });
})();
