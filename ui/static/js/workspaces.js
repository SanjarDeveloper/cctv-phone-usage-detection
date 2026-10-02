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
          <div class="ws-side-h"><h2>Workspaces</h2><span class="faint" id="ws-shift"></span></div>
          <div id="ws-table"></div>
        </section>
      </div>
      <section class="panel ws-tl-wrap" aria-label="Timeline">
        <div class="ws-side-h"><h2>Timeline</h2><span class="faint" id="ws-tl-note"></span></div>
        <div id="ws-tl"></div>
      </section>
    </div>`;
  $('#ws-cam', el).addEventListener('change', e => { cam = e.target.value; setPref('cam', cam); restartVideo(); load(); });
  $('#ws-day', el).addEventListener('change', e => { day = e.target.value === today() ? '' : e.target.value; load(); });
  $('#ws-people', el).addEventListener('click', e => { showPeople = !showPeople; setPref('people', showPeople ? '1' : '0'); e.currentTarget.setAttribute('aria-pressed', showPeople); draw(); });
  $('#ws-edit', el).addEventListener('click', edit);
  const cv = $('#ws-stage canvas', el);
  $('#ws-stage', el).addEventListener('mousemove', ev => { hover = hitDesk(ev); cv.style.cursor = hover ? 'pointer' : ''; draw(); });
  $('#ws-stage', el).addEventListener('mouseleave', () => { hover = null; draw(); });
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

function renderTable() {
  const el = $('#ws-table', root);
  if (!data.desks.length) {
    el.innerHTML = `<div class="ws-empty">${icon('scan')}<b>No workspaces on ${esc(cam)} yet</b>
      <span class="faint">${data.can_edit ? 'Use <b>Edit workspaces</b> to draw an outline around each employee’s desk and chair.' : 'An administrator can draw the workspaces.'}</span></div>`;
    return;
  }
  const now = Date.now() / 1000 + skew;
  el.innerHTML = `<table class="table ws-tbl"><thead><tr><th>Workspace</th>${isToday() ? '<th>Now</th>' : ''}
      <th class="num" title="At desk, incl. phone and sleeping">Present</th><th class="num">Away</th><th class="num" title="Present ÷ (present + away), working hours only">Use</th></tr></thead><tbody>
    ${data.desks.map(dk => {
      const L = labelOf(dk), s = STATE[L] || STATE.unknown, t = dk.totals || {};
      const since = dk.live && L !== 'unknown' ? `<div class="faint ws-sub0">for ${dur(now - dk.live.since)}</div>` : '';
      const extra = [t.phone ? `phone ${dur(t.phone)}` : '', t.sleeping ? `sleeping ${dur(t.sleeping)}` : ''].filter(Boolean).join(' · ');
      return `<tr data-desk="${esc(dk.id)}" class="${hover === dk.id ? 'hl' : ''}">
        <td><span class="ws-dot" style="background:${isToday() ? s.col : 'var(--border-strong)'}"></span>${esc(dk.name)}${dk.enabled ? '' : ' <span class="faint">(off)</span>'}
          ${extra ? `<div class="faint ws-sub">${extra}</div>` : ''}</td>
        ${isToday() ? `<td><span class="ws-state" style="color:${s.col}">${s.text}</span>${since}</td>` : ''}
        <td class="num mono">${dur(t.present)}</td><td class="num mono">${dur(t.away)}</td>
        <td class="num"><div class="ws-bar-u"><i style="width:${Math.round((t.utilisation || 0) * 100)}%"></i></div><span class="mono">${pct(t.utilisation)}</span></td></tr>`;
    }).join('')}</tbody></table>`;
  $$('tr[data-desk]', el).forEach(r => {
    r.addEventListener('mouseenter', () => { hover = r.dataset.desk; draw(); });
    r.addEventListener('mouseleave', () => { hover = null; draw(); });
  });
}

// ------------------------------------------------------------------ timeline
function renderTimeline() {
  const el = $('#ws-tl', root);
  if (!data.work.length || !data.desks.length) { el.innerHTML = '<div class="faint">Nothing to show for this day.</div>'; $('#ws-tl-note', root).textContent = ''; return; }
  const t0 = Math.min(...data.work.map(w => w[0])), t1 = Math.max(...data.work.map(w => w[1])), span = t1 - t0;
  const x = t => `${((Math.min(Math.max(t, t0), t1) - t0) / span * 100).toFixed(3)}%`;
  const w = (a, b) => `${((Math.min(b, t1) - Math.max(a, t0)) / span * 100).toFixed(3)}%`;
  const trackW = Math.max(300, el.clientWidth - 170), step = [1, 2, 3, 4, 6, 12].find(k => trackW / (span / 3600 / k) >= 56) || 24;
  const hours = [];
  for (let h = Math.ceil(t0 / 3600) * 3600; h <= t1; h += 3600) if (Math.round((h - Math.ceil(t0 / 3600) * 3600) / 3600) % step === 0) hours.push(h);
  const now = data.now;
  const shade = data.breaks.map(([a, b]) => `<i class="ws-brk" style="left:${x(a)};width:${w(a, b)}" title="Break ${hhmm(a)}–${hhmm(b)}"></i>`).join('');
  $('#ws-tl-note', root).textContent = 'Hover a bar for its times. Grey = no data (camera off or system restarting).';
  el.innerHTML = `<div class="ws-tl">
    <div class="ws-tl-row ws-tl-axis"><span></span><div class="ws-track">${hours.map(h => `<span class="ws-tick" style="left:${x(h)}">${hhmm(h)}</span>`).join('')}</div></div>
    ${data.desks.map(dk => {
      const segs = data.segments.filter(s => s.desk_id === dk.id && s.end > t0 && s.start < t1);
      return `<div class="ws-tl-row" data-desk="${esc(dk.id)}"><span class="ws-tl-name" title="${esc(dk.name)}">${esc(dk.name)}</span>
        <div class="ws-track">${shade}${segs.map(s => `<i class="ws-seg" style="left:${x(s.start)};width:${w(s.start, s.end)};background:${(STATE[s.label] || STATE.unknown).col}"
          title="${esc((STATE[s.label] || STATE.unknown).text)} ${hhmm(s.start)}–${s.open ? 'now' : hhmm(s.end)} (${dur(Math.min(s.end, t1) - Math.max(s.start, t0))})"></i>`).join('')}
          ${now > t0 && now < t1 && isToday() ? `<i class="ws-now" style="left:${x(now)}"></i>` : ''}</div></div>`;
    }).join('')}</div>`;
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
    g.globalAlpha = hover === dk.id ? 0.32 : 0.18; g.fillStyle = st.col; g.fill(); g.globalAlpha = 1;
    g.lineWidth = hover === dk.id ? 3 : 2; g.strokeStyle = st.col;
    g.setLineDash(dk.live && dk.live.pending ? [6, 4] : []); g.stroke(); g.setLineDash([]);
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
