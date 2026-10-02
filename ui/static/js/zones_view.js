// Zones Panel: Overview of configured zones (workstation, break area, restricted, hazard),
// live occupancy / headcount, zone cards with edit shortcut, hourly dwell distribution,
// zone presence / workstation time analytics, real-time live dwell counter, and localized PDF report export.
import {$, $$, api, esc, icon, toast, fmtTime, fmtDate, fmtDateTime, fmtDur, session, live} from './core.js';
import {current as currentLang, t} from './i18n.js';
import {openZoneEditor} from './zone_editor.js';

let root = null;
let data = null;
let analyticsData = null;
let dateRange = 'today'; // 'today' | 'yesterday' | '7days' | '30days'
let filterCam = '';
let filterType = '';
let sessionPage = 1;
let sessionPageSize = 10;
let unsubLive = null;
let liveTimer = null;
let syncTimer = null;
let liveOccupancy = {}; // zone_id -> Set of track_ids
let liveAccumulatedSeconds = {}; // zone_id -> seconds accumulated while occupied since last refresh
let initialZoneDwell = {}; // zone_id -> baseline dwell seconds from analytics

const TYPE_CONFIG = {
  hazard: {label: 'Danger / Hazard', cls: 'badge-danger', col: '#ff4d4f', ic: 'warn'},
  workstation: {label: 'Workstation', cls: 'badge-info', col: '#1890ff', ic: 'tool'},
  break_area: {label: 'Break Area', cls: 'badge-success', col: '#52c41a', ic: 'coffee'},
  restricted_area: {label: 'Restricted Area', cls: 'badge-purple', col: '#eb2f96', ic: 'lock'},
};
// desk zones belong to the Workspaces page; this page shows and analyses every other zone
const notDesk = z => z.zone_type !== 'desk';

const I18N_REPORT = {
  uz: {
    title: "Ishlab chiqarish zonalari va ish o'rinlari bo'yicha tahliliy hisobot",
    subtitle: "NUMENOR MES · Vision AI xodimlar va ish stansiyalari tahlili",
    company: "NUMENOR MES",
    generated_at: "Hisobot tuzilgan vaqt",
    period: "Hisobot davri",
    cameras: "Kameralar",
    operator: "Mas'ul operator",
    all_cameras: "Barcha kameralar",
    today: "Bugun",
    yesterday: "Kecha",
    days7: "Oxirgi 7 kun",
    days30: "Oxirgi 30 kun",
    custom: "Tanlangan muddat",
    kpi_workstation: "Ish o'rnida bo'lish",
    kpi_break: "Dam olish zonasi",
    kpi_violations: "Xavfli zona buzilishlari",
    kpi_total_zones: "Nazoratdagi zonalar",
    methodology_title: "1. Metodologiya va ko'rsatkichlar tushuntirishi",
    methodology_body: "Mazkur hisobot sun'iy intellekt va kompyuter ko'rishi (Computer Vision) texnologiyasi asosida shakllantirilgan. Kameralar orqali belgilangan ish stansiyalari (workstation), dam olish joylari (break area) va xavfli/taqiqlangan (hazard / restricted) zonalar doimiy nazorat qilinadi. Xodim zonaga kirishi bilan uning bo'lish davomiyligi (Dwell time) soniyalarda hisoblanadi. 2 soniyadan kam bo'lgan tasodifiy teginishlar hisobga olinmaydi. Taqiqlangan va xavfli zonalarga har bir kirish hodisasi video kadr (snapshot) bilan birga xavfsizlik jurnalida qayd etiladi.",
    breakdown_title: "2. Ish zonalari bo'yicha batafsil ko'rsatkichlar",
    th_zone: "Zona nomi",
    th_type: "Zona turi",
    th_camera: "Kamera",
    th_dwell: "Jami vaqt",
    th_visits: "Kirishlar soni",
    th_avg: "O'rtacha vaqt",
    th_max: "Maksimal vaqt",
    violations_title: "3. Xavfli va taqiqlangan zonalar qoidabuzarliklari fotosuratlari",
    no_violations: "Belgilangan davrda xavfli va taqiqlangan zonalarda qoidabuzarlik holatlari qayd etilmadi.",
    violations_count: "ta qoidabuzarlik fotosuratlari bilan qayd etildi",
    person: "Shaxs",
    duration: "Davomiyligi",
    time: "Vaqt",
    date: "Sana",
    camera: "Kamera",
    approvals_title: "4. Tasdiqlash va imzo",
    prepared_by: "Hisobotni tayyorladi (Operator / Dispetcher)",
    reviewed_by: "Nazorat qildi (Xavfsizlik muhandisi)",
    approved_by: "Tasdiqladi (Smena / Ishlab chiqarish boshlig'i)",
    signature: "Imzo",
    seal: "M.O'. (Muhr o'rni)",
    print_btn: "Chop etish / PDF saqlash",
    close_btn: "Yopish"
  },
  ru: {
    title: "Аналитический отчёт по рабочим зонам и станциям",
    subtitle: "NUMENOR MES · Аналитика присутствия персонала и рабочих мест на базе Vision AI",
    company: "NUMENOR MES",
    generated_at: "Время формирования",
    period: "Период отчёта",
    cameras: "Камеры",
    operator: "Ответственный оператор",
    all_cameras: "Все камеры",
    today: "Сегодня",
    yesterday: "Вчера",
    days7: "Последние 7 дней",
    days30: "Последние 30 дней",
    custom: "Выбранный период",
    kpi_workstation: "Время на рабочих местах",
    kpi_break: "Зоны отдыха",
    kpi_violations: "Нарушения опасных зон",
    kpi_total_zones: "Контролируемые зоны",
    methodology_title: "1. Методология и пояснения показателей",
    methodology_body: "Отчёт сформирован автоматической системой компьютерного зрения (Computer Vision). Камеры непрерывно отслеживают нахождение персонала в заданных полигонах: рабочих станциях (workstation), зонах отдыха (break area) и опасных/закрытых зонах (hazard / restricted). Присутствие (Dwell time) рассчитывается с посекундной точностью с момента пересечения границы зоны. Кратковременные случайные касания менее 2 секунд отсекаются. Любое проникновение в закрытые и опасные зоны сопровождается фиксацией моментального фотоснимка с камеры.",
    breakdown_title: "2. Детализация показателей по рабочим зонам",
    th_zone: "Зона",
    th_type: "Тип зоны",
    th_camera: "Камера",
    th_dwell: "Общее время",
    th_visits: "Посещений",
    th_avg: "Среднее время",
    th_max: "Макс. время",
    violations_title: "3. Фотофиксация нарушений опасных и закрытых зон",
    no_violations: "За выбранный период нарушений в опасных и закрытых зонах не зафиксировано.",
    violations_count: "нарушений зафиксировано с фотофиксацией",
    person: "Сотрудник",
    duration: "Длительность",
    time: "Время",
    date: "Дата",
    camera: "Камера",
    approvals_title: "4. Согласование и подписи",
    prepared_by: "Отчёт подготовил (Оператор / Диспетчер)",
    reviewed_by: "Проверил (Инженер по технике безопасности)",
    approved_by: "Утвердил (Начальник смены / Производства)",
    signature: "Подпись",
    seal: "М.П. (Место печати)",
    print_btn: "Печать / Сохранить в PDF",
    close_btn: "Закрыть"
  },
  en: {
    title: "Factory Zones & Workstations Analytics Report",
    subtitle: "NUMENOR MES · Vision AI Personnel & Workstation Presence Analytics",
    company: "NUMENOR MES",
    generated_at: "Generated At",
    period: "Report Period",
    cameras: "Cameras",
    operator: "Operator",
    all_cameras: "All Cameras",
    today: "Today",
    yesterday: "Yesterday",
    days7: "Last 7 Days",
    days30: "Last 30 Days",
    custom: "Selected Period",
    kpi_workstation: "Workstation Time",
    kpi_break: "Break Area Time",
    kpi_violations: "Hazard Violations",
    kpi_total_zones: "Monitored Zones",
    methodology_title: "1. Methodology & Metric Explanations",
    methodology_body: "This analytical report is automatically generated using computer vision video analytics. Cameras continuously detect and track human presence within designated zone polygons: workstations, break areas, and hazard/restricted zones. Dwell time is computed with second precision once boundaries are entered. Micro-movements under 2 seconds are excluded to avoid false spikes. Any entry into restricted or hazard areas triggers an immediate event log and photographic snapshot capture.",
    breakdown_title: "2. Detailed Performance by Zone",
    th_zone: "Zone Name",
    th_type: "Zone Type",
    th_camera: "Camera",
    th_dwell: "Total Dwell",
    th_visits: "Visits",
    th_avg: "Avg Dwell",
    th_max: "Max Dwell",
    violations_title: "3. Restricted & Hazard Zone Violation Photos",
    no_violations: "No violations recorded in restricted or hazard zones during the selected period.",
    violations_count: "violations logged with camera snapshots",
    person: "Person",
    duration: "Duration",
    time: "Time",
    date: "Date",
    camera: "Camera",
    approvals_title: "4. Review & Approval Signatures",
    prepared_by: "Prepared by (Operator / Dispatcher)",
    reviewed_by: "Reviewed by (Safety Engineer)",
    approved_by: "Approved by (Shift Supervisor / Plant Director)",
    signature: "Signature",
    seal: "Official Stamp",
    print_btn: "Print / Save PDF",
    close_btn: "Close"
  }
};

export async function mount(el) {
  root = el;
  root.innerHTML = `<div class="panel" style="padding:24px"><div class="skeleton" style="height:320px"></div></div>`;
  await load();

  // Listen to live tracking for real-time headcount in zones
  unsubLive = live.on(msg => {
    if (msg.type === 'tracks' && msg.tracks && data && data.zoneset) {
      updateLiveOccupancy(msg.camera, msg.tracks);
    }
  });

  // Real-time counter interval ticking every second
  liveTimer = setInterval(tickLive, 1000);

  // Periodic authoritative sync from server every 10s to keep real-time metrics synchronized
  syncTimer = setInterval(async () => {
    if (dateRange === 'today' && root && !document.hidden) {
      try {
        const {from_ts, to_ts} = getDateRangeTimestamps('today');
        const camParam = filterCam ? `&camera=${encodeURIComponent(filterCam)}` : '';
        const typeParam = filterType ? `&zone_type=${encodeURIComponent(filterType)}` : '';
        const aData = await api(`/api/zones/analytics?from_ts=${from_ts}&to_ts=${to_ts}${camParam}${typeParam}`);
        if (aData && aData.summary && root) {
          analyticsData = aData;
          liveAccumulatedSeconds = {};
          for (const zd of (aData.zones || [])) {
            initialZoneDwell[zd.zone_id] = zd.dwell_s || 0;
          }
          const wsKpi = $('#kpi-ws-dwell', root);
          if (wsKpi) wsKpi.textContent = fmtDur(aData.summary.workstation?.dwell_s || 0);
          const brkKpi = $('#kpi-brk-dwell', root);
          if (brkKpi) brkKpi.textContent = fmtDur(aData.summary.break_area?.dwell_s || 0);
          const hazKpi = $('#kpi-haz-dwell', root);
          if (hazKpi) hazKpi.textContent = `${fmtDur((aData.summary.restricted_area?.dwell_s || 0) + (aData.summary.hazard?.dwell_s || 0))} total dwell`;
          renderRecentSessions();
        }
      } catch (err) {
        // Ignore background network fluctuations
      }
    }
  }, 10000);
}

export function unmount() {
  if (unsubLive) unsubLive();
  unsubLive = null;
  if (liveTimer) clearInterval(liveTimer);
  liveTimer = null;
  if (syncTimer) clearInterval(syncTimer);
  syncTimer = null;
  root = null;
  data = null;
  analyticsData = null;
  liveOccupancy = {};
  liveAccumulatedSeconds = {};
  initialZoneDwell = {};
}

function getDateRangeTimestamps(range) {
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() / 1000;

  if (range === 'yesterday') {
    return {
      from_ts: Math.floor(startOfToday - 86400),
      to_ts: Math.floor(startOfToday - 0.001),
    };
  }
  if (range === '7days') {
    return {
      from_ts: Math.floor(startOfToday - 6 * 86400),
      to_ts: Math.floor(now.getTime() / 1000),
    };
  }
  if (range === '30days') {
    return {
      from_ts: Math.floor(startOfToday - 29 * 86400),
      to_ts: Math.floor(now.getTime() / 1000),
    };
  }
  // default 'today'
  return {
    from_ts: Math.floor(startOfToday),
    to_ts: Math.floor(now.getTime() / 1000),
  };
}

function updateLiveOccupancy(cam, tracks) {
  if (!data || !data.zoneset) return;
  const zones = data.zoneset.zones.filter(notDesk).filter(z => z.enabled && (z.cameras || []).includes(cam));
  for (const z of zones) {
    if (!liveOccupancy[z.id]) liveOccupancy[z.id] = new Set();
    liveOccupancy[z.id].clear();
  }
  for (const tr of tracks) {
    if (!tr.box) continue;
    // Normalized foot point
    const foot = [(tr.box[0] + tr.box[2]) / 2, tr.box[3]];
    for (const z of zones) {
      if (pointInPoly(foot, z.polygon)) {
        liveOccupancy[z.id].add(tr.id);
      }
    }
  }

  // Update badge counts in DOM
  for (const z of zones) {
    const occ = liveOccupancy[z.id]?.size || 0;
    const el = $(`#occ-${z.id}`, root);
    if (el) {
      if (occ > 0) {
        const sec = (dateRange === 'today') ? (liveAccumulatedSeconds[z.id] || 0) : 0;
        el.innerHTML = `<span class="dot" style="background:#52c41a;animation:pulse 1.2s infinite"></span> ${occ} inside${sec > 0 ? ` · ⏱️ ${fmtDur(sec)}` : ''}`;
        el.className = 'pill accent';
      } else {
        liveAccumulatedSeconds[z.id] = 0;
        el.textContent = 'Empty';
        el.className = 'pill';
      }
    }
    const tableEl = $(`#occ-table-${z.id}`, root);
    if (tableEl) {
      tableEl.innerHTML = occ > 0 ? `<span class="pill accent" style="font-size:11px">${occ} inside</span>` : '<span class="pill" style="font-size:11px">Empty</span>';
    }
  }
}

function tickLive() {
  if (!data || !data.zoneset || !analyticsData || !root) return;

  // Live dwell seconds accumulation and live session updates belong STRICTLY to TODAY!
  // If the user is inspecting historical dates (yesterday, 7days, 30days),
  // historical metrics must remain frozen and static (do not tick live seconds).
  if (dateRange !== 'today') {
    liveAccumulatedSeconds = {};
    for (const z of data.zoneset.zones.filter(notDesk)) {
      const occ = liveOccupancy[z.id]?.size || 0;
      const occEl = $(`#occ-${z.id}`, root);
      if (occEl) {
        occEl.innerHTML = occ > 0
          ? `<span class="dot" style="background:#52c41a;animation:pulse 1.2s infinite"></span> ${occ} inside`
          : '<span class="pill" style="font-size:11px">Empty</span>';
        occEl.className = occ > 0 ? 'pill accent' : 'pill';
      }
    }
    return;
  }

  let changed = false;

  for (const z of data.zoneset.zones.filter(notDesk)) {
    const occ = liveOccupancy[z.id]?.size || 0;
    if (occ > 0) {
      changed = true;
      liveAccumulatedSeconds[z.id] = (liveAccumulatedSeconds[z.id] || 0) + 1;
      const totalLiveDwell = (initialZoneDwell[z.id] || 0) + liveAccumulatedSeconds[z.id];

      // Update badge on zone card
      const occEl = $(`#occ-${z.id}`, root);
      if (occEl) {
        occEl.innerHTML = `<span class="dot" style="background:#52c41a;animation:pulse 1.2s infinite"></span> ${occ} inside · ⏱️ ${fmtDur(liveAccumulatedSeconds[z.id])}`;
        occEl.className = 'pill accent';
      }

      // Update dwell cell in detailed breakdown table
      const dwellEl = $(`#dwell-val-${z.id}`, root);
      if (dwellEl) {
        dwellEl.textContent = fmtDur(totalLiveDwell);
      }
    }
  }

  // Update top KPI cards if any zone is occupied
  if (changed) {
    let wsExtra = 0, brkExtra = 0, hazExtra = 0;
    for (const z of data.zoneset.zones.filter(notDesk)) {
      const extra = liveAccumulatedSeconds[z.id] || 0;
      if (z.zone_type === 'workstation') wsExtra += extra;
      else if (z.zone_type === 'break_area') brkExtra += extra;
      else if (z.zone_type === 'hazard' || z.zone_type === 'restricted_area') hazExtra += extra;
    }
    const wsKpi = $('#kpi-ws-dwell', root);
    if (wsKpi) wsKpi.textContent = fmtDur((analyticsData.summary?.workstation?.dwell_s || 0) + wsExtra);
    const brkKpi = $('#kpi-brk-dwell', root);
    if (brkKpi) brkKpi.textContent = fmtDur((analyticsData.summary?.break_area?.dwell_s || 0) + brkExtra);
    const hazKpi = $('#kpi-haz-dwell', root);
    if (hazKpi) hazKpi.textContent = `${fmtDur((analyticsData.summary?.restricted_area?.dwell_s || 0) + (analyticsData.summary?.hazard?.dwell_s || 0) + hazExtra)} total dwell`;

    // Update active sessions duration in recent visits table
    $$('[data-live-session]', root).forEach(td => {
      const initSec = Number(td.dataset.initDwell || 0);
      const zid = td.dataset.zoneId;
      const extra = liveAccumulatedSeconds[zid] || 0;
      td.textContent = fmtDur(initSec + extra);
    });
  }
}

function pointInPoly(pt, poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const xi = poly[i][0], yi = poly[i][1], xj = poly[j][0], yj = poly[j][1];
    if (((yi > pt[1]) !== (yj > pt[1])) && (pt[0] < (xj - xi) * (pt[1] - yi) / (yj - yi) + xi)) inside = !inside;
  }
  return inside;
}

async function load() {
  try {
    const {from_ts, to_ts} = getDateRangeTimestamps(dateRange);
    const camParam = filterCam ? `&camera=${encodeURIComponent(filterCam)}` : '';
    const typeParam = filterType ? `&zone_type=${encodeURIComponent(filterType)}` : '';

    const [zData, aData] = await Promise.all([
      api('/api/zones'),
      api(`/api/zones/analytics?from_ts=${from_ts}&to_ts=${to_ts}${camParam}${typeParam}`),
    ]);
    data = zData;
    analyticsData = aData;

    // Reset live counters and cache baseline dwell durations
    liveAccumulatedSeconds = {};
    initialZoneDwell = {};
    for (const zd of (aData.zones || [])) {
      initialZoneDwell[zd.zone_id] = zd.dwell_s || 0;
    }

    render();
  } catch (e) {
    if (!root) return;
    root.innerHTML = `<div class="empty">${icon('alert')}<b>Failed to load zones</b><span>${esc(e.message)}</span>
      <button class="btn sm" id="retry-zones">${icon('refresh', 'sm')}Retry</button></div>`;
    $('#retry-zones', root)?.addEventListener('click', load);
  }
}

// Handler for saving changes made in Zone Editor (drawing, vertices, rules, notifications)
async function handleSaveZones(newZones) {
  try {
    const zs = JSON.parse(JSON.stringify(data.zoneset));
    zs.zones = newZones;
    const r = await api('/api/zones', {
      method: 'PUT',
      body: {zoneset: zs, version: data.zoneset.version}
    });
    data.zoneset = r.zoneset;
    toast('Zones saved successfully.', 'ok');
    await load();
    return true;
  } catch (e) {
    toast(`Failed to save zones: ${e.message}`, 'err');
    return false;
  }
}

function render() {
  if (!root || !data) return;
  const zones = (data.zoneset.zones || []).filter(notDesk);
  const cameras = data.cameras || [];
  const a = analyticsData || {summary: {}, zones: [], hourly: [], sessions: []};
  const summary = a.summary || {};
  const wsSum = summary.workstation || {dwell_s: 0, visits: 0, avg_dwell_s: 0};
  const breakSum = summary.break_area || {dwell_s: 0, visits: 0, avg_dwell_s: 0};
  const restSum = summary.restricted_area || {dwell_s: 0, visits: 0, avg_dwell_s: 0};
  const hazSum = summary.hazard || {dwell_s: 0, visits: 0, avg_dwell_s: 0};
  // Filter zones for configured grid
  const filtered = zones.filter(z => {
    if (filterCam && !(z.cameras || []).includes(filterCam)) return false;
    if (filterType && (z.zone_type || 'hazard') !== filterType) return false;
    return true;
  });

  root.innerHTML = `
    <!-- Page Header -->
    <div style="display:flex;align-items:flex-start;justify-content:space-between;flex-wrap:wrap;gap:16px;margin-bottom:20px">
      <div>
        <h1 style="font-size:24px;font-weight:600;margin:0 0 6px">Factory Zones & Workstations</h1>
        <div class="faint" style="font-size:14px">Live occupancy, station presence, break areas and restricted safety zones</div>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button class="btn sm" id="btn-export-pdf">${icon('file', 'sm')}Export PDF Report</button>
        ${data.can_edit ? cameras.map(c => `<button class="btn sm primary" data-edit-cam="${esc(c)}">${icon('scan', 'sm')}Draw on ${esc(c)}</button>`).join('') : ''}
      </div>
    </div>

    <!-- Date Range & Filters Toolbar -->
    <div class="panel" style="padding:14px 18px;margin-bottom:20px;display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap">
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
        <div style="display:flex;background:var(--surface-2);border-radius:6px;padding:3px;border:1px solid var(--border)">
          <button class="btn sm ${dateRange === 'today' ? 'primary' : 'ghost'}" data-range="today" style="padding:4px 12px;font-size:12px">Today</button>
          <button class="btn sm ${dateRange === 'yesterday' ? 'primary' : 'ghost'}" data-range="yesterday" style="padding:4px 12px;font-size:12px">Yesterday</button>
          <button class="btn sm ${dateRange === '7days' ? 'primary' : 'ghost'}" data-range="7days" style="padding:4px 12px;font-size:12px">Last 7 Days</button>
          <button class="btn sm ${dateRange === '30days' ? 'primary' : 'ghost'}" data-range="30days" style="padding:4px 12px;font-size:12px">Last 30 Days</button>
        </div>

        <div class="field" style="margin:0;min-width:150px">
          <label class="sr-only" for="cam-filter">Camera</label>
          <select class="input sm" id="cam-filter">
            <option value="">All Cameras</option>
            ${cameras.map(c => `<option value="${esc(c)}" ${filterCam === c ? 'selected' : ''}>${esc(c)}</option>`).join('')}
          </select>
        </div>
        <div class="field" style="margin:0;min-width:160px">
          <label class="sr-only" for="type-filter">Type</label>
          <select class="input sm" id="type-filter">
            <option value="">All Types</option>
            <option value="workstation" ${filterType === 'workstation' ? 'selected' : ''}>Workstation</option>
            <option value="break_area" ${filterType === 'break_area' ? 'selected' : ''}>Break Area</option>
            <option value="restricted_area" ${filterType === 'restricted_area' ? 'selected' : ''}>Restricted Area</option>
            <option value="hazard" ${filterType === 'hazard' ? 'selected' : ''}>Danger / Hazard</option>
          </select>
        </div>
      </div>
      <div class="faint" style="font-size:13px">${filtered.length} of ${zones.length} shown</div>
    </div>

    <!-- Analytics KPI Cards -->
    <div class="stats-row" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:16px;margin-bottom:24px">
      <!-- Workstations Card -->
      <div class="panel stat-card" style="padding:18px 20px;border-left:4px solid #1890ff">
        <div class="faint" style="font-size:12px;text-transform:uppercase;letter-spacing:.6px">Workstation Presence</div>
        <div id="kpi-ws-dwell" style="font-size:28px;font-weight:700;color:#1890ff;margin:4px 0">${fmtDur(wsSum.dwell_s)}</div>
        <div class="faint" style="font-size:12px">${wsSum.visits} sessions · Avg ${fmtDur(wsSum.avg_dwell_s)}</div>
      </div>

      <!-- Break Areas Card -->
      <div class="panel stat-card" style="padding:18px 20px;border-left:4px solid #52c41a">
        <div class="faint" style="font-size:12px;text-transform:uppercase;letter-spacing:.6px">Break Area Presence</div>
        <div id="kpi-brk-dwell" style="font-size:28px;font-weight:700;color:#52c41a;margin:4px 0">${fmtDur(breakSum.dwell_s)}</div>
        <div class="faint" style="font-size:12px">${breakSum.visits} breaks · Avg ${fmtDur(breakSum.avg_dwell_s)}</div>
      </div>

      <!-- Restricted & Hazard Card -->
      <div class="panel stat-card" style="padding:18px 20px;border-left:4px solid #ff4d4f">
        <div class="faint" style="font-size:12px;text-transform:uppercase;letter-spacing:.6px">Restricted Violations</div>
        <div style="font-size:28px;font-weight:700;color:#ff4d4f;margin:4px 0">${restSum.visits + hazSum.visits}</div>
        <div id="kpi-haz-dwell" class="faint" style="font-size:12px">${fmtDur(restSum.dwell_s + hazSum.dwell_s)} total dwell</div>
      </div>

      <!-- Total Zones Card -->
      <div class="panel stat-card" style="padding:18px 20px;border-left:4px solid var(--accent)">
        <div class="faint" style="font-size:12px;text-transform:uppercase;letter-spacing:.6px">Total Zones</div>
        <div style="font-size:28px;font-weight:700;margin:4px 0">${zones.length}</div>
        <div class="faint" style="font-size:12px">${cameras.length} cameras configured</div>
      </div>
    </div>

    <!-- Hourly Presence & Dwell Distribution Chart -->
    <div class="panel" style="padding:20px;margin-bottom:24px">
      <div style="margin-bottom:16px;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px">
        <div>
          <h2 style="margin:0 0 4px;font-size:16px;font-weight:600">Hourly Presence & Dwell Distribution</h2>
          <div class="faint" style="font-size:12px">Time spent at workstations vs break areas across factory shift hours</div>
        </div>
        <div style="display:flex;gap:14px;font-size:12px">
          <div style="display:flex;align-items:center;gap:6px"><span style="width:10px;height:10px;background:#1890ff;border-radius:2px"></span> Workstation</div>
          <div style="display:flex;align-items:center;gap:6px"><span style="width:10px;height:10px;background:#52c41a;border-radius:2px"></span> Break Area</div>
        </div>
      </div>
      ${renderHourlyChart(a.hourly || [])}
    </div>

    <!-- Detailed Zone Time Breakdown Table -->
    <div class="panel" style="padding:20px;margin-bottom:24px;overflow:hidden">
      <div style="margin-bottom:14px">
        <h2 style="margin:0 0 4px;font-size:16px;font-weight:600">Detailed Zone Time Breakdown</h2>
        <div class="faint" style="font-size:12px">Aggregated time, total visits, and session statistics per zone</div>
      </div>
      <div class="table-wrap" style="overflow-x:auto">
        <table class="table" style="font-size:13px">
          <thead>
            <tr>
              <th scope="col">Zone</th>
              <th scope="col">Type</th>
              <th scope="col">Camera</th>
              <th scope="col">Total Dwell</th>
              <th scope="col">Sessions</th>
              <th scope="col">Avg Session</th>
              <th scope="col">Max Session</th>
              <th scope="col">Status</th>
            </tr>
          </thead>
          <tbody>
            ${(a.zones || []).map(zd => {
              const tcfg = TYPE_CONFIG[zd.zone_type] || TYPE_CONFIG.hazard;
              const occ = liveOccupancy[zd.zone_id]?.size || 0;
              return `
                <tr>
                  <td><b>${esc(zd.zone_name)}</b></td>
                  <td><span class="pill" style="font-size:11px;color:${tcfg.col};border-color:${tcfg.col}40">${icon(tcfg.ic, 'sm')}${tcfg.label}</span></td>
                  <td>${esc((zd.cameras || []).join(', ') || '—')}</td>
                  <td class="mono"><b id="dwell-val-${esc(zd.zone_id)}">${fmtDur(zd.dwell_s)}</b></td>
                  <td>${zd.visits}</td>
                  <td class="mono">${zd.visits > 0 ? fmtDur(zd.avg_dwell_s) : '—'}</td>
                  <td class="mono">${zd.visits > 0 ? fmtDur(zd.max_dwell_s) : '—'}</td>
                  <td id="occ-table-${esc(zd.zone_id)}"><span class="pill ${occ > 0 ? 'accent' : ''}" style="font-size:11px">${occ > 0 ? `${occ} inside` : 'Empty'}</span></td>
                </tr>
              `;
            }).join('') || '<tr><td colspan="8"><div class="empty">No zone data available.</div></td></tr>'}
          </tbody>
        </table>
      </div>
    </div>

    <!-- Configured Zones Grid Cards -->
    <div style="margin-bottom:14px">
      <h2 style="margin:0 0 4px;font-size:16px;font-weight:600">Configured Zone Polygons</h2>
      <div class="faint" style="font-size:12px">Spatial boundaries and live camera headcount</div>
    </div>
    <div class="zones-grid" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(310px,1fr));gap:16px;margin-bottom:28px">
      ${filtered.map(z => {
        const tcfg = TYPE_CONFIG[z.zone_type || 'hazard'] || TYPE_CONFIG.hazard;
        const cam = (z.cameras || [])[0] || 'Unknown';
        const occ = liveOccupancy[z.id]?.size || 0;
        return `
          <div class="panel zone-card" style="padding:18px;display:flex;flex-direction:column;gap:14px;border-top:3px solid ${tcfg.col}">
            <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:8px">
              <div>
                <h3 style="margin:0 0 6px;font-size:16px;font-weight:600">${esc(z.name)}</h3>
                <span class="pill" style="font-size:11px;color:${tcfg.col};border-color:${tcfg.col}40">${icon(tcfg.ic, 'sm')}${tcfg.label}</span>
              </div>
              <span id="occ-${esc(z.id)}" class="pill ${occ > 0 ? 'accent' : ''}" style="font-size:11px">${occ > 0 ? `${occ} inside` : 'Empty'}</span>
            </div>
            <dl class="kv" style="font-size:12px;margin:0;display:grid;grid-template-columns:auto 1fr;gap:6px 12px">
              <dt class="faint">Camera</dt><dd><b>${esc(cam)}</b></dd>
              <dt class="faint">Dwell rule</dt><dd>${z.confirm_s}s confirm · ${z.exit_s}s exit</dd>
              <dt class="faint">Rule</dt><dd>${z.rule === 'anyone' ? 'Anyone inside' : 'Standing people'}</dd>
              <dt class="faint">Notification</dt><dd>${z.notify === 'telegram' ? `${icon('send', 'sm')}Telegram` : 'Dashboard'}</dd>
            </dl>
            <div style="display:flex;justify-content:space-between;align-items:center;margin-top:auto;padding-top:10px;border-top:1px solid var(--border)">
              <span class="faint" style="font-size:11px">${z.polygon.length} points · v${z.version || 1}</span>
              ${data.can_edit ? `<button class="btn ghost sm" data-edit-cam="${esc(cam)}" data-zone-id="${esc(z.id)}">${icon('tool', 'sm')}Edit</button>` : ''}
            </div>
          </div>
        `;
      }).join('') || '<div class="empty" style="grid-column:1/-1">No zones found matching the filter.</div>'}
    </div>

    <!-- Recent Workstation Sessions & Visits Log Container -->
    <div id="recent-sessions-container"></div>
  `;

  renderRecentSessions();

  // Attach toolbar event handlers
  $$('[data-range]', root).forEach(btn => {
    btn.addEventListener('click', () => {
      dateRange = btn.dataset.range;
      liveAccumulatedSeconds = {};
      load();
    });
  });

  $('#cam-filter', root)?.addEventListener('change', e => {
    filterCam = e.target.value;
    load();
  });
  $('#type-filter', root)?.addEventListener('change', e => {
    filterType = e.target.value;
    load();
  });

  // Open PDF Export Dialog
  $('#btn-export-pdf', root)?.addEventListener('click', () => {
    openPdfModal();
  });

  // Edit zones via Zone Editor modal
  $$('[data-edit-cam]', root).forEach(btn => {
    btn.addEventListener('click', () => {
      const c = btn.dataset.editCam;
      openZoneEditor({
        camera: c,
        cameras: data.cameras,
        zones: data.zoneset.zones,
        canEdit: data.can_edit,
        onSave: handleSaveZones,
      });
    });
  });
}

function renderRecentSessions() {
  const container = $('#recent-sessions-container', root);
  if (!container || !analyticsData) return;

  const allSessions = analyticsData.sessions || [];
  const totalSessions = allSessions.length;
  const totalPages = Math.max(1, Math.ceil(totalSessions / sessionPageSize));
  if (sessionPage > totalPages) sessionPage = totalPages;
  if (sessionPage < 1) sessionPage = 1;

  const startIdx = (sessionPage - 1) * sessionPageSize;
  const endIdx = Math.min(startIdx + sessionPageSize, totalSessions);
  const pageSessions = allSessions.slice(startIdx, endIdx);

  container.innerHTML = `
    <div class="panel" style="padding:20px;overflow:hidden">
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:16px;flex-wrap:wrap;gap:10px">
        <div>
          <h2 style="margin:0 0 4px;font-size:16px;font-weight:600;display:flex;align-items:center;gap:8px">
            Recent Zone Sessions & Visits
            <span class="pill" style="font-size:11px;font-weight:normal">${totalSessions} total</span>
          </h2>
          <div class="faint" style="font-size:12px">Click any row to watch the 10-second evidence video recorded to SSD (/media/egox/42)</div>
        </div>
      </div>
      <div class="table-wrap" style="overflow-x:auto">
        <table class="table" style="font-size:13px">
          <thead>
            <tr>
              <th scope="col">Start Time</th>
              <th scope="col">End Time</th>
              <th scope="col">Zone</th>
              <th scope="col">Type</th>
              <th scope="col">Camera</th>
              <th scope="col">Person</th>
              <th scope="col">Duration</th>
              <th scope="col" style="text-align:right">Evidence Video</th>
            </tr>
          </thead>
          <tbody>
            ${pageSessions.map((s, idx) => {
              const tcfg = TYPE_CONFIG[s.zone_type] || TYPE_CONFIG.hazard;
              const isActive = s.end_time === 'Active';
              return `
                <tr class="session-row" data-session-idx="${startIdx + idx}" style="cursor:pointer;transition:background 0.15s" title="Click to view 10-second evidence video">
                  <td><b>${esc(s.start_time)}</b></td>
                  <td>${isActive ? `<span class="pill accent" style="font-size:11px"><span class="dot" style="background:#52c41a"></span>Active</span>` : esc(s.end_time)}</td>
                  <td><b>${esc(s.zone_name)}</b></td>
                  <td><span class="pill" style="font-size:11px;color:${tcfg.col};border-color:${tcfg.col}40">${icon(tcfg.ic, 'sm')}${tcfg.label}</span></td>
                  <td>${esc(s.camera)}</td>
                  <td>Person ${esc(s.track_id)}</td>
                  <td class="mono" ${isActive ? `data-live-session="${esc(s.id)}" data-zone-id="${esc(s.zone_id)}" data-init-dwell="${s.dwell_s}"` : ''}><b>${fmtDur(s.dwell_s)}</b></td>
                  <td style="text-align:right">
                    <button class="btn btn-sm btn-subtle" style="padding:2px 10px;font-size:11px;display:inline-flex;align-items:center;gap:5px" data-video-btn="${esc(s.id)}">
                      ${icon('play', 'sm')} 10s Clip
                    </button>
                  </td>
                </tr>
              `;
            }).join('') || '<tr><td colspan="8"><div class="empty">No sessions recorded for the selected period.</div></td></tr>'}
          </tbody>
        </table>
      </div>

      ${totalSessions > 0 ? `
        <div style="display:flex;align-items:center;justify-content:space-between;margin-top:16px;padding-top:12px;border-top:1px solid var(--border-subtle);flex-wrap:wrap;gap:10px">
          <div class="faint" style="font-size:12px">
            Showing <b>${startIdx + 1} - ${endIdx}</b> of <b>${totalSessions}</b> sessions
          </div>
          <div style="display:flex;align-items:center;gap:10px">
            <select id="session-page-size" class="input" style="padding:2px 8px;font-size:12px;height:28px">
              <option value="10" ${sessionPageSize === 10 ? 'selected' : ''}>10 / page</option>
              <option value="25" ${sessionPageSize === 25 ? 'selected' : ''}>25 / page</option>
              <option value="50" ${sessionPageSize === 50 ? 'selected' : ''}>50 / page</option>
            </select>
            <button id="session-prev-btn" class="btn btn-sm" ${sessionPage <= 1 ? 'disabled' : ''} style="display:inline-flex;align-items:center;gap:4px">
              ${icon('chevron-left', 'sm')} Prev
            </button>
            <span class="mono faint" style="font-size:12px;min-width:70px;text-align:center">Page <b>${sessionPage}</b> / ${totalPages}</span>
            <button id="session-next-btn" class="btn btn-sm" ${sessionPage >= totalPages ? 'disabled' : ''} style="display:inline-flex;align-items:center;gap:4px">
              Next ${icon('chevron-right', 'sm')}
            </button>
          </div>
        </div>
      ` : ''}
    </div>
  `;

  // Attach row click listeners for video popup
  $$('.session-row', container).forEach(row => {
    row.addEventListener('click', () => {
      const idx = Number(row.dataset.sessionIdx);
      const s = allSessions[idx];
      if (s) openEvidenceModal(s);
    });
  });

  // Attach pagination controls
  $('#session-prev-btn', container)?.addEventListener('click', (e) => {
    e.stopPropagation();
    if (sessionPage > 1) {
      sessionPage--;
      renderRecentSessions();
    }
  });

  $('#session-next-btn', container)?.addEventListener('click', (e) => {
    e.stopPropagation();
    if (sessionPage < totalPages) {
      sessionPage++;
      renderRecentSessions();
    }
  });

  $('#session-page-size', container)?.addEventListener('change', (e) => {
    sessionPageSize = Number(e.target.value) || 10;
    sessionPage = 1;
    renderRecentSessions();
  });
}

function openEvidenceModal(s) {
  const existing = $('#evidence-modal-back');
  if (existing) existing.remove();

  const modal = document.createElement('div');
  modal.id = 'evidence-modal-back';
  modal.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,0.7);z-index:999;display:grid;place-items:center;backdrop-filter:blur(4px);padding:16px';

  const videoSrc = `/api/zones/sessions/${s.id}/video`;

  modal.innerHTML = `
    <div class="panel" style="width:100%;max-width:720px;padding:22px;border:1px solid var(--border-strong);box-shadow:0 16px 40px rgba(0,0,0,0.5)">
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:14px">
        <div>
          <h2 style="margin:0 0 4px;font-size:17px;font-weight:600;display:flex;align-items:center;gap:8px">
            ${icon('video', 'sm')} Evidence Video · ${esc(s.zone_name)}
          </h2>
          <div class="faint" style="font-size:12px">
            Camera: <b>${esc(s.camera)}</b> · Person ${esc(s.track_id)} · ${esc(s.start_time)} - ${esc(s.end_time)} · Duration: <b>${fmtDur(s.dwell_s)}</b>
          </div>
        </div>
        <button id="evidence-modal-close" class="btn btn-ghost btn-sm" style="padding:4px 8px;font-size:18px;line-height:1">&times;</button>
      </div>

      <div style="position:relative;background:#050505;border-radius:8px;overflow:hidden;border:1px solid var(--border-subtle);min-height:280px;display:flex;align-items:center;justify-content:center">
        <video id="evidence-video-player" controls autoplay playsinline style="width:100%;max-height:440px;display:block" src="${videoSrc}">
          Your browser does not support HTML5 video playback.
        </video>
        <div id="video-error-msg" style="display:none;position:absolute;inset:0;padding:24px;background:rgba(15,15,15,0.92);flex-direction:column;align-items:center;justify-content:center;text-align:center;gap:12px">
          <div style="color:var(--color-warn,#faad14);font-size:28px">${icon('warn', 'lg')}</div>
          <div style="font-size:14px;font-weight:600">Evidence clip not found</div>
          <div class="faint" style="font-size:12px;max-width:440px">
            Continuous video recording is saved directly to SSD storage (/media/egox/42).
            Clips are available for sessions recorded while the continuous recording service is active.
          </div>
        </div>
      </div>

      <div style="display:flex;align-items:center;justify-content:space-between;margin-top:16px;flex-wrap:wrap;gap:10px">
        <span class="faint mono" style="font-size:11px">Session #${esc(s.id)} · 10-second Evidence Window</span>
        <div style="display:flex;gap:8px">
          <a href="${videoSrc}" download="evidence_${esc(s.camera)}_${esc(s.id)}.mp4" class="btn btn-sm btn-subtle" style="display:inline-flex;align-items:center;gap:6px">
            ${icon('download', 'sm')} Download MP4
          </a>
          <button id="evidence-modal-close-btn" class="btn btn-sm">Close</button>
        </div>
      </div>
    </div>
  `;

  document.body.appendChild(modal);

  const vplayer = modal.querySelector('#evidence-video-player');
  const errBox = modal.querySelector('#video-error-msg');
  if (vplayer) {
    vplayer.addEventListener('error', () => {
      vplayer.style.display = 'none';
      if (errBox) errBox.style.display = 'flex';
    });
  }

  const close = () => modal.remove();
  modal.querySelector('#evidence-modal-close')?.addEventListener('click', close);
  modal.querySelector('#evidence-modal-close-btn')?.addEventListener('click', close);
  modal.addEventListener('click', e => {
    if (e.target === modal) close();
  });
}

function openPdfModal() {
  const existing = $('#pdf-modal-back');
  if (existing) existing.remove();

  const lang = currentLang() || 'uz';
  const i18n = I18N_REPORT[lang] || I18N_REPORT.uz;
  const cameras = data.cameras || [];

  const modal = document.createElement('div');
  modal.id = 'pdf-modal-back';
  modal.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,0.65);z-index:999;display:grid;place-items:center;backdrop-filter:blur(4px);padding:16px';
  modal.innerHTML = `
    <div class="panel" style="width:100%;max-width:480px;padding:24px;border:1px solid var(--border-strong);box-shadow:0 12px 36px rgba(0,0,0,0.4)">
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:16px">
        <h2 style="margin:0;font-size:18px;font-weight:600;display:flex;align-items:center;gap:8px">
          ${icon('file', 'sm')} ${t('Select Report Period')}
        </h2>
        <button class="btn ghost sm icon-only" id="pdf-close">${icon('x', 'sm')}</button>
      </div>
      <div style="display:flex;flex-direction:column;gap:14px">
        <div class="field">
          <label for="pdf-range"><b>${t('Report Period')}</b></label>
          <select class="input" id="pdf-range">
            <option value="today" ${dateRange === 'today' ? 'selected' : ''}>${t('Today')}</option>
            <option value="yesterday" ${dateRange === 'yesterday' ? 'selected' : ''}>${t('Yesterday')}</option>
            <option value="7days" ${dateRange === '7days' ? 'selected' : ''}>${t('Last 7 Days')}</option>
            <option value="30days" ${dateRange === '30days' ? 'selected' : ''}>${t('Last 30 Days')}</option>
          </select>
        </div>

        <div class="field">
          <label for="pdf-cam"><b>${t('Camera')}</b></label>
          <select class="input" id="pdf-cam">
            <option value="">${t('All Cameras')}</option>
            ${cameras.map(c => `<option value="${esc(c)}" ${filterCam === c ? 'selected' : ''}>${esc(c)}</option>`).join('')}
          </select>
        </div>

        <div style="display:flex;flex-direction:column;gap:10px;padding:12px;background:var(--surface-2);border-radius:var(--r);border:1px solid var(--border)">
          <label style="display:flex;align-items:center;gap:8px;font-size:13px;cursor:pointer">
            <input type="checkbox" id="pdf-inc-photos" checked>
            <span>${t('Include violation snapshots (photos)')}</span>
          </label>
          <label style="display:flex;align-items:center;gap:8px;font-size:13px;cursor:pointer">
            <input type="checkbox" id="pdf-inc-method" checked>
            <span>${t('Include methodology & metric explanations')}</span>
          </label>
        </div>
      </div>
      <div style="display:flex;justify-content:flex-end;gap:10px;margin-top:20px">
        <button class="btn ghost" id="pdf-cancel">${t('Cancel')}</button>
        <button class="btn primary" id="pdf-submit">${icon('download', 'sm')} ${t('Generate PDF')}</button>
      </div>
    </div>
  `;

  document.body.appendChild(modal);

  const close = () => modal.remove();
  $('#pdf-close', modal)?.addEventListener('click', close);
  $('#pdf-cancel', modal)?.addEventListener('click', close);
  modal.addEventListener('click', e => { if (e.target === modal) close(); });

  $('#pdf-submit', modal)?.addEventListener('click', async () => {
    const range = $('#pdf-range', modal).value;
    const cam = $('#pdf-cam', modal).value;
    const incPhotos = $('#pdf-inc-photos', modal).checked;
    const incMethod = $('#pdf-inc-method', modal).checked;

    close();
    toast('Generating PDF report...', 'ok', 3000);

    try {
      const {from_ts, to_ts} = getDateRangeTimestamps(range);
      const camParam = cam ? `&camera=${encodeURIComponent(cam)}` : '';
      const reportAnalytics = await api(`/api/zones/analytics?from_ts=${from_ts}&to_ts=${to_ts}${camParam}`);

      const html = renderPrintableReportHtml(reportAnalytics, {
        range,
        camera: cam,
        incPhotos,
        incMethod,
        from_ts,
        to_ts,
      }, lang);

      const w = window.open('', '_blank');
      if (w) {
        w.document.open();
        w.document.write(html);
        w.document.close();
      } else {
        toast('Please allow popup windows to export PDF report.', 'warn', 5000);
      }
    } catch (err) {
      toast(`Failed to generate report: ${err.message}`, 'err');
    }
  });
}

function renderPrintableReportHtml(data, opts, langKey) {
  const lang = I18N_REPORT[langKey] || I18N_REPORT.uz;
  const s = data.summary || {};
  const wsSum = s.workstation || {dwell_s: 0, visits: 0, avg_dwell_s: 0};
  const breakSum = s.break_area || {dwell_s: 0, visits: 0, avg_dwell_s: 0};
  const restSum = s.restricted_area || {dwell_s: 0, visits: 0, avg_dwell_s: 0};
  const hazSum = s.hazard || {dwell_s: 0, visits: 0, avg_dwell_s: 0};
  const violations = data.violations || [];
  const zones = data.zones || [];

  const rangeLabel = opts.range === 'today' ? lang.today
    : opts.range === 'yesterday' ? lang.yesterday
    : opts.range === '7days' ? lang.days7
    : opts.range === '30days' ? lang.days30
    : lang.custom;

  const nowFormatted = new Date().toLocaleString(langKey === 'ru' ? 'ru-RU' : langKey === 'uz' ? 'uz-Latn-UZ' : 'en-US', {
    timeZone: 'Asia/Tashkent',
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit'
  });

  return `<!doctype html>
<html lang="${langKey}">
<head>
<meta charset="utf-8">
<title>${esc(lang.title)} · NUMENOR MES</title>
<style>
  @page {
    size: A4 portrait;
    margin: 12mm 15mm;
  }
  * { box-sizing: border-box; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    color: #0f172a;
    background: #f8fafc;
    margin: 0;
    padding: 24px;
    font-size: 13px;
    line-height: 1.5;
  }
  .report-container {
    max-width: 960px;
    margin: 0 auto;
    background: #ffffff;
    padding: 32px 36px;
    border: 1px solid #e2e8f0;
    border-radius: 8px;
    box-shadow: 0 4px 16px rgba(0,0,0,0.05);
  }
  .no-print {
    margin-bottom: 20px;
    display: flex;
    justify-content: flex-end;
    gap: 12px;
  }
  .btn {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 8px 18px;
    border-radius: 6px;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    border: 1px solid #cbd5e1;
    background: #ffffff;
    color: #1e293b;
    text-decoration: none;
  }
  .btn-primary {
    background: #1e40af;
    color: #ffffff;
    border-color: #1e40af;
  }
  .header {
    border-bottom: 2px solid #1e3a8a;
    padding-bottom: 18px;
    margin-bottom: 22px;
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
  }
  .title-h1 {
    font-size: 22px;
    font-weight: 700;
    color: #1e3a8a;
    margin: 0 0 6px;
  }
  .subtitle {
    font-size: 12px;
    color: #64748b;
    margin: 0;
  }
  .meta-grid {
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 6px 20px;
    font-size: 12px;
    color: #475569;
    text-align: right;
  }
  .meta-grid dt { font-weight: 600; color: #1e293b; }
  .meta-grid dd { margin: 0; }
  .kpi-grid {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 14px;
    margin-bottom: 26px;
  }
  .kpi-card {
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-top: 4px solid #1e3a8a;
    border-radius: 6px;
    padding: 12px 14px;
  }
  .kpi-title {
    font-size: 11px;
    text-transform: uppercase;
    font-weight: 600;
    color: #64748b;
    letter-spacing: .5px;
    margin-bottom: 4px;
  }
  .kpi-val {
    font-size: 22px;
    font-weight: 700;
    color: #0f172a;
    margin-bottom: 2px;
  }
  .kpi-sub {
    font-size: 11px;
    color: #64748b;
  }
  .section-h2 {
    font-size: 15px;
    font-weight: 700;
    color: #1e3a8a;
    border-bottom: 1px solid #cbd5e1;
    padding-bottom: 6px;
    margin: 22px 0 12px;
  }
  .methodology-box {
    background: #f1f5f9;
    border-left: 4px solid #3b82f6;
    padding: 12px 16px;
    border-radius: 4px;
    font-size: 12px;
    color: #334155;
    line-height: 1.6;
    margin-bottom: 20px;
  }
  table.report-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 12px;
    margin-bottom: 24px;
  }
  table.report-table th {
    background: #f1f5f9;
    color: #1e293b;
    font-weight: 600;
    text-align: left;
    padding: 9px 12px;
    border-bottom: 2px solid #cbd5e1;
  }
  table.report-table td {
    padding: 8px 12px;
    border-bottom: 1px solid #e2e8f0;
  }
  table.report-table tr:nth-child(even) td {
    background: #fafafa;
  }
  .badge {
    display: inline-block;
    padding: 2px 7px;
    border-radius: 4px;
    font-size: 10px;
    font-weight: 600;
  }
  .badge-danger { background: #fee2e2; color: #b91c1c; }
  .badge-purple { background: #fdf2f8; color: #9d174d; }
  .badge-info { background: #e0f2fe; color: #0369a1; }
  .badge-success { background: #dcfce7; color: #15803d; }
  .violations-grid {
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 16px;
    margin-bottom: 26px;
  }
  .violation-card {
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    overflow: hidden;
    background: #ffffff;
    break-inside: avoid;
    page-break-inside: avoid;
  }
  .violation-h {
    padding: 8px 12px;
    background: #f8fafc;
    border-bottom: 1px solid #e2e8f0;
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 11px;
  }
  .violation-img {
    width: 100%;
    height: 190px;
    object-fit: cover;
    display: block;
    background: #f1f5f9;
  }
  .violation-meta {
    padding: 8px 12px;
    font-size: 11px;
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 4px 8px;
    background: #ffffff;
  }
  .approvals-row {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 24px;
    margin-top: 36px;
    padding-top: 20px;
    border-top: 1px solid #cbd5e1;
    break-inside: avoid;
    page-break-inside: avoid;
  }
  .approval-col {
    font-size: 11px;
    color: #475569;
  }
  .approval-line {
    border-bottom: 1px solid #94a3b8;
    height: 36px;
    margin-bottom: 6px;
  }
  @media print {
    body { background: #ffffff !important; padding: 0 !important; }
    .report-container { border: none !important; box-shadow: none !important; padding: 0 !important; width: 100% !important; max-width: 100% !important; }
    .no-print { display: none !important; }
    .kpi-card, .violation-card, tr { break-inside: avoid !important; page-break-inside: avoid !important; }
  }
</style>
</head>
<body>

<div class="no-print">
  <button class="btn btn-primary" onclick="window.print()">🖨️ ${esc(lang.print_btn)}</button>
  <button class="btn" onclick="window.close()">${esc(lang.close_btn)}</button>
</div>

<div class="report-container">
  <!-- Document Header -->
  <div class="header">
    <div>
      <div style="font-weight:800;font-size:12px;letter-spacing:1px;color:#1e40af;margin-bottom:4px">NUMENOR MES · VISION AI</div>
      <h1 class="title-h1">${esc(lang.title)}</h1>
      <p class="subtitle">${esc(lang.subtitle)}</p>
    </div>
    <div style="display:flex;flex-direction:column;align-items:flex-end">
      <dl class="meta-grid">
        <dt>${esc(lang.period)}:</dt><dd><b>${esc(rangeLabel)}</b></dd>
        <dt>${esc(lang.generated_at)}:</dt><dd>${esc(nowFormatted)}</dd>
        <dt>${esc(lang.cameras)}:</dt><dd>${esc(opts.camera || lang.all_cameras)}</dd>
        <dt>${esc(lang.operator)}:</dt><dd>${esc(session.user || 'Administrator')}</dd>
      </dl>
    </div>
  </div>

  <!-- KPI Summary Cards -->
  <div class="kpi-grid">
    <div class="kpi-card" style="border-top-color:#1890ff">
      <div class="kpi-title">${esc(lang.kpi_workstation)}</div>
      <div class="kpi-val" style="color:#1890ff">${fmtDur(wsSum.dwell_s)}</div>
      <div class="kpi-sub">${wsSum.visits} visits · Avg ${fmtDur(wsSum.avg_dwell_s)}</div>
    </div>
    <div class="kpi-card" style="border-top-color:#52c41a">
      <div class="kpi-title">${esc(lang.kpi_break)}</div>
      <div class="kpi-val" style="color:#52c41a">${fmtDur(breakSum.dwell_s)}</div>
      <div class="kpi-sub">${breakSum.visits} visits · Avg ${fmtDur(breakSum.avg_dwell_s)}</div>
    </div>
    <div class="kpi-card" style="border-top-color:#ff4d4f">
      <div class="kpi-title">${esc(lang.kpi_violations)}</div>
      <div class="kpi-val" style="color:#ff4d4f">${restSum.visits + hazSum.visits}</div>
      <div class="kpi-sub">${fmtDur(restSum.dwell_s + hazSum.dwell_s)} total exposure</div>
    </div>
    <div class="kpi-card" style="border-top-color:#6366f1">
      <div class="kpi-title">${esc(lang.kpi_total_zones)}</div>
      <div class="kpi-val" style="color:#6366f1">${zones.length}</div>
      <div class="kpi-sub">${opts.camera ? `Camera: ${opts.camera}` : 'All active facilities'}</div>
    </div>
  </div>

  <!-- Section 1: Methodology (Optional) -->
  ${opts.incMethod ? `
    <h2 class="section-h2">${esc(lang.methodology_title)}</h2>
    <div class="methodology-box">${esc(lang.methodology_body)}</div>
  ` : ''}

  <!-- Section 2: Detailed Performance by Zone -->
  <h2 class="section-h2">${esc(lang.breakdown_title)}</h2>
  <table class="report-table">
    <thead>
      <tr>
        <th>${esc(lang.th_zone)}</th>
        <th>${esc(lang.th_type)}</th>
        <th>${esc(lang.th_camera)}</th>
        <th>${esc(lang.th_dwell)}</th>
        <th>${esc(lang.th_visits)}</th>
        <th>${esc(lang.th_avg)}</th>
        <th>${esc(lang.th_max)}</th>
      </tr>
    </thead>
    <tbody>
      ${zones.map(z => {
        const typeCls = z.zone_type === 'hazard' ? 'badge-danger'
          : z.zone_type === 'restricted_area' ? 'badge-purple'
          : z.zone_type === 'break_area' ? 'badge-success' : 'badge-info';
        return `
          <tr>
            <td><b>${esc(z.zone_name)}</b></td>
            <td><span class="badge ${typeCls}">${esc(z.zone_type)}</span></td>
            <td>${esc((z.cameras || []).join(', ') || '—')}</td>
            <td style="font-family:monospace;font-weight:700">${fmtDur(z.dwell_s)}</td>
            <td>${z.visits}</td>
            <td style="font-family:monospace">${z.visits > 0 ? fmtDur(z.avg_dwell_s) : '—'}</td>
            <td style="font-family:monospace">${z.visits > 0 ? fmtDur(z.max_dwell_s) : '—'}</td>
          </tr>
        `;
      }).join('') || `<tr><td colspan="7" style="text-align:center;color:#94a3b8;padding:16px">No data recorded.</td></tr>`}
    </tbody>
  </table>

  <!-- Section 3: Violations with Photographic Evidence (Optional) -->
  ${opts.incPhotos ? `
    <h2 class="section-h2">${esc(lang.violations_title)}</h2>
    ${violations.length > 0 ? `
      <div style="font-size:12px;color:#64748b;margin-bottom:12px">
        <b>${violations.length}</b> ${esc(lang.violations_count)}
      </div>
      <div class="violations-grid">
        ${violations.map(v => `
          <div class="violation-card">
            <div class="violation-h">
              <span><b>${esc(v.zone_name)}</b> (${esc(v.camera)})</span>
              <span class="badge ${v.zone_type === 'hazard' ? 'badge-danger' : 'badge-purple'}">${esc(v.zone_type)}</span>
            </div>
            ${v.has_image ? `
              <img class="violation-img" src="${window.location.origin}${v.image_url}" alt="Violation Snapshot" onerror="this.outerHTML='<div style=\\\'height:190px;display:grid;place-items:center;background:#f8fafc;color:#94a3b8;font-size:12px\\\'>Snapshot not found</div>'">
            ` : `
              <div style="height:190px;display:grid;place-items:center;background:#f8fafc;color:#94a3b8;font-size:12px">Snapshot not stored</div>
            `}
            <div class="violation-meta">
              <div>${esc(lang.date)}: <b>${esc(v.date)}</b></div>
              <div>${esc(lang.time)}: <b>${esc(v.start_time)}</b></div>
              <div>${esc(lang.person)}: <b>#${esc(v.track_id)}</b></div>
              <div>${esc(lang.duration)}: <b>${fmtDur(v.dwell_s)}</b></div>
            </div>
          </div>
        `).join('')}
      </div>
    ` : `
      <div class="methodology-box" style="border-left-color:#10b981;background:#f0fdf4;color:#166534">
        ✓ ${esc(lang.no_violations)}
      </div>
    `}
  ` : ''}

  <!-- Section 4: Approvals & Signatures -->
  <h2 class="section-h2">${esc(lang.approvals_title)}</h2>
  <div class="approvals-row">
    <div class="approval-col">
      <div><b>${esc(lang.prepared_by)}</b></div>
      <div class="approval-line"></div>
      <div>${esc(lang.signature)}: ____________________</div>
      <div style="margin-top:4px">${esc(lang.date)}: ________________________</div>
    </div>
    <div class="approval-col">
      <div><b>${esc(lang.reviewed_by)}</b></div>
      <div class="approval-line"></div>
      <div>${esc(lang.signature)}: ____________________</div>
      <div style="margin-top:4px">${esc(lang.date)}: ________________________</div>
    </div>
    <div class="approval-col">
      <div><b>${esc(lang.approved_by)}</b></div>
      <div class="approval-line"></div>
      <div>${esc(lang.signature)}: ____________________</div>
      <div style="margin-top:4px">${esc(lang.seal)}</div>
    </div>
  </div>
</div>

<script>
  window.addEventListener('load', () => {
    setTimeout(() => {
      window.print();
    }, 500);
  });
</script>
</body>
</html>`;
}

function renderHourlyChart(hourly) {
  // Focus on 24 hours with visual bars
  const maxDwell = Math.max(...hourly.map(h => (h.workstation_dwell_s || 0) + (h.break_dwell_s || 0)), 60);

  return `
    <div style="display:flex;align-items:flex-end;gap:6px;height:140px;padding:10px 0 20px;border-bottom:1px solid var(--border);overflow-x:auto">
      ${hourly.map(h => {
        const wsH = ((h.workstation_dwell_s || 0) / maxDwell) * 100;
        const brkH = ((h.break_dwell_s || 0) / maxDwell) * 100;
        const totalMin = Math.round(((h.workstation_dwell_s || 0) + (h.break_dwell_s || 0)) / 60);
        return `
          <div style="flex:1;min-width:24px;display:flex;flex-direction:column;align-items:center;height:100%;justify-content:flex-end;position:relative" title="${h.label}: ${totalMin} min (WS: ${Math.round((h.workstation_dwell_s || 0)/60)}m, Break: ${Math.round((h.break_dwell_s || 0)/60)}m)">
            <div style="width:100%;max-width:18px;display:flex;flex-direction:column;justify-content:flex-end;border-radius:3px 3px 0 0;overflow:hidden;background:var(--surface-2);height:100%">
              <div style="height:${brkH}%;background:#52c41a;width:100%"></div>
              <div style="height:${wsH}%;background:#1890ff;width:100%"></div>
            </div>
            <span style="font-size:10px;font-family:var(--font-mono);margin-top:6px;color:var(--text-3)">${h.hour % 2 === 0 ? h.label.split(':')[0] : ''}</span>
          </div>
        `;
      }).join('')}
    </div>
  `;
}
