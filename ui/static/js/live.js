// Live monitoring: camera grid, WebRTC players, metadata overlays, "now" and recent incidents.
import {$, $$, api, esc, icon, live, ago, fmtDur, toast} from './core.js';
import {health} from './app.js';
import {t as tr} from './i18n.js';

let CFG = null, root = null, unsub = [], players = new Map(), cams = new Map(), timers = [], io = null;
const pref = (k, d) => { try { return localStorage.getItem('nm.live.' + k) ?? d; } catch { return d; } };
const setPref = (k, v) => { try { localStorage.setItem('nm.live.' + k, v); } catch {} };
let layout = pref('layout', 'auto'), overlay = pref('overlay', '1') === '1', panel = pref('panel', '1') === '1', focused = null;
// overlay layers, each switchable (per browser): phone use, sleep posture, anonymous IDs (superadmin data only),
// danger zone (placeholder - the feature is not built yet)
const LAYERS = [['phone', 'Phone', 'phone'], ['sleep', 'Sleep', 'eye-off'], ['ids', 'IDs', 'person'], ['danger', 'Zones', 'scan']];
const layers = Object.fromEntries(LAYERS.map(([k]) => [k, pref('ov.' + k, '1') === '1']));
let zoneTwin = null;                  // zones + per-camera calibration (for drawing zones on the camera views)

const ZONE_COLORS = {
  hazard: '#ff4d4f',
  restricted_area: '#eb2f96',
  workstation: '#1890ff',
  break_area: '#52c41a',
  desk: '#caff33',
};

function getZoneColor(z) {
  if (!z) return '#ff4d4f';
  if (z.zone_type && ZONE_COLORS[z.zone_type]) return ZONE_COLORS[z.zone_type];
  const nl = (z.name || '').toLowerCase();
  if (nl.includes('work')) return '#1890ff';
  if (nl.includes('free') || nl.includes('break')) return '#52c41a';
  if (nl.includes('restrict')) return '#eb2f96';
  return '#ff4d4f';
}

function hexToRgba(hex, alpha) {
  let c = (hex || '#ff4d4f').replace('#', '');
  if (c.length === 3) c = c.split('').map(x => x + x).join('');
  const num = parseInt(c, 16);
  return `rgba(${(num >> 16) & 255}, ${(num >> 8) & 255}, ${num & 255}, ${alpha})`;
}

function zoneLabelText(z) {
  if (!z) return 'ZONE';
  if (z.name) {
    let n = z.name.replace(/\s*\([^)]*\)\s*$/, '').trim();
    n = n.replace(/\s*-\s*[a-zA-Z0-9_\s]+$/, '').trim();
    n = n.replace(/\s+/g, ' ').trim();
    const nl = n.toLowerCase();
    if (nl === 'workspace' || nl === 'workstation') return 'WORKSPACE';
    if (nl === 'free zone' || nl === 'break area') return 'FREE ZONE';
    if (nl === 'danger zone' || nl === 'hazard') return 'DANGER ZONE';
    if (nl === 'restricted area') return 'RESTRICTED AREA';
    if (n) return n.toUpperCase();
  }
  if (z.zone_type === 'workstation') return 'WORKSPACE';
  if (z.zone_type === 'break_area') return 'FREE ZONE';
  if (z.zone_type === 'restricted_area') return 'RESTRICTED AREA';
  if (z.zone_type === 'hazard') return 'DANGER ZONE';
  return 'ZONE';
}

async function loadZones() {
  try { const r = await api('/api/zones'); zoneTwin = {zones: r.zoneset.zones, cal: r.calibration || {},
    status: Object.fromEntries(((r.health || {}).zones || []).map(z => [z.id, z]))}; } catch { zoneTwin = null; }
}
function projectInv(Hinv, [x, y]) {
  const [a, b, c] = Hinv; const w = c[0] * x + c[1] * y + c[2];
  return [(a[0] * x + a[1] * y + a[2]) / w, (b[0] * x + b[1] * y + b[2]) / w];
}

// ------------------------------------------------------------------ WebRTC player (signaling via our authenticated API)
export class Player {
  constructor(cam, video, onState) {
    this.cam = cam; this.video = video; this.onState = onState;
    this.pc = null; this.want = false; this.retry = 0; this.timer = null; this.busy = false; this.lastTry = 0; this.gen = 0;
  }
  set(state, detail = '') { this.state = state; this.onState(state, detail); }
  start() {
    if (this.want) return;
    this.want = true; this.retry = 0; this.schedule(0);
  }
  stop() {
    this.want = false; clearTimeout(this.timer); this.timer = null; this.gen++;
    this.drop();
    this.video.srcObject = null;
    this.set('paused');
  }
  retryNow() { this.retry = 0; this.schedule(0); }
  drop() {                                        // detach handlers first: a closing peer must not trigger retries
    const pc = this.pc; this.pc = null;
    if (pc) { pc.ontrack = pc.onconnectionstatechange = null; try { pc.close(); } catch {} }
    clearInterval(this.wd); this.wd = null;
    const ws = this.ws; this.ws = null;
    if (ws) { ws.onmessage = ws.onclose = null; try { ws.close(); } catch {} }
    if (this.msUrl) { URL.revokeObjectURL(this.msUrl); this.msUrl = null; this.video.removeAttribute('src'); this.video.load(); }
  }
  schedule(ms) {
    clearTimeout(this.timer);
    const wait = Math.max(ms, 1000 - (Date.now() - this.lastTry));   // never more than one attempt per second
    this.timer = setTimeout(() => { this.timer = null; this.connect(); }, wait);
  }
  async connect() {
    if (!this.want || this.busy) return;
    this.busy = true; this.lastTry = Date.now();
    const gen = ++this.gen;
    this.drop();
    this.set(this.retry ? 'reconnecting' : 'connecting', this.why || '');
    this.video.onplaying = () => { if (gen === this.gen) { this.retry = 0; this.why = ''; this.set('live'); } };
    if (Player.mse) { try { await this.connectMse(gen); } finally { this.busy = false; } return; }
    try {
      const pc = this.pc = new RTCPeerConnection({iceServers: [], bundlePolicy: 'max-bundle'});
      pc.addTransceiver('video', {direction: 'recvonly'});
      pc.ontrack = e => { this.video.srcObject = e.streams[0] || new MediaStream([e.track]); };
      pc.onconnectionstatechange = () => {
        if (gen !== this.gen) return;
        const st = pc.connectionState;
        if (st === 'failed') this.later('Connection lost');
        else if (st === 'disconnected') setTimeout(() => {           // often recovers by itself within seconds
          if (gen === this.gen && pc.connectionState === 'disconnected') this.later('Connection interrupted');
        }, 5000);
      };
      await pc.setLocalDescription(await pc.createOffer());
      await new Promise(res => {                  // non-trickle: wait for host candidates (max 1.5 s)
        if (pc.iceGatheringState === 'complete') return res();
        const t = setTimeout(res, 1500);
        pc.addEventListener('icegatheringstatechange', () => { if (pc.iceGatheringState === 'complete') { clearTimeout(t); res(); } });
      });
      if (gen !== this.gen) return;
      const r = await api(`/api/stream/${encodeURIComponent(this.cam)}/webrtc`, {method: 'POST', body: pc.localDescription.sdp,
        headers: {'Content-Type': 'application/sdp'}, raw: true});
      if (gen !== this.gen) return;
      await pc.setRemoteDescription({type: 'answer', sdp: await r.text()});
      setTimeout(() => { if (gen === this.gen && this.state !== 'live') this.later('No video received'); }, 12000);
    } catch (e) {
      if (e.status === 401 || gen !== this.gen) return;
      this.later(e.status === 502 ? 'Video service unavailable' : (e.message || 'Could not start video'));
    } finally {
      this.busy = false;
    }
  }
  // Fallback when WebRTC media cannot reach us (phone on mobile data via the public HTTPS address):
  // go2rtc's fMP4 stream relayed over an authenticated WebSocket on the same HTTPS connection.
  async connectMse(gen) {
    const MS = window.ManagedMediaSource || window.MediaSource;
    const ok = c => MS.isTypeSupported(`video/mp4; codecs="${c}"`);
    // H.265-capable browsers get the camera's own 2K stream untouched (no re-encode); others a 720p H.264 copy
    const hevc = ok('hvc1.1.6.L153.B0');
    const codecs = (hevc ? ['hvc1.1.6.L153.B0', 'avc1.640029', 'avc1.64002A', 'avc1.640033']
                         : ['avc1.640029', 'avc1.64002A', 'avc1.640033', 'avc1.64001F']).filter(ok).join(',');
    const ms = new MS();
    this.video.srcObject = null; this.video.disableRemotePlayback = true;
    this.video.src = this.msUrl = URL.createObjectURL(ms);
    await new Promise(r => ms.addEventListener('sourceopen', r, {once: true}));
    if (gen !== this.gen) return;
    const ws = this.ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}` +
      `/ws/stream/${encodeURIComponent(this.cam)}?q=${hevc ? 'orig' : '720'}`);
    ws.binaryType = 'arraybuffer';
    let sb = null; const queue = []; const v = this.video;
    const pump = () => {
      if (!sb || sb.updating || gen !== this.gen) return;
      const b = sb.buffered;
      if (b.length) {
        const start = b.start(0), end = b.end(b.length - 1), lag = end - v.currentTime;
        // keep ~15 s of history, always measured from the data (the clock can run ahead of it)
        if (end - start > 30) { try { sb.remove(start, Math.min(v.currentTime, end) - 15); } catch {} return; }
        // far behind, in a gap, or the clock ran past the data (camera timestamp drift): resync near the edge
        if (lag > 4 || lag < -0.3 || v.currentTime < start) v.currentTime = Math.max(start, end - 1.2);
        v.playbackRate = lag > 2 ? 1.08 : 1;       // small lag: catch up smoothly instead of jumping
        if (v.paused && lag > 0.4) v.play().catch(() => {});   // resume after an underrun
      }
      if (!queue.length) return;
      try { sb.appendBuffer(queue[0]); queue.shift(); }
      catch (e) {
        if (e.name === 'QuotaExceededError' && b.length) { try { sb.remove(b.start(0), v.currentTime - 2); } catch {} }
        else this.later('Video decode error');
      }
    };
    ws.onopen = () => ws.send(JSON.stringify({type: 'mse', value: codecs}));
    ws.onmessage = e => {
      if (gen !== this.gen) return;
      if (typeof e.data !== 'string') {
        queue.push(e.data);
        if (queue.length > 120) { this.later('Connection too slow'); return; }   // cannot keep up: restart fresh
        pump(); return;
      }
      const m = JSON.parse(e.data);
      if (m.type === 'mse' && !sb) {
        sb = ms.addSourceBuffer(m.value); sb.mode = 'segments'; sb.addEventListener('updateend', pump);
        v.play().catch(() => {});
      } else if (m.type === 'error') this.later('Video service unavailable');
    };
    ws.onclose = e => { if (gen === this.gen) this.later(e.code === 4401 ? 'Sign in required' : 'Connection lost'); };
    // watchdog: playback frozen for 8 s while the tab is visible -> reconnect (mobile network hiccups, decoder stalls)
    let lastT = -1, still = 0;
    this.wd = setInterval(() => {
      if (gen !== this.gen) return;
      if (document.hidden) { still = 0; return; }
      pump();
      const f = v.getVideoPlaybackQuality ? v.getVideoPlaybackQuality().totalVideoFrames : v.currentTime;
      still = f === lastT ? still + 2 : 0; lastT = f;           // count decoded frames, not the clock
      if (still >= 8 && this.state === 'live') this.later('Playback stalled');
    }, 2000);
    setTimeout(() => { if (gen === this.gen && this.state !== 'live') this.later('No video received'); }, 15000);
  }
  later(why) {
    if (!this.want || this.timer) return;         // one pending retry at most
    if (!Player.mse && this.pc && (window.ManagedMediaSource || window.MediaSource)) {
      Player.mse = true;                          // WebRTC media blocked on this network: all players switch
      try { sessionStorage.setItem('nm_mse', '1'); } catch {}
      this.drop(); this.schedule(0); return;
    }
    this.why = why;
    this.retry++;
    this.drop();
    this.set(this.retry > 3 ? 'offline' : 'reconnecting', why);
    this.schedule(Math.min(30000, 1500 * 2 ** (this.retry - 1)));
  }
}

try { Player.mse = sessionStorage.getItem('nm_mse') === '1' || new URLSearchParams(location.search).get('video') === 'mse'; } catch {}

// ------------------------------------------------------------------ view
export async function mount(el) {
  root = el;
  CFG = await api('/api/config');
  if (CFG.remote && (window.ManagedMediaSource || window.MediaSource)) Player.mse = true;   // skip the doomed WebRTC try
  el.innerHTML = `
    <div id="live-banner"></div>
    <div class="live ${panel ? '' : 'no-panel'}" id="live">
      <section aria-label="Cameras">
        <div class="toolbar" style="margin-bottom:14px">
          <div class="seg" role="group" aria-label="Layout">
            ${[['auto', 'grid-auto', 'Automatic'], ['1', 'grid-1', 'One per row'], ['2', 'grid-2', 'Two per row'], ['3', 'grid-3', 'Three per row']]
              .map(([v, ic, l]) => `<button data-layout="${v}" aria-pressed="${layout === v}" title="${l}" aria-label="${l}">${icon(ic, 'sm')}</button>`).join('')}
          </div>
          <button class="btn sm" id="ov-toggle" aria-pressed="${overlay}" title="Show or hide all overlays">${icon('layers', 'sm')}Overlays</button>
          <div class="seg" role="group" aria-label="Overlay layers">
            ${LAYERS.map(([k, l, ic]) => `<button data-layer="${k}" aria-pressed="${layers[k]}" title="Show ${l.toLowerCase()} overlay">${icon(ic, 'sm')}${l}</button>`).join('')}
          </div>
          <div style="flex:1"></div>
          <span class="faint" id="cam-count" style="font-size:12px"></span>
          <button class="btn sm" id="panel-toggle" aria-pressed="${panel}">${icon('panel', 'sm')}<span>Activity</span></button>
        </div>
        <div class="grid" id="grid"></div>
      </section>
      <aside class="side-panel" id="panel" aria-label="Activity" ${panel ? '' : 'hidden'}>
        <div class="panel"><div class="panel-h"><h2>Right now</h2><div class="spacer"></div><span class="faint" id="now-n" style="font-size:12px"></span></div>
          <div id="now"></div></div>
        <div class="panel"><div class="panel-h"><h2>Recent incidents</h2><div class="spacer"></div><a href="#/incidents" class="link-tap" style="font-size:12px">View all</a></div>
          <div id="recent"><div class="panel-b"><div class="skeleton" style="height:40px"></div></div></div></div>
        <div class="panel posture-panel" id="posture-panel" hidden><div class="panel-h"><h2>Possible sleeping posture · Experimental</h2>
          <span class="pill" title="Heuristic from body pose only: 10 s of supported evidence with short, bounded interruptions. It does not show that anyone is asleep and eye closure is not measured.">Experimental</span>
          <div class="spacer"></div><span class="faint" id="posture-health" style="font-size:12px"></span></div>
          <div id="posture-now"></div><div id="posture-events"></div></div>
        <div class="panel" id="ident-panel" hidden><div class="panel-h"><h2>Tracked today · Experimental</h2>
          <span class="pill" title="Anonymous, same-day records from appearance. A track is NOT a person: one person usually produces several tracks. Only confirmed identities join tracks; a possible match is NOT treated as the same person.">Anonymous</span>
          <div class="spacer"></div><span class="faint" id="ident-health" style="font-size:12px"></span></div>
          <div id="ident-list"></div></div>
      </aside>
    </div>`;
  const grid = $('#grid', el);
  if (!CFG.cameras.length) {
    grid.innerHTML = `<div class="panel empty" style="grid-column:1/-1">${icon('camera')}<b>No cameras configured</b>
      <span>Add cameras in the server configuration.</span></div>`;
  }
  for (const c of CFG.cameras) grid.appendChild(card(c));
  $('#cam-count', el).textContent = `${CFG.cameras.length} camera${CFG.cameras.length === 1 ? '' : 's'}`;
  applyLayout();

  $$('[data-layout]', el).forEach(b => b.addEventListener('click', () => {
    layout = b.dataset.layout; setPref('layout', layout);
    $$('[data-layout]', el).forEach(x => x.setAttribute('aria-pressed', String(x === b))); applyLayout();
  }));
  $$('[data-layer]', el).forEach(b => b.addEventListener('click', () => {
    const k = b.dataset.layer;
    layers[k] = !layers[k]; setPref('ov.' + k, layers[k] ? '1' : '0'); b.setAttribute('aria-pressed', String(layers[k]));
  }));
  $('#ov-toggle', el).addEventListener('click', e => {
    overlay = !overlay; setPref('overlay', overlay ? '1' : '0'); e.currentTarget.setAttribute('aria-pressed', String(overlay));
  });
  $('#panel-toggle', el).addEventListener('click', e => {
    panel = !panel; setPref('panel', panel ? '1' : '0'); e.currentTarget.setAttribute('aria-pressed', String(panel));
    $('#panel', el).hidden = !panel; $('#live', el).classList.toggle('no-panel', !panel);
  });

  // only cameras on screen hold a video connection; hidden ones are released after 5 s
  io = new IntersectionObserver(entries => {
    for (const en of entries) {
      const c = cams.get(en.target.dataset.cam); if (!c) continue;
      clearTimeout(c.hideTimer);
      if (en.isIntersecting && isShown(c.name)) c.player.start();
      else c.hideTimer = setTimeout(() => c.player.stop(), 5000);
    }
  }, {threshold: 0.05});
  cams.forEach(c => io.observe(c.el));
  window.__nmStart = () => cams.forEach(c => c.player.start());   // test hook: force players on in a hidden tab
  window.__nmDebug = () => [...cams.values()].map(c => ({cam: c.name, state: c.vstate, why: c.vwhy, want: c.player.want, busy: c.player.busy, gen: c.player.gen, retry: c.player.retry, timer: !!c.player.timer}));
  document.addEventListener('visibilitychange', onVisibility);

  unsub.push(live.on(onMsg), health.on(onHealth));
  timers.push(setInterval(renderOverlays, 100), setInterval(loadRecent, 15000), setInterval(loadPosture, 15000),
              setInterval(loadIdentities, 5000), setInterval(loadZones, 30000));
  loadPosture(); loadIdentities(); loadZones();
  document.addEventListener('keydown', onKey);
  loadRecent();
}

export function unmount() {
  unsub.forEach(u => u()); unsub = [];
  timers.forEach(clearInterval); timers = [];
  cams.forEach(c => { c.player.stop(); clearTimeout(c.hideTimer); });
  cams.clear();
  if (io) io.disconnect();
  document.removeEventListener('visibilitychange', onVisibility);
  document.removeEventListener('keydown', onKey);
  closeFocus(true);
}

function isShown(name) { return !focused || focused === name; }

function onVisibility() {
  cams.forEach(c => {
    clearTimeout(c.hideTimer);
    if (document.hidden) c.hideTimer = setTimeout(() => c.player.stop(), 30000);
    else if (isShown(c.name)) c.player.start();
  });
}

function applyLayout() {
  const n = CFG.cameras.length;
  const cols = layout === 'auto' ? (n <= 1 ? 1 : n <= 4 ? 2 : n <= 9 ? 3 : 4) : +layout;
  $('#grid', root).style.setProperty('--cols', cols);
}

function card(c) {
  const el = document.createElement('article');
  el.className = 'cam'; el.dataset.cam = c.name;
  el.setAttribute('aria-label', `Camera ${c.name}`);
  el.innerHTML = `
    <div class="cam-h">
      ${icon('camera', 'sm')}<span class="name">${esc(c.name)}</span>
      ${c.alerts ? '' : `<span class="pill" title="This camera is shown but never raises incidents">${icon('eye', 'sm')}View only</span>`}
      <div class="spacer"></div>
      <button class="btn sm icon-only ghost" data-act="focus" aria-label="Focus ${esc(c.name)}" title="Focus (double-click video)">${icon('expand', 'sm')}</button>
    </div>
    <div class="stage">
      <video muted playsinline autoplay disablepictureinpicture aria-label="Live video, ${esc(c.name)}"></video>
      <canvas aria-hidden="true"></canvas>
      <span class="pill solid-danger alarm-tag" role="status">${icon('phone', 'sm')}<span data-k="alarm">Phone use</span></span>
      <div class="veil" data-k="veil">${icon('refresh')}<span>Connecting to video…</span></div>
    </div>
    <div class="cam-f"><span>People <b data-k="people">–</b></span><span data-k="verifying"></span><span class="faint" data-k="last"></span>
      <span class="spacer"></span><span data-k="video"></span><span data-k="analysis"></span></div>`;
  const video = el.querySelector('video');
  const st = {name: c.name, cfg: c, el, video, canvas: el.querySelector('canvas'), last: null, tbuf: [], vstate: 'standby', vwhy: ''};
  st.player = new Player(c.name, video, (s, why) => { st.vstate = s; st.vwhy = why; paintCard(st); });
  cams.set(c.name, st);
  el.querySelector('[data-act=focus]').addEventListener('click', () => focused ? closeFocus() : openFocus(c.name));
  el.querySelector('.stage').addEventListener('dblclick', () => focused ? closeFocus() : openFocus(c.name));
  paintCard(st);
  return el;
}

// ------------------------------------------------------------------ focus (fullscreen-style) view
function openFocus(name) {
  focused = name;
  const c = cams.get(name);
  cams.forEach(o => { if (o.name !== name) o.player.stop(); });   // other cameras stop decoding
  const wrap = document.createElement('div');
  wrap.className = 'focus-view'; wrap.id = 'focus'; wrap.setAttribute('role', 'dialog'); wrap.setAttribute('aria-modal', 'true');
  wrap.setAttribute('aria-label', `Focused camera ${name}`);
  wrap.innerHTML = `<div class="toolbar"><h2>${esc(name)}</h2><div style="flex:1"></div>
    <span class="faint" style="font-size:12px">Esc to close</span>
    <button class="btn sm" id="focus-close">${icon('shrink', 'sm')}Close</button></div>`;
  c.placeholder = document.createElement('div');
  c.el.replaceWith(c.placeholder);
  wrap.appendChild(c.el);
  c.el.classList.add('focus');
  document.body.appendChild(wrap);
  c.el.querySelector('[data-act=focus]').innerHTML = icon('shrink', 'sm');
  $('#focus-close').addEventListener('click', () => closeFocus());
  $('#focus-close').focus();
  c.player.start();
}

function closeFocus(silent) {
  const wrap = $('#focus');
  if (!wrap || !focused) { focused = null; return; }
  const c = cams.get(focused);
  focused = null;
  if (c && c.placeholder) {
    c.el.classList.remove('focus');
    c.placeholder.replaceWith(c.el);
    c.el.querySelector('[data-act=focus]').innerHTML = icon('expand', 'sm');
    if (!silent) c.el.querySelector('[data-act=focus]').focus();
  }
  wrap.remove();
  if (!silent) cams.forEach(o => { const r = o.el.getBoundingClientRect(); if (r.bottom > 0 && r.top < innerHeight) o.player.start(); });
}

function onKey(e) { if (e.key === 'Escape' && focused) closeFocus(); }

// ------------------------------------------------------------------ status per camera
function camHealth(name) {
  const h = health.data;
  return h ? h.video.cameras.find(c => c.name === name) : null;
}

function paintCard(st) {
  const el = st.el, h = camHealth(st.name), hd = health.data;
  const vmap = {
    live: ['ok', 'dot', 'Video live'], connecting: ['', 'refresh', 'Connecting'], reconnecting: ['warn', 'refresh', 'Reconnecting'],
    offline: ['danger', 'offline', 'Video offline'], paused: ['', 'eye-off', 'Paused'], standby: ['', 'eye-off', 'Standby'],
  };
  const [vc, vi, vt] = vmap[st.vstate] || vmap.connecting;
  el.querySelector('[data-k=video]').outerHTML = `<span data-k="video" class="pill ${vc}" title="${esc(st.vwhy || vt)}" aria-label="${vt}">${icon(vi, 'sm')}<span class="txt">${vt}</span></span>`;
  // analysis: frames reaching detection + (for alerting cameras) verification available
  const fresh = st.last && Date.now() / 1000 - st.last.t < 3;
  let a;
  if (!h || !h.ok || (!fresh && st.last)) a = ['danger', 'x-circle', 'Analysis stopped', 'No frames are being analysed for this camera'];
  else if (!st.last) a = ['', 'refresh', 'Analysis starting', 'Waiting for the first analysed frame'];
  else if (!st.cfg.alerts || !st.cfg.vlm) a = ['', 'scan', 'Detection only', 'People are tracked; this camera does not raise incidents'];
  else if (hd && hd.verification.state === 'down') a = ['warn', 'warn', 'Verification unavailable', 'Detections cannot be confirmed; alerts are on hold'];
  else a = ['ok', 'shield-check', 'Analysis active', 'Detection and verification running'];
  el.querySelector('[data-k=analysis]').outerHTML = `<span data-k="analysis" class="pill ${a[0]}" title="${a[3]}" aria-label="${a[2]}">${icon(a[1], 'sm')}<span class="txt">${a[2]}</span></span>`;
  const veil = el.querySelector('[data-k=veil]');
  const veils = {
    connecting: ['refresh', 'Connecting to video…', false],
    reconnecting: ['refresh', `Reconnecting… ${esc(st.vwhy)}`, false],
    offline: ['offline', `<b style="color:var(--text)">Video unavailable</b><br><span class="faint">${esc(st.vwhy || 'No connection')} · retrying automatically</span>`, true],
    paused: ['eye-off', document.hidden ? 'Video paused while this page is in the background.'
                                        : 'Video paused while this camera is off screen.', false],
    standby: ['eye-off', document.hidden ? 'Video starts when this page is visible.' : 'Starting video…', false],
  };
  if (st.vstate === 'live') veil.hidden = true;
  else {
    const [vi2, txt, retry] = veils[st.vstate] || veils.connecting;
    veil.hidden = false;
    veil.innerHTML = `${icon(vi2)}<span>${txt}</span>${retry ? '<button class="btn sm" data-act="retry">Retry now</button>' : ''}`;
    const rb = veil.querySelector('[data-act=retry]');
    if (rb) rb.addEventListener('click', () => st.player.retryNow());
  }
}

function onHealth() {
  cams.forEach(paintCard);
  const h = health.data, b = $('#live-banner', root);
  if (!b) return;
  if (health.error) b.innerHTML = `<div class="banner danger">${icon('offline')}<div><b>Server unreachable.</b> Live status and incidents are not updating.</div></div>`;
  else if (h && h.verification.state === 'down') b.innerHTML = `<div class="banner warn">${icon('warn')}<div><b>Verification unavailable.</b>
      People are still tracked, but phone use cannot be confirmed, so no incidents are raised or sent until it recovers.
      <a href="#/system">System status</a></div></div>`;
  else b.innerHTML = '';
}

// ------------------------------------------------------------------ metadata + overlays
function onMsg(d) {
  if (d.type === 'tracks') {
    const c = cams.get(d.camera); if (!c) return;
    if (window.__skew === undefined) window.__skew = d.t - Date.now() / 1000;
    c.last = d; c.tbuf.push(d); if (c.tbuf.length > 30) c.tbuf.shift();
    c.el.querySelector('[data-k=people]').textContent = d.people;
    const ver = d.tracks.filter(t => t.state === 'candidate').length;
    c.el.querySelector('[data-k=verifying]').innerHTML = ver ? `<span style="color:var(--warn)">${ver} being checked</span>` : '';
  } else if (d.type === 'posture') {
    const c = cams.get(d.camera); if (c) c.posture = d;
    postureHealth = d.health;
    renderPostureNow();
  } else if (d.type === 'event' || d.type === 'event_end' || d.type === 'zone_event' || d.type === 'zone_event_end') {
    loadRecent(); loadZones();
  } else if (d.type === 'socket') {
    if (d.state === 'reconnecting') cams.forEach(c => { c.last = null; paintCard(c); });
  }
}

const COL = {active: '#ff4d4f', candidate: '#ffb020', idle: '#e8e8e8', phone: '#5cc8ff', posture: '#9b6bff'};

function label(g, text, x, y, bg, fg, maxX) {
  g.font = '600 12px Barlow, system-ui, sans-serif';
  const w = g.measureText(text).width + 10, h = 18;
  const lx = Math.min(Math.max(0, x), Math.max(0, maxX - w)), ly = y - h < 0 ? y : y - h;   // keep inside the frame
  g.fillStyle = bg; g.fillRect(lx, ly, w, h);
  g.fillStyle = fg; g.fillText(text, lx + 5, ly + 9.5);
}

function renderOverlays() {
  const now = Date.now() / 1000 + (window.__skew || 0), maxAge = (CFG.overlay_max_age_s || 1), delay = (CFG.overlay_delay_ms || 0) / 1000;
  const rows = [];
  cams.forEach(c => {
    let d = null;
    for (const m of c.tbuf) if (m.t <= now - delay) d = m;
    const stale = !d || now - d.t > maxAge + delay;
    const cv = c.canvas, box = cv.getBoundingClientRect(), dpr = devicePixelRatio || 1;
    if (cv.width !== Math.round(box.width * dpr) || cv.height !== Math.round(box.height * dpr)) {
      cv.width = Math.round(box.width * dpr); cv.height = Math.round(box.height * dpr);
    }
    const g = cv.getContext('2d');
    g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, box.width, box.height);
    const tracks = stale ? [] : d.tracks;                        // stale metadata never stays on screen
    const activeNow = tracks.filter(p => p.state === 'active');
    c.el.classList.toggle('alarm', activeNow.length > 0);
    c.el.querySelector('[data-k=alarm]').textContent = activeNow.length
      ? `Phone use · ${activeNow.map(p => 'Person ' + p.id).join(', ')}` : 'Phone use';
    c.el.querySelector('[data-k=last]').textContent = stale && c.last ? 'Analysis data stale' : '';
    for (const p of tracks) if (p.state !== 'idle') rows.push({cam: c.name, ...p});
    if (!overlay || c.vstate === 'offline' || !tracks.length) return;
    const vw = c.video.videoWidth || 2304, vh = c.video.videoHeight || 1296;
    const s = Math.min(box.width / vw, box.height / vh), ox = (box.width - vw * s) / 2, oy = (box.height - vh * s) / 2;
    const map = b => [ox + b[0] * vw * s, oy + b[1] * vh * s, (b[2] - b[0]) * vw * s, (b[3] - b[1]) * vh * s];
    g.textBaseline = 'middle';
    const small = box.width < 480;
    // zones (floor polygons projected into this camera or drawn directly on camera picture)
    const cc = layers.danger && zoneTwin && zoneTwin.cal[c.name];
    const al = cc && ((cc.validated && cc.validated.Hinv && cc.validated) || (cc.approximate && cc.approximate.Hinv && cc.approximate));
    if (layers.danger && zoneTwin) for (const z of zoneTwin.zones) {        // camera-image zones: drawn straight on the picture
      if (!z.enabled || z.space !== 'image' || z.zone_type === 'desk' || !(z.cameras || []).includes(c.name)) continue;
      const mon = (zoneTwin.status[z.id] || {}).coverage === 'monitoring';
      const zcol = getZoneColor(z);
      const fillCol = mon ? hexToRgba(zcol, 0.14) : 'rgba(160,160,160,.12)';
      const strokeCol = mon ? hexToRgba(zcol, 0.9) : 'rgba(180,180,180,.9)';
      const pts = z.polygon.map(([x, y]) => [ox + x * vw * s, oy + y * vh * s]);
      g.beginPath(); pts.forEach(([x, y], i) => i ? g.lineTo(x, y) : g.moveTo(x, y)); g.closePath();
      g.fillStyle = fillCol; g.fill();
      g.strokeStyle = strokeCol; g.lineWidth = 2; g.stroke();
      label(g, `${z.name}${mon ? '' : ' · camera not healthy - not monitoring'}`, pts[0][0], pts[0][1],
            strokeCol, '#fff', box.width);
    }
    if (al) for (const z of zoneTwin.zones) {
      if (!z.enabled || z.space === 'image') continue;
      const mon = (zoneTwin.status[z.id] || {}).coverage === 'monitoring';
      const zcol = getZoneColor(z);
      const fillCol = mon ? hexToRgba(zcol, 0.14) : 'rgba(160,160,160,.12)';
      const strokeCol = mon ? hexToRgba(zcol, 0.9) : 'rgba(180,180,180,.9)';
      const pts = z.polygon.map(p => projectInv(al.Hinv, p)).map(([x, y]) => [ox + x / 2304 * vw * s, oy + y / 1296 * vh * s]);
      g.beginPath(); pts.forEach(([x, y], i) => i ? g.lineTo(x, y) : g.moveTo(x, y)); g.closePath();
      g.fillStyle = fillCol; g.fill();
      g.setLineDash(al.tier === 'validated' ? [] : [6, 5]); g.strokeStyle = strokeCol; g.lineWidth = 2; g.stroke(); g.setLineDash([]);
      label(g, `${z.name}${mon ? '' : al.tier === 'validated' ? ' · not monitoring' : ' · approximate preview - not monitoring'}`, pts[0][0], pts[0][1],
            strokeCol, '#fff', box.width);
    }
    if (layers.danger) for (const p of tracks) if (p.zone && p.zone.states && p.zone.states.length) {
      const st = p.zone.states, [X, Y, W, H] = map(p.box);
      const zids = p.zone.zones || [];
      const insideItems = [];
      const candItems = [];
      const estItems = [];

      for (let i = 0; i < st.length; i++) {
        const s = st[i];
        const zid = zids[i];
        const z = (zoneTwin && zoneTwin.zones) ? zoneTwin.zones.find(x => x.id === zid) : null;
        if (s === 'inside' || s === 'candidate_exit') {
          insideItems.push({zid, z, state: s});
        } else if (s === 'candidate_inside') {
          candItems.push({zid, z, state: s});
        } else if (s === 'possible_estimated') {
          estItems.push({zid, z, state: s});
        }
      }

      // Safety priority: hazard > restricted_area > workstation > break_area
      const TYPE_PRIO = {hazard: 4, restricted_area: 3, workstation: 2, break_area: 1};
      const prioSort = (a, b) => {
        const pa = TYPE_PRIO[a.z?.zone_type] || 0;
        const pb = TYPE_PRIO[b.z?.zone_type] || 0;
        return pb - pa;
      };

      insideItems.sort(prioSort);
      candItems.sort(prioSort);
      estItems.sort(prioSort);

      const inside = insideItems.length > 0;
      const cand = !inside && candItems.length > 0;
      const est = !inside && !cand && estItems.length > 0;

      if (inside) {
        const primary = insideItems[0];
        const z = primary.z;
        const zname = zoneLabelText(z);
        const col = getZoneColor(z);
        g.save();
        g.lineWidth = 3;
        g.strokeStyle = col;
        g.strokeRect(X - 3, Y - 3, W + 6, H + 6);
        g.restore();
        label(g, `IN ${zname}`, X, Y + H + 32, col, '#fff', box.width);
      } else if (cand) {
        const primary = candItems[0];
        const z = primary.z;
        const zname = zoneLabelText(z);
        const col = '#ffb020';
        g.save();
        g.lineWidth = 2;
        g.strokeStyle = col;
        g.setLineDash([5, 4]);
        g.strokeRect(X - 3, Y - 3, W + 6, H + 6);
        g.restore();
        label(g, `Entering ${zname} - confirming`, X, Y + H + 32, col, '#111', box.width);
      } else if (est) {
        const primary = estItems[0];
        const z = primary.z;
        const zname = zoneLabelText(z);
        const col = '#9aa4b2';
        g.save();
        g.lineWidth = 2;
        g.strokeStyle = col;
        g.setLineDash([3, 3]);
        g.strokeRect(X - 3, Y - 3, W + 6, H + 6);
        g.restore();
        label(g, `Estimated in ${zname} (not monitored)`, X, Y + H + 32, col, '#111', box.width);
      }
    }
    // people: idle = white outline (always visible), checking = dashed amber, confirmed = solid red
    for (const p of [...tracks].sort((a, b) => (a.state === 'idle') - (b.state === 'idle')).reverse()) {
      const [X, Y, W, H] = map(p.box);
      const col = COL[p.state] || COL.idle;
      const pp0 = layers.ids && p.person && p.person.pid ? p.person : null;
      if (!layers.phone) {                    // phone layer off: only an identity tag, no phone boxes / states
        if (pp0 && pp0.numbered) label(g, pp0.pid, X, Y, 'rgba(20,20,20,.85)', '#fff', box.width);
        continue;
      }
      g.save();
      g.shadowColor = 'rgba(0,0,0,.65)'; g.shadowBlur = 3;                       // readable on bright footage
      g.lineWidth = p.state === 'active' ? 3 : 2; g.strokeStyle = col;
      g.setLineDash(p.state === 'candidate' ? [7, 4] : []);                      // dashed = not confirmed (not colour alone)
      g.globalAlpha = p.state === 'idle' ? .85 : 1;
      g.strokeRect(X, Y, W, H);
      g.restore();
      // same-day ANONYMOUS id (superadmins only; stripped server-side for others). It travels in THIS frame's own
      // track list (same timestamp, tracker id + generation), so it expires with the frame. A merged identity
      // (numbered, confirmed/reviewed) REPLACES the local "Person N" and shares its colour across cameras.
      const pp = layers.ids && p.person && p.person.pid && (p.person.epoch == null || d.epoch == null || p.person.epoch === d.epoch) ? p.person : null;
      const merged = pp && pp.numbered && (pp.state === 'confirmed' || pp.state === 'manually_corrected');
      const who = merged ? pp.pid : `Person ${p.id}`;
      const hue = pp ? [...(pp.uid || '')].reduce((h, ch) => (h * 31 + ch.charCodeAt(0)) % 360, 0) : 0;
      const txt = p.state === 'active' ? tr(`${who} · phone use ${Math.round(p.use)} s`)
        : p.state === 'candidate' ? tr(`${who} · checking ${p.credit.toFixed(1)} s`) : merged ? who : tr(who);
      const bg = p.state !== 'idle' ? col : merged ? `hsla(${hue},70%,38%,.92)` : 'rgba(20,20,20,.85)';
      if (small && p.state === 'idle') label(g, merged ? pp.pid : String(p.id), X, Y, bg, '#fff', box.width);
      else label(g, txt, X, Y, bg, p.state === 'candidate' ? '#1a1200' : '#fff', box.width);
      if (pp && !merged && pp.state === 'possible_match' && (pp.possible || []).length && !small)
        label(g, `possible match ${pp.possible.join('/')}`, X, Y + H + 12, 'rgba(60,60,60,.85)', '#fff', box.width);
    }
    // EXPERIMENTAL possible sleeping posture: its own colour (violet), dotted inset outline, label at the BOTTOM of
    // the box - independent of the phone state drawn above (a person can have both)
    // same stream epoch only: after a reconnect tracker ids restart, so an older message could name a new person
    const pm = c.posture, pmFresh = pm && now - pm.t <= 2.5 && (pm.epoch == null || d.epoch == null || pm.epoch === d.epoch);
    if (pmFresh && layers.sleep) for (const q of pm.tracks) {
      if (!POSTURE_SHOWN.has(q.state)) continue;
      const p = tracks.find(x => x.id === q.id); if (!p) continue;
      const [X, Y, W, H] = map(p.box);
      g.save(); g.lineWidth = 2; g.strokeStyle = COL.posture; g.setLineDash([2, 4]);
      g.strokeRect(X + 3, Y + 3, Math.max(0, W - 6), Math.max(0, H - 6)); g.restore();
      label(g, postureLabel(q, pm.threshold_s), X, Y + H + 18, COL.posture, '#fff', box.width);
    }
  });
  renderNow(rows);
}

let lastNowKey = null;
function renderNow(rows) {
  const el = $('#now', root); if (!el) return;
  rows.sort((a, b) => (b.state === 'active') - (a.state === 'active') || b.credit - a.credit);
  const key = rows.map(r => `${r.cam}${r.id}${r.state}${Math.round((r.state === 'active' ? r.use : r.credit) * 2)}`).join('|');
  if (key === lastNowKey) return;
  lastNowKey = key;
  $('#now-n', root).textContent = rows.length ? `${rows.length}` : '';
  el.innerHTML = rows.length ? rows.map(r => `
    <div class="now-row ${r.state}">
      ${icon(r.state === 'active' ? 'phone' : 'person', 'sm')}
      <div style="min-width:0"><div><b>Person ${r.id}</b> <span class="faint">· ${esc(r.cam)}</span></div>
        <div class="faint" style="font-size:12px">${r.state === 'active' ? `Phone use confirmed · ${fmtDur(r.use)}` : 'Being checked'}</div></div>
      <div class="meter" aria-hidden="true"><i style="width:${Math.min(100, r.state === 'active' ? 100 : r.credit / CFG.usage_seconds * 100)}%"></i></div>
    </div>`).join('')
    : `<div class="empty" style="padding:22px 16px">${icon('shield-check')}<span>No one is being checked for phone use.</span></div>`;
}

async function loadRecent() {
  const el = $('#recent', root); if (!el) return;
  try {
    const r = await api('/api/incidents?limit=5');
    el.innerHTML = r.items.length ? r.items.map(i => `
      <a class="inc-mini" href="#/incidents/${i.id}">
        ${i.has_image ? `<img class="thumb" loading="lazy" alt="" src="/api/events/${i.id}/image">` : `<span class="thumb none">${icon('image-off', 'sm')}</span>`}
        <div style="min-width:0"><div class="t1">Person ${i.track_id} · ${esc(i.camera)}</div><div class="t2">${ago(i.started_at)}</div></div>
        ${i.ended_at ? `<span class="pill">Resolved</span>` : `<span class="pill danger">${icon('dot', 'sm')}Active</span>`}
      </a>`).join('')
      : `<div class="empty" style="padding:22px 16px">${icon('check-circle')}<span>No incidents yet.</span></div>`;
  } catch (e) {
    el.innerHTML = `<div class="empty" style="padding:22px 16px">${icon('alert')}<span>${esc(e.message)}</span></div>`;
  }
}


// ------------------------------------------------------------------ EXPERIMENTAL possible sleeping posture
const POSTURE_SHOWN = new Set(['candidate', 'possible_sleeping_posture', 'recovering']);
const CATEGORY = {head_down: 'Head down', head_resting_candidate: 'Head resting', reclined_or_lying_candidate: 'Reclined / lying',
  upright: 'Upright', moving: 'Moving', insufficient_visibility: 'Low visibility', confounded_phone_in_hand: 'Phone in hand (not counted)',
  frozen_frame: 'Video frozen (not counted)'};
const END_TXT = {posture_changed: 'posture changed', evidence_lost: 'evidence lost', not_detected: 'person no longer detected',
  processing_interrupted: 'analysis interrupted', track_ended: 'track ended',
  disabled: 'analysis switched off', restart: 'interrupted by a restart (end time unknown)', camera_reconnected: 'camera reconnected',
  configuration_changed: 'rules changed'};
const HEALTH_TXT = {ok: 'Running', starting: 'Starting', degraded: 'Degraded - posture unknown', disabled: 'Off', unavailable: 'Unavailable'};
let postureHealth = null, postureData = null;

function postureLabel(q, thr) {
  if (q.state === 'possible_sleeping_posture') return `Possible sleeping posture · Experimental${q.event_s != null ? ` · ${fmtDur(q.event_s)}` : ''}`;
  if (q.state === 'recovering') return 'Possible sleeping posture · Experimental · ending';
  return `Posture evidence ${Math.floor(q.supported_s)} / ${thr} s`;
}

async function loadPosture() {
  const panel = $('#posture-panel', root); if (!panel) return;
  try {
    postureData = await api('/api/posture');
  } catch (e) { panel.hidden = true; return; }
  panel.hidden = false;
  postureHealth = postureData.health.state;
  for (const m of postureData.live || []) { const c = cams.get(m.camera); if (c && !c.posture) c.posture = m; }
  renderPostureNow();
  renderPostureEvents();
}

function renderPostureNow() {
  const el = $('#posture-now', root), h = $('#posture-health', root); if (!el || !h) return;
  h.textContent = HEALTH_TXT[postureHealth] || '';
  h.style.color = postureHealth === 'degraded' ? 'var(--warn)' : '';
  if (postureHealth === 'disabled') { el.innerHTML = `<div class="empty" style="padding:14px 16px">${icon('eye-off')}<span>Posture analysis is off (Settings).</span></div>`; return; }
  const rows = [];
  cams.forEach(c => { const m = c.posture; if (m && Date.now() / 1000 + (window.__skew || 0) - m.t <= 3) for (const q of m.tracks) rows.push({cam: c.name, thr: m.threshold_s, ...q}); });
  const shown = rows.filter(r => POSTURE_SHOWN.has(r.state)).sort((a, b) => b.supported_s - a.supported_s);
  const low = rows.filter(r => r.evidence === 'unknown').length;
  el.innerHTML = (shown.length ? shown.map(r => `
    <div class="now-row posture">
      ${icon('person', 'sm')}
      <div style="min-width:0"><div><b>Person ${r.id}</b> <span class="faint">· ${esc(r.cam)}</span></div>
        <div class="faint" style="font-size:12px">${esc(postureLabel(r, r.thr))} · ${esc(CATEGORY[r.category] || r.category)}</div>
        ${r.reason ? `<div class="faint" style="font-size:12px">${esc(r.reason)}${r.last_evidence_age_s != null ? ` · last evidence ${r.last_evidence_age_s} s ago` : ''}</div>` : ''}</div>
      <div class="meter" aria-hidden="true"><i style="background:${COL.posture};width:${Math.min(100, r.state === 'candidate' ? r.supported_s / r.thr * 100 : 100)}%"></i></div>
    </div>`).join('')
    : `<div class="empty" style="padding:14px 16px">${icon('shield-check')}<span>No possible sleeping posture right now.</span></div>`)
    + (rows.length ? `<div class="faint" style="font-size:12px;padding:4px 16px 10px">${rows.length} ${rows.length === 1 ? 'person' : 'people'} observed on office2${low ? ` · ${low} with too little visibility (unknown)` : ''}. Eye closure is not measured.</div>` : '');
}

function renderPostureEvents() {
  const el = $('#posture-events', root); if (!el || !postureData) return;
  const REV = [['possible_resting', 'Looks like resting'], ['not_resting', 'Not resting'], ['unclear', 'Unclear']];
  el.innerHTML = (postureData.events || []).slice(0, 5).map(ev => `
    <div class="inc-mini" style="align-items:flex-start">
      ${ev.has_image ? `<img class="thumb" loading="lazy" alt="" src="/api/posture/events/${ev.id}/image">` : `<span class="thumb none">${icon('image-off', 'sm')}</span>`}
      <div style="min-width:0;flex:1"><div class="t1">Person ${ev.track_id} · ${esc(ev.camera)} · ${esc(CATEGORY[ev.category] || ev.category)}</div>
        <div class="t2">${ago(ev.qualified_at)} · ${fmtDur(ev.supported_s)} supported evidence${ev.end_reason ? ` · ${esc(END_TXT[ev.end_reason] || ev.end_reason)}` : ' · ongoing'}</div>
        <div class="seg" role="group" aria-label="Review" style="margin-top:4px">${REV.map(([k, l]) =>
          `<button class="btn sm" data-prev="${ev.id}" data-val="${k}" aria-pressed="${ev.review === k}">${l}</button>`).join('')}</div></div>
    </div>`).join('');
  el.querySelectorAll('[data-prev]').forEach(b => b.addEventListener('click', async () => {
    try {
      await api(`/api/posture/events/${b.dataset.prev}/review`, {method: 'POST', body: {review: b.dataset.val}});
      toast('Review saved (a human annotation, not proof of sleep).'); loadPosture();
    } catch (e) { toast(e.message); }
  }));
}

// ------------------------------------------------------------------ EXPERIMENTAL anonymous same-day identities
const ID_STATE = {confirmed: 'Confirmed across cameras', provisional: 'Provisional (one track)', possible_match: 'Possible match only',
  expired: 'Not seen recently', manually_corrected: 'Reviewed'};
async function loadIdentities() {
  const panel = $('#ident-panel', root); if (!panel) return;
  let r;
  try { r = await api('/api/reid/identities'); } catch (e) { panel.hidden = true; return; }
  panel.hidden = false;
  const h = r.health || {};
  $('#ident-health', root).textContent = `${({ok: 'Running', degraded: 'Degraded', absent: 'No embedder'})[h.state] || h.state || ''}${h.time_alignment === 'not measured' ? ' · appearance only' : ''}`
    + (h.drop_rate ? ` · drop ${Math.round(h.drop_rate * 100)}%` : '');
  $('#ident-health', root).style.color = h.state === 'degraded' ? 'var(--warn)' : '';
  const all = (r.identities || []).filter(x => x.state !== 'expired');
  const groups = [['Confirmed identities (several tracks joined)', all.filter(x => x.numbered)],
                  ['Possible matches (kept separate)', all.filter(x => !x.numbered && x.state === 'possible_match')],
                  ['Unmatched tracks (not people counts)', all.filter(x => !x.numbered && x.state !== 'possible_match')]];
  const row = x => {
    const loc = (x.local || []).map(l => `${l.camera} #${l.tracker_id}${l.gen > 1 ? ' g' + l.gen : ''}${l.active ? '' : ' (ended)'}`).join(', ');
    return `<div class="now-row" title="${esc('Local tracks: ' + loc)}">
      ${icon('person', 'sm')}
      <div style="min-width:0"><div><b>${esc(x.pid)}</b> <span class="faint">· ${esc(x.cameras_now.join(' + ') || 'not visible')} · ${x.tracklets} track${x.tracklets === 1 ? '' : 's'}</span></div>
        <div class="faint" style="font-size:12px">${esc(ID_STATE[x.state] || x.state)}${x.possible.length ? ` · maybe ${esc(x.possible.join(', '))}` : ''} · ${ago(x.last_seen)}</div>
        ${x.evidence ? `<div class="faint" style="font-size:12px">${esc((x.evidence.reasons || [])[0] || '')}</div>` : ''}</div>
    </div>`; };
  $('#ident-list', root).innerHTML = (all.length ? groups.map(([title, xs]) => `<div class="faint" style="font-size:12px;padding:8px 16px 2px"><b>${title}</b> · ${xs.length}</div>`
      + xs.slice(0, 6).map(row).join('')).join('')
    : `<div class="empty" style="padding:14px 16px">${icon('person')}<span>No one tracked right now.</span></div>`)
    + `<div class="faint" style="font-size:12px;padding:4px 16px 10px">IDs are anonymous and reset every day (Asia/Tashkent). A track count is not a head count. They never change phone incidents or alerts.${r.dashboard ? '' : ' Shadow mode: visible to administrators only.'} <a href="/identities" class="link-tap">Review</a></div>`;
}
