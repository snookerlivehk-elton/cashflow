"""Style and script of the funds page layout: sticky timeline, chart and list panes."""

CSS = r"""
  .panel.fl-on { margin-top: 0.4rem; padding-top: 0; border-top: 0; }
  .panel.fl-on > h2, .panel.fl-on > .help-body, .panel.fl-on > .cp-meta, .panel > .alert-log { display: none; }
  .fl { --fl-bar: 52px; }
  .fl-bar { position: sticky; top: 0; z-index: 40; display: flex; align-items: center; gap: 8px; padding: 6px 0; background: var(--bg); }
  .fl-bar .fund-replay, .fl-bar .fund-replay[data-fund-replay] { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: row; flex-wrap: nowrap; align-items: center; gap: 8px; max-width: none; margin: 0; }
  .fl-bar .fund-replay[data-fund-replay] > * { margin-top: 0; }
  .fl-bar .fund-nodes { flex: 1 1 auto; min-width: 0; display: flex; gap: 3px; }
  .fl-bar .fund-step { flex: none; display: flex; gap: 3px; }
  .fl-bar button { -webkit-appearance: none; appearance: none; box-sizing: border-box; height: 40px; min-height: 0; margin: 0; padding: 0; border: 1px solid #3a4858; border-radius: 6px; background: var(--panel); color: var(--text); font-family: inherit; font-size: 13px; font-weight: 600; line-height: 1; white-space: nowrap; cursor: pointer; touch-action: manipulation; -webkit-user-select: none; user-select: none; }
  .fl-bar .fund-nodes button { flex: 1 1 0; min-width: 0; }
  .fl-bar .fund-nodes button.passed { border-color: var(--accent); color: #7fd3a6; }
  .fl-bar .fund-nodes button.active { background: var(--accent); border-color: var(--accent); color: #04140c; }
  .fl-bar .fund-step button { flex: none; width: 34px; font-size: 11px; }
  .fl-bar .fund-step button:first-child { border-radius: 6px 0 0 6px; }
  .fl-bar .fund-step button:last-child { border-radius: 0 6px 6px 0; }
  .fl-bar .fund-now { flex: none; min-width: 4.2rem; }
  .fl-bar .fund-now strong { font-size: 14px; white-space: nowrap; }
  .fl-bar .fund-now span, .fl-bar .fund-replay-note, .fl-bar .fund-now.away { display: none; }
  .fl-bar .fund-now.busy strong { opacity: 0.5; }
  .fl-bar .fund-live { flex: none; padding: 0 8px; border-color: var(--accent); color: #7fd3a6; }
  .fl-tools { flex: none; display: flex; align-items: center; gap: 6px; }
  .fl-seg { display: flex; border: 1px solid #3a4858; border-radius: 7px; overflow: hidden; }
  .fl-bar .fl-seg button { height: 38px; padding: 0 12px; border: 0; border-radius: 0; color: var(--muted); font-size: 14px; }
  .fl-bar .fl-seg button[aria-selected="true"] { background: var(--text); color: var(--bg); }
  .fl-bar .fl-bell { position: relative; padding: 0 8px; }
  .fl-bell i { display: inline-block; min-width: 1.1em; margin-left: 4px; padding: 2px 5px; border-radius: 9px; background: #3a4858; color: var(--text); font-style: normal; font-size: 12px; }
  .fl-bell.unread i { background: #e08a1e; color: #111; }
  .fl-bar .fl-q { width: 34px; border-radius: 50%; color: var(--muted); }
  .fl-bar .fl-tools > button[aria-expanded="true"] { border-color: var(--focus); color: var(--text); }
  .fl-drop { position: absolute; top: 100%; right: 0; width: min(30rem, 100%); max-height: min(70vh, 34rem); overflow-y: auto; overscroll-behavior: contain; padding: 10px 12px; background: var(--panel); border: 1px solid #3a4858; border-radius: 8px; box-shadow: 0 8px 24px rgba(0,0,0,0.5); color: var(--text); font-size: 0.82rem; line-height: 1.55; }
  .fl-drop[hidden], .fl-bar button[hidden] { display: none; }
  .fl-drop h3 { margin: 0.8rem 0 0.3rem; font-size: 0.88rem; }
  .fl-drop h3:first-child { margin-top: 0; }
  .fl-drop p { margin: 0 0 0.4rem; color: #c3cdd8; }
  .fl-drop .fund-pools { margin: 0 0 0.4rem; border-radius: 6px; }
  .fl-drop .fund-legend { margin-top: 0.3rem; color: #c3cdd8; }
  .fl-drop .trend-key { margin-top: 0.3rem; padding: 0; color: #c3cdd8; gap: 0.3rem 1rem; font-size: 0.78rem; }
  .fl-drop .trend-key .trend-dot.white { background: #fff; }
  .fl-drop .trend-aside { margin-left: 0; }
  .fl-body { touch-action: pan-y pinch-zoom; }
  .fl-chart, .fl-list { min-width: 0; }
  .fl[data-fl-mode="chart"] .fl-list, .fl[data-fl-mode="list"] .fl-chart { display: none; }
  .fl-chart .trend-card { max-width: none; margin: 0; padding: 8px 8px 6px; }
  .fl-chart .trend-title, .fl-chart .trend-sub:not(.trend-warn), .fl-chart .trend-sub.fl-quiet, .fl-chart .trend-key, .fl-chart .trend-picks em.fl-quiet { display: none; }
  .fl-chart .trend-sub.trend-warn { margin: 0 0 6px; padding: 0 2px; }
  .fl-chart .trend-picks { flex-wrap: nowrap; margin: 0; gap: 4px; padding: 0 2px; }
  .fl-chart .trend-picks > b { flex: none; width: 2.7em; margin: 0; font-size: 12px; line-height: 1.15; }
  .fl-chart .trend-picks button { flex: 1 1 0; min-width: 0; padding: 2px 0; line-height: 1.2; }
  .fl-chart .trend-grid { margin-top: 14px; }
  .fl-chart .trend-track { height: var(--fl-track, 380px); }
  .fl-chart .trend-col .trend-track { background-image: linear-gradient(#e9ecea, #e9ecea), repeating-linear-gradient(to top, #e9ecea 0 1px, transparent 1px calc(100% / 11)); background-size: 1px 100%, auto; }
  .fl-list .fund-summary { gap: 4px; margin: 0 0 6px; }
  .fl-list .fund-summary-row[data-fund-board] { flex-wrap: wrap; gap: 6px 8px; padding: 6px 8px; }
  .fl-list .fund-summary-row[data-fund-board] .fund-index-label { flex: none; min-width: 0; max-width: 8.5em; padding: 4px 0; border: 0; background: none; color: #a3530c; font-family: inherit; font-size: 13px; font-weight: 700; text-align: left; cursor: pointer; touch-action: manipulation; }
  .fl-list .fund-index-label b { color: inherit; }
  .fl-list .fund-index-label::after { content: ' ▾'; }
  .fl-list .fund-index-label[aria-expanded="true"]::after { content: ' ▴'; }
  .fl-list .fund-summary-row[data-fund-board] .fund-picks { order: 0; flex: 1 1 0; min-width: 0; max-width: 24rem; flex-wrap: wrap; justify-content: space-between; gap: 6px 3px; }
  .fl-list .fund-summary-row .fund-rates { order: 3; flex: 1 0 100%; margin: 0; }
  .fl-list .fund-wrap.fits, .fl-list .fund-wrap.fits table.funds { overflow: visible; }
  .fl-list .fund-wrap.fits thead th { position: sticky; top: var(--fl-bar); z-index: 5; }
  .fl-list table.funds.compact th, .fl-list table.funds.compact td { height: 44px; }
  .fl-list table.funds.compact thead th { height: 34px; }
  .fl-list table.funds.compact .fund-sort { min-height: 28px; }
  .fl-list table.funds.compact .horse-link { min-height: 42px; }
  #fundHorseDetail, #histFundHorseDetail { position: fixed; z-index: 60; left: 50%; bottom: 0; transform: translateX(-50%); width: min(52rem, 100%); max-height: 55vh; overflow: auto; overscroll-behavior: contain; margin: 0; padding: 12px 14px calc(12px + env(safe-area-inset-bottom)); background: var(--panel); border: 1px solid #3a4858; border-bottom: 0; border-radius: 12px 12px 0 0; box-shadow: 0 -8px 28px rgba(0,0,0,0.55); }
  #fundHorseDetail h3, #histFundHorseDetail h3 { margin: 0 2.5rem 0.4rem 0; font-size: 1rem; }
  #fundHorseDetail .fund-wrap, #histFundHorseDetail .fund-wrap { background: #121b24; }
  .fl-close { position: sticky; float: right; top: 0; width: 34px; height: 34px; margin: -6px -6px 0 6px; border: 1px solid #3a4858; border-radius: 50%; background: var(--bg); color: var(--text); font-size: 18px; line-height: 1; cursor: pointer; }
  @media (min-width: 1100px) { main.fl-wide { max-width: 1400px; } }
  .fl[data-fl-mode="split"] .fl-body { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 10px; align-items: start; }
  .fl[data-fl-mode="split"] .fund-dbl { display: none; }
  .fl[data-fl-mode="split"] table.funds th, .fl[data-fl-mode="split"] table.funds td { width: 2.45rem; }
  .fl[data-fl-mode="split"] table.funds .fund-horse { width: 3rem; }
  .fl[data-fl-mode="split"] table.funds .fund-odds { width: 4rem; }
  .fl[data-fl-mode="split"] .fund-summary { width: 0; min-width: 100%; }
  .fl[data-fl-mode="split"] .fund-summary-row[data-fund-board] .fund-picks { max-width: none; }
  .fl[data-fl-mode="split"] .trend-axis { flex-basis: 2.3rem; }
  .fl[data-fl-mode="split"] .trend-row { font-size: 0.85rem; }
  .fl[data-fl-mode="split"] .trend-row.t-no { font-size: 0.95rem; }
  .fl[data-fl-mode="split"] .trend-row.t-from { font-size: 0.78rem; }
  .fl[data-fl-mode="split"] .trend-axis .trend-row { padding-right: 4px; font-size: 0.7rem; }
  .fl[data-fl-mode="split"] .trend-text { font-size: 0.7rem; }
  .fl[data-fl-mode="split"] .trend-text b { font-size: 0.9rem; }
  .fl[data-fl-mode="split"] .trend-dot { width: 1.9rem; height: 1.9rem; font-size: 0.72rem; }
  @media (max-width: 899px) {
    .fl-bar { flex-wrap: wrap; gap: 5px 6px; }
    .fl-bar .fund-replay[data-fund-replay] { display: contents; }
    .fl-bar .fund-nodes { order: 1; flex: 1 0 100%; }
    .fl-tools { display: contents; }
    .fl-seg { order: 2; }
    .fl-bar .fund-step { order: 3; }
    .fl-bar .fund-now, .fl-bar .fund-live { order: 4; flex: 1 1 0; min-width: 0; }
    .fl-bar .fl-bell { order: 5; }
    .fl-bar .fl-q { order: 6; }
    .fl-bar .fund-replay:not([data-fund-replay]) { order: 4; }
    .fl-bar button, .fl-bar .fund-step button { height: 36px; }
    .fl-bar .fl-seg button { height: 34px; padding: 0 10px; }
    .fl-bar .fl-q { width: 32px; }
    .fl-bar .fund-live { padding: 0 4px; font-size: 12px; }
  }
  @media (max-width: 599px) {
    .fl-bar .fund-nodes { gap: 2px; }
    .fl-bar .fund-step button { width: 32px; }
    .fl-bar .fl-seg button { padding: 0 8px; font-size: 13px; }
    .fl-bar .fund-now strong { font-size: 13px; }
    .fl-bar .fl-bell { padding: 0 6px; font-size: 12px; }
    .fl-chart .trend-card { padding: 8px 4px 6px; }
    .fl-list .fund-summary-row[data-fund-board] { padding: 6px; gap: 6px; }
    .fl-list .fund-summary-row[data-fund-board] .fund-index-label { max-width: 6.5em; font-size: 12px; }
    .fl-list .fund-summary-row[data-fund-board] .fund-pick { width: 1.9rem; height: 1.9rem; min-width: 1.9rem; font-size: 0.9rem; }
  }
"""

JS = r"""
const fundLayouts = {};
const FL_WIDE = typeof window !== 'undefined' && window.matchMedia ? window.matchMedia('(min-width: 1100px)') : null;
let flPref = 'split', flTab = 'chart';
try {
  flPref = localStorage.getItem('cashflow.fundLayout') || 'split';
  flTab = localStorage.getItem('cashflow.fundTab') === 'list' ? 'list' : 'chart';
} catch (e) {}
function flReady() { return typeof document.createElement === 'function' && typeof document.addEventListener === 'function' && !!FL_WIDE; }
function flMode() { return FL_WIDE.matches && flPref === 'split' ? 'split' : flTab; }
function fundLayout(hist) {
  const key = hist ? 'hist' : 'live';
  if (fundLayouts[key]) return fundLayouts[key];
  const box = $(hist ? 'histMoneyListBoard' : 'moneyListBoard');
  const make = (cls, html) => { const el = document.createElement('div'); el.className = cls; el.innerHTML = html || ''; return el; };
  const L = fundLayouts[key] = { hist: !!hist, box: box, panel: box.closest('.panel'), open: '' };
  L.bar = make('fl-bar', '<div class="fund-replay"></div><div class="fl-tools"><div class="fl-seg" role="tablist" aria-label="檢視">'
    + '<button type="button" role="tab" data-fl-tab="split">並排</button><button type="button" role="tab" data-fl-tab="chart">圖表</button>'
    + '<button type="button" role="tab" data-fl-tab="list">列表</button></div>'
    + '<button type="button" class="fl-bell" data-fl-open="alerts" aria-expanded="false">提醒<i>0</i></button>'
    + '<button type="button" class="fl-q" data-fl-open="help" aria-expanded="false" aria-label="說明">?</button></div>'
    + '<div class="fl-drop" data-fl-drop="alerts" hidden></div><div class="fl-drop" data-fl-drop="help" hidden></div>');
  L.body = make('fl-body');
  L.chart = make('fl-chart');
  L.list = make('fl-list');
  L.help = L.bar.querySelector('[data-fl-drop="help"]');
  L.body.append(L.chart, L.list);
  const log = alertView(hist);
  L.bar.querySelector('[data-fl-drop="alerts"]').appendChild(log.el);
  log.fold.open = true;
  L.bar.addEventListener('click', (ev) => {
    const tab = ev.target.closest('[data-fl-tab]');
    if (tab) { flChoose(tab.getAttribute('data-fl-tab')); return; }
    const btn = ev.target.closest('[data-fl-open]');
    if (btn) { const k = btn.getAttribute('data-fl-open'); flOpen(L, L.open === k ? '' : k); }
  });
  let from = null;
  L.body.addEventListener('touchstart', (ev) => {
    from = null;
    if (ev.touches.length !== 1 || flMode() === 'split') return;
    const t = ev.touches[0];
    if (t.clientX < 24 || t.clientX > window.innerWidth - 24) return;
    const wrap = ev.target.closest('.fund-wrap');
    if (wrap && wrap.scrollWidth > wrap.clientWidth + 1) return;
    from = [t.clientX, t.clientY, Date.now()];
  }, { passive: true });
  L.body.addEventListener('touchend', (ev) => {
    if (!from) return;
    const t = ev.changedTouches[0], dx = t.clientX - from[0], dy = t.clientY - from[1], dt = Date.now() - from[2];
    from = null;
    if (dt < 800 && Math.abs(dx) > 60 && Math.abs(dx) > 2 * Math.abs(dy)) flChoose(dx < 0 ? 'list' : 'chart');
  }, { passive: true });
  L.body.addEventListener('touchcancel', () => { from = null; }, { passive: true });
  new MutationObserver(() => flSync(L)).observe(box, { childList: true });
  return L;
}
function flSync(L) {
  const on = L.bar.parentNode === L.box;
  L.panel.classList.toggle('fl-on', on);
  L.box.classList.toggle('fl', on);
  if (!on) flOpen(L, '');
  flWide();
}
function flWide() {
  const L = fundLayouts[state.page === 'history' ? 'hist' : state.page === 'live' ? 'live' : ''];
  const main = document.querySelector('main');
  if (main) main.classList.toggle('fl-wide', !!(L && L.bar.parentNode === L.box && !L.panel.hidden && flMode() === 'split'));
}
function flChoose(mode) {
  if (mode === 'split') flPref = 'split';
  else { flTab = mode; if (FL_WIDE.matches) flPref = 'tabs'; }
  try { localStorage.setItem('cashflow.fundLayout', flPref); localStorage.setItem('cashflow.fundTab', flTab); } catch (e) {}
  Object.values(fundLayouts).forEach((L) => {
    const stuck = L.box.getBoundingClientRect().top < 0;
    flApply(L);
    if (stuck && !L.panel.hidden) window.scrollTo(0, L.box.getBoundingClientRect().top + window.scrollY);
  });
}
function flApply(L) {
  const mode = flMode();
  L.box.setAttribute('data-fl-mode', mode);
  L.bar.querySelectorAll('[data-fl-tab]').forEach((b) => {
    const k = b.getAttribute('data-fl-tab');
    b.hidden = k === 'split' && !FL_WIDE.matches;
    b.setAttribute('aria-selected', String(k === mode));
  });
  flWide();
  flFit(L);
}
function flFit(L) {
  if (L.bar.parentNode !== L.box || !L.bar.offsetHeight) return;
  const bar = L.bar.offsetHeight;
  L.box.style.setProperty('--fl-bar', bar + 'px');
  const wrap = L.list.querySelector('.fund-wrap');
  if (wrap && wrap.clientWidth) wrap.classList.toggle('fits', wrap.firstElementChild.offsetWidth <= wrap.clientWidth);
  const card = L.chart.querySelector('.trend-card'), track = card && card.querySelector('.trend-track');
  if (track && track.offsetHeight) {
    const info = card.querySelector('.trend-info');
    const rest = card.offsetHeight - track.offsetHeight - (info && info.offsetHeight ? info.offsetHeight + 10 : 0);
    const h = Math.round(Math.min(640, Math.max(240, window.innerHeight - bar - rest - 12)));
    L.chart.style.setProperty('--fl-track', h + 'px');
  }
}
function flOpen(L, key) {
  L.open = key;
  L.bar.querySelectorAll('[data-fl-drop]').forEach((d) => { d.hidden = d.getAttribute('data-fl-drop') !== key; });
  L.bar.querySelectorAll('[data-fl-open]').forEach((b) => b.setAttribute('aria-expanded', String(b.getAttribute('data-fl-open') === key)));
  const v = alertView(L.hist);
  if (key === 'alerts') { v.unread = 0; alertClear(v); paintAlerts(v); }
  if (key === 'help') flHelp(L);
}
function flBell(v, n) {
  const L = fundLayouts[v.hist ? 'hist' : 'live'];
  if (!L) return;
  const b = L.bar.querySelector('.fl-bell');
  b.querySelector('i').textContent = n;
  b.classList.toggle('unread', !!v.unread);
  b.setAttribute('aria-label', '提醒紀錄 ' + n + ' 則' + (v.unread ? '，' + v.unread + ' 則未讀' : ''));
}
function flHelp(L) {
  const meta = L.panel.querySelector('.cp-meta');
  const hint = L.panel.querySelector(':scope > p.hint');
  const esc = (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;');
  const nav = L.bar.querySelector('.fund-replay');
  const text = (sel) => { const e = nav && nav.querySelector(sel); return e ? e.textContent : ''; };
  const st = flowTrends[L.hist ? 'hist' : 'live'];
  const card = st && st.el.querySelector('.trend-card');
  let html = '<h3>時間軸</h3><p>' + esc([text('.fund-now strong'), text('.fund-now span')].filter(Boolean).join(' · ')) + '</p>'
    + '<p>' + esc(text('.fund-replay-note')) + '。◀ ▶ 每次移動一幀。</p>';
  if (card) {
    html += '<h3>' + esc(card.querySelector('.trend-title').textContent) + '</h3>';
    card.querySelectorAll('.trend-sub, .trend-picks em').forEach((e) => { html += '<p>' + (e.tagName === 'EM' && e.classList.contains('fl-quiet') ? 'T10 前 6 名於 ' : '') + esc(e.textContent) + '</p>'; });
    card.querySelectorAll('.trend-key').forEach((e) => { html += e.outerHTML; });
  }
  html += '<h3>資金列表</h3>' + (L.pools || '') + '<p>' + esc(meta && meta.textContent) + '</p>' + (L.legend || '');
  if (hint) html += '<h3>資金表說明</h3><p>' + esc(hint.textContent) + '</p>';
  if (L.helpHtml !== html) { L.help.innerHTML = html; L.helpHtml = html; }
}
// Draw into containers that outlive each redraw, so the sticky bar and gestures hold.
function flRender(hist, nav, list, pools, legend, patch) {
  const L = fundLayout(hist);
  if (L.bar.parentNode !== L.box) {
    L.box.replaceChildren(L.bar, L.body);
    L.list.replaceChildren();
    patch = false;
  }
  L.pools = pools; L.legend = legend;
  patchFundHtml(L.bar.firstElementChild, nav || '<div class="fund-replay">已封盤</div>', true);
  if (patch && L.list.firstChild) patchFundHtml(L.list, list, false);
  else L.list.innerHTML = list;
  flSync(L);
  flApply(L);
  fitFundNameColumn(L.list.querySelector('table.funds'));
  flFit(L);
  if (L.open === 'help') flHelp(L);
  return L;
}
function flMark(hist, horse) {
  const L = fundLayouts[hist ? 'hist' : 'live'];
  if (!L) return;
  L.list.querySelectorAll('tr.ml-focus').forEach((el) => el.classList.remove('ml-focus'));
  const row = horse != null && L.list.querySelector('tr[data-horse="' + horse + '"]');
  if (row) row.classList.add('ml-focus');
}
function flSelect(hist, horse) {
  const st = flowTrendState(hist);
  st.horse = horse == null ? null : String(horse);
  if (st.data && st.packed) showFlowTrend(st, st.packed);
  flMark(hist, st.horse);
}
// Chart and list share one selection: the same horse again clears it.
function flToggle(hist, horse, data, detailId, detail) {
  const st = flowTrendState(hist);
  const box = $(detailId || 'fundHorseDetail');
  if (st.horse != null && String(st.horse) === String(horse)) {
    flSelect(hist, null);
    if (box) { box.hidden = true; box.replaceChildren(); }
    return;
  }
  flSelect(hist, horse);
  if (detail) openFundHorse(horse, data, detailId);
  else if (box && !box.hidden) { box.hidden = true; box.replaceChildren(); }
}
function flCloseDetail(box) {
  if (!box || (box.id !== 'fundHorseDetail' && box.id !== 'histFundHorseDetail') || box.querySelector('.fl-close')) return;
  const b = document.createElement('button');
  b.type = 'button'; b.className = 'fl-close'; b.textContent = '×'; b.setAttribute('aria-label', '關閉馬匹明細');
  b.onclick = () => { box.hidden = true; box.replaceChildren(); };
  box.prepend(b);
}
if (flReady()) {
  const refit = () => Object.values(fundLayouts).forEach(flApply);
  window.addEventListener('resize', refit);
  if (FL_WIDE.addEventListener) FL_WIDE.addEventListener('change', refit);
  document.addEventListener('click', (ev) => {
    Object.values(fundLayouts).forEach((L) => { if (L.open && !ev.composedPath().includes(L.bar)) flOpen(L, ''); });
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape') return;
    Object.values(fundLayouts).forEach((L) => flOpen(L, ''));
    ['fundHorseDetail', 'histFundHorseDetail'].forEach((id) => { $(id).hidden = true; });
  });
  ['fundHorseDetail', 'histFundHorseDetail'].forEach((id) => {
    const box = $(id);
    new MutationObserver(() => { if (!box.hidden && box.firstChild) flCloseDetail(box); }).observe(box, { childList: true });
  });
}
"""
