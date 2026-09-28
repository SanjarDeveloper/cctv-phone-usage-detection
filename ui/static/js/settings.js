// Settings: grouped, validated, unsaved-change tracking, restart-required marking, protected restart.
import {$, $$, api, esc, icon, toast, confirmDialog, session} from './core.js';

const GROUPS = {
  'Verifier (VLM)': ['verification', 'Verification', 'How people with a phone are checked before an incident is raised.'],
  'Episode rule': ['rules', 'Incident rules', 'When checked evidence becomes an incident, and when it ends.'],
  'Alerts': ['notifications', 'Notifications', 'Telegram messages for confirmed incidents.'],
  'Training data': ['training', 'Training data', 'Snapshots kept for review and future model improvement.'],
  'Pipeline (restart)': ['pipeline', 'Video pipeline', 'Frame rates and video handling. Changes need a restart.'],
};

const OPTION_LABELS = {
  'judge.mode': {vlm: 'Verifier (recommended)', yolo: 'Detector rule only'},
  'judge.outage_policy': {hold: 'Hold alerts', unverified: 'Send unverified alerts'},
  'judge.answer_format': {yesno: 'Yes / no', categories: 'Four categories'},
};
let root = null, fields = [], changes = {}, errors = {}, canEdit = false, restartNeeded = false;

export async function mount(el) {
  root = el; changes = {}; errors = {};
  el.innerHTML = `<div class="panel"><div class="panel-b"><div class="skeleton" style="height:280px"></div></div></div>`;
  try {
    const r = await api('/api/settings');
    fields = r.fields; canEdit = r.can_edit;
  } catch (e) {
    el.innerHTML = `<div class="panel empty">${icon('alert')}<b>Could not load settings</b><span>${esc(e.message)}</span></div>`;
    return;
  }
  render();
  window.addEventListener('beforeunload', guard);
}

export function unmount() { window.removeEventListener('beforeunload', guard); }
function guard(e) { if (Object.keys(changes).length) { e.preventDefault(); e.returnValue = ''; } }

function groups() {
  const out = new Map();
  for (const f of fields) {
    const g = GROUPS[f.group] || [f.group.toLowerCase().replace(/\W+/g, '-'), f.group, ''];
    if (!out.has(g[0])) out.set(g[0], {id: g[0], title: g[1], desc: g[2], fields: []});
    out.get(g[0]).fields.push(f);
  }
  return [...out.values()];
}

function control(f) {
  const id = 'set-' + f.key.replace(/\W/g, '-');
  const v = f.key in changes ? changes[f.key] : f.value;
  const dis = canEdit ? '' : 'disabled';
  if (f.type === 'bool') return `<label class="switch"><input type="checkbox" id="${id}" data-key="${f.key}" ${v ? 'checked' : ''} ${dis}
      aria-label="${esc(f.label)}"><span></span></label>`;
  if (f.type === 'select') return `<select class="input sm" id="${id}" data-key="${f.key}" ${dis}>
      ${f.options.map(o => `<option value="${esc(o)}" ${String(o) === String(v) ? 'selected' : ''}>${esc((OPTION_LABELS[f.key] || {})[o] ?? o)}</option>`).join('')}</select>`;
  if (f.type === 'text') return `<textarea class="input" id="${id}" data-key="${f.key}" rows="3" ${dis}>${esc(v)}</textarea>`;
  return `<input class="input sm mono" type="number" id="${id}" data-key="${f.key}" value="${esc(v)}" ${dis}
      ${f.min != null ? `min="${f.min}"` : ''} ${f.max != null ? `max="${f.max}"` : ''} step="${f.step || (f.type === 'int' ? 1 : 'any')}">`;
}

function render() {
  const gs = groups();
  root.innerHTML = `
    ${canEdit ? '' : `<div class="banner info">${icon('lock')}<div><b>Read-only.</b> Only administrators can change settings.</div></div>`}
    <div id="restart-banner"></div>
    <div class="set-layout">
      <nav class="set-nav" aria-label="Settings sections">
        ${gs.map((g, i) => `<a href="#/settings" data-sec="${g.id}" ${i === 0 ? 'aria-current="true"' : ''}>${esc(g.title)}</a>`).join('')}
        ${session.role === 'superadmin' ? `<a href="#/settings" data-sec="advanced">Advanced</a>` : ''}
      </nav>
      <div>
        ${gs.map(g => `<section class="set-group" id="sec-${g.id}" aria-labelledby="h-${g.id}">
          <div style="margin-bottom:10px"><h2 id="h-${g.id}">${esc(g.title)}</h2>${g.desc ? `<p class="muted" style="margin:4px 0 0;font-size:13px">${esc(g.desc)}</p>` : ''}</div>
          <div class="panel">${g.fields.map(f => `
            <div class="set-row ${f.type === 'text' ? 'wide' : ''}" data-row="${f.key}">
              <div><label class="lbl" for="set-${f.key.replace(/\W/g, '-')}">${esc(f.label)}</label>
                ${f.live ? '' : ` <span class="pill warn" style="margin-left:6px;height:20px">${icon('power', 'sm')}Restart required</span>`}
                ${f.help ? `<div class="help">${esc(f.help)}</div>` : ''}
                <div class="help" data-default>${f.overridden ? `Changed from default (${esc(f.default)})${canEdit ? ` · <a href="#/settings" class="link-tap" data-reset="${f.key}">Reset to default</a>` : ''}` : ''}</div>
              </div>
              <div class="ctl">${control(f)}<div class="err" data-err role="alert"></div></div>
            </div>`).join('')}</div>
        </section>`).join('')}
        ${session.role === 'superadmin' ? `<section class="set-group" id="sec-advanced" aria-labelledby="h-adv">
          <div style="margin-bottom:10px"><h2 id="h-adv">Advanced</h2>
            <p class="muted" style="margin:4px 0 0;font-size:13px">Tools for tuning and data collection. Changes here affect production directly.</p></div>
          <div class="panel">
            <div class="set-row"><div><div class="lbl">Test bench and label queue</div>
              <div class="help">Compare verification prompts on labelled snapshots, label collected training crops, export the dataset.
                Bench runs share the verifier at the lowest priority and never pause live checks.</div></div>
              <div class="ctl"><a class="btn" href="/tools">${icon('tool', 'sm')}Open tools${icon('external', 'sm')}</a></div></div>
            <div class="set-row"><div><div class="lbl">Restart the pipeline</div>
              <div class="help">Applies "restart required" settings. Detection and alerts pause for about 20–40 seconds;
                live video keeps playing.</div></div>
              <div class="ctl"><button class="btn" id="restart">${icon('power', 'sm')}Restart…</button></div></div>
          </div></section>` : ''}
        <div class="savebar" id="savebar" hidden role="region" aria-label="Unsaved changes">
          ${icon('alert', 'sm')}<span id="save-n"></span><div style="flex:1"></div>
          <button class="btn ghost" id="discard">Discard</button>
          <button class="btn primary" id="save">${icon('save', 'sm')}Save changes</button>
        </div>
      </div>
    </div>`;
  $$('[data-key]', root).forEach(inp => inp.addEventListener(inp.type === 'checkbox' || inp.tagName === 'SELECT' ? 'change' : 'input', () => onEdit(inp)));
  $$('[data-reset]', root).forEach(a => a.addEventListener('click', e => { e.preventDefault(); resetKey(a.dataset.reset); }));
  $$('.set-nav a', root).forEach(a => a.addEventListener('click', e => {
    e.preventDefault();
    $$('.set-nav a', root).forEach(x => x.removeAttribute('aria-current')); a.setAttribute('aria-current', 'true');
    const sec = $('#sec-' + a.dataset.sec, root);
    sec.scrollIntoView({behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start'});
    const first = sec.querySelector('input,select,textarea,button,a.btn'); if (first) first.focus({preventScroll: true});
  }));
  $('#discard', root).addEventListener('click', () => { changes = {}; errors = {}; render(); toast('Changes discarded.', 'warn'); });
  $('#save', root).addEventListener('click', save);
  const rb = $('#restart', root); if (rb) rb.addEventListener('click', restart);
  paintRestart();
  paintState();
}

function coerce(f, inp) {
  if (f.type === 'bool') return inp.checked;
  if (f.type === 'select') { const o = f.options.find(x => String(x) === inp.value); return o ?? inp.value; }
  if (f.type === 'text') return inp.value;
  return inp.value === '' ? NaN : Number(inp.value);
}

function validate(f, v) {
  if (f.type === 'text') return String(v).trim() ? '' : 'This cannot be empty.';
  if (f.type === 'int' || f.type === 'float') {
    if (Number.isNaN(v)) return 'Enter a number.';
    if (f.type === 'int' && !Number.isInteger(v)) return 'Enter a whole number.';
    if (f.min != null && v < f.min) return `Must be at least ${f.min}.`;
    if (f.max != null && v > f.max) return `Must be at most ${f.max}.`;
  }
  return '';
}

function onEdit(inp) {
  const f = fields.find(x => x.key === inp.dataset.key);
  const v = coerce(f, inp);
  if (v === f.value || String(v) === String(f.value)) delete changes[f.key]; else changes[f.key] = v;
  errors[f.key] = validate(f, v);
  if (!errors[f.key]) delete errors[f.key];
  paintState();
}

function paintState() {
  for (const f of fields) {
    const row = $(`[data-row="${CSS.escape(f.key)}"]`, root); if (!row) continue;
    row.classList.toggle('changed', f.key in changes);
    const err = errors[f.key] || '';
    row.querySelector('[data-err]').textContent = err;
    const inp = row.querySelector('[data-key]');
    if (err) inp.setAttribute('aria-invalid', 'true'); else inp.removeAttribute('aria-invalid');
  }
  const n = Object.keys(changes).length, bad = Object.keys(errors).length;
  $('#savebar', root).hidden = !n;
  $('#save-n', root).textContent = bad ? `${bad} setting${bad > 1 ? 's need' : ' needs'} attention`
    : `${n} unsaved change${n > 1 ? 's' : ''}` + (Object.keys(changes).some(k => !fields.find(f => f.key === k).live) ? ' · some need a restart' : '');
  $('#save', root).disabled = !!bad;
}

async function save() {
  const btn = $('#save', root);
  btn.disabled = true; btn.innerHTML = '<span class="spin" aria-hidden="true"></span>Saving…';
  try {
    const r = await api('/api/settings', {method: 'PUT', body: changes});
    for (const [k, v] of Object.entries(r.applied)) {
      const f = fields.find(x => x.key === k);
      f.value = v; f.overridden = String(v) !== String(f.default);
    }
    restartNeeded = restartNeeded || r.restart_needed;
    changes = {}; errors = {};
    render();
    toast(r.restart_needed ? 'Saved. Some changes take effect after a restart.' : 'Saved. Changes are live.', r.restart_needed ? 'warn' : 'ok');
  } catch (e) {
    const key = Object.keys(changes).find(k => e.message.startsWith(k + ':') || e.message.includes(k));
    if (key) errors[key] = e.message.replace(key + ':', '').trim();
    btn.disabled = false; btn.innerHTML = `${icon('save', 'sm')}Save changes`;
    paintState();
    toast(e.status === 403 ? 'You do not have permission to change settings.' : `Not saved: ${e.message}`, 'err', 6000);
  }
}

async function resetKey(key) {
  const f = fields.find(x => x.key === key);
  if (!await confirmDialog({title: 'Reset to default?', body: `<b>${esc(f.label)}</b> goes back to <span class="mono">${esc(f.default)}</span>.`,
    confirm: 'Reset'})) return;
  try {
    await api('/api/settings/reset', {method: 'POST', body: [key]});
    const r = await api('/api/settings');
    fields = r.fields; delete changes[key]; delete errors[key];
    render(); toast('Reset to default.');
  } catch (e) { toast(e.message, 'err'); }
}

function paintRestart() {
  const b = $('#restart-banner', root);
  b.innerHTML = restartNeeded && session.role === 'superadmin' ? `<div class="banner warn">${icon('power')}<div style="flex:1"><b>Restart required.</b>
    Saved pipeline settings take effect after a restart.</div><button class="btn sm" id="restart2">Restart…</button></div>` : '';
  const r2 = $('#restart2', root); if (r2) r2.addEventListener('click', restart);
}

async function restart() {
  const ok = await confirmDialog({
    title: 'Restart the pipeline?', danger: true, confirm: 'Restart now', typed: 'RESTART',
    body: 'Detection, verification and alerts stop for about 20–40 seconds. Live video keeps playing. Incidents in progress are ' +
          'not carried over: a person still using a phone may get one new alert afterwards.'});
  if (!ok) return;
  try {
    const r = await api('/api/restart', {method: 'POST', body: {confirm: 'RESTART'}});
    restartNeeded = false; paintRestart();
    toast(r.message, 'warn', 8000);
  } catch (e) { toast(e.message, 'err'); }
}
