// System status: every stage separately, what a failure means for monitoring, and the technical metrics.
import {$, esc, icon, fmtDur} from './core.js';
import {health, summarize} from './health.js';

let root = null, off = null;

export async function mount(el) {
  root = el;
  el.innerHTML = `<div id="sys-summary"></div><div class="sys-grid" id="sys-grid"></div>
    <details class="panel" style="margin-top:16px"><summary class="panel-h" style="cursor:pointer">${icon('cpu', 'sm')}
      <h2>Raw diagnostics</h2><span class="faint" style="font-size:12px">for troubleshooting</span></summary>
      <pre class="mono" id="sys-raw" style="margin:0;padding:16px;font-size:12px;overflow:auto;max-height:420px;color:var(--text-2)"></pre>
    </details>`;
  off = health.on(render);
  if (!health.data && !health.error) $('#sys-grid', el).innerHTML = Array.from({length: 5},
    () => `<div class="panel"><div class="panel-b"><div class="skeleton" style="height:120px"></div></div></div>`).join('');
}

export function unmount() { if (off) off(); off = null; root = null; }

const ms = l => (l && l.p50 != null) ? `${Math.round(l.p50)} / ${Math.round(l.p90)} ms` : '—';
const row = (k, v) => `<div class="metric-row"><span>${esc(k)}</span><span>${v}</span></div>`;
const st = (cls, ic, text) => `<span class="pill ${cls}">${icon(ic, 'sm')}${esc(text)}</span>`;

function card(id, ic, title, status, effect, rows) {
  return `<section class="panel sys-card" aria-labelledby="sys-${id}">
    <div class="panel-h">${icon(ic)}<h2 id="sys-${id}">${title}</h2><div class="spacer"></div>${status}</div>
    <div class="panel-b">${effect ? `<p class="effect">${effect}</p>` : ''}${rows.join('')}</div></section>`;
}

function render() {
  if (!root || !$('#sys-summary', root)) return;
  if (health.error) {
    $('#sys-summary', root).innerHTML = `<div class="banner danger">${icon('offline')}<div><b>Server unreachable.</b>
      The status below is the last known state and may be out of date. (${esc(health.error.message)})</div></div>`;
    return;
  }
  const raw = health.data; if (!raw) return;
  const h = {video: {cameras: []}, detection: {probe_ms: {}}, verification: {}, episodes: {}, ...raw};   // partial health
  h.telegram = {outbox: {}, ...(raw.telegram || {})};
  const s = summarize(h);
  $('#sys-summary', root).innerHTML = s.cls === 'ok'
    ? `<div class="banner info" style="border-color:rgba(76,183,130,.35)">${icon('check-circle')}<div><b>All systems normal.</b>
        Video, detection, verification, incident processing and notifications are working.</div></div>`
    : `<div class="banner ${s.cls}">${icon(s.ic)}<div><b>${s.detail.length} problem${s.detail.length > 1 ? 's affect' : ' affects'} monitoring.</b>
        <ul style="margin:6px 0 0;padding-left:18px">${s.detail.map(d => `<li>${esc(d[1])}</li>`).join('')}</ul></div></div>`;

  const cams = h.video.cameras, bad = cams.filter(c => !c.ok);
  const v = h.verification, e = h.episodes, t = h.telegram, ob = (t.outbox.by_kind || {}).alert || {};
  const cards = [];

  cards.push(card('video', 'live', 'Video', bad.length ? st(bad.length === cams.length ? 'danger' : 'warn', 'offline',
      `${bad.length} of ${cams.length} offline`) : st('ok', 'check-circle', 'All cameras live'),
    bad.length ? `No frames from ${bad.map(c => esc(c.name)).join(', ')}: nobody on ${bad.length > 1 ? 'these cameras' : 'this camera'} is analysed.
      ${bad.some(c => c.failed) ? 'Automatic restarts are being retried with increasing delay.' : 'Reconnecting automatically.'}` : '',
    [...cams.map(c => row(c.name, c.ok ? `${icon('dot', 'sm')} live · ${c.fps} fps`
        : `<span style="color:#ff8a8d">${c.first_frame ? `no frames for ${fmtDur(c.last_frame_age_s || 0)}` : 'never connected'}</span>`)),
     row('Frame age (median / p90)', ms(h.video.frame_age_ms)),
     row('Source restarts', cams.map(c => c.source_restarts).reduce((a, b) => a + b, 0))]));

  cards.push(card('det', 'scan', 'Detection', h.detection.ok ? st('ok', 'check-circle', 'Running') : st('warn', 'warn', 'Partial'),
    h.detection.ok ? '' : 'Detection only runs on cameras that deliver video.',
    [row('Processing per frame (median / p99)', h.detection.probe_ms.p50 != null
       ? `${h.detection.probe_ms.p50} / ${h.detection.probe_ms.p99} ms` : '—'),
     row('People in view', cams.reduce((a, c) => a + (c.people || 0), 0)),
     row('Phones detected now', cams.reduce((a, c) => a + (c.phones || 0), 0))]));

  const vs = v.state === 'ok' ? st('ok', 'shield-check', 'Available') : v.state === 'off' ? st('warn', 'warn', 'Off')
    : st('danger', 'x-circle', 'Unavailable');
  cards.push(card('ver', 'shield', 'Verification', vs,
    v.state === 'down' ? `Phone use cannot be confirmed. Following the outage policy (<b>${v.outage_policy === 'hold' ? 'hold' : 'unverified alerts'}</b>),
      ${v.outage_policy === 'hold' ? 'no incidents are raised or sent until it recovers.' : 'detector-only alerts are sent, marked UNVERIFIED.'}`
      : v.state === 'off' ? 'Decisions come from the detector rule alone (configured in Settings).' : '',
    [row('Check round trip (median / p90)', ms(v.rtt_ms)),
     row('Answer age when applied', ms(v.result_age_ms)),
     row('Checks sent / failed', `${v.sent} / ${v.errors}`),
     row('Waiting in queue', Object.values(v.pending || {}).reduce((a, b) => a + b, 0)),
     row('Stale crops dropped', v.dropped_stale),
     row('Last successful answer', v.last_ok_age_s != null ? `${fmtDur(v.last_ok_age_s)} ago` : '—'),
     ...(v.last_error && v.state !== 'ok' ? [row('Last error', `<span style="color:#ff8a8d">${esc(v.last_error)}</span>`)] : [])]));

  const epBad = e.worker_errors || e.event_queue_full;
  cards.push(card('ep', 'episodes', 'Incident processing', epBad ? st('warn', 'warn', 'Errors') : st('ok', 'check-circle', 'Running'),
    epBad ? 'Some incidents may not have been recorded. Check the server log.' : '',
    [row('Being checked / active', `${e.candidates} / ${e.active}`),
     row('Alerts since start', e.alerts),
     row('Held (verification down)', e.held_alerts),
     row('Confirmation delay (median / p90)', ms(e.decide_ms)),
     row('Record + queue notification', ms(e.enqueue_ms)),
     row('Processing queue / errors', `${e.event_queue} / ${e.worker_errors}`)]));

  const tStatus = !t.configured ? st('warn', 'warn', 'Not configured') : !t.ok ? st('danger', 'x-circle', 'Degraded')
    : ob.failed ? st('warn', 'warn', 'Some failed') : st('ok', 'check-circle', 'Delivering');
  cards.push(card('tg', 'send', 'Notifications', tStatus,
    !t.configured ? 'Incidents are recorded here but not sent to Telegram.'
      : !t.ok ? `Notifications are delayed${t.outbox.oldest_pending_age_s ? ` (oldest waiting ${fmtDur(t.outbox.oldest_pending_age_s)})` : ''}.
        They are kept and retried until delivered, failed or expired.` : '',
    [row('Recipients', t.chats),
     row('Alerts delivered', ob.sent || 0),
     row('Waiting / failed', `${(ob.pending || 0) + (ob.sending || 0)} / ${ob.failed || 0}`),
     row('Suppressed by hourly limit', ob.suppressed || 0),
     row('Oldest waiting', t.outbox.oldest_pending_age_s != null ? fmtDur(t.outbox.oldest_pending_age_s) : '—'),
     row('Delivery time (median / p90)', ms(t.ack_ms)),
     row('Possible duplicates', t.outbox.possible_duplicates),
     ...(t.last_error && !t.ok ? [row('Last error', `<span style="color:#ff8a8d">${esc(t.last_error)}</span>`)] : [])]));

  // feature switches (Settings -> Services / Assistant): what is actually running right now
  const onoff = (on, extra = '') => on ? `<span style="color:var(--ok)">on</span>${extra}` : `<span class="faint">off</span>`;
  const zs = h.zones || {}, zn = (zs.zones || []), zmon = zn.filter(z => z.coverage === 'monitoring').length;
  const post = h.sleep_posture || {}, phoneOn = !h.phone_detection || h.phone_detection.enabled !== false;
  const zTg = zs.notifications && zs.notifications.telegram_enabled && zs.notifications.approved;
  cards.push(card('svc', 'settings', 'Services', phoneOn ? st('ok', 'check-circle', 'Phone detection on') : st('warn', 'warn', 'Phone detection off'),
    phoneOn ? '' : 'No phone incidents or phone alerts are created. Turn it on in Settings → Services or ask the Assistant.',
    [row('Phone detection', onoff(phoneOn)),
     row('Sleep / posture (experimental)', post.state && post.state !== 'disabled' && post.state !== 'unavailable' ? onoff(true, post.state === 'ok' ? '' : ` · ${esc(post.state)}`) : onoff(false)),
     row('Danger zones', zs.enabled ? onoff(true, ` · ${zmon} of ${zn.length} zone${zn.length === 1 ? '' : 's'} monitoring`) : onoff(false)),
     row('Danger-zone Telegram', onoff(!!zTg)),
     row('Identity across cameras', onoff(h.reid && h.reid.enabled !== false))]));

  $('#sys-grid', root).innerHTML = cards.join('');
  $('#sys-raw', root).textContent = JSON.stringify(h, null, 2);
}
