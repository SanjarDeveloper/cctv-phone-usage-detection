// Numenor Assistant: private conversations, suggested reports, answer cards.
// Safety: everything that comes from the server (answers, camera and person names, the user's own
// question) is rendered with textContent / DOM nodes - never innerHTML. Answers are already localized
// by the server (translate="no" keeps the page translator away from them). No numbers are shown
// before the report has finished: while waiting there is only a progress line.
import {$, api, esc, icon, session, toast, confirmDialog, ago} from './core.js';
import {current as lang, t} from './i18n.js';

let root = null, meta = null, convId = null, busy = null, lastAsk = null;
// `view` changes whenever the visible thread changes (open / new / delete / unmount). An in-flight
// answer is rendered only if the thread it was asked in is still the one on screen; otherwise it is
// simply saved server-side in ITS OWN conversation and appears when that conversation is opened.
let view = 0;

const el = (tag, attrs = {}, ...kids) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'class') n.className = v;
    else if (k === 'text') n.textContent = v;
    else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat()) if (c != null) n.append(c.nodeType ? c : document.createTextNode(String(c)));
  return n;
};
const ico = (id, cls = 'sm') => { const s = document.createElement('span'); s.innerHTML = icon(id, cls); return s.firstChild; };

const PROGRESS = {report: 'Checking the recorded incidents…', usage_today: 'Checking today’s incidents…',
                  understanding: 'Understanding your question…', retrieving: 'Retrieving reports…', preparing: 'Preparing the answer…'};

export async function mount(el0) {
  view++;
  root = el0;
  const view_ = el0;
  view_.innerHTML = `<div class="skeleton" style="height:320px"></div>`;
  try { meta = await api('/api/assistant/meta'); }
  catch (e) { view_.innerHTML = `<div class="panel empty">${icon('alert')}<b>Could not load the Assistant</b><span>${esc(e.message)}</span></div>`; return; }
  if (!meta.enabled) {
    view_.innerHTML = `<div class="panel empty">${icon('lock')}<b>The Assistant is not available for your role</b>
      <span>Ask a super administrator for access.</span></div>`;
    return;
  }
  view_.innerHTML = `
    <div class="asst" id="asst">
      <aside class="asst-hist panel" id="hist" aria-label="Conversations">
        <div class="panel-h"><h2>Conversations</h2><div class="spacer"></div>
          <button class="btn sm primary" id="new-conv">${icon('plus', 'sm')}New</button></div>
        <ul class="asst-list" id="conv-list" role="list"></ul>
        <p class="note asst-private">${icon('lock', 'sm')}Conversations are private to your account and deleted after 90 days.</p>
      </aside>
      <section class="asst-main panel" aria-label="Assistant">
        <div class="panel-h asst-top">
          <button class="btn sm ghost asst-hist-toggle" id="hist-toggle" aria-controls="hist" aria-expanded="false" aria-label="History">${icon('history', 'sm')}<span class="lbl">History</span></button>
          <span id="interp"></span>
          <div class="spacer"></div>
          ${meta.can_manage_people ? `<button class="btn sm" id="people-btn" aria-label="People">${icon('people', 'sm')}<span class="lbl">People</span></button>` : ''}
        </div>
        <div class="asst-thread" id="thread" aria-live="polite" aria-relevant="additions"></div>
        <form class="asst-compose" id="compose" autocomplete="off">
          <label class="sr-only" for="q">Ask about phone-usage incidents</label>
          <textarea class="input" id="q" rows="1" maxlength="${meta.max_question || 500}"
            placeholder="${session.role === 'superadmin' ? 'Ask a question, or e.g. “turn off phone detection”…' : 'Ask about phone use, incidents or monitoring…'}"></textarea>
          <div class="asst-compose-row">
            <span class="faint" id="q-count" style="font-size:12px"></span><div style="flex:1"></div>
            <button class="btn sm" type="button" id="cancel" hidden>${icon('stop', 'sm')}Cancel</button>
            <button class="btn primary sm" type="submit" id="send">${icon('send', 'sm')}Ask</button>
          </div>
        </form>
      </section>
    </div>`;
  const it = meta.interpreter;
  const interp = $('#interp', view_);
  interp.append(it.ai
    ? el('span', {class: 'pill accent', title: t('Questions are understood by a local AI model running on this server; all numbers come from Numenor reports.')},
         ico('shield-check'), t('Local AI'))
    : el('span', {class: 'pill', title: t(it.provider_unconfigured
        ? 'An AI interpreter is configured but not approved or not reachable, so questions are matched with simple rules; all numbers come from Numenor reports.'
        : 'No language model is configured. Questions are matched with simple rules; all numbers come from Numenor reports.')},
         ico('info'), t('Basic question matching (no AI model)')));
  $('#new-conv', view_).addEventListener('click', () => newConversation());
  $('#hist-toggle', view_).addEventListener('click', e => {
    const open = $('#asst', view_).classList.toggle('hist-open');
    e.currentTarget.setAttribute('aria-expanded', String(open));
  });
  if ($('#people-btn', view_)) $('#people-btn', view_).addEventListener('click', peopleDialog);
  const q = $('#q', view_);
  const count = () => { $('#q-count', view_).textContent = q.value.length > 400 ? `${q.value.length}/${meta.max_question || 500}` : ''; };
  q.addEventListener('input', () => { count(); q.style.height = 'auto'; q.style.height = Math.min(160, q.scrollHeight) + 'px'; });
  q.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); $('#compose', view_).requestSubmit(); } });
  $('#compose', view_).addEventListener('submit', e => {
    e.preventDefault();
    const text = q.value.trim();
    if (!text || busy) return;
    q.value = ''; count(); q.style.height = 'auto';
    send({question: text});
  });
  $('#cancel', view_).addEventListener('click', cancel);
  await loadList();
  const first = $('#conv-list li button', view_);
  if (first) await open(first.dataset.id); else showEmpty();
}

export function unmount() { view++; if (busy) cancel(); root = null; }

// ------------------------------------------------------------------ conversations
async function loadList() {
  const ul = $('#conv-list', root);
  let r;
  try { r = await api('/api/assistant/conversations'); } catch (e) { toast(e.message, 'err'); return; }
  ul.replaceChildren(...r.items.map(c => el('li', {},
    el('button', {class: 'asst-conv' + (c.id === convId ? ' on' : ''), 'data-id': c.id, 'aria-current': c.id === convId ? 'true' : null,
                  onclick: () => open(c.id)},
      el('span', {class: 'asst-conv-t', translate: 'no', text: c.title || t('New conversation')}),
      el('span', {class: 'faint', style: 'font-size:12px', text: ago(c.updated_at)})),
    el('button', {class: 'btn ghost icon-only sm', 'aria-label': t('Delete conversation'), title: t('Delete conversation'),
                  onclick: () => remove(c.id)}, ico('trash')))));
  if (!r.items.length) ul.replaceChildren(el('li', {class: 'faint', style: 'padding:12px 16px;font-size:13px', text: t('No conversations yet.')}));
}

async function newConversation() {
  view++;
  convId = null;
  showEmpty();
  $('#q', root).focus();
  $('#asst', root).classList.remove('hist-open');
}

async function ensureConversation() {
  if (convId) return convId;
  const c = await api('/api/assistant/conversations', {method: 'POST'});
  convId = c.id;
  return convId;
}

async function open(id) {
  const my = ++view;
  convId = id;
  $('#asst', root).classList.remove('hist-open');
  const th = $('#thread', root);
  th.replaceChildren(el('div', {class: 'skeleton', style: 'height:120px'}));
  let c;
  try { c = await api(`/api/assistant/conversations/${encodeURIComponent(id)}?lang=${lang()}`); }
  catch (e) { if (my === view && root) { toast(e.message, 'err'); convId = null; showEmpty(); } return; }
  if (my !== view || !root) return;                 // the user moved on while history was loading
  th.replaceChildren();
  for (const m of c.messages) th.append(m.role === 'user' ? userBubble(m.text) : answerCard(m.answer));
  const offers = [...th.querySelectorAll('.asst-followup')];
  const lastCard = th.lastElementChild;
  offers.forEach(x => { if (!lastCard || !lastCard.contains(x)) x.remove(); });   // only the latest offer is live
  if (!c.messages.length) showEmpty();
  th.scrollTop = th.scrollHeight;
  loadList();
}

async function remove(id) {
  if (!await confirmDialog({title: t('Delete this conversation?'), body: esc(t('Its questions and answers are removed. This cannot be undone.')),
                            confirm: t('Delete'), danger: true})) return;
  try { await api(`/api/assistant/conversations/${encodeURIComponent(id)}`, {method: 'DELETE'}); }
  catch (e) { toast(e.message, 'err'); return; }
  if (id === convId) { view++; convId = null; if (root) showEmpty(); }
  loadList();
}

function showEmpty() {
  const th = $('#thread', root);
  const L = lang();
  th.replaceChildren(el('div', {class: 'asst-empty'},
    el('div', {class: 'asst-empty-h'}, ico('chat', ''), el('h2', {text: t('Ask about recorded phone use')})),
    el('p', {class: 'muted', text: t('Answers use Numenor’s recorded incidents only. Every number is calculated by Numenor, with its period, cameras and limitations shown.')}),
    session.role === 'superadmin' ? el('p', {class: 'muted', text: t('Administrators can also switch services, e.g. “turn off phone detection”, “turn on danger zone notifications in Telegram”, “hide the sleep overlay”, “status of services”. Nothing changes until you press Confirm.')}) : '',
    el('ul', {class: 'asst-sugg', 'aria-label': t('Suggested questions')},
      meta.suggestions.map(k => el('li', {}, el('button', {class: 'asst-chip', type: 'button', translate: 'no',
                                              onclick: () => send({suggestion: k, text: meta.suggestion_text[k][L]})},
        meta.suggestion_text[k][L] || meta.suggestion_text[k].en)))),
    el('p', {class: 'faint', style: 'font-size:12px', text: t('Suggested questions run a fixed report directly, without AI interpretation.')})));
}

// ------------------------------------------------------------------ asking
async function send({question, suggestion, text, display}) {
  if (busy) return;
  const th = $('#thread', root);
  if (th.querySelector('.asst-empty')) th.replaceChildren();
  th.querySelectorAll('.asst-followup').forEach(x => x.remove());   // only the LATEST offer can be answered
  th.append(userBubble(display || question || text));
  const rid = Math.random().toString(36).slice(2, 12);
  const prog = el('div', {class: 'asst-progress', role: 'status'}, el('span', {class: 'spin'}),
                  el('span', {text: t(suggestion === 'usage_today' ? PROGRESS.usage_today : PROGRESS.report)}));
  th.append(prog);
  th.scrollTop = th.scrollHeight;
  lastAsk = {question, suggestion, text, display};
  let my = view;
  busy = {rid, ctrl: new AbortController()};
  const progLabel = prog.lastChild;
  const poll = setInterval(async () => {
    try {
      const r = await api(`/api/assistant/progress/${rid}`);
      if (r.stage && PROGRESS[r.stage] && busy && busy.rid === rid) progLabel.textContent = t(PROGRESS[r.stage]);
    } catch { /* progress is cosmetic */ }
  }, 700);
  setBusy(true);
  let ans;
  try {
    const cid = await ensureConversation();
    const r = await fetch('/api/assistant/ask', {method: 'POST', credentials: 'same-origin', signal: busy.ctrl.signal,
      headers: {'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf || ''},
      body: JSON.stringify({conversation: cid, question: question || null, suggestion: suggestion || null, lang: lang(), request_id: rid})});
    if (r.status === 401) { location.replace('/login'); return; }
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      throw new Error(typeof j.detail === 'string' ? j.detail : `Request failed (${r.status}).`);
    }
    ans = await r.json();
  } catch (e) {
    clearInterval(poll);
    prog.remove();
    if (root && my === view) {
      if (e.name === 'AbortError') th.append(errorCard(t('Cancelled.'), false));
      else th.append(errorCard(e.message, true));
    }
    finish(); return;
  }
  clearInterval(poll);
  prog.remove();
  if (!root || my !== view) { finish(); if (root) loadList(); return; }   // answer belongs to a thread no longer shown
  const card = answerCard(ans);
  th.append(card);
  card.scrollIntoView({block: 'start', behavior: 'smooth'});
  finish();
  loadList();
}

function finish() { busy = null; setBusy(false); if (root && $('#q', root)) $('#q', root).focus(); }

function setBusy(on) {
  if (!root) return;
  $('#send', root).disabled = on;
  $('#cancel', root).hidden = !on;
  root.querySelectorAll('.asst-chip').forEach(b => { b.disabled = on; });
}

async function cancel() {
  if (!busy) return;
  const {rid, ctrl} = busy;
  try { await api(`/api/assistant/cancel/${rid}`, {method: 'POST'}); } catch {}
  ctrl.abort();
}

// ------------------------------------------------------------------ rendering (text only)
function userBubble(text) {
  return el('div', {class: 'asst-q', translate: 'no'}, el('p', {text}));
}

function errorCard(msg, retry) {
  return el('div', {class: 'asst-a asst-err', role: 'alert'},
    el('p', {}, ico('alert'), ' ', el('span', {text: msg})),
    retry && lastAsk ? el('button', {class: 'btn sm', type: 'button', onclick: e => { e.currentTarget.closest('.asst-err').remove(); send(lastAsk); }},
      ico('refresh'), t('Try again')) : null);
}

function suggestionButtons(s) {
  // validated suggested reports (keys the server knows); the text is the server's localized question
  return el('div', {class: 'asst-sugg'},
    s.suggestions_label ? el('span', {class: 'faint', text: s.suggestions_label}) : '',
    (s.suggestions || []).map(x => el('button', {class: 'asst-chip', type: 'button',
      onclick: () => send({suggestion: x.key, text: x.text})}, x.text)));
}

// service switch proposed by the server (admins only): nothing changes until Confirm
const CTL = {ru: {Confirm: 'Подтвердить', Cancel: 'Отмена', Done: 'Готово', 'Applying…': 'Применяю…',
  'Cancelled - nothing changed.': 'Отменено — ничего не изменено.', 'This request expired - ask again.': 'Запрос устарел — спросите ещё раз.',
  'Not applied': 'Не применено', 'restart needed': 'нужен перезапуск'},
  uz: {Confirm: 'Tasdiqlash', Cancel: 'Bekor qilish', Done: 'Bajarildi', 'Applying…': 'Qo'llanmoqda…',
  'Cancelled - nothing changed.': 'Bekor qilindi — hech narsa o'zgarmadi.', 'This request expired - ask again.': 'So'rov eskirgan — qayta so'rang.',
  'Not applied': 'Qo'llanmadi', 'restart needed': 'qayta ishga tushirish kerak'}};
function controlBox(c, lg) {
  const tt = k => (CTL[lg && lg.response] || {})[k] || t(k);
  const box = el('div', {class: 'asst-control', role: 'group', 'aria-label': t('Confirm change')});
  box.append(el('ul', {class: 'asst-control-items'}, c.items.map(x => el('li', {text: x}))));
  const status = el('span', {class: 'faint asst-control-status', role: 'status'});
  const act = async confirm => {
    yes.disabled = no.disabled = true; status.textContent = confirm ? tt('Applying…') : '';
    try {
      const r = await api(`/api/assistant/control/${encodeURIComponent(c.token)}`, {method: 'POST', body: {confirm}});
      if (r.cancelled) { status.textContent = tt('Cancelled - nothing changed.'); return; }
      for (const [k, v] of Object.entries((r.client && r.client.overlay) || {})) {
        try { localStorage.setItem('nm.live.ov.' + k, v ? '1' : '0'); } catch {}
      }
      status.textContent = `${tt('Done')}: ${r.applied.join('; ')}${r.restart_needed ? ' · ' + tt('restart needed') : ''}`;
      status.classList.remove('faint'); status.style.color = 'var(--ok)';
    } catch (e) {
      status.textContent = e.status === 410 ? tt('This request expired - ask again.') : `${tt('Not applied')}: ${e.message}`;
      status.style.color = 'var(--err, #ff4d4f)';
    }
  };
  const yes = el('button', {class: 'btn sm primary', type: 'button', onclick: () => act(true)}, tt('Confirm'));
  const no = el('button', {class: 'btn sm ghost', type: 'button', onclick: () => act(false)}, tt('Cancel'));
  box.append(el('div', {class: 'asst-control-actions'}, yes, no, status));
  return box;
}

function answerCard(a) {
  if (!a) return el('div');
  const kindCls = {out_of_scope: 'scope', clarify: 'clarify', error: 'asst-err', metric_help: 'help',
                   withheld: 'withheld', incomplete: 'asst-err', busy: 'asst-err', denied: 'withheld',
                   greeting: 'help', capabilities: 'help', general: 'help', thanks: 'help', reset: 'help',
                   language: 'help'}[a.kind] || '';
  // the SERVER decided the response language of this answer (per message); never re-translated by the client
  const rl = a.lang && a.lang.response;
  const card = el('article', {class: `asst-a ${kindCls}`, translate: 'no',
                              lang: rl ? (rl === 'uz' && a.lang.script === 'cyrl' ? 'uz-Cyrl' : rl) : ''});
  const head = el('div', {class: 'asst-a-h'});
  if (a.kind === 'clarify') head.append(ico('info'));
  if (a.kind === 'out_of_scope') head.append(ico('eye-off'));
  if (a.kind === 'error' || a.kind === 'incomplete') head.append(ico('alert'));
  if (a.kind === 'withheld' || a.kind === 'denied') head.append(ico('lock'));
  if (a.kind === 'busy') head.append(ico('clock'));
  const primaryReply = a.reply && a.primary === 'reply';
  if (a.capabilities) {
    // a mixed question: the help part (server text) first, then the data answer
    card.append(el('p', {class: 'asst-reply', text: a.capabilities.text}));
    card.append(suggestionButtons(a.capabilities));
  }
  if (primaryReply) {
    // ONE primary answer: the reply is made of server-written claims that already contain every headline,
    // so the headline is not repeated; the heading is the short scope title (period · cameras)
    head.append(el('h3', {class: 'asst-title', text: a.title || ''}));
    card.append(head);
    card.append(el('p', {class: 'asst-reply', text: a.reply}));
  } else {
    if (a.reply) card.append(el('p', {class: 'asst-reply', text: a.reply}));
    head.append(el(a.reply ? 'h4' : 'h3', {text: a.headline || ''}));
    card.append(head);
  }
  if (a.kind === 'capabilities' && a.suggestions) card.append(suggestionButtons(a));
  if (a.followup && a.followup.key) {
    // the ONE supported follow-up the server offered; answering it runs the stored, re-authorised spec
    card.append(el('div', {class: 'asst-sugg asst-followup'}, el('button', {class: 'asst-chip', type: 'button',
      onclick: () => send({question: 'yes', display: a.followup.text})}, a.followup.text)));
  }
  if (a.reply_state === 'fallback') {
    card.append(el('p', {class: 'asst-note', translate: 'yes'}, ico('info'), ' ',
      t('The conversational reply could not be verified against the report, so the standard report is shown.')));
  }
  if (a.options && a.options.length) {
    card.append(el('div', {class: 'asst-sugg'}, a.options.map(o => el('button', {class: 'asst-chip', type: 'button',
      onclick: () => send({question: o})}, o))));
  }
  if (a.control && a.control.token) card.append(controlBox(a.control, a.lang));
  for (const n of a.notes || []) card.append(el('p', {class: 'asst-note', text: n}));
  for (const b of a.blocks || []) card.append(block(primaryReply && b.type === 'heading' && b.section
                                                    ? {...b, text: b.section} : b));
  const extra = [];
  for (const i of a.interpreted || []) {
    for (const x of i.excluded || []) extra.push(`${t('Excluded')}: ${x}`);
    for (const x of i.employees || []) extra.push(`${t('Person')}: ${x}`);
    for (const x of i.exclude_employees || []) extra.push(`${t('Excluded person')}: ${x}`);
  }
  const chips = [...(a.chips || []), ...extra.filter((x, k) => extra.indexOf(x) === k)];
  if (chips.length) card.append(el('div', {class: 'asst-chips'}, chips.map(c => el('span', {class: 'pill', text: c}))));
  const foot = el('div', {class: 'asst-foot'});
  if (a.partial) foot.append(el('span', {class: 'pill warn', title: a.as_of}, ico('clock'), el('span', {translate: 'yes', text: t('Period still running')})));
  if (a.as_of) foot.append(el('span', {class: 'faint', text: a.as_of}));
  if (a.interpreter) foot.append(el('span', {class: 'faint', translate: 'yes',
    text: a.interpreter.suggested || a.interpreter.name === 'followup' ? t('Suggested report')
      : a.interpreter.name === 'rerender' ? t('Previous result') : a.interpreter.ai ? t('Local AI') : t('Basic matching')}));
  const ev = a.evidence || {};
  if (ev.incident_ids && ev.incident_ids.length) {
    foot.append(el('div', {style: 'flex:1'}));
    foot.append(el('a', {class: 'btn sm', href: `#/incidents?ids=${ev.incident_ids.join(',')}`},
      ico('incidents'), el('span', {translate: 'yes', text: t('View incidents')}),
      el('span', {class: 'faint', text: ` ${ev.incident_ids.length}${ev.more ? '+' : ''}`})));
  }
  if (foot.childNodes.length) card.append(foot);
  if ((a.limitations && a.limitations.length) || (a.how && a.how.length)) {
    const det = el('details', {class: 'asst-how'});
    const sum = el('summary', {translate: 'yes'}, t('How this was calculated'),
      a.limitations && a.limitations.length ? el('span', {class: 'pill warn', style: 'margin-left:8px'},
        `${t('Limitations')}: ${a.limitations.length}`) : null);
    det.append(sum);
    if (a.limitations && a.limitations.length) det.append(el('ul', {class: 'asst-lim'}, a.limitations.map(x => el('li', {text: x}))));
    if (a.how && a.how.length) det.append(el('ul', {}, a.how.map(x => el('li', {text: x}))));
    card.append(det);
  }
  return card;
}

function block(b) {
  if (b.type === 'metrics') {
    return el('dl', {class: 'asst-metrics'}, b.items.map(i => el('div', {}, el('dt', {text: i.label}), el('dd', {text: i.value}))));
  }
  if (b.type === 'table') {
    const wrap = el('div', {class: 'table-wrap asst-table'});
    const tb = el('tbody');
    b.rows.forEach((row, ix) => {
      const id = b.row_links && b.row_links[ix];
      const tr = el('tr', id ? {tabindex: '0', class: 'link', onclick: () => { location.hash = `#/incidents/${id}`; },
                               onkeydown: e => { if (e.key === 'Enter') location.hash = `#/incidents/${id}`; }} : {style: 'cursor:default'},
        row.map(c => el('td', {text: c})));
      tb.append(tr);
    });
    wrap.append(el('table', {class: 'table'}, el('thead', {}, el('tr', {}, b.columns.map(c => el('th', {scope: 'col', text: c})))), tb));
    return wrap;
  }
  if (b.type === 'bars') {
    const max = Math.max(0, ...b.items.map(i => i.value || 0)) || 1;
    const nonzero = b.items.filter(i => i.value > 0);
    const items = b.items.length > 12 ? b.items.filter(i => i.value > 0 || b.items.length <= 12) : b.items;
    if (!nonzero.length) return el('div');
    return el('div', {class: 'asst-bars', role: 'img', 'aria-label': items.map(i => `${i.label}: ${i.display}`).join(', ')},
      items.map(i => el('div', {class: 'asst-bar'}, el('span', {class: 'asst-bar-l', text: i.label}),
        el('span', {class: 'asst-bar-t'}, el('span', {class: 'asst-bar-f', style: `width:${Math.max(i.value > 0 ? 2 : 0, 100 * (i.value || 0) / max)}%`})),
        el('span', {class: 'asst-bar-v', text: i.display}))));
  }
  if (b.type === 'heading') {
    return el('h4', {class: 'asst-sub', text: b.text || ''});
  }
  if (b.type === 'incidents') {
    return el('p', {class: 'asst-ids'}, el('span', {class: 'faint', text: b.label + ': '}),
      b.ids.map((id, k) => [k ? ', ' : '', el('a', {href: `#/incidents/${id}`, text: `#${id}`})]));
  }
  return el('p', {text: b.text || ''});
}

// ------------------------------------------------------------------ people directory (outside chat)
async function peopleDialog() {
  const d = el('dialog', {class: 'modal', 'aria-labelledby': 'pp-t'});
  const list = el('ul', {class: 'asst-people'});
  const input = el('input', {class: 'input', id: 'pp-new', maxlength: '80', autocomplete: 'off', placeholder: t('Full name')});
  const err = el('p', {class: 'note', role: 'alert', hidden: true});
  const refresh = async () => {
    let r;
    try { r = await api('/api/people?include_inactive=true'); } catch (e) { err.hidden = false; err.textContent = e.message; return; }
    list.replaceChildren(...r.items.map(p => el('li', {class: p.active ? '' : 'inactive'},
      el('span', {translate: 'no', text: p.display_name}),
      p.active ? null : el('span', {class: 'pill', text: t('Inactive')}),
      el('div', {style: 'flex:1'}),
      el('button', {class: 'btn sm ghost', type: 'button', onclick: async () => {
        try { await api(`/api/people/${p.id}`, {method: 'PATCH', body: {active: !p.active}}); refresh(); }
        catch (e) { toast(e.message, 'err'); }
      }}, t(p.active ? 'Deactivate' : 'Reactivate')))));
    if (!r.items.length) list.replaceChildren(el('li', {class: 'faint', text: t('No people added yet.')}));
  };
  d.append(el('form', {method: 'dialog'},
    el('div', {class: 'modal-b'},
      el('h2', {id: 'pp-t', text: t('People')}),
      el('p', {class: 'muted', style: 'font-size:13px', text: t('People are only linked to an incident when someone reviews it and assigns them in the incident panel. Nothing is assigned automatically, and track numbers are never used as identities.')}),
      list,
      el('div', {class: 'field'}, el('label', {for: 'pp-new', text: t('Add a person')}),
        el('div', {style: 'display:flex;gap:8px'}, input,
          el('button', {class: 'btn primary', type: 'button', onclick: async () => {
            try { await api('/api/people', {method: 'POST', body: {display_name: input.value}}); input.value = ''; err.hidden = true; refresh(); }
            catch (e) { err.hidden = false; err.textContent = e.message; }
          }}, ico('plus'), t('Add')))),
      err),
    el('div', {class: 'modal-f'}, el('button', {class: 'btn', value: 'close', text: t('Close')}))));
  document.body.append(d);
  d.addEventListener('close', () => d.remove());
  d.showModal();
  input.focus();
  refresh();
}
