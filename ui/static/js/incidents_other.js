// Incidents page: the "Sleep detection" and "Danger zone" tabs (the "Phone usage" tab lives in incidents.js).
// Same layout as the phone list: filters in the URL, bounded pages, detail drawer with review.
import {$, $$, api, esc, icon, pill, toast, fmtDate, fmtTime, fmtDateTime, fmtDur, DELIVERY, session} from './core.js';

const PAGE = 25;
const KINDS = {
  sleep: {
    label: 'Sleep detection', list: '/api/incidents/sleep', detail: id => `/api/posture/events/${id}`,
    image: id => `/api/posture/events/${id}/image`, review: id => `/api/posture/events/${id}/review`,
    reviews: [['possible_resting', 'Looks like resting'], ['not_resting', 'Not resting'], ['unclear', 'Unclear']],
    reviewPill: {possible_resting: ['ok', 'check-circle', 'Looks like resting'], not_resting: ['', 'x-circle', 'Not resting'],
                 unclear: ['warn', 'info', 'Unclear']},
    question: 'Does the snapshot show someone resting?', emptyTitle: 'No sleep-posture events yet',
    emptyBody: 'Possible sleeping posture events (experimental) will appear here.',
    at: i => i.qualified_at, dur: i => i.supported_s,
  },
  zone: {
    label: 'Danger zone', list: '/api/incidents/zone', detail: id => `/api/zones/events/${id}`,
    image: id => `/api/zones/events/${id}/image`, review: id => `/api/zones/events/${id}/review`,
    reviews: [['correct_entry', 'Correct entry'], ['false_alarm', 'False alarm'], ['unclear', 'Unclear']],
    reviewPill: {correct_entry: ['ok', 'check-circle', 'Correct entry'], false_alarm: ['', 'x-circle', 'False alarm'],
                 unclear: ['warn', 'info', 'Unclear']},
    question: 'Was this a real entry into the danger zone?', emptyTitle: 'No danger-zone events yet',
    emptyBody: 'Confirmed entries into a danger zone will appear here.',
    at: i => i.qualified_at || i.at, dur: i => i.dwell_s,
  },
};
const NOTIF = [['', 'Any'], ['telegram', 'Sent to Telegram'], ['not_sent', 'Not sent'], ['suppressed', 'Suppressed (limit)']];

let root = null, kind = null, K = null, cfg = null, state = {}, drawerId = null, lastFocus = null;

const qs = () => new URLSearchParams(location.hash.split('?')[1] || '');
const basePath = () => `#/incidents/${kind}` + (drawerId ? `/${drawerId}` : '');
function setQs() {
  const clean = Object.fromEntries(Object.entries(state).filter(([, v]) => v !== '' && v != null && v !== 0));
  const s = new URLSearchParams(clean).toString();
  history.replaceState(null, '', basePath() + (s ? '?' + s : ''));
}

export async function mount(el, k, rest) {
  root = el; kind = k; K = KINDS[k];
  cfg = cfg || await api('/api/config').catch(() => ({cameras: []}));
  const q = qs();
  state = {date_from: q.get('date_from') || '', date_to: q.get('date_to') || '', camera: q.get('camera') || '',
           review: q.get('review') || '', delivery: q.get('delivery') || '', page: +(q.get('page') || 0)};
  el.innerHTML = `
    <button class="btn sm filter-toggle" id="o-toggle" aria-expanded="false" aria-controls="o-flt">${icon('filter', 'sm')}Filters<span id="o-n"></span></button>
    <form class="filters" id="o-flt" aria-label="Filter ${esc(K.label.toLowerCase())} events">
      <div class="field"><label for="o-from">From</label><input class="input sm" type="date" id="o-from"></div>
      <div class="field"><label for="o-to">To</label><input class="input sm" type="date" id="o-to"></div>
      <div class="field"><label for="o-cam">Camera</label><select class="input sm" id="o-cam"><option value="">All cameras</option>
        ${(cfg.cameras || []).map(c => `<option>${esc(c.name)}</option>`).join('')}</select></div>
      <div class="field"><label for="o-review">Review</label><select class="input sm" id="o-review"><option value="">Any</option>
        <option value="unreviewed">Not reviewed</option>${K.reviews.map(([v, l]) => `<option value="${v}">${esc(l)}</option>`).join('')}</select></div>
      <div class="field"><label for="o-del">Notification</label><select class="input sm" id="o-del">
        ${NOTIF.map(([v, l]) => `<option value="${v === 'telegram' ? 'queued' : v}">${esc(l)}</option>`).join('')}</select></div>
      <button class="btn sm ghost" type="button" id="o-clear">${icon('x', 'sm')}Clear</button>
    </form>
    <div class="panel">
      <div class="table-wrap" style="overflow-x:auto"><table class="table" aria-describedby="o-count">
        <thead><tr><th scope="col"><span class="sr-only">Snapshot</span></th><th scope="col">Detected</th><th scope="col">Camera</th>
          <th scope="col">${kind === 'zone' ? 'Zone' : 'Posture'}</th><th scope="col">${kind === 'zone' ? 'Time inside' : 'Supported evidence'}</th>
          <th scope="col">State</th><th scope="col">Review</th><th scope="col">Notification</th></tr></thead>
        <tbody id="o-rows"></tbody></table></div>
      <div class="cards" id="o-cards"></div>
      <div class="pager"><span id="o-count" aria-live="polite"></span><span class="spacer"></span>
        <button class="btn sm" id="o-prev">${icon('chevron-left', 'sm')}Previous</button>
        <button class="btn sm" id="o-next">Next${icon('chevron-right', 'sm')}</button></div>
    </div>`;
  for (const [k2, id] of [['date_from', 'o-from'], ['date_to', 'o-to'], ['camera', 'o-cam'], ['review', 'o-review'], ['delivery', 'o-del']]) {
    const inp = $('#' + id, el);
    inp.value = state[k2];
    inp.addEventListener('change', () => { state[k2] = inp.value; state.page = 0; load(); });
  }
  $('#o-clear', el).addEventListener('click', () => {
    Object.assign(state, {date_from: '', date_to: '', camera: '', review: '', delivery: '', page: 0});
    $$('#o-flt .input', el).forEach(i => { i.value = ''; }); load();
  });
  $('#o-toggle', el).addEventListener('click', e => {
    const open = $('#o-flt', el).classList.toggle('open'); e.currentTarget.setAttribute('aria-expanded', String(open));
  });
  $('#o-prev', el).addEventListener('click', () => { state.page--; load(); });
  $('#o-next', el).addEventListener('click', () => { state.page++; load(); });
  await load();
  update(rest);
}

export function update(rest) {
  const id = rest && rest[0] ? parseInt(rest[0], 10) : null;
  if (id) openDrawer(id); else closeDrawer(true);
}

export function unmount() { closeDrawer(true); root = null; }

// ------------------------------------------------------------------ list
const statePill = i => i.ended_at ? `<span class="pill">${icon('check', 'sm')}Resolved</span>`
  : i.end_reason ? `<span class="pill warn" title="Ended without a confirmed end (${esc(i.end_reason)})">${icon('warn', 'sm')}Interrupted</span>`
  : `<span class="pill danger">${icon('dot', 'sm')}Active</span>`;
const revPill = i => pill(K.reviewPill[i.review] || ['', 'clock', 'Not reviewed']);
const delPill = i => pill(DELIVERY[i.delivery_state] || DELIVERY.not_sent);
const thumb = i => i.has_image ? `<img class="thumb" loading="lazy" alt="" src="${K.image(i.id)}">`
                               : `<span class="thumb none" title="No snapshot stored">${icon('image-off', 'sm')}</span>`;
const what = i => kind === 'zone' ? esc(i.zone || 'Danger zone')
  : `Possible resting posture <span class="pill" title="Heuristic from body pose only. It does not show that anyone is asleep.">Experimental</span>`;
const howLong = i => K.dur(i) != null ? fmtDur(K.dur(i)) : '—';

function rowHtml(i) {
  const t = K.at(i);
  return `<tr data-id="${i.id}" tabindex="0" aria-label="${esc(K.label)} event ${i.id}, ${esc(i.camera)}">
    <td style="width:80px">${thumb(i)}</td>
    <td><div>${fmtTime(t)}</div><div class="faint" style="font-size:12px">${fmtDate(t)}</div></td>
    <td>${esc(i.camera)}</td><td>${what(i)}</td>
    <td class="mono" style="font-size:13px">${howLong(i)}</td>
    <td>${statePill(i)}</td><td>${revPill(i)}</td><td>${delPill(i)}</td></tr>`;
}

function cardHtml(i) {
  return `<div class="inc-mini" data-id="${i.id}" tabindex="0" role="button" style="grid-template-columns:64px 1fr;cursor:pointer">
    ${thumb(i)}
    <div style="min-width:0"><div class="t1">${kind === 'zone' ? esc(i.zone || 'Danger zone') : 'Possible resting posture'} · ${esc(i.camera)}</div>
      <div class="t2">${fmtDateTime(K.at(i))} · ${howLong(i)}</div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">${statePill(i)}${revPill(i)}${delPill(i)}</div></div></div>`;
}

async function load() {
  if (!root) return;
  setQs();
  const p = new URLSearchParams({limit: PAGE, offset: state.page * PAGE});
  for (const k of ['date_from', 'date_to', 'camera', 'review', 'delivery']) if (state[k]) p.set(k, state[k]);
  const rows = $('#o-rows', root), cards = $('#o-cards', root);
  rows.innerHTML = Array.from({length: 6}, () => `<tr><td colspan="8"><div class="skeleton" style="height:28px"></div></td></tr>`).join('');
  let r;
  try { r = await api(K.list + '?' + p); }
  catch (e) {
    const na = e.status === 404;
    const msg = na ? [`${K.label} is not available`, 'This feature is switched off or not set up on this server.'] : ['Could not load events', e.message];
    rows.innerHTML = `<tr><td colspan="8"><div class="empty">${icon(na ? 'eye-off' : 'alert')}<b>${esc(msg[0])}</b><span>${esc(msg[1])}</span>
      ${na ? '' : `<button class="btn sm" id="o-reload">${icon('refresh', 'sm')}Try again</button>`}</div></td></tr>`;
    cards.innerHTML = '';
    const b = $('#o-reload', root); if (b) b.addEventListener('click', load);
    return;
  }
  const nf = ['date_from', 'date_to', 'camera', 'review', 'delivery'].filter(k => state[k]).length;
  $('#o-n', root).textContent = nf ? ` · ${nf}` : '';
  if (!r.items.length) {
    const msg = nf ? ['No events match these filters', 'Try a wider date range or clear the filters.'] : [K.emptyTitle, K.emptyBody];
    const box = `<div class="empty">${icon(nf ? 'filter' : 'check-circle')}<b>${msg[0]}</b><span>${msg[1]}</span></div>`;
    rows.innerHTML = `<tr><td colspan="8">${box}</td></tr>`; cards.innerHTML = box;
  } else {
    rows.innerHTML = r.items.map(rowHtml).join('');
    cards.innerHTML = r.items.map(cardHtml).join('');
  }
  const from = r.total ? r.offset + 1 : 0, to = r.offset + r.items.length;
  $('#o-count', root).textContent = r.total ? `${from}–${to} of ${r.total}` : '0 events';
  $('#o-prev', root).disabled = state.page <= 0;
  $('#o-next', root).disabled = to >= r.total;
  $$('#o-rows tr[data-id], #o-cards [data-id]', root).forEach(tr => {
    tr.addEventListener('click', () => { location.hash = `#/incidents/${kind}/${tr.dataset.id}` + (location.hash.includes('?') ? '?' + location.hash.split('?')[1] : ''); });
    tr.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); tr.click(); } });
  });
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
    location.hash = `#/incidents/${kind}` + (location.hash.includes('?') ? '?' + location.hash.split('?')[1] : '');
  }
  drawerId = null;
  if (lastFocus && !silent) lastFocus.focus();
}

function drawerKeys(e) {
  if (e.key === 'Escape') closeDrawer();
  if (e.key === 'Tab') {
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
  d.innerHTML = `<div class="drawer-h"><h2 id="dr-t">${esc(K.label)}</h2><div style="flex:1"></div>
    <button class="btn ghost icon-only" id="dr-x" aria-label="Close">${icon('x')}</button></div>
    <div class="drawer-b"><div class="skeleton" style="aspect-ratio:16/9"></div><div class="skeleton" style="height:120px"></div></div>`;
  document.body.append(back, d);
  document.documentElement.style.overflow = 'hidden';
  $('#dr-x').addEventListener('click', () => closeDrawer());
  document.addEventListener('keydown', drawerKeys);
  $('#dr-x').focus();
  let ev;
  try { ev = await api(K.detail(id)); }
  catch (e) {
    $('.drawer-b', d).innerHTML = `<div class="empty">${icon('alert')}<b>${e.status === 404 ? 'Event not found' : 'Could not load event'}</b><span>${esc(e.message)}</span></div>`;
    return;
  }
  if (drawerId !== id) return;
  render(d, ev);
}

function render(d, i) {
  i.id = i.id || drawerId;
  const canReview = ['viewer', 'admin', 'superadmin'].includes(session.role);
  $('#dr-t', d).textContent = kind === 'zone' ? `${i.zone || 'Danger zone'} · ${i.camera}` : `Possible sleeping posture · ${i.camera}`;
  const kv = kind === 'zone' ? `
      <dt>Zone</dt><dd>${esc(i.zone || '')} <span class="faint">· version ${esc(i.zone_version ?? '')}</span></dd>
      <dt>Camera</dt><dd>${esc(i.camera)}</dd>
      <dt>First inside</dt><dd>${i.first_inside_at ? fmtDateTime(i.first_inside_at) : '—'}</dd>
      <dt>Confirmed</dt><dd>${fmtDateTime(K.at(i))}</dd>
      <dt>Ended</dt><dd>${i.ended_at ? fmtDateTime(i.ended_at) : i.end_reason ? `<span class="faint">not observed to leave (${esc(i.end_reason)})</span>` : '<span style="color:#ff8a8d">Still inside</span>'}</dd>
      <dt>Time inside</dt><dd>${howLong(i)} <div class="faint" style="font-size:12px">Supported by consecutive floor-position checks</div></dd>
      <dt>Position</dt><dd>${esc(i.position_source || '—')} <span class="faint">· ${esc(i.calibration || 'no calibration')}</span></dd>`
    : `
      <dt>Camera</dt><dd>${esc(i.camera)}</dd>
      <dt>Person</dt><dd>Track ${esc(i.track_id)} <span class="faint">· temporary tracking number, not an identity</span></dd>
      <dt>First seen in posture</dt><dd>${i.onset_at ? fmtDateTime(i.onset_at) : '—'}</dd>
      <dt>Confirmed</dt><dd>${fmtDateTime(K.at(i))}</dd>
      <dt>Ended</dt><dd>${i.ended_at ? fmtDateTime(i.ended_at) : i.end_reason ? `<span class="faint">last seen ${i.last_supported_at ? fmtDateTime(i.last_supported_at) : '—'} (${esc(i.end_reason)})</span>` : '<span style="color:#ff8a8d">Still in posture</span>'}</dd>
      <dt>Supported evidence</dt><dd>${howLong(i)} <div class="faint" style="font-size:12px">Time backed by consecutive body-pose checks</div></dd>
      <dt>Elapsed</dt><dd>${i.span_s != null ? fmtDur(i.span_s) : '—'}</dd>
      <dt>Reasons</dt><dd class="mono" style="font-size:12px">${(i.reasons || []).map(esc).join(', ') || '—'}</dd>`;
  $('.drawer-b', d).innerHTML = `
    ${i.has_image ? `<img class="snapshot" src="${K.image(i.id)}" alt="Snapshot taken when the event was confirmed">`
      : `<div class="snapshot empty" style="display:flex">${icon('image-off')}<span>No snapshot was stored for this event.</span></div>`}
    <div style="display:flex;gap:6px;flex-wrap:wrap">${statePill(i)}${kind === 'sleep' ? '<span class="pill">Experimental</span>' : ''}${revPill(i)}${delPill(i)}</div>
    <dl class="kv">${kv}
      ${i.review ? `<dt>Reviewed by</dt><dd>${esc(String(i.reviewed_by || '').replace(/^console:/, ''))}</dd>` : ''}
      <dt>Reference</dt><dd class="mono" style="font-size:12px">#${i.id}</dd></dl>
    <p class="note">${kind === 'sleep'
      ? 'A heuristic from body pose only. It does not show that anyone is asleep, and eye closure is not measured. One snapshot is stored; no video.'
      : 'Supplementary monitoring, not a safety system. An event means a person\'s estimated floor position was inside the zone for the confirm time. One snapshot is stored; no video.'}</p>`;
  const f = document.createElement('div'); f.className = 'drawer-f';
  f.innerHTML = canReview ? `<span class="faint" style="font-size:12px;flex:1">${esc(K.question)}</span>
    ${K.reviews.map(([v, l]) => `<button class="btn" data-review="${v}" aria-pressed="${i.review === v}">${esc(l)}</button>`).join('')}` : '';
  d.appendChild(f);
  $$('[data-review]', f).forEach(b => b.addEventListener('click', async () => {
    $$('[data-review]', f).forEach(x => { x.disabled = true; });
    try {
      await api(K.review(i.id), {method: 'POST', body: {review: b.dataset.review}});
      toast('Review saved.');
      const fresh = await api(K.detail(i.id));
      d.querySelector('.drawer-f').remove();
      render(d, fresh);
      load();
    } catch (e) {
      toast(e.message, 'err');
      $$('[data-review]', f).forEach(x => { x.disabled = false; });
    }
  }));
}
