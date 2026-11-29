/* Assistant widgets: jarvis, chat, hermes, inbox, tasks. ES5. */
(function () {
  "use strict";
  var P = window.Panel;

  function jarvisAct(action, cb) { P.post("/api/jarvis/action", { action: action }, function (ok, d) { P.refresh("jarvis"); if (cb) cb(ok, d); }); }

  P.widget("jarvis", {
    init: function (w) {
      w.body.innerHTML = '<div class="fx"><span class="big" data-k="orb">🎤</span><div class="f1" style="margin-left:.5em"><b>Jarvis</b>' +
        '<div class="small sub ell" data-k="state"></div></div></div><div class="small ell" data-k="last" style="margin-top:.4em"></div>' +
        '<div class="btns"><button class="btn sm" data-k="mic"></button><button class="btn sm" data-k="chat">💬 Chat</button></div>';
      P.bind(w);
      w.k.mic.onclick = function () { var v = (P.data.jarvis || {}).voice || {}; jarvisAct(v.state && v.state !== "off" ? "mic_off" : "mic_on"); };
      w.k.chat.onclick = function () { chatSheet(); };
    },
    render: function (w) {
      var d = P.need("jarvis", w.k.state);
      if (!d) return;
      var v = d.voice || {}, on = v.state && v.state !== "off";
      P.txt(w.k.orb, v.state === "listening" || v.state === "recording" ? "🔴" : v.state === "thinking" ? "💭" : v.state === "speaking" ? "🔊" : "🎤");
      P.txt(w.k.state, !d.has_key && !(d.hermes && d.hermes.ready) ? "No AI set up: long-press" : (v.message || v.state || "off") + (d.model ? " · " + d.model : ""));
      var last = (d.history || []).slice(-1)[0];
      P.txt(w.k.last, last ? (last.role === "user" ? "You: " : "") + last.text : "Say “Jarvis” or tap Chat.");
      P.txt(w.k.mic, on ? "Mic off" : "Mic on");
    }
  });

  // ------------------------------------------------------------------------------------------
  function bubbles(history) {
    return (history || []).slice(-30).map(function (m) {
      return '<div class="msg ' + (m.role === "user" ? "me" : "ai") + '">' + P.esc(m.text) + "</div>";
    }).join("");
  }
  function send(text, speak, done) {
    if (!text) return;
    P.post("/api/jarvis/chat", { text: text, speak: !!speak }, function (ok) { P.refresh("jarvis"); if (done) done(ok); }, true);
  }
  function chatSheet() {
    var body = P.sheet("Jarvis", '<div data-r="log" style="padding-bottom:4.5em"></div><div class="fx" style="position:absolute;left:1em;right:1em;bottom:.8em">' +
      '<input type="text" class="f1" data-r="in" placeholder="Ask anything"><button class="btn pri" data-r="go">Send</button></div>');
    var log = body.querySelector("[data-r=log]"), input = body.querySelector("[data-r=in]");
    log.innerHTML = bubbles((P.data.jarvis || {}).history);
    body.scrollTop = body.scrollHeight;
    function go() {
      var t = input.value.trim();
      if (!t) return;
      input.value = "";
      log.innerHTML += '<div class="msg me">' + P.esc(t) + '</div><div class="msg ai sub">…</div>';
      body.scrollTop = body.scrollHeight;
      send(t, false, function () {
        P.get("/api/data?topics=jarvis", function (d) { if (d) { log.innerHTML = bubbles(d.topics.jarvis.history); body.scrollTop = body.scrollHeight; } });
      });
    }
    body.querySelector("[data-r=go]").onclick = go;
    input.onkeydown = function (e) { if (e.keyCode === 13) go(); };
  }
  P.chatSheet = chatSheet;

  P.widget("chat", {
    init: function (w) {
      w.body.innerHTML = '<div class="list" data-k="log" style="position:absolute;left:.6em;right:.6em;top:.5em;bottom:3.2em"></div>' +
        '<div class="fx" style="position:absolute;left:.6em;right:.6em;bottom:.5em"><input type="text" class="f1" data-k="in" placeholder="Ask Jarvis">' +
        '<button class="btn sm pri" data-k="go">Send</button></div>';
      P.bind(w);
      var go = function () {
        var t = w.k["in"].value.trim();
        if (!t) return;
        w.k["in"].value = "";
        w.pending = t;
        P.widgetRender(w);
        send(t, w.opts.voice, function () { w.pending = null; });
      };
      w.k.go.onclick = go;
      w.k["in"].onkeydown = function (e) { if (e.keyCode === 13) go(); };
    },
    render: function (w) {
      var d = P.data.jarvis;
      var html = bubbles(d && d.history) + (w.pending ? '<div class="msg me">' + P.esc(w.pending) + '</div><div class="msg ai sub">…</div>' : "");
      if (!html) html = '<div class="sub small">' + (d && !d.has_key && !(d.hermes && d.hermes.ready) ? "Set up an AI provider: long-press." : "Ask Jarvis anything.") + "</div>";
      P.html(w.k.log, html);
      w.k.log.scrollTop = w.k.log.scrollHeight;
    }
  });

  // ------------------------------------------------------------------------------------------
  P.widget("hermes", {
    init: function (w) {
      w.body.innerHTML = '<div class="fx"><b class="f1">👾 Hermes</b><span data-k="pill"></span></div><div class="small sub ell" data-k="model"></div>' +
        '<div data-k="rows" style="margin-top:.3em"></div><div class="btns" data-k="btns"></div>';
      P.bind(w);
    },
    render: function (w) {
      var d = P.need("hermes", w.k.rows);
      if (!d) return;
      var s = d.status || {};
      var state = !s.installed ? "off" : s.gateway && s.gateway_ready ? "ok" : s.gateway ? "warn" : "off";
      P.html(w.k.pill, '<span class="pill ' + state + '">' + (!s.installed ? "not installed" : s.gateway ? (s.gateway_ready ? "running" : "starting") : "stopped") + "</span>");
      P.txt(w.k.model, s.installed ? (s.provider || "?") + " · " + (s.model || "no model") + (s.version ? " · v" + s.version : "") : "Install it from the Store or long-press.");
      var rows = "";
      if (s.installed) {
        rows += '<div class="kv"><span>Tasks</span><b>' + (d.jobs || []).length + (d.failed ? ' <span class="bad">· ' + d.failed + " failed</span>" : "") + "</b></div>";
        if (d.next) rows += '<div class="kv"><span>Next</span><b class="ell">' + P.esc(d.next.name) + " · " + P.esc(when(d.next.next)) + "</b></div>";
        if (d.memory_mb) rows += '<div class="kv"><span>Memory</span><b>' + d.memory_mb + " MB</b></div>";
      }
      P.html(w.k.rows, rows);
      var key = s.installed + "-" + s.gateway;
      if (w.btnKey === key) return;
      w.btnKey = key;
      w.k.btns.innerHTML = "";
      function add(label, fn) { var b = document.createElement("button"); b.className = "btn sm"; b.textContent = label; b.onclick = fn; w.k.btns.appendChild(b); }
      if (!s.installed) add("Install", function () { P.toolAct("hermes", "install"); });
      else if (s.gateway) { add("Stop", function () { P.toolAct("hermes", "stop"); }); add("Tasks", function () { tasksSheet(); }); }
      else { add("Start", function () { P.toolAct("hermes", "start"); }); add("Tasks", function () { tasksSheet(); }); }
    }
  });
  function when(epoch) {
    if (!epoch) return "-";
    var d = new Date(epoch * 1000), now = P.now();
    return (d.toDateString() === now.toDateString() ? "" : ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][d.getDay()] + " ") + P.clockText(d);
  }

  // ------------------------------------------------------------------------------------------
  function mailSheet(m) {
    var body = P.sheet(m.subject, '<div class="sub small">' + P.esc(m.from) + " &lt;" + P.esc(m.address) + "&gt; · " + P.esc(m.date) + "</div>" +
      '<div class="btns"><button class="btn sm" data-r="sum">✨ Summarize</button><button class="btn sm" data-r="draft">✎ Draft a reply</button></div>' +
      '<div data-r="extra"></div><pre class="log" data-r="text">' + P.S("loading") + "</pre>");
    var text = body.querySelector("[data-r=text]"), extra = body.querySelector("[data-r=extra]");
    P.post("/api/mail", { op: "read", uid: m.uid }, function (ok, d) { text.textContent = ok ? d.message : (d.message || P.S("failed")); }, true);
    body.querySelector("[data-r=sum]").onclick = function () {
      extra.innerHTML = '<div class="line sub">Summarizing…</div>';
      P.post("/api/mail", { op: "summarize", uid: m.uid }, function (ok, d) {
        extra.innerHTML = ok ? '<h3>Summary</h3><div class="line">' + P.esc(d.summary || d.message || "") + "</div>" : '<div class="line bad">' + P.esc(d.message || P.S("failed")) + "</div>";
      }, true);
    };
    body.querySelector("[data-r=draft]").onclick = function () {
      extra.innerHTML = '<div class="line sub">Writing a draft…</div>';
      P.post("/api/mail", { op: "draft", uid: m.uid }, function (ok, d) {
        if (!ok) { extra.innerHTML = '<div class="line bad">' + P.esc(d.message || P.S("failed")) + "</div>"; return; }
        extra.innerHTML = '<h3>Reply</h3><textarea rows="8" data-r="reply"></textarea><div class="btns"><button class="btn pri" data-r="send">Send reply</button></div>';
        var reply = extra.querySelector("[data-r=reply]");
        reply.value = d.body || "";
        extra.querySelector("[data-r=send]").onclick = function () {
          var to = d.to || m.address, subject = d.subject || (/^re:/i.test(m.subject) ? m.subject : "Re: " + m.subject);
          P.confirm("Send this reply to " + to + "?", function () {
            P.post("/api/mail", { op: "send", to: to, subject: subject, body: reply.value, reply_to_id: d.reply_to_id || m.message_id, confirmed: true }, function (sent) {
              if (sent) P.closeSheet();
            });
          }, "Send");
        };
      }, true);
    };
  }

  P.widget("inbox", {
    init: function (w) {
      w.body.innerHTML = '<div class="fx"><b class="f1">✉ Inbox <span class="pill" data-k="unread"></span></b><button class="btn sm" data-k="check">↻</button></div>' +
        '<div class="small sub ell" data-k="info"></div><div class="list" data-k="list" style="position:absolute;left:.8em;right:.8em;top:4em;bottom:.5em"></div>';
      P.bind(w);
      w.k.check.onclick = function () { P.post("/api/mail", { op: "check" }, function () { P.refresh("mail"); }, true); };
      w.k.list.onclick = function (e) {
        var t = e.target;
        while (t && t !== w.k.list && !t.getAttribute("data-i")) t = t.parentNode;
        if (!t || t === w.k.list) return;
        var m = (P.data.mail.messages || [])[parseInt(t.getAttribute("data-i"), 10)];
        if (m) mailSheet(m);
      };
    },
    render: function (w) {
      var d = P.data.mail;
      if (!d) { P.html(w.k.list, '<div class="sub">' + P.S("loading") + "</div>"); return; }
      if (!d.enabled) {
        P.txt(w.k.unread, "");
        P.txt(w.k.info, "");
        P.html(w.k.list, '<div class="sub small">Mail is off. Long-press to add your IMAP account.</div>');
        return;
      }
      w.k.unread.className = "pill " + (d.unread ? "warn" : "off");
      P.txt(w.k.unread, d.unread || "0");
      P.txt(w.k.info, d.error ? d.error : "Checked " + P.ago(d.checked));
      var count = Math.max(1, Math.min(30, parseInt(w.opts.count, 10) || 5)), html = "";
      (d.messages || []).slice(0, count).forEach(function (m, i) {
        html += '<div class="row-line" data-i="' + i + '"><div class="kv"><span class="bold">' + P.esc(m.from) + '</span><b class="tiny sub">' + P.esc(shortDate(m.date)) +
          '</b></div><div class="small ell">' + P.esc(m.subject) + "</div></div>";
      });
      P.html(w.k.list, html || '<div class="sub small">No unread mail.</div>');
    }
  });
  function shortDate(text) {
    var d = new Date(text);
    if (isNaN(d.getTime())) return "";
    return d.toDateString() === new Date().toDateString() ? P.clockText(d) : d.getDate() + "/" + (d.getMonth() + 1);
  }

  // ------------------------------------------------------------------------------------------
  function taskRows(jobs) {
    return (jobs || []).map(function (j, i) {
      var state = !j.enabled ? "off" : /error|fail/.test(j.status) ? "error" : "ok";
      return '<div class="row-line" data-i="' + i + '"><div class="kv"><span>' + P.esc(j.name || j.id) + '</span><b><span class="pill ' + state + '">' +
        (j.enabled ? (j.status || "ready") : "paused") + '</span></b></div><div class="tiny sub ell">' + P.esc(j.schedule) + " · next " + P.esc(when(j.next)) +
        (j.error ? ' · <span class="bad">' + P.esc(j.error) + "</span>" : "") + "</div></div>";
    }).join("");
  }
  function taskOp(op, job, cb) {
    P.post("/api/tasks", { op: op, id: job ? job.id : undefined }, function (ok) { P.refresh("hermes"); if (cb) cb(ok); });
  }
  function taskSheet(job) {
    var body = P.sheet(job.name || job.id, '<div class="sub">' + P.esc(job.schedule) + "</div><div class='kv'><span>Next run</span><b>" + P.esc(when(job.next)) +
      "</b></div><div class='kv'><span>Last run</span><b>" + P.esc(when(job.last)) + " " + P.esc(job.status) + "</b></div>" +
      (job.error ? '<pre class="log">' + P.esc(job.error) + "</pre>" : "") + '<div class="btns" data-r="b"></div>');
    var btns = body.querySelector("[data-r=b]");
    [["run", "▶ Run now"], [job.enabled ? "pause" : "resume", job.enabled ? "Pause" : "Resume"], ["remove", "Remove"]].forEach(function (a) {
      var b = document.createElement("button");
      b.className = "btn" + (a[0] === "remove" ? " dng" : "");
      b.textContent = a[1];
      b.onclick = function () {
        var go = function () { taskOp(a[0], job, function (ok) { if (ok) P.closeSheet(); }); };
        if (a[0] === "remove") P.confirm("Remove the task " + (job.name || job.id) + "?", go, "Remove"); else go();
      };
      btns.appendChild(b);
    });
  }
  function addTask() {
    var spec = P.tools().tasks, add = null;
    (spec && spec.actions || []).forEach(function (a) { if (a.id === "add") add = a; });
    P.ask("New task", add ? add.args : [], {}, "Add", function (v) {
      P.post("/api/tasks", { op: "add", schedule: v.schedule, prompt: v.prompt, name: v.name }, function (ok) { if (ok) { P.closeSheet(); P.refresh("hermes"); } });
    });
  }
  function tasksSheet() {
    var d = P.data.hermes || {}, body = P.sheet("Hermes tasks", '<div class="btns"><button class="btn pri" data-r="add">+ New task</button></div><div data-r="list"></div>');
    body.querySelector("[data-r=add]").onclick = addTask;
    var list = body.querySelector("[data-r=list]");
    list.innerHTML = taskRows(d.jobs) || '<div class="sub line">No tasks yet.</div>';
    list.onclick = function (e) {
      var t = e.target;
      while (t && t !== list && !t.getAttribute("data-i")) t = t.parentNode;
      if (t && t !== list) taskSheet(d.jobs[parseInt(t.getAttribute("data-i"), 10)]);
    };
  }

  P.widget("tasks", {
    init: function (w) {
      w.body.innerHTML = '<div class="fx"><b class="f1">📆 Tasks</b><button class="btn sm" data-k="add">+</button></div>' +
        '<div class="list" data-k="list" style="position:absolute;left:.8em;right:.8em;top:3em;bottom:.5em"></div>';
      P.bind(w);
      w.k.add.onclick = addTask;
      w.k.list.onclick = function (e) {
        var t = e.target;
        while (t && t !== w.k.list && !t.getAttribute("data-i")) t = t.parentNode;
        if (t && t !== w.k.list) taskSheet((P.data.hermes.jobs || [])[parseInt(t.getAttribute("data-i"), 10)]);
      };
    },
    render: function (w) {
      var d = P.need("hermes", w.k.list);
      if (!d) return;
      if (!d.status || !d.status.installed) { P.html(w.k.list, '<div class="sub small">Hermes is not installed.</div>'); return; }
      P.html(w.k.list, taskRows(d.jobs) || '<div class="sub small">No tasks yet. Tap + to add one.</div>');
    }
  });
})();
