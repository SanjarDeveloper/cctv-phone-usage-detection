// Draw danger zones on a live camera picture: rectangles, polygons and freehand outlines, then edit their points, name,
// alert time and notification. A zone is stored as a camera-image zone: points 0..1 across the picture, one camera, no
// calibration needed. The twin page opens this editor and saves the whole zone set through PUT /api/zones.
import {$, $$, api, esc, icon, toast, confirmDialog, live} from './core.js';
import {MAX_POINTS, MIN_AREA, area, centroid, clamp01, freehandToPolygon, pointInPolygon, rectPoly, validatePoly} from './zone_geom.js';

const RULES = [['standing', 'Standing people (feet and knees seen)'], ['anyone', 'Anyone inside, also seated']];
const ZONE_TYPES = [
  ['hazard', 'Danger / Hazard (Xavfli zona)'],
  ['workstation', 'Workstation (Ish o\'rni)'],
  ['break_area', 'Break Area (Dam olish / Oshxona)'],
  ['restricted_area', 'Restricted Area (Taqiqlangan)']
];
const clone = v => JSON.parse(JSON.stringify(v));
const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
const fmtT = t => new Date(t * 1000).toLocaleTimeString('en-GB', {timeZone: 'Asia/Tashkent'});

// mode 'desk' (Workspaces page): only desk zones (one employee's workspace each), named by the desk / employee, no alert
// settings; people are shown with their torso points (shoulders + hips) - what the backend tests: at least half of
// them inside the outline (app/workspaces/tracker.py).
export function openZoneEditor({camera, cameras, zones, canEdit, onSave, mode = 'zones'}) {
  const desk = mode === 'desk';
  let cam = camera, snap = null, snapErr = null, work = clone(zones), sel = null, tool = 'select', draft = null, drag = null;
  let undo = [], dirty = false, showLive = true, tracks = [], liveT = 0, raf = 0, busy = false;
  const torsoSeen = new Map();       // track id -> [points, time]: pose runs every 2nd frame, keep the last for display
  const atDesk = (pts, poly) => { const n = pts.filter(p => pointInPolygon(p, poly)).length; return n > 0 && n * 2 >= pts.length; };
  const mine = () => work.filter(z => z.space === 'image' && (z.cameras || [])[0] === cam && ((z.zone_type === 'desk') === desk));
  const byId = id => work.find(z => z.id === id);
  const markDirty = () => { dirty = true; };
  const pushUndo = () => { undo.push(JSON.stringify(work)); if (undo.length > 50) undo.shift(); };

  const root = document.createElement('div');
  root.className = 'zed'; root.setAttribute('role', 'dialog'); root.setAttribute('aria-modal', 'true'); root.setAttribute('aria-label', desk ? 'Draw workspaces on the camera picture' : 'Draw danger zones on the camera picture');
  root.tabIndex = -1;
  root.innerHTML = `
    <div class="zed-h">
      <h2>${desk ? 'Workspaces on the camera picture' : 'Danger zones on the camera picture'}</h2>
      <label class="zed-cam">Camera <select class="input sm" id="zed-cam">${cameras.map(c => `<option ${c === cam ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select></label>
      <div class="seg" role="group" aria-label="Drawing tool" id="zed-tools" ${canEdit ? '' : 'hidden'}>
        <button data-tool="select" title="Select and edit (V)">${icon('sliders', 'sm')}Select</button>
        <button data-tool="rect" title="Drag a rectangle (R)">Rectangle</button>
        <button data-tool="poly" title="Click the corners, double-click to finish (P)">Polygon</button>
        <button data-tool="free" title="Draw an outline freehand (F)">Freehand</button></div>
      <button class="btn sm ghost" id="zed-undo" ${canEdit ? '' : 'hidden'} title="Undo (Ctrl+Z)">Undo</button>
      <button class="btn sm ghost" id="zed-refresh" title="Take a new picture from the camera">${icon('refresh', 'sm')}New picture</button>
      <div style="flex:1"></div>
      <button class="btn sm" id="zed-close">${icon('x', 'sm')}Close</button>
    </div>
    <div class="zed-b">
      <div class="zed-stage" id="zed-stage"><div class="zed-msg faint" id="zed-msg">Taking a picture from the camera…</div></div>
      <aside class="zed-side" id="zed-side" aria-label="Zones"></aside>
    </div>`;
  document.body.append(root);
  document.documentElement.style.overflow = 'hidden';
  const stage = $('#zed-stage', root), side = $('#zed-side', root);

  // ------------------------------------------------------------------ picture
  async function takePicture() {
    snap = null; snapErr = null;
    paintStage();
    try { snap = await api(`/api/spatial/snapshot/${encodeURIComponent(cam)}`, {method: 'POST', body: {}}); }
    catch (e) { snapErr = e.message; }
    paintStage(); paintSide();
  }

  function paintStage() {
    if (!snap) {
      stage.innerHTML = snapErr ? `<div class="zed-msg"><b>No picture from ${esc(cam)}</b><span class="faint">${esc(snapErr)}</span>
        <button class="btn sm" id="zed-retry">${icon('refresh', 'sm')}Try again</button></div>`
        : '<div class="zed-msg faint" id="zed-msg">Taking a picture from the camera…</div>';
      const b = $('#zed-retry', root); if (b) b.addEventListener('click', takePicture);
      return;
    }
    const [W, H] = snap.source_size;
    if (!$('#zed-svg', stage)) {
      stage.innerHTML = `<div class="zed-wrap"><img id="zed-img" src="${esc(snap.url)}" alt="${esc(cam)} camera picture" draggable="false">
        <svg id="zed-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="touch-action:none"></svg></div>
        <div class="faint zed-cap">Picture taken ${fmtT(snap.captured_at)} (Asia/Tashkent). Zones are drawn on this picture: if the camera is moved, redraw them.</div>`;
      bindStage();
    }
    paintShapes();
  }

  const px = (p, W, H) => `${(p[0] * W).toFixed(1)},${(p[1] * H).toFixed(1)}`;
  function paintShapes() {
    const svg = $('#zed-svg', stage); if (!svg || !snap) return;
    const [W, H] = snap.source_size, vr = W / 170, fs = W / 60;
    let h = '';
    for (const z of mine()) {
      const bad = validatePoly(z.polygon), on = z.enabled, s = z.id === sel;
      const typeCols = {hazard: '#ff4d4f', break_area: '#52c41a', workstation: '#1890ff', restricted_area: '#eb2f96', desk: '#caff33'};
      const baseCol = typeCols[z.zone_type] || '#ff4d4f';
      const col = bad ? '#ffb020' : !on ? '#9aa4b2' : baseCol;
      h += `<polygon data-z="${esc(z.id)}" points="${z.polygon.map(p => px(p, W, H)).join(' ')}" fill="${col}" fill-opacity="${s ? .3 : .18}"
        stroke="${col}" stroke-width="${s ? 4 : 2.5}" vector-effect="non-scaling-stroke" ${bad ? 'stroke-dasharray="10 6"' : ''} style="cursor:${canEdit && tool === 'select' ? 'move' : 'default'}"/>`;
      const [cx, cy] = centroid(z.polygon);
      h += `<text x="${cx * W}" y="${cy * H}" font-size="${fs}" fill="#fff" stroke="#000" stroke-width="${fs / 7}" paint-order="stroke" text-anchor="middle" style="pointer-events:none">${esc(z.name)}${on ? '' : ' (off)'}</text>`;
      if (s && canEdit && tool === 'select') {
        z.polygon.forEach((p, i) => { h += `<circle data-v="${i}" cx="${p[0] * W}" cy="${p[1] * H}" r="${vr}" fill="#fff" stroke="#ff4d4f" stroke-width="3" vector-effect="non-scaling-stroke" style="cursor:grab"/>`; });
        if (z.polygon.length < MAX_POINTS) z.polygon.forEach((p, i) => {
          const q = z.polygon[(i + 1) % z.polygon.length], mx = (p[0] + q[0]) / 2 * W, my = (p[1] + q[1]) / 2 * H;
          h += `<g data-m="${i}" style="cursor:copy"><circle cx="${mx}" cy="${my}" r="${vr * .8}" fill="#5cc8ff" fill-opacity=".85"/><path d="M${mx - vr * .45} ${my}h${vr * .9}M${mx} ${my - vr * .45}v${vr * .9}" stroke="#04202e" stroke-width="2" vector-effect="non-scaling-stroke"/></g>`;
        });
      }
    }
    if (draft) {
      const pts = draft.t === 'rect' ? rectPoly(draft.a, draft.b) : draft.t === 'free' ? draft.pts : draft.pts.concat(draft.hover ? [draft.hover] : []);
      h += `<${draft.t === 'poly' ? 'polyline' : 'polygon'} points="${pts.map(p => px(p, W, H)).join(' ')}" fill="${draft.t === 'poly' ? 'none' : '#ff4d4f'}" fill-opacity=".2"
        stroke="#ffd166" stroke-width="3" stroke-dasharray="8 5" vector-effect="non-scaling-stroke" style="pointer-events:none"/>`;
      if (draft.t === 'poly') draft.pts.forEach((p, i) => { h += `<circle cx="${p[0] * W}" cy="${p[1] * H}" r="${vr * (i === 0 && draft.pts.length >= 3 ? 1.4 : .9)}" fill="${i === 0 ? '#ffd166' : '#fff'}" stroke="#000" stroke-width="2" vector-effect="non-scaling-stroke" style="pointer-events:none"/>`; });
    }
    h += '<g id="zed-live"></g>';
    svg.innerHTML = h;
    paintLive();
  }

  function paintLive() {
    const g = $('#zed-live', stage); if (!g || !snap) return;
    if (!showLive) { g.innerHTML = ''; return; }
    const [W, H] = snap.source_size, zs = mine().filter(z => z.enabled && !validatePoly(z.polygon));
    g.innerHTML = tracks.map(t => {
      const b = t.box, foot = [(b[0] + b[2]) / 2, b[3]], pts = desk && t.torso ? t.torso : [foot];
      const inside = desk ? zs.some(z => atDesk(pts, z.polygon)) : zs.some(z => pointInPolygon(foot, z.polygon));
      const col = inside ? (desk ? '#caff33' : '#ff4d4f') : (desk ? '#9aa4b2' : '#3ddc84');
      return `<rect x="${b[0] * W}" y="${b[1] * H}" width="${(b[2] - b[0]) * W}" height="${(b[3] - b[1]) * H}" fill="none" stroke="${col}" stroke-width="2" vector-effect="non-scaling-stroke" style="pointer-events:none"/>
        ${pts.map(p => `<circle cx="${p[0] * W}" cy="${p[1] * H}" r="${W / 260}" fill="${col}" stroke="#000" stroke-width="1" vector-effect="non-scaling-stroke" style="pointer-events:none"/>`).join('')}
        <text x="${b[0] * W + 6}" y="${b[1] * H + W / 55}" font-size="${W / 60}" fill="${col}" stroke="#000" stroke-width="${W / 400}" paint-order="stroke" style="pointer-events:none">#${t.id}${inside ? (desk ? ' at desk' : ' inside') : ''}</text>`;
    }).join('');
  }
  const schedule = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; paintShapes(); }); };

  // ------------------------------------------------------------------ side panel
  function paintSide() {
    const list = mine(), invalid = work.some(z => z.space === 'image' && validatePoly(z.polygon));
    const f = (z, k, lab, step, min, max) => `<label>${lab}<input class="input sm mono" data-zf="${esc(z.id)}|${k}" type="number" step="${step}" min="${min}" max="${max}" value="${z[k]}" ${canEdit ? '' : 'disabled'}></label>`;
    side.innerHTML = `
      ${canEdit ? `<p class="faint zed-help">Pick a tool and draw on the picture. <b>Polygon</b>: click each corner, double-click or press Enter to finish (Backspace removes the last point, Esc cancels).
        <b>Select</b>: drag a zone or its points, drag a blue + to add a point, right-click a point to delete it, Delete removes the zone.</p>` : '<p class="faint zed-help">View only. Administrators can draw zones.</p>'}
      ${desk ? '<p class="faint zed-help">Draw one outline per workspace around the <b>chair and the area where the person sits</b>. A person counts as at the desk when their <b>hip point</b> (dot) is inside. Keep neighbouring outlines from overlapping. Name each workspace after the desk or the employee who uses it; nobody is identified by the system.</p>' : ''}
      <label class="zed-live"><input type="checkbox" id="zed-showlive" ${showLive ? 'checked' : ''}> ${desk ? 'Show tracked people (<span style="color:#caff33">green = at a desk</span>)' : 'Show tracked people (<span style="color:#ff4d4f">red = inside a zone</span>)'}</label>
      <h3>${desk ? 'Workspaces' : 'Zones'} on ${esc(cam)} <span class="faint">(${list.length})</span></h3>
      ${list.map(z => { const bad = validatePoly(z.polygon); return `
        <div class="panel zed-zone${z.id === sel ? ' sel' : ''}" data-card="${esc(z.id)}">
          <div class="zed-zh"><input class="input sm" data-zf="${esc(z.id)}|name" value="${esc(z.name)}" maxlength="60" aria-label="${desk ? 'Workspace name (desk or employee)' : 'Zone name'}" placeholder="${desk ? 'e.g. Desk 3 – Aziz' : ''}" ${canEdit ? '' : 'disabled'}>
            <label class="switch" title="Enabled"><input type="checkbox" data-zf="${esc(z.id)}|enabled" ${z.enabled ? 'checked' : ''} ${canEdit ? '' : 'disabled'}><span></span></label>
            ${canEdit ? `<button class="btn sm ghost" data-zdel="${esc(z.id)}" title="Delete this zone" aria-label="Delete ${esc(z.name)}">${icon('trash', 'sm')}</button>` : ''}</div>
          <div class="faint" style="font-size:12px">${z.polygon.length} points · ${(area(z.polygon) * 100).toFixed(1)}% of the picture · v${z.version || 'new'}</div>
          ${bad ? `<div class="zed-err">${icon('warn', 'sm')} ${esc(bad)}</div>` : ''}
          ${desk ? '' : `<div class="zed-grid">
            <label>Zone Type <select class="input sm" data-zf="${esc(z.id)}|zone_type" ${canEdit ? '' : 'disabled'}>${ZONE_TYPES.map(([v, l]) => `<option value="${v}" ${(z.zone_type || 'hazard') === v ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
            ${f(z, 'confirm_s', 'Alert after inside for (s)', 0.1, 0, 30)}${f(z, 'exit_s', 'Counts as left after (s)', 0.1, 0.2, 30)}
            <label>Who counts <select class="input sm" data-zf="${esc(z.id)}|rule" ${canEdit ? '' : 'disabled'}>${RULES.map(([v, l]) => `<option value="${v}" ${z.rule === v || (!z.rule && v === 'standing') ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
            <label>Notify <select class="input sm" data-zf="${esc(z.id)}|notify" ${canEdit ? '' : 'disabled'}>
              <option value="dashboard" ${z.notify === 'dashboard' ? 'selected' : ''}>Dashboard only</option><option value="telegram" ${z.notify === 'telegram' ? 'selected' : ''}>Telegram</option></select></label>
          </div>`}</div>`; }).join('') || `<div class="faint">${desk ? 'No workspaces on this camera yet. Pick Rectangle or Polygon and draw one.' : 'No zones on this camera yet.'}</div>`}
      ${canEdit ? `<div class="faint zed-help">${desk ? 'Renaming a workspace keeps its history. Moving its outline starts its timer again from the moment you save.' : `Saving creates a new version of every zone you changed. Anyone inside a changed zone at that moment is recorded as "configuration changed".
        Alerts for a Telegram zone use the existing hourly limit. This is supplementary monitoring, not a safety system.`}</div>
        <div class="zed-foot"><button class="btn ghost" id="zed-cancel">Cancel</button>
          <button class="btn primary" id="zed-save" ${invalid || busy || !dirty ? 'disabled' : ''}>${icon('save', 'sm')}${busy ? 'Saving…' : desk ? 'Save workspaces' : 'Save zones'}</button></div>` : ''}`;
    $('#zed-showlive', side).addEventListener('change', e => { showLive = e.target.checked; paintLive(); });
    $$('[data-card]', side).forEach(c => c.addEventListener('click', () => { sel = c.dataset.card; paintShapes(); $$('[data-card]', side).forEach(x => x.classList.toggle('sel', x === c)); }));
    if (!canEdit) return;
    $$('[data-zf]', side).forEach(i => i.addEventListener('change', () => {
      const [id, k] = i.dataset.zf.split('|'), z = byId(id); if (!z) return;
      pushUndo();
      z[k] = i.type === 'checkbox' ? i.checked : ['name', 'notify', 'rule', 'zone_type'].includes(k) ? i.value : Number(i.value);
      markDirty(); paintShapes(); paintSide();
    }));
    $$('[data-zdel]', side).forEach(b => b.addEventListener('click', e => { e.stopPropagation(); removeZone(b.dataset.zdel); }));
    $('#zed-cancel', side).addEventListener('click', close);
    $('#zed-save', side).addEventListener('click', save);
    $('#zed-undo', root).disabled = !undo.length;
    $$('#zed-tools [data-tool]', root).forEach(b => b.setAttribute('aria-pressed', String(b.dataset.tool === tool)));
  }

  // ------------------------------------------------------------------ editing
  function addZone(poly) {
    const bad = validatePoly(poly);
    if (bad) { toast(`Not a valid zone: ${bad}.`, 'warn'); return; }
    pushUndo();
    const n = mine().length + 1;
    const id = 'z' + Date.now().toString(36) + Math.random().toString(36).slice(2, 5);
    work.push({id, name: desk ? `Desk ${n}` : `Zone ${n} (${cam})`, polygon: poly.map(p => [Math.round(p[0] * 1e4) / 1e4, Math.round(p[1] * 1e4) / 1e4]), enabled: true, cameras: [cam], space: 'image',
               rule: desk ? 'anyone' : 'standing', zone_type: desk ? 'desk' : 'hazard', confirm_s: 2, exit_s: 1.5, max_gap_s: 0.6, min_obs: 3, margin_m: 0.15, max_sigma_m: 0.4, notify: 'dashboard', allow_outside_room: false, version: 0});
    sel = id; tool = 'select'; draft = null; markDirty(); paintShapes(); paintSide();
  }
  function removeZone(id) { pushUndo(); work = work.filter(z => z.id !== id); if (sel === id) sel = null; markDirty(); paintShapes(); paintSide(); }
  function finishPoly() {
    if (!draft || draft.t !== 'poly') return;
    const pts = draft.pts.filter((p, i) => !i || dist(p, draft.pts[i - 1]) > 0.004);
    draft = null;
    if (pts.length < 3) { toast('A polygon needs at least 3 corners.', 'warn'); paintShapes(); return; }
    addZone(pts);
  }
  function undoLast() { const s = undo.pop(); if (!s) return; work = JSON.parse(s); if (!byId(sel)) sel = null; draft = null; markDirty(); paintShapes(); paintSide(); }

  function bindStage() {
    const svg = $('#zed-svg', stage);
    const P = ev => { const r = svg.getBoundingClientRect(); return [clamp01((ev.clientX - r.left) / r.width), clamp01((ev.clientY - r.top) / r.height)]; };
    const vr = () => 0.016;
    const cap = ev => { try { svg.setPointerCapture(ev.pointerId); } catch { /* synthetic or ended pointer: the drag still works inside the picture */ } };
    svg.addEventListener('pointerdown', ev => {
      if (!canEdit || ev.button === 2) return;
      const p = P(ev);
      if (tool === 'rect') { draft = {t: 'rect', a: p, b: p}; cap(ev); }
      else if (tool === 'free') { draft = {t: 'free', pts: [p]}; cap(ev); }
      else if (tool === 'poly') {
        if (!draft) draft = {t: 'poly', pts: [p], hover: p};
        else if (draft.pts.length >= 3 && dist(p, draft.pts[0]) < vr() * 1.5) { finishPoly(); return; }
        else if (dist(p, draft.pts[draft.pts.length - 1]) > 0.003 && draft.pts.length < MAX_POINTS) draft.pts.push(p);
      } else {                                                          // select
        const z = byId(sel), target = ev.target;
        if (z && target.dataset && target.dataset.v !== undefined) {
          if (ev.altKey) { deleteVertex(z, +target.dataset.v); return; }
          drag = {t: 'vertex', id: z.id, i: +target.dataset.v, before: JSON.stringify(work)}; cap(ev);
        } else if (z && target.closest && target.closest('[data-m]')) {
          const i = +target.closest('[data-m]').dataset.m, q = z.polygon[(i + 1) % z.polygon.length];
          const before = JSON.stringify(work); z.polygon.splice(i + 1, 0, [(z.polygon[i][0] + q[0]) / 2, (z.polygon[i][1] + q[1]) / 2]);
          drag = {t: 'vertex', id: z.id, i: i + 1, before}; cap(ev);
        } else {
          const hit = mine().filter(zz => pointInPolygon(p, zz.polygon)).sort((a, b) => area(a.polygon) - area(b.polygon))[0];
          sel = hit ? hit.id : null;
          if (hit) { drag = {t: 'move', id: hit.id, start: p, orig: clone(hit.polygon), before: JSON.stringify(work)}; cap(ev); }
          paintSide();
        }
      }
      schedule();
    });
    svg.addEventListener('pointermove', ev => {
      const p = P(ev);
      if (drag) {
        const z = byId(drag.id); if (!z) return;
        if (drag.t === 'vertex') z.polygon[drag.i] = p;
        else {
          let dx = p[0] - drag.start[0], dy = p[1] - drag.start[1];
          const xs = drag.orig.map(q => q[0]), ys = drag.orig.map(q => q[1]);
          dx = Math.max(-Math.min(...xs), Math.min(1 - Math.max(...xs), dx)); dy = Math.max(-Math.min(...ys), Math.min(1 - Math.max(...ys), dy));
          z.polygon = drag.orig.map(q => [q[0] + dx, q[1] + dy]);
        }
        schedule();
      } else if (draft) {
        if (draft.t === 'rect') draft.b = p;
        else if (draft.t === 'free') { if (dist(p, draft.pts[draft.pts.length - 1]) > 0.004) draft.pts.push(p); }
        else draft.hover = p;
        schedule();
      }
    });
    svg.addEventListener('pointerup', () => {
      if (drag) {
        const changed = JSON.stringify(work) !== drag.before;
        if (changed) { undo.push(drag.before); markDirty(); }
        drag = null; paintShapes(); paintSide();
      } else if (draft && draft.t === 'rect') {
        const poly = rectPoly(draft.a, draft.b); draft = null;
        if (area(poly) >= MIN_AREA * 2) addZone(poly); else { paintShapes(); }
      } else if (draft && draft.t === 'free') {
        const pts = draft.pts; draft = null;
        if (pts.length < 8) { toast('Draw a closed outline around the area.', 'warn'); paintShapes(); return; }
        addZone(freehandToPolygon(pts));
      }
    });
    svg.addEventListener('dblclick', ev => { if (canEdit && tool === 'poly') { ev.preventDefault(); finishPoly(); } });
    svg.addEventListener('contextmenu', ev => {
      ev.preventDefault();
      const z = byId(sel); const t = ev.target;
      if (canEdit && z && t.dataset && t.dataset.v !== undefined) deleteVertex(z, +t.dataset.v);
    });
  }
  function deleteVertex(z, i) {
    if (z.polygon.length <= 3) { toast('A zone needs at least 3 points. Delete the zone instead.', 'warn'); return; }
    pushUndo(); z.polygon.splice(i, 1); markDirty(); paintShapes(); paintSide();
  }

  // ------------------------------------------------------------------ toolbar, keys, live people, lifecycle
  function setTool(t) { tool = t; draft = null; paintShapes(); paintSide(); }
  $$('#zed-tools [data-tool]', root).forEach(b => b.addEventListener('click', () => setTool(b.dataset.tool)));
  $('#zed-undo', root).addEventListener('click', undoLast);
  $('#zed-refresh', root).addEventListener('click', takePicture);
  $('#zed-close', root).addEventListener('click', close);
  $('#zed-cam', root).addEventListener('change', e => { cam = e.target.value; sel = null; draft = null; snap = null; takePicture(); });
  root.addEventListener('keydown', ev => {
    if (['INPUT', 'SELECT', 'TEXTAREA'].includes(ev.target.tagName)) return;
    const k = ev.key.toLowerCase();
    if ((ev.ctrlKey || ev.metaKey) && k === 'z') { ev.preventDefault(); if (canEdit) undoLast(); }
    else if (k === 'escape') { if (draft) { draft = null; paintShapes(); } else if (sel) { sel = null; paintShapes(); paintSide(); } else close(); }
    else if (!canEdit) return;
    else if (k === 'enter') finishPoly();
    else if (k === 'backspace' && draft && draft.t === 'poly') { draft.pts.pop(); if (!draft.pts.length) draft = null; paintShapes(); ev.preventDefault(); }
    else if ((k === 'delete') && sel) removeZone(sel);
    else if (k === 'v') setTool('select'); else if (k === 'r') setTool('rect'); else if (k === 'p') setTool('poly'); else if (k === 'f') setTool('free');
  });
  const unsub = live.on(m => {
    if (m.type !== 'tracks' || m.camera !== cam) return;
    const now = performance.now();
    tracks = (m.tracks || []).filter(t => t.box).map(t => {
      if (t.torso) torsoSeen.set(t.id, [t.torso, now]);
      const k = torsoSeen.get(t.id);
      return {id: t.id, box: t.box, torso: k && now - k[1] < 1000 ? k[0] : null};
    });
    for (const [id, v] of torsoSeen) if (now - v[1] > 5000) torsoSeen.delete(id);
    if (now - liveT > 200) { liveT = now; paintLive(); }
  });

  async function save() {
    busy = true; paintSide();
    let ok = false;
    try { ok = await onSave(clone(work)); } catch (e) { toast(`Not saved: ${e.message}`, 'err', 8000); }
    busy = false;
    if (ok) { dirty = false; undo = []; teardown(); } else paintSide();
  }
  async function close() {
    if (dirty && canEdit && !await confirmDialog({title: 'Discard your changes?', body: 'The zones you drew or edited have not been saved.', confirm: 'Discard', danger: true})) return;
    teardown();
  }
  function teardown() { if (typeof unsub === 'function') unsub(); cancelAnimationFrame(raf); root.remove(); document.documentElement.style.overflow = ''; }

  paintSide(); root.focus(); takePicture();
  return {close: teardown};
}
