/* Agent Console: choose agents → chat with all of them together, or with each one in its own channel.
   Nothing about any agent is written here: names, colours, people and suggestions come from /chat/api/setup. */
"use strict";

// ---------------------------------------------------------------- static data
const TEAM = { name: "Team chat", icon: "✨", tagline: "All your agents in one conversation" };
let ORDER = [];          // agent ids, in the order shown
let AGENTS = {};         // id -> card
let ROLE_NAMES = {};     // role -> title
let SUGGEST = {};        // role -> [[message, agent id]]
let ROLE_COLORS = {};    // role -> colour of the avatar
let ROLE_AGENT = {};     // role -> the agent they usually talk to
let CHANNEL_ROLES = {};  // agent id (or "all") -> roles listed first in "You are"
let PEOPLE_ORDER = [];   // roles, in the order people are listed
let APPROVER_ROLES = []; // who may approve
let OUTSIDE_ROLES = [];  // people outside the company, e.g. customers and leads
const KIND_ICON = { pdf: "📄", image: "📷", audio: "🎤", json: "🗂" };

// ---------------------------------------------------------------- state
const S = {
  setup: null, people: [], byId: {}, enabled: [], channel: "all", persona: {}, view: "everyone",
  feed: [], ids: new Set(), lastId: 0, seen: JSON.parse(sessionStorage.getItem("console.seen") || "{}"),
  staged: null, recording: null, samples: [], desk: null, busy: false, pollTimer: null, deskTimer: null,
  deskOpen: true, sources: null, sourceTab: "",
};

// ---------------------------------------------------------------- this company's words, cards and suggestions
function useBusiness(b) {
  if (!b) return;
  AGENTS = b.cards;
  ROLE_NAMES = b.roles;
  SUGGEST = b.chips;
  ({ order: ORDER, role_colors: ROLE_COLORS, role_agent: ROLE_AGENT, channel_roles: CHANNEL_ROLES, people_order: PEOPLE_ORDER, approvers: APPROVER_ROLES, outside: OUTSIDE_ROLES } = b);
  for (const id of ORDER) document.documentElement.style.setProperty(`--c-${id}`, AGENTS[id].color);
}

// ---------------------------------------------------------------- helpers
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const color = (agent) => `var(--c-${agent || "all"})`;
const isPerson = (ch) => typeof ch === "string" && ch.startsWith("p:");
const personOf = (ch) => (isPerson(ch) ? S.byId[Number(ch.slice(2))] : null);
const meta = (ch) => {
  const p = personOf(ch);
  if (p) return { name: p.name, icon: initials(p.name), tagline: roleName(p.role), person: p };
  return (ch === "all" ? TEAM : AGENTS[ch]) || { name: ch || "?", icon: "•" };
};
const chColor = (ch) => (isPerson(ch) ? ROLE_COLORS[personOf(ch)?.role] || "#64748b" : color(ch));
const roleName = (r) => ROLE_NAMES[r] || r || "";
const initials = (name) => (name || "?").replace(/\(.*\)/, "").trim().split(/\s+/).map((w) => w[0]).slice(0, 2).join("").toUpperCase();
const avatar = (p) => `<span class="avatar" style="background:${ROLE_COLORS[p?.role] || "#64748b"}">${esc(initials(p?.name))}</span>`;
const hhmm = (iso) => (iso ? iso.slice(11, 16) : "");
const via = (m) => (m.email ? `<span title="by email">✉️ </span>` : "");

async function api(path, opts = {}) {
  const isForm = opts.body instanceof FormData;
  const init = { ...opts };
  if (opts.body !== undefined && !isForm) {
    init.body = JSON.stringify(opts.body);
    init.headers = { "content-type": "application/json" };
  }
  const r = await fetch(path, init);
  if (!r.ok) {
    let msg = r.statusText;
    try { const j = await r.json(); msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new Error(msg || `HTTP ${r.status}`);
  }
  return r.json();
}

function toast(text, kind = "") {
  const t = document.createElement("div");
  t.className = `toast ${kind}`;
  t.textContent = text;
  $("toasts").appendChild(t);
  setTimeout(() => t.remove(), kind === "err" || kind === "warn" ? 6500 : 3800);
}

// WhatsApp-style text: *bold*, _italic_, ~strike~, line breaks, links.
function fmtText(s) {
  let h = esc(s);
  h = h.replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,!?:;]|$)/g, "$1<b>$2</b>");
  h = h.replace(/(^|[\s(])_([^_\n]+)_(?=[\s).,!?:;]|$)/g, "$1<i>$2</i>");
  h = h.replace(/(^|\s)~([^~\n]+)~(?=\s|$)/g, "$1<s>$2</s>");
  h = h.replace(/\bhttps?:\/\/[^\s<]*[^\s<.,;:!?)]/g, (u) => `<a href="${u}" target="_blank" rel="noopener">${u}</a>`);
  return h.replace(/\n/g, "<br>");
}

function me() {
  const p = personOf(S.channel);
  if (p) return p;
  const id = S.persona[S.channel];
  return S.byId[id] || S.people[0];
}

// ---------------------------------------------------------------- 1. setup
async function boot() {
  try {
    S.setup = await api("/chat/api/setup");
  } catch (e) {
    document.body.innerHTML = `<p style="padding:40px">Could not reach the server: ${esc(e.message)}</p>`;
    return;
  }
  if (sessionStorage.getItem("console.server") !== String(S.setup.client.id)) {  // the server was restarted: its chats are new
    forgetPlace();
    sessionStorage.setItem("console.server", S.setup.client.id);
  }
  useBusiness(S.setup.business);
  if (sessionStorage.getItem("console.started") && S.setup.agents.some((a) => a.enabled)) {
    await enterApp();
  } else {
    showSetup();
  }
}

function enginesHTML(e) {
  const items = [
    ["Messages read by", e.model, !e.model.startsWith("offline")],
    ["Voice notes", e.speech === "off" ? "not transcribed" : e.speech, e.speech !== "off"],
    ["Photos & scans", e.ocr === "off" ? "not read" : `OCR: ${e.ocr}`, e.ocr !== "off"],
    ["WhatsApp", e.whatsapp, true],
  ];
  return items.map(([k, v, on]) => `<span class="engine ${on ? "" : "off"}"><span class="dot"></span><span class="muted">${esc(k)}</span> ${esc(v)}</span>`).join("");
}

function showSetup() {
  stopPolling();
  $("app").hidden = true;
  $("setup").hidden = false;
  const st = S.setup;
  useBusiness(st.business);
  $("setup-company").textContent = st.client.name;
  $("engines").innerHTML = enginesHTML(st.engines);
  const sel = new Set(st.agents.filter((a) => a.enabled).map((a) => a.id));
  const shadow = Object.fromEntries(st.agents.map((a) => [a.id, a.shadow_mode]));
  const grid = $("agent-grid");

  const render = () => {
    grid.innerHTML = ORDER.map((id) => {
      const a = AGENTS[id];
      return `<div class="agent-card ${sel.has(id) ? "on" : ""}" data-agent="${id}" style="--ac:${color(id)}" tabindex="0" role="checkbox" aria-checked="${sel.has(id)}">
        <div class="top"><div class="ico">${a.icon}</div>
          <div><div class="name">${esc(a.name)}</div><div class="tag">${esc(a.tagline)}</div></div>
          <div class="tick">${sel.has(id) ? "✓" : ""}</div></div>
        <p class="pitch">${esc(a.pitch)}</p>
        <ul>${a.does.map((d) => `<li>${esc(d)}</li>`).join("")}</ul>
        <div class="row"><span class="lbl">Who talks to it</span>${a.users.map((r) => `<span class="pill">${esc(roleName(r))}</span>`).join("")}</div>
        <div class="row"><span class="lbl">Try sending</span>${a.files.map((f) => `<span class="pill">${esc(f)}</span>`).join("")}</div>
        ${a.outside ? `<label class="shadow" data-stop><span class="switch"><input type="checkbox" data-shadow="${id}" ${shadow[id] ? "checked" : ""}><span></span></span>
          Shadow mode: hold every message to ${esc(a.outside)} for approval</label>` : ""}
      </div>`;
    }).join("");
    const n = sel.size;
    $("setup-go").disabled = n === 0;
    $("setup-go").textContent = n === 0 ? "Choose at least one agent" : `Start with ${n === ORDER.length ? `all ${ORDER.length} agents` : n === 1 ? "1 agent" : `${n} agents`} →`;
  };
  render();

  grid.onclick = (e) => {
    if (e.target.closest("[data-stop]")) return;
    const card = e.target.closest(".agent-card");
    if (!card) return;
    const id = card.dataset.agent;
    sel.has(id) ? sel.delete(id) : sel.add(id);
    render();
  };
  grid.onkeydown = (e) => { if ((e.key === " " || e.key === "Enter") && e.target.classList.contains("agent-card")) { e.preventDefault(); e.target.click(); } };
  grid.onchange = (e) => { const id = e.target.dataset.shadow; if (id) shadow[id] = e.target.checked; };
  $("setup-reset").onchange = render;
  $("presets").innerHTML = `<span class="muted">Quick pick:</span>` + [...st.business.presets, { name: "Clear", agents: [] }]
    .map((p, i) => `<button data-preset="${i}">${esc(p.name)}</button>`).join("");
  $("presets").onclick = (e) => {
    const p = e.target.dataset.preset;
    if (!p) return;
    sel.clear();
    (st.business.presets[p]?.agents || []).forEach((a) => sel.add(a));
    render();
  };
  $("setup-go").onclick = async () => {
    const btn = $("setup-go");
    btn.disabled = true;
    btn.textContent = "Starting…";
    try {
      S.setup = await api("/chat/api/setup", { method: "POST", body: { agents: ORDER.filter((a) => sel.has(a)), shadow, reset: $("setup-reset").checked } });
      if ($("setup-reset").checked) forgetPlace();
      $("setup-reset").checked = false;
      sessionStorage.setItem("console.started", "1");
      await enterApp();
    } catch (e) {
      toast(e.message, "err");
      render();
    }
  };
}

// ---------------------------------------------------------------- 2. workspace
function forgetPlace() {  // another company has other people and messages
  S.seen = {}; S.persona = {}; S.channel = "all";
  for (const k of ["console.seen", "console.persona", "console.channel"]) sessionStorage.removeItem(k);
}

async function enterApp() {
  $("setup").hidden = true;
  $("app").hidden = false;
  S.enabled = S.setup.agents.filter((a) => a.enabled).map((a) => a.id);
  S.paused = Object.fromEntries(S.setup.agents.map((a) => [a.id, a.paused]));
  const st = await api("/chat/api/state");
  useBusiness(st.business);
  S.people = st.people;
  S.byId = Object.fromEntries(st.people.map((p) => [p.id, p]));
  S.persona = JSON.parse(sessionStorage.getItem("console.persona") || "{}");
  S.channel = sessionStorage.getItem("console.channel") || S.channel;
  for (const k of Object.keys(S.persona)) if (!S.byId[S.persona[k]]) delete S.persona[k];
  $("company").textContent = `${st.client.name} · ${S.enabled.length} agent${S.enabled.length > 1 ? "s" : ""} on`;
  const e = S.setup.engines;
  $("engine-line").innerHTML = `Model: ${esc(e.model)}<br>Voice: ${esc(e.speech)} · OCR: ${esc(e.ocr)}`;
  setClock(st.clock);
  const f = await api("/chat/api/feed?limit=600");
  S.feed = [];
  S.ids = new Set();
  addMessages(f.messages);
  S.lastId = f.last_id;
  if (S.channel !== "all" && !S.enabled.includes(S.channel) && !personOf(S.channel)) S.channel = "all";
  loadSamples();
  openChannel(S.channel);
  startPolling();
}

function setClock(iso) {
  if (!iso) return;
  const d = new Date(iso);
  $("clock-label").textContent = d.toLocaleString("en-IN", { weekday: "short", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false });
}

function addMessages(list) {
  let added = 0;
  for (const m of list) {
    if (S.ids.has(m.id)) {
      const i = S.feed.findIndex((x) => x.id === m.id);
      if (i >= 0) S.feed[i] = m;
      continue;
    }
    S.ids.add(m.id);
    S.feed.push(m);
    added++;
  }
  if (added) S.feed.sort((a, b) => a.id - b.id);
  return added;
}

const inChannel = (m, ch) => ch === "all" || (isPerson(ch) ? m.who.id === Number(ch.slice(2)) : m.agent === ch);

// ---- channels (left)
function renderChannels() {
  const unread = (ch) => S.feed.filter((m) => inChannel(m, ch) && m.dir === "out" && m.id > (S.seen[ch] || 0)).length;
  const last = (ch) => [...S.feed].reverse().find((m) => inChannel(m, ch));
  const row = (ch) => {
    const a = meta(ch);
    const l = last(ch);
    const u = ch === S.channel ? 0 : unread(ch);
    const line = l ? `${l.dir === "in" ? esc(l.who.name.replace(/ \(.*\)/, "")) + ": " : "→ " + esc((l.who.name || "").replace(/ \(.*\)/, "")) + ": "}${esc((l.body || (l.media_type ? `[${l.media_type}]` : "")).slice(0, 60))}` : esc(a.tagline);
    return `<button class="channel ${ch === S.channel && !onPage() ? "on" : ""}" data-ch="${ch}" style="--ac:${color(ch)}">
      <span class="ico">${a.icon}</span>
      <span class="txt"><span class="nm">${esc(a.name)}${S.paused?.[ch] ? ' <span class="state-tag">paused</span>' : ""}</span><span class="ln">${line}</span></span>
      ${u ? `<span class="badge">${u > 99 ? "99+" : u}</span>` : ""}</button>`;
  };
  const personRow = (p) => {
    const ch = `p:${p.id}`;
    const l = last(ch);
    const u = ch === S.channel ? 0 : unread(ch);
    const line = l ? `${l.dir === "in" ? "You: " : (AGENTS[l.agent]?.icon || "•") + " "}${esc((l.body || (l.media_type ? `[${l.media_type}]` : "")).slice(0, 60))}`
      : `${esc(roleName(p.role))} · no messages yet`;
    const off = !S.enabled.includes(ROLE_AGENT[p.role]);
    return `<button class="channel person ${ch === S.channel && !onPage() ? "on" : ""}" data-ch="${ch}" style="--ac:${chColor(ch)}" title="${esc(p.name)}: ${esc(roleName(p.role))}${off ? " (their usual agent is off)" : ""}">
      ${avatar(p)}<span class="txt"><span class="nm">${esc(p.name.replace(/ \(.*\)/, ""))} <span class="role-tag">${esc(roleName(p.role))}</span></span><span class="ln">${line}</span></span>
      ${u ? `<span class="badge">${u > 99 ? "99+" : u}</span>` : ""}</button>`;
  };
  const staff = S.people.filter((p) => !OUTSIDE_ROLES.includes(p.role)).sort((a, b) => PEOPLE_ORDER.indexOf(a.role) - PEOPLE_ORDER.indexOf(b.role) || a.id - b.id);
  S.groupsOpen ||= {};
  const group = (r) => {
    const list = S.people.filter((p) => p.role === r);
    const open = S.groupsOpen[r] || (isPerson(S.channel) && personOf(S.channel)?.role === r);
    return list.length ? `<details class="ch-group" data-role="${r}" ${open ? "open" : ""}><summary class="ch-label">${esc(roleName(r))}s (${list.length})</summary>${list.map(personRow).join("")}</details>` : "";
  };
  $("channels").innerHTML = row("all") + (AGENTS.enquiry ? `<button class="channel ${onSources() ? "on" : ""}" data-sources style="--ac:${color("enquiry")}">
      <span class="ico">🔌</span><span class="txt"><span class="nm">Lead sources</span><span class="ln">IndiaMART · Telegram · Forms</span></span></button>` : "")
    + (AGENTS.collection ? `<button class="channel ${onBilling() ? "on" : ""}" data-billing style="--ac:${color("collection")}">
      <span class="ico">📊</span><span class="txt"><span class="nm">Billing data</span><span class="ln">Excel · invoice PDFs</span></span></button>` : "") + `<div class="ch-label">Agents · one channel each</div>` + S.enabled.map(row).join("")
    + `<div class="ch-label">People · each one's own WhatsApp</div>` + staff.map(personRow).join("")
    + OUTSIDE_ROLES.map(group).join("")
    + (S.enabled.length < ORDER.length ? `<div class="ch-label">Switched off</div>` + ORDER.filter((a) => !S.enabled.includes(a))
      .map((a) => `<div class="channel" style="--ac:${color(a)};opacity:.45;cursor:default"><span class="ico">${AGENTS[a].icon}</span><span class="txt"><span class="nm">${esc(AGENTS[a].name)}</span><span class="ln">off · turn on with Change agents</span></span></div>`).join("") : "");
  $("channels").querySelectorAll("details").forEach((g) => {
    g.ontoggle = () => { S.groupsOpen[g.dataset.role] = g.open; };
  });
}
$("channels").onclick = (e) => { if (e.target.closest("[data-sources]")) { openSources(); return; } if (e.target.closest("[data-billing]")) { openBilling(); return; } const b = e.target.closest("[data-ch]"); if (b) openChannel(b.dataset.ch); };

function openChannel(ch) {
  $("sources").hidden = true;
  $("billing").hidden = true;
  $("app").classList.remove("on-sources");
  S.channel = ch;
  sessionStorage.setItem("console.channel", ch);
  const person = personOf(ch);
  if (person) {
    const ag = AGENTS[ROLE_AGENT[person.role]];
    $("chat-icon").innerHTML = avatar(person);
    $("chat-icon").classList.add("is-person");
    document.querySelector(".chat").style.setProperty("--ac", chColor(ch));
    $("chat-name").textContent = person.name;
    $("chat-sub").textContent = `${roleName(person.role)} · ${person.phone ? "+" + person.phone.replace(/^91(\d{5})(\d{5})$/, "91 $1 $2") : "Telegram"} · usually talks to ${ag ? ag.icon + " " + ag.name : "the agents"}`
      + (ag && !S.enabled.includes(ROLE_AGENT[person.role]) ? " (switched off)" : "");
    $("view-seg").hidden = true;
    document.querySelector(".chat").classList.add("phone");
    markSeen(ch);
    renderChannels();
    renderPersona();
    renderFeed(true);
    loadDesk();
    $("input").focus();
    return;
  }
  $("chat-icon").classList.remove("is-person");
  $("view-seg").hidden = false;
  document.querySelector(".chat").classList.remove("phone");
  if (!S.persona[ch]) {
    const want = (CHANNEL_ROLES[ch] || [])[0];
    const p = S.people.find((x) => x.role === want) || S.people[0];
    S.persona[ch] = p.id;
  }
  const a = meta(ch);
  $("chat-icon").textContent = a.icon;
  document.querySelector(".chat").style.setProperty("--ac", color(ch));
  $("chat-icon").style.setProperty("--ac", color(ch));
  $("chat-name").textContent = a.name;
  $("chat-sub").textContent = ch === "all"
    ? `${S.enabled.map((x) => AGENTS[x].name).join(" · ")}: the right agent answers each message`
    : a.pitch || `${a.tagline} · everything this agent hears and sends`;
  markSeen(ch);
  renderChannels();
  renderPersona();
  renderFeed(true);
  loadDesk();
  $("input").focus();
}

function markSeen(ch) {
  S.seen[ch] = S.lastId;
  sessionStorage.setItem("console.seen", JSON.stringify(S.seen));
}

// ---- persona ("You are")
function renderPersona() {
  const p = me();
  $("persona-btn").innerHTML = `${avatar(p)}<b>${esc(p.name)}</b><span class="muted">${esc(roleName(p.role))}</span> ▾`;
  $("persona-label").textContent = isPerson(S.channel) ? "Sending as" : "You are";
  $("persona-btn").title = isPerson(S.channel) ? "Switch to another person's chat" : "Choose who you are in this chat";
  renderChips();
  sessionStorage.setItem("console.persona", JSON.stringify(S.persona));
}

function setPersona(id, quiet) {
  if (!S.byId[id]) return;
  const changed = S.persona[S.channel] !== id;
  S.persona[S.channel] = id;
  renderPersona();
  if (changed) {
    renderFeed(true);
    if (!quiet) toast(`You are now ${S.byId[id].name}`);
  }
}

$("persona-btn").onclick = (e) => {
  e.stopPropagation();
  const menu = $("persona-menu");
  if (!menu.hidden) { menu.hidden = true; return; }
  const roles = CHANNEL_ROLES[S.channel] || [personOf(S.channel)?.role];
  const usual = S.people.filter((p) => roles.includes(p.role)).sort((a, b) => roles.indexOf(a.role) - roles.indexOf(b.role));
  const others = S.people.filter((p) => !roles.includes(p.role));
  const opt = (p) => `<button class="opt ${p.id === me().id ? "on" : ""}" data-pid="${p.id}">${avatar(p)}
      <span><div>${esc(p.name)}</div><div class="sub">${esc(roleName(p.role))}${p.opted_out ? " · opted out" : ""}</div></span></button>`;
  menu.innerHTML = isPerson(S.channel) ? `<div class="grp">Open another person's chat</div>${[...S.people].sort((a, b) => PEOPLE_ORDER.indexOf(a.role) - PEOPLE_ORDER.indexOf(b.role)).map(opt).join("")}` : `<div class="grp">Usually talks to ${esc(meta(S.channel).name)}</div>${usual.map(opt).join("")}
    <div class="grp">Everyone else</div>${others.map(opt).join("")}
    <div class="grp hint">Tip: each person also has their own chat in the left list.</div>`;
  placeMenu(menu, $("persona-btn"));
};
$("persona-menu").onclick = (e) => {
  const b = e.target.closest("[data-pid]");
  if (!b) return;
  $("persona-menu").hidden = true;
  if (isPerson(S.channel)) openChannel(`p:${b.dataset.pid}`);
  else setPersona(Number(b.dataset.pid));
};

function placeMenu(menu, anchor) {
  menu.hidden = false;
  const r = anchor.getBoundingClientRect();
  const h = menu.offsetHeight;
  const w = menu.offsetWidth;
  menu.style.left = `${Math.max(8, Math.min(r.left, innerWidth - w - 8))}px`;
  menu.style.top = r.top - h - 6 > 8 ? `${r.top - h - 6}px` : `${r.bottom + 6}px`;
}
document.addEventListener("click", (e) => {
  for (const id of ["persona-menu", "attach-menu"]) if (!$(id).hidden && !e.target.closest(`#${id}`)) $(id).hidden = true;
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { $("persona-menu").hidden = true; $("attach-menu").hidden = true; closeDrawer(); $("lightbox").hidden = true; }
});

// ---- suggestion chips
function renderChips() {
  const p = me();
  const wide = S.channel === "all" || isPerson(S.channel);
  const list = (SUGGEST[p.role] || []).filter(([, a]) => S.enabled.includes(a) && (wide || a === S.channel));
  const files = S.samples.filter((s) => s.available && s.role === p.role && S.enabled.includes(s.agent) && (wide || s.agent === S.channel));
  $("chips").innerHTML = list.map(([t]) => t).map((t) => `<button class="chip" data-say="${esc(t)}">${esc(t)}</button>`).join("")
    + files.map((s) => `<button class="chip file" data-sample="${s.id}" title="${esc(s.hint)}">${KIND_ICON[s.kind] || "📎"} ${esc(s.label.replace(/^🎤 /, ""))}</button>`).join("");
}
$("chips").onclick = (e) => {
  const c = e.target.closest(".chip");
  if (!c) return;
  if (c.dataset.sample) useSample(c.dataset.sample);
  else send(c.dataset.say);
};

// ---------------------------------------------------------------- the feed
function routeLine(m) {
  if (!m.agent) return m.who.role ? "" : `<div class="route"><span class="off">Unknown number: stored, no agent answered</span></div>`;
  const a = AGENTS[m.agent];
  const off = !S.enabled.includes(m.agent);
  return `<div class="route" style="--ac:${color(m.agent)}"><span>→</span><span class="agent-chip">${a.icon} ${esc(a.name)}</span>`
    + (m.intent ? `<span class="muted">understood as <b>${esc(String(m.intent).replace(/_/g, " "))}</b></span>` : "")
    + (off ? `<span class="off">· switched off, nothing sent</span>` : "") + `</div>`;
}

function mediaHTML(m) {
  if (!m.media_type) return "";
  const src = `/chat/api/media/${m.id}`;
  if (!m.media) return `<div class="muted" style="font-size:12px">${m.media_type === "image" ? "📷 photo" : m.media_type === "audio" ? "🎤 voice note" : "📎 file"} (no file)</div>`;
  if (m.media_type === "image") return `<img class="media-img" src="${src}" alt="photo" loading="lazy" data-zoom="${src}">`;
  if (m.media_type === "audio") return `<audio controls preload="metadata" src="${src}"></audio>${m.dir === "in" && m.body ? '<div class="transcript">TRANSCRIPT</div>' : ""}`;
  return `<a class="media-file" href="${src}" target="_blank" rel="noopener">📄 <span>${esc(m.file || "document")}</span></a>`;
}

function statusHTML(m) {
  if (m.dir !== "out" || m.status === "sent") return "";
  const t = { held: "⏸ held for approval", blocked: "⛔ not sent (agent off or paused, or contact opted out)",
              rejected: "✕ rejected, not sent", failed: "⚠ not delivered" }[m.status] || m.status;
  return `<span class="status ${m.status}">${t}</span>`;
}

function approveRow(m) {
  return m.status === "held" && m.approval_id
    ? `<div class="approve-row"><button class="ok" data-approve="${m.approval_id}" data-ok="1">✓ Approve &amp; send</button><button data-edit="${m.approval_id}">✎ Edit</button><button class="no" data-approve="${m.approval_id}" data-ok="0">✕ Reject</button></div>` : "";
}

function msgHTML(m, myId) {
  const p = m.who;
  if (m.dir === "in") {
    const mine = p.id === myId;
    return `<div class="msg ${mine ? "mine" : "theirs"}" data-id="${m.id}">
      <div class="bubble">${mine ? "" : `<div class="who" style="color:${ROLE_COLORS[p.role] || "#374151"}">${esc(p.name)} <span class="role">${esc(roleName(p.role))}</span></div>`}
        ${mediaHTML(m)}${m.body ? `<div class="body">${fmtText(m.body)}</div>` : ""}
        <div class="meta">${via(m)}${hhmm(m.at)}</div></div>${routeLine(m)}</div>`;
  }
  const a = AGENTS[m.agent] || { name: m.agent || "System", icon: "•" };
  if (p.id === myId) {
    return `<div class="msg theirs agent" data-id="${m.id}" style="--ac:${color(m.agent)}">
      <div class="bubble"><div class="who">${a.icon} ${esc(a.name)}</div>
        ${mediaHTML(m)}<div class="body">${fmtText(m.body)}</div>
        <div class="meta">${statusHTML(m)}<button class="speak" data-speak="${m.id}" title="Read aloud">🔊</button>${via(m)}${hhmm(m.at)}</div>
        ${approveRow(m)}</div></div>`;
  }
  return `<div class="relay" data-id="${m.id}" style="--ac:${color(m.agent)}">
    <div class="hdr"><b>${a.icon} ${esc(a.name)}</b> → ${avatar(p)} <span>${esc(p.name)}</span><span class="muted">${esc(roleName(p.role))}</span>
      ${statusHTML(m)}<span class="muted" style="margin-left:auto">${via(m)}${hhmm(m.at)}</span></div>
    ${mediaHTML(m)}<div class="text" data-expand>${fmtText(m.body)}</div>
    <div class="acts">${p.id ? `<button data-open="${p.id}" title="Open ${esc(p.name)}'s own chat and answer from there">💬 Reply in ${esc(p.name.replace(/ \(.*\)/, ""))}'s chat</button><button data-as="${p.id}" title="Answer from this chat as ${esc(p.name)}">↩ Reply here</button>` : ""}
      ${m.status === "held" && m.approval_id ? `<button class="ok" data-approve="${m.approval_id}" data-ok="1">✓ Approve &amp; send</button><button data-edit="${m.approval_id}">✎ Edit</button><button class="no" data-approve="${m.approval_id}" data-ok="0">✕ Reject</button>` : ""}</div></div>`;
}

function emptyFeedHTML() {
  const ch = S.channel;
  const person = personOf(ch);
  if (person) {
    const ag = AGENTS[ROLE_AGENT[person.role]];
    return `<div class="empty-feed"><h3>${avatar(person)} ${esc(person.name)}</h3>
      <p>This is ${esc(person.name.replace(/ \(.*\)/, ""))}'s own WhatsApp with the company number. Everything the agents send them lands here, and what you type here is sent as them.</p>
      <p class="muted">Usually handled by ${ag ? `${ag.icon} ${esc(ag.name)}` : "the agents"}. Try one of these:</p><div class="chips">${$("chips").innerHTML}</div></div>`;
  }
  const a = meta(ch);
  const p = me();
  const tips = ch === "all"
    ? ["Pick who you are below, then type, record a 🎤 voice note or attach a 📎 photo or PDF.",
       "Each message goes to the agent that handles it, exactly as it will on WhatsApp. Messages agents send to other people show up here too; use “Reply as …” to answer as that person."]
    : [a.pitch, `Everything ${a.name} hears and sends appears here. Who usually writes to it: ${AGENTS[ch].users.map(roleName).join(", ")}.`];
  return `<div class="empty-feed"><h3>${a.icon} ${esc(a.name)}</h3>${tips.map((t) => `<p>${esc(t)}</p>`).join("")}
    <p class="muted">You are <b>${esc(p.name)}</b>. Try one of these:</p><div class="chips">${$("chips").innerHTML}</div></div>`;
}

function renderFeed(forceBottom) {
  const feed = $("feed");
  const nearBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 120;
  const myId = me().id;
  let list = S.feed.filter((m) => inChannel(m, S.channel));
  if (S.view === "me") list = list.filter((m) => m.who.id === myId);
  if (!list.length) {
    feed.innerHTML = emptyFeedHTML();
    return;
  }
  let day = "";
  const out = [];
  for (const m of list.slice(-500)) {
    const d = m.at.slice(0, 10);
    if (d !== day) {
      day = d;
      out.push(`<div class="day">${new Date(d + "T00:00").toLocaleDateString("en-IN", { weekday: "long", day: "numeric", month: "long" })}</div>`);
    }
    out.push(msgHTML(m, myId));
  }
  if (S.busy) out.push(typingHTML());
  feed.innerHTML = out.join("");
  if (forceBottom || nearBottom) { feed.scrollTop = feed.scrollHeight; S.scrolledAt = Date.now(); }
}

function typingHTML() {
  const voice = S.busy === "audio";
  return `<div class="typing" id="typing"><span class="dots"><span></span><span></span><span></span></span>${voice ? "Transcribing the voice note…" : S.busy === "file" ? "Reading the file…" : "Agents are reading…"}</div>`;
}

$("feed").onclick = async (e) => {
  const t = e.target;
  const zoom = t.closest("[data-zoom]");
  if (zoom) { $("lightbox").querySelector("img").src = zoom.dataset.zoom; $("lightbox").hidden = false; return; }
  const ex = t.closest("[data-expand]");
  if (ex) { ex.classList.toggle("open"); return; }
  const op = t.closest("[data-open]");
  if (op) { openChannel(`p:${op.dataset.open}`); return; }
  const as = t.closest("[data-as]");
  if (as) { setPersona(Number(as.dataset.as)); $("input").focus(); return; }
  const ap = t.closest("[data-approve]");
  if (ap) { decide(Number(ap.dataset.approve), ap.dataset.ok === "1"); return; }
  const ed = t.closest("[data-edit]");
  if (ed) { editDraft(Number(ed.dataset.edit)); return; }
  const sp = t.closest("[data-speak]");
  if (sp) { speak(S.feed.find((m) => m.id === Number(sp.dataset.speak))?.body || ""); return; }
  const say = t.closest("[data-say]");
  if (say) { send(say.dataset.say); return; }
  const smp = t.closest("[data-sample]");
  if (smp) useSample(smp.dataset.sample);
};
$("lightbox").onclick = () => { $("lightbox").hidden = true; };
// images load after the feed is drawn: keep the newest message in view
$("feed").addEventListener("load", (e) => {
  if (e.target.tagName !== "IMG") return;
  const f = $("feed");
  if (Date.now() - (S.scrolledAt || 0) < 3000 || f.scrollHeight - f.scrollTop - f.clientHeight < 400) f.scrollTop = f.scrollHeight;
}, true);

$("view-seg").onclick = (e) => {
  const b = e.target.closest("[data-view]");
  if (!b) return;
  S.view = b.dataset.view;
  for (const x of $("view-seg").children) x.classList.toggle("on", x === b);
  renderFeed(true);
};

function speak(text) {
  if (!("speechSynthesis" in window) || !text) return;
  speechSynthesis.cancel();
  const clean = text.replace(/[*_~]/g, "").replace(/₹/g, "rupees ");
  const u = new SpeechSynthesisUtterance(clean);
  u.lang = /[ऀ-ॿ]/.test(clean) ? "hi-IN" : "en-IN";
  const v = speechSynthesis.getVoices().find((x) => x.lang === u.lang);
  if (v) u.voice = v;
  speechSynthesis.speak(u);
}

// ---------------------------------------------------------------- polling
// A tab left open keeps its old script and company: reload it when the server has a newer page or another company is open.
function outOfDate(f) {
  if (!f.page || (f.page === PAGE_VERSION && f.company === S.setup.client.id)) return false;
  if ($("input").value.trim() || S.staged || S.recording || typingKey()) return false;  // not while something is being written
  if (f.company !== S.setup.client.id) forgetPlace();
  if (sessionStorage.getItem("console.reloaded") === f.page + f.company) return false;  // once is enough
  sessionStorage.setItem("console.reloaded", f.page + f.company);
  location.reload();
  return true;
}

async function poll(force) {
  try {
    const f = await api(`/chat/api/feed?after=${S.lastId}&limit=500`);
    if (outOfDate(f)) return;
    if (f.people > Math.max(...S.people.map((p) => p.id))) {  // a new lead came in
      S.people = (await api("/chat/api/state")).people;
      S.byId = Object.fromEntries(S.people.map((p) => [p.id, p]));
      renderPersona();
    }
    const added = addMessages(f.messages);
    S.lastId = Math.max(S.lastId, f.last_id);
    // held messages approved or rejected elsewhere: refresh their bubbles
    const heldNow = new Set(f.held);
    const failed = new Set(f.failed || []);  // not delivered to Telegram
    const stale = S.feed.filter((m) => (m.status === "held" && !heldNow.has(m.id)) || (m.status === "sent" && failed.has(m.id))).map((m) => m.id);
    if (stale.length) addMessages(await api(`/chat/api/messages?ids=${stale.join(",")}`));
    if (onSources()) loadSources();
    if (onBilling() && !S.billingBusy) loadBilling();
    if (added || stale.length || force) {
      markSeen(S.channel);
      renderChannels();
      renderFeed(force);
      loadDesk();
    }
  } catch { /* server restarting: try again next tick */ }
}
function startPolling() {
  stopPolling();
  S.pollTimer = setInterval(() => { if (!S.busy) poll(false); }, 4000);
  S.deskTimer = setInterval(loadDesk, 20000);
}
function stopPolling() { clearInterval(S.pollTimer); clearInterval(S.deskTimer); }

// ---------------------------------------------------------------- sending
async function send(textOverride) {
  if (S.busy) return;
  const input = $("input");
  const text = (textOverride ?? input.value).trim();
  const st = S.staged;
  if (st?.uploading) { toast("Still uploading…"); return; }
  if (!text && !st) return;
  const p = me();
  if (textOverride === undefined) input.value = "";
  autosize();
  clearStaged();
  S.busy = st ? (st.media_type === "audio" ? "audio" : "file") : "text";
  renderFeed(true);
  try {
    const r = await api("/chat/api/send", { method: "POST", body: { contact_id: p.id, agent: AGENTS[S.channel] ? S.channel : null, text, media_type: st?.media_type || null, media_url: st?.media_url || null } });
    if (r.off_agent) toast(`That message is for ${AGENTS[r.off_agent].name}, which is switched off, so nothing was sent. Turn it on with “Change agents”.`, "warn");
    else if (st?.media_type === "audio" && !r.heard && S.setup.engines.speech === "off") toast("Voice notes aren't transcribed (no speech engine), so the agent got the audio without words.", "warn");
    else if (r.note) toast(r.note);
    else if (!r.agent) toast("No agent answered (unknown number or opted out).", "warn");
    else if (r.agent === "opted_out") toast(`${p.name} has opted out, so no agent replies.`, "warn");
  } catch (e) {
    toast(e.message, "err");
    if (textOverride === undefined && text) input.value = text;
  } finally {
    S.busy = false;
    await poll(true);
    loadSamples();
  }
}

// the owner's own words instead of the draft
function editDraft(approvalId) {
  const m = S.feed.find((x) => x.approval_id === approvalId);
  if (!m) return;
  $("drawer").innerHTML = `<h3>Edit the reply to ${esc(m.who.name)}</h3>
    <textarea id="edit-text" class="edit-text" rows="8">${esc(m.body)}</textarea>
    <p class="muted" style="font-size:12.5px">Your text is sent as written. What the agent saves (a promise, a complaint…) stays the same.</p>
    <button class="primary" id="edit-send">Send</button> <button id="edit-cancel">Cancel</button>`;
  $("drawer").hidden = false;
  $("drawer-back").hidden = false;
  $("edit-text").focus();
  $("edit-cancel").onclick = closeDrawer;
  $("edit-send").onclick = async () => {
    const text = $("edit-text").value.trim();
    if (!text) { toast("Write something first", "warn"); return; }
    closeDrawer();
    await decide(approvalId, true, text);
  };
}

async function decide(approvalId, approve, text) {
  const p = me();
  const who = APPROVER_ROLES.includes(p.role) ? p : S.people.find((x) => APPROVER_ROLES.includes(x.role));
  if (!who) { toast("Nobody in PEOPLE may approve: set approves to True for a role in agents.py", "err"); return; }
  try {
    const d = await api(`/chat/api/approvals/${approvalId}`, { method: "POST", body: { as_contact_id: who.id, approve, text } });
    toast(d.message || (approve ? "Approved" : "Rejected"), approve ? "ok" : "");
  } catch (e) {
    toast(e.message, "err");
  }
  await poll(true);
  loadSamples();
}

// ---------------------------------------------------------------- composer: text, files, voice, samples
const input = $("input");
function autosize() { input.style.height = "auto"; input.style.height = `${Math.min(input.scrollHeight, 160)}px`; updateSendBtn(); }
input.addEventListener("input", autosize);
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
});
$("btn-send").onclick = () => send();
function updateSendBtn() {
  const has = input.value.trim() || S.staged;
  $("btn-send").classList.toggle("pulse", Boolean(S.staged && !S.staged.uploading));
  $("btn-mic").hidden = Boolean(has) && !S.recording;
  $("btn-send").hidden = !has && !S.recording ? true : Boolean(S.recording);
}

function kindOf(file) {
  if (file.type.startsWith("image/")) return "image";
  if (file.type.startsWith("audio/") || /\.(ogg|opus|mp3|m4a|wav|webm|aac)$/i.test(file.name)) return "audio";
  return "document";
}

async function stageFile(file) {
  if (file.size > 10 * 1024 * 1024) { toast("Files up to 10 MB", "err"); return; }
  const kind = kindOf(file);
  S.staged = { name: file.name, media_type: kind, uploading: true, preview: kind !== "document" ? URL.createObjectURL(file) : null };
  renderStaged();
  const fd = new FormData();
  fd.append("file", file, file.name);
  try {
    const r = await api("/chat/api/upload", { method: "POST", body: fd });
    if (!S.staged) return;
    S.staged.media_url = r.media_url;
    S.staged.uploading = false;
    renderStaged();
  } catch (e) {
    toast(e.message, "err");
    clearStaged();
  }
}

function renderStaged() {
  const st = S.staged;
  const box = $("staged");
  if (!st) { box.hidden = true; box.innerHTML = ""; updateSendBtn(); return; }
  box.hidden = false;
  const icon = { image: "📷", audio: "🎤", document: "📄" }[st.media_type];
  box.innerHTML = `${st.media_type === "image" && st.preview ? `<img src="${st.preview}" alt="">` : `<span style="font-size:26px">${icon}</span>`}
    <div class="info"><div class="nm">${esc(st.name)}</div>
      <div class="muted">${st.uploading ? "Uploading…" : st.sample ? esc(st.sample.hint) : st.media_type === "audio" ? "Voice note: it will be transcribed, then handled like typed words." : "Add a caption if you like, then send."}</div>
      ${st.media_type === "audio" && st.preview ? `<audio controls src="${st.preview}"></audio>` : ""}</div>
    <button class="ghost" id="staged-x" title="Remove">✕</button>`;
  $("staged-x").onclick = clearStaged;
  updateSendBtn();
}
function clearStaged() { S.staged = null; renderStaged(); }

$("file-any").onchange = (e) => { const f = e.target.files[0]; e.target.value = ""; if (f) stageFile(f); };

// drag & drop, paste
const chatEl = document.querySelector(".chat");
let dragDepth = 0;
chatEl.addEventListener("dragenter", (e) => { if (e.dataTransfer?.types?.includes("Files")) { dragDepth++; chatEl.classList.add("dragging"); } });
chatEl.addEventListener("dragleave", () => { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) chatEl.classList.remove("dragging"); });
chatEl.addEventListener("dragover", (e) => e.preventDefault());
chatEl.addEventListener("drop", (e) => {
  e.preventDefault();
  dragDepth = 0;
  chatEl.classList.remove("dragging");
  const f = e.dataTransfer.files[0];
  if (f) stageFile(f);
});
input.addEventListener("paste", (e) => {
  const f = [...(e.clipboardData?.files || [])][0];
  if (f) { e.preventDefault(); stageFile(f); }
});

// attach menu: from computer + sample files
async function loadSamples() {
  try { S.samples = await api("/chat/api/samples"); } catch { S.samples = []; }
  renderChips();
}

$("btn-attach").onclick = (e) => {
  e.stopPropagation();
  const menu = $("attach-menu");
  if (!menu.hidden) { menu.hidden = true; return; }
  const p = me();
  const pr = personOf(S.channel);
  const relevant = S.samples.filter((s) => S.enabled.includes(s.agent) && (S.channel === "all" || (pr ? s.role === pr.role : s.agent === S.channel)));
  relevant.sort((a, b) => (b.role === p.role) - (a.role === p.role) || (b.available - a.available));
  const sample = (s) => {
    const who = S.byId[s.send_as];
    return `<button class="opt" data-sample="${s.id}" ${s.available ? "" : "disabled"} title="${esc(s.hint)}">
      <span class="k">${KIND_ICON[s.kind] || "📎"}</span>
      <span><div>${esc(s.label.replace(/^🎤 /, ""))} <span class="sub">· ${esc(AGENTS[s.agent].name)}</span></div>
      <div class="sub">${who ? `sent as ${esc(who.name)}` : esc(roleName(s.role))}${s.available ? "" : ""}</div>
      ${s.available ? "" : `<div class="why">${esc(s.why_not || "")}</div>`}</span></button>`;
  };
  menu.innerHTML = `<div class="grp">From your computer</div>
    <button class="opt" data-pick="file"><span class="k">🖼</span><span><div>Photo, PDF or document</div><div class="sub">Images, PDFs, JSON, up to 10 MB. You can also drag &amp; drop or paste.</div></span></button>
    <button class="opt" data-pick="audio"><span class="k">🎧</span><span><div>Audio file</div><div class="sub">A WhatsApp voice note (.ogg/.opus), .m4a, .mp3, .wav</div></span></button>`
    + (relevant.length ? `<div class="grp">Sample files</div>${relevant.map(sample).join("")}` : "");
  placeMenu(menu, $("btn-attach"));
};
$("attach-menu").onclick = (e) => {
  const b = e.target.closest("button");
  if (!b || b.disabled) return;
  $("attach-menu").hidden = true;
  if (b.dataset.pick) {
    const fi = $("file-any");
    fi.accept = b.dataset.pick === "audio" ? "audio/*,.ogg,.opus,.m4a,.mp3,.wav,.webm" : "image/*,application/pdf,.pdf,.json";
    fi.click();
  } else if (b.dataset.sample) {
    useSample(b.dataset.sample);
  }
};

async function useSample(id) {
  const s = S.samples.find((x) => x.id === id);
  if (!s) return;
  if (!s.available) { toast(s.why_not || "Not available right now", "warn"); return; }
  S.staged = { name: s.label, media_type: s.kind === "audio" ? "audio" : s.kind === "image" ? "image" : "document", uploading: true, sample: s };
  renderStaged();
  try {
    const r = await api(`/chat/api/samples/${id}`, { method: "POST" });
    if (r.send_as && r.send_as !== me().id) {
      setPersona(r.send_as, true);
      toast(`You are now ${S.byId[r.send_as].name}: this file is sent by them`);
    }
    const preview = r.media_type === "image" || r.media_type === "audio" ? `/chat/api/file?path=${encodeURIComponent(r.media_url)}` : null;
    S.staged = { name: r.name, media_type: r.media_type, media_url: r.media_url, uploading: false, preview, sample: s };
    if (r.caption && !input.value.trim()) input.value = r.caption;
    renderStaged();
    autosize();
  } catch (e) {
    toast(e.message, "err");
    clearStaged();
  }
}

// voice recording
$("btn-mic").onclick = toggleRecord;
async function toggleRecord() {
  if (S.recording?.pending) return;  // still waiting for the microphone
  if (S.recording) { S.recording.rec.stop(); return; }
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) { toast("This browser can't record audio here. Attach an audio file instead.", "err"); return; }
  let stream;
  S.recording = { pending: true };
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch {
    S.recording = null;
    toast("The microphone is blocked. Allow it for this page, or attach an audio file.", "err");
    return;
  }
  const mime = ["audio/ogg;codecs=opus", "audio/webm;codecs=opus", "audio/webm", "audio/mp4"].find((t) => MediaRecorder.isTypeSupported(t)) || "";
  const rec = new MediaRecorder(stream, mime ? { mimeType: mime } : {});
  const chunks = [];
  rec.ondataavailable = (ev) => { if (ev.data.size) chunks.push(ev.data); };
  rec.onstop = () => {
    stream.getTracks().forEach((t) => t.stop());
    clearInterval(S.recording?.timer);
    const secs = (Date.now() - S.recording.start) / 1000;
    S.recording = null;
    renderMic();
    const type = (rec.mimeType || mime || "audio/webm").split(";")[0];
    const ext = type.includes("ogg") ? "ogg" : type.includes("mp4") ? "m4a" : "webm";
    const blob = new Blob(chunks, { type });
    if (secs < 0.8 || blob.size < 1000) { toast("Too short: hold on a little longer.", "warn"); return; }
    stageFile(new File([blob], `voice-note.${ext}`, { type }));
  };
  rec.start(250);
  S.recording = { rec, start: Date.now(), timer: setInterval(renderMic, 250) };
  renderMic();
}
function renderMic() {
  const b = $("btn-mic");
  if (S.recording && !S.recording.pending) {
    const s = Math.floor((Date.now() - S.recording.start) / 1000);
    b.classList.add("rec");
    b.textContent = `● ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}  ■ Stop`;
    b.hidden = false;
  } else {
    b.classList.remove("rec");
    b.textContent = "🎤";
  }
  updateSendBtn();
}

// ---------------------------------------------------------------- desk (right)
async function loadDesk() {
  if ($("app").hidden) return;
  const ch = S.channel;
  let d;
  try { d = await api(isPerson(ch) ? `/chat/api/desk/person/${ch.slice(2)}` : `/chat/api/desk/${ch}`); } catch { return; }
  if (ch !== S.channel) return;
  S.desk = d;
  if (document.querySelector("#desk .reply-form")) return;  // not while a reply is being written
  if (d.business && JSON.stringify(d.business) !== JSON.stringify(S.setup.business)) {  // order numbers move on; the owner may have changed the business
    S.setup.business = d.business;
    useBusiness(d.business);
    renderPersona();
    renderChannels();
  }
  setClock(d.clock);
  renderDesk(d);
}

function renderDesk(d) {
  const ch = S.channel;
  const a = meta(ch);
  const settings = d.settings;
  const person = personOf(ch);
  let h = person ? `<div class="desk-head" style="--ac:${chColor(ch)}"><h3>${avatar(person)} ${esc(person.name.replace(/ \(.*\)/, ""))}'s phone</h3>
    <div class="sub">${esc(roleName(person.role))} · what is open for them and what the agents remember</div>`
    : `<div class="desk-head" style="--ac:${color(ch)}"><h3>${a.icon} ${ch === "all" ? "Overview" : `${esc(a.name)} desk`}</h3>
    <div class="sub">${ch === "all" ? "What every agent is working on" : "Live work for this agent"}</div>
    ${settings ? `<div class="desk-toggles">
      <label><span class="switch"><input type="checkbox" data-toggle="paused" ${settings.paused ? "checked" : ""}><span></span></span> Paused</label>
      ${AGENTS[ch].outside ? `<label title="Hold every outside message for approval"><span class="switch"><input type="checkbox" data-toggle="shadow" ${settings.shadow_mode ? "checked" : ""}><span></span></span> Shadow mode</label>` : ""}
    </div>` : ""}</div>`;
  if (ch === "all") {
    h += `<div class="sec"><h4>Agents</h4><div class="counts">${S.enabled.map((x) => `<button class="count-card" data-ch="${x}" style="--ac:${color(x)}">
        <span class="ico">${AGENTS[x].icon}</span><span><b>${esc(AGENTS[x].name)}</b><div class="muted" style="font-size:12px">${esc(d.counts[x] || "")}${S.paused?.[x] ? " · paused" : ""}</div></span></button>`).join("")}</div></div>`;
  }
  for (const sec of d.sections) {
    h += `<div class="sec"><h4><span>${esc(sec.title)}</span><span>${sec.items.length || ""}</span></h4>`;
    h += sec.items.length ? sec.items.map((it) => `<div class="item ${it.tone || ""}" title="${esc(it.title)}"><div class="t"><span class="ref">${esc(it.ref)}</span><span>${esc(it.title)}</span></div>
        ${it.meta ? `<div class="m">${esc(it.meta)}</div>` : ""}
        ${it.actions ? `<div class="approve-row">${it.actions.map((b) => `<button class="ok" data-act="${esc(b.action)}" data-id="${esc(b.id)}" ${b.text !== undefined ? `data-text="${esc(b.text)}"` : ""}>${esc(b.label)}</button>`).join("")}</div>` : ""}
        ${it.approval_id ? `<div class="approve-row"><button class="ok" data-approve="${it.approval_id}" data-ok="1">✓ Approve</button><button class="no" data-approve="${it.approval_id}" data-ok="0">✕ Reject</button></div>` : ""}</div>`).join("")
      : `<div class="empty">${esc(sec.empty)}</div>`;
    if (sec.links) h += `<div class="approve-row">${sec.links.map((l) => `<a href="${esc(l.href)}" download>${esc(l.label)}</a>`).join("")}</div>`;
    h += `</div>`;
  }
  if (person && d.brain) {
    h += `<div class="sec"><h4><span>🧠 What the agent knows before their next message</span></h4>
      <pre class="brain">${esc(d.brain)}</pre>
      <div class="muted" style="font-size:11.5px;margin-top:6px">Sent to the AI model with every message from ${esc(person.name.replace(/ \(.*\)/, ""))}, so “still not working” or “done” without a job number is understood.</div></div>`;
  }
  const samples = S.samples.filter((s) => S.enabled.includes(s.agent) && (ch === "all" || (person ? s.role === person.role : s.agent === ch)));
  if (samples.length) {
    h += `<div class="sec"><h4>Try a file</h4><div class="files-list">${samples.map((s) => `<button class="job" data-sample="${s.id}" ${s.available ? "" : "disabled"} title="${esc(s.available ? s.hint : s.why_not || "")}">
        ${KIND_ICON[s.kind] || "📎"} ${esc(s.label.replace(/^🎤 /, ""))}<span class="ag">${esc(roleName(s.role))}</span></button>`).join("")}</div></div>`;
  }
  if (d.jobs.length) {
    h += `<div class="sec"><h4>Run a scheduled job now</h4><div class="jobs">${d.jobs.map((j) => `<button class="job" data-job="${j.name}">▶ ${esc(j.label)}${ch === "all" ? `<span class="ag">${AGENTS[j.agent].icon}</span>` : ""}</button>`).join("")}</div>
      <div class="muted" style="font-size:11.5px;margin-top:8px">Jobs normally run on a schedule. Move the demo clock (bottom left) to test reminders and escalations.</div></div>`;
  }
  $("desk").innerHTML = h;
}

$("desk").onclick = async (e) => {
  const t = e.target;
  const job = t.closest("[data-job]");
  if (job) {
    job.disabled = true;
    try {
      const r = await api(`/chat/api/jobs/${job.dataset.job}`, { method: "POST", body: {} });
      const n = r.sent.length;
      toast(r.note || (n ? `${job.textContent.replace("▶", "").trim()}: ${n} message${n > 1 ? "s" : ""} sent` : `${job.textContent.replace("▶", "").trim()}: nothing to send right now`), n || r.held ? "ok" : "");
    } catch (err) { toast(err.message, "err"); }
    job.disabled = false;
    await poll(true);
    return;
  }
  const act = t.closest("[data-act]");
  if (act && act.dataset.act === "reply") {  // the owner writes the answer: a box opens under the item
    const item = act.closest(".item");
    if (!item.querySelector(".reply-form")) {
      item.insertAdjacentHTML("beforeend", `<div class="reply-form"><textarea rows="3" placeholder="Your reply to the customer">${esc(act.dataset.text || "")}</textarea>
        <div class="approve-row"><button class="ok" data-send-reply="${esc(act.dataset.id)}">➤ Send to customer</button><button class="no" data-cancel-reply>Cancel</button></div>
        <div class="muted" style="font-size:11.5px">Goes out at once, in your words${act.dataset.text ? " (the agent's draft is filled in: change it as you like)" : ""}.</div></div>`);
    }
    item.querySelector(".reply-form textarea").focus();
    return;
  }
  if (t.closest("[data-cancel-reply]")) { t.closest(".reply-form").remove(); return; }
  const send = t.closest("[data-send-reply]");
  if (send) {
    const text = send.closest(".reply-form").querySelector("textarea").value.trim();
    if (!text) { toast("Write the reply first", "err"); return; }
    send.disabled = true;
    try {
      const r = await api("/chat/api/action", { method: "POST", body: { action: "reply", id: send.dataset.sendReply, text, as_contact_id: me()?.id } });
      toast(r.note, "ok");
      send.closest(".reply-form").remove();
    } catch (err) { toast(err.message, "err"); send.disabled = false; }
    await poll(true);
    return;
  }
  if (act) {
    act.disabled = true;
    try {
      const r = await api("/chat/api/action", { method: "POST", body: { action: act.dataset.act, id: act.dataset.id, as_contact_id: me()?.id } });
      toast(r.note, "ok");
    } catch (err) { toast(err.message, "err"); }
    await poll(true);
    return;
  }
  const ap = t.closest("[data-approve]");
  if (ap) { decide(Number(ap.dataset.approve), ap.dataset.ok === "1"); return; }
  const ch = t.closest("[data-ch]");
  if (ch) { openChannel(ch.dataset.ch); return; }
  const smp = t.closest("[data-sample]");
  if (smp && !smp.disabled) useSample(smp.dataset.sample);
};
$("desk").onchange = async (e) => {
  const k = e.target.dataset.toggle;
  if (!k) return;
  const agent = S.channel;
  try {
    if (k === "paused") {
      await api("/chat/api/pause", { method: "POST", body: { agent, paused: e.target.checked } });
      S.paused[agent] = e.target.checked;
      toast(e.target.checked ? `${AGENTS[agent].name} paused: it won't send anything until you resume it` : `${AGENTS[agent].name} resumed`);
      renderChannels();
    } else {
      await api("/chat/api/shadow", { method: "POST", body: { agent, on: e.target.checked } });
      toast(e.target.checked ? "Shadow mode on: outside messages wait for approval" : "Shadow mode off: outside messages go straight out");
    }
  } catch (err) { toast(err.message, "err"); }
  loadDesk();
};

$("btn-desk").onclick = () => {
  const app = $("app");
  if (matchMedia("(max-width: 1180px)").matches) app.classList.toggle("desk-open");
  else app.classList.toggle("no-desk");
};

// ---------------------------------------------------------------- clock, settings, change agents
document.querySelector(".clock-btns").onclick = async (e) => {
  const b = e.target.closest("[data-clock]");
  if (!b) return;
  const minutes = Number(b.dataset.clock);
  try {
    const r = await api("/chat/api/clock", { method: "POST", body: { minutes: minutes || null } });
    setClock(r.clock);
    toast(minutes ? `Clock moved forward.` : "Clock back to the first day");
    loadDesk();
    loadSamples();
  } catch (err) { toast(err.message, "err"); }
};

$("btn-change").onclick = async () => {
  S.setup = await api("/chat/api/setup");
  showSetup();
};

$("btn-settings").onclick = async () => {
  S.setup = await api("/chat/api/setup");
  const rows = S.setup.agents.filter((a) => a.enabled);
  const e = S.setup.engines;
  $("drawer").innerHTML = `<h3>Settings</h3>
    <table><tr><th>Agent</th><th>Paused</th><th>Shadow mode</th></tr>
    ${rows.map((a) => `<tr><td>${AGENTS[a.id].icon} ${esc(AGENTS[a.id].name)}</td>
      <td><label class="switch"><input type="checkbox" data-set="pause" data-agent="${a.id}" ${a.paused ? "checked" : ""}><span></span></label></td>
      <td><label class="switch"><input type="checkbox" data-set="shadow" data-agent="${a.id}" ${a.shadow_mode ? "checked" : ""}><span></span></label></td></tr>`).join("")}
    </table>
    <p class="muted" style="font-size:12.5px">Paused: the agent keeps listening but sends nothing. Shadow mode: every message to a customer or lead waits for approval.</p>
    <h3 style="margin-top:20px">Engines</h3>
    <div class="engines" style="display:grid">${enginesHTML(e)}</div>
    <h3 style="margin-top:20px">Demo data</h3>
    <button class="danger" id="btn-reset">Reset demo data…</button>
    <p class="muted" style="font-size:12.5px">Deletes every message and approval and starts again.</p>`;
  $("drawer").hidden = false;
  $("drawer-back").hidden = false;
  $("btn-reset").onclick = async () => {
    if (!confirm("Delete all messages and leads and start again? This includes real leads from IndiaMART, Telegram and the form (a copy is kept in the data folder). Your connections stay.")) return;
    try {
      await api("/chat/api/setup", { method: "POST", body: { agents: S.enabled, reset: true } });
      S.seen = {};
      sessionStorage.removeItem("console.seen");
      closeDrawer();
      S.setup = await api("/chat/api/setup");
      await enterApp();
      toast("Demo data reset", "ok");
    } catch (err) { toast(err.message, "err"); }
  };
};
$("drawer").onchange = async (e) => {
  const { set, agent } = e.target.dataset;
  if (!set) return;
  try {
    if (set === "pause") {
      await api("/chat/api/pause", { method: "POST", body: { agent, paused: e.target.checked } });
      S.paused[agent] = e.target.checked;
      renderChannels();
    } else {
      await api("/chat/api/shadow", { method: "POST", body: { agent, on: e.target.checked } });
    }
    loadDesk();
  } catch (err) { toast(err.message, "err"); }
};
function closeDrawer() { $("drawer").hidden = true; $("drawer-back").hidden = true; }
$("drawer-back").onclick = closeDrawer;

// ---------------------------------------------------------------- lead sources
const SOURCE_CARDS = {
  indiamart: {
    icon: "🏭", label: "IndiaMART API key", place: "Paste your Pull API key",
    how: `<li>Open <a href="https://seller.indiamart.com/leadmanager/crmapi" target="_blank" rel="noopener">IndiaMART Lead Manager → Pull API</a> and log in. A paid seller account is needed.</li>
      <li>Click <b>Generate Key</b> and copy it.</li><li>Paste it here and click <b>Save &amp; connect</b>.</li>`,
    info: "New enquiries are fetched every 5 minutes while this program runs. Replies to them are still simulated: nothing reaches the buyer's WhatsApp yet.",
  },
  telegram: {
    icon: "✈️", label: "Telegram bot token", place: "123456789:AAE…",
    how: `<li>In Telegram, open <a href="https://t.me/BotFather" target="_blank" rel="noopener">@BotFather</a> and send <b>/newbot</b>.</li>
      <li>Choose a name. BotFather gives you a token: copy it.</li><li>Paste it here and click <b>Save &amp; connect</b>.</li>`,
    info: "Real chat: approved replies are really sent to the person on Telegram.",
  },
  website: {
    icon: "📝",
    how: `<li>Open the form below and send an enquiry: it becomes a lead at once.</li>
      <li>For your real website, this program must first be put online with a login.</li>`,
    info: "The form works only on this computer for now.",
  },
};
const onSources = () => !$("sources").hidden;
const onBilling = () => !$("billing").hidden;
const onPage = () => onSources() || onBilling();
const typingKey = () => [...document.querySelectorAll("#source-cards input")].some((i) => i.value);

async function openSources() {
  $("billing").hidden = true;
  $("sources").hidden = false;
  $("app").classList.add("on-sources");
  S.sources = null;
  renderChannels();
  await loadSources();
}

async function loadSources(redraw) {
  let d;
  try { d = await api("/chat/api/sources"); } catch (e) { if (!S.sources) toast(e.message, "err"); return; }
  const changed = JSON.stringify(d.cards) !== JSON.stringify(S.sources?.cards) || d.on !== S.sources?.on;
  S.sources = d;
  // never while a key is being pasted or a list is open
  if (redraw || (changed && !typingKey() && !$("source-cards").contains(document.activeElement))) renderSourceCards();
  $("source-note").innerHTML = !d.on ? `<div class="note">The Enquiry agent is off, so no leads come in. Turn it on with “Change agents”.</div>`
    : d.paused ? `<div class="note">The Enquiry agent is paused: leads are saved, but nobody gets a message.</div>` : "";
  renderSourceLeads();
}

function sourceState(id, c) {
  if (id === "website") return ["ok", "Ready"];
  if (!c.connected) return ["off", "Not connected"];
  if (c.state === "error") return ["bad", "Key not accepted"];
  if (c.state === "wait") return ["warn", "Waiting"];
  return ["ok", c.bot ? `Connected: @${c.bot}` : "Connected"];
}

function renderSourceCards() {
  const d = S.sources;
  $("source-cards").innerHTML = Object.entries(SOURCE_CARDS).map(([id, card]) => {
    const c = d.cards[id];
    const [tone, state] = sourceState(id, c);
    const checked = c.last_ok ? ` · last checked ${new Date(c.last_ok * 1000).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })}` : "";
    return `<form class="source-card" data-source="${id}">
      <div class="top"><span class="ico">${card.icon}</span><b>${esc(d.names[id])}</b><span class="source-state ${tone}">${esc(state)}</span></div>
      ${c.note ? `<div class="note">${esc(c.note)}</div>` : ""}
      ${card.label ? `<label>${esc(card.label)}<input type="password" name="key" autocomplete="off" spellcheck="false" placeholder="${esc(c.connected ? `Saved (${c.hint}). Paste a new one to change it` : card.place)}"></label>` : ""}
      <label>New leads go to<select name="owner"><option value="">Automatic: whoever has the fewest leads</option>
        ${d.sales.map((n) => `<option ${n === c.owner ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
      <div class="acts"><button class="primary" type="submit">${card.label && !c.connected ? "Save &amp; connect" : "Save"}</button>
        ${id === "indiamart" && c.connected ? `<button type="button" data-do="check">↻ Check now</button>` : ""}
        ${id === "website" ? `<a class="button" href="/form" target="_blank" rel="noopener">Open the form ↗</a>` : ""}
        ${card.label && c.connected ? `<button type="button" class="no" data-do="disconnect">Disconnect</button>` : ""}
        <button type="button" class="ghost" data-demo="lead_${id}">+ Demo lead</button></div>
      <p class="muted">${esc(card.info)}${esc(checked)}</p>
      <details ${card.label && !c.connected ? "open" : ""}><summary>How to set it up</summary><ol>${card.how}</ol></details>
    </form>`;
  }).join("");
}

function renderSourceLeads() {
  const { leads, names } = S.sources;
  const others = leads.flatMap((l) => l.sources).filter((s) => !Object.values(names).includes(s));
  const tabs = ["", ...Object.values(names), ...new Set(others)];
  if (!tabs.includes(S.sourceTab)) S.sourceTab = "";
  const of = (t) => leads.filter((l) => !t || l.sources.includes(t));
  $("source-tabs").innerHTML = tabs.map((t) => `<button data-tab="${esc(t)}" class="${t === S.sourceTab ? "on" : ""}">${esc(t || "All leads")} <b>${of(t).length}</b></button>`).join("");
  const rows = of(S.sourceTab);
  const when = (iso) => new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  $("source-leads").innerHTML = rows.length ? `<table><tr><th>Lead</th><th>Came from</th><th>Wants</th><th>Status</th><th>Score</th><th>Sales person</th><th>Came in</th><th></th></tr>
    ${rows.map((l) => `<tr><td><b>${esc(l.name)}</b><div class="muted">${esc(l.contact)}</div></td>
      <td>${l.sources.map((s) => `<span class="pill">${esc(s)}</span>`).join(" ")}</td><td>${esc(l.wants || "not known yet")}</td>
      <td>${esc(l.status)}${l.waiting ? `<div class="muted">waiting for our answer</div>` : ""}</td><td><span class="score ${esc(l.label)}">${l.score} · ${esc(l.label)}</span></td>
      <td>${esc(l.owner || "–")}</td><td>${esc(when(l.at))}</td>
      <td>${l.person ? `<button data-lead="${l.person}">💬 Open chat</button>` : `<span class="muted">email only</span>`}</td></tr>`).join("")}</table>`
    : `<p class="empty">No leads from ${esc(S.sourceTab || "any app")} yet.</p>`;
}

async function sourceAct(button, path, body) {
  button.disabled = true;
  try {
    const r = await api(path, { method: "POST", body });
    toast(r.note || "Done", "ok");
    await loadSources(true);
    await poll(true);
  } catch (e) { toast(e.message, "err"); }
  button.disabled = false;
}

$("source-cards").onsubmit = (e) => {
  e.preventDefault();
  const f = e.target;
  sourceAct(f.querySelector("[type=submit]"), `/chat/api/sources/${f.dataset.source}/save`, { key: f.key?.value.trim() || null, owner: f.owner.value || null });
};
$("source-cards").onclick = (e) => {
  const b = e.target.closest("[data-do], [data-demo]");
  if (!b) return;
  const id = b.closest("form").dataset.source;
  if (b.dataset.demo) { sourceAct(b, `/chat/api/jobs/${b.dataset.demo}`, {}); return; }
  if (b.dataset.do === "disconnect" && !confirm(`Disconnect ${S.sources.names[id]} and delete its key from this computer? The leads stay.`)) return;
  sourceAct(b, `/chat/api/sources/${id}/${b.dataset.do}`, {});
};
$("source-tabs").onclick = (e) => {
  const b = e.target.closest("[data-tab]");
  if (b) { S.sourceTab = b.dataset.tab; renderSourceLeads(); }
};
$("source-leads").onclick = async (e) => {
  const b = e.target.closest("[data-lead]");
  if (!b) return;
  if (!S.byId[b.dataset.lead]) await poll(true);  // the lead came in a moment ago
  openChannel(`p:${b.dataset.lead}`);
};

// ---------------------------------------------------------------- billing data (Excel, invoice PDFs)
async function openBilling() {
  $("sources").hidden = true;
  $("billing").hidden = false;
  $("app").classList.add("on-sources");
  S.billingResult = null;
  renderChannels();
  await loadBilling();
}

async function loadBilling() {
  try { S.billing = await api("/chat/api/billing"); } catch (e) { toast(e.message, "err"); return; }
  renderBilling();
}

const rupees = (x) => "₹" + Number(x).toLocaleString("en-IN", { maximumFractionDigits: 2 });
const day = (iso) => new Date(iso + "T00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });

function renderBilling() {
  const d = S.billing, r = S.billingResult;
  const excel = d.source === "excel";
  const list = (items, cls) => items.length ? `<ul class="${cls}">${items.slice(0, 40).map((x) => `<li>${esc(x)}</li>`).join("")}${items.length > 40 ? `<li>… and ${items.length - 40} more</li>` : ""}</ul>` : "";
  const open = d.invoices.filter((i) => Number(i.left) > 0);
  $("billing-cards").innerHTML = `
    <div class="source-card">
      <div class="top"><span class="ico">📗</span><b>Customers &amp; invoices (Excel)</b>
        <span class="source-state ${excel ? "ok" : "off"}">${excel ? "Your data" : "Demo data"}</span></div>
      <p>${excel ? `From <b>${esc(d.file)}</b>, imported ${esc(new Date(d.imported_at).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }))}.`
        : "Now using the invented demo customers. Import your own Excel to use real ones."}
        ${d.customers} customers · ${open.length} unpaid invoices · ${rupees(d.owed)} owed${d.payments ? ` · ${d.payments} payments` : ""}</p>
      <label>Excel (.xlsx) or CSV: one file with sheets Customers, Invoices, Payments, or several files
        <input type="file" id="billing-file" accept=".xlsx,.xlsm,.csv,.xls" multiple></label>
      <div class="acts"><button class="primary" id="billing-import">⬆ Import</button>
        <a class="button" href="/chat/api/billing/sample.xlsx">⬇ Sample Excel</a>
        ${excel ? `<button class="no" id="billing-demo">Back to demo data</button>` : ""}</div>
      ${r && r.kind === "import" ? `<div class="import-result ${r.ok ? "ok" : "bad"}"><b>${r.ok ? "Imported." : "Not imported: fix these rows and import again. Nothing was changed."}</b>
        ${r.ok ? `<div>${r.summary.invoices} invoices (${r.summary.open_invoices} unpaid, ${rupees(r.summary.owed)}) · ${r.summary.customers} customers · ${r.summary.payments} payments. Chats start fresh; the clock is today.</div>` : ""}
        ${list(r.errors, "errs")}</div>` : ""}
      ${(r && r.kind === "import" ? r.warnings : d.warnings || []).length ? `<details ${r ? "open" : ""}><summary>${(r && r.kind === "import" ? r.warnings : d.warnings).length} things to check</summary>${list(r && r.kind === "import" ? r.warnings : d.warnings, "warns")}</details>` : ""}
      <details><summary>What the Excel needs</summary><ol>
        <li><b>Invoices</b> (needed): Invoice No, Customer name, Invoice date, Amount. Optional: Balance due, Due date.</li>
        <li><b>Customers</b>: Customer name, Mobile, Contact person, Credit days, Buyer type (dealer / retailer / contractor), Key account (Yes/No), Sales person.</li>
        <li><b>Payments</b> (optional): Date, Customer name, Amount, Against invoice.</li>
        <li>Names like “Bill No”, “Party Name”, “Pending Amount” are understood too. Dates as 21-10-2026.</li></ol></details>
    </div>
    <div class="source-card">
      <div class="top"><span class="ico">📄</span><b>Invoice PDFs</b>
        <span class="source-state ${d.invoices.some((i) => i.copy) ? "ok" : "off"}">${d.invoices.filter((i) => i.copy).length} of ${d.invoices.length} uploaded</span></div>
      <p>Every reminder already carries a <b>statement PDF</b> (invoices, total, payment link). Upload the real invoice PDFs and they are sent with the reminder too.</p>
      <label>Invoice PDFs: name each file by its invoice number, e.g. <b>INV-102.pdf</b>
        <input type="file" id="billing-pdfs" accept="application/pdf,.pdf" multiple></label>
      <div class="acts"><button class="primary" id="billing-upload">⬆ Upload PDFs</button></div>
      ${r && r.kind === "pdfs" ? `<div class="import-result ${r.problems.length ? "bad" : "ok"}">${list(r.saved, "oks")}${list(r.problems, "errs")}</div>` : ""}
    </div>
    </div>`;
  const when = (n) => n > 0 ? `<span class="late">${n} days overdue</span>` : n === 0 ? "due today" : `due in ${-n} days`;
  $("billing-list").innerHTML = d.invoices.length ? `<table><tr><th>Invoice</th><th>Customer</th><th>Invoice date</th><th>Due</th><th>Amount</th><th>Still due</th><th></th><th>PDF</th></tr>
    ${d.invoices.map((i) => `<tr class="${Number(i.left) > 0 ? "" : "paid"}"><td><b>${esc(i.ref)}</b></td><td>${esc(i.customer)}</td><td>${day(i.date)}</td><td>${day(i.due)}</td>
      <td>${rupees(i.amount)}</td><td>${Number(i.left) > 0 ? rupees(i.left) : "paid"}</td><td>${Number(i.left) > 0 ? when(i.days) : ""}</td>
      <td>${i.copy ? `<a href="/chat/api/billing/invoice/${encodeURIComponent(i.ref)}" target="_blank" rel="noopener">✓ view</a>` : `<span class="muted">–</span>`}</td></tr>`).join("")}</table>`
    : `<p class="empty">No invoices.</p>`;
  $("billing-note").innerHTML = d.no_phone.length ? `<div class="note">${d.no_phone.length} customer(s) have no mobile number (${esc(d.no_phone.slice(0, 4).join(", "))}${d.no_phone.length > 4 ? "…" : ""}): reminders to them can be tested here, but can't go out on WhatsApp later.</div>` : "";
}

async function billingSend(button, path, input) {
  const files = [...$(input).files];
  if (!files.length) { toast("Choose a file first", "err"); return; }
  if (files.reduce((n, f) => n + f.size, 0) > 10 * 1024 * 1024) { toast("Up to 10 MB at a time", "err"); return; }
  const fd = new FormData();
  files.forEach((f) => fd.append("file", f, f.name));
  button.disabled = true;
  S.billingBusy = true;
  try {
    const r = await api(path, { method: "POST", body: fd });
    S.billingResult = { kind: path.endsWith("import") ? "import" : "pdfs", ...r };
    if (S.billingResult.kind === "import") {
      toast(r.ok ? "Imported: chats start fresh with your data" : "Not imported: see the rows to fix", r.ok ? "ok" : "err");
      if (r.ok) { S.setup = await api("/chat/api/setup"); await poll(true); }
    } else toast(`${r.saved.length} PDF(s) saved${r.problems.length ? `, ${r.problems.length} not matched` : ""}`, r.problems.length ? "err" : "ok");
    await loadBilling();
  } catch (e) { toast(e.message, "err"); }
  S.billingBusy = false;
  button.disabled = false;
}

$("billing").onclick = async (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.id === "billing-import") {
    if (!confirm("Import this file? It replaces the current customers and invoices, and the chats start fresh (leads stay).")) return;
    billingSend(b, "/chat/api/billing/import", "billing-file");
  }
  if (b.id === "billing-upload") billingSend(b, "/chat/api/billing/invoices", "billing-pdfs");
  if (b.id === "billing-demo") {
    if (!confirm("Go back to the demo data? Your imported file is kept as a copy, and the chats start fresh.")) return;
    try { const r = await api("/chat/api/billing/demo", { method: "POST", body: {} }); toast(r.note, "ok"); S.billingResult = null; await poll(true); await loadBilling(); }
    catch (err) { toast(err.message, "err"); }
  }
};

// ---------------------------------------------------------------- go
updateSendBtn();
boot();
