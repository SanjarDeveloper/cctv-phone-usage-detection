// Shared plumbing: API client (cookie session + CSRF), live metadata socket, small UI helpers.
import {current as lang} from './i18n.js';
export const $ = (s, el = document) => el.querySelector(s);
const LOCALE = {en: undefined, ru: 'ru-RU', uz: 'uz-Latn-UZ'};
const UNITS = {en: ['s', 'min', 'h', 'just now', 'ago'], ru: ['с', 'мин', 'ч', 'только что', 'назад'],
               uz: ['s', 'daq', 'soat', 'hozirgina', 'oldin']};
export const $$ = (s, el = document) => [...el.querySelectorAll(s)];
export const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
export const icon = (id, cls = '') => `<svg class="icon ${cls}" aria-hidden="true"><use href="/static/img/icons.svg#i-${id}"/></svg>`;

// ------------------------------------------------------------------ session + API
export const session = {user: null, role: null, csrf: null};

export class ApiError extends Error {
  constructor(status, msg) { super(msg); this.status = status; }
}

function toLogin() {
  const next = location.hash && location.hash !== '#/live' ? `?next=${encodeURIComponent(location.hash)}` : '';
  location.replace('/login' + next);
}

export async function api(url, {method = 'GET', body, raw = false, headers = {}} = {}) {
  const h = {...headers};
  if (method !== 'GET') h['X-CSRF-Token'] = session.csrf || '';
  if (body !== undefined && !(typeof body === 'string')) { h['Content-Type'] = 'application/json'; body = JSON.stringify(body); }
  let r;
  try {
    r = await fetch(url, {method, body, headers: h, credentials: 'same-origin', cache: 'no-store'});
  } catch {
    throw new ApiError(0, 'Cannot reach the server.');
  }
  if (r.status === 401) { toLogin(); throw new ApiError(401, 'Your session has ended. Please sign in again.'); }
  if (!r.ok) {
    const j = await r.json().catch(() => ({}));
    throw new ApiError(r.status, typeof j.detail === 'string' ? j.detail : `Request failed (${r.status}).`);
  }
  return raw ? r : r.json();
}

export async function loadSession() {
  const me = await api('/api/auth/me');
  Object.assign(session, {user: me.username, role: me.role, csrf: me.csrf});
  return me;
}

export async function logout() {
  try { await api('/api/auth/logout', {method: 'POST'}); } catch {}
  location.replace('/login');
}

// ------------------------------------------------------------------ live metadata (one socket, many listeners)
export const live = {
  listeners: new Set(), state: 'connecting', lastMsg: 0, _ws: null, _retry: 0,
  on(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); },
  emit(msg) { for (const fn of this.listeners) { try { fn(msg); } catch (e) { console.error(e); } } },
  setState(s) { if (s !== this.state) { this.state = s; this.emit({type: 'socket', state: s}); } },
  connect() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';          // never ws:// from an https page
    const ws = this._ws = new WebSocket(`${proto}://${location.host}/ws`);
    this.setState(this._retry ? 'reconnecting' : 'connecting');
    ws.onopen = () => { this._retry = 0; this.setState('open'); };
    ws.onmessage = m => { this.lastMsg = Date.now(); let d; try { d = JSON.parse(m.data); } catch { return; } this.emit(d); };
    ws.onclose = ev => {
      if (ev.code === 4401) { toLogin(); return; }                        // session ended / revoked
      this.setState('reconnecting');
      const wait = Math.min(15000, 800 * 2 ** this._retry++) + Math.random() * 400;
      setTimeout(() => this.connect(), wait);
    };
  },
};

// ------------------------------------------------------------------ UI helpers
export function toast(msg, kind = 'ok', ms = 4000) {
  const box = $('#toasts'); if (!box) return;
  const t = document.createElement('div');
  t.className = `toast ${kind}`; t.setAttribute('role', kind === 'err' ? 'alert' : 'status');
  t.innerHTML = `${icon(kind === 'ok' ? 'check-circle' : kind === 'warn' ? 'warn' : 'alert')}<div>${esc(msg)}</div>`;
  box.appendChild(t);
  setTimeout(() => t.remove(), ms);
}

/** Accessible confirmation dialog. opts: {title, body (html), confirm, danger, typed} -> Promise<bool> */
export function confirmDialog({title, body = '', confirm = 'Confirm', danger = false, typed = ''}) {
  return new Promise(resolve => {
    const d = document.createElement('dialog');
    d.className = 'modal';
    d.setAttribute('aria-labelledby', 'dlg-t');
    d.innerHTML = `<form method="dialog">
      <div class="modal-b"><h2 id="dlg-t">${esc(title)}</h2><div class="muted" style="font-size:13px">${body}</div>
      ${typed ? `<div class="field"><label for="dlg-in">Type <b class="mono">${esc(typed)}</b> to confirm</label>
        <input class="input" id="dlg-in" autocomplete="off" spellcheck="false"></div>` : ''}</div>
      <div class="modal-f"><button class="btn" value="cancel">Cancel</button>
        <button class="btn ${danger ? 'danger' : 'primary'}" value="ok" id="dlg-ok" ${typed ? 'disabled' : ''}>${esc(confirm)}</button></div>
    </form>`;
    document.body.appendChild(d);
    const inp = d.querySelector('#dlg-in');
    if (inp) inp.addEventListener('input', () => { d.querySelector('#dlg-ok').disabled = inp.value !== typed; });
    d.addEventListener('close', () => { resolve(d.returnValue === 'ok'); d.remove(); });
    d.showModal();
    (inp || d.querySelector('[value=cancel]')).focus();
  });
}

// ------------------------------------------------------------------ formatting
export const fmtTime = t => new Date(t * 1000).toLocaleTimeString(LOCALE[lang()], {hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false});
export const fmtDate = t => new Date(t * 1000).toLocaleDateString(LOCALE[lang()], {day: '2-digit', month: 'short', year: 'numeric'});
export const fmtDateTime = t => `${fmtDate(t)}, ${fmtTime(t)}`;
export function fmtDur(s) {
  if (s == null) return '—';
  const [us, um] = UNITS[lang()];
  const n = v => v.toLocaleString(LOCALE[lang()]);
  if (s < 60) return `${n(+s.toFixed(s < 10 ? 1 : 0))} ${us}`;
  const m = Math.floor(s / 60), r = Math.round(s % 60);
  return `${m} ${um} ${r} ${us}`;
}
export function ago(t) {
  const s = Math.max(0, Date.now() / 1000 - t), [, um, uh, just, agoW] = UNITS[lang()];
  if (s < 60) return just;
  if (s < 3600) return `${Math.floor(s / 60)} ${um} ${agoW}`;
  if (s < 86400) return `${Math.floor(s / 3600)} ${uh} ${agoW}`;
  return fmtDate(t);
}

// status vocabulary shared by all screens: icon + word, colour only reinforces
export const REVIEW = {
  correct: ['ok', 'check-circle', 'Confirmed'],
  false_alarm: ['', 'x-circle', 'False alarm'],
  excused: ['warn', 'shield-check', 'Excused'],
  null: ['', 'clock', 'Not reviewed'],
};
export const DELIVERY = {
  delivered: ['ok', 'send', 'Delivered'],
  partial: ['warn', 'warn', 'Partly delivered'],
  pending: ['warn', 'clock', 'Sending'],
  failed: ['danger', 'x-circle', 'Failed'],
  suppressed: ['warn', 'alert', 'Suppressed (limit)'],
  not_sent: ['', 'eye-off', 'Not sent'],
};
export const pill = ([cls, ic, text]) => `<span class="pill ${cls}">${icon(ic)}${esc(text)}</span>`;
