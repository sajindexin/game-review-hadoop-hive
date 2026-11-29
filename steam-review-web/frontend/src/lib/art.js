const PALETTES = [
  ["#2d5f7c", "#16394f", "#66c0f4"], // 海蓝（Rust 深潜）
  ["#6b4a2a", "#2f2114", "#d8a15a"], // 锈色
  ["#3d5c34", "#1c2f18", "#a4d007"], // 星露谷绿
  ["#4a3f66", "#241d33", "#9d8bd6"], // 紫罗兰（艾尔登法环）
  ["#7a3b2e", "#33170f", "#e0a05a"], // 赤金（黑神话）
  ["#33465c", "#171f28", "#7fb2e0"], // 冷灰蓝
  ["#5c4a1f", "#2a2110", "#e6c15a"], // 沙漠
  ["#2f4f4f", "#152525", "#63c7c7"], // 暗青
  ["#5a3247", "#24121c", "#e07fa6"], // 洋红
  ["#3b3b52", "#191922", "#8f8fd0"], // 钢蓝
  ["#274b52", "#10201f", "#5fd0c0"], // 翡翠
  ["#4f3a2f", "#1f1512", "#c99b6c"], // 棕土
];

const palette = (seed) => {
  const s = String(seed || "");
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
  return PALETTES[h % PALETTES.length];
};

/* 程序化「封面」：无外链图片，纯 CSS 渐变 + 纹理，保证离线好看 */
export const artStyle = (seed, angle) => {
  const [a, b, c] = palette(seed);
  const deg = angle || 135;
  return [
    `radial-gradient(120% 90% at 78% 12%, ${c}55 0%, transparent 58%)`,
    `radial-gradient(90% 80% at 12% 92%, ${a}cc 0%, transparent 62%)`,
    `linear-gradient(${deg}deg, ${a} 0%, ${b} 78%, #0d1319 100%)`,
  ].join(",");
};

export const initialOf = (name) => {
  const s = String(name || "?").trim();
  if (/^[\x00-\x7F]+$/.test(s)) return s.slice(0, 1).toUpperCase();
  return s.slice(0, 1);
};

export function avatarStyle(seed) {
  const [a, b] = palette(seed);
  return `background:linear-gradient(135deg,${a},${b})`;
}

/* 用评测 ID 末两位做头像文字，比首字母在数字 ID 上更有辨识度 */
export function avatarText(id) {
  const digits = String(id).replace(/\D/g, "");
  return digits ? digits.slice(-2) : "·";
}
