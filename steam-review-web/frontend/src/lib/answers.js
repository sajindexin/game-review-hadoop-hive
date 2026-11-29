import * as S from "./format";

const INTENT_LABEL = {
  overall: "综合口碑",
  language: "语种差异",
  items: "改动条目",
  trend: "趋势峰值",
  negative: "负面引文",
  evidence: "玩家原话",
  topic: "讨论主题",
  topic_change: "负面反馈变化",
};

const EVIDENCE_LABEL = {
  verified_quotes: "引文已逐条复核",
  mixed_evidence: "已复核 + 数据集原文",
  dataset_quotes: "数据集窗口样本（未复核）",
  none: "本次无引文",
};

export const pct = (v) => (v == null ? "—" : v.toFixed(1) + "%");
export const pp = (v) => (v == null ? "—" : (v > 0 ? "+" : "") + v.toFixed(2) + " pp");

function quote(c, appid) {
  const text = !c.verified && c.text.length > 240 ? c.text.slice(0, 240) + "…" : c.text;

  // detail 包含证据级别和阶段，点赞数仍以结构化字段为准。
  const src = (c.detail
    ? `评测者 #${String(c.review_id).slice(-4)} · ${c.detail}`
    : `评测者 #${String(c.review_id).slice(-4)} · ${S.langName(c.language)} · ${
        c.voted_up ? "推荐" : "不推荐"
      } · ${S.fmtTime(c.created_at)}`)
    + (c.votes_up == null ? "" : ` · ${S.fmtInt(c.votes_up)} 人觉得有用`);

  const badge = c.verified
    ? `<span class="verified-badge" title="${S.esc(c.verification || "已复核")}">已复核</span>`
    : `<span class="unverified-badge">未复核</span>`;

  const url = c.url || S.reviewUrl(c, appid || "");
  const link = url
    ? `<a class="src-link" href="${S.esc(url)}" target="_blank" rel="noopener">在 Steam 打开原文 →</a>`
    : "";

  const detail = c.verified && c.patch_id && c.item_id
    ? `<a class="src-link" href="/patch/${encodeURIComponent(c.patch_id)}?item=${encodeURIComponent(c.item_id)}&review=${encodeURIComponent(c.review_id)}&tab=items#items">查看版本复核引文 →</a>`
    : "";
  return `<div class="quote">${badge}${S.esc(text)}<span class="src">${S.esc(src)}　${link}${detail ? "　" + detail : ""}</span></div>`;
}

function kv(pairs) {
  return `<div class="kv">${pairs.map(([k, v]) => `<span>${k} <b>${v}</b></span>`).join("")}</div>`;
}

function announcementReferences(citations) {
  if (!citations || !citations.length) return "";
  const rows = citations.map((c) => {
    const title = `${c.id == null ? "" : `[${c.id}] `}${c.title || "官方公告"}`;
    const link = /^https?:\/\//i.test(c.url || "")
      ? `<a class="src-link" href="${S.esc(c.url)}" target="_blank" rel="noopener">${S.esc(title)}</a>`
      : `${S.esc(title)}（暂无来源链接）`;
    return `<div class="src">${link}</div>`;
  }).join("");
  return `<div class="quote"><b>官方公告来源</b>${rows}</div>`;
}

/* ---------------------------------------------------------- 本地应答器 */

function isTopicQuestion(q) {
  if (/改动|条目/.test(q) && /提及|提到|讨论/.test(q) && !/主题|话题|负面|负向/.test(q)) return false;
  return /主题|话题|主要.{0,8}(讨论|聊|关注)|讨论.{0,5}(什么|哪些|最多)|哪些方面.{0,8}(反馈|评价|吐槽)/.test(q)
    || (/方面/.test(q) && /负面|负向|差评|抱怨|吐槽/.test(q));
}

export function localAnswer(q, data) {
  if (!data) return "<p>数据未载入。</p>";
  if (isTopicQuestion(q)) return "<p>主题情感分析需要连接并构建好 NLP 知识库的检索 Agent。</p>";
  const p = data.patch;
  const all = data.stats?.all || {};
  const b = all.before || {}, r = all.release || {}, a = all.after || {};
  const delta = data.delta_pp;
  const lower = q.toLowerCase();
  const has = (...ws) => ws.some((w) => lower.includes(w));

  const head = `<p><b>${S.esc(p.game)} · ${S.esc(p.title_zh || p.patch_name)}</b>（${S.fmtDate(
    p.release_date
  )} 上线）</p>`;

  // 1) 不推荐 / 差评 / 问题
  if (has("不推荐", "差评", "负面", "问题", "抱怨", "吐槽", "喷")) {
    const downs = (data.comments || []).filter((c) => !c.voted_up);
    if (!downs.length) return head + `<p>这个版本的抽样里没有抓到不推荐的评测，可能是样本都偏正面。</p>`;
    const pick = downs.slice().sort((x, y) => y.votes_up - x.votes_up).slice(0, 3);
    const themes = {};
    pick.forEach((c) => (c.items || []).forEach((id) => (themes[id] = (themes[id] || 0) + 1)));
    const themeTxt = Object.keys(themes).length
      ? `<p>这些负面评测里被点到的改动条目：${Object.keys(themes)
          .map((id) => S.esc((p.items.find((i) => i.item_id === id) || {}).title || id))
          .join("、")}。</p>`
      : `<p>负评基本是整体体验评价，没有集中指向某一项改动。</p>`;
    return `${head}
      <p>窗口内推荐率从前 14 天的 <b>${pct(b.rate)}</b> 到后 14 天的 <b>${pct(a.rate)}</b>（${pp(delta)}），
      下面是抽样中赞数较高的不推荐评测：</p>${themeTxt}
      ${pick.map((c) => quote(c, p.appid)).join("")}
      <p class="muted small">口径：窗口内 ${S.fmtInt((b.reviews || 0) + (r.reviews || 0) + (a.reviews || 0))} 条有效评测抽样，
      未做情感模型推断，仅按 voted_up 区分。</p>`;
  }

  // 2) 语种对比
  if (has("语种", "中文", "英文", "语言", "地区", "简中", "繁中")) {
    const rows = (data.language_compare || []).filter((x) => x.lang !== "all");
    if (!rows.length) return head + "<p>这个版本缺少分语种统计。</p>";
    const worst = rows.slice().sort((x, y) => x.delta - y.delta)[0];
    const best = rows.slice().sort((x, y) => y.delta - x.delta)[0];
    const cn = rows.find((x) => x.lang === "chinese");
    return `${head}
      <p>分语种看，变化最大的是 <b>${S.langName(worst.lang)}</b>（${pp(worst.delta)}），
      相对最好的是 <b>${S.langName(best.lang)}</b>（${pp(best.delta)}）。</p>
      ${kv([
        ["简中 + 繁中", cn ? `${pct(cn.before_rate)} → ${pct(cn.after_rate)}（${pp(cn.delta)}）` : "样本不足"],
        ["英语", (() => { const e = rows.find((x) => x.lang === "en"); return e ? `${pct(e.before_rate)} → ${pct(e.after_rate)}（${pp(e.delta)}）` : "样本不足"; })()],
        ["窗口评论", S.fmtInt((b.reviews || 0) + (r.reviews || 0) + (a.reviews || 0))],
      ])}
      <p class="muted small">注意：小语种窗口样本可能只有几十条，波动大，不宜直接下结论。</p>`;
  }

  // 3) 改动条目
  if (has("改动", "条目", "更新内容", "哪一项", "改了什么", "内容", "提及")) {
    const items = (p.items || []).slice().sort((x, y) => y.mentions - x.mentions);
    if (!items.length) return head + "<p>这个版本没有登记改动条目。</p>";
    const top = items.slice(0, 4);
    return `${head}
      <p>这个版本登记了 <b>${items.length}</b> 项改动，按窗口内评测正文的提及次数排序：</p>
      <ul>${top
        .map(
          (i) =>
            `<li>${S.esc(i.title)}（${S.esc(i.section || "—")}）· 提及 ${S.fmtInt(i.mentions)} 次${
              i.description ? ` — ${S.esc(i.description)}` : ""
            }</li>`
        )
        .join("")}</ul>
      <p class="muted small">提及数是关键词近似匹配（官方条目 + 别名表），只能说明「有没有被说」，不代表「说好还是说坏」。</p>`;
  }

  // 4) 趋势 / 时机
  if (has("趋势", "峰值", "什么时候", "时间", "哪一天", "评论量", "波动")) {
    const trend = (data.trend || []).filter((x) => x.rate != null);
    if (!trend.length) return head + "<p>窗口内没有可用趋势数据。</p>";
    const peak = trend.reduce((m, x) => (x.reviews > m.reviews ? x : m), trend[0]);
    const low = trend.reduce((m, x) => (x.rate < m.rate ? x : m), trend[0]);
    return `${head}
      <p>评论量峰值出现在 <b>${peak.date}</b>（${S.fmtInt(peak.reviews)} 条，推荐率 ${pct(peak.rate)}），
      推荐率低点出现在 <b>${low.date}</b>（${pct(low.rate)}）。</p>
      ${kv([
        ["更新前均值", pct(b.rate)],
        ["更新当日", pct(r.rate)],
        ["更新后均值", pct(a.rate)],
      ])}
      <p class="muted small">窗口为 −14 ～ +14 天（UTC），更新当天单独成段，避免发布日峰值稀释前后对比。</p>`;
  }

  // 5) 默认：整体口碑
  const status = S.statusText(delta);
  const sample = (data.comments || []).filter((c) => (c.items || []).length).slice(0, 2);
  const fallback = sample.length ? sample : (data.comments || []).slice(0, 2);
  return `${head}
    <p>结论：<b>${status}</b>。更新前 14 天推荐率 ${pct(b.rate)}（${S.fmtInt(b.reviews)} 条），
    更新当日 ${pct(r.rate)}（${S.fmtInt(r.reviews)} 条），更新后 14 天 ${pct(a.rate)}（${S.fmtInt(
    a.reviews
  )} 条），净变化 <b>${pp(delta)}</b>。</p>
    ${kv([
      ["窗口评论", S.fmtInt((b.reviews || 0) + (r.reviews || 0) + (a.reviews || 0))],
      ["改动条目", (p.items || []).length + " 项"],
      ["样本量", (data.comments || []).length + " 条"],
    ])}
    ${fallback.map((c) => quote(c, p.appid)).join("")}
    <p class="muted small">可以继续问：中文玩家怎么看、这次改了哪些内容、哪条改动被讨论最多。</p>`;
}

export function renderBackendAnswer(json, data) {
const cites = (json.citations || []).map((c) => quote(c, data?.patch?.appid)).join("");
  const announcements = announcementReferences(json.announcement_citations || []);
  const st = json.stats || {};
  const languageGroup = {
    all: "全部语言",
    chinese: "简中 + 繁中",
    en: "英语",
  }[st.language_group] || "语种未注明";
  const isTopic = ["topic", "topic_change"].includes(json.intent);
  const topicSources = (json.topic_citations || []).map((c) =>
    `<div class="quote"><b>[${S.esc(c.id)}] ${S.esc(c.title)}</b><div class="src">${S.esc(c.detail)}<br>${S.esc(c.source)}</div></div>`
  ).join("");
  const chips = (isTopic ? [["识别意图", INTENT_LABEL[json.intent]]] : [
    ["统计口径", languageGroup],
    ["更新前", pct(st.before_rate)],
    ["更新当日", pct(st.release_rate)],
    ["更新后", pct(st.after_rate)],
    ["净变化", pp(st.delta_pp)],
    ["识别意图", INTENT_LABEL[json.intent] || "综合口碑"],
  ])
    .map(([k, v]) => `<span>${k} <b>${v}</b></span>`)
    .join("");
  const evLabel = json.evidence_status && json.evidence_status !== "none"
    ? EVIDENCE_LABEL[json.evidence_status]
    : "";
  const sourceLabel = {
    "agent-retrieval": "检索 Agent（agent-retrieval）",
    "local-rules": "本地版本统计与规则引擎",
  }[json.source];
  const srcNote = sourceLabel
    ? `<div class="src-badge">来源：${sourceLabel}${evLabel ? " · " + evLabel : ""}</div>`
    : "";
  const fbNote = json.fallback
    ? `<div class="src-badge warn">检索 Agent 不可用，已回退本地规则引擎</div>`
    : "";
  return `${fbNote}<div>${json.answer || ""}</div>
    ${srcNote}
    <div class="kv">${chips}</div>
    ${announcements}
    ${topicSources}
    ${cites}`;
}
