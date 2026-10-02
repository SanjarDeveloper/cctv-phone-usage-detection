// Digital twin: 3D office (Three.js), live anonymous people, danger zones (floor-position occupancy), calibration
// events + review. SUPPLEMENTARY monitoring - not a safety system. Nothing here decides
// alerts: the backend state machine does; avatars are visualizations of ESTIMATED state, not motion capture.
import {$, $$, api, esc, icon, live, toast} from './core.js';
import {DEFAULT_LAYOUT, DEFAULT_LAYOUT_PROVENANCE} from './office_layout.js';
import {worldToRender} from './spatial.js';
import {assignIds, chairFacing} from './layout_ids.js';
import {openZoneEditor} from './zone_editor.js';

const TYPE_CONFIG = {
  hazard: {label: 'Danger / Hazard', cls: 'badge-danger', col: '#ff4d4f', ic: 'warn'},
  workstation: {label: 'Workstation', cls: 'badge-info', col: '#1890ff', ic: 'tool'},
  break_area: {label: 'Break Area', cls: 'badge-success', col: '#52c41a', ic: 'coffee'},
  restricted_area: {label: 'Restricted Area', cls: 'badge-purple', col: '#eb2f96', ic: 'lock'},
};

let root, data, zs, zsVersion, layout, layoutRev, canEdit, viewer = null, THREEmod = null, fallback = false;
let unsub = [], timers = [];
// zones stay OFF in 3D (they would sit in the wrong place without a measured calibration); merge and cameras have no button
const layers = {furniture: true, people: true, zones: false, cameras: true, trails: false, uncertainty: true, ids: true, merge: true};
const LAYER_BUTTONS = ['furniture', 'people', 'trails', 'uncertainty', 'ids'];
const LAYER_LABEL = {ids: 'IDs'};
const people = new Map();       // key cam|epoch|tid|gen -> {data, target, pos, av, label, ring, trail, seenAt, lastFrame}
let selected = null, drawing = null, dirtyZones = false, dirtyLayout = false;
let liveOccupancy = {}; // zone_id -> Set of track_ids
let selectedCam = 'all';
const TZ = 'Asia/Tashkent';
const fmtT = t => new Date(t * 1000).toLocaleTimeString('en-GB', {timeZone: TZ});

export async function mount(el) {
  root = el;
  el.innerHTML = `<div class="panel"><div class="panel-b"><div class="skeleton" style="height:420px"></div></div></div>`;
  try { await load(); } catch (e) {
    el.innerHTML = `<div class="panel empty">${icon('alert')}<b>Digital twin unavailable</b><span>${esc(e.message)}</span></div>`; return;
  }
  render();
  if (data.viewer_3d) {
    try {
      const mod = await import('./scene3d.js');
      THREEmod = mod;
      viewer = mod.createViewer($('#v3d', root), {onPick, onEdit});
      if (viewer) viewer.setEditable(canEdit);
      window.__nmTwin = {viewer, layout: () => layout, selected: () => selected, onMsg: m => onMsg(m), people: () => people, ids: () => assignIds(layout), computeHidden: n => computeHidden(n), zoneLive, paintStatus: () => paintSide()};   // test hook (like live.js __nmDebug)
    } catch (e) { viewer = null; }
  }
  if (!viewer) { fallback = true; $('#v3d', root).innerHTML = `<canvas id="c2d" style="width:100%;height:100%;cursor:crosshair"></canvas>`;
    $('#c2d', root).addEventListener('click', ev => {                 // same drawing / moving logic as the 3D view
      const cv = ev.currentTarget, r = cv.getBoundingClientRect(), s = Math.min((r.width - 40) / zs.room.width_m, (r.height - 40) / zs.room.depth_m);
      const wx = (ev.clientX - r.left - 20) / s, wy = (r.height - 20 - (ev.clientY - r.top)) / s;
      onPick({hit: {userData: {kind: 'floor'}}, point: {x: wx, z: -wy}});
    });
    $('#vmsg', root).textContent = data.viewer_3d ? 'WebGL is not available in this browser - showing the 2D floor plan.'
      : '2D floor plan (the 3D view is switched off in Settings).'; }
  rebuild();
  unsub.push(live.on(onMsg));
  timers.push(setInterval(() => { if (!dirtyZones && !dirtyLayout) load().then(() => { paintSide(); if (viewer) viewer.setZones([], {}); }).catch(() => {}); }, 10000),
              setInterval(prunePeople, 500));
  if (viewer) viewer.onFrame(animate); else timers.push(setInterval(draw2d, 200));
  timers.push(setInterval(paintLegend, 700), setInterval(refreshLiveUI, 1000));
}

export function unmount() {
  unsub.forEach(u => u()); unsub = []; timers.forEach(clearInterval); timers = [];
  for (const p of people.values()) disposePerson(p);
  people.clear(); mergeOf = new Map();
  sideBound = false; selectedCam = 'all';
  if (camAnimId) { cancelAnimationFrame(camAnimId); camAnimId = null; }
  if (viewer) { viewer.dispose(); viewer = null; }
  idGroup = null; idSig = '';
  root = null;
}

async function load() {
  data = await api('/api/zones');
  zs = data.zoneset; zsVersion = zs.version; canEdit = data.can_edit;
  if (!dirtyLayout) {
    const sc = data.scene && data.scene.objects ? data.scene.objects : null;
    layout = sc ? sc : DEFAULT_LAYOUT.map(o => ({...o})); layoutRev = data.scene_revision || 0;
  }
}
const statusById = () => Object.fromEntries(((data.health || {}).zones || []).map(z => [z.id, z]));

// ------------------------------------------------------------------ layout
function render() {
  root.innerHTML = `<div class="twin-page">
  <div class="twin-grid">
    <div class="panel twin-main">
      <div class="panel-h twin-h"><h2>Office · 3D</h2><div class="spacer"></div>
        <div class="seg" role="group" aria-label="Layers">${LAYER_BUTTONS.map(k =>
          `<button data-layer="${k}" aria-pressed="${layers[k]}"${k === 'ids' ? ' title="Show the number of every desk (D) and chair (C) and the way each chair faces. Display only: nothing is saved."' : ''}>${LAYER_LABEL[k] || k[0].toUpperCase() + k.slice(1)}</button>`).join('')}</div>
        <div class="seg" role="group" aria-label="View"><button id="vPersp" aria-pressed="true">3D</button><button id="vTop" aria-pressed="false">Top</button>
          <button id="vCut" aria-pressed="true" title="Hide walls between you and the room">Cutaway</button><button id="vReset">Reset</button></div></div>
      ${canEdit ? `<div id="edbar" class="twin-edbar">
        <span class="faint" style="font-size:12px">Edit furniture:</span>
        <div class="seg" role="group" aria-label="Transform"><button data-gz="translate" aria-pressed="true" title="Move (M)">Move</button>
          <button data-gz="rotate" aria-pressed="false" title="Rotate (R)">Rotate</button><button data-gz="scale" aria-pressed="false" title="Resize (S)">Resize</button></div>
        <button class="btn sm" id="edDup" title="Duplicate (D)">Duplicate</button><button class="btn sm ghost" id="edDel" title="Delete (Del)">${icon('trash', 'sm')}Delete</button>
        <button class="btn sm ghost" id="edUndo" title="Undo (Ctrl+Z)">Undo</button><div style="flex:1"></div>
        <span id="edState" class="faint" style="font-size:12px"></span><button class="btn sm primary" id="edSave">${icon('save', 'sm')}Save layout</button></div>` : ''}
      <div id="plegend" class="twin-legend"></div>
      <div id="v3d" class="twin-3d" tabindex="0" aria-label="3D office view. Drag to orbit, right-drag to pan, wheel to zoom. Click furniture to select; M move, R rotate, S resize, D duplicate, Delete, arrows nudge, Q/E turn, Esc deselect."></div>
      <div class="faint" id="vmsg" style="font-size:12px;padding:6px 12px"></div>
    </div>
    <div class="panel twin-side">
      <div class="panel-h" style="display:flex;align-items:center;justify-content:space-between">
        <h2 style="font-size:15px;margin:0;font-weight:600;display:flex;align-items:center;gap:8px">
          ${icon('scan', 'sm')} Live Zones
        </h2>
        <span class="pill" id="tw-headcount-badge" style="font-size:11px">Checking…</span>
      </div>
      <div class="panel-b twin-side-b" id="side" style="padding:12px"></div>
    </div>
  </div></div>`;
  $$('[data-layer]', root).forEach(b => b.addEventListener('click', () => { layers[b.dataset.layer] = !layers[b.dataset.layer];
    b.setAttribute('aria-pressed', layers[b.dataset.layer]); applyLayers(); }));
  $('#vPersp', root).addEventListener('click', () => setView(false)); $('#vTop', root).addEventListener('click', () => setView(true));
  $('#vCut', root).addEventListener('click', e => { const on = e.currentTarget.getAttribute('aria-pressed') !== 'true';
    e.currentTarget.setAttribute('aria-pressed', on); if (viewer) viewer.setCutaway(on); });
  $('#vReset', root).addEventListener('click', () => viewer && viewer.resetView());
  if (canEdit) {
    $$('[data-gz]', root).forEach(b => b.addEventListener('click', () => setGizmo(b.dataset.gz)));
    $('#edDup', root).addEventListener('click', duplicateSel); $('#edDel', root).addEventListener('click', deleteSel);
    $('#edUndo', root).addEventListener('click', undo); $('#edSave', root).addEventListener('click', saveLayout);
    $('#v3d', root).addEventListener('keydown', onKey);
  }
  paintSide(); paintEdState();
}

function setView(top) {
  $('#vPersp', root).setAttribute('aria-pressed', !top); $('#vTop', root).setAttribute('aria-pressed', top);
  if (viewer) viewer.setTopDown(top);
}

function rebuild() {
  if (!viewer) { draw2d(); return; }
  viewer.setRoom(zs.room); viewer.setLayout(layout); viewer.setZones([], {}); refreshIds(true); applyLayers();
  $('#vmsg', root).textContent = `Layout revision ${layoutRev} · ${layout.filter(o => !o.measured).length} of ${layout.length} objects approximate · ` +
    `furniture is approximate, not measured`;
}

function applyLayers() {
  if (!viewer) return;
  const g = viewer.groups;
  g.furniture.visible = layers.furniture; g.people.visible = layers.people; g.zones.visible = layers.zones;
  g.cameras.visible = layers.cameras; g.trails.visible = layers.trails; g.uncertainty.visible = layers.uncertainty;
  if (idGroup) idGroup.visible = layers.ids;
}

// ------------------------------------------------------------------ desk / chair numbers (display only, never saved)
let idGroup = null, idSig = '', idT = 0;
function refreshIds(force) {
  if (!viewer) return;
  const T = viewer.THREE;
  if (!idGroup) { idGroup = new T.Group(); viewer.scene.add(idGroup); }
  idGroup.visible = layers.ids;
  const items = layout.filter(o => o.type === 'desk' || o.type === 'chair');
  const sig = items.map(o => [o.id, o.type, o.x, o.y, o.rot].join(',')).join(';');
  if (!force && sig === idSig) return;
  idSig = sig;
  for (const c of [...idGroup.children]) { idGroup.remove(c); THREEmod.disposeTree(c); }
  const ids = assignIds(layout);
  for (const o of items) {
    const isDesk = o.type === 'desk', c = isDesk ? null : ids.chairs[o.id];
    const text = isDesk ? ids.desks[o.id] : c.label + (c.desk ? ' · ' + c.desk : '');
    const s = THREEmod.makeLabel(text, isDesk ? 'rgba(28,93,138,.94)' : 'rgba(24,104,72,.94)');
    s.scale.set(isDesk ? 0.8 : 0.85, isDesk ? 0.15 : 0.16, 1);
    const [x, y, z] = worldToRender(o.x, o.y, isDesk ? 1.0 : 1.2); s.position.set(x - 0.2, y, z); idGroup.add(s);
    if (!isDesk) {                                                       // the way the chair faces
      const [fx, fy] = chairFacing(o), [ax, ay, az] = worldToRender(o.x, o.y, 0.08);
      idGroup.add(new T.ArrowHelper(new T.Vector3(fx, 0, -fy), new T.Vector3(ax, ay, az), 0.65, 0x39d98a, 0.2, 0.13));
    }
  }
}

// ------------------------------------------------------------------ live people (from the spatial service)
const zoneLive = {};                                                        // camera -> {t, items: [{id, zones, states}]}
function onMsg(d) {
  if (d.type === 'spatial') {
    for (const p of d.people) {
      if (!p.world) continue;                                   // unknown position: no avatar (not guessed)
      const key = `${p.cam}|${p.epoch}|${p.tid}|${p.gen}`;
      let e = people.get(key);
      if (e && (p.frame <= e.lastFrame && d.epoch === e.data.epoch)) continue;   // out of order / duplicate
      if (!e) { e = {key, pos: [...p.world]}; people.set(key, e); }
      e.data = p; e.lastFrame = p.frame; e.target = [...p.world]; e.seenAt = p.t; e.recv = performance.now() / 1000;
      e.trail = (e.trail || []).concat([[...p.world, p.t]]).filter(x => p.t - x[2] < 5);
    }
  } else if (d.type === 'tracks') {                                          // who is inside a danger zone right now (per camera)
    zoneLive[d.camera] = {t: performance.now() / 1000, items: (d.tracks || []).filter(t => t.zone && (t.zone.zones || []).length)
      .map(t => ({id: t.id, zones: t.zone.zones, states: t.zone.states || []}))};
    updateLiveOccupancy(d.camera, d.tracks || []);
  } else if (d.type === 'zone_event' || d.type === 'zone_event_end') { load().then(() => { paintSide(); }).catch(() => {}); }
}

function prunePeople() {
  const now = performance.now() / 1000;
  for (const [k, e] of people) if (now - e.recv > 6) { disposePerson(e); people.delete(k); }
}

// ---- one figure per person on screen. DISPLAY ONLY: nothing here changes detections, events or alerts.
//  * hand-over: a lost track is dropped as soon as a new track of the SAME camera appears within 1.2 m (the tracker gave
//    the same person a new number);
//  * two cameras: an observation of another camera within 1.6 m is drawn as one figure (the better position wins and its
//    label says "+ camera"). The pairing is sticky until they are 2.2 m apart. No identity is claimed.
const MERGE_M = 1.6, MERGE_KEEP_M = 2.2, HANDOVER_M = 1.2;
const dist2 = (a, b) => Math.hypot(a.pos[0] - b.pos[0], a.pos[1] - b.pos[1]);
const posQuality = e => ({ground_contact: 0, ankle_uncertain: 1, box_bottom: 2}[e.data.src] ?? 3);
let mergeOf = new Map();                                                 // secondary key -> primary key
function computeHidden(now) {
  const hid = new Map(), live = [], stale = [];
  for (const e of people.values()) { e.also = []; (now - e.recv > 2.0 ? stale : live).push(e); }
  if (!layers.merge) return hid;
  for (const s of stale) if (now - s.recv < 6 && live.some(l => l.data.cam === s.data.cam && dist2(l, s) < HANDOVER_M)) hid.set(s, 'handover');
  const byKey = new Map(live.map(e => [e.key, e]));
  for (const [sec, pri] of [...mergeOf]) {                                 // keep an existing pairing while they stay close
    const a = byKey.get(sec), b = byKey.get(pri);
    if (a && b && dist2(a, b) < MERGE_KEEP_M) { hid.set(a, 'merged'); b.also.push(a.data.cam); } else mergeOf.delete(sec);
  }
  const cand = [];
  for (let i = 0; i < live.length; i++) for (let j = i + 1; j < live.length; j++) {
    const a = live[i], b = live[j];
    if (a.data.cam === b.data.cam || hid.has(a) || hid.has(b) || [...mergeOf].some(([s, p]) => s === a.key || p === a.key || s === b.key || p === b.key)) continue;
    const d = dist2(a, b); if (d < MERGE_M) cand.push([d, a, b]);
  }
  cand.sort((x, y) => x[0] - y[0]);
  const used = new Set();
  for (const [, a, b] of cand) {
    if (used.has(a) || used.has(b)) continue;
    used.add(a); used.add(b);
    const aWins = posQuality(a) < posQuality(b) || (posQuality(a) === posQuality(b) && (a.data.sigma ?? 9) <= (b.data.sigma ?? 9));
    const [p, s] = aWins ? [a, b] : [b, a];
    mergeOf.set(s.key, p.key); hid.set(s, 'merged'); p.also.push(s.data.cam);
  }
  return hid;
}
function figureCount() {
  const now = performance.now() / 1000;
  return [...people.values()].filter(e => !e.hidden && now - e.recv <= 2.0).length;
}

function disposePerson(e) {
  if (!viewer) return;
  for (const n of [e.av, e.label, e.ring, e.trailLine]) if (n) { n.parent && n.parent.remove(n); THREEmod.disposeTree(n); }
}

// What each figure is doing. Every label is an ESTIMATE from position, body pose and the phone / sleep detectors.
const ACT = {
  walking: ['Walking', 0x5cc8ff, 0xffffff], standing: ['Standing', 0xaab4c0, 0xffffff], sitting: ['Sitting', 0x7fd6b4, 0xffffff],
  working: ['Working at desk', 0x6fdc8c, 0xd2f5da], phone: ['On phone', 0xff6b6b, 0xffc4c4],
  resting: ['Resting posture (possible)', 0xb48cff, 0xe0d2ff], reclining: ['Reclining', 0xb48cff, 0xe0d2ff],
  unknown: ['Position only', 0x77808c, 0xd0d4da]};
const hex = n => '#' + n.toString(16).padStart(6, '0');
const shade = n => `rgba(${(n >> 16 & 255) * .5 | 0},${(n >> 8 & 255) * .5 | 0},${(n & 255) * .5 | 0},.92)`;   // dark label of the activity colour

function deskDistance(x, y) {                                            // metres from a point to the nearest desk footprint
  let best = Infinity;
  for (const o of layout) {
    if (o.type !== 'desk') continue;
    const th = (o.rot || 0) * Math.PI / 180, dx = x - o.x, dy = y - o.y;
    const lx = dx * Math.cos(th) + dy * Math.sin(th), lz = dx * Math.sin(th) - dy * Math.cos(th);   // inverse of the layout rotation
    best = Math.min(best, Math.hypot(Math.max(Math.abs(lx) - o.w / 2, 0), Math.max(Math.abs(lz) - o.d / 2, 0)));
  }
  return best;
}

function stillFor(e, secs) {                                             // no more than 0.6 m of movement over the last `secs` seconds
  const tr = e.trail || [];
  if (tr.length < 5) return false;
  const last = tr[tr.length - 1], from = tr.filter(q => last[2] - q[2] <= secs);
  return from.length >= 4 && (last[2] - from[0][2]) >= secs * 0.6 && from.every(q => Math.hypot(q[0] - last[0], q[1] - last[1]) <= 0.6);
}

function nearestChair(x, y, within) {
  let best = null, bd = within;
  for (const o of layout) if (o.type === 'chair') { const d = Math.hypot(o.x - x, o.y - y); if (d < bd) { bd = d; best = o; } }
  return best;
}

function activityOf(e, stale) {
  const p = e.data;
  if (stale) return 'unknown';
  if (p.phone === 'active') return 'phone';
  if (p.rest) return 'resting';
  // hips hidden behind the desk give no posture, so "sitting or unknown, staying put within 1.2 m of a desk" counts as working
  if ((p.state === 'sitting' || p.state === 'unknown') && stillFor(e, 3) && deskDistance(e.pos[0], e.pos[1]) <= 1.2) return 'working';
  return ACT[p.state] ? p.state : 'unknown';
}

function paintLegend() {
  const el = $('#plegend', root); if (!el) return;
  const now = performance.now() / 1000, n = {};
  for (const e of people.values()) if (now - e.recv <= 2.0 && !e.hidden) { const a = e.act || 'unknown'; n[a] = (n[a] || 0) + 1; }
  const total = Object.values(n).reduce((a, b) => a + b, 0);
  el.innerHTML = `<span class="faint" style="font-size:12px">${total ? `${total} live · ` : 'Nobody in view · '}estimated</span>` +
    Object.entries(ACT).filter(([k]) => k !== 'reclining').map(([k, [lab, col]]) =>
      `<span style="display:inline-flex;align-items:center;gap:5px;font-size:12px;opacity:${n[k] ? 1 : .45}">` +
      `<i style="width:9px;height:9px;border-radius:50%;background:${hex(col)};display:inline-block"></i>${esc(lab)}${n[k] ? ` <b>${n[k]}</b>` : ''}</span>`).join('');
}

let phase = 0;
function animate() {
  const T = viewer.THREE, now = performance.now() / 1000;
  phase += 0.12;
  if (now - idT > 1) { idT = now; refreshIds(false); }               // follows layout edits within a second
  const hid = computeHidden(now);
  for (const e of people.values()) {
    const age = now - e.recv, p = e.data;
    e.hidden = hid.has(e);
    if (e.hidden) { if (e.av) { e.av.visible = false; e.ring.visible = false; } if (e.label) e.label.visible = false; continue; }
    if (e.av) { e.av.visible = true; e.ring.visible = true; }
    if (e.label) e.label.visible = true;
    const stale = age > 2.0;                                           // no evidence for 2 s: stop, fade, last-seen marker
    if (!e.av) {
      e.av = THREEmod.buildAvatar(p.auth ? 0xe8e8e8 : 0x9aa4b2); viewer.groups.people.add(e.av);
      e.ring = new T.Mesh(new T.RingGeometry(0.9, 1, 32), new T.MeshBasicMaterial({color: 0x5cc8ff, transparent: true, opacity: 0.5, side: T.DoubleSide}));
      e.ring.rotation.x = -Math.PI / 2; viewer.groups.uncertainty.add(e.ring);
      e.av.userData.key = e.key;
    }
    // bounded interpolation toward the latest measured position (never extrapolated past it)
    const k = Math.min(1, 0.25);
    e.pos[0] += (e.target[0] - e.pos[0]) * k; e.pos[1] += (e.target[1] - e.pos[1]) * k;
    const [rx, ry, rz] = worldToRender(e.pos[0], e.pos[1], 0);
    e.av.position.set(rx, ry, rz);
    const st = stale ? 'unknown' : p.state;
    const act = activityOf(e, stale);
    e.act = act;
    THREEmod.poseAvatar(e.av, act === 'resting' ? 'reclining' : (act === 'working' ? 'sitting' : st), st === 'walking' ? phase : 0, act);
    e.av.userData.mat.color.setHex(ACT[act][2]); e.ring.material.color.setHex(ACT[act][1]);
    if (p.state === 'walking' && !stale && e.trail.length > 1) {             // face along measured motion only
      const a = e.trail[e.trail.length - 2], b = e.trail[e.trail.length - 1];
      if (Math.hypot(b[0] - a[0], b[1] - a[1]) > 0.05) e.av.rotation.y = Math.atan2(b[0] - a[0], -(b[1] - a[1]));   // front is local +z, render z = -world y
    } else if (!stale && (act === 'working' || act === 'sitting' || act === 'phone' || act === 'resting')) {
      const c = nearestChair(e.pos[0], e.pos[1], 0.9);                            // seated: faces the way its chair faces
      if (c) { const [fx, fy] = chairFacing(c); e.av.rotation.y = Math.atan2(fx, -fy); }
    }
    e.av.userData.mat.opacity = stale ? Math.max(0.15, 0.6 - (age - 2) * 0.05) : (p.auth ? 1 : 0.6);
    const sig = Math.max(0.15, p.sigma || 0.5);
    e.ring.position.set(rx, 0.015, rz); e.ring.scale.setScalar(sig);
    const text = `${ACT[act][0]} · ${p.cam} #${p.tid}${e.also.length ? ' + ' + e.also.join(' + ') : ''}${stale ? ` · lost ${Math.round(age)} s` : ''}${p.auth ? '' : ' · est.'}`;
    if (e.labelText !== text && (!e.labelAt || now - e.labelAt > 0.5)) {
      if (e.label) { e.label.parent.remove(e.label); THREEmod.disposeTree(e.label); }
      e.label = THREEmod.makeLabel(text, shade(ACT[act][1])); viewer.groups.people.add(e.label);
      e.labelText = text; e.labelAt = now;
    }
    if (e.label) e.label.position.set(rx, 2.0, rz);
    if (layers.trails && e.trail.length > 1) {
      if (e.trailLine) { e.trailLine.parent.remove(e.trailLine); e.trailLine.geometry.dispose(); }
      e.trailLine = new T.Line(new T.BufferGeometry().setFromPoints(e.trail.map(([x, y]) => new T.Vector3(...worldToRender(x, y, 0.03)))),
        new T.LineBasicMaterial({color: 0x5cc8ff})); viewer.groups.trails.add(e.trailLine);
    }
  }
}

const worldZones = () => zs.zones.filter(z => (z.space || 'world') === 'world');   // image zones live on one camera's picture

// ------------------------------------------------------------------ direct 3D editing of furniture
const undoStack = [];
let baseline = null;                         // layout JSON at the last committed change
function snapshot() { return JSON.stringify(layout); }
function beginChange() { if (baseline === null) baseline = snapshot(); }
function endChange() { if (baseline !== null && baseline !== snapshot()) { undoStack.push(baseline); if (undoStack.length > 50) undoStack.shift(); dirtyLayout = true; } baseline = null; paintEdState(); }
function selObj() { return selected && selected.kind === 'object' ? layout.find(x => x.id === selected.id) : null; }

function onEdit(r) {                          // from the gizmo (live) and at drag end (final, with baked size)
  const o = layout.find(x => x.id === r.id); if (!o) return;
  beginChange();
  Object.assign(o, {x: r.x, y: r.y, rot: r.rot}, r.w != null && r.final ? {w: r.w, d: r.d, h: r.h} : {});
  if (r.final) { if (r.w != null && viewer) viewer.setLayout(layout); endChange(); }
}

function applyChange(fn) { beginChange(); fn(); if (viewer) viewer.setLayout(layout); endChange(); }

function setGizmo(m) {
  if (!viewer) return;
  viewer.setMode(m); $$('[data-gz]', root).forEach(b => b.setAttribute('aria-pressed', b.dataset.gz === m));
}
function duplicateSel() {
  const o = selObj(); if (!o) { toast('Select an object first.', 'warn'); return; }
  const n = {...o, id: o.type + Date.now().toString(36), x: +(o.x + 0.5).toFixed(2), y: +(o.y + 0.5).toFixed(2), measured: false};
  applyChange(() => layout.push(n)); selected = {kind: 'object', id: n.id}; if (viewer) viewer.select(n.id); paintSide();
}
function deleteSel() {
  const o = selObj(); if (!o) { toast('Select an object first.', 'warn'); return; }
  applyChange(() => { layout = layout.filter(x => x !== o); }); selected = null; if (viewer) viewer.deselect(); paintSide();
}
function undo() {
  const prev = undoStack.pop(); if (!prev) { toast('Nothing to undo.'); return; }
  layout = JSON.parse(prev); dirtyLayout = true; if (viewer) viewer.setLayout(layout); paintEdState(); paintSide();
}
async function saveLayout() {
  try { const r = await api('/api/scene', {method: 'PUT', body: {objects: layout, revision: layoutRev, provenance: DEFAULT_LAYOUT_PROVENANCE}});
    layoutRev = r.revision; dirtyLayout = false; undoStack.length = 0; toast('Layout saved.', 'ok'); paintEdState();
  } catch (e) { toast(`Not saved: ${e.message}`, 'err', 7000); }
}
function paintEdState() {
  const el = $('#edState', root); if (!el) return;
  const o = selObj();
  el.textContent = `${o ? `${o.label || o.type} selected · ` : 'Click furniture to select · '}${dirtyLayout ? 'unsaved changes' : `saved (rev ${layoutRev})`}`;
  el.style.color = dirtyLayout ? 'var(--warn)' : '';
}
function onKey(e) {
  if (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT') return;
  const k = e.key.toLowerCase(), o = selObj();
  if ((e.ctrlKey || e.metaKey) && k === 'z') { e.preventDefault(); undo(); return; }
  if (k === 'm') setGizmo('translate'); else if (k === 'r') setGizmo('rotate'); else if (k === 's') setGizmo('scale');
  else if (k === 'escape') { selected = null; if (viewer) viewer.deselect(); paintSide(); paintEdState(); }
  else if (!o) return;
  else if (k === 'delete' || k === 'backspace') deleteSel();
  else if (k === 'd') duplicateSel();
  else if (k === 'q' || k === 'e') applyChange(() => { o.rot = ((o.rot || 0) + (k === 'q' ? 15 : -15) + 360) % 360; });
  else if (k.startsWith('arrow')) {
    e.preventDefault(); const st = e.shiftKey ? 0.5 : 0.05;
    applyChange(() => { if (k === 'arrowleft') o.x -= st; if (k === 'arrowright') o.x += st; if (k === 'arrowup') o.y += st; if (k === 'arrowdown') o.y -= st;
      o.x = +o.x.toFixed(3); o.y = +o.y.toFixed(3); });
  }
  else return;
  e.preventDefault();
}

// ------------------------------------------------------------------ picking + drawing
function onPick({hit, point}) {
  const u = hit.userData;
  if (drawing && canEdit && (u.kind === 'floor' || u.kind === 'zone')) {
    const wx = point.x, wy = -point.z;
    if (!drawing.a) { drawing.a = [wx, wy]; toast('Now click the opposite corner.'); return; }
    const [x1, y1] = drawing.a, lx = Math.min(x1, wx), hx = Math.max(x1, wx), ly = Math.min(y1, wy), hy = Math.max(y1, wy);
    drawing = null;
    if (hx - lx < 0.2 || hy - ly < 0.2) { toast('Zone too small.', 'warn'); return; }
    zs.zones.push({id: 'z' + Date.now().toString(36), name: `Zone ${zs.zones.length + 1}`, enabled: true, cameras: [],
      polygon: [[lx, ly], [hx, ly], [hx, hy], [lx, hy]].map(p => p.map(v => +v.toFixed(2))), confirm_s: 2.0, exit_s: 1.5,
      max_gap_s: 0.6, min_obs: 3, margin_m: 0.15, max_sigma_m: 0.4, notify: 'dashboard'});
    dirtyZones = true; if (viewer) viewer.setZones([], {}); paintSide(); return;
  }
  selected = u.kind === 'person' ? {kind: 'person', key: hit.userData.key} : u.kind === 'object' ? {kind: 'object', id: u.obj.id}
    : u.kind === 'zone' ? {kind: 'zone', id: u.zone.id} : null;
  if (viewer) { if (selected && selected.kind === 'object') viewer.select(selected.id); else viewer.deselect(); }
  $('#v3d', root).focus({preventScroll: true}); paintEdState();
  paintSide();
}

// ------------------------------------------------------------------ point in polygon & live occupancy
function pointInPoly(pt, poly) {
  if (!poly || !poly.length) return false;
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const xi = poly[i][0], yi = poly[i][1], xj = poly[j][0], yj = poly[j][1];
    if (((yi > pt[1]) !== (yj > pt[1])) && (pt[0] < (xj - xi) * (pt[1] - yi) / (yj - yi) + xi)) inside = !inside;
  }
  return inside;
}

function updateLiveOccupancy(cam, tracks) {
  if (!zs || !zs.zones) return;
  const zones = zs.zones.filter(z => z.enabled && (z.cameras || []).includes(cam));
  for (const z of zones) {
    if (!liveOccupancy[z.id]) liveOccupancy[z.id] = new Set();
    liveOccupancy[z.id].clear();
  }
  for (const tr of tracks) {
    if (tr.zone && Array.isArray(tr.zone.zones)) {
      for (let i = 0; i < tr.zone.zones.length; i++) {
        const zid = tr.zone.zones[i];
        const state = (tr.zone.states && tr.zone.states[i]) || 'inside';
        if (state === 'inside' || state === 'candidate_inside' || state === 'candidate_exit') {
          if (!liveOccupancy[zid]) liveOccupancy[zid] = new Set();
          liveOccupancy[zid].add(tr.id);
        }
      }
    }
    if (tr.box) {
      const foot = [(tr.box[0] + tr.box[2]) / 2, tr.box[3]];
      for (const z of zones) {
        if (z.polygon && pointInPoly(foot, z.polygon)) {
          if (!liveOccupancy[z.id]) liveOccupancy[z.id] = new Set();
          liveOccupancy[z.id].add(tr.id);
        }
      }
    }
  }
  refreshLiveUI();
}

// ------------------------------------------------------------------ side panel: Live Zones
let sideBound = false;
let camAnimId = null;

function smoothMoveCamera(targetCamPos, targetLookAt, durationMs = 450) {
  if (!viewer || !viewer.camera || !viewer.controls) return;
  if (camAnimId) {
    cancelAnimationFrame(camAnimId);
    camAnimId = null;
  }
  const T = viewer.THREE;
  const startPos = viewer.camera.position.clone();
  const startTgt = viewer.controls.target.clone();
  const endPos = new T.Vector3(...targetCamPos);
  const endTgt = new T.Vector3(...targetLookAt);
  const startTime = performance.now();

  function animate(now) {
    const elapsed = now - startTime;
    const progress = Math.min(1.0, elapsed / durationMs);
    // Smooth ease-out cubic
    const ease = 1 - Math.pow(1 - progress, 3);

    viewer.camera.position.lerpVectors(startPos, endPos, ease);
    viewer.controls.target.lerpVectors(startTgt, endTgt, ease);
    viewer.controls.update();

    if (progress < 1.0) {
      camAnimId = requestAnimationFrame(animate);
    } else {
      camAnimId = null;
    }
  }
  camAnimId = requestAnimationFrame(animate);
}

function focus3DCamera(cam) {
  if (!viewer || !viewer.controls || !viewer.camera) return;
  if (cam === 'all') {
    const [cx, , cz] = worldToRender(6.0, 4.0, 0);
    const span = 12;
    const endPos = [cx + span * 0.35, span * 0.75, cz + span * 0.85];
    const endTgt = [cx, 0, cz];
    smoothMoveCamera(endPos, endTgt);
    return;
  }
  if (cam === 'office1') {
    // Exact vantage point requested: looking from high-X, high-Y lounge entrance
    // towards the office workstations (shelves in right foreground, TV & poufs on left)
    const endTgt = worldToRender(5.2, 3.6, 1.0);
    const endPos = worldToRender(10.6, 9.4, 5.8);
    smoothMoveCamera(endPos, endTgt);
  } else if (cam === 'office2') {
    // Desk area front perspective
    const endTgt = worldToRender(4.0, 2.5, 0.8);
    const endPos = worldToRender(6.5, -1.8, 4.8);
    smoothMoveCamera(endPos, endTgt);
  }
}

function setCameraFilter(cam) {
  selectedCam = cam;
  focus3DCamera(cam);
  paintSide();
}

function bindSideEvents() {
  const el = $('#side', root);
  if (!el || sideBound) return;
  sideBound = true;

  el.addEventListener('click', e => {
    const btn = e.target.closest('[data-cam-filter]');
    if (btn) {
      e.preventDefault();
      e.stopPropagation();
      setCameraFilter(btn.dataset.camFilter);
      return;
    }
    const desel = e.target.closest('#tw-desel');
    if (desel) {
      e.preventDefault();
      e.stopPropagation();
      selected = null;
      if (viewer) viewer.deselect();
      paintEdState();
      paintSide();
      return;
    }
  });
}

function refreshLiveUI() {
  if (!root) return;
  const zones = (zs && zs.zones) || [];
  const cams = (data && data.cameras) || [];

  let totalInside = 0;
  for (const z of zones) {
    totalInside += (liveOccupancy[z.id]?.size || 0);
  }

  const badgeEl = $('#tw-headcount-badge', root);
  if (badgeEl) {
    if (totalInside > 0) {
      badgeEl.innerHTML = `<span class="dot" style="background:#52c41a;animation:pulse 1.2s infinite"></span> <b>${totalInside}</b> inside`;
      badgeEl.className = 'pill accent';
    } else {
      badgeEl.textContent = 'All empty';
      badgeEl.className = 'pill';
    }
  }

  const allBadge = $('#tw-cam-badge-all', root);
  if (allBadge) {
    allBadge.textContent = totalInside;
    allBadge.style.display = totalInside > 0 ? '' : 'none';
  }

  for (const c of cams) {
    let cOcc = 0;
    for (const z of zones) {
      if ((z.cameras || []).includes(c)) cOcc += (liveOccupancy[z.id]?.size || 0);
    }
    const cBadge = $(`#tw-cam-badge-${c}`, root);
    if (cBadge) {
      cBadge.textContent = cOcc;
      cBadge.style.display = cOcc > 0 ? '' : 'none';
    }
  }

  for (const z of zones) {
    const occSet = liveOccupancy[z.id];
    const occCount = occSet?.size || 0;
    const trackIds = occSet ? [...occSet] : [];

    const occEl = $(`#occ-badge-${z.id}`, root);
    if (occEl) {
      if (occCount > 0) {
        occEl.innerHTML = `<span class="dot" style="background:#52c41a;animation:pulse 1.2s infinite"></span> ${occCount} inside`;
        occEl.className = 'pill accent live-pulse';
        occEl.style.cssText = 'font-size:11px;font-weight:600;background:rgba(82,196,26,0.15);color:#52c41a;border:1px solid rgba(82,196,26,0.35)';
      } else {
        occEl.textContent = 'Empty';
        occEl.className = 'pill';
        occEl.style.cssText = 'font-size:11px;opacity:0.45';
      }
    }

    const tracksEl = $(`#occ-tracks-${z.id}`, root);
    if (tracksEl) {
      if (occCount > 0) {
        tracksEl.style.display = '';
        tracksEl.innerHTML = `
          <div style="font-size:11px;font-weight:600;color:#52c41a;margin-bottom:4px;display:flex;align-items:center;gap:5px">
            <span class="dot" style="background:#52c41a"></span> Live detected (${trackIds.length}):
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:5px">
            ${trackIds.map(tid => `<span style="display:inline-flex;align-items:center;padding:1px 6px;border-radius:4px;background:rgba(82,196,26,0.18);color:#52c41a;font-size:11px;font-weight:600;font-family:var(--font-mono)">Person #${tid}</span>`).join('')}
          </div>
        `;
      } else {
        tracksEl.style.display = 'none';
        tracksEl.innerHTML = '';
      }
    }
  }
}

function paintSide() {
  const el = $('#side', root); if (!el) return;
  const zones = (zs && zs.zones) || [];
  const cams = (data && data.cameras) || [];
  const sel = selected && selected.kind === 'person' ? people.get(selected.key) : null;

  const camOccCount = c => {
    let count = 0;
    for (const z of zones) {
      if ((z.cameras || []).includes(c)) count += (liveOccupancy[z.id]?.size || 0);
    }
    return count;
  };

  let totalInside = 0;
  for (const z of zones) {
    totalInside += (liveOccupancy[z.id]?.size || 0);
  }

  let html = '';

  // If a 3D avatar person is clicked/selected
  if (sel) {
    const act = ACT[sel.act || sel.data.state] || ACT.unknown;
    html += `
      <div class="tw-card" style="margin-bottom:12px;border:1px solid var(--accent);background:var(--surface-2);border-radius:8px;padding:12px">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <b>${esc(sel.data.cam)} #${sel.data.tid}</b>
          <button class="btn ghost sm" id="tw-desel" style="padding:2px 8px;font-size:11px">Deselect</button>
        </div>
        <div class="faint" style="font-size:12px;margin-top:4px">
          ${esc(act[0])} · ± ${sel.data.sigma ?? '?'} m · seen ${fmtT(sel.data.t)} (${esc(TZ)})
        </div>
      </div>
    `;
  }

  // Camera filter toolbar (full-width sleek segmented tabs)
  html += `
    <div class="tw-cam-bar" style="display:flex;width:100%;background:rgba(255,255,255,0.05);border:1px solid var(--border);border-radius:8px;padding:3px;gap:4px;margin-bottom:14px;box-sizing:border-box">
      <button type="button" data-cam-filter="all" aria-pressed="${selectedCam === 'all'}" style="flex:1;height:34px;display:inline-flex;align-items:center;justify-content:center;border-radius:6px;border:none;cursor:pointer;font-size:12px;font-weight:${selectedCam === 'all' ? '700' : '500'};background:${selectedCam === 'all' ? 'var(--surface-3, #2f343e)' : 'transparent'};color:${selectedCam === 'all' ? '#fff' : 'var(--text-2, #9aa4b2)'};box-shadow:${selectedCam === 'all' ? '0 1px 4px rgba(0,0,0,0.4)' : 'none'};transition:all .15s ease">
        <span>All</span>
        <span id="tw-cam-badge-all" style="padding:1px 6px;font-size:10px;height:16px;line-height:14px;border-radius:10px;font-weight:700;background:#52c41a;color:#fff;margin-left:5px;${totalInside > 0 ? '' : 'display:none'}">${totalInside}</span>
      </button>
      ${cams.map(c => {
        const cOcc = camOccCount(c);
        const isActive = selectedCam === c;
        return `
          <button type="button" data-cam-filter="${esc(c)}" aria-pressed="${isActive}" style="flex:1;height:34px;display:inline-flex;align-items:center;justify-content:center;border-radius:6px;border:none;cursor:pointer;font-size:12px;font-weight:${isActive ? '700' : '500'};background:${isActive ? 'var(--surface-3, #2f343e)' : 'transparent'};color:${isActive ? '#fff' : 'var(--text-2, #9aa4b2)'};box-shadow:${isActive ? '0 1px 4px rgba(0,0,0,0.4)' : 'none'};transition:all .15s ease">
            <span>${esc(c)}</span>
            <span id="tw-cam-badge-${esc(c)}" style="padding:1px 6px;font-size:10px;height:16px;line-height:14px;border-radius:10px;font-weight:700;background:#52c41a;color:#fff;margin-left:5px;${cOcc > 0 ? '' : 'display:none'}">${cOcc}</span>
          </button>
        `;
      }).join('')}
    </div>
  `;

  // Filtered zones list
  const filteredZones = selectedCam === 'all'
    ? zones
    : zones.filter(z => (z.cameras || []).includes(selectedCam));

  if (!filteredZones.length) {
    html += `<div class="empty" style="padding:32px 16px;text-align:center">${selectedCam === 'all' ? 'No zones configured yet.' : `No zones configured for ${esc(selectedCam)}.`}</div>`;
  } else {
    html += `<div class="tw-zones-list" style="display:flex;flex-direction:column;gap:10px">`;
    for (const z of filteredZones) {
      const tcfg = TYPE_CONFIG[z.zone_type || 'hazard'] || TYPE_CONFIG.hazard;
      const occSet = liveOccupancy[z.id];
      const occCount = occSet?.size || 0;
      const trackIds = occSet ? [...occSet] : [];
      const cam = (z.cameras && z.cameras.length) ? z.cameras.join(', ') : 'all';

      html += `
        <div class="tw-card" style="border-left:4px solid ${tcfg.col};padding:14px;background:var(--surface-1);border-radius:8px;border-top:1px solid var(--border);border-right:1px solid var(--border);border-bottom:1px solid var(--border);position:relative">
          <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:8px">
            <div>
              <div style="font-weight:600;font-size:14px;color:var(--text-1)">${esc(z.name)}</div>
              <div style="display:flex;align-items:center;gap:6px;margin-top:4px">
                <span class="pill" style="font-size:10px;padding:2px 6px;color:${tcfg.col};border-color:${tcfg.col}40;background:${tcfg.col}12">
                  ${icon(tcfg.ic, 'sm')}${tcfg.label}
                </span>
                <span class="faint" style="font-size:11px">Cam: <b>${esc(cam)}</b></span>
              </div>
            </div>
            <div>
              <span id="occ-badge-${esc(z.id)}" class="pill ${occCount > 0 ? 'accent live-pulse' : ''}" style="font-size:11px;${occCount > 0 ? 'font-weight:600;background:rgba(82,196,26,0.15);color:#52c41a;border:1px solid rgba(82,196,26,0.35)' : 'opacity:0.45'}">
                ${occCount > 0 ? `<span class="dot" style="background:#52c41a"></span> ${occCount} inside` : 'Empty'}
              </span>
            </div>
          </div>

          <div id="occ-tracks-${esc(z.id)}" style="${occCount > 0 ? '' : 'display:none;'}margin-top:10px;padding:8px 10px;background:rgba(82,196,26,0.08);border:1px solid rgba(82,196,26,0.2);border-radius:6px">
            ${occCount > 0 ? `
              <div style="font-size:11px;font-weight:600;color:#52c41a;margin-bottom:4px;display:flex;align-items:center;gap:5px">
                <span class="dot" style="background:#52c41a"></span> Live detected (${trackIds.length}):
              </div>
              <div style="display:flex;flex-wrap:wrap;gap:5px">
                ${trackIds.map(tid => `<span style="display:inline-flex;align-items:center;padding:1px 6px;border-radius:4px;background:rgba(82,196,26,0.18);color:#52c41a;font-size:11px;font-weight:600;font-family:var(--font-mono)">Person #${tid}</span>`).join('')}
              </div>
            ` : ''}
          </div>

          <div style="display:flex;align-items:center;justify-content:space-between;margin-top:10px;padding-top:8px;border-top:1px solid var(--border);font-size:11px" class="faint">
            <span>${z.confirm_s || 2}s confirm · ${z.rule === 'anyone' ? 'Anyone inside' : 'Standing only'}</span>
            <span style="font-family:var(--font-mono)">v${z.version || 1}</span>
          </div>
        </div>
      `;
    }
    html += `</div>`;
  }

  el.innerHTML = html;
  bindSideEvents();
  refreshLiveUI();
}

async function saveZones() {
  try {
    const r = await api('/api/zones', {method: 'PUT', body: {zoneset: zs, version: zsVersion}});
    zs = r.zoneset; zsVersion = r.version; dirtyZones = false; await load(); rebuild(); paintSide();
    toast('Zones saved.', 'ok');
    return true;
  } catch (e) { toast(`Not saved: ${e.message}`, 'err', 8000); return false; }
}

// ------------------------------------------------------------------ 2D fallback (no WebGL)
function draw2d() {
  const cv = $('#c2d', root); if (!cv) return;
  const r = cv.getBoundingClientRect(); cv.width = r.width; cv.height = r.height;
  const g = cv.getContext('2d'), s = Math.min((r.width - 40) / zs.room.width_m, (r.height - 40) / zs.room.depth_m);
  const P = (x, y) => [20 + x * s, r.height - 20 - y * s];
  g.fillStyle = '#c9a67a'; g.fillRect(...P(0, zs.room.depth_m), zs.room.width_m * s, zs.room.depth_m * s);
  for (const o of layout) { const [x, y] = P(o.x - o.w / 2, o.y + o.d / 2); g.fillStyle = '#2a2c30'; g.fillRect(x, y, o.w * s, o.d * s); }
  for (const e of people.values()) { const [x, y] = P(...e.target); g.fillStyle = hex((ACT[activityOf(e, false)] || ACT.unknown)[1]); g.beginPath(); g.arc(x, y, 6, 0, 7); g.fill(); }
}
