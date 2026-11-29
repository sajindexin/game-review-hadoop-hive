export const esc = (s) =>
  String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));

export const fmtInt = (n) => (n == null ? "—" : Number(n).toLocaleString("zh-CN"));
export const fmtPct = (n, d = 2) => (n == null ? "—" : Number(n).toFixed(d) + "%");
export const fmtDelta = (n) => (n == null ? "—" : (n > 0 ? "+" : "") + Number(n).toFixed(2));

/* 把 yyyy-mm-dd 变成 2023.07.06 这种 Steam 常见写法 */
export const fmtDate = (s) => (s ? String(s).slice(0, 10).replace(/-/g, ".") : "—");
export const fmtTime = (s) => (s ? String(s).slice(0, 16).replace(/-/g, ".") : "—");

export const langName = (code) => {
  const map = {
    all: "全部语种", chinese: "简中 + 繁中", "zh-Hans": "简体中文", "zh-Hant": "繁体中文",
    en: "英语", ru: "俄语", "pt-BR": "葡萄牙语（巴西）", pt: "葡萄牙语", ja: "日语", ko: "韩语",
    de: "德语", es: "西班牙语", fr: "法语", it: "意大利语", pl: "波兰语", tr: "土耳其语",
    th: "泰语", vi: "越南语", uk: "乌克兰语", id: "印尼语", cs: "捷克语", sv: "瑞典语",
    nl: "荷兰语", hu: "匈牙利语", ro: "罗马尼亚语", da: "丹麦语", fi: "芬兰语", no: "挪威语",
    el: "希腊语", bg: "保加利亚语", ms: "马来语", "es-419": "拉美西班牙语",
  };
  return map[code] || code;
};

export const statusText = (delta) => {
  if (delta == null) return "数据不足";
  if (delta <= -5) return "口碑明显下滑";
  if (delta < -1) return "略有回落";
  if (delta <= 1) return "基本持平";
  return "口碑回升";
};

/* 真实 Steam 评测页永久链接：/profiles/<steamid>/recommended/<appid>/
   同一用户对同一游戏只有一条推荐，因此 appid 就能定位到这条评测。
   实测该路径返回 200 且标题为「… :: Review for <游戏名>」。 */
export const reviewUrl = (review, appid) => {
  if (!review || !review.steamid) return "";
  const target = appid || review.appid || review.review_id;
  if (!target) return "";
  return (
    "https://steamcommunity.com/profiles/" +
    encodeURIComponent(review.steamid) +
    "/recommended/" +
    encodeURIComponent(target) +
    "/"
  );
};

export const deltaClass = (delta) => delta == null ? "" : delta > 0 ? "pos" : delta < 0 ? "neg" : "";

