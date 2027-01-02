"""Markup, style and script of the J18 - 智識算 tab, spliced into the page."""

CSS = r"""
  .calc-note { margin: 0 0 0.7rem; padding: 0.45rem 0.7rem; border: 1px solid #6b3a3a; border-radius: 6px; color: #f0a0a0; font-size: 0.8rem; text-align: center; }
  .calc-grid { display: grid; gap: 1rem; }
  @media (min-width: 820px) { .calc-grid { grid-template-columns: 340px minmax(0, 1fr); align-items: start; } }
  .calc-row { display: flex; flex-wrap: wrap; gap: 0.4rem; align-items: center; margin: 0 0 0.6rem; }
  .calc-btn { font: inherit; font-size: 0.88rem; min-height: 40px; padding: 0.35rem 0.75rem; border-radius: 8px; border: 1px solid #3a4858; background: #1d2733; color: var(--text); cursor: pointer; }
  .calc-btn[aria-pressed="true"] { background: var(--focus); border-color: transparent; color: #fff; font-weight: 700; }
  .calc-btn:disabled { opacity: 0.4; cursor: not-allowed; }
  .calc-pools .calc-btn { flex: 1 1 0; padding: 0.35rem 0.3rem; white-space: nowrap; }
  .calc-pick { display: flex; justify-content: space-between; align-items: center; gap: 0.5rem; min-height: 44px; margin-bottom: 0.6rem; padding: 0.3rem 0.4rem 0.3rem 0.7rem; border: 1px solid var(--line); border-radius: 8px; background: #141b23; }
  .calc-pick b { font-size: 1.05rem; overflow-wrap: anywhere; }
  .calc-horses { display: grid; grid-template-columns: repeat(auto-fill, minmax(46px, 1fr)); gap: 0.4rem; margin-bottom: 0.4rem; }
  .calc-horse { position: relative; display: flex; flex-direction: column; align-items: center; justify-content: center; min-height: 54px; padding: 0.2rem; border-radius: 8px; border: 1px solid #3a4858; background: #1d2733; color: var(--text); font: inherit; cursor: pointer; line-height: 1.2; }
  .calc-horse b { font-size: 1.1rem; margin-top: 6px; }
  .calc-horse small { font-size: 0.72rem; color: var(--muted); }
  .calc-horse i { position: absolute; top: 1px; right: 2px; font-style: normal; font-size: 0.6rem; font-weight: 700; }
  .calc-horse.leg { background: #2f8a5b; border-color: transparent; color: #fff; }
  .calc-horse.banker { background: #c8504f; border-color: transparent; color: #fff; }
  .calc-horse.leg small, .calc-horse.banker small { color: #f1f5f2; }
  .calc-horse:disabled { opacity: 0.35; cursor: not-allowed; text-decoration: line-through; }
  .calc-money input { flex: 1 1 90px; min-width: 90px; min-height: 40px; font: inherit; font-size: 16px; padding: 0.3rem 0.6rem; border-radius: 8px; border: 1px solid #3a4858; background: #141b23; color: var(--text); }
  .calc-go { width: 100%; min-height: 46px; font-size: 1rem; }
  .calc-go:disabled { cursor: not-allowed; }
  .calc-msg { margin: 0.5rem 0; padding: 0.5rem 0.7rem; border-radius: 6px; font-size: 0.85rem; border: 1px solid var(--warn); background: #2a2412; color: #f0c14a; }
  .calc-msg.bad { border-color: var(--bad); background: #331a1c; color: #ff9d9d; }
  .calc-msg.info { border-color: var(--focus); background: #152033; color: var(--text); }
  .calc-msg .calc-btn { min-height: 32px; margin: 0.25rem 0.3rem 0 0; padding: 0.1rem 0.55rem; font-size: 0.8rem; }
  .calc-sum { position: sticky; top: 0; z-index: 2; display: grid; grid-template-columns: 1fr 0.8fr 1.5fr; gap: 0.3rem; padding: 0.5rem; background: #1f3a2c; border-radius: 8px 8px 0 0; text-align: center; }
  .calc-sum.qpl { background: #1e3150; }
  .calc-sum span { display: block; font-size: 0.72rem; color: #b8c6d4; }
  .calc-sum b { font-size: 1rem; overflow-wrap: anywhere; }
  .calc-pool { margin-bottom: 1rem; }
  .calc-pool h3 { margin: 0 0 0.35rem; font-size: 0.95rem; }
  .calc-table th, .calc-table td { padding: 0.5rem 0.45rem; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .calc-table th:first-child, .calc-table td:first-child { text-align: left; }
  .calc-table td.stake { font-weight: 700; }
  .calc-table tr.capped td { color: #f0c14a; }
  .calc-foot { color: var(--muted); font-size: 0.78rem; margin: 0.4rem 0 0; }
  .calc-bar { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 0.5rem; margin-bottom: 0.6rem; font-size: 0.82rem; color: var(--muted); }
"""

HTML = r"""    <section class="panel" id="calcPanel" data-section-tab="calc" hidden>
      <h2>J18 - 智識算</h2>
      <p class="calc-note">模擬計算，並非真實投注</p>
      <p class="hint help">顯示 J18 智識算的模擬注碼，不是排名，也不寫入正式指數。時間窗用目前這場最新記錄的連贏和位置Q 賠率，直至<strong>封盤</strong>；封盤後改用封盤前最後記錄的賠率試算。切換上方場次時，智識算跟著同一場。規則：按所選組合的賠率把本金分到各注，令每個組合的預計派彩盡量一致。每注以 $10 為單位，總額不超過本金。連贏和位置Q 同買時本金平分。點一下選腳，再點一下設為膽，第三下取消；不設膽即互串。</p>
      <div id="calcBody"><p class="empty">載入中…</p></div>
    </section>
"""

JS = r"""
const calc = { data: null, mode: 'QIN', banker: null, legs: [], budget: 5000, include: [], result: null,
  lock: null, dirty: false, newer: false, busy: false, error: '', seq: 0, opened: false, want: null, moved: '', sealedNow: false, scenes: [], notice: '' };
const CALC_MODES = [['QIN', '連贏'], ['QPL', '位置Q'], ['BOTH', '連贏＋位置Q']];
const calcMoney = (n) => '$' + Math.round(n).toLocaleString('en-US');
const calcRange = (a, b) => Math.round(a) === Math.round(b) ? calcMoney(a) : calcMoney(a) + '–' + Math.round(b).toLocaleString('en-US');
const calcCombo = (k) => k.replace('_', '-');
const calcOdds = (o) => o == null ? '—' : (o < 10 ? Number(o).toFixed(1) : String(o));
function calcNav() { const nav = $('sceneNav'); return !!(nav && nav.querySelector('button[data-scene]')); }
function calcUrl(params) { return '/api/stake-calc?' + new URLSearchParams(calcNav() ? { ...params, follow: 1 } : params).toString(); }
async function calcFetch(params) {
  const res = await fetch(calcUrl(params));
  if (!res.ok) throw new Error('HTTP ' + res.status);
  return res.json();
}
function calcReset() { calc.sealedNow = false; calc.banker = null; calc.legs = []; calc.include = []; calc.result = null; calc.lock = null; calc.dirty = false; calc.newer = false; calc.error = ''; calc.notice = ''; }
async function calcLoad(params) {
  const seq = ++calc.seq;
  calcReset(); calc.data = null; calc.busy = false; calc.want = params.scene != null ? Number(params.scene) : null;
  $('calcBody').innerHTML = '<p class="empty">載入中…</p>';
  try {
    const data = await calcFetch(params);
    if (seq !== calc.seq) return;
    if (data.stale) return calcMove();
    calcTake(data);
  } catch (e) {
    if (seq !== calc.seq) return;
    $('calcBody').innerHTML = '<p class="err">讀取賠率失敗。</p><button type="button" class="calc-btn" data-calc="retry">重試</button>';
    calcArm();
    return;
  }
  calcRender();
  calcArm();
}
function calcTake(data) { calc.data = data; calc.scenes = data.scenes || []; calc.sealedNow = !!data.sealed; if (data.scene_num != null) calc.want = data.scene_num; }
function calcFresh(n) { return n != null ? { scene: n } : {}; }
function calcMove() {
  calc.moved = '賽日已更新，舊的選擇和計算結果已清除。';
  return calcLoad(calcFresh(state.scene));
}
function calcBehind() { return calcNav() && state.scene != null && Number(state.scene) !== calc.want; }
function calcFollow() {
  if (!calc.opened || !calcBehind() || !calcVisible()) return;
  calc.moved = '';
  calcLoad(calcFresh(state.scene));
}
function calcOpen(force) {
  if (!force && calc.opened && !calcBehind()) { if (calc.data) calcRender(); calcWatch(); return; }
  if (calc.opened && calcBehind()) calc.moved = '';
  calc.opened = true;
  calcLoad(calcFresh(force && !calcNav() ? calc.want : state.scene));
}
function calcCount() { const n = calc.legs.length; return calc.banker ? n : n * (n - 1) / 2; }
function calcPickText() {
  const legs = calc.legs.join('+');
  if (calc.banker) return calc.banker + ' > ' + (legs || '？');
  return legs ? legs + '（互串）' : '未選馬';
}
function calcTap(h) {
  if (calc.banker === h) calc.banker = null;
  else if (calc.legs.includes(h)) {
    calc.legs = calc.legs.filter((x) => x !== h);
    if (calc.banker) calc.legs.push(calc.banker);
    calc.banker = h;
  } else calc.legs.push(h);
  calc.legs.sort((a, b) => a - b);
  calc.include = [];
  calcChanged();
}
function calcChanged() { calc.error = ''; calc.notice = ''; if (calc.result) calc.dirty = true; calcRender(); }
function calcPrune(data) {
  const live = new Set(data.horses.map((x) => x.horse));
  const gone = [calc.banker, ...calc.legs].filter((h) => h && !live.has(h));
  if (!gone.length) return '';
  if (!live.has(calc.banker)) calc.banker = null;
  calc.legs = calc.legs.filter((h) => live.has(h));
  return gone.join('、') + ' 號已退出或沒有賠率，已從選擇中移除。';
}
async function calcRun(keepLock) {
  if (calc.busy || !calc.data) return;
  const seq = ++calc.seq;
  const params = { date_id: calc.data.date_id, scene: calc.data.scene_num, pool: calc.mode, legs: calc.legs.join(','), budget: calc.budget || 0 };
  if (calc.banker) params.banker = calc.banker;
  if (calc.include.length) params.include = calc.include.join(',');
  if (keepLock && calc.lock) params.at = calc.lock;
  calc.busy = true; calc.error = ''; calcRender();
  try {
    const data = await calcFetch(params);
    if (seq !== calc.seq) return;
    calc.busy = false;
    if (data.stale) { await calcMove(); return; }
    if (!data.available) { calc.error = '暫時讀不到這場的組合賠率。'; calcRender(); return; }
    calcTake(data); calc.moved = '';
    calc.notice = calcPrune(data);
    if (data.result.error) { calc.error = data.result.error; calc.result = null; calc.lock = null; }
    else { calc.result = data.result; calc.lock = data.fetched_at; calc.lockSig = JSON.stringify([data.qin, data.qpl]); calc.delayed = !!data.delayed; }
    calc.dirty = false; calc.newer = false;
    calcArm();
    calcRender();
    if (calc.result && !keepLock && window.innerWidth < 820) $('calcOut').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (e) {
    if (seq !== calc.seq) return;
    calc.busy = false; calc.error = '計算失敗，請再試一次。'; calcRender(); calcArm();
  }
}
function calcArm() {
  clearTimeout(calc.timer);
  calc.timer = setTimeout(async () => { await calcWatch(); calcArm(); }, 10000);
}
function calcVisible() { return state.page === 'live' && sectionTabOf('live') === 'calc'; }
async function calcWatch() {
  if (!calc.opened || calc.busy || document.hidden || !calcVisible()) return;
  if (calcBehind()) { calcFollow(); return; }
  const seq = calc.seq, old = calc.data;
  if (!old) { calcLoad(calcFresh(calc.want)); return; }
  try {
    const data = await calcFetch(old.available ? { date_id: old.date_id, scene: old.scene_num } : calcFresh(calc.want));
    if (seq !== calc.seq || calc.busy) return;
    if (data.stale || (!old.available && !!data.live !== !!old.live)) { calcMove(); return; }
    const typing = document.activeElement && ['calcBudget', 'calcScene'].includes(document.activeElement.id);
    if (!old.available) { if (data.available || String(data.scenes) !== String(old.scenes)) { calcTake(data); calcRender(); } return; }
    if (!data.available) return;
    const changed = String(data.scenes) !== String(calc.scenes) || (!!data.sealed && !calc.sealedNow) || !!data.live !== !!old.live;
    if (data.live !== old.live) { old.live = data.live; old.trial = data.trial; }
    calc.scenes = data.scenes; calc.sealedNow = calc.sealedNow || !!data.sealed;
    if (!calc.result) {
      if (typing) return;
      if (changed || JSON.stringify([data.qin, data.qpl, data.horses]) !== JSON.stringify([old.qin, old.qpl, old.horses])) {
        calcTake(data); calc.notice = calcPrune(data) || calc.notice; calcRender();
      }
      return;
    }
    const newer = !calc.newer && JSON.stringify([data.qin, data.qpl]) !== calc.lockSig;
    if (newer) calc.newer = true;
    if (changed && !typing) calcRender();
    else if (newer) calcRenderOut();
  } catch (e) { /* keep what is shown */ }
}
function calcPoolHtml(p) {
  const r = calc.result;
  let h = '<div class="calc-pool"><h3>' + p.label + '（' + p.rows.length + ' 注）</h3>';
  if (p.loss) h += p.pool === 'QIN'
    ? '<div class="calc-msg bad">按目前賠率，即使中了也會虧本。可減少組合再算。</div>'
    : '<div class="calc-msg">只中一注會虧本。' + (p.multi ? '' : '可減少組合再算。') + '</div>';
  if (p.rows.length) {
    h += '<div class="calc-sum ' + (p.pool === 'QPL' ? 'qpl' : '') + '"><div><span>總額</span><b>' + calcMoney(p.total) + '</b></div>'
      + '<div><span>' + (p.pool === 'QPL' ? '單注倍數' : '等效賠率') + '</span><b>' + p.multiple.toFixed(2) + '</b></div>'
      + '<div><span>' + (p.pool === 'QPL' ? '中一注派彩' : '預計派彩') + '</span><b>' + calcRange(p.low, p.high) + '</b></div></div>'
      + '<table class="calc-table"><thead><tr><th>組合</th><th>賠率</th><th>注額</th><th>預計派彩</th></tr></thead><tbody>'
      + p.rows.map((x) => '<tr' + (x.capped ? ' class="capped"' : '') + '><td>' + calcCombo(x.combo) + '</td><td>' + calcOdds(x.odds) + (x.capped ? '+' : '')
        + '</td><td class="stake">' + calcMoney(x.stake) + '</td><td>' + calcMoney(x.payout) + '</td></tr>').join('') + '</tbody></table>';
    if (p.high > p.low * 1.2) h += '<div class="calc-msg">受每注最少 $10 限制，各組合派彩差距較大。可增加本金或減少組合。</div>';
    if (p.multi) h += '<p class="calc-foot">同時中 ' + p.multi.hits + ' 注：合計約 ' + calcRange(p.multi.low, p.multi.high) + '</p>';
    const kept = p.rows.filter((x) => x.capped);
    if (kept.length) h += '<div class="calc-msg">999 是顯示上限，按 999 計算。<br>' + kept.map((x) => '<button type="button" class="calc-btn" data-calc-drop="' + p.pool + ':' + x.combo + '">剔除 ' + calcCombo(x.combo) + '</button>').join('') + '</div>';
  } else h += '<p class="calc-foot">沒有可計算的組合。</p>';
  if (p.dropped.length) h += '<div class="calc-msg">已剔除賠率 999 的組合，按下可加回：<br>' + p.dropped.map((k) => '<button type="button" class="calc-btn" data-calc-add="' + p.pool + ':' + k + '">＋' + calcCombo(k) + '</button>').join('') + '</div>';
  if (p.missing.length) h += '<div class="calc-msg">沒有賠率，已略過：' + p.missing.map(calcCombo).join('、') + '</div>';
  return h + '</div>';
}
function calcRenderOut() {
  const out = $('calcOut');
  if (!out) return;
  const r = calc.result;
  let h = calc.notice ? '<div class="calc-msg">' + calc.notice + '</div>' : '';
  if (calc.error) h += '<div class="calc-msg bad" role="alert">' + calc.error + '</div>';
  if (!r) { out.innerHTML = h || '<p class="empty">選好馬匹和本金後按「計算」。</p>'; return; }
  h += '<div class="calc-bar"><span>已鎖定 ' + shortTime(calc.lock) + ' 的賠率' + (r.pools.length > 1 ? ' · 合計 ' + calcMoney(r.total) : '')
    + (r.left ? ' · 餘 ' + calcMoney(r.left) : '') + '</span><button type="button" class="calc-btn" data-calc="copy">複製清單</button></div>';
  if (calc.sealedNow && !calc.data.sealed) h += '<div class="calc-msg">這場已封盤，下面是封盤前鎖定的結果。</div>';
  if (calc.dirty) h += '<div class="calc-msg info">選擇已更改，下面仍是上一次的結果。按「重新計算」更新。</div>';
  else if (calc.newer) h += '<div class="calc-msg info">有新賠率，按「重新計算」更新。</div>';
  if (calc.delayed) h += '<div class="calc-msg">資料延遲，這組賠率可能已過時。</div>';
  h += r.pools.map(calcPoolHtml).join('');
  h += '<p class="calc-foot">預計派彩按鎖定時的賠率計算，實際以馬會最終派彩為準，臨場可能相差三成或以上。未計回扣和平頭馬。</p>';
  out.innerHTML = h;
}
function calcRender() {
  const d = calc.data, body = $('calcBody');
  if (!d) return;
  const moved = calc.moved ? '<div class="calc-msg info">' + calc.moved + '</div>' : '';
  const scenes = calc.scenes.includes(d.scene_num) || d.scene_num == null ? calc.scenes : calc.scenes.concat(d.scene_num).sort((a, b) => a - b);
  const picker = calc.scenes.length && !calcNav() ? '<div class="calc-row"><label style="flex-direction:row;align-items:center;gap:.5rem">' + (d.live ? '場次' : '試算場次') + '<select id="calcScene">'
    + scenes.map((s) => '<option value="' + s + '"' + (s === d.scene_num ? ' selected' : '') + '>第 ' + s + ' 場</option>').join('') + '</select></label></div>' : '';
  if (!d.available) {
    body.innerHTML = moved + picker + '<p class="empty">' + (d.live ? (d.scene_num != null ? '第 ' + d.scene_num + ' 場' : '本賽日') + '暫時未有組合賠率，有資料後會自動顯示。' : calcNav() && calc.scenes.length ? '第 ' + d.scene_num + ' 場沒有組合賠率，請在上方選擇其他場次。' : '暫時沒有組合賠率可供計算。') + '</p>';
    return;
  }
  let h = moved;
  if (d.trial) h += '<div class="calc-msg info">目前非賽馬時間，用 ' + monEsc(d.race_date) + ' 第 ' + d.scene_num + ' 場最後記錄的賠率試算。</div>';
  else if (d.sealed) h += '<div class="calc-msg info">' + monEsc(d.race_date) + ' 第 ' + d.scene_num + ' 場已封盤，用最後記錄的賠率試算。</div>';
  else h += '<p class="calc-foot" style="margin:0 0 .5rem">即時賠率 · ' + monEsc(d.race_date) + ' 第 ' + d.scene_num + ' 場 · ' + shortTime(d.fetched_at) + '</p>';
  h += picker;
  h += '<div class="calc-grid"><div><div class="calc-row calc-pools">' + CALC_MODES.map(([m, t]) => '<button type="button" class="calc-btn" data-calc-mode="' + m + '" aria-pressed="' + (calc.mode === m) + '">' + t + '</button>').join('') + '</div>';
  h += '<div class="calc-pick"><b id="calcPick">' + calcPickText() + '</b><button type="button" class="calc-btn" data-calc="clear">清除</button></div>';
  const all = d.horses.concat((d.withdrawn || []).map((x) => ({ horse: x, out: true }))).sort((a, b) => a.calcHorse - b.horse);
  h += '<div class="calc-horses">' + all.map((x) => {
    const kind = x.horse === calc.banker ? 'banker' : calc.legs.includes(x.horse) ? 'leg' : '';
    const tag = kind === 'banker' ? '膽' : kind ? '腳' : '';
    return '<button type="button" class="calc-horse ' + kind + '" data-calc-horse="' + x.horse + '"' + (x.out ? ' disabled' : '') + ' title="' + monEsc(x.name || '').replace(/"/g, '&quot;') + '" aria-label="' + x.horse + ' 號' + (tag ? ' ' + tag : '') + '">'
      + (tag ? '<i>' + tag + '</i>' : '') + '<b>' + x.horse + '</b><small>' + (x.out ? '退出' : calcOdds(x.win)) + '</small></button>';
  }).join('') + '</div><p class="hint">點一下選腳，再點一下設為膽，第三下取消。不設膽即互串。小字是獨贏賠率。</p>';
  h += '<div class="calc-row calc-money">' + [500, 1000, 5000].map((v) => '<button type="button" class="calc-btn" data-calc-budget="' + v + '" aria-pressed="' + (calc.budget === v) + '">' + calcMoney(v) + '</button>').join('')
    + '<input id="calcBudget" type="number" inputmode="numeric" min="10" step="10" aria-label="本金" value="' + (calc.budget || '') + '"></div>';
  h += '<button type="button" class="action calc-go" data-calc="run"' + (calc.busy || !calcCount() ? ' disabled' : '') + '>' + (calc.busy ? '計算中…' : (calc.result ? '重新計算' : '計算') + (calcCount() ? '（' + calcCount() + ' 個組合）' : '')) + '</button>';
  body.innerHTML = h + '</div><div id="calcOut" aria-live="polite"></div></div>';
  calcRenderOut();
}
function calcListText() {
  const d = calc.data, r = calc.result;
  const lines = ['J18 - 智識算 ' + d.race_date + ' 第 ' + d.scene_num + ' 場（' + shortTime(calc.lock) + ' 賠率）'];
  r.pools.forEach((p) => { if (!p.rows.length) return; lines.push(p.label + ' 合計 ' + calcMoney(p.total)); p.rows.forEach((x) => lines.push(calcCombo(x.combo) + '  ' + calcMoney(x.stake))); });
  return lines.join('\n');
}
function bindCalc() {
  const body = $('calcBody');
  if (!body) return;
  body.addEventListener('click', async (ev) => {
    const b = ev.target.closest('button');
    if (!b || b.disabled) return;
    const a = b.dataset;
    if (a.calc === 'retry') calcOpen(true);
    else if (a.calc === 'run') calcRun(false);
    else if (a.calc === 'clear') { calc.seq++; calc.busy = false; calcReset(); calcRender(); }
    else if (a.calc === 'copy') {
      const text = calcListText(); let ok = false;
      try { if (navigator.clipboard && navigator.clipboard.writeText) { await navigator.clipboard.writeText(text); ok = true; } } catch (e) { ok = false; }
      if (!ok) ok = copyTextFallback(text);
      b.textContent = ok ? '已複製' : '複製失敗';
    }
    else if (calc.busy) return;
    else if (a.calcHorse) calcTap(a.calcHorse);
    else if (a.calcMode) { calc.mode = a.calcMode; calcChanged(); }
    else if (a.calcBudget) { calc.budget = Number(a.calcBudget); calcChanged(); }
    else if (a.calcAdd || a.calcDrop) {
      calc.include = a.calcAdd ? calc.include.concat(a.calcAdd) : calc.include.filter((k) => k !== a.calcDrop);
      calcRun(!calc.dirty);
    }
  });
  body.addEventListener('input', (ev) => {
    if (ev.target.id !== 'calcBudget') return;
    calc.budget = Math.max(0, Math.floor(Number(ev.target.value) || 0));
    body.querySelectorAll('[data-calc-budget]').forEach((b) => b.setAttribute('aria-pressed', String(Number(b.dataset.calcBudget) === calc.budget)));
    if (calc.result && !calc.dirty) { calc.dirty = true; calcRenderOut(); }
  });
  body.addEventListener('change', (ev) => { if (ev.target.id === 'calcScene') { calc.moved = ''; } if (ev.target.id === 'calcScene') calcLoad({ date_id: calc.data.date_id, scene: ev.target.value }); });
}
bindCalc();
"""
