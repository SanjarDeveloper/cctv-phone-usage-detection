// Three.js office scene: procedural furniture (authored here, no third-party models), zones as FLOOR areas,
// approximate camera markers, anonymous articulated avatars. Everything is placed in WORLD metres through spatial.js.
import * as THREE from 'three';
import {OrbitControls} from '/static/vendor/three-0.170.0/addons/OrbitControls.js';
import {TransformControls} from '/static/vendor/three-0.170.0/addons/TransformControls.js';
import {worldToRender} from './spatial.js';

const MAT = {};
function mat(key, opts) { return MAT[key] || (MAT[key] = new THREE.MeshStandardMaterial(opts)); }
const M = () => ({
  wood: mat('wood', {color: 0xb08a5c, roughness: 0.7}), floor: mat('floor', {color: 0xc9a67a, roughness: 0.85}),
  metal: mat('metal', {color: 0x1e1f22, roughness: 0.4, metalness: 0.6}), dark: mat('dark', {color: 0x2a2c30, roughness: 0.9}),
  wall: mat('wall', {color: 0x2b3038, roughness: 0.95, side: THREE.DoubleSide}), white: mat('white', {color: 0xeeeeea, roughness: 0.6}),
  leaf: mat('leaf', {color: 0x3f8f4a, roughness: 0.8}), fabric: mat('fabric', {color: 0x2d2f33, roughness: 1}),
  screen: mat('screen', {color: 0x0d1117, roughness: 0.3, emissive: 0x0a1a2a}), glass: mat('glass', {color: 0x9fc8e8, transparent: true, opacity: 0.25}),
  board: mat('board', {color: 0xf6f6f2, roughness: 0.4}), person: mat('person', {color: 0xe8e8e8, roughness: 0.6}),
});

function box(w, h, d, m) { const g = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), m); g.castShadow = g.receiveShadow = true; return g; }
function cyl(rt, rb, h, m, seg = 16) { const g = new THREE.Mesh(new THREE.CylinderGeometry(rt, rb, h, seg), m); g.castShadow = true; return g; }

// one furniture item: local frame x = width, y (up) = height, z = depth; centred on its floor footprint
export function buildObject(o) {
  const m = M(), g = new THREE.Group(), {w, d, h} = o;
  const add = (mesh, x, y, z) => { mesh.position.set(x, y, z); g.add(mesh); return mesh; };
  switch (o.type) {
    case 'desk': {
      add(box(w, 0.04, d, m.wood), 0, h, 0);
      for (const sx of [-1, 1]) { add(box(0.05, h, 0.05, m.metal), sx * (w / 2 - 0.05), h / 2, d / 2 - 0.05);
        add(box(0.05, h, 0.05, m.metal), sx * (w / 2 - 0.05), h / 2, -d / 2 + 0.05); add(box(0.05, 0.05, d - 0.1, m.metal), sx * (w / 2 - 0.05), 0.05, 0); }
      break;
    }
    case 'chair': {
      add(box(0.48, 0.07, 0.46, m.dark), 0, 0.48, 0); add(box(0.46, 0.5, 0.05, m.dark), 0, 0.78, -0.22);
      add(cyl(0.03, 0.03, 0.42, m.metal), 0, 0.24, 0); add(cyl(0.28, 0.28, 0.03, m.metal, 5), 0, 0.03, 0);
      break;
    }
    case 'shelf': {
      for (const sx of [-1, 1]) for (const sz of [-1, 1]) add(box(0.03, h, 0.03, m.metal), sx * (w / 2 - 0.02), h / 2, sz * (d / 2 - 0.02));
      for (let i = 0; i < 5; i++) add(box(w - 0.04, 0.025, d - 0.04, m.wood), 0, 0.1 + i * (h - 0.2) / 4, 0);
      for (let i = 0; i < 6; i++) add(box(0.12 + (i % 3) * 0.08, 0.12, 0.2, i % 2 ? m.white : m.dark), -w / 2 + 0.25 + i * (w - 0.5) / 5, 0.1 + (i % 4 + 1) * (h - 0.2) / 4 + 0.07, 0);
      break;
    }
    case 'beanbag': {
      const s = new THREE.Mesh(new THREE.SphereGeometry(0.5, 20, 14), m.fabric); s.scale.set(w, h * 0.9, d); s.castShadow = true;
      add(s, 0, h * 0.42, 0); break;
    }
    case 'plant': {
      const pot = cyl(w * 0.45, w * 0.35, h * 0.45, m.white, 20); add(pot, 0, h * 0.225, 0);
      for (let i = 0; i < 9; i++) { const lf = new THREE.Mesh(new THREE.ConeGeometry(0.06, h * 0.55, 5), m.leaf);
        lf.position.set(Math.cos(i * 0.7) * 0.12, h * 0.7, Math.sin(i * 0.7) * 0.12); lf.rotation.set(Math.sin(i) * 0.6, i, Math.cos(i) * 0.6); lf.castShadow = true; g.add(lf); }
      break;
    }
    case 'column': add(box(w, h, d, m.dark), 0, h / 2, 0); break;
    case 'cabinet': add(box(w, h, d, m.dark), 0, h / 2, 0); break;
    case 'tv': add(box(w, 0.7, 0.06, m.screen), 0, h - 0.4, 0); add(box(0.08, h - 0.7, 0.08, m.metal), 0, (h - 0.7) / 2, 0);
      add(box(0.6, 0.04, d, m.metal), 0, 0.02, 0); break;
    case 'whiteboard': add(box(w, h * 0.55, 0.03, m.board), 0, h * 0.62, 0); add(box(0.04, h * 0.35, 0.04, m.metal), -w / 2 + 0.05, h * 0.18, 0);
      add(box(0.04, h * 0.35, 0.04, m.metal), w / 2 - 0.05, h * 0.18, 0); break;
    case 'monitor': add(box(Math.max(w, d), h * 0.75, 0.03, m.screen), 0, 0.75 + h * 0.5, 0); break;
    case 'laptop': add(box(w, 0.015, d, m.white), 0, 0.77, 0); add(box(w, 0.015, d, m.screen), 0, 0.88, -d / 2).rotation.x = -1.2; break;
    case 'sign': add(box(w, h, 0.05, m.dark), 0, 1.0 + h / 2, 0); break;
    case 'window': add(box(w, h, 0.03, m.glass), 0, 0.9 + h / 2, 0); break;
    case 'door': add(box(w, h, 0.05, mat('door', {color: 0x6b4a2e})), 0, h / 2, 0); break;
    case 'camera': { const c = box(0.18, 0.12, 0.12, m.white); add(c, 0, h, 0); break; }
    default: add(box(w, h, d, m.dark), 0, h / 2, 0);
  }
  const [rx, ry, rz] = worldToRender(o.x, o.y, 0);
  g.position.set(rx, ry, rz);
  g.rotation.y = (o.rot || 0) * Math.PI / 180;
  g.userData = {kind: 'object', obj: o};
  return g;
}

// ------------------------------------------------------------------ anonymous articulated avatar
export function buildAvatar(color = 0xe8e8e8) {
  const m = new THREE.MeshStandardMaterial({color, roughness: 0.6, transparent: true});
  const g = new THREE.Group();
  const limb = (len, r) => { const p = new THREE.Group(); const c = new THREE.Mesh(new THREE.CapsuleGeometry(r, len, 4, 8), m);
    c.position.y = -len / 2; c.castShadow = true; p.add(c); return p; };
  const hips = new THREE.Group(); hips.position.y = 0.95; g.add(hips);
  const torso = new THREE.Mesh(new THREE.CapsuleGeometry(0.16, 0.45, 4, 8), m); torso.position.y = 0.3; torso.castShadow = true;
  const chest = new THREE.Group(); hips.add(chest); chest.add(torso);
  const head = new THREE.Mesh(new THREE.SphereGeometry(0.12, 16, 12), m); head.position.y = 0.72; chest.add(head);
  const parts = {hips, chest};
  for (const [side, sx] of [['l', -1], ['r', 1]]) {
    const thigh = limb(0.42, 0.07); thigh.position.set(sx * 0.1, 0, 0); hips.add(thigh);
    const shin = limb(0.42, 0.06); shin.position.y = -0.46; thigh.add(shin);
    const arm = limb(0.3, 0.05); arm.position.set(sx * 0.22, 0.55, 0); chest.add(arm);
    const fore = limb(0.28, 0.045); fore.position.y = -0.33; arm.add(fore);
    Object.assign(parts, {[side + 'Thigh']: thigh, [side + 'Shin']: shin, [side + 'Arm']: arm, [side + 'Fore']: fore});
  }
  g.userData = {kind: 'person', parts, mat: m};
  return g;
}

// Pose from an ESTIMATED state - a visualization, not motion capture. Phase drives only the walking cycle.
export function poseAvatar(av, state, phase, act) {
  const p = av.userData.parts;
  for (const k of Object.keys(p)) if (p[k].rotation) p[k].rotation.set(0, 0, 0);
  p.hips.position.y = 0.95; p.chest.rotation.set(0, 0, 0);
  if (state === 'walking') {
    const s = Math.sin(phase) * 0.5;
    p.lThigh.rotation.x = s; p.rThigh.rotation.x = -s; p.lShin.rotation.x = Math.max(0, -s) * 0.8; p.rShin.rotation.x = Math.max(0, s) * 0.8;
    p.lArm.rotation.x = -s * 0.7; p.rArm.rotation.x = s * 0.7;
  } else if (state === 'sitting') {
    p.hips.position.y = 0.5; p.lThigh.rotation.x = p.rThigh.rotation.x = -1.45; p.lShin.rotation.x = p.rShin.rotation.x = 1.45;
    p.lArm.rotation.x = p.rArm.rotation.x = -0.5;
  } else if (state === 'reclining') {
    p.hips.position.y = 0.45; p.chest.rotation.x = -1.1; p.lThigh.rotation.x = p.rThigh.rotation.x = -1.2; p.lShin.rotation.x = p.rShin.rotation.x = 1.0;
  }
  if (act === 'phone') { p.rArm.rotation.x = -1.35; p.rFore.rotation.x = -1.6; }              // phone raised in one hand
  else if (act === 'working') { p.lArm.rotation.x = p.rArm.rotation.x = -0.95; p.lFore.rotation.x = p.rFore.rotation.x = -0.45; }   // hands on the desk
}

export function makeLabel(text, bg = 'rgba(20,20,20,.85)') {
  const c = document.createElement('canvas'); c.width = 512; c.height = 96;
  const x = c.getContext('2d'); x.font = '600 34px Barlow, system-ui, sans-serif';
  const w = Math.min(500, x.measureText(text).width + 24);
  x.fillStyle = bg; x.fillRect(0, 10, w, 60); x.fillStyle = '#fff'; x.fillText(text, 12, 52);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace;
  const s = new THREE.Sprite(new THREE.SpriteMaterial({map: t, depthTest: false, transparent: true}));
  s.scale.set(1.6, 0.3, 1); s.center.set(0, 0); s.renderOrder = 10;
  return s;
}

export function disposeTree(root) {
  root.traverse(n => {
    if (n.geometry) n.geometry.dispose();
    if (n.material) for (const mm of [].concat(n.material)) { if (mm.map) mm.map.dispose(); if (!Object.values(MAT).includes(mm)) mm.dispose(); }
  });
}

export function createViewer(host, {onPick, onEdit} = {}) {
  let renderer;
  try { renderer = new THREE.WebGLRenderer({antialias: true, powerPreference: 'low-power'}); }
  catch (e) { return null; }                                 // caller falls back to 2D
  renderer.setPixelRatio(Math.min(1.5, devicePixelRatio || 1));
  renderer.shadowMap.enabled = true; renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  host.appendChild(renderer.domElement);
  const scene = new THREE.Scene(); scene.background = new THREE.Color(0x14171a);
  const persp = new THREE.PerspectiveCamera(45, 1, 0.1, 200);
  const ortho = new THREE.OrthographicCamera(-10, 10, 10, -10, 0.1, 200);
  let cam = persp;
  const controls = new OrbitControls(persp, renderer.domElement);
  controls.enableDamping = true; controls.maxPolarAngle = Math.PI * 0.49;
  scene.add(new THREE.HemisphereLight(0xdfe8ff, 0x3a2e22, 1.2));
  const sun = new THREE.DirectionalLight(0xffffff, 1.6); sun.castShadow = true;
  sun.shadow.mapSize.set(1024, 1024); sun.shadow.camera.left = sun.shadow.camera.bottom = -12; sun.shadow.camera.right = sun.shadow.camera.top = 12;
  scene.add(sun, sun.target);
  const groups = {room: new THREE.Group(), walls: new THREE.Group(), furniture: new THREE.Group(), zones: new THREE.Group(),
                  cameras: new THREE.Group(), people: new THREE.Group(), trails: new THREE.Group(), uncertainty: new THREE.Group()};
  Object.values(groups).forEach(g => scene.add(g));
  let room = {width_m: 12, depth_m: 8, height_m: 3};
  const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();

  function setRoom(r) {
    room = r;
    for (const g of [groups.room, groups.walls]) { disposeTree(g); g.clear(); }
    const [cx, , cz] = worldToRender(r.width_m / 2, r.depth_m / 2);
    const floor = new THREE.Mesh(new THREE.PlaneGeometry(r.width_m, r.depth_m), M().floor);
    floor.rotation.x = -Math.PI / 2; floor.position.set(cx, 0, cz); floor.receiveShadow = true; floor.userData = {kind: 'floor'};
    groups.room.add(floor);
    const grid = new THREE.GridHelper(Math.max(r.width_m, r.depth_m), Math.max(r.width_m, r.depth_m), 0x000000, 0x000000);
    grid.material.opacity = 0.08; grid.material.transparent = true; grid.position.set(cx, 0.002, cz); groups.room.add(grid);
    const h = r.height_m || 3;
    for (const [x, y, w, rot] of [[r.width_m / 2, 0, r.width_m, 0], [r.width_m / 2, r.depth_m, r.width_m, 0],
                                  [0, r.depth_m / 2, r.depth_m, 90], [r.width_m, r.depth_m / 2, r.depth_m, 90]]) {
      const wall = new THREE.Mesh(new THREE.PlaneGeometry(w, h), M().wall);
      const [wx, , wz] = worldToRender(x, y); wall.position.set(wx, h / 2, wz); wall.rotation.y = rot * Math.PI / 180;
      // inward normal in WORLD coordinates + a point on the wall: the cutaway hides walls the viewer is behind
      wall.userData = {kind: 'wall', at: [x, y], normal: rot ? (x === 0 ? [1, 0] : [-1, 0]) : (y === 0 ? [0, 1] : [0, -1])};
      groups.walls.add(wall);
    }
    sun.position.set(cx + 4, 9, cz + 6); sun.target.position.set(cx, 0, cz);
    resetView();
  }
  function resetView() {
    const [cx, , cz] = worldToRender(room.width_m / 2, room.depth_m / 2);
    const span = Math.max(room.width_m, room.depth_m);
    persp.position.set(cx + span * 0.35, span * 0.75, cz + span * 0.85); controls.target.set(cx, 0, cz); controls.update();
    ortho.position.set(cx, 30, cz + 0.001); ortho.lookAt(cx, 0, cz);
  }
  function setTopDown(on) {
    cam = on ? ortho : persp;
    controls.object = cam; controls.enableRotate = !on; tc.camera = cam; resetView(); resize();
  }
  function setLayout(objs) {
    const sel = tc.object && tc.object.userData.obj ? tc.object.userData.obj.id : null;
    tc.detach();
    disposeTree(groups.furniture); groups.furniture.clear(); disposeTree(groups.cameras); groups.cameras.clear();
    for (const o of objs) (o.type === 'camera' ? groups.cameras : groups.furniture).add(buildObject(o));
    if (sel) select(sel);
  }
  // ---- direct manipulation (layout editing): TransformControls on the selected object
  const tc = new TransformControls(persp, renderer.domElement);
  tc.setTranslationSnap(0.05); tc.setRotationSnap(THREE.MathUtils.degToRad(5)); tc.setScaleSnap(0.05);
  tc.setSize(0.9);
  scene.add(tc.getHelper());
  let editable = false;
  tc.addEventListener('dragging-changed', e => { controls.enabled = !e.value; if (!e.value) commit(); });
  tc.addEventListener('objectChange', () => {
    const g = tc.object; if (!g) return;
    if (tc.getMode() === 'translate') g.position.y = 0;               // furniture stays on the floor
    if (onEdit) onEdit(readBack(g, false));
  });
  function readBack(g, final) {                                          // group -> world object fields
    const o = g.userData.obj;
    const r = {id: o.id, x: +g.position.x.toFixed(3), y: +(-g.position.z).toFixed(3),
               rot: +(((THREE.MathUtils.radToDeg(g.rotation.y) % 360) + 360) % 360).toFixed(1)};
    if (tc.getMode() === 'scale' || final) {
      r.w = +Math.max(0.05, o.w * g.scale.x).toFixed(3); r.h = +Math.max(0.02, o.h * g.scale.y).toFixed(3);
      r.d = +Math.max(0.05, o.d * g.scale.z).toFixed(3);
    }
    return r;
  }
  function commit() {                                                    // end of a drag: bake size into the model
    const g = tc.object; if (!g || !onEdit) return;
    const r = readBack(g, true);
    onEdit({...r, final: true});
  }
  function select(id) {
    const g = [...groups.furniture.children, ...groups.cameras.children].find(x => x.userData.obj && x.userData.obj.id === id);
    if (g && editable) tc.attach(g); else tc.detach();
    return g;
  }
  function setMode(m) {
    tc.setMode(m);
    tc.showX = m !== 'rotate'; tc.showZ = m !== 'rotate'; tc.showY = m !== 'translate';   // floor moves, Y-axis turns
  }
  setMode('translate');
  function setZones(zones, statusById) {
    disposeTree(groups.zones); groups.zones.clear();
    for (const z of zones) {
      const st = (statusById[z.id] || {}).coverage || 'uncalibrated';
      const col = !z.enabled ? 0x777777 : z.estimated ? 0xff9f43 : st === 'monitoring' ? 0xff4d4f : 0xb0b0b0;
      const shape = new THREE.Shape(z.polygon.map(([x, y]) => new THREE.Vector2(x, y)));
      const mesh = new THREE.Mesh(new THREE.ShapeGeometry(shape), new THREE.MeshBasicMaterial({color: col, transparent: true,
        opacity: st === 'monitoring' ? 0.32 : 0.18, depthWrite: false, side: THREE.DoubleSide}));
      mesh.rotation.x = -Math.PI / 2; mesh.position.y = 0.01;           // shape XY = world XY -> render (x, 0, -y)
      mesh.scale.set(1, 1, 1); mesh.userData = {kind: 'zone', zone: z, status: st};
      groups.zones.add(mesh);
      const pts = z.polygon.concat([z.polygon[0]]).map(([x, y]) => new THREE.Vector3(...worldToRender(x, y, 0.02)));
      const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts),
        new THREE.LineDashedMaterial({color: col, dashSize: 0.25, gapSize: 0.12}));
      line.computeLineDistances(); groups.zones.add(line);
      const lab = makeLabel(z.estimated ? `${z.name} · drawn on the camera picture (floor patch is an estimate)`
        : `${z.name} · ${st === 'monitoring' ? 'monitoring (floor position)' : st === 'disabled' ? 'off' : 'uncalibrated - not monitoring'}`,
        z.estimated ? 'rgba(170,90,20,.92)' : st === 'monitoring' ? 'rgba(200,40,40,.9)' : 'rgba(80,80,80,.9)');
      const [lx, , lz] = worldToRender(z.polygon[0][0], z.polygon[0][1]); lab.position.set(lx, 0.35, lz); groups.zones.add(lab);
    }
  }
  function resize() {
    const r = host.getBoundingClientRect(); const w = Math.max(50, r.width), h = Math.max(50, r.height);
    renderer.setSize(w, h, false); renderer.domElement.style.width = '100%'; renderer.domElement.style.height = '100%';
    persp.aspect = w / h; persp.updateProjectionMatrix();
    const span = Math.max(room.width_m, room.depth_m) * 0.62, a = w / h;
    ortho.left = -span * a; ortho.right = span * a; ortho.top = span; ortho.bottom = -span; ortho.updateProjectionMatrix();
  }
  const ro = new ResizeObserver(resize); ro.observe(host);
  resize();                                   // size now: observers do not run while the page is hidden
  let cutaway = true;
  function updateCutaway() {             // cutaway: hide every wall the viewer is outside of; top-down: no walls
    const [wx, wy] = [cam.position.x, -cam.position.z];                 // render -> world (x, y)
    for (const w of groups.walls.children) {
      const [ax, ay] = w.userData.at, [nx, ny] = w.userData.normal;
      const inside = (wx - ax) * nx + (wy - ay) * ny > 0;
      w.visible = cam !== ortho && (!cutaway || inside);
    }
  }
  function pick(ev) {
    const r = renderer.domElement.getBoundingClientRect();
    ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
    scene.updateMatrixWorld(); cam.updateMatrixWorld();          // correct even before / without a rendered frame
    ray.setFromCamera(ndc, cam);
    const hits = ray.intersectObjects([groups.people, groups.furniture, groups.zones, groups.cameras, groups.room], true);
    for (const h of hits) { let n = h.object; while (n && !n.userData.kind) n = n.parent; if (n) return {hit: n, point: h.point}; }
    return null;
  }
  let down = null;
  renderer.domElement.addEventListener('pointerdown', ev => { down = [ev.clientX, ev.clientY]; });
  renderer.domElement.addEventListener('click', ev => {                   // a click, not the end of an orbit or a gizmo drag
    if (tc.dragging || (down && Math.hypot(ev.clientX - down[0], ev.clientY - down[1]) > 5)) return;
    const p = pick(ev); if (p && onPick) onPick(p);
  });
  let raf = 0, running = true, frameCb = null, frames = 0, fpsT = performance.now(), fps = 0;
  function loop() {
    raf = requestAnimationFrame(loop);
    if (!running) return;
    controls.update(); updateCutaway();
    if (frameCb) frameCb();
    renderer.render(scene, cam);
    frames++; const now = performance.now(); if (now - fpsT > 1000) { fps = frames * 1000 / (now - fpsT); frames = 0; fpsT = now; }
  }
  const onVis = () => { running = !document.hidden; };
  document.addEventListener('visibilitychange', onVis);
  loop();
  return {
    THREE, scene, groups, controls, setRoom, setLayout, setZones, setTopDown, resetView, pick,
    get fps() { return fps; }, get camera() { return cam; },
    setCutaway(on) { cutaway = on; }, onFrame(fn) { frameCb = fn; },
    select, setMode, deselect() { tc.detach(); }, setEditable(on) { editable = on; if (!on) tc.detach(); },
    get gizmoMode() { return tc.getMode(); },
    dispose() {
      cancelAnimationFrame(raf); ro.disconnect(); document.removeEventListener('visibilitychange', onVis); controls.dispose();
      tc.detach(); tc.dispose();
      for (const g of Object.values(groups)) disposeTree(g);
      for (const m of Object.values(MAT)) m.dispose(); for (const k of Object.keys(MAT)) delete MAT[k];
      renderer.dispose(); renderer.domElement.remove();
    },
  };
}
