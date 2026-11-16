/**
 * LifeOS 猫咪宠物渲染模块。
 *
 * - 运行时资源：/static/assets/pets/<cat>/<action>.png + <action>-eye.png
 * - 精灵表：160×160/帧，横向排列，脚底基线 146
 * - 眼睛：只把遮罩区域按用户颜色重新着色，保留瞳孔和高光
 * - 动画：canvas 序列帧；walk/run 会记录朝向，拖拽时由 app 切换
 */

export const GENERATOR_VERSION = 2;
export const DEFAULT_COLOR = "#DDD5F5";
export const STORAGE_KEY = "lifeos.pet.appearance.v3";
const LEGACY_STORAGE_KEYS = ["lifeos.pet.appearance.v2", "lifeos.pet.appearance.v1"];
const LOCAL_ID_KEY = "lifeos.pet.localId.v1";
const ASSET_BASE = "/static/assets/pets";
const FRAME_SIZE = 160;

const SEED_RE = /^[A-Za-z0-9_.:-]{1,96}$/;
const HEX_RE = /^#?([0-9a-fA-F]{6})$/;

export const CATS = [
  { key: "black", label: "黑猫", hint: "墨黑短毛，金色眼睛" },
  { key: "white", label: "白猫", hint: "雪白长毛，蓝眼睛" },
  { key: "orange", label: "橘猫", hint: "橘色虎斑，圆脸" },
  { key: "calico", label: "三花", hint: "黑、橘、白三色" },
  { key: "cow", label: "奶牛", hint: "黑白花色" },
  { key: "tortoiseshell", label: "玳瑁", hint: "黑棕混色，温柔" },
  { key: "tabby", label: "狸花", hint: "棕色虎斑，机灵" },
  { key: "blue", label: "蓝猫", hint: "灰蓝色短毛" },
  { key: "ragdoll", label: "布偶", hint: "奶油重点色，蓝眼睛" },
  { key: "siamese", label: "暹罗", hint: "浅色身体，深色重点" },
];

export const SHAPES = CATS;
export const SHAPE_LABELS = Object.fromEntries(CATS.map((item) => [item.key, item.label]));

export const ACTIONS = [
  { key: "idle", label: "待机", hint: "轻轻呼吸，偶尔眨眼" },
  { key: "blink", label: "眨眼", hint: "慢慢眨一下眼" },
  { key: "walk", label: "走动", hint: "迈着小步子" },
  { key: "run", label: "奔跑", hint: "快速跑动" },
  { key: "sleep", label: "睡觉", hint: "蜷起来休息" },
  { key: "happy", label: "开心", hint: "开心地蹦一下" },
  { key: "think", label: "思考", hint: "歪着头想事情" },
];

export const EXPRESSIONS = ACTIONS;
export const EXPRESSION_LABELS = Object.fromEntries(ACTIONS.map((item) => [item.key, item.label]));

export const ANIMATIONS = {
  idle: { frames: 4, durations: [750, 550, 750, 550], loop: true },
  blink: { frames: 2, durations: [1500, 500], loop: false },
  walk: { frames: 6, durations: [190, 190, 190, 190, 190, 190], loop: true },
  run: { frames: 6, durations: [120, 120, 120, 120, 120, 120], loop: true },
  sleep: { frames: 4, durations: [1000, 1000, 1000, 1000], loop: true },
  happy: { frames: 4, durations: [240, 240, 240, 240], loop: false },
  think: { frames: 4, durations: [650, 650, 650, 650], loop: true },
};

export const COLOR_SWATCHES = [
  { color: "#DDD5F5", label: "淡紫" },
  { color: "#D5E9DB", label: "薄荷" },
  { color: "#F8E7BB", label: "奶油" },
  { color: "#F6D8D8", label: "樱粉" },
  { color: "#CFE5F1", label: "晴蓝" },
  { color: "#E8D9C5", label: "亚麻" },
];

const EXPRESSION_MAP = {
  auto: "idle",
  calm: "idle",
  idle: "idle",
  blink: "blink",
  walk: "walk",
  run: "run",
  sleepy: "sleep",
  sleep: "sleep",
  tired: "sleep",
  happy: "happy",
  proud: "happy",
  think: "think",
  thoughtful: "think",
  surprised: "think",
};

export function actionFor(expression) {
  return EXPRESSION_MAP[String(expression || "").toLowerCase()] || "idle";
}

// ---------------------------------------------------------------- 外观数据

export function hashSeed(input) {
  const text = String(input ?? "");
  let hash = 2166136261;
  for (let i = 0; i < text.length; i += 1) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

export function randomSeed() {
  try {
    if (globalThis.crypto?.randomUUID) {
      return `s-${globalThis.crypto.randomUUID().replace(/-/g, "").slice(0, 18)}`;
    }
  } catch {
    /* 回退到时间戳种子 */
  }
  return `s-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
}

function stableLocalId() {
  try {
    let id = localStorage.getItem(LOCAL_ID_KEY);
    if (!id) {
      id = `local-${randomSeed()}`;
      localStorage.setItem(LOCAL_ID_KEY, id);
    }
    return id;
  } catch {
    return "local-guest";
  }
}

export function defaultAppearance() {
  return {
    generator_version: GENERATOR_VERSION,
    appearance_seed: `lifeos-pet-v2:local:${stableLocalId()}`,
    cat_type: "black",
    shape_type: "random",
    body_color: DEFAULT_COLOR,
    motion_enabled: true,
  };
}

function toHex(value) {
  const match = HEX_RE.exec(String(value ?? "").trim());
  return match ? `#${match[1].toUpperCase()}` : null;
}

function toMotion(value, fallback = true) {
  if (value === undefined || value === null) return fallback;
  if (typeof value === "boolean") return value;
  if (typeof value === "number") return value !== 0;
  if (typeof value === "string") {
    const text = value.trim().toLowerCase();
    if (["false", "0", "off", "no"].includes(text)) return false;
    if (["true", "1", "on", "yes"].includes(text)) return true;
  }
  return fallback;
}

function toCat(value) {
  const key = String(value ?? "").trim().toLowerCase();
  return CATS.some((item) => item.key === key) ? key : null;
}

export function normalizeAppearance(raw) {
  const base = defaultAppearance();
  if (!raw || typeof raw !== "object") return base;
  const seed = String(raw.appearance_seed ?? raw.seed ?? "").trim();
  if (SEED_RE.test(seed)) base.appearance_seed = seed;
  const color = toHex(raw.body_color ?? raw.color);
  if (color) base.body_color = color;
  const cat = toCat(raw.cat_type ?? raw.cat ?? raw.shape_type ?? raw.shape);
  if (cat) base.cat_type = cat;
  const version = Number(raw.generator_version ?? raw.version);
  if (Number.isFinite(version) && version >= 1) {
    base.generator_version = Math.min(999, Math.round(version));
  }
  base.motion_enabled = toMotion(raw.motion_enabled ?? raw.motion, true);
  return base;
}

export function toPayload(appearance) {
  const app = normalizeAppearance(appearance);
  return {
    generator_version: app.generator_version,
    appearance_seed: app.appearance_seed,
    shape_type: "random",
    cat_type: app.cat_type,
    body_color: app.body_color,
    motion_enabled: app.motion_enabled,
  };
}

export function loadLocalAppearance() {
  let stored = null;
  try {
    stored = localStorage.getItem(STORAGE_KEY);
    for (const key of LEGACY_STORAGE_KEYS) {
      if (stored) break;
      stored = localStorage.getItem(key);
    }
  } catch {
    return defaultAppearance();
  }
  if (!stored) return defaultAppearance();
  try {
    return normalizeAppearance(JSON.parse(stored));
  } catch {
    return defaultAppearance();
  }
}

export function saveLocalAppearance(appearance) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(toPayload(appearance)));
    return true;
  } catch {
    return false;
  }
}

// ---------------------------------------------------------------- 表情

export function expressionFromMood(mood, state = {}) {
  const fatigue = Number(state.fatigue ?? state.fatigue_score ?? 0);
  const energy = Number(state.energy ?? 100);
  if (fatigue >= 62 || energy <= 32) return "sleep";
  if (mood === "happy" || mood === "proud") return "happy";
  if (mood === "sleepy" || mood === "tired") return "sleep";
  if (mood === "think" || mood === "thoughtful" || mood === "curious") return "think";
  return "idle";
}

// ---------------------------------------------------------------- 图片与着色

const imageCache = new Map();
const sheetCache = new Map();
const views = new WeakMap();
let observer = null;

function loadImage(url) {
  if (imageCache.has(url)) return imageCache.get(url);
  const promise = new Promise((resolve) => {
    const img = new Image();
    img.decoding = "async";
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = url;
  });
  imageCache.set(url, promise);
  return promise;
}

function tintedSheet(cat, action, color) {
  const key = `${cat}|${action}|${color}`;
  if (sheetCache.has(key)) {
    const hit = sheetCache.get(key);
    sheetCache.delete(key);
    sheetCache.set(key, hit);
    return hit;
  }
  const promise = (async () => {
    const [sprite, mask] = await Promise.all([
      loadImage(`${ASSET_BASE}/${cat}/${action}.png`),
      loadImage(`${ASSET_BASE}/${cat}/${action}-eye.png`),
    ]);
    if (!sprite) return null;

    const canvas = document.createElement("canvas");
    canvas.width = sprite.naturalWidth;
    canvas.height = sprite.naturalHeight;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(sprite, 0, 0);

    if (mask?.naturalWidth === canvas.width) {
      const maskCanvas = document.createElement("canvas");
      maskCanvas.width = canvas.width;
      maskCanvas.height = canvas.height;
      const mctx = maskCanvas.getContext("2d", { willReadFrequently: true });
      mctx.imageSmoothingEnabled = false;
      mctx.drawImage(mask, 0, 0);
      const data = mctx.getImageData(0, 0, maskCanvas.width, maskCanvas.height);
      for (let i = 0; i < data.data.length; i += 4) {
        const luma = data.data[i];
        data.data[i] = 255;
        data.data[i + 1] = 255;
        data.data[i + 2] = 255;
        data.data[i + 3] = luma;
      }
      mctx.putImageData(data, 0, 0);

      const overlay = document.createElement("canvas");
      overlay.width = canvas.width;
      overlay.height = canvas.height;
      const octx = overlay.getContext("2d");
      octx.fillStyle = color;
      octx.fillRect(0, 0, overlay.width, overlay.height);
      octx.globalCompositeOperation = "destination-in";
      octx.drawImage(maskCanvas, 0, 0);

      ctx.globalCompositeOperation = "color";
      ctx.drawImage(overlay, 0, 0);
      ctx.globalCompositeOperation = "source-over";
    }

    return canvas;
  })();
  sheetCache.set(key, promise);
  if (sheetCache.size > 48) {
    const oldest = sheetCache.keys().next().value;
    if (oldest && oldest !== key) sheetCache.delete(oldest);
  }
  return promise;
}

// ---------------------------------------------------------------- 渲染实例

class PetCanvas {
  constructor(root) {
    this.root = root;
    this.canvas = root.querySelector("canvas") || document.createElement("canvas");
    if (!this.canvas.parentNode) root.appendChild(this.canvas);
    this.canvas.width = FRAME_SIZE;
    this.canvas.height = FRAME_SIZE;
    this.ctx = this.canvas.getContext("2d");
    this.ctx.imageSmoothingEnabled = false;
    this.cat = "black";
    this.color = DEFAULT_COLOR;
    this.action = "idle";
    this.motion = true;
    this.static = false;
    this.facing = "right";
    this.start = 0;
    this.frame = 0;
    this.sheet = null;
    this.loadToken = 0;
    this.raf = 0;
    this.reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches || false;
    this.lastNow = 0;
    this.holdUntil = 0;
    this.blinkAt = performance.now() + 4200 + Math.random() * 3600;
    this.autoBlink = false;
    this.schedule();
  }

  update({ cat, color, action, motion, static: isStatic, facing }) {
    const changed = cat !== this.cat || action !== this.action;
    this.cat = cat;
    this.color = color;
    this.action = action;
    this.motion = motion;
    this.static = Boolean(isStatic);
    this.facing = facing === "left" ? "left" : "right";
    this.root.dataset.cat = cat;
    this.root.dataset.action = action;
    this.root.dataset.motion = motion ? "1" : "0";
    this.root.dataset.static = this.static ? "1" : "0";
    this.root.dataset.facing = this.facing;
    if (changed) {
      this.frame = 0;
      this.start = performance.now();
      this.lastNow = this.start;
    }
    this.load();
    if (this.static || !motion || this.reduced) this.draw(0);
    this.schedule();
  }

  load() {
    const token = ++this.loadToken;
    const cat = this.cat;
    const action = this.action;
    const color = this.color;
    tintedSheet(cat, action, color).then((sheet) => {
      if (token !== this.loadToken) return;
      this.sheet = sheet;
      if (!sheet) return;
      this.frame = Math.min(this.frame, Math.max(0, Math.floor(sheet.width / FRAME_SIZE) - 1));
      this.draw(this.frame);
    });
  }

  draw(frame) {
    if (!this.sheet) return;
    const total = Math.max(1, Math.floor(this.sheet.width / FRAME_SIZE));
    const index = Math.max(0, Math.min(total - 1, frame));
    this.ctx.clearRect(0, 0, FRAME_SIZE, FRAME_SIZE);
    this.ctx.save();
    if (this.facing === "left") {
      this.ctx.translate(FRAME_SIZE, 0);
      this.ctx.scale(-1, 1);
    }
    this.ctx.drawImage(
      this.sheet,
      index * FRAME_SIZE, 0, FRAME_SIZE, FRAME_SIZE,
      0, 0, FRAME_SIZE, FRAME_SIZE,
    );
    this.ctx.restore();
  }

  schedule() {
    cancelAnimationFrame(this.raf);
    if (this.static || !this.motion || this.reduced) return;
    const tick = (now) => {
      if (this.static || !this.motion || this.reduced) return;
      this.tick(now);
      this.raf = requestAnimationFrame(tick);
    };
    this.raf = requestAnimationFrame(tick);
  }

  tick(now) {
    if (!this.sheet) return;
    const config = ANIMATIONS[this.action] || ANIMATIONS.idle;
    if (this.holdUntil) {
      if (now < this.holdUntil) return;
      this.holdUntil = 0;
      this.frame = 0;
      this.start = now;
    }
    if (this.action === "idle" && !this.autoBlink && now >= this.blinkAt) {
      this.autoBlink = true;
      this.draw(1);
      this.holdUntil = now + 170;
      this.blinkAt = now + 5200 + Math.random() * 4200;
      return;
    }
    if (this.autoBlink) {
      this.autoBlink = false;
      this.draw(0);
    }
    const elapsed = Math.max(0, now - this.start);
    let cursor = 0;
    let frame = 0;
    for (let i = 0; i < config.frames; i += 1) {
      cursor += config.durations[i] || 200;
      if (elapsed < cursor) {
        frame = i;
        break;
      }
      frame = i;
    }
    if (elapsed >= config.durations.reduce((a, b) => a + b, 0)) {
      if (config.loop) {
        this.start = now;
        frame = 0;
      } else {
        frame = config.frames - 1;
      }
    }
    if (frame !== this.frame) {
      this.frame = frame;
      this.draw(frame);
    }
  }
}

function optionsFromRoot(root) {
  return {
    cat: root.dataset.cat || "black",
    color: root.dataset.color || DEFAULT_COLOR,
    action: root.dataset.action || "idle",
    motion: root.dataset.motion !== "0",
    static: root.dataset.static === "1",
    facing: root.dataset.facing === "left" ? "left" : "right",
  };
}

export function updatePetMarkup(root, appearance, options = {}) {
  if (!root) return null;
  const app = normalizeAppearance(appearance);
  const el = root.matches?.("[data-pet-cat]") ? root : root.querySelector("[data-pet-cat]");
  if (!el) return null;
  const action = actionFor(options.expression ?? options.action ?? "idle");
  const facing = options.facing === "left" ? "left" : "right";
  el.dataset.color = app.body_color;
  el.dataset.animation = action;
  if (options.label) el.setAttribute("aria-label", options.label);
  const canvas = el.querySelector("canvas");
  const view = (canvas && views.get(canvas)) || mountOne(el);
  view?.update({
    cat: app.cat_type,
    color: app.body_color,
    action,
    motion: app.motion_enabled,
    static: Boolean(options.static),
    facing,
  });
  return view;
}

function mountOne(el) {
  if (!el) return null;
  const canvas = el.querySelector("canvas");
  if (canvas && views.has(canvas)) return views.get(canvas);
  const view = new PetCanvas(el);
  views.set(view.canvas, view);
  view.update(optionsFromRoot(el));
  return view;
}

export function mountPetCanvases(root = document) {
  if (root?.matches?.("[data-pet-cat]")) mountOne(root);
  root?.querySelectorAll?.("[data-pet-cat]").forEach(mountOne);
}

function startObserver() {
  if (observer || !document.body) return;
  observer = new MutationObserver((mutations) => {
    for (const mutation of mutations) {
      for (const node of mutation.addedNodes) {
        if (node.nodeType !== 1) continue;
        mountPetCanvases(node);
      }
    }
  });
  observer.observe(document.body, { childList: true, subtree: true });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => {
    mountPetCanvases();
    startObserver();
  }, { once: true });
} else {
  queueMicrotask(() => {
    mountPetCanvases();
    startObserver();
  });
}

export function setPetAction(root, action, { facing } = {}) {
  const host = root?.matches?.("[data-pet-cat]") ? root : root?.querySelector?.("[data-pet-cat]");
  if (!host) return;
  const canvas = host.querySelector("canvas");
  const view = canvas ? views.get(canvas) : null;
  if (!view) return;
  view.facing = facing === "left" ? "left" : (facing === "right" ? "right" : view.facing);
  host.dataset.facing = view.facing;
  view.update({
    cat: view.cat,
    color: view.color,
    action: actionFor(action),
    motion: view.motion,
    static: view.static,
    facing: view.facing,
  });
  if (actionFor(action) === "idle") view.blinkAt = performance.now() + 4200 + Math.random() * 3600;
}

// ---------------------------------------------------------------- 标记

function escapeAttr(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

export function petMarkup(appearance, options = {}) {
  const app = normalizeAppearance(appearance);
  const action = actionFor(options.expression ?? options.action ?? "idle");
  const label = options.label || "你的数字伙伴";
  const decorative = Boolean(options.decorative);
  const staticFrame = Boolean(options.static);
  const facing = options.facing === "left" ? "left" : "right";
  const extraClass = options.className ? ` ${escapeAttr(options.className)}` : "";
  const a11y = decorative
    ? 'aria-hidden="true" focusable="false"'
    : `role="img" aria-label="${escapeAttr(label)}" focusable="false"`;
  return `<span class="pet-cat${extraClass}" data-pet-cat data-cat="${app.cat_type}"
    data-color="${app.body_color}" data-action="${action}" data-animation="${action}"
    data-motion="${app.motion_enabled ? "1" : "0"}" data-static="${staticFrame ? "1" : "0"}"
    data-facing="${facing}" ${a11y}><canvas width="160" height="160"></canvas></span>`;
}

export function petThumbMarkup(appearance, options = {}) {
  const className = ["pet-cat-thumb", options.className].filter(Boolean).join(" ");
  return petMarkup(appearance, { ...options, className, static: true, decorative: true });
}

// ---------------------------------------------------------------- 颜色

export function normalizeHex(value) {
  return toHex(value);
}

export function hexToRgb(hex) {
  const safe = toHex(hex) || DEFAULT_COLOR;
  return {
    r: parseInt(safe.slice(1, 3), 16),
    g: parseInt(safe.slice(3, 5), 16),
    b: parseInt(safe.slice(5, 7), 16),
  };
}

export function rgbToHex({ r, g, b }) {
  const clamp = (value) => Math.max(0, Math.min(255, Math.round(Number(value) || 0)));
  return `#${[r, g, b].map((value) => clamp(value).toString(16).padStart(2, "0")).join("").toUpperCase()}`;
}

export function rgbToHsv({ r, g, b }) {
  const rn = r / 255;
  const gn = g / 255;
  const bn = b / 255;
  const max = Math.max(rn, gn, bn);
  const min = Math.min(rn, gn, bn);
  const delta = max - min;
  let h = 0;
  if (delta !== 0) {
    if (max === rn) h = ((gn - bn) / delta) % 6;
    else if (max === gn) h = (bn - rn) / delta + 2;
    else h = (rn - gn) / delta + 4;
    h *= 60;
    if (h < 0) h += 360;
  }
  return { h, s: max === 0 ? 0 : delta / max, v: max };
}

export function hsvToRgb(h, s, v) {
  const hue = ((Number(h) % 360) + 360) % 360;
  const sat = Math.max(0, Math.min(1, Number(s) || 0));
  const val = Math.max(0, Math.min(1, Number(v) || 0));
  const c = val * sat;
  const x = c * (1 - Math.abs(((hue / 60) % 2) - 1));
  const m = val - c;
  let rgb = [0, 0, 0];
  if (hue < 60) rgb = [c, x, 0];
  else if (hue < 120) rgb = [x, c, 0];
  else if (hue < 180) rgb = [0, c, x];
  else if (hue < 240) rgb = [0, x, c];
  else if (hue < 300) rgb = [x, 0, c];
  else rgb = [c, 0, x];
  return {
    r: Math.round((rgb[0] + m) * 255),
    g: Math.round((rgb[1] + m) * 255),
    b: Math.round((rgb[2] + m) * 255),
  };
}
