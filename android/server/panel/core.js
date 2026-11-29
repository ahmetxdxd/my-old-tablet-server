/*
 * My Old Tablet Server - panel core.
 *
 * Runs in the Android 4.4 WebView (Chrome 30): ES5 only, XMLHttpRequest and EventSource, -webkit-
 * prefixed flexbox, no CSS variables or grid. Pages are 12 x 6 grids of widgets placed with absolute
 * positions computed here. Widgets live in panel/widgets/<category>.js and register with Panel.widget().
 * The theme is a plain object; the stylesheet is generated from it.
 */
(function () {
  "use strict";

  var P = window.Panel = {};
  var SESSION = (document.querySelector('meta[name="panel-session"]') || {}).content || "";
  var defs = {}, loadedFiles = {}, pendingFiles = {};
  var catalog = null, toolSchema = {}, strings = {}, settings = null;
  var pages = [], pageIndex = 0, instances = [], layoutRevision = 0, widgetState = {};
  var source = null, pollTimer = null, cursor = null, streamFails = 0;
  var lastTouch = Date.now(), idleTimer = null, nightOn = false, returnTimer = null;
  // When the finger last did anything. Old WebViews send their own long-press as "contextmenu", late
  // on a slow tablet and sometimes after a swipe already changed the page; touch has its own timer.
  var fingerAt = 0;
  function fromMouse() { return Date.now() - fingerAt > 1500; }
  // A long press opens a sheet under the finger that is still down. Until it lifts, the sheet must not
  // take that touch: the WebView would select the text in a field there and open the keyboard.
  var held = false, heldTimer = null;
  function holdUntilLift() {
    held = true;
    document.documentElement.className = "held";
    clearTimeout(heldTimer);
    heldTimer = setTimeout(releaseHold, 5000);
  }
  function releaseHold() {
    clearTimeout(heldTimer);
    heldTimer = setTimeout(function () { held = false; document.documentElement.className = ""; }, 350);
  }
  var gridInfo = null;

  P.data = {};
  P.root = false;
  P.actions = [];
  P.utcOffset = null;

  // ------------------------------------------------------------------------------------------
  // Small helpers
  // ------------------------------------------------------------------------------------------
  function el(id) { return document.getElementById(id); }
  P.el = el;
  P.esc = function (v) {
    return String(v === undefined || v === null ? "" : v).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  };
  P.S = function (key, a) {
    var text = strings[key];
    if (text === undefined) return key;
    return a === undefined ? text : text.replace("{0}", a);
  };
  P.pad = function (x) { return (x < 10 ? "0" : "") + x; };
  P.fmtBytes = function (n) {
    if (n === null || n === undefined) return "-";
    var u = ["B", "KB", "MB", "GB", "TB"], i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (n >= 100 || i === 0 ? Math.round(n) : n.toFixed(1)) + " " + u[i];
  };
  P.fmtRate = function (n) { return P.fmtBytes(n) + "/s"; };
  P.fmtUp = function (s) {
    if (!s) return "-";
    var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    return (d ? d + " d " : "") + (d || h ? h + " h " : "") + (d ? "" : m + " min");
  };
  P.ago = function (epoch) {
    if (!epoch) return "never";
    var s = Math.max(0, Math.round(Date.now() / 1000 - epoch));
    if (s < 60) return "just now";
    if (s < 3600) return Math.round(s / 60) + " min ago";
    if (s < 86400) return Math.round(s / 3600) + " h ago";
    return Math.round(s / 86400) + " d ago";
  };
  P.clockText = function (d, seconds) {
    var h = d.getHours();
    if (settings && settings.clock24 === false) h = h % 12 || 12;
    return P.pad(h) + ":" + P.pad(d.getMinutes()) + (seconds ? ":" + P.pad(d.getSeconds()) : "");
  };
  P.now = function () {
    // Old tablets carry old zone rules; the PC hands over the right offset during install
    var n = new Date();
    if (P.utcOffset === null || P.utcOffset === undefined) return n;
    return new Date(n.getTime() + (P.utcOffset + n.getTimezoneOffset()) * 60000);
  };
  P.longDate = function (d) {
    try { return d.toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" }); }
    catch (e) { return d.toDateString(); }
  };
  P.txt = function (node, value) {
    value = value === undefined || value === null ? "" : String(value);
    if (node && node.textContent !== value) node.textContent = value;
  };
  P.html = function (node, value) {
    if (node && node.getAttribute("data-h") !== value) { node.innerHTML = value; node.setAttribute("data-h", value); }
  };
  P.show = function (node, on) { if (node) node.style.display = on ? "" : "none"; };
  P.head = function (w, title) {
    var s = w.spec || {};
    return '<div class="head"><span class="ic">' + P.esc(s.icon || "") + "</span>" + P.esc(title || s.title || w.type) + "</div>";
  };
  // A topic's data, or null after showing why it is missing (error text or "loading") in node
  P.need = function (topic, node) {
    var d = P.data[topic];
    if (d === undefined) { if (node) P.html(node, '<div class="center sub">' + P.S("loading") + "</div>"); return null; }
    if (d && d.error && !d.data && !d.current && !d.items && !d.tools) { if (node) P.html(node, '<div class="center sub">' + P.esc(d.error) + "</div>"); return null; }
    return d;
  };
  // The PC agent's status: pclink wraps it as {paired, online, data, error}
  P.pc = function () {
    var d = P.data.pc;
    return d && d.online && !d.error && d.data ? d.data : null;
  };
  P.pcError = function () {
    var d = P.data.pc;
    if (!d) return P.S("loading");
    return d.error || P.S("pc_offline");
  };
  P.pct = function (used, total) { return total ? Math.round(used / total * 100) : 0; };
  P.bar = function (fraction, color) {
    return '<div class="track"><i style="width:' + Math.round(Math.max(0, Math.min(1, fraction || 0)) * 100) + "%" + (color ? ";background:" + color : "") + '"></i></div>';
  };
  P.get = function (url, cb) { P.api("GET", url, null, function (s, d) { cb(s === 200 ? d : null, s); }); };
  P.bind = function (w) {
    w.k = {};
    var nodes = w.body.querySelectorAll("[data-k]");
    for (var i = 0; i < nodes.length; i++) w.k[nodes[i].getAttribute("data-k")] = nodes[i];
    return w.k;
  };

  // ------------------------------------------------------------------------------------------
  // HTTP
  // ------------------------------------------------------------------------------------------
  P.api = function (method, url, body, cb) {
    var x = new XMLHttpRequest();
    x.open(method, url, true);
    x.setRequestHeader("X-Panel-Session", SESSION);
    if (body !== null && body !== undefined) x.setRequestHeader("Content-Type", "application/json");
    x.timeout = 300000;
    x.onreadystatechange = function () {
      if (x.readyState !== 4) return;
      var data = null;
      try { data = JSON.parse(x.responseText); } catch (e) { data = null; }
      if (x.status === 401 && /session/.test(x.responseText)) { location.reload(); return; }
      if (cb) cb(x.status, data);
    };
    x.send(body !== null && body !== undefined ? JSON.stringify(body) : null);
  };
  P.post = function (url, body, cb, quiet) {
    P.api("POST", url, body, function (s, d) {
      var ok = s === 200 && d && d.success !== false;
      if (!quiet && d && d.message) P.toast(d.message, !ok);
      else if (!quiet && !ok) P.toast((d && (d.message || d.error)) || P.S("failed"), true);
      if (cb) cb(ok, d || {});
    });
  };
  P.act = function (body, cb, busy) {
    if (busy) P.toast(busy);
    P.post("/api/tablet/action", body, function (ok, d) {
      if (cb) cb(ok, d);
      P.refresh("state");
    });
  };
  P.pcAct = function (action, extra, cb) {
    var body = { action: action };
    for (var k in extra || {}) body[k] = extra[k];
    P.post("/api/pc/action", body, function (ok, d) { if (cb) cb(ok, d); P.refresh("pc"); });
  };
  P.toolAct = function (tool, action, args, cb) {
    P.post("/api/tool/" + tool, { action: action, args: args || {} }, function (ok, d) {
      if (d && d.data && d.data.report) P.report(d.message, d.data.report);
      P.refresh("tools");
      if (cb) cb(ok, d);
    });
  };
  P.can = function (action) { return P.actions.indexOf(action) >= 0; };

  // ------------------------------------------------------------------------------------------
  // Toasts, confirmations, sheets
  // ------------------------------------------------------------------------------------------
  var toastTimer = null;
  P.toast = function (msg, bad) {
    var t = el("toast");
    if (!msg) return;
    t.textContent = msg;
    t.className = bad ? "bad" : "";
    t.style.display = "block";
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.style.display = "none"; }, 2600 + Math.min(msg.length, 400) * 25);
  };
  P.confirm = function (msg, fn, okLabel) {
    var box = el("modal");
    el("modal-msg").textContent = msg;
    el("modal-ok").textContent = okLabel || P.S("confirm");
    el("modal-ok").onclick = function () { box.style.display = "none"; fn(); };
    el("modal-cancel").onclick = function () { box.style.display = "none"; };
    box.style.display = "-webkit-box";
    box.style.display = "-webkit-flex";
    box.style.display = "flex";
  };
  var sheetOnClose = null;      // undo for a sheet that previews something (the theme sheet)
  function runSheetClose() {
    var f = sheetOnClose;
    sheetOnClose = null;
    if (f) f();
  }
  P.onSheetClose = function (f) { sheetOnClose = f; };
  P.sheet = function (title, html) {
    runSheetClose();
    dropSheetWidgets();
    el("sheet-title").textContent = title;
    var body = el("sheet-body");
    body.innerHTML = html || "";
    body.scrollTop = 0;
    el("sheet").style.display = "block";
    return body;
  };
  P.appDrawer = function () {
    P.require(["apps"], function () { P.drawApps(P.sheet(P.S("all_apps"), "")); });
  };
  P.closeSheet = function () { runSheetClose(); dropSheetWidgets(); el("sheet").style.display = "none"; el("sheet-body").innerHTML = ""; };
  P.report = function (title, text) {
    var body = P.sheet(title || P.S("report"), '<pre class="log"></pre>');
    body.firstChild.textContent = text || "(no output)";
  };

  // A form generated from tool-style field specs: {key,label,type,values,min,max,default,locked,root}
  P.form = function (fields, values, opts) {
    opts = opts || {};
    var wrap = document.createElement("div"), inputs = {};
    wrap.className = "form";
    fields.forEach(function (f) {
      // a <label> passes taps on to its first control: rows of several chips must not be one
      var row = document.createElement(f.type === "multi" ? "div" : "label"), value = values && values[f.key] !== undefined ? values[f.key] : f["default"];
      var disabled = f.locked || ((f.root || opts.root) && !P.root);
      row.className = "frow" + (f.type === "bool" ? " fbool" : "");
      var input;
      if (f.type === "bool") {
        input = document.createElement("input");
        input.type = "checkbox";
        input.checked = !!value;
      } else if (f.type === "select") {
        input = document.createElement("select");
        f.values.forEach(function (v) {
          var o = document.createElement("option");
          o.value = v; o.textContent = v;
          if (v === value) o.selected = true;
          input.appendChild(o);
        });
      } else if (f.type === "textarea") {
        input = document.createElement("textarea");
        input.value = value || "";
        input.rows = 4;
      } else if (f.type === "multi") {
        input = document.createElement("div");
        input.className = "multi";
        f.values.forEach(function (v) {
          var b = document.createElement("button");
          b.type = "button";
          b.className = "chip" + ((value || []).indexOf(v) >= 0 ? " on" : "") + (f.labels ? " wide" : "");
          b.textContent = (f.labels && f.labels[v]) || v;
          b.setAttribute("data-v", v);
          b.onclick = function () { b.className = b.className.indexOf(" on") >= 0 ? b.className.replace(" on", "") : b.className + " on"; };
          input.appendChild(b);
        });
      } else {
        input = document.createElement("input");
        input.type = f.type === "secret" ? "password" : f.type === "int" ? "number" : "text";
        if (f.type === "int") { input.min = f.min; input.max = f.max; }
        input.value = f.type === "secret" ? "" : (value === undefined || value === null ? "" : value);
        if (f.type === "secret") input.placeholder = values && values[f.key + "_set"] ? P.S("secret_saved") : P.S("secret_empty");
        if (f.type === "time") input.placeholder = "07:30";
        input.setAttribute("autocapitalize", "off");
        input.setAttribute("autocorrect", "off");
      }
      if (disabled && input.tagName !== "DIV") input.disabled = true;
      var span = document.createElement("span");
      span.textContent = (f.label || f.key) + (f.locked ? " (" + P.S("locked") + ")" : "") + ((f.root || opts.root) && !P.root ? " (" + P.S("needs_root_short") + ")" : "");
      if (f.type === "bool") { row.appendChild(input); row.appendChild(span); } else { row.appendChild(span); row.appendChild(input); }
      inputs[f.key] = { input: input, field: f, disabled: disabled };
      wrap.appendChild(row);
    });
    return {
      el: wrap,
      read: function () {
        var out = {};
        for (var key in inputs) {
          var it = inputs[key], f = it.field, i = it.input;
          if (it.disabled) continue;
          if (f.type === "bool") out[key] = i.checked;
          else if (f.type === "int") out[key] = i.value === "" ? f["default"] : parseInt(i.value, 10);
          else if (f.type === "multi") {
            var on = i.querySelectorAll(".chip.on"), list = [];
            for (var n = 0; n < on.length; n++) list.push(on[n].getAttribute("data-v"));
            out[key] = list;
          } else out[key] = i.value;
          if (f.type === "secret" && !out[key]) delete out[key];
        }
        return out;
      }
    };
  };

  // A quick form in the sheet; cb(values) on submit
  P.ask = function (title, fields, values, okLabel, cb) {
    var body = P.sheet(title), form = P.form(fields, values);
    body.appendChild(form.el);
    var btns = document.createElement("div"), ok = document.createElement("button");
    btns.className = "btns";
    ok.className = "btn pri";
    ok.textContent = okLabel || P.S("save");
    ok.onclick = function () { cb(form.read()); };
    btns.appendChild(ok);
    body.appendChild(btns);
    return body;
  };

  // ------------------------------------------------------------------------------------------
  // Tool settings sheet: generated from panel/tools.json through /api/tool/<id>
  // ------------------------------------------------------------------------------------------
  // A tool whose widget IS the tool (the store's app list) shows that widget inside its sheet
  var sheetWidgets = [];
  function embedWidget(body, type) {
    var box = document.createElement("div");
    box.style.position = "relative";
    box.style.height = Math.round(window.innerHeight * 0.68) + "px";
    box.style.margin = ".6em 0";
    body.appendChild(box);
    sheetWidgets = [P.mount(box, { id: "sheet-" + type, type: type, w: 12, h: 6 },
      { left: 0, top: 0, width: box.clientWidth, height: box.clientHeight })];
    var spec = P.spec(type);
    ((spec && spec.needs) || []).forEach(function (t) { P.refresh(t); });
  }
  function dropSheetWidgets() {
    sheetWidgets.forEach(function (w) { if (w.timer) clearInterval(w.timer); });
    sheetWidgets = [];
  }

  P.toolSheet = function (toolId) {
    var tool = toolSchema[toolId];
    if (!tool) return;
    dropSheetWidgets();
    var body = P.sheet(tool.icon + "  " + tool.title, '<div class="sub">' + P.esc(tool.summary) + "</div><div class='line'>" + P.S("loading") + "</div>");
    P.api("GET", "/api/tool/" + toolId, null, function (s, d) {
      if (el("sheet").style.display === "none") return;
      body.innerHTML = "";
      if (s !== 200 || !d) { body.innerHTML = '<div class="line bad">' + P.esc((d && (d.message || d.error)) || P.S("failed")) + "</div>"; return; }
      var st = d.status || {}, head = document.createElement("div");
      head.className = "toolhead";
      head.innerHTML = '<span class="pill ' + P.esc(st.state || "off") + '">' + P.esc(P.S("state_" + (st.state || "off"))) + "</span> " +
        '<span class="sub">' + P.esc(st.summary || "") + "</span>" +
        (st.error ? '<div class="line bad">' + P.esc(st.error) + "</div>" : "") +
        (st.metrics || []).map(function (m) { return '<div class="kv"><span>' + P.esc(m[0]) + "</span><b>" + P.esc(m[1]) + "</b></div>"; }).join("");
      body.appendChild(head);
      if (d.offline) {
        var off = document.createElement("div");
        off.className = "line";
        off.textContent = P.S("pc_tool_offline");
        body.appendChild(off);
      }
      if (tool.root && !P.root) {
        var rn = document.createElement("div");
        rn.className = "line warn";
        rn.textContent = P.S("needs_root");
        body.appendChild(rn);
      }
      if (tool.embed && defs[tool.widget]) embedWidget(body, tool.widget);
      var actions = document.createElement("div");
      actions.className = "btns";
      (tool.actions || []).forEach(function (a) {
        var b = document.createElement("button");
        b.className = "btn" + (a.confirm ? " dng" : "");
        b.textContent = a.label;
        if ((a.root || tool.root) && !P.root) b.disabled = true;
        b.onclick = function () {
          if (a.args) {
            P.ask(a.label, a.args, {}, a.label, function (args) { P.toolAct(toolId, a.id, args, function (ok) { if (ok) P.toolSheet(toolId); }); });
            return;
          }
          var run = function () { P.toolAct(toolId, a.id, {}, function () { setTimeout(function () { if (el("sheet").style.display !== "none" && !el("sheet-body").querySelector("pre")) P.toolSheet(toolId); }, 600); }); };
          if (a.confirm) P.confirm(a.confirm, run); else run();
        };
        actions.appendChild(b);
      });
      if (tool.actions && tool.actions.length) body.appendChild(actions);
      if (tool.fields && tool.fields.length && !d.offline) {
        var title = document.createElement("h3");
        title.textContent = P.S("settings");
        body.appendChild(title);
        var form = P.form(tool.fields, d.values || {}, { root: tool.root });
        body.appendChild(form.el);
        var save = document.createElement("div"), sb = document.createElement("button");
        save.className = "btns";
        sb.className = "btn pri";
        sb.textContent = P.S("save");
        sb.onclick = function () {
          P.post("/api/tool/" + toolId, { values: form.read() }, function (ok) { if (ok) { P.refresh("tools"); P.toolSheet(toolId); } });
        };
        save.appendChild(sb);
        body.appendChild(save);
      }
      var cli = document.createElement("small");
      cli.className = "hint";
      cli.textContent = P.S("cli_hint", tool.cli);
      body.appendChild(cli);
    });
  };
  P.tools = function () { return toolSchema; };

  // ------------------------------------------------------------------------------------------
  // Theme: plain objects, CSS generated from them
  // ------------------------------------------------------------------------------------------
  // accent: the colour a theme suggests (picked with it in the theme sheet); font: its own typeface
  var THEMES = {
    dark: { bg: "#0b0d12", card: "#15171d", card2: "#1c1f27", line: "#262a34", text: "#eef1f6", sub: "#8b93a3", dim: "#5b6270", btn: "#232733", btnText: "#e6e9ef", field: "#0f1116", shade: "rgba(0,0,0,.72)", accent: "#2dd4bf" },
    amoled: { bg: "#000000", card: "#0a0a0c", card2: "#111216", line: "#1d1f25", text: "#f2f4f8", sub: "#8b93a3", dim: "#4c525e", btn: "#17191f", btnText: "#e6e9ef", field: "#050506", shade: "rgba(0,0,0,.8)", accent: "#2dd4bf" },
    light: { bg: "#e9edf3", card: "#ffffff", card2: "#f3f5f9", line: "#d8dee8", text: "#151922", sub: "#5c6573", dim: "#9aa3b2", btn: "#e4e8ef", btnText: "#151922", field: "#f6f8fb", shade: "rgba(20,25,35,.45)", accent: "#0f766e" },
    midnight: { bg: "#070b1a", card: "#0f1630", card2: "#141c3a", line: "#1f2a4d", text: "#e6ecff", sub: "#8d9bc4", dim: "#56628a", btn: "#1a2448", btnText: "#e6ecff", field: "#0a1024", shade: "rgba(2,4,12,.75)", accent: "#60a5fa" },
    nord: { bg: "#2e3440", card: "#3b4252", card2: "#434c5e", line: "#4c566a", text: "#eceff4", sub: "#b3bccb", dim: "#7b8598", btn: "#4c566a", btnText: "#eceff4", field: "#2e3440", shade: "rgba(20,24,32,.7)", accent: "#88c0d0" },
    forest: { bg: "#0d1410", card: "#142019", card2: "#1a2920", line: "#24382b", text: "#e7f2ea", sub: "#8fae98", dim: "#5a7563", btn: "#1f3326", btnText: "#e7f2ea", field: "#0a110d", shade: "rgba(0,0,0,.72)", accent: "#4ade80" },
    sunset: { bg: "#1a0f14", card: "#26161d", card2: "#2f1b24", line: "#43252f", text: "#fbe9e7", sub: "#c79a9a", dim: "#85606a", btn: "#3a2029", btnText: "#fbe9e7", field: "#140b0f", shade: "rgba(0,0,0,.72)", accent: "#fb923c" },
    paper: { bg: "#f4efe6", card: "#fffcf5", card2: "#faf5ea", line: "#e3d9c6", text: "#2b2620", sub: "#6f6455", dim: "#a89c88", btn: "#ece4d4", btnText: "#2b2620", field: "#fffdf8", shade: "rgba(40,30,20,.4)", accent: "#b45309" },
    contrast: { bg: "#000000", card: "#000000", card2: "#0a0a0a", line: "#ffffff", text: "#ffffff", sub: "#e5e5e5", dim: "#bdbdbd", btn: "#1a1a1a", btnText: "#ffffff", field: "#000000", shade: "rgba(0,0,0,.88)", accent: "#ffd400" },
    terminal: { bg: "#000000", card: "#030803", card2: "#071107", line: "#14361a", text: "#7cfc7c", sub: "#3fa34d", dim: "#2a6b33", btn: "#0c1f0f", btnText: "#7cfc7c", field: "#000000", shade: "rgba(0,0,0,.85)", accent: "#33ff66",
      font: '"Droid Sans Mono","DejaVu Sans Mono",monospace' }
  };
  P.THEMES = THEMES;
  P.ACCENTS = ["#2dd4bf", "#60a5fa", "#818cf8", "#c084fc", "#f472b6", "#f87171", "#fb923c", "#fbbf24", "#a3e635", "#4ade80", "#94a3b8", "#0f766e", "#b45309", "#1d4ed8"];
  var TEXT_SCALE = { small: 0.9, normal: 1, large: 1.12, xlarge: 1.25 };
  var CORNER_CSS = {
    soft: ".wg,#sheet .box,#modal .box,#overview .box,pre.log{border-radius:8px}.btn,.chip,.tile,.toolcard,.ov,.st-card,input,select,textarea{border-radius:.35em}",
    square: ".wg,#sheet .box,#modal .box,#overview .box,pre.log,.btn,.chip,.tile,.toolcard,.ov,.st-card,input,select,textarea,.pill,#toast{border-radius:2px}"
  };
  // Dark text on light accents, white on dark ones
  P.onAccent = function (hex) {
    var n = parseInt(String(hex || "#2dd4bf").slice(1), 16), r = (n >> 16) & 255, g = (n >> 8) & 255, b = n & 255;
    return (0.299 * r + 0.587 * g + 0.114 * b) > 150 ? "#05110f" : "#ffffff";
  };
  P.COLORS = { cpu: "#2dd4bf", gpu: "#84cc16", ram: "#a78bfa", disk: "#94a3b8", net: "#f59e0b", up: "#60a5fa", cputemp: "#fb923c",
    gputemp: "#fb923c", battery: "#22c55e", media: "#e879f9", hermes: "#60a5fa", mail: "#f472b6", ok: "#22c55e", warn: "#f59e0b",
    error: "#ef4444", off: "#6b7280", time: "#38bdf8", weather: "#fbbf24", server: "#34d399", tablet: "#22d3ee", everyday: "#facc15",
    web: "#fb7185", tools: "#94a3b8", assistant: "#818cf8", pc: "#2dd4bf" };
  P.theme = THEMES.dark;

  function buildCss(t, accent, base, corners) {
    var on = P.onAccent(accent);
    return [
      t.font ? "html,body,button,input,select,textarea{font-family:" + t.font + "}" : "",
      CORNER_CSS[corners] || "",
      "html,body{background:" + t.bg + ";color:" + t.text + ";font-size:" + base + "px}",
      ".wg{background:" + t.card + ";border:1px solid " + t.line + "}",
      ".wg.flat{background:transparent;border-color:transparent}",
      ".sub,.wg .lbl,.kv span{color:" + t.sub + "}",
      ".dim{color:" + t.dim + "}",
      ".btn,.chip,.tile,.toolcard,.ov,.msg.ai,.st-card{background:" + t.btn + ";color:" + t.btnText + "}",
      ".st-card .btn{background:transparent;color:" + accent + ";border:1px solid " + accent + "}.st-card .btn.pri{background:" + accent + ";color:" + on + "}",
      ".head{color:" + t.sub + "}",
      ".cal td.today{background:" + accent + ";color:" + on + "}",
      "#sheet-close{color:" + t.text + "}",
      ".btn.pri,.chip.on,.btn.on{background:" + accent + ";color:" + on + "}",
      ".chip.wide.on{background:" + t.btn + ";color:" + t.text + ";box-shadow:inset .25em 0 0 " + accent + "}",
      ".chip.wide{color:" + t.sub + "}",
      "input,select,textarea{background:" + t.field + ";color:" + t.text + ";border:1px solid " + t.line + "}",
      "#sheet .box,#modal .box,#overview .box{background:" + t.card2 + ";border:1px solid " + t.line + "}",
      "#sheet,#modal,#overview{background:" + t.shade + "}",
      "#dots{background:" + t.bg + "}.dots i{background:" + t.dim + "}.dots i.on{background:" + t.text + "}",
      ".row-line{border-bottom:1px solid " + t.line + "}",
      ".track{background:" + t.line + "}.track i{background:" + accent + "}",
      "pre.log{background:" + t.field + ";color:" + t.sub + "}",
      "a,.accent{color:" + accent + "}",
      "#toast{background:" + t.card2 + ";color:" + t.text + ";border:1px solid " + t.line + "}"
    ].join("\n");
  }

  // look: settings to show instead of the saved ones (the theme sheet's live preview)
  function applyTheme(look) {
    var s = look || settings, t = THEMES[s.theme] || THEMES.dark;
    P.theme = t;
    var base = gridInfo ? Math.max(11, Math.min(24, Math.round(gridInfo.ch / 6.2))) : 16;
    if (gridInfo && gridInfo.portrait) base = Math.max(11, Math.min(20, Math.round(gridInfo.cw / 4.2)));
    base = Math.round(base * (TEXT_SCALE[s.text_size] || 1));
    el("theme").textContent = buildCss(t, s.accent || t.accent, base, s.corners);
    document.body.className = "theme-" + s.theme + (P.lite ? " lite" : "");
    // The tablet app reads the title: with the [vk] mark it sends the volume keys here (P.key) instead
    // of changing the volume. The title is never shown in the full-screen app.
    document.title = "Tablet panel" + (settings.volume_keys === false ? "" : " [vk]");
  }

  // ------------------------------------------------------------------------------------------
  // Canvas: rings and history lines (devicePixelRatio aware, at most a few redraws a second)
  // ------------------------------------------------------------------------------------------
  P.canvas = function (c) {
    var r = window.devicePixelRatio || 1, w = c.clientWidth, h = c.clientHeight;
    if (!w || !h) return null;
    if (c.width !== Math.round(w * r) || c.height !== Math.round(h * r)) { c.width = Math.round(w * r); c.height = Math.round(h * r); }
    var g = c.getContext("2d");
    g.setTransform(r, 0, 0, r, 0, 0);
    g.clearRect(0, 0, w, h);
    return { g: g, w: w, h: h };
  };
  P.ring = function (c, fraction, color, thickness) {
    var cv = P.canvas(c);
    if (!cv) return;
    var g = cv.g, size = Math.min(cv.w, cv.h), lw = thickness || Math.max(4, size * 0.09), r = size / 2 - lw / 2 - 1;
    var x = cv.w / 2, y = cv.h / 2, start = Math.PI * 0.75, span = Math.PI * 1.5;
    g.lineCap = "round";
    g.lineWidth = lw;
    g.strokeStyle = P.theme.line;
    g.beginPath(); g.arc(x, y, r, start, start + span); g.stroke();
    fraction = Math.max(0, Math.min(1, fraction || 0));
    if (fraction > 0) {
      g.strokeStyle = color;
      g.beginPath(); g.arc(x, y, r, start, start + span * fraction); g.stroke();
    }
  };
  P.spark = function (c, values, color, max, second, secondColor) {
    var cv = P.canvas(c);
    if (!cv || !values || values.length < 2) return;
    var g = cv.g, w = cv.w, h = cv.h, top = max;
    if (!top) {
      top = 1;
      for (var i = 0; i < values.length; i++) top = Math.max(top, values[i] || 0);
      if (second) for (var j = 0; j < second.length; j++) top = Math.max(top, second[j] || 0);
      top *= 1.15;
    }
    function line(list, col, fill) {
      var n = list.length, step = w / (n - 1);
      g.beginPath();
      for (var k = 0; k < n; k++) {
        var x = k * step, y = h - 2 - (h - 4) * Math.min(1, (list[k] || 0) / top);
        if (k) g.lineTo(x, y); else g.moveTo(x, y);
      }
      g.strokeStyle = col; g.lineWidth = 2; g.lineJoin = "round"; g.stroke();
      if (fill) {
        g.lineTo(w, h); g.lineTo(0, h); g.closePath();
        var grad = g.createLinearGradient(0, 0, 0, h);
        grad.addColorStop(0, hexAlpha(col, 0.28)); grad.addColorStop(1, hexAlpha(col, 0));
        g.fillStyle = grad; g.fill();
      }
    }
    line(values, color, true);
    if (second && second.length > 1) line(second, secondColor || "#60a5fa", false);
  };
  function hexAlpha(hex, a) {
    var n = parseInt(hex.slice(1), 16);
    return "rgba(" + (n >> 16 & 255) + "," + (n >> 8 & 255) + "," + (n & 255) + "," + a + ")";
  }
  P.hexAlpha = hexAlpha;

  // ------------------------------------------------------------------------------------------
  // Widget registry and lazy loading (one file per category)
  // ------------------------------------------------------------------------------------------
  P.widget = function (type, def) { defs[type] = def; };
  P.spec = function (type) {
    for (var i = 0; i < catalog.widgets.length; i++) if (catalog.widgets[i].id === type) return catalog.widgets[i];
    return null;
  };
  function fileFor(type) { var s = P.spec(type); return s ? s.category : null; }
  P.require = function (types, cb) {
    var files = [], waiting = 0;
    types.forEach(function (t) { var f = fileFor(t); if (f && !loadedFiles[f] && files.indexOf(f) < 0) files.push(f); });
    if (!files.length) { cb(); return; }
    files.forEach(function (f) {
      waiting++;
      (pendingFiles[f] = pendingFiles[f] || []).push(function () { waiting--; if (!waiting) cb(); });
      if (pendingFiles[f].length > 1) return;
      var s = document.createElement("script");
      s.src = "/panel/widgets/" + f + ".js";
      s.onload = s.onerror = function () {
        loadedFiles[f] = true;
        var list = pendingFiles[f]; pendingFiles[f] = null;
        list.forEach(function (fn) { fn(); });
      };
      document.body.appendChild(s);
    });
  };

  // ------------------------------------------------------------------------------------------
  // Grid geometry
  // ------------------------------------------------------------------------------------------
  function geometry() {
    var W = document.documentElement.clientWidth || window.innerWidth, H = window.innerHeight, portrait = H > W * 1.1;
    var gap = Math.max(6, Math.round(Math.min(W, H) * 0.014)), dots = 22;
    var cols = portrait ? 6 : 12, rows = portrait ? 12 : 6;
    var cw = (W - gap * (cols + 1)) / cols, ch = (H - dots - gap * (rows + 1)) / rows;
    return { W: W, H: H, gap: gap, dots: dots, cols: cols, rows: rows, cw: cw, ch: ch, portrait: portrait };
  }

  // Portrait: the 12-wide page is packed into 6 columns, in reading order. Rows grow as needed.
  function portraitPlace(widgets) {
    var sorted = widgets.slice().sort(function (a, b) { return a.y - b.y || a.x - b.x; }), used = [], out = [];
    function free(x, y, w, h) {
      for (var i = 0; i < used.length; i++) {
        var u = used[i];
        if (x < u.x + u.w && u.x < x + w && y < u.y + u.h && u.y < y + h) return false;
      }
      return true;
    }
    sorted.forEach(function (wd) {
      var spec = P.spec(wd.type) || { minW: 1 }, w = Math.min(6, Math.max(spec.minW, wd.w > 6 ? 6 : wd.w)), h = wd.h, y = 0, x;
      for (; ; y++) {
        for (x = 0; x + w <= 6; x++) if (free(x, y, w, h)) break;
        if (x + w <= 6) break;
      }
      var box = { x: x, y: y, w: w, h: h };
      used.push(box);
      out.push({ wd: wd, box: box });
    });
    return out;
  }

  // ------------------------------------------------------------------------------------------
  // Pages
  // ------------------------------------------------------------------------------------------
  function visiblePages() { return pages.filter(function (p) { return !p.hidden; }); }

  function destroyPage() {
    instances.forEach(function (w) {
      if (w.timer) clearInterval(w.timer);
      if (w.def && w.def.destroy) { try { w.def.destroy(w); } catch (e) { /* ignore */ } }
    });
    instances = [];
    el("page").innerHTML = "";
  }

  P.mount = function (container, wd, box, parent) {
    var spec = P.spec(wd.type), def = defs[wd.type];
    var node = document.createElement("div");
    node.className = "wg wg-" + wd.type;
    if (box) {
      node.style.left = box.left + "px"; node.style.top = box.top + "px";
      node.style.width = box.width + "px"; node.style.height = box.height + "px";
    }
    var w = { id: wd.id, type: wd.type, opts: wd.options || {}, el: node, spec: spec, def: def, gw: wd.w, gh: wd.h,
      px: box ? box.width : container.clientWidth, py: box ? box.height : container.clientHeight, parent: parent || null };
    w.state = widgetState[wd.id];
    w.save = function (value) {
      w.state = value; widgetState[wd.id] = value;
      P.api("POST", "/api/widget/state", { id: wd.id, value: value }, function () {});
    };
    node.innerHTML = '<div class="body"></div>';
    w.body = node.firstChild;
    container.appendChild(node);
    if (!def) {
      w.body.innerHTML = '<div class="center sub">' + P.esc((spec && spec.title) || wd.type) + "<br>" + P.S("widget_missing") + "</div>";
      return w;
    }
    try {
      if (def.init) def.init(w);
      // def.tick: seconds between calls of def.update (or def.render) while the page is visible
      if (def.tick) {
        var tickFn = def.update || def.render;
        w.timer = setInterval(function () { if (!document.hidden && !document.webkitHidden) safeCall(tickFn, w); }, def.tick * (P.lite && def.tick > 1 ? 2000 : 1000));
      }
    } catch (e) { w.body.innerHTML = '<div class="center bad">' + P.esc(e.message) + "</div>"; }
    attachPress(w);
    render(w);
    return w;
  };

  function safeCall(fn, w) { try { fn(w); } catch (e) { if (window.console) console.log("[panel] " + w.type + ": " + e.message); } }
  function render(w) { if (w.def && w.def.render) safeCall(w.def.render, w); }
  P.widgetRender = render;

  function attachPress(w) {
    var timer = null, sx = 0, sy = 0;
    function longPress() {
      timer = null;
      if (!w.el.parentNode) return;            // the page changed under the finger
      holdUntilLift();
      if (w.def.longpress) { w.def.longpress(w); return; }
      var tool = w.spec && (w.type === "toolstatus" ? w.opts.tool : w.spec.tool);
      if (tool && toolSchema[tool]) P.toolSheet(tool);
    }
    w.el.addEventListener("touchstart", function (e) {
      if (e.touches.length !== 1) return;
      sx = e.touches[0].clientX; sy = e.touches[0].clientY;
      clearTimeout(timer);
      timer = setTimeout(longPress, 650);
    }, false);
    w.el.addEventListener("touchmove", function (e) {
      if (timer && (Math.abs(e.touches[0].clientX - sx) > 10 || Math.abs(e.touches[0].clientY - sy) > 10)) { clearTimeout(timer); timer = null; }
    }, false);
    function cancel() { clearTimeout(timer); timer = null; }
    w.el.addEventListener("touchend", cancel, false);
    w.el.addEventListener("touchcancel", cancel, false);
    w.el.addEventListener("contextmenu", function (e) { e.preventDefault(); if (fromMouse()) longPress(); }, false);
  }

  function renderPage() {
    destroyPage();
    var list = visiblePages();
    if (!list.length) return;
    pageIndex = Math.max(0, Math.min(pageIndex, list.length - 1));
    var page = list[pageIndex], g = gridInfo = geometry();
    applyTheme();
    var container = el("page");
    container.style.height = (g.H - g.dots) + "px";
    var placed = g.portrait ? portraitPlace(page.widgets) : page.widgets.map(function (wd) { return { wd: wd, box: wd }; });
    var bottom = 0;
    var types = page.widgets.map(function (wd) { return wd.type; });
    page.widgets.forEach(function (wd) { if (wd.type === "stack") types = types.concat(wd.options.types || []); });
    P.require(types, function () {
      if (visiblePages()[pageIndex] !== page) return;
      placed.forEach(function (p) {
        var b = p.box, box = { left: g.gap + b.x * (g.cw + g.gap), top: g.gap + b.y * (g.ch + g.gap),
          width: b.w * g.cw + (b.w - 1) * g.gap, height: b.h * g.ch + (b.h - 1) * g.gap };
        bottom = Math.max(bottom, box.top + box.height);
        instances.push(P.mount(container, p.wd, box));
      });
      el("page").style.minHeight = (bottom + g.gap) + "px";
      subscribe();
    });
    renderDots();
    if (layoutPreview) { el("badge").style.display = "block"; } else { el("badge").style.display = "none"; }
  }
  var layoutPreview = false;

  function renderDots() {
    var list = visiblePages(), html = "";
    for (var i = 0; i < list.length; i++) html += '<i class="' + (i === pageIndex ? "on" : "") + '" data-i="' + i + '"></i>';
    el("dots").innerHTML = html;
  }

  P.go = function (index, animate) {
    var list = visiblePages();
    if (!list.length) return;
    var next = (index + list.length) % list.length;
    if (next === pageIndex && instances.length) return;
    var dir = next > pageIndex ? 1 : -1, page = el("page");
    pageIndex = next;
    if (animate && !P.lite) {
      page.style.webkitTransition = page.style.transition = "none";
      page.style.webkitTransform = page.style.transform = "translateX(" + (dir * 40) + "px)";
      page.style.opacity = "0.2";
      renderPage();
      setTimeout(function () {
        page.style.webkitTransition = page.style.transition = "-webkit-transform .22s ease-out, opacity .22s";
        page.style.webkitTransform = page.style.transform = "translateX(0)";
        page.style.opacity = "1";
      }, 20);
    } else {
      renderPage();
    }
  };
  P.goPage = function (ref) {
    var list = visiblePages();
    for (var i = 0; i < list.length; i++) {
      if (list[i].id === ref || list[i].title.toLowerCase() === String(ref).toLowerCase()) { P.go(i, true); return true; }
    }
    return false;
  };
  P.next = function () { P.go(pageIndex + 1, true); };
  P.prev = function () { P.go(pageIndex - 1, true); };
  // Volume keys, from the app: they stop a ringing alarm (snooze), close an open sheet, else change pages
  P.key = function (which) {
    touched();
    if (el("ringing").style.display === "block") { el("ringing-snooze").onclick(); return; }
    if (el("sheet").style.display === "block") { P.closeSheet(); return; }
    if (which === "up") P.prev(); else P.next();
  };

  // ------------------------------------------------------------------------------------------
  // Swipes, dots, overview
  // ------------------------------------------------------------------------------------------
  function setupGestures() {
    var sx = 0, sy = 0, st = 0, active = false;
    function finger() { fingerAt = Date.now(); }
    document.addEventListener("touchmove", finger, false);
    document.addEventListener("touchcancel", function () { finger(); active = false; if (held) releaseHold(); }, false);
    document.addEventListener("contextmenu", function (e) { if (held) e.preventDefault(); }, false);
    document.addEventListener("touchstart", function (e) {
      finger();
      touched();
      var t = e.target;
      active = e.touches.length === 1 && !inside(t, "noswipe") && el("sheet").style.display !== "block";
      if (!active) return;
      sx = e.touches[0].clientX; sy = e.touches[0].clientY; st = Date.now();
    }, false);
    document.addEventListener("touchend", function (e) {
      finger();
      if (held && !e.touches.length) releaseHold();
      if (!active) return;
      active = false;
      var t = e.changedTouches[0], dx = t.clientX - sx, dy = t.clientY - sy;
      if (Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy) * 1.6 && Date.now() - st < 700) {
        if (dx < 0) P.next(); else P.prev();
      }
    }, false);
    var dots = el("dots"), pressTimer = null;
    dots.addEventListener("click", function (e) {
      var i = e.target.getAttribute("data-i");
      if (i !== null) P.go(parseInt(i, 10), true);
    }, false);
    dots.addEventListener("touchstart", function () {
      pressTimer = setTimeout(function () { holdUntilLift(); P.overview(); }, 600);
    }, false);
    function endPress() { clearTimeout(pressTimer); }
    dots.addEventListener("touchend", endPress, false);
    dots.addEventListener("touchcancel", endPress, false);
    dots.addEventListener("touchmove", endPress, false);
    dots.addEventListener("contextmenu", function (e) { e.preventDefault(); if (fromMouse()) P.overview(); }, false);
    document.addEventListener("keydown", function (e) {
      if (e.keyCode === 37 || e.keyCode === 33) P.prev();
      if (e.keyCode === 39 || e.keyCode === 34) P.next();
    }, false);
    document.addEventListener("click", touched, true);
  }
  function inside(node, cls) {
    while (node && node !== document.body) {
      if (node.className && typeof node.className === "string" && (" " + node.className + " ").indexOf(" " + cls + " ") >= 0) return true;
      if (node.tagName === "INPUT" || node.tagName === "TEXTAREA" || node.tagName === "SELECT") return true;
      node = node.parentNode;
    }
    return false;
  }

  P.overview = function () {
    var list = visiblePages(), html = "", hasSettings = false;
    list.forEach(function (p, i) {
      (p.widgets || []).forEach(function (w) { if (w.type === "settings") hasSettings = true; });
      html += '<button class="ov' + (i === pageIndex ? " on" : "") + '" data-i="' + i + '"><span class="ic">' + P.esc(p.icon || "▫") +
        "</span>" + P.esc(p.title) + "</button>";
    });
    // The tool list is always reachable, here when no page carries it
    if (!hasSettings) html += '<button class="ov tools" data-t="1"><span class="ic">🔧</span>' + P.S("tools_settings") + "</button>";
    html += '<button class="ov edit" data-t="2"><span class="ic">\u270e</span>' + P.S("edit_pages") + "</button>";
    html += '<button class="ov edit" data-t="3"><span class="ic">\ud83c\udfa8</span>' + P.S("theme") + "</button>";
    var box = el("overview");
    el("overview-list").innerHTML = html;
    box.style.display = "block";
  };
  function setupOverview() {
    el("overview").addEventListener("click", function (e) {
      var t = e.target;
      while (t && t !== this && !t.getAttribute("data-i") && !t.getAttribute("data-t")) t = t.parentNode;
      this.style.display = "none";
      if (!t || t === this) return;
      if (t.getAttribute("data-t") === "2") { P.pageEditor(); return; }
      if (t.getAttribute("data-t") === "3") { P.themePicker(); return; }
      if (t.getAttribute("data-t")) { P.toolsList(); return; }
      P.go(parseInt(t.getAttribute("data-i"), 10), true);
    }, false);
  }

  // The list of every tool, as a sheet (reachable even when the Settings page was removed)
  P.toolsList = function () {
    var body = P.sheet(P.S("tools_settings"), '<div class="line">' + P.S("loading") + "</div>");
    P.api("GET", "/api/tools", null, function (s, d) {
      if (s !== 200 || !d) return;
      body.innerHTML = "";
      var bar = document.createElement("div"), edit = document.createElement("button"), host = document.createElement("div");
      bar.className = "btns";
      edit.className = "btn sm";
      bar.appendChild(edit);
      body.appendChild(bar);
      body.appendChild(host);
      P.toolGridHost(host, edit).set(d.tools);
    });
  };
  // Tools in the owner's order (the ones moved to the top first), without the hidden ones
  P.arrangeTools = function (list, order, hidden, keepHidden) {
    var top = [], rest = [];
    order.forEach(function (id) { list.forEach(function (t) { if (t.id === id) top.push(t); }); });
    list.forEach(function (t) { if (order.indexOf(t.id) < 0) rest.push(t); });
    return top.concat(rest).filter(function (t) { return keepHidden || hidden.indexOf(t.id) < 0; });
  };
  // edit: {order, hidden, onChange} while the owner edits the grid: star moves a tool to the top, Hide/Show
  P.toolGrid = function (list, edit) {
    var grid = document.createElement("div"), s = settings || {};
    var order = edit ? edit.order : (s.tools_order || []), hidden = edit ? edit.hidden : (s.tools_hidden || []);
    grid.className = "toolgrid" + (edit ? " editing" : "");
    P.arrangeTools(list, order, hidden, !!edit).forEach(function (t) {
      var b = document.createElement("button"), isTop = order.indexOf(t.id) >= 0, isHidden = hidden.indexOf(t.id) >= 0;
      b.className = "toolcard" + (t.available ? "" : " na") + (isHidden ? " hid" : "");
      b.innerHTML = '<span class="ic">' + P.esc(t.icon) + '</span><b>' + P.esc(t.title) + '</b><span class="pill ' + P.esc(t.state) + '">' +
        P.esc(P.S("state_" + t.state)) + '</span><small class="sub">' + P.esc(t.summary || "") + "</small>" +
        (edit ? '<span class="tedit"><span class="te' + (isTop ? " on" : "") + '" data-e="top">\u2605</span><span class="te" data-e="hide">' +
          P.esc(P.S(isHidden ? "show" : "hide")) + "</span></span>" : (isTop ? '<span class="tstar">\u2605</span>' : ""));
      b.onclick = function (e) {
        if (!edit) { P.toolSheet(t.id); return; }
        // the star moves it to the top; Hide (or a tap anywhere else on the card) hides or shows it
        var what = e.target.getAttribute && e.target.getAttribute("data-e");
        var listRef = what === "top" ? edit.order : edit.hidden, at = listRef.indexOf(t.id);
        if (at >= 0) listRef.splice(at, 1); else listRef.push(t.id);
        edit.onChange();
      };
      grid.appendChild(b);
    });
    return grid;
  };
  // A tool grid with an Edit / Done button; the changes are saved when the edit ends
  P.toolGridHost = function (host, editBtn) {
    var tools = null, edit = null;
    function draw() {
      if (!tools) return;
      host.innerHTML = "";
      if (edit) {
        var hint = document.createElement("div");
        hint.className = "small sub";
        hint.style.margin = "0 .3em .4em";
        hint.textContent = P.S("tools_edit_hint");
        host.appendChild(hint);
      }
      host.appendChild(P.toolGrid(tools, edit));
    }
    editBtn.textContent = P.S("edit");
    editBtn.onclick = function () {
      var s = settings || {};
      if (!edit) {
        edit = { order: (s.tools_order || []).slice(), hidden: (s.tools_hidden || []).slice(), onChange: draw };
        editBtn.textContent = P.S("done");
        editBtn.className += " pri";
      } else {
        s.tools_order = edit.order;
        s.tools_hidden = edit.hidden;
        P.post("/api/layout/settings", { settings: { tools_order: edit.order, tools_hidden: edit.hidden } }, null, true);
        edit = null;
        editBtn.textContent = P.S("edit");
        editBtn.className = editBtn.className.replace(" pri", "");
      }
      draw();
    };
    return { set: function (list) { tools = list; draw(); } };
  };

  // ------------------------------------------------------------------------------------------
  // Page editor (from the page overview): order, hide, rename, icon, delete, add from a template
  // ------------------------------------------------------------------------------------------
  var PAGE_ICONS = ["\ud83c\udfe0", "\ud83d\udcbb", "\ud83c\udfb5", "\ud83d\udcfa", "\ud83d\udcf7", "\ud83d\udcf0", "\ud83d\udcc5",
    "\u23f0", "\u2600", "\ud83c\udfae", "\ud83d\udcf1", "\ud83d\udd27", "\u2b50", "\ud83d\udca1", "\ud83d\udcca", "\ud83c\udf19",
    "\u2764", "\ud83c\udf73", "\ud83d\udcda", "\ud83d\ude97", "\ud83d\udc7e", "\ud83c\udfac", "\ud83d\udcac", "\ud83c\udf0d"];
  function pageOp(page, op, value) {
    P.post("/api/layout/page", { op: op, page: page.id, value: value }, function (ok, d) {
      if (ok && d.layout) P.pageEditor(d.layout.pages);
    }, true);
  }
  P.pageEditor = function (list) {
    list = list || pages;
    var body = P.sheet(P.S("edit_pages"));
    list.forEach(function (p, i) {
      var row = document.createElement("div");
      row.className = "pgrow fx" + (p.hidden ? " hid" : "");
      row.innerHTML = '<span class="ic">' + P.esc(p.icon || "\u25ab") + '</span><span class="f1 ell">' + P.esc(p.title) +
        (p.hidden ? ' <small class="sub">' + P.esc(P.S("hidden")) + "</small>" : "") + "</span>";
      [["up", "\u25b2"], ["down", "\u25bc"], [p.hidden ? "show" : "hide", P.S(p.hidden ? "show" : "hide")], ["rename", P.S("rename")],
       ["icon", P.S("icon")], ["delete", P.S("delete")]].forEach(function (a) {
        var b = document.createElement("button");
        b.className = "btn sm" + (a[0] === "delete" ? " dng" : "") + (a[0] === "up" || a[0] === "down" ? " arr" : "");
        b.textContent = a[1];
        if ((a[0] === "up" && i === 0) || (a[0] === "down" && i === list.length - 1)) b.disabled = true;
        b.onclick = function () {
          if (a[0] === "up" || a[0] === "down") pageOp(p, "move", a[0] === "up" ? -1 : 1);
          else if (a[0] === "rename") {
            P.ask(P.S("rename"), [{ key: "title", label: P.S("page_name"), type: "text" }], { title: p.title }, P.S("save"),
              function (v) { pageOp(p, "rename", v.title); });
          } else if (a[0] === "icon") P.iconPicker(p);
          else if (a[0] === "delete") P.confirm(P.S("delete_page_q", p.title), function () { pageOp(p, "delete"); }, P.S("delete"));
          else pageOp(p, a[0]);
        };
        row.appendChild(b);
      });
      body.appendChild(row);
    });
    var btns = document.createElement("div"), add = document.createElement("button");
    btns.className = "btns";
    add.className = "btn pri";
    add.textContent = "+ " + P.S("add_page");
    add.onclick = P.addPage;
    btns.appendChild(add);
    body.appendChild(btns);
  };
  P.iconPicker = function (page) {
    var body = P.sheet(P.S("icon") + ": " + page.title), grid = document.createElement("div");
    grid.className = "iconpick";
    PAGE_ICONS.forEach(function (ic) {
      var b = document.createElement("button");
      b.className = "btn" + (ic === page.icon ? " pri" : "");
      b.textContent = ic;
      b.onclick = function () { pageOp(page, "icon", ic); };
      grid.appendChild(b);
    });
    body.appendChild(grid);
  };
  P.addPage = function () {
    var body = P.sheet(P.S("add_page"), '<div class="line">' + P.S("loading") + "</div>");
    P.api("GET", "/panel/templates.json", null, function (s, d) {
      if (s !== 200 || !d) return;
      body.innerHTML = "";
      d.templates.forEach(function (t) {
        var b = document.createElement("button");
        b.className = "pgrow tpl fx";
        b.innerHTML = '<span class="ic">' + P.esc(t.icon || "\u25ab") + '</span><span class="f1"><b>' + P.esc(t.title) + '</b><small class="sub">' +
          P.esc(t.description || "") + "</small></span>";
        b.onclick = function () {
          P.post("/api/layout/page", { template: t.id }, function (ok, r) { if (ok && r.layout) P.pageEditor(r.layout.pages); }, true);
        };
        body.appendChild(b);
      });
    });
  };

  // ------------------------------------------------------------------------------------------
  // Theme sheet: every choice shows at once on the whole panel; Save keeps it, closing undoes it
  // ------------------------------------------------------------------------------------------
  P.themePicker = function () {
    var body = P.sheet(P.S("theme")), keys = ["theme", "accent", "text_size", "corners"], look = {}, saved = false;
    keys.forEach(function (k) { look[k] = settings[k]; });
    look.text_size = look.text_size || "normal";
    look.corners = look.corners || "round";
    P.onSheetClose(function () { if (!saved) applyTheme(); });
    function choice(title, list, current, label, pick, swatch) {
      var h = document.createElement("h3"), row = document.createElement("div");
      h.textContent = title;
      row.className = "tp-row";
      list.forEach(function (v) {
        var b = document.createElement("button");
        b.className = (swatch ? "tp-sw" : "chip") + (v === current ? " on" : "");
        swatch ? swatch(b, v) : (b.textContent = label(v));
        b.onclick = function () { pick(v); applyTheme(look); draw(); };
        row.appendChild(b);
      });
      body.appendChild(h);
      body.appendChild(row);
    }
    function draw() {
      body.innerHTML = "";
      choice(P.S("theme"), Object.keys(THEMES), look.theme, null, function (v) { look.theme = v; look.accent = THEMES[v].accent; },
        function (b, v) {
          var t = THEMES[v];
          b.style.background = t.bg;
          b.style.color = t.text;
          b.style.border = "1px solid " + t.line;
          if (t.font) b.style.fontFamily = t.font;
          b.innerHTML = '<span class="tp-card" style="background:' + t.card + ";border-color:" + t.line + '"><i style="background:' + t.accent +
            '"></i><span style="color:' + t.sub + '">Aa</span></span>' + P.esc(P.S("theme_" + v));
        });
      choice(P.S("accent"), P.ACCENTS, look.accent, null, function (v) { look.accent = v; },
        function (b, v) { b.className += " tp-dot"; b.style.background = v; });
      choice(P.S("text_size"), ["small", "normal", "large", "xlarge"], look.text_size, function (v) { return P.S("size_" + v); },
        function (v) { look.text_size = v; });
      choice(P.S("corners"), ["round", "soft", "square"], look.corners, function (v) { return P.S("corners_" + v); },
        function (v) { look.corners = v; });
      var btns = document.createElement("div"), save = document.createElement("button"), cancel = document.createElement("button");
      btns.className = "btns";
      save.className = "btn pri";
      save.textContent = P.S("save");
      save.onclick = function () {
        P.post("/api/layout/settings", { settings: look }, function (ok) {
          if (!ok) return;
          saved = true;
          keys.forEach(function (k) { settings[k] = look[k]; });
          P.closeSheet();
        });
      };
      cancel.className = "btn";
      cancel.textContent = P.S("cancel");
      cancel.onclick = P.closeSheet;
      btns.appendChild(save);
      btns.appendChild(cancel);
      body.appendChild(btns);
    }
    draw();
  };

  // ------------------------------------------------------------------------------------------
  // Live data: EventSource for the topics the current page needs, polling when that fails
  // ------------------------------------------------------------------------------------------
  function neededTopics() {
    var set = {};
    instances.forEach(function (w) {
      (w.spec && w.spec.needs || []).forEach(function (t) { set[t] = 1; });
      if (w.def && w.def.topics) w.def.topics(w).forEach(function (t) { set[t] = 1; });
    });
    set.notify = 1;
    return Object.keys(set).sort();
  }
  var currentTopics = "";
  // The stream sends a topic only when it changes or its first sample is ready; what the server already
  // has is fetched at once, so a page never waits on "Loading..." for data that exists
  function prefetch(list) {
    var missing = list.filter(function (t) { return P.data[t] === undefined; });
    if (!missing.length) return;
    P.api("GET", "/api/data?topics=" + missing.join(","), null, function (s, d) {
      if (s !== 200 || !d) return;
      for (var t in d.topics) if (P.data[t] === undefined && d.topics[t] !== undefined && d.topics[t] !== null) setTopic(t, d.topics[t]);
    });
  }
  function subscribe() {
    var topics = neededTopics().join(",");
    prefetch(neededTopics());
    if (topics === currentTopics && (source || pollTimer)) return;
    currentTopics = topics;
    if (source) { source.close(); source = null; }
    clearTimeout(pollTimer); pollTimer = null;
    if (window.EventSource && streamFails < 3) {
      source = new EventSource("/api/events?topics=" + topics + "&s=" + encodeURIComponent(SESSION) + (cursor !== null ? "&since=" + cursor : ""));
      source.addEventListener("topic", function (e) {
        streamFails = 0;
        var msg = JSON.parse(e.data);
        setTopic(msg.topic, msg.data);
      }, false);
      source.addEventListener("panel", function (e) { var msg = JSON.parse(e.data); cursor = msg.cursor; onEvent(msg.kind, msg.data); }, false);
      source.onerror = function () {
        streamFails++;
        if (streamFails >= 3) { source.close(); source = null; currentTopics = ""; subscribe(); }
      };
    } else {
      poll();
    }
  }
  function poll() {
    clearTimeout(pollTimer);
    if (document.hidden || document.webkitHidden) { pollTimer = setTimeout(poll, 3000); return; }
    P.api("GET", "/api/data?topics=" + currentTopics + (cursor !== null ? "&since=" + cursor : ""), null, function (s, d) {
      if (s === 200 && d) {
        for (var t in d.topics) setTopic(t, d.topics[t]);
        if (cursor !== null) d.events.forEach(function (ev) { onEvent(ev.kind, ev.data); });
        cursor = d.cursor;
      }
      pollTimer = setTimeout(poll, P.lite ? 6000 : 3000);
    });
  }
  function setTopic(topic, data) {
    P.data[topic] = data;
    if (topic === "tablet" && data && data.time) { /* the tablet's clock, for widgets that care */ }
    instances.forEach(function (w) {
      var needs = (w.spec && w.spec.needs || []).concat(w.def && w.def.topics ? w.def.topics(w) : []);
      if (needs.indexOf(topic) >= 0) render(w);
      if (w.children) w.children.forEach(function (c) { render(c); });
    });
    if (el("sheet").style.display !== "none") {
      sheetWidgets.forEach(function (w) { if (((w.spec && w.spec.needs) || []).indexOf(topic) >= 0) render(w); });
    }
  }
  P.refresh = function (topic) {
    if (!topic) return;
    P.api("GET", "/api/data?topics=" + topic, null, function (s, d) { if (s === 200 && d) setTopic(topic, d.topics[topic]); });
  };
  P.rerender = function () { instances.forEach(render); };

  function onEvent(kind, data) {
    if (kind === "layout") { loadLayout(true); return; }
    if (kind === "notify") {
      P.toast(data.title + (data.message ? ": " + data.message : ""), data.level === "error");
      var list = P.data.notify || [];
      P.data.notify = [data].concat(list).slice(0, 50);
      setTopic("notify", P.data.notify);
      return;
    }
    if (kind === "notify_clear") { setTopic("notify", []); return; }
    if (kind === "value") {
      var values = P.data.values || {};
      values[data.key] = data.entry;
      setTopic("values", values);
      return;
    }
    if (kind === "show_page") {
      var from = pageIndex;
      if (P.goPage(data.page) && data.seconds) {
        clearTimeout(returnTimer);
        returnTimer = setTimeout(function () { P.go(from, true); }, data.seconds * 1000);
      }
      return;
    }
    if (kind === "alarm") { alarmOverlay(data.ringing, data.reason); }
  }

  // ------------------------------------------------------------------------------------------
  // Alarm overlay
  // ------------------------------------------------------------------------------------------
  function alarmOverlay(on, reason) {
    var box = el("ringing");
    if (!on) { box.style.display = "none"; return; }
    P.txt(el("ringing-what"), reason || P.S("alarm"));
    P.txt(el("ringing-time"), P.clockText(P.now()));
    box.style.display = "block";
  }
  function setupAlarm() {
    el("ringing-stop").onclick = function () { P.post("/api/alarm", { op: "stop" }, null, true); alarmOverlay(false); };
    el("ringing-snooze").onclick = function () { P.post("/api/alarm", { op: "snooze" }); alarmOverlay(false); };
  }

  // ------------------------------------------------------------------------------------------
  // Idle: back to the home page, night clock, burn-in shift
  // ------------------------------------------------------------------------------------------
  function touched() {
    lastTouch = Date.now();
    if (nightOn) { nightOn = false; el("night").style.display = "none"; }
  }
  function inWindow(from, to) {
    var n = P.now(), now = n.getHours() * 60 + n.getMinutes();
    var a = from.split(":"), b = to.split(":"), s = +a[0] * 60 + +a[1], e = +b[0] * 60 + +b[1];
    return s <= e ? now >= s && now < e : now >= s || now < e;
  }
  function idleCheck() {
    if (!settings) return;
    var idle = (Date.now() - lastTouch) / 1000;
    if (settings.home_timeout && idle > settings.home_timeout && pageIndex !== 0 && el("sheet").style.display !== "block") {
      P.go(0, false);
      lastTouch = Date.now() - settings.home_timeout * 1000;   // do not keep re-rendering
    }
    var night = settings.night;
    if (night && night.enabled && inWindow(night.from, night.to) && idle > 60 && !nightOn) {
      nightOn = true;
      el("night").style.display = "block";
      el("night").style.opacity = String(Math.max(0.05, night.dim / 100));
    }
    if (nightOn) {
      var n = P.now();
      P.txt(el("night-time"), P.clockText(n));
      P.txt(el("night-date"), P.longDate(n));
    }
  }
  function burnIn() {
    if (!settings || !settings.burn_in) return;
    var m = new Date().getMinutes();
    var dx = (m % 5) - 2, dy = (Math.floor(m / 5) % 3) - 1;
    el("app").style.webkitTransform = el("app").style.transform = "translate(" + dx + "px," + dy + "px)";
    el("night-inner").style.marginLeft = (dx * 8) + "px";
  }

  // ------------------------------------------------------------------------------------------
  // Full screen clock (used by the clock widget and the stack)
  // ------------------------------------------------------------------------------------------
  P.fullClock = function (style) {
    P.fsStyle = style || "minimal";
    el("fs").style.display = "block";
    P.drawFullClock();
  };
  P.drawFullClock = function () {
    if (el("fs").style.display !== "block") return;
    var n = P.now(), style = P.fsStyle, time = el("fs-time"), big = Math.min(window.innerWidth / 3.1, window.innerHeight * 0.62);
    el("fs").className = "t-" + style;
    time.style.fontSize = (style === "retro" ? big * 0.82 : big) + "px";
    if (style === "analog") {
      P.analog(el("fs-canvas"), n, Math.min(window.innerWidth, window.innerHeight) * 0.78, "#fff");
      time.innerHTML = "";
    } else if (style === "flip") {
      time.innerHTML = '<span class="flip">' + P.pad(n.getHours()) + '</span><span class="flip">' + P.pad(n.getMinutes()) + "</span>";
      time.style.fontSize = (big * 0.78) + "px";
    } else {
      time.innerHTML = P.esc(P.clockText(n)) + '<span class="fs-sec">' + P.pad(n.getSeconds()) + "</span>";
    }
    if (style === "sky") {
      var c = P.skyColours(n.getHours());
      el("fs").style.background = "-webkit-linear-gradient(top, " + c[0] + ", " + c[1] + ")";
    } else {
      el("fs").style.background = "";
    }
    P.txt(el("fs-date"), P.longDate(n));
    var wx = P.data.weather;
    P.txt(el("fs-wx"), wx && wx.current ? wx.place + "  " + Math.round(wx.current.temp) + "°  " + wx.current.label : "");
  };
  P.skyColours = function (h) {
    if (h < 5 || h >= 22) return ["#050a1e", "#101a3a"];
    if (h < 8) return ["#2a2a5e", "#e8856b"];
    if (h < 17) return ["#1c6dd0", "#7fc4f5"];
    if (h < 20) return ["#3a2a66", "#f08a5d"];
    return ["#0d1538", "#3a2a66"];
  };
  P.analog = function (c, n, size, color, accent) {
    c.style.width = c.style.height = size + "px";
    var cv = P.canvas(c);
    if (!cv) return;
    var g = cv.g, m = size / 2;
    g.save();
    g.translate(m, m);
    for (var i = 0; i < 60; i++) {
      g.save(); g.rotate(i * Math.PI / 30);
      g.fillStyle = i % 5 ? hexAlpha(color === "#fff" ? "#ffffff" : color, 0.3) : color;
      var w = i % 5 ? Math.max(1, size / 200) : Math.max(2, size / 80), l = i % 5 ? m * 0.03 : m * 0.08;
      g.fillRect(-w / 2, -m * 0.96, w, l); g.restore();
    }
    function hand(angle, len, w, col) { g.save(); g.rotate(angle); g.fillStyle = col; g.fillRect(-w / 2, -m * len, w, m * (len + 0.08)); g.restore(); }
    var s = n.getSeconds(), mi = n.getMinutes() + s / 60, h = n.getHours() % 12 + mi / 60;
    hand(h * Math.PI / 6, 0.5, Math.max(3, size / 45), color);
    hand(mi * Math.PI / 30, 0.78, Math.max(2, size / 70), color);
    hand(s * Math.PI / 30, 0.86, Math.max(1, size / 220), accent || "#ff5a5a");
    g.fillStyle = accent || "#ff5a5a"; g.beginPath(); g.arc(0, 0, Math.max(3, size / 60), 0, 7); g.fill();
    g.restore();
  };
  function setupFullClock() {
    var styles = ["minimal", "neon", "analog", "flip", "retro", "sky"];
    el("fs").addEventListener("click", function (e) {
      var third = window.innerWidth / 3, step = e.clientX < third ? -1 : e.clientX > third * 2 ? 1 : 0;
      if (!step) { el("fs").style.display = "none"; return; }
      P.fsStyle = styles[(styles.indexOf(P.fsStyle) + step + styles.length) % styles.length];
      P.drawFullClock();
    }, false);
    setInterval(P.drawFullClock, 1000);
  }

  // ------------------------------------------------------------------------------------------
  // Start-up
  // ------------------------------------------------------------------------------------------
  function loadJson(url, cb) {
    P.api("GET", url, null, function (s, d) { if (s === 200 && d) cb(d); else setTimeout(function () { loadJson(url, cb); }, 3000); });
  }
  function loadLayout(keepPage) {
    P.api("GET", "/api/layout", null, function (s, d) {
      if (s !== 200 || !d) { setTimeout(function () { loadLayout(keepPage); }, 3000); return; }
      var currentId = keepPage && visiblePages()[pageIndex] ? visiblePages()[pageIndex].id : null;
      settings = d.layout.settings;
      pages = d.layout.pages;
      layoutPreview = !!d.layout.preview;
      widgetState = d.state || {};
      layoutRevision = d.revision;
      P.root = d.root;
      P.actions = d.actions || [];
      P.utcOffset = d.utc_offset_min === undefined ? null : d.utc_offset_min;
      P.settings = settings;
      P.lite = !!(settings.lite || (settings.lite_auto !== false && d.low_memory));
      pageIndex = 0;
      if (currentId) visiblePages().forEach(function (p, i) { if (p.id === currentId) pageIndex = i; });
      renderPage();
    });
  }

  function start() {
    loadJson("/panel/strings.json", function (s) {
      strings = s;
      loadJson("/panel/widgets.json", function (c) {
        catalog = c;
        P.catalog = c;
        loadJson("/panel/tools.json", function (t) {
          t.tools.forEach(function (tool) { toolSchema[tool.id] = tool; });
          setupGestures();
          setupOverview();
          setupAlarm();
          setupFullClock();
          el("sheet-close").onclick = P.closeSheet;
          el("sheet").addEventListener("click", function (e) { if (e.target === this) P.closeSheet(); }, false);
          el("night").addEventListener("click", touched, false);
          var resizeTimer = null;
          window.addEventListener("resize", function () { clearTimeout(resizeTimer); resizeTimer = setTimeout(renderPage, 250); }, false);
          document.addEventListener("visibilitychange", function () { if (!document.hidden) { currentTopics = ""; subscribe(); } }, false);
          document.addEventListener("webkitvisibilitychange", function () { if (!document.webkitHidden) { currentTopics = ""; subscribe(); } }, false);
          setInterval(idleCheck, 5000);
          setInterval(burnIn, 60000);
          loadLayout(false);
        });
      });
    });
  }
  P.layoutRevision = function () { return layoutRevision; };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, false); else start();
})();
