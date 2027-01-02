// Phoenix 2.0 — your own clients. Add a client and a brief, watch the agents write it,
// approve it, and copy the finished text out. Private: the server shows these details only
// to a request that carries the console token; the public office says "a private client".
import { $, el, toast, gateButtons } from './ui.js';

const tok = () => { try { return localStorage.getItem('ctok') || ''; } catch (e) { return ''; } };
const H = () => ({ 'Content-Type': 'application/json', 'X-Console-Token': tok() });
const box = el('section'); box.id = 'clients'; box.hidden = true; box.setAttribute('aria-label', 'Your clients');
document.body.appendChild(box);
const btn = $('clientsBtn');
let timer = 0, last = null;
const cache = new Map();                              // one DOM item per brief state, kept across refreshes

btn.addEventListener('click', () => (box.hidden ? open() : close()));
function open() { box.hidden = false; render(); refresh(); }
function close() { box.hidden = true; clearTimeout(timer); }

async function api(path, body) {
  const r = await fetch(path, body ? { method: 'POST', headers: H(), body: JSON.stringify(body) } : { headers: H(), cache: 'no-store' });
  const j = await r.json().catch(() => ({}));
  return { status: r.status, j };
}

async function refresh() {
  clearTimeout(timer);
  if (box.hidden) return;
  try { const { status, j } = await api('/api/v2/clients'); last = { status, j }; } catch (e) { last = { status: 0, j: {} }; }
  render(); badge();
  timer = setTimeout(refresh, 4000);
}
function badge() {
  const n = last && last.status === 200 ? last.j.briefs.filter((b) => b.status === 'ready').length : 0;
  btn.textContent = n ? `Clients · ${n}` : 'Clients'; btn.title = n ? `${n} of your clients' drafts are ready for you` : 'Your clients'; btn.classList.toggle('on', !!n);
}

function render() {
  box.replaceChildren();
  const x = el('button', 'x', '×'); x.setAttribute('aria-label', 'Close'); x.addEventListener('click', close);
  box.append(x, el('h2', '', 'Your clients'));
  if (!last) { box.appendChild(el('div', 'note', 'Loading…')); return; }
  if (last.status === 403) { box.appendChild(el('div', 'why', last.j.error || 'Adding clients is off on this server.')); return; }
  if (last.status === 401 || !tok()) { box.appendChild(tokenForm()); return; }
  if (last.status !== 200) { box.appendChild(el('div', 'why', last.j.error || 'The server did not answer. Trying again…')); return; }
  box.appendChild(el('div', 'note', 'Only you see these details. Visitors to this page see “a private client”. Nothing is sent to your client: you copy the approved text and send it yourself.'));
  box.appendChild(form());
  const sw = el('label', 'chk'), cb = el('input'); cb.type = 'checkbox'; cb.checked = !!last.j.samples;
  sw.append(cb, ' Keep sample clients sending briefs');
  cb.addEventListener('change', async () => {
    const { status, j } = await api('/api/v2/samples', { on: cb.checked });
    toast(status === 200 ? (j.samples ? 'Sample briefs are on.' : 'Sample briefs are off. The team works only for your clients.') : 'Not changed: ' + (j.error || status));
    refresh();
  });
  box.appendChild(sw);
  box.appendChild(el('h3', '', 'Briefs'));
  if (!last.j.briefs.length) box.appendChild(el('div', 'empty', 'No briefs yet. Add one above.'));
  for (const b of last.j.briefs) box.appendChild(item(b));
}

function tokenForm() {
  const f = el('form', 'cform');
  f.append(el('div', 'note', 'Your clients are private. Paste this server’s console token to see and add them.'));
  const inp = el('input', 'tok'); inp.type = 'password'; inp.placeholder = 'Console token'; inp.required = true;
  const go = el('button', 'btn go', 'Open'); go.type = 'submit';
  f.append(inp, go);
  f.addEventListener('submit', (e) => { e.preventDefault(); try { localStorage.setItem('ctok', inp.value.trim()); } catch (er) {} refresh(); });
  return f;
}

let draftForm = null;                                 // keep what you typed across refreshes
function form() {
  if (draftForm) return draftForm;
  const f = el('form', 'cform');
  const field = (name, label, ph, max, req) => {
    const l = el('label', '', label), i = el('input'); i.name = name; i.placeholder = ph; i.maxLength = max; i.required = !!req;
    l.appendChild(i); f.appendChild(l); return i;
  };
  field('client', 'Client name', 'Rosa’s Flowers', 80, true);
  field('about', 'What they do', 'A flower shop in Kampala', 200);
  field('audience', 'Who it is for', 'people buying a gift', 100);
  const kl = el('label', '', 'What to write'), k = el('select'); k.name = 'kind';
  for (const [v, t] of [['email', 'Email (25–60 words)'], ['post', 'Social post (12–45 words)'], ['landing', 'Landing page (40–110 words)'], ['training', 'RC Labs training set (10–20 examples)'], ['testset', 'RC Labs test set (10–20 questions)']]) {
    const o = el('option', '', t); o.value = v; k.appendChild(o);
  }
  kl.appendChild(k); f.appendChild(kl);
  field('topic', 'Topic', 'Valentine’s Day bouquets', 120, true);
  field('must', 'Words it must include (commas, up to 5)', 'bouquet, order by Friday', 220);
  const out = el('div', 'note'); out.setAttribute('aria-live', 'polite');
  const go = el('button', 'btn go', 'Give it to the team'); go.type = 'submit';
  f.append(go, out);
  f.addEventListener('submit', async (e) => {
    e.preventDefault(); if (go.disabled) return; go.disabled = true; out.textContent = 'Sending…';
    const data = Object.fromEntries(new FormData(f));
    try {
      const { status, j } = await api('/api/v2/client', data);
      if (status === 200 && j.ok) { f.reset(); out.textContent = `Brief ${j.id} added. An agent picks it up on the next turn.`; refresh(); }
      else out.textContent = 'Not added: ' + (j.error || status) + '. What you typed is kept.';
    } catch (er) { out.textContent = 'Not added: the server did not answer. What you typed is kept.'; }
    go.disabled = false;
  });
  draftForm = f; return f;
}

const STATUS = { open: 'Waiting for a writer', drafting: 'Being written', 'in review': 'In review', ready: 'Ready for you', delivered: 'Approved', rejected: 'Failed its checks 3 times' };
function item(b) {
  const key = [b.id, b.status, b.revisions, b.updated].join('|');
  if (cache.has(key)) return cache.get(key);
  if (cache.size > 80) cache.clear();
  const it = el('div', 'item'); cache.set(key, it);
  const w = el('div', 'who'); w.appendChild(el('b', '', b.client));
  w.append(` · ${b.kind} · ${b.topic}`);
  w.appendChild(el('span', 'tag' + (b.status === 'delivered' ? ' ok' : b.status === 'rejected' ? ' no' : ''), STATUS[b.status] || b.status));
  it.appendChild(w);
  if (b.writer) it.appendChild(el('div', 'meta', `Writer ${b.writer}${b.reviewer ? ', reviewer ' + b.reviewer : ''} · draft ${b.revisions + 1}`));
  if (b.draft && (b.status === 'ready' || b.status === 'delivered' || b.status === 'rejected')) {
    if (b.source === 'template') it.appendChild(el('div', 'why', 'Filled in from the house template, not written by the model. Read it before you use it.'));
    it.appendChild(el('pre', 'draft', b.draft));
    const ul = el('ul', 'checks');
    for (const c of b.checks) ul.appendChild(el('li', c.ok ? 'ok' : 'no', `${c.ok ? '✓' : '✗'} ${c.name}: ${c.detail}`));
    it.appendChild(ul);
    const cp = el('button', 'btn', 'Copy text');
    cp.addEventListener('click', async () => {
      try { await navigator.clipboard.writeText(b.draft); toast('Copied.'); } catch (e) { toast('Could not copy. Select the text and copy it by hand.'); }
    });
    it.appendChild(cp);
    if (b.kind === 'training' || b.kind === 'testset') {
      const dl = el('button', 'btn', 'Download .jsonl');
      dl.addEventListener('click', () => {
        const a = document.createElement('a');
        a.href = URL.createObjectURL(new Blob([b.draft + '\n'], { type: 'application/jsonl' }));
        a.download = `${b.kind}-${b.id}.jsonl`; document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      });
      it.appendChild(dl);
      it.appendChild(el('div', 'why', 'The checks cover format, not facts. Read the answers before you approve.'));
    }
  } else if (b.note && b.status === 'drafting') it.appendChild(el('div', 'meta', 'Fixing: ' + b.note));
  if (b.status === 'ready') it.appendChild(gateButtons('brief-' + b.id));
  return it;
}

// Show the badge without opening the panel, only when a token is saved (no token: no call).
(async function watch() {
  if (tok() && box.hidden) { try { last = await api('/api/v2/clients'); badge(); } catch (e) {} }
  setTimeout(watch, 15000);
})();
