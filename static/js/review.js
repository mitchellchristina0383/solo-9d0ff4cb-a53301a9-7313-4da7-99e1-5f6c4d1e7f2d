/* 现场复盘页 —— 原生 JS（无构建步骤、无外部依赖） */
'use strict';

const $ = (id) => document.getElementById(id);

const AP_LABEL = { ap1: 'AP-A（接入点一）', ap2: 'AP-B（接入点二）' };
const STATE_LABEL = {
  connected: '确认连通',
  disconnected: '确认断连',
  unknown: '未知',
};
const REASON_LABEL = { missing: '缺记录', conflict: '记录矛盾', confirmed: '记录一致' };
const VERDICT_ORDER = ['full_disconnect', 'check_dispatch', 'pending'];

let cases = [];          // 列表摘要
let currentId = null;    // 当前打开的复盘单 id
let detail = null;       // 当前详情（含 judgment / batches）
let listFilter = '';
let busy = false;
let selectSeq = 0;       // 详情选择代次：丢弃过期的异步详情响应，防止并发回调抢选

/* ------------------------------------------------------------------ */
/* 工具                                                                */
/* ------------------------------------------------------------------ */

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[ch]);
}

function parseSec(raw, label, errors, inputEl) {
  const text = String(raw ?? '').trim();
  if (text === '') {
    errors.push(`${label}不能为空`);
    inputEl?.classList.add('invalid');
    return null;
  }
  if (!/^-?\d+$/.test(text)) {
    errors.push(`${label}必须是整数秒（当前：${text}）`);
    inputEl?.classList.add('invalid');
    return null;
  }
  const n = Number(text);
  if (n < 0 || n > 86400) {
    errors.push(`${label}需在 0..86400 秒之间（当前：${n}）`);
    inputEl?.classList.add('invalid');
    return null;
  }
  return n;
}

async function api(method, url, payload) {
  const options = { method, headers: { 'Content-Type': 'application/json' } };
  if (payload !== undefined) options.body = JSON.stringify(payload);
  const res = await fetch(url, options);
  let data = null;
  try { data = await res.json(); } catch (_) { /* 非 JSON */ }
  if (!res.ok || !data || data.ok === false) {
    throw new Error(data?.error || `请求失败（HTTP ${res.status}），请确认服务已启动`);
  }
  return data;
}

function showError(message) {
  const box = $('reviewErrorBox');
  box.textContent = message;
  box.hidden = false;
  box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function hideError() {
  const box = $('reviewErrorBox');
  box.hidden = true;
  box.textContent = '';
}

function toast(message, type = 'ok') {
  const el = document.createElement('div');
  el.className = `toast toast-${type}`;
  el.textContent = message;
  document.body.appendChild(el);
  requestAnimationFrame(() => el.classList.add('toast-show'));
  setTimeout(() => {
    el.classList.remove('toast-show');
    setTimeout(() => el.remove(), 300);
  }, 2600);
}

function setBusy(on, btn, label) {
  busy = on;
  if (btn) {
    btn.disabled = on;
    if (label !== undefined) btn.dataset.originLabel = btn.textContent, btn.textContent = label;
    else if (!on && btn.dataset.originLabel) btn.textContent = btn.dataset.originLabel;
  }
  document.body.style.cursor = on ? 'progress' : '';
}

function fmtTime(iso) {
  if (!iso) return '';
  const m = String(iso).slice(0, 19).replace('T', ' ');
  return m;
}

/* ------------------------------------------------------------------ */
/* 左侧：整批列表 + 新建                                               */
/* ------------------------------------------------------------------ */

function filteredCases() {
  const q = listFilter.trim().toLowerCase();
  if (!q) return cases;
  return cases.filter((c) =>
    [c.code, c.gun, c.note, c.verdict_label].some((v) => String(v || '').toLowerCase().includes(q)));
}

function renderList() {
  const listEl = $('caseList');
  const items = filteredCases();
  $('listSummary').textContent = cases.length
    ? `共 ${cases.length} 笔复盘单 · 显示 ${items.length} 笔`
    : '尚无复盘单';
  $('searchClearBtn').hidden = !listFilter;

  if (!cases.length) {
    listEl.innerHTML = `<div class="list-empty">还没有复盘单。<br>在上方录入第一笔逾期扫码，或点「载入示例复盘」查看三种判定。</div>`;
    return;
  }
  if (!items.length) {
    listEl.innerHTML = `<div class="list-empty">没有匹配「${escapeHtml(listFilter)}」的复盘单。</div>`;
    return;
  }

  listEl.innerHTML = items.map((c) => {
    const active = c.id === currentId ? ' case-item-active' : '';
    return `
      <button type="button" class="case-item${active}" data-case-id="${escapeHtml(c.id)}">
        <span class="case-item-top">
          <span class="case-code">${escapeHtml(c.code)}</span>
          <span class="vbadge vbadge-${c.verdict}">${escapeHtml(c.verdict_label)}</span>
        </span>
        <span class="case-item-meta">扫码 ${c.scan_sec}s · 期限 ${c.deadline}s · 窗口 ${c.window_seconds}s</span>
        <span class="case-item-sub">
          ${c.gun ? `<span>🔫 ${escapeHtml(c.gun)}</span>` : '<span>未填枪号</span>'}
          <span>${c.batch_count} 批 / ${c.entry_count} 条</span>
          ${c.pending_count ? `<span class="case-pending-flag">待补查 ${c.pending_count} 段</span>` : ''}
        </span>
      </button>`;
  }).join('');
}

async function loadList({ selectCode = null, selectId = null } = {}) {
  try {
    const data = await api('GET', '/api/review/cases');
    cases = data.cases || [];
    renderList();
    let targetId = selectId || currentId;
    if (selectCode) {
      const hit = cases.find((c) => c.code === selectCode)
        || cases.find((c) => c.code.toLowerCase().includes(String(selectCode).toLowerCase()));
      if (hit) targetId = hit.id;
    }
    if (!targetId && cases.length) targetId = cases[0].id;  // 列表按最新在前
    if (targetId && cases.some((c) => c.id === targetId)) {
      await selectCase(targetId);
    } else if (!cases.length) {
      currentId = null;
      detail = null;
      $('detailWrap').hidden = true;
      $('detailEmpty').hidden = false;
    }
  } catch (err) {
    $('caseList').innerHTML = `<div class="list-empty list-error">列表读取失败：${escapeHtml(err.message)}</div>`;
  }
}

async function createCase(event) {
  event.preventDefault();
  hideError();
  const codeEl = $('caseCode');
  const scanEl = $('caseScan');
  const deadlineEl = $('caseDeadline');
  const btn = $('createCaseBtn');
  document.querySelectorAll('#caseForm .invalid').forEach((el) => el.classList.remove('invalid'));
  const errors = [];
  const code = codeEl.value.trim();
  if (!code) { errors.push('扫码编号不能为空'); codeEl.classList.add('invalid'); }
  const scan = parseSec(scanEl.value, '扫码秒', errors, scanEl);
  const deadline = parseSec(deadlineEl.value, '期限', errors, deadlineEl);
  if (scan !== null && deadline !== null && scan > deadline) {
    errors.push(`扫码秒 ${scan}s 晚于期限 ${deadline}s`);
    scanEl.classList.add('invalid');
    deadlineEl.classList.add('invalid');
  }
  if (errors.length) { showError(errors.join('\n')); return; }

  setBusy(true, btn, '正在建立…');
  try {
    const data = await api('POST', '/api/review/cases', {
      code, scan_sec: scan, deadline,
      gun: $('caseGun').value.trim(),
      note: '',
    });
    $('caseForm').reset();
    selectSeq += 1;  // 使任何在途的旧详情请求失效
    currentId = data.case.id;
    detail = data.case;
    renderDetail(detail);
    renderList();
    await loadList({ selectId: currentId });
    toast(`复盘单 ${code} 已建立，请在下方分批录入 AP 时段`);
    $('batchForm').scrollIntoView({ behavior: 'smooth', block: 'center' });
  } catch (err) {
    showError(err.message);
  } finally {
    setBusy(false, btn);
  }
}

/* ------------------------------------------------------------------ */
/* 右侧：详情渲染                                                      */
/* ------------------------------------------------------------------ */

async function selectCase(cid) {
  if (cid === currentId && detail) { renderDetail(detail); renderList(); return; }
  const seq = ++selectSeq;
  try {
    const data = await api('GET', `/api/review/cases/${encodeURIComponent(cid)}`);
    // 等待期间若用户/其他流程已选择别的单子，丢弃这份过期详情，避免抢选
    if (seq !== selectSeq) return;
    currentId = cid;
    detail = data.case;
    renderDetail(detail);
    renderList();
  } catch (err) {
    if (seq === selectSeq) showError(err.message);
  }
}

function verdictBannerHTML(j) {
  const cls = {
    full_disconnect: 'vb-full',
    check_dispatch: 'vb-dispatch',
    pending: 'vb-pending',
  }[j.verdict] || 'vb-pending';
  const icon = { full_disconnect: '⛔', check_dispatch: '🔎', pending: '🧩' }[j.verdict] || '🧩';
  return `
    <div class="vb-inner ${cls}">
      <span class="vb-icon" aria-hidden="true">${icon}</span>
      <div class="vb-text">
        <div class="vb-title">判定：${escapeHtml(j.verdict_label)}</div>
        <div class="vb-summary">${escapeHtml(j.summary)}</div>
      </div>
    </div>`;
}

function renderStrips(j) {
  const s = j.window[0];
  const d = j.window[1];
  const n = j.window_seconds;
  const wrap = $('apStrips');
  wrap.innerHTML = ['ap1', 'ap2'].map((ap) => {
    const r = j.aps[ap];
    const blocks = r.segments.map((seg) => {
      const width = (seg.seconds / n) * 100;
      const cls = seg.state === 'connected' ? 'seg-conn'
        : seg.state === 'disconnected' ? 'seg-disc'
          : seg.reason === 'conflict' ? 'seg-conflict' : 'seg-missing';
      const tip = `${r.name}｜${seg.start}–${seg.end}s（${seg.seconds}s）｜${
        seg.state === 'unknown' ? REASON_LABEL[seg.reason] : STATE_LABEL[seg.state]}`;
      const label = width >= 13 ? `${seg.start}–${seg.end}` : '';
      return `<div class="strip-seg ${cls}" style="width:${width.toFixed(3)}%" title="${escapeHtml(tip)}">${escapeHtml(label)}</div>`;
    }).join('');
    const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => {
      const t = Math.round(s + (d - s) * f);
      return `<span class="strip-tick" style="left:${(f * 100).toFixed(2)}%">${t}s</span>`;
    }).join('');
    return `
      <div class="ap-strip-row">
        <div class="ap-strip-label">${escapeHtml(AP_LABEL[ap])}</div>
        <div class="ap-strip-track">
          <div class="ap-strip">${blocks}</div>
          <div class="strip-axis">${ticks}</div>
        </div>
      </div>`;
  }).join('');
  $('stripWindow').textContent = `${s}–${d}s（${n} 秒，含两端）`;
}

function renderPending(j) {
  const body = $('pendingBody');
  $('pendingBadge').textContent = j.pending.length;
  if (!j.pending.length) {
    const msg = j.verdict === 'full_disconnect'
      ? '无待补查时段：窗口内两个 AP 每秒均有一致断连记录 ✅'
      : '无待补查时段';
    body.innerHTML = `<tr><td colspan="4" class="empty-cell">${escapeHtml(msg)}</td></tr>`;
    return;
  }
  body.innerHTML = j.pending.map((p) => `
    <tr>
      <td>${escapeHtml(p.ap_name)}</td>
      <td><span class="state-chip reason-${p.reason}">${escapeHtml(p.reason_label)}</span></td>
      <td class="num"><b>${p.start}–${p.end}s</b> <span class="dim">闭区间</span></td>
      <td class="num">${p.seconds}</td>
    </tr>`).join('');
}

function renderEvidence(j) {
  const body = $('evidenceBody');
  $('evidenceBadge').textContent = j.connected_evidence.length;
  if (!j.connected_evidence.length) {
    body.innerHTML = `<tr><td colspan="3" class="empty-cell">窗口内没有任何「确认连通」秒（矛盾记录不计入连通）</td></tr>`;
    return;
  }
  body.innerHTML = j.connected_evidence.map((e) => `
    <tr>
      <td>${escapeHtml(e.ap_name)}</td>
      <td class="num"><b class="conn-text">${e.start}–${e.end}s</b> <span class="dim">闭区间</span></td>
      <td class="num">${e.seconds}</td>
    </tr>`).join('');
}

function renderGrid(j) {
  const card = $('gridCard');
  if (!j.grid) { card.hidden = true; return; }
  card.hidden = false;
  $('gridWindowLabel').textContent = `${j.window[0]}–${j.window[1]}s`;
  const chip = (ap, row) => {
    const state = row[ap];
    const reason = row[`${ap}_reason`];
    if (state === 'connected') return '<span class="state-chip state-conn">连通</span>';
    if (state === 'disconnected') return '<span class="state-chip state-disc">断连</span>';
    return `<span class="state-chip state-${reason}">${reason === 'conflict' ? '矛盾' : '缺记录'}</span>`;
  };
  $('secondBody').innerHTML = j.grid.map((row) => `
    <tr>
      <td class="num tl-t-cell">${row.t}s</td>
      <td>${chip('ap1', row)}</td>
      <td>${chip('ap2', row)}</td>
    </tr>`).join('');
}

function renderBatches(detail) {
  const listEl = $('batchList');
  const batches = detail.batches || [];
  $('batchBadge').textContent = batches.length;
  if (!batches.length) {
    listEl.innerHTML = `<div class="list-empty">尚未录入任何 AP 日志批次。请在下方填写第一批时段并提交。</div>`;
    return;
  }
  listEl.innerHTML = batches.map((b, idx) => {
    const rows = (b.entries || []).map((e) => {
      const conn = e.status === 'connected';
      return `
        <tr>
          <td>${escapeHtml(AP_LABEL[e.ap] || e.ap)}</td>
          <td><span class="state-chip ${conn ? 'state-conn' : 'state-disc'}">${conn ? '连通' : '断连'}</span></td>
          <td class="num">${e.start}–${e.end}s</td>
          <td class="num dim">${e.end - e.start + 1} 秒</td>
        </tr>`;
    }).join('');
    return `
      <article class="batch-item" data-batch-id="${escapeHtml(b.id)}">
        <div class="batch-head">
          <div class="batch-head-text">
            <span class="batch-index">批次 ${idx + 1}</span>
            <b class="batch-label">${escapeHtml(b.label || '未命名批次')}</b>
            <span class="batch-time">${escapeHtml(fmtTime(b.created_at))}</span>
            <span class="count-badge">${(b.entries || []).length} 条时段</span>
          </div>
          <button type="button" class="btn btn-danger-ghost btn-sm" data-batch-delete="${escapeHtml(b.id)}"
            data-batch-label="${escapeHtml(b.label || '未命名批次')}"
            data-entry-count="${(b.entries || []).length}">🗑 撤掉此批</button>
        </div>
        <div class="table-wrap data-wrap batch-data-wrap">
          <table class="data-table">
            <thead><tr><th>AP</th><th>状态</th><th>时段（闭区间）</th><th class="num">覆盖秒数</th></tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </article>`;
  }).join('');
}

function renderDetail(c) {
  detail = c;
  const j = c.judgment;
  $('detailEmpty').hidden = true;
  $('detailWrap').hidden = false;
  $('detailCode').textContent = c.code;
  $('detailMeta').innerHTML = `
    <span class="meta-chip">扫码秒 <b>${c.scan_sec}s</b></span>
    <span class="meta-chip">期限 <b>${c.deadline}s</b></span>
    <span class="meta-chip">窗口 <b>${j.window_seconds}s</b>（含两端）</span>
    ${c.gun ? `<span class="meta-chip">🔫 ${escapeHtml(c.gun)}</span>` : ''}
    ${c.note ? `<span class="meta-chip meta-note">${escapeHtml(c.note)}</span>` : ''}
    <span class="meta-chip">建档 ${escapeHtml(fmtTime(c.created_at))}</span>`;

  const badge = $('verdictBadge');
  badge.textContent = j.verdict_label;
  badge.className = `verdict-badge vbadge-${j.verdict}`;

  $('verdictBanner').innerHTML = verdictBannerHTML(j);
  document.querySelectorAll('#verdictCards .vc').forEach((card) => {
    card.classList.toggle('vc-active', card.dataset.verdict === j.verdict);
  });

  renderStrips(j);
  renderPending(j);
  renderEvidence(j);
  renderGrid(j);
  renderBatches(c);
  $('previewBox').hidden = true;
  hideError();
}

/* ------------------------------------------------------------------ */
/* 批次录入表单（动态时段行 + 预览 + 提交）                              */
/* ------------------------------------------------------------------ */

function entryRowHTML(row = {}) {
  const ap = row.ap || 'ap1';
  const status = row.status || 'disconnected';
  return `
    <tr class="batch-entry-row">
      <td class="col-ap">
        <select class="e-ap" aria-label="AP">
          <option value="ap1"${ap === 'ap1' ? ' selected' : ''}>AP-A</option>
          <option value="ap2"${ap === 'ap2' ? ' selected' : ''}>AP-B</option>
        </select>
      </td>
      <td class="col-status">
        <select class="e-status" aria-label="连通状态">
          <option value="disconnected"${status === 'disconnected' ? ' selected' : ''}>断连</option>
          <option value="connected"${status === 'connected' ? ' selected' : ''}>连通</option>
        </select>
      </td>
      <td><input class="e-start" type="number" min="0" max="86400" step="1" inputmode="numeric"
        value="${row.start ?? ''}" placeholder="开始秒" aria-label="时段开始秒"></td>
      <td><input class="e-end" type="number" min="0" max="86400" step="1" inputmode="numeric"
        value="${row.end ?? ''}" placeholder="结束秒" aria-label="时段结束秒"></td>
      <td class="col-del"><button type="button" class="row-del entry-del" title="删除该条时段" aria-label="删除该条时段">✕</button></td>
    </tr>`;
}

function renderEntryRows(rows) {
  $('batchEntryRows').innerHTML = rows.map(entryRowHTML).join('');
}

function collectDraftBatch() {
  document.querySelectorAll('#batchEntryRows .invalid').forEach((el) => el.classList.remove('invalid'));
  const errors = [];
  const entries = [];
  const trs = Array.from(document.querySelectorAll('#batchEntryRows .batch-entry-row'));
  trs.forEach((tr, i) => {
    const ap = tr.querySelector('.e-ap').value;
    const status = tr.querySelector('.e-status').value;
    const startEl = tr.querySelector('.e-start');
    const endEl = tr.querySelector('.e-end');
    const start = parseSec(startEl.value, `第 ${i + 1} 条时段开始秒`, errors, startEl);
    const end = parseSec(endEl.value, `第 ${i + 1} 条时段结束秒`, errors, endEl);
    if (start !== null && end !== null) {
      if (start > end) {
        errors.push(`第 ${i + 1} 条时段（${AP_LABEL[ap]}）开始 ${start}s 晚于结束 ${end}s`);
        startEl.classList.add('invalid');
        endEl.classList.add('invalid');
      } else {
        entries.push({ ap, status, start, end });
      }
    }
  });
  if (!trs.length) errors.push('请至少添加一条时段');
  return { ok: errors.length === 0, errors, batch: { label: $('batchLabel').value.trim(), entries } };
}

function judgePayloadWithDraft(draft) {
  return {
    case: {
      code: detail.code,
      scan_sec: detail.scan_sec,
      deadline: detail.deadline,
      gun: detail.gun || '',
      ap_names: detail.ap_names || undefined,
    },
    batches: [...(detail.batches || []), draft],
  };
}

async function previewJudge() {
  if (!detail) return;
  hideError();
  const collected = collectDraftBatch();
  if (!collected.ok) { showError(collected.errors.join('\n')); return; }
  const btn = $('previewJudgeBtn');
  setBusy(true, btn, '预览中…');
  try {
    const data = await api('POST', '/api/review/judge', judgePayloadWithDraft(collected.batch));
    const j = data.judgment;
    const box = $('previewBox');
    box.className = `preview-box pv-${j.verdict}`;
    box.innerHTML = `
      <div class="pv-title">补录本批后的预判：<b>${escapeHtml(j.verdict_label)}</b></div>
      <div class="pv-summary">${escapeHtml(j.summary)}</div>
      <div class="pv-meta">剩余批次 ${j.batch_count} 个 · 时段条目 ${j.entry_count} 条 · 待补查 ${j.pending.length} 段 · 确认连通证据 ${j.connected_evidence.length} 段</div>`;
    box.hidden = false;
  } catch (err) {
    showError(err.message);
  } finally {
    setBusy(false, btn);
  }
}

async function submitBatch(event) {
  event.preventDefault();
  if (!detail) return;
  hideError();
  const collected = collectDraftBatch();
  if (!collected.ok) { showError(collected.errors.join('\n')); return; }
  const btn = $('addBatchBtn');
  setBusy(true, btn, '正在提交并重算…');
  const cid = currentId;
  try {
    const data = await api('POST',
      `/api/review/cases/${encodeURIComponent(cid)}/batches`, collected.batch);
    if (cid !== currentId) return;  // 提交期间用户已切到别的单子
    detail = data.case;
    renderDetail(detail);
    $('batchLabel').value = '';
    renderEntryRows([{ ap: 'ap1' }, { ap: 'ap2' }]);
    toast(`批次已录入，判定更新为「${detail.judgment.verdict_label}」`);
    $('verdictBanner').scrollIntoView({ behavior: 'smooth', block: 'center' });
    loadList();  // 刷新左侧整批摘要（不改变当前选择）
  } catch (err) {
    showError(err.message);
  } finally {
    setBusy(false, btn);
  }
}

async function deleteBatch(bid, label, count) {
  if (!detail) return;
  const ok = window.confirm(
    `确定撤掉批次「${label}」（${count} 条时段）吗？\n撤掉后将按剩余批次重新判定，`
    + '与该批重叠的秒仍会依据其他批次的记录判断。');
  if (!ok) return;
  const cid = currentId;
  try {
    const data = await api('DELETE',
      `/api/review/cases/${encodeURIComponent(cid)}/batches/${encodeURIComponent(bid)}`);
    if (cid !== currentId) return;
    detail = data.case;
    renderDetail(detail);
    toast('批次已撤掉，判定已按剩余批次更新');
    loadList();  // 刷新左侧整批摘要
  } catch (err) {
    showError(err.message);
  }
}

async function deleteCase() {
  if (!detail) return;
  const count = (detail.batches || []).length;
  const ok = window.confirm(
    `确定删除复盘单「${detail.code}」及其全部 ${count} 个批次吗？此操作不可撤销。`);
  if (!ok) return;
  try {
    await api('DELETE', `/api/review/cases/${encodeURIComponent(currentId)}`);
    selectSeq += 1;  // 作废在途详情响应
    currentId = null;
    detail = null;
    $('detailWrap').hidden = true;
    $('detailEmpty').hidden = false;
    await loadList();
    toast('复盘单已删除');
  } catch (err) {
    showError(err.message);
  }
}

async function seedDemo() {
  const btn = $('seedBtn');
  setBusy(true, btn, '载入中…');
  try {
    const data = await api('POST', '/api/review/seed');
    const demo01 = (data.cases || []).find((c) => c.code === 'SCAN-DEMO-01');
    await loadList({ selectId: demo01 ? demo01.id : null });
    toast('已载入三套示例复盘：全程断连 / 继续查发单 / 待补查');
  } catch (err) {
    showError(err.message);
  } finally {
    setBusy(false, btn);
  }
}

/* ------------------------------------------------------------------ */
/* 事件绑定与初始化                                                    */
/* ------------------------------------------------------------------ */

$('caseForm').addEventListener('submit', createCase);
$('batchForm').addEventListener('submit', submitBatch);
$('previewJudgeBtn').addEventListener('click', previewJudge);
$('seedBtn').addEventListener('click', seedDemo);
$('deleteCaseBtn').addEventListener('click', deleteCase);

$('addEntryBtn').addEventListener('click', () => {
  const rows = Array.from(document.querySelectorAll('#batchEntryRows .batch-entry-row')).map((tr) => ({
    ap: tr.querySelector('.e-ap').value,
    status: tr.querySelector('.e-status').value,
    start: tr.querySelector('.e-start').value,
    end: tr.querySelector('.e-end').value,
  }));
  rows.push({});
  renderEntryRows(rows);
});

$('batchEntryRows').addEventListener('click', (e) => {
  const del = e.target.closest('.entry-del');
  if (!del) return;
  del.closest('.batch-entry-row').remove();
});

$('caseList').addEventListener('click', (e) => {
  const item = e.target.closest('[data-case-id]');
  if (item) selectCase(item.dataset.caseId);
});

$('batchList').addEventListener('click', (e) => {
  const btn = e.target.closest('[data-batch-delete]');
  if (!btn) return;
  deleteBatch(btn.dataset.batchDelete, btn.dataset.batchLabel, Number(btn.dataset.entryCount));
});

$('caseSearch').addEventListener('input', (e) => {
  listFilter = e.target.value || '';
  renderList();
});
$('searchClearBtn').addEventListener('click', () => {
  listFilter = '';
  $('caseSearch').value = '';
  renderList();
  $('caseSearch').focus();
});
$('caseSearch').addEventListener('keydown', (e) => {
  if (e.key !== 'Enter') return;
  const items = filteredCases();
  if (items.length === 1) selectCase(items[0].id);
});

// 初始化：默认两行分别为 AP-A / AP-B 的断连时段（秒数留空待填），打开即拉取整批列表
renderEntryRows([{ ap: 'ap1' }, { ap: 'ap2' }]);
const paramCode = new URLSearchParams(window.location.search).get('code');
loadList({ selectCode: paramCode });
