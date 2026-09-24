// Login: posts credentials once, shows server messages, never stores anything client-side.
import {startTranslation, languagePicker, setLang, t} from './i18n.js';
const $ = s => document.querySelector(s);
$('#lang-slot').innerHTML = languagePicker('lang-login');
$('#lang-login').addEventListener('change', e => setLang(e.target.value));
startTranslation();
const f = $('#f'), go = $('#go'), err = $('#err'), errT = $('#err-t'), u = $('#login-user'), p = $('#login-pass');

function showError(msg) {
  errT.textContent = msg;
  err.hidden = false;
}

$('#toggle').addEventListener('click', e => {
  const show = p.type === 'password';
  p.type = show ? 'text' : 'password';
  const b = e.currentTarget;
  b.setAttribute('aria-pressed', String(show));
  b.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
  b.querySelector('use').setAttribute('href', `/static/img/icons.svg#${show ? 'i-eye-off' : 'i-eye'}`);
  p.focus();
});

f.addEventListener('submit', async e => {
  e.preventDefault();
  err.hidden = true;
  u.removeAttribute('aria-invalid'); p.removeAttribute('aria-invalid');
  if (!u.value.trim() || !p.value) {
    if (!u.value.trim()) u.setAttribute('aria-invalid', 'true');
    if (!p.value) p.setAttribute('aria-invalid', 'true');
    showError('Enter your username and password.');
    (u.value.trim() ? p : u).focus();
    return;
  }
  go.disabled = true;
  go.innerHTML = `<span class="spin" aria-hidden="true"></span>${t('Signing in…')}`;
  try {
    const r = await fetch('/api/auth/login', {
      method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({username: u.value.trim(), password: p.value}),
    });
    if (r.ok) {
      const next = new URLSearchParams(location.search).get('next') || '';
      location.replace('/' + (next.startsWith('#/') ? next : ''));   // only in-app routes, never external URLs
      return;
    }
    const j = await r.json().catch(() => ({}));
    showError(j.detail || (r.status === 429 ? 'Too many attempts. Try again later.' : 'Sign-in failed.'));
    if (r.status === 401) { p.value = ''; p.setAttribute('aria-invalid', 'true'); p.focus(); }
  } catch {
    showError('Cannot reach the server. Check the connection and try again.');
  } finally {
    go.disabled = false;
    go.textContent = t('Sign in');
  }
});
