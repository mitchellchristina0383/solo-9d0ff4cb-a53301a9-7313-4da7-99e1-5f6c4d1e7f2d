#!/usr/bin/env node
/**
 * 现场复盘页 · 真实 DOM 点击自测（jsdom + 运行中的 Flask/gunicorn 服务）。
 *
 * 用法：
 *   1) 启动服务：REVIEW_DATA_FILE=/tmp/review-dom.json python app.py
 *      （或 gunicorn / docker compose up --build）
 *   2) 安装 jsdom（一次性）：npm install jsdom（本环境在 /tmp/jsdomtest，脚本自动回退）
 *   3) 运行：node scripts/review_click_selftest.mjs --base http://127.0.0.1:5000
 *
 * 覆盖：页面加载与示例渲染 → 表单建单 → 录入第一批两 AP 全断连 → 全程断连 →
 * 冲突时段先预览（待补查）再提交 → 矛盾段渲染 → 撤掉冲突批 → 恢复全程断连 →
 * 搜索单笔 → 表单校验 → 示例种子按钮 → 无未捕获脚本异常。
 */
import { createRequire } from 'node:module';

const args = process.argv.slice(2);
const baseIdx = args.indexOf('--base');
const BASE = (baseIdx >= 0 ? args[baseIdx + 1] : 'http://127.0.0.1:5000').replace(/\/$/, '');

let JSDOM;
let VirtualConsole;
try {
  const jsdom = await import('jsdom');
  JSDOM = jsdom.JSDOM;
  VirtualConsole = jsdom.VirtualConsole;
} catch {
  const require = createRequire(import.meta.url);
  const jsdomPath = process.env.JSDOM_PATH || '/tmp/jsdomtest/node_modules/jsdom';
  const jsdom = require(jsdomPath);
  JSDOM = jsdom.JSDOM;
  VirtualConsole = jsdom.VirtualConsole;
}

const results = [];
function check(name, ok, detail = '') {
  results.push({ name, ok: !!ok, detail });
  console.log(`[${ok ? 'PASS' : 'FAIL'}] ${name}${detail ? ` —— ${detail}` : ''}`);
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function waitFor(predicate, timeoutMs = 20000, label = 'condition') {
  const start = Date.now();
  let lastErr = null;
  while (Date.now() - start < timeoutMs) {
    try {
      const v = predicate();
      if (v) return v;
    } catch (err) { lastErr = err; }
    await sleep(100);
  }
  throw new Error(`等待超时：${label}${lastErr ? `（${lastErr.message}）` : ''}`);
}

const CODE = `DOM-REVIEW-${Date.now().toString(36).toUpperCase()}`;

// 先用 Node fetch 清理可能的历史 DOM 自测单
async function apiJson(method, path, body) {
  const res = await fetch(`${BASE}${path}`, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try { data = await res.json(); } catch { /* noop */ }
  return { status: res.status, data };
}
try {
  const { data } = await apiJson('GET', '/api/review/cases');
  for (const c of data?.cases || []) {
    if (String(c.code).startsWith('DOM-REVIEW-')) await apiJson('DELETE', `/api/review/cases/${c.id}`);
  }
} catch (err) {
  console.error('无法连接服务做前置清理：', err.message);
  process.exit(2);
}

const fetchCalls = [];
const virtualErrors = [];
const virtualConsole = new VirtualConsole();
virtualConsole.on('jsdomError', (err) => {
  const msg = String(err?.message || err);
  if (!/favicon|Not implemented: (window\.)?(confirm|alert)/i.test(msg)) virtualErrors.push(msg);
});

const dom = await JSDOM.fromURL(`${BASE}/review`, {
  runScripts: 'dangerously',
  resources: 'usable',
  pretendToBeVisual: true,
  virtualConsole,
  beforeParse(window) {
    window.HTMLElement.prototype.scrollIntoView = function () {};
    window.confirm = () => true; // 撤批/删单确认框一律确认
    window.fetch = (input, init) => {
      const url = typeof input === 'string' ? new URL(input, window.location.href).href : input.href;
      fetchCalls.push({ url, method: init?.method || 'GET', body: init?.body || null });
      return globalThis.fetch(url, init);
    };
  },
});

const { window } = dom;
const doc = window.document;

try {
  // 1. 初始加载：整批列表（示例种子已在服务中或可一键载入）与详情
  await waitFor(() => doc.querySelectorAll('#caseList .case-item').length >= 1, 25000, '复盘列表加载');
  const initialItems = doc.querySelectorAll('#caseList .case-item').length;
  check('复盘列表渲染出复盘单条目', initialItems >= 1, `count=${initialItems}`);
  await waitFor(() => !doc.getElementById('detailWrap').hidden, 10000, '详情面板显示');
  const initialVerdict = doc.getElementById('verdictBadge').textContent.trim();
  check('自动打开最新单笔并显示判定徽章',
    ['全程断连', '继续查发单', '待补查'].includes(initialVerdict), initialVerdict);
  check('两 AP 状态条渲染出分段',
    doc.querySelectorAll('#apStrips .ap-strip-row').length === 2 &&
    doc.querySelectorAll('#apStrips .strip-seg').length >= 2,
    `segs=${doc.querySelectorAll('#apStrips .strip-seg').length}`);
  check('批次列表与逐秒核对区存在',
    doc.querySelectorAll('#batchList .batch-item').length >= 1 ||
    doc.getElementById('batchList').textContent.includes('尚未录入'));
  check('页面初始发起 GET /api/review/cases',
    fetchCalls.some((c) => c.url.endsWith('/api/review/cases') && c.method === 'GET'));

  // 2. 点击“载入示例复盘”（幂等种子按钮），并等其自动选中 SCAN-DEMO-01 的
  //    异步列表/详情流程全部落定，避免与随后的建单流程抢选（竞态守卫见 review.js）
  doc.getElementById('seedBtn').click();
  await waitFor(() => fetchCalls.some((c) => c.url.endsWith('/api/review/seed')), 10000, 'seed 请求');
  await waitFor(() => doc.getElementById('detailCode').textContent === 'SCAN-DEMO-01', 15000,
    '种子载入后自动打开 SCAN-DEMO-01');
  check('种子按钮载入三套示例编号',
    doc.getElementById('caseList').textContent.includes('SCAN-DEMO-01') &&
    doc.getElementById('caseList').textContent.includes('SCAN-DEMO-02') &&
    doc.getElementById('caseList').textContent.includes('SCAN-DEMO-03'));

  // 3. 表单建单（10–20s）
  doc.getElementById('caseCode').value = CODE;
  doc.getElementById('caseScan').value = '10';
  doc.getElementById('caseDeadline').value = '20';
  doc.getElementById('caseGun').value = 'DOM 自测枪';
  doc.getElementById('createCaseBtn').click();
  await waitFor(() => doc.getElementById('detailCode').textContent === CODE, 15000, '新单详情');
  check('建单后详情标题显示新扫码编号', doc.getElementById('detailCode').textContent === CODE);
  check('建单请求体含 code/scan_sec/deadline',
    fetchCalls.some((c) => c.method === 'POST' && c.url.endsWith('/api/review/cases') &&
      JSON.parse(c.body).code === CODE && JSON.parse(c.body).scan_sec === 10 &&
      JSON.parse(c.body).deadline === 20));
  await waitFor(() => doc.getElementById('verdictBadge').textContent === '待补查', 10000, '空单待补查');
  check('新单无批次时判定为待补查', doc.getElementById('verdictBadge').textContent === '待补查');

  // 4. 录入第一批：默认两行分别为 AP-A/AP-B 断连，填 10–20
  const firstRows = () => doc.querySelectorAll('#batchEntryRows .batch-entry-row');
  const rows0 = firstRows();
  check('批次表单默认给出两行时段', rows0.length === 2, `rows=${rows0.length}`);
  check('默认两行分别选择 AP-A 与 AP-B',
    rows0[0].querySelector('.e-ap').value === 'ap1' &&
    rows0[1].querySelector('.e-ap').value === 'ap2',
    `${rows0[0].querySelector('.e-ap').value}/${rows0[1].querySelector('.e-ap').value}`);
  rows0[0].querySelector('.e-start').value = '10';
  rows0[0].querySelector('.e-end').value = '20';
  rows0[1].querySelector('.e-start').value = '10';
  rows0[1].querySelector('.e-end').value = '20';
  doc.getElementById('addBatchBtn').click();
  await waitFor(() => doc.getElementById('verdictBadge').textContent === '全程断连', 15000, '第一批后全程断连');
  check('提交两 AP 全断连批次后徽章=全程断连',
    doc.getElementById('verdictBadge').textContent === '全程断连');
  check('待补查计数徽章=0、证据徽章=0',
    doc.getElementById('pendingBadge').textContent === '0' &&
    doc.getElementById('evidenceBadge').textContent === '0',
    `pending=${doc.getElementById('pendingBadge').textContent} evidence=${doc.getElementById('evidenceBadge').textContent}`);
  await waitFor(() => doc.getElementById('batchBadge').textContent === '1', 10000, '批次列表 1 批');
  check('批次列表渲染 1 个批次且含 2 条时段',
    doc.querySelectorAll('#batchList .batch-item').length === 1 &&
    doc.querySelectorAll('#batchList .batch-item tbody tr').length === 2);
  check('状态条出现 11 秒断连分段（宽度约 100%）',
    doc.querySelectorAll('#apStrips .seg-disc').length >= 2);

  // 5. 冲突草稿：只保留一行，改为 AP-A 连通 12–18；先预览
  const entryRows = () => doc.querySelectorAll('#batchEntryRows .batch-entry-row');
  // 提交成功后表单已重置为两行空行：删掉第二行
  entryRows()[1].querySelector('.entry-del').click();
  const onlyRow = entryRows()[0];
  onlyRow.querySelector('.e-ap').value = 'ap1';
  onlyRow.querySelector('.e-status').value = 'connected';
  onlyRow.querySelector('.e-start').value = '12';
  onlyRow.querySelector('.e-end').value = '18';
  doc.getElementById('previewJudgeBtn').click();
  await waitFor(() => !doc.getElementById('previewBox').hidden, 10000, '预览框出现');
  check('预览判定提示待补查（冲突 12–18）',
    doc.getElementById('previewBox').textContent.includes('待补查') &&
    doc.getElementById('previewBox').textContent.includes('12'),
    doc.getElementById('previewBox').textContent.slice(0, 160));
  const judgeCall = fetchCalls.filter((c) => c.url.endsWith('/api/review/judge')).at(-1);
  check('预览调用了无状态 /api/review/judge 且携带当前单与既有批次',
    !!judgeCall && JSON.parse(judgeCall.body).case?.code === CODE &&
    Array.isArray(JSON.parse(judgeCall.body).batches) &&
    JSON.parse(judgeCall.body).batches.length === 2,
    judgeCall ? judgeCall.body.slice(0, 180) : 'no judge call');

  // 6. 提交冲突批 → 待补查 + 矛盾表
  doc.getElementById('addBatchBtn').click();
  await waitFor(() => doc.getElementById('verdictBadge').textContent === '待补查', 15000, '冲突批后待补查');
  check('提交冲突批后徽章=待补查', doc.getElementById('verdictBadge').textContent === '待补查');
  await waitFor(() => doc.getElementById('pendingBody').textContent.includes('矛盾'), 10000, '矛盾行渲染');
  const pendingText = doc.getElementById('pendingBody').textContent;
  check('待补查表列出 AP-A 矛盾 12–18s / 7 秒',
    pendingText.includes('AP-A') && pendingText.includes('矛盾') &&
    pendingText.includes('12–18') && pendingText.includes('7'),
    pendingText.replace(/\s+/g, ' ').slice(0, 200));
  check('连通证据表为空（矛盾连通不算证据）',
    doc.getElementById('evidenceBody').textContent.includes('没有任何「确认连通」秒'));
  await waitFor(() => doc.getElementById('batchBadge').textContent === '2', 10000, '批次列表 2 批');

  // 7. 撤掉最后一批（冲突批）→ 恢复全程断连
  const deleteBtns = doc.querySelectorAll('#batchList [data-batch-delete]');
  check('两个批次各有撤掉按钮', deleteBtns.length === 2, `count=${deleteBtns.length}`);
  deleteBtns[deleteBtns.length - 1].click(); // confirm 已被桩为 true
  await waitFor(() => doc.getElementById('batchBadge').textContent === '1', 15000, '撤批后剩 1 批');
  check('撤掉冲突批后徽章恢复全程断连',
    doc.getElementById('verdictBadge').textContent === '全程断连',
    doc.getElementById('verdictBadge').textContent);
  check('撤批后待补查计数归零且矛盾表清空提示',
    doc.getElementById('pendingBadge').textContent === '0' &&
    doc.getElementById('pendingBody').textContent.includes('无待补查时段'));
  check('发起了 DELETE 批次请求',
    fetchCalls.some((c) => c.method === 'DELETE' && /\/api\/review\/cases\/[^/]+\/batches\/[^/]+$/.test(c.url)));
  check('撤批请求 URL 指向被撤批次（非整单）',
    fetchCalls.filter((c) => c.method === 'DELETE').some((c) => c.url.includes('/batches/')));

  // 8. 搜索单笔
  const search = doc.getElementById('caseSearch');
  search.value = CODE;
  search.dispatchEvent(new window.Event('input', { bubbles: true }));
  await sleep(150);
  check('搜索框输入编号后列表只剩该单笔',
    doc.querySelectorAll('#caseList .case-item').length === 1 &&
    doc.getElementById('caseList').textContent.includes(CODE),
    `items=${doc.querySelectorAll('#caseList .case-item').length}`);
  doc.getElementById('searchClearBtn').click();
  await sleep(150);
  check('清除搜索后列表恢复多条', doc.querySelectorAll('#caseList .case-item').length >= 3);

  // 9. 表单校验：空编号提交显示内联错误
  doc.getElementById('caseCode').value = '';
  doc.getElementById('caseScan').value = '10';
  doc.getElementById('caseDeadline').value = '20';
  doc.getElementById('createCaseBtn').click();
  await sleep(250);
  check('空扫码编号提交显示错误框',
    !doc.getElementById('reviewErrorBox').hidden &&
    doc.getElementById('reviewErrorBox').textContent.includes('扫码编号'),
    doc.getElementById('reviewErrorBox').textContent);

  // 10. 删除整单（confirm 桩为 true）→ 列表不再含本单
  doc.getElementById('deleteCaseBtn').click();
  await waitFor(() => !doc.getElementById('caseList').textContent.includes(CODE), 15000, '整单删除');
  check('删除整单后列表不再包含 DOM 自测单',
    !doc.getElementById('caseList').textContent.includes(CODE));
  check('发起了 DELETE 复盘单请求',
    fetchCalls.some((c) => c.method === 'DELETE' && /\/api\/review\/cases\/[^/]+$/.test(c.url)));

  const serious = virtualErrors.filter((m) => /TypeError|ReferenceError|SyntaxError|is not defined|cannot read|undefined/i.test(m));
  check('页面脚本无未捕获异常', serious.length === 0, serious.join(' | ').slice(0, 400));
} catch (err) {
  check('DOM 自测执行异常', false, err?.stack || String(err));
  console.log('--- 诊断：页面状态 ---');
  console.log('badge=', doc.getElementById('verdictBadge')?.textContent);
  console.log('errorBox hidden=', doc.getElementById('reviewErrorBox')?.hidden,
    'text=', doc.getElementById('reviewErrorBox')?.textContent);
  console.log('batchBadge=', doc.getElementById('batchBadge')?.textContent);
  console.log('preview hidden=', doc.getElementById('previewBox')?.hidden,
    'text=', doc.getElementById('previewBox')?.textContent?.slice(0, 200));
  console.log('entry rows=', doc.querySelectorAll('#batchEntryRows .batch-entry-row').length);
  console.log('pending=', doc.getElementById('pendingBody')?.textContent?.replace(/\s+/g, ' ').slice(0, 200));
  console.log('--- 最近 review 请求 ---');
  for (const c of fetchCalls.filter((c) => c.url.includes('/api/review/')).slice(-8)) {
    console.log(c.method, c.url.replace(BASE, ''), 'body=', String(c.body || '').slice(0, 180));
  }
  console.log('--- virtual errors ---');
  console.log(virtualErrors.slice(-5).join('\n'));
} finally {
  // API 兜底清理
  try {
    const { data } = await apiJson('GET', '/api/review/cases');
    for (const c of data?.cases || []) {
      if (String(c.code).startsWith('DOM-REVIEW-')) await apiJson('DELETE', `/api/review/cases/${c.id}`);
    }
  } catch { /* noop */ }
  try { window.close(); } catch { /* noop */ }
}

const passed = results.filter((r) => r.ok).length;
console.log('='.repeat(72));
console.log(`复盘 DOM 点击自测结果：${passed}/${results.length} 项通过`);
if (passed !== results.length) {
  console.log('失败项：', results.filter((r) => !r.ok).map((r) => `${r.name}${r.detail ? `（${r.detail}）` : ''}`));
  process.exit(1);
}
console.log('全部通过 ✅');
