// Phoenix — the work board. The same live data as the 3D office (/api/v2/office),
// drawn as tiles: one per client brief, one per agent, one per app. Nothing here moves
// unless the work did.
const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const fmt = (n) => Number(n || 0).toLocaleString('en-US');
const clip = (s, n) => { s = String(s || ''); return s.length > n ? s.slice(0, n - 1) + '…' : s; };
const ago = (ts) => { const s = Math.max(0, Date.now() / 1000 - ts); return s < 60 ? `${Math.round(s)}s ago` : s < 3600 ? `${Math.round(s / 60)}m ago` : s < 86400 ? `${Math.round(s / 3600)}h ago` : `${Math.round(s / 86400)}d ago`; };
const POLL_MS = 3000;

// Every agent keeps one colour, the same one it has in the 3D views.
const HUES = ['#0a84ff', '#ff9500', '#34c759', '#ff2d55', '#af52de', '#30b0c7', '#5856d6', '#ffcc00', '#ff6482', '#64d2ff'];
const agentColor = (uid) => { let h = 0; for (const ch of String(uid)) h = (h * 31 + ch.charCodeAt(0)) >>> 0; return HUES[h % HUES.length]; };
const ROLE = { villager: 'Associate', foreman: 'Lead', delegate: 'Manager', steward: 'Partner', leader: 'Principal' };
const roleName = (r) => ROLE[r] || r;
const KIND = { email: 'Email', post: 'Post', landing: 'Landing page' };
const who = (id) => (id === 'chief' ? 'Chief Governor' : id === 'you' ? 'You' : id === 'board' ? 'Board' : id);

function face(uid, lg) {
  const f = el('span', 'face' + (lg ? ' lg' : ''), String(uid).replace(/^vil-0?/, '').slice(0, 3).toUpperCase());
  f.style.setProperty('--a', agentColor(uid)); f.title = uid; return f;
}

// A brief moves through five stages. Which one it is on is the whole story of the tile.
const STAGES = ['Brief', 'Draft', 'Review', 'You', 'Sent'];
const stageOf = (s) => ({ open: 0, drafting: 1, 'in progress': 1, 'in review': 2, ready: 3, accepted: 4, delivered: 4, rejected: 4 }[s] ?? 0);
const STATE = {
  open: 'Waiting for a writer', drafting: 'Being written', 'in progress': 'Being written', 'in review': 'Being checked',
  ready: 'Waits for you', accepted: 'Delivered', delivered: 'Delivered', rejected: 'Returned by you',
};
function stages(status, names) {
  const w = el('div'); const bar = el('div', 'stages st-' + (status === 'delivered' ? 'accepted' : status));
  const n = stageOf(status); STAGES.forEach((_, i) => bar.appendChild(el('i', i <= n ? 'on' : '')));
  w.appendChild(bar);
  if (names) { const nm = el('div', 'stagenames'); STAGES.forEach((s, i) => nm.appendChild(el('span', i === n ? 'cur' : '', s))); w.appendChild(nm); }
  return w;
}

// ── data ──────────────────────────────────────────────────────────────────
let D = null, sheetFor = null, lastSig = '';
async function poll() {
  try {
    const r = await fetch('/api/v2/office', { cache: 'no-store' });
    if (r.ok) { D = await r.json(); render(); }
  } catch (_) { /* the next poll tries again */ }
}
const gateByBrief = () => new Map((D.gate || []).filter((g) => g.brief_id).map((g) => [g.brief_id, g]));
const jobs = () => (D.jobs && D.jobs.items) || [];

// ── the page ──────────────────────────────────────────────────────────────
const TABS = ['work', 'team', 'clients', 'apps'];
const tab = () => { const t = location.hash.slice(1); return TABS.includes(t) ? t : 'work'; };
addEventListener('hashchange', () => { lastSig = ''; render(); scrollTo(0, 0); });

function render() {
  if (!D) return;
  const t = tab();
  document.querySelectorAll('.menu [data-tab]').forEach((a) => { if (a.dataset.tab === t) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current'); });
  const n = (D.gate || []).length, nb = $('needs');
  nb.replaceChildren(); if (n) nb.append(el('span', 'l', 'Needs you · '), String(n)); else nb.append(el('span', 'l', 'Nothing needs you'), el('span', 's', 'All clear'));
  nb.setAttribute('aria-label', n ? `${n} need you` : 'Nothing needs you'); nb.classList.toggle('on', n > 0);
  document.title = (n ? `(${n}) ` : '') + { work: 'Work', team: 'Team', clients: 'Clients', apps: 'Apps' }[t] + ' — Phoenix';
  renderGoal();
  // Rebuild the tiles only when something they show changed, so a hover or focus is not lost every poll.
  const sig = t + JSON.stringify([jobs(), D.gate.map((g) => g.unit_id), D.agents, D.workshop, D.memory.count, D.decisions.slice(0, 3).map((x) => x.id)]);
  if (sig !== lastSig) {
    lastSig = sig; const v = $('view'); v.replaceChildren();
    ({ work: renderWork, team: renderTeam, clients: renderClients, apps: renderApps })[t](v);
  }
  if (sheetFor) refreshSheet();
}

function renderGoal() {
  const g = $('goal'); g.replaceChildren();
  const J = D.jobs || { accepted: 0, total: 0, open: 0 };
  const waiting = (D.gate || []).length, moving = jobs().filter((j) => stageOf(j.status) < 3).length;
  const left = el('div'); left.append(el('div', 'eyebrow', 'The goal'), el('h1', '', D.vision.name));
  const nums = el('div', 'nums');
  for (const [cls, v, l] of [['you', waiting, 'wait for you'], ['prog', moving, 'in progress'], ['done', J.accepted, 'delivered']]) {
    const x = el('div', 'num ' + cls); x.append(el('b', '', fmt(v)), el('span', '', l)); nums.appendChild(x);
  }
  const tr = el('div', 'track'), i = el('i'); i.style.width = Math.max(0, Math.min(100, D.vision.progress || 0)) + '%'; tr.appendChild(i);
  g.append(left, nums, tr);
  if (D.stall) g.appendChild(el('div', 'stall', D.stall));
}

function section(parent, title, count, color, lead) {
  const s = el('section', 'sec'), h = el('h2');
  if (color) { const d = el('span', 'dot'); d.style.background = color; h.appendChild(d); }
  h.append(title); if (count != null) h.appendChild(el('span', 'c', String(count)));
  s.appendChild(h); if (lead) s.appendChild(el('p', 'lead', lead));
  const grid = el('div', 'grid'); s.appendChild(grid); parent.appendChild(s); return grid;
}

// ── Work: every brief as a tile ───────────────────────────────────────────
function briefTile(j) {
  const b = el('button', 'tile' + (j.status === 'ready' ? ' you' : ''));
  b.addEventListener('click', () => openSheet({ type: 'brief', id: j.id }));
  b.appendChild(el('span', 'kind k-' + (j.kind || 'post'), KIND[j.kind] || 'Brief'));
  const topic = String(j.title || '').replace(/^[A-Za-z ]+:\s*/, '').replace(/ for .*$/, '');
  b.appendChild(el('h3', '', clip(topic.charAt(0).toUpperCase() + topic.slice(1), 70)));
  b.appendChild(el('div', 'client', j.client || ''));
  b.appendChild(stages(j.status));
  const foot = el('div', 'foot'), st = el('div', 'state');
  st.appendChild(el('b', '', STATE[j.status] || j.status));
  if (j.checks_total) st.append(` · ${j.checks_passed} of ${j.checks_total} checks`);
  if (j.revisions) st.append(` · ${j.revisions} redraft${j.revisions > 1 ? 's' : ''}`);
  const fs = el('div', 'faces'); for (const u of [j.agent, j.reviewer]) if (u) fs.appendChild(face(u));
  foot.append(st, fs); b.appendChild(foot); return b;
}
function decisionTile(g) {
  const b = el('button', 'tile you'); b.addEventListener('click', () => openSheet({ type: 'gate', id: g.unit_id }));
  b.append(el('span', 'kind k-decision', 'Decision'), el('h3', '', clip(g.action, 90)), el('div', 'client', 'Cannot be undone, so it waits for you'));
  const foot = el('div', 'foot'); foot.append(el('div', 'state', g.unit_id)); b.appendChild(foot); return b;
}
function renderWork(v) {
  const all = jobs().slice().reverse();
  const mine = all.filter((j) => j.status === 'ready'), moving = all.filter((j) => stageOf(j.status) < 3), done = all.filter((j) => stageOf(j.status) === 4);
  const other = (D.gate || []).filter((g) => !g.brief_id);
  const g1 = section(v, 'Needs you', mine.length + other.length, '#ff9500', mine.length + other.length ? 'Read the draft, then send it to the client or send it back.' : null);
  mine.forEach((j) => g1.appendChild(briefTile(j))); other.forEach((g) => g1.appendChild(decisionTile(g)));
  if (!mine.length && !other.length) g1.appendChild(el('div', 'empty', 'Nothing waits for you. The team carries on.'));
  const g2 = section(v, 'In progress', moving.length, '#0a84ff');
  moving.forEach((j) => g2.appendChild(briefTile(j)));
  if (!moving.length) g2.appendChild(el('div', 'empty', 'No brief is being written right now.'));
  const g3 = section(v, 'Done', done.length, '#34c759');
  done.forEach((j) => g3.appendChild(briefTile(j)));
  if (!done.length) g3.appendChild(el('div', 'empty', 'Nothing delivered yet. A brief is done when you send it.'));
}

// ── Team: every agent as a tile ───────────────────────────────────────────
function nextTier(a) { const t = (D.tiers || [])[a.tier || 0]; return t && t.promote_at ? t.promote_at : null; }
function lastDecision(uid) { return D.decisions.find((x) => x.actor === uid || String(x.decision || '').startsWith(uid + ' ')); }
function agentTile(a) {
  const b = el('button', 'tile agent'); b.style.setProperty('--a', agentColor(a.uid));
  b.addEventListener('click', () => openSheet({ type: 'agent', id: a.uid }));
  const top = el('div', 'top'), nm = el('div'); nm.append(el('div', 'nm', a.uid), el('div', 'rank', roleName(a.role)));
  top.append(face(a.uid, true), nm); b.appendChild(top);
  const on = jobs().filter((j) => stageOf(j.status) < 4 && (j.agent === a.uid || j.reviewer === a.uid));
  b.appendChild(el('div', 'doing', on.length ? on.map((j) => `${j.agent === a.uid ? 'Writing' : 'Checking'} ${KIND[j.kind] ? KIND[j.kind].toLowerCase() : 'brief'} for ${j.client}`).join(' · ') : 'Free for the next brief'));
  const dc = lastDecision(a.uid); if (dc && dc.why) b.appendChild(el('div', 'think', 'Thinking: ' + dc.why));
  const nx = nextTier(a);
  if (nx) { const m = el('div', 'meter'), l = el('div', 'l'); l.append(el('span', '', `To ${roleName((D.tiers[(a.tier || 0) + 1] || {}).name)}`), el('span', '', `${fmt(a.contribution)} of ${fmt(nx)}`));
    const bb = el('div', 'b'), i = el('i'); i.style.width = Math.min(100, (a.contribution / nx) * 100) + '%'; bb.appendChild(i); m.append(l, bb); b.appendChild(m); }
  const said = D.feed.filter((f) => f.from === a.uid).length, heard = D.feed.filter((f) => f.from === a.uid && f.heard).length;
  const ch = el('div', 'chips');
  const chip = (v, l) => { const c = el('span', 'chip'); c.append(el('b', '', typeof v === 'number' ? fmt(v) : v), ' ' + l); ch.appendChild(c); };
  chip(said, said === 1 ? 'message' : 'messages'); if (said) chip(heard, 'acted on'); chip(`${a.health}%`, 'health');
  b.appendChild(ch); return b;
}
function renderTeam(v) {
  const g = section(v, 'The team', D.agents.length, null, 'Each agent writes briefs and checks a colleague’s. Value added moves them up a rank.');
  D.agents.forEach((a) => g.appendChild(agentTile(a)));
  const s = el('section', 'sec'), h = el('h2'); h.append('What the team has learned'); h.appendChild(el('span', 'c', fmt(D.memory.count)));
  s.appendChild(h); s.appendChild(el('p', 'lead', 'Agents read the lessons that match their situation before each decision.'));
  const ls = el('div', 'lessons'); (D.memory.lessons || []).forEach((l) => ls.appendChild(el('div', 'lesson', l.lesson)));
  if (!(D.memory.lessons || []).length) ls.appendChild(el('div', 'empty', 'No lessons yet. A draft that is sent back becomes one.'));
  s.appendChild(ls); v.appendChild(s);
}

// ── Clients: who the work is for ──────────────────────────────────────────
function renderClients(v) {
  const by = new Map();
  for (const j of jobs()) { const c = by.get(j.client) || { name: j.client, items: [] }; c.items.push(j); by.set(j.client, c); }
  const g = section(v, 'Clients', by.size, null, 'Each client and the work the team has done for them.');
  for (const c of by.values()) {
    const b = el('button', 'tile'); b.addEventListener('click', () => openSheet({ type: 'client', id: c.name }));
    const sent = c.items.filter((j) => stageOf(j.status) === 4 && j.status !== 'rejected').length;
    b.append(el('span', 'kind k-app', `${c.items.length} brief${c.items.length > 1 ? 's' : ''}`), el('h3', '', c.name));
    const kinds = [...new Set(c.items.map((j) => KIND[j.kind] || j.kind))].join(', ');
    b.appendChild(el('div', 'client', kinds));
    const foot = el('div', 'foot'), st = el('div', 'state'); st.append(el('b', '', `${sent} delivered`), ` · ${c.items.length - sent} open`);
    const fs = el('div', 'faces'); [...new Set(c.items.map((j) => j.agent).filter(Boolean))].slice(0, 4).forEach((u) => fs.appendChild(face(u)));
    foot.append(st, fs); b.appendChild(foot); g.appendChild(b);
  }
  if (!by.size) g.appendChild(el('div', 'empty', 'No clients yet.'));
}

// ── Apps: what the agents built ───────────────────────────────────────────
function renderApps(v) {
  const g = section(v, 'Apps', D.workshop.length, null, 'Small web apps the agents chose to build in their sandbox.');
  for (const app of D.workshop) {
    const b = el('a', 'tile'); if (app.url && app.status === 'done') { b.href = app.url; b.target = '_blank'; b.rel = 'noopener'; } else b.href = '/apps';
    b.append(el('span', 'kind k-app', app.status), el('h3', '', app.title));
    const foot = el('div', 'foot'); foot.append(el('div', 'state', `${app.agent} · ${ago(app.ts)}`), face(app.agent)); b.appendChild(foot); g.appendChild(b);
  }
  if (!D.workshop.length) g.appendChild(el('div', 'empty', 'No apps yet.'));
}

// ── the sheet ─────────────────────────────────────────────────────────────
let sheetSig = '';
function openSheet(p) { sheetFor = p; sheetSig = ''; $('sheet').hidden = false; $('scrim').hidden = false; refreshSheet(); $('sheetClose').focus(); }
function closeSheet() { sheetFor = null; $('sheet').hidden = true; $('scrim').hidden = true; }
$('sheetClose').addEventListener('click', closeSheet); $('scrim').addEventListener('click', closeSheet);
addEventListener('keydown', (e) => { if (e.key === 'Escape') closeSheet(); });
$('needs').addEventListener('click', () => {
  const first = jobs().find((j) => j.status === 'ready');
  if (first) openSheet({ type: 'brief', id: first.id }); else if ((D.gate || []).length) openSheet({ type: 'gate', id: D.gate[0].unit_id });
  else { location.hash = '#work'; }
});

function refreshSheet() {
  const p = sheetFor, body = $('sheetBody');
  let sig = JSON.stringify(p);
  if (p.type === 'brief') sig += JSON.stringify(jobs().find((j) => j.id === p.id));
  else if (p.type === 'agent') sig += JSON.stringify(D.agents.find((a) => a.uid === p.id)) + (D.careers[p.id] || []).length;
  else sig += jobs().length;
  sig += (D.gate || []).length;
  if (sig === sheetSig) return;                      // keep a press in flight and its result on screen
  sheetSig = sig; body.replaceChildren();
  ({ brief: sheetBrief, agent: sheetAgent, client: sheetClient, gate: sheetGate })[p.type](body, p.id);
}
const mentions = (id) => new RegExp(`\\bbrief ${id}\\b`);

function messages(body, list) {
  if (!list.length) { body.appendChild(el('div', 'note', 'No messages yet.')); return; }
  for (const f of list) {
    const m = el('div', 'msg'), c = el('div');
    const h = el('div', 'h'); h.appendChild(el('b', '', who(f.from))); if (f.to) h.append(` to ${who(f.to)}`); h.append(` · ${ago(f.ts)}`);
    if (f.kind === 'talk') h.append(f.heard ? ' · acted on' : ' · not acted on');
    c.append(h, el('div', 't', f.body));
    if (f.wire && f.wire !== f.body) c.appendChild(el('div', 'w', (f.enc ? 'sealed · ' : '') + clip(f.wire, 120)));
    m.append(face(f.from), c); body.appendChild(m);
  }
}
function reasons(body, list) {
  if (!list.length) { body.appendChild(el('div', 'note', 'No recorded decisions yet.')); return; }
  for (const x of list) {
    const w = el('div', 'why'); w.append(`${who(x.actor)}: ${x.decision}. ${x.why ? 'Why: ' + x.why : ''}`);
    w.appendChild(el('small', '', `Authorised by ${x.authorized_by || 'policy'}` + ((x.derived_from || []).length ? ` · used memory: ${x.derived_from.join(', ')}` : '') + (x.outcome ? ` · result: ${x.outcome}` : '')));
    body.appendChild(w);
  }
}

function sheetBrief(body, id) {
  const j = jobs().find((x) => x.id === id);
  if (!j) { body.append(el('h2', '', 'Brief ' + id), el('div', 'sub', 'This brief is no longer on the board.')); return; }
  const g = gateByBrief().get(id);
  body.appendChild(el('span', 'kind k-' + (j.kind || 'post'), KIND[j.kind] || 'Brief'));
  body.append(el('h2', '', j.title), el('div', 'sub', `${j.client} · ${fmt(j.credits)} credits`));
  body.appendChild(stages(j.status, true));
  const w = el('div', 'who'); w.style.marginTop = '24px';
  for (const [u, r] of [[j.agent, 'Writer'], [j.reviewer, 'Checker']]) if (u) { const p = el('div', 'person'), t = el('div'); t.append(u, el('small', '', r)); p.append(face(u), t); w.appendChild(p); }
  body.appendChild(w);
  if (g && g.draft) {
    body.appendChild(el('h3', '', 'The draft'));
    if (g.source === 'template') body.appendChild(el('div', 'why', 'Filled in from the house template, not written by the model. Read it before you send it.'));
    body.appendChild(el('pre', 'draft', g.draft));
    body.appendChild(el('h3', '', `Checks · ${(g.checks || []).filter((c) => c.ok).length} of ${(g.checks || []).length} pass`));
    const ul = el('ul', 'checks'); for (const c of g.checks || []) { const li = el('li', c.ok ? 'ok' : 'no'); li.append(c.name + ' ', el('span', '', c.detail)); ul.appendChild(li); }
    body.appendChild(ul);
  } else if (j.checks_total) body.appendChild(el('div', 'note', `${j.checks_passed} of ${j.checks_total} checks pass.`));
  body.appendChild(el('h3', '', 'Why it went this way'));
  reasons(body, D.decisions.filter((x) => mentions(id).test(x.decision + ' ' + x.why) || (j.client && String(x.why).includes(j.client))).slice(0, 6));
  body.appendChild(el('h3', '', 'What the agents said'));
  messages(body, D.feed.filter((f) => mentions(id).test(f.body)).slice().reverse().slice(0, 12));
  if (g) body.appendChild(actions(g.unit_id, 'Approving records the delivery and pays the writer. Nothing is sent outside Phoenix yet.'));
}
function sheetGate(body, uid) {
  const g = (D.gate || []).find((x) => x.unit_id === uid);
  body.appendChild(el('span', 'kind k-decision', 'Decision'));
  if (!g) { body.append(el('h2', '', 'Decided'), el('div', 'sub', 'This decision is no longer waiting.')); return; }
  body.append(el('h2', '', g.action), el('div', 'sub', 'This cannot be undone, so it waits for you and nobody else.'));
  body.appendChild(actions(g.unit_id));
}
function sheetAgent(body, uid) {
  const a = D.agents.find((x) => x.uid === uid);
  if (!a) { body.append(el('h2', '', uid), el('div', 'sub', 'This agent has retired.')); return; }
  body.style.setProperty('--a', agentColor(uid));
  const top = el('div', 'person'); top.appendChild(face(uid, true)); body.appendChild(top);
  body.append(el('h2', '', uid), el('div', 'sub', `${roleName(a.role)} · ${fmt(a.contribution)} value added · ${a.health}% health`));
  const nx = nextTier(a);
  if (nx) { const m = el('div', 'meter'), l = el('div', 'l'); l.append(el('span', '', `Progress to ${roleName((D.tiers[(a.tier || 0) + 1] || {}).name)}`), el('span', '', `${fmt(a.contribution)} of ${fmt(nx)}`));
    const bb = el('div', 'b'), i = el('i'); i.style.width = Math.min(100, (a.contribution / nx) * 100) + '%'; bb.appendChild(i); m.append(l, bb); body.appendChild(m); }
  body.appendChild(el('h3', '', 'Thinking and decisions'));
  reasons(body, D.decisions.filter((x) => x.actor === uid || String(x.decision || '').startsWith(uid + ' ')).slice(0, 5));
  body.appendChild(el('h3', '', 'Conversations'));
  messages(body, D.feed.filter((f) => f.from === uid || f.to === uid).slice().reverse().slice(0, 10));
  body.appendChild(el('h3', '', 'Career'));
  const ul = el('ul', 'tl');
  for (const e of (D.careers[uid] || []).slice().reverse().slice(0, 14)) { const li = el('li'); li.append(el('b', '', e.event), ' ' + e.detail, el('small', '', ` · turn ${e.turn}`)); ul.appendChild(li); }
  body.appendChild(ul);
}
function sheetClient(body, name) {
  const items = jobs().filter((j) => j.client === name).slice().reverse();
  body.append(el('h2', '', name), el('div', 'sub', `${items.length} brief${items.length === 1 ? '' : 's'}`));
  const g = el('div', 'grid'); g.style.gridTemplateColumns = '1fr'; items.forEach((j) => g.appendChild(briefTile(j))); body.appendChild(g);
}

// Approve or send back. A double press cannot send twice, and a refusal says why.
function actions(uid, noteText) {
  const wrap = el('div', 'act'), btns = el('div', 'btns'), out = el('div', 'note'); out.setAttribute('aria-live', 'polite');
  const brief = /^brief-(\d+)$/.exec(uid);
  const yes = el('button', 'btn go', brief ? 'Approve and send' : 'Approve'), no = el('button', 'btn stop', brief ? 'Send back' : 'Reject');
  const send = async (decision) => {
    if (btns.dataset.busy) return; btns.dataset.busy = '1'; yes.disabled = no.disabled = true; out.textContent = 'Sending…';
    try {
      const r = await fetch(brief ? '/api/v2/brief' : '/api/resume', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Console-Token': localStorage.getItem('ctok') || '' },
        body: JSON.stringify(brief ? { id: +brief[1], decision } : { unit_id: uid, decision }) });
      if (r.status === 401) {
        out.textContent = 'This server needs its console token. Paste it here, then press the button again.';
        const inp = el('input', 'tok'); inp.type = 'password'; inp.placeholder = 'Console token';
        inp.addEventListener('change', () => localStorage.setItem('ctok', inp.value.trim())); out.appendChild(inp); return;
      }
      const j = await r.json().catch(() => ({}));
      if (r.ok && j.ok !== false) {
        out.textContent = decision === 'approve' ? (brief ? 'Approved. The delivery is recorded and the writer is paid.' : 'Approved.') : (brief ? 'Sent back for another draft.' : 'Rejected.');
        toast(out.textContent); setTimeout(poll, 300);
      } else { out.textContent = `Not done: ${j.error || 'the engine refused (' + r.status + ')'}.`; }
    } catch (_) { out.textContent = 'Not done: the server did not answer. Try again in a moment.'; }
    finally { delete btns.dataset.busy; yes.disabled = no.disabled = false; }
  };
  yes.addEventListener('click', () => send('approve')); no.addEventListener('click', () => send('reject'));
  btns.append(no, yes); wrap.append(btns, out); if (noteText) wrap.appendChild(el('div', 'note', noteText)); return wrap;
}
let toastT = 0;
function toast(t) { const x = $('toast'); x.textContent = t; x.hidden = false; clearTimeout(toastT); toastT = setTimeout(() => (x.hidden = true), 3500); }

// close the More menu after a choice or a click elsewhere
document.addEventListener('click', (e) => { const m = document.querySelector('.more'); if (m.open && !m.contains(e.target)) m.open = false; });

poll(); setInterval(() => { if (!document.hidden) poll(); }, POLL_MS);
