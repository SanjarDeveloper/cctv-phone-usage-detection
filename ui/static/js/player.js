// Live video player (WebRTC, falling back to go2rtc fMP4 over an authenticated WebSocket). Shared by Live and
// Workspaces.
import {api} from './core.js';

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
