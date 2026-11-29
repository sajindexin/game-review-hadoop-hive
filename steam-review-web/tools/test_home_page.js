// 用 CDP 驱动真实点击，验证首页的搜索、筛选、排序
// 用法：node tools/test_home_page.js http://127.0.0.1:8077/
const http = require('http');
const { spawn } = require('child_process');

const CHROME = 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const PORT = 9355;
const URL = process.argv[2] || 'http://127.0.0.1:8077/';

function get(path) {
  return new Promise((res, rej) => {
    http.get({ host: '127.0.0.1', port: PORT, path }, (r) => {
      let b = '';
      r.on('data', (d) => (b += d));
      r.on('end', () => res(JSON.parse(b)));
    }).on('error', rej);
  });
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const chrome = spawn(CHROME, [
    '--headless=new', '--disable-gpu', '--no-sandbox', '--no-proxy-server',
    `--remote-debugging-port=${PORT}`, '--window-size=1360,1200',
    '--user-data-dir=' + process.env.TEMP + '/cdp-home', 'about:blank',
  ]);
  await sleep(3000);

  const targets = await get('/json/list');
  const page = targets.find((t) => t.type === 'page');
  const ws = new WebSocket(page.webSocketDebuggerUrl);

  let id = 0;
  const pending = new Map();
  ws.addEventListener('message', (ev) => {
    const d = JSON.parse(ev.data);
    if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id); }
  });
  const send = (method, params) => new Promise((res) => {
    const i = ++id;
    pending.set(i, res);
    ws.send(JSON.stringify({ id: i, method, params }));
  });

  await new Promise((r) => ws.addEventListener('open', r));
  await send('Page.enable');
  await send('Runtime.enable');
  await send('Page.navigate', { url: URL });
  await sleep(6000);

  const evalJS = async (expr) => {
    const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    return r.result && r.result.result ? r.result.result.value : null;
  };

  // 等数据渲染完（Hive 首次请求可能几秒）
  for (let i = 0; i < 20; i++) {
    const n = await evalJS("document.querySelectorAll('.capsule').length");
    if (n > 0) break;
    await sleep(500);
  }

  const out = {};

  // 0) 数据来源条
  out.sourceBanner = await evalJS(
    "(document.querySelector('.data-banner')?.textContent || '').replace(/\\s+/g,' ').trim().slice(0,80)"
  );

  // 1) 初始状态
  out.totalCapsules = await evalJS("document.querySelectorAll('.capsule').length");
  out.totalRows = await evalJS("document.querySelectorAll('table tbody tr').length");
  out.countText = await evalJS(
    "(document.querySelector('.section-head .sub')?.textContent || '').trim()"
  );

  // 2) 搜索：输入「星露谷」
  await evalJS(`(() => {
    const el = document.querySelector('.filter-search input');
    el.value = '星露谷';
    el.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  await sleep(700);
  out.afterSearchCapsules = await evalJS("document.querySelectorAll('.capsule').length");
  out.afterSearchRows = await evalJS("document.querySelectorAll('table tbody tr').length");
  out.afterSearchName = await evalJS(
    "document.querySelector('.capsule .n')?.textContent || ''"
  );

  // 3) 清空搜索
  await evalJS("document.querySelector('.chip-clear')?.click()");
  await sleep(700);
  out.afterClearCapsules = await evalJS("document.querySelectorAll('.capsule').length");

  // 4) 筛选：口碑下滑（avg_delta <= -1）
  await evalJS(`Array.from(document.querySelectorAll('.chip'))
    .find(b => b.textContent.trim() === '口碑下滑')?.click()`);
  await sleep(600);
  out.downCount = await evalJS("document.querySelectorAll('.capsule').length");
  out.downAllNegative = await evalJS(`(() => {
    const tags = Array.from(document.querySelectorAll('.capsule .tag'));
    return tags.length > 0 && tags.every(t => t.textContent.trim() === '口碑明显下滑' || t.textContent.trim() === '略有回落');
  })()`);

  // 5) 筛选：口碑回升
  await evalJS(`Array.from(document.querySelectorAll('.chip'))
    .find(b => b.textContent.trim() === '口碑回升')?.click()`);
  await sleep(600);
  out.upCount = await evalJS("document.querySelectorAll('.capsule').length");

  // 6) 回到全部，按口碑变化排序，首个应是 avg_delta 最小的游戏
  await evalJS(`Array.from(document.querySelectorAll('.chip'))
    .find(b => b.textContent.trim().startsWith('全部'))?.click()`);
  await sleep(400);
  await evalJS(`Array.from(document.querySelectorAll('.chip'))
    .find(b => b.textContent.trim() === '口碑变化')?.click()`);
  await sleep(600);
  out.sortedByDeltaFirst = await evalJS(
    "document.querySelector('.capsule .n')?.textContent || ''"
  );
  out.sortedByDeltaFirstDelta = await evalJS(`(() => {
    const m = document.querySelector('.capsule .m');
    return m ? m.textContent.trim() : '';
  })()`);

  // 7) 按名称排序，首个应是 localeCompare 最小的
  await evalJS(`Array.from(document.querySelectorAll('.chip'))
    .find(b => b.textContent.trim() === '名称')?.click()`);
  await sleep(600);
  out.sortedByNameFirst = await evalJS(
    "document.querySelector('.capsule .n')?.textContent || ''"
  );

  // 8) 版本表按口碑变化排序，首行 delta 应最负
  await evalJS(`(() => {
    const btns = Array.from(document.querySelectorAll('#patches ~ .panel button, .section-head .chip'));
    const b = btns.find(x => x.textContent.trim() === '按口碑变化');
    if (b) b.click();
  })()`);
  await sleep(600);
  out.tableFirstDelta = await evalJS(`(() => {
    const tr = document.querySelector('table tbody tr');
    return tr ? tr.children[6].textContent.trim() : '';
  })()`);
  out.tableFirstGame = await evalJS(`(() => {
    const tr = document.querySelector('table tbody tr');
    return tr ? tr.children[1].textContent.trim() : '';
  })()`);

  // 9) 版本表按评论量排序
  await evalJS(`(() => {
    const btns = Array.from(document.querySelectorAll('.section-head .chip'));
    const b = btns.find(x => x.textContent.trim() === '按评论量');
    if (b) b.click();
  })()`);
  await sleep(600);
  out.tableTopByVolume = await evalJS(`(() => {
    const tr = document.querySelector('table tbody tr');
    return tr ? tr.children[7].textContent.trim() : '';
  })()`);

  console.log(JSON.stringify(out, null, 2));

  ws.close();
  chrome.kill();
  process.exit(0);
})();
