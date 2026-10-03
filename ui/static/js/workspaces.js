// Workspaces: one camera's live video with each employee's desk outline coloured by its state (at desk / phone /
// sleeping / away), a desk table with today's totals, and a shift timeline per desk. Desks are "desk" zones drawn on
// the camera picture (zone_editor.js, mode 'desk'); the backend decides every state (app/workspaces/tracker.py) -
// the browser only draws. Totals count working hours from the shift schedule, breaks excluded.
import {$, $$, api, esc, icon, live, toast, fmtDur} from './core.js';
import {Player} from './live.js';
import {openZoneEditor} from './zone_editor.js';

const STATE = {
  working: {col: '#5fd4a8', text: 'At desk'},
  phone: {col: '#ffb020', text: 'Phone'},
  sleeping: {col: '#9b6bff', text: 'Sleeping'},
  away: {col: '#ff4d4f', text: 'Away'},
  unknown: {col: '#8c8c8c', text: 'No data'},
};
const pref = (k, d) => { try { return localStorage.getItem('nm.ws.' + k) ?? d; } catch { return d; } };
const setPref = (k, v) => { try { localStorage.setItem('nm.ws.' + k, v); } catch {} };

let gen = 0, root = null, data = null, cam = null, day = '', player = null, unsub = null, poll = null, raf = 0;
const torsoSeen = new Map();       // track id -> [points, time]; pose runs every 2nd frame, keep the last for display
let sel = null, filter = pref('filter', 'all'), sortBy = pref('sort', 'name');
let tlZoom = 1, tlScroll = null, tlDrag = null;                 // timeline: 1 = whole shift; scrollLeft kept across refreshes
const ZOOMS = [1, 1.5, 2, 3, 4, 6, 9, 12, 18, 24, 36];
let tracks = [], trackT = 0, skew = 0, showPeople = pref('people', '1') === '1', hover = null, loading = false;

const today = () => new Date().toLocaleDateString('en-CA', {timeZone: 'Asia/Tashkent'});
const hhmm = t => new Date(t * 1000).toLocaleTimeString('en-GB', {timeZone: 'Asia/Tashkent', hour: '2-digit', minute: '2-digit'});
const dur = s => s == null ? '–' : s < 60 ? `${Math.round(s)} s` : fmtDur(s);
const pct = v => v == null ? '–' : `${Math.round(v * 100)}%`;
const isToday = () => !day || day === today();

export async function mount(el) {
  root = el; gen++;
  cam = pref('cam', '');
  day = '';
  el.innerHTML = `
    <div class="ws">
      <div class="toolbar ws-bar">
        <label class="ws-field">Camera <select class="input sm" id="ws-cam"></select></label>
        <label class="ws-field">Day <input class="input sm" type="date" id="ws-day" max="${today()}" value="${today()}"></label>
        <button class="btn sm" id="ws-people" aria-pressed="${showPeople}" title="Show the detected people and the torso points that decide their desk">${icon('person', 'sm')}People</button>
        <div style="flex:1"></div>
        <span class="faint ws-rule" id="ws-rule"></span>
        <button class="btn sm primary" id="ws-edit" hidden>${icon('scan', 'sm')}Edit workspaces</button>
      </div>
      <div class="ws-main">
        <article class="cam ws-cam">
          <div class="stage" id="ws-stage">
            <video muted playsinline autoplay disablepictureinpicture aria-label="Live video"></video>
            <canvas aria-hidden="true"></canvas>
            <div class="veil" id="ws-veil">${icon('refresh')}<span>Connecting to video…</span></div>
          </div>
          <div class="cam-f"><span>People <b id="ws-n">–</b></span><span class="faint" id="ws-stale"></span>
            <span class="spacer"></span><span id="ws-legend" class="ws-legend">${Object.entries(STATE).map(([k, s]) =>
              `<span><i style="background:${s.col}"></i>${s.text}</span>`).join('')}</span></div>
        </article>
        <section class="panel ws-side" aria-label="Workspaces">
          <div class="ws-side-h"><h2>Workspaces</h2>
            <select class="input sm ws-sort" id="ws-sort" aria-label="Sort workspaces">
              <option value="name">By name</option><option value="state">By state</option><option value="use">By use</option></select></div>
          <div class="faint ws-shift" id="ws-shift"></div>
          <div class="ws-sum" id="ws-sum" role="group" aria-label="Filter by state"></div>
          <div class="ws-list" id="ws-table"></div>
        </section>
      </div>
      <section class="panel ws-tl-wrap" aria-label="Timeline">
        <div class="ws-side-h"><h2>Timeline</h2><span class="faint" id="ws-tl-note"></span>
          <div class="ws-zoom" role="group" aria-label="Timeline zoom">
            <button class="btn sm icon-only ghost" id="ws-zout" title="Zoom out (−)" aria-label="Zoom out">−</button>
            <span class="mono ws-zlabel" id="ws-zlabel"></span>
            <button class="btn sm icon-only ghost" id="ws-zin" title="Zoom in (+). Ctrl + mouse wheel zooms at the pointer" aria-label="Zoom in">+</button>
            <button class="btn sm ghost" id="ws-zfit" title="Show the whole shift">Fit</button>
            <button class="btn sm ghost" id="ws-znow" title="Jump to the current time">Now</button>
          </div></div>
        <div id="ws-tl"></div>
      </section>
    </div>`;
  $('#ws-cam', el).addEventListener('change', e => { cam = e.target.value; setPref('cam', cam); restartVideo(); load(); });
  $('#ws-day', el).addEventListener('change', e => { day = e.target.value === today() ? '' : e.target.value; load(); });
  $('#ws-people', el).addEventListener('click', e => { showPeople = !showPeople; setPref('people', showPeople ? '1' : '0'); e.currentTarget.setAttribute('aria-pressed', showPeople); draw(); });
  $('#ws-edit', el).addEventListener('click', edit);
  $('#ws-sort', el).value = sortBy;
  $('#ws-sort', el).addEventListener('change', e => { sortBy = e.target.value; setPref('sort', sortBy); renderTable(); });
  $('#ws-zin', el).addEventListener('click', () => zoomTo(nextZoom(1)));
  $('#ws-zout', el).addEventListener('click', () => zoomTo(nextZoom(-1)));
  $('#ws-zfit', el).addEventListener('click', () => zoomTo(1));
  $('#ws-znow', el).addEventListener('click', () => { if (tlZoom === 1) zoomTo(6, nowFrac()); else centreOn(nowFrac()); });
  $('#ws-stage', el).addEventListener('click', () => { if (hover) select(hover === sel ? null : hover); });
  const cv = $('#ws-stage canvas', el);
  const syncHover = h => {                                  // video hover -> card + timeline row highlight
    if (h === hover) return;
    hover = h; cv.style.cursor = hover ? 'pointer' : '';
    $$('.ws-card', root).forEach(c => c.classList.toggle('hl', c.dataset.desk === hover)); markTimeline(); draw();
  };
  $('#ws-stage', el).addEventListener('mousemove', ev => syncHover(hitDesk(ev)));
  $('#ws-stage', el).addEventListener('mouseleave', () => syncHover(null));
  unsub = live.on(onMsg);
  document.addEventListener('visibilitychange', onVis);
  await load();
  if (root && !player) restartVideo();
  poll = setInterval(() => { if (!document.hidden && isToday()) load(); }, 3000);
  const loop = () => { draw(); raf = requestAnimationFrame(loop); };
  raf = requestAnimationFrame(loop);
}

export function unmount() {
  clearInterval(poll); cancelAnimationFrame(raf);
  if (unsub) unsub();
  if (player) player.stop();
  document.removeEventListener('visibilitychange', onVis);
  player = null; root = null; data = null; gen++;
}

function onVis() { if (!player) return; if (document.hidden) player.stop(); else player.start(); }

function restartVideo() {
  if (!root || !cam) return;
  if (player) player.stop();
  const video = $('#ws-stage video', root), veil = $('#ws-veil', root);
  player = new Player(cam, video, (s, why) => {
    veil.hidden = s === 'live';
    veil.querySelector('span').textContent = s === 'live' ? '' : (why || (s === 'offline' ? 'Video unavailable' : 'Connecting to video…'));
  });
  if (!document.hidden) player.start();
}

async function load() {
  if (loading || !root) return;
  loading = true;
  const g = gen;
  try {
    const q = new URLSearchParams({camera: cam || '', ...(day ? {date: day} : {})});
    const d = await api(`/api/workspaces?${q}`);
    if (!root || g !== gen) return;                       // the page was left or re-mounted meanwhile
    const camChanged = cam !== d.camera;
    data = d; cam = d.camera; skew = d.now - Date.now() / 1000;
    const sel = $('#ws-cam', root);
    if (sel.options.length !== d.cameras.length) sel.innerHTML = d.cameras.map(c => `<option>${esc(c)}</option>`).join('');
    sel.value = cam;
    sel.closest('.ws-field').hidden = d.cameras.length < 2;          // one workspace camera: no picker
    if (camChanged) restartVideo();
    $('#ws-edit', root).hidden = !d.can_edit;
    $('#ws-rule', root).textContent = `At desk after ${d.rules.present_s} s · away after ${Math.round(d.rules.away_s)} s`;
    $('#ws-shift', root).textContent = d.work.length
      ? `${d.date} · working hours ${d.work.map(([a, b]) => `${hhmm(a)}–${hhmm(b)}`).join(', ')}${d.breaks.length ? ` · breaks ${d.breaks.map(([a, b]) => `${hhmm(a)}–${hhmm(b)}`).join(', ')}` : ''}`
      : `${d.date} · no shift scheduled`;
    renderTable(); renderTimeline();
  } catch (e) {
    const t = root && g === gen && $('#ws-table', root);
    if (t) t.innerHTML = `<div class="ws-empty">${icon('warn')}<b>Workspaces unavailable</b><span class="faint">${esc(e.message)}</span></div>`;
  } finally { loading = false; }
}

// ------------------------------------------------------------------ table
function labelOf(dk) {
  if (!isToday()) return null;
  return dk.live ? dk.live.label : 'unknown';
}

const ORDER = {phone: 0, sleeping: 1, working: 2, away: 3, unknown: 4};
const FILTERS = [['all', 'All'], ['working', 'At desk'], ['phone', 'Phone'], ['sleeping', 'Sleeping'], ['away', 'Away']];

function select(id) {
  sel = id; renderTable(); markTimeline(true); draw();
}

function renderTable() {
  const el = $('#ws-table', root), sum = $('#ws-sum', root);
  if (!data.desks.length) {
    sum.innerHTML = '';
    el.innerHTML = `<div class="ws-empty">${icon('scan')}<b>No workspaces on ${esc(cam)} yet</b>
      <span class="faint">${data.can_edit ? 'Use <b>Edit workspaces</b> to draw an outline around each employee’s desk and chair.' : 'An administrator can draw the workspaces.'}</span></div>`;
    return;
  }
  const now = Date.now() / 1000 + skew, live = isToday();
  // summary chips double as filters (live states only make sense today)
  const count = k => data.desks.filter(dk => labelOf(dk) === k).length;
  const uses = data.desks.map(dk => dk.totals && dk.totals.utilisation).filter(v => v != null);
  const avg = uses.length ? uses.reduce((a, b) => a + b, 0) / uses.length : null;
  if (!live && filter !== 'all') filter = 'all';
  sum.innerHTML = (live ? FILTERS.map(([k, t]) => {
    const n = k === 'all' ? data.desks.length : count(k), col = k === 'all' ? 'var(--text-2)' : STATE[k].col;
    return `<button class="ws-chip" data-f="${k}" aria-pressed="${filter === k}" ${n || k === 'all' || filter === k ? '' : 'disabled'}>
      <i style="background:${col}"></i><b>${n}</b><span>${t}</span></button>`;
  }).join('') : '') + `<span class="ws-avg" title="Average use: present ÷ (present + away), working hours only">Avg use <b>${pct(avg)}</b></span>`;
  $$('[data-f]', sum).forEach(b => b.addEventListener('click', () => {
    filter = filter === b.dataset.f ? 'all' : b.dataset.f; setPref('filter', filter); renderTable();
  }));
  let list = data.desks.filter(dk => filter === 'all' || labelOf(dk) === filter);
  const nm = (a, b) => a.name.localeCompare(b.name, undefined, {numeric: true});
  list = list.slice().sort(sortBy === 'use' ? (a, b) => ((b.totals || {}).utilisation ?? -1) - ((a.totals || {}).utilisation ?? -1) || nm(a, b)
    : sortBy === 'state' ? (a, b) => (ORDER[labelOf(a)] ?? 9) - (ORDER[labelOf(b)] ?? 9) || nm(a, b) : nm);
  el.innerHTML = list.length ? list.map(dk => {
    const L = live ? labelOf(dk) : null, st = STATE[L] || STATE.unknown, t = dk.totals || {};
    const parts = [['working', t.working], ['phone', t.phone], ['sleeping', t.sleeping], ['away', t.away]].filter(([, v]) => v > 0);
    const total = parts.reduce((a, [, v]) => a + v, 0);
    const since = live && dk.live && L !== 'unknown' ? `<span class="faint">for ${dur(now - dk.live.since)}</span>` : '';
    return `<button class="ws-card${sel === dk.id ? ' sel' : ''}${hover === dk.id ? ' hl' : ''}" data-desk="${esc(dk.id)}"
        style="--st:${live ? st.col : 'var(--border-strong)'}" aria-pressed="${sel === dk.id}">
      <div class="ws-card-h"><span class="ws-card-n">${esc(dk.name)}${dk.enabled ? '' : ' <span class="faint">(off)</span>'}</span>
        ${live ? `<span class="ws-pill" style="color:${st.col}">${st.text}</span>` : ''}${since}</div>
      <div class="ws-split" title="Today, working hours">${total ? parts.map(([k, v]) =>
        `<i style="flex:${v};background:${STATE[k].col}" title="${STATE[k].text} ${dur(v)}"></i>`).join('') : '<i class="none"></i>'}</div>
      <div class="ws-card-f"><span>Present <b class="mono">${dur(t.present)}</b></span><span>Away <b class="mono">${dur(t.away)}</b></span>
        ${t.phone ? `<span>Phone <b class="mono">${dur(t.phone)}</b></span>` : ''}${t.sleeping ? `<span>Sleeping <b class="mono">${dur(t.sleeping)}</b></span>` : ''}
        <span class="ws-use" title="Use: present ÷ (present + away)">${pct(t.utilisation)}</span></div>
    </button>`;
  }).join('') : `<div class="faint ws-none">No workspace is “${esc((FILTERS.find(f => f[0] === filter) || ['', ''])[1])}” right now.</div>`;
  $$('.ws-card', el).forEach(c => {
    c.addEventListener('mouseenter', () => { hover = c.dataset.desk; markTimeline(); draw(); });
    c.addEventListener('mouseleave', () => { hover = null; markTimeline(); draw(); });
    c.addEventListener('click', () => select(sel === c.dataset.desk ? null : c.dataset.desk));
  });
}

// ------------------------------------------------------------------ timeline (zoomable)
const span = () => [Math.min(...data.work.map(w => w[0])), Math.max(...data.work.map(w => w[1]))];
const nowFrac = () => { if (!data || !data.work.length) return 0.5; const [t0, t1] = span(); return (data.now - t0) / (t1 - t0); };
function nextZoom(dir) {
  let i = ZOOMS.findIndex(z => z >= tlZoom - 1e-6);
  if (i < 0) i = ZOOMS.length - 1;
  return ZOOMS[Math.max(0, Math.min(ZOOMS.length - 1, i + dir))];
}
function viewport() { return root && $('.ws-tl-scroll', root); }
function zoomTo(z, frac) {                                  // keep the time at `frac` (default: the view centre) in view
  const vp = viewport();
  const at = frac ?? (vp ? (vp.scrollLeft + vp.clientWidth / 2) / vp.scrollWidth : 0.5);
  tlZoom = Math.max(1, Math.min(ZOOMS[ZOOMS.length - 1], z));
  renderTimeline();
  centreOn(at);
}
function centreOn(frac) { const vp = viewport(); if (vp) { vp.scrollLeft = frac * vp.scrollWidth - vp.clientWidth / 2; tlScroll = vp.scrollLeft; } }

function tickStep(pxPerHour) {                              // minutes between labels, at least ~64 px apart
  return [5, 10, 15, 30, 60, 120, 180, 240, 360].find(m => pxPerHour * m / 60 >= 64) || 720;
}

function markTimeline(scroll) {
  if (!root) return;
  $$('[data-tl]', root).forEach(r => {
    r.classList.toggle('sel', r.dataset.tl === sel);
    r.classList.toggle('hl', r.dataset.tl === hover);
  });
  if (scroll && sel) { const r = $(`.ws-tl-names [data-tl="${CSS.escape(sel)}"]`, root); if (r) r.scrollIntoView({block: 'nearest'}); }
}

function renderTimeline() {
  const el = $('#ws-tl', root), zl = $('#ws-zlabel', root);
  if (!data.work.length || !data.desks.length) {
    el.innerHTML = '<div class="faint">Nothing to show for this day.</div>'; $('#ws-tl-note', root).textContent = '';
    $$('.ws-zoom button', root).forEach(b => { b.disabled = true; }); zl.textContent = ''; return;
  }
  const old = viewport(); if (old) tlScroll = old.scrollLeft;
  const [t0, t1] = span(), total = t1 - t0;
  const pos = t => `${((Math.min(Math.max(t, t0), t1) - t0) / total * 100).toFixed(4)}%`;
  const wid = (a, b) => `${((Math.min(b, t1) - Math.max(a, t0)) / total * 100).toFixed(4)}%`;
  const vpW = Math.max(240, (el.clientWidth || 600) - 150), pxPerHour = vpW * tlZoom / (total / 3600);
  const step = tickStep(pxPerHour) * 60, ticks = [];
  for (let h = Math.ceil(t0 / step) * step; h <= t1; h += step) ticks.push(h);
  const shown = total / tlZoom;
  zl.textContent = shown >= 3600 ? `${+(shown / 3600).toFixed(shown >= 36000 ? 0 : 1)} h` : `${Math.round(shown / 60)} min`;
  $('#ws-zin', root).disabled = tlZoom >= ZOOMS[ZOOMS.length - 1];
  $('#ws-zout', root).disabled = $('#ws-zfit', root).disabled = tlZoom <= 1;
  $('#ws-znow', root).disabled = !(isToday() && data.now > t0 && data.now < t1);
  const now = data.now;
  const shade = data.breaks.map(([a, b]) => `<i class="ws-brk" style="left:${pos(a)};width:${wid(a, b)}" title="Break ${hhmm(a)}–${hhmm(b)}"></i>`).join('');
  const nowMark = now > t0 && now < t1 && isToday() ? `<i class="ws-now" style="left:${pos(now)}"></i>` : '';
  $('#ws-tl-note', root).textContent = 'Ctrl + wheel to zoom, drag to move. Grey = no data.';
  el.innerHTML = `<div class="ws-tl2">
    <div class="ws-tl-names"><div class="ws-tl-axisgap"></div>
      ${data.desks.map(dk => `<button class="ws-tl-name" data-tl="${esc(dk.id)}" title="${esc(dk.name)}">${esc(dk.name)}</button>`).join('')}</div>
    <div class="ws-tl-scroll${tlZoom > 1 ? ' pan' : ''}" tabindex="0" aria-label="Timeline. Plus and minus keys zoom, 0 shows the whole shift">
      <div class="ws-tl-inner" style="width:${(tlZoom * 100).toFixed(2)}%">
        <div class="ws-grid">${ticks.map(h => `<i style="left:${pos(h)}"></i>`).join('')}</div>
        <div class="ws-tl-axis">${ticks.map(h => `<span class="ws-tick" style="left:${pos(h)}">${hhmm(h)}</span>`).join('')}</div>
        ${data.desks.map(dk => {
          const segs = data.segments.filter(s => s.desk_id === dk.id && s.end > t0 && s.start < t1);
          return `<div class="ws-track" data-tl="${esc(dk.id)}">${shade}${segs.map(s => `<i class="ws-seg" style="left:${pos(s.start)};width:${wid(s.start, s.end)};background:${(STATE[s.label] || STATE.unknown).col}"
            title="${esc(dk.name)} · ${esc((STATE[s.label] || STATE.unknown).text)} ${hhmm(s.start)}–${s.open ? 'now' : hhmm(s.end)} (${dur(Math.min(s.end, t1) - Math.max(s.start, t0))})"></i>`).join('')}${nowMark}</div>`;
        }).join('')}
      </div></div></div>`;
  const vp = viewport();
  if (tlScroll != null) vp.scrollLeft = tlScroll;
  vp.addEventListener('scroll', () => { tlScroll = vp.scrollLeft; }, {passive: true});
  vp.addEventListener('wheel', ev => {                      // Ctrl/⌘ + wheel zooms at the pointer; a plain wheel scrolls the page
    if (!(ev.ctrlKey || ev.metaKey)) return;
    ev.preventDefault();
    const r = vp.getBoundingClientRect(), px = ev.clientX - r.left, frac = (vp.scrollLeft + px) / vp.scrollWidth;
    const z = nextZoom(ev.deltaY < 0 ? 1 : -1); if (z === tlZoom) return;
    tlZoom = z; renderTimeline();
    const v2 = viewport(); v2.scrollLeft = frac * v2.scrollWidth - px; tlScroll = v2.scrollLeft;
  }, {passive: false});
  vp.addEventListener('pointerdown', ev => {                // drag to move along the day
    if (ev.button !== 0 || tlZoom <= 1) return;
    tlDrag = {x: ev.clientX, s: vp.scrollLeft}; vp.setPointerCapture(ev.pointerId); vp.classList.add('drag');
  });
  vp.addEventListener('pointermove', ev => { if (tlDrag) vp.scrollLeft = tlDrag.s - (ev.clientX - tlDrag.x); });
  const end = () => { if (tlDrag) { tlDrag = null; vp.classList.remove('drag'); } };
  vp.addEventListener('pointerup', end); vp.addEventListener('pointercancel', end);
  vp.addEventListener('keydown', ev => {
    if (ev.key === '+' || ev.key === '=') { ev.preventDefault(); zoomTo(nextZoom(1)); }
    else if (ev.key === '-') { ev.preventDefault(); zoomTo(nextZoom(-1)); }
    else if (ev.key === '0') { ev.preventDefault(); zoomTo(1); }
  });
  $$('.ws-tl-name', el).forEach(b => {
    b.addEventListener('click', () => select(sel === b.dataset.tl ? null : b.dataset.tl));
    b.addEventListener('mouseenter', () => { hover = b.dataset.tl; markTimeline(); draw(); });
    b.addEventListener('mouseleave', () => { hover = null; markTimeline(); draw(); });
  });
  markTimeline();
}

// ------------------------------------------------------------------ live overlay
function onMsg(m) {
  if (m.type === 'tracks' && m.camera === cam) {
    const now = performance.now();
    tracks = (m.tracks || []).map(t => {
      if (t.torso) torsoSeen.set(t.id, [t.torso, t.torso_src, now]);
      const k = torsoSeen.get(t.id);
      return k && now - k[2] < 1000 ? {...t, torso: k[0], torso_src: k[1]} : t;
    });
    for (const [id, v] of torsoSeen) if (now - v[2] > 5000) torsoSeen.delete(id);
    trackT = m.t;
    if (root) $('#ws-n', root).textContent = m.people;
  } else if (m.type === 'socket' && m.state === 'reconnecting') tracks = [];
}

function geom() {
  const st = $('#ws-stage', root), video = $('video', st), cv = $('canvas', st);
  const box = st.getBoundingClientRect(), dpr = devicePixelRatio || 1;
  if (cv.width !== Math.round(box.width * dpr) || cv.height !== Math.round(box.height * dpr)) {
    cv.width = Math.round(box.width * dpr); cv.height = Math.round(box.height * dpr);
  }
  const vw = video.videoWidth || (data && data.frame.width) || 2304, vh = video.videoHeight || (data && data.frame.height) || 1296;
  const s = Math.min(box.width / vw, box.height / vh);
  return {cv, box, dpr, vw, vh, s, ox: (box.width - vw * s) / 2, oy: (box.height - vh * s) / 2};
}

function hitDesk(ev) {
  if (!data) return null;
  const {box, vw, vh, s, ox, oy} = geom();
  const px = ((ev.clientX - box.left) - ox) / (vw * s), py = ((ev.clientY - box.top) - oy) / (vh * s);
  const inPoly = (p, poly) => { let c = false; for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j];
    if ((yi > p[1]) !== (yj > p[1]) && p[0] < (xj - xi) * (p[1] - yi) / (yj - yi) + xi) c = !c; } return c; };
  const d = data.desks.find(dk => inPoly([px, py], dk.polygon));
  return d ? d.id : null;
}

function tag(g, text, x, y, bg, maxX) {
  g.font = '600 12px Barlow, system-ui, sans-serif';
  const w = g.measureText(text).width + 10, h = 18, lx = Math.min(Math.max(0, x - w / 2), Math.max(0, maxX - w));
  g.fillStyle = bg; g.fillRect(lx, y - h / 2, w, h);
  g.fillStyle = '#141414'; g.fillText(text, lx + 5, y);
}

function draw() {
  if (!root || !data) return;
  const {cv, box, dpr, vw, vh, s, ox, oy} = geom(), g = cv.getContext('2d');
  g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, box.width, box.height);
  g.textBaseline = 'middle';
  const P = ([x, y]) => [ox + x * vw * s, oy + y * vh * s];
  const now = Date.now() / 1000 + skew;
  const stale = !trackT || now - trackT > 2;
  $('#ws-stale', root).textContent = isToday() && stale ? 'Analysis data stale' : '';
  for (const dk of data.desks) {
    if (!dk.enabled) continue;
    const L = isToday() ? labelOf(dk) : 'unknown', st = STATE[L] || STATE.unknown, pts = dk.polygon.map(P);
    g.beginPath(); pts.forEach(([x, y], i) => i ? g.lineTo(x, y) : g.moveTo(x, y)); g.closePath();
    const focus = hover === dk.id || sel === dk.id, dim = sel && sel !== dk.id && hover !== dk.id;
    g.globalAlpha = focus ? 0.34 : dim ? 0.07 : 0.18; g.fillStyle = st.col; g.fill(); g.globalAlpha = dim ? 0.45 : 1;
    g.lineWidth = focus ? 3.5 : 2; g.strokeStyle = st.col;
    g.setLineDash(dk.live && dk.live.pending ? [6, 4] : []); g.stroke(); g.setLineDash([]); g.globalAlpha = 1;
    if (dim) continue;
    const cx = pts.reduce((a, p) => a + p[0], 0) / pts.length, cy = pts.reduce((a, p) => a + p[1], 0) / pts.length;
    const t = dk.totals || {};
    tag(g, `${dk.name} · ${st.text}`, cx, cy - 10, st.col, box.width);
    if (box.width > 520 && isToday() && data.work.length) tag(g, `${dur(t.present)} at desk today`, cx, cy + 10, 'rgba(255,255,255,.88)', box.width);
  }
  if (showPeople && isToday() && !stale) for (const p of tracks) {
    if (!p.box) continue;
    const [x1, y1] = P([p.box[0], p.box[1]]), [x2, y2] = P([p.box[2], p.box[3]]);
    const col = p.state === 'active' ? '#ff4d4f' : 'rgba(255,255,255,.75)';
    g.lineWidth = 1.5; g.strokeStyle = col; g.strokeRect(x1, y1, x2 - x1, y2 - y1);
    // the points the backend tests: torso keypoints (filled) or, when pose found none, one box point (hollow)
    for (const q of p.torso || []) {
      const [ax, ay] = P(q); g.beginPath(); g.arc(ax, ay, 3.5, 0, Math.PI * 2);
      if (p.torso_src === 'box') { g.strokeStyle = col; g.lineWidth = 1.5; g.stroke(); } else { g.fillStyle = col; g.fill(); }
    }
  }
}

// ------------------------------------------------------------------ editing
async function edit() {
  let z;
  try { z = await api('/api/zones'); } catch (e) { toast(`Cannot load workspaces: ${e.message}`, 'err'); return; }
  openZoneEditor({
    mode: 'desk', camera: cam, cameras: data.cameras, zones: z.zoneset.zones, canEdit: z.can_edit,
    onSave: async zones => {
      try {
        const zs = {...z.zoneset, zones};
        await api('/api/zones', {method: 'PUT', body: {zoneset: zs, version: z.zoneset.version}});
        toast('Workspaces saved.', 'ok');
        await load();
        return true;
      } catch (e) {
        toast(e.status === 409 ? 'Someone else changed the zones meanwhile. Close the editor and open it again.' : `Not saved: ${e.message}`, 'err', 8000);
        return false;
      }
    },
  });
}
