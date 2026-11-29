/* Media widgets on the tablet: radio, player, screensaver, sounds. ES5. */
(function () {
  "use strict";
  var P = window.Panel;

  function audioText() {
    var s = P.data.state;
    if (!s || !s.audio || s.audio === "unknown") return "";
    return /^play/i.test(s.audio) ? "▶ " + s.audio.replace(/^playing\s*/i, "") : s.audio;
  }
  function stopAudio() { P.act({ action: "radio", genre: "stop" }); }

  P.widget("radio", {
    render: function (w) {
      var d = P.data.radio;
      if (!d) { P.html(w.body, '<div class="center sub">' + P.S("loading") + "</div>"); return; }
      if (!w.built) {
        w.body.innerHTML = P.head(w) + '<div class="small sub ell" data-k="now"></div><div class="list" data-k="list" style="max-height:62%"></div>' +
          '<div class="btns"><button class="btn sm dng" data-k="stop">■ Stop</button><button class="btn sm" data-k="sleep">Sleep timer</button></div>';
        P.bind(w);
        w.built = true;
        w.k.stop.onclick = stopAudio;
        w.k.sleep.onclick = function () { P.toolSheet("radio"); };
        w.k.list.onclick = function (e) {
          var id = e.target.getAttribute("data-id");
          if (id) P.post("/api/radio/play", { station: id }, function () { P.refresh("state"); P.refresh("radio"); });
        };
      }
      var html = "";
      (d.stations || []).forEach(function (s) {
        html += '<button class="chip' + (s.id === d["default"] ? " on" : "") + '" data-id="' + P.esc(s.id) + '">' + P.esc(s.name) + "</button>";
      });
      P.html(w.k.list, html);
      var now = audioText();
      P.txt(w.k.now, (now || "Not playing") + (d.sleep_at ? "  ·  sleeps at " + P.clockText(new Date(d.sleep_at * 1000)) : ""));
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("player", {
    init: function (w) {
      w.body.innerHTML = P.head(w) + '<input type="text" data-k="q" placeholder="Search YouTube or paste a link">' +
        '<div class="btns"><button class="btn sm pri" data-k="audio">♫ Audio</button><button class="btn sm" data-k="video">▶ Video</button>' +
        '<button class="btn sm dng" data-k="stop">■ Stop</button><button class="btn sm" data-k="anime">Anime</button></div><div class="small sub ell" data-k="now"></div>';
      P.bind(w);
      function go(action) {
        var q = w.k.q.value.trim();
        if (!q) { w.k.q.focus(); return; }
        P.act({ action: action, query: q }, null, "Looking it up…");
        w.k.q.blur();
      }
      w.k.audio.onclick = function () { go("yt"); };
      w.k.video.onclick = function () { go("watch"); };
      w.k.stop.onclick = function () { P.act({ action: "yt_stop" }); P.act({ action: "watch_stop" }); };
      w.k.q.onkeydown = function (e) { if (e.keyCode === 13) go("yt"); };
      w.k.anime.onclick = function () { P.act({ action: "anime", what: "app" }); };
    },
    render: function (w) { P.txt(w.k.now, audioText()); }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("screensaver", {
    init: function (w) {
      w.body.innerHTML = P.head(w) + '<div class="mid" data-k="state"></div><div class="small sub ell" data-k="path"></div>' +
        '<div class="btns"><button class="btn sm pri" data-k="start">Start</button><button class="btn sm" data-k="stop">Stop</button></div>';
      P.bind(w);
      w.k.start.onclick = function () { P.toolAct("screensaver", "start", {}, function () { P.refresh("state"); }); };
      w.k.stop.onclick = function () { P.toolAct("screensaver", "stop", {}, function () { P.refresh("state"); }); };
    },
    render: function (w) {
      var s = P.data.state && P.data.state.screensaver;
      P.txt(w.k.state, s ? (s.on ? "Playing" : "Off") : "-");
      P.txt(w.k.path, s && s.path ? s.path.split("/").pop() : "Long-press to choose the video.");
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("sounds", {
    init: function (w) {
      w.body.innerHTML = P.head(w) + '<div class="list" data-k="list" style="max-height:70%"><span class="sub small">' + P.S("loading") + "</span></div>" +
        '<div class="btns"><button class="btn sm dng" data-k="stop">■ Stop</button><button class="btn sm" data-k="chime">Chime</button></div>';
      P.bind(w);
      w.k.stop.onclick = function () { P.act({ action: "sound_stop" }); };
      w.k.chime.onclick = function () { P.act({ action: "alarm_play" }); };
      w.k.list.onclick = function (e) { var n = e.target.getAttribute("data-n"); if (n) P.act({ action: "alarm_play", name: n }); };
      P.post("/api/tablet/action", { action: "alarm_list" }, function (ok, d) {
        var data = ok && d.data ? d.data : { custom: [], system: [] }, html = "";
        data.custom.concat(data.system).slice(0, 40).forEach(function (n) {
          html += '<button class="chip" data-n="' + P.esc(n) + '">' + P.esc(n.replace(/\.(ogg|mp3|wav|m4a)$/i, "")) + "</button>";
        });
        P.html(w.k.list, html || '<span class="sub small">No sound files found.</span>');
      }, true);
    },
    render: function () {}
  });
})();
