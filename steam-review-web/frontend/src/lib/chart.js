import { esc, fmtInt } from "./format";

const NS = "http://www.w3.org/2000/svg";

function el(name, attrs) {
  const node = document.createElementNS(NS, name);
  for (const k in attrs) node.setAttribute(k, attrs[k]);
  return node;
}

/**
 * 推荐率折线图
 * points: [{offset, rate, reviews, date}]
 */
export function lineChart(host, points) {
  if (!host) return;
  host.innerHTML = "";
  const valid = (points || []).filter((p) => p.rate != null);
  if (!valid.length) {
    host.innerHTML = '<div class="empty">该语种在窗口内没有可用的推荐率数据</div>';
    return;
  }

  const W = 880, H = 250, PL = 44, PR = 14, PT = 14, PB = 30;
  const iw = W - PL - PR, ih = H - PT - PB;
  const svg = el("svg", { class: "chart-svg", viewBox: `0 0 ${W} ${H}` });

  const defs = el("defs", {});
  const grad = el("linearGradient", { id: "areaFill", x1: "0", y1: "0", x2: "0", y2: "1" });
  grad.appendChild(el("stop", { offset: "0%", "stop-color": "#66c0f4", "stop-opacity": "0.32" }));
  grad.appendChild(el("stop", { offset: "100%", "stop-color": "#66c0f4", "stop-opacity": "0" }));
  defs.appendChild(grad);
  svg.appendChild(defs);

  const rates = valid.map((p) => p.rate);
  let lo = Math.min.apply(null, rates), hi = Math.max.apply(null, rates);
  const pad = Math.max(1.2, (hi - lo) * 0.25);
  lo = Math.max(0, Math.floor((lo - pad) / 5) * 5);
  hi = Math.min(100, Math.ceil((hi + pad) / 5) * 5);
  if (hi - lo < 5) { hi = Math.min(100, lo + 5); }

  const start = points[0].offset;
  const end = points[points.length - 1].offset;
  const days = Math.max(1, end - start);
  const x = (offset) => PL + ((offset - start) / days) * iw;
  const y = (v) => PT + ih - ((v - lo) / (hi - lo)) * ih;

  // 网格 + y 轴
  const ticks = 5;
  for (let i = 0; i <= ticks; i++) {
    const v = lo + ((hi - lo) * i) / ticks;
    const yy = y(v);
    svg.appendChild(el("line", { class: "grid-line", x1: PL, y1: yy, x2: W - PR, y2: yy }));
    const t = el("text", { x: PL - 8, y: yy + 3, "text-anchor": "end" });
    t.textContent = v.toFixed(0) + "%";
    svg.appendChild(t);
  }

  // 发布日高亮带（offset 0 前后各半天）
  const zeroX = x(0);
  const half = iw / days / 2;
  svg.appendChild(el("rect", { class: "release-band", x: zeroX - half, y: PT, width: half * 2, height: ih }));
  svg.appendChild(el("line", { class: "release-line", x1: zeroX, y1: PT, x2: zeroX, y2: PT + ih }));
  const rt = el("text", { x: zeroX, y: PT + 10, "text-anchor": "middle" });
  rt.textContent = "更新日";
  rt.setAttribute("fill", "#66c0f4");
  svg.appendChild(rt);

  // 没有评测的日期没有推荐率，折线在该处断开。
  const segments = [];
  for (const point of valid) {
    const previous = segments.at(-1);
    if (previous && previous.at(-1).offset + 1 === point.offset) {
      previous.push(point);
    } else {
      segments.push([point]);
    }
  }
  const lines = segments.map((segment) => segment.map((point, index) =>
    (index ? "L" : "M") + x(point.offset) + " " + y(point.rate)
  ).join(" "));
  const areas = segments.map((segment, index) =>
    lines[index] + ` L${x(segment.at(-1).offset)} ${PT + ih} L${x(segment[0].offset)} ${PT + ih} Z`
  );
  svg.appendChild(el("path", { class: "area", d: areas.join(" ") }));
  svg.appendChild(el("path", { class: "line", d: lines.join(" ") }));

  // 数据点
  valid.forEach((p) => {
    svg.appendChild(el("circle", { class: "dot", cx: x(p.offset), cy: y(p.rate), r: 2.6 }));
  });

  // x 轴
  [-14, -10, -5, 0, 5, 10, 14].forEach((o) => {
    if (o < start || o > end) return;
    const t = el("text", { x: x(o), y: H - 10, "text-anchor": "middle" });
    t.textContent = o === 0 ? "D0" : (o > 0 ? "+" + o : "" + o);
    svg.appendChild(t);
  });

  host.appendChild(svg);

  // 悬浮提示
  const tip = document.createElement("div");
  tip.className = "tooltip";
  host.appendChild(tip);

  svg.addEventListener("mousemove", (e) => {
    const box = host.getBoundingClientRect();
    const ratio = W / box.width;
    const mx = (e.clientX - box.left) * ratio;
    let best = null, bd = 1e9;
    points.forEach((p) => {
      const d = Math.abs(x(p.offset) - mx);
      if (d < bd) { bd = d; best = p; }
    });
    if (!best) return;
    const rate = best.rate == null ? "—" : best.rate.toFixed(2) + "%";
    tip.innerHTML = `<b>${esc(best.date)}</b><br><span class="k">推荐率</span> ${rate}
      <br><span class="k">评论</span> ${fmtInt(best.reviews)} 条`;
    tip.style.left = Math.min(box.width - 130, Math.max(0, (x(best.offset) / ratio) + 12)) + "px";
    const tipY = best.rate == null ? PT : y(best.rate);
    tip.style.top = Math.max(0, (tipY / ratio) - 18) + "px";
    tip.classList.add("on");
    svg.querySelectorAll(".dot").forEach((dot) => dot.classList.remove("on"));
  });
  svg.addEventListener("mouseleave", () => tip.classList.remove("on"));
}

/** 每日评论量柱状图 */
export function barChart(host, points) {
  if (!host) return;
  host.innerHTML = "";
  const valid = points || [];
  if (!valid.length) return;
  const W = 880, H = 130, PL = 44, PR = 14, PT = 10, PB = 26;
  const iw = W - PL - PR, ih = H - PT - PB;
  const max = Math.max.apply(null, valid.map((p) => p.reviews)) || 1;
  const svg = el("svg", { class: "chart-svg", viewBox: `0 0 ${W} ${H}` });

  for (let i = 0; i <= 2; i++) {
    const yy = PT + (ih * i) / 2;
    svg.appendChild(el("line", { class: "grid-line", x1: PL, y1: yy, x2: W - PR, y2: yy }));
  }
  const bw = iw / valid.length;
  valid.forEach((p, i) => {
    const h = (p.reviews / max) * ih;
    const rect = el("rect", {
      class: "bar" + (p.offset === 0 ? " on" : ""),
      x: PL + i * bw + Math.max(1, bw * 0.12),
      y: PT + ih - h,
      width: Math.max(2, bw * 0.76),
      height: h,
      rx: 1,
    });
    svg.appendChild(rect);
    const t = el("title", {});
    t.textContent = `${p.date}｜${p.reviews} 条｜推荐率 ${p.rate == null ? "—" : p.rate.toFixed(1) + "%"}`;
    rect.appendChild(t);
  });
  [0, 7, 14, 21, 28].forEach((i) => {
    if (!valid[i]) return;
    const t = el("text", { x: PL + i * bw + bw / 2, y: H - 8, "text-anchor": "middle" });
    t.textContent = valid[i].offset === 0 ? "D0" : (valid[i].offset > 0 ? "+" + valid[i].offset : valid[i].offset);
    svg.appendChild(t);
  });
  host.appendChild(svg);
}
