// Phoenix 2.0 — what every view shares: the renderer, the engine feed, the panel,
// the detail card, the narrator, the legend, the recap and replay.
// A view (office.js, atrium.js) only decides what the organisation LOOKS like.
import * as THREE from 'three/webgpu';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

export { THREE };
export const $ = (id) => document.getElementById(id);
const Q = new URLSearchParams(location.search);
export const LOW = Q.get('q') === 'low' || (Q.get('q') !== 'high' && (innerWidth < 820 || (navigator.hardwareConcurrency || 8) <= 4));
export const REDUCED = matchMedia('(prefers-reduced-motion: reduce)').matches;
const POLL_MS = 2500;

// Daylight colours: every kind of thing has its own hue, and every agent its own.
export const C = {
  gold: 0xff9f0a, green: 0x34c759, red: 0xff3b30, blue: 0x0a84ff, amber: 0xff9500, grey: 0xaeaeb2, pink: 0xff2d55,
  villager: 0x0a84ff, foreman: 0xff9500, delegate: 0xff2d55, steward: 0xaf52de, leader: 0x5856d6,
  Prudence: 0x30b0c7, Growth: 0x34c759, Ledger: 0xffcc00, chief: 0xaf52de, herald: 0xff3b30,
};
export const css = (hex) => '#' + hex.toString(16).padStart(6, '0');
export const roleColor = (role) => C[role] ?? C.villager;
// An agent keeps one colour everywhere: its body, its dot in the feed, its bubbles.
const HUES = [0x0a84ff, 0xff9500, 0x34c759, 0xff2d55, 0xaf52de, 0x30b0c7, 0x5856d6, 0xffcc00, 0xff6482, 0x64d2ff];
export const agentColor = (uid) => { let h = 0; for (const ch of String(uid)) h = (h * 31 + ch.charCodeAt(0)) >>> 0; return HUES[h % HUES.length]; };
// The engine still names ranks after the old settlement; an agency says it this way.
const ROLE = { villager: 'associate', foreman: 'lead', delegate: 'manager', steward: 'partner', leader: 'principal' };
export const roleName = (role) => ROLE[role] || role;
export const SEATS = ['Prudence', 'Growth', 'Ledger'];
export const V3 = (x, y, z) => new THREE.Vector3(x, y, z);

// ── renderer ────────────────────────────────────────────────────────────────
export const scene = new THREE.Scene();
export const camera = new THREE.PerspectiveCamera(42, innerWidth / innerHeight, 0.1, 400);
export let renderer = null, controls = null;
let GFX_ERR = '';
// WebGPU first, then WebGL 2 on its own. If both fail (often: graphics acceleration is
// off, or the GPU process crashed), the page falls back to a live 2D office below.
for (const opts of [{}, { forceWebGL: true }]) {
  try {
    renderer = new THREE.WebGPURenderer({ antialias: !LOW, powerPreference: 'high-performance', ...opts });
    await renderer.init();
    renderer.setPixelRatio(Math.min(devicePixelRatio, LOW ? 1.25 : 1.75));
    renderer.setSize(innerWidth, innerHeight);
    renderer.toneMapping = THREE.NeutralToneMapping ?? THREE.ACESFilmicToneMapping;
    renderer.shadowMap.enabled = !LOW;
    renderer.shadowMap.type = THREE.PCFShadowMap;
    $('stage').appendChild(renderer.domElement);
    controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.maxPolarAngle = Math.PI * 0.44;
    controls.minDistance = 6; controls.maxDistance = 120;
    GFX_ERR = '';
    break;
  } catch (e) {
    console.error('Phoenix 2.0: 3D renderer failed' + (opts.forceWebGL ? ' (WebGL 2)' : ''), e);
    const msg = String((e && e.message) || e);
    GFX_ERR = /getSupportedExtensions|getContext|context/i.test(msg)
      ? 'the browser would not create a WebGL 2 drawing surface, which usually means graphics acceleration is off (' + msg.slice(0, 120) + ')'
      : msg.slice(0, 200);
    try { renderer && renderer.dispose && renderer.dispose(); } catch (_) { /* nothing to free */ }
    if (renderer && renderer.domElement) renderer.domElement.remove();
    renderer = null; controls = null;
  }
}
if (!renderer) document.body.classList.add('no3d');

// ── building blocks for views ───────────────────────────────────────────────
const M = {};
export const mat = (hex, o = {}) => (M[hex + JSON.stringify(o)] ??= new THREE.MeshStandardMaterial({ color: hex, roughness: 0.75, ...o }));
export function box(w, h, d, color, x, y, z, o) {
  const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), typeof color === 'number' ? mat(color, o) : color);
  m.position.set(x, y, z); m.castShadow = !LOW; m.receiveShadow = true; scene.add(m); return m;
}
export function textTexture(lines, { w = 512, h = 128, size = 44, color = '#1d1d1f', bg = null } = {}) {
  const cv = document.createElement('canvas'); cv.width = w; cv.height = h;
  const g = cv.getContext('2d');
  if (bg) { g.fillStyle = bg; g.fillRect(0, 0, w, h); }
  g.textAlign = 'center'; g.textBaseline = 'middle';
  const arr = Array.isArray(lines) ? lines : [lines];
  arr.forEach((ln, i) => {
    const s = typeof ln === 'object' ? ln : { t: ln };
    g.font = `${s.bold ? 600 : 500} ${s.size || size}px -apple-system, BlinkMacSystemFont, "Helvetica Neue", Inter, system-ui, sans-serif`;
    g.fillStyle = s.color || color; g.fillText(s.t, w / 2, (h / (arr.length + 1)) * (i + 1));
  });
  const t = new THREE.CanvasTexture(cv); t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 4; return t;
}
export function floorLabel(text, x, z, w = 8, rotY = 0, color = 'rgba(60,60,67,.45)') {
  const m = new THREE.Mesh(new THREE.PlaneGeometry(w, w / 4),
    new THREE.MeshBasicMaterial({ map: textTexture(text, { color }), transparent: true, depthWrite: false }));
  m.rotation.set(-Math.PI / 2, 0, rotY); m.position.set(x, 0.03, z); scene.add(m); return m;
}

// effects
const fx = [];
const orbGeo = new THREE.SphereGeometry(0.16, 12, 10);
export const addFx = (f) => fx.push(f);
export function arc(from, to, color, dur = 1.3, onDone, lift = 1.6) {
  const orb = new THREE.Mesh(orbGeo, new THREE.MeshBasicMaterial({ color }));
  const pts = new Float32Array(3 * 24), tg = new THREE.BufferGeometry();
  tg.setAttribute('position', new THREE.BufferAttribute(pts, 3));
  const trail = new THREE.Line(tg, new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.75 }));
  scene.add(orb, trail);
  const a = from.clone().setY(from.y + lift), b = to.clone().setY(to.y + lift);
  const mid = a.clone().lerp(b, 0.5).setY(Math.max(a.y, b.y) + 2 + a.distanceTo(b) * 0.15);
  const at = (t) => V3((1 - t) ** 2 * a.x + 2 * (1 - t) * t * mid.x + t * t * b.x, (1 - t) ** 2 * a.y + 2 * (1 - t) * t * mid.y + t * t * b.y, (1 - t) ** 2 * a.z + 2 * (1 - t) * t * mid.z + t * t * b.z);
  fx.push({ t: 0, dur: REDUCED ? 0.01 : dur, step(k) {
    orb.position.copy(at(k));
    for (let i = 0; i < 24; i++) { const v = at(Math.max(0, k - i * 0.012)); pts.set([v.x, v.y, v.z], i * 3); }
    tg.attributes.position.needsUpdate = true;
  }, end() { scene.remove(orb, trail); tg.dispose(); onDone && onDone(); } });
}
export function ripple(at, color, size = 18) {
  const m = new THREE.Mesh(new THREE.RingGeometry(0.9, 1, 64), new THREE.MeshBasicMaterial({ color, transparent: true, depthWrite: false, side: THREE.DoubleSide }));
  m.rotation.x = -Math.PI / 2; m.position.set(at.x, 0.05, at.z); scene.add(m);
  fx.push({ t: 0, dur: 2.4, step(k) { m.scale.setScalar(1 + k * size); m.material.opacity = 0.8 * (1 - k); }, end() { scene.remove(m); m.geometry.dispose(); } });
}
export function burst(at, color) {
  const parts = [];
  for (let i = 0; i < 18; i++) {
    const m = new THREE.Mesh(orbGeo, new THREE.MeshBasicMaterial({ color })); m.scale.setScalar(0.5);
    m.position.copy(at).setY(at.y + 1.6); scene.add(m);
    parts.push({ m, v: V3((Math.random() - 0.5) * 4, 3 + Math.random() * 3, (Math.random() - 0.5) * 4) });
  }
  fx.push({ t: 0, dur: 1.6, step(k, dt) { for (const q of parts) { q.v.y -= 9 * dt; q.m.position.addScaledVector(q.v, dt); } }, end() { parts.forEach((q) => scene.remove(q.m)); } });
}
const ringGeo = new THREE.RingGeometry(0.42, 0.52, 32);
export function pulse(at, color) {
  const m = new THREE.Mesh(ringGeo, new THREE.MeshBasicMaterial({ color, transparent: true, depthWrite: false }));
  m.rotation.x = -Math.PI / 2; m.position.copy(at).setY(0.04); scene.add(m);
  fx.push({ t: 0, dur: 1.2, step(k) { m.scale.setScalar(1 + k * 3); m.material.opacity = 1 - k; }, end() { scene.remove(m); } });
}

// floating HTML labels and speech bubbles, anchored to points in the world
const labels = [];
export function makeLabel(getPos, lift = 2.05) {
  const el = document.createElement('div'); el.className = 'lbl';
  const n = document.createElement('div'); n.className = 'n';
  const t = document.createElement('div'); t.className = 't';
  el.append(n, t); $('labels').appendChild(el);
  const L = { el, getPos, lift, id: null, setName(text, rank) { n.textContent = text; if (rank) { const i = document.createElement('i'); i.textContent = ' ' + rank; n.appendChild(i); } },
    setThought(s) { t.textContent = clip(s, 60); }, remove() { el.remove(); labels.splice(labels.indexOf(L), 1); } };
  labels.push(L); return L;
}
const bubbles = [];
export function say(getPos, text, { kind = '', cls = '', wire = '', enc = false, ms = 5200, lift = 2.9 } = {}) {
  if (!getPos || !getPos()) return;
  bubbles.filter((b) => b.getPos === getPos).forEach((b) => (b.until = 0));
  const el = document.createElement('div'); el.className = 'bubble ' + cls;
  if (kind) el.appendChild(Object.assign(document.createElement('span'), { className: 'k', textContent: kind }));
  if (wire) el.appendChild(Object.assign(document.createElement('span'), { className: 'w', textContent: (enc ? 'sealed · ' : '') + clip(wire, 90) }));
  el.appendChild(document.createTextNode(clip(text, 150)));
  $('labels').appendChild(el);
  bubbles.push({ getPos, el, lift, until: performance.now() + ms });
}
export function toast(text) {
  const el = document.createElement('div'); el.className = 'toast'; el.textContent = text; $('toasts').appendChild(el);
  setTimeout(() => (el.style.opacity = 0), 4200); setTimeout(() => el.remove(), 4800);
}
export function fatal(text) { const f = $('fatal'); f.textContent = text; f.hidden = false; }

// ── the narrator: every real event in one plain sentence ───────────────────
const nameOf = (id) => (id === 'chief' ? 'the Chief Governor' : id === 'you' ? 'you' : id === 'board' ? 'the board' : id === 'all' ? 'everyone' : id);
const cap1 = (s) => s.charAt(0).toUpperCase() + s.slice(1);
export function narrate(ev) {
  const x = ev.data;
  if (ev.type === 'msg') {
    if (x.kind === 'talk') {
      let m = /^\S+, review my draft of brief (\d+) \((\w+) for ([^)]+)\): (\d+) words/.exec(x.body);
      if (m) return `${x.from} asked ${x.to} to review brief ${m[1]}, a ${m[2]} for ${m[3]} (${m[4]} words).`;
      m = /^\S+, fix brief (\d+): (.*)$/.exec(x.body);
      if (m) return `${x.from} sent brief ${m[1]} back to ${x.to} to fix: ${m[2]}.`;
      m = /^\S+, brief (\d+) passes all (\d+) checks/.exec(x.body);
      if (m) return `${x.from} checked brief ${m[1]} by ${x.to}: all ${m[2]} checks pass. It now waits for you.`;
      m = /^\S+, shift to (\w+) — (.*?)\.?$/.exec(x.body);
      if (m) return `${x.from} told ${x.to} to switch to ${m[1]}, because ${lower(m[2])}.` + (x.heard ? ` ${x.to} did it.` : '');
      m = /^acting on your tip — (.*)$/.exec(x.body);
      if (m) return `${x.from} took ${x.to}'s advice and is now ${m[1]}.`;
      return `${x.from} told ${x.to}: “${clip(x.body, 110)}”` + (x.heard ? ` ${x.to} acted on it.` : '');
    }
    if (x.kind === 'vote') {
      const what = x.body.split(' — ')[0];
      const tally = { yes: 0, no: 0, abstain: 0 };
      for (const s of SEATS) { const m = new RegExp(s + ':\\s*(yes|no|abstain)', 'i').exec(x.body); if (m) tally[m[1].toLowerCase()]++; }
      const res = /APPROVED/i.test(x.body) ? 'Approved' : /REJECT|BLOCK/i.test(x.body) ? 'Blocked' : 'Decided';
      return `The board voted on “${what}”: ${tally.yes} yes, ${tally.no} no, ${tally.abstain} abstain. ${res}.`;
    }
    if (x.kind === 'board') return `${x.from}, on the board, said: “${clip(x.body, 110)}”`;
    if (x.kind === 'directive') return `The Chief Governor told everyone: “${clip(x.body.replace(/^Directive:\s*/, ''), 110)}”`;
    if (x.kind === 'gate') return `The Chief Governor needs your decision: ${clip(x.body.replace(/^Requesting your approval:\s*/, ''), 120)}`;
    if (x.kind === 'human') return `You told the Chief Governor: “${clip(x.body, 110)}”`;
    if (x.kind === 'broadcast') return /^ESCALATION/.test(x.body) ? `Escalated to you: ${clip(x.body.replace(/^ESCALATION[^:]*:\s*/, ''), 130)}` : `${cap1(nameOf(x.from))} told everyone: “${clip(x.body, 110)}”`;
  } else if (ev.type === 'decision') {
    const w = /^(\S+) → write brief (\d+)$/.exec(x.decision || '');
    if (w) return `Brief ${w[2]} went to ${w[1]}: ${lower(x.why)}.`;
    const h = /^send brief (\d+) to (.*)$/.exec(x.decision || '');
    if (h && x.actor === 'human') return `You approved brief ${h[1]}, and it was delivered to ${h[2]}.`;
    if (/^pass brief/.test(x.decision || '')) return '';
    const m = /^(\S+) → gather (\w+)$/.exec(x.decision || '');
    let s = m ? `The ${x.actor} moved ${m[1]} to ${m[2]}, because ${lower(x.why)}.` : `${cap1(x.actor === 'board' ? 'the board' : 'the ' + x.actor)} decided to ${lower(x.decision)}, because ${lower(x.why)}.`;
    if ((x.derived_from || []).length) s += ` It used memory (${x.derived_from.join(', ')}).`;
    if (x.outcome) s += ` Result: ${x.outcome}.`;
    return s;
  } else if (ev.type === 'lesson') return `A lesson was saved to shared memory: “${clip(x.lesson, 120)}”`;
  else if (ev.type === 'career' && x.event === 'promote') return `${x.uid} was promoted: ${clip(x.detail, 110)}.`;
  else if (ev.type === 'career' && x.event === 'born') return `${x.uid} joined the team: ${clip(x.detail, 110)}.`;
  else if (ev.type === 'app') return `${x.agent}'s app “${x.title}” is now ${x.status}.`;
  return '';
}
function lower(s) { s = String(s || '').trim(); return s ? s.charAt(0).toLowerCase() + s.slice(1) : s; }
function tell(ev) {
  const s = narrate(ev); if (!s) return;
  const box = $('narrator'), line = document.createElement('div'); line.className = 'nline'; line.textContent = s;
  box.prepend(line); while (box.children.length > 3) box.lastChild.remove();
}

// ── the engine feed ────────────────────────────────────────────────────────
export let D = null;
let view = null, first = true;
const seen = { feed: 0, decision: 0, lesson: 0, career: 0 };
const history = [], histKeys = new Set();
function remember(type, ts, data, key) {
  if (histKeys.has(key)) return; histKeys.add(key);
  history.push({ ts, type, data }); if (history.length > 1500) history.splice(0, history.length - 1500);
}
async function poll() {
  try {
    const r = await fetch('/api/v2/office', { cache: 'no-store' });
    if (!r.ok) throw new Error(r.status);
    D = await r.json(); sync(D);
  } catch (e) { $('vname').textContent = 'Reconnecting to the engine…'; }
  setTimeout(poll, POLL_MS);
}
function sync(d) {
  $('vname').textContent = d.vision.name + ' — ' + d.vision.progress + '%';
  $('vfill').style.width = Math.min(100, d.vision.progress) + '%';
  const st = $('stats'); st.replaceChildren();
  for (const [k, v] of [['jobs', d.jobs ? `${d.jobs.accepted}/${d.jobs.total} accepted` : '–'], ['turn', fmt(d.turn)], ['compute', `${pct(d.spend.spent, d.spend.cap)}% of cap`], ['brain', d.brain]]) {
    const s = document.createElement('span'); s.append(k + ' '); s.appendChild(Object.assign(document.createElement('b'), { textContent: v ?? '–' })); st.appendChild(s);
  }
  view.sync(d, first);
  const events = [];
  for (const f of d.feed) { remember('msg', f.ts, f, 'm' + f.ts + f.from); if (f.ts > seen.feed) events.push({ ts: f.ts, type: 'msg', data: f }); }
  for (const dc of d.decisions) { remember('decision', dc.ts, dc, 'd' + dc.id); if (dc.id > seen.decision) events.push({ ts: dc.ts, type: 'decision', data: dc }); }
  for (const l of d.memory.lessons) { remember('lesson', l.ts || 0, l, 'l' + l.id); if (l.id > seen.lesson) events.push({ ts: l.ts || 0, type: 'lesson', data: l }); }
  for (const [uid, evs] of Object.entries(d.careers)) for (const e of evs) {
    if (e.event !== 'promote' && e.event !== 'born') continue;
    remember('career', e.ts || 0, { uid, ...e }, 'c' + uid + e.ts + e.event);
    if ((e.ts || 0) > seen.career) events.push({ ts: e.ts, type: 'career', data: { uid, ...e } });
  }
  seen.feed = Math.max(seen.feed, ...d.feed.map((f) => f.ts), 0);
  seen.decision = Math.max(seen.decision, ...d.decisions.map((x) => x.id), 0);
  seen.lesson = Math.max(seen.lesson, ...d.memory.lessons.map((x) => x.id), 0);
  seen.career = Math.max(seen.career, ...Object.values(d.careers).flat().map((e) => e.ts || 0), 0);
  if (first) { const last = d.feed.slice(-1)[0]; if (last) tell({ type: 'msg', data: last }); }
  else if (!replaying) { events.sort((a, b) => a.ts - b.ts); queue.push(...events); if (queue.length > 30) queue = queue.slice(-30); }
  renderPanel(d);
  if (!renderer) render2d(d);
  const gk = d.gate.map((g) => g.unit_id).join();
  if (cardFor && (cardFor.type !== 'gate' || gk !== gateKey)) openCard(cardFor);
  gateKey = gk;
  updateReplayRange();
  if (first && renderer) try { if (!localStorage.getItem('v2seen')) { localStorage.setItem('v2seen', '1'); openCard({ type: 'legend' }); } } catch (e) {}   // first visit: say what this is, once
  first = false;
}
let queue = [], qTimer = 0, gateKey = '';
async function poll1() { try { const r = await fetch('/api/v2/office', { cache: 'no-store' }); if (r.ok) { D = await r.json(); sync(D); } } catch (e) {} }
export function play(ev) { tell(ev); view.play(ev); }
function drain(dt) {
  qTimer -= dt; if (qTimer > 0 || !queue.length) return;
  play(queue.shift()); qTimer = Math.max(0.4, (POLL_MS / 1000) / Math.max(1, queue.length + 1));
}
export function appChanged(app) { if (!first) { toast(`${app.agent}: “${app.title}” is ${app.status}`); tell({ type: 'app', data: app }); } }
export const isFirst = () => first;

// ── side panel ─────────────────────────────────────────────────────────────
export function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
function colorOf(id) {
  if (id === 'chief') return C.chief; if (id === 'you' || id === 'board') return C.gold; if (C[id]) return C[id];
  const a = D && D.agents.find((x) => x.uid === id); return a ? agentColor(a.uid) : C.grey;
}
const whoName = (id) => (id === 'chief' ? 'Chief Governor' : id === 'you' ? 'You' : id === 'board' ? 'Board' : id === 'all' ? 'everyone' : id);
// ── the 2D office: the same live data, for a browser that cannot draw 3D ─────
function render2d(d) {
  const st = $('stage'); st.replaceChildren();
  const w = el('div', 'flat');
  const help = el('div', 'flatnote');
  help.append(el('b', '', '3D is off in this browser, so this is the 2D office. Everything here is live. '),
    el('span', '', 'To see the 3D office in Chrome, open Settings → System, turn on “Use graphics acceleration when available”, and press Relaunch. chrome://gpu shows whether it worked. In Safari, it is on by default.'));
  if (GFX_ERR) help.appendChild(el('div', 'dim', 'Reason: ' + GFX_ERR));
  w.appendChild(help);
  const sec = (title) => { const x = el('section', 'fsec'); x.appendChild(el('h3', '', title)); w.appendChild(x); return x; };
  const g = sec('The goal');
  g.appendChild(el('div', '', `${d.vision.name} — ${d.vision.progress}%`));
  if (d.stall) g.appendChild(el('div', 'why', d.stall));
  if (d.gate.length) { const b = el('button', 'btn go', `${d.gate.length} waiting for you — open`); b.addEventListener('click', () => openCard({ type: 'gate' })); g.appendChild(b); }
  const team = sec(`The team (${d.agents.length})`); const grid = el('div', 'fgrid'); team.appendChild(grid);
  const jobs = (d.jobs && d.jobs.items) || [];
  for (const a of d.agents) {
    const c = el('button', 'fcard'); c.addEventListener('click', () => openCard({ type: 'agent', id: a.uid }));
    c.appendChild(el('div', 'n', `${a.uid} · ${roleName(a.role)}`));
    const mine = jobs.filter((j) => j.status !== 'accepted' && j.status !== 'rejected' && (j.agent === a.uid || j.reviewer === a.uid));
    const last = d.decisions.find((x) => x.actor === a.uid || String(x.decision || '').startsWith(a.uid + ' '));
    c.appendChild(el('div', 'dim', mine.length ? mine.map((j) => `${j.agent === a.uid ? 'writing' : 'reviewing'} brief ${j.id} (${j.status})`).join('; ')
      : last ? clip(last.why || last.decision, 90) : 'no client work right now'));
    grid.appendChild(c);
  }
  const cl = sec(`Client briefs (${(d.jobs && d.jobs.accepted) || 0} of ${(d.jobs && d.jobs.total) || 0} delivered)`);
  for (const j of jobs.slice(-12).reverse()) cl.appendChild(el('div', 'frow', `#${j.id} ${j.title} — ${j.status}${j.agent ? ' · ' + j.agent : ''}${j.revisions ? ` · ${j.revisions} redrafts` : ''}`));
  if (!jobs.length) cl.appendChild(el('div', 'dim', 'No briefs yet.'));
  const bd = sec('The board');
  const votes = d.feed.filter((f) => f.kind === 'vote' || f.kind === 'board').slice(-4).reverse();
  for (const v of votes) bd.appendChild(el('div', 'frow', `${v.from}: ${clip(v.body, 140)}`));
  if (!votes.length) bd.appendChild(el('div', 'dim', 'No votes yet.'));
  st.appendChild(w);
}

let TITLE = "";
let lastGate = -1;
function renderPanel(d) {
  if (TITLE) document.title = (d.gate.length ? `(${d.gate.length}) ` : "") + TITLE;   // waiting decisions show in the tab
  // The top bar always says whether anything waits for you, and one press opens it.
  const n = d.gate.length, nb = $('needsBtn');
  nb.textContent = n ? `Needs you · ${n}` : 'Nothing needs you'; nb.classList.toggle('on', n > 0);
  $('decCount').textContent = n ? ` · ${n}` : '';
  if (lastGate >= 0 && n > lastGate) toast(n - lastGate > 1 ? `${n - lastGate} new decisions wait for you` : 'A new decision waits for you. Press “Needs you” to read it.');
  lastGate = n;
  const feed = $('tab-feed'); feed.replaceChildren();
  const L = d.language;
  if (L && (L.lexicon || []).length) {
    feed.appendChild(el('h3', '', 'Their language'));
    feed.appendChild(el('div', 'meta', `${fmt(L.tokens_saved)} tokens saved · ${Math.round((L.sealed_share || 0) * 100)}% of messages encrypted`));
    for (const w of L.lexicon.slice(0, 8)) { const it = el('div', 'item'); it.append(el('div', 'wire', w.token), el('div', 'meta', `${w.phrase} · coined by ${w.coined_by} · used ${fmt(w.uses)}×`)); feed.appendChild(it); }
    feed.appendChild(el('h3', '', 'Messages'));
  }
  const items = d.feed.slice().reverse();
  if (!items.length) feed.appendChild(el('div', 'empty', 'Nobody has said anything yet.'));
  for (const f of items.slice(0, 60)) {
    const it = el('div', 'item'), w = el('div', 'who');
    const dot = el('span', 'dot'); dot.style.background = css(colorOf(f.from)); w.appendChild(dot);
    w.appendChild(el('b', '', whoName(f.from))); if (f.to) w.append(' → ' + whoName(f.to));
    w.appendChild(el('span', 'tag', f.kind));
    if (f.kind === 'talk') w.appendChild(el('span', 'tag ' + (f.heard ? 'ok' : ''), f.heard ? 'acted on' : 'not acted on'));
    w.append(' ' + ago(f.ts)); it.appendChild(w);
    if (f.wire) it.appendChild(el('div', 'wire', (f.enc ? 'sealed · ' : '') + f.wire + (f.lang ? `  [${f.lang}]` : '')));
    it.appendChild(el('div', 'txt', f.body));
    if (f.wire && f.tok_plain) it.appendChild(el('div', 'meta', `${f.tok_wire} tokens instead of ${f.tok_plain}` + (f.lang_why ? ` · ${f.lang_why}` : '')));
    feed.appendChild(it);
  }
  const dec = $('tab-decisions'); dec.replaceChildren();
  if (d.gate.length || d.proposals.development || d.proposals.cap) {
    dec.appendChild(el('h3', '', 'Waiting for you'));
    for (const g of d.gate) dec.appendChild(gateItem(g, 'tab'));
    if (d.proposals.development || d.proposals.cap) { const it = el('div', 'item'), a = el('a', '', 'Board proposals are open on the classic home page'); a.href = '/'; it.appendChild(a); dec.appendChild(it); }
  } else dec.appendChild(el('div', 'empty', 'Nothing waits for you. Drafts that pass their checks appear here for you to read and send.'));
  dec.appendChild(el('h3', '', 'Recent decisions'));
  for (const x of d.decisions.slice(0, 40)) {
    const it = el('div', 'item'), w = el('div', 'who');
    w.appendChild(el('b', '', x.actor)); w.append(' · turn ' + x.turn);
    if (x.authorized_by) w.appendChild(el('span', 'tag', 'by ' + x.authorized_by));
    if ((x.derived_from || []).length) w.appendChild(el('span', 'tag ok', 'used memory'));
    it.append(w, el('div', 'txt', x.decision), el('div', 'meta', 'Why: ' + x.why));
    if (x.outcome) it.appendChild(el('div', 'meta', 'Result: ' + x.outcome));
    dec.appendChild(it);
  }
  const mem = $('tab-memory'); mem.replaceChildren();
  mem.appendChild(el('div', 'meta', `${fmt(d.memory.count)} live lessons and ${fmt(d.memory.facts)} recorded facts. Lessons outlive every agent; the ones that match a situation are read before each decision.`));
  if (!d.memory.lessons.length) mem.appendChild(el('div', 'empty', 'No lessons yet. The Chief Governor writes them in its periodic review.'));
  for (const l of d.memory.lessons) { const it = el('div', 'item'), w = el('div', 'who'); w.appendChild(el('b', '', l.source || 'lesson')); w.append(' · turn ' + l.turn); it.append(w, el('div', 'txt', l.lesson)); mem.appendChild(it); }
}
document.querySelectorAll('.tabs button').forEach((b) => b.addEventListener('click', () => {
  document.querySelectorAll('.tabs button').forEach((x) => x.setAttribute('aria-selected', x === b));
  document.querySelectorAll('.tabbody').forEach((t) => (t.hidden = t.id !== 'tab-' + b.dataset.tab));
}));
$('panelToggle').addEventListener('click', () => {
  const c = $('panel').classList.toggle('collapsed'); document.body.classList.toggle('pcollapsed', c);
  $('panelToggle').setAttribute('aria-expanded', !c); fitView();
});
$('thoughtsChk').addEventListener('change', (e) => document.body.classList.toggle('nothoughts', !e.target.checked));

export function gateButtons(uid) {
  const btns = el('div', 'btns'), out = el('div', 'note'); out.setAttribute('aria-live', 'polite');
  const send = async (decision) => {
    if (btns.dataset.busy) return;                    // a double click cannot send twice
    btns.dataset.busy = '1'; for (const b of btns.querySelectorAll('button')) b.disabled = true;
    out.textContent = 'Sending…';
    const brief = /^brief-(\d+)$/.exec(uid);          // agency drafts have their own gate
    try {
      const r = await fetch(brief ? '/api/v2/brief' : '/api/resume', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Console-Token': localStorage.getItem('ctok') || '' },
        body: JSON.stringify(brief ? { id: +brief[1], decision } : { unit_id: uid, decision }) });
      if (r.status === 401) {
        out.textContent = 'This server needs its console token. Paste it here, then press the button again.';
        const inp = el('input', 'tok'); inp.type = 'password'; inp.placeholder = 'Console token';
        inp.addEventListener('change', () => localStorage.setItem('ctok', inp.value.trim())); out.appendChild(inp); return;
      }
      const j = await r.json().catch(() => ({}));
      // A 200 with ok:false is a refusal, not a success: say what the engine said.
      if (r.ok && j.ok !== false) {
        out.textContent = decision === 'approve' ? (brief ? 'Approved. The delivery is recorded and the writer is paid.' : 'Approved.') : (brief ? 'Sent back for another draft.' : 'Rejected.');
        toast(out.textContent);                        // the item leaves the list, so say it where it stays
        setTimeout(poll1, 300);                        // show the new state now, not at the next poll
      } else { out.textContent = `Not done: ${j.error || 'the engine refused (' + r.status + ')'}.`; toast(out.textContent); }
    } catch (e) {
      out.textContent = 'Not done: the server did not answer. Try again in a moment.'; toast(out.textContent);
    } finally {
      delete btns.dataset.busy; for (const b of btns.querySelectorAll('button')) b.disabled = false;
    }
  };
  const isBrief = /^brief-/.test(uid);
  const ok = el('button', 'btn go', isBrief ? 'Approve and send' : 'Approve'); ok.addEventListener('click', () => send('approve'));
  const no = el('button', 'btn stop', isBrief ? 'Ask for another draft' : 'Reject'); no.addEventListener('click', () => send('reject'));
  btns.append(ok, no); const wrap = el('div'); wrap.append(btns, out); return wrap;
}

// ── the detail card: anything you click explains itself ────────────────────
export let cardFor = null;
export function openCard(pick) {
  if (!D) return;
  cardFor = pick; const body = $('cardBody'); body.replaceChildren(); $('card').hidden = false;
  const t = pick.type;
  if (t === 'agent') {
    const a = D.agents.find((x) => x.uid === pick.id); if (!a) return closeCard();
    body.append(el('h2', '', a.uid), el('div', 'sub', `${roleName(a.role)} · tier ${a.tier} · ${a.task}`));
    const cur = D.tiers[a.tier], next = D.tiers[a.tier + 1];
    if (cur && next && cur.promote_at) body.appendChild(meter(`Next rank: ${roleName(next.name)}`, a.contribution, cur.promote_at));
    else body.appendChild(el('div', 'note', 'Highest rank reached'));
    body.appendChild(meter('Compute used', a.tokens, a.budget));
    body.appendChild(meter('Health', a.health, 100));
    const dc = D.decisions.find((x) => (x.decision || '').startsWith(a.uid + ' → '));
    body.appendChild(el('h3', '', 'Why it is doing this'));
    body.appendChild(el('div', 'why', dc ? dc.why : (D.careers[a.uid] || []).slice(-1)[0]?.detail || a.task));
    if (dc) body.appendChild(el('div', 'note', `Decided by ${dc.actor}, authorised by ${dc.authorized_by || 'policy'}, turn ${dc.turn}` + ((dc.derived_from || []).length ? ` · used memory: ${dc.derived_from.join(', ')}` : '') + (dc.outcome ? ` · result: ${dc.outcome}` : '')));
    body.appendChild(el('h3', '', 'Career'));
    const ul = el('ul', 'tl');
    for (const e of (D.careers[a.uid] || []).slice().reverse()) { const li = el('li', e.event); li.append(el('b', '', e.event), ` · turn ${e.turn} — ${e.detail}`); ul.appendChild(li); }
    body.appendChild(ul);
    const talk = el('a', '', 'Talk to ' + a.uid + ' in the classic chat'); talk.href = '/chats'; body.appendChild(el('div', 'note')).appendChild(talk);
  } else if (t === 'board') {
    const seat = pick.id;
    body.append(el('h2', '', seat || 'The board'), el('div', 'sub', 'Three seats, quorum of two. Each seat reads different evidence.'));
    const votes = D.feed.filter((f) => f.kind === 'vote').slice(-8).reverse();
    if (!votes.length) body.appendChild(el('div', 'empty', 'No votes yet.'));
    for (const v of votes) {
      let txt = v.body;
      if (seat) { const m = new RegExp(seat + ':\\s*(yes|no|abstain)\\s*(\\(([^)]*)\\))?', 'i').exec(v.body); if (m) txt = `${v.body.split(' — ')[0]}: ${m[1]} — ${m[3] || ''}`; }
      const it = el('div', 'item'); it.append(el('div', 'who', ago(v.ts)), el('div', 'txt', txt)); body.appendChild(it);
    }
  } else if (t === 'chief') {
    body.append(el('h2', '', 'Chief Governor'), el('div', 'sub', 'Watches the caps, the pace and the stalls'));
    if (D.stall) body.appendChild(el('div', 'why', 'Stall: ' + D.stall));
    for (const f of D.feed.filter((x) => x.from === 'chief').slice(-6).reverse()) { const it = el('div', 'item'); it.append(el('div', 'who', `${f.kind} · ${ago(f.ts)}`), el('div', 'txt', f.body)); body.appendChild(it); }
  } else if (t === 'memory') {
    body.append(el('h2', '', 'Shared memory'), el('div', 'sub', `${fmt(D.memory.count)} lessons · ${fmt(D.memory.facts)} facts. Agents read the lessons that match their situation before each decision.`));
    for (const l of D.memory.lessons) body.appendChild(el('div', 'why', l.lesson));
    if (!D.memory.lessons.length) body.appendChild(el('div', 'empty', 'No lessons yet.'));
  } else if (t === 'workshop') {
    body.append(el('h2', '', 'Workshop'), el('div', 'sub', 'Apps the agents choose to build in their sandbox'));
    if (!D.workshop.length) body.appendChild(el('div', 'empty', 'No apps yet.'));
    for (const app of D.workshop) {
      const it = el('div', 'item'); it.append(el('div', 'who', `${app.agent} · ${app.status} · ${ago(app.ts)}`), el('div', 'txt', app.title));
      if (app.url && app.status === 'done') { const a = el('a', '', 'Open the app'); a.href = app.url; a.target = '_blank'; a.rel = 'noopener'; it.appendChild(a); }
      body.appendChild(it);
    }
  } else if (t === 'jobs') {
    const J = D.jobs;
    body.append(el('h2', '', 'Client jobs'), el('div', 'sub', `${J.accepted} of ${J.total} accepted · ${J.open} open. A job counts as accepted only when its check passes.`));
    if (!J.items.length) body.appendChild(el('div', 'empty', 'No client jobs yet.'));
    for (const j of J.items.slice().reverse()) { const it = el('div', 'item'); it.append(el('div', 'who', `${j.status}${j.agent ? ' · ' + j.agent : ''}`), el('div', 'txt', j.title)); body.appendChild(it); }
  } else if (t === 'gate') {
    body.append(el('h2', '', 'Your decisions'), el('div', 'sub', 'Anything that cannot be undone waits here for you'));
    if (!D.gate.length) body.appendChild(el('div', 'empty', 'Nothing is waiting for you.'));
    for (const g of D.gate) body.appendChild(gateItem(g));
    if (D.proposals.development || D.proposals.cap) { const a = el('a', '', 'Board proposals are open on the classic home page'); a.href = '/'; body.appendChild(el('div', 'note')).appendChild(a); }
  } else if (t === 'vision') {
    body.append(el('h2', '', D.vision.name), el('div', 'sub', 'The one score every agent works toward'));
    body.appendChild(meter('Progress', D.vision.progress, 100));
    body.appendChild(meter('Compute spent of cap', D.spend.spent, D.spend.cap));
  } else if (t === 'legend') legendCard(body);
  else if (t === 'recap') recapCard(body);
}
// One item at the gate. A draft shows its full text and its checklist, so you read it before it goes out.
// The same item is kept between polls, so a press in flight and its result are not wiped.
const gateCache = new Map();
function gateItem(g, where = 'card') {
  const key = where + '|' + g.unit_id + '|' + g.action;
  if (gateCache.has(key)) return gateCache.get(key);
  if (gateCache.size > 60) gateCache.clear();
  const box = el('div', 'item'); gateCache.set(key, box);
  box.appendChild(el('div', 'txt', g.action));
  if (g.draft) {
    box.appendChild(el('div', 'note', `Written by ${g.writer}, reviewed by ${g.reviewer}`));
    if (g.source === 'template') box.appendChild(el('div', 'why', 'Filled in from the house template, not written by the model. Read it before you send it.'));
    else if (g.source === 'model') box.appendChild(el('div', 'note', 'Written by the model.'));
    box.appendChild(el('pre', 'draft', g.draft));
    const ul = el('ul', 'checks');
    for (const c of g.checks || []) ul.appendChild(el('li', c.ok ? 'ok' : 'no', `${c.ok ? '✓' : '✗'} ${c.name}: ${c.detail}`));
    box.appendChild(ul);
    box.appendChild(el('div', 'note', 'Approving records the delivery. Nothing is sent outside Phoenix yet.'));
  }
  box.appendChild(gateButtons(g.unit_id));
  return box;
}
function meter(label, v, max) {
  const m = el('div', 'meter'), l = el('div', 'l'); l.append(el('span', '', label), el('span', '', `${fmt(v)} / ${fmt(max)}`));
  const b = el('div', 'b'), i = el('i'); i.style.width = pct(v, max) + '%'; b.appendChild(i); m.append(l, b); return m;
}
export function closeCard() { $('card').hidden = true; cardFor = null; }
$('cardClose').addEventListener('click', closeCard);
addEventListener('keydown', (e) => { if (e.key === 'Escape') closeCard(); });

// "What am I looking at?" — every shape in this view, named
function legendCard(body) {
  body.append(el('h2', '', 'What am I looking at?'), el('div', 'sub', view.intro));
  for (const [hex, name, meaning] of view.legend) {
    const it = el('div', 'item'), w = el('div', 'who'), dot = el('span', 'dot'); dot.style.background = css(hex);
    w.append(dot, el('b', '', name)); it.append(w, el('div', 'txt', meaning)); body.appendChild(it);
  }
  body.appendChild(el('div', 'note', 'Click anything in the scene to see what it is and why it is doing that. Anything that waits for your decision is under “Needs you” in the top bar.'));
  const rb = el('button', 'btn', 'Show the recap'); rb.addEventListener('click', () => openCard({ type: 'recap' })); body.appendChild(rb);
}
// Recap — the three questions a human needs answered
function recapCard(body) {
  body.append(el('h2', '', 'Recap'), el('div', 'sub', `From the last ${D.decisions.length} decisions and ${D.feed.length} messages the engine kept`));
  body.appendChild(el('h3', '', 'What moved the goal'));
  const gains = D.decisions.filter((x) => /\+\d/.test(x.outcome || ''));
  const J0 = D.jobs; if (J0 && J0.total) body.appendChild(el('div', 'why', `${J0.accepted} client briefs delivered, ${J0.open} in progress, ${J0.items.filter((j) => j.status === 'rejected').length} returned to the client.`));
  const byRes = {}; for (const g of gains) { const m = /\+([\d,]+)\s*(\w+)/.exec(g.outcome); if (m) byRes[m[2]] = (byRes[m[2]] || 0) + +m[1].replace(/,/g, ''); }
  body.appendChild(el('div', 'why', `The vision is at ${D.vision.progress}%. ` + (Object.keys(byRes).length ? 'Measured results: ' + Object.entries(byRes).map(([k, v]) => `+${fmt(v)} ${k}`).join(', ') + '.' : 'No measured gains in this window.')));
  const top = D.agents.slice().sort((a, b) => b.contribution - a.contribution)[0];
  if (top) body.appendChild(el('div', 'note', `Top contributor: ${top.uid} (${roleName(top.role)}, ${fmt(top.contribution)} points).`));
  const J = D.jobs; if (J && J.total) body.appendChild(el('div', 'note', `Client jobs: ${J.accepted} of ${J.total} accepted, ${J.open} open.`));
  body.appendChild(el('h3', '', 'What got stuck'));
  const talks = D.feed.filter((f) => f.kind === 'talk' && !/^acting on/.test(f.body)); const heard = talks.filter((f) => f.heard).length;
  const stuck = [];
  if (D.stall) stuck.push('Stall: ' + D.stall);
  if (talks.length) stuck.push(`${talks.length - heard} of ${talks.length} tips were not acted on.`);
  if (D.spend.cap && D.spend.spent >= D.spend.cap) stuck.push('Compute spend is at the cap, so new agents cannot join.');
  if (!stuck.length) stuck.push('Nothing is blocked right now.');
  for (const s of stuck) body.appendChild(el('div', 'why', s));
  body.appendChild(el('h3', '', 'What needs you'));
  if (!D.gate.length && !D.proposals.development && !D.proposals.cap) body.appendChild(el('div', 'why', 'Nothing. The team can carry on without you.'));
  for (const g of D.gate) body.appendChild(gateItem(g));
  if (D.proposals.development || D.proposals.cap) { const a = el('a', '', 'Open board proposals on the classic home page'); a.href = '/'; body.appendChild(el('div', 'note')).appendChild(a); }
  if (D.settlement) body.appendChild(el('div', 'note', D.settlement.paused
    ? 'The old food, wood and gold world is paused while the agency runs (set SETTLEMENT=1 to bring it back).'
    : `The old settlement world (“${D.settlement.vision}”) still runs underneath. Its activity is hidden here` + (D.settlement.gate ? `, and ${D.settlement.gate} of its decisions wait on the classic console.` : '.')));
}
$('legendBtn').addEventListener('click', () => openCard({ type: 'legend' }));
$('needsBtn').addEventListener('click', () => openCard({ type: 'gate' }));
$('recapBtn').addEventListener('click', () => openCard({ type: 'recap' }));

// picking
const ray = new THREE.Raycaster(), mouse = new THREE.Vector2();
let downAt = null;
if (renderer) {
  renderer.domElement.addEventListener('pointerdown', (e) => (downAt = [e.clientX, e.clientY]));
  renderer.domElement.addEventListener('pointerup', (e) => {
    if (!downAt || Math.hypot(e.clientX - downAt[0], e.clientY - downAt[1]) > 6) return;
    mouse.set((e.clientX / innerWidth) * 2 - 1, -(e.clientY / innerHeight) * 2 + 1);
    ray.setFromCamera(mouse, camera);
    const hit = ray.intersectObjects(scene.children, true).find((h) => h.object.userData.pick);
    if (hit) openCard(hit.object.userData.pick); else closeCard();
  });
}

// ── camera: rooms, fitting beside the panel, phones ────────────────────────
let fly = null;
function zoneView(key) {
  const z = view.zones[key], a = camera.aspect, k = a < 1.3 ? Math.min(2.4, 1.3 / a) : 1;
  return [z.target, z.target.clone().add(z.pos.clone().sub(z.target).multiplyScalar(k))];
}
function fitView() {
  const w = innerWidth, h = innerHeight, panel = $('panel').getBoundingClientRect();
  document.documentElement.style.setProperty('--topH', $('top').offsetHeight + 'px');
  camera.aspect = w / h;
  if (w > 820) camera.setViewOffset(w + panel.width, h, panel.width, 0, w, h);
  else { const ph = h - panel.top; camera.setViewOffset(w, h + ph, 0, ph, w, h); }
  camera.updateProjectionMatrix(); renderer && renderer.setSize(w, h);
}

// ── replay ─────────────────────────────────────────────────────────────────
let replaying = false, replayQ = [], replayClock = 0;
function updateReplayRange() {
  if (replaying || !history.length) return;
  $('replayRange').dataset.span = Date.now() / 1000 - Math.min(...history.map((h) => h.ts || Infinity));
  if (+$('replayRange').value === 100) $('replayLbl').textContent = 'Live';
}
$('replayRange').addEventListener('input', (e) => {
  const v = +e.target.value, span = +e.target.dataset.span || 0;
  $('replayLbl').textContent = v === 100 ? 'Live' : `from ${Math.round(span * (1 - v / 100) / 60)} min ago`;
});
$('replayBtn').addEventListener('click', () => {
  if (replaying) return stopReplay();
  const v = +$('replayRange').value, span = +$('replayRange').dataset.span || 0;
  const from = v === 100 ? Date.now() / 1000 - 600 : Date.now() / 1000 - span * (1 - v / 100);
  replayQ = history.filter((h) => h.ts >= from).sort((a, b) => a.ts - b.ts);
  if (!replayQ.length) return toast('Nothing recorded in that window');
  replaying = true; queue = []; replayClock = 0; $('replayBtn').textContent = 'Stop';
  toast(`Replaying ${replayQ.length} events`);
});
function stopReplay() { replaying = false; replayQ = []; $('replayBtn').textContent = 'Replay'; $('replayLbl').textContent = 'Live'; $('replayRange').value = 100; }
function tickReplay(dt) {
  if (!replaying) return;
  replayClock -= dt; if (replayClock > 0) return;
  const ev = replayQ.shift(); if (!ev) return stopReplay();
  $('replayLbl').textContent = 'at ' + new Date(ev.ts * 1000).toLocaleTimeString();
  play(ev);
  const next = replayQ[0]; replayClock = next ? Math.min(2.2, Math.max(0.5, (next.ts - ev.ts) / 6)) : 0;
}

// ── the frame loop ─────────────────────────────────────────────────────────
const timer = new THREE.Timer(), tmp = new THREE.Vector3();
export function project(p, y, elx) {
  tmp.copy(p).setY(p.y + y).project(camera);
  if (tmp.z > 1 || tmp.x < -1.2 || tmp.x > 1.2 || tmp.y < -1.2 || tmp.y > 1.2) { elx.style.display = 'none'; return false; }
  elx.style.display = '';
  elx._sx = (tmp.x * 0.5 + 0.5) * innerWidth; elx._sy = (-tmp.y * 0.5 + 0.5) * innerHeight; elx._d = tmp.z;
  elx.style.transform = `translate(${elx._sx}px, ${elx._sy}px) translate(-50%, -100%)`; return true;
}
// Labels that would overlap on screen are stacked instead: the selected one and the
// nearest keep their place, and each other label moves up just above the one it hits.
function declutter() {
  const vis = labels.filter((L) => L.el.style.display !== 'none' && L.el._sx != null)
    .sort((a, b) => ((cardFor && cardFor.id === b.id) - (cardFor && cardFor.id === a.id)) || a.el._d - b.el._d);
  const placed = [], top = $('zones').getBoundingClientRect().bottom;   // nothing hides under the top bar
  for (const L of vis) {
    const w = L.el.offsetWidth, h = L.el.offsetHeight, x0 = L.el._sx - w / 2, x1 = L.el._sx + w / 2;
    let y = L.el._sy;
    for (let k = 0; k < 4; k++) {
      const hit = placed.find((r) => x0 < r[2] && x1 > r[0] && y - h < r[3] && y > r[1]);
      if (!hit) break;
      y = hit[1] - 2;
    }
    if (y - h < top) { L.el.style.display = 'none'; continue; }
    placed.push([x0, y - h, x1, y]);
    if (y !== L.el._sy) L.el.style.transform = `translate(${L.el._sx}px, ${y}px) translate(-50%, -100%)`;
  }
}
function frame() {
  timer.update(); const dt = Math.min(timer.getDelta(), 0.05), now = performance.now();
  if (fly) {
    fly.k = Math.min(1, fly.k + dt / 1.1); const e = 1 - (1 - fly.k) ** 3;
    camera.position.lerpVectors(fly.p0, fly.p, e); if (controls) controls.target.lerpVectors(fly.t0, fly.t, e);
    if (fly.k >= 1) fly = null;
  }
  controls && controls.update();
  drain(dt); tickReplay(dt);
  view.frame(dt, now);
  for (const L of labels) {
    const p = L.getPos(); if (!p) { L.el.style.display = 'none'; continue; }
    if (project(p, L.lift, L.el)) L.el.lastChild.style.display = camera.position.distanceTo(p) < 26 || (cardFor && cardFor.id === L.id) ? '' : 'none';
  }
  declutter();
  for (let i = bubbles.length - 1; i >= 0; i--) {
    const b = bubbles[i], p = b.getPos();
    if (now > b.until || !p) { b.el.style.opacity = 0; if (now > b.until + 450 || !p) { b.el.remove(); bubbles.splice(i, 1); continue; } }
    project(p, b.lift, b.el);
  }
  for (let i = fx.length - 1; i >= 0; i--) { const f = fx[i]; f.t += dt; const k = Math.min(1, f.t / f.dur); f.step(k, dt); if (k >= 1) { f.end(); fx.splice(i, 1); } }
  renderer && renderer.render(scene, camera);
}

// ── start a view ───────────────────────────────────────────────────────────
export function start(createView) {
  view = createView();
  const nav = $('zones'); nav.replaceChildren();
  for (const [key, z] of Object.entries(view.zones)) {
    const b = el('button', '', z.label); b.dataset.zone = key; b.addEventListener('click', () => { const [t, p] = zoneView(key); fly = { t0: controls ? controls.target.clone() : t, p0: camera.position.clone(), t, p, k: 0 }; });
    nav.appendChild(b);
  }
  const other = view.name === 'atrium' ? 'office' : 'atrium';
  const sw = $('viewSwitch'); sw.textContent = other === 'atrium' ? 'Atrium view' : 'Office view';
  sw.href = '/v2?view=' + other + (Q.get('q') ? '&q=' + Q.get('q') : '');
  TITLE = `${view.title} — Phoenix 2.0`; document.title = TITLE;
  addEventListener('resize', fitView); fitView();
  const [t, p] = zoneView(Object.keys(view.zones)[0]); camera.position.copy(p); controls && controls.target.copy(t);
  if (renderer) renderer.setAnimationLoop(frame);
  window.__office = { get data() { return D; }, play, view };
  poll();
}

// ── formatters ─────────────────────────────────────────────────────────────
export function fmt(n) { return n == null ? '–' : typeof n === 'number' ? n.toLocaleString() : String(n); }
export function pct(a, b) { return b ? Math.min(100, Math.round((a / b) * 100)) : 0; }
export function clip(s, n) { s = String(s ?? ''); return s.length > n ? s.slice(0, n - 1) + '…' : s; }
export function ago(ts) { if (!ts) return ''; const s = Math.max(0, Date.now() / 1000 - ts); return s < 60 ? Math.round(s) + 's ago' : s < 3600 ? Math.round(s / 60) + 'm ago' : Math.round(s / 3600) + 'h ago'; }
