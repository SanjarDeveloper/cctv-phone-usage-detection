// Digital twin: 3D office view, danger-zone editor (floor plan), camera alignment wizard, live people, zone events.
import {$, $$, api, esc, icon, live, ago, toast, confirmDialog} from './core.js';

let root = null, data = null, twin = null, version = 0, canEdit = false, dirty = false;
let people = new Map();              // camera -> {t, list:[{id, floor, zones, approx}]}
let unsub = [], timers = [];
let selected = null, mode = 'draw';  // draw | align
let align = {cam: null, img: null, pending: null};   // pending image point waiting for its floor point
let view3 = {yaw: -0.6, pitch: 0.9, zoom: 1.0};

export async function mount(el) {
  root = el;
  el.innerHTML = `<div class="panel"><div class="panel-b"><div class="skeleton" style="height:300px"></div></div></div>`;
  try { await load(); } catch (e) {
    el.innerHTML = `<div class="panel empty">${icon('alert')}<b>Digital twin unavailable</b><span>${esc(e.message)}</span></div>`;
    return;
  }
  render();
  unsub.push(live.on(onMsg));
  timers.push(setInterval(draw3d, 100), setInterval(async () => { if (!dirty) { try { await load(); paintEvents(); } catch {} } }, 15000));
}

export function unmount() { unsub.forEach(u => u()); unsub = []; timers.forEach(clearInterval); timers = []; }

async function load() {
  data = await api('/api/zones');
  twin = data.twin; version = twin.version; canEdit = data.can_edit;
}

function onMsg(d) {
  if (d.type === 'tracks') {
    people.set(d.camera, {t: Date.now(), list: d.tracks.filter(x => x.zone && x.zone.floor).map(x => ({id: x.id, ...x.zone}))});
  } else if (d.type === 'zone_event') { load().then(paintEvents).catch(() => {}); }
}

// ------------------------------------------------------------------ layout
function render() {
  const cams = data.cameras;
  root.innerHTML = `
  <div class="twin">
    <div class="panel"><div class="panel-h"><h2>Office · 3D</h2><div class="spacer"></div>
      <span class="faint" style="font-size:12px">Drag to rotate · scroll to zoom · live people shown as figures</span></div>
      <canvas id="c3d" style="width:100%;height:360px;display:block;cursor:grab"></canvas></div>
    <div class="twin-grid" style="display:grid;grid-template-columns:minmax(0,1.3fr) minmax(0,1fr);gap:14px;margin-top:14px">
      <div class="panel"><div class="panel-h"><h2>Floor plan</h2><div class="spacer"></div>
          <div class="seg" role="group" aria-label="Mode">
            <button data-mode="draw" aria-pressed="${mode === 'draw'}">${icon('plus', 'sm')}Draw zone</button>
            <button data-mode="align" aria-pressed="${mode === 'align'}">${icon('camera', 'sm')}Align camera</button></div></div>
        <div class="panel-b">
          <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:8px;font-size:13px">
            Room <input class="input sm mono" id="rw" type="number" step="0.1" min="0.5" max="200" value="${twin.width_m}" style="width:80px" ${canEdit ? '' : 'disabled'}> m wide ×
            <input class="input sm mono" id="rd" type="number" step="0.1" min="0.5" max="200" value="${twin.depth_m}" style="width:80px" ${canEdit ? '' : 'disabled'}> m deep
            <span class="faint" id="hint"></span></div>
          <canvas id="plan" style="width:100%;height:340px;display:block;background:#0f1113;border-radius:8px;cursor:crosshair"></canvas>
          <div id="zlist" style="margin-top:10px"></div>
          ${canEdit ? `<div style="display:flex;gap:8px;margin-top:10px"><div style="flex:1"></div>
            <button class="btn ghost" id="revert">Discard</button><button class="btn primary" id="save">${icon('save', 'sm')}Save</button></div>` : ''}
        </div></div>
      <div class="panel"><div class="panel-h"><h2>Camera alignment</h2></div>
        <div class="panel-b">
          <div class="help" style="margin-bottom:8px">Map each camera onto the floor plan: choose a camera, click a point on the camera image
            (a room corner, where a wall meets the floor, a desk leg on the floor), then click the same place on the floor plan.
            Repeat for at least 4 points spread over the floor. Positions stay approximate until they are measured with a tape.</div>
          <div class="seg" role="group" aria-label="Camera">${cams.map(c => `<button data-cam="${esc(c)}" aria-pressed="${align.cam === c}">${esc(c)}</button>`).join('')}</div>
          <div id="alignbox" style="margin-top:10px"></div>
        </div></div>
    </div>
    <div class="panel" style="margin-top:14px"><div class="panel-h"><h2>Recent danger-zone events</h2><div class="spacer"></div>
      <span class="faint" id="zhealth" style="font-size:12px"></span></div><div id="zevents"></div></div>
  </div>`;
  $$('[data-mode]', root).forEach(b => b.addEventListener('click', () => { mode = b.dataset.mode; render(); }));
  $$('[data-cam]', root).forEach(b => b.addEventListener('click', () => pickCam(b.dataset.cam)));
  if (canEdit) {
    $('#save', root).addEventListener('click', save);
    $('#revert', root).addEventListener('click', async () => { await load(); dirty = false; selected = null; render(); });
    for (const [id, k] of [['#rw', 'width_m'], ['#rd', 'depth_m']]) $(id, root).addEventListener('change', e => {
      const v = Number(e.target.value); if (v >= 0.5 && v <= 200) { twin[k] = v; dirty = true; drawPlan(); }
    });
  }
  setupPlan(); setup3d(); paintList(); paintAlign(); paintEvents(); drawPlan();
}

// ------------------------------------------------------------------ floor plan (top view)
function planXform(cv) {
  const r = cv.getBoundingClientRect(), pad = 24;
  const s = Math.min((r.width - 2 * pad) / twin.width_m, (r.height - 2 * pad) / twin.depth_m);
  const ox = (r.width - twin.width_m * s) / 2, oy = (r.height - twin.depth_m * s) / 2;
  return {s, toPx: (x, y) => [ox + x * s, oy + y * s], toM: (px, py) => [(px - ox) / s, (py - oy) / s]};
}

let drag = null;
function setupPlan() {
  const cv = $('#plan', root);
  const pos = e => { const r = cv.getBoundingClientRect(); return planXform(cv).toM(e.clientX - r.left, e.clientY - r.top); };
  const clamp = ([x, y]) => [Math.min(twin.width_m, Math.max(0, x)), Math.min(twin.depth_m, Math.max(0, y))];
  cv.addEventListener('pointerdown', e => {
    if (!canEdit) return;
    const p = clamp(pos(e));
    if (mode === 'align') {
      if (!align.cam || !align.pending) { toast('First click the point on the camera image.', 'warn'); return; }
      const a = twin.alignments[align.cam] || (twin.alignments[align.cam] = {camera: align.cam, img_pts: [], floor_pts: []});
      a.img_pts.push(align.pending); a.floor_pts.push(p.map(v => +v.toFixed(3)));
      a.H = null; align.pending = null; dirty = true; paintAlign(); drawPlan(); return;
    }
    const hit = twin.zones.find(z => inPoly(p, z.polygon));
    if (hit) { selected = hit.id; paintList(); drawPlan(); return; }
    drag = {a: p, b: p}; cv.setPointerCapture(e.pointerId);
  });
  cv.addEventListener('pointermove', e => { if (drag) { drag.b = clamp(pos(e)); drawPlan(); } });
  cv.addEventListener('pointerup', e => {
    if (!drag) return;
    drag.b = clamp(pos(e));                       // fast drags may send no move events: use the release point
    const [x1, y1] = drag.a, [x2, y2] = drag.b; drag = null;
    if (Math.abs(x2 - x1) < 0.2 || Math.abs(y2 - y1) < 0.2) { drawPlan(); return; }
    const lx = Math.min(x1, x2), hx = Math.max(x1, x2), ly = Math.min(y1, y2), hy = Math.max(y1, y2);
    const id = 'z' + Date.now().toString(36);
    twin.zones.push({id, name: `Danger zone ${twin.zones.length + 1}`, enabled: true, cameras: [],
      polygon: [[lx, ly], [hx, ly], [hx, hy], [lx, hy]].map(p => p.map(v => +v.toFixed(2)))});
    selected = id; dirty = true; paintList(); drawPlan();
  });
  new ResizeObserver(drawPlan).observe(cv);
}

function drawPlan() {
  const cv = $('#plan', root); if (!cv) return;
  const r = cv.getBoundingClientRect(), dpr = devicePixelRatio || 1;
  cv.width = r.width * dpr; cv.height = r.height * dpr;
  const g = cv.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0);
  const X = planXform(cv);
  g.strokeStyle = 'rgba(255,255,255,.07)'; g.lineWidth = 1;
  for (let x = 0; x <= twin.width_m; x++) { const [a, b] = X.toPx(x, 0), [c, d] = X.toPx(x, twin.depth_m); g.beginPath(); g.moveTo(a, b); g.lineTo(c, d); g.stroke(); }
  for (let y = 0; y <= twin.depth_m; y++) { const [a, b] = X.toPx(0, y), [c, d] = X.toPx(twin.width_m, y); g.beginPath(); g.moveTo(a, b); g.lineTo(c, d); g.stroke(); }
  const [ox, oy] = X.toPx(0, 0), [ex, ey] = X.toPx(twin.width_m, twin.depth_m);
  g.strokeStyle = '#8a9099'; g.lineWidth = 2; g.strokeRect(ox, oy, ex - ox, ey - oy);
  g.fillStyle = '#8a9099'; g.font = '11px Barlow, sans-serif'; g.fillText('0,0', ox + 3, oy + 12);
  g.fillText(`${twin.width_m} m`, ex - 34, oy + 12);
  for (const z of twin.zones) {
    g.beginPath(); z.polygon.forEach((p, i) => { const [a, b] = X.toPx(...p); i ? g.lineTo(a, b) : g.moveTo(a, b); }); g.closePath();
    g.fillStyle = z.enabled ? 'rgba(255,77,79,.22)' : 'rgba(150,150,150,.15)'; g.fill();
    g.strokeStyle = z.id === selected ? '#fff' : (z.enabled ? '#ff4d4f' : '#888'); g.lineWidth = z.id === selected ? 2.5 : 1.5; g.stroke();
    const [a, b] = X.toPx(...z.polygon[0]); g.fillStyle = '#fff'; g.font = '600 12px Barlow, sans-serif'; g.fillText(z.name, a + 4, b + 14);
  }
  if (drag) { const [a, b] = X.toPx(...drag.a), [c, d] = X.toPx(...drag.b);
    g.setLineDash([5, 4]); g.strokeStyle = '#ff4d4f'; g.strokeRect(a, b, c - a, d - b); g.setLineDash([]); }
  for (const [cam, al] of Object.entries(twin.alignments)) (al.floor_pts || []).forEach((p, i) => {
    const [a, b] = X.toPx(...p); g.fillStyle = cam === align.cam ? '#5cc8ff' : 'rgba(92,200,255,.35)';
    g.beginPath(); g.arc(a, b, 5, 0, 7); g.fill(); g.fillStyle = '#000'; g.font = '600 9px sans-serif'; g.fillText(i + 1, a - 3, b + 3);
  });
  for (const pp of livePeople()) {
    const [a, b] = X.toPx(...pp.floor); const red = pp.zones.length > 0;
    g.fillStyle = red ? '#ff4d4f' : '#e8e8e8'; g.globalAlpha = pp.approx ? .6 : 1;
    g.beginPath(); g.arc(a, b, 6, 0, 7); g.fill(); g.globalAlpha = 1;
  }
  $('#hint', root).textContent = mode === 'draw' ? (canEdit ? 'Drag on the plan to draw a zone; click a zone to select it.' : 'View only.')
    : align.cam ? (align.pending ? 'Now click the same place on the floor plan.' : 'Click a point on the camera image.') : 'Choose a camera.';
}

function livePeople() {
  const out = [], now = Date.now();
  for (const [cam, v] of people) if (now - v.t < 2000) for (const p of v.list) out.push({cam, ...p});
  return out;
}

function inPoly([x, y], poly) {
  let ins = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j];
    if ((yi > y) !== (yj > y) && x < (xj - xi) * (y - yi) / ((yj - yi) || 1e-12) + xi) ins = !ins;
  }
  return ins;
}

function paintList() {
  const el = $('#zlist', root); if (!el) return;
  el.innerHTML = twin.zones.length ? twin.zones.map(z => `
    <div class="now-row" data-z="${esc(z.id)}" style="${z.id === selected ? 'outline:1px solid #ff4d4f' : ''}">
      ${icon('warn', 'sm')}
      <div style="min-width:0;flex:1">${canEdit ? `<input class="input sm" data-name="${esc(z.id)}" value="${esc(z.name)}" maxlength="60" style="width:100%">` : `<b>${esc(z.name)}</b>`}
        <div class="faint" style="font-size:12px">${z.polygon.map(p => `(${p[0]}, ${p[1]})`).slice(0, 4).join(' ')} m</div></div>
      ${canEdit ? `<label class="switch" title="Enabled"><input type="checkbox" data-en="${esc(z.id)}" ${z.enabled ? 'checked' : ''}><span></span></label>
        <button class="btn sm ghost" data-del="${esc(z.id)}" title="Delete">${icon('trash', 'sm')}</button>` : ''}
    </div>`).join('') : `<div class="empty" style="padding:12px">${icon('warn')}<span>No danger zones yet. ${canEdit ? 'Drag on the floor plan to draw one.' : ''}</span></div>`;
  $$('[data-name]', el).forEach(i => i.addEventListener('input', () => { twin.zones.find(z => z.id === i.dataset.name).name = i.value; dirty = true; drawPlan(); }));
  $$('[data-en]', el).forEach(i => i.addEventListener('change', () => { twin.zones.find(z => z.id === i.dataset.en).enabled = i.checked; dirty = true; drawPlan(); }));
  $$('[data-del]', el).forEach(b => b.addEventListener('click', () => { twin.zones = twin.zones.filter(z => z.id !== b.dataset.del); dirty = true; paintList(); drawPlan(); }));
}

// ------------------------------------------------------------------ alignment wizard
async function pickCam(cam) {
  align = {cam, img: null, pending: null}; mode = 'align'; render();
  const box = $('#alignbox', root);
  box.innerHTML = `<div class="skeleton" style="height:200px"></div>`;
  try {
    const r = await fetch(`/api/zones/frame/${encodeURIComponent(cam)}`, {credentials: 'same-origin'});
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
    align.img = URL.createObjectURL(await r.blob());
  } catch (e) { align.img = null; toast(`No camera image: ${e.message}`, 'err'); }
  paintAlign();
}

function paintAlign() {
  const box = $('#alignbox', root); if (!box) return;
  if (!align.cam) { box.innerHTML = `<div class="faint" style="font-size:13px">${Object.keys(twin.alignments).length
    ? Object.values(twin.alignments).map(a => `${esc(a.camera)}: ${a.error_m != null ? `aligned, error ≈ ${a.error_m} m` : 'not saved yet'} (${(a.img_pts || []).length} points)`).join('<br>')
    : 'No camera aligned yet: zones cannot trigger until a camera is aligned.'}</div>`; return; }
  const a = twin.alignments[align.cam] || {img_pts: [], floor_pts: []};
  const W = data.frame.width, H = data.frame.height;
  box.innerHTML = `
    <div style="position:relative">${align.img ? `<img id="aimg" src="${align.img}" style="width:100%;display:block;border-radius:6px;cursor:crosshair" alt="${esc(align.cam)} still">` : `<div class="empty">${icon('image-off')}<span>No image</span></div>`}
      <svg id="apts" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="position:absolute;inset:0;width:100%;height:100%;pointer-events:none">
        ${a.img_pts.map((p, i) => `<circle cx="${p[0]}" cy="${p[1]}" r="18" fill="#5cc8ff"/><text x="${p[0]}" y="${p[1] + 9}" font-size="26" text-anchor="middle" fill="#000">${i + 1}</text>`).join('')}
        ${align.pending ? `<circle cx="${align.pending[0]}" cy="${align.pending[1]}" r="22" fill="none" stroke="#ffb020" stroke-width="6"/>` : ''}
      </svg></div>
    <div class="faint" style="font-size:12px;margin-top:6px">${a.img_pts.length} point${a.img_pts.length === 1 ? '' : 's'} (need ≥ 4)
      ${a.error_m != null && a.H ? ` · saved alignment error ≈ ${a.error_m} m` : ''} ${canEdit && a.img_pts.length ? `· <a href="#/twin" id="aclear">clear points</a> · <a href="#/twin" id="aundo">undo last</a>` : ''}</div>`;
  const img = $('#aimg', box);
  if (img && canEdit) img.addEventListener('click', e => {
    const r = img.getBoundingClientRect();
    align.pending = [+((e.clientX - r.left) / r.width * W).toFixed(1), +((e.clientY - r.top) / r.height * H).toFixed(1)];
    paintAlign(); drawPlan();
  });
  const c = $('#aclear', box); if (c) c.addEventListener('click', e => { e.preventDefault(); delete twin.alignments[align.cam]; dirty = true; paintAlign(); drawPlan(); });
  const u = $('#aundo', box); if (u) u.addEventListener('click', e => { e.preventDefault(); a.img_pts.pop(); a.floor_pts.pop(); a.H = null; dirty = true; paintAlign(); drawPlan(); });
}

async function save() {
  for (const a of Object.values(twin.alignments)) if ((a.img_pts || []).length && a.img_pts.length < 4) {
    toast(`${a.camera}: needs at least 4 points (or clear them).`, 'err'); return;
  }
  try {
    const r = await api('/api/zones', {method: 'PUT', body: {twin, version}});
    twin = r.twin; version = r.version; dirty = false; render(); toast('Saved. Zones are live.', 'ok');
  } catch (e) { toast(`Not saved: ${e.message}`, 'err', 7000); }
}

function paintEvents() {
  const el = $('#zevents', root); if (!el || !data) return;
  const h = data.health || {};
  $('#zhealth', root).textContent = `${h.enabled ? 'Watching' : 'Off'} · ${h.zones || 0} zone(s) · aligned: ${(h.aligned_cameras || []).join(', ') || 'none'}`;
  el.innerHTML = (data.events || []).length ? data.events.slice(0, 10).map(ev => `
    <div class="inc-mini">${ev.has_image ? `<img class="thumb" loading="lazy" alt="" src="/api/zones/events/${ev.id}/image">` : `<span class="thumb none">${icon('image-off', 'sm')}</span>`}
      <div style="min-width:0"><div class="t1">${esc(ev.zone)} · ${esc(ev.camera)}${ev.duplicate ? ' · same entry (other camera)' : ''}</div>
        <div class="t2">${ago(ev.at)} · ${Math.round(ev.dwell_s)} s inside · Telegram: ${esc(ev.delivery || '—')}${ev.approx ? ' · position approximate' : ''}</div></div></div>`).join('')
    : `<div class="empty" style="padding:18px">${icon('shield-check')}<span>No one has entered a danger zone.</span></div>`;
}

// ------------------------------------------------------------------ 3D view (small perspective renderer)
function setup3d() {
  const cv = $('#c3d', root);
  let d = null;
  cv.addEventListener('pointerdown', e => { d = {x: e.clientX, y: e.clientY, yaw: view3.yaw, pitch: view3.pitch}; cv.setPointerCapture(e.pointerId); cv.style.cursor = 'grabbing'; });
  cv.addEventListener('pointermove', e => { if (!d) return;
    view3.yaw = d.yaw + (e.clientX - d.x) * 0.01; view3.pitch = Math.min(1.45, Math.max(0.15, d.pitch + (e.clientY - d.y) * 0.01)); });
  cv.addEventListener('pointerup', () => { d = null; cv.style.cursor = 'grab'; });
  cv.addEventListener('wheel', e => { e.preventDefault(); view3.zoom = Math.min(3, Math.max(0.4, view3.zoom * (e.deltaY > 0 ? 0.9 : 1.1))); }, {passive: false});
}

function draw3d() {
  const cv = $('#c3d', root); if (!cv || !twin) return;
  const r = cv.getBoundingClientRect(), dpr = devicePixelRatio || 1;
  if (cv.width !== Math.round(r.width * dpr)) { cv.width = r.width * dpr; cv.height = r.height * dpr; }
  const g = cv.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, r.width, r.height);
  const cx = twin.width_m / 2, cy = twin.depth_m / 2, span = Math.max(twin.width_m, twin.depth_m);
  const cy_ = Math.cos(view3.yaw), sy = Math.sin(view3.yaw), cp = Math.cos(view3.pitch), sp = Math.sin(view3.pitch);
  const dist = span * 1.6 / view3.zoom, f = Math.min(r.width, r.height) * 1.1;
  const P = (x, y, z) => {                        // world (x right, y depth, z up) -> screen
    let X = x - cx, Y = y - cy;
    const x1 = X * cy_ - Y * sy, y1 = X * sy + Y * cy_;
    const y2 = y1 * cp - z * sp, z2 = y1 * sp + z * cp;          // tilt
    const depth = dist - y2;
    return [r.width / 2 + x1 * f / depth, r.height / 2 - z2 * f / depth + r.height * 0.08, depth];
  };
  const poly = (pts, fill, stroke) => { g.beginPath(); pts.forEach((p, i) => i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1])); g.closePath();
    if (fill) { g.fillStyle = fill; g.fill(); } if (stroke) { g.strokeStyle = stroke; g.stroke(); } };
  poly([P(0, 0, 0), P(twin.width_m, 0, 0), P(twin.width_m, twin.depth_m, 0), P(0, twin.depth_m, 0)], '#15181b', '#3a3f45');
  g.lineWidth = 1; g.strokeStyle = 'rgba(255,255,255,.06)';
  for (let x = 1; x < twin.width_m; x++) { const a = P(x, 0, 0), b = P(x, twin.depth_m, 0); g.beginPath(); g.moveTo(a[0], a[1]); g.lineTo(b[0], b[1]); g.stroke(); }
  for (let y = 1; y < twin.depth_m; y++) { const a = P(0, y, 0), b = P(twin.width_m, y, 0); g.beginPath(); g.moveTo(a[0], a[1]); g.lineTo(b[0], b[1]); g.stroke(); }
  const h = twin.height_m || 3;
  g.strokeStyle = 'rgba(138,144,153,.5)';
  for (const [x, y] of [[0, 0], [twin.width_m, 0], [twin.width_m, twin.depth_m], [0, twin.depth_m]]) {
    const a = P(x, y, 0), b = P(x, y, h); g.beginPath(); g.moveTo(a[0], a[1]); g.lineTo(b[0], b[1]); g.stroke(); }
  poly([P(0, 0, h), P(twin.width_m, 0, h), P(twin.width_m, twin.depth_m, h), P(0, twin.depth_m, h)], null, 'rgba(138,144,153,.3)');
  // zones: translucent red volumes, 2 m high
  const items = [];
  for (const z of twin.zones) {
    const base = z.polygon.map(p => P(p[0], p[1], 0)), top = z.polygon.map(p => P(p[0], p[1], 2));
    items.push({d: Math.min(...base.map(p => p[2])), draw: () => {
      const col = z.enabled ? 'rgba(255,77,79,' : 'rgba(150,150,150,';
      poly(base, col + '.25)', col + '.9)');
      for (let i = 0; i < base.length; i++) { const j = (i + 1) % base.length; poly([base[i], base[j], top[j], top[i]], col + '.10)', col + '.45)'); }
      poly(top, col + '.08)', col + '.6)');
      g.fillStyle = '#fff'; g.font = '600 12px Barlow, sans-serif'; g.fillText(z.name, top[0][0] + 4, top[0][1] - 4);
    }});
  }
  for (const pp of livePeople()) {
    const [x, y] = pp.floor, a = P(x, y, 0), b = P(x, y, 1.7), red = pp.zones.length > 0;
    items.push({d: a[2], draw: () => {
      g.strokeStyle = red ? '#ff4d4f' : '#e8e8e8'; g.globalAlpha = pp.approx ? .6 : 1; g.lineWidth = 4;
      g.beginPath(); g.moveTo(a[0], a[1]); g.lineTo(b[0], b[1]); g.stroke();
      g.fillStyle = g.strokeStyle; g.beginPath(); g.arc(b[0], b[1], 5, 0, 7); g.fill(); g.globalAlpha = 1; g.lineWidth = 1;
    }});
  }
  items.sort((a, b) => b.d - a.d).forEach(i => i.draw());
  if (!Object.keys(twin.alignments).length) {
    g.fillStyle = '#8a9099'; g.font = '13px Barlow, sans-serif';
    g.fillText('Align at least one camera to see live people and trigger zones.', 12, r.height - 12);
  }
}
