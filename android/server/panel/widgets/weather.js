/* Weather widgets: weather, sunmoon, airquality. Data from the tablet's Open-Meteo cache. ES5. */
(function () {
  "use strict";
  var P = window.Panel;

  // WMO weather codes -> Unicode 6 symbols (Android 4.4 has no newer emoji)
  function icon(code, day) {
    if (code === 0) return day === false ? "🌙" : "☀";
    if (code <= 2) return "⛅";
    if (code === 3) return "☁";
    if (code === 45 || code === 48) return "🌁";
    if (code >= 51 && code <= 67) return "☔";
    if (code >= 71 && code <= 77) return "❄";
    if (code >= 80 && code <= 82) return "☔";
    if (code === 85 || code === 86) return "❄";
    if (code >= 95) return "⚡";
    return "☁";
  }
  P.weatherIcon = icon;
  var DAY = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  function dayName(iso, i) {
    if (i === 0) return "Today";
    var p = String(iso).split("-");
    return p.length === 3 ? DAY[new Date(+p[0], +p[1] - 1, +p[2]).getDay()] : iso;
  }

  P.widget("weather", {
    init: function (w) {
      w.body.innerHTML = '<div class="fx"><div class="f1"><div class="sub ell" data-k="place"></div><div class="fx"><span class="huge" data-k="temp"></span>' +
        '<span data-k="icon" style="margin-left:.2em"></span></div><div class="ell" data-k="label"></div><div class="small sub ell" data-k="more"></div></div></div>' +
        '<div class="fx" data-k="days" style="margin-top:.5em"></div>';
      P.bind(w);
    },
    render: function (w) {
      var d = P.need("weather", w.k.more);
      if (!d) return;
      if (!d.current) { P.txt(w.k.more, d.error || ""); return; }
      var c = d.current, imperial = d.units === "imperial", big = Math.min(w.px / 4.2, w.py * (w.gh > 1 ? 0.32 : 0.5));
      w.k.temp.style.fontSize = big + "px";
      w.k.icon.style.fontSize = big * 0.75 + "px";
      P.txt(w.k.place, d.place + (d.stale ? "  (offline)" : ""));
      P.txt(w.k.temp, Math.round(c.temp) + "°");
      P.txt(w.k.icon, icon(c.code, c.day));
      P.txt(w.k.label, c.label);
      P.txt(w.k.more, "Feels " + Math.round(c.feels) + "°  ·  " + c.humidity + "%  ·  " + Math.round(c.wind) + (imperial ? " mph" : " km/h"));
      var room = w.gh >= 2 ? Math.max(1, Math.min(parseInt(w.opts.days, 10) || 5, Math.floor(w.px / 70), (d.days || []).length)) : 0, html = "";
      for (var i = 0; i < room; i++) {
        var day = d.days[i];
        html += '<div class="f1 fc-day"><div class="small sub">' + dayName(day.date, i) + '</div><span class="ic">' + icon(day.code, true) +
          '</span><div class="small">' + Math.round(day.max) + '° <span class="sub">' + Math.round(day.min) + "°</span></div></div>";
      }
      P.html(w.k.days, html);
    }
  });

  // ------------------------------------------------------------------------------------------
  function hm(iso) { var m = /T(\d{2}):(\d{2})/.exec(iso || ""); return m ? { h: +m[1], m: +m[2], text: m[1] + ":" + m[2] } : null; }
  var PHASES = ["🌑", "🌒", "🌓", "🌔", "🌕", "🌖", "🌗", "🌘"];
  var PHASE_NAMES = ["New moon", "Waxing crescent", "First quarter", "Waxing gibbous", "Full moon", "Waning gibbous", "Last quarter", "Waning crescent"];
  function moon() {
    var days = (Date.now() - 947182440000) / 86400000, age = ((days % 29.530588853) + 29.530588853) % 29.530588853;
    var i = Math.round(age / 29.530588853 * 8) % 8;
    return { icon: PHASES[i], name: PHASE_NAMES[i], lit: Math.round((1 - Math.cos(age / 29.530588853 * 2 * Math.PI)) / 2 * 100) };
  }
  P.widget("sunmoon", {
    tick: 300,
    init: function (w) {
      w.body.innerHTML = P.head(w) + '<div class="kv"><span>☀ Sunrise</span><b data-k="rise"></b></div><div class="kv"><span>Sunset</span><b data-k="set"></b></div>' +
        '<div data-k="bar"></div><div class="small sub" data-k="len"></div><div class="kv" style="margin-top:.4em"><span data-k="moon"></span><b data-k="lit"></b></div>';
      P.bind(w);
    },
    render: function (w) {
      var m = moon();
      P.txt(w.k.moon, m.icon + " " + m.name);
      P.txt(w.k.lit, m.lit + "%");
      var d = P.data.weather, rise = hm(d && d.sunrise), set = hm(d && d.sunset);
      if (!rise || !set) { P.txt(w.k.rise, "-"); P.txt(w.k.set, "-"); P.html(w.k.bar, ""); P.txt(w.k.len, d && d.error ? d.error : ""); return; }
      P.txt(w.k.rise, rise.text);
      P.txt(w.k.set, set.text);
      var n = P.now(), a = rise.h * 60 + rise.m, b = set.h * 60 + set.m, now = n.getHours() * 60 + n.getMinutes();
      P.html(w.k.bar, P.bar((now - a) / (b - a), "#fbbf24"));
      var len = b - a;
      P.txt(w.k.len, "Daylight " + Math.floor(len / 60) + " h " + len % 60 + " min" + (now > a && now < b ? " · " + Math.floor((b - now) / 60) + " h " + (b - now) % 60 + " min left" : ""));
    }
  });

  // ------------------------------------------------------------------------------------------
  function aqiColour(v) {
    if (v === null || v === undefined) return P.COLORS.off;
    return v <= 20 ? "#22c55e" : v <= 40 ? "#84cc16" : v <= 60 ? "#facc15" : v <= 80 ? "#f97316" : v <= 100 ? "#ef4444" : "#a21caf";
  }
  P.widget("airquality", {
    init: function (w) {
      w.body.innerHTML = P.head(w) + '<div class="fx"><span class="huge" data-k="aqi"></span><div class="f1" style="margin-left:.5em"><div data-k="label"></div>' +
        '<div class="small sub" data-k="place"></div></div></div><div class="small" data-k="pm"></div>';
      P.bind(w);
    },
    render: function (w) {
      var d = P.need("air", w.k.pm);
      if (!d) return;
      w.k.aqi.style.fontSize = Math.min(w.px / 4, w.py * 0.4) + "px";
      w.k.aqi.style.color = aqiColour(d.aqi);
      P.txt(w.k.aqi, d.aqi === null || d.aqi === undefined ? "-" : Math.round(d.aqi));
      P.txt(w.k.label, d.label || "");
      P.txt(w.k.place, (d.place || "") + " · European AQI");
      var bits = [];
      if (d.pm2_5 !== null && d.pm2_5 !== undefined) bits.push("PM2.5 " + Math.round(d.pm2_5));
      if (d.pm10 !== null && d.pm10 !== undefined) bits.push("PM10 " + Math.round(d.pm10));
      if (d.ozone !== null && d.ozone !== undefined) bits.push("O3 " + Math.round(d.ozone));
      P.txt(w.k.pm, bits.join("  ·  ") + (bits.length ? " µg/m³" : ""));
    }
  });
})();
