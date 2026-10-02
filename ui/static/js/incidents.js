// Incident review: filters (in the URL), bounded pages, detail drawer with review + per-recipient delivery.
import {$, $$, api, esc, icon, pill, toast, fmtDate, fmtTime, fmtDateTime, fmtDur, ago, REVIEW, DELIVERY, session} from './core.js';
import * as other from './incidents_other.js';

const PAGE = 25;
let root = null, cfg = null, state = {}, drawerId = null, lastFocus = null;

const qs = () => new URLSearchParams(location.hash.split('?')[1] || '');
function setQs(p) {
  const clean = Object.fromEntries(Object.entries(p).filter(([, v]) => v !== '' && v != null && v !== 0 && v !== '0'));
  const s = new URLSearchParams(clean).toString();
  const base = '#/incidents' + (drawerId ? `/${drawerId}` : '');
  history.replaceState(null, '', base + (s ? '?' + s : ''));
}

// ------------------------------------------------------------------ three categories: phone usage | sleep | danger zone
const TABS = [['phone', 'Phone usage', 'phone', '#/incidents'], ['sleep', 'Sleep detection', 'eye-off', '#/incidents/sleep'],
              ['zone', 'Danger zone', 'warn', '#/incidents/zone']];
let shell = null, curType = null, counts = null;
const typeOf = rest => rest && (rest[0] === 'sleep' || rest[0] === 'zone') ? rest[0] : 'phone';

function tabsHtml(t) {
  return `<div class="inc-tabs" role="tablist" aria-label="Incident type">${TABS.map(([k, label, ic, href]) =>
    `<a role="tab" href="${href}" data-tab="${k}" aria-selected="${k === t}" ${k === t ? 'aria-current="page"' : ''}>${icon(ic, 'sm')}<span>${label}</span>` +
    `<span class="count" id="cnt-${k}" aria-label="events">${counts ? counts[k] ?? '' : ''}</span></a>`).join('')}</div><div id="tab-body"></div>`;
}

function revealTab() {                                       // narrow screens: keep the active tab in view
  const a = shell && $('.inc-tabs a[aria-selected="true"]', shell);
  if (a && a.scrollIntoView) a.scrollIntoView({inline: 'center', block: 'nearest'});
}

export async function refreshCounts() {
  try {
    counts = await api('/api/incidents/summary');
    for (const k of ['phone', 'sleep', 'zone']) { const e = shell && $('#cnt-' + k, shell); if (e) e.textContent = counts[k]; }
  } catch { /* the tabs still work without counts */ }
}

export async function mount(el, rest) {
  shell = el;
  const t = typeOf(rest);
  el.innerHTML = tabsHtml(t);
  revealTab();
  refreshCounts();
  await mountType(t, rest);
}

async function mountType(t, rest) {
  curType = t;
  const body = $('#tab-body', shell);
  if (t === 'phone') await mountPhone(body, rest); else await other.mount(body, t, rest.slice(1));
}

export async function update(rest) {
  const t = typeOf(rest);
  if (t !== curType) {                                      // switched tab
    unmount();
    shell.innerHTML = tabsHtml(t);
    revealTab();
    refreshCounts();
    return mountType(t, rest);
  }
  if (t === 'phone') updatePhone(rest); else other.update(rest.slice(1));
}

export function unmount() {
  if (curType === 'phone') closeDrawer(true); else if (curType) other.unmount();
  curType = null;
}

async function loadReviewStats() {
  if (!root) return;
  try {
    const stats = await api('/api/reviews/stats');
    const pEl = $('#rev-stat-pending', root);
    if (pEl) pEl.textContent = stats.pending;
    const bEl = $('#rev-stat-badge', root);
    if (bEl) {
      bEl.textContent = stats.pending > 0 ? `${stats.pending} waiting` : 'Clear';
      bEl.className = stats.pending > 0 ? 'pill warn' : 'pill ok';
    }
    const aEl = $('#rev-stat-acc', root);
    if (aEl) aEl.textContent = stats.accuracy_pct != null ? `${stats.accuracy_pct}%` : '—';
    const asEl = $('#rev-stat-acc-sub', root);
    if (asEl) asEl.textContent = `${stats.confirmed} confirmed · ${stats.rejected} false`;
    const fEl = $('#rev-stat-fa', root);
    if (fEl) fEl.textContent = `${stats.rejected} (${stats.false_alarm_pct ?? 0}%)`;
    const eEl = $('#rev-stat-excused', root);
    if (eEl) eEl.textContent = stats.excused;

    const btn = $('#btn-quick-pending', root);
    if (btn) {
      const isUnreviewed = state.review === 'unreviewed';
      btn.style.boxShadow = isUnreviewed ? '0 0 0 2px var(--warn)' : '';
      btn.style.background = isUnreviewed ? 'var(--surface-3)' : 'var(--surface)';
      const lbl = $('#rev-stat-pending-label', root);
      if (lbl) lbl.textContent = isUnreviewed ? 'Filtering active (click to reset)' : 'Click to filter queue';
    }
  } catch {}
}

async function mountPhone(el, rest) {
  root = el;
  cfg = await api('/api/config');
  const q = qs();
  state = {date_from: q.get('date_from') || '', date_to: q.get('date_to') || '', camera: q.get('camera') || '',
           review: q.get('review') || '', delivery: q.get('delivery') || '', status: q.get('status') || '',
           ids: (q.get('ids') || '').split(',').filter(x => /^\d+$/.test(x)).slice(0, 50).join(','),
           page: +(q.get('page') || 0)};
  el.innerHTML = `
    <!-- Supervisor Review Summary & Quick Action Bar -->
    <div class="review-stats-row" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px;margin-bottom:18px">
      <!-- Pending Review card (Interactive quick toggle) -->
      <button type="button" class="panel stat-card" id="btn-quick-pending" style="padding:14px 18px;text-align:left;border-left:4px solid var(--warn);cursor:pointer;background:var(--surface);width:100%" title="Click to show only unreviewed incidents">
        <div style="display:flex;align-items:center;justify-content:space-between">
          <span class="faint" style="font-size:12px;text-transform:uppercase;letter-spacing:.5px">Pending Review</span>
          <span class="pill warn" style="font-size:11px" id="rev-stat-badge">Queue</span>
        </div>
        <div style="font-size:26px;font-weight:700;margin:4px 0" id="rev-stat-pending">—</div>
        <div class="faint" style="font-size:11px" id="rev-stat-pending-label">Click to filter queue</div>
      </button>

      <!-- Verified Accuracy -->
      <div class="panel stat-card" style="padding:14px 18px;border-left:4px solid var(--ok)">
        <div class="faint" style="font-size:12px;text-transform:uppercase;letter-spacing:.5px">Model Accuracy</div>
        <div style="font-size:26px;font-weight:700;color:var(--ok);margin:4px 0" id="rev-stat-acc">—%</div>
        <div class="faint" style="font-size:11px" id="rev-stat-acc-sub">Confirmed vs false alarms</div>
      </div>

      <!-- False Alarms -->
      <div class="panel stat-card" style="padding:14px 18px;border-left:4px solid var(--danger)">
        <div class="faint" style="font-size:12px;text-transform:uppercase;letter-spacing:.5px">False Alarms</div>
        <div style="font-size:26px;font-weight:700;color:var(--danger);margin:4px 0" id="rev-stat-fa">—</div>
        <div class="faint" style="font-size:11px">Retraining samples</div>
      </div>

      <!-- Excused / Breaks -->
      <div class="panel stat-card" style="padding:14px 18px;border-left:4px solid var(--info)">
        <div class="faint" style="font-size:12px;text-transform:uppercase;letter-spacing:.5px">Excused / Breaks</div>
        <div style="font-size:26px;font-weight:700;color:var(--info);margin:4px 0" id="rev-stat-excused">—</div>
        <div class="faint" style="font-size:11px">Allowed breaks & work</div>
      </div>
    </div>

    <button class="btn sm filter-toggle" id="f-toggle" aria-expanded="false" aria-controls="flt">${icon('filter', 'sm')}Filters<span id="f-n"></span></button>
    <form class="filters" id="flt" aria-label="Filter incidents">
      <div class="field"><label for="f-from">From</label><input class="input sm" type="date" id="f-from" name="date_from"></div>
      <div class="field"><label for="f-to">To</label><input class="input sm" type="date" id="f-to" name="date_to"></div>
      <div class="field"><label for="f-cam">Camera</label><select class="input sm" id="f-cam" name="camera"><option value="">All cameras</option>
        ${cfg.cameras.map(c => `<option>${esc(c.name)}</option>`).join('')}</select></div>
      <div class="field"><label for="f-status">State</label><select class="input sm" id="f-status" name="status">
        <option value="">Any</option><option value="active">Active</option><option value="resolved">Resolved</option></select></div>
      <div class="field"><label for="f-review">Review</label><select class="input sm" id="f-review" name="review">
        <option value="">Any</option><option value="unreviewed">Not reviewed</option><option value="correct">Confirmed</option>
        <option value="false_alarm">False alarm</option><option value="excused">Excused</option></select></div>
      <div class="field"><label for="f-delivery">Notification</label><select class="input sm" id="f-delivery" name="delivery">
        <option value="">Any</option><option value="delivered">Delivered</option><option value="partial">Partly delivered</option>
        <option value="pending">Sending</option><option value="failed">Failed</option><option value="suppressed">Suppressed (limit)</option>
        <option value="not_sent">Not sent</option></select></div>
      <button class="btn sm ghost" type="button" id="f-clear">${icon('x', 'sm')}Clear</button>
    </form>
    <div class="banner" id="ids-banner" hidden style="margin-bottom:12px;background:var(--surface);border-color:var(--border-strong)">
      ${icon('chat')}<div style="flex:1"><span id="ids-text"></span></div>
      <button class="btn sm" type="button" id="ids-clear">${icon('x', 'sm')}Show all incidents</button></div>
    <div class="panel">
      <div class="table-wrap" style="overflow-x:auto"><table class="table" aria-describedby="inc-count">
        <thead><tr><th scope="col"><span class="sr-only">Snapshot</span></th><th scope="col">Started</th><th scope="col">Camera</th>
          <th scope="col">Person</th><th scope="col">Supported use</th><th scope="col">State</th><th scope="col">Review</th>
          <th scope="col">Notification</th></tr></thead>
        <tbody id="rows"></tbody></table></div>
      <div class="cards" id="cards"></div>
      <div class="pager"><span id="inc-count" aria-live="polite"></span><span class="spacer"></span>
        <button class="btn sm" id="prev">${icon('chevron-left', 'sm')}Previous</button>
        <button class="btn sm" id="next">Next${icon('chevron-right', 'sm')}</button></div>
    </div>`;
  $('#btn-quick-pending', el)?.addEventListener('click', () => {
    state.review = state.review === 'unreviewed' ? '' : 'unreviewed';
    state.page = 0;
    const revSel = $('#f-review', el);
    if (revSel) revSel.value = state.review;
    load();
  });
  for (const [k, id] of [['date_from', 'f-from'], ['date_to', 'f-to'], ['camera', 'f-cam'], ['status', 'f-status'],
                         ['review', 'f-review'], ['delivery', 'f-delivery']]) {
    const inp = $('#' + id, el);
    inp.value = state[k];
    inp.addEventListener('change', () => { state[k] = inp.value; state.page = 0; load(); });
  }
  $('#ids-clear', el).addEventListener('click', () => { state.ids = ''; state.page = 0; load(); });
  $('#f-clear', el).addEventListener('click', () => {
    Object.assign(state, {date_from: '', date_to: '', camera: '', review: '', delivery: '', status: '', ids: '', page: 0});
    $$('#flt .input', el).forEach(i => { i.value = ''; }); load();
  });
  $('#f-toggle', el).addEventListener('click', e => {
    const open = $('#flt', el).classList.toggle('open'); e.currentTarget.setAttribute('aria-expanded', String(open));
  });
  $('#prev', el).addEventListener('click', () => { state.page--; load(); });
  $('#next', el).addEventListener('click', () => { state.page++; load(); });
  await load();
  updatePhone(rest);
}

function updatePhone(rest) {
  const id = rest && rest[0] ? parseInt(rest[0], 10) : null;
  if (id) openDrawer(id); else closeDrawer(true);
}

async function load() {
  setQs({...state});
  const p = new URLSearchParams({limit: PAGE, offset: state.page * PAGE});
  for (const k of ['date_from', 'date_to', 'camera', 'review', 'delivery', 'status', 'ids']) if (state[k]) p.set(k, state[k]);
  const idsOn = !!state.ids;
  $('#ids-banner', root).hidden = !idsOn;
  if (idsOn) $('#ids-text', root).textContent = `Showing the ${state.ids.split(',').length} incidents behind an Assistant answer.`;
  const rows = $('#rows', root), cards = $('#cards', root);
  rows.innerHTML = Array.from({length: 6}, () => `<tr><td colspan="8"><div class="skeleton" style="height:28px"></div></td></tr>`).join('');
  let r;
  try { r = await api('/api/incidents?' + p); }
  catch (e) {
    rows.innerHTML = `<tr><td colspan="8"><div class="empty">${icon('alert')}<b>Could not load incidents</b><span>${esc(e.message)}</span>
      <button class="btn sm" id="reload">${icon('refresh', 'sm')}Try again</button></div></td></tr>`;
    cards.innerHTML = '';
    $('#reload', root).addEventListener('click', load);
    return;
  }
  const nf = ['date_from', 'date_to', 'camera', 'review', 'delivery', 'status'].filter(k => state[k]).length;
  const filtered = nf > 0;
  $('#f-n', root).textContent = nf ? ` · ${nf}` : '';
  if (!r.items.length) {
    const msg = filtered ? ['No incidents match these filters', 'Try a wider date range or clear the filters.']
                         : ['No incidents yet', 'Verified phone-use incidents will appear here.'];
    rows.innerHTML = `<tr><td colspan="8"><div class="empty">${icon(filtered ? 'filter' : 'check-circle')}<b>${msg[0]}</b><span>${msg[1]}</span></div></td></tr>`;
    cards.innerHTML = `<div class="empty">${icon(filtered ? 'filter' : 'check-circle')}<b>${msg[0]}</b><span>${msg[1]}</span></div>`;
  } else {
    rows.innerHTML = r.items.map(rowHtml).join('');
    cards.innerHTML = r.items.map(cardHtml).join('');
  }
  const from = r.total ? r.offset + 1 : 0, to = r.offset + r.items.length;
  $('#inc-count', root).textContent = r.total ? `${from}–${to} of ${r.total}` : '0 incidents';
  $('#prev', root).disabled = state.page <= 0;
  $('#next', root).disabled = to >= r.total;
  $$('#rows tr[data-id], #cards [data-id]', root).forEach(tr => {
    tr.addEventListener('click', () => { location.hash = `#/incidents/${tr.dataset.id}` + (location.hash.includes('?') ? '?' + location.hash.split('?')[1] : ''); });
    tr.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); tr.click(); } });
  });
  loadReviewStats();
}

const statePill = i => i.ended_at ? `<span class="pill">${icon('check', 'sm')}Resolved</span>`
  : i.use_status === 'interrupted' ? `<span class="pill warn" title="The service restarted before this incident ended">${icon('warn', 'sm')}Interrupted</span>`
  : `<span class="pill danger">${icon('dot', 'sm')}Active</span>`;
const thumb = i => i.has_image ? `<img class="thumb" loading="lazy" alt="" src="/api/events/${i.id}/image">`
                               : `<span class="thumb none" title="No snapshot stored">${icon('image-off', 'sm')}</span>`;
const supported = i => i.active_use_s != null ? fmtDur(i.active_use_s) : (i.ended_at ? '—' : '<span style="font-family:var(--font)" class="muted">Ongoing</span>');

function rowHtml(i) {
  return `<tr data-id="${i.id}" tabindex="0" aria-label="Incident ${i.id}, person ${i.track_id}, ${esc(i.camera)}">
    <td style="width:80px">${thumb(i)}</td>
    <td><div>${fmtTime(i.started_at)}</div><div class="faint" style="font-size:12px">${fmtDate(i.started_at)}</div></td>
    <td>${esc(i.camera)}</td>
    <td>Person ${i.track_id}${i.judge !== 'vlm' ? ` <span class="pill warn" title="Detector only, not verified">${icon('warn', 'sm')}Unverified</span>` : ''}</td>
    <td class="mono" style="font-size:13px">${supported(i)}</td>
    <td>${statePill(i)}</td>
    <td>${pill(REVIEW[i.feedback] || REVIEW.null)}</td>
    <td>${pill(DELIVERY[i.delivery_state] || DELIVERY.not_sent)}</td></tr>`;
}

function cardHtml(i) {
  return `<div class="inc-mini" data-id="${i.id}" tabindex="0" role="button" style="grid-template-columns:64px 1fr;cursor:pointer">
    ${thumb(i)}
    <div style="min-width:0"><div class="t1">Person ${i.track_id} · ${esc(i.camera)}</div>
      <div class="t2">${fmtDateTime(i.started_at)} · ${supported(i)}</div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">${statePill(i)}${pill(REVIEW[i.feedback] || REVIEW.null)}
        ${pill(DELIVERY[i.delivery_state] || DELIVERY.not_sent)}</div></div></div>`;
}

// ------------------------------------------------------------------ detail drawer
function closeDrawer(silent) {
  const d = $('#drawer'), b = $('#drawer-back');
  if (d) d.remove();
  if (b) b.remove();
  document.removeEventListener('keydown', drawerKeys);
  document.documentElement.style.overflow = '';
  if (drawerId && !silent) {
    drawerId = null;
    location.hash = '#/incidents' + (location.hash.includes('?') ? '?' + location.hash.split('?')[1] : '');
  }
  drawerId = null;
  if (lastFocus && !silent) lastFocus.focus();
}

function drawerKeys(e) {
  if (e.key === 'Escape') closeDrawer();
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) return;
  if (e.key === 'c' || e.key === 'C') {
    const btn = $('#drawer [data-action="confirm"]');
    if (btn && !btn.disabled) { e.preventDefault(); btn.click(); }
  } else if (e.key === 'x' || e.key === 'X') {
    const btn = $('#drawer [data-action="reject"]');
    if (btn && !btn.disabled) { e.preventDefault(); btn.click(); }
  } else if (e.key === 'e' || e.key === 'E') {
    const btn = $('#drawer [data-action="excuse"]');
    if (btn && !btn.disabled) { e.preventDefault(); btn.click(); }
  }
  if (e.key === 'Tab') {                                 // keep focus inside the dialog
    const f = $$('#drawer button, #drawer a, #drawer [tabindex="0"]').filter(x => !x.disabled);
    if (!f.length) return;
    if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
    else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
  }
}

async function openDrawer(id) {
  if (drawerId === id && $('#drawer')) return;
  closeDrawer(true);
  drawerId = id;
  lastFocus = document.activeElement;
  const back = document.createElement('div'); back.className = 'drawer-back'; back.id = 'drawer-back';
  back.addEventListener('click', () => closeDrawer());
  const d = document.createElement('aside'); d.className = 'drawer'; d.id = 'drawer';
  d.setAttribute('role', 'dialog'); d.setAttribute('aria-modal', 'true'); d.setAttribute('aria-labelledby', 'dr-t');
  d.innerHTML = `<div class="drawer-h"><h2 id="dr-t">Incident</h2><div style="flex:1"></div>
    <button class="btn ghost icon-only" id="dr-x" aria-label="Close">${icon('x')}</button></div>
    <div class="drawer-b"><div class="skeleton" style="aspect-ratio:16/9"></div><div class="skeleton" style="height:120px"></div></div>`;
  document.body.append(back, d);
  document.documentElement.style.overflow = 'hidden';      // background does not scroll under the dialog
  $('#dr-x').addEventListener('click', () => closeDrawer());
  document.addEventListener('keydown', drawerKeys);
  $('#dr-x').focus();
  let r;
  try { r = await api(`/api/incidents/${id}`); }
  catch (e) {
    $('.drawer-b', d).innerHTML = `<div class="empty">${icon('alert')}<b>${e.status === 404 ? 'Incident not found' : 'Could not load incident'}</b>
      <span>${esc(e.message)}</span></div>`;
    return;
  }
  if (drawerId !== id) return;
  render(d, r);
}

function render(d, r) {
  const i = r.incident, t = i.timing || {};
  const byChat = {};
  for (const n of r.notifications) (byChat[n.recipient] = byChat[n.recipient] || {})[n.kind] = n;
  const nState = n => !n ? '<span class="faint">—</span>' : pill({
    sent: ['ok', 'send', 'Delivered'], pending: ['warn', 'clock', 'Waiting to send'], sending: ['warn', 'clock', 'Sending'],
    failed: ['danger', 'x-circle', 'Failed'], expired: ['danger', 'clock', 'Expired'], suppressed: ['warn', 'alert', 'Suppressed (limit)'],
    skipped: ['', 'eye-off', 'Skipped'],
  }[n.state] || ['', 'dot', n.state]);
  const verified = i.judge === 'vlm';
  $('#dr-t', d).textContent = `Person ${i.track_id} · ${i.camera}`;
  const canReview = ['viewer', 'admin', 'superadmin'].includes(session.role);
  $('.drawer-b', d).innerHTML = `
    ${i.has_image ? `<img class="snapshot" src="/api/events/${i.id}/image" alt="Snapshot taken when phone use was confirmed">`
      : `<div class="snapshot empty" style="display:flex">${icon('image-off')}<span>No snapshot was stored for this incident.</span></div>`}
    <div style="display:flex;gap:6px;flex-wrap:wrap">
      ${statePill(i)}
      ${verified ? `<span class="pill accent">${icon('shield-check', 'sm')}Verified</span>` : `<span class="pill warn">${icon('warn', 'sm')}Detector only · not verified</span>`}
      ${pill(REVIEW[i.feedback] || REVIEW.null)}
    </div>
    <dl class="kv">
      <dt>Camera</dt><dd>${esc(i.camera)}${r.camera_alerts === false ? ' <span class="faint">(view only)</span>' : ''}</dd>
      <dt>Person</dt><dd>Track ${esc(i.track_ids || i.track_id)} <span class="faint">· temporary tracking number, not an identity</span></dd>
      <dt>Use started</dt><dd>${fmtDateTime(i.started_at)}</dd>
      <dt>Confirmed</dt><dd>${fmtDateTime(i.alert_at)}</dd>
      <dt>Ended</dt><dd>${i.ended_at ? fmtDateTime(i.ended_at) : '<span style="color:#ff8a8d">Still active</span>'}</dd>
      <dt>Supported use</dt><dd>${i.active_use_s != null ? fmtDur(i.active_use_s) : t.supported_s != null ? `${fmtDur(t.supported_s)} at confirmation` : '—'}
        <div class="faint" style="font-size:12px">Time backed by consecutive positive checks</div></dd>
      <dt>Elapsed</dt><dd>${i.duration != null ? fmtDur(i.duration) : t.span_s != null ? `${fmtDur(t.span_s)} at confirmation` : '—'}
        <div class="faint" style="font-size:12px">First to last positive check, including pauses</div></dd>
      ${i.review_reason ? `<dt>Review reason</dt><dd>${esc(i.review_reason)}</dd>` : ''}
      ${i.feedback ? `<dt>Reviewed by</dt><dd>${esc(String(i.feedback_by || i.reviewed_by || '').replace(/^console:/, ''))}</dd>` : ''}
      <dt>Reference</dt><dd class="mono" style="font-size:12px">#${i.id}${i.episode ? ` · ${esc(i.episode)}` : ''}</dd>
    </dl>
    <section><h3 style="margin-bottom:8px">Notifications</h3>
      ${Object.keys(byChat).length ? `<table class="table" style="font-size:13px"><thead><tr><th>Recipient</th><th>Alert</th><th>Resolved message</th></tr></thead><tbody>
        ${Object.entries(byChat).map(([who, k]) => `<tr style="cursor:default"><td>${esc(who)}</td>
          <td>${nState(k.alert)}${k.alert && k.alert.attempts > 1 ? `<div class="faint" style="font-size:11px">${k.alert.attempts} attempts</div>` : ''}
            ${k.alert && k.alert.maybe_duplicate ? '<div class="faint" style="font-size:11px">may have been delivered twice</div>' : ''}
            ${k.alert && k.alert.last_error && k.alert.state !== 'sent' ? `<div class="faint" style="font-size:11px">${esc(k.alert.last_error)}</div>` : ''}</td>
          <td>${nState(k.end)}</td></tr>`).join('')}</tbody></table>`
      : `<p class="note">${r.camera_alerts === false ? 'This camera is view-only, so no notifications are sent.'
          : verified ? 'No notification records exist for this incident (sent before delivery tracking was introduced, or notifications were off).'
          : 'Detector-only records are not sent as notifications.'}</p>`}
    </section>
    <p class="note">Only a single snapshot is stored for each incident. Video recordings are not kept, and people are linked only through reviewed assignments.</p>`;
  const f = document.createElement('div'); f.className = 'drawer-f';
  f.innerHTML = canReview ? `<span class="faint" style="font-size:12px;flex:1">Supervisor Review:</span>
    <button class="btn sm" data-action="excuse" title="Shortcut: E" aria-pressed="${i.feedback === 'excused'}">${icon('shield-check', 'sm')}Excuse (E)</button>
    <button class="btn sm" data-action="reject" title="Shortcut: X" aria-pressed="${i.feedback === 'false_alarm'}">${icon('x-circle', 'sm')}False alarm (X)</button>
    <button class="btn sm" data-action="confirm" title="Shortcut: C" aria-pressed="${i.feedback === 'correct'}">${icon('check-circle', 'sm')}Confirm (C)</button>` : '';
  d.appendChild(f);
  assignment(d, i);
  $$('[data-action]', f).forEach(b => b.addEventListener('click', async () => {
    $$('[data-action]', f).forEach(x => { x.disabled = true; });
    const action = b.dataset.action;
    let reason = '';
    if (action === 'excuse') {
      const res = prompt('Enter review reason (e.g. Work call, Allowed break):', i.review_reason || 'Work call');
      if (res === null) {
        $$('[data-action]', f).forEach(x => { x.disabled = false; });
        return;
      }
      reason = res;
    }
    try {
      await api(`/api/reviews/${i.id}/action`, {method: 'POST', body: {action, reason}});
      toast(action === 'confirm' ? 'Incident confirmed.' : (action === 'reject' ? 'Marked as false alarm.' : 'Incident excused.'));
      const fresh = await api(`/api/incidents/${i.id}`);
      d.querySelector('.drawer-f').remove();
      render(d, fresh);
      load();
    } catch (e) {
      toast(e.message, 'err');
      $$('[data-action]', f).forEach(x => { x.disabled = false; });
    }
  }));
}

// ------------------------------------------------------------------ reviewed person assignment (optional)
async function assignment(d, i) {
  if (!['admin', 'superadmin'].includes(session.role) || i.judge === 'fpi_shadow') return;
  let cur, people;
  try {
    [cur, people] = await Promise.all([api(`/api/incidents/${i.id}/assignment`), api('/api/people')]);
  } catch { return; }                                    // not permitted for this role: show nothing
  const box = document.createElement('section');
  box.innerHTML = `<h3 style="margin-bottom:8px">Person (reviewed assignment)</h3>
    <p class="note" style="margin:0 0 8px">Assign only after reviewing the snapshot. This applies to this incident only;
      track numbers are never carried over to other incidents.</p>
    <div class="assign-row"><label class="sr-only" for="asg">Person</label>
      <select class="input sm" id="asg" style="width:auto;min-width:200px"><option value="">Not assigned</option></select>
      <button class="btn sm" id="asg-save" type="button">${icon('save', 'sm')}Save</button></div>
    <div class="faint" id="asg-hist" style="font-size:12px;margin-top:6px"></div>`;
  const sel = box.querySelector('#asg');
  for (const p of people.items) {
    const o = document.createElement('option'); o.value = p.id; o.textContent = p.display_name; o.setAttribute('translate', 'no');
    sel.appendChild(o);
  }
  if (cur.current) sel.value = String(cur.current.employee_id);
  const hist = box.querySelector('#asg-hist');
  const last = cur.history[cur.history.length - 1];
  if (last) hist.textContent = `Last change by ${last.author}, ${fmtDateTime(last.created_at)} · ${cur.history.length} change(s) recorded`;
  box.querySelector('#asg-save').addEventListener('click', async () => {
    try {
      await api(`/api/incidents/${i.id}/assignment`, {method: 'PUT', body: {employee_id: sel.value ? +sel.value : null}});
      toast('Assignment saved.');
    } catch (e) { toast(e.message, 'err'); }
  });
  const body = d.querySelector('.drawer-b');
  if (body) body.insertBefore(box, body.lastElementChild);
}
