// Shifts Panel: Factory shift & break calendar, live status hero card,
// 24-hour visual schedule timeline, and interactive shift/breaks editor.
import {$, $$, api, esc, icon, toast, session} from './core.js';
import {current as currentLang, t} from './i18n.js';

let root = null;
let data = null;
let timer = null;
let clockTimer = null;

const DAY_NAMES = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

const SHIFT_NAMES = {
  'Day Shift': {en: 'Day Shift', ru: 'Дневная смена', uz: 'Kunduzgi smena'},
  'Kunduzgi smena': {en: 'Day Shift', ru: 'Дневная смена', uz: 'Kunduzgi smena'},
  'Дневная смена': {en: 'Day Shift', ru: 'Дневная смена', uz: 'Kunduzgi smena'},
  'Night Shift': {en: 'Night Shift', ru: 'Ночная смена', uz: 'Tungi smena'},
  'Tungi smena': {en: 'Night Shift', ru: 'Ночная смена', uz: 'Tungi smena'},
  'Ночная смена': {en: 'Night Shift', ru: 'Ночная смена', uz: 'Tungi smena'},
};

const BREAK_NAMES = {
  'Lunch': {en: 'Lunch', ru: 'Обед', uz: 'Tushlik'},
  'Tushlik': {en: 'Lunch', ru: 'Обед', uz: 'Tushlik'},
  'Обед': {en: 'Lunch', ru: 'Обед', uz: 'Tushlik'},
  'Tea break': {en: 'Tea break', ru: 'Перерыв на чай', uz: 'Choy tanaffusi'},
  'Tea Break': {en: 'Tea break', ru: 'Перерыв на чай', uz: 'Choy tanaffusi'},
  'Choy tanaffusi': {en: 'Tea break', ru: 'Перерыв на чай', uz: 'Choy tanaffusi'},
  'Перерыв на чай': {en: 'Tea break', ru: 'Перерыв на чай', uz: 'Choy tanaffusi'},
  'Dinner': {en: 'Dinner', ru: 'Ужин', uz: 'Kechki ovqat'},
  'Kechki ovqat': {en: 'Dinner', ru: 'Ужин', uz: 'Kechki ovqat'},
  'Coffee break': {en: 'Coffee break', ru: 'Кофе-брейк', uz: 'Kofe tanaffusi'},
  'Kofe tanaffusi': {en: 'Coffee break', ru: 'Кофе-брейк', uz: 'Kofe tanaffusi'},
};

function canonicalShiftName(name) {
  if (!name) return 'Day Shift';
  const item = SHIFT_NAMES[name];
  return item ? item.en : name;
}

function canonicalBreakName(name) {
  if (!name) return '';
  const item = BREAK_NAMES[name];
  return item ? item.en : name;
}

function formatShiftName(name) {
  if (!name) return 'Day Shift';
  const l = currentLang();
  const item = SHIFT_NAMES[name];
  if (item && item[l]) return item[l];
  return t(name);
}

function formatBreakName(name) {
  if (!name) return '';
  const l = currentLang();
  const item = BREAK_NAMES[name];
  if (item && item[l]) return item[l];
  return t(name);
}

export async function mount(el) {
  root = el;
  root.innerHTML = `<div class="panel" style="padding:24px"><div class="skeleton" style="height:320px"></div></div>`;
  await load();

  // Periodically refresh shift status every 15 seconds
  timer = setInterval(loadStatus, 15000);
}

export function unmount() {
  if (timer) clearInterval(timer);
  if (clockTimer) clearInterval(clockTimer);
  timer = null;
  clockTimer = null;
  root = null;
  data = null;
}

async function load() {
  try {
    data = await api('/api/shifts');
    render();
  } catch (e) {
    if (!root) return;
    root.innerHTML = `<div class="empty">${icon('alert')}<b>Failed to load shifts</b><span>${esc(e.message)}</span>
      <button class="btn sm" id="retry-shifts">${icon('refresh', 'sm')}Retry</button></div>`;
    $('#retry-shifts', root)?.addEventListener('click', load);
  }
}

async function loadStatus() {
  if (!root || !data) return;
  try {
    const st = await api('/api/shifts/status');
    data.status = st;
    updateHeroStatus();
  } catch {}
}

function updateHeroStatus() {
  const st = data.status || {};
  const badge = $('#shift-state-badge', root);
  const info = $('#shift-state-info', root);
  if (!badge) return;

  if (st.state === 'working') {
    badge.className = 'pill ok';
    badge.innerHTML = `${icon('check-circle', 'sm')}Working hours`;
    if (info) info.textContent = 'Working shift is active. Phone usage at workstations is monitored.';
  } else if (st.state === 'break') {
    badge.className = 'pill warn';
    badge.innerHTML = `${icon('coffee', 'sm')}On Break: ${esc(canonicalBreakName(st.break || ''))}`;
    if (info) info.textContent = 'Scheduled break. Phone usage is permitted and not flagged.';
  } else {
    badge.className = 'pill';
    badge.innerHTML = `${icon('clock', 'sm')}Off-shift`;
    if (info) info.textContent = 'No active shift right now.';
  }
}

function render() {
  if (!root || !data) return;
  const sched = data.schedule || {shifts: []};
  const st = data.status || {};
  const canEdit = ['admin', 'superadmin'].includes(session.role);
  const shift = sched.shifts[0] || {name: 'Day Shift', start: '08:00', end: '17:00', breaks: [], days_of_week: [0, 1, 2, 3, 4, 5]};

  root.innerHTML = `
    <!-- Hero Live Status Card -->
    <div class="panel hero-card" style="padding:24px;margin-bottom:24px;background:linear-gradient(135deg,rgba(79,140,255,0.08),rgba(34,197,94,0.05));border-color:var(--border-strong)">
      <div style="display:flex;align-items:flex-start;justify-content:space-between;flex-wrap:wrap;gap:16px">
        <div>
          <div style="display:flex;align-items:center;gap:10px;margin-bottom:8px">
            <span id="shift-state-badge" class="pill ${st.state === 'working' ? 'ok' : (st.state === 'break' ? 'warn' : '')}">
              ${st.state === 'working' ? `${icon('check-circle', 'sm')}Working hours` : (st.state === 'break' ? `${icon('coffee', 'sm')}On Break: ${esc(canonicalBreakName(st.break || ''))}` : `${icon('clock', 'sm')}Off-shift`)}
            </span>
            <span class="faint" style="font-size:13px">${esc(sched.timezone || 'Asia/Tashkent')}</span>
          </div>
          <h1 style="margin:0 0 6px;font-size:24px;font-weight:600">${esc(canonicalShiftName(shift.name))}</h1>
          <div id="shift-state-info" class="faint" style="font-size:14px;max-width:620px">
            ${st.state === 'break' ? 'Scheduled break. Phone usage is permitted and not flagged.' : (st.state === 'working' ? 'Working shift is active. Phone usage at workstations is monitored.' : 'No active shift right now.')}
          </div>
        </div>
        <div style="text-align:right">
          <div class="faint" style="font-size:12px;text-transform:uppercase;letter-spacing:.6px">Tashkent Time</div>
          <div id="live-shift-clock" style="font-size:32px;font-weight:700;font-family:var(--font-mono);margin:4px 0">${st.local_time ? st.local_time.split(' ')[1] : '--:--:--'}</div>
          ${canEdit ? `<button class="btn sm primary" id="edit-shift-btn">${icon('tool', 'sm')}Edit Schedule</button>` : ''}
        </div>
      </div>
    </div>

    <!-- 24-Hour Visual Schedule Bar -->
    <div class="panel" style="padding:20px;margin-bottom:24px">
      <div style="margin-bottom:14px">
        <h2 style="margin:0 0 4px;font-size:16px;font-weight:600">24-Hour Shift Schedule</h2>
        <div class="faint" style="font-size:12px">Visual shift timeline with scheduled break windows and permitted zones</div>
      </div>
      <div class="timeline-container" style="position:relative;margin:20px 0 35px">
        <div class="timeline-bar" style="height:28px;background:var(--surface-strong);border-radius:6px;position:relative;overflow:hidden;border:1px solid var(--border)">
          ${renderTimelineSegments(shift)}
        </div>
        <div class="timeline-ticks" style="display:flex;justify-content:space-between;margin-top:6px;font-size:11px;font-family:var(--font-mono);color:var(--text-3)">
          <span>00:00</span><span>03:00</span><span>06:00</span><span>09:00</span><span>12:00</span><span>15:00</span><span>18:00</span><span>21:00</span><span>24:00</span>
        </div>
      </div>
      <div style="display:flex;gap:20px;flex-wrap:wrap;font-size:12px">
        <div style="display:flex;align-items:center;gap:6px"><span style="width:12px;height:12px;background:#1890ff;border-radius:2px"></span> Working time (${shift.start} – ${shift.end})</div>
        <div style="display:flex;align-items:center;gap:6px"><span style="width:12px;height:12px;background:#52c41a;border-radius:2px"></span> Breaks (Lunch, Tea)</div>
        <div style="display:flex;align-items:center;gap:6px"><span style="width:12px;height:12px;background:var(--surface-strong);border-radius:2px;border:1px solid var(--border)"></span> Off-shift</div>
      </div>
    </div>

    <!-- Shift Details & Breaks List -->
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(310px,1fr));gap:20px">
      <!-- Active Days Card -->
      <div class="panel" style="padding:20px">
        <h2 style="margin:0 0 4px;font-size:16px;font-weight:600">Weekly Working Days</h2>
        <div class="faint" style="font-size:12px;margin-bottom:16px">Shift and break rules apply automatically on scheduled days.</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px">
          ${DAY_NAMES.map((name, idx) => {
            const active = (shift.days_of_week || []).includes(idx);
            return `<div class="pill ${active ? 'accent' : ''}" style="padding:6px 12px;font-weight:600">${name}</div>`;
          }).join('')}
        </div>
      </div>

      <!-- Scheduled Breaks Card -->
      <div class="panel" style="padding:20px">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:14px">
          <div>
            <h2 style="margin:0 0 4px;font-size:16px;font-weight:600">Scheduled Breaks</h2>
            <div class="faint" style="font-size:12px">${(shift.breaks || []).length} breaks</div>
          </div>
        </div>
        <div style="display:flex;flex-direction:column;gap:10px">
          ${(shift.breaks || []).map(b => `
            <div style="display:flex;align-items:center;justify-content:space-between;padding:12px 14px;background:var(--surface-2);border-radius:8px;border:1px solid var(--border)">
              <div>
                <div style="font-weight:600">${esc(canonicalBreakName(b.name))}</div>
                <div class="faint" style="font-size:11px">±${b.grace_minutes || 1} min buffer</div>
              </div>
              <div style="font-family:var(--font-mono);font-size:14px;font-weight:600;color:#52c41a">
                ${b.start} – ${b.end}
              </div>
            </div>
          `).join('') || '<div class="empty" style="padding:24px 0">No breaks scheduled.</div>'}
        </div>
      </div>
    </div>
  `;

  // Start live clock update
  if (clockTimer) clearInterval(clockTimer);
  clockTimer = setInterval(() => {
    const el = $('#live-shift-clock', root);
    if (el) {
      const now = new Date();
      el.textContent = now.toLocaleTimeString('en-GB', {timeZone: sched.timezone || 'Asia/Tashkent'});
    }
  }, 1000);

  // Edit Shift Modal handler
  $('#edit-shift-btn', root)?.addEventListener('click', () => openShiftEditor(shift, sched));
}

function timeToPct(tStr) {
  const [h, m] = tStr.split(':').map(Number);
  return ((h * 60 + m) / (24 * 60)) * 100;
}

function renderTimelineSegments(shift) {
  const sPct = timeToPct(shift.start);
  const ePct = timeToPct(shift.end);
  const isOvernight = sPct > ePct;

  let h = '';
  if (!isOvernight) {
    h += `<div style="position:absolute;left:${sPct}%;width:${ePct - sPct}%;height:100%;background:#1890ff;border-radius:4px" title="Working hours: ${shift.start} - ${shift.end}"></div>`;
  } else {
    h += `<div style="position:absolute;left:${sPct}%;width:${100 - sPct}%;height:100%;background:#1890ff" title="Working hours"></div>`;
    h += `<div style="position:absolute;left:0%;width:${ePct}%;height:100%;background:#1890ff" title="Working hours"></div>`;
  }

  for (const b of (shift.breaks || [])) {
    const bStart = timeToPct(b.start);
    const bEnd = timeToPct(b.end);
    const bWidth = bEnd >= bStart ? (bEnd - bStart) : (100 - bStart + bEnd);
    h += `<div style="position:absolute;left:${bStart}%;width:${bWidth}%;height:100%;background:#52c41a;z-index:2" title="${esc(canonicalBreakName(b.name))}: ${b.start} - ${b.end}"></div>`;
  }
  return h;
}

// ------------------------------------------------------------------ Shift Editor Modal
function openShiftEditor(shift, sched) {
  const d = document.createElement('div');
  d.className = 'drawer-back';
  d.id = 'shift-modal-back';

  let currentBreaks = JSON.parse(JSON.stringify(shift.breaks || []));

  d.innerHTML = `
    <div class="panel" style="width:520px;max-width:95vw;padding:24px;border-radius:12px;position:relative;background:var(--surface);border:1px solid var(--border-strong);box-shadow:0 12px 48px rgba(0,0,0,0.6)">
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:20px">
        <h2 style="margin:0;font-size:18px;font-weight:600">Edit Shift & Breaks</h2>
        <button class="btn ghost icon-only" id="m-close">${icon('x')}</button>
      </div>

      <div class="field" style="margin-bottom:14px"><label>Shift Name</label><input class="input" id="m-name" value="${esc(formatShiftName(shift.name))}"></div>
      
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:18px">
        <div class="field"><label>Start time (24h)</label><input class="input" type="time" id="m-start" value="${shift.start}"></div>
        <div class="field"><label>End time (24h)</label><input class="input" type="time" id="m-end" value="${shift.end}"></div>
      </div>

      <h3 style="margin:0 0 10px;font-size:14px;font-weight:600">Breaks Schedule</h3>
      <div id="m-breaks-list" style="display:flex;flex-direction:column;gap:8px;max-height:180px;overflow-y:auto;margin-bottom:14px"></div>

      <!-- Add break form -->
      <div style="display:grid;grid-template-columns:2fr 1fr 1fr auto;gap:8px;align-items:end;padding:12px;background:var(--surface-2);border-radius:8px;border:1px solid var(--border)">
        <div class="field" style="margin:0"><label style="font-size:11px">Break Name</label><input class="input sm" id="new-b-name" placeholder="${esc(t('e.g. Tea Break'))}"></div>
        <div class="field" style="margin:0"><label style="font-size:11px">Start</label><input class="input sm" type="time" id="new-b-start" value="15:00"></div>
        <div class="field" style="margin:0"><label style="font-size:11px">End</label><input class="input sm" type="time" id="new-b-end" value="15:15"></div>
        <button class="btn sm primary" id="add-break-btn">${icon('plus', 'sm')}</button>
      </div>

      <div style="display:flex;justify-content:flex-end;gap:10px;margin-top:22px;padding-top:16px;border-top:1px solid var(--border)">
        <button class="btn ghost" id="m-cancel">Cancel</button>
        <button class="btn primary" id="m-save">${icon('save', 'sm')}Save Schedule</button>
      </div>
    </div>
  `;

  document.body.appendChild(d);

  const renderBreaks = () => {
    const list = $('#m-breaks-list', d);
    list.innerHTML = currentBreaks.map((b, i) => `
      <div style="display:flex;align-items:center;justify-content:space-between;padding:8px 12px;background:var(--surface-2);border-radius:6px;border:1px solid var(--border)">
        <div><b>${esc(formatBreakName(b.name))}</b> <span class="faint">(${b.start} – ${b.end})</span></div>
        <button class="btn sm ghost" data-del-b="${i}">${icon('trash', 'sm')}</button>
      </div>
    `).join('') || '<div class="faint" style="font-size:12px;padding:8px 0">No breaks scheduled.</div>';

    $$('[data-del-b]', list).forEach(btn => {
      btn.addEventListener('click', () => {
        currentBreaks.splice(+btn.dataset.delB, 1);
        renderBreaks();
      });
    });
  };

  renderBreaks();

  $('#add-break-btn', d).addEventListener('click', () => {
    const bName = $('#new-b-name', d).value.trim();
    const bStart = $('#new-b-start', d).value;
    const bEnd = $('#new-b-end', d).value;
    if (!bName) { toast('Enter break name.', 'warn'); return; }
    currentBreaks.push({name: bName, start: bStart, end: bEnd, grace_minutes: 2});
    $('#new-b-name', d).value = '';
    renderBreaks();
  });

  const close = () => d.remove();
  $('#m-close', d).addEventListener('click', close);
  $('#m-cancel', d).addEventListener('click', close);

  $('#m-save', d).addEventListener('click', async () => {
    const name = $('#m-name', d).value.trim() || 'Day Shift';
    const start = $('#m-start', d).value;
    const end = $('#m-end', d).value;

    const newShift = {
      id: shift.id || 'day_shift',
      name,
      start,
      end,
      days_of_week: shift.days_of_week || [0, 1, 2, 3, 4, 5],
      breaks: currentBreaks,
      active: true,
    };

    const newSchedule = {
      timezone: sched.timezone || 'Asia/Tashkent',
      shifts: [newShift],
    };

    try {
      await api('/api/shifts', {method: 'POST', body: newSchedule});
      toast('Shift schedule saved successfully.');
      close();
      await load();
    } catch (e) {
      toast(e.message, 'err');
    }
  });
}
