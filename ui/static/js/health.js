// Shared system health (polled by the app shell) + its one-line summary. Its own module so views can import it
// without importing app.js: app.js is loaded as app.js?v=..., and a plain './app.js' import would start a SECOND app.
import {api} from './core.js';

// ------------------------------------------------------------------ health (polled; shared with views)
export const health = {
  data: null, error: null, listeners: new Set(),
  on(fn) { this.listeners.add(fn); if (this.data || this.error) fn(this); return () => this.listeners.delete(fn); },
  async poll() {
    try { this.data = await api('/health'); this.error = null; }
    catch (e) { if (e.status !== 401) this.error = e; }
    for (const fn of this.listeners) fn(this);
  },
};

/** One overall judgement. Never "normal" while alerts cannot be confirmed or delivered. */
export function summarize(h) {
  if (!h) return {cls: 'warn', ic: 'refresh', text: 'Checking status…', detail: []};
  const out = [];
  h = {video: {cameras: []}, verification: {}, episodes: {}, telegram: {}, ...h};      // tolerate partial health
  const cams = h.video.cameras || [];
  const down = cams.filter(c => !c.ok);
  if (down.length === cams.length) out.push(['danger', 'No camera video']);
  else if (down.length) out.push(['warn', `${down.length} camera${down.length > 1 ? 's' : ''} offline`]);
  const v = h.verification;
  if (v.state === 'down') out.push(['danger', 'Verification unavailable — alerts on hold']);
  else if (v.state === 'off') out.push(['warn', 'Verification off — detector-only decisions']);
  if (h.telegram.configured && !h.telegram.ok) out.push(['warn', 'Notifications degraded']);
  const ob = (h.telegram.outbox && h.telegram.outbox.by_kind && h.telegram.outbox.by_kind.alert) || {};
  if (ob.failed) out.push(['warn', `${ob.failed} notification${ob.failed > 1 ? 's' : ''} failed`]);
  if (h.episodes.worker_errors) out.push(['warn', 'Incident processing errors']);
  if (h.phone_detection && h.phone_detection.enabled === false) out.push(['warn', 'Phone detection is switched off']);
  if (!out.length) return {cls: 'ok', ic: 'check-circle', text: 'All systems normal', detail: []};
  const cls = out.some(o => o[0] === 'danger') ? 'danger' : 'warn';
  return {cls, ic: cls === 'danger' ? 'alert' : 'warn', text: out[0][1] + (out.length > 1 ? ` +${out.length - 1}` : ''), detail: out};
}
