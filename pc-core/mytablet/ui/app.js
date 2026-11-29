/* Dashboard v4: pages editor with live preview, tools, shortcuts, rules and webhooks, code pairing, setup.
   Inlined into index.html by server.py (the page's CSP allows inline scripts only). Uses api(), el(), $()
   and status() from the main script, which are defined by the time any of this runs. */
"use strict";
window.ON_TAB = {};

(function () {
  const g = (id) => document.getElementById(id);
  const COLS = 12, ROWS = 6;
  let CAT = null;                 // {widgets, templates, tools}
  const P = {layout: null, page: 0, sel: null, dirty: false, liveTimer: null};

  async function act(name, body) {
    const res = await api("/api/action", Object.assign({action: name, device_id: $("device").value}, body || {}));
    return res && res.job ? await pollJob(res.job, name) : res;     // long actions run as jobs
  }
  function say(res, label) {
    const text = (res && (res.message || res.output)) || (res && res.success ? "Done." : "Failed.");
    status(res && res.success === false ? "error" : "done", (label ? label + ": " : "") + text.split("\n")[0]);
    return res && res.success !== false;
  }
  async function catalog() {
    if (!CAT) CAT = await api("/api/panel_catalog");
    return CAT;
  }
  function widgetSpec(type) { return CAT.widgets.widgets.find((w) => w.id === type); }

  // ------------------------------------------------------------------------------------------------
  // Pages editor
  // ------------------------------------------------------------------------------------------------
  function pageFromTemplate(id) {
    const t = CAT.templates.templates.find((x) => x.id === id);
    return {id: uniquePageId(t.id), title: t.title, icon: t.icon, hidden: false,
            widgets: t.widgets.map((w) => Object.assign({}, w, {id: uniqueWidgetId(), options: Object.assign({}, w.options || {})}))};
  }
  function allWidgets() { return (P.layout ? P.layout.pages : []).reduce((a, p) => a.concat(p.widgets), []); }
  function uniqueWidgetId() {
    const used = new Set(allWidgets().map((w) => w.id)); let n = used.size + 1;
    while (used.has("w" + n)) n++;
    return "w" + n;
  }
  function uniquePageId(base) {
    const used = new Set((P.layout ? P.layout.pages : []).map((p) => p.id)); let id = (base || "page").replace(/[^a-z0-9_-]/g, "").slice(0, 24) || "page"; let n = 2;
    const root = id; while (used.has(id)) id = root + n++;
    return id;
  }
  function defaultLayout() {
    const layout = {version: 1, settings: {}, pages: []}; P.layout = layout;
    CAT.templates.default.forEach((id) => layout.pages.push(pageFromTemplate(id)));
    return layout;
  }
  function cur() { return P.layout.pages[P.page]; }
  function overlaps(a, b) { return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h; }
  function fits(page, box, skipId) {
    if (box.x < 0 || box.y < 0 || box.x + box.w > COLS || box.y + box.h > ROWS) return false;
    return !page.widgets.some((o) => o.id !== skipId && overlaps(box, o));
  }
  function freeSpot(page, w, h) {
    for (let y = 0; y + h <= ROWS; y++) for (let x = 0; x + w <= COLS; x++) if (fits(page, {x, y, w, h})) return {x, y};
    return null;
  }
  function changed() {
    P.dirty = true; g("pg-dirty").hidden = false;
    if (g("pg-live").checked) {
      clearTimeout(P.liveTimer);
      P.liveTimer = setTimeout(async () => { const r = await act("layout_preview", {layout: P.layout, seconds: 300}); if (r.success === false) say(r, "Live preview"); }, 700);
    }
  }

  function renderPages() {
    const list = g("pg-list"); list.textContent = "";
    P.layout.pages.forEach((p, i) => {
      const b = el("button", {className: "plain" + (i === P.page ? " cur" : ""), type: "button"}, (p.icon ? p.icon + " " : "") + p.title + (p.hidden ? " (hidden)" : ""));
      b.onclick = () => { P.page = i; P.sel = null; renderAll(); };
      list.appendChild(b);
    });
    const p = cur();
    g("pg-title").value = p.title; g("pg-icon").value = p.icon || ""; g("pg-hidden").checked = !!p.hidden;
  }

  function renderGrid() {
    const grid = g("pg-grid"); grid.textContent = "";
    cur().widgets.forEach((w) => {
      const spec = widgetSpec(w.type) || {title: w.type, icon: "?", minW: 1, minH: 1};
      const box = el("div", {className: "wbox" + (w.id === P.sel ? " sel" : "")});
      place(box, w);
      const inner = el("div");
      inner.appendChild(el("div", {className: "ic"}, spec.icon));
      inner.appendChild(el("div", {className: "wt"}, spec.title));
      inner.appendChild(el("div", {className: "wd"}, w.w + " x " + w.h));
      const rs = el("span", {className: "rs", title: "Resize"});
      inner.appendChild(rs); box.appendChild(inner); grid.appendChild(box);
      inner.addEventListener("pointerdown", (ev) => startDrag(ev, w, box, ev.target === rs ? "resize" : "move", spec));
    });
  }
  function place(box, w) {
    box.style.left = (w.x / COLS * 100) + "%"; box.style.top = (w.y / ROWS * 100) + "%";
    box.style.width = (w.w / COLS * 100) + "%"; box.style.height = (w.h / ROWS * 100) + "%";
  }
  function startDrag(ev, w, box, mode, spec) {
    ev.preventDefault();
    if (P.sel !== w.id) { P.sel = w.id; renderGrid(); renderInspector(); box = [...g("pg-grid").children][cur().widgets.indexOf(w)]; }
    const rect = g("pg-grid").getBoundingClientRect(); const cw = rect.width / COLS, ch = rect.height / ROWS;
    const start = {x: ev.clientX, y: ev.clientY, w: Object.assign({}, w)}; let next = Object.assign({}, w);
    const move = (e) => {
      const dx = Math.round((e.clientX - start.x) / cw), dy = Math.round((e.clientY - start.y) / ch);
      next = Object.assign({}, start.w);
      if (mode === "move") { next.x = Math.max(0, Math.min(COLS - next.w, start.w.x + dx)); next.y = Math.max(0, Math.min(ROWS - next.h, start.w.y + dy)); }
      else { next.w = Math.max(spec.minW, Math.min(COLS - next.x, start.w.w + dx)); next.h = Math.max(spec.minH, Math.min(ROWS - next.y, start.w.h + dy)); }
      place(box, next); box.classList.toggle("bad", !fits(cur(), next, w.id));
    };
    const up = () => {
      document.removeEventListener("pointermove", move); document.removeEventListener("pointerup", up);
      if (fits(cur(), next, w.id) && (next.x !== w.x || next.y !== w.y || next.w !== w.w || next.h !== w.h)) {
        Object.assign(w, {x: next.x, y: next.y, w: next.w, h: next.h}); changed();
      } else if (!fits(cur(), next, w.id)) status("error", "That spot is taken.");
      renderGrid(); renderInspector();
    };
    document.addEventListener("pointermove", move); document.addEventListener("pointerup", up);
  }

  function optionInput(spec, value, onChange) {
    const wrap = el("div");
    const id = "opt-" + spec.key;
    if (spec.type === "bool") {
      const lab = el("label", {className: "f"}); const cb = el("input", {type: "checkbox", id, checked: value !== undefined ? !!value : !!spec.default});
      cb.onchange = () => onChange(cb.checked); lab.appendChild(cb); lab.appendChild(document.createTextNode(" " + spec.label)); wrap.appendChild(lab); return wrap;
    }
    wrap.appendChild(el("label", {className: "f", htmlFor: id}, spec.label));
    let input;
    if (spec.type === "select" || spec.type === "tool") {
      input = el("select", {id});
      const values = spec.type === "tool" ? CAT.tools.tools.map((t) => t.id) : spec.values;
      values.forEach((v) => { const t = spec.type === "tool" ? CAT.tools.tools.find((x) => x.id === v) : null; input.appendChild(el("option", {value: v}, t ? t.icon + " " + t.title : v)); });
      input.value = value !== undefined ? value : spec.default; input.onchange = () => onChange(input.value);
    } else if (spec.type === "multi") {
      input = el("div", {className: "chips", style: spec.labels ? "flex-direction:column" : ""}); const chosen = new Set(value || spec.default || []);
      spec.values.forEach((v) => { const lab = el("label"); const cb = el("input", {type: "checkbox", checked: chosen.has(v)});
        cb.onchange = () => { cb.checked ? chosen.add(v) : chosen.delete(v); onChange(spec.values.filter((x) => chosen.has(x))); };
        lab.appendChild(cb); lab.appendChild(document.createTextNode(" " + ((spec.labels && spec.labels[v]) || v))); input.appendChild(lab); });
    } else if (spec.type === "int") {
      input = el("input", {type: "number", id, min: spec.min, max: spec.max, value: value !== undefined ? value : spec.default});
      input.onchange = () => onChange(Number(input.value));
    } else if (spec.type === "textarea") {
      input = el("textarea", {id, value: value !== undefined ? value : (spec.default || "")}); input.onchange = () => onChange(input.value);
    } else {
      input = el("input", {type: "text", id, value: value !== undefined ? value : (spec.default || "")}); input.onchange = () => onChange(input.value);
    }
    wrap.appendChild(input);
    if (spec.hint) wrap.appendChild(el("div", {className: "hint"}, spec.hint));
    return wrap;
  }

  function renderInspector() {
    const box = g("pg-ins"); box.textContent = "";
    const w = cur().widgets.find((x) => x.id === P.sel);
    if (!w) { g("pg-ins-title").textContent = "Add a widget"; renderPalette(box); return; }
    const spec = widgetSpec(w.type);
    g("pg-ins-title").textContent = spec.icon + " " + spec.title;
    box.appendChild(el("p", {className: "hint"}, spec.description));
    const form = el("div", {className: "form"});
    (spec.options || []).forEach((o) => form.appendChild(optionInput(o, (w.options || {})[o.key], (v) => { w.options = w.options || {}; w.options[o.key] = v; changed(); })));
    box.appendChild(form);
    const row = el("div", {className: "row"});
    const done = el("button", {className: "plain", type: "button"}, "Done"); done.onclick = () => { P.sel = null; renderGrid(); renderInspector(); };
    const del = el("button", {className: "act danger", type: "button"}, "Remove"); del.onclick = () => { cur().widgets = cur().widgets.filter((x) => x !== w); P.sel = null; changed(); renderAll(); };
    row.appendChild(done); row.appendChild(del); box.appendChild(row);
    if (spec.needs && spec.needs.length) box.appendChild(el("p", {className: "hint"}, "Uses: " + spec.needs.join(", ")));
  }

  function renderPalette(box) {
    const search = el("input", {type: "text", placeholder: "Search widgets", style: "width:100%"}); box.appendChild(search);
    const list = el("div", {className: "palette"}); box.appendChild(list);
    const draw = () => {
      list.textContent = ""; const q = search.value.toLowerCase();
      CAT.widgets.categories.forEach((c) => {
        const items = CAT.widgets.widgets.filter((w) => w.category === c.id && (!q || (w.title + " " + w.description).toLowerCase().includes(q)));
        if (!items.length) return;
        list.appendChild(el("div", {className: "hint", style: "margin:8px 0 4px;font-weight:600"}, c.title));
        items.forEach((w) => { const b = el("button", {className: "plain", type: "button", title: w.description}, w.icon + " " + w.title); b.onclick = () => addWidget(w); list.appendChild(b); });
      });
    };
    search.oninput = draw; draw();
  }
  function addWidget(spec) {
    const page = cur();
    if (page.widgets.length >= 24) return status("error", "A page holds at most 24 widgets.");
    let size = {w: spec.w, h: spec.h}; let spot = freeSpot(page, size.w, size.h);
    if (!spot) { size = {w: spec.minW, h: spec.minH}; spot = freeSpot(page, size.w, size.h); }
    if (!spot) return status("error", "No room for " + spec.title + " on this page. Make room, or add a page.");
    const w = {id: uniqueWidgetId(), type: spec.id, x: spot.x, y: spot.y, w: size.w, h: size.h, options: {}};
    page.widgets.push(w); P.sel = w.id; changed(); renderAll();
  }
  function renderAll() { if (!P.layout) return; P.page = Math.min(P.page, P.layout.pages.length - 1); renderPages(); renderGrid(); renderInspector(); }

  // Same themes as the tablet panel (android/server/panel/core.js THEMES): name and suggested accent
  const PANEL_THEMES = {dark: ["Dark", "#2dd4bf"], amoled: ["AMOLED black", "#2dd4bf"], light: ["Light", "#0f766e"], midnight: ["Midnight", "#60a5fa"],
    nord: ["Nord", "#88c0d0"], forest: ["Forest", "#4ade80"], sunset: ["Sunset", "#fb923c"], paper: ["Paper", "#b45309"],
    contrast: ["High contrast", "#ffd400"], terminal: ["Terminal", "#33ff66"]};
  const ACCENTS = ["#2dd4bf", "#60a5fa", "#818cf8", "#c084fc", "#f472b6", "#f87171", "#fb923c", "#fbbf24", "#a3e635", "#4ade80", "#94a3b8", "#0f766e", "#b45309", "#1d4ed8"];

  function panelSettingsDialog() {
    const s = Object.assign({theme: "dark", accent: "#2dd4bf", text_size: "normal", corners: "round", home_timeout: 180, clock24: true, burn_in: true, lite: false, lite_auto: true, volume_keys: true, night: {enabled: false, from: "23:00", to: "07:00", dim: 25}}, P.layout.settings || {});
    s.night = Object.assign({enabled: false, from: "23:00", to: "07:00", dim: 25}, s.night || {});
    const d = el("dialog"); const f = el("div", {className: "form"}); d.appendChild(el("h2", {style: "margin-top:0"}, "Panel settings")); d.appendChild(f);
    const field = (label, input) => { f.appendChild(el("label", {className: "f"}, label)); f.appendChild(input); return input; };
    const theme = field("Theme", el("select")); Object.keys(PANEL_THEMES).forEach((t) => theme.appendChild(el("option", {value: t}, PANEL_THEMES[t][0]))); theme.value = s.theme;
    const accent = field("Accent colour", el("input", {type: "color", value: s.accent}));
    theme.onchange = () => { accent.value = PANEL_THEMES[theme.value][1]; };      // the theme's own accent, changeable
    const presets = el("div", {className: "chips"}); f.appendChild(presets);
    ACCENTS.forEach((c) => { const b = el("button", {type: "button", title: c, style: `width:1.8em;height:1.8em;border-radius:50%;border:1px solid #8886;background:${c};margin:.15em`}); b.onclick = () => { accent.value = c; }; presets.appendChild(b); });
    const size = field("Text size", el("select")); [["small", "Small"], ["normal", "Normal"], ["large", "Large"], ["xlarge", "Extra large"]].forEach(([v, t]) => size.appendChild(el("option", {value: v}, t))); size.value = s.text_size;
    const corners = field("Corners", el("select")); [["round", "Round"], ["soft", "Soft"], ["square", "Square"]].forEach(([v, t]) => corners.appendChild(el("option", {value: v}, t))); corners.value = s.corners;
    const idle = field("Back to the first page after (seconds, 0 = never)", el("input", {type: "number", min: 0, max: 3600, value: s.home_timeout}));
    const check = (label, on) => { const l = el("label", {className: "f"}); const c = el("input", {type: "checkbox", checked: on}); l.appendChild(c); l.appendChild(document.createTextNode(" " + label)); f.appendChild(l); return c; };
    const c24 = check("24-hour clock", s.clock24), burn = check("Shift the picture now and then (screen burn-in)", s.burn_in), lite = check("Lite mode (fewer animations, for slow tablets)", s.lite);
    const liteAuto = check("Lite mode by itself on tablets with under 1 GB of memory", s.lite_auto !== false);
    const vk = check("Volume keys change pages (and snooze the alarm)", s.volume_keys !== false);
    const night = check("Night mode (dim clock)", s.night.enabled);
    const from = field("Night from", el("input", {type: "time", value: s.night.from})), to = field("Night until", el("input", {type: "time", value: s.night.to}));
    const dim = field("Night brightness (%)", el("input", {type: "number", min: 5, max: 100, value: s.night.dim}));
    const row = el("div", {className: "row"}); const cancel = el("button", {className: "plain", type: "button"}, "Cancel"); const ok = el("button", {className: "act primary", type: "button"}, "Apply");
    row.appendChild(cancel); row.appendChild(ok); d.appendChild(row); document.body.appendChild(d);
    cancel.onclick = () => d.close(); d.onclose = () => d.remove();
    ok.onclick = () => {
      P.layout.settings = Object.assign({}, P.layout.settings || {}, {theme: theme.value, accent: accent.value, text_size: size.value, corners: corners.value, home_timeout: Number(idle.value), clock24: c24.checked, burn_in: burn.checked, lite: lite.checked, lite_auto: liteAuto.checked, volume_keys: vk.checked,
                           night: {enabled: night.checked, from: from.value, to: to.value, dim: Number(dim.value)}});   // keeps the tablet-side keys (tool order...)
      changed(); d.close();
    };
    d.showModal();
  }

  async function loadFromTablet() {
    status("running", "Loading the pages from the tablet ...");
    const r = await act("layout_get");
    if (r.success === false || !r.data) {
      if (!P.layout) defaultLayout();
      renderAll(); return say(r, "Load pages");
    }
    P.layout = r.data.layout; P.page = 0; P.sel = null; P.dirty = false; g("pg-dirty").hidden = true; renderAll();
    status("done", "Loaded " + P.layout.pages.length + " pages from the tablet.");
  }

  async function initPages() {
    await catalog();
    const tpl = g("pg-tpl"); if (!tpl.options.length) CAT.templates.templates.forEach((t) => tpl.appendChild(el("option", {value: t.id}, t.icon + " " + t.title)));
    act("pages_opened");
    if (!P.layout) await loadFromTablet(); else renderAll();
  }
  window.ON_TAB.pages = () => { initPages().catch((e) => status("error", "Pages: " + e.message)); };

  function wirePages() {
    g("pg-addtpl").onclick = () => { if (P.layout.pages.length >= 30) return status("error", "At most 30 pages."); P.layout.pages.push(pageFromTemplate(g("pg-tpl").value)); P.page = P.layout.pages.length - 1; P.sel = null; changed(); renderAll(); };
    const moveP = (step) => { const i = P.page, j = i + step; if (j < 0 || j >= P.layout.pages.length) return; const ps = P.layout.pages; [ps[i], ps[j]] = [ps[j], ps[i]]; P.page = j; changed(); renderAll(); };
    g("pg-up").onclick = () => moveP(-1); g("pg-down").onclick = () => moveP(1);
    g("pg-title").onchange = () => { cur().title = g("pg-title").value.trim() || "Page"; changed(); renderPages(); };
    g("pg-icon").onchange = () => { cur().icon = g("pg-icon").value.trim(); changed(); renderPages(); };
    g("pg-hidden").onchange = () => { cur().hidden = g("pg-hidden").checked; changed(); renderPages(); };
    g("pg-del").onclick = async () => {
      if (P.layout.pages.length < 2) return status("error", "The panel needs at least one page.");
      if (!(await confirmThen("Delete the page " + cur().title + "?"))) return;
      P.layout.pages.splice(P.page, 1); P.page = Math.max(0, P.page - 1); P.sel = null; changed(); renderAll();
    };
    g("pg-load").onclick = async () => { if (P.dirty && !(await confirmThen("Throw away the changes that are not saved?"))) return; loadFromTablet(); };
    g("pg-save").onclick = async () => {
      status("running", "Saving ...");
      const r = await act("layout_set", {layout: P.layout});
      if (say(r, "Save pages") && r.data && r.data.layout) { P.layout = r.data.layout; P.dirty = false; g("pg-dirty").hidden = true; renderAll(); }
    };
    g("pg-preview").onclick = async () => say(await act("layout_preview", {layout: P.layout, seconds: 60}), "Preview");
    g("pg-stop").onclick = async () => { g("pg-live").checked = false; say(await act("layout_preview", {stop: true}), "Preview"); };
    g("pg-live").onchange = () => { if (g("pg-live").checked) changed(); };
    g("pg-settings").onclick = panelSettingsDialog;
    g("pg-reset").onclick = async () => { if (!(await confirmThen("Replace all pages with the default pages? (Saved only when you press Save.)"))) return; defaultLayout(); P.page = 0; P.sel = null; changed(); renderAll(); };
    g("pg-export").onclick = () => {
      const blob = new Blob([JSON.stringify(P.layout, null, 2)], {type: "application/json"});
      const a = el("a", {href: URL.createObjectURL(blob), download: "tablet-pages.json"}); document.body.appendChild(a); a.click(); a.remove();
    };
    g("pg-import").onchange = () => {
      const file = g("pg-import").files[0]; if (!file) return;
      const reader = new FileReader();
      reader.onload = () => { try { const data = JSON.parse(reader.result); const layout = data.layout || data; if (!Array.isArray(layout.pages)) throw new Error("no pages in this file");
        P.layout = layout; P.page = 0; P.sel = null; changed(); renderAll(); status("done", "Imported " + layout.pages.length + " pages. Press Save to put them on the tablet."); }
        catch (e) { status("error", "Import: " + e.message); } };
      reader.readAsText(file); g("pg-import").value = "";
    };
    document.addEventListener("keydown", (e) => {
      if (!g("pages").classList.contains("on") || !P.sel || /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) return;
      if (e.key === "Delete" || e.key === "Backspace") { cur().widgets = cur().widgets.filter((x) => x.id !== P.sel); P.sel = null; changed(); renderAll(); }
      if (e.key === "Escape") { P.sel = null; renderAll(); }
    });
    window.addEventListener("beforeunload", (e) => { if (P.dirty) { e.preventDefault(); e.returnValue = ""; } });
  }

  // ------------------------------------------------------------------------------------------------
  // Tools
  // ------------------------------------------------------------------------------------------------
  const STATE_TAG = {ok: "ok", warn: "warn", error: "fail", off: ""};
  async function loadTools() {
    await catalog();
    const r = await act("tool_list"); const box = g("tl-grid"); box.textContent = "";
    g("tl-note").textContent = r.data && r.data.tablet_error ? "Tablet tools are not shown: " + r.data.tablet_error : "";
    ((r.data && r.data.tools) || []).forEach((t) => {
      const spec = CAT.tools.tools.find((x) => x.id === t.id) || {};
      const card = el("div", {className: "card tcard" + (t.available === false ? " unavailable" : "")});
      const top = el("div", {className: "top"}); top.appendChild(el("span", {className: "ic"}, t.icon || spec.icon || ""));
      top.appendChild(el("strong", {style: "flex:1"}, t.title || spec.title || t.id));
      top.appendChild(el("span", {className: "tag " + (STATE_TAG[t.state] || "")}, t.state || "?"));
      card.appendChild(top); card.appendChild(el("div", {className: "hint", style: "margin:6px 0 0"}, t.summary || ""));
      if (t.error) card.appendChild(el("div", {className: "hint", style: "color:var(--danger)"}, t.error));
      if (t.metrics && t.metrics.length) card.appendChild(el("div", {className: "metrics"}, t.metrics.map((m) => m[0] + ": " + m[1]).join("  ·  ")));
      card.appendChild(el("div", {className: "hint mono", style: "margin-top:6px"}, (spec.side === "pc" ? "PC  " : "Tablet  ") + (spec.cli || "")));
      card.onclick = () => toolDialog(t.id);
      box.appendChild(card);
    });
    if (r.success === false) say(r, "Tools");
  }
  window.ON_TAB.tools = () => { loadTools().catch((e) => status("error", "Tools: " + e.message)); };

  async function toolDialog(id) {
    const r = await act("tool_get", {tool: id});
    if (r.success === false || !r.data) return say(r, "Tool");
    const tool = r.data.tool, values = Object.assign({}, r.data.values || {}), changes = {};
    const d = el("dialog", {style: "max-width:520px;width:92vw"}); d.appendChild(el("h2", {style: "margin-top:0"}, tool.icon + " " + tool.title));
    if (tool.description) d.appendChild(el("p", {className: "hint"}, tool.description));
    if (r.data.status) d.appendChild(el("p", {}, (r.data.status.summary || "") + (r.data.status.error ? " — " + r.data.status.error : "")));
    if (r.data.offline || r.data.error) d.appendChild(el("p", {className: "hint", style: "color:var(--warn)"}, r.data.error || "Not reachable right now."));
    const form = el("div", {className: "form"});
    (tool.fields || []).forEach((f) => {
      if (f.type === "secret") {
        form.appendChild(el("label", {className: "f"}, f.label + (values[f.key] ? " (set; type to replace)" : "")));
        const i = el("input", {type: "password", autocomplete: "off"}); i.onchange = () => { changes[f.key] = i.value; }; form.appendChild(i); return;
      }
      const spec = Object.assign({}, f, {type: f.type === "secret" ? "text" : f.type});
      const node = optionInput(spec, values[f.key], (v) => { changes[f.key] = v; });
      if (f.locked) node.querySelectorAll("input,select,textarea").forEach((x) => { x.disabled = true; });
      form.appendChild(node);
    });
    d.appendChild(form);
    const acts = el("div", {className: "row"});
    (tool.actions || []).forEach((a) => {
      const b = el("button", {className: "act" + (a.danger ? " danger" : ""), type: "button"}, a.label);
      b.onclick = async () => {
        const args = {};
        for (const spec of a.args || []) {
          const v = window.prompt(spec.label + (spec.required ? "" : " (optional)"), spec.default || "");
          if (v === null) return;
          if (spec.required && !v.trim()) return status("error", spec.label + " is needed.");
          args[spec.key] = v;
        }
        if (a.confirm && !(await confirmThen(a.confirm))) return;
        b.disabled = true; const res = await act("tool_action", {tool: id, op: a.id, args}); b.disabled = false;
        say(res, tool.title + " " + a.label);
        if (res.data && res.data.report) report.textContent = res.data.report;
      };
      acts.appendChild(b);
    });
    if ((tool.actions || []).length) { d.appendChild(el("h2", {style: "font-size:14px;margin:14px 0 0"}, "Actions")); d.appendChild(acts); }
    const report = el("pre"); d.appendChild(report);
    d.appendChild(el("p", {className: "hint mono"}, "Terminal: " + (tool.cli || "tablet tool " + id)));
    const row = el("div", {className: "row"}); const close = el("button", {className: "plain", type: "button"}, "Close");
    row.appendChild(close);
    if ((tool.fields || []).length) { const save = el("button", {className: "act primary", type: "button"}, "Save");
      save.onclick = async () => { if (!Object.keys(changes).length) return d.close(); const res = await act("tool_set", {tool: id, values: changes}); if (say(res, tool.title)) { d.close(); loadTools(); } };
      row.appendChild(save); }
    d.appendChild(row); document.body.appendChild(d); close.onclick = () => d.close(); d.onclose = () => d.remove(); d.showModal();
  }

  // ------------------------------------------------------------------------------------------------
  // Shortcuts
  // ------------------------------------------------------------------------------------------------
  let scEditing = null;
  const SC_LABEL = {command: ["Command", "konsole"], url: ["Address", "https://example.org"], keys: ["Keys", "ctrl+alt+t"],
                    macro: ["Steps, one per line: keys, url, command or wait (ms)", "keys ctrl+alt+t\nwait 800\nkeys h+t+o+p+Return"]};
  function scKind() { const kind = g("sc-kind").value, [label, ph] = SC_LABEL[kind]; g("sc-target-label").textContent = label; g("sc-target").placeholder = ph; g("sc-target").rows = kind === "macro" ? 6 : 1; }
  function scClear() { scEditing = null; ["sc-name", "sc-target", "sc-icon", "sc-group"].forEach((id) => { g(id).value = ""; }); g("sc-kind").value = "command"; g("sc-color-on").checked = false; g("sc-confirm").checked = false; scKind(); g("sc-save").textContent = "Add"; g("sc-form-title").textContent = "New shortcut"; }
  async function loadShortcuts() {
    const data = await api("/api/shortcuts"); const box = g("sc-table"); box.textContent = "";
    const list = data.shortcuts || [];
    if (!list.length) { box.appendChild(el("p", {className: "hint"}, "No shortcuts yet. Add the first one on the right.")); return; }
    const t = el("table"); const head = t.createTHead().insertRow(); ["", "Name", "Group", "Kind", "Does", ""].forEach((h) => head.appendChild(el("th", {}, h)));
    list.forEach((s, i) => {
      const r = t.insertRow(); [s.icon || "", s.name, s.group || "", s.kind, s.target].forEach((v, k) => { const c = r.insertCell(); c.textContent = v; if (k === 4) c.className = "mono"; });
      const c = r.insertCell(); c.style.whiteSpace = "nowrap";
      const btn = (label, fn, cls) => { const b = el("button", {className: cls || "plain", type: "button"}, label); b.onclick = fn; c.appendChild(b); };
      btn("Run", async () => say(await act("shortcut_run", {id: s.id}), s.name));
      btn("Edit", () => { scEditing = s.id; g("sc-name").value = s.name; g("sc-kind").value = s.kind; g("sc-target").value = s.target; g("sc-icon").value = s.icon || ""; g("sc-group").value = s.group || ""; g("sc-color-on").checked = !!s.color; if (s.color) g("sc-color").value = s.color; g("sc-confirm").checked = !!s.confirm; scKind(); g("sc-save").textContent = "Save"; g("sc-form-title").textContent = "Edit " + s.name; });
      if (i > 0) btn("↑", async () => { await act("shortcut_move", {id: s.id, step: -1}); loadShortcuts(); });
      if (i < list.length - 1) btn("↓", async () => { await act("shortcut_move", {id: s.id, step: 1}); loadShortcuts(); });
      btn("Delete", async () => { if (await confirmThen("Delete the shortcut " + s.name + "?")) { say(await act("shortcut_remove", {id: s.id})); loadShortcuts(); } }, "plain danger");
    });
    box.appendChild(t);
  }
  window.ON_TAB.shortcuts = () => { loadShortcuts().catch((e) => status("error", "Shortcuts: " + e.message)); };
  function wireShortcuts() {
    g("sc-kind").onchange = scKind; g("sc-new").onclick = scClear;
    g("sc-save").onclick = async () => {
      const entry = {name: g("sc-name").value, kind: g("sc-kind").value, target: g("sc-target").value, icon: g("sc-icon").value, group: g("sc-group").value,
                     color: g("sc-color-on").checked ? g("sc-color").value : "", confirm: g("sc-confirm").checked};
      const r = await act("shortcut_save", {id: scEditing, entry});
      if (say(r, "Shortcut")) { scClear(); loadShortcuts(); }
    };
  }

  // ------------------------------------------------------------------------------------------------
  // Rules and webhooks
  // ------------------------------------------------------------------------------------------------
  const COND = {cpu_above: ["CPU above (%)", "90"], ram_above: ["Memory above (%)", "90"], gpu_above: ["GPU above (%)", "95"], temp_above: ["Temperature above (°C)", "85"],
                battery_below: ["PC battery below (%)", "15"], process_started: ["Program starts (process name)", "blender"], process_stopped: ["Program stops (process name)", "obs"], time: ["Every day at", "07:30"],
                app_in_front: ["Program is in front (process name)", "blender"], music_playing: ["Music starts playing", ""], music_stopped: ["Music stops", ""],
                mic_in_use: ["Microphone in use", ""], camera_in_use: ["Camera in use", ""]};
  let ruEditing = null;
  function actFields(kind, then) {
    then = then || {}; const box = g("ru-act-fields"); box.textContent = "";
    const add = (id, label, value, ph) => { box.appendChild(el("label", {className: "f", htmlFor: id}, label)); box.appendChild(el("input", {type: "text", id, value: value || "", placeholder: ph || ""})); };
    if (kind === "notify") { add("ra-title", "Title ({value} is replaced)", then.title, "CPU is hot"); add("ra-msg", "Message", then.message, "{value} °C");
      box.appendChild(el("label", {className: "f", htmlFor: "ra-level"}, "Level")); const s = el("select", {id: "ra-level"}); ["info", "ok", "warn", "error"].forEach((l) => s.appendChild(el("option", {value: l}, l))); s.value = then.level || "info"; box.appendChild(s); }
    if (kind === "value") { add("ra-key", "Value name (the Value widget shows it)", then.key, "pc.cpu"); add("ra-value", "Value", then.value || "{value}"); add("ra-label", "Label", then.label, "CPU"); }
    if (kind === "show_page") { add("ra-page", "Page title or id", then.page, "PC"); add("ra-sec", "For seconds (0 = stay)", String(then.seconds != null ? then.seconds : 60)); }
  }
  function readThen(kind) {
    const v = (id) => (g(id) ? g(id).value : "");
    if (kind === "notify") return {kind, title: v("ra-title"), message: v("ra-msg"), level: v("ra-level")};
    if (kind === "value") return {kind, key: v("ra-key"), value: v("ra-value"), label: v("ra-label")};
    return {kind, page: v("ra-page"), seconds: Number(v("ra-sec") || 60)};
  }
  const NO_VALUE = ["music_playing", "music_stopped", "mic_in_use", "camera_in_use"];
  function condLabel() {
    const kind = g("ru-cond").value, [label, ph] = COND[kind], none = NO_VALUE.includes(kind);
    g("ru-val-label").textContent = none ? label + " (no value needed)" : label; g("ru-val").placeholder = ph; g("ru-val").style.display = none ? "none" : "";
  }
  function ruClear() { ruEditing = null; g("ru-name").value = ""; g("ru-val").value = ""; g("ru-for").value = 0; g("ru-act").value = "notify"; actFields("notify"); g("ru-save").textContent = "Add"; g("ru-form-title").textContent = "New rule"; condLabel(); }
  function describe(rule) {
    const w = rule.when, t = rule.then; const label = COND[w.kind] ? COND[w.kind][0] : w.kind;
    const what = t.kind === "notify" ? "notify “" + t.title + "”" : t.kind === "value" ? "set " + t.key : "show page " + t.page;
    return label + (w.value == null ? "" : " " + w.value) + (w.for ? " for " + w.for + " s" : "") + " → " + what;
  }
  async function loadRules() {
    const data = await api("/api/rules"); g("ru-on").checked = data.enabled;
    const box = g("ru-table"); box.textContent = "";
    const t = el("table"); const head = t.createTHead().insertRow(); ["Name", "What", ""].forEach((h) => head.appendChild(el("th", {}, h)));
    data.rules.forEach((r) => {
      const row = t.insertRow(); row.insertCell().textContent = r.name + (r.enabled === false ? " (off)" : ""); row.insertCell().textContent = describe(r);
      const c = row.insertCell(); c.style.whiteSpace = "nowrap";
      const btn = (label, fn, cls) => { const b = el("button", {className: cls || "plain", type: "button"}, label); b.onclick = fn; c.appendChild(b); };
      btn("Test", async () => say(await act("rule_test", {id: r.id}), r.name));
      btn("Edit", () => { ruEditing = r.id; g("ru-name").value = r.name; g("ru-cond").value = r.when.kind; condLabel(); g("ru-val").value = r.when.value; g("ru-for").value = r.when.for || 0;
        g("ru-act").value = r.then.kind; actFields(r.then.kind, r.then); g("ru-save").textContent = "Save"; g("ru-form-title").textContent = "Edit " + r.name; });
      btn("Delete", async () => { if (await confirmThen("Delete the rule " + r.name + "?")) { say(await act("rule_remove", {id: r.id})); loadRules(); } }, "plain danger");
    });
    data.hooks.forEach((h) => {
      const row = t.insertRow(); row.insertCell().textContent = h.name + " (webhook)";
      const c1 = row.insertCell(); c1.appendChild(el("div", {className: "mono"}, "POST " + h.url));
      c1.appendChild(el("div", {className: "hint mono"}, "curl -X POST -H 'Content-Type: application/json' -d '{\"message\":\"hello\"}' " + h.url));
      const c = row.insertCell(); c.style.whiteSpace = "nowrap";
      const copy = el("button", {className: "plain", type: "button"}, "Copy address"); copy.onclick = () => { navigator.clipboard.writeText(h.url).then(() => status("done", "Copied."), () => status("error", "Copy failed; select the address by hand.")); }; c.appendChild(copy);
      const test = el("button", {className: "plain", type: "button"}, "Test"); test.onclick = async () => say(await act("rule_test", {id: h.id}), h.name); c.appendChild(test);
      const del = el("button", {className: "plain danger", type: "button"}, "Delete"); del.onclick = async () => { if (await confirmThen("Delete the webhook " + h.name + "? Programs that call it will get an error.")) { say(await act("rule_remove", {id: h.id})); loadRules(); } }; c.appendChild(del);
    });
    box.appendChild(data.rules.length || data.hooks.length ? t : el("p", {className: "hint"}, "No rules or webhooks yet."));
    g("ru-log").textContent = (data.log || []).slice(-8).reverse().map((l) => new Date(l.time * 1000).toLocaleTimeString() + "  " + l.text).join("\n");
  }
  window.ON_TAB.rules = () => { loadRules().catch((e) => status("error", "Rules: " + e.message)); };
  function wireRules() {
    const sel = g("ru-cond"); Object.keys(COND).forEach((k) => sel.appendChild(el("option", {value: k}, COND[k][0])));
    sel.onchange = condLabel; g("ru-act").onchange = () => actFields(g("ru-act").value); ruClear();
    g("ru-new").onclick = ruClear; g("ru-refresh").onclick = loadRules;
    g("ru-on").onchange = async () => say(await act("rules_enabled", {on: g("ru-on").checked}));
    g("ru-save").onclick = async () => {
      const rule = {name: g("ru-name").value, when: {kind: g("ru-cond").value, value: g("ru-val").value, for: Number(g("ru-for").value || 0)}, then: readThen(g("ru-act").value)};
      const r = await act("rule_save", {id: ruEditing, rule}); if (say(r, "Rule")) { ruClear(); loadRules(); }
    };
    g("hk-save").onclick = async () => {
      const name = g("hk-name").value, kind = g("hk-act").value, key = g("hk-key").value.trim();
      const then = kind === "notify" ? {kind, title: name} : kind === "value" ? {kind, key, value: "{value}", label: name} : {kind, page: key, seconds: 60};
      const r = await act("hook_save", {hook: {name, then}}); if (say(r, "Webhook")) { g("hk-name").value = ""; g("hk-key").value = ""; loadRules(); }
    };
  }

  // ------------------------------------------------------------------------------------------------
  // Pairing by code
  // ------------------------------------------------------------------------------------------------
  let pairTimer = null;
  function pairStop(text) { clearInterval(pairTimer); pairTimer = null; g("pc-stop").hidden = true; g("pc-start").disabled = false; if (text !== undefined) { g("pc-out").textContent = ""; if (text) g("pc-out").appendChild(el("p", {}, text)); } }
  function wirePairing() {
    g("pc-start").onclick = async () => {
      const r = await act("pair_code_start"); if (!say(r, "Pairing")) return;
      const d = r.data; const out = g("pc-out"); out.textContent = "";
      const left = el("div"); left.appendChild(el("div", {className: "code"}, d.code.slice(0, 3) + " " + d.code.slice(3)));
      const timer = el("p", {className: "hint"}); left.appendChild(timer);
      left.appendChild(el("p", {}, "On the tablet: Settings → Pairing & devices → Pair with the code, then type it."));
      left.appendChild(el("p", {className: "hint"}, "If the tablet does not find this PC, type this address too: " + d.address));
      left.appendChild(el("p", {className: "hint"}, "After pairing, both sides show the check code " + d.check + "."));
      const right = el("div", {className: "qrbox"}); right.innerHTML = d.qr;       // generated by qr.py on this PC
      out.appendChild(left); out.appendChild(right);
      g("pc-stop").hidden = false; g("pc-start").disabled = true;
      pairTimer = setInterval(async () => {
        const left_s = Math.max(0, Math.round(d.expires - Date.now() / 1000)); timer.textContent = "Valid for " + Math.floor(left_s / 60) + ":" + String(left_s % 60).padStart(2, "0");
        const st = await api("/api/pair_status");
        if (!st.showing) { pairStop(left_s > 0 ? "Paired. The tablet shows the check code " + st.check + "." : "The code expired. Show a new one."); status("done", left_s > 0 ? "Tablet paired." : "Pairing code expired."); }
      }, 2000);
    };
    g("pc-stop").onclick = async () => { await act("pair_code_stop"); pairStop("Cancelled."); };
  }

  // ------------------------------------------------------------------------------------------------
  // First-run checklist
  // ------------------------------------------------------------------------------------------------
  async function loadSetup() {
    let hidden = false; try { hidden = localStorage.getItem("setup-hidden") === "1"; } catch (e) {}
    const data = await api("/api/setup"); if (!data.steps) return;
    const card = g("setupcard"); card.hidden = hidden || data.done;
    const list = g("setupsteps"); list.textContent = "";
    data.steps.forEach((s) => { const li = el("li", {className: s.done ? "done" : ""}); li.appendChild(el("strong", {}, s.title)); if (!s.done) li.appendChild(el("div", {className: "hint"}, s.hint)); list.appendChild(li); });
  }
  window.ON_TAB.overview = () => { loadSetup().catch(() => {}); };

  window.addEventListener("DOMContentLoaded", () => {
    wirePages(); wireShortcuts(); wireRules(); wirePairing();
    g("tl-refresh").onclick = loadTools;
    g("setup-hide").onclick = () => { try { localStorage.setItem("setup-hidden", "1"); } catch (e) {} g("setupcard").hidden = true; };
  });
})();
