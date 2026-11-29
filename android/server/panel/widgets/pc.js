/* PC widgets: gauge, pcsystem, network, processes, nowplaying, pcpower, shortcuts. ES5.
 * The "pc" topic is the PC agent's /api/status wrapped by the tablet: {paired, online, data, error}. */
(function () {
  "use strict";
  var P = window.Panel;

  var GAUGE_LABELS = { cpu: "CPU", ram: "RAM", gpu: "GPU", disk: "Disk", net: "Network", cputemp: "CPU temp",
    gputemp: "GPU temp", ping: "Ping", battery: "Battery" };

  // With the PC away, only the first PC widget of the page says why and offers to wake it; the
  // others keep their name, so the page still reads as the PC page instead of eight copies of one note.
  function offline(w) {
    w.el.setAttribute("data-pcoff", "1");
    w.built = false;
    var page = w.el.parentNode, lead = !page || page.querySelector("[data-pcoff]") === w.el;
    if (!lead) {
      var spec = w.spec || {}, name = (w.type === "gauge" && GAUGE_LABELS[w.opts.metric || "cpu"]) || spec.title || w.type;
      P.html(w.body, '<div class="center sub"><div class="small ell">' + P.esc((spec.icon ? spec.icon + " " : "") + name) +
        '</div><div class="mid">-</div></div>');
      return;
    }
    var d = P.data.pc, html = '<div class="center"><div class="mid">💻</div><div class="sub small">' + P.esc(P.pcError()) + "</div>";
    if (d && d.paired && !d.online) html += '<button class="btn sm" data-wake="1">Wake the PC</button>';
    html += "</div>";
    P.html(w.body, html);
    var b = w.body.querySelector("[data-wake]");
    if (b) b.onclick = function (e) { e.stopPropagation(); P.post("/api/pc/wake", {}); };
  }

  function pcOr(w) {
    var pc = P.pc();
    if (!pc) offline(w);
    else w.el.removeAttribute("data-pcoff");
    return pc;
  }

  function temp(pc, gpu) {
    if (gpu && pc.gpu && pc.gpu.temp !== null && pc.gpu.temp !== undefined) return pc.gpu.temp;
    var list = pc.temps || [];
    for (var i = 0; i < list.length; i++) {
      var isGpu = /amdgpu|nouveau|nvidia|radeon|gpu/i.test(list[i].name + " " + list[i].label);
      if (isGpu === !!gpu) return list[i].c;
    }
    return gpu ? null : list.length ? list[0].c : null;
  }

  // One number from the status: {label, value (0..max), max, text, history, color}
  function metric(pc, key) {
    var C = P.COLORS;
    if (key === "cpu") return { label: "CPU", value: pc.cpu.percent, max: 100, text: Math.round(pc.cpu.percent) + "%", history: pc.cpu.history, color: C.cpu,
      sub: pc.cpu.cores + " cores" + (pc.cpu.load && pc.cpu.load.length ? " · load " + pc.cpu.load[0] : "") };
    if (key === "gpu") {
      var g = pc.gpu;
      if (!g) return { label: "GPU", value: 0, max: 100, text: "-", color: C.gpu, sub: "No GPU data" };
      return { label: "GPU", value: g.percent || 0, max: 100, text: g.percent === null || g.percent === undefined ? "-" : Math.round(g.percent) + "%", history: g.history, color: C.gpu,
        sub: (g.name || "") + (g.mem_total ? " · " + P.fmtBytes(g.mem_used) + " / " + P.fmtBytes(g.mem_total) : "") };
    }
    if (key === "ram") return { label: "RAM", value: P.pct(pc.memory.used, pc.memory.total), max: 100, text: P.pct(pc.memory.used, pc.memory.total) + "%", color: C.ram,
      sub: P.fmtBytes(pc.memory.used) + " / " + P.fmtBytes(pc.memory.total) };
    if (key === "disk") {
      var d = (pc.disks || [])[0];
      if (!d) return { label: "Disk", value: 0, max: 100, text: "-", color: C.disk, sub: "" };
      return { label: "Disk " + d.mount, value: P.pct(d.used, d.total), max: 100, text: P.pct(d.used, d.total) + "%", color: C.disk, sub: P.fmtBytes(d.total - d.used) + " free" };
    }
    if (key === "net") {
      var top = 1;
      (pc.net.history || []).forEach(function (v) { top = Math.max(top, v); });
      return { label: "Network", value: pc.net.rx + pc.net.tx, max: top, text: P.fmtRate(pc.net.rx + pc.net.tx), history: pc.net.history, color: C.net,
        sub: "↓ " + P.fmtRate(pc.net.rx) + "  ↑ " + P.fmtRate(pc.net.tx), small: true };
    }
    if (key === "cputemp" || key === "gputemp") {
      var t = temp(pc, key === "gputemp");
      return { label: key === "cputemp" ? "CPU temp" : "GPU temp", value: t || 0, max: 100, text: t === null || t === undefined ? "-" : Math.round(t) + "°C", color: t > 80 ? C.error : t > 65 ? C.warn : C.cputemp, sub: "" };
    }
    if (key === "battery") {
      var b = pc.battery;
      return { label: "Battery", value: b ? b.percent : 0, max: 100, text: b && b.percent !== null ? b.percent + "%" : "-", color: C.battery, sub: b ? b.status : "No battery" };
    }
    return { label: key, value: 0, max: 100, text: "-", color: C.off, sub: "" };
  }
  P.pcMetric = metric;

  P.widget("gauge", {
    render: function (w) {
      var pc = pcOr(w);
      if (!pc) return;
      var m = metric(pc, w.opts.metric || "cpu"), ring = w.opts.style === "ring";
      if (!w.built) {
        w.body.innerHTML = ring
          ? '<canvas data-k="ring" style="position:absolute;left:8%;top:8%;width:84%;height:84%"></canvas><div class="center"><div class="big" data-k="val"></div><div class="small sub" data-k="lbl"></div></div>'
          : '<div class="sub small ell" data-k="lbl"></div><div class="big" data-k="val"></div><div class="small sub ell" data-k="sub"></div><canvas class="spark" data-k="spark"></canvas>';
        P.bind(w);
        w.built = true;
      }
      var k = w.k;
      k.val.style.fontSize = Math.min(w.px / (m.small ? 6 : 3.6), w.py * (ring ? 0.24 : 0.34)) + "px";
      P.txt(k.val, m.text);
      P.txt(k.lbl, m.label);
      if (ring) { P.ring(k.ring, m.value / (m.max || 100), m.color); return; }
      P.txt(k.sub, m.sub);
      if (m.history && m.history.length > 1) P.spark(k.spark, m.history, m.color, w.opts.metric === "net" ? 0 : 100);
      else k.spark.style.display = m.history ? "" : "none";
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("pcsystem", {
    render: function (w) {
      var pc = pcOr(w);
      if (!pc) return;
      if (!w.built) { w.body.innerHTML = '<div class="fx"><b class="f1 ell" data-k="host"></b><span class="pill ok">online</span></div><div class="small sub ell" data-k="os"></div><div data-k="rows"></div>'; P.bind(w); w.built = true; }
      P.txt(w.k.host, "💻 " + pc.hostname);
      P.txt(w.k.os, pc.os + " · up " + P.fmtUp(pc.uptime));
      var html = "";
      ["cpu", "ram", "gpu", "disk", "cputemp"].forEach(function (key) {
        if (key === "gpu" && !pc.gpu) return;
        if (key === "cputemp" && temp(pc, false) === null) return;
        var m = metric(pc, key);
        html += '<div class="kv"><span>' + P.esc(m.label) + "</span><b>" + P.esc(m.text) + "</b></div>" + (key !== "cputemp" ? P.bar(m.value / m.max, m.color) : "");
      });
      P.html(w.k.rows, html);
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("network", {
    render: function (w) {
      var pc = pcOr(w);
      if (!pc) return;
      if (!w.built) {
        w.body.innerHTML = P.head(w) + '<div class="fx"><div class="f1"><div class="small sub">Down</div><div class="mid" data-k="rx"></div></div><div class="f1">' +
          '<div class="small sub">Up</div><div class="mid" data-k="tx"></div></div></div><div class="small sub" data-k="ping"></div><canvas class="spark" data-k="spark"></canvas>';
        P.bind(w); w.built = true;
      }
      P.txt(w.k.rx, P.fmtRate(pc.net.rx));
      P.txt(w.k.tx, P.fmtRate(pc.net.tx));
      var p = pc.ping;
      P.txt(w.k.ping, p ? "Ping " + p.host + ": " + (p.ms === null || p.ms === undefined ? "no answer" : Math.round(p.ms) + " ms") : "");
      P.spark(w.k.spark, pc.net.history, P.COLORS.net, 0);
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("processes", {
    render: function (w) {
      var pc = pcOr(w);
      if (!pc) return;
      if (!w.built) { w.body.innerHTML = P.head(w) + '<div class="list" data-k="rows"></div>'; P.bind(w); w.built = true; }
      var count = Math.max(1, Math.min(20, parseInt(w.opts.count, 10) || 8)), html = "";
      if (!pc.top || !pc.top.length) { P.html(w.k.rows, '<div class="sub small">' + (pc.processes === false ? "Process sharing is off on the PC." : "Collecting…") + "</div>"); return; }
      pc.top.slice(0, count).forEach(function (p) {
        html += '<div class="kv row-line" data-pid="' + p.pid + '" data-name="' + P.esc(p.name) + '"><span>' + P.esc(p.name) + '</span><b>' + p.cpu + '% <span class="sub">' + p.mem + "%</span></b></div>";
      });
      P.html(w.k.rows, html);
      w.k.rows.onclick = function (e) {
        var t = e.target;
        while (t && t !== w.k.rows && !t.getAttribute("data-pid")) t = t.parentNode;
        if (!t || t === w.k.rows) return;
        var pid = parseInt(t.getAttribute("data-pid"), 10), name = t.getAttribute("data-name");
        P.confirm("End " + name + " (" + pid + ") on the PC?", function () { P.pcAct("kill", { pid: pid }); }, "End process");
      };
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("nowplaying", {
    render: function (w) {
      var pc = pcOr(w);
      if (!pc) return;
      if (!w.built) {
        w.body.innerHTML = '<div class="small sub ell" data-k="player"></div><div class="mid ell" data-k="title"></div><div class="sub ell" data-k="artist"></div>' +
          '<div class="btns fx"><button class="btn f1 big-ic" data-a="media_previous">⏮</button><button class="btn f1 pri big-ic" data-a="media_play_pause">⏯</button>' +
          '<button class="btn f1 big-ic" data-a="media_next">⏭</button></div><div class="btns fx"><button class="btn f1 big-ic" data-a="volume_down">🔉</button>' +
          '<button class="btn f1 big-ic" data-a="volume_mute" data-k="mute">🔇</button><button class="btn f1 big-ic" data-a="volume_up">🔊</button></div>';
        P.bind(w); w.built = true;
        w.body.onclick = function (e) { var a = e.target.getAttribute("data-a"); if (a) P.pcAct(a); };
      }
      var m = pc.media, a = pc.audio;
      P.txt(w.k.player, (m ? (m.player || "Player") + " · " + m.status : "Nothing playing") + (a ? "   🔈 " + a.volume + "%" + (a.muted ? " (muted)" : "") : ""));
      P.txt(w.k.title, m ? m.title || "-" : "");
      P.txt(w.k.artist, m ? m.artist : "");
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("pcpower", {
    render: function (w) {
      var pc = pcOr(w);
      if (!pc) return;
      var key = pc.power_actions ? "p" : "n";
      if (w.built === key) return;
      w.built = key;
      var html = P.head(w) + '<div class="btns">';
      [["lock", "🔒 Lock"], ["screen_off", "Screen off"], ["suspend", "💤 Sleep"]].forEach(function (b) { html += '<button class="btn" data-a="' + b[0] + '">' + b[1] + "</button>"; });
      html += '<button class="btn dng" data-a="reboot"' + (pc.power_actions ? "" : " disabled") + '>Restart</button><button class="btn dng" data-a="poweroff"' +
        (pc.power_actions ? "" : " disabled") + ">Shut down</button></div>" + (pc.power_actions ? "" : '<div class="tiny sub">Restart and shut down are off: tablet pc-agent allow-power on</div>');
      w.body.innerHTML = html;
      w.body.onclick = function (e) {
        var a = e.target.getAttribute("data-a");
        if (!a || e.target.disabled) return;
        if (a === "reboot" || a === "poweroff" || a === "suspend") P.confirm((a === "reboot" ? "Restart" : a === "poweroff" ? "Shut down" : "Suspend") + " the PC?", function () { P.pcAct(a); });
        else P.pcAct(a);
      };
    }
  });

  // ------------------------------------------------------------------------------------------
  function tintOf(hex, alpha) {
    var n = parseInt(hex.slice(1), 16);
    return "rgba(" + ((n >> 16) & 255) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + alpha + ")";
  }
  P.widget("shortcuts", {
    render: function (w) {
      var d = P.data.shortcuts;
      if (!d) { P.html(w.body, '<div class="center sub">' + P.S("loading") + "</div>"); return; }
      if (!d.online || d.error || !d.data) { offline(w); return; }
      w.el.removeAttribute("data-pcoff");
      var list = d.data.shortcuts || [], filter = String(w.opts.filter || "").toLowerCase().trim();
      if (filter) list = list.filter(function (s) { return (s.name + " " + (s.group || "")).toLowerCase().indexOf(filter) >= 0; });
      var cols = Math.max(1, Math.min(8, parseInt(w.opts.columns, 10) || 4)), html = P.head(w) + '<div class="tiles">';
      var width = (100 / cols - 1.2).toFixed(2);
      var byId = {};
      list.forEach(function (s) {
        byId[s.id] = s;
        var tint = /^#[0-9a-f]{6}$/i.test(s.color || "") ? ";border-color:" + s.color + ";background:" + tintOf(s.color, 0.16) : "";
        html += '<div class="tile" style="width:' + width + "%;margin:.6%;height:" + Math.max(48, Math.min(90, w.px / cols * 0.8)) + "px" + tint + '" data-id="' + P.esc(s.id) +
          '"><span class="ic">' + P.esc(s.icon || (s.kind === "macro" ? "\ud83d\udd27" : "\u25B6")) + "</span><span>" + P.esc(s.name) + "</span></div>";
      });
      if (!list.length) html += '<div class="sub small" style="padding:.4em">No shortcuts yet. Add them in the PC app under Shortcuts.</div>';
      P.html(w.body, html + "</div>");
      w.body.onclick = function (e) {
        var t = e.target;
        while (t && t !== w.body && !t.getAttribute("data-id")) t = t.parentNode;
        if (!t || t === w.body) return;
        var item = byId[t.getAttribute("data-id")] || {};
        var go = function () { P.pcAct("shortcut", { id: t.getAttribute("data-id") }); };
        if (item.confirm) P.confirm(P.S("run_q", item.name || ""), go); else go();
      };
    }
  });
})();
