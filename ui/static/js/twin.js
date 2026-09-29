// Digital twin: 3D office (Three.js), live anonymous people, danger zones (floor-position occupancy), calibration
// wizard, layout editor, events + review. SUPPLEMENTARY monitoring - not a safety system. Nothing here decides
// alerts: the backend state machine does; avatars are visualizations of ESTIMATED state, not motion capture.
import {$, $$, api, esc, icon, live, toast} from './core.js';
import {DEFAULT_LAYOUT, DEFAULT_LAYOUT_PROVENANCE} from './office_layout.js';
import {projectH, worldToRender} from './spatial.js';
import {assignIds, chairFacing} from './layout_ids.js';
import {openZoneEditor} from './zone_editor.js';

let root, data, zs, zsVersion, layout, layoutRev, canEdit, viewer = null, THREEmod = null, fallback = false;
let unsub = [], timers = [];
const layers = {furniture: true, people: true, zones: true, cameras: true, trails: false, uncertainty: true, ids: true, merge: true};
const LAYER_LABEL = {ids: 'IDs', merge: 'Merge cameras'};
const people = new Map();       // key cam|epoch|tid|gen -> {data, target, pos, av, label, ring, trail, seenAt, lastFrame}
let selected = null, tab = 'status', drawing = null, wiz = null, dirtyZones = false, dirtyLayout = false;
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
      window.__nmTwin = {viewer, layout: () => layout, selected: () => selected, onMsg: m => onMsg(m), people: () => people, ids: () => assignIds(layout), computeHidden: n => computeHidden(n)};   // test hook (like live.js __nmDebug)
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
  timers.push(setInterval(() => { if (!dirtyZones && !dirtyLayout && !wiz) load().then(() => { paintStatus(); paintEvents(); if (viewer) viewer.setZones(viewZones(), statusById()); }).catch(() => {}); }, 10000),
              setInterval(prunePeople, 500));
  if (viewer) viewer.onFrame(animate); else timers.push(setInterval(draw2d, 200));
  timers.push(setInterval(paintLegend, 700));
}

export function unmount() {
  unsub.forEach(u => u()); unsub = []; timers.forEach(clearInterval); timers = [];
  for (const p of people.values()) disposePerson(p);
  people.clear(); mergeOf = new Map();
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
  root.innerHTML = `<style>@media (max-width: 1100px) { .twin-grid { grid-template-columns: minmax(0,1fr) !important } }</style>
  <div class="banner info" style="margin-bottom:12px">${icon('info')}<div><b>Supplementary monitoring, not a safety system.</b>
    Zones use a person's estimated floor position only; they do not replace guards, light curtains, emergency stops or
    safety-rated sensors. Room and furniture are ${data.zoneset.room.measured ? 'measured' : '<b>approximate (not measured)</b>'}.</div></div>
  <div style="display:grid;grid-template-columns:minmax(0,1fr) 360px;gap:14px" class="twin-grid">
    <div class="panel" style="min-width:0">
      <div class="panel-h" style="flex-wrap:wrap;gap:6px"><h2>Office · 3D</h2><div class="spacer"></div>
        <div class="seg" role="group" aria-label="Layers">${Object.keys(layers).map(k =>
          `<button data-layer="${k}" aria-pressed="${layers[k]}"${k === 'ids' ? ' title="Show the number of every desk (D) and chair (C) and the way each chair faces. Display only: nothing is saved."' : k === 'merge' ? ' title="Draw one figure when two cameras see someone at about the same spot, and drop a lost track that a new track replaced. Display only: no identity is claimed and events are unaffected. Off = one figure per camera track."' : ''}>${LAYER_LABEL[k] || k[0].toUpperCase() + k.slice(1)}</button>`).join('')}</div>
        <div class="seg" role="group" aria-label="View"><button id="vPersp" aria-pressed="true">3D</button><button id="vTop" aria-pressed="false">Top</button>
          <button id="vCut" aria-pressed="true" title="Hide walls between you and the room">Cutaway</button><button id="vReset">Reset</button></div></div>
      ${canEdit ? `<div id="edbar" style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;padding:6px 12px;border-bottom:1px solid var(--line, #2a2d31)">
        <span class="faint" style="font-size:12px">Edit furniture:</span>
        <div class="seg" role="group" aria-label="Transform"><button data-gz="translate" aria-pressed="true" title="Move (M)">Move</button>
          <button data-gz="rotate" aria-pressed="false" title="Rotate (R)">Rotate</button><button data-gz="scale" aria-pressed="false" title="Resize (S)">Resize</button></div>
        <button class="btn sm" id="edDup" title="Duplicate (D)">Duplicate</button><button class="btn sm ghost" id="edDel" title="Delete (Del)">${icon('trash', 'sm')}Delete</button>
        <button class="btn sm ghost" id="edUndo" title="Undo (Ctrl+Z)">Undo</button><div style="flex:1"></div>
        <span id="edState" class="faint" style="font-size:12px"></span><button class="btn sm primary" id="edSave">${icon('save', 'sm')}Save layout</button></div>` : ''}
      <div id="plegend" style="display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;padding:6px 12px"></div>
      <div id="v3d" style="height:520px;position:relative;background:#14171a" tabindex="0" aria-label="3D office view. Drag to orbit, right-drag to pan, wheel to zoom. Click furniture to select; M move, R rotate, S resize, D duplicate, Delete, arrows nudge, Q/E turn, Esc deselect."></div>
      <div class="faint" id="vmsg" style="font-size:12px;padding:6px 12px"></div>
    </div>
    <div class="panel" style="min-width:0"><div class="panel-h"><div class="seg" role="tablist">
        ${['status', 'zones', 'calibrate', 'layout', 'cameras', 'events'].map(t => `<button role="tab" data-tab="${t}" aria-pressed="${tab === t}">${t[0].toUpperCase() + t.slice(1)}</button>`).join('')}
      </div></div><div class="panel-b" id="side" style="max-height:600px;overflow:auto"></div></div>
  </div>`;
  $$('[data-layer]', root).forEach(b => b.addEventListener('click', () => { layers[b.dataset.layer] = !layers[b.dataset.layer];
    b.setAttribute('aria-pressed', layers[b.dataset.layer]); applyLayers(); }));
  $$('[data-tab]', root).forEach(b => b.addEventListener('click', () => { tab = b.dataset.tab; $$('[data-tab]', root).forEach(x => x.setAttribute('aria-pressed', x === b)); paintSide(); }));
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
  viewer.setRoom(zs.room); viewer.setLayout(layout); viewer.setZones(viewZones(), statusById()); refreshIds(true); applyLayers();
  $('#vmsg', root).textContent = `Layout revision ${layoutRev} · ${layout.filter(o => !o.measured).length} of ${layout.length} objects approximate · ` +
    `camera frustums not drawn (no camera intrinsics/extrinsics) · people from ${!data.people_cameras || data.people_cameras === 'all' ? 'all cameras' : data.people_cameras}`;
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
  } else if (d.type === 'zone_event' || d.type === 'zone_event_end') { load().then(() => { paintEvents(); paintStatus(); }).catch(() => {}); }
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

// Camera-image zones shown in 3D as an ESTIMATED floor patch: picture -> floor through the camera's calibration (approximate is fine
// for a picture). Skipped when the camera has none or the outline leaves the room (a mapping artefact above the horizon).
function imagePatches() {
  const out = [], fw = (data.frame || {}).width || 2304, fh = (data.frame || {}).height || 1296;
  for (const z of zs.zones) {
    if (z.space !== 'image' || !(z.cameras || []).length) continue;
    const c = (data.calibration || {})[z.cameras[0]] || {}, cal = c.validated && c.validated.H ? c.validated : c.approximate && c.approximate.H ? c.approximate : null;
    if (!cal) continue;
    const poly = z.polygon.map(([x, y]) => projectH(cal.H, x * fw, y * fh));
    const R = zs.room;
    if (poly.some(([x, y]) => !isFinite(x) || !isFinite(y) || x < -2 || y < -2 || x > R.width_m + 2 || y > R.depth_m + 2)) continue;
    out.push({...z, polygon: poly, estimated: true});
  }
  return out;
}
const viewZones = () => worldZones().concat(imagePatches());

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
  if (tab === 'layout') refreshLayoutFields(o);
}

function refreshLayoutFields(o) {
  for (const k of ['x', 'y', 'rot', 'w', 'd', 'h']) { const i = $(`[data-lo="${k}"]`, root); if (i && document.activeElement !== i) i.value = o[k]; }
}

function applyChange(fn) { beginChange(); fn(); if (viewer) viewer.setLayout(layout); endChange(); if (tab === 'layout') paintLayout(); }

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
    layoutRev = r.revision; dirtyLayout = false; undoStack.length = 0; toast('Layout saved.', 'ok'); paintEdState(); if (tab === 'layout') paintLayout();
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
    dirtyZones = true; if (viewer) viewer.setZones(viewZones(), statusById()); tab = 'zones'; paintSide(); return;
  }
  if (layoutMove && canEdit && u.kind === 'floor') {
    const o = layout.find(x => x.id === layoutMove); layoutMove = null;
    if (o) { o.x = +point.x.toFixed(2); o.y = +(-point.z).toFixed(2); dirtyLayout = true; if (viewer) viewer.setLayout(layout); paintSide(); }
    return;
  }
  selected = u.kind === 'person' ? {kind: 'person', key: hit.userData.key} : u.kind === 'object' ? {kind: 'object', id: u.obj.id}
    : u.kind === 'zone' ? {kind: 'zone', id: u.zone.id} : null;
  if (viewer) { if (selected && selected.kind === 'object') viewer.select(selected.id); else viewer.deselect(); }
  $('#v3d', root).focus({preventScroll: true}); paintEdState();
  tab = selected && selected.kind === 'object' ? 'layout' : selected && selected.kind === 'zone' ? 'zones' : 'status';
  $$('[data-tab]', root).forEach(x => x.setAttribute('aria-pressed', x.dataset.tab === tab));
  paintSide();
}
let layoutMove = null;

// ------------------------------------------------------------------ side panel
function paintSide() {
  const el = $('#side', root); if (!el) return;
  ({status: paintStatus, zones: paintZones, calibrate: paintCalib, layout: paintLayout, cameras: paintCameras, events: paintEvents})[tab]();
}

function paintStatus() {
  if (tab !== 'status') return;
  const el = $('#side', root), h = data.health || {};
  const sel = selected && selected.kind === 'person' ? people.get(selected.key) : null;
  const cams = Object.entries(h.cameras || {});
  el.innerHTML = `
    ${sel ? `<div class="panel" style="margin-bottom:10px;padding:10px"><b>${esc(sel.data.cam)} #${sel.data.tid}</b> (anonymous local track, gen ${sel.data.gen})
      <div class="faint" style="font-size:12px">${esc((ACT[sel.act || sel.data.state] || ACT.unknown)[0])} · body state ${esc(sel.data.state)} (${Math.round(sel.data.state_conf * 100)}% · estimated, not motion capture)
      · position ${sel.data.auth ? 'validated calibration' : 'estimated (' + esc(sel.data.src) + ')'} ± ${sel.data.sigma ?? '?'} m
      · observed ${fmtT(sel.data.t)} (${esc(TZ)})${sel.data.pid ? ' · confirmed identity' : ''}</div></div>` : ''}
    <h3 style="margin:0 0 6px">Coverage</h3>
    ${cams.map(([c, s]) => `<div class="now-row"><div style="min-width:0"><b>${esc(c)}</b> ·
      ${s.fresh_and_calibrated ? '<span style="color:var(--ok)">monitoring</span>' : s.label === 'uncalibrated' ? 'uncalibrated - not monitoring world-space zones'
        : s.label === 'approximate preview only' ? 'approximate preview only - not monitoring' : 'not monitoring (camera not fresh or calibration invalid)'}
      <div class="faint" style="font-size:12px">${s.validated ? `validated v${s.validated.version}: ${esc(s.validated.status)}, validation error ${s.validated.val_error_m} m` : 'no validated calibration'}${s.approximate ? ` · preview v${s.approximate.version}` : ''}</div></div></div>`).join('')}
    <h3 style="margin:12px 0 6px">Zones</h3>
    ${(h.zones || []).map(z => `<div class="now-row"><div style="min-width:0"><b>${esc(z.name)}</b> v${z.version} ·
      ${z.coverage === 'monitoring' ? `monitoring via ${esc(z.covered_by.join(', '))}` : z.coverage === 'disabled' ? 'off' : z.space === 'image' ? 'camera not healthy - not monitoring' : 'Uncalibrated - not monitoring this world-space zone'}${z.space === 'image' ? ' · camera-image zone' : ''}
      <div class="faint" style="font-size:12px">${z.inside_observations} inside (observations, not a head count) · ${z.candidates} possible entr${z.candidates === 1 ? 'y' : 'ies'}
      ${z.possible_estimated ? ` · ${z.possible_estimated} estimated position(s) inside (display only)` : ''}</div></div></div>`).join('') || '<div class="faint">No zones.</div>'}
    <div class="faint" style="font-size:12px;margin-top:10px">Worker queue ${h.worker ? `${h.worker.queue}/${h.worker.queue_max}, overflow ${h.worker.overflow}, persist failures ${h.worker.persist_failed}` : 'n/a'}
      · notifications: ${h.notifications && h.notifications.telegram_enabled && h.notifications.approved ? 'Telegram approved' : 'dashboard only'}
      · render ${viewer ? viewer.fps.toFixed(0) : '-'} fps · ${figureCount()} figure(s) from ${[...people.values()].filter(e => performance.now() / 1000 - e.recv <= 2.0).length} camera track(s)</div>`;
}

function zoneRow(z, i) {
  const f = (k, lab, step, min, max) => `<label style="font-size:12px">${lab}<input class="input sm mono" data-zf="${i}|${k}" type="number" step="${step}" min="${min}" max="${max}" value="${z[k]}" ${canEdit ? '' : 'disabled'}></label>`;
  return `<div class="panel" style="padding:10px;margin-bottom:8px;${selected && selected.id === z.id ? 'outline:1px solid #ff4d4f' : ''}">
    <div style="display:flex;gap:6px;align-items:center"><input class="input sm" data-zf="${i}|name" value="${esc(z.name)}" maxlength="60" style="flex:1" ${canEdit ? '' : 'disabled'}>
      <label class="switch" title="Enabled"><input type="checkbox" data-zf="${i}|enabled" ${z.enabled ? 'checked' : ''} ${canEdit ? '' : 'disabled'}><span></span></label>
      ${canEdit ? `<button class="btn sm ghost" data-zdel="${i}" title="Delete">${icon('trash', 'sm')}</button>` : ''}</div>
    <div class="faint" style="font-size:12px;margin:4px 0">v${z.version || 1} · ${z.space === 'image' ? `camera-image zone on ${esc((z.cameras || []).join(', '))} (${z.polygon.length} points on the picture; shown in 3D as an estimate) · rule: ${z.rule === 'anyone' ? 'anyone whose foot point is inside' : 'standing people (feet and knees seen)'}` : `${z.polygon.map(p => `(${p[0]}, ${p[1]})`).join(' ')} m · rule: floor-position occupancy`}</div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px">
      ${f('confirm_s', 'Confirm after (s) - dwell TEST value', 0.1, 0, 30)}${f('exit_s', 'Exit after outside (s)', 0.1, 0.2, 30)}
      ${f('margin_m', 'Boundary hysteresis (m)', 0.05, 0, 2)}${f('max_sigma_m', 'Max position uncertainty (m)', 0.05, 0.05, 3)}
      ${f('min_obs', 'Min. observations', 1, 1, 50)}${f('max_gap_s', 'Max gap between observations (s)', 0.1, 0.1, 2)}</div>
    ${z.space === 'image' ? `<label style="font-size:12px">Who counts <select class="input sm" data-zf="${i}|rule" ${canEdit ? '' : 'disabled'}>
      <option value="standing" ${z.rule !== 'anyone' ? 'selected' : ''}>Standing people</option><option value="anyone" ${z.rule === 'anyone' ? 'selected' : ''}>Anyone inside (also seated)</option></select></label>` : ''}
    <label style="font-size:12px">Notify <select class="input sm" data-zf="${i}|notify" ${canEdit ? '' : 'disabled'}>
      <option value="dashboard" ${z.notify === 'dashboard' ? 'selected' : ''}>Dashboard only</option>
      <option value="telegram" ${z.notify === 'telegram' ? 'selected' : ''}>Telegram (needs approval)</option></select></label>
    <label style="font-size:12px;margin-left:8px">Cameras <select class="input sm" data-zf="${i}|cameras" ${canEdit ? '' : 'disabled'}>
      <option value="" ${!z.cameras.length ? 'selected' : ''}>all calibrated</option>${data.cameras.map(c => `<option value="${esc(c)}" ${z.cameras.length === 1 && z.cameras[0] === c ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select></label>
  </div>`;
}

function paintZones() {
  const el = $('#side', root);
  el.innerHTML = `<div class="help" style="margin-bottom:8px">A zone is a floor area. An alert means a person's <b>estimated floor contact</b> was inside
    it with supported evidence for the confirm time; reaching in with hands is out of scope. 2 s is a dwell <b>test</b> value for the office
    trial, not a factory hazard threshold.</div>
    <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px"><button class="btn sm primary" id="zdrawpic">${icon('camera', 'sm')}${canEdit ? 'Draw zones on a camera picture' : 'View zones on a camera picture'}</button></div>
    ${canEdit ? `<div style="display:flex;gap:6px;margin-bottom:8px"><button class="btn sm" id="zdraw">${icon('plus', 'sm')}Draw zone (click 2 corners on the floor)</button></div>
      <div style="display:flex;gap:6px;align-items:center;font-size:12px;margin-bottom:8px">Room
        <input class="input sm mono" id="rw" type="number" step="0.1" value="${zs.room.width_m}" style="width:70px"> x
        <input class="input sm mono" id="rd" type="number" step="0.1" value="${zs.room.depth_m}" style="width:70px"> x
        <input class="input sm mono" id="rh" type="number" step="0.1" value="${zs.room.height_m}" style="width:60px"> m
        <label><input type="checkbox" id="rm" ${zs.room.measured ? 'checked' : ''}> tape-measured</label></div>` : ''}
    ${zs.zones.map(zoneRow).join('') || '<div class="faint">No zones.</div>'}
    ${canEdit ? `<div style="display:flex;gap:8px"><div style="flex:1"></div><button class="btn ghost" id="zrev">Discard</button>
      <button class="btn primary" id="zsave">${icon('save', 'sm')}Save zones</button></div>` : ''}`;
  $$('[data-zf]', el).forEach(i => i.addEventListener('change', () => {
    const [idx, k] = i.dataset.zf.split('|'); const z = zs.zones[+idx];
    z[k] = i.type === 'checkbox' ? i.checked : k === 'cameras' ? (i.value ? [i.value] : []) : ['name', 'notify', 'rule'].includes(k) ? i.value : Number(i.value);
    dirtyZones = true; if (viewer) viewer.setZones(viewZones(), statusById());
  }));
  $$('[data-zdel]', el).forEach(b => b.addEventListener('click', () => { zs.zones.splice(+b.dataset.zdel, 1); dirtyZones = true; viewer && viewer.setZones(viewZones(), statusById()); paintZones(); }));
  $('#zdrawpic', el).addEventListener('click', () => {
    if (!data.cameras.length) { toast('No camera is available.', 'warn'); return; }
    const withZone = zs.zones.find(z => z.space === 'image' && (z.cameras || []).length);
    openZoneEditor({camera: withZone ? withZone.cameras[0] : data.cameras[0], cameras: data.cameras, zones: zs.zones, canEdit,
      onSave: async zones => { zs.zones = zones; dirtyZones = true; return saveZones(); }});
  });
  if (!canEdit) return;
  $('#zdraw', el).addEventListener('click', () => { drawing = {}; setView(true); toast('Click the first corner on the floor.'); });
  for (const [id, k] of [['#rw', 'width_m'], ['#rd', 'depth_m'], ['#rh', 'height_m']]) $(id, el).addEventListener('change', e => { zs.room[k] = Number(e.target.value); dirtyZones = true; viewer && viewer.setRoom(zs.room); });
  $('#rm', el).addEventListener('change', e => { zs.room.measured = e.target.checked; dirtyZones = true; });
  $('#zrev', el).addEventListener('click', async () => { dirtyZones = false; await load(); rebuild(); paintZones(); });
  $('#zsave', el).addEventListener('click', () => { saveZones(); });
}

async function saveZones() {
  try {
    const r = await api('/api/zones', {method: 'PUT', body: {zoneset: zs, version: zsVersion}});
    zs = r.zoneset; zsVersion = r.version; dirtyZones = false; await load(); rebuild(); paintZones();
    toast('Zones saved (new versions; active visits were ended as "configuration changed").', 'ok');
    return true;
  } catch (e) { toast(`Not saved: ${e.message}`, 'err', 8000); return false; }
}

// ------------------------------------------------------------------ calibration wizard
function paintCalib() {
  const el = $('#side', root);
  if (!canEdit) { el.innerHTML = '<div class="faint">Only administrators can calibrate cameras.</div>'; return; }
  const c = wiz;
  el.innerHTML = `<div class="help">Validated calibration = floor points you <b>measured with a tape</b> in the room coordinate system
    (origin corner, X and Y along two walls, metres). Each camera needs ≥ 4 well-spread <b>fit</b> points and ≥ 2 independent
    <b>validation</b> points. Positions are only monitored inside the measured area. "Approximate" is a preview only.</div>
    <div class="seg" style="margin:8px 0">${data.cameras.map(cam => `<button data-wcam="${esc(cam)}" aria-pressed="${c && c.cam === cam}">${esc(cam)}</button>`).join('')}</div>
    ${c ? `<div class="faint" style="font-size:12px">Snapshot ${fmtT(c.captured_at)} · source ${c.source_size.join('x')} → processed ${c.processed_size.join('x')}</div>
      <div style="position:relative"><img id="wimg" src="${c.url}" style="width:100%;display:block;cursor:crosshair" alt="${esc(c.cam)} snapshot">
        <svg viewBox="0 0 ${c.source_size[0]} ${c.source_size[1]}" preserveAspectRatio="none" style="position:absolute;inset:0;width:100%;height:100%;pointer-events:none">
          ${c.points.map((p, i) => `<circle cx="${p[0]}" cy="${p[1]}" r="${c.source_size[0] / 120}" fill="${p[4] === 'val' ? '#ffb020' : '#5cc8ff'}"/><text x="${p[0] + 20}" y="${p[1]}" font-size="${c.source_size[0] / 60}" fill="#fff">${i + 1}</text>`).join('')}</svg></div>
      <div class="faint" style="font-size:12px;margin:6px 0">Click the exact floor point on the image, then enter its measured X, Y (m).</div>
      <table style="width:100%;font-size:12px"><tr><th>#</th><th>px</th><th>X m</th><th>Y m</th><th>role</th><th></th></tr>
        ${c.points.map((p, i) => `<tr><td>${i + 1}</td><td>${p[0]}, ${p[1]}</td><td><input class="input sm mono" data-wp="${i}|2" value="${p[2] ?? ''}" style="width:60px"></td>
          <td><input class="input sm mono" data-wp="${i}|3" value="${p[3] ?? ''}" style="width:60px"></td>
          <td><select class="input sm" data-wp="${i}|4"><option value="fit" ${p[4] !== 'val' ? 'selected' : ''}>fit</option><option value="val" ${p[4] === 'val' ? 'selected' : ''}>validation</option></select></td>
          <td><button class="btn sm ghost" data-wdel="${i}">${icon('x', 'sm')}</button></td></tr>`).join('')}</table>
      <div style="display:flex;gap:6px;margin-top:8px"><button class="btn sm" id="wapprox">Save as approximate preview</button>
        <button class="btn sm primary" id="wval">Fit + validate</button></div><div id="wres" style="font-size:12px;margin-top:6px"></div>` : ''}
    <h3 style="margin:14px 0 6px">What is needed from you</h3>
    <ol class="faint" style="font-size:12px;padding-left:18px"><li>Choose the origin corner and the two reference walls; write them down.</li>
      <li>Tape-measure room width, depth, height.</li><li>Per camera: 6-10 floor marks it sees, spread out; measure X, Y of each to ~2 cm.</li>
      <li>Keep at least 2 marks per camera out of the fit as validation points.</li><li>Photos of the room from each corner (layout only).</li></ol>`;
  $$('[data-wcam]', el).forEach(b => b.addEventListener('click', async () => {
    try { const s = await api(`/api/spatial/snapshot/${encodeURIComponent(b.dataset.wcam)}`, {method: 'POST', body: {}});
      wiz = {cam: b.dataset.wcam, ...s, points: []}; paintCalib(); } catch (e) { toast(`No snapshot: ${e.message}`, 'err'); }
  }));
  if (!c) return;
  const img = $('#wimg', el);
  img.addEventListener('click', ev => { const r = img.getBoundingClientRect();
    c.points.push([Math.round((ev.clientX - r.left) / r.width * c.source_size[0]), Math.round((ev.clientY - r.top) / r.height * c.source_size[1]), null, null, 'fit']); paintCalib(); });
  $$('[data-wp]', el).forEach(i => i.addEventListener('change', () => { const [n, k] = i.dataset.wp.split('|');
    c.points[+n][+k] = k === '4' ? i.value : (i.value === '' ? null : Number(i.value)); }));
  $$('[data-wdel]', el).forEach(b => b.addEventListener('click', () => { c.points.splice(+b.dataset.wdel, 1); paintCalib(); }));
  const submit = async tier => {
    const ok = c.points.filter(p => Number.isFinite(p[2]) && Number.isFinite(p[3]));
    if (ok.length !== c.points.length) { toast('Every point needs measured X and Y.', 'err'); return; }
    try {
      const r = await api(`/api/spatial/calibration/${encodeURIComponent(c.cam)}`, {method: 'POST', body: {snapshot_id: c.snapshot_id, tier,
        fit: ok.filter(p => p[4] !== 'val').map(p => p.slice(0, 4)), validation: ok.filter(p => p[4] === 'val').map(p => p.slice(0, 4))}});
      $('#wres', el).innerHTML = r.ok ? `<span style="color:var(--ok)">Saved v${r.version}: ${esc(r.status)}</span> · validation errors ${esc(JSON.stringify(r.val_errors_m))} m (fit residual ${r.fit_error_m} m - optimistic)`
        : `<span style="color:#ff8a8d">Rejected: ${esc(r.status)}</span> ${r.val_errors_m && r.val_errors_m.length ? `· validation errors ${esc(JSON.stringify(r.val_errors_m))} m` : ''}`;
      if (r.ok) { await load(); rebuild(); }
    } catch (e) { toast(e.message, 'err', 7000); }
  };
  $('#wapprox', el).addEventListener('click', () => submit('approximate'));
  $('#wval', el).addEventListener('click', () => submit('validated'));
}

// ------------------------------------------------------------------ layout editor
const TYPES = ['desk', 'chair', 'shelf', 'beanbag', 'plant', 'column', 'cabinet', 'tv', 'whiteboard', 'monitor', 'laptop', 'sign', 'window', 'door', 'camera'];
function paintLayout() {
  const el = $('#side', root);
  const o = selected && selected.kind === 'object' ? layout.find(x => x.id === selected.id) : null;
  const num = (k, step = 0.05) => `<label style="font-size:12px">${k}<input class="input sm mono" data-lo="${k}" type="number" step="${step}" value="${o[k]}" ${canEdit ? '' : 'disabled'}></label>`;
  el.innerHTML = `<div class="help">The furniture is an <b>approximate</b> reconstruction from the two camera views unless marked measured.
    Click an object in the 3D view to edit it. ${esc(DEFAULT_LAYOUT_PROVENANCE)}</div>
    ${o ? `<div class="panel" style="padding:10px;margin:8px 0"><b>${esc(o.label || o.type)}</b> <span class="faint">(${esc(o.type)}, id ${esc(o.id)})</span>
      <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:6px;margin-top:6px">${num('x')}${num('y')}${num('rot', 5)}${num('w')}${num('d')}${num('h')}</div>
      <label style="font-size:12px"><input type="checkbox" data-lo="measured" ${o.measured ? 'checked' : ''} ${canEdit ? '' : 'disabled'}> position and size tape-measured</label>
      ${canEdit ? `<div style="display:flex;gap:6px;margin-top:6px"><button class="btn sm" id="lmove">Move: click the floor</button><button class="btn sm ghost" id="ldel">${icon('trash', 'sm')}Delete</button></div>` : ''}</div>`
      : '<div class="faint" style="margin:8px 0">No object selected.</div>'}
    ${canEdit ? `<div style="display:flex;gap:6px;align-items:center"><select class="input sm" id="ltype">${TYPES.map(t => `<option>${t}</option>`).join('')}</select>
      <button class="btn sm" id="ladd">${icon('plus', 'sm')}Add at room centre</button></div>
      <div style="display:flex;gap:8px;margin-top:10px"><button class="btn ghost" id="lreset">Reset to approximate default</button><div style="flex:1"></div>
      <button class="btn primary" id="lsave">${icon('save', 'sm')}Save layout</button></div>` : ''}
    <div class="faint" style="font-size:12px;margin-top:8px">${layout.filter(x => x.measured).length} measured / ${layout.length} objects · revision ${layoutRev}</div>`;
  if (o) $$('[data-lo]', el).forEach(i => i.addEventListener('change', () => applyChange(() => { o[i.dataset.lo] = i.type === 'checkbox' ? i.checked : Number(i.value); })));
  if (!canEdit) return;
  if (o) { $('#lmove', el).addEventListener('click', () => { layoutMove = o.id; setView(true); toast('Click the new position on the floor.'); });
    $('#ldel', el).addEventListener('click', () => { layout = layout.filter(x => x !== o); selected = null; dirtyLayout = true; viewer && viewer.setLayout(layout); paintLayout(); }); }
  $('#ladd', el).addEventListener('click', () => { const t = $('#ltype', el).value;
    const n = {id: t + Date.now().toString(36), type: t, label: t, x: zs.room.width_m / 2, y: zs.room.depth_m / 2, w: 1, d: 0.6, h: 1, rot: 0, measured: false};
    layout.push(n); selected = {kind: 'object', id: n.id}; dirtyLayout = true; viewer && viewer.setLayout(layout); paintLayout(); });
  $('#lreset', el).addEventListener('click', () => { layout = DEFAULT_LAYOUT.map(x => ({...x})); dirtyLayout = true; viewer && viewer.setLayout(layout); paintLayout(); });
  $('#lsave', el).addEventListener('click', saveLayout);
}

// ------------------------------------------------------------------ side-by-side cameras (admin: fresh stills)
function paintCameras() {
  const el = $('#side', root);
  if (!canEdit) { el.innerHTML = '<div class="faint">Camera stills are available to administrators. Live video is on the Live page.</div>'; return; }
  el.innerHTML = `<button class="btn sm" id="cref">${icon('refresh', 'sm')}Capture both cameras now</button><div id="cimgs" style="margin-top:8px"></div>`;
  $('#cref', el).addEventListener('click', async () => {
    const out = [];
    for (const cam of data.cameras) {
      try { const s = await api(`/api/spatial/snapshot/${encodeURIComponent(cam)}`, {method: 'POST', body: {}});
        const cal = ((data.calibration || {})[cam] || {});
        const use = cal.validated && cal.validated.Hinv ? cal.validated : cal.approximate && cal.approximate.Hinv ? cal.approximate : null;
        const sx = s.source_size[0] / s.processed_size[0], sy = s.source_size[1] / s.processed_size[1];
        const zp = use ? worldZones().filter(z => z.enabled).map(z => z.polygon.map(([x, y]) => projectH(use.Hinv, x, y)).map(([u, v]) => `${u * sx},${v * sy}`).join(' ')) : [];
        out.push(`<div style="margin-bottom:8px"><b>${esc(cam)}</b> <span class="faint" style="font-size:12px">${fmtT(s.captured_at)} · ${use ? use.tier + ' zones overlay' : 'no calibration: zones cannot be drawn'}</span>
          <div style="position:relative"><img src="${s.url}" style="width:100%;display:block" alt="${esc(cam)}">
          <svg viewBox="0 0 ${s.source_size[0]} ${s.source_size[1]}" preserveAspectRatio="none" style="position:absolute;inset:0;width:100%;height:100%">
          ${zp.map(p => `<polygon points="${p}" fill="rgba(255,77,79,.2)" stroke="#ff4d4f" stroke-width="6"/>`).join('')}</svg></div></div>`);
      } catch (e) { out.push(`<div class="faint">${esc(cam)}: ${esc(e.message)}</div>`); }
    }
    $('#cimgs', el).innerHTML = out.join('');
  });
}

// ------------------------------------------------------------------ events + review
function paintEvents() {
  if (tab !== 'events') return;
  const el = $('#side', root);
  const REV = [['correct_entry', 'Correct entry'], ['false_alarm', 'False alarm'], ['unclear', 'Unclear']];
  el.innerHTML = (data.events || []).length ? data.events.map(ev => `
    <div class="inc-mini" style="align-items:flex-start">${ev.has_image ? `<img class="thumb" loading="lazy" alt="" src="/api/zones/events/${ev.id}/image">` : `<span class="thumb none">${icon('image-off', 'sm')}</span>`}
      <div style="min-width:0;flex:1"><div class="t1">${esc(ev.zone)} · ${esc(ev.camera)} #${ev.track_id}</div>
        <div class="t2">${fmtT(ev.qualified_at || ev.at)} ${TZ} · ${(ev.dwell_s || 0).toFixed(1)} s supported · ${esc(ev.position_source || 'legacy')}
          ${ev.sigma_m != null ? `± ${ev.sigma_m} m` : ''} · ${ev.end_reason ? 'ended: ' + esc(ev.end_reason) : 'open'} · delivery ${esc(ev.delivery || '-')}</div>
        <div class="seg" style="margin-top:4px">${REV.map(([k, l]) => `<button class="btn sm" data-rev="${ev.id}" data-val="${k}" aria-pressed="${ev.review === k}">${l}</button>`).join('')}</div></div></div>`).join('')
    : `<div class="empty" style="padding:16px">${icon('info')}<span>No zone events recorded. This does not mean nobody entered: check coverage on the Status tab.</span></div>`;
  $$('[data-rev]', el).forEach(b => b.addEventListener('click', async () => {
    try { await api(`/api/zones/events/${b.dataset.rev}/review`, {method: 'POST', body: {review: b.dataset.val}}); toast('Review saved.'); await load(); paintEvents(); }
    catch (e) { toast(e.message, 'err'); }
  }));
}

// ------------------------------------------------------------------ 2D fallback (no WebGL)
function draw2d() {
  const cv = $('#c2d', root); if (!cv) return;
  const r = cv.getBoundingClientRect(); cv.width = r.width; cv.height = r.height;
  const g = cv.getContext('2d'), s = Math.min((r.width - 40) / zs.room.width_m, (r.height - 40) / zs.room.depth_m);
  const P = (x, y) => [20 + x * s, r.height - 20 - y * s];
  g.fillStyle = '#c9a67a'; g.fillRect(...P(0, zs.room.depth_m), zs.room.width_m * s, zs.room.depth_m * s);
  for (const o of layout) { const [x, y] = P(o.x - o.w / 2, o.y + o.d / 2); g.fillStyle = '#2a2c30'; g.fillRect(x, y, o.w * s, o.d * s); }
  for (const z of worldZones()) { g.beginPath(); z.polygon.forEach((p, i) => i ? g.lineTo(...P(...p)) : g.moveTo(...P(...p))); g.closePath(); g.fillStyle = 'rgba(255,77,79,.3)'; g.fill(); }
  for (const e of people.values()) { const [x, y] = P(...e.target); g.fillStyle = hex((ACT[activityOf(e, false)] || ACT.unknown)[1]); g.beginPath(); g.arc(x, y, 6, 0, 7); g.fill(); }
}
