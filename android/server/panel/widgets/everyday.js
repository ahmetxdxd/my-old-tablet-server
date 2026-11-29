/* Everyday widgets: note, checklist, counter, quote, title, stack. State is kept per widget on the tablet. ES5. */
(function () {
  "use strict";
  var P = window.Panel;

  function today() { var n = P.now(); return n.getFullYear() + "-" + P.pad(n.getMonth() + 1) + "-" + P.pad(n.getDate()); }

  P.widget("note", {
    init: function (w) {
      w.body.className = "body np";
      w.body.innerHTML = '<textarea class="note" data-k="text" placeholder="Write a note…"></textarea>';
      P.bind(w);
      var t = w.k.text, timer = null;
      t.value = w.state && w.state.text !== undefined ? w.state.text : w.opts.text || "";
      function store() { clearTimeout(timer); if (!w.state || w.state.text !== t.value) w.save({ text: t.value.slice(0, 6000) }); }
      t.oninput = function () { clearTimeout(timer); timer = setTimeout(store, 1500); };
      t.onblur = store;
      w.flush = store;
    },
    destroy: function (w) { if (w.flush) w.flush(); },
    render: function () {}
  });

  // ------------------------------------------------------------------------------------------
  P.widget("checklist", {
    tick: 300,
    init: function (w) {
      w.body.innerHTML = '<div class="list" data-k="list" style="position:absolute;left:.8em;right:.8em;top:.6em;bottom:.6em"></div>';
      P.bind(w);
      w.k.list.onclick = function (e) {
        var t = e.target;
        while (t && t !== w.k.list && !t.getAttribute("data-i")) t = t.parentNode;
        if (!t || t === w.k.list) return;
        var i = parseInt(t.getAttribute("data-i"), 10), s = current(w), at = s.done.indexOf(i);
        if (at >= 0) s.done.splice(at, 1); else s.done.push(i);
        w.save(s);
        P.widgetRender(w);
      };
    },
    render: function (w) {
      var items = String(w.opts.items || "").split("\n").map(function (x) { return x.trim(); }).filter(function (x) { return x; }).slice(0, 40);
      var s = current(w), html = "", left = 0;
      items.forEach(function (item, i) {
        var done = s.done.indexOf(i) >= 0;
        if (!done) left++;
        html += '<div class="fx row-line" data-i="' + i + '"><span style="width:1.6em;font-size:1.15em">' + (done ? "☑" : "☐") + '</span><span class="f1' +
          (done ? " dim" : "") + '" style="' + (done ? "text-decoration:line-through" : "") + '">' + P.esc(item) + "</span></div>";
      });
      if (items.length && !left) html += '<div class="small ok" style="margin-top:.3em">All done ✓</div>';
      P.html(w.k.list, html || '<div class="sub small">Add items in the PC editor.</div>');
    }
  });
  function current(w) {
    var s = w.state && w.state.done ? { day: w.state.day, done: w.state.done.slice() } : { day: today(), done: [] };
    if (w.opts.daily !== false && s.day !== today()) s = { day: today(), done: [] };
    return s;
  }

  // ------------------------------------------------------------------------------------------
  P.widget("counter", {
    init: function (w) {
      w.body.innerHTML = '<div class="center"><div class="sub ell" data-k="label"></div><div class="huge" data-k="n"></div>' +
        '<div class="btns"><button class="btn" data-k="minus">−</button><button class="btn pri" data-k="plus">+</button><button class="btn sm" data-k="reset">Reset</button></div></div>';
      P.bind(w);
      function set(n) { w.save({ n: Math.max(-99999, Math.min(99999, n)) }); P.widgetRender(w); }
      w.k.plus.onclick = function () { set(((w.state && w.state.n) || 0) + 1); };
      w.k.minus.onclick = function () { set(((w.state && w.state.n) || 0) - 1); };
      w.k.reset.onclick = function () { P.confirm("Reset " + (w.opts.label || "the counter") + " to 0?", function () { set(0); }, "Reset"); };
    },
    render: function (w) {
      P.txt(w.k.label, w.opts.label || "");
      w.k.n.style.fontSize = Math.min(w.px / 3.5, w.py * 0.34) + "px";
      P.txt(w.k.n, (w.state && w.state.n) || 0);
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("quote", {
    tick: 60,
    init: function (w) {
      w.i = Math.floor(Date.now() / 3600000);
      w.body.innerHTML = '<div class="center"><div data-k="q" style="font-style:italic;line-height:1.4"></div></div>';
      P.bind(w);
      w.body.onclick = function () { w.i++; P.widgetRender(w); };
    },
    update: function (w) { if (P.now().getMinutes() === 0) { w.i++; P.widgetRender(w); } },
    render: function (w) {
      var lines = String(w.opts.lines || "").split("\n").filter(function (x) { return x.trim(); });
      if (!lines.length) { P.txt(w.k.q, ""); return; }
      var q = lines[w.i % lines.length];
      w.k.q.style.fontSize = Math.max(12, Math.min(w.py / 4, w.px / Math.max(14, q.length * 0.5))) + "px";
      P.txt(w.k.q, "“" + q.replace(/^["“]|["”]$/g, "") + "”");
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("title", {
    init: function (w) {
      w.el.className += " flat";
      w.body.innerHTML = '<div class="center" data-k="t" style="font-weight:300"></div>';
      P.bind(w);
    },
    render: function (w) {
      var text = w.opts.text || "";
      w.k.t.style.textAlign = w.opts.align || "left";
      w.k.t.style.fontSize = Math.max(14, Math.min(w.py * 0.55, w.px / Math.max(4, text.length * 0.55))) + "px";
      P.txt(w.k.t, text);
    }
  });

  // ------------------------------------------------------------------------------------------
  // Stack: several widgets in one place, one at a time, turning every few seconds or on a tap
  P.widget("stack", {
    init: function (w) {
      w.body.className = "body np";
      w.body.innerHTML = '<div data-k="slot" style="position:absolute;left:0;top:0;right:0;bottom:10px"></div><div class="dots" data-k="dots" style="position:absolute;height:10px;bottom:4px"></div>';
      P.bind(w);
      w.types = (w.opts.types && w.opts.types.length ? w.opts.types : ["clock", "weather", "calendar"]).filter(function (t) { return t !== "stack" && P.spec(t); }).slice(0, 8);
      w.at = 0;
      w.children = [];
      w.k.dots.onclick = function () { turn(w, 1); };
      show(w);
      var secs = Math.max(5, Math.min(600, parseInt(w.opts.seconds, 10) || 20));
      w.turnTimer = setInterval(function () { if (!document.hidden && !document.webkitHidden) turn(w, 1); }, secs * 1000);
    },
    topics: function (w) {
      var set = {};
      (w.types || []).forEach(function (t) { ((P.spec(t) || {}).needs || []).forEach(function (n) { set[n] = 1; }); });
      return Object.keys(set);
    },
    destroy: function (w) { clearInterval(w.turnTimer); drop(w); },
    render: function () {}
  });
  function drop(w) {
    (w.children || []).forEach(function (c) {
      if (c.timer) clearInterval(c.timer);
      if (c.def && c.def.destroy) { try { c.def.destroy(c); } catch (e) { /* ignore */ } }
    });
    w.children = [];
    w.k.slot.innerHTML = "";
  }
  function turn(w, step) { if (w.types.length < 2) return; w.at = (w.at + step + w.types.length) % w.types.length; show(w); }
  function show(w) {
    drop(w);
    var type = w.types[w.at];
    if (!type) return;
    var dots = "";
    for (var i = 0; i < w.types.length && w.types.length > 1; i++) dots += '<i class="' + (i === w.at ? "on" : "") + '" style="width:5px;height:5px;margin:2px 3px"></i>';
    P.html(w.k.dots, dots);
    var spec = P.spec(type), defaults = {};
    (spec.options || []).forEach(function (o) { defaults[o.key] = o["default"]; });
    var child = P.mount(w.k.slot, { id: w.id + "-" + type, type: type, options: defaults, w: w.gw, h: w.gh, x: 0, y: 0 }, null, w);
    w.children.push(child);
  }
})();
