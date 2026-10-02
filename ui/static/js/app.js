// Application shell: session, navigation, router, header status, clock, account menu.
import {$, $$, api, esc, icon, live, loadSession, logout, session, toast} from './core.js';
import {startTranslation, languagePicker, setLang} from './i18n.js';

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

// ------------------------------------------------------------------ router
const BUILD_V = new URL(import.meta.url).searchParams.get('v') || Date.now();
const ROUTES = {
  live: {title: 'Live', load: () => import(`./live.js?v=${BUILD_V}`)},
  incidents: {title: 'Incidents', load: () => import(`./incidents.js?v=${BUILD_V}`)},
  twin: {title: 'Digital twin', load: () => import(`./twin.js?v=${BUILD_V}`)},
  workspaces: {title: 'Workspaces', load: () => import(`./workspaces.js?v=${BUILD_V}`)},
  zones: {title: 'Zones', load: () => import(`./zones_view.js?v=${BUILD_V}`)},
  shifts: {title: 'Shifts', load: () => import(`./shifts_view.js?v=${BUILD_V}`)},
  assistant: {title: 'Assistant', load: () => import(`./assistant.js?v=${BUILD_V}`)},
  system: {title: 'System', load: () => import(`./system.js?v=${BUILD_V}`)},
  settings: {title: 'Settings', load: () => import(`./settings.js?v=${BUILD_V}`)},
};
let current = null;
let assistantOn = false;

async function route() {
  const [name, ...rest] = (location.hash.replace(/^#\/?/, '').split('?')[0] || 'live').split('/');
  let key = ROUTES[name] ? name : 'live';
  if (key === 'settings' && session.role !== 'superadmin') { history.replaceState(null, '', '#/live'); key = 'live'; }
  if (key === 'assistant' && !assistantOn) { history.replaceState(null, '', '#/live'); key = 'live'; }
  const r = ROUTES[key];
  $$('#nav a').forEach(a => a.dataset.route === key ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
  $('#title').textContent = r.title;
  document.title = `${r.title} · Numenor`;
  $('#shell').classList.remove('nav-open');
  $('#menu').setAttribute('aria-expanded', 'false');
  if (current && current.name === key && current.mod.update) { current.mod.update(rest); return; }
  if (current && current.mod.unmount) current.mod.unmount();
  const view = $('#view');
  view.innerHTML = '';
  const mod = await r.load();
  current = {name: key, mod};
  await mod.mount(view, rest);
  view.focus({preventScroll: true});
}

// ------------------------------------------------------------------ shell chrome
function initShell() {
  const shell = $('#shell');
  const col = $('#collapse');
  const setCollapsed = c => {
    shell.classList.toggle('collapsed', c);
    col.setAttribute('aria-expanded', String(!c));
    col.setAttribute('aria-label', c ? 'Expand sidebar' : 'Collapse sidebar');
    try { localStorage.setItem('nm.sidebar', c ? '1' : '0'); } catch {}
  };
  let saved = false;
  try { saved = localStorage.getItem('nm.sidebar') === '1'; } catch {}
  setCollapsed(saved);
  col.addEventListener('click', () => setCollapsed(!shell.classList.contains('collapsed')));
  $('#menu').addEventListener('click', () => {
    const open = !shell.classList.contains('nav-open');
    shell.classList.toggle('nav-open', open);
    $('#menu').setAttribute('aria-expanded', String(open));
    if (open) $('#nav a').focus();
  });
  shell.addEventListener('click', e => {
    if (shell.classList.contains('nav-open') && !e.target.closest('.side') && !e.target.closest('#menu')) shell.classList.remove('nav-open');
  });

  // account menu
  const btn = $('#acct'), menu = $('#acct-menu');
  const close = () => { menu.hidden = true; btn.setAttribute('aria-expanded', 'false'); };
  btn.addEventListener('click', () => {
    const open = menu.hidden;
    menu.hidden = !open; btn.setAttribute('aria-expanded', String(open));
    if (open) menu.querySelector('[role=menuitem]:not([hidden])').focus();
  });
  document.addEventListener('click', e => { if (!e.target.closest('.acct')) close(); });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') { if (!menu.hidden) { close(); btn.focus(); } shell.classList.remove('nav-open'); }
  });
  $('#logout').addEventListener('click', logout);
  $('#status-sum').addEventListener('click', () => { location.hash = '#/system'; });

  // clock
  const clock = $('#clock');
  const tick = () => { clock.textContent = new Date().toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', hour12: false}); };
  tick(); setInterval(tick, 5000);

  // header status
  health.on(h => {
    const el = $('#status-sum');
    const s = h.error ? {cls: 'danger', ic: 'offline', text: 'Server unreachable', detail: []} : summarize(h.data);
    el.className = `status-sum ${s.cls}`;
    el.innerHTML = `${icon(s.ic, 'sm')}<span class="status-label">${esc(s.text)}</span>`;
    el.title = s.detail.length ? s.detail.map(d => d[1]).join('\n') : s.text;
    el.setAttribute('aria-label', `System status: ${s.text}. Open system page.`);
    const active = h.data ? h.data.episodes.active : 0;
    const b = $('#nav-active');
    b.hidden = !active; b.textContent = active;
    b.setAttribute('aria-label', `${active} active incident${active === 1 ? '' : 's'}`);
  });
}

async function main() {
  try { await loadSession(); } catch { return; }            // 401 already redirected to /login
  $('#avatar').textContent = session.user.slice(0, 2);
  $('#uname').textContent = session.user;
  $('#who-name').textContent = session.user;
  $('#who-role').textContent = {superadmin: 'Super administrator', admin: 'Administrator'}[session.role] || 'Viewer';
  $('#tools-link').hidden = session.role !== 'superadmin';
  $('#nav a[data-route=settings]').hidden = session.role !== 'superadmin';
  try { assistantOn = !!(await api('/api/assistant/meta')).enabled; } catch { assistantOn = false; }
  $('#nav a[data-route=assistant]').hidden = !assistantOn;
  $('#lang-slot').innerHTML = languagePicker('lang-menu');
  $('#lang-menu').addEventListener('change', e => setLang(e.target.value));
  startTranslation();
  initShell();
  live.connect();
  health.poll(); setInterval(() => health.poll(), 5000);
  window.addEventListener('hashchange', () => route().catch(e => toast(e.message, 'err')));
  document.addEventListener('visibilitychange', () => { if (!document.hidden) health.poll(); });
  await route();
}
main();
