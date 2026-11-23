/* LifeOS 前端：原生 ES Module，无构建步骤。 */

import {
  COLOR_SWATCHES,
  EXPRESSIONS,
  EXPRESSION_LABELS,
  SHAPES,
  SHAPE_LABELS,
  actionFor,
  defaultAppearance,
  expressionFromMood,
  hexToRgb,
  hsvToRgb,
  loadLocalAppearance,
  mountPetCanvases,
  normalizeAppearance,
  normalizeHex,
  petMarkup,
  petThumbMarkup,
  setPetAction,
  updatePetMarkup,
  rgbToHex,
  rgbToHsv,
  saveLocalAppearance,
  toPayload,
} from "./pet-cat.js?v=20261114d";

const API = "";
const $ = (sel, root = document) => root.querySelector(sel);
const DOCK_POS_KEY = "lifeos.pet.dock.v1";
const FLOATING_KEY = "lifeos.pet.floating.v1";
const DOCK_SIZES = { small: "小", medium: "中", large: "大" };
const clamp01 = (value) => Math.min(1, Math.max(0, Number(value) || 0));

function loadFloatingPrefs() {
  let stored = {};
  try {
    stored = JSON.parse(localStorage.getItem(FLOATING_KEY) || "{}") || {};
  } catch {
    stored = {};
  }
  const size = Object.prototype.hasOwnProperty.call(DOCK_SIZES, stored.size) ? stored.size : "medium";
  let pos = null;
  if (stored.pos && Number.isFinite(Number(stored.pos.rx)) && Number.isFinite(Number(stored.pos.ry))) {
    pos = { rx: clamp01(stored.pos.rx), ry: clamp01(stored.pos.ry) };
  }
  let legacy = null;
  if (!pos) {
    try {
      const old = JSON.parse(localStorage.getItem(DOCK_POS_KEY) || "null");
      if (old && Number.isFinite(Number(old.x)) && Number.isFinite(Number(old.y))) {
        legacy = { x: Number(old.x), y: Number(old.y) };
      }
    } catch {
      legacy = null;
    }
  }
  return { enabled: stored.enabled !== false, size, pos, legacy };
}

const state = {
  route: "today",
  user: null,
  userWelcomeShown: false,
  modalLocked: false,
  overview: null,
  goals: [],
  tasks: [],
  events: [],
  proposals: [],
  approvalCsrf: null,
  suggestions: [],
  chat: [],
  sessionId: localStorage.getItem("lifeos_session") || null,
  chatBusy: false,
  taskFilter: "open",
  weekStart: startOfWeek(new Date()),
  health: null,
  healthHistory: [],
  pet: null,
  petMeta: null,
  petGrowth: null,
  petHistory: [],
  petPrefs: null,
  petSuggest: null,
  appearance: loadLocalAppearance(),
  appearanceLoaded: false,
  appearancePetId: null,
  appearanceSyncState: "local",
  appearanceError: "",
  appearanceSaveSeq: 0,
  petExpression: "auto",
  petReaction: null,
  dockMenu: false,
  dockBubble: null,
  floating: loadFloatingPrefs(),
  dockMoved: false,
  dockFacing: "right",
  chatPetContext: null,
  chatDraft: "",
  /* 批量提案的草稿：{ [proposalId]: { sel: null|string[], edits: {}, open: [] } } */
  proposalDrafts: {},
  proposalCache: {},
  proposalModalId: null,
  pickEdit: null,
  reduceMotion: window.matchMedia?.("(prefers-reduced-motion: reduce)").matches || false,
  loading: true,
  /* 仅会话内预览，不写入 localStorage、不调用主题接口 */
  palette: "mist",
  theme: "light",
  memories: [],
  memoriesLoaded: false,
};

let appearanceTimer = null;
let dockBubbleTimer = null;
let petReactionTimer = null;
let dockDrag = null;
let wheelDrag = null;

/* ---------------------------------------------------------------- 工具 */
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
));
const icon = (name, cls = "icon") => `<svg class="${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
const pad = (n) => String(n).padStart(2, "0");

/* ---------------------------------------------------------------- 外观预览 */
const PALETTE_KEYS = ["mist", "sage", "rose", "oat", "lilac"];
const THEME_KEYS = ["light", "dark"];
const PALETTE_LABELS = { mist: "雾蓝", sage: "鼠尾草", rose: "烟粉", oat: "燕麦", lilac: "灰紫" };

function applyTheme() {
  const root = document.documentElement;
  if (PALETTE_KEYS.includes(state.palette)) root.dataset.palette = state.palette;
  if (THEME_KEYS.includes(state.theme)) root.dataset.theme = state.theme;
  syncThemeUI();
}

function syncThemeUI() {
  document.querySelectorAll("[data-set-theme]").forEach((btn) => {
    btn.setAttribute("aria-pressed", String(btn.dataset.setTheme === state.theme));
  });
  document.querySelectorAll("[data-set-palette]").forEach((btn) => {
    btn.setAttribute("aria-pressed", String(btn.dataset.setPalette === state.palette));
  });
  const label = $("#style-toggle .label");
  if (label) label.textContent = `外观 · ${PALETTE_LABELS[state.palette] || "雾蓝"}`;
}

function setTheme(name) {
  if (!THEME_KEYS.includes(name)) return;
  state.theme = name;
  applyTheme();
}

function setPalette(name) {
  if (!PALETTE_KEYS.includes(name)) return;
  state.palette = name;
  applyTheme();
}

function toggleStylePanel(force) {
  const panel = $("#style-panel");
  const btn = $("#style-toggle");
  if (!panel || !btn) return;
  const open = typeof force === "boolean" ? force : panel.hidden;
  panel.hidden = !open;
  btn.setAttribute("aria-expanded", String(open));
}

function jumpToSection(id) {
  const el = document.getElementById(id);
  if (!el) return;
  state.quickLockUntil = Date.now() + 900;
  el.scrollIntoView({ behavior: state.reduceMotion ? "auto" : "smooth", block: "start" });
  el.setAttribute("tabindex", "-1");
  el.focus({ preventScroll: true });
  document.querySelectorAll("[data-quick]").forEach((link) => {
    link.setAttribute("aria-current", String(link.dataset.quick === id));
  });
}

let quickObserver = null;
function initQuickNav() {
  if (quickObserver) quickObserver.disconnect();
  const links = [...document.querySelectorAll("[data-quick]")];
  if (!links.length || !("IntersectionObserver" in window)) return;
  const ids = links.map((l) => l.dataset.quick);
  const sections = ids.map((id) => document.getElementById(id)).filter(Boolean);
  quickObserver = new IntersectionObserver((entries) => {
    if (Date.now() < (state.quickLockUntil || 0)) return;
    const visible = entries
      .filter((e) => e.isIntersecting)
      .sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0];
    if (!visible) return;
    const id = visible.target.id;
    document.querySelectorAll("[data-quick]").forEach((link) => {
      link.setAttribute("aria-current", String(link.dataset.quick === id));
    });
  }, { rootMargin: "-20% 0px -55% 0px", threshold: [0.15, 0.4, 0.7] });
  sections.forEach((s) => quickObserver.observe(s));
}

function toDate(value) {
  if (!value) return null;
  const [y, m, d] = String(value).slice(0, 10).split("-").map(Number);
  if (!y) return null;
  return new Date(y, m - 1, d);
}
const iso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const todayISO = () => iso(new Date());
function addDays(d, n) { const c = new Date(d); c.setDate(c.getDate() + n); return c; }
function startOfWeek(d) {
  const c = new Date(d);
  const offset = (c.getDay() + 6) % 7;
  c.setDate(c.getDate() - offset);
  c.setHours(0, 0, 0, 0);
  return c;
}
const WEEK_CN = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];

function dayLabel(value) {
  const d = toDate(value);
  if (!d) return "";
  const diff = Math.round((d - toDate(todayISO())) / 86400000);
  if (diff === 0) return "今天";
  if (diff === 1) return "明天";
  if (diff === 2) return "后天";
  if (diff === -1) return "昨天";
  return `${d.getMonth() + 1}月${d.getDate()}日 ${WEEK_CN[d.getDay()]}`;
}

function fmtDate(value) {
  const d = toDate(value);
  return d ? `${d.getMonth() + 1}月${d.getDate()}日` : "—";
}

function fmtRange(startAt, endAt) {
  const s = String(startAt || "").replace("T", " ");
  const e = String(endAt || "").replace("T", " ");
  return `${s.slice(5, 16)} – ${e.slice(11, 16)}`;
}

function greeting() {
  const h = new Date().getHours();
  if (h < 6) return "夜深了";
  if (h < 11) return "早上好";
  if (h < 14) return "中午好";
  if (h < 18) return "下午好";
  return "晚上好";
}

/* ---------------------------------------------------------------- 用户 */
async function loadUser() {
  try {
    state.user = await api("/api/user", { timeout: 8000 });
  } catch {
    /* 读取失败时保留兜底称呼，不阻塞页面 */
  }
  return state.user;
}

function userName() {
  const name = state.user?.name;
  return typeof name === "string" && name.trim() ? name : "小井";
}

function maybeWelcome() {
  if (!state.user || state.user.registered || state.userWelcomeShown) return;
  state.userWelcomeShown = true;
  openWelcomeModal();
}

function toast(message, type = "") {
  const wrap = $("#toasts");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  wrap.appendChild(el);
  setTimeout(() => {
    el.style.transition = "opacity .3s, transform .3s";
    el.style.opacity = "0";
    el.style.transform = "translateY(6px)";
    setTimeout(() => el.remove(), 320);
  }, 3200);
}

async function api(path, { method = "GET", body, timeout = 180000, headers = {} } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const requestHeaders = {
      ...(body ? { "Content-Type": "application/json" } : {}),
      ...(headers || {}),
    };
    const res = await fetch(`${API}${path}`, {
      method,
      headers: Object.keys(requestHeaders).length ? requestHeaders : undefined,
      body: body ? JSON.stringify(body) : undefined,
      credentials: "same-origin",
      signal: controller.signal,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || data.detail || `请求失败（${res.status}）`);
    return data;
  } catch (err) {
    if (err.name === "AbortError") throw new Error("请求超时，请稍后重试");
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

async function approvalHeaders() {
  if (!state.approvalCsrf) {
    const session = await api("/api/approval/session", { timeout: 8000 });
    state.approvalCsrf = session.csrf;
  }
  return { "X-LifeOS-CSRF": state.approvalCsrf };
}

/* ---------------------------------------------------------------- 数据 */
async function loadOverview() {
  const data = await api("/api/overview");
  state.overview = data;
  state.goals = data.goals || [];
  state.proposals = data.pending_proposals || [];
  state.suggestions = data.suggestions || [];
}

async function ensureMemories() {
  if (state.memoriesLoaded) return;
  try {
    const res = await api("/api/memories", { timeout: 15000 });
    state.memories = res.memories || [];
    state.memoriesLoaded = true;
  } catch (err) {
    state.memories = [];
    state.memoriesLoaded = true;
    toast(err.message, "err");
  }
}

async function loadTasksAndEvents() {
  const start = iso(state.weekStart);
  const end = iso(addDays(state.weekStart, 20));
  const [tasks, events, goals] = await Promise.all([
    api(`/api/tasks?date_from=${iso(addDays(state.weekStart, -7))}&date_to=${end}`),
    api(`/api/events?date_from=${start}&date_to=${iso(addDays(state.weekStart, 27))}`),
    api("/api/goals"),
  ]);
  state.tasks = tasks.tasks || [];
  state.events = events.events || [];
  state.goals = goals.goals || [];
}

async function loadHealth() {
  try {
    const [today, hist] = await Promise.all([
      api("/api/health/today"),
      api("/api/health/history?limit=30"),
    ]);
    state.health = today;
    state.healthHistory = hist.history || [];
  } catch {
    state.health = null;
    state.healthHistory = [];
  }
}

async function loadPet() {
  try {
    const meta = await api("/api/pet", { timeout: 30000 });
    state.petMeta = meta;
    state.pet = meta.pet || null;
    state.petGrowth = null;
    state.petHistory = [];
    state.petPrefs = null;
    state.petSuggest = null;
    if (!state.pet) {
      state.appearanceLoaded = false;
      state.appearancePetId = null;
      state.appearance = normalizeAppearance(state.appearance || loadLocalAppearance());
      return;
    }
    if (!state.appearanceLoaded || state.appearancePetId !== state.pet.id) {
      await loadAppearance(state.pet.id);
    }
    const [growth, hist, prefs, suggest] = await Promise.all([
      api("/api/pet/growth", { timeout: 30000 }).catch(() => null),
      api("/api/pet/interactions?limit=10").catch(() => ({ history: [] })),
      api("/api/pet/preferences").catch(() => null),
      api("/api/pet/suggest").catch(() => null),
    ]);
    state.petGrowth = growth;
    state.petHistory = hist.history || [];
    state.petPrefs = prefs?.values || null;
    state.petSuggest = suggest;
  } catch {
    state.pet = null;
  }
}

async function loadAppearance(petId) {
  try {
    const res = await api("/api/pet/appearance", { timeout: 20000 });
    if (res.appearance) {
      state.appearance = normalizeAppearance(res.appearance);
      saveLocalAppearance(state.appearance);
      state.appearanceSyncState = res.source === "default" ? "default" : "synced";
    } else {
      state.appearance = loadLocalAppearance();
      state.appearanceSyncState = "local";
    }
  } catch {
    // 旧服务或网络异常：外观仍可本地使用，不让宠物页白屏。
    state.appearance = normalizeAppearance(loadLocalAppearance());
    state.appearanceSyncState = "local";
  }
  state.appearanceLoaded = true;
  state.appearancePetId = petId;
}

function currentAppearance() {
  return normalizeAppearance(state.appearance || defaultAppearance());
}

function currentExpression() {
  if (state.petReaction) return actionFor(state.petReaction);
  const s = state.pet?.state || {};
  return expressionFromMood(s.current_mood || "idle", s);
}

function studioExpression() {
  if (state.petExpression && state.petExpression !== "auto") return state.petExpression;
  return currentExpression();
}

function appearanceStatusText() {
  if (!state.pet) return "创建小伙伴后会存入本机数据库";
  const map = {
    synced: "已保存 · 本机数据库 + 当前浏览器",
    default: "默认外观 · 修改后自动保存",
    pending: "更改待保存…",
    saving: "保存中…",
    local: "仅保存在当前浏览器",
    "local-failed": "浏览器无法存储，刷新后可能丢失",
    error: "已存到浏览器 · 服务器同步失败",
  };
  return map[state.appearanceSyncState] || "";
}

function updateAppearanceStatus() {
  const el = $("#pet-appearance-status");
  if (el) el.textContent = appearanceStatusText();
}

async function persistAppearance() {
  clearTimeout(appearanceTimer);
  if (!state.pet) return;
  const payload = toPayload(currentAppearance());
  const seq = ++state.appearanceSaveSeq;
  state.appearanceSyncState = "saving";
  updateAppearanceStatus();
  try {
    await api("/api/pet/appearance", { method: "PUT", body: payload, timeout: 20000 });
    if (seq !== state.appearanceSaveSeq) return;
    state.appearanceSyncState = "synced";
  } catch (err) {
    if (seq !== state.appearanceSaveSeq) return;
    state.appearanceSyncState = "error";
    state.appearanceError = err.message;
  }
  updateAppearanceStatus();
}

function setAppearance(patch, { sync = true } = {}) {
  const next = normalizeAppearance({ ...currentAppearance(), ...patch });
  state.appearance = next;
  const stored = saveLocalAppearance(next);
  state.appearanceSyncState = stored ? "pending" : "local-failed";
  syncAppearanceUI();
  renderPetDock();
  updateAppearanceStatus();
  if (sync) scheduleAppearanceSync();
}

function scheduleAppearanceSync() {
  clearTimeout(appearanceTimer);
  if (!state.pet) return;
  appearanceTimer = setTimeout(() => persistAppearance(), 550);
}

async function refresh() {
  try {
    await Promise.all([loadUser(), loadOverview(), loadTasksAndEvents(), loadHealth(), loadPet()]);
  } catch (err) {
    toast(err.message, "err");
  } finally {
    state.loading = false;
    render();
    renderAgentBadge();
    maybeWelcome();
  }
}

/* ---------------------------------------------------------------- 导航 */
const NAV = [
  { id: "today", label: "首页", en: "Home", icon: "home" },
  { id: "goals", label: "目标", en: "Goals", icon: "target" },
  { id: "tasks", label: "任务", en: "Tasks", icon: "check-square" },
  { id: "calendar", label: "日程", en: "Calendar", icon: "calendar" },
  { id: "health", label: "健康", en: "Health", icon: "heart" },
  { id: "memory", label: "记忆", en: "Memory", icon: "book" },
];

const EXTRA_ROUTES = ["chat", "pet"];
const knownRoute = (id) => NAV.some((n) => n.id === id) || EXTRA_ROUTES.includes(id);

const AGENT_ENGINE_LABELS = {
  "main-agent": "DeepWorks Agent",
  "local-agent": "本地 Agent",
  "local": "本地规则模式",
};

function agentEngineLabel(engine) {
  return AGENT_ENGINE_LABELS[engine] || "";
}

function renderNav() {
  const pending = state.overview?.stats?.pending_proposals || 0;
  $("#nav").innerHTML = NAV.map((item) => `
    <a class="nav-item" href="#/${item.id}" ${state.route === item.id ? 'aria-current="page"' : ""}>
      ${icon(item.icon)}<span class="nav-cn">${item.label}</span>
      ${item.en ? `<span class="nav-en">${item.en}</span>` : ""}
      ${item.id === "today" && pending ? `<span class="badge warn">${pending}</span>` : ""}
    </a>`).join("");
}

async function renderAgentBadge() {
  const dot = $("#agent-dot");
  const text = $("#agent-text");
  try {
    const info = await api("/api/agent/status", { timeout: 8000 });
    const label = agentEngineLabel(info.engine) || info.label || "Agent 状态未知";
    dot.className = info.engine === "main-agent" && info.available !== false ? "dot ok" : "dot warn";
    text.textContent = `${label}${info.degraded ? "（降级）" : ""}`;
    text.title = info.error || info.base || "";
  } catch {
    dot.className = "dot warn";
    text.textContent = "Agent 状态未知";
  }
}

/* ---------------------------------------------------------------- 组件 */
const PROPOSAL_KIND_LABEL = {
  plan_create: "新建目标与计划",
  plan_adjust: "调整计划节奏",
  task_update: "修改任务",
  task_batch_update: "批量调整任务",
  task_delete: "删除任务",
  goal_update: "修改目标",
  event_create: "新建日程",
  event_update: "修改日程",
  event_cancel: "取消日程",
  event_batch: "导入课表",
  memory_confirm: "确认记忆",
};

const PROPOSAL_FIELD_LABEL = {
  title: "标题",
  description: "描述",
  category: "分类",
  status: "状态",
  priority: "优先级",
  success_criteria: "成功标准",
  start_date: "开始日期",
  target_date: "目标日期",
  deadline_at: "截止时间",
  scheduled_date: "安排日期",
  start_time: "开始时间",
  end_time: "结束时间",
  start_at: "开始",
  end_at: "结束",
  duration_min: "时长",
  min_duration_min: "最短时长",
  location: "地点",
  all_day: "全天",
  kind: "类型",
  impact_level: "影响程度",
  goal_id: "所属目标",
};

const PRIORITY_LABEL = { 1: "低", 2: "中", 3: "较高", 4: "高", 5: "紧急" };

function proposalKindLabel(kind) {
  return PROPOSAL_KIND_LABEL[kind] || "待确认变更";
}

function proposalFieldLabel(key) {
  return PROPOSAL_FIELD_LABEL[key] || key;
}

function fmtDayValue(value) {
  const d = toDate(value);
  if (!d) return String(value ?? "—");
  return `${d.getMonth() + 1}月${d.getDate()}日 ${WEEK_CN[d.getDay()]}`;
}

function fmtDateTimeValue(value) {
  const text = String(value ?? "").replace("T", " ");
  if (!text) return "—";
  const day = fmtDayValue(text.slice(0, 10));
  const time = text.slice(11, 16);
  return time ? `${day} ${time}` : day;
}

function fmtTimeRange(startAt, endAt) {
  const s = String(startAt ?? "").replace("T", " ");
  const e = String(endAt ?? "").replace("T", " ");
  if (!s) return "—";
  const day = fmtDayValue(s.slice(0, 10));
  const st = s.slice(11, 16);
  const et = e.slice(11, 16);
  if (!st) return day;
  return `${day} ${st}${et ? ` - ${et}` : ""}`;
}

function fmtProposalValue(key, value) {
  if (value === null || value === undefined || value === "") return "—";
  if (Array.isArray(value)) return value.length ? value.join("、") : "—";
  if (typeof value === "object") return JSON.stringify(value);
  if (key === "priority") return PRIORITY_LABEL[Number(value)] || String(value);
  if (key === "duration_min" || key === "min_duration_min") return `${value} 分钟`;
  if (key === "all_day") return Number(value) ? "全天" : "不设全天";
  if (key === "start_at" || key === "end_at") return fmtDateTimeValue(value);
  if (key === "start_time" || key === "end_time") {
    const text = String(value);
    return text.includes("T") ? fmtDateTimeValue(text) : text;
  }
  if (["scheduled_date", "start_date", "target_date", "deadline_at", "date"].includes(key)) {
    return fmtDayValue(value);
  }
  return String(value);
}

function proposalTarget(title) {
  const text = String(title || "");
  const idx = text.search(/[:：]/);
  return idx >= 0 ? text.slice(idx + 1).trim() : text;
}

function pdRow(label, value) {
  return `<div class="pd-row"><span class="pd-k">${esc(label)}</span><span class="pd-v">${esc(value)}</span></div>`;
}

function pdBlock(label, rows) {
  if (!rows) return "";
  return `<div class="pd-block"><div class="pd-block-title">${esc(label)}</div>${rows}</div>`;
}

function pdFieldTable(before, after) {
  const keys = [];
  for (const key of Object.keys(after || {})) keys.push(key);
  for (const key of Object.keys(before || {})) if (!keys.includes(key)) keys.push(key);
  if (!keys.length) return "";
  const rows = keys.map((key) => `
    <tr>
      <td class="pd-field">${esc(proposalFieldLabel(key))}</td>
      <td class="pd-before">${esc(fmtProposalValue(key, (before || {})[key]))}</td>
      <td class="pd-after">${esc(fmtProposalValue(key, (after || {})[key]))}</td>
    </tr>`).join("");
  return `<div class="pd-table-wrap"><table class="pd-table">
    <thead><tr><th>项目</th><th>现在</th><th>批准后</th></tr></thead>
    <tbody>${rows}</tbody>
  </table></div>`;
}

function taskPreview(tasks, limit = 5) {
  const list = tasks || [];
  if (!list.length) return "";
  const rows = list.slice(0, limit).map((t) => {
    const when = [fmtDayValue(t.scheduled_date || t.date), t.start_time,
      t.duration_min ? `${t.duration_min} 分钟` : ""].filter(Boolean).join(" · ");
    return `<li><span class="pd-li-main">${esc(t.title || t.task_title || "任务")}</span>
      <span class="pd-li-meta">${esc(when)}</span></li>`;
  }).join("");
  const rest = list.length - Math.min(list.length, limit);
  return `<ul class="pd-list">${rows}${rest > 0
    ? `<li class="pd-more">还有 ${rest} 个任务，批准后可在目标详情里查看完整计划</li>` : ""}</ul>`;
}

function proposalCard(p, { compact = false } = {}) {
  const title = p.title || "待确认变更";
  rememberProposal(p);
  const d = describeProposal(p);
  if (p._decided) {
    const approved = p._decided === "approved";
    return `
    <div class="proposal decided">
      <div class="p-head">${icon(approved ? "check" : "alert", "icon icon-sm")}
        <span class="p-title">${esc(title)}</span>
        <span class="badge ${approved ? "ok" : "warn"}" style="margin-left:auto">${approved ? "已批准执行" : "已拒绝"}</span>
      </div>
      <div class="p-body">${d.summary}</div>
    </div>`;
  }
  const items = pickItems(p);
  const selected = items.length ? pickSelection(p).length : 0;
  const approveLabel = items.length ? `提交所选（${selected}）` : "同意并执行";
  return `
    <div class="proposal" data-proposal="${esc(p.id)}" data-compact="${compact ? "1" : "0"}">
      <div class="p-head">${icon("alert", "icon icon-sm")}
        <span class="p-title">${esc(title)}</span>
        <span class="badge warn" style="margin-left:auto">待确认</span>
      </div>
      <div class="p-body">${d.summary}</div>
      ${d.detail ? `<div class="p-detail${items.length ? "" : compact ? " compact" : ""}">${d.detail}</div>` : ""}
      ${items.length ? picksBlock(p, { compact }) : ""}
      <div class="p-actions${items.length ? " with-pick" : ""}">
        ${items.length ? picksBar(p) : ""}
        <div class="pa-btns">
          <button class="btn primary small" data-action="approve-proposal" data-id="${esc(p.id)}"
            ${items.length && !selected ? "disabled" : ""}>${icon("check", "icon icon-sm")} ${approveLabel}</button>
          <button class="btn small" data-action="reject-proposal" data-id="${esc(p.id)}">先不要</button>
          <button class="btn ghost small" data-action="view-proposal" data-id="${esc(p.id)}">查看完整详情</button>
        </div>
      </div>
      <div class="p-foot">${esc(proposalKindLabel(p.kind))} · 批准后由你在此页面确认并立即写入本机数据；Agent 不能代你审批</div>
    </div>`;
}

function markProposalDecided(id, status) {
  let changed = false;
  for (const message of state.chat || []) {
    for (const proposal of message.proposals || []) {
      if (proposal.id === id) {
        proposal._decided = status;
        changed = true;
      }
    }
  }
  if (changed) render();
  return changed;
}

function describeProposal(p) {
  const payload = p.payload || {};
  const diff = (p.diff && typeof p.diff === "object") ? p.diff : {};
  const modified = Boolean(diff.modified);
  const diffBefore = (!modified && diff.before && typeof diff.before === "object") ? diff.before : {};
  const diffAfter = (!modified && diff.after && typeof diff.after === "object") ? diff.after : {};
  const kind = p.kind || "";
  let summary = "这是一项需要你确认的变更。";
  let detail = "";

  if (kind === "plan_create") {
    const goal = payload.goal || {};
    const plan = payload.plan || {};
    const tasks = payload.tasks || [];
    const first = tasks[0] || {};
    summary = `将新建目标「${esc(goal.title || "")}」，并生成 ${tasks.length} 个任务。`;
    detail = pdBlock("将要写入", [
      pdRow("目标", goal.title || "—"),
      goal.category ? pdRow("分类", goal.category) : "",
      pdRow("周期", `${fmtDayValue(goal.start_date)} → ${fmtDayValue(goal.target_date)}`),
      first.duration_min ? pdRow("每次时长", `${first.duration_min} 分钟`) : "",
      first.start_time ? pdRow("固定时间", first.start_time) : "",
      plan.strategy ? pdRow("计划策略", plan.strategy) : "",
      goal.success_criteria ? pdRow("成功标准", goal.success_criteria) : "",
    ].join(""));
  } else if (kind === "plan_adjust") {
    const tasks = payload.tasks || [];
    const first = tasks[0] || {};
    summary = `会把计划改为每天 ${first.duration_min || "?"} 分钟，替换后续 ${tasks.length} 个任务。`;
    detail = pdBlock("调整内容", [
      pdRow("目标", diff.title || proposalTarget(p.title)),
      pdRow("调整前", (diffBefore.strategy || "原计划")),
      pdRow("调整后", payload.strategy || "—"),
      pdRow("新任务", `${tasks.length} 个 · ${fmtDayValue(payload.start_date)} 起`),
      pdRow("旧任务", "从今天起未完成的任务会被新计划替代，历史记录保留"),
    ].join(""));
  } else if (kind === "task_update") {
    const fields = payload.fields || {};
    const target = diff.title || proposalTarget(p.title);
    summary = `将修改任务「${esc(target)}」的 ${Object.keys(fields).length} 项内容。`;
    detail = pdBlock("修改对象", [
      pdRow("任务", target),
      diff.goal_title ? pdRow("所属目标", diff.goal_title) : "",
      modified ? pdRow("说明", "已按你的修改更新，下面是新的改法") : "",
    ].join("")) + pdFieldTable(diffBefore, fields);
  } else if (kind === "goal_update") {
    const fields = payload.fields || {};
    const target = diff.title || proposalTarget(p.title);
    summary = `将修改目标「${esc(target)}」的 ${Object.keys(fields).length} 项内容。`;
    detail = pdBlock("修改对象", pdRow("目标", target)) + pdFieldTable(diffBefore, fields);
  } else if (kind === "event_update") {
    const fields = payload.fields || {};
    const target = diff.title || proposalTarget(p.title);
    summary = `将修改日程「${esc(target)}」的时间/内容。`;
    detail = pdBlock("修改对象", pdRow("日程", target)) + pdFieldTable(diffBefore, fields);
  } else if (kind === "event_cancel") {
    const before = diffBefore;
    const target = before.title || proposalTarget(p.title);
    summary = `将取消日程「${esc(target)}」。`;
    detail = pdBlock("将要取消", [
      pdRow("日程", target),
      pdRow("原时间", fmtTimeRange(before.start_at, before.end_at)),
      before.location ? pdRow("地点", before.location) : "",
      pdRow("取消后", "日历中标记为已取消，记录保留，可追溯"),
    ].join(""));
  } else if (kind === "task_batch_update") {
    const changes = payload.changes || [];
    summary = `将调整 ${changes.length} 个任务的安排。`;
    detail = "";
  } else if (kind === "event_batch") {
    const courses = payload.courses || [];
    const events = payload.events || [];
    const term = payload.term || {};
    summary = `将导入 ${courses.length} 门课，展开为 ${events.length} 个日程。`;
    detail = pdBlock("导入范围", [
      pdRow("学期开始", fmtDayValue(term.start)),
      pdRow("周数", `${term.weeks || 18} 周`),
      pdRow("日程总数", `${events.length} 个`),
      diff.first ? pdRow("首个日程", fmtDateTimeValue(diff.first)) : "",
      diff.last ? pdRow("最后日程", fmtDateTimeValue(diff.last)) : "",
    ].join(""));
  } else if (kind === "memory_confirm") {
    const memory = payload.memory || {};
    summary = `将长期记住：${esc(memory.content || "")}`;
    detail = pdBlock("记忆内容", [
      pdRow("内容", memory.content || "—"),
      memory.key ? pdRow("分类", memory.key) : "",
      memory.type ? pdRow("类型", memory.type) : "",
      memory.source_type ? pdRow("来源", memory.source_type) : "",
    ].join(""));
  } else {
    const fields = payload.fields || diffAfter || {};
    summary = `将执行一项「${esc(proposalKindLabel(kind))}」变更。`;
    detail = pdFieldTable(diffBefore, fields) || pdBlock("变更内容",
      pdRow("摘要", JSON.stringify(payload).slice(0, 400)));
  }

  return { summary, detail };
}

/* --------------------------------------------- 批量提案：勾选与逐项修改 */

function pickItems(p) {
  const payload = p.payload || {};
  if (p.kind === "plan_create" || p.kind === "plan_adjust") {
    return (payload.tasks || []).map((task, index) => ({
      key: `t${index}`, scope: "task", item: task, group: "",
      title: task.title || `任务 ${index + 1}`,
    }));
  }
  if (p.kind === "task_batch_update") {
    return (payload.changes || []).map((change) => {
      const before = change.before || {};
      const fields = change.fields || {};
      return {
        key: String(change.task_id), scope: "task", group: "",
        item: { ...before, ...fields },
        title: change.title || change.task_id,
      };
    });
  }
  if (p.kind === "event_batch") {
    return (payload.events || []).map((event, index) => ({
      key: `e${index}`, scope: "event", item: event, index,
      group: event.title || "未命名课程",
      title: event.title || "未命名课程",
    }));
  }
  return [];
}

function taskMeta(task) {
  const day = fmtDayValue(task.scheduled_date || task.date);
  const time = task.start_time ? ` ${task.start_time}` : "";
  const duration = task.duration_min ? ` · ${task.duration_min} 分钟` : "";
  const place = task.location ? ` · ${task.location}` : "";
  return `${day}${time}${duration}${place}`;
}

function eventMeta(event) {
  const start = String(event.start_at || "").replace("T", " ");
  const end = String(event.end_at || "").replace("T", " ");
  const day = start.slice(5, 10).replace("-", "/");
  const st = start.slice(11, 16);
  const et = end.slice(11, 16);
  const d = toDate(start.slice(0, 10));
  const week = d ? WEEK_CN[d.getDay()] : "";
  const when = st ? `${day} ${week} ${st}${et ? `-${et}` : ""}` : day;
  return [when.trim(), event.location || ""].filter(Boolean).join(" · ");
}

function pickDraft(p) {
  if (!state.proposalDrafts) state.proposalDrafts = {};
  let draft = state.proposalDrafts[p.id];
  if (!draft) {
    draft = { sel: null, edits: {}, closed: [] };
    state.proposalDrafts[p.id] = draft;
  }
  if (!Array.isArray(draft.closed)) draft.closed = [];
  if (!draft.edits || typeof draft.edits !== "object") draft.edits = {};
  return draft;
}

function pickAllKeys(p) { return pickItems(p).map((item) => item.key); }

function pickIsOn(p, key) {
  const draft = pickDraft(p);
  return draft.sel === null || draft.sel.includes(key);
}

function pickSelection(p) {
  const draft = pickDraft(p);
  const all = pickAllKeys(p);
  return draft.sel === null ? all : all.filter((key) => draft.sel.includes(key));
}

function pickEffective(p, item) {
  const draft = pickDraft(p);
  return { ...item.item, ...(draft.edits[item.key] || {}) };
}

function pickSetAll(p, on) {
  pickDraft(p).sel = on ? null : [];
  refreshPickUi(p);
}

function pickSetOne(p, key, on) {
  const draft = pickDraft(p);
  const all = pickAllKeys(p);
  const current = new Set(draft.sel === null ? all : draft.sel);
  if (on) current.add(key); else current.delete(key);
  draft.sel = all.filter((item) => current.has(item));
  refreshPickUi(p);
}

function pickSetGroup(p, group, on) {
  const draft = pickDraft(p);
  const all = pickAllKeys(p);
  const current = new Set(draft.sel === null ? all : draft.sel);
  for (const item of pickItems(p)) {
    if (item.group !== group) continue;
    if (on) current.add(item.key); else current.delete(item.key);
  }
  draft.sel = all.filter((item) => current.has(item));
  refreshPickUi(p);
}

function pickInvert(p) {
  const draft = pickDraft(p);
  const all = pickAllKeys(p);
  const current = new Set(draft.sel === null ? all : draft.sel);
  draft.sel = all.filter((key) => !current.has(key));
  refreshPickUi(p);
}

function togglePickGroup(p, group) {
  const draft = pickDraft(p);
  draft.closed = draft.closed.includes(group)
    ? draft.closed.filter((value) => value !== group)
    : [...draft.closed, group];
  refreshPickUi(p);
}

function toLocalInput(value) {
  const text = String(value || "");
  return text.length >= 16 ? text.slice(0, 16) : text;
}

function coursePattern(p, group, groupItems) {
  if (!groupItems.length) return group || "";
  const first = pickEffective(p, groupItems[0]);
  const start = String(first.start_at || "").replace("T", " ");
  const end = String(first.end_at || "").replace("T", " ");
  const day = toDate(start.slice(0, 10));
  const weekday = day ? WEEK_CN[day.getDay()] : "";
  const time = start.slice(11, 16) + (end.slice(11, 16) ? `-${end.slice(11, 16)}` : "");
  const dates = new Set(groupItems.map((item) => (
    String(pickEffective(p, item).start_at || "").slice(0, 10)
  )).filter(Boolean));
  const place = first.location || "";
  return [weekday, time, dates.size ? `${dates.size} 次` : "", place].filter(Boolean).join(" · ");
}

function picksBlock(p, { compact = false } = {}) {
  const items = pickItems(p);
  if (!items.length) return "";
  const draft = pickDraft(p);
  const grouped = p.kind === "event_batch";
  const groups = new Map();
  if (grouped) {
    for (const item of items) {
      if (!groups.has(item.group)) groups.set(item.group, []);
      groups.get(item.group).push(item);
    }
  }
  const row = (item) => {
    const effective = pickEffective(p, item);
    const changed = Boolean(draft.edits[item.key]);
    const on = pickIsOn(p, item.key);
    const meta = item.scope === "event" ? eventMeta(effective) : taskMeta(effective);
    const label = grouped ? `第 ${Number(item.index || 0) + 1} 次` : item.title;
    return `<li class="p-pick-item ${on ? "" : "off"}${changed ? " edited" : ""}" title="${esc(meta)}">
      <input type="checkbox" id="pick-${esc(p.id)}-${esc(item.key)}"
        data-action="pick-item" data-id="${esc(p.id)}" data-key="${esc(item.key)}" ${on ? "checked" : ""} />
      <label class="pi-main" for="pick-${esc(p.id)}-${esc(item.key)}">
        <span class="pi-title">${esc(label)}</span>
        <span class="pi-meta">${changed ? "已改 · " : ""}${esc(meta)}</span>
      </label>
      ${changed
        ? `<button class="btn ghost tiny" data-action="undo-pick" data-id="${esc(p.id)}" data-key="${esc(item.key)}">撤销</button>`
        : `<button class="btn ghost tiny" data-action="edit-pick" data-id="${esc(p.id)}" data-key="${esc(item.key)}">改</button>`}
    </li>`;
  };
  let list;
  if (grouped) {
    list = [...groups.entries()].map(([group, groupItems]) => {
      const onCount = groupItems.filter((item) => pickIsOn(p, item.key)).length;
      const open = !draft.closed.includes(group);
      const pattern = coursePattern(p, group, groupItems);
      return `<div class="p-pick-group">
        <div class="p-pick-ghead">
          <input type="checkbox" data-action="pick-group" data-id="${esc(p.id)}"
            data-group="${esc(group)}" ${onCount === groupItems.length ? "checked" : ""} />
          <button class="p-pick-gname" data-action="toggle-pick-group" data-id="${esc(p.id)}"
            data-group="${esc(group)}" aria-expanded="${open}" title="${esc(pattern)}">
            <span class="pg-title">${esc(group)}</span>
            <span class="p-pick-gmeta">${esc(pattern)}</span>
            <span class="tiny muted">${onCount}/${groupItems.length}</span>
            ${icon("chevron-right", "icon icon-xs")}
          </button>
        </div>
        ${open ? `<ul class="p-pick-list">${groupItems.map(row).join("")}</ul>` : ""}
      </div>`;
    }).join("");
  } else {
    list = `<ul class="p-pick-list">${items.map(row).join("")}</ul>`;
  }
  return `<div class="p-pick${compact ? " compact" : ""}">
    <div class="p-pick-tip">未勾选的条目不会写入；点「改」可先调整这一项的时间或时长。</div>
    ${list}
  </div>`;
}

function picksBar(p) {
  const items = pickItems(p);
  if (!items.length) return "";
  const selected = pickSelection(p).length;
  return `<div class="p-pick-bar">
    <label class="p-pick-all"><input type="checkbox" data-action="pick-all" data-id="${esc(p.id)}"
      data-total="${items.length}" data-selected="${selected}" ${selected === items.length ? "checked" : ""} /> 全选</label>
    <span class="p-pick-count">已选 <b>${selected}</b>/${items.length}</span>
    <button class="btn ghost tiny" data-action="invert-pick" data-id="${esc(p.id)}">反选</button>
  </div>`;
}

function syncPickIndeterminate() {
  for (const box of document.querySelectorAll('input[data-action="pick-all"]')) {
    const total = Number(box.dataset.total || 0);
    const selected = Number(box.dataset.selected || 0);
    box.indeterminate = selected > 0 && selected < total;
  }
}

function rememberProposal(p) {
  if (!p || !p.id) return p;
  state.proposalCache[p.id] = p;
  return p;
}

function findProposalSync(id) {
  if (state.proposalCache && state.proposalCache[id]) return state.proposalCache[id];
  const pools = [state.proposals || [],
    (state.overview && state.overview.pending_proposals) || [],
    ...(state.chat || []).map((message) => message.proposals || [])];
  for (const pool of pools) {
    const hit = pool.find((item) => item.id === id);
    if (hit) return rememberProposal(hit);
  }
  return null;
}

function proposalDetailBody(p) {
  const d = describeProposal(p);
  const items = pickItems(p);
  const selected = items.length ? pickSelection(p).length : 0;
  const rationale = p.rationale || {};
  const raw = JSON.stringify(p.payload || {}, null, 2).slice(0, 4000);
  const expires = p.expires_at ? String(p.expires_at).replace("T", " ").slice(0, 16) : "—";
  return `
      <h2>${esc(p.title)}</h2>
      <p class="m-sub">${esc(proposalKindLabel(p.kind))} · ${d.summary}</p>
      ${d.detail}
      ${items.length ? picksBlock(p) : ""}
      <div class="field"><label>为什么这样建议</label>
        <div class="small muted">${esc(rationale.trigger || "—")}${rationale.evidence ? ` · ${esc(rationale.evidence)}` : ""}
          ${rationale.raw_text ? `<div class="tiny" style="margin-top:4px">你原话：${esc(rationale.raw_text)}</div>` : ""}</div></div>
      <div class="field"><label>生效范围与时间</label>
        <div class="small muted">需要你在本页面点击确认后立即执行，只影响这一条提案${items.length ? `；只写入你勾选的 ${selected} 项` : ""}；提案有效期至 ${esc(expires)}，逾期需重新生成。</div></div>
      <details class="pd-raw"><summary>查看原始数据（排查用）</summary>
        <pre class="small">${esc(raw)}</pre></details>
      <div class="m-foot${items.length ? " with-pick" : ""}">
        ${items.length ? picksBar(p) : ""}
        <div class="pa-btns">
          <button class="btn" data-action="reject-proposal" data-id="${esc(p.id)}">先不要</button>
          <button class="btn primary" data-action="approve-proposal" data-id="${esc(p.id)}"
            ${items.length && !selected ? "disabled" : ""}>${items.length ? `提交所选（${selected}）` : "同意并执行"}</button>
        </div>
      </div>`;
}

function refreshPickUi(p) {
  const modal = document.querySelector("#modal-root .modal");
  if (modal && state.proposalModalId === p.id) {
    modal.innerHTML = proposalDetailBody(p);
    syncPickIndeterminate();
    return;
  }
  const cards = document.querySelectorAll(`.proposal[data-proposal="${p.id}"]`);
  if (cards.length) {
    for (const el of cards) {
      const wrap = document.createElement("div");
      wrap.innerHTML = proposalCard(p, { compact: el.dataset.compact === "1" }).trim();
      const next = wrap.firstElementChild;
      if (next) el.replaceWith(next);
    }
    syncPickIndeterminate();
    return;
  }
  render();
}

function openPickEdit(proposalId, key) {
  const p = findProposalSync(proposalId);
  if (!p) { toast("找不到这条提案，刷新后再试", "err"); return; }
  const item = pickItems(p).find((entry) => entry.key === key);
  if (!item) return;
  const draft = pickDraft(p);
  const value = { ...item.item, ...(draft.edits[key] || {}) };
  state.pickEdit = { id: proposalId, key, scope: item.scope };
  state.proposalModalId = null;
  const fields = item.scope === "event" ? `
      <div class="field"><label for="pick-start">开始</label>
        <input id="pick-start" type="datetime-local" value="${esc(toLocalInput(value.start_at))}" /></div>
      <div class="field"><label for="pick-end">结束</label>
        <input id="pick-end" type="datetime-local" value="${esc(toLocalInput(value.end_at))}" /></div>
      <div class="field"><label for="pick-location">地点</label>
        <input id="pick-location" type="text" value="${esc(value.location || "")}" /></div>`
    : `
      <div class="field"><label for="pick-date">日期</label>
        <input id="pick-date" type="date" value="${esc(String(value.scheduled_date || "").slice(0, 10))}" /></div>
      <div class="field"><label for="pick-time">开始时间</label>
        <input id="pick-time" type="time" value="${esc(value.start_time || "")}" /></div>
      <div class="field"><label for="pick-duration">时长（分钟）</label>
        <input id="pick-duration" type="number" min="1" max="600" value="${esc(value.duration_min || "")}" /></div>`;
  openModal(`
    <h2>改这一项</h2>
    <p class="m-sub">只改这一条；保存后它在提交时按新内容写入，其它条不受影响。</p>
    <div class="field"><label>内容</label><div class="small">${esc(item.title)}</div></div>
    ${fields}
    <div class="m-foot">
      <button type="button" class="btn" data-action="close-modal">取消</button>
      <button type="button" class="btn primary" data-action="save-pick-edit">保存这一项</button>
    </div>`);
}

function savePickEdit() {
  const ctx = state.pickEdit;
  if (!ctx) return;
  const p = findProposalSync(ctx.id);
  if (!p) { closeModal(); return; }
  const fields = {};
  if (ctx.scope === "event") {
    const start = ($("#pick-start") || {}).value || "";
    const end = ($("#pick-end") || {}).value || "";
    const location = ($("#pick-location") || {}).value || "";
    if (start) fields.start_at = start;
    if (end) fields.end_at = end;
    if (location) fields.location = location;
  } else {
    const day = ($("#pick-date") || {}).value || "";
    const time = ($("#pick-time") || {}).value || "";
    const duration = ($("#pick-duration") || {}).value || "";
    if (day) fields.scheduled_date = day;
    if (time) fields.start_time = time;
    if (duration) fields.duration_min = Number(duration);
  }
  if (!Object.keys(fields).length) { toast("没有要保存的修改"); return; }
  const draft = pickDraft(p);
  draft.edits[ctx.key] = { ...(draft.edits[ctx.key] || {}), ...fields };
  state.pickEdit = null;
  closeModal();
  toast("已记下这一项的修改，确认无误后提交所选");
  render();
}

function undoPickEdit(proposalId, key) {
  const p = findProposalSync(proposalId);
  if (!p) return;
  delete pickDraft(p).edits[key];
  refreshPickUi(p);
}

function handlePickChange(data, checked) {
  const p = findProposalSync(data.id);
  if (!p) return;
  if (data.action === "pick-all") { pickSetAll(p, checked); return; }
  if (data.action === "pick-group") { pickSetGroup(p, data.group, checked); return; }
  pickSetOne(p, data.key, checked);
}


function courseChip(c) {
  const weeks = c.weeks_start === c.weeks_end ? `第${c.weeks_start}周` : `第${c.weeks_start}-${c.weeks_end}周`;
  const parity = c.parity === "odd" ? " 单周" : c.parity === "even" ? " 双周" : "";
  const weekday = c.weekday_label ||
    (c.weekday ? `周${"日一二三四五六"[Number(c.weekday) % 7]}` : "");
  return `<div class="course-chip">
    <span class="cc-when">${esc(weekday)} ${esc(c.start_time)}-${esc(c.end_time)}</span>
    <span class="cc-name">${esc(c.title)}</span>
    <span class="cc-meta">${weeks}${parity}${c.location ? ` · ${esc(c.location)}` : ""}</span>
  </div>`;
}

function taskRow(t) {
  const done = t.status === "done";
  const late = !done && t.scheduled_date && t.scheduled_date < todayISO();
  return `
    <div class="task-row ${done ? "done" : ""} ${late ? "late" : ""}">
      <button class="check" data-action="toggle-task" data-id="${esc(t.id)}" data-status="${esc(t.status)}"
        aria-label="${done ? "标记为未完成" : "标记完成"}" aria-pressed="${done}">
        ${icon("check", "icon icon-sm")}
      </button>
      <div class="t-main">
        <div class="t-title">${esc(t.title)}</div>
        <div class="t-meta">
          ${t.start_time ? `<span>${esc(t.start_time)}</span>` : ""}
          <span>${t.duration_min} 分钟</span>
          ${t.goal_title ? `<span>· ${esc(t.goal_title)}</span>` : ""}
          ${late ? `<span class="pill" style="background:var(--warn-soft);color:var(--warn);border-color:#f2dcb6">已逾期</span>` : ""}
        </div>
      </div>
    </div>`;
}

/* ---------------------------------------------------------------- 首页 */
function viewToday() {
  const ov = state.overview || {};
  const today = todayISO();
  const todayTasks = (ov.today_tasks || []).filter((t) => t.status !== "cancelled");
  const doneCount = todayTasks.filter((t) => t.status === "done").length;
  const pct = todayTasks.length ? Math.round((doneCount / todayTasks.length) * 100) : 0;
  const stats = ov.stats || {};
  const events = (ov.next_events || []).slice(0, 3);
  const pending = ov.pending_proposals || [];
  const goals = (ov.goals || []).slice(0, 3);
  const suggestions = (ov.suggestions || []).slice(0, 3);
  const health = ov.health || null;
  const focus = todayTasks.find((t) => t.status !== "done") || todayTasks[0] || null;
  const others = todayTasks.filter((t) => !focus || t.id !== focus.id).slice(0, 3);
  const remaining = todayTasks.length - doneCount;
  const avgGoal = goals.length
    ? Math.round(goals.reduce((sum, g) => sum + (g.computed_progress || 0), 0) / goals.length)
    : 0;
  const lead = todayTasks.length
    ? (remaining === 0
      ? "今天的安排都完成了，剩下的时间留给自己。"
      : `已完成 ${doneCount} 项，还有 ${remaining} 项。先做最重要的一件。`)
    : "今天还没有安排。说一句“下午三点交报告”，Agent 会替你落到日程里。";

  const quick = [
    ["home-overview", "概览"],
    ["home-focus", "重点"],
    ["home-agenda", "日程"],
    ["home-goals", "目标"],
    ["home-energy", "精力"],
  ];

  return `
    <header class="page-head home-head">
      <div>
        <p class="eyebrow"><span class="dot"></span>${dayLabel(today)} · ${esc(today)}</p>
        <h1>${greeting()}，${esc(userName())}</h1>
        <p class="sub">按自己的节奏，先做好眼前这一件。</p>
      </div>
      <div class="head-actions">
        <button class="btn" data-action="open-task">${icon("plus", "icon icon-sm")} 新建任务</button>
        <button class="btn primary" data-action="go-chat">${icon("sparkles", "icon icon-sm")} 跟 Agent 说说</button>
      </div>
    </header>

    <nav class="quick-nav" aria-label="首页快捷导航">
      ${quick.map(([id, label]) => `<button type="button" class="quick-link" data-action="quick-jump" data-quick="${id}"><span class="q-dot"></span>${label}</button>`).join("")}
    </nav>

    <div class="stack">
      <section class="card overview home-section" id="home-overview" tabindex="-1">
        <div class="ov-main">
          <div class="ov-kicker">${icon("compass", "icon icon-sm")} 今日概览</div>
          <div class="ov-title">${todayTasks.length
            ? `今天有 <b>${todayTasks.length}</b> 项安排，完成 <b>${doneCount}</b> 项`
            : "今天还没有安排"}</div>
          <p class="ov-sub">${lead}</p>
        </div>
        <div class="ring" style="--pct:${pct}" role="img" aria-label="今日完成度 ${pct}%">
          <div class="ring-in"><b>${pct}%</b><small>今日完成</small></div>
        </div>
      </section>

      <div class="stat-row">
        ${statCard("今日完成", `${doneCount}<small> / ${todayTasks.length}</small>`, "check-square", todayTasks.length ? `还有 ${remaining} 项待完成` : "今天没有排任务")}
        ${statCard("本周任务", `${stats.week_done || 0}<small> / ${stats.week_tasks || 0}</small>`, "calendar", "按计划推进中")}
        ${statCard("活跃目标", String(stats.active_goals || 0), "target", goals.length ? `前三项平均 ${avgGoal}%` : "还没有长期目标")}
        ${statCard("待确认", String(stats.pending_proposals || 0), "inbox", pending.length ? "需要你点头才会执行" : "没有待确认变更")}
      </div>

      <div class="grid-2">
        <div class="stack">
          <section class="card card-pad home-section" id="home-focus" tabindex="-1">
            <div class="card-head">
              <div class="card-title">${icon("flag", "icon icon-sm")} 今日重点</div>
              <button class="btn ghost small" data-action="go-tasks">全部任务 ${icon("arrow-right", "icon icon-sm")}</button>
            </div>
            ${focus ? `
              <div class="focus-item ${focus.status === "done" ? "done" : ""}">
                <button class="check" data-action="toggle-task" data-id="${esc(focus.id)}" data-status="${esc(focus.status)}"
                  aria-label="${focus.status === "done" ? "标记为未完成" : "标记完成"}" aria-pressed="${focus.status === "done"}">
                  ${icon("check", "icon icon-sm")}
                </button>
                <div class="focus-main">
                  <div class="focus-title">${esc(focus.title)}</div>
                  <div class="focus-meta">
                    <b>${focus.start_time ? esc(focus.start_time) : "待安排"}</b>
                    <span>${focus.duration_min} 分钟</span>
                    ${focus.goal_title ? `<span class="pill">${esc(focus.goal_title)}</span>` : ""}
                  </div>
                </div>
              </div>
            ` : `<div class="empty">今天还没有任务。用上面的输入框说一句，或者新建一个任务。</div>`}
            ${others.length ? `<div style="margin-top:10px">${others.map((t) => `
              <div class="task-mini ${t.status === "done" ? "done" : ""}">
                <button class="check" data-action="toggle-task" data-id="${esc(t.id)}" data-status="${esc(t.status)}"
                  aria-label="${t.status === "done" ? "标记为未完成" : "标记完成"}" aria-pressed="${t.status === "done"}">
                  ${icon("check", "icon icon-sm")}
                </button>
                <div style="min-width:0;flex:1">
                  <div class="t-title">${esc(t.title)}</div>
                  <div class="t-meta">${t.start_time ? `${esc(t.start_time)} · ` : ""}${t.duration_min} 分钟</div>
                </div>
              </div>`).join("")}</div>` : ""}
          </section>

          <section class="card card-pad home-section" id="home-agenda" tabindex="-1">
            <div class="card-head">
              <div class="card-title">${icon("calendar", "icon icon-sm")} 近期日程</div>
              <button class="btn ghost small" data-action="go-calendar">日程 ${icon("arrow-right", "icon icon-sm")}</button>
            </div>
            ${events.length ? events.map((e) => `
              <div class="event-row">
                <div class="event-time">
                  <b>${esc(String(e.start_at).slice(5, 10).replace("-", "/"))}</b>
                  ${esc(String(e.start_at).slice(11, 16))}
                </div>
                <div>
                  <div class="e-title">${esc(e.title)}</div>
                  <div class="e-sub">${esc(e.location || "")}${e.impact_level === "high" ? " · 重要" : ""}</div>
                </div>
              </div>`).join("") : `<div class="empty">近期没有日程。导入课表时我会先出确认卡，批准后才写入日历。</div>`}
          </section>

          <section class="card card-pad home-section" id="home-goals" tabindex="-1">
            <div class="card-head">
              <div class="card-title">${icon("target", "icon icon-sm")} 长期目标进度</div>
              <button class="btn ghost small" data-action="go-goals">目标 ${icon("arrow-right", "icon icon-sm")}</button>
            </div>
            ${goals.length ? goals.map((g) => {
              const p = g.computed_progress || 0;
              return `<div class="goal-mini">
                <div class="row1"><span class="g-title">${esc(g.title)}</span><span class="g-pct">${p}%</span></div>
                <div class="progress-line" role="progressbar" aria-valuenow="${p}" aria-valuemin="0" aria-valuemax="100"
                  aria-label="${esc(g.title)} 进度"><i style="width:${p}%"></i></div>
                <div class="g-meta">
                  <span>${g.done_count || 0}/${g.task_count || 0} 个任务</span>
                  ${g.target_date ? `<span>截止 ${esc(fmtDate(g.target_date))}</span>` : ""}
                </div>
              </div>`;
            }).join("") : `<div class="empty">还没有长期目标。试着说：“三个月内能自如地用英语对话”。</div>`}
          </section>
        </div>

        <div class="stack">
          <section class="card card-pad home-section" id="home-insight" tabindex="-1">
            <div class="card-head">
              <div class="card-title">${icon("sparkles", "icon icon-sm")} AI 洞察</div>
              <span class="card-note">${suggestions.length} 条</span>
            </div>
            ${suggestions.length ? `<div class="insight-list">${suggestions.map((s) => `
              <div class="suggestion ${s.kind === "proposal" ? "info" : ""}">
                ${icon("sparkles", "icon icon-sm")}
                <div>${esc(s.detail)}</div>
                <div class="s-actions">
                  ${s.proposal_id ? `<button class="btn ghost small" data-action="view-proposal" data-id="${esc(s.proposal_id)}">查看</button>` : ""}
                  <button class="btn ghost small" data-action="dismiss-suggestion" data-id="${esc(s.id)}" aria-label="忽略这条洞察">${icon("x", "icon icon-sm")}</button>
                </div>
              </div>`).join("")}</div>` : `<div class="empty">暂时没有新的洞察。照现在的节奏走就好。</div>`}
            <div class="insight-foot">${icon("shield", "icon icon-sm")} 基于本机记录与规则生成，作息和精力只作节奏参考</div>
          </section>

          <section class="card card-pad home-section" id="home-pending" tabindex="-1">
            <div class="card-head">
              <div class="card-title">${icon("inbox", "icon icon-sm")} 待确认提案</div>
              <span class="badge ${pending.length ? "warn" : ""}">${pending.length}</span>
            </div>
            ${pending.length ? pending.slice(0, 2).map((p) => proposalCard(p, { compact: true })).join("") : `<div class="empty">没有待确认的变更。高风险操作都会先放在这里等你点头。</div>`}
          </section>

          <section class="card card-pad home-section" id="home-energy" tabindex="-1">
            <div class="card-head">
              <div class="card-title">${icon("heart", "icon icon-sm")} 健康与精力</div>
              <button class="btn ghost small" data-action="go-health">健康 ${icon("arrow-right", "icon icon-sm")}</button>
            </div>
            ${health && health.score != null ? `
              <div class="health-mini">
                ${healthRing(health.score)}
                <div class="health-main">
                  <div class="health-title">精力 ${Math.round(health.score)} 分${health.level_label ? ` · ${esc(health.level_label)}` : ""}</div>
                  <div class="health-sub">${health.confidence != null ? `参考度 ${Math.round(health.confidence * 100)}%` : "按今天的记录估算"}</div>
                  <div class="health-facts">
                    ${health.sleep_hours != null ? `<span class="hf">睡眠 <b>${Number(health.sleep_hours)}</b> 小时</span>` : ""}
                    ${health.energy_level != null ? `<span class="hf">自评 <b>${Number(health.energy_level)}</b> / 5</span>` : ""}
                    ${health.record_count ? `<span class="hf">记录 <b>${health.record_count}</b> 条</span>` : ""}
                  </div>
                </div>
              </div>
            ` : `
              <div class="health-empty">
                <div class="health-empty-orb">${icon("activity", "icon-lg")}</div>
                <div class="health-empty-main">
                  <div class="health-title">今天还没有健康记录</div>
                  <div class="health-sub">记下睡眠或精力，我才能按你的节奏安排任务。</div>
                </div>
                <button class="btn small" data-action="health-checkin">${icon("plus", "icon icon-sm")} 打卡</button>
              </div>
            `}
          </section>
        </div>
      </div>

      <p class="home-foot">${icon("lock", "icon icon-sm")} 数据只保存在本机，不上传云端；洞察与精力评分仅作生活节奏参考。</p>
    </div>`;
}

function statCard(k, v, iconName, sub = "") {
  return `<div class="stat">
    <div class="k">${icon(iconName, "icon icon-sm")}${k}</div>
    <div class="v">${v}</div>
    ${sub ? `<div class="s">${sub}</div>` : ""}
  </div>`;
}

/* ---------------------------------------------------------------- 对话 */
function chatMessage(m) {
  const traces = (m.tools || []).filter((t) => t.tool).map((t) => `
    <span class="trace-chip ${t.error ? "err" : ""}">${icon("sparkles", "icon icon-sm")}
      ${esc((t.tool || "").replace("lifeos_", ""))}${t.status ? ` · ${esc(t.status)}` : ""}</span>`).join("");
  const engineName = agentEngineLabel(m.engine);
  const engine = engineName
    ? `<span class="trace-chip${m.degraded ? " err" : ""}" title="${esc(m.degraded_reason || "")}">${engineName}${m.degraded ? " · 已降级" : ""}</span>` : "";
  const engineLine = m.role === "agent" && engine
    ? `<div class="chat-engine-line">${engine}</div>` : "";
  const proposals = (m.proposals || []).map((p) => proposalCard(p, { compact: true })).join("");
  const image = m.image ? `<img class="chat-img" src="${esc(m.image)}" alt="上传的图片">` : "";
  const courses = (m.courses || []).length
    ? `<div class="course-list">${m.courses.map(courseChip).join("")}</div>` : "";
  return `
    <div class="msg ${m.role}">
      <div class="avatar">${m.role === "user" ? "我" : "井"}</div>
      <div>
        ${image}
        ${engineLine}
        <div class="bubble">${esc(m.text)}</div>
        ${courses}
        ${traces ? `<div class="trace">${traces}</div>` : ""}
        ${proposals ? `<div style="margin-top:10px">${proposals}</div>` : ""}
      </div>
    </div>`;
}

function viewChat() {
  const msgs = state.chat.length ? state.chat : [{
    role: "agent",
    text: `我是井井。${userName()}，你直接说想做什么就行——比如“未来一个月每天练 20 分钟口语”，或者“周三下午四点去看牙”。\n需要改动长期计划时，我会先给你一张确认卡，不会擅自改。`,
  }];
  return `
    <header class="page-head">
      <div>
        <h1>对话</h1>
        <p class="sub">每条回复会标注实际响应的 Agent：DeepWorks Agent、本地 Agent 或本地规则；DeepWorks 不可用时自动降级</p>
      </div>
      <div class="head-actions">
        <button class="btn" data-action="new-session">${icon("refresh", "icon icon-sm")} 新对话</button>
      </div>
    </header>

    ${state.chatPetContext ? `<div class="chat-pet-context">
      ${icon("smile", "icon icon-sm")}
      <span>正在和 <b>${esc(state.chatPetContext.name)}</b> 聊天 · ${esc(state.chatPetContext.mood)}
        · 精力 ${Number(state.chatPetContext.energy) || 0}</span>
      <button data-action="pet-chat-clear">结束宠物对话</button>
    </div>` : ""}

    <div class="chat-shell">
      <div class="chat-log" id="chat-log">
        ${msgs.map(chatMessage).join("")}
        ${state.chatBusy ? `<div class="msg agent"><div class="avatar">井</div><div class="bubble"><span class="typing"><i></i><i></i><i></i></span></div></div>` : ""}
      </div>
      <div class="chips">
        ${["今天还有什么安排？", "帮我看看英语目标进展", "下周有三门考试，把口语降到 5 分钟", "以后晚上 10 点后别给我安排任务"]
          .map((t) => `<button class="chip" data-action="chip" data-text="${esc(t)}">${esc(t)}</button>`).join("")}
      </div>
      <form class="composer" id="chat-form">
        <textarea id="chat-input" rows="1" placeholder="说点什么，或直接粘贴课表截图；Enter 发送" aria-label="输入消息">${esc(state.chatDraft || "")}</textarea>
        <button type="button" class="mic" data-action="pick-image" aria-label="上传课表图片">${icon("image", "icon-lg")}</button>
        <button type="button" class="mic" data-action="voice" data-target="chat-input" aria-label="语音输入">${icon("mic", "icon-lg")}</button>
        <button type="submit" class="send" aria-label="发送">${icon("send", "icon-lg")}</button>
        <input type="file" id="chat-file" accept="image/*,application/pdf" hidden>
      </form>
      <p class="chat-hint">发一张课程表图片，我会识别文字并按学期自动排进日历（先给你确认卡）。</p>
    </div>`;
}

async function sendChat(text) {
  if (!text.trim() || state.chatBusy) return;
  const outgoing = text.trim();
  state.chatDraft = "";
  state.chat.push({ role: "user", text: outgoing });
  state.chatBusy = true;
  render();
  scrollChat();
  try {
    const res = await api("/api/chat", {
      method: "POST",
      body: {
        engine: "deepworks",
        text: outgoing,
        session_id: state.sessionId,
        pet_context: state.chatPetContext || undefined,
      },
    });
    if (res.session_id) {
      state.sessionId = res.session_id;
      localStorage.setItem("lifeos_session", res.session_id);
    }
    const proposals = [];
    const seen = new Set();
    const pushProposal = (item) => {
      if (!item || !item.id || seen.has(item.id)) return;
      seen.add(item.id);
      proposals.push(item);
    };
    for (const item of res.proposals || []) pushProposal(item);
    if (!proposals.length) {
      // 兜底：老版本后端只返回 intake 结果，按 proposal_id 拉一次完整提案
      const ids = (res.intake?.results || []).map((r) => r.proposal_id).filter(Boolean);
      if (ids.length) {
        try {
          const list = await api("/api/proposals?status=pending");
          for (const id of ids) pushProposal((list.proposals || []).find((p) => p.id === id));
        } catch { /* 忽略：卡片缺失不影响主流程 */ }
      }
    }
    state.chat.push({
      role: "agent", text: res.reply || "（没有返回内容）",
      tools: res.tools || [], engine: res.engine, degraded: res.degraded,
      degraded_reason: res.degraded_reason, proposals,
    });
    if (res.degraded) {
      const reason = String(res.degraded_reason || "本次由本地 Agent 响应").slice(0, 180);
      toast(`已降级：${reason}`, "err");
    }
  } catch (err) {
    state.chatDraft = outgoing;
    state.chat.push({ role: "agent", text: `我这边出了点问题：${err.message}` });
  } finally {
    state.chatBusy = false;
    render();
    scrollChat();
    refresh();
  }
}

async function apiUpload(path, formData, timeout = 240000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const res = await fetch(`${API}${path}`, { method: "POST", body: formData, signal: controller.signal });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || data.detail || `请求失败（${res.status}）`);
    return data;
  } catch (err) {
    if (err.name === "AbortError") throw new Error("识别超时，换张更清晰、更正的图片试试");
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

function defaultTermStart() {
  const now = new Date();
  const year = now.getFullYear();
  // 秋季学期约 9/1，春季学期约 2/24；取最近一个已过的开学日，再对齐到周一
  const candidates = [new Date(year, 8, 1), new Date(year, 1, 24), new Date(year - 1, 8, 1)];
  const pick = candidates.find((d) => d <= now) || candidates[0];
  return iso(startOfWeek(pick));
}

async function sendImage(file) {
  if (!file || state.chatBusy) return;
  if (file.size > 12 * 1024 * 1024) { toast("图片不能超过 12MB", "err"); return; }
  const preview = URL.createObjectURL(file);
  state.chat.push({ role: "user", text: "这是我本学期的课表，帮我排进日历。", image: preview });
  state.chatBusy = true;
  render();
  scrollChat();
  try {
    const body = new FormData();
    body.append("file", file);
    body.append("term_start", defaultTermStart());
    body.append("total_weeks", "18");
    const res = await apiUpload("/api/chat/image", body);
    if (!res.recognized) {
      state.chat.push({ role: "agent", text: res.reply || "这张图我没认出课表结构。", courses: [] });
    } else {
      state.chat.push({
        role: "agent", text: res.reply, courses: res.courses || [],
        proposals: res.proposal ? [res.proposal] : [],
      });
      toast(`已识别 ${res.courses.length} 门课，等你确认后写入日历`);
    }
  } catch (err) {
    state.chat.push({ role: "agent", text: `图片识别失败：${err.message}` });
  } finally {
    state.chatBusy = false;
    render();
    scrollChat();
    refresh();
  }
}

function scrollChat() {
  requestAnimationFrame(() => {
    const log = $("#chat-log");
    if (log) log.scrollTop = log.scrollHeight;
  });
}

/* ---------------------------------------------------------------- 目标 */
function viewGoals() {
  const goals = state.goals || [];
  return `
    <header class="page-head">
      <div>
        <h1>目标</h1>
        <p class="sub">长期目标 + 阶段计划 + 每日任务，三者保持一致</p>
      </div>
      <div class="head-actions">
        <button class="btn primary" data-action="open-goal">${icon("plus", "icon icon-sm")} 新建目标</button>
      </div>
    </header>
    ${goals.length ? `<div class="grid-3">${goals.map(goalCard).join("")}</div>` : `<div class="empty">还没有目标。试着说：“三个月内能自如地用英语对话”。</div>`}`;
}

function goalCard(g) {
  const pct = g.computed_progress ?? g.progress_pct ?? 0;
  return `
    <section class="card goal-card" data-action="open-goal-detail" data-id="${esc(g.id)}" style="cursor:pointer">
      <div class="g-head">
        <div>
          <h3>${esc(g.title)}</h3>
          ${g.description ? `<p class="g-desc">${esc(g.description)}</p>` : ""}
        </div>
        <span class="badge ${pct >= 100 ? "ok" : ""}">${pct}%</span>
      </div>
      <div class="progress-line"><i style="width:${pct}%"></i></div>
      <div class="g-meta">
        <span>${g.done_count || 0}/${g.task_count || 0} 个任务</span>
        <span>·</span>
        <span>截止 ${fmtDate(g.target_date)}</span>
        <span>·</span>
        <span>${esc(g.category || "life")}</span>
      </div>
      <div class="g-foot">
        ${["study", "health"].includes(g.category) ? `
          <button class="btn small" data-action="adjust-goal" data-id="${esc(g.id)}" data-min="5">考试周 5 分钟</button>
          <button class="btn small" data-action="adjust-goal" data-id="${esc(g.id)}" data-min="10">调到 10 分钟</button>` : `
          <span class="tiny muted">这是一个阶段性目标，进度按任务完成度计算</span>`}
      </div>
    </section>`;
}

/* ---------------------------------------------------------------- 记忆 */
const MEMORY_TYPES = { profile: "身份", semantic: "事实", episodic: "经历", procedural: "习惯", task: "任务" };

function memoryRow(m) {
  const confirmed = m.status === "confirmed";
  const date = String(m.updated_at || m.created_at || "").slice(0, 10);
  return `
    <div class="memory-row">
      <div class="memory-type">${esc(MEMORY_TYPES[m.type] || m.type || "记忆")}</div>
      <div class="memory-main">
        <div class="memory-content">${esc(m.content)}</div>
        <div class="memory-meta">
          <span class="badge ${confirmed ? "ok" : "warn"}">${confirmed ? "已确认" : "待确认"}</span>
          <span>置信度 ${Math.round((Number(m.confidence) || 0) * 100)}%</span>
          ${date ? `<span>${esc(date)}</span>` : ""}
          ${m.sensitivity === "sensitive" ? `<span>敏感</span>` : ""}
        </div>
      </div>
    </div>`;
}

function viewMemory() {
  const list = state.memories || [];
  const confirmed = list.filter((m) => m.status === "confirmed");
  const candidates = list.filter((m) => m.status !== "confirmed");
  return `
    <header class="page-head">
      <div>
        <h1>记忆</h1>
        <p class="sub">${list.length} 条长期记忆 · 已确认 ${confirmed.length} 条 · 待你确认 ${candidates.length} 条</p>
      </div>
      <div class="head-actions">
        <button class="btn" data-action="go-chat">${icon("chat", "icon icon-sm")} 跟 Agent 补充</button>
      </div>
    </header>
    <div class="grid-2">
      <section class="card card-pad">
        <div class="card-head">
          <div class="card-title">${icon("book", "icon icon-sm")} 已确认</div>
          <span class="card-note">${confirmed.length} 条</span>
        </div>
        <div class="memory-list">${confirmed.length
          ? confirmed.map(memoryRow).join("")
          : `<div class="empty">还没有已确认的记忆。把你希望我长期记住的事说给我听。</div>`}</div>
      </section>
      <section class="card card-pad">
        <div class="card-head">
          <div class="card-title">${icon("alert", "icon icon-sm")} 等你确认</div>
          <span class="badge ${candidates.length ? "warn" : ""}">${candidates.length}</span>
        </div>
        <div class="memory-list">${candidates.length
          ? candidates.map(memoryRow).join("")
          : `<div class="empty">没有待确认的记忆。涉及健康、情绪的内容都会先问你。</div>`}</div>
      </section>
    </div>
    <p class="home-foot">${icon("lock", "icon icon-sm")} 记忆保存在本机 SQLite，本次页面只读取，不会新增或删除。</p>`;
}

/* ---------------------------------------------------------------- 任务 */
function viewTasks() {
  const filter = state.taskFilter;
  let tasks = state.tasks.filter((t) => t.status !== "cancelled");
  if (filter === "open") tasks = tasks.filter((t) => t.status === "todo" || t.status === "doing");
  if (filter === "done") tasks = tasks.filter((t) => t.status === "done");
  if (filter !== "all") {
    const from = iso(addDays(new Date(), -7));
    tasks = tasks.filter((t) => !t.scheduled_date || t.scheduled_date >= from);
  }
  tasks.sort((a, b) => String(a.scheduled_date).localeCompare(String(b.scheduled_date)) ||
    String(a.start_time || "23:59").localeCompare(String(b.start_time || "23:59")));

  const groups = new Map();
  for (const t of tasks) {
    const key = t.scheduled_date || "未安排";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(t);
  }
  return `
    <header class="page-head">
      <div>
        <h1>任务</h1>
        <p class="sub">已完成 ${state.tasks.filter((t) => t.status === "done").length} 项 · 共 ${state.tasks.filter((t) => t.status !== "cancelled").length} 项</p>
      </div>
      <div class="head-actions">
        <button class="btn primary" data-action="open-task">${icon("plus", "icon icon-sm")} 新建任务</button>
      </div>
    </header>
    <div class="toolbar">
      <div class="seg" role="group" aria-label="任务筛选">
        ${[["open", "待办"], ["done", "已完成"], ["all", "全部"]].map(([k, label]) =>
          `<button data-action="filter-task" data-filter="${k}" aria-pressed="${filter === k}">${label}</button>`).join("")}
      </div>
      <span class="muted tiny">最近 7 天到今天之后 3 周</span>
    </div>
    ${[...groups.entries()].map(([date, items]) => `
      <section class="task-group ${date === todayISO() ? "today" : ""}">
        <div class="tg-head"><span>${dayLabel(date)}</span><span>${esc(date === "未安排" ? "" : date)}</span>
          <span style="margin-left:auto">${items.filter((t) => t.status === "done").length}/${items.length}</span></div>
        <div class="card card-pad" style="padding-top:6px;padding-bottom:6px">${items.map(taskRow).join("")}</div>
      </section>`).join("") || `<div class="empty">这个筛选下没有任务。</div>`}`;
}

/* ---------------------------------------------------------------- 日历 */
function viewCalendar() {
  const start = state.weekStart;
  const days = Array.from({ length: 7 }, (_, i) => addDays(start, i));
  const tasksByDay = {};
  const eventsByDay = {};
  for (const t of state.tasks) {
    if (t.status === "cancelled" || !t.scheduled_date) continue;
    (tasksByDay[t.scheduled_date] ||= []).push(t);
  }
  for (const e of state.events) {
    const day = String(e.start_at).slice(0, 10);
    (eventsByDay[day] ||= []).push(e);
  }
  const upcoming = state.events
    .filter((e) => String(e.start_at).slice(0, 10) >= todayISO())
    .sort((a, b) => String(a.start_at).localeCompare(String(b.start_at))).slice(0, 8);

  return `
    <header class="page-head">
      <div>
        <h1>日历</h1>
        <p class="sub">${start.getFullYear()} 年 ${start.getMonth() + 1} 月 ${start.getDate()} 日当周</p>
      </div>
      <div class="head-actions">
        <button class="btn icon-only" data-action="week-prev" aria-label="上一周">${icon("chevron-left")}</button>
        <button class="btn small" data-action="week-today">今天</button>
        <button class="btn icon-only" data-action="week-next" aria-label="下一周">${icon("chevron-right")}</button>
        <button class="btn primary" data-action="open-event">${icon("plus", "icon icon-sm")} 新建日程</button>
      </div>
    </header>
    <div class="week">
      ${days.map((d) => {
        const key = iso(d);
        const tasks = tasksByDay[key] || [];
        const events = eventsByDay[key] || [];
        return `<div class="day-col ${key === todayISO() ? "today" : ""}">
          <div class="d-head"><span class="d-name">${WEEK_CN[d.getDay()]}</span><span class="d-num">${d.getDate()}</span></div>
          ${events.map((e) => `<div class="mini-item event ${esc(e.kind)}" title="${esc(e.title)}">${esc(String(e.start_at).slice(11, 16))} ${esc(e.title)}</div>`).join("")}
          ${tasks.map((t) => `<div class="mini-item task ${t.status === "done" ? "done" : ""}" title="${esc(t.title)}">${t.start_time ? esc(t.start_time) + " " : ""}${esc(t.title)}</div>`).join("")}
        </div>`;
      }).join("")}
    </div>
    <section class="card card-pad" style="margin-top:16px">
      <div class="card-head"><div class="card-title">${icon("calendar", "icon icon-sm")} 近期日程</div></div>
      ${upcoming.map((e) => `
        <div class="event-row">
          <div class="event-time">${esc(dayLabel(String(e.start_at).slice(0, 10)))}<br>${esc(String(e.start_at).slice(11, 16))}</div>
          <div style="flex:1">
            <div class="e-title">${esc(e.title)} <span class="pill ${esc(e.kind)}">${esc(e.kind)}</span></div>
            <div class="e-sub">${esc(e.location || "未填写地点")} · ${esc(fmtRange(e.start_at, e.end_at))}</div>
          </div>
          <button class="btn ghost small" data-action="cancel-event" data-id="${esc(e.id)}" aria-label="取消日程">${icon("trash", "icon icon-sm")}</button>
        </div>`).join("") || `<div class="empty">接下来两周没有日程。</div>`}
    </section>`;
}

/* ---------------------------------------------------------------- 健康 */
const HEALTH_TYPES = {
  sleep: { label: "睡眠", unit: "小时", numeric: true, icon: "moon" },
  energy: { label: "精力", unit: "分", numeric: true, icon: "bolt" },
  mood: { label: "心情", unit: "", numeric: false, icon: "smile" },
  exercise: { label: "运动", unit: "分钟", numeric: true, icon: "activity" },
  diet: { label: "饮食", unit: "", numeric: false, icon: "inbox" },
  symptom: { label: "身体感受", unit: "", numeric: false, icon: "alert" },
  water: { label: "饮水", unit: "毫升", numeric: true, icon: "droplet" },
  screen: { label: "屏幕时间", unit: "分钟", numeric: true, icon: "monitor" },
  study_load: { label: "学习负荷", unit: "分钟", numeric: true, icon: "book" },
};

function healthMeta() {
  const h = state.health || {};
  const a = h.assessment || {};
  const s = h.summary || {};
  return { h, a, s, score: a.score == null ? null : Number(a.score) };
}

function scoreColor(score) {
  if (score == null) return "#6b8296";
  if (score >= 80) return "#059669";
  if (score >= 60) return "#0284c7";
  if (score >= 40) return "#b45309";
  if (score >= 20) return "#ea580c";
  return "#dc2626";
}

function healthRing(score) {
  const pct = score == null ? 0 : Math.max(0, Math.min(100, Math.round(score)));
  return `<div class="h-ring" style="--pct:${pct};--ring:${scoreColor(score)}">
    <div class="h-ring-in"><b>${score == null ? "—" : Math.round(score)}</b><span>/100</span></div>
  </div>`;
}

function dimRows(a) {
  const dims = Object.values(a.dimensions || {});
  if (!dims.length) return `<div class="empty">还没有足够的数据。做一次打卡，我就能算。</div>`;
  return dims.map((d) => `
    <div class="dim-row">
      <div class="dim-top">
        <span class="dim-name">${esc(d.label)}</span>
        <span class="tiny muted">${esc(d.detail || "")}</span>
        <b style="color:${scoreColor(d.score)}">${d.score}</b>
      </div>
      <div class="dim-bar"><i style="width:${d.score}%;background:${scoreColor(d.score)}"></i></div>
    </div>`).join("");
}

function factorChips(a) {
  const list = a.factors || [];
  if (!list.length) return "";
  return `<div class="factor-row">${list.map((f) => `
    <span class="factor ${f.direction === "negative" ? "neg" : "pos"}">
      ${f.direction === "negative" ? "−" : "+"}${Math.abs(f.impact)} ${esc(f.label)}
    </span>`).join("")}</div>`;
}

function sparkline(history) {
  const pts = (history || []).filter((p) => p.score != null);
  if (pts.length < 2) return `<div class="empty">记录 2 天以上就能看到趋势。</div>`;
  const W = 340, H = 88, pad = 8;
  const step = (W - pad * 2) / (pts.length - 1);
  const xy = pts.map((p, i) => [
    pad + i * step,
    H - pad - (Math.max(0, Math.min(100, Number(p.score))) / 100) * (H - pad * 2),
  ]);
  const line = xy.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`).join(" ");
  const area = `${line} L${xy[xy.length - 1][0].toFixed(1)} ${H - pad} L${pad} ${H - pad} Z`;
  const labels = [pts[0].assessed_date, pts[pts.length - 1].assessed_date]
    .map((d) => esc(String(d || "").slice(5)));
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img"
      aria-label="最近精力趋势">
      <path class="spark-area" d="${area}"/>
      <path class="spark-line" d="${line}"/>
      ${xy.map(([x, y], i) => `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${i === xy.length - 1 ? 3.6 : 2.2}"/>`).join("")}
    </svg>
    <div class="spark-foot"><span>${labels[0]}</span><span>${labels[1]}</span></div>`;
}

function hFact(iconName, label, value) {
  return `<div class="h-fact">${icon(iconName, "icon icon-sm")}
    <span class="k">${label}</span><b>${esc(value)}</b></div>`;
}

function recordsCard(records) {
  return `
    <section class="card card-pad">
      <div class="card-head">
        <div class="card-title">${icon("inbox", "icon icon-sm")} 今日记录</div>
        <button class="btn ghost small" data-action="health-add-record">${icon("plus", "icon icon-sm")} 手动记录</button>
      </div>
      ${records.length ? records.slice(0, 12).map((r) => {
        const meta = HEALTH_TYPES[r.record_type] || { label: r.record_type, unit: "" };
        const value = r.value_num != null
          ? `${Number(r.value_num)}${meta.unit || ""}`
          : (r.value_text || "");
        return `<div class="h-record">
          <span class="pill">${esc(meta.label)}</span>
          <b>${esc(value)}</b>
          <span class="tiny muted h-record-note">${esc(r.note || "")}</span>
          <button class="btn ghost small" data-action="health-del-record" data-id="${esc(r.id)}"
            aria-label="删除这条记录">${icon("trash", "icon icon-sm")}</button>
        </div>`;
      }).join("") : `<div class="empty">今天还没有记录。说一句「昨晚睡了 5 小时，精力 2 分」就行。</div>`}
    </section>`;
}

function planningCard() {
  const { a, score } = healthMeta();
  if (score == null) {
    return `<section class="card card-pad">
      <div class="card-head"><div class="card-title">${icon("sparkles", "icon icon-sm")} 今天怎么安排</div></div>
      <div class="empty">先做一次打卡，我才能按精力安排节奏。</div>
    </section>`;
  }
  const tips = a.suggestions || [];
  return `
    <section class="card card-pad">
      <div class="card-head"><div class="card-title">${icon("sparkles", "icon icon-sm")} 今天怎么安排</div>
        <span class="badge ${score >= 60 ? "ok" : "warn"}">${esc(a.level_label || "")}</span></div>
      ${tips[0] ? `<p class="small" style="margin:0 0 8px">${esc(tips[0])}</p>` : ""}
      <ul class="h-tips">${tips.slice(1, 4).map((s) => `<li>${esc(s)}</li>`).join("")}</ul>
      <div class="h-plan-actions">
        <button class="btn primary small" data-action="health-plan">${icon("refresh", "icon icon-sm")} 生成调整提案</button>
        <span class="tiny muted">只调任务时间/时长，固定日程不动</span>
      </div>
    </section>`;
}

function baselineCard() {
  const b = (state.health || {}).baseline || {};
  const trend = { up: "在回升", down: "在下降", flat: "基本持平", unknown: "数据不足" }[b.trend] || "—";
  return `
    <section class="card card-pad">
      <div class="card-head"><div class="card-title">${icon("activity", "icon icon-sm")} 14 天基线</div></div>
      <div class="stat-row" style="grid-template-columns:repeat(2,minmax(0,1fr))">
        ${statCard("平均精力", b.avg_score == null ? "—" : String(b.avg_score), "bolt")}
        ${statCard("平均睡眠", b.avg_sleep_hours == null ? "—" : `${b.avg_sleep_hours}<small>h</small>`, "moon")}
        ${statCard("睡眠负债", `${b.sleep_debt_hours || 0}<small>h</small>`, "clock")}
        ${statCard("趋势", trend, "refresh")}
      </div>
      <p class="tiny muted" style="margin:10px 0 0">${esc(b.note || "")}</p>
    </section>`;
}

function viewHealth() {
  const { h, a, s, score } = healthMeta();
  const records = h.records || [];
  return `
    <header class="page-head">
      <div>
        <h1>健康</h1>
        <p class="sub">精力由你记录的数据算出来，只用来安排节奏，不是医学判断</p>
      </div>
      <div class="head-actions">
        <button class="btn" data-action="health-checkin">${icon("mic", "icon icon-sm")} 今日打卡</button>
        <button class="btn primary" data-action="health-assess">${icon("refresh", "icon icon-sm")} 重新评估</button>
      </div>
    </header>

    <section class="health-hero card">
      ${healthRing(score)}
      <div class="health-hero-main">
        <div class="h-badges">
          <span class="badge ${score != null && score >= 60 ? "ok" : score == null ? "" : "warn"}">${esc(a.level_label || "数据不足")}</span>
          ${a.confidence > 0 ? `<span class="pill">参考度 ${Math.round(a.confidence * 100)}%</span>` : ""}
          ${a.rules_version ? `<span class="pill">规则 ${esc(a.rules_version)}</span>` : ""}
        </div>
        <p class="h-lead">${esc(a.plan_hint || (a.suggestions || [])[0] || "先记录睡眠和精力，我来算今天的状态。")}</p>
        <div class="h-facts">
          ${hFact("moon", "睡眠", s.sleep_hours != null ? `${Number(s.sleep_hours)} 小时` : "未记录")}
          ${hFact("bolt", "精力自评", s.energy_level != null ? `${Number(s.energy_level)}/5` : "未记录")}
          ${hFact("smile", "心情", s.mood || "未记录")}
          ${hFact("activity", "运动", s.exercise_min != null ? `${Number(s.exercise_min)} 分钟` : "未记录")}
        </div>
        ${factorChips(a)}
      </div>
    </section>

    <div class="grid-2" style="margin-top:16px">
      <div class="stack">
        <section class="card card-pad">
          <div class="card-head">
            <div class="card-title">${icon("sliders", "icon icon-sm")} 精力构成</div>
            <span class="tiny muted">缺失维度不计入，并降低参考度</span>
          </div>
          ${dimRows(a)}
        </section>

        <section class="card card-pad">
          <div class="card-head">
            <div class="card-title">${icon("activity", "icon icon-sm")} 最近趋势</div>
            <button class="btn ghost small" data-action="daily-check">${icon("refresh", "icon icon-sm")} 每日检查</button>
          </div>
          ${sparkline(state.healthHistory)}
        </section>

        ${recordsCard(records)}
      </div>

      <div class="stack">
        ${planningCard()}
        ${baselineCard()}
        <section class="card card-pad">
          <div class="card-head"><div class="card-title">${icon("plus", "icon icon-sm")} 快速补记</div></div>
          <div class="h-quick">
            ${["睡了 7 小时", "精力 4 分", "跑步 30 分钟", "喝水 500 毫升"]
              .map((t) => `<button class="chip" data-action="health-quick" data-text="${esc(t)}">${esc(t)}</button>`)
              .join("")}
          </div>
          <p class="tiny muted" style="margin:10px 0 0">点一下就会写入今天，并立即更新精力评估。</p>
        </section>
      </div>
    </div>
    <p class="tiny muted" style="margin-top:14px">${esc(h.disclaimer || a.disclaimer || "")}</p>`;
}

function healthStrip(h) {
  if (!h) return "";
  if (h.score == null) {
    return `<section class="health-strip card card-pad" style="margin-top:16px">
      <div class="hs-score muted">—</div>
      <div style="flex:1">
        <div class="hs-title">今天还没有健康记录</div>
        <div class="tiny muted">说一句「昨晚睡了 5 小时，精力 2 分」，我来算今天的节奏</div>
      </div>
      <button class="btn small" data-action="health-checkin">${icon("plus", "icon icon-sm")} 打卡</button>
    </section>`;
  }
  return `<section class="health-strip card card-pad" style="margin-top:16px">
    ${healthRing(h.score)}
    <div style="flex:1">
      <div class="hs-title">今天精力 ${Math.round(h.score)} 分 · ${esc(h.level_label || "")}</div>
      <div class="tiny muted">
        ${h.confidence != null ? `参考度 ${Math.round(h.confidence * 100)}%` : ""}
        ${h.sleep_hours != null ? ` · 睡眠 ${Number(h.sleep_hours)} 小时` : ""}
        ${h.energy_level != null ? ` · 自评 ${Number(h.energy_level)}/5` : ""}
      </div>
    </div>
    <button class="btn small" data-action="go-health">${icon("heart", "icon icon-sm")} 看看健康</button>
  </section>`;
}

function petStrip(p) {
  if (!p || !p.created) return "";
  const mood = p.mood_label || "安静";
  return `<section class="health-strip card card-pad pet-strip" style="margin-top:12px">
    <div class="pet-strip-figure" data-pet-figure="strip"></div>
    <div style="flex:1">
      <div class="hs-title">${esc(p.name)} · Lv.${Number(p.growth_level || 1)} · ${esc(mood)}</div>
      <div class="tiny muted">
        心情 ${Math.round(Number(p.happiness || 0))} · 精力 ${Math.round(Number(p.energy || 0))}
        · 疲劳 ${Math.round(Number(p.fatigue || 0))}
      </div>
    </div>
    <button class="btn small" data-action="go-pet">${icon("smile", "icon icon-sm")} 陪它一会儿</button>
  </section>`;
}

/* ---------------------------------------------------------------- 宠物 */
const PET_TYPES = [
  ["pet", "摸摸"], ["talk", "聊天"], ["play", "陪玩"],
  ["feed", "投喂"], ["rest", "一起休息"], ["comfort", "安慰"],
];
const PET_BARS = [
  ["happiness", "心情", "#059669"],
  ["energy", "精力", "#0284c7"],
  ["fatigue", "疲劳", "#ea580c"],
  ["affection", "亲密度", "#db2777"],
];
const PET_FALLBACK = [
  { key: "gentle", label: "温柔型", desc: "轻声细语，先照顾你的感受。" },
  { key: "lively", label: "活泼型", desc: "精力充沛，喜欢把小事变成庆祝。" },
  { key: "calm", label: "沉稳型", desc: "话不多，但一直在。" },
  { key: "tsundere", label: "傲娇型", desc: "嘴上不饶人，行动很诚实。" },
];

function petBar(key, label, color, s) {
  const raw = Number(s[key] ?? 0);
  const value = Math.max(0, Math.min(100, Math.round(raw)));
  return `<div class="dim-row">
    <div class="dim-top">
      <span class="dim-name">${label}</span>
      <span class="tiny muted">${raw.toFixed(1)}</span>
      <b style="color:${color}">${value}</b>
    </div>
    <div class="dim-bar"><i style="width:${value}%;background:${color}"></i></div>
  </div>`;
}

function swatchMarkup(app) {
  return COLOR_SWATCHES.map(({ color, label }) => {
    const active = color.toUpperCase() === app.body_color.toUpperCase();
    return `<button class="pet-swatch" data-action="pet-color" data-color="${color}"
      aria-pressed="${active}" aria-label="${label} ${color}" title="${label} ${color}"
      style="--swatch:${color}"></button>`;
  }).join("");
}

function rgbRowMarkup(label, channel, value) {
  return `<div class="pet-rgb-row">
    <span class="pet-rgb-label" aria-hidden="true">${label}</span>
    <input type="range" min="0" max="255" step="1" value="${value}"
      data-pet-channel="${channel}" aria-label="${label} 通道滑杆">
    <input type="number" min="0" max="255" step="1" value="${value}"
      data-pet-channel-num="${channel}" aria-label="${label} 通道数值">
  </div>`;
}

function petStudio() {
  const app = currentAppearance();
  const rgb = hexToRgb(app.body_color);
  const hsv = rgbToHsv(rgb);
  return `<section class="card card-pad pet-studio" aria-labelledby="pet-studio-title">
    <div class="card-head">
      <div class="card-title" id="pet-studio-title">${icon("smile", "icon icon-sm")} 外观</div>
      <span class="tiny muted pet-save-status" id="pet-appearance-status" aria-live="polite">${esc(appearanceStatusText())}</span>
    </div>
    <div class="pet-studio-grid">
      <div class="pet-stage-wrap">
        <div class="pet-stage" data-pet-stage aria-hidden="true"></div>
        <div class="pet-expression-caption" id="pet-expression-caption">${esc(expressionCaption())}</div>
      </div>
      <div class="pet-studio-controls">
        <div class="pet-ctl">
          <span class="pet-ctl-label">猫咪</span>
          <div class="pet-shapes" role="group" aria-label="选择猫咪">
            ${SHAPES.map(({ key, label, hint }) => `<button class="pet-shape"
              data-action="pet-cat" data-cat="${key}"
              aria-pressed="${app.cat_type === key}" title="${esc(hint)}">
              <span class="pet-thumb" data-pet-cat-thumb="${key}" aria-hidden="true"></span>
              <span>${label}</span>
            </button>`).join("")}
          </div>
        </div>

        <div class="pet-color">
          <div class="pet-ctl-label">瞳色 <span class="pet-hex" id="pet-hex">${app.body_color}</span></div>
          <div class="pet-color-area">
            <div class="pet-wheel-wrap">
              <canvas id="pet-wheel" width="224" height="224" aria-label="颜色盘：拖动选择色相与饱和度"></canvas>
              <span class="pet-wheel-knob" id="pet-wheel-knob" aria-hidden="true"></span>
            </div>
            <div class="pet-color-side">
              <div class="pet-swatches" role="group" aria-label="快捷颜色">${swatchMarkup(app)}</div>
              <div class="pet-color-native-row">
                <label class="pet-native" for="pet-color-native">
                  <span class="pet-native-chip" aria-hidden="true"></span> 系统取色器
                  <input id="pet-color-native" type="color" value="${app.body_color}" />
                </label>
                <label class="pet-brightness" for="pet-wheel-value">
                  明度
                  <input id="pet-wheel-value" type="range" min="0" max="100" step="1"
                    value="${Math.round(hsv.v * 100)}" aria-label="颜色明度" />
                </label>
              </div>
              <div class="pet-rgb" id="pet-rgb">
                ${rgbRowMarkup("R", "r", rgb.r)}
                ${rgbRowMarkup("G", "g", rgb.g)}
                ${rgbRowMarkup("B", "b", rgb.b)}
              </div>
            </div>
          </div>
        </div>

        <div class="pet-ctl">
          <span class="pet-ctl-label">动作</span>
          <div class="pet-expressions" role="group" aria-label="动作预览">
            <button class="pet-expr" data-action="pet-expression" data-expr="auto"
              aria-pressed="${state.petExpression === "auto"}">跟随状态</button>
            ${EXPRESSIONS.map(({ key, label }) => `<button class="pet-expr"
              data-action="pet-expression" data-expr="${key}"
              aria-pressed="${state.petExpression === key}">${label}</button>`).join("")}
          </div>
        </div>

        <div class="pet-ctl pet-ctl-between">
          <div>
            <div class="small"><b>动作播放</b></div>
            <div class="tiny muted">
              呼吸、漂浮、眨眼${state.reduceMotion ? "；系统已开启减少动态效果" : "；只影响外观，不影响状态"}
            </div>
          </div>
          <label class="pet-switch">
            <input type="checkbox" id="pet-motion" ${app.motion_enabled ? "checked" : ""} />
            <span aria-hidden="true"></span>
            <em class="sr-only">动作播放</em>
          </label>
        </div>

        <p class="tiny muted pet-studio-note">
          刷新状态、互动和升级都不会改变这里的外观。换轮廓只用当前种子，不会因为后台更新而变化。
        </p>
      </div>
    </div>
  </section>`;
}

function petFloatingSettings() {
  const f = state.floating;
  const motion = currentAppearance().motion_enabled;
  return `<section class="card card-pad pet-floating-settings" aria-labelledby="pet-floating-title">
    <div class="card-head">
      <div class="card-title" id="pet-floating-title">${icon("monitor", "icon icon-sm")} 桌面浮层</div>
      <span class="tiny muted" data-floating-state>${f.enabled ? "正在陪着你" : "已隐藏"}</span>
    </div>
    <div class="pet-setting">
      <div>
        <div class="small"><b>显示浮层</b></div>
        <div class="tiny muted">在所有页面保留一个小伙伴，可拖动到顺手的角落</div>
      </div>
      <button class="btn small ${f.enabled ? "" : "ghost"}" data-action="pet-floating-toggle"
        aria-pressed="${f.enabled}">${f.enabled ? "已显示" : "已隐藏"}</button>
    </div>
    <div class="pet-setting">
      <div>
        <div class="small"><b>浮层大小</b></div>
        <div class="tiny muted">小一点不挡内容，大一点更容易点</div>
      </div>
      <div class="seg" role="group" aria-label="浮层大小">
        ${Object.entries(DOCK_SIZES).map(([key, label]) => `<button
          data-action="pet-floating-size" data-size="${key}"
          aria-pressed="${f.size === key}">${label}</button>`).join("")}
      </div>
    </div>
    <div class="pet-setting">
      <div>
        <div class="small"><b>动作播放</b></div>
        <div class="tiny muted">呼吸、漂浮、眨眼；关闭后保持静止</div>
      </div>
      <button class="btn small ${motion ? "" : "ghost"}" data-action="pet-motion-toggle"
        aria-pressed="${motion}">${motion ? "已开启" : "已关闭"}</button>
    </div>
    <div class="pet-setting">
      <div>
        <div class="small"><b>位置</b></div>
        <div class="tiny muted">拖动后按视口比例记住，换窗口大小也不会跑丢</div>
      </div>
      <button class="btn small ghost" data-action="pet-floating-reset">重置位置</button>
    </div>
    <p class="tiny muted" style="margin:0">浮层偏好只存在当前浏览器；轮廓、颜色和表情存本机数据库，换浏览器也能恢复。</p>
  </section>`;
}

function expressionCaption() {
  if (state.petReaction) return "刚刚被摸了摸";
  if (state.petExpression && state.petExpression !== "auto") {
    return `预览 · ${EXPRESSION_LABELS[state.petExpression] || "表情"}（不改变真实心情）`;
  }
  const mood = state.pet?.state?.mood_label || "安静";
  return `跟随状态 · ${mood}`;
}

function syncAppearanceUI() {
  const app = currentAppearance();
  const expression = currentExpression();
  const stageExpression = studioExpression();
  const name = state.pet?.name || "你的数字伙伴";
  const mood = state.pet?.state?.mood_label || "安静";

  document.querySelectorAll("[data-pet-stage],[data-pet-preview]").forEach((el) => {
    if (!el.querySelector("[data-pet-cat]")) {
      el.innerHTML = petMarkup(app, {
        expression: stageExpression,
        label: `${name}，${EXPRESSION_LABELS[stageExpression] || mood}`,
        decorative: true,
        facing: "right",
      });
    }
    updatePetMarkup(el, app, {
      expression: stageExpression,
      label: `${name}，${EXPRESSION_LABELS[stageExpression] || mood}`,
      facing: "right",
    });
  });

  document.querySelectorAll("[data-pet-figure]").forEach((el) => {
    const inDock = Boolean(el.closest(".pet-dock-figure"));
    if (!el.querySelector("[data-pet-cat]")) {
      el.innerHTML = petMarkup(app, {
        expression,
        label: `${name}，${mood}`,
        decorative: inDock,
        facing: inDock ? state.dockFacing : "right",
      });
    }
    updatePetMarkup(el, app, {
      expression,
      label: `${name}，${mood}`,
      facing: inDock ? state.dockFacing : "right",
    });
  });

  document.querySelectorAll("[data-pet-cat-thumb]").forEach((el) => {
    const cat = el.dataset.petCatThumb;
    if (!SHAPES.some((item) => item.key === cat)) return;
    if (!el.querySelector("[data-pet-cat]")) {
      el.innerHTML = petThumbMarkup({ ...app, cat_type: cat }, { expression: "idle" });
    }
    updatePetMarkup(el, { ...app, cat_type: cat }, { expression: "idle", static: true });
  });

  document.querySelectorAll('[data-action="pet-cat"]').forEach((btn) => {
    btn.setAttribute("aria-pressed", String(btn.dataset.cat === app.cat_type));
  });
  document.querySelectorAll("[data-pet-color]").forEach((btn) => {
    const color = normalizeHex(btn.dataset.color);
    btn.setAttribute("aria-pressed", String(Boolean(color) && color === app.body_color));
  });
  document.querySelectorAll("[data-pet-expression]").forEach((btn) => {
    btn.setAttribute("aria-pressed", String((btn.dataset.expr || "auto") === (state.petExpression || "auto")));
  });

  const native = $("#pet-color-native");
  if (native && native.value.toUpperCase() !== app.body_color) native.value = app.body_color;
  const hex = $("#pet-hex");
  if (hex) hex.textContent = app.body_color;

  const rgb = hexToRgb(app.body_color);
  [["r", rgb.r], ["g", rgb.g], ["b", rgb.b]].forEach(([channel, value]) => {
    const range = document.querySelector(`[data-pet-channel="${channel}"]`);
    if (range && document.activeElement !== range) range.value = value;
    const num = document.querySelector(`[data-pet-channel-num="${channel}"]`);
    if (num && document.activeElement !== num) num.value = value;
  });
  const valueInput = $("#pet-wheel-value");
  if (valueInput && document.activeElement !== valueInput) {
    valueInput.value = Math.round(rgbToHsv(rgb).v * 100);
  }
  updateWheelKnob();

  const motion = $("#pet-motion");
  if (motion && motion.checked !== app.motion_enabled) motion.checked = app.motion_enabled;
  const caption = $("#pet-expression-caption");
  if (caption) caption.textContent = expressionCaption();
  updateAppearanceStatus();

  const side = $("#side-pet-text");
  if (side) {
    side.textContent = state.pet
      ? `${state.pet.name} · ${mood}，我在这里。`
      : "慢慢来，我会在这里。";
  }
  syncFloatingUI();
}

function syncFloatingUI() {
  const f = state.floating;
  const motion = currentAppearance().motion_enabled;
  document.querySelectorAll('[data-action="pet-floating-toggle"]').forEach((btn) => {
    btn.textContent = f.enabled ? "已显示" : "已隐藏";
    btn.classList.toggle("ghost", !f.enabled);
    btn.setAttribute("aria-pressed", String(f.enabled));
  });
  document.querySelectorAll('[data-action="pet-floating-size"]').forEach((btn) => {
    btn.setAttribute("aria-pressed", String(btn.dataset.size === f.size));
  });
  document.querySelectorAll('[data-action="pet-motion-toggle"]').forEach((btn) => {
    btn.textContent = motion ? "已开启" : "已关闭";
    btn.classList.toggle("ghost", !motion);
    btn.setAttribute("aria-pressed", String(motion));
  });
  const stateLabel = document.querySelector("[data-floating-state]");
  if (stateLabel) stateLabel.textContent = f.enabled ? "正在陪着你" : "已隐藏";
}

/* ---------------------------------------------------------------- 全局宠物浮层 */

function renderPetDock() {
  const dock = $("#pet-dock");
  if (!dock) return;
  if (dockDrag) return; // 拖动期间不要重建 DOM，否则会丢指针捕获
  if (!state.floating.enabled) {
    dock.hidden = true;
    dock.innerHTML = "";
    return;
  }
  if (!state.pet) {
    dock.hidden = true;
    dock.innerHTML = "";
    return;
  }
  dock.hidden = false;
  dock.dataset.size = state.floating.size;
  const app = currentAppearance();
  const expression = currentExpression();
  const mood = state.pet.state?.mood_label || "安静";
  const happiness = Math.round(Number(state.pet.state?.happiness ?? 0));
  const energy = Math.round(Number(state.pet.state?.energy ?? 0));
  const level = Number(state.pet.growth?.level || state.pet.growth_level || 1);
  const bubble = state.dockBubble;
  dock.innerHTML = `<div class="pet-dock-card${state.dockMenu ? " is-open" : ""}">
    ${bubble ? `<div class="pet-dock-bubble" role="status">
      <b>${esc(state.pet.name)}</b>
      <span>${esc(bubble.text)}</span>
      <button class="pet-dock-bubble-x" data-action="pet-dock-dismiss" aria-label="收起消息">×</button>
    </div>` : ""}
    <div class="pet-dock-actions" id="pet-dock-actions" ${state.dockMenu ? "" : "hidden"}>
      <button class="chip" data-action="pet-dock-interact" data-type="pet">摸摸</button>
      <button class="chip" data-action="pet-dock-interact" data-type="play">陪玩</button>
      <button class="chip" data-action="pet-dock-interact" data-type="rest">一起休息</button>
      <button class="chip" data-action="pet-dock-chat">和它聊天</button>
      <button class="chip" data-action="pet-dock-go">去看看</button>
      <button class="chip" data-action="pet-dock-hide">隐藏浮层</button>
    </div>
    <div class="pet-dock-figure" data-pet-drag data-pet-figure="dock" tabindex="0" role="button"
      aria-label="${esc(state.pet.name)}，${esc(mood)}，精力 ${energy}，等级 ${level}。点击摸摸，按住可以拖到别处"
      title="点一下摸摸 · 按住可以拖动">
      ${petMarkup(app, { expression, label: `${state.pet.name}，${mood}`, decorative: true })}
    </div>
    <div class="pet-dock-foot">
      <span class="pet-dock-name">${esc(state.pet.name)}</span>
      <span class="pet-dock-lv">Lv.${level}</span>
      <button class="pet-dock-menu" data-action="pet-dock-menu"
        aria-expanded="${state.dockMenu}" aria-controls="pet-dock-actions" aria-label="更多互动">···</button>
      <span class="pet-dock-mood">心情 ${happiness} · 精力 ${energy}</span>
    </div>
  </div>`;
  applyDockPosition();
}

function dockLimits(width, height) {
  const margin = 8;
  const bottomGuard = window.innerWidth <= 880 ? 78 : 8;
  return {
    margin,
    maxX: Math.max(margin, window.innerWidth - width - margin),
    maxY: Math.max(margin, window.innerHeight - height - bottomGuard),
  };
}

function updateDockPanelSide() {
  const dock = $("#pet-dock");
  if (!dock || dock.hidden) return;
  const rect = dock.getBoundingClientRect();
  dock.dataset.panel = rect.left + rect.width / 2 > window.innerWidth / 2 ? "left" : "right";
  dock.dataset.panelY = rect.top + rect.height / 2 > window.innerHeight / 2 ? "up" : "down";
}

function defaultDockBottom() {
  if (state.route !== "chat") return "";
  const composer = $(".composer");
  if (!composer) return "";
  const top = composer.getBoundingClientRect().top;
  if (!top) return "";
  return `${Math.max(8, Math.round(window.innerHeight - top + 8))}px`;
}

function applyDockPosition() {
  const dock = $("#pet-dock");
  if (!dock || dock.hidden) return;
  const f = state.floating;
  if (f.legacy) {
    const legacy = f.legacy;
    f.legacy = null;
    setDockPosition(legacy.x, legacy.y);
    saveFloatingPrefs();
    return;
  }
  if (!f.pos) {
    dock.style.left = "";
    dock.style.top = "";
    dock.style.right = "";
    dock.style.bottom = defaultDockBottom();
    dock.dataset.floating = "false";
    updateDockPanelSide();
    return;
  }
  const rect = dock.getBoundingClientRect();
  const width = rect.width || 124;
  const height = rect.height || 150;
  const { margin, maxX, maxY } = dockLimits(width, height);
  setDockPosition(margin + f.pos.rx * (maxX - margin), margin + f.pos.ry * (maxY - margin));
}

function setDockPosition(x, y) {
  const dock = $("#pet-dock");
  if (!dock) return { x, y };
  const rect = dock.getBoundingClientRect();
  const width = rect.width || 124;
  const height = rect.height || 150;
  const { margin, maxX, maxY } = dockLimits(width, height);
  const nx = Math.min(maxX, Math.max(margin, x));
  const ny = Math.min(maxY, Math.max(margin, y));
  state.floating.pos = {
    rx: maxX > margin ? clamp01((nx - margin) / (maxX - margin)) : 0,
    ry: maxY > margin ? clamp01((ny - margin) / (maxY - margin)) : 0,
  };
  dock.style.left = `${Math.round(nx)}px`;
  dock.style.top = `${Math.round(ny)}px`;
  dock.style.right = "auto";
  dock.style.bottom = "auto";
  dock.dataset.floating = "true";
  updateDockPanelSide();
  return { x: nx, y: ny };
}

function saveFloatingPrefs() {
  const f = state.floating;
  try {
    localStorage.setItem(FLOATING_KEY, JSON.stringify({
      enabled: f.enabled, size: f.size, pos: f.pos,
    }));
    localStorage.removeItem(DOCK_POS_KEY);
    return true;
  } catch {
    return false;
  }
}

function startDockDrag(event, handle) {
  if (event.pointerType === "mouse" && event.button !== 0) return;
  const dock = $("#pet-dock");
  if (!dock) return;
  const rect = dock.getBoundingClientRect();
  dockDrag = {
    pointerId: event.pointerId,
    startX: event.clientX,
    startY: event.clientY,
    left: rect.left,
    top: rect.top,
    moved: false,
    lastX: event.clientX,
    lastT: performance.now(),
  };
  dock.classList.remove("is-settling");
  dock.classList.add("is-dragging");
  try {
    handle.setPointerCapture?.(event.pointerId);
  } catch {
    /* 某些浏览器不支持捕获，仍可用 document 事件拖动 */
  }
}

function moveDockDrag(event) {
  if (!dockDrag || event.pointerId !== dockDrag.pointerId) return;
  const dx = event.clientX - dockDrag.startX;
  const dy = event.clientY - dockDrag.startY;
  if (!dockDrag.moved && Math.hypot(dx, dy) < 5) return;
  dockDrag.moved = true;
  state.dockMoved = true;

  const now = performance.now();
  const vx = (event.clientX - dockDrag.lastX) / Math.max(16, now - dockDrag.lastT);
  if (Math.abs(vx) > 0.04) {
    state.dockFacing = vx < 0 ? "left" : "right";
    setPetAction($('[data-pet-figure="dock"]'), Math.abs(vx) > 0.75 ? "run" : "walk", {
      facing: state.dockFacing,
    });
  }
  dockDrag.lastX = event.clientX;
  dockDrag.lastT = now;

  const dock = $("#pet-dock");
  if (dock) dock.style.setProperty("--pet-tilt", `${Math.max(-6, Math.min(6, dx / 26)).toFixed(2)}deg`);
  setDockPosition(dockDrag.left + dx, dockDrag.top + dy);
}

function endDockDrag() {
  if (!dockDrag) return;
  const moved = dockDrag.moved;
  dockDrag = null;
  const dock = $("#pet-dock");
  dock?.classList.remove("is-dragging");
  if (dock) {
    dock.style.setProperty("--pet-tilt", "0deg");
    dock.classList.add("is-settling");
    setTimeout(() => dock.classList.remove("is-settling"), 460);
  }
  setPetAction($('[data-pet-figure="dock"]'), "idle", { facing: state.dockFacing });
  if (moved) {
    saveFloatingPrefs();
    setTimeout(() => { state.dockMoved = false; }, 280);
  }
}

async function dockInteract(type) {
  if (!state.pet) {
    location.hash = "#/pet";
    return;
  }
  state.dockMenu = false;
  state.petReaction = type === "rest" ? "sleepy" : "happy";
  clearTimeout(petReactionTimer);
  petReactionTimer = setTimeout(() => {
    state.petReaction = null;
    syncAppearanceUI();
    renderPetDock();
  }, 2200);
  syncAppearanceUI();
  renderPetDock();
  try {
    const res = await api("/api/pet/interact", {
      method: "POST",
      body: { interaction_type: type },
    });
    showDockBubble(res.interaction?.reply || "它回应了你");
    await refresh();
  } catch (err) {
    state.petReaction = null;
    syncAppearanceUI();
    renderPetDock();
    toast(err.message, "err");
  }
}

function showDockBubble(text) {
  state.dockMenu = false;
  state.dockBubble = { text, at: Date.now() };
  renderPetDock();
  clearTimeout(dockBubbleTimer);
  dockBubbleTimer = setTimeout(() => {
    if (state.dockBubble?.text !== text) return;
    state.dockBubble = null;
    renderPetDock();
  }, 7000);
}

async function openPetChat() {
  if (!state.pet) {
    location.hash = "#/pet";
    return;
  }
  const pet = state.pet;
  const s = pet.state || {};
  const mood = s.mood_label || "安静";
  state.dockMenu = false;
  state.chatPetContext = {
    pet_id: pet.id,
    name: pet.name,
    mood,
    energy: Math.round(Number(s.energy ?? 0)),
    fatigue: Math.round(Number(s.fatigue ?? 0)),
    personality: pet.personality_label || pet.personality || "",
  };
  state.chatDraft = `${pet.name}，今天过得怎么样？`;
  location.hash = "#/chat";
  if (state.route !== "chat") {
    state.route = "chat";
    render();
  }
  setTimeout(() => {
    const input = $("#chat-input");
    if (input) {
      input.value = state.chatDraft;
      input.dispatchEvent(new Event("input"));
      input.focus();
    }
  }, 40);
  try {
    const res = await api("/api/pet/interact", {
      method: "POST",
      body: { interaction_type: "talk", message: "用户从浮层打开了聊天" },
    });
    showDockBubble(res.interaction?.reply || "它抬头看着你");
    await refresh();
  } catch (err) {
    toast(err.message, "err");
  }
}

/* ---------------------------------------------------------------- 颜色盘 */

function drawWheel(canvas) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const size = canvas.width;
  const radius = size / 2;
  const image = ctx.createImageData(size, size);
  const data = image.data;
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      const dx = (x + 0.5 - radius) / radius;
      const dy = (y + 0.5 - radius) / radius;
      const distance = Math.hypot(dx, dy);
      const offset = (y * size + x) * 4;
      if (distance > 1) {
        data[offset + 3] = 0;
        continue;
      }
      const hue = ((Math.atan2(dy, dx) * 180) / Math.PI + 360) % 360;
      const { r, g, b } = hsvToRgb(hue, Math.min(1, distance), 1);
      data[offset] = r;
      data[offset + 1] = g;
      data[offset + 2] = b;
      data[offset + 3] = Math.max(0, Math.min(1, (1 - distance) * 22)) * 255;
    }
  }
  ctx.putImageData(image, 0, 0);
}

function updateWheelKnob() {
  const knob = $("#pet-wheel-knob");
  if (!knob) return;
  const app = currentAppearance();
  const hsv = rgbToHsv(hexToRgb(app.body_color));
  const angle = (hsv.h * Math.PI) / 180;
  knob.style.left = `${50 + Math.cos(angle) * hsv.s * 50}%`;
  knob.style.top = `${50 + Math.sin(angle) * hsv.s * 50}%`;
  knob.style.background = app.body_color;
}

function setColorFromHsv(h, s, v) {
  setAppearance({ body_color: rgbToHex(hsvToRgb(h, s, v)) });
}

function paintWheelAt(event, canvas) {
  const rect = canvas.getBoundingClientRect();
  const radius = rect.width / 2;
  const dx = event.clientX - (rect.left + radius);
  const dy = event.clientY - (rect.top + radius);
  const distance = Math.min(1, Math.hypot(dx, dy) / radius);
  let hue = (Math.atan2(dy, dx) * 180) / Math.PI;
  if (hue < 0) hue += 360;
  const valueInput = $("#pet-wheel-value");
  const value = valueInput ? Number(valueInput.value) / 100 : 1;
  setColorFromHsv(hue, distance, value);
}

function initPetStudio() {
  const canvas = $("#pet-wheel");
  if (!canvas) return;
  drawWheel(canvas);
  syncAppearanceUI();
}

function handleColorChannel(channel, value) {
  const rgb = hexToRgb(currentAppearance().body_color);
  if (!["r", "g", "b"].includes(channel)) return;
  const next = { ...rgb, [channel]: Math.max(0, Math.min(255, Number(value))) };
  if (!Number.isFinite(next[channel])) return;
  setAppearance({ body_color: rgbToHex(next) });
}

function petCreateView(meta) {
  const list = (meta.personalities && meta.personalities.length) ? meta.personalities : PET_FALLBACK;
  return `
    <header class="page-head">
      <div>
        <h1>小伙伴</h1>
        <p class="sub">它会跟着你的作息、任务和互动慢慢长大。状态只由真实数据推导。</p>
      </div>
    </header>
    <section class="card card-pad pet-create">
      <div class="pet-create-head">
        <div class="pet-stage mini" data-pet-preview aria-hidden="true"></div>
        <div class="pet-create-copy">
          <h2>先认识一下</h2>
          <p class="small muted">给小伙伴起个名字，选一种性格。轮廓和颜色之后随时能改。</p>
          <div class="pet-create-tools">
            <button class="btn ghost small" data-action="pet-reroll">
              ${icon("refresh", "icon icon-sm")} 换一个轮廓
            </button>
            <div class="pet-swatches" role="group" aria-label="快捷颜色">${swatchMarkup(currentAppearance())}</div>
          </div>
        </div>
      </div>
      <form id="pet-form">
        <div class="field">
          <label for="pet-name">名字</label>
          <input id="pet-name" maxlength="20" placeholder="比如：小井" required>
        </div>
        <div class="field">
          <label for="pet-personality">性格</label>
          <select id="pet-personality">
            ${list.map((p) => `<option value="${esc(p.key)}">${esc(p.label)} · ${esc(p.desc || "")}</option>`).join("")}
          </select>
        </div>
        <button class="btn primary" type="submit">${icon("heart", "icon icon-sm")} 创建小伙伴</button>
      </form>
      <p class="tiny muted">休息不会扣经验；状态不会因为你忙就下降来催你。</p>
    </section>`;
}

function viewPet() {
  const meta = state.petMeta || {};
  if (!state.pet) return petCreateView(meta);

  const pet = state.pet;
  const s = pet.state || {};
  const g = state.petGrowth || pet.growth || {};
  const prefs = state.petPrefs || {};
  const sug = state.petSuggest;
  const recent = g.recent || [];
  const history = state.petHistory || [];
  const list = (meta.personalities && meta.personalities.length) ? meta.personalities : PET_FALLBACK;
  const proactive = prefs.proactive_enabled !== false;
  const mood = s.mood_label || "安静";
  const xp = Number(g.experience ?? s.experience ?? 0);
  const nextXp = Number(g.next_level_xp || 0);
  const progress = Number(g.progress_to_next || 0);

  return `
    <header class="page-head">
      <div>
        <h1>小伙伴</h1>
        <p class="sub">${esc(pet.name)} 已经陪你 ${Number(pet.days_together || 1)} 天 · 状态来自健康、任务与互动</p>
      </div>
      <div class="head-actions">
        <button class="btn" data-action="pet-refresh">${icon("refresh", "icon icon-sm")} 刷新状态</button>
        <button class="btn ghost" data-action="go-health">${icon("heart", "icon icon-sm")} 看健康</button>
      </div>
    </header>

    <section class="card card-pad pet-hero">
      <div class="pet-hero-figure" data-pet-figure="hero"></div>
      <div class="pet-hero-main">
        <div class="h-badges">
          <span class="badge ok">Lv.${Number(g.level || s.growth_level || 1)} ${esc(g.level_title || "")}</span>
          <span class="pill">${esc(pet.personality_label || "")}</span>
          <span class="pill">${esc(mood)}</span>
        </div>
        <h2 class="pet-name">${esc(pet.name)}</h2>
        <p class="h-lead">${esc(pet.personality_desc || "它在这里，陪你按自己的节奏来。")}</p>
        <div class="pet-bars">
          ${PET_BARS.map(([key, label, color]) => petBar(key, label, color, s)).join("")}
        </div>
      </div>
    </section>

    ${petStudio()}
    ${petFloatingSettings()}

    ${sug && sug.status === "suggested" ? `
      <section class="card card-pad pet-suggest" style="margin-top:16px">
        <div class="card-head">
          <div class="card-title">${icon("sparkles", "icon icon-sm")} 它想跟你说</div>
          <span class="tiny muted">${esc(sug.kind || "")}</span>
        </div>
        <p class="pet-say">${esc(sug.message)}</p>
        <div class="h-plan-actions">
          <button class="btn primary small" data-action="pet-accept"
            data-trigger="${esc(sug.trigger_key || "")}" data-kind="${esc(sug.kind || "")}"
            data-type="${esc(sug.interaction_type || "talk")}">好呀</button>
          <button class="btn ghost small" data-action="pet-dismiss"
            data-trigger="${esc(sug.trigger_key || "")}" data-kind="${esc(sug.kind || "")}">先不用</button>
        </div>
      </section>` : ""}

    <div class="grid-2" style="margin-top:16px">
      <div class="stack">
        <section class="card card-pad">
          <div class="card-head"><div class="card-title">${icon("smile", "icon icon-sm")} 和它待一会儿</div></div>
          <div class="chips">
            ${PET_TYPES.map(([key, label]) => `
              <button class="chip" data-action="pet-interact" data-type="${key}">${label}</button>`).join("")}
          </div>
          <p class="tiny muted" style="margin:0">你说累的时候，它会优先陪你休息，而不是拉你玩。</p>
        </section>

        <section class="card card-pad">
          <div class="card-head">
            <div class="card-title">${icon("clock", "icon icon-sm")} 最近互动</div>
            <span class="tiny muted">共 ${Number(pet.relationship?.interactions_total || history.length)} 次</span>
          </div>
          ${history.length ? history.slice(0, 8).map((h) => `
            <div class="pet-line">
              <span class="pill">${esc(h.label || h.interaction_type)}</span>
              <span class="pet-line-text">${esc(h.reply || "")}</span>
              <span class="tiny muted">${esc(String(h.created_at || "").slice(5, 16).replace("T", " "))}</span>
            </div>`).join("") : `<div class="empty">还没有互动。点上面的按钮，它会回应你。</div>`}
        </section>
      </div>

      <div class="stack">
        <section class="card card-pad">
          <div class="card-head">
            <div class="card-title">${icon("target", "icon icon-sm")} 成长</div>
            <span class="badge ok">${xp}${nextXp ? ` / ${nextXp}` : ""} XP</span>
          </div>
          <div class="dim-row">
            <div class="dim-top">
              <span class="dim-name">距下一级</span>
              <span class="tiny muted">${Number(g.xp_to_next || 0)} XP</span>
              <b>${progress}%</b>
            </div>
            <div class="dim-bar"><i style="width:${Math.max(0, Math.min(100, progress))}%;background:#0284c7"></i></div>
          </div>
          <div class="pet-stats">
            <div><b>${Number(g.tasks_completed || 0)}</b><span>完成的任务</span></div>
            <div><b>${Number(g.goal_milestones || 0)}</b><span>目标里程碑</span></div>
            <div><b>${Number(g.events_total || 0)}</b><span>成长事件</span></div>
          </div>
          ${recent.length ? `<div class="pet-growth-list">${recent.slice(0, 4).map((e) => `
            <div class="pet-growth-row">
              <span class="pill">+${Number(e.experience || 0)}</span>
              <span class="small">${esc(e.title || e.event_type)}</span>
              <span class="tiny muted">${esc(String(e.occurred_at || "").slice(5, 10))}</span>
            </div>`).join("")}</div>` : `<p class="tiny muted" style="margin:10px 0 0">完成任务或到达目标阶段，它会得到经验。</p>`}
        </section>

        <section class="card card-pad">
          <div class="card-head"><div class="card-title">${icon("sliders", "icon icon-sm")} 相处方式</div></div>
          <div class="pet-setting">
            <div>
              <div class="small"><b>主动关心</b></div>
              <div class="tiny muted">安静时段、冷却和去重都会生效</div>
            </div>
            <button class="btn small ${proactive ? "" : "ghost"}" data-action="pet-toggle-proactive">
              ${proactive ? "已开启" : "已关闭"}
            </button>
          </div>
          <div class="pet-setting">
            <div style="flex:1">
              <div class="small"><b>性格</b></div>
              <select id="pet-personality-change" class="pet-select">
                ${list.map((p) => `<option value="${esc(p.key)}" ${p.key === pet.personality ? "selected" : ""}>${esc(p.label)}</option>`).join("")}
              </select>
            </div>
            <button class="btn small ghost" data-action="pet-save-personality">保存</button>
          </div>
          <p class="tiny muted" style="margin:8px 0 0">状态说明：${esc(meta.disclaimer || "宠物状态是陪伴式映射，不是医学判断。")}</p>
        </section>
      </div>
    </div>`;
}

/* ---------------------------------------------------------------- 渲染 */
function render() {
  renderNav();
  document.body.dataset.route = state.route;
  const view = $("#view");
  if (state.loading) {
    view.innerHTML = `<div class="stack"><div class="skeleton" style="height:90px"></div>
      <div class="skeleton" style="height:200px"></div><div class="skeleton" style="height:200px"></div></div>`;
    return;
  }
  const map = { today: viewToday, health: viewHealth, pet: viewPet, chat: viewChat, goals: viewGoals, tasks: viewTasks, calendar: viewCalendar, memory: viewMemory };
  view.innerHTML = (map[state.route] || viewToday)();
  syncAppearanceUI();
  syncPickIndeterminate();
  if (state.route === "pet") initPetStudio();
  if (state.route === "today") initQuickNav();
  if (state.route === "memory" && !state.memoriesLoaded) {
    ensureMemories().then(() => { if (state.route === "memory") render(); });
  }
  if (state.route === "chat") {
    scrollChat();
    const input = $("#chat-input");
    if (input) autoGrow(input);
  }
  renderPetDock();
  if (state.route === "chat") requestAnimationFrame(applyDockPosition);
}

function autoGrow(el) {
  el.style.height = "auto";
  el.style.height = `${Math.min(el.scrollHeight, 140)}px`;
}

/* ---------------------------------------------------------------- 弹层 */
function openModal(html, { locked = false } = {}) {
  state.modalLocked = locked;
  $("#modal-root").innerHTML = `<div class="modal-backdrop" ${locked ? "" : 'data-action="close-modal"'}>
    <div class="modal" role="dialog" aria-modal="true">${html}</div></div>`;
  const input = $("#modal-root input, #modal-root textarea");
  if (input) setTimeout(() => input.focus(), 30);
}
function unlockModal() { state.modalLocked = false; }
function closeModal() {
  if (state.modalLocked) return;
  $("#modal-root").innerHTML = "";
  state.proposalModalId = null;
}

function openWelcomeModal() {
  const fallback = state.user?.name && state.user.name !== "小井" ? state.user.name : "";
  openModal(`
    <h2>先认识一下</h2>
    <p class="m-sub">这是你自己的 LifeOS，数据只保存在本机。先告诉我该怎么称呼你，之后可以在设置里随时改。</p>
    <form id="welcome-form">
      <div class="field">
        <label for="welcome-name">你的名字</label>
        <input id="welcome-name" maxlength="24" required autocomplete="nickname"
          value="${esc(fallback)}" placeholder="例如：小井" />
      </div>
      <div class="m-foot">
        <button type="submit" class="btn primary">开始使用</button>
      </div>
    </form>`, { locked: true });
}

function openQuickModal() {
  openModal(`
    <h2>快速记录</h2>
    <p class="m-sub">一句话就行：任务、日程、目标、偏好都可以。</p>
    <form id="quick-form">
      <div class="field">
        <label for="quick-text">内容</label>
        <textarea id="quick-text" rows="3" placeholder="例如：明天下午三点前把实验报告交给老师"></textarea>
      </div>
      <div class="m-foot">
        <button type="button" class="btn" data-action="close-modal">取消</button>
        <button type="button" class="btn" data-action="voice" data-target="quick-text">${icon("mic", "icon icon-sm")} 语音</button>
        <button type="submit" class="btn primary">识别并记录</button>
      </div>
    </form>`);
}

function openCheckinModal() {
  openModal(`
    <h2>今日打卡</h2>
    <p class="m-sub">说一句就行：「昨晚只睡了五个小时，今天很累，精力只有两分」。只记录你说出来的数值。</p>
    <form id="checkin-form">
      <div class="field">
        <label for="ci-text">今天的身体和状态</label>
        <textarea id="ci-text" rows="3" placeholder="例如：昨晚睡了 6 小时，早上跑步 20 分钟，现在精力 3 分"></textarea>
      </div>
      <div class="h-quick">
        ${["昨晚睡了 5 小时，精力 2 分，很累", "睡了 7.5 小时，精力 4 分", "跑步 30 分钟，喝了 800 毫升水"]
          .map((t) => `<button type="button" class="chip" data-action="fill-checkin" data-text="${esc(t)}">${esc(t)}</button>`)
          .join("")}
      </div>
      <div class="m-foot">
        <button type="button" class="btn" data-action="close-modal">取消</button>
        <button type="submit" class="btn primary">保存并评估</button>
      </div>
    </form>`);
}

function openHealthRecordModal() {
  const options = Object.entries(HEALTH_TYPES)
    .map(([key, meta]) => `<option value="${key}">${meta.label}</option>`).join("");
  openModal(`
    <h2>补记健康数据</h2>
    <p class="m-sub">手动补一条记录，保存后立即重算今天的精力。</p>
    <form id="health-record-form">
      <div class="field-row">
        <div class="field"><label for="hr-type">类型</label><select id="hr-type">${options}</select></div>
        <div class="field"><label for="hr-date">日期</label><input id="hr-date" type="date" value="${todayISO()}" /></div>
      </div>
      <div class="field" id="hr-num-wrap">
        <label for="hr-num">数值（<span id="hr-unit">小时</span>）</label>
        <input id="hr-num" type="number" step="0.5" min="0" />
      </div>
      <div class="field" id="hr-text-wrap" hidden>
        <label for="hr-text">描述</label>
        <input id="hr-text" placeholder="例如：有点累 / 偏头痛 / 吃得比较清淡" />
      </div>
      <div class="field"><label for="hr-note">备注（可选）</label><input id="hr-note" placeholder="补充说明" /></div>
      <div class="m-foot">
        <button type="button" class="btn" data-action="close-modal">取消</button>
        <button type="submit" class="btn primary">保存</button>
      </div>
    </form>`);
  syncHealthForm();
}

function syncHealthForm() {
  const type = $("#hr-type")?.value;
  if (!type) return;
  const meta = HEALTH_TYPES[type] || {};
  const numeric = meta.numeric !== false;
  const numWrap = $("#hr-num-wrap");
  const textWrap = $("#hr-text-wrap");
  if (numWrap) numWrap.hidden = !numeric;
  if (textWrap) textWrap.hidden = numeric;
  const unit = $("#hr-unit");
  if (unit) unit.textContent = meta.unit || "";
  const num = $("#hr-num");
  if (num) {
    num.step = type === "sleep" ? "0.5" : "1";
    if (type === "energy") { num.min = "1"; num.max = "5"; } else { num.min = "0"; num.removeAttribute("max"); }
  }
}

function openTaskModal() {
  openModal(`
    <h2>新建任务</h2>
    <p class="m-sub">低风险操作，保存后立即写入。</p>
    <form id="task-form">
      <div class="field"><label for="t-title">标题</label><input id="t-title" required placeholder="写清楚要做什么" /></div>
      <div class="field-row">
        <div class="field"><label for="t-date">日期</label><input id="t-date" type="date" value="${todayISO()}" /></div>
        <div class="field"><label for="t-time">开始时间</label><input id="t-time" type="time" /></div>
      </div>
      <div class="field-row">
        <div class="field"><label for="t-duration">时长（分钟）</label><input id="t-duration" type="number" min="5" step="5" value="30" /></div>
        <div class="field"><label for="t-goal">关联目标</label>
          <select id="t-goal"><option value="">不关联</option>
          ${state.goals.map((g) => `<option value="${esc(g.id)}">${esc(g.title)}</option>`).join("")}</select></div>
      </div>
      <div class="m-foot">
        <button type="button" class="btn" data-action="close-modal">取消</button>
        <button type="submit" class="btn primary">保存任务</button>
      </div>
    </form>`);
}

function openEventModal() {
  const now = new Date();
  const dt = `${todayISO()}T${pad(now.getHours() + 1)}:00`;
  openModal(`
    <h2>新建日程</h2>
    <p class="m-sub">会议、考试、约会都会进入日历，并参与冲突检测。</p>
    <form id="event-form">
      <div class="field"><label for="e-title">标题</label><input id="e-title" required placeholder="例如：实验室组会" /></div>
      <div class="field-row">
        <div class="field"><label for="e-start">开始</label><input id="e-start" type="datetime-local" value="${dt}" /></div>
        <div class="field"><label for="e-duration">时长（分钟）</label><input id="e-duration" type="number" min="15" step="15" value="60" /></div>
      </div>
      <div class="field-row">
        <div class="field"><label for="e-kind">类型</label>
          <select id="e-kind">
            <option value="personal">个人</option><option value="meeting">会议</option>
            <option value="exam">考试</option><option value="social">社交</option>
            <option value="health">健康</option><option value="work">工作</option>
          </select></div>
        <div class="field"><label for="e-impact">重要程度</label>
          <select id="e-impact"><option value="low">低</option><option value="medium" selected>中</option><option value="high">高</option></select></div>
      </div>
      <div class="field"><label for="e-location">地点</label><input id="e-location" placeholder="可选" /></div>
      <div class="m-foot">
        <button type="button" class="btn" data-action="close-modal">取消</button>
        <button type="submit" class="btn primary">保存日程</button>
      </div>
    </form>`);
}

function openGoalModal() {
  openModal(`
    <h2>新建长期目标</h2>
    <p class="m-sub">会先生成计划提案，你确认后才真正写入。</p>
    <form id="goal-form">
      <div class="field"><label for="g-title">目标</label><input id="g-title" required placeholder="例如：三个月内能自如地用英语对话" /></div>
      <div class="field"><label for="g-desc">成功标准</label><input id="g-desc" placeholder="可衡量的一句话" /></div>
      <div class="field-row">
        <div class="field"><label for="g-days">持续天数</label><input id="g-days" type="number" min="3" max="180" value="30" /></div>
        <div class="field"><label for="g-duration">每天时长（分钟）</label><input id="g-duration" type="number" min="5" step="5" value="20" /></div>
      </div>
      <div class="field-row">
        <div class="field"><label for="g-time">固定时间</label><input id="g-time" type="time" value="08:00" /></div>
        <div class="field"><label for="g-category">分类</label>
          <select id="g-category">
            <option value="study">学习</option><option value="health">健康</option>
            <option value="work">工作</option><option value="life">生活</option>
          </select></div>
      </div>
      <div class="m-foot">
        <button type="button" class="btn" data-action="close-modal">取消</button>
        <button type="submit" class="btn primary">生成计划</button>
      </div>
    </form>`);
}

async function openGoalDetail(id) {
  try {
    const { goal } = await api(`/api/goals/${id}`);
    const pct = goal.progress_pct || 0;
    const plan = goal.active_plan || {};
    const tasks = (goal.tasks || []).filter((t) => t.status !== "cancelled");
    openModal(`
      <h2>${esc(goal.title)}</h2>
      <p class="m-sub">${esc(goal.description || "没有填写描述")}</p>
      <div class="stat-row" style="grid-template-columns:repeat(3,1fr);margin-bottom:16px">
        ${statCard("完成度", `${pct}%`, "target")}
        ${statCard("计划版本", `v${plan.version || 1}`, "refresh")}
        ${statCard("剩余任务", String(tasks.filter((t) => t.status !== "done").length), "check-square")}
      </div>
      <div class="field"><label>当前策略</label><div class="small muted">${esc(plan.strategy || "—")}</div></div>
      <div class="field"><label>接下来 8 个任务</label>
        <div class="card card-pad" style="padding:4px 14px">
          ${tasks.filter((t) => t.status !== "done").slice(0, 8).map(taskRow).join("") || `<div class="empty">没有待办任务</div>`}
        </div>
      </div>
      <div class="m-foot">
        <button class="btn small" data-action="adjust-goal" data-id="${esc(goal.id)}" data-min="5">考试周 5 分钟</button>
        <button class="btn small" data-action="adjust-goal" data-id="${esc(goal.id)}" data-min="10">10 分钟</button>
        <button class="btn primary" data-action="close-modal">完成</button>
      </div>`);
  } catch (err) { toast(err.message, "err"); }
}

async function openProposalDetail(id) {
  try {
    const list = await api("/api/proposals?status=pending");
    const p = (list.proposals || []).find((x) => x.id === id);
    if (!p) { toast("提案已处理或不存在"); return; }
    rememberProposal(p);
    state.proposalModalId = p.id;
    openModal(proposalDetailBody(p));
  } catch (err) { toast(err.message, "err"); }
}

async function openSettings() {
  let health = {};
  try { health = await api("/api/health"); } catch { /* 忽略 */ }
  const agent = await api("/api/agent/status", { timeout: 8000 }).catch(() => ({ engine: "", label: "" }));
  openModal(`
    <h2>演示与数据</h2>
    <p class="m-sub">所有数据保存在本地 SQLite：${esc(health.db || "data/lifeos.db")}</p>
    <form id="username-form" class="card card-pad" style="margin-bottom:14px">
      <div class="field" style="margin-bottom:8px">
        <label for="settings-name">怎么称呼你</label>
        <input id="settings-name" maxlength="24" autocomplete="nickname"
          value="${esc(userName())}" placeholder="例如：小井" />
      </div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        <button type="submit" class="btn primary small">保存称呼</button>
        <span class="tiny muted">首页和对话里都会用这个名字</span>
      </div>
    </form>
    <div class="card card-pad" style="margin-bottom:14px">
      <div class="small"><b>当前 Agent</b>：${esc(agentEngineLabel(agent.engine) || agent.label || "状态未知")}${agent.degraded ? "（降级）" : ""}
        <span class="muted">${esc(agent.base || agent.error || "")}</span></div>
      <div class="small" style="margin-top:6px"><b>数据库</b>：${health.db_exists ? "正常" : "未初始化"} · 今天 ${esc(health.today || "")}</div>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <button class="btn" data-action="daily-check">${icon("refresh", "icon icon-sm")} 运行每日检查</button>
      <button class="btn" data-action="backup">${icon("inbox", "icon icon-sm")} 备份数据库</button>
      <button class="btn" data-action="open-logs">${icon("clock", "icon icon-sm")} 执行日志</button>
      <button class="btn danger" data-action="reset-demo">${icon("trash", "icon icon-sm")} 重置演示数据</button>
    </div>
    <div class="m-foot"><button class="btn primary" data-action="close-modal">关闭</button></div>`);
}

async function openLogs() {
  try {
    const { logs } = await api("/api/logs?limit=40");
    openModal(`
      <h2>执行日志</h2>
      <p class="m-sub">每次工具调用、提案执行都留痕，可追溯到前后状态。</p>
      <div class="stack" style="gap:8px">
        ${logs.map((l) => `
          <div class="card card-pad" style="padding:10px 12px">
            <div class="small" style="display:flex;gap:8px;align-items:center">
              <span class="pill">${esc(l.tool_name)}</span>
              <span class="badge ${l.status === "success" ? "ok" : "warn"}">${esc(l.status)}</span>
              <span class="muted tiny" style="margin-left:auto">${esc(String(l.started_at).replace("T", " "))}</span>
            </div>
            <div class="small" style="margin-top:4px">${esc(l.summary || "")}</div>
            ${l.proposal_title ? `<div class="tiny muted">提案：${esc(l.proposal_title)}</div>` : ""}
          </div>`).join("")}
      </div>
      <div class="m-foot"><button class="btn primary" data-action="close-modal">关闭</button></div>`);
  } catch (err) { toast(err.message, "err"); }
}

/* ---------------------------------------------------------------- 语音 */
let recognition = null;
let recording = false;

function toggleVoice(targetId) {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) {
    toast("当前浏览器不支持语音识别，请用 Chrome / Edge", "err");
    return;
  }
  if (recording && recognition) {
    recognition.stop();
    return;
  }
  recognition = new SR();
  recognition.lang = "zh-CN";
  recognition.interimResults = true;
  recognition.continuous = false;
  const target = document.getElementById(targetId);
  const micBtn = document.querySelector(`.mic[data-target="${targetId}"]`) ||
    document.querySelector(`[data-action="voice"][data-target="${targetId}"]`);
  recognition.onstart = () => {
    recording = true;
    micBtn?.classList.add("recording");
    toast("在听，请说话…");
  };
  recognition.onresult = (event) => {
    let text = "";
    for (let i = 0; i < event.results.length; i += 1) text += event.results[i][0].transcript;
    if (target) {
      target.value = text;
      target.dispatchEvent(new Event("input"));
    }
  };
  recognition.onerror = (event) => {
    if (event.error !== "aborted") toast(`语音识别失败：${event.error}`, "err");
  };
  recognition.onend = () => {
    recording = false;
    micBtn?.classList.remove("recording");
  };
  try { recognition.start(); } catch { toast("无法启动语音识别", "err"); }
}

/* ---------------------------------------------------------------- 动作 */
async function handleAction(action, ds) {
  switch (action) {
    case "quick-jump":
      jumpToSection(ds.quick);
      break;
    case "toggle-style":
      toggleStylePanel();
      break;
    case "set-palette":
      setPalette(ds.setPalette);
      break;
    case "set-theme":
      setTheme(ds.setTheme);
      break;
    case "go-chat":
      location.hash = "#/chat";
      break;
    case "go-goals":
      location.hash = "#/goals";
      break;
    case "go-tasks":
      location.hash = "#/tasks";
      break;
    case "go-calendar":
      location.hash = "#/calendar";
      break;
    case "open-quick":
      openQuickModal();
      break;
    case "open-task":
      openTaskModal();
      break;
    case "open-event":
      openEventModal();
      break;
    case "open-goal":
      openGoalModal();
      break;
    case "open-goal-detail":
      await openGoalDetail(ds.id);
      break;
    case "open-settings":
      await openSettings();
      break;
    case "open-logs":
      await openLogs();
      break;
    case "close-modal":
      closeModal();
      break;
    case "view-proposal":
      await openProposalDetail(ds.id);
      break;
    case "approve-proposal": {
      try {
        const p = findProposalSync(ds.id);
        if (!window.confirm(`确认执行「${p?.title || "这个提案"}」？执行后会立即写入本机数据。`)) break;
        const items = p ? pickItems(p) : [];
        const body = { confirm: true, intent: "approve" };
        if (items.length) {
          const draft = pickDraft(p);
          body.selection = pickSelection(p);
          if (Object.keys(draft.edits).length) body.edits = draft.edits;
        }
        const headers = await approvalHeaders();
        const res = await api(`/api/proposals/${ds.id}/approve`, { method: "POST", body, headers });
        toast(res.summary || "已执行");
        delete state.proposalDrafts[ds.id];
        delete state.proposalCache[ds.id];
        markProposalDecided(ds.id, "approved");
        closeModal();
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "invert-pick": {
      const p = findProposalSync(ds.id);
      if (p) pickInvert(p);
      break;
    }
    case "edit-pick": {
      openPickEdit(ds.id, ds.key);
      break;
    }
    case "undo-pick": {
      undoPickEdit(ds.id, ds.key);
      break;
    }
    case "toggle-pick-group": {
      const p = findProposalSync(ds.id);
      if (p) togglePickGroup(p, ds.group);
      break;
    }
    case "save-pick-edit": {
      savePickEdit();
      break;
    }
    case "reject-proposal": {
      try {
        const p = findProposalSync(ds.id);
        if (!window.confirm(`确认拒绝「${p?.title || "这个提案"}」？`)) break;
        const headers = await approvalHeaders();
        await api(`/api/proposals/${ds.id}/reject`, {
          method: "POST", headers,
          body: { reason_code: "user_declined", confirm: true, intent: "reject" },
        });
        toast("已拒绝，我会记住这次反馈");
        markProposalDecided(ds.id, "rejected");
        closeModal();
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "dismiss-suggestion": {
      try {
        await api(`/api/suggestions/${ds.id}/dismiss`, { method: "POST", body: {} });
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "toggle-task": {
      try {
        if (ds.status === "done") {
          await api(`/api/tasks/${ds.id}`, { method: "PATCH", body: { status: "todo", reason: "手动取消完成" } });
        } else {
          await api(`/api/tasks/${ds.id}/complete`, { method: "POST" });
        }
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "adjust-goal": {
      const minutes = Number(ds.min || 10);
      try {
        const res = await api(`/api/goals/${ds.id}/adjust`, {
          method: "POST",
          body: { duration_min: minutes, reason: `用户把节奏调整为每天 ${minutes} 分钟` },
        });
        toast("已生成调整提案，等你确认");
        await refresh();
        if (res.proposal?.id) await openProposalDetail(res.proposal.id);
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "cancel-event": {
      try {
        const res = await api(`/api/events/${ds.id}/cancel`, { method: "POST", body: { reason: "用户取消日程" } });
        toast("已生成取消提案，等你确认");
        await refresh();
        if (res.proposal?.id) await openProposalDetail(res.proposal.id);
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "daily-check": {
      try {
        const res = await api("/api/daily-check", { method: "POST" });
        toast(`检查完成：${res.conflicts} 个冲突，${res.overdue} 个逾期`);
        closeModal();
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "backup": {
      try {
        const res = await api("/api/backup", { method: "POST" });
        toast(res.path ? "已备份到 data/backups" : "数据库尚不存在");
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "reset-demo": {
      if (!window.confirm("会清空当前本地数据并重新灌入演示数据，确定吗？")) return;
      try {
        await api("/api/demo/reset", { method: "POST", timeout: 60000 });
        toast("演示数据已重置");
        closeModal();
        state.chat = [];
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "filter-task":
      state.taskFilter = ds.filter;
      render();
      break;
    case "week-prev":
      state.weekStart = addDays(state.weekStart, -7);
      await loadTasksAndEvents();
      render();
      break;
    case "week-next":
      state.weekStart = addDays(state.weekStart, 7);
      await loadTasksAndEvents();
      render();
      break;
    case "week-today":
      state.weekStart = startOfWeek(new Date());
      await loadTasksAndEvents();
      render();
      break;
    case "voice":
      toggleVoice(ds.target || "chat-input");
      break;
    case "pick-image":
      $("#chat-file")?.click();
      break;
    case "go-health":
      location.hash = "#/health";
      break;
    case "go-pet":
      location.hash = "#/pet";
      break;
    case "pet-refresh": {
      try {
        const res = await api("/api/pet/state/refresh", {
          method: "POST", body: { reason: "web_refresh" },
        });
        toast(res.status === "updated" ? "状态已按最近的数据更新" : "状态没有明显变化");
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "pet-interact": {
      try {
        const res = await api("/api/pet/interact", {
          method: "POST", body: { interaction_type: ds.type || "pet" },
        });
        toast(res.interaction?.reply || "它回应了你");
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "pet-accept": {
      try {
        await api("/api/pet/feedback", {
          method: "POST",
          body: { feedback: "accepted", trigger_key: ds.trigger, kind: ds.kind },
        });
        const res = await api("/api/pet/interact", {
          method: "POST", body: { interaction_type: ds.type || "talk" },
        });
        toast(res.interaction?.reply || "它很开心");
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "pet-dismiss": {
      try {
        await api("/api/pet/feedback", {
          method: "POST",
          body: { feedback: "dismissed", trigger_key: ds.trigger, kind: ds.kind },
        });
        toast("好，它先安静一会儿");
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "pet-toggle-proactive": {
      try {
        const current = state.petPrefs?.proactive_enabled !== false;
        await api("/api/pet/preferences", {
          method: "PATCH", body: { key: "proactive_enabled", value: !current },
        });
        toast(!current ? "主动关心已开启" : "主动关心已关闭");
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "pet-save-personality": {
      try {
        const value = $("#pet-personality-change")?.value;
        if (!value) return;
        await api("/api/pet", {
          method: "PATCH", body: { fields: { personality: value }, reason: "用户修改性格" },
        });
        toast("性格已更新");
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "pet-cat": {
      if (!ds.cat) return;
      setAppearance({ cat_type: ds.cat });
      break;
    }
    case "pet-color": {
      if (ds.color) setAppearance({ body_color: ds.color });
      break;
    }
    case "pet-expression": {
      state.petExpression = ds.expr || "auto";
      syncAppearanceUI();
      break;
    }
    case "pet-dock-menu": {
      state.dockMenu = !state.dockMenu;
      if (state.dockMenu) {
        state.dockBubble = null;
        clearTimeout(dockBubbleTimer);
      }
      renderPetDock();
      const target = state.dockMenu
        ? $("#pet-dock-actions .chip")
        : $("[data-action='pet-dock-menu']");
      target?.focus({ preventScroll: true });
      break;
    }
    case "pet-dock-dismiss": {
      state.dockBubble = null;
      renderPetDock();
      break;
    }
    case "pet-dock-interact": {
      await dockInteract(ds.type || "pet");
      break;
    }
    case "pet-dock-go": {
      state.dockMenu = false;
      state.dockBubble = null;
      location.hash = "#/pet";
      renderPetDock();
      break;
    }
    case "pet-dock-chat": {
      await openPetChat();
      break;
    }
    case "pet-dock-hide": {
      state.floating.enabled = false;
      state.dockMenu = false;
      state.dockBubble = null;
      saveFloatingPrefs();
      renderPetDock();
      syncFloatingUI();
      toast("浮层已隐藏，可在宠物页重新打开");
      break;
    }
    case "pet-floating-toggle": {
      state.floating.enabled = !state.floating.enabled;
      saveFloatingPrefs();
      renderPetDock();
      syncFloatingUI();
      toast(state.floating.enabled ? "浮层已显示" : "浮层已隐藏");
      break;
    }
    case "pet-floating-size": {
      if (!DOCK_SIZES[ds.size]) return;
      state.floating.size = ds.size;
      saveFloatingPrefs();
      renderPetDock();
      syncFloatingUI();
      break;
    }
    case "pet-floating-reset": {
      state.floating.pos = null;
      state.floating.legacy = null;
      saveFloatingPrefs();
      renderPetDock();
      toast("浮层位置已重置到右下角");
      break;
    }
    case "pet-motion-toggle": {
      setAppearance({ motion_enabled: !currentAppearance().motion_enabled });
      renderPetDock();
      syncFloatingUI();
      break;
    }
    case "pet-chat-clear": {
      state.chatPetContext = null;
      render();
      break;
    }
    case "health-checkin":
      openCheckinModal();
      break;
    case "health-add-record":
      openHealthRecordModal();
      break;
    case "fill-checkin": {
      const input = $("#ci-text");
      if (input) {
        input.value = ds.text || "";
        input.dispatchEvent(new Event("input"));
      }
      break;
    }
    case "health-quick": {
      try {
        const res = await api("/api/health/checkin", { method: "POST", body: { text: ds.text } });
        toast(res.reply || "已记录");
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "health-assess": {
      try {
        const res = await api("/api/health/assess", { method: "POST", body: {} });
        const a = res.assessment || {};
        toast(a.score != null ? `今天精力 ${a.score} 分（${a.level_label}）` : "数据还不够，先做个打卡");
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "health-plan": {
      try {
        const res = await api("/api/health/planning", {
          method: "POST", body: { apply: true, reason: "今天精力偏低" },
        });
        if (res.proposal?.id) {
          toast("已生成调整提案，等你确认");
          await refresh();
          await openProposalDetail(res.proposal.id);
        } else {
          toast(res.rule || "今天不用调整");
        }
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "health-del-record": {
      if (!window.confirm("删除这条健康记录？")) return;
      try {
        await api(`/api/health/records/${ds.id}`, { method: "DELETE" });
        toast("已删除");
        await refresh();
      } catch (err) { toast(err.message, "err"); }
      break;
    }
    case "chip": {
      location.hash = "#/chat";
      if (state.route !== "chat") { state.route = "chat"; render(); }
      await sendChat(ds.text);
      break;
    }
    case "new-session":
      state.sessionId = null;
      localStorage.removeItem("lifeos_session");
      state.chat = [];
      state.chatDraft = "";
      state.chatPetContext = null;
      toast("已开启新对话，长期记忆会从数据库重新读取");
      render();
      break;
    default:
      break;
  }
}

/* ---------------------------------------------------------------- 事件绑定 */
document.addEventListener("click", (event) => {
  const styleDock = $("#style-dock");
  if (styleDock && !styleDock.contains(event.target)) {
    const panel = $("#style-panel");
    if (panel && !panel.hidden) toggleStylePanel(false);
  }
  if (state.dockMenu && !event.target.closest("#pet-dock")) {
    state.dockMenu = false;
    renderPetDock();
  }
  const petFigure = event.target.closest("[data-pet-drag]");
  if (petFigure) {
    event.preventDefault();
    if (state.dockMoved) { state.dockMoved = false; return; }
    dockInteract("pet").catch((err) => toast(err.message, "err"));
    return;
  }
  const el = event.target.closest("[data-action]");
  if (!el) return;
  const action = el.dataset.action;
  /* 勾选框交给 change 事件，避免 preventDefault 把勾选状态回退 */
  if (action === "pick-item" || action === "pick-all" || action === "pick-group") return;
  if (action === "close-modal" && event.target !== el && !event.target.classList.contains("modal-backdrop")) {
    return;
  }
  if (el.tagName === "A") return;
  event.preventDefault();
  handleAction(action, el.dataset).catch((err) => toast(err.message, "err"));
});

document.addEventListener("pointerdown", (event) => {
  const handle = event.target.closest("[data-pet-drag]");
  if (handle) {
    startDockDrag(event, handle);
    return;
  }
  const canvas = event.target.closest("#pet-wheel");
  if (canvas) {
    wheelDrag = { pointerId: event.pointerId };
    try {
      canvas.setPointerCapture?.(event.pointerId);
    } catch {
      /* 无捕获时仍可用移动事件 */
    }
    paintWheelAt(event, canvas);
    event.preventDefault();
  }
});

document.addEventListener("pointermove", (event) => {
  if (dockDrag) moveDockDrag(event);
  if (wheelDrag && event.pointerId === wheelDrag.pointerId) {
    const canvas = $("#pet-wheel");
    if (canvas) paintWheelAt(event, canvas);
  }
});

document.addEventListener("pointerup", () => {
  if (dockDrag) endDockDrag();
  wheelDrag = null;
});

document.addEventListener("pointercancel", () => {
  if (dockDrag) endDockDrag();
  wheelDrag = null;
});

window.addEventListener("resize", () => {
  if (!state.floating.enabled) return;
  applyDockPosition();
});

document.addEventListener("submit", async (event) => {
  const form = event.target;
  event.preventDefault();
  try {
    if (form.id === "chat-form") {
      const input = $("#chat-input");
      const text = input.value.trim();
      input.value = "";
      autoGrow(input);
      await sendChat(text);
    } else if (form.id === "quick-form") {
      const text = $("#quick-text").value.trim();
      if (!text) return;
      const res = await api("/api/intake", { body: { text, channel: "web" } });
      toast(res.reply || "已记录");
      closeModal();
      await refresh();
      const p = (res.results || []).find((r) => r.proposal_id);
      if (p) await openProposalDetail(p.proposal_id);
    } else if (form.id === "task-form") {
      const body = {
        title: $("#t-title").value.trim(),
        scheduled_date: $("#t-date").value || todayISO(),
        start_time: $("#t-time").value || null,
        duration_min: Number($("#t-duration").value || 30),
        goal_id: $("#t-goal").value || null,
      };
      if (!body.title) return;
      await api("/api/tasks", { method: "POST", body });
      toast("任务已创建");
      closeModal();
      await refresh();
    } else if (form.id === "event-form") {
      const body = {
        title: $("#e-title").value.trim(),
        start_at: $("#e-start").value,
        duration_min: Number($("#e-duration").value || 60),
        kind: $("#e-kind").value,
        impact_level: $("#e-impact").value,
        location: $("#e-location").value.trim() || null,
      };
      if (!body.title || !body.start_at) return;
      await api("/api/events", { method: "POST", body });
      toast("日程已创建");
      closeModal();
      await refresh();
    } else if (form.id === "goal-form") {
      const body = {
        title: $("#g-title").value.trim(),
        description: $("#g-desc").value.trim() || null,
        days: Number($("#g-days").value || 30),
        duration_min: Number($("#g-duration").value || 20),
        start_time: $("#g-time").value || "08:00",
        category: $("#g-category").value,
        with_plan: true,
      };
      if (!body.title) return;
      const res = await api("/api/goals", { method: "POST", body });
      const p = (res.results || []).find((r) => r.proposal_id);
      toast(res.reply || "已生成计划提案");
      closeModal();
      await refresh();
      if (p) await openProposalDetail(p.proposal_id);
    } else if (form.id === "pet-form") {
      const name = $("#pet-name").value.trim();
      const personality = $("#pet-personality").value;
      if (!name) return;
      const res = await api("/api/pet", { method: "POST", body: { name, personality } });
      toast(res.created ? `${name} 来了` : "你们已经认识过啦");
      await refresh();
      location.hash = "#/pet";
    } else if (form.id === "welcome-form") {
      const name = $("#welcome-name").value.trim();
      if (!name) { toast("先写个名字吧", "err"); return; }
      const res = await api("/api/user/register", { method: "POST", body: { name } });
      state.user = res.user;
      unlockModal();
      closeModal();
      toast(`你好，${state.user?.name || name}`);
      await refresh();
    } else if (form.id === "username-form") {
      const name = $("#settings-name").value.trim();
      if (!name) { toast("名字不能为空", "err"); return; }
      const res = await api("/api/user", { method: "PATCH", body: { name } });
      state.user = res.user;
      toast("称呼已更新");
      closeModal();
      render();
    } else if (form.id === "checkin-form") {
      const text = $("#ci-text").value.trim();
      if (!text) return;
      const res = await api("/api/health/checkin", { method: "POST", body: { text } });
      toast(res.reply || "已记录");
      closeModal();
      await refresh();
    } else if (form.id === "health-record-form") {
      const type = $("#hr-type").value;
      const meta = HEALTH_TYPES[type] || {};
      const body = {
        record_type: type,
        record_date: $("#hr-date").value || todayISO(),
        note: $("#hr-note").value.trim() || null,
      };
      if (meta.numeric === false) {
        body.value_text = $("#hr-text").value.trim();
        if (!body.value_text) { toast("写一句描述", "err"); return; }
      } else {
        body.value_num = Number($("#hr-num").value);
        if (!body.value_num) { toast("填一个数值", "err"); return; }
      }
      const res = await api("/api/health/records", { method: "POST", body });
      const score = res.assessment?.score;
      toast(score != null ? `已记录，今天精力 ${Math.round(score)} 分` : "已记录");
      closeModal();
      await refresh();
    }
  } catch (err) {
    toast(err.message, "err");
  }
});

document.addEventListener("input", (event) => {
  const el = event.target;
  if (el.id === "chat-input") {
    state.chatDraft = el.value;
    autoGrow(el);
    if (state.route === "chat" && !state.floating.pos) {
      requestAnimationFrame(applyDockPosition);
    }
  }
  if (el.dataset?.petChannel) {
    handleColorChannel(el.dataset.petChannel, el.value);
    return;
  }
  if (el.dataset?.petChannelNum) {
    if (el.value !== "") handleColorChannel(el.dataset.petChannelNum, el.value);
    return;
  }
  if (el.id === "pet-wheel-value") {
    const hsv = rgbToHsv(hexToRgb(currentAppearance().body_color));
    setColorFromHsv(hsv.h, hsv.s, Number(el.value) / 100);
    return;
  }
  if (el.id === "pet-color-native") {
    setAppearance({ body_color: el.value });
  }
});

document.addEventListener("change", async (event) => {
  const pickEl = event.target.closest?.("[data-action='pick-item'],[data-action='pick-all'],[data-action='pick-group']");
  if (pickEl) {
    handlePickChange(pickEl.dataset, event.target.checked);
    return;
  }
  if (event.target.id === "hr-type") syncHealthForm();
  if (event.target.id === "pet-motion") {
    setAppearance({ motion_enabled: event.target.checked });
    return;
  }
  if (event.target.id === "pet-color-native") {
    setAppearance({ body_color: event.target.value });
    return;
  }
  if (event.target.dataset?.petChannelNum) {
    const channel = event.target.dataset.petChannelNum;
    const rgb = hexToRgb(currentAppearance().body_color);
    const value = event.target.value === "" ? rgb[channel] : Number(event.target.value);
    event.target.value = Math.max(0, Math.min(255, Math.round(Number.isFinite(value) ? value : rgb[channel])));
    handleColorChannel(channel, event.target.value);
    return;
  }
  if (event.target.id === "chat-file") {
    const file = event.target.files && event.target.files[0];
    event.target.value = "";
    if (file) await sendImage(file);
  }
});

document.addEventListener("paste", async (event) => {
  if (state.route !== "chat") return;
  const items = Array.from((event.clipboardData && event.clipboardData.items) || []);
  const image = items.find((item) => item.type && item.type.startsWith("image/"));
  if (!image) return;
  const file = image.getAsFile();
  if (file) {
    event.preventDefault();
    await sendImage(file);
  }
});

document.addEventListener("keydown", (event) => {
  const dockFigure = event.target.closest?.("[data-pet-drag]");
  if (dockFigure && (event.key === "Enter" || event.key === " ")) {
    event.preventDefault();
    dockInteract("pet").catch((err) => toast(err.message, "err"));
    return;
  }
  if (event.target.id === "chat-input" && event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    $("#chat-form")?.requestSubmit();
  }
  if (event.key === "Escape") {
    const stylePanel = $("#style-panel");
    if (stylePanel && !stylePanel.hidden) {
      toggleStylePanel(false);
      $("#style-toggle")?.focus({ preventScroll: true });
      return;
    }
    closeModal();
    if (state.dockMenu || state.dockBubble) {
      const hadMenu = state.dockMenu;
      state.dockMenu = false;
      state.dockBubble = null;
      renderPetDock();
      if (hadMenu) $("[data-action='pet-dock-menu']")?.focus({ preventScroll: true });
    }
  }
});

window.addEventListener("hashchange", () => {
  state.route = (location.hash.replace("#/", "") || "today").split("?")[0];
  if (!knownRoute(state.route)) state.route = "today";
  render();
  if (state.route === "chat") scrollChat();
});

/* ---------------------------------------------------------------- 启动 */
state.route = (location.hash.replace("#/", "") || "today").split("?")[0];
if (!knownRoute(state.route)) state.route = "today";
applyTheme();

(async function boot() {
  render();
  await refresh();
  if (state.route === "chat" && state.sessionId) {
    try {
      const res = await api(`/api/chat/history?session_id=${encodeURIComponent(state.sessionId)}`, { timeout: 15000 });
      const history = (res.messages || []).slice(-12)
        .filter((m) => m.role === "user" || m.role === "assistant")
        .map((m) => ({ role: m.role === "user" ? "user" : "agent", text: m.text }));
      if (history.length) state.chat = history;
      render();
    } catch { /* 历史读取失败不影响使用 */ }
  }
  setInterval(() => {
    if (state.route === "today" && !document.hidden) refresh();
  }, 45000);
})();
