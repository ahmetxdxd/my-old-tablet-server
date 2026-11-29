/* Tool widgets: toolstatus (one tool's state and quick actions) and settings (every tool). ES5.
 * Both read the "tools" topic: {tools: [{id, title, icon, state, summary, metrics, error, actions, available}], root}. */
(function () {
  "use strict";
  var P = window.Panel;

  function find(id) {
    var d = P.data.tools, list = d && d.tools || [];
    for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i];
    return null;
  }

  P.widget("toolstatus", {
    init: function (w) {
      w.body.innerHTML = '<div class="fx"><span data-k="ic" style="font-size:1.4em;margin-right:.3em"></span><b class="f1 ell" data-k="title"></b><span data-k="pill"></span></div>' +
        '<div class="small sub" data-k="sum"></div><div data-k="metrics"></div><div class="btns" data-k="btns"></div>';
      P.bind(w);
      w.k.title.onclick = function () { P.toolSheet(w.opts.tool); };
      w.k.btns.onclick = function (e) {
        var a = e.target.getAttribute("data-a");
        if (!a || e.target.disabled) return;
        var spec = P.tools()[w.opts.tool] || {}, act = null;
        (spec.actions || []).forEach(function (x) { if (x.id === a) act = x; });
        var run = function () { P.toolAct(w.opts.tool, a); };
        if (act && act.confirm) P.confirm(act.confirm, run); else run();
      };
    },
    render: function (w) {
      var spec = P.tools()[w.opts.tool], t = find(w.opts.tool);
      if (!spec) { P.html(w.body, '<div class="center sub">Unknown tool: ' + P.esc(w.opts.tool) + "</div>"); return; }
      P.txt(w.k.ic, spec.icon);
      P.txt(w.k.title, spec.title);
      if (!t) { P.txt(w.k.sum, P.S("loading")); return; }
      P.html(w.k.pill, '<span class="pill ' + P.esc(t.state) + '">' + P.esc(P.S("state_" + t.state)) + "</span>");
      P.txt(w.k.sum, t.error || t.summary || "");
      w.k.sum.className = "small " + (t.error ? "bad" : "sub");
      var room = Math.max(0, Math.floor((w.py - 110) / 22)), html = "";
      (t.metrics || []).slice(0, room).forEach(function (m) { html += '<div class="kv"><span>' + P.esc(m[0]) + "</span><b>" + P.esc(m[1]) + "</b></div>"; });
      P.html(w.k.metrics, html);
      var btns = "";
      (t.actions || []).forEach(function (a) {
        btns += '<button class="btn sm' + (a.confirm ? " dng" : "") + '" data-a="' + P.esc(a.id) + '"' + (t.available ? "" : " disabled") + ">" + P.esc(a.label) + "</button>";
      });
      P.html(w.k.btns, w.gh > 1 ? btns : "");
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("settings", {
    init: function (w) {
      w.body.innerHTML = '<div class="fx"><b class="f1">🔧 ' + P.esc(P.S("tools_settings")) + '</b><button class="btn sm" data-k="apps">\ud83d\udcf1</button> <button class="btn sm" data-k="theme">\ud83c\udfa8</button> <button class="btn sm" data-k="edit"></button> ' +
        '<button class="btn sm" data-k="pages">' + P.esc(P.S("pages")) + '</button></div>' +
        '<div class="list" data-k="grid" style="position:absolute;left:.6em;right:.6em;top:3em;bottom:.5em"></div>';
      P.bind(w);
      w.k.pages.onclick = P.overview;
      w.k.apps.onclick = P.appDrawer;
      w.k.theme.onclick = P.themePicker;
      w.host = P.toolGridHost(w.k.grid, w.k.edit);
    },
    render: function (w) {
      var d = P.need("tools", w.k.grid);
      if (!d) return;
      var sig = JSON.stringify(d.tools.map(function (t) { return [t.id, t.state, t.summary]; }));
      if (w.sig === sig) return;
      w.sig = sig;
      w.host.set(d.tools);
    }
  });
})();
