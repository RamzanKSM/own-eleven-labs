// Own Eleven Labs — the studio page. Plain ES modules, no build step.

// ---------- tiny DOM helpers ----------
function h(tag, props, ...children) {
  const el = document.createElement(tag);
  if (props) {
    for (const [k, v] of Object.entries(props)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k === "style") el.style.cssText = v; // CSSOM: allowed under the strict CSP, unlike a style attribute
      else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
      else if (k === "value") el.value = v;
      else if (k === "checked" || k === "disabled" || k === "selected" || k === "open") el[k] = !!v;
      else el.setAttribute(k, v === true ? "" : v);
    }
  }
  append(el, children);
  return el;
}
function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}
function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }

const ICONS = {
  wave: '<path d="M4 10v4M8 7v10M12 4v16M16 8v8M20 11v2"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  dots: '<circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/>',
  book: '<path d="M4 5a2 2 0 0 1 2-2h12v16H6a2 2 0 0 0-2 2z"/><path d="M4 19V5"/>',
  pc: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
  people: '<circle cx="9" cy="8" r="3.2"/><path d="M3 20a6 6 0 0 1 12 0"/><circle cx="17" cy="9" r="2.5"/><path d="M15.5 14.2A5 5 0 0 1 21 19"/>',
  play: '<path d="M8 5v14l11-7z" fill="currentColor" stroke="none"/>',
  pause: '<rect x="6" y="5" width="4" height="14" rx="1" fill="currentColor" stroke="none"/><rect x="14" y="5" width="4" height="14" rx="1" fill="currentColor" stroke="none"/>',
  up: '<path d="M12 19V5M6 11l6-6 6 6"/>',
  down: '<path d="M12 5v14M6 13l6 6 6-6"/>',
  trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  x: '<path d="M6 6l12 12M18 6L6 18"/>',
  spark: '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/>',
};
function icon(name) {
  const span = document.createElement("span");
  span.style.display = "inline-flex";
  span.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>`;
  return span.firstChild;
}

function toast(text, kind = "") {
  const t = h("div", { class: `toast ${kind}`, text });
  document.getElementById("toasts").appendChild(t);
  setTimeout(() => t.remove(), kind === "bad" ? 6000 : 3500);
}

const fmtDur = (ms) => {
  if (ms == null) return "";
  const s = Math.round(ms / 1000);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
};
const fmtTime = (ts) => new Date(ts * 1000).toLocaleString("ru-RU", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
function fmtAgo(ts) {
  if (!ts) return "никогда";
  const d = Math.max(0, Date.now() / 1000 - ts);
  if (d < 60) return "только что";
  if (d < 3600) return `${Math.floor(d / 60)} мин назад`;
  if (d < 86400) return `${Math.floor(d / 3600)} ч назад`;
  return fmtTime(ts);
}
const fmtBytes = (b) => (b > 1024 ** 3 ? `${(b / 1024 ** 3).toFixed(2)} ГБ` : `${Math.round(b / 1024 ** 2)} МБ`);
const plural = (n, one, few, many) => {
  const m10 = n % 10, m100 = n % 100;
  return m10 === 1 && m100 !== 11 ? one : m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14) ? few : many;
};

async function copy(text) {
  try { await navigator.clipboard.writeText(text); toast("Скопировано"); }
  catch { toast("Не удалось скопировать — выделите и скопируйте вручную", "bad"); }
}

// ---------- API ----------
class ApiError extends Error { constructor(msg, status) { super(msg); this.status = status; } }

function validationText(detail) {
  const first = detail[0] || {};
  const field = (first.loc || []).slice(-1)[0];
  if (field === "password" || field === "new") return "Пароль: не меньше 6 символов";
  if (first.type === "string_too_short") return "Заполните поле";
  if (first.type === "string_too_long") return "Слишком длинный текст";
  return "Проверьте заполнение полей";
}

async function api(method, url, body, opts = {}) {
  const init = { method, headers: {}, credentials: "same-origin" };
  if (opts.form) init.body = opts.form;
  else if (body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(body); }
  let r;
  try { r = await fetch(url, init); }
  catch { if (!opts.quiet) toast("Нет связи с сервером", "bad"); throw new ApiError("offline", 0); }
  if (r.status === 401 && !url.startsWith("/api/auth/")) {
    S.me = null;
    if (!location.hash.startsWith("#/invite")) location.hash = "#/login";
    throw new ApiError("Нужно войти", 401);
  }
  let data = null;
  try { data = await r.json(); } catch { /* empty body */ }
  if (!r.ok) {
    const d = data && data.detail;
    const msg = typeof d === "string" ? d : Array.isArray(d) ? validationText(d) : `Ошибка ${r.status}`;
    if (!opts.quiet) toast(msg, "bad");
    throw new ApiError(msg, r.status);
  }
  return data;
}
const GET = (u, o) => api("GET", u, undefined, o);
const POST = (u, b, o) => api("POST", u, b, o);
const PATCH = (u, b, o) => api("PATCH", u, b, o);
const DEL = (u, o) => api("DELETE", u, undefined, o);

// Disable a button while its async handler runs.
function busy(fn) {
  return async (e) => {
    const btn = e && e.currentTarget;
    if (btn) btn.disabled = true;
    try { await fn(e); } catch (err) { if (!(err instanceof ApiError)) { console.error(err); toast("Что-то пошло не так", "bad"); } }
    finally { if (btn) btn.disabled = false; }
  };
}

// ---------- state ----------
const S = { me: null, voices: [], pc: null, active: [], view: null, poll: null, seenDone: new Set() };

async function loadVoices() { S.voices = (await GET("/api/voices")).voices; return S.voices; }
const voiceName = (id) => (S.voices.find((v) => v.id === id) || {}).name || "голос удалён";
const DESIGN_HINT = "Голос по описанию каждый раз звучит по-новому. Понравился вариант — нажмите «Закрепить голос» под записью, и дальше он будет звучать так же.";

// A take of a voice described in words becomes a sample voice: cloning from it keeps the timbre.
function PinButton(take, voiceId) {
  const v = S.voices.find((x) => x.id === voiceId);
  if (!take || !v || v.kind !== "design" || (take.duration_ms || 0) < 3000) return null;
  return h("button", { class: "small", title: DESIGN_HINT, onclick: busy(async () => {
    const name = prompt("Как назвать закреплённый голос?", `${v.name} · закреплён`);
    if (name === null) return;
    const r = await POST(`/api/takes/${take.id}/pin`, { name: name.trim() });
    await loadVoices();
    toast(`Готово: голос «${r.voice.name}» в списке голосов. Выберите его — он будет звучать как в этой записи`);
  }) }, icon("spark"), "Закрепить голос");
}

// ---------- shared player: one sound at a time ----------
const audio = new Audio();
audio.preload = "none";
let currentPlayer = null;
function stopCurrent() {
  if (currentPlayer) currentPlayer.classList.remove("playing");
  const btn = currentPlayer && currentPlayer.querySelector(".play");
  if (btn) btn.replaceChildren(icon("play"));
}
audio.addEventListener("timeupdate", () => {
  if (!currentPlayer) return;
  const pct = audio.duration ? (audio.currentTime / audio.duration) * 100 : 0;
  currentPlayer.querySelector(".bar i").style.width = `${pct}%`;
  currentPlayer.querySelector(".time").textContent = `${fmtDur(audio.currentTime * 1000)} / ${fmtDur((audio.duration || 0) * 1000)}`;
});
audio.addEventListener("ended", () => { stopCurrent(); if (currentPlayer) currentPlayer.querySelector(".bar i").style.width = "0"; currentPlayer = null; });
audio.addEventListener("error", () => { if (currentPlayer && audio.src) toast("Не удалось воспроизвести запись", "bad"); stopCurrent(); currentPlayer = null; });

function Player(src, durationMs) {
  const btn = h("button", { class: "play", title: "Слушать", "aria-label": "Слушать" }, icon("play"));
  const bar = h("div", { class: "bar" }, h("i"));
  const el = h("div", { class: "player" }, btn, bar, h("span", { class: "time", text: fmtDur(durationMs) }));
  btn.addEventListener("click", () => {
    if (currentPlayer === el && !audio.paused) { audio.pause(); stopCurrent(); return; }
    if (currentPlayer !== el) {
      stopCurrent();
      currentPlayer = el;
      audio.src = src;
    }
    el.classList.add("playing");
    btn.replaceChildren(icon("pause"));
    audio.play().catch(() => {});
  });
  bar.addEventListener("click", (e) => {
    if (currentPlayer !== el || !audio.duration) return;
    const r = bar.getBoundingClientRect();
    audio.currentTime = ((e.clientX - r.left) / r.width) * audio.duration;
  });
  el.play = () => btn.click();
  return el;
}

function Downloads(base) {
  return h("div", { class: "actions" },
    h("a", { class: "btn small", href: `${base}?format=wav&download=true` }, "WAV"),
    S.me && S.me.ffmpeg ? h("a", { class: "btn small", href: `${base}?format=mp3&download=true` }, "MP3") : null);
}

function Progress(req) {
  const p = Math.round((req.progress || 0) * 100);
  const waiting = req.status === "queued";
  const bar = h("div", { class: `progress${waiting ? " indet" : ""}` }, h("i", { style: `width:${p}%` }));
  let label;
  if (waiting) {
    label = S.pc && S.pc.online ? `В очереди${req.queue_position ? ` · №${req.queue_position}` : ""}` : "Ждёт, когда включится ПК";
  } else {
    const stage = { waiting_gpu: "ждёт видеокарту", loading_model: "загружает модель", generating: "озвучивает", uploading: "передаёт запись", transcribing: "распознаёт" }[req.stage] || "озвучивает";
    label = `${stage[0].toUpperCase()}${stage.slice(1)} · ${p}%`;
  }
  return h("div", { class: "stack" }, h("div", { class: "row between" }, h("small", { text: label }),
    req.chunk_count > 1 ? h("small", { class: "faint", text: `${req.chunk_count} ${plural(req.chunk_count, "часть", "части", "частей")}` }) : null), bar);
}

// ---------- voice / mood / params widgets ----------
function VoiceSelect(value, { allowDefault = false, defaultLabel = "Как в проекте" } = {}) {
  const opt = (v) => h("option", { value: v.id, text: v.kind === "design" && !v.preset ? `${v.name} · по описанию` : v.name, selected: v.id === value });
  const groups = [["Мои голоса", S.voices.filter((v) => v.mine)], ["Готовые голоса", S.voices.filter((v) => v.preset)], ["Голоса участников", S.voices.filter((v) => !v.mine && !v.preset)]]
    .filter(([, list]) => list.length);
  const sel = h("select", {},
    allowDefault ? h("option", { value: "", text: defaultLabel }) : null,
    !allowDefault && !S.voices.length ? h("option", { value: "", text: "Сначала добавьте голос" }) : null,
    groups.length > 1 ? groups.map(([label, list]) => h("optgroup", { label }, list.map(opt))) : S.voices.map(opt));
  if (value == null && allowDefault) sel.value = "";
  return sel;
}

function MoodInput(value, placeholder = "например: тепло и нежно") {
  const input = h("input", { type: "text", value: value || "", placeholder, maxlength: 300 });
  const chips = h("div", { class: "chips" }, (S.me.instruct_presets || []).map((m) => h("span", {
    class: "chip", text: m,
    onmousedown: (e) => e.preventDefault(), // keep focus in the field so the chips stay open
    onclick: () => { input.value = m; input.dispatchEvent(new Event("change")); input.blur(); },
  })));
  return { input, el: h("div", { class: "mood" }, input, chips) };
}

function ParamsEditor(params = {}, { withSeed = true } = {}) {
  const lim = S.me.param_limits;
  const g = lim.guidance_scale, n = lim.num_step;
  const gVal = h("span", { class: "badge" });
  const nVal = h("span", { class: "badge" });
  const guidance = h("input", { type: "range", min: g.min, max: g.max, step: 0.1, value: params.guidance_scale ?? g.default });
  const steps = h("input", { type: "range", min: n.min, max: n.max, step: 1, value: params.num_step ?? n.default });
  const seed = h("input", { type: "number", min: 0, placeholder: "случайный", value: params.seed ?? "" });
  const sync = () => { gVal.textContent = Number(guidance.value).toFixed(1); nVal.textContent = steps.value; };
  guidance.addEventListener("input", sync); steps.addEventListener("input", sync); sync();
  const el = h("div", { class: "stack" },
    h("div", {}, h("label", {}, "Следование подсказке ", gVal), guidance,
      h("small", { class: "faint", text: "Выше — точнее подача и сходство с образцом, ниже — свободнее и естественнее." })),
    h("div", {}, h("label", {}, "Шаги ", nVal), steps, h("small", { class: "faint", text: "Больше шагов — чище звук, но дольше." })),
    withSeed ? h("div", {}, h("label", { text: "Seed (зерно)" }), seed, h("small", { class: "faint", text: "Пусто — новая версия каждый раз. Одинаковое число повторяет версию." })) : null);
  return {
    el,
    value() {
      const out = {};
      if (Number(guidance.value) !== g.default) out.guidance_scale = Number(guidance.value);
      if (Number(steps.value) !== n.default) out.num_step = Number(steps.value);
      if (withSeed && seed.value !== "") out.seed = Number(seed.value);
      return out;
    },
  };
}

// ---------- shell ----------
const NAV = [
  ["#/", "Озвучка", "wave"],
  ["#/projects", "Проекты", "folder"],
  ["#/voices", "Голоса", "mic"],
  ["#/history", "История", "clock"],
];
const NAV_DESKTOP_EXTRA = [["#/dictionary", "Словарь", "book"], ["#/pc", "ПК", "pc"]];

let shell = null;
function buildShell() {
  const pill = h("span", { class: "pc-pill", title: "Состояние домашнего ПК", onclick: () => { location.hash = "#/pc"; } }, h("span", { class: "dot" }), h("span", { class: "label", text: "ПК…" }));
  const top = h("header", { class: "topbar" }, h("a", { href: "#/", class: "brand" }, h("span", { class: "liman-mark", text: "Лиман" }), h("small", { class: "brand-sub", text: "студия голоса" })), h("div", { class: "spacer" }), pill);
  const side = h("nav", { class: "sidenav" });
  const tabs = h("nav", { class: "tabbar" });
  const main = h("main");
  const root = h("div", { class: "app" }, top, h("div", { class: "layout" }, side, main), tabs);
  const rebuildNav = () => {
    clear(side); clear(tabs);
    const items = [...NAV, ...NAV_DESKTOP_EXTRA, ...(S.me.user.role === "admin" ? [["#/people", "Люди", "people"]] : []), ["#/more", "Аккаунт", "dots"]];
    items.forEach(([href, label, ic], i) => {
      if (i === NAV.length) side.appendChild(h("div", { class: "sep" }));
      side.appendChild(h("a", { href }, icon(ic), h("span", { text: label })));
    });
    [...NAV, ["#/more", "Ещё", "dots"]].forEach(([href, label, ic]) => tabs.appendChild(h("a", { href }, icon(ic), h("span", { text: label }))));
  };
  rebuildNav();
  document.getElementById("root").replaceChildren(root);
  return { root, main, pill, side, tabs };
}

function markNav() {
  const hash = location.hash || "#/";
  const base = "#/" + (hash.split("/")[1] || "");
  for (const a of [...shell.side.querySelectorAll("a"), ...shell.tabs.querySelectorAll("a")]) {
    const href = a.getAttribute("href");
    const more = ["#/dictionary", "#/pc", "#/people", "#/more"];
    const on = href === base || (href === "#/" && base === "#/") || (href === "#/more" && more.includes(base) && !shell.side.contains(a));
    a.classList.toggle("active", on);
  }
}

function renderPill() {
  if (!shell || !S.pc) return;
  const pc = S.pc;
  const p = shell.pill;
  p.className = "pc-pill";
  let text;
  if (!pc.registered) text = "ПК не подключён";
  else if (!pc.online) text = "ПК выключен";
  else if (pc.state === "busy") { p.classList.add("online", "busy"); text = "ПК озвучивает"; }
  else if (pc.state === "gpu_busy") { p.classList.add("online", "gpu"); text = "ПК занят видео"; }
  else if (pc.state === "error") { p.classList.add("online"); text = "ПК: ошибка"; }
  else { p.classList.add("online"); text = "ПК готов"; }
  const q = pc.queued_jobs + pc.running_jobs;
  p.querySelector(".label").textContent = q ? `${text} · ${q}` : text;
  p.title = q ? `В очереди и в работе: ${q}` : "Состояние домашнего ПК";
}

async function poll() {
  if (!S.me) return;
  try {
    const st = await GET("/api/state", { quiet: true });
    S.pc = st.pc;
    S.active = st.active;
    renderPill();
    const finished = st.recent.filter((r) => !S.seenDone.has(r.id));
    finished.forEach((r) => S.seenDone.add(r.id));
    if (S.view && S.view.onState) S.view.onState(st, finished);
  } catch { /* offline: the next tick retries */ }
}
function startPolling() {
  if (S.poll) return;
  const tick = async () => { await poll(); S.poll = setTimeout(tick, document.hidden ? 15000 : 3000); };
  tick();
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { clearTimeout(S.poll); tick(); } });
}

// ---------- router ----------
const ROUTES = [
  [/^#\/login$/, viewLogin, true],
  [/^#\/invite\/([\w-]+)$/, viewInvite, true],
  [/^#\/?$/, viewQuick],
  [/^#\/projects$/, viewProjects],
  [/^#\/projects\/(\d+)$/, viewProject],
  [/^#\/voices$/, viewVoices],
  [/^#\/history$/, viewHistory],
  [/^#\/dictionary$/, viewDictionary],
  [/^#\/pc$/, viewPc],
  [/^#\/people$/, viewPeople],
  [/^#\/more$/, viewMore],
];

async function route() {
  const hash = location.hash || "#/";
  const match = ROUTES.map(([re, fn, pub]) => [hash.match(re), fn, pub]).find(([m]) => m) || [[null], viewQuick, false];
  const [m, fn, isPublic] = match;
  if (S.view && S.view.destroy) S.view.destroy();
  S.view = null;
  audio.pause(); stopCurrent(); currentPlayer = null;
  if (isPublic) {
    shell = null;
    const root = document.getElementById("root");
    S.view = (await fn(root, ...(m || []).slice(1))) || null;
    return;
  }
  if (!S.me) {
    try { S.me = await GET("/api/me", { quiet: true }); }
    catch { location.hash = "#/login"; return; }
    await loadVoices().catch(() => {});
  }
  if (!shell || !document.body.contains(shell.root)) shell = buildShell();
  markNav();
  startPolling();
  renderPill();
  const main = clear(shell.main);
  window.scrollTo(0, 0);
  try { S.view = (await fn(main, ...(m || []).slice(1))) || null; }
  catch (e) { if (!(e instanceof ApiError)) { console.error(e); main.appendChild(h("div", { class: "empty", text: "Не удалось открыть страницу" })); } }
}
window.addEventListener("hashchange", route);

// ---------- auth views ----------
async function viewLogin(root) {
  const login = h("input", { autocomplete: "username", autocapitalize: "none", placeholder: "логин" });
  const pass = h("input", { type: "password", autocomplete: "current-password", placeholder: "пароль" });
  const submit = h("button", { class: "primary", type: "submit", text: "Войти", style: "width:100%" });
  const form = h("form", { class: "stack" }, h("div", {}, h("label", { text: "Логин" }), login), h("div", {}, h("label", { text: "Пароль" }), pass), submit);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    submit.disabled = true;
    try {
      await POST("/api/auth/login", { login: login.value.trim(), password: pass.value });
      S.me = null;
      location.hash = "#/";
    } catch { /* toast shown */ } finally { submit.disabled = false; }
  });
  root.replaceChildren(h("div", { class: "auth" }, h("div", { class: "card" }, h("h1", { class: "liman", text: "Лиман" }), h("div", { class: "sub", text: "студия голоса" }), form)));
  login.focus();
}

async function viewInvite(root, token) {
  let info;
  try { info = await GET(`/api/auth/invite/${token}`, { quiet: true }); }
  catch (e) {
    root.replaceChildren(h("div", { class: "auth" }, h("div", { class: "card" }, h("h1", { class: "liman", text: "Лиман" }), h("p", { class: "sub", text: e.message }), h("a", { href: "#/login", text: "Ко входу" }))));
    return;
  }
  const p1 = h("input", { type: "password", autocomplete: "new-password", minlength: 6 });
  const p2 = h("input", { type: "password", autocomplete: "new-password", minlength: 6 });
  const submit = h("button", { class: "primary", type: "submit", text: "Сохранить и войти", style: "width:100%" });
  const form = h("form", { class: "stack" },
    h("p", { class: "muted", text: `${info.display_name}, придумайте пароль для входа. Логин: ${info.login}` }),
    h("div", {}, h("label", { text: "Пароль (не меньше 6 символов)" }), p1), h("div", {}, h("label", { text: "Ещё раз" }), p2), submit);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (p1.value !== p2.value) return toast("Пароли не совпадают", "bad");
    submit.disabled = true;
    try { await POST(`/api/auth/invite/${token}`, { password: p1.value }); S.me = null; location.hash = "#/"; }
    catch { /* toast */ } finally { submit.disabled = false; }
  });
  root.replaceChildren(h("div", { class: "auth" }, h("div", { class: "card" }, h("h1", { class: "liman", text: "Лиман" }), h("div", { class: "sub", text: "добро пожаловать в студию голоса" }), form)));
}

// ---------- quick synthesis ----------
async function viewQuick(main) {
  const draft = localStorage.getItem("oel.draft") || "";
  const text = h("textarea", { class: "big", placeholder: "Вставьте или напишите текст…", maxlength: 50000 }, draft);
  const count = h("small", { class: "faint" });
  const syncCount = () => { count.textContent = `${text.value.length} ${plural(text.value.length, "символ", "символа", "символов")}`; localStorage.setItem("oel.draft", text.value); };
  text.addEventListener("input", syncCount); syncCount();
  const lastVoice = Number(localStorage.getItem("oel.voice")) || (S.voices[0] && S.voices[0].id);
  const voice = VoiceSelect(lastVoice);
  const voiceHint = h("small", { class: "faint" });
  const syncHint = () => { const v = S.voices.find((x) => x.id === Number(voice.value)); voiceHint.textContent = v && v.kind === "design" ? DESIGN_HINT : ""; };
  voice.addEventListener("change", syncHint); syncHint();
  const mood = MoodInput(localStorage.getItem("oel.mood") || "");
  const params = ParamsEditor();
  const offline = h("small", { class: "muted" });
  const active = h("div");
  const results = h("div");

  const submit = (preview) => busy(async () => {
    if (!text.value.trim()) return toast("Сначала текст", "bad");
    if (!voice.value) return toast("Выберите голос", "bad");
    localStorage.setItem("oel.voice", voice.value);
    localStorage.setItem("oel.mood", mood.input.value);
    await POST("/api/synth", { text: text.value, voice_id: Number(voice.value), mood: mood.input.value || null, params: params.value(), preview });
    toast(preview ? "Проба в очереди" : "Озвучка в очереди");
    poll();
  });

  const renderOffline = () => {
    offline.textContent = S.pc && !S.pc.online ? "ПК сейчас выключен — задание подождёт в очереди и выполнится, когда он включится." : "";
  };

  main.append(
    h("div", { class: "pagehead" }, h("h1", { text: "Озвучка" })),
    h("div", { class: "card stack" },
      h("div", {}, text, h("div", { class: "row between" }, count, h("small", { class: "faint", text: "Словарь произношений применяется сам" }))),
      h("div", { class: "grid2" },
        h("div", {}, h("label", { text: "Голос" }), voice, voiceHint, S.voices.length ? null : h("small", {}, h("a", { href: "#/voices", text: "Добавить голос →" }))),
        h("div", {}, h("label", { text: "Подача" }), mood.el)),
      h("details", { class: "more" }, h("summary", { text: "Тонкая настройка" }), h("div", {}, params.el)),
      h("div", { class: "actions" },
        h("button", { onclick: submit(true), title: "Первые одна-две фразы — быстро, чтобы услышать голос и подачу" }, "Проба"),
        h("button", { class: "primary", onclick: submit(false) }, icon("wave"), "Озвучить")),
      offline),
    active,
    h("h2", { text: "Готово", style: "margin-top:22px" }),
    results);

  const renderActive = () => {
    const mine = S.active.filter((r) => r.purpose !== "line");
    clear(active);
    if (!mine.length) return;
    active.appendChild(h("div", { class: "card stack" }, h("h3", { text: "В работе" }), mine.map((r) => h("div", { class: "stack" },
      h("div", { class: "row between nowrap" }, h("div", { class: "grow clip", text: r.text }),
        h("button", { class: "ghost small", onclick: busy(async () => { await POST(`/api/requests/${r.id}/cancel`); poll(); }) }, "Отменить")),
      Progress(r)))));
  };

  const loadResults = async () => {
    const data = await GET("/api/requests?limit=30");
    const items = data.requests.filter((r) => r.purpose !== "line" && r.status !== "queued" && r.status !== "running").slice(0, 10);
    clear(results);
    if (!items.length) { results.appendChild(h("div", { class: "empty card", text: "Здесь появятся готовые записи" })); return; }
    results.appendChild(h("div", { class: "card list" }, items.map(RequestItem)));
  };

  renderActive(); renderOffline();
  await loadResults();
  return {
    onState(st, finished) { renderActive(); renderOffline(); if (finished.some((r) => r.purpose !== "line")) loadResults(); },
  };
}

function RequestItem(r) {
  const label = { quick: "Озвучка", preview: "Проба", line: "Реплика проекта" }[r.purpose];
  const status = { done: null, failed: h("span", { class: "badge bad", text: "ошибка" }), canceled: h("span", { class: "badge", text: "отменено" }),
    queued: h("span", { class: "badge warn", text: "в очереди" }), running: h("span", { class: "badge warn", text: "озвучивается" }) }[r.status];
  return h("div", { class: "item stack" },
    h("div", { class: "row between" }, h("small", { class: "muted", text: `${r.user_id && S.me && r.user_id !== S.me.user.id ? `${r.user_name} · ` : ""}${label} · ${r.voice_name || voiceName(r.voice_id)}${r.mood ? ` · ${r.mood}` : ""} · ${fmtTime(r.created_at)}` }), status),
    h("div", { class: "clamp2", text: r.text }),
    r.error && r.status === "failed" ? h("small", { class: "faint", text: r.error }) : null,
    r.take && !r.take.deleted ? h("div", { class: "row" }, h("div", { class: "grow" }, Player(`/api/takes/${r.take.id}/audio`, r.take.duration_ms)), Downloads(`/api/takes/${r.take.id}/audio`)) : null,
    r.take && !r.take.deleted ? PinButton(r.take, r.voice_id) : null,
    r.take && r.take.deleted ? h("small", { class: "faint", text: "Запись удалена" }) : null,
    r.project_id ? h("a", { href: `#/projects/${r.project_id}`, class: "small" }, "Открыть проект →") : null,
    (r.status === "queued" || r.status === "running") && (!r.user_id || r.user_id === S.me.user.id) ? h("div", {}, h("button", { class: "ghost small", onclick: busy(async () => { await POST(`/api/requests/${r.id}/cancel`); poll(); }) }, "Отменить")) : null);
}

// ---------- projects ----------
async function viewProjects(main) {
  const list = h("div");
  const title = h("input", { placeholder: "Например: Сказка на ночь", maxlength: 120 });
  const voice = VoiceSelect(Number(localStorage.getItem("oel.voice")) || null);
  const mood = MoodInput("");
  const script = h("textarea", { class: "big", placeholder: "Вставьте сценарий: каждая строка станет отдельной репликой. Можно оставить пустым и написать его вместе с ассистентом." });
  const form = h("details", { class: "card more" }, h("summary", { text: "Новый проект" }), h("div", { class: "stack" },
    h("div", {}, h("label", { text: "Название" }), title),
    h("div", { class: "grid2" }, h("div", {}, h("label", { text: "Голос" }), voice), h("div", {}, h("label", { text: "Подача" }), mood.el)),
    h("div", {}, h("label", { text: "Сценарий" }), script),
    h("div", { class: "actions" }, h("button", {
      class: "primary", onclick: busy(async () => {
        if (!title.value.trim()) return toast("Назовите проект", "bad");
        const r = await POST("/api/projects", { title: title.value.trim(), voice_id: voice.value ? Number(voice.value) : null, mood: mood.input.value || null, text: script.value });
        location.hash = `#/projects/${r.project.id}`;
      }),
    }, "Создать"))));
  main.append(h("div", { class: "pagehead" }, h("h1", { text: "Проекты" })), form, list);
  const data = await GET("/api/projects");
  if (!data.projects.length) { form.open = true; list.appendChild(h("div", { class: "empty", text: "Проектов пока нет" })); return; }
  list.appendChild(h("div", { class: "card list" }, data.projects.map((p) => h("a", { class: "item", href: `#/projects/${p.id}`, style: "display:block;color:inherit;text-decoration:none" },
    h("div", { class: "row between" }, h("span", { class: "title", text: p.title }), p.role !== "owner" ? h("span", { class: "badge", text: `${p.owner_name}${p.role === "editor" ? " · совместный" : " · слушать"}` }) : null),
    h("small", { class: "muted", text: `${p.n_ready} из ${p.n_lines} ${plural(p.n_lines, "реплики", "реплик", "реплик")} озвучено · ${fmtAgo(p.updated_at)}` }),
    p.n_lines ? h("div", { class: "progress", style: "margin-top:8px" }, h("i", { style: `width:${Math.round((p.n_ready / p.n_lines) * 100)}%` })) : null))));
}

async function viewProject(main, id) {
  let data = await GET(`/api/projects/${id}`);
  const canEdit = data.role !== "listener";
  const isOwner = data.role === "owner";
  const lineCards = new Map();
  const linesBox = h("div");
  const toolbar = h("div", { class: "card stack" });
  const chatCol = h("div", { class: "chat-col" });
  const linesCol = h("div");
  const layout = h("div", { class: "project-layout" }, linesCol, chatCol);
  const seg = h("div", { class: "seg mobile-only" });

  const reload = async () => { data = await GET(`/api/projects/${id}`, { quiet: true }); renderToolbar(); syncLines(); };

  // --- header ---
  const p = data.project;
  const title = h("input", { value: p.title, maxlength: 120, style: "font-family:var(--serif);font-size:1.4rem;font-weight:600;background:transparent;border-color:transparent;padding-left:0", disabled: !canEdit });
  title.addEventListener("change", () => PATCH(`/api/projects/${id}`, { title: title.value }));
  const voice = VoiceSelect(p.voice_id);
  voice.disabled = !canEdit;
  voice.addEventListener("change", () => PATCH(`/api/projects/${id}`, { voice_id: voice.value ? Number(voice.value) : null }).then(() => { data.project.voice_id = Number(voice.value); }));
  const mood = MoodInput(p.mood);
  mood.input.disabled = !canEdit;
  mood.input.addEventListener("change", () => PATCH(`/api/projects/${id}`, { mood: mood.input.value || null }).then(() => { data.project.mood = mood.input.value; syncLines(true); }));
  const pause = h("input", { type: "number", min: 0, max: 10000, step: 50, value: p.pause_ms, disabled: !canEdit });
  pause.addEventListener("change", () => PATCH(`/api/projects/${id}`, { pause_ms: Number(pause.value) || 0 }));
  const params = ParamsEditor(p.params, { withSeed: false });
  const saveParams = h("button", { class: "small", onclick: busy(async () => { await PATCH(`/api/projects/${id}`, { params: params.value() }); toast("Сохранено"); }) }, "Сохранить настройки");

  const header = h("div", { class: "card stack" },
    h("div", { class: "row between nowrap" }, h("a", { href: "#/projects", class: "small", text: "← Проекты" }), h("span", { class: "badge", text: { owner: "мой проект", editor: "совместный", listener: "только слушать" }[data.role] })),
    title,
    h("div", { class: "grid2" }, h("div", {}, h("label", { text: "Голос проекта" }), voice), h("div", {}, h("label", { text: "Подача по умолчанию" }), mood.el)),
    canEdit ? h("details", { class: "more" }, h("summary", { text: "Пауза, качество, словарь, доступ" }), h("div", { class: "stack" },
      h("div", { style: "max-width:220px" }, h("label", { text: "Пауза между репликами, мс" }), pause),
      params.el, h("div", {}, saveParams),
      ProjectDictionary(id),
      isOwner ? ProjectMembers(data) : null)) : null);

  // --- toolbar: synth missing, join, renders ---
  function renderToolbar() {
    clear(toolbar);
    const lines = data.lines;
    const missing = lines.filter((l) => !l.selected_take_id && !l.active).length;
    const working = lines.filter((l) => l.active).length;
    const ready = lines.filter((l) => l.selected_take_id).length;
    toolbar.append(
      h("div", { class: "row between" },
        h("span", { class: "muted", text: `${ready} из ${lines.length} озвучено${working ? ` · ${working} в работе` : ""}` }),
        h("div", { class: "progress grow", style: "max-width:220px" }, h("i", { style: `width:${lines.length ? Math.round((ready / lines.length) * 100) : 0}%` }))),
      canEdit ? h("div", { class: "actions" },
        h("button", { class: missing ? "primary" : "", disabled: !missing, onclick: busy(async () => { const r = await POST(`/api/projects/${id}/synth`, { only_missing: true }); toast(`В очереди: ${r.queued}`); await reload(); poll(); }) },
          icon("wave"), missing ? `Озвучить недостающие (${missing})` : "Всё озвучено"),
        h("button", { disabled: ready !== lines.length || !lines.length, onclick: busy(async () => { await POST(`/api/projects/${id}/render`); toast("Запись собрана"); await reload(); }) }, "Собрать запись")) : null);
    if (data.renders.length) {
      const [last, ...older] = data.renders;
      toolbar.append(h("div", { class: "stack" },
        h("small", { class: "muted", text: `Целиком · ${fmtTime(last.created_at)} · ${last.lines} ${plural(last.lines, "реплика", "реплики", "реплик")}` }),
        h("div", { class: "row" }, h("div", { class: "grow" }, Player(`/api/renders/${last.id}/audio`, last.duration_ms)), Downloads(`/api/renders/${last.id}/audio`)),
        older.length ? h("details", { class: "more" }, h("summary", { text: `Прошлые сборки (${older.length})` }), h("div", { class: "stack" }, older.map((r) =>
          h("div", { class: "row" }, h("small", { class: "muted", text: fmtTime(r.created_at) }), h("div", { class: "grow" }, Player(`/api/renders/${r.id}/audio`, r.duration_ms)), Downloads(`/api/renders/${r.id}/audio`),
            canEdit ? h("button", { class: "icon ghost", title: "Удалить", onclick: busy(async () => { await DEL(`/api/renders/${r.id}`); await reload(); }) }, icon("trash")) : null)))) : null));
    }
  }

  // --- lines ---
  function syncLines(force = false) {
    const ids = data.lines.map((l) => l.id);
    const order = [...linesBox.children].map((c) => Number(c.dataset.id));
    if (force || ids.join() !== order.join()) {
      const keep = new Map(lineCards);
      lineCards.clear();
      clear(linesBox);
      data.lines.forEach((l, i) => {
        const card = keep.get(l.id) && !force ? keep.get(l.id) : LineCard(l);
        card.setIndex(i + 1);
        card.update(l);
        lineCards.set(l.id, card);
        linesBox.appendChild(card.el);
      });
      if (!data.lines.length) linesBox.appendChild(h("div", { class: "empty card", text: canEdit ? "Реплик пока нет — добавьте ниже или попросите ассистента написать сценарий" : "Реплик пока нет" }));
    } else {
      data.lines.forEach((l) => lineCards.get(l.id).update(l));
    }
  }

  function LineCard(line) {
    let current = line;
    const num = h("span", { class: "num" });
    const text = h("textarea", { value: line.text, maxlength: 5000, disabled: !canEdit, rows: 2 });
    text.addEventListener("change", async () => {
      if (!text.value.trim()) { text.value = current.text; return; }
      await PATCH(`/api/lines/${line.id}`, { text: text.value });
      current.text = text.value;
    });
    const v = VoiceSelect(line.voice_id, { allowDefault: true });
    v.disabled = !canEdit;
    v.addEventListener("change", () => PATCH(`/api/lines/${line.id}`, { voice_id: v.value ? Number(v.value) : null }));
    const m = h("input", { value: line.mood || "", placeholder: data.project.mood || "подача", maxlength: 300, disabled: !canEdit });
    m.addEventListener("change", () => PATCH(`/api/lines/${line.id}`, { mood: m.value || null }));
    const ps = h("input", { type: "number", min: 0, step: 50, placeholder: `${data.project.pause_ms} мс`, value: line.pause_after_ms ?? "", disabled: !canEdit, title: "Пауза после реплики, мс" });
    ps.addEventListener("change", () => PATCH(`/api/lines/${line.id}`, { pause_after_ms: ps.value === "" ? null : Number(ps.value) }));
    const status = h("div", { class: "stack" });
    const synthBtn = h("button", { class: "small", onclick: busy(async () => { await POST(`/api/lines/${line.id}/synth`, {}); await reload(); poll(); }) });
    const tools = canEdit ? h("div", { class: "actions", style: "margin-top:8px" }, synthBtn,
      h("button", { class: "icon ghost", title: "Выше", onclick: busy(async () => { await PATCH(`/api/lines/${line.id}`, { move: "up" }); await reload(); }) }, icon("up")),
      h("button", { class: "icon ghost", title: "Ниже", onclick: busy(async () => { await PATCH(`/api/lines/${line.id}`, { move: "down" }); await reload(); }) }, icon("down")),
      h("button", { class: "icon ghost", title: "Реплика ниже", onclick: busy(async () => { await POST(`/api/projects/${id}/lines`, { text: "…", after_line_id: line.id }); await reload(); }) }, icon("plus")),
      h("div", { class: "grow" }),
      h("button", { class: "icon ghost danger", title: "Удалить реплику", onclick: busy(async () => { if (!confirm("Удалить реплику вместе с её версиями?")) return; await DEL(`/api/lines/${line.id}`); await reload(); }) }, icon("trash"))) : null;
    const el = h("div", { class: "card tight line-card", "data-id": line.id },
      h("div", { class: "row nowrap", style: "align-items:flex-start" }, num, h("div", { class: "grow" }, text)),
      canEdit ? h("details", { class: "more" }, h("summary", { text: "Голос, подача, пауза" }), h("div", { class: "meta" }, v, m, ps)) : null,
      status, tools);
    let sig = "";
    return {
      el,
      setIndex(i) { num.textContent = i; },
      update(l) {
        current = l;
        if (document.activeElement !== text && text.value !== l.text) text.value = l.text;
        m.placeholder = data.project.mood || "подача";
        const nsig = JSON.stringify([l.selected_take_id, l.takes.map((t) => t.id), l.active && [l.active.status, Math.round((l.active.progress || 0) * 20), l.active.stage, l.active.queue_position], l.error]);
        if (nsig === sig) return;
        sig = nsig;
        clear(status);
        el.classList.toggle("selected", !!l.selected_take_id);
        synthBtn.textContent = l.takes.length ? "Новая версия" : "Озвучить";
        synthBtn.disabled = !!l.active;
        if (l.active) {
          status.append(h("div", { class: "row nowrap" }, h("div", { class: "grow" }, Progress(l.active)),
            canEdit ? h("button", { class: "ghost small", onclick: busy(async () => { await POST(`/api/requests/${l.active.id}/cancel`); await reload(); }) }, "Отменить") : null));
        } else if (l.error) {
          status.append(h("small", { class: "badge bad", text: `Ошибка: ${l.error}` }));
        }
        const sel = l.takes.find((t) => t.id === l.selected_take_id);
        if (sel) status.append(h("div", { class: "row" }, h("div", { class: "grow" }, Player(`/api/takes/${sel.id}/audio`, sel.duration_ms)), Downloads(`/api/takes/${sel.id}/audio`), PinButton(sel, sel.voice_id)));
        if (l.takes.length > 1) {
          const n = l.takes.length;
          status.append(h("div", { class: "row" }, h("small", { class: "muted", text: "Версии:" }), h("div", { class: "versions" }, l.takes.slice().reverse().map((t, i) => h("span", {
            class: `chip${t.id === l.selected_take_id ? " on" : ""}`,
            title: `${fmtTime(t.created_at)}${t.mood ? ` · ${t.mood}` : ""} · seed ${t.params.seed ?? "—"}`,
            text: `${i + 1}${t.keep ? " ★" : ""}`,
            onclick: busy(async () => {
              if (canEdit && t.id !== l.selected_take_id) { await PATCH(`/api/lines/${l.id}`, { selected_take_id: t.id }); await reload(); }
              const card = lineCards.get(l.id);
              const pl = card && card.el.querySelector(".player");
              if (pl) pl.play();
            }),
          }))), canEdit && sel ? h("button", { class: "ghost small", title: "Сохранить версию: не удалять через 30 дней", onclick: busy(async () => { await PATCH(`/api/takes/${sel.id}`, { keep: !sel.keep }); await reload(); }) }, sel.keep ? "★ сохранена" : "☆ сохранить") : null));
          if (n > 1 && canEdit) status.append(h("small", { class: "faint", text: "Невыбранные версии удаляются через 30 дней, если не отмечены звёздочкой." }));
        }
      },
    };
  }

  const newLine = h("textarea", { placeholder: "Новая реплика…", rows: 2, maxlength: 5000 });
  const importBox = h("textarea", { class: "big", placeholder: "Каждая строка — отдельная реплика; добавятся в конец" });
  const addArea = canEdit ? h("div", { class: "card stack" }, newLine, h("div", { class: "actions" },
    h("button", { onclick: busy(async () => { if (!newLine.value.trim()) return; await POST(`/api/projects/${id}/lines`, { text: newLine.value }); newLine.value = ""; await reload(); }) }, icon("plus"), "Добавить реплику")),
    h("details", { class: "more" }, h("summary", { text: "Вставить много строк" }), h("div", { class: "stack" }, importBox,
      h("button", { onclick: busy(async () => { const r = await POST(`/api/projects/${id}/import`, { text: importBox.value }); importBox.value = ""; toast(`Добавлено: ${r.added}`); await reload(); }) }, "Добавить строки")))) : null;

  linesCol.append(toolbar, linesBox, addArea);

  // --- assistant ---
  let chat = null;
  if (S.me.codex.enabled && canEdit) {
    chat = await CodexPanel(id, data, reload);
    chatCol.appendChild(chat.el);
    layout.classList.add("with-chat");
    const showLines = h("button", { class: "on", text: "Реплики" });
    const showChat = h("button", { text: "Ассистент" });
    const toggle = (toChat) => {
      showLines.classList.toggle("on", !toChat); showChat.classList.toggle("on", toChat);
      linesCol.classList.toggle("hide-mobile", toChat); chatCol.classList.toggle("hide-mobile", !toChat);
    };
    showLines.onclick = () => toggle(false); showChat.onclick = () => toggle(true);
    seg.append(showLines, showChat);
    toggle(false);
  }

  main.append(header, chat ? h("div", { style: "margin-bottom:12px" }, seg) : null, layout);
  renderToolbar();
  syncLines(true);

  return {
    onState(st, finished) {
      const mineActive = st.active.some((r) => r.project_id === Number(id));
      const mineFinished = finished.some((r) => r.project_id === Number(id));
      if (mineActive || mineFinished || data.lines.some((l) => l.active)) reload();
    },
    destroy() { if (chat) chat.destroy(); },
  };
}

function ProjectDictionary(projectId) {
  const box = h("div", { class: "stack" });
  const word = h("input", { placeholder: "слово", maxlength: 100 });
  const repl = h("input", { placeholder: "как произносить: зАмок, Эс-Мэ-Эс", maxlength: 200 });
  const load = async () => {
    const d = await GET(`/api/dictionary?project_id=${projectId}`);
    clear(box);
    box.append(h("h3", { text: "Словарь проекта" }),
      h("small", { class: "faint", text: "Дополняет ваш личный словарь. Ударение — заглавной гласной." }),
      d.project.length ? h("div", { class: "list" }, d.project.map((e) => h("div", { class: "item row between nowrap" },
        h("span", {}, h("b", { text: e.word }), " → ", e.replacement), h("button", { class: "icon ghost", title: "Удалить", onclick: busy(async () => { await DEL(`/api/dictionary/${e.id}`); load(); }) }, icon("x"))))) : null,
      h("div", { class: "row nowrap" }, word, repl, h("button", { class: "small", onclick: busy(async () => {
        if (!word.value.trim() || !repl.value.trim()) return;
        await POST("/api/dictionary", { word: word.value, replacement: repl.value, project_id: Number(projectId) });
        word.value = ""; repl.value = ""; load();
      }) }, "Добавить")));
  };
  load();
  return box;
}

function ProjectMembers(data) {
  const login = h("input", { placeholder: "логин", autocapitalize: "none" });
  const role = h("select", {}, h("option", { value: "editor", text: "может править" }), h("option", { value: "listener", text: "только слушать" }));
  return h("div", { class: "stack" }, h("h3", { text: "Доступ" }),
    data.members.length ? h("div", { class: "list" }, data.members.map((m) => h("div", { class: "item row between" },
      h("span", { text: `${m.display_name} (${m.login}) — ${m.role === "editor" ? "может править" : "только слушать"}` }),
      h("button", { class: "ghost small", onclick: busy(async () => { await DEL(`/api/projects/${data.project.id}/members/${m.id}`); location.reload(); }) }, "Убрать")))) : h("small", { class: "faint", text: "Проект видите только вы" }),
    h("div", { class: "row nowrap" }, login, role, h("button", { class: "small", onclick: busy(async () => { await POST(`/api/projects/${data.project.id}/members`, { login: login.value, role: role.value }); toast("Доступ выдан"); location.reload(); }) }, "Дать доступ")));
}

const OP_TEXT = {
  edit_line: (o, n) => `Изменить реплику ${n(o.line_id)}${o.text ? `: «${o.text}»` : ""}${o.mood ? ` · подача: ${o.mood}` : ""}${o.voice_id ? ` · голос: ${voiceName(o.voice_id)}` : ""}`,
  insert_line: (o, n) => `Добавить реплику${o.after_line_id ? ` после ${n(o.after_line_id)}` : " в конец"}: «${o.text}»${o.mood ? ` · ${o.mood}` : ""}`,
  delete_line: (o, n) => `Удалить реплику ${n(o.line_id)}`,
  set_dictionary: (o) => `Словарь: ${o.word} → ${o.replacement}`,
  synthesize: (o, n) => (o.line_ids ? `Озвучить реплики ${o.line_ids.map(n).join(", ")}` : "Озвучить изменённые реплики"),
};

const EFFORT_TEXT = { minimal: "минимум", low: "быстро", medium: "обычно", high: "вдумчиво", xhigh: "очень вдумчиво", max: "максимум", ultra: "ультра" };

// The model and reasoning effort are one choice for the whole studio; only the admin changes it.
function CodexChoice(status) {
  const model = h("select", {});
  const effort = h("select", {});
  const fillEfforts = (cur) => {
    const m = status.models.find((x) => x.id === model.value) || {};
    const list = m.efforts && m.efforts.length ? m.efforts : ["low", "medium", "high"];
    clear(effort);
    list.forEach((e) => effort.appendChild(h("option", { value: e, text: EFFORT_TEXT[e] || e, selected: e === cur })));
    if (!list.includes(cur)) effort.value = m.default_effort && list.includes(m.default_effort) ? m.default_effort : list[0];
  };
  status.models.forEach((m) => model.appendChild(h("option", { value: m.id, text: m.name, selected: m.id === status.model })));
  fillEfforts(status.effort);
  const save = busy(async () => {
    const r = await POST("/api/admin/codex", { model: model.value, effort: effort.value });
    status.model = r.model; status.effort = r.effort;
    toast(`Для всех: ${model.selectedOptions[0]?.text || r.model} · ${EFFORT_TEXT[r.effort] || r.effort}`);
  });
  model.addEventListener("change", () => { fillEfforts(effort.value); save(); });
  effort.addEventListener("change", save);
  return h("div", { class: "grow row nowrap", title: "Модель и уровень размышлений для всех участников" }, model, effort);
}

function codexChoiceText(status) {
  const m = status.models.find((x) => x.id === status.model);
  return `${m ? m.name : status.model || "модель по умолчанию"} · ${EFFORT_TEXT[status.effort] || status.effort || "обычно"}`;
}

async function CodexPanel(projectId, data, reloadProject) {
  const el = h("div", { class: "card stack" });
  let status;
  try { status = await GET("/api/codex/status", { quiet: true }); } catch { status = { enabled: false, reason: "Ассистент недоступен" }; }
  const msgs = h("div", { class: "chat" });
  const input = h("textarea", { placeholder: "Например: «Напиши сценарий поздравления на 6 реплик» или «Сделай третью реплику нежнее и озвучь её»", rows: 3 });
  const send = h("button", { class: "primary small" }, icon("spark"), "Отправить");
  let timer = null;
  let destroyed = false;

  el.append(h("div", { class: "row between" }, h("h3", { text: "Ассистент", style: "margin:0" }), h("button", { class: "ghost small", title: "Начать разговор заново", onclick: busy(async () => { if (!confirm("Начать разговор с ассистентом заново?")) return; await POST(`/api/projects/${projectId}/codex/reset`); load(); }) }, "Новый разговор")));
  if (!status.ready) {
    el.append(h("p", { class: "muted", text: status.reason || "Ассистент недоступен" }));
    return { el, destroy() {} };
  }
  const choice = status.can_choose ? CodexChoice(status) : h("small", { class: "grow faint", text: codexChoiceText(status) });

  const lineNo = (lid) => { const i = data.lines.findIndex((l) => l.id === lid); return i >= 0 ? `№${i + 1}` : `#${lid}`; };

  function Proposal(m) {
    const checks = m.operations.map(() => h("input", { type: "checkbox", checked: true }));
    const applied = !!m.applied_at;
    const box = h("div", { class: "msg assistant" }, m.text);
    if (m.operations.length) {
      box.append(h("div", { style: "margin-top:8px" }, m.operations.map((o, i) => h("label", { class: "op" }, applied ? null : checks[i], h("span", { text: (OP_TEXT[o.op] || (() => o.op))(o, lineNo) })))));
      if (applied) box.append(h("small", { class: "faint", text: "Применено" }));
      else {
        const apply = (synth) => busy(async () => {
          const indices = checks.map((c, i) => (c.checked ? i : -1)).filter((i) => i >= 0);
          const r = await POST(`/api/projects/${projectId}/codex/${m.id}/apply`, { indices, synthesize_changed: synth });
          toast(`Изменено: ${r.changed}${r.queued ? `, в очереди: ${r.queued}` : ""}${r.skipped.length ? ` · пропущено: ${r.skipped.length}` : ""}`);
          await reloadProject(); load(); poll();
        });
        box.append(h("div", { class: "actions", style: "margin-top:10px" }, h("button", { class: "small", onclick: apply(false) }, "Применить"), h("button", { class: "small primary", onclick: apply(true) }, "Применить и озвучить")));
      }
    }
    return box;
  }

  async function load() {
    if (destroyed) return;
    const d = await GET(`/api/projects/${projectId}/codex`, { quiet: true }).catch(() => null);
    if (!d) return;
    const atBottom = msgs.scrollHeight - msgs.scrollTop - msgs.clientHeight < 40;
    clear(msgs);
    if (!d.messages.length) msgs.appendChild(h("small", { class: "faint", text: "Ассистент видит реплики проекта, голоса и словарь. Он предлагает правки — применяете вы." }));
    d.messages.forEach((m) => {
      if (m.role === "user") msgs.appendChild(h("div", { class: "msg user", text: m.text }));
      else if (m.status === "pending") msgs.appendChild(h("div", { class: "msg assistant" }, h("div", { class: "progress indet", style: "width:120px" }, h("i"))));
      else if (m.status === "error") msgs.appendChild(h("div", { class: "msg assistant error", text: m.text }));
      else msgs.appendChild(Proposal(m));
    });
    if (atBottom || d.messages.some((m) => m.status === "pending")) msgs.scrollTop = msgs.scrollHeight;
    const pending = d.messages.some((m) => m.status === "pending");
    send.disabled = pending;
    clearTimeout(timer);
    if (pending) timer = setTimeout(load, 2000);
  }

  send.addEventListener("click", busy(async () => {
    const text = input.value.trim();
    if (!text) return;
    await POST(`/api/projects/${projectId}/codex`, { message: text });
    input.value = "";
    load();
  }));
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send.click(); });
  el.append(msgs, input, h("div", { class: "row" }, choice, send));
  load();
  return { el, destroy() { destroyed = true; clearTimeout(timer); } };
}

// ---------- voices ----------
const READ_ALOUD = "Вечер был тихим и тёплым. Мы шли вдоль моря, и казалось, что время остановилось. Я помню каждую мелочь: запах соли, мягкий свет фонарей и твой смех.";
const LANGS = [["ru", "русский"], ["en", "английский"], ["es", "испанский"], ["fr", "французский"], ["ar", "арабский"]];

async function viewVoices(main) {
  const list = h("div");
  const adder = h("div", { class: "card stack" });
  main.append(h("div", { class: "pagehead" }, h("h1", { text: "Голоса" })), adder, list);

  const renderList = () => {
    clear(list);
    if (!S.voices.length) { list.appendChild(h("div", { class: "empty", text: "Голосов пока нет. Запишите свой или опишите голос словами." })); return; }
    if (S.voices.some((v) => v.kind === "design")) list.appendChild(h("p", { class: "faint", style: "margin:0 0 10px", text: DESIGN_HINT }));
    list.appendChild(h("div", { class: "card list" }, S.voices.map(VoiceItem)));
  };

  function VoiceItem(v) {
    const transcript = h("textarea", { value: v.transcript || "", rows: 2, placeholder: "Что сказано в образце — дословно" });
    const descEdit = h("textarea", { value: v.description || "", rows: 2, maxlength: 400 });
    return h("div", { class: "item stack" },
      h("div", { class: "row between" },
        h("span", { class: "title", text: v.name }),
        h("div", { class: "row" },
          h("span", { class: "badge", text: v.kind === "design" ? "по описанию" : `образец · ${fmtDur(v.duration_ms)}` }),
          v.status === "processing" ? h("span", { class: "badge warn", text: "ждёт расшифровки" }) : null,
          v.preset ? h("span", { class: "badge", text: "готовый" }) : !v.mine ? h("span", { class: "badge", text: v.owner_name ? `голос: ${v.owner_name}` : "общий" }) : null)),
      v.description ? h("small", { class: "muted", text: v.description }) : null,
      v.has_sample ? Player(`/api/voices/${v.id}/sample`, v.duration_ms) : null,
      v.editable ? h("details", { class: "more" }, h("summary", { text: "Настройки" }), h("div", { class: "stack" },
        v.kind === "design" ? h("div", {}, h("label", { text: "Описание голоса" }), descEdit,
          h("div", { class: "actions", style: "margin-top:6px" },
            h("button", { class: "small", onclick: busy(async () => { await PATCH(`/api/voices/${v.id}`, { description: descEdit.value }); toast("Сохранено"); await loadVoices(); renderList(); }) }, "Сохранить"))) : null,
        v.kind === "sample" ? h("div", {}, h("label", { text: "Расшифровка образца (точная расшифровка улучшает сходство)" }), transcript,
          h("div", { class: "actions", style: "margin-top:6px" },
            h("button", { class: "small", onclick: busy(async () => { await PATCH(`/api/voices/${v.id}`, { transcript: transcript.value }); toast("Сохранено"); await loadVoices(); renderList(); }) }, "Сохранить"),
            h("button", { class: "small ghost", onclick: busy(async () => { await POST(`/api/voices/${v.id}/transcribe`); toast("Распознаем на ПК"); await loadVoices(); renderList(); }) }, "Распознать заново"))) : null,
        v.preset ? h("small", { class: "faint", text: "Готовый голос виден всем участникам. Менять и удалять его может только администратор." })
          : h("label", { class: "check" }, h("input", { type: "checkbox", checked: v.shared, onchange: (e) => PATCH(`/api/voices/${v.id}`, { shared: e.target.checked }).then(loadVoices) }), "Доступен другим участникам студии"),
        h("div", {}, h("button", { class: "small danger", onclick: busy(async () => { if (!confirm(v.kind === "sample" ? `Удалить голос «${v.name}»? Образец будет удалён и с ПК.` : `Удалить голос «${v.name}»?`)) return; await DEL(`/api/voices/${v.id}`); await loadVoices(); renderList(); }) }, icon("trash"), "Удалить голос")))) : null);
  }

  // --- adder ---
  const mode = { value: "record" };
  const seg = h("div", { class: "seg" });
  const body = h("div", { class: "stack" });
  const modes = [["record", "Записать"], ["file", "Файл"], ["design", "Описать"]];
  const renderSeg = () => { clear(seg); modes.forEach(([k, label]) => seg.appendChild(h("button", { class: mode.value === k ? "on" : "", text: label, onclick: () => { mode.value = k; renderSeg(); renderBody(); } }))); };

  const name = h("input", { placeholder: "Как назвать голос", maxlength: 80 });
  const lang = h("select", {}, LANGS.map(([k, l]) => h("option", { value: k, text: l })));
  const shared = h("input", { type: "checkbox" });
  let blob = null;

  function commonFields() {
    return [h("div", { class: "grid2" }, h("div", {}, h("label", { text: "Название" }), name), h("div", {}, h("label", { text: "Язык" }), lang)),
      h("label", { class: "check" }, shared, "Доступен другим участникам студии")];
  }

  async function upload(file, transcript) {
    if (!name.value.trim()) return toast("Назовите голос", "bad");
    const fd = new FormData();
    fd.append("name", name.value.trim()); fd.append("kind", "sample"); fd.append("language", lang.value);
    fd.append("consent", "true"); fd.append("shared", shared.checked ? "true" : "false");
    if (transcript) fd.append("transcript", transcript);
    fd.append("file", file, file.name || "sample.wav");
    const r = await api("POST", "/api/voices", undefined, { form: fd });
    toast(r.warning || (r.voice.status === "processing" ? "Голос добавлен — расшифровка образца выполнится на ПК" : "Голос добавлен"));
    name.value = ""; blob = null;
    await loadVoices(); renderList(); renderBody();
  }

  function renderBody() {
    clear(body);
    if (mode.value === "record") {
      const exact = h("input", { type: "checkbox", checked: true });
      const meter = h("div", { class: "meter" }, h("i"));
      const timerEl = h("span", { class: "mono", text: "0:00" });
      const preview = h("div");
      const startBtn = h("button", { class: "primary" }, icon("mic"), "Начать запись");
      let rec = null, started = 0, tick = null;
      startBtn.addEventListener("click", async () => {
        if (rec) {
          const result = rec.stop(); rec = null; clearInterval(tick);
          blob = result; startBtn.replaceChildren(icon("mic"), "Записать заново");
          const secs = (Date.now() - started) / 1000;
          clear(preview);
          if (secs < 3) { toast("Слишком коротко — нужно 5–20 секунд", "bad"); blob = null; return; }
          preview.append(Player(URL.createObjectURL(blob), secs * 1000));
          return;
        }
        try { rec = await startRecording((lvl) => { meter.firstChild.style.width = `${Math.min(100, lvl * 140)}%`; }); }
        catch { toast("Нет доступа к микрофону", "bad"); return; }
        started = Date.now();
        clear(preview); blob = null;
        startBtn.replaceChildren(h("span", { class: "rec" }, h("span", { class: "dot" })), "Остановить");
        tick = setInterval(() => { const s = Math.floor((Date.now() - started) / 1000); timerEl.textContent = fmtDur(s * 1000); if (s >= 40) startBtn.click(); }, 250);
      });
      body.append(
        h("p", { class: "muted", text: "Запишите 10–20 секунд спокойной речи в тихой комнате, телефон — в 20–30 см. Можно прочитать этот текст:" }),
        h("div", { class: "readme", text: READ_ALOUD }),
        h("div", { class: "row nowrap" }, startBtn, timerEl, meter), preview,
        h("label", { class: "check" }, exact, "Я прочитал(а) текст выше дословно — он станет расшифровкой образца"),
        ...commonFields(),
        h("div", {}, h("button", { class: "primary", onclick: busy(async () => { if (!blob) return toast("Сначала запишите образец", "bad"); await upload(new File([blob], "recording.wav", { type: "audio/wav" }), exact.checked ? READ_ALOUD : ""); }) }, "Сохранить голос")));
    } else if (mode.value === "file") {
      const file = h("input", { type: "file", accept: S.me.ffmpeg ? "audio/*" : "audio/wav,.wav" });
      const transcript = h("textarea", { rows: 2, placeholder: "Необязательно: что сказано в записи, дословно. Если пусто — распознаем на ПК." });
      body.append(
        h("p", { class: "muted", text: S.me.ffmpeg ? "Подойдёт запись 5–20 секунд чистой речи без музыки (WAV, MP3, M4A…)." : "Подойдёт WAV 5–20 секунд чистой речи без музыки. Другие форматы заработают после установки ffmpeg на сервере." }),
        file, h("div", {}, h("label", { text: "Расшифровка" }), transcript), ...commonFields(),
        h("div", {}, h("button", { class: "primary", onclick: busy(async () => { if (!file.files[0]) return toast("Выберите файл", "bad"); await upload(file.files[0], transcript.value.trim()); }) }, "Сохранить голос")));
    } else {
      const desc = h("textarea", { rows: 3, placeholder: "Например: молодой женский голос, мягкий и тёплый, говорит неспешно", maxlength: 400 });
      body.append(
        h("p", { class: "muted", text: "Голос без образца: модель создаёт его по описанию. Звучание может меняться от версии к версии." }),
        h("div", {}, h("label", { text: "Описание голоса" }), desc), ...commonFields(),
        h("div", {}, h("button", { class: "primary", onclick: busy(async () => {
          if (!name.value.trim() || !desc.value.trim()) return toast("Нужны название и описание", "bad");
          const fd = new FormData();
          fd.append("name", name.value.trim()); fd.append("kind", "design"); fd.append("language", lang.value);
          fd.append("description", desc.value.trim()); fd.append("shared", shared.checked ? "true" : "false");
          await api("POST", "/api/voices", undefined, { form: fd });
          toast("Голос добавлен"); name.value = "";
          await loadVoices(); renderList(); renderBody();
        }) }, "Сохранить голос")));
    }
  }

  adder.append(h("div", { class: "row between" }, h("h2", { text: "Новый голос", style: "margin:0" }), seg), body);
  renderSeg(); renderBody();
  await loadVoices(); renderList();
  return {
    async onState(st) {
      const waiting = S.voices.some((v) => v.status === "processing");
      if (waiting && !st.voices_processing.length) { await loadVoices(); renderList(); }
    },
  };
}

// Record mono PCM in the browser and encode WAV, so recordings work without ffmpeg on the server.
async function startRecording(onLevel) {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: false, noiseSuppression: true, autoGainControl: false } });
  const Ctx = window.AudioContext || window.webkitAudioContext;
  const ctx = new Ctx();
  const src = ctx.createMediaStreamSource(stream);
  const proc = ctx.createScriptProcessor(4096, 1, 1);
  const chunks = [];
  proc.onaudioprocess = (e) => {
    const d = e.inputBuffer.getChannelData(0);
    chunks.push(new Float32Array(d));
    let peak = 0;
    for (let i = 0; i < d.length; i += 16) peak = Math.max(peak, Math.abs(d[i]));
    onLevel(peak);
  };
  src.connect(proc);
  proc.connect(ctx.destination);
  return {
    stop() {
      proc.disconnect(); src.disconnect();
      stream.getTracks().forEach((t) => t.stop());
      const rate = ctx.sampleRate;
      ctx.close();
      return encodeWav(chunks, rate);
    },
  };
}
function encodeWav(chunks, rate) {
  const length = chunks.reduce((n, c) => n + c.length, 0);
  const buf = new ArrayBuffer(44 + length * 2);
  const v = new DataView(buf);
  const str = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  str(0, "RIFF"); v.setUint32(4, 36 + length * 2, true); str(8, "WAVE"); str(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, "data"); v.setUint32(40, length * 2, true);
  let o = 44;
  for (const c of chunks) for (let i = 0; i < c.length; i++, o += 2) { const s = Math.max(-1, Math.min(1, c[i])); v.setInt16(o, s < 0 ? s * 0x8000 : s * 0x7fff, true); }
  return new Blob([buf], { type: "audio/wav" });
}

// ---------- history ----------
async function viewHistory(main) {
  const list = h("div", { class: "card list" });
  const more = h("button", { text: "Показать ещё" });
  let before = null;
  const isAdmin = S.me.user.role === "admin";
  // The admin sees everyone's records by default; the choice is remembered.
  let who = isAdmin ? (localStorage.getItem("oel.historyWho") ?? "all") : "";
  const whoSel = h("select", { style: "max-width:220px" }, h("option", { value: "all", text: "Все участники" }), h("option", { value: "", text: "Мои записи" }));
  if (isAdmin) {
    whoSel.value = who === "" || who === "all" ? who : "all";
    GET("/api/admin/users", { quiet: true }).then((d) => {
      d.users.filter((u) => u.id !== S.me.user.id).forEach((u) => whoSel.appendChild(h("option", { value: String(u.id), text: u.display_name })));
      if (who !== "" && who !== "all") { whoSel.value = who; if (whoSel.value !== who) whoSel.value = "all"; }
      if (whoSel.value !== who) { who = whoSel.value; load(true); }
    }).catch(() => {});
    whoSel.addEventListener("change", () => { who = whoSel.value; localStorage.setItem("oel.historyWho", who); load(true); });
  }
  let queueSig = null;
  const load = async (reset) => {
    if (reset) { before = null; clear(list); }
    const d = await GET(`/api/requests?limit=30${before ? `&before=${before}` : ""}${who ? `&user_id=${who}` : ""}`);
    d.requests.forEach((r) => list.appendChild(RequestItem(r)));
    if (d.requests.length) before = d.requests[d.requests.length - 1].id;
    more.classList.toggle("hidden", d.requests.length < 30);
    if (!list.children.length) list.appendChild(h("div", { class: "empty", text: "История пуста" }));
  };
  more.addEventListener("click", busy(() => load(false)));
  main.append(h("div", { class: "pagehead" }, h("h1", { text: "История" }), S.me.user.role === "admin" ? whoSel : null), list, h("div", { class: "actions" }, more));
  await load(true);
  return {
    onState(st, finished) {
      // Other people's work shows up through the shared queue: reload when it moves.
      const sig = who ? `${st.pc.queued_jobs}:${st.pc.running_jobs}` : null;
      const moved = sig !== null && queueSig !== null && sig !== queueSig;
      queueSig = sig;
      if (finished.length || st.active.length || moved) load(true);
    },
  };
}

// ---------- dictionary ----------
async function viewDictionary(main) {
  const list = h("div");
  const word = h("input", { placeholder: "слово или сочетание", maxlength: 100 });
  const repl = h("input", { placeholder: "как произносить", maxlength: 200 });
  const note = h("input", { placeholder: "заметка (необязательно)", maxlength: 200 });
  const test = h("textarea", { rows: 3, placeholder: "Вставьте текст, чтобы увидеть, что уйдёт в синтез" });
  const testOut = h("div", { class: "readme hidden" });
  const load = async () => {
    const d = await GET("/api/dictionary");
    clear(list);
    if (!d.personal.length) { list.appendChild(h("div", { class: "empty", text: "Словарь пуст" })); return; }
    list.appendChild(h("div", { class: "card list" }, d.personal.map((e) => h("div", { class: "item row between nowrap" },
      h("div", { class: "grow" }, h("b", { text: e.word }), " → ", e.replacement, e.note ? h("div", {}, h("small", { class: "faint", text: e.note })) : null),
      h("button", { class: "icon ghost", title: "Удалить", onclick: busy(async () => { await DEL(`/api/dictionary/${e.id}`); load(); }) }, icon("trash"))))));
  };
  main.append(
    h("div", { class: "pagehead" }, h("h1", { text: "Словарь произношений" })),
    h("div", { class: "card stack" },
      h("p", { class: "muted", text: "Замены применяются к тексту перед синтезом, целыми словами и без учёта регистра. Ударение отмечайте заглавной гласной (зАмок), аббревиатуры пишите как слышатся (Эм-Ка-А-Дэ), цифры — словами." }),
      h("div", { class: "grid2" }, word, repl), note,
      h("div", {}, h("button", { class: "primary", onclick: busy(async () => {
        if (!word.value.trim() || !repl.value.trim()) return toast("Заполните слово и произношение", "bad");
        await POST("/api/dictionary", { word: word.value, replacement: repl.value, note: note.value || null });
        word.value = ""; repl.value = ""; note.value = ""; load();
      }) }, "Добавить"))),
    list,
    h("div", { class: "card stack" }, h("h3", { text: "Проверить текст" }), test,
      h("div", {}, h("button", { onclick: busy(async () => { const r = await POST("/api/dictionary/preview", { text: test.value }); testOut.textContent = r.text; testOut.classList.remove("hidden"); }) }, "Показать результат")), testOut));
  await load();
}

// ---------- PC ----------
async function viewPc(main) {
  const card = h("div", { class: "card" });
  const admin = h("div");
  const STATE = { idle: "Свободен", busy: "Озвучивает", gpu_busy: "Видеокарта занята видеосистемой", starting: "Запускается", paused: "Приостановлен", error: "Ошибка", offline: "Выключен или нет связи" };
  const render = () => {
    const pc = S.pc;
    clear(card);
    if (!pc) return;
    if (!pc.registered) { card.append(h("p", { class: "muted", text: "Домашний ПК ещё не подключён к студии." })); return; }
    const caps = pc.capabilities || {};
    card.append(h("dl", { class: "kv" },
      h("dt", { text: "Состояние" }), h("dd", {}, h("span", { class: `badge ${pc.online ? "ok" : ""}`, text: STATE[pc.state] || pc.state }), pc.message && pc.online ? ` ${pc.message}` : ""),
      h("dt", { text: "Последняя связь" }), h("dd", { text: fmtAgo(pc.last_seen) }),
      pc.gpu ? [h("dt", { text: "Видеокарта" }), h("dd", { text: [pc.gpu.name, pc.gpu.lock ? `замок: ${{ free: "свободен", video: "видеосистема", studio: "студия" }[pc.gpu.lock] || pc.gpu.lock}` : null, pc.gpu.memory_used_mb != null ? `${pc.gpu.memory_used_mb} МБ занято` : null].filter(Boolean).join(" · ") })] : null,
      h("dt", { text: "Очередь" }), h("dd", { text: `${pc.queued_jobs} ждут · ${pc.running_jobs} в работе${pc.eta_s ? ` · примерно ${Math.ceil(pc.eta_s / 60)} мин` : ""}` }),
      pc.chars_per_s ? [h("dt", { text: "Скорость" }), h("dd", { text: `${pc.chars_per_s} символов в секунду` })] : null,
      caps.languages ? [h("dt", { text: "Языки" }), h("dd", { text: caps.languages.join(", ") })] : null));
  };
  main.append(h("div", { class: "pagehead" }, h("h1", { text: "Домашний ПК" })), card, admin);
  await poll(); render();
  if (S.me.user.role === "admin") {
    const name = h("input", { value: "home-pc", maxlength: 60 });
    const out = h("div");
    const tokens = h("div", { class: "list" });
    const loadTokens = async () => {
      const d = await GET("/api/admin/workers");
      clear(tokens);
      d.workers.forEach((w) => tokens.appendChild(h("div", { class: "item row between" },
        h("span", {}, h("b", { text: w.name }), h("small", { class: "muted", text: ` · связь: ${fmtAgo(w.last_seen)}` })),
        w.revoked ? h("span", { class: "badge", text: "отозван" }) : h("button", { class: "ghost small danger", onclick: busy(async () => { if (!confirm(`Отозвать токен «${w.name}»? ПК перестанет получать задания.`)) return; await DEL(`/api/admin/workers/${w.id}`); loadTokens(); }) }, "Отозвать"))));
    };
    admin.append(h("div", { class: "card stack" }, h("h2", { text: "Токен для ПК" }),
      h("p", { class: "muted", text: "Токен вставляется в локальную конфигурацию Windows-узла. Показывается один раз. Новый токен с тем же именем заменяет старый." }),
      tokens, h("div", { class: "row nowrap" }, name, h("button", { class: "primary", onclick: busy(async () => {
        const r = await POST("/api/admin/workers", { name: name.value });
        clear(out).append(h("div", { class: "secret mono", text: r.token }), h("div", { class: "actions", style: "margin-top:8px" }, h("button", { class: "small", onclick: () => copy(r.token) }, "Скопировать")));
        loadTokens();
      }) }, "Выпустить")), out));
    loadTokens();
  }
  return { onState: render };
}

// ---------- people (admin) ----------
async function viewPeople(main) {
  if (S.me.user.role !== "admin") { main.append(h("div", { class: "empty", text: "Только для администратора" })); return; }
  const users = h("div", { class: "card list" });
  const out = h("div");
  const showInvite = (inv, who) => clear(out).append(h("div", { class: "card stack" },
    h("b", { text: `Ссылка для ${who}` }), h("div", { class: "secret mono", text: inv.url }),
    h("small", { class: "muted", text: `Действует до ${fmtTime(inv.expires_at)}, одноразовая. По ней задают пароль.` }),
    h("div", {}, h("button", { class: "small", onclick: () => copy(inv.url) }, "Скопировать"))));
  const load = async () => {
    const d = await GET("/api/admin/users");
    clear(users);
    d.users.forEach((u) => users.appendChild(h("div", { class: "item stack" },
      h("div", { class: "row between" }, h("span", {}, h("b", { text: u.display_name }), h("small", { class: "muted", text: ` · ${u.login} · ${u.role === "admin" ? "администратор" : "участник"}` })),
        !u.has_password ? h("span", { class: "badge warn", text: "пароль не задан" }) : u.disabled ? h("span", { class: "badge bad", text: "отключён" }) : null),
      h("div", { class: "row" },
        h("label", { class: "check" }, h("input", { type: "checkbox", checked: u.codex_enabled, onchange: (e) => PATCH(`/api/admin/users/${u.id}`, { codex_enabled: e.target.checked }) }), "Ассистент (Codex)"),
        u.id !== S.me.user.id ? h("label", { class: "check" }, h("input", { type: "checkbox", checked: u.disabled, onchange: (e) => PATCH(`/api/admin/users/${u.id}`, { disabled: e.target.checked }) }), "Отключить вход") : null,
        h("button", { class: "small ghost", onclick: busy(async () => { const r = await POST(`/api/admin/users/${u.id}/invite`); showInvite(r.invite, u.display_name); }) }, u.has_password ? "Ссылка для сброса пароля" : "Новая ссылка"),
        h("button", { class: "small ghost", onclick: busy(async () => { const p = prompt(`Новый пароль для ${u.display_name} (от 6 символов)`); if (!p) return; await POST(`/api/admin/users/${u.id}/password`, { password: p }); toast("Пароль задан"); load(); }) }, "Задать пароль")))));
  };
  const login = h("input", { placeholder: "логин латиницей", autocapitalize: "none", maxlength: 40 });
  const dname = h("input", { placeholder: "имя", maxlength: 80 });
  const upass = h("input", { placeholder: "пароль (или пусто — дать ссылку)", maxlength: 200, autocomplete: "off" });
  const storage = h("div", { class: "card stack" });
  const codex = h("div", { class: "card stack" });
  main.append(h("div", { class: "pagehead" }, h("h1", { text: "Люди и сервер" })), users,
    h("div", { class: "card stack" }, h("h3", { text: "Добавить человека" }), h("div", { class: "grid2" }, login, dname), upass,
      h("div", {}, h("button", { class: "primary", onclick: busy(async () => {
        const r = await POST("/api/admin/users", { login: login.value.trim(), display_name: dname.value.trim() || login.value.trim(), password: upass.value || null });
        if (r.invite) showInvite(r.invite, r.user.display_name); else { clear(out); toast(`${r.user.display_name}: вход по логину ${r.user.login} и заданному паролю`); }
        login.value = ""; dname.value = ""; upass.value = ""; load();
      }) }, "Добавить"))),
    out, storage, codex);
  await load();
  const st = await GET("/api/admin/storage");
  const pct = Math.min(100, Math.round((st.used_bytes / st.cap_bytes) * 100));
  storage.append(h("h3", { text: "Хранилище" }), h("div", { class: "row between" }, h("small", { class: "muted", text: `${fmtBytes(st.used_bytes)} из ${fmtBytes(st.cap_bytes)}` }), h("small", { class: "muted", text: `${pct}%` })),
    h("div", { class: "progress" }, h("i", { style: `width:${pct}%` })),
    h("small", { class: "faint", text: `Невыбранные версии реплик и пробы удаляются через ${st.retention_days} дней. Готовые записи хранятся, пока их не удалят.` }),
    h("div", {}, h("button", { class: "small", onclick: busy(async () => { const r = await POST("/api/admin/cleanup"); toast(`Удалено версий: ${r.takes_removed}`); }) }, "Очистить сейчас")));
  const cs = await GET("/api/codex/status", { quiet: true }).catch(() => ({ enabled: false, reason: "недоступен" }));
  codex.append(h("h3", { text: "Ассистент (Codex)" }),
    cs.ready ? h("p", { text: `Вход выполнен${cs.plan ? ` · план ${cs.plan}` : ""}. Моделей: ${cs.models.length}.` }) : h("p", { class: "muted", text: cs.reason || "Не готов" }),
    cs.ready && cs.can_choose ? h("div", { class: "stack" }, h("label", { text: "Модель и уровень размышлений для всех участников" }), CodexChoice(cs)) : null,
    !cs.ready ? h("small", { class: "faint", text: "Вход в подписку выполняется один раз на сервере: docker compose exec -it studio codex login --device-auth (см. server/README.md, раздел «Codex»)." }) : null);
}

// ---------- account ----------
async function viewMore(main) {
  const cur = h("input", { type: "password", autocomplete: "current-password" });
  const nw = h("input", { type: "password", autocomplete: "new-password", minlength: 6 });
  main.append(h("div", { class: "pagehead" }, h("h1", { text: S.me.user.display_name })),
    h("div", { class: "card list" }, [["#/dictionary", "Словарь произношений", "book"], ["#/pc", "Домашний ПК", "pc"], ...(S.me.user.role === "admin" ? [["#/people", "Люди и сервер", "people"]] : [])].map(([href, label, ic]) =>
      h("a", { class: "item row", href, style: "color:inherit" }, icon(ic), h("span", { text: label })))),
    h("div", { class: "card stack" }, h("h3", { text: "Сменить пароль" }), h("div", { class: "grid2" }, h("div", {}, h("label", { text: "Текущий" }), cur), h("div", {}, h("label", { text: "Новый (от 6 символов)" }), nw)),
      h("div", {}, h("button", { onclick: busy(async () => { await POST("/api/auth/password", { current: cur.value, new: nw.value }); cur.value = ""; nw.value = ""; toast("Пароль изменён"); }) }, "Сменить"))),
    h("div", {}, h("button", { class: "danger", onclick: busy(async () => { await POST("/api/auth/logout"); S.me = null; shell = null; location.hash = "#/login"; }) }, "Выйти")));
}

route();
