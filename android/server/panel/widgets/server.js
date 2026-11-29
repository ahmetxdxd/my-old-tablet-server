/* Server widgets: cctv, serverstatus, mode, notifications. ES5. */
(function () {
  "use strict";
  var P = window.Panel;

  P.widget("cctv", {
    init: function (w) {
      w.body.innerHTML = P.head(w) + '<div class="mid" data-k="state"></div><div class="small sub" data-k="info"></div>' +
        '<div class="btns"><button class="btn sm" data-k="go"></button><button class="btn sm" data-k="list">Recordings</button></div>';
      P.bind(w);
      w.k.go.onclick = function () {
        var rec = P.data.state && P.data.state.cctv && P.data.state.cctv.recording;
        P.toolAct("cctv", rec ? "stop" : "start", {}, function () { P.refresh("state"); });
      };
      w.k.list.onclick = function () { P.toolAct("cctv", "list"); };
    },
    render: function (w) {
      var c = P.data.state && P.data.state.cctv;
      if (!c) { P.txt(w.k.state, "-"); return; }
      P.html(w.k.state, c.recording ? '<span class="bad">●</span> Recording' : "Stopped");
      P.txt(w.k.info, c.files + " files · " + c.used_mb + " MB");
      P.txt(w.k.go, c.recording ? "■ Stop" : "● Record");
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("serverstatus", {
    init: function (w) {
      w.body.innerHTML = '<div class="fx"><b class="f1">🐧 Linux</b><span data-k="pill"></span></div><div class="small sub" data-k="info"></div>' +
        '<div class="list" data-k="list" style="position:absolute;left:.8em;right:.8em;top:3.6em;bottom:.5em"></div>';
      P.bind(w);
      w.k.list.onclick = function (e) {
        var t = e.target;
        while (t && t !== w.k.list && !t.getAttribute("data-svc")) t = t.parentNode;
        if (!t || t === w.k.list) return;
        var name = t.getAttribute("data-svc"), up = t.getAttribute("data-up") === "1";
        var body = P.sheet(name, '<div class="line">' + (up ? "Running." : "Stopped.") + '</div><div class="btns" data-r="b"></div>');
        var box = body.querySelector("[data-r=b]");
        (up ? ["restart", "stop"] : ["start"]).forEach(function (op) {
          var b = document.createElement("button");
          b.className = "btn" + (op === "stop" ? " dng" : " pri");
          b.textContent = op.charAt(0).toUpperCase() + op.slice(1);
          b.onclick = function () { P.closeSheet(); P.toast(name + ": " + op + "…"); P.post("/api/server/service", { name: name, op: op }, function () { P.refresh("server"); }); };
          box.appendChild(b);
        });
      };
    },
    render: function (w) {
      var d = P.need("server", w.k.list);
      if (!d) return;
      var state = !d.installed ? "off" : d.running ? "ok" : "warn";
      P.html(w.k.pill, '<span class="pill ' + state + '">' + (!d.installed ? "not installed" : d.running ? "running" : "stopped") + "</span>");
      var info = [];
      if (d.uptime) info.push("up " + P.fmtUp(d.uptime));
      if (d.disk && d.disk.total) info.push(P.fmtBytes(d.disk.total - d.disk.used) + " free");
      if (d.installed && d.port) info.push("SSH :" + d.port);
      if (d.mode === "proot") info.push("no root");
      P.txt(w.k.info, info.join(" · "));
      var html = "";
      (d.services || []).forEach(function (s) {
        html += '<div class="kv row-line" data-svc="' + P.esc(s.name) + '" data-up="' + (s.up ? 1 : 0) + '"><span>' + P.esc(s.name) + '</span><b><span class="pill ' +
          (s.up ? "ok" : "error") + '">' + (s.up ? "up" : "down") + "</span></b></div>";
      });
      P.html(w.k.list, html || '<div class="sub small">' + (d.installed ? "No services watched. Long-press to choose them." : "Install the Linux system: long-press.") + "</div>");
    }
  });

  // ------------------------------------------------------------------------------------------
  var MODES = [["android", "📱", "Android"], ["hybrid", "🔀", "Hybrid"], ["linux", "🐧", "Server"]];
  P.widget("mode", {
    init: function (w) {
      var html = P.head(w) + '<div class="fx" data-k="row">';
      MODES.forEach(function (m) { html += '<button class="btn f1" data-m="' + m[0] + '"><span style="font-size:1.4em">' + m[1] + "</span><br>" + m[2] + "</button>"; });
      w.body.innerHTML = html + '</div><div class="tiny sub" data-k="note"></div>';
      P.bind(w);
      w.k.row.onclick = function (e) {
        var t = e.target;
        while (t && t !== w.k.row && !t.getAttribute("data-m")) t = t.parentNode;
        if (!t || t === w.k.row || t.disabled) return;
        var mode = t.getAttribute("data-m"), spec = P.tools().modes, a = null;
        (spec && spec.actions || []).forEach(function (x) { if (x.id === mode) a = x; });
        var run = function () { P.toolAct("modes", mode, {}, function () { P.refresh("state"); }); };
        if (a && a.confirm) P.confirm(a.confirm, run); else run();
      };
    },
    render: function (w) {
      var s = P.data.state, current = s ? s.mode : "", btns = w.k.row.querySelectorAll("[data-m]");
      for (var i = 0; i < btns.length; i++) {
        btns[i].className = "btn f1" + (btns[i].getAttribute("data-m") === current ? " on" : "");
        btns[i].disabled = !P.root;
      }
      P.txt(w.k.note, !P.root ? "Switching modes needs root." : current ? "Now: " + current : "");
    }
  });

  // ------------------------------------------------------------------------------------------
  var LEVEL = { info: "", ok: "ok", warn: "warn", error: "bad" };
  P.widget("notifications", {
    init: function (w) {
      w.body.innerHTML = '<div class="fx"><b class="f1">🔔 Notifications</b><button class="btn sm" data-k="clear">Clear</button></div>' +
        '<div class="list" data-k="list" style="position:absolute;left:.8em;right:.8em;top:3em;bottom:.5em"></div>';
      P.bind(w);
      w.k.clear.onclick = function () { P.post("/api/notify", {}, function () { P.refresh("notify"); }, true); };
    },
    render: function (w) {
      var list = P.data.notify;
      if (!list) { P.html(w.k.list, '<div class="sub">' + P.S("loading") + "</div>"); return; }
      if (list.error) { P.html(w.k.list, '<div class="sub">' + P.esc(list.error) + "</div>"); return; }
      var html = "";
      list.slice(0, 30).forEach(function (n) {
        html += '<div class="row-line"><div class="kv"><span class="bold ' + (LEVEL[n.level] || "") + '">' + P.esc(n.title) + '</span><b class="tiny sub">' +
          P.esc(P.ago(n.time)) + "</b></div>" + (n.message ? '<div class="small sub">' + P.esc(n.message) + "</div>" : "") + "</div>";
      });
      P.html(w.k.list, html || '<div class="sub small">Nothing new.</div>');
    }
  });
})();
