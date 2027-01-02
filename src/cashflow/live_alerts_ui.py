"""Markup, style and script of the 異動提醒 popup and log, spliced into the page."""

CSS = r"""
  .alert-log { display: flex; flex-wrap: wrap; align-items: flex-start; gap: 0.3rem 0.5rem; max-width: 56rem; margin: 0.2rem 0 0.6rem; }
  .alert-log details { flex: 1 1 14rem; min-width: 0; margin: 0; }
  .alert-log summary { color: var(--text); font-size: 0.85rem; }
  .alert-unread { display: inline-block; margin-left: 0.4rem; padding: 0 0.4rem; border-radius: 999px; background: #c0392b; color: #fff; font-size: 0.72rem; }
  .alert-unread[hidden] { display: none; }
  .alert-mute { padding: 0.3rem 0.6rem; border: 1px solid var(--line); border-radius: 6px; background: #121b24; color: var(--muted); font: inherit; font-size: 0.78rem; cursor: pointer; }
  .alert-list { display: flex; flex-direction: column; gap: 0.3rem; max-height: 15rem; overflow-y: auto; margin-top: 0.2rem; padding-right: 2px; }
  .alert-list .empty { margin: 0; padding: 0.2rem 0; font-size: 0.8rem; }
  .alert-list button { flex: none; text-align: left; background: transparent; border: 1px solid var(--line); border-left: 4px solid var(--edge, #5b8def); color: var(--text); border-radius: 6px; padding: 0.35rem 0.55rem; cursor: pointer; font: inherit; font-size: 0.8rem; line-height: 1.45; }
  .alert-list button:hover { border-top-color: var(--focus); border-right-color: var(--focus); border-bottom-color: var(--focus); }
  .alert-list time { color: var(--muted); margin-right: 0.4rem; font-variant-numeric: tabular-nums; }
  .alert-list small { display: block; color: var(--muted); font-size: 0.75rem; }
  .alert-note { margin: 0.4rem 0 0; color: var(--muted); font-size: 0.72rem; }
  .alert-p0 { --edge: #d64533; } .alert-p1 { --edge: #e08a1e; } .alert-p2 { --edge: #4f9a4a; }
  #flowTrend, #histFlowTrend { position: relative; }
  .alert-pop { position: absolute; z-index: 30; left: 0; top: 0; box-sizing: border-box; display: flex; align-items: stretch; background: #1a222c; color: #f2f5f8; border-left: 6px solid var(--edge, #5b8def); border-radius: 8px 8px 6px 6px; box-shadow: 0 3px 10px rgba(0,0,0,0.25); opacity: 1; transition: opacity 300ms ease; }
  .alert-pop.fixed { position: fixed; top: 0.6rem; left: 50%; width: min(34rem, calc(100% - 1.2rem)); transform: translateX(-50%); z-index: 1000; border-radius: 8px; }
  .alert-pop.out { opacity: 0; }
  .alert-pop button { border: 0; background: none; color: inherit; font: inherit; cursor: pointer; }
  .alert-pop .alert-body { flex: 1; min-width: 0; align-self: center; text-align: left; padding: 0.5rem 0.4rem 0.5rem 0.8rem; font-size: 0.9rem; line-height: 1.4; }
  .alert-pop b { display: block; font-size: 1rem; }
  .alert-pop time { margin-left: 0.5rem; color: #a9b6c4; font-weight: 400; font-size: 0.78rem; }
  .alert-pop small { display: block; color: #c3cdd8; font-size: 0.8rem; }
  .alert-pop .alert-x { flex: 0 0 2.4rem; font-size: 1.2rem; color: #a9b6c4; }
  @media (max-width: 640px) {
    .alert-pop .alert-body { padding: 0.4rem 0.2rem 0.4rem 0.6rem; font-size: 0.82rem; line-height: 1.35; }
    .alert-pop b { font-size: 0.9rem; }
    .alert-pop small { font-size: 0.75rem; }
  }
  .alert-pop.tight .alert-body { padding-top: 0.25rem; padding-bottom: 0.25rem; font-size: 0.78rem; line-height: 1.3; }
  .alert-pop.tight b { font-size: 0.85rem; }
  .alert-pop.tight small { font-size: 0.72rem; }
  .alert-pop.bare small { display: none; }
"""

HTML = r"""      <div class="alert-log" id="liveAlerts">
        <details class="header-pool"><summary>提醒紀錄 <span class="alert-count"></span><span class="alert-unread" hidden></span></summary>
          <div class="alert-list"></div>
          <p class="alert-note">由表定開跑前 30 分鐘起計。金額按彩池和賠率估算，只描述資金變化，不計入綜合指數。</p>
        </details>
        <button type="button" class="alert-mute" aria-pressed="false">靜音</button>
      </div>
"""

JS = r"""
const ALERT_SHOW_MS = 5000, ALERT_FRESH_SEC = 15, ALERT_AWAY_MS = 45000, ALERT_QUEUE = 3;
const alertViews = {};
let alertMuted = false;
try { alertMuted = localStorage.getItem('cashflow.alertMuted') === '1'; } catch (e) {}
function alertEsc(s) { return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;'); }
function alertsReady() { return typeof document.addEventListener === 'function' && typeof document.createElement === 'function'; }
function alertView(hist) {
  const key = hist ? 'hist' : 'live';
  if (alertViews[key]) return alertViews[key];
  const el = $(hist ? 'histAlerts' : 'liveAlerts');
  const v = alertViews[key] = { hist: !!hist, el: el, fold: el.querySelector('details'), list: el.querySelector('.alert-list'),
    pop: document.createElement('div'), gen: 0 };
  v.pop.className = 'alert-pop';
  v.pop.setAttribute('role', 'status');
  // Only a moving pointer pauses, so a popup appearing under a resting cursor still fades.
  v.pop.onmousemove = (ev) => { if (ev.movementX || ev.movementY) alertPause(v); };
  v.pop.onmouseleave = () => alertResume(v);
  v.pop.addEventListener('touchstart', () => alertPause(v), { passive: true });
  v.pop.addEventListener('touchend', () => alertResume(v), { passive: true });
  v.pop.addEventListener('touchcancel', () => alertResume(v), { passive: true });
  v.pop.onclick = (ev) => {
    const cur = v.cur;
    if (!cur) return;
    const close = !!ev.target.closest('.alert-x');
    alertHide(v);
    if (close) return;
    if (cur.missed) { alertOpenLog(v); return; }
    alertFocus(v, cur.horses[0], true);
  };
  v.list.onclick = (ev) => {
    const btn = ev.target.closest('[data-alert]');
    const a = btn && v.alerts.find((x) => x.id === btn.getAttribute('data-alert'));
    if (a) alertJump(v, a);
  };
  v.fold.addEventListener('toggle', () => { if (v.fold.open) { v.unread = 0; paintAlerts(v); } });
  el.querySelector('.alert-mute').onclick = () => {
    alertMuted = !alertMuted;
    try { localStorage.setItem('cashflow.alertMuted', alertMuted ? '1' : '0'); } catch (e) {}
    Object.values(alertViews).forEach((x) => { if (alertMuted) alertClear(x); paintAlerts(x); });
  };
  alertReset(v);
  return v;
}
function alertReset(v) {
  alertClear(v);
  clearTimeout(v.retry);
  Object.assign(v, { gen: v.gen + 1, race: null, data: null, alerts: [], loaded: false, busy: false, failed: false, want: '', got: '',
    seen: new Set(), lastSync: 0, catchUp: true, unread: 0, step: null, cut: null, wasReplay: false, shown: '' });
  v.el.hidden = true;
  paintAlerts(v);
}
function resetAlerts(hist) { if (alertsReady()) alertReset(alertView(hist)); }
// One alert as known at ``cut`` (epoch seconds), or in full.
function alertAt(a, cut) {
  const extras = cut == null ? a.extras : a.extras.filter((e) => e.t <= cut);
  const joined = extras.filter((e) => e.join);
  const horses = a.horses.slice(0, 1).concat(joined.map((e) => e.horse));
  return { id: a.id, kind: a.kind, at: a.at, t: a.t, horses: horses,
    priority: Math.min.apply(null, [a.first_priority].concat(extras.map((e) => e.priority))),
    title: joined.length ? horses.join('、') + ' 號' + a.group : a.title,
    text: joined.length ? [a.brief].concat(joined.map((e) => e.brief)).join('，') : a.text,
    more: extras.filter((e) => !e.join).map((e) => e.title + '：' + e.text) };
}
function alertSeenKey(v) { return 'cashflow.alertsSeen.' + v.race; }
function alertRemember(v) {
  try { sessionStorage.setItem(alertSeenKey(v), JSON.stringify(Array.from(v.seen))); } catch (e) {}
}
function alertRecall(v) {
  try { return JSON.parse(sessionStorage.getItem(alertSeenKey(v)) || 'null'); } catch (e) { return null; }
}
function syncAlerts(data, hist) {
  if (!alertsReady()) return;
  const v = alertView(hist);
  if (!data || data.scene_num == null || (!(data.rows || []).length && !data.replay)) { if (v.race !== null) alertReset(v); return; }
  const race = data.date_id + ':' + data.scene_num;
  if (race !== v.race) { alertReset(v); v.race = race; }
  v.el.hidden = false;
  v.data = data;
  const replay = !!(data.replay && data.replay_at);
  const cut = replay ? Date.parse(data.replay_at) / 1000 : null;
  const step = v.step;
  v.step = null;
  const before = v.cut;
  v.cut = cut;
  if (cut !== before) {
    if (step && step.race === race && before != null && (cut == null || cut > before)) {
      if (v.loaded) alertStep(v, before, cut);
    } else if (replay || v.wasReplay) {
      alertClear(v);
      if (!replay) v.catchUp = true;
    }
  }
  v.wasReplay = replay;
  if (!replay) {
    const now = Date.now();
    if (v.lastSync && now - v.lastSync > ALERT_AWAY_MS) v.catchUp = true;
    v.lastSync = now;
  }
  v.want = data.sealed ? 'sealed' : replay && v.got ? v.got : (data.as_of || 'live');
  paintAlerts(v);
  if (v.want !== v.got) loadAlerts(v);
}
async function loadAlerts(v) {
  if (v.busy || !v.data) return;
  v.busy = true;
  const gen = v.gen, want = v.want, data = v.data;
  try {
    let url = '/api/alerts?scene=' + encodeURIComponent(data.scene_num);
    if (data.date_id != null) url += '&date_id=' + encodeURIComponent(data.date_id);
    const res = await fetch(url);
    if (!res.ok) throw new Error(res.statusText);
    const body = await res.json();
    if (gen !== v.gen) return;
    v.got = want; v.failed = false;
    takeAlerts(v, body);
  } catch (e) {
    if (gen !== v.gen) return;
    v.failed = true;
    clearTimeout(v.retry);
    v.retry = setTimeout(() => { if (gen === v.gen) loadAlerts(v); }, 8000);
    paintAlerts(v);
    return;
  } finally { if (gen === v.gen) v.busy = false; }
  if (v.want !== v.got) loadAlerts(v);
}
// Things that may pop up: each alert, and later higher-priority signals folded into one.
function alertEvents(list) {
  const out = [];
  list.forEach((a) => {
    out.push({ key: a.id, t: a.t, pop: a.pop, host: a.id, view: () => alertAt(a, null) });
    a.extras.forEach((e) => {
      if (e.upgrade) out.push({ key: a.id + '+' + e.at + e.kind, t: e.t, pop: true, host: a.id, up: true,
        view: () => ({ id: a.id, kind: e.kind, at: e.at, t: e.t, horses: [e.horse], priority: e.priority, title: e.title, text: e.text, more: [] }) });
    });
  });
  return out.sort((x, y) => x.t - y.t);
}
function takeAlerts(v, body) {
  const first = !v.loaded;
  v.alerts = body.alerts || [];
  v.loaded = true;
  if (!v.hist) {
    const events = alertEvents(v.alerts);
    const recalled = first ? alertRecall(v) : null;
    if (recalled) recalled.forEach((k) => v.seen.add(k));
    const fresh = events.filter((e) => !v.seen.has(e.key));
    events.forEach((e) => v.seen.add(e.key));
    if (fresh.length || first) alertRemember(v);
    const live = !body.sealed && !v.data.sealed;
    if (live && v.cut == null && !document.hidden) {
      const clock = body.now || Date.now() / 1000;
      if (first || v.catchUp) {
        const recent = fresh.filter((e) => e.pop && clock - e.t <= ALERT_FRESH_SEC);
        const pick = recent[recent.length - 1];
        const missed = (first && !recalled) ? [] : fresh.filter((e) => e !== pick && !(pick && e.host === pick.host));
        const n = new Set(missed.map((e) => e.host)).size;
        if (n) {
          alertMiss(v, n);
          alertPush(v, { id: 'missed', missed: true, priority: 2, horses: [], title: '你離開期間有 ' + n + ' 則提醒', text: '點擊查看提醒紀錄', more: [] });
        }
        if (pick) alertPush(v, pick.view());
      } else {
        fresh.forEach((e) => { if (e.pop) alertPush(v, e.view(), e.up); else alertMiss(v, 1); });
      }
      v.catchUp = false;
    } else if (live && document.hidden) {
      fresh.forEach((e) => v.seen.delete(e.key));
      v.catchUp = true;
    } else if (!live && v.wasLive) {
      v.queue = [];
    }
    v.wasLive = live;
    if (v.cur && !v.cur.missed && !v.cur.up && v.cut == null) {
      const a = v.alerts.find((x) => x.id === v.cur.id);
      if (a) { Object.assign(v.cur, alertAt(a, null)); paintAlertPop(v); }
    }
  }
  paintAlerts(v);
}
function alertMiss(v, n) { if (!v.fold.open) v.unread += n; }
// Called just before the timeline moves one frame forward.
function alertStepping(hist) {
  if (!alertsReady()) return;
  const v = alertView(hist);
  if (v.race !== null && v.cut != null) v.step = { race: v.race };
}
function alertStep(v, from, to) {
  const upto = v.alerts.filter((a) => a.t <= (to == null ? Infinity : to));
  alertEvents(upto).forEach((e) => {
    if (e.t <= from || (to != null && e.t > to) || !e.pop) return;
    const a = upto.find((x) => x.id === e.host);
    alertPush(v, e.up ? e.view() : alertAt(a, to), e.up);
  });
}
function alertPush(v, item, up) {
  if (alertMuted) return;
  item = Object.assign({}, item, { up: !!up, queued: Date.now() });
  if (v.cur && up && v.cur.id === item.id) { alertShow(v, item); return; }
  const same = v.queue.findIndex((q) => q.id === item.id);
  if (same >= 0) v.queue.splice(same, 1);
  if (!v.cur || item.priority === 0) { alertShow(v, item); return; }
  v.queue.push(item);
  v.queue.sort((x, y) => x.priority - y.priority || x.queued - y.queued);
  while (v.queue.length > ALERT_QUEUE) { const drop = v.queue.pop(); if (!drop.missed && v.cut == null) alertMiss(v, 1); }
  alertPreempt(v);
}
function alertPreempt(v) {
  clearTimeout(v.pre);
  const next = v.queue[0];
  if (!v.cur || !next || v.paused || next.priority !== 1 || v.cur.priority < 2) return;
  const wait = 2000 - (Date.now() - v.cur.since);
  if (wait <= 0) alertNext(v); else v.pre = setTimeout(() => alertPreempt(v), wait);
}
function alertNext(v) {
  alertHide(v, true);
  while (v.queue.length) {
    const item = v.queue.shift();
    const limit = item.priority <= 1 ? 30000 : 20000;
    if (Date.now() - item.queued <= limit) { alertShow(v, item); return; }
    if (!item.missed && v.cut == null) { alertMiss(v, 1); paintAlerts(v); }
  }
}
function alertShow(v, item) {
  clearTimeout(v.timer); clearTimeout(v.fade);
  v.cur = Object.assign({}, item, { since: Date.now() });
  v.left = ALERT_SHOW_MS; v.paused = false;
  v.pop.className = 'alert-pop alert-p' + item.priority;
  paintAlertPop(v);
  alertPlace(v, true);
  alertArm(v);
  alertPreempt(v);
}
function paintAlertPop(v) {
  const c = v.cur;
  const html = '<button type="button" class="alert-body"><b>' + alertEsc(c.title) + (c.at ? '<time>' + shortTime(c.at) + '</time>' : '') + '</b>'
    + alertEsc(c.text) + c.more.slice(0, 2).map((m) => '<small>' + alertEsc(m) + '</small>').join('') + '</button>'
    + '<button type="button" class="alert-x" aria-label="關閉提醒">×</button>';
  if (v.popHtml !== html) { v.pop.innerHTML = html; v.popHtml = html; if (v.pop.isConnected) alertPlace(v); }
}
// The popup covers the title and notes at the top of the chart card and stops above the T10 picks.
function alertPlace(v, choose) {
  if (!v.cur) return;
  const st = flowTrends[v.hist ? 'hist' : 'live'];
  const host = st && st.el;
  if (!host || !host.isConnected) { v.pop.remove(); return; }
  const card = host.querySelector('.trend-card');
  const box = host.getBoundingClientRect();
  const c = card ? card.getBoundingClientRect() : box;
  const below = card && card.querySelector('.trend-picks, .trend-grid');
  const room = below ? below.getBoundingClientRect().top - c.top - 4 : c.height;
  if (choose) {
    const y = c.top;
    v.pop.classList.toggle('fixed', !!host.offsetParent && (y + room < 20 || y > window.innerHeight - 60));
  }
  if (host.lastChild !== v.pop) host.appendChild(v.pop);
  const s = v.pop.style;
  v.pop.classList.remove('tight', 'bare');
  s.minHeight = ''; s.top = ''; s.left = ''; s.width = '';
  if (v.pop.classList.contains('fixed')) return;
  s.left = (c.left - box.left) + 'px';
  s.width = c.width + 'px';
  if (!below || !room) return;
  if (v.pop.offsetHeight > room) v.pop.classList.add('tight');
  if (v.pop.offsetHeight > room) v.pop.classList.add('bare');
  // Still too tall for a short header: grow upward, away from the picks and bars.
  const over = Math.max(0, v.pop.offsetHeight - room);
  s.top = (c.top - box.top - over) + 'px';
  s.minHeight = room + 'px';
}
function alertArm(v) {
  clearTimeout(v.timer);
  v.armed = Date.now();
  v.timer = setTimeout(() => {
    v.pop.classList.add('out');
    v.fade = setTimeout(() => alertNext(v), 300);
  }, v.left);
}
function alertPause(v) {
  if (!v.cur || v.paused) return;
  v.paused = true;
  clearTimeout(v.timer); clearTimeout(v.fade); clearTimeout(v.pre);
  v.pop.classList.remove('out');
  v.left = Math.max(1500, v.left - (Date.now() - v.armed));
}
function alertResume(v) {
  if (!v.cur || !v.paused) return;
  v.paused = false;
  alertArm(v); alertPreempt(v);
}
function alertHide(v, quiet) {
  clearTimeout(v.timer); clearTimeout(v.fade); clearTimeout(v.pre);
  v.cur = null; v.paused = false;
  v.pop.remove();
  if (!quiet) alertNext(v);
}
function alertClear(v) { v.queue = []; alertHide(v, true); }
function alertOpenLog(v) {
  v.fold.open = true; v.unread = 0; paintAlerts(v);
  v.el.scrollIntoView({ block: 'nearest' });
}
function alertFocus(v, horse, scroll) {
  if (horse == null) return;
  const st = flowTrends[v.hist ? 'hist' : 'live'];
  const col = st && st.packed && st.el.querySelector('.trend-col[data-trend-horse="' + horse + '"]');
  if (!col) { jumpToMoneyHorse(horse, v.hist); return; }
  st.horse = String(horse);
  showFlowTrend(st, st.packed);
  const box = $(v.hist ? 'histMoneyListBoard' : 'moneyListBoard');
  box.querySelectorAll('tr.ml-focus').forEach((el) => el.classList.remove('ml-focus'));
  const row = box.querySelector('tr[data-horse="' + horse + '"]');
  if (row) row.classList.add('ml-focus');
  if (scroll) st.el.scrollIntoView({ block: 'nearest' });
}
async function alertJump(v, a) {
  const nav = fundTimelineState(v.hist);
  const frames = (v.data && v.data.timeline && v.data.timeline.frames) || [];
  if (frames.length && nav.go) {
    let idx = frames.findIndex((f) => Date.parse(f) / 1000 >= a.t - 0.001);
    if (idx < 0) idx = frames.length - 1;
    const gen = v.gen;
    await nav.go(idx, null);
    for (let i = 0; i < 100 && (nav.busy || (flowTrends[v.hist ? 'hist' : 'live'] || {}).busy); i++) await new Promise((r) => setTimeout(r, 100));
    if (gen !== v.gen) return;
  }
  alertFocus(v, a.horses[0], false);
}
function paintAlerts(v) {
  const mute = v.el.querySelector('.alert-mute');
  mute.textContent = alertMuted ? '已靜音' : '靜音';
  mute.setAttribute('aria-pressed', String(alertMuted));
  mute.title = alertMuted ? '恢復彈出提醒' : '停止彈出提醒，紀錄照常保留';
  const list = v.alerts.filter((a) => v.cut == null || a.t <= v.cut + 0.001);
  v.el.querySelector('.alert-count').textContent = v.loaded ? '（' + list.length + '）' : '';
  const badge = v.el.querySelector('.alert-unread');
  badge.hidden = !v.unread;
  badge.textContent = v.unread ? v.unread + ' 則未讀' : '';
  let html;
  if (!v.loaded) html = '<p class="empty">' + (v.failed ? '提醒載入失敗，稍後重試' : '載入中…') + '</p>';
  else if (!list.length) html = '<p class="empty">' + (v.cut != null ? '到這一刻還沒有提醒' : '暫無提醒') + '</p>';
  else html = list.slice().reverse().map((raw) => {
    const a = alertAt(raw, v.cut == null ? null : v.cut + 0.001);
    return '<button type="button" class="alert-p' + a.priority + '" data-alert="' + alertEsc(a.id) + '"><time>' + shortTime(a.at) + '</time><b>'
      + alertEsc(a.title) + '</b>　' + alertEsc(a.text) + a.more.map((m) => '<small>＋ ' + alertEsc(m) + '</small>').join('') + '</button>';
  }).join('');
  if (v.loaded && v.failed) html = '<p class="empty">提醒更新失敗，稍後重試</p>' + html;
  if (html !== v.shown) { v.list.innerHTML = html; v.shown = html; }
}
if (alertsReady()) document.addEventListener('visibilitychange', () => {
  const v = alertViews.live;
  if (!v || v.race === null) return;
  if (document.hidden) { v.catchUp = true; alertClear(v); return; }
  if (v.loaded && v.cut == null && !v.data.sealed) { v.got = ''; loadAlerts(v); }
});
"""
