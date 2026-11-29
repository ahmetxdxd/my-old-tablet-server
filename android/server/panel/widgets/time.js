/* Time widgets: clock, analog, worldclock, calendar, countdown, pomodoro, alarm. ES5 (Chrome 30). */
(function () {
  "use strict";
  var P = window.Panel;
  var DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  var MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

  function fit(w, chars, share) {
    // a font size that fills the widget: by width for "chars" digits, by height for "share" of it
    return Math.max(12, Math.min(w.px / (chars * 0.58), w.py * (share || 0.5)));
  }

  // ------------------------------------------------------------------------------------------
  P.widget("clock", {
    tick: 1,
    init: function (w) {
      w.body.innerHTML = '<div class="center"><div class="huge" data-k="time"></div><div class="mid sub" data-k="date"></div>' +
        '<canvas data-k="dial"></canvas><div class="small sub" data-k="status"></div></div>';
      P.bind(w);
      w.body.onclick = function () { if (w.opts.fullscreen !== false) P.fullClock(w.opts.style || "minimal"); };
    },
    render: function (w) {
      var n = P.now(), style = w.opts.style || "minimal", k = w.k, secs = w.opts.seconds !== false;
      w.body.className = "body t-" + style;
      if (style === "sky") {
        var c = P.skyColours(n.getHours());
        w.body.style.background = "-webkit-linear-gradient(top, " + c[0] + ", " + c[1] + ")";
      } else {
        w.body.style.background = "";
      }
      var size = fit(w, secs && style !== "flip" ? 6.4 : 5, 0.48);
      if (style === "analog") {
        k.time.style.display = "none";
        k.dial.style.display = "block";
        k.dial.style.margin = "0 auto";
        P.analog(k.dial, n, Math.min(w.px, w.py) * 0.72, P.theme.text);
      } else {
        k.dial.style.display = "none";
        k.time.style.display = "";
        k.time.style.fontSize = size + "px";
        if (style === "flip") {
          P.html(k.time, '<span class="flip">' + P.pad(n.getHours()) + '</span><span class="flip">' + P.pad(n.getMinutes()) + "</span>");
        } else {
          P.html(k.time, P.esc(P.clockText(n)) + (secs ? '<span class="fs-sec">' + P.pad(n.getSeconds()) + "</span>" : ""));
        }
      }
      k.date.style.fontSize = Math.max(11, size * 0.2) + "px";
      P.txt(k.date, P.longDate(n));
      if (w.opts.status === false && w.opts.weather === false) { P.txt(k.status, ""); return; }
      var bits = [], wx = P.data.weather, tab = P.data.tablet;
      if (w.opts.weather !== false && wx && wx.current) bits.push(Math.round(wx.current.temp) + "°  " + wx.current.label);
      if (w.opts.status !== false) {
        if (tab && tab.battery && tab.battery.percent !== null && tab.battery.percent !== undefined) bits.push("🔋 " + tab.battery.percent + "%");
        if (P.data.pc) bits.push(P.pc() ? "💻 " + P.S("online") : "💻 " + P.S("offline"));
      }
      P.txt(k.status, bits.join("   ·   "));
    }
  });

  // ------------------------------------------------------------------------------------------
  // UTC time for a fixed offset, expressed as a Date whose local getters show that zone's wall clock
  function zoneTime(hours) {
    var real = Date.now();
    var shifted = new Date(real + hours * 3600000);
    return new Date(shifted.getUTCFullYear(), shifted.getUTCMonth(), shifted.getUTCDate(), shifted.getUTCHours(), shifted.getUTCMinutes(), shifted.getUTCSeconds());
  }
  function zoneOrLocal(text) {
    var s = String(text === undefined || text === null ? "" : text).replace(/\s/g, "").replace(",", ".");
    if (s === "" || isNaN(parseFloat(s))) return P.now();
    return zoneTime(parseFloat(s));
  }
  P.zoneTime = zoneTime;

  P.widget("analog", {
    tick: 1,
    init: function (w) {
      w.body.innerHTML = '<div class="center"><canvas data-k="dial" style="margin:0 auto"></canvas><div class="small sub" data-k="label"></div></div>';
      P.bind(w);
    },
    render: function (w) {
      var label = w.opts.label || "", size = Math.min(w.px, w.py - (label ? 24 : 0)) * 0.86;
      P.analog(w.k.dial, zoneOrLocal(w.opts.offset), size, P.theme.text, P.settings && P.settings.accent);
      P.txt(w.k.label, label);
    }
  });

  // ------------------------------------------------------------------------------------------
  function parsePlaces(text) {
    var out = [];
    String(text || "").split("\n").forEach(function (line) {
      var i = line.lastIndexOf("=");
      if (i < 1) return;
      var hours = parseFloat(line.slice(i + 1).replace(",", "."));
      if (!isNaN(hours) && hours >= -12 && hours <= 14) out.push({ name: line.slice(0, i).trim(), hours: hours });
    });
    return out.slice(0, 12);
  }
  P.widget("worldclock", {
    tick: 10,
    init: function (w) { w.body.innerHTML = P.head(w) + '<div data-k="rows" class="list"></div>'; P.bind(w); },
    render: function (w) {
      var here = P.now(), html = "", places = parsePlaces(w.opts.places);
      places.forEach(function (p) {
        var t = zoneTime(p.hours);
        var day = t.getDate() !== here.getDate() ? (t.getTime() > here.getTime() ? " +1" : " −1") : "";
        html += '<div class="kv row-line"><span>' + P.esc(p.name) + '</span><b class="mid">' + P.esc(P.clockText(t)) +
          '<small class="sub">' + day + "</small></b></div>";
      });
      P.html(w.k.rows, html || '<div class="sub">Add places as Name=hours, one per line.</div>');
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("calendar", {
    tick: 300,
    init: function (w) {
      w.shift = 0;
      w.body.innerHTML = '<div class="fx jb"><button class="btn sm" data-k="prev">‹</button><b data-k="title" class="f1" style="text-align:center"></b>' +
        '<button class="btn sm" data-k="next">›</button></div><table class="cal" data-k="grid"></table>';
      P.bind(w);
      w.k.prev.onclick = function () { w.shift--; P.widgetRender(w); };
      w.k.next.onclick = function () { w.shift++; P.widgetRender(w); };
      w.k.title.onclick = function () { w.shift = 0; P.widgetRender(w); };
    },
    render: function (w) {
      var today = P.now(), first = new Date(today.getFullYear(), today.getMonth() + w.shift, 1);
      var monday = w.opts.monday !== false, start = (first.getDay() + (monday ? 6 : 0)) % 7;
      var names = monday ? DAYS : ["Sun"].concat(DAYS.slice(0, 6));
      var html = "<tr>" + names.map(function (d) { return "<th>" + d.slice(0, 2) + "</th>"; }).join("") + "</tr>";
      var day = new Date(first.getFullYear(), first.getMonth(), 1 - start);
      for (var r = 0; r < 6; r++) {
        html += "<tr>";
        for (var c = 0; c < 7; c++) {
          var cls = day.getMonth() !== first.getMonth() ? "out" : "";
          if (day.toDateString() === today.toDateString()) cls += " today";
          html += '<td class="' + cls + '">' + day.getDate() + "</td>";
          day = new Date(day.getFullYear(), day.getMonth(), day.getDate() + 1);
        }
        html += "</tr>";
        if (day.getMonth() !== first.getMonth() && r >= 3) break;
      }
      P.txt(w.k.title, MONTHS[first.getMonth()] + " " + first.getFullYear());
      P.html(w.k.grid, html);
      w.k.grid.style.fontSize = Math.max(10, Math.min(w.px / 16, w.py / 13)) + "px";
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("countdown", {
    tick: 30,
    init: function (w) {
      w.body.innerHTML = '<div class="center"><div class="sub" data-k="label"></div><div class="huge" data-k="days"></div><div class="small sub" data-k="rest"></div></div>';
      P.bind(w);
    },
    render: function (w) {
      var m = /^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{2}))?$/.exec(String(w.opts.date || "").trim());
      P.txt(w.k.label, w.opts.label || "");
      if (!m) { P.txt(w.k.days, "?"); P.txt(w.k.rest, "Set a date like 2027-01-01"); return; }
      var target = new Date(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0)), left = target.getTime() - P.now().getTime();
      w.k.days.style.fontSize = Math.min(w.px / 4.5, w.py * 0.42) + "px";
      if (left <= 0) { P.txt(w.k.days, "🎉"); P.txt(w.k.rest, target.toDateString()); return; }
      var d = Math.floor(left / 86400000), h = Math.floor(left % 86400000 / 3600000), mi = Math.floor(left % 3600000 / 60000);
      P.txt(w.k.days, d ? d + (d === 1 ? " day" : " days") : h + " h " + mi + " min");
      P.txt(w.k.rest, d ? h + " h " + mi + " min · " + target.toDateString() : target.toDateString());
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("pomodoro", {
    tick: 1,
    init: function (w) {
      w.body.innerHTML = '<div class="center"><div class="sub" data-k="phase"></div><div class="huge" data-k="left"></div>' +
        '<div class="btns"><button class="btn pri" data-k="go"></button><button class="btn" data-k="reset">Reset</button></div></div>';
      P.bind(w);
      var s = w.state || {};
      w.p = { phase: s.phase || "work", end: s.end || 0, paused: s.paused || 0 };
      w.k.go.onclick = function () {
        var p = w.p, now = Date.now();
        if (p.end && !p.paused) { p.paused = p.end - now; p.end = 0; }
        else if (p.paused) { p.end = now + p.paused; p.paused = 0; }
        else p.end = now + minutes(w, p.phase) * 60000;
        w.save(p); P.widgetRender(w);
      };
      w.k.reset.onclick = function () { w.p = { phase: "work", end: 0, paused: 0 }; w.save(w.p); P.widgetRender(w); };
    },
    render: function (w) {
      var p = w.p, now = Date.now(), left = p.end ? p.end - now : p.paused || minutes(w, p.phase) * 60000;
      if (p.end && left <= 0) {
        P.toast(p.phase === "work" ? "Time for a break." : "Back to work.");
        p.phase = p.phase === "work" ? "rest" : "work";
        p.end = now + minutes(w, p.phase) * 60000;
        w.save(p);
        left = p.end - now;
      }
      var s = Math.max(0, Math.round(left / 1000));
      w.k.left.style.fontSize = Math.min(w.px / 3.6, w.py * 0.38) + "px";
      P.txt(w.k.left, P.pad(Math.floor(s / 60)) + ":" + P.pad(s % 60));
      P.txt(w.k.phase, p.phase === "work" ? "Focus" : "Break");
      P.txt(w.k.go, p.end ? "Pause" : p.paused ? "Resume" : "Start");
    }
  });
  function minutes(w, phase) {
    var v = parseInt(phase === "work" ? w.opts.work : w.opts.rest, 10);
    return v > 0 ? Math.min(v, 180) : phase === "work" ? 25 : 5;
  }

  // ------------------------------------------------------------------------------------------
  P.widget("alarm", {
    init: function (w) {
      w.body.innerHTML = P.head(w) + '<div class="big" data-k="next"></div><div class="small sub" data-k="list"></div>' +
        '<div class="btns" data-k="btns"></div>';
      P.bind(w);
    },
    render: function (w) {
      var d = P.need("alarms", w.k.list);
      if (!d) return;
      P.txt(w.k.next, d.next || "No alarm");
      w.k.next.style.fontSize = Math.min(w.px / 6, w.py * 0.3) + "px";
      var lines = (d.alarms || []).map(function (a) { return a.label; });
      if (d.snoozed_until) lines.unshift("Snoozed until " + P.clockText(new Date(d.snoozed_until * 1000)));
      P.txt(w.k.list, lines.join("  ·  ") || "Long-press to add alarms.");
      var key = d.ringing ? "r" : "n";
      if (w.btnKey === key) return;
      w.btnKey = key;
      w.k.btns.innerHTML = "";
      function add(label, fn, cls) { var b = document.createElement("button"); b.className = "btn sm " + (cls || ""); b.textContent = label; b.onclick = fn; w.k.btns.appendChild(b); }
      if (d.ringing) {
        add("Stop", function () { P.post("/api/alarm", { op: "stop" }); }, "dng");
        add("Snooze", function () { P.post("/api/alarm", { op: "snooze" }); });
      } else {
        add("Edit", function () { P.toolSheet("alarm"); });
        add("Test", function () { P.toolAct("alarm", "test"); });
      }
    }
  });
})();
