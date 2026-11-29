/* Tablet widgets: tabletstats, tabletcontrols, launcher, store. ES5 (Chrome 30). */
(function () {
  "use strict";
  var P = window.Panel;

  P.widget("tabletstats", {
    init: function (w) {
      w.body.innerHTML = '<div class="fx"><canvas data-k="ring" style="width:4.2em;height:4.2em"></canvas><div class="f1" style="margin-left:.6em">' +
        '<div class="big" data-k="bat"></div><div class="small sub ell" data-k="batst"></div></div></div><div data-k="rows" style="margin-top:.4em"></div>';
      P.bind(w);
    },
    render: function (w) {
      var t = P.need("tablet", w.k.rows);
      if (!t) return;
      var b = t.battery || {}, pct = b.percent;
      P.ring(w.k.ring, (pct || 0) / 100, pct !== null && pct < 20 ? P.COLORS.error : P.COLORS.battery);
      P.txt(w.k.bat, pct === null || pct === undefined ? "-" : pct + "%");
      P.txt(w.k.batst, (b.status || "") + (t.temp_c !== null && t.temp_c !== undefined ? " · " + t.temp_c + "°C" : ""));
      var rows = [];
      if (t.memory && t.memory.total) rows.push(["Memory", P.fmtBytes(t.memory.used) + " / " + P.fmtBytes(t.memory.total), t.memory.used / t.memory.total]);
      if (t.disk && t.disk.total) rows.push(["Storage", P.fmtBytes(t.disk.total - t.disk.used) + " free", t.disk.used / t.disk.total]);
      rows.push(["Uptime", P.fmtUp(t.uptime)]);
      if (t.load && t.load.length) rows.push(["Load", t.load.join(" ")]);
      if (t.cpu_mhz) rows.push(["CPU", t.cpu_mhz + " MHz"]);
      rows.push(["Address", t.ip || "-"]);
      if (t.mode) rows.push(["Mode", t.mode]);
      var room = Math.max(1, Math.floor((w.py - 80) / 24)), html = "";
      rows.slice(0, room).forEach(function (r) {
        html += '<div class="kv"><span>' + r[0] + "</span><b>" + P.esc(r[1]) + "</b></div>" + (r[2] !== undefined && w.gh > 2 ? P.bar(r[2]) : "");
      });
      P.html(w.k.rows, html);
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("tabletcontrols", {
    init: function (w) {
      w.body.innerHTML = P.head(w) + '<div class="small sub">☀ Brightness</div><input type="range" min="10" max="255" data-k="bright">' +
        '<div class="small sub">🔊 Volume</div><input type="range" min="0" max="100" data-k="vol">' +
        '<div class="btns"><button class="btn sm" data-k="off">Screen off</button><button class="btn sm" data-k="more">More</button></div>';
      P.bind(w);
      var vol = w.state && w.state.volume !== undefined ? w.state.volume : 60;
      w.k.vol.value = vol;
      w.k.bright.onchange = function () { P.act({ action: "brightness", level: parseInt(w.k.bright.value, 10) }); };
      w.k.vol.onchange = function () {
        var v = parseInt(w.k.vol.value, 10);
        P.act({ action: "volume", level: v });
        w.save({ volume: v });
      };
      w.k.off.onclick = function () { P.act({ action: "screen_off" }); };
      w.k.more.onclick = function () { P.toolSheet("system"); };
    },
    render: function (w) {
      var t = P.data.tablet;
      if (t && t.brightness && t.brightness.value !== null && t.brightness.value !== undefined && document.activeElement !== w.k.bright) {
        var max = t.brightness.max || 255;
        w.k.bright.value = Math.round(t.brightness.value / max * 255);
      }
    }
  });

  // ------------------------------------------------------------------------------------------
  var APPS = { vlc: ["🎬", "VLC"], browser: ["🌍", "Browser"], anime: ["📺", "Anime"], terminal: ["💲", "Terminal"], bvnc: ["💻", "Second screen"] };
  P.widget("launcher", {
    init: function (w) {
      var list = w.opts.apps && w.opts.apps.length ? w.opts.apps : ["vlc", "browser", "anime", "terminal"], html = P.head(w) + '<div class="tiles">';
      var width = (100 / Math.min(4, Math.max(1, list.length)) - 1.2).toFixed(2);
      list.forEach(function (a) {
        var info = APPS[a] || ["▶", a];
        html += '<div class="tile" style="width:' + width + '%;margin:.6%;padding:.6em .2em" data-app="' + P.esc(a) + '"><span class="ic">' + info[0] + "</span><span>" + P.esc(info[1]) + "</span></div>";
      });
      w.body.innerHTML = html + "</div>";
      w.body.onclick = function (e) {
        var t = e.target;
        while (t && t !== w.body && !t.getAttribute("data-app")) t = t.parentNode;
        if (t && t !== w.body) P.act({ action: "app", app: t.getAttribute("data-app") });
      };
    },
    render: function () {}
  });

  // ------------------------------------------------------------------------------------------
  // All apps on the tablet, so the panel can stand in for the launcher
  P.drawApps = function (box) {
    box.innerHTML = '<div class="center sub">\u2026</div>';
    P.post("/api/tablet/action", { action: "apps_list" }, function (ok, d) {
      if (!ok || !d || !d.data) { box.innerHTML = '<div class="sub">' + P.esc((d && d.message) || "The apps could not be listed.") + "</div>"; return; }
      var html = '<div class="tiles">' + '<div class="tile" style="width:23.8%;margin:.6%;padding:.6em .2em" data-pkg="">' +
        '<span class="ic">\ud83d\udd27</span><span class="ell">Android settings</span></div>';
      d.data.apps.forEach(function (a) {
        if (a["package"] === "com.android.settings") return;
        html += '<div class="tile" style="width:23.8%;margin:.6%;padding:.6em .2em" data-pkg="' + P.esc(a["package"]) + '"><span class="ic">\ud83d\udcf1</span><span class="ell">' + P.esc(a.label) + "</span></div>";
      });
      box.innerHTML = html + "</div>";
    }, true);
    box.onclick = function (e) {
      var t = e.target;
      while (t && t !== box && !t.hasAttribute("data-pkg")) t = t.parentNode;
      if (!t || t === box) return;
      var pkg = t.getAttribute("data-pkg");
      if (pkg) P.post("/api/store/open", { "package": pkg });
      else P.act({ action: "android_settings" });
    };
  };
  P.widget("apps", {
    init: function (w) {
      w.body.innerHTML = P.head(w) + '<div class="scroll" style="top:2.4em" data-k="box"></div>';
      P.bind(w);
      P.drawApps(w.k.box);
    },
    render: function () {}
  });

  // ------------------------------------------------------------------------------------------
  // Store: the catalog (checked downloads) plus, through the PC, all of F-Droid
  var CATS = ["All", "Installed", "Media", "Internet", "Tools", "Games", "AI", "System"];
  var SOURCES = { fdroid: "F-Droid", web: "Official", project: "Project" };

  function storeSize(it) { return it.size ? P.fmtBytes(it.size) : ""; }
  function sourceBadge(it) {
    if (it.on_tablet) return '<span class="st-src tab">On tablet</span>';
    return '<span class="st-src ' + P.esc(it.source || "") + '">' + P.esc(SOURCES[it.source] || "") + "</span>";
  }
  function storeCard(it, busy) {
    var act;
    if (it.installed) act = it.kind === "apk" && it["package"] ? '<button class="btn sm" data-open="' + P.esc(it.id) + '">Open</button>' : '<span class="pill ok">Installed</span>';
    else if (it.fixed) act = "";
    else act = '<button class="btn sm pri" data-install="' + P.esc(it.id) + '"' + (busy ? " disabled" : "") + ">Install</button>";
    return '<div class="st-card" data-id="' + P.esc(it.id) + '"><span class="st-ic">' + P.esc(it.icon || "📦") + "</span>" +
      '<div class="st-meta"><b class="ell">' + P.esc(it.name) + '</b><div class="tiny sub ell">' + P.esc(it.description || "") + "</div>" +
      '<div class="tiny ell">' + sourceBadge(it) + ' <span class="sub">' + P.esc([it.version, storeSize(it)].filter(function (x) { return x; }).join(" · ")) + "</span></div></div>" +
      '<div class="st-act">' + act + "</div></div>";
  }
  function findIn(w, id) {
    var lists = [(P.data.store && P.data.store.items) || [], w.results || []];
    for (var l = 0; l < lists.length; l++) for (var i = 0; i < lists[l].length; i++) if (lists[l][i].id === id) return lists[l][i];
    return null;
  }
  function storeInstall(it) {
    var from = it.on_tablet ? "the copy on the tablet" : it.source === "fdroid" ? "F-Droid (checked download)" : it.source === "web" ? "its makers' site (checked download)" : "the project";
    P.confirm("Install " + it.name + (it.size ? " (" + P.fmtBytes(it.size) + ")" : "") + " from " + from + "?", function () {
      P.post("/api/store/install", { id: it.id }, function () { P.refresh("store"); });
    }, "Install");
  }
  function storeDetails(w, it) {
    var rows = [["Version", it.version], ["Size", storeSize(it)], ["Source", it.on_tablet ? "Copy on the tablet" : it.source === "fdroid" ? "F-Droid (open source, built by F-Droid)" : it.source === "web" ? "Its makers' site (open source)" : "This project"],
      ["Licence", it.license], ["Android", it.min_sdk ? "API " + it.min_sdk + " or newer" : ""], ["Checksum", it.verified ? "SHA-256 checked before install" : "none: install it from the PC"]];
    var html = '<div class="st-detail"><span class="st-ic big">' + P.esc(it.icon || "📦") + '</span><div class="f1"><div class="mid">' + P.esc(it.name) + "</div>" +
      '<div class="sub">' + P.esc(it.description || "") + "</div></div></div>";
    rows.forEach(function (r) { if (r[1]) html += '<div class="kv"><span>' + r[0] + "</span><b>" + P.esc(r[1]) + "</b></div>"; });
    if (it.notes) html += '<div class="line warn">' + P.esc(it.notes) + "</div>";
    html += '<div class="btns">';
    if (!it.installed && !it.fixed) html += '<button class="btn pri" data-a="install">Install</button>';
    if (it.installed && it.kind === "apk" && it["package"]) html += '<button class="btn" data-a="open">Open</button><button class="btn dng" data-a="remove">Remove</button>';
    html += "</div>";
    var body = P.sheet((it.icon || "") + "  " + it.name, html);
    body.onclick = function (e) {
      var a = e.target.getAttribute("data-a");
      if (a === "install") { P.closeSheet(); storeInstall(it); }
      if (a === "open") { P.post("/api/store/open", { "package": it["package"] }); P.closeSheet(); }
      if (a === "remove") P.confirm("Remove " + it.name + " from the tablet?", function () {
        P.post("/api/store/uninstall", { "package": it["package"] }, function () { P.closeSheet(); setTimeout(function () { P.refresh("store"); }, 3000); });
      }, "Remove");
    };
  }
  function storeSearch(w) {
    var q = w.k.q.value.replace(/^\s+|\s+$/g, "");
    if (q.length < 2) { P.toast("Type at least two letters."); return; }
    var d = P.data.store || {};
    if (!d.pc || !d.pc.paired) { P.toast("Searching all of F-Droid goes through the PC app: pair the tablet with the PC first.", true); return; }
    w.searching = q; w.results = null; P.widgetRender(w);
    P.api("GET", "/api/store/search?q=" + encodeURIComponent(q), null, function (s, r) {
      w.searching = null;
      if (s !== 200 || !r || !r.items) { w.results = []; w.searchError = (r && (r.message || r.error)) || "The search failed."; }
      else { w.results = r.items; w.searchError = null; }
      w.searched = q;
      P.widgetRender(w);
    });
  }

  P.widget("store", {
    init: function (w) {
      w.cat = (w.state && w.state.cat) || "All";
      w.body.innerHTML = '<div class="st-top noswipe"><input data-k="q" placeholder="Search apps" autocapitalize="off" autocorrect="off">' +
        '<button class="btn sm" data-k="fd">Search F-Droid</button></div><div class="st-cats noswipe" data-k="cats"></div>' +
        '<div class="list st-list" data-k="list"></div>';
      P.bind(w);
      var cats = "";
      CATS.forEach(function (c) { cats += '<button class="chip' + (c === w.cat ? " on" : "") + '" data-cat="' + c + '">' + c + "</button>"; });
      w.k.cats.innerHTML = cats;
      w.k.cats.onclick = function (e) {
        var c = e.target.getAttribute("data-cat");
        if (!c) return;
        w.cat = c; w.save({ cat: c });
        var chips = w.k.cats.querySelectorAll(".chip");
        for (var i = 0; i < chips.length; i++) chips[i].className = "chip" + (chips[i].getAttribute("data-cat") === c ? " on" : "");
        P.widgetRender(w);
      };
      w.k.q.onkeyup = function (e) { if (e.keyCode === 13) storeSearch(w); else P.widgetRender(w); };
      w.k.fd.onclick = function () { storeSearch(w); };
      w.k.list.onclick = function (e) {
        var t = e.target, id;
        if ((id = t.getAttribute("data-install"))) { var it = findIn(w, id); if (it) storeInstall(it); return; }
        if ((id = t.getAttribute("data-open"))) { var o = findIn(w, id); if (o) P.post("/api/store/open", { "package": o["package"] }); return; }
        if (t.getAttribute("data-more")) { storeSearch(w); return; }
        while (t && t !== w.k.list && !t.getAttribute("data-id")) t = t.parentNode;
        if (t && t !== w.k.list) { var d = findIn(w, t.getAttribute("data-id")); if (d) storeDetails(w, d); }
      };
    },
    render: function (w) {
      var d = P.need("store", w.k.list);
      if (!d) return;
      var job = d.job || {}, busy = !!job.running;
      var jobName = job.item ? ((findIn(w, job.item) || {}).name || job.item) : "";
      var jobHtml = busy ? '<div class="st-job warn">⏳ ' + P.esc(jobName) + ": " + P.esc(job.message) + "</div>"
        : jobName && job.message ? '<div class="st-job ' + (job.ok === false ? "bad" : "sub") + '">' + P.esc(jobName) + ": " + P.esc(job.message) + "</div>" : "";
      var q = (w.k.q.value || "").toLowerCase(), cat = w.cat, cols = w.px > 900 ? 3 : w.px > 520 ? 2 : 1;
      var shown = (d.items || []).filter(function (it) {
        if (cat === "Installed" ? !it.installed : cat !== "All" && it.category !== cat) return false;
        return !q || (it.name + " " + (it.description || "") + " " + (it["package"] || "")).toLowerCase().indexOf(q) >= 0;
      });
      var html = jobHtml + '<div class="st-grid c' + cols + '">' + shown.map(function (it) { return storeCard(it, busy); }).join("") + "</div>";
      if (!shown.length) html += '<div class="sub" style="padding:.6em">' + (q ? "Nothing here matches." : "Nothing in this group yet.") + "</div>";
      if (w.searching) html += '<div class="st-sec sub">Searching F-Droid for “' + P.esc(w.searching) + "”…</div>";
      else if (w.results) {
        html += '<div class="st-sec">F-Droid: “' + P.esc(w.searched) + '” <span class="sub tiny">versions that run on this tablet, checked by SHA-256</span></div>';
        if (w.searchError) html += '<div class="bad small" style="padding:.3em .6em">' + P.esc(w.searchError) + "</div>";
        else if (!w.results.length) html += '<div class="sub small" style="padding:.3em .6em">No F-Droid app for this tablet matches.</div>';
        html += '<div class="st-grid c' + cols + '">' + w.results.map(function (it) { return storeCard(it, busy); }).join("") + "</div>";
      } else if (q.length >= 2) {
        html += '<div class="st-sec"><button class="btn sm" data-more="1">Search all of F-Droid for “' + P.esc(w.k.q.value) + "”</button>" +
          (d.pc && d.pc.paired ? "" : ' <span class="tiny sub">needs the PC app</span>') + "</div>";
      }
      P.html(w.k.list, html);
    }
  });
})();
