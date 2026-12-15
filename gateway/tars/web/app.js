"use strict";

// All text from the gateway (transcripts, entity names) goes in through
// textContent, never innerHTML.
function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v === true) node.setAttribute(k, "");
    else if (v !== false && v != null) node.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c == null || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

const $ = (id) => document.getElementById(id);
const page = $("page");
let current = "status";
let refreshTimer = null;

function toast(text, isError) {
  const t = $("toast");
  t.textContent = text;
  t.className = isError ? "error" : "";
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.add("hidden"), 3500);
}

async function api(method, path, body, raw) {
  const response = await fetch("/admin/api/" + path, {
    method,
    credentials: "same-origin",
    headers: { "X-TARS-Admin": "1", "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.status === 401 && path !== "login") {
    showLogin();
    throw new Error("login required");
  }
  if (raw && response.ok) return response;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || response.statusText);
  return data;
}

function when(seconds) {
  if (!seconds) return "-";
  return new Date(seconds * 1000).toLocaleString();
}

// ------------------------------------------------------------------- login

function showLogin() {
  clearInterval(refreshTimer);
  $("top").classList.add("hidden");
  page.replaceChildren();
  $("login").classList.remove("hidden");
  $("password").focus();
}

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("login-error").textContent = "";
  try {
    await api("POST", "login", { password: $("password").value });
    $("password").value = "";
    start();
  } catch (err) {
    $("login-error").textContent = err.message;
  }
});

$("logout").addEventListener("click", async () => {
  await api("POST", "logout").catch(() => {});
  showLogin();
});

for (const b of document.querySelectorAll("#nav button")) {
  b.addEventListener("click", () => show(b.dataset.page));
}
// Back, forward and typed #page addresses switch pages too.
window.addEventListener("hashchange", () => {
  const name = location.hash.slice(1);
  if (name !== current && !$("top").classList.contains("hidden")) show(name);
});

function start() {
  $("login").classList.add("hidden");
  $("top").classList.remove("hidden");
  show(location.hash.slice(1) || "status");
}

function show(name) {
  current = PAGES[name] ? name : "status";
  location.hash = current;
  clearInterval(refreshTimer);
  for (const b of document.querySelectorAll("#nav button")) {
    b.classList.toggle("active", b.dataset.page === current);
  }
  PAGES[current]().catch((err) => {
    if (err.message !== "login required") toast(err.message, true);
  });
}

// ------------------------------------------------------------------ status

async function statusPage() {
  const s = await api("GET", "status");
  const devices = s.devices.length
    ? el("table", {},
        el("tr", {}, el("th", {}, "Device"), el("th", {}, "Connected since"), el("th", {})),
        s.devices.map((d) =>
          el("tr", {},
            el("td", {}, d.device_id),
            el("td", {}, when(d.since)),
            el("td", {}, el("button", { class: "btn", onclick: () => reconnect(d.device_id) }, "Reconnect")))))
    : el("p", { class: "muted" }, "No device connected. TouchDeck connects only while a conversation runs.");
  const p = s.providers;
  const provider = (label, x) =>
    el("div", { class: "row" }, el("label", {}, label),
      x ? [x.provider, x.model ? " / " + x.model : "",
           x.key_set === false ? el("span", { class: "error" }, "  API key missing") : ""] : "-");
  page.replaceChildren(
    el("section", { class: "card" }, el("h2", {}, "Devices"), devices),
    el("section", { class: "card" }, el("h2", {}, "Gateway"),
      provider("Speech to text", p.asr),
      provider("Language model", p.llm),
      provider("Voice", p.tts),
      el("div", { class: "row" }, el("label", {}, "Command router"), p.router || "off (needs Home Assistant)"),
      el("div", { class: "row" }, el("label", {}, "Home Assistant"),
        s.home.enabled ? s.home.base_url : el("span", { class: "badge off" }, "off")),
      el("div", { class: "row" }, el("label", {}, "Device token"),
        s.auth_token_set ? "set" : el("span", { class: "warn" }, "not set: any device on the network can connect"))),
    el("section", { class: "card" }, el("h2", {}, "Recent warnings and errors"),
      s.logs.length
        ? el("div", { class: "log" }, s.logs.map((l) =>
            el("div", { class: l.level === "WARNING" ? "warn" : "error" },
              `${new Date(l.time * 1000).toLocaleTimeString()} ${l.level} ${l.logger}: ${l.message}`)))
        : el("p", { class: "muted" }, "Nothing since the gateway started.")));
  refreshTimer = setInterval(() => {
    if (current === "status" && !document.hidden) statusPage().catch(() => {});
  }, 10000);
}

async function reconnect(device) {
  try {
    await api("POST", `devices/${encodeURIComponent(device)}/reconnect`);
    toast("Disconnected; the device will reconnect.");
    setTimeout(() => statusPage().catch(() => {}), 1500);
  } catch (err) {
    toast(err.message, true);
  }
}

// ----------------------------------------------------------------- persona

async function personaPage() {
  render(await api("GET", "persona"));

  function render(p) {
    const style = el("select", { onchange: () => save({ style: style.value }) },
      p.styles.map((s) => el("option", { value: s, selected: s === p.style }, s)));
    const dial = (name, value) => {
      const range = el("input", { type: "range", min: 0, max: 100, value });
      const num = el("input", { type: "number", class: "num", min: 0, max: 100, value });
      range.oninput = () => (num.value = range.value);
      num.oninput = () => (range.value = num.value);
      return { range, num, row: el("div", { class: "row" }, el("label", {}, name), range, num, "%") };
    };
    const humor = dial("Humour", p.humor);
    const honesty = dial("Honesty", p.honesty);
    const language = el("select", {},
      p.languages.map((l) => el("option", { value: l, selected: l === p.language },
        l === "auto" ? "auto (answer in the language asked)" : l)));
    const text = el("input", { type: "text", class: "wide", value: "Humour setting confirmed. Brace for impact." });
    const audio = el("audio", { controls: true, class: "hidden" });

    async function save(values) {
      try {
        render(await api("PUT", "persona", values));
        toast("Saved. Applies from the next answer.");
      } catch (err) { toast(err.message, true); }
    }
    async function preview(btn) {
      btn.disabled = true;
      try {
        const r = await api("POST", "preview", { text: text.value }, true);
        audio.src = URL.createObjectURL(await r.blob());
        audio.classList.remove("hidden");
        audio.play();
      } catch (err) { toast(err.message, true); }
      btn.disabled = false;
    }

    page.replaceChildren(
      el("section", { class: "card" },
        el("h2", {}, "Persona ", p.saved ? el("span", { class: "badge" }, "saved in panel") : el("span", { class: "badge off" }, "from config.yaml")),
        el("div", { class: "row" }, el("label", {}, "Style"), style,
          el("span", { class: "muted" }, "Changing the style resets the dials to its starting point.")),
        humor.row, honesty.row,
        el("div", { class: "row" }, el("label", {}, "Language"), language),
        el("div", { class: "row" },
          el("button", { class: "btn primary", onclick: () => save({
            humor: +humor.num.value, honesty: +honesty.num.value, language: language.value }) }, "Save"),
          p.saved && el("button", { class: "btn", onclick: async () => {
            render(await api("DELETE", "persona")); toast("Back to config.yaml.");
          } }, "Reset to config.yaml"))),
      el("section", { class: "card" }, el("h2", {}, "Hear the voice"),
        el("p", { class: "muted" }, "Plays here in the browser, with the voice and effects TARS uses."),
        el("div", { class: "row" }, text,
          el("button", { class: "btn", onclick: (e) => preview(e.target) }, "Play")),
        audio));
  }
}

// ------------------------------------------------------------------ memory

async function memoryPage() {
  const m = await api("GET", "memory");
  const ids = m.devices.map((d) => d.device_id);
  const aliasRows = Object.entries(m.aliases).map(([a, t]) => ({ alias: a, target: t }));
  const transcript = el("div", { class: "transcript" });

  async function view(device) {
    const r = await api("GET", `memory/${encodeURIComponent(device)}`);
    // replaceChildren does not flatten arrays, so the rows are spread.
    const turns = r.rows.map((row) =>
      el("div", { class: "turn" },
        el("div", { class: "who" }, `${row.role}${row.tool ? " (tool call)" : ""} - ${when(row.time)}`),
        el("div", {}, row.content || (row.tool ? "[house command]" : ""))));
    transcript.replaceChildren(
      el("h2", {}, "Last turns of " + device),
      ...(turns.length ? turns : [el("p", { class: "muted" }, "Empty.")]));
  }
  async function forget(device) {
    if (!confirm(`Forget everything TARS remembers from ${device}? This cannot be undone.`)) return;
    const r = await api("DELETE", `memory/${encodeURIComponent(device)}`);
    toast(`Removed ${r.removed} rows.`);
    memoryPage();
  }

  const aliasTable = el("tbody");
  function drawAliases() {
    const pick = (value, onchange) => {
      const s = el("select", { onchange: (e) => onchange(e.target.value) },
        el("option", { value: "" }, "choose..."),
        [...new Set([...ids, value].filter(Boolean))].map((id) => el("option", { value: id, selected: id === value }, id)));
      return s;
    };
    aliasTable.replaceChildren(...aliasRows.map((r, i) =>
      el("tr", {},
        el("td", {}, pick(r.alias, (v) => (r.alias = v))),
        el("td", {}, "shares the memory of"),
        el("td", {}, pick(r.target, (v) => (r.target = v))),
        el("td", {}, el("button", { class: "btn", onclick: () => { aliasRows.splice(i, 1); drawAliases(); } }, "Remove")))));
  }
  drawAliases();

  async function saveAliases() {
    const aliases = {};
    for (const r of aliasRows) if (r.alias) aliases[r.alias] = r.target;
    try {
      await api("PUT", "aliases", { aliases });
      toast("Saved. Applies from the next connection.");
    } catch (err) { toast(err.message, true); }
  }

  page.replaceChildren(
    el("section", { class: "card" }, el("h2", {}, "Remembered conversations"),
      m.devices.length ? el("table", {},
        el("tr", {}, el("th", {}, "Device"), el("th", {}, "Rows"), el("th", {}, "Last"), el("th", {})),
        m.devices.map((d) => el("tr", {},
          el("td", {}, d.device_id, " ", d.connected ? el("span", { class: "badge" }, "connected") : ""),
          el("td", {}, d.rows),
          el("td", {}, when(d.last)),
          el("td", {},
            el("button", { class: "btn", onclick: () => view(d.device_id) }, "View"), " ",
            d.rows ? el("button", { class: "btn danger", onclick: () => forget(d.device_id) }, "Forget") : ""))))
        : el("p", { class: "muted" }, "Nothing remembered yet."),
      transcript),
    el("section", { class: "card" }, el("h2", {}, "Shared memory"),
      el("p", { class: "muted" }, "A device listed on the left carries on the conversation of the one on the right, for example a TouchDeck and a second board."),
      el("table", {}, aliasTable),
      el("div", { class: "row" },
        el("button", { class: "btn", onclick: () => { aliasRows.push({ alias: "", target: "" }); drawAliases(); } }, "Add"),
        el("button", { class: "btn primary", onclick: saveAliases }, "Save"))));
}

// ---------------------------------------------------------- home assistant

const TABLE_LABELS = {
  switches: "Switches and lights", covers: "Blinds", media: "Speakers",
  vacuums: "Vacuums", buttons: "Remote buttons", sensors: "Readings",
};

async function homePage() {
  const h = await api("GET", "home");
  const cfg = h.config;
  // Rows keep the original entry so fields the panel does not edit survive.
  const rows = [];
  for (const table of Object.keys(TABLE_LABELS)) {
    for (const [key, entry] of Object.entries(cfg[table] || {})) rows.push({ table, key, entry: { ...entry } });
  }
  const climate = cfg.climate || {};
  const enabled = el("input", { type: "checkbox", checked: cfg.enabled });
  const baseUrl = el("input", { type: "text", class: "wide", value: cfg.base_url, placeholder: "http://homeassistant.local:8123" });
  const tables = el("div");
  const picker = el("div");

  const entities = (e) => (e.entity_ids || (e.entity_id ? [e.entity_id] : [])).join(", ");
  function setEntities(e, text) {
    const list = text.split(",").map((s) => s.trim()).filter(Boolean);
    delete e.entity_id; delete e.entity_ids;
    if (list.length > 1) e.entity_ids = list; else e.entity_id = list[0] || "";
  }
  const textInput = (value, onchange, placeholder) =>
    el("input", { type: "text", value: value || "", placeholder, oninput: (ev) => onchange(ev.target.value) });

  function draw() {
    tables.replaceChildren(...Object.entries(TABLE_LABELS).map(([table, label]) => {
      const mine = rows.filter((r) => r.table === table);
      if (!mine.length) return "";
      return el("div", { class: "table-wrap" }, el("h3", {}, label),
        el("table", {},
          el("tr", {}, el("th", {}, "Name TARS uses"), el("th", {}, "Entity"), el("th", {}, "Description"),
            el("th", {}, "Also called (comma separated)"), el("th", {}, "Options"), el("th", {})),
          mine.map((r) => el("tr", {},
            el("td", {}, textInput(r.key, (v) => (r.key = v))),
            el("td", {}, textInput(entities(r.entry), (v) => setEntities(r.entry, v))),
            el("td", {}, textInput(r.entry.description, (v) => (r.entry.description = v))),
            el("td", {}, textInput((r.entry.aliases || []).join(", "),
              (v) => (r.entry.aliases = v.split(",").map((s) => s.trim()).filter(Boolean)))),
            el("td", {}, options(r)),
            el("td", {}, el("button", { class: "btn", onclick: () => { rows.splice(rows.indexOf(r), 1); draw(); } }, "Remove"))))));
    }), rows.length ? "" : el("p", { class: "muted" }, "Nothing allowed yet. Add devices from Home Assistant below."));
  }

  function options(r) {
    const flag = (name, label) => el("label", {},
      el("input", { type: "checkbox", checked: !!r.entry[name], onchange: (e) => (r.entry[name] = e.target.checked) }), " ", label);
    if (r.table === "switches" && entities(r.entry).startsWith("light.")) return [flag("brightness", "dim"), " ", flag("color", "colour")];
    if (r.table === "media") return el("label", {}, "max volume ",
      el("input", { type: "number", class: "num", min: 0, max: 1, step: 0.05, value: r.entry.max_volume ?? 1,
        oninput: (e) => (r.entry.max_volume = +e.target.value) }));
    if (r.table === "vacuums") return textInput(r.entry.battery, (v) => (r.entry.battery = v || undefined), "battery sensor");
    return "";
  }

  async function loadEntities(btn) {
    btn.disabled = true;
    try {
      const { entities: all } = await api("POST", "home/entities", { base_url: baseUrl.value });
      const search = el("input", { type: "text", class: "wide", placeholder: "Search by name or entity id" });
      const list = el("div", { class: "list" });
      const drawList = () => {
        const q = search.value.toLowerCase();
        const used = new Set(rows.flatMap((r) => entities(r.entry).split(", ")));
        list.replaceChildren(...all
          .filter((e) => !used.has(e.entity_id) && (!q || e.name.toLowerCase().includes(q) || e.entity_id.includes(q)))
          .slice(0, 200)
          .map((e) => el("div", { class: "item" },
            el("div", { class: "grow" }, e.name, " ", el("span", { class: "muted" }, e.entity_id)),
            el("span", { class: "muted" }, [e.state, e.unit].filter(Boolean).join(" ")),
            el("button", { class: "btn", onclick: () => { add(e); drawList(); } }, "Add"))));
      };
      search.oninput = drawList;
      picker.replaceChildren(el("div", { class: "row" }, search), list);
      drawList();
    } catch (err) { toast(err.message, true); }
    btn.disabled = false;
  }

  function add(e) {
    const taken = new Set(rows.map((r) => r.key).concat(Object.keys(climate)));
    let key = e.key, n = 2;
    while (taken.has(key)) key = `${e.key}_${n++}`;
    const entry = { entity_id: e.entity_id, description: e.description || e.name };
    if (e.brightness) entry.brightness = true;
    if (e.color) entry.color = true;
    rows.push({ table: e.table, key, entry });
    draw();
  }

  async function save() {
    const body = { enabled: enabled.checked, base_url: baseUrl.value.trim(), timeout: cfg.timeout, climate };
    for (const r of rows) {
      const key = r.key.trim();
      if (!key) return toast("Every device needs a name.", true);
      (body[r.table] = body[r.table] || {})[key] = r.entry;
    }
    try {
      await api("PUT", "home", body);
      toast("Saved. New conversations use it.");
      homePage();
    } catch (err) { toast(err.message, true); }
  }

  async function test(btn) {
    btn.disabled = true;
    try { toast("Home Assistant answered: " + (await api("POST", "home/test", { base_url: baseUrl.value })).message); }
    catch (err) { toast(err.message, true); }
    btn.disabled = false;
  }

  draw();
  page.replaceChildren(
    el("section", { class: "card" },
      el("h2", {}, "Connection ", h.saved ? el("span", { class: "badge" }, "saved in panel") : el("span", { class: "badge off" }, "from config.yaml")),
      el("div", { class: "row" }, el("label", {}, "Enabled"), enabled),
      el("div", { class: "row" }, el("label", {}, "Address"), baseUrl,
        el("button", { class: "btn", onclick: (e) => test(e.target) }, "Test")),
      el("div", { class: "row" }, el("label", {}, "Token"),
        h.token_set ? "HA_TOKEN is set" : el("span", { class: "warn" }, "HA_TOKEN is not set: add a long-lived access token to .env and restart")),
      h.schema_tokens != null && el("div", { class: "row" }, el("label", {}, "Router cost"),
        el("span", { class: h.schema_tokens > 3000 ? "warn" : "muted" },
          `about ${h.schema_tokens} tokens per command; keep descriptions short (see gateway/README.md)`))),
    el("section", { class: "card" }, el("h2", {}, "What TARS may control"),
      el("p", { class: "muted" }, "TARS can only touch what is listed here. The name is what he calls it; Polish or other names go in \"Also called\"."),
      tables,
      Object.keys(climate).length ? el("p", { class: "muted" }, `${Object.keys(climate).length} temperature spots from config.yaml are kept as they are.`) : "",
      el("div", { class: "row" },
        el("button", { class: "btn primary", onclick: save }, "Save"),
        h.saved && el("button", { class: "btn", onclick: async () => {
          try { await api("DELETE", "home"); toast("Back to config.yaml."); homePage(); } catch (err) { toast(err.message, true); }
        } }, "Reset to config.yaml"))),
    el("section", { class: "card" }, el("h2", {}, "Add from Home Assistant"),
      el("div", { class: "row" }, el("button", { class: "btn", onclick: (e) => loadEntities(e.target) }, "Load entities")),
      picker));
}

const PAGES = { status: statusPage, persona: personaPage, home: homePage, memory: memoryPage };

api("GET", "session").then((s) => (s.authenticated ? start() : showLogin())).catch(() => showLogin());
