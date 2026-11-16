/**
 * LifeOS 程序化宠物外观
 *
 * 纯前端模块，无依赖、无构建：
 * - 轮廓：种子 → FNV-1a 哈希 → mulberry32 PRNG → 径向轮廓 → 中点二次贝塞尔闭合
 * - 预设：圆形 / 小石头 / 软方块 / 小星团（共享款，不承诺用户间唯一）
 * - 五官：表情只改眼、嘴、腮红，轮廓和颜色完全不受影响
 * - 校验：任何存储/接口数据都先 normalize，坏数据不会让面板白屏
 */

export const GENERATOR_VERSION = 1;
export const DEFAULT_COLOR = "#DDD5F5";
export const STORAGE_KEY = "lifeos.pet.appearance.v2";
const LEGACY_STORAGE_KEY = "lifeos.pet.appearance.v1";
const LOCAL_ID_KEY = "lifeos.pet.localId.v1";

const SEED_RE = /^[A-Za-z0-9_.:-]{1,96}$/;
const HEX_RE = /^#?([0-9a-fA-F]{6})$/;

export const SHAPES = [
  { key: "random", label: "初始轮廓", hint: "按种子生成的专属外形" },
  { key: "circle", label: "圆形", hint: "软软的圆" },
  { key: "pebble", label: "小石头", hint: "圆润不规则" },
  { key: "buddy", label: "软方块", hint: "有圆角的方块" },
  { key: "star", label: "小星团", hint: "点点凸起的星形" },
];

export const SHAPE_LABELS = Object.fromEntries(SHAPES.map((item) => [item.key, item.label]));
export const SHAPE_PRESETS = SHAPES.filter((item) => item.key !== "random");

export const EXPRESSIONS = [
  { key: "calm", label: "平静" },
  { key: "happy", label: "开心" },
  { key: "sleepy", label: "困困" },
  { key: "surprised", label: "惊讶" },
];

export const EXPRESSION_LABELS = Object.fromEntries(
  EXPRESSIONS.map((item) => [item.key, item.label]),
);

export const PRESET_PATHS = {
  circle: "M120 40 A80 80 0 1 1 119.99 40 Z",
  pebble:
    "M57 84 C58 65 80 59 91 48 C111 34 145 30 158 46 C176 68 175 92 185 121 C207 179 175 197 119 199 C75 203 47 198 49 173 C49 147 57 132 56 110 C55 99 56 90 57 84 Z",
  buddy:
    "M51 127 C56 109 50 77 65 61 C88 38 96 82 116 78 C136 75 158 53 171 64 C185 79 170 108 177 126 C185 142 196 156 192 181 C190 212 158 201 139 197 C118 191 94 211 71 205 C44 200 55 176 62 161 C42 170 43 144 51 127 Z",
  star:
    "M40 162 C29 129 42 96 67 86 C86 77 87 43 101 40 C115 37 110 62 132 57 C155 51 170 44 175 69 C177 88 201 78 207 91 C217 109 190 121 193 136 C194 149 213 168 198 184 C182 202 169 175 158 180 C146 186 149 210 126 213 C103 216 102 190 89 188 C70 185 49 201 40 183 C37 176 42 172 40 162 Z",
};

const PRESET_COLORS = {
  circle: "#F6D8D8",
  pebble: "#D5E9DB",
  buddy: "#F8E7BB",
  star: "#CFE5F1",
};

// 脸部锚点：现在给表情复用，之后加帽子/围巾/手持物时直接按这些坐标挂载。
export const FACE_ANCHORS = Object.freeze({
  center: { x: 120, y: 120 },
  eyeLeft: { x: 103, y: 114 },
  eyeRight: { x: 137, y: 114 },
  mouth: { x: 120, y: 136 },
  blushLeft: { x: 82, y: 138 },
  blushRight: { x: 158, y: 138 },
  top: { x: 120, y: 40 },
});

export const COLOR_SWATCHES = [
  { color: "#DDD5F5", label: "淡紫" },
  { color: "#D5E9DB", label: "薄荷" },
  { color: "#F8E7BB", label: "奶油" },
  { color: "#F6D8D8", label: "樱粉" },
  { color: "#CFE5F1", label: "晴蓝" },
  { color: "#E8D9C5", label: "亚麻" },
];

const INK = "#252328";
const INK_SOFT = "#3A3336";

// ---------------------------------------------------------------- 随机数

export function hashSeed(input) {
  const text = String(input ?? "");
  let hash = 2166136261;
  for (let i = 0; i < text.length; i += 1) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

export function mulberry32(seed) {
  let state = seed >>> 0;
  return function next() {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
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
    appearance_seed: `lifeos-pet-v1:local:${stableLocalId()}`,
    shape_type: "random",
    body_color: DEFAULT_COLOR,
    motion_enabled: true,
  };
}

// ---------------------------------------------------------------- 外观校验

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

export function normalizeAppearance(raw) {
  const base = defaultAppearance();
  if (!raw || typeof raw !== "object") return base;
  const seed = String(raw.appearance_seed ?? raw.seed ?? "").trim();
  if (SEED_RE.test(seed)) base.appearance_seed = seed;
  const color = toHex(raw.body_color ?? raw.color);
  if (color) base.body_color = color;
  const shape = String(raw.shape_type ?? raw.shape ?? "").trim().toLowerCase();
  if (SHAPES.some((item) => item.key === shape)) base.shape_type = shape;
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
    shape_type: app.shape_type,
    body_color: app.body_color,
    motion_enabled: app.motion_enabled,
  };
}

// ---------------------------------------------------------------- 本地存储

export function loadLocalAppearance() {
  let stored = null;
  try {
    stored = localStorage.getItem(STORAGE_KEY);
    if (!stored) stored = localStorage.getItem(LEGACY_STORAGE_KEY);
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

// ---------------------------------------------------------------- 轮廓

function fmt(value) {
  return Math.round(value * 10) / 10;
}

/**
 * 种子轮廓：极坐标点 → 排序（星形简单多边形）→ 半径轻微平滑 → 中点贝塞尔闭合。
 * 半径限制在 64–92，避免自交和超出 240×250 画布。
 */
export function contourPath(seed) {
  const rand = mulberry32(hashSeed(`${GENERATOR_VERSION}|${seed}`));
  const count = 8 + Math.floor(rand() * 4);
  const angles = [];
  for (let i = 0; i < count; i += 1) {
    const jitter = (rand() - 0.5) * 0.34;
    angles.push(((i + jitter) / count) * Math.PI * 2);
  }
  angles.sort((a, b) => a - b);
  const radii = angles.map(() => 64 + rand() * 28);
  for (let i = 0; i < count; i += 1) {
    const prev = radii[(i - 1 + count) % count];
    const next = radii[(i + 1) % count];
    radii[i] = Math.min(92, Math.max(64, radii[i] * 0.7 + (prev + next) * 0.15));
  }
  const cx = 120 + (rand() - 0.5) * 4;
  const cy = 120 + (rand() - 0.5) * 4;
  const points = angles.map((angle, index) => [
    cx + Math.cos(angle) * radii[index],
    cy + Math.sin(angle) * radii[index],
  ]);
  const mid = (a, b) => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
  const first = mid(points[count - 1], points[0]);
  const parts = [`M${fmt(first[0])} ${fmt(first[1])}`];
  for (let i = 0; i < count; i += 1) {
    const point = points[i];
    const nextMid = mid(points[i], points[(i + 1) % count]);
    parts.push(`Q${fmt(point[0])} ${fmt(point[1])} ${fmt(nextMid[0])} ${fmt(nextMid[1])}`);
  }
  parts.push("Z");
  return parts.join("");
}

export function outlineFor(appearance) {
  const app = normalizeAppearance(appearance);
  if (app.shape_type === "random") {
    const d = contourPath(app.appearance_seed);
    return { d, shape: "random", generated: true, preset: false };
  }
  const d = PRESET_PATHS[app.shape_type] || PRESET_PATHS.circle;
  return { d, shape: app.shape_type, generated: false, preset: true };
}

export function presetColor(shape) {
  return PRESET_COLORS[shape] || DEFAULT_COLOR;
}

// ---------------------------------------------------------------- 表情

export function expressionFromMood(mood, state = {}) {
  const fatigue = Number(state.fatigue ?? state.fatigue_score ?? 0);
  const energy = Number(state.energy ?? 100);
  if (fatigue >= 62 || energy <= 32) return "sleepy";
  if (mood === "happy" || mood === "proud") return "happy";
  if (mood === "sleepy") return "sleepy";
  return "calm";
}

function eyeDot(cx, cy, r = 5.1) {
  return `<circle cx="${cx}" cy="${cy}" r="${r}" fill="${INK}"/>
    <circle cx="${cx - 1.5}" cy="${cy - 1.7}" r="1.4" fill="#FFFFFF" opacity=".92"/>`;
}

function eyeArc(cx, cy, curve, close = false) {
  const d = `M${cx - 10} ${cy + 2} Q${cx} ${cy + 2 + curve} ${cx + 10} ${cy + 2}`;
  return `<path d="${d}" fill="none" stroke="${INK}" stroke-width="4.2" stroke-linecap="round"/>${close ? "" : ""}`;
}

function faceMarkup(expression) {
  const blush = `<g class="pet-blush" opacity=".55">
      <ellipse cx="82" cy="138" rx="8.5" ry="4.6" fill="#F0A9A9" transform="rotate(-8 82 138)"/>
      <ellipse cx="158" cy="138" rx="8.5" ry="4.6" fill="#F0A9A9" transform="rotate(8 158 138)"/>
    </g>`;
  if (expression === "happy") {
    return `${blush}
      <g class="pet-eye"><path d="M92 115 Q102 101 112 115" fill="none" stroke="${INK}" stroke-width="4.4" stroke-linecap="round"/></g>
      <g class="pet-eye"><path d="M128 115 Q138 101 148 115" fill="none" stroke="${INK}" stroke-width="4.4" stroke-linecap="round"/></g>
      <path d="M107 131 Q120 147 133 131" fill="none" stroke="${INK}" stroke-width="4" stroke-linecap="round"/>`;
  }
  if (expression === "sleepy") {
    return `${blush}
      <g class="pet-eye"><path d="M92 115 Q102 123 112 115" fill="none" stroke="${INK}" stroke-width="4.2" stroke-linecap="round"/></g>
      <g class="pet-eye"><path d="M128 115 Q138 123 148 115" fill="none" stroke="${INK}" stroke-width="4.2" stroke-linecap="round"/></g>
      <path d="M115 136 Q120 141 125 136" fill="none" stroke="${INK}" stroke-width="3.2" stroke-linecap="round"/>
      <g class="pet-zzz" fill="#7A8B98" font-family="ui-sans-serif, system-ui, sans-serif" font-weight="700">
        <text x="165" y="76" font-size="15">z</text>
        <text x="176" y="60" font-size="11">z</text>
      </g>`;
  }
  if (expression === "surprised") {
    return `<g class="pet-eye"><circle cx="103" cy="114" r="7.6" fill="#FFFFFF" stroke="${INK}" stroke-width="2.6"/><circle cx="103" cy="115" r="2.7" fill="${INK}"/></g>
      <g class="pet-eye"><circle cx="137" cy="114" r="7.6" fill="#FFFFFF" stroke="${INK}" stroke-width="2.6"/><circle cx="137" cy="115" r="2.7" fill="${INK}"/></g>
      <ellipse cx="120" cy="138" rx="4.3" ry="5.4" fill="${INK_SOFT}"/>`;
  }
  return `${blush}
    <g class="pet-eye">${eyeDot(103, 114)}</g>
    <g class="pet-eye">${eyeDot(137, 114)}</g>
    <path d="M112 134 Q120 140 128 134" fill="none" stroke="${INK}" stroke-width="3.2" stroke-linecap="round"/>`;
}

// ---------------------------------------------------------------- 渲染

function escapeAttr(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/**
 * 生成完整 SVG 字符串。所有页面（宠物页大图、dock、列表小图）共用，
 * 因此表情/颜色/动画在所有入口保持一致。
 */
export function petMarkup(appearance, options = {}) {
  const app = normalizeAppearance(appearance);
  const expression = EXPRESSIONS.some((item) => item.key === options.expression)
    ? options.expression
    : "calm";
  const outline = outlineFor(app);
  const label = options.label || "你的数字伙伴";
  const decorative = Boolean(options.decorative);
  const motionClass = app.motion_enabled ? "" : " pet-motion-off";
  const extraClass = options.className ? ` ${escapeAttr(options.className)}` : "";
  const a11y = decorative
    ? 'aria-hidden="true" focusable="false"'
    : `role="img" aria-label="${escapeAttr(label)}" focusable="false"`;
  return `<svg class="blob-pet${motionClass}${extraClass}" data-shape="${outline.shape}" viewBox="0 0 240 250" ${a11y} xmlns="http://www.w3.org/2000/svg">
  <path class="pet-shadow" d="${outline.d}" fill="rgba(37,35,40,.12)" transform="translate(0 8)"/>
  <g class="pet-float"><g class="pet-breathe"><g class="pet-sway">
    <path class="pet-body" d="${outline.d}" fill="${app.body_color}" stroke="${INK}" stroke-width="3.2" stroke-linejoin="round"/>
    <g class="pet-face" data-expression="${expression}">${faceMarkup(expression)}</g>
  </g></g></g>
</svg>`;
}

/** 形状选择卡里的缩略图：轮廓、颜色与主图同源，切形状时不会闪。 */
export function petThumbMarkup(appearance, options = {}) {
  const className = ["blob-pet-thumb", options.className].filter(Boolean).join(" ");
  return petMarkup(appearance, { ...options, className, decorative: true });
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

export function contrastInk(hex) {
  const { r, g, b } = hexToRgb(hex);
  const luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
  return luminance > 0.72 ? INK : "#FFFFFF";
}
