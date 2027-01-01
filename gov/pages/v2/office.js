// Phoenix 2.0 — the agent office.
// Three.js r188 (WebGPURenderer; it falls back to WebGL2 by itself where WebGPU is missing).
// Everything that moves here is driven by /api/v2/office: real agents, real messages,
// real decisions, real lessons. Nothing is scripted.
import * as THREE from 'three/webgpu';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

const $ = (id) => document.getElementById(id);
const Q = new URLSearchParams(location.search);
const LOW = Q.get('q') === 'low' || (Q.get('q') !== 'high' && (innerWidth < 820 || (navigator.hardwareConcurrency || 8) <= 4));
const REDUCED = matchMedia('(prefers-reduced-motion: reduce)').matches;
const POLL_MS = 2500;

// ── palette ─────────────────────────────────────────────────────────────────
const C = {
  floor: 0x6a5039, rug: 0x4a3a2c, wall: 0x2b221a, trim: 0x4a3a2a, desk: 0x6b5139, deskTop: 0x8a6a4a,
  glass: 0x9cc7d6, gold: 0xe0b252, green: 0x7cc47f, red: 0xe0654f, blue: 0x7fb3d5, amber: 0xf0a23a,
  villager: 0x7fb3d5, foreman: 0xe0b252, delegate: 0xd98b5f, steward: 0xc48bd9, leader: 0xf1e6d4,
  Prudence: 0x5fb3a1, Growth: 0x8bc34a, Ledger: 0xd4a94a, chief: 0xa78bfa, herald: 0xe0654f, worker: 0x9ad0c2,
};
const css = (hex) => '#' + hex.toString(16).padStart(6, '0');
const roleColor = (role) => C[role] ?? C.villager;

// ── renderer, scene, camera ─────────────────────────────────────────────────
const stage = $('stage');
let renderer;
try {
  renderer = new THREE.WebGPURenderer({ antialias: !LOW, powerPreference: 'high-performance' });
  await renderer.init();
} catch (e) {
  fatal('This page needs a browser with WebGPU or WebGL 2. The activity panel on the right still works.');
  renderer = null;
}
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x120e0a);
scene.fog = new THREE.Fog(0x120e0a, 130, 280);
const camera = new THREE.PerspectiveCamera(42, innerWidth / innerHeight, 0.1, 400);
let controls = null;
if (renderer) {
  renderer.setPixelRatio(Math.min(devicePixelRatio, LOW ? 1.25 : 1.75));
  renderer.setSize(innerWidth, innerHeight);
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.shadowMap.enabled = !LOW;
  renderer.shadowMap.type = THREE.PCFShadowMap;
  stage.appendChild(renderer.domElement);
  controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.maxPolarAngle = Math.PI * 0.42;
  controls.minDistance = 8; controls.maxDistance = 120;
  controls.target.set(0, 0, -1);
}
camera.position.set(0, 35, 40);

// lights: a warm evening office
scene.add(new THREE.HemisphereLight(0xfff1dc, 0x4a3522, 2.0));
const sun = new THREE.DirectionalLight(0xffe2b0, 3.0);
sun.position.set(-18, 34, 20);
sun.castShadow = !LOW;
sun.shadow.mapSize.set(2048, 2048);
Object.assign(sun.shadow.camera, { left: -28, right: 28, top: 22, bottom: -22, near: 1, far: 90 });
scene.add(sun);

// ── helpers ─────────────────────────────────────────────────────────────────
const M = {};          // shared materials
const mat = (hex, o = {}) => (M[hex + JSON.stringify(o)] ??= new THREE.MeshStandardMaterial({ color: hex, roughness: 0.75, ...o }));
function box(w, h, d, color, x, y, z, o) {
  const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), typeof color === 'number' ? mat(color, o) : color);
  m.position.set(x, y, z); m.castShadow = !LOW; m.receiveShadow = true;
  scene.add(m); return m;
}
function textTexture(lines, { w = 512, h = 128, size = 44, color = '#f1e6d4', bg = null, align = 'center' } = {}) {
  const cv = document.createElement('canvas'); cv.width = w; cv.height = h;
  const g = cv.getContext('2d');
  if (bg) { g.fillStyle = bg; g.fillRect(0, 0, w, h); }
  g.fillStyle = color; g.textAlign = align; g.textBaseline = 'middle';
  const arr = Array.isArray(lines) ? lines : [lines];
  arr.forEach((ln, i) => {
    const s = typeof ln === 'object' ? ln : { t: ln };
    g.font = `${s.bold ? 600 : 400} ${s.size || size}px ui-monospace, Menlo, monospace`;
    g.fillStyle = s.color || color;
    g.fillText(s.t, align === 'center' ? w / 2 : 24, (h / (arr.length + 1)) * (i + 1));
  });
  const t = new THREE.CanvasTexture(cv); t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 4;
  return t;
}
function floorLabel(text, x, z, w = 8) {
  const m = new THREE.Mesh(new THREE.PlaneGeometry(w, w / 4),
    new THREE.MeshBasicMaterial({ map: textTexture(text, { color: 'rgba(241,230,212,.55)' }), transparent: true, depthWrite: false }));
  m.rotation.x = -Math.PI / 2; m.position.set(x, 0.03, z); scene.add(m);
}
const V3 = (x, y, z) => new THREE.Vector3(x, y, z);

// ── the building ────────────────────────────────────────────────────────────
// Plan (metres; x right, z towards the viewer):
//   boardroom (NW)   vision wall (N)   governor office (NE)
//   memory library (W)   work floor (centre)   workshop (E)
//                       your desk — the human gate (S), entrance (SW)
const FLOOR = { w: 46, d: 32 };
const floor = new THREE.Mesh(new THREE.PlaneGeometry(FLOOR.w, FLOOR.d), mat(C.floor, { roughness: 0.9 }));
floor.rotation.x = -Math.PI / 2; floor.receiveShadow = true; scene.add(floor);
const rug = (w, d, x, z, color) => { const r = new THREE.Mesh(new THREE.PlaneGeometry(w, d), mat(color, { roughness: 1 })); r.rotation.x = -Math.PI / 2; r.position.set(x, 0.01, z); r.receiveShadow = true; scene.add(r); };
rug(13, 9, -15, -10, 0x2c3a33);      // boardroom
rug(13, 9, 15, -10, 0x2f2a3d);       // governor
rug(9, 12, -17.5, 3, 0x33291f);      // library
rug(9, 12, 17.5, 3, 0x1f3033);       // workshop
rug(22, 13.5, 0, 3.2, C.rug);        // work floor
rug(10, 4, 0, 12.8, 0x3d2a22);       // gate

// outer walls (north + sides), low so the camera sees in
box(FLOOR.w, 3.2, 0.3, C.wall, 0, 1.6, -FLOOR.d / 2);
box(0.3, 1.2, FLOOR.d, C.wall, -FLOOR.w / 2, 0.6, 0);
box(0.3, 1.2, FLOOR.d, C.wall, FLOOR.w / 2, 0.6, 0);
// glass partitions for the two rooms
const glassMat = new THREE.MeshStandardMaterial({ color: C.glass, transparent: true, opacity: 0.16, roughness: 0.1, metalness: 0.1, depthWrite: false });
for (const sx of [-1, 1]) {
  box(12.6, 2.4, 0.08, glassMat, sx * 15.2, 1.2, -5.3);         // front glass
  box(0.08, 2.4, 10.4, glassMat, sx * 8.9, 1.2, -10.5);         // inner glass
  box(12.6, 0.08, 0.12, C.trim, sx * 15.2, 2.4, -5.3);
}
floorLabel('BOARDROOM', -15, -6.3, 7);
floorLabel('GOVERNOR', 15, -6.3, 7);
floorLabel('MEMORY', -17.5, 8.4, 6);
floorLabel('WORKSHOP', 17.5, 8.4, 6);
floorLabel('YOUR DESK · THE GATE', 0, 14.6, 9);
floorLabel('ENTRANCE', -17, 14.6, 5);

// the vision wall: one big screen of the score that governs everything
const screenCanvas = document.createElement('canvas'); screenCanvas.width = 1024; screenCanvas.height = 384;
const screenTex = new THREE.CanvasTexture(screenCanvas); screenTex.colorSpace = THREE.SRGBColorSpace;
const screen = new THREE.Mesh(new THREE.PlaneGeometry(14, 5.25), new THREE.MeshBasicMaterial({ map: screenTex }));
screen.position.set(0, 3.2, -FLOOR.d / 2 + 0.2); scene.add(screen);
box(14.4, 5.6, 0.2, 0x0c0907, 0, 3.2, -FLOOR.d / 2 + 0.08);
screen.userData.pick = { type: 'vision' };
function drawScreen(d) {
  const g = screenCanvas.getContext('2d'), W = 1024, H = 384;
  g.fillStyle = '#0f0c09'; g.fillRect(0, 0, W, H);
  g.fillStyle = '#a8977f'; g.font = '28px ui-monospace, Menlo, monospace'; g.fillText('THE VISION', 40, 56);
  g.fillStyle = '#f1e6d4'; g.font = '600 46px ui-monospace, Menlo, monospace';
  g.fillText((d.vision.name || '').slice(0, 34), 40, 116);
  const p = Math.max(0, Math.min(100, d.vision.progress || 0));
  g.fillStyle = 'rgba(241,230,212,.12)'; g.fillRect(40, 150, 944, 28);
  g.fillStyle = d.vision.goal_met ? '#7cc47f' : '#e0b252'; g.fillRect(40, 150, 9.44 * p, 28);
  g.fillStyle = '#f1e6d4'; g.font = '600 64px ui-monospace, Menlo, monospace'; g.fillText(p + '%', 40, 262);
  g.font = '30px ui-monospace, Menlo, monospace'; g.fillStyle = '#a8977f';
  const w = d.world || {};
  g.fillText(`${w.age || ''}  ·  food ${fmt(w.food)}  wood ${fmt(w.wood)}  gold ${fmt(w.gold)}`, 260, 240);
  g.fillText(`turn ${fmt(d.turn)}  ·  ${d.agents.length} at work  ·  ${d.retired} retired  ·  ${fmt(d.memory.count)} lessons`, 260, 290);
  if (d.stall) { g.fillStyle = '#e0654f'; g.fillText('Stalled: ' + String(d.stall).slice(0, 52), 40, 350); }
  screenTex.needsUpdate = true;
}

// boardroom: a round table with three fixed seats
const boardCentre = V3(-15, 0, -10.5);
const table = new THREE.Mesh(new THREE.CylinderGeometry(2.3, 2.3, 0.12, 40), mat(C.deskTop, { roughness: 0.4 }));
table.position.set(boardCentre.x, 0.82, boardCentre.z); table.castShadow = table.receiveShadow = true; scene.add(table);
box(0.5, 0.8, 0.5, C.desk, boardCentre.x, 0.4, boardCentre.z);
const tableLight = new THREE.Mesh(new THREE.CylinderGeometry(0.5, 0.5, 0.04, 24), new THREE.MeshStandardMaterial({ color: 0x222222, emissive: C.gold, emissiveIntensity: 0.15 }));
tableLight.position.set(boardCentre.x, 0.9, boardCentre.z); scene.add(tableLight);
tableLight.userData.pick = { type: 'board' }; table.userData.pick = { type: 'board' };

// governor's office
box(3.4, 0.1, 1.5, C.deskTop, 15, 0.8, -11.5); box(3.2, 0.78, 1.3, C.desk, 15, 0.39, -11.5);

// the memory library: two bookcases whose shelves fill with real lessons
const shelves = [];
for (const z of [-1.5, 5]) {
  box(0.6, 3.2, 5.4, C.desk, -21.6, 1.6, z);
  for (let i = 0; i < 4; i++) { const y = 0.5 + i * 0.75; box(0.62, 0.06, 5.4, C.deskTop, -21.5, y - 0.05, z); shelves.push({ y, z }); }
}
const BOOKS = 96;
const bookGeo = new THREE.BoxGeometry(0.34, 0.5, 0.14);
const books = new THREE.InstancedMesh(bookGeo, new THREE.MeshStandardMaterial({ roughness: 0.7 }), BOOKS);
books.count = 0; books.castShadow = !LOW; scene.add(books);
const bookSlot = (i) => { const s = shelves[Math.floor(i / 12) % shelves.length]; return V3(-21.35, s.y + 0.22, s.z - 2.4 + (i % 12) * 0.42); };
const bookHues = [0xb5523b, 0x3f7a6b, 0xc49a3a, 0x5b6ea8, 0x8a5a9a, 0x6f8a3a];
function setBooks(n) {
  n = Math.min(BOOKS, n);
  const mtx = new THREE.Matrix4(), col = new THREE.Color();
  for (let i = books.count; i < n; i++) {
    mtx.makeTranslation(bookSlot(i)); books.setMatrixAt(i, mtx);
    books.setColorAt(i, col.setHex(bookHues[i % bookHues.length]));
  }
  books.count = n; books.instanceMatrix.needsUpdate = true; if (books.instanceColor) books.instanceColor.needsUpdate = true;
}
const libraryDesk = box(2.6, 0.1, 1.2, C.deskTop, -17, 0.8, 2.5); box(2.4, 0.78, 1.0, C.desk, -17, 0.39, 2.5);
libraryDesk.userData.pick = { type: 'memory' };
const libraryPoint = V3(-19.6, 0, 2.5);

// the workshop: benches where agents build apps in their sandbox
const benches = [];
for (let i = 0; i < 3; i++) {
  const z = -1 + i * 3.6;
  const b = box(3.2, 0.1, 1.4, 0x55606a, 18.5, 0.95, z); box(3.0, 0.9, 1.2, 0x3a4048, 18.5, 0.45, z);
  b.userData.pick = { type: 'workshop' }; benches.push(V3(18.5, 1.0, z));
}
const appMeshes = [];
const workshopEmpty = new THREE.Mesh(new THREE.PlaneGeometry(6, 1.5), new THREE.MeshBasicMaterial({ map: textTexture('No apps yet', { color: 'rgba(241,230,212,.45)' }), transparent: true, depthWrite: false }));
workshopEmpty.rotation.x = -Math.PI / 2; workshopEmpty.position.set(17.5, 0.04, 6.2); scene.add(workshopEmpty);

// your desk: the human gate
const gateDesk = box(6, 1.1, 1.2, 0x5a3b2c, 0, 0.55, 12.6);
box(6.2, 0.08, 1.4, C.deskTop, 0, 1.12, 12.6);
gateDesk.userData.pick = { type: 'gate' };
const beaconMat = new THREE.MeshStandardMaterial({ color: 0x331a14, emissive: C.red, emissiveIntensity: 0 });
const beacon = new THREE.Mesh(new THREE.CylinderGeometry(0.25, 0.3, 0.5, 20), beaconMat);
beacon.position.set(2.3, 1.42, 12.6); scene.add(beacon); beacon.userData.pick = { type: 'gate' };
const beaconLight = new THREE.PointLight(C.red, 0, 10); beaconLight.position.set(2.3, 2.2, 12.6); scene.add(beaconLight);
const gatePoint = V3(0, 0, 11.2);
const doorPoint = V3(-17, 0, 15.5);

// ── the work floor: desks assigned once per agent, so nobody changes seats ──
const COLS = 5, COLW = 4.4, ROWD = 3.4, FX = -8.8, FZ = -1.5;
const slotOf = new Map(); const freeSlots = [];
function deskPos(slot) { return V3(FX + (slot % COLS) * COLW, 0, FZ + Math.floor(slot / COLS) * ROWD); }
function takeSlot(uid) {
  if (slotOf.has(uid)) return slotOf.get(uid);
  freeSlots.sort((a, b) => a - b);
  const s = freeSlots.length ? freeSlots.shift() : slotOf.size + freeSlots.length;
  slotOf.set(uid, s); return s;
}

// ── people ──────────────────────────────────────────────────────────────────
const bodyGeo = new THREE.CapsuleGeometry(0.3, 0.62, 6, 14);
const headGeo = new THREE.SphereGeometry(0.26, 20, 14);
const ringGeo = new THREE.RingGeometry(0.42, 0.52, 32);
const people = new Map();     // id → person
function makePerson(id, color, { label = id, seated = false } = {}) {
  const g = new THREE.Group();
  const body = new THREE.Mesh(bodyGeo, mat(color, { roughness: 0.6 })); body.position.y = 0.62; body.castShadow = !LOW;
  const head = new THREE.Mesh(headGeo, mat(0xe8c9a0, { roughness: 0.7 })); head.position.y = 1.36; head.castShadow = !LOW;
  const ring = new THREE.Mesh(ringGeo, new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.8, depthWrite: false }));
  ring.rotation.x = -Math.PI / 2; ring.position.y = 0.02;
  g.add(body, head, ring); scene.add(g);
  const p = { id, g, body, head, ring, color, path: [], speed: 3.2, seated, home: V3(0, 0, 0), face: 0, busy: 0, t: Math.random() * 10 };
  for (const m of [body, head]) m.userData.pick = { type: 'person', id };
  p.el = document.createElement('div'); p.el.className = 'lbl';
  p.nameEl = document.createElement('div'); p.nameEl.className = 'n';
  p.thoughtEl = document.createElement('div'); p.thoughtEl.className = 't';
  p.el.append(p.nameEl, p.thoughtEl); $('labels').appendChild(p.el);
  setName(p, label);
  people.set(id, p); return p;
}
function setName(p, text, rank) {
  p.nameEl.textContent = text;
  if (rank) { const i = document.createElement('i'); i.textContent = ' ' + rank; p.nameEl.appendChild(i); }
}
function removePerson(p) { scene.remove(p.g); p.el.remove(); people.delete(p.id); }
function walkTo(p, pts, then) { p.path = pts.map((v) => v.clone()); p.then = then; }

// The board, the governor and a worker desk per agent.
const seats = { Prudence: -Math.PI * 0.75, Growth: -Math.PI * 0.25, Ledger: Math.PI * 0.5 };
for (const [name, a] of Object.entries(seats)) {
  const p = makePerson(name, C[name], { label: name });
  p.home.set(boardCentre.x + Math.cos(a) * 3.0, 0, boardCentre.z + Math.sin(a) * 3.0);
  p.g.position.copy(p.home); p.face = Math.atan2(boardCentre.x - p.home.x, boardCentre.z - p.home.z);
  p.kind = 'board';
}
const chief = makePerson('chief', C.chief, { label: 'Chief Governor' });
chief.home.set(15, 0, -12.9); chief.g.position.copy(chief.home); chief.face = 0; chief.kind = 'chief';

const desks = new Map();     // uid → {group, monitor}
function makeDesk(uid, slot, tier) {
  const pos = deskPos(slot), g = new THREE.Group(); g.position.copy(pos);
  const w = 1.7 + Math.min(tier, 4) * 0.25;
  const top = new THREE.Mesh(new THREE.BoxGeometry(w, 0.08, 1.0), mat(C.deskTop, { roughness: 0.5 })); top.position.y = 0.78;
  const legs = new THREE.Mesh(new THREE.BoxGeometry(w - 0.1, 0.76, 0.9), mat(C.desk)); legs.position.y = 0.38;
  const monMat = new THREE.MeshStandardMaterial({ color: 0x101418, emissive: C.blue, emissiveIntensity: 0.6 });
  const mon = new THREE.Mesh(new THREE.BoxGeometry(0.9, 0.55, 0.05), monMat); mon.position.set(0, 1.15, -0.3);
  const chair = new THREE.Mesh(new THREE.BoxGeometry(0.6, 0.5, 0.6), mat(0x2b2b2b)); chair.position.set(0, 0.25, 0.85);
  for (const m of [top, legs, mon, chair]) { m.castShadow = !LOW; m.receiveShadow = true; m.userData.pick = { type: 'person', id: uid }; }
  g.add(top, legs, mon, chair); scene.add(g);
  const d = { g, monMat, tier, pos }; desks.set(uid, d); return d;
}
function seatOf(uid) { return desks.get(uid).pos.clone().add(V3(0, 0, 0.85)); }
function standOf(uid) { return desks.get(uid).pos.clone().add(V3(0.0, 0, 1.7)); }
function floorRoute(fromUid, toPoint) {
  // stand up, step into the aisle beside your desk, walk the aisle, then across
  const s = standOf(fromUid), aisleX = s.x + COLW / 2;
  return [s, V3(aisleX, 0, s.z), V3(aisleX, 0, toPoint.z), toPoint];
}

// ── effects: message arcs, ripples, flying books, bursts ────────────────────
const fx = [];
const orbGeo = new THREE.SphereGeometry(0.16, 12, 10);
function arc(from, to, color, dur = 1.3, onDone) {
  const orb = new THREE.Mesh(orbGeo, new THREE.MeshBasicMaterial({ color }));
  const trailPts = new Float32Array(3 * 24);
  const tg = new THREE.BufferGeometry(); tg.setAttribute('position', new THREE.BufferAttribute(trailPts, 3));
  const trail = new THREE.Line(tg, new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.7 }));
  scene.add(orb, trail);
  const a = from.clone().setY(from.y + 1.6), b = to.clone().setY(to.y + 1.6);
  const mid = a.clone().lerp(b, 0.5).setY(Math.max(a.y, b.y) + 2 + a.distanceTo(b) * 0.15);
  const at = (t) => V3((1 - t) ** 2 * a.x + 2 * (1 - t) * t * mid.x + t * t * b.x, (1 - t) ** 2 * a.y + 2 * (1 - t) * t * mid.y + t * t * b.y, (1 - t) ** 2 * a.z + 2 * (1 - t) * t * mid.z + t * t * b.z);
  fx.push({ t: 0, dur: REDUCED ? 0.01 : dur, step(k) {
    orb.position.copy(at(k));
    for (let i = 0; i < 24; i++) { const v = at(Math.max(0, k - i * 0.012)); trailPts.set([v.x, v.y, v.z], i * 3); }
    tg.attributes.position.needsUpdate = true;
  }, end() { scene.remove(orb, trail); tg.dispose(); onDone && onDone(); } });
}
function ripple(at, color, size = 18) {
  const m = new THREE.Mesh(new THREE.RingGeometry(0.9, 1, 64), new THREE.MeshBasicMaterial({ color, transparent: true, depthWrite: false, side: THREE.DoubleSide }));
  m.rotation.x = -Math.PI / 2; m.position.set(at.x, 0.05, at.z); scene.add(m);
  fx.push({ t: 0, dur: 2.4, step(k) { m.scale.setScalar(1 + k * size); m.material.opacity = 0.8 * (1 - k); }, end() { scene.remove(m); m.geometry.dispose(); } });
}
function burst(p, color) {
  const parts = [];
  for (let i = 0; i < 18; i++) {
    const m = new THREE.Mesh(orbGeo, new THREE.MeshBasicMaterial({ color })); m.scale.setScalar(0.5);
    m.position.copy(p.g.position).setY(1.6); scene.add(m);
    parts.push({ m, v: V3((Math.random() - 0.5) * 4, 3 + Math.random() * 3, (Math.random() - 0.5) * 4) });
  }
  fx.push({ t: 0, dur: 1.6, step(k, dt) { for (const q of parts) { q.v.y -= 9 * dt; q.m.position.addScaledVector(q.v, dt); } }, end() { parts.forEach((q) => scene.remove(q.m)); } });
}
function pulse(p, color) {
  const m = new THREE.Mesh(ringGeo, new THREE.MeshBasicMaterial({ color, transparent: true, depthWrite: false }));
  m.rotation.x = -Math.PI / 2; m.position.copy(p.g.position).setY(0.04); scene.add(m);
  fx.push({ t: 0, dur: 1.2, step(k) { m.scale.setScalar(1 + k * 3); m.material.opacity = 1 - k; }, end() { scene.remove(m); } });
}

// ── HTML overlay: speech bubbles and toasts ─────────────────────────────────
const bubbles = [];
function say(p, text, { kind = '', cls = '', wire = '', enc = false, ms = 5200 } = {}) {
  if (!p) return;
  bubbles.filter((b) => b.p === p).forEach((b) => (b.until = 0));
  const el = document.createElement('div'); el.className = 'bubble ' + cls;
  if (kind) { const k = document.createElement('span'); k.className = 'k'; k.textContent = kind; el.appendChild(k); }
  if (wire) { const w = document.createElement('span'); w.className = 'w'; w.textContent = (enc ? '🔒 ' : '') + clip(wire, 90); el.appendChild(w); }
  el.appendChild(document.createTextNode(clip(text, 150)));
  $('labels').appendChild(el);
  bubbles.push({ p, el, until: performance.now() + ms });
}
function toast(text) {
  const el = document.createElement('div'); el.className = 'toast'; el.textContent = text;
  $('toasts').appendChild(el);
  setTimeout(() => (el.style.opacity = 0), 4200); setTimeout(() => el.remove(), 4800);
}
function fatal(text) { const f = $('fatal'); f.textContent = text; f.hidden = false; }

// ── state from the engine ───────────────────────────────────────────────────
let D = null;                       // last payload
const seen = { feed: 0, decision: 0, lesson: 0, career: 0, apps: new Map(), gate: new Set() };
let first = true;
const history = [];                 // every event seen, for replay: {ts, type, data}
const histKeys = new Set();
function remember(type, ts, data, key) {
  if (histKeys.has(key)) return; histKeys.add(key);
  history.push({ ts, type, data }); if (history.length > 1500) history.splice(0, history.length - 1500);
}

async function poll() {
  try {
    const r = await fetch('/api/v2/office', { cache: 'no-store' });
    if (!r.ok) throw new Error(r.status);
    const d = await r.json();
    D = d; sync(d);
  } catch (e) {
    $('vname').textContent = 'Reconnecting to the engine…';
  }
  setTimeout(poll, POLL_MS);
}

function sync(d) {
  // top bar
  $('vname').textContent = d.vision.name + ' — ' + d.vision.progress + '%';
  $('vfill').style.width = Math.min(100, d.vision.progress) + '%';
  const st = $('stats'); st.replaceChildren();
  for (const [k, v] of [['age', d.world.age], ['turn', fmt(d.turn)], ['compute', `${pct(d.spend.spent, d.spend.cap)}% of cap`], ['brain', d.brain]]) {
    const s = document.createElement('span'); s.append(k + ' '); const b = document.createElement('b'); b.textContent = v ?? '–'; s.appendChild(b); st.appendChild(s);
  }
  drawScreen(d);

  // agents arrive, change rank, leave
  const live = new Set(d.agents.map((a) => a.uid));
  for (const a of d.agents) {
    let p = people.get(a.uid);
    if (!p) {
      const slot = takeSlot(a.uid); makeDesk(a.uid, slot, a.tier);
      p = makePerson(a.uid, roleColor(a.role)); p.kind = 'agent'; p.tier = a.tier; p.role = a.role;
      p.home.copy(seatOf(a.uid)); p.face = Math.PI;
      if (first) p.g.position.copy(p.home);
      else { p.g.position.copy(doorPoint); walkTo(p, [V3(doorPoint.x, 0, 11), V3(standOf(a.uid).x + COLW / 2, 0, 11), ...floorRoute(a.uid, p.home).reverse()]); }
    }
    if (a.tier !== p.tier || a.role !== p.role) {           // a promotion, visible
      if (!first && a.tier > (p.tier ?? 0)) { burst(p, C.gold); toast(`${a.uid} promoted to ${a.role}`); }
      p.tier = a.tier; p.role = a.role; p.color = roleColor(a.role);
      p.body.material = mat(p.color, { roughness: 0.6 }); p.ring.material.color.setHex(p.color);
      const old = desks.get(a.uid); scene.remove(old.g); desks.delete(a.uid); makeDesk(a.uid, slotOf.get(a.uid), a.tier);
    }
    setName(p, a.uid, a.role);
    p.agent = a;
    const dk = desks.get(a.uid);
    const col = a.overwork ? C.red : a.status === 'awaiting_approval' ? C.amber : a.status === 'running' ? C.green : C.blue;
    dk.monMat.emissive.setHex(col);
  }
  for (const [id, p] of people) {
    if (p.kind === 'agent' && !live.has(id)) {            // retired: walks out, the desk is cleared
      p.kind = 'leaving'; const dk = desks.get(id);
      if (dk) { scene.remove(dk.g); desks.delete(id); freeSlots.push(slotOf.get(id)); slotOf.delete(id); }
      if (!first) toast(`${id} retired`);
      walkTo(p, [p.g.position.clone().setZ(11), V3(doorPoint.x, 0, 11), doorPoint], () => removePerson(p));
    }
  }

  // the human gate: a herald stands at your desk while an irreversible action waits
  const gateIds = new Set(d.gate.map((g) => g.unit_id));
  for (const g of d.gate) {
    if (!people.has(g.unit_id)) {
      const h = makePerson(g.unit_id, C.herald, { label: g.unit_id }); h.kind = 'herald';
      h.home.copy(gatePoint); h.face = 0;
      if (first) h.g.position.copy(gatePoint); else { h.g.position.copy(doorPoint); walkTo(h, [V3(doorPoint.x, 0, 11), gatePoint]); }
      if (!first) toast('A decision is waiting at your desk');
    }
    people.get(g.unit_id).thought = g.action;
  }
  for (const [id, p] of people) if (p.kind === 'herald' && !gateIds.has(id)) {
    p.kind = 'leaving'; walkTo(p, [V3(doorPoint.x, 0, 11), doorPoint], () => removePerson(p));
  }
  beacon.userData.on = d.gate.length > 0 || d.proposals.development || d.proposals.cap;

  // thoughts: the stated reason for what each agent is doing now
  const latestWhy = new Map();
  for (const dc of d.decisions) { const m = /^(\S+) → /.exec(dc.decision || ''); if (m && !latestWhy.has(m[1])) latestWhy.set(m[1], dc); }
  for (const a of d.agents) {
    const p = people.get(a.uid), dc = latestWhy.get(a.uid);
    p.thought = dc ? dc.why : (d.careers[a.uid] || []).slice(-1)[0]?.detail || a.task;
    p.thoughtEl.textContent = clip(p.thought, 60);
  }
  for (const h of people.values()) if (h.kind === 'herald') h.thoughtEl.textContent = clip(h.thought, 60);
  const lastVote = d.board.last;
  chief.thoughtEl.textContent = d.stall ? 'Stall: ' + clip(String(d.stall), 50) : 'Keeping the fleet on the vision';

  // memory shelves
  setBooks(d.memory.count);

  // workshop
  syncWorkshop(d.workshop);

  // new events → animation (or just the record, on first load)
  const events = [];
  for (const f of d.feed) { remember('msg', f.ts, f, 'm' + f.ts + f.from); if (f.ts > seen.feed) events.push({ ts: f.ts, type: 'msg', data: f }); }
  for (const dc of d.decisions) { remember('decision', dc.ts, dc, 'd' + dc.id); if (dc.id > seen.decision) events.push({ ts: dc.ts, type: 'decision', data: dc }); }
  for (const l of d.memory.lessons) { remember('lesson', l.ts || 0, l, 'l' + l.id); if (l.id > seen.lesson) events.push({ ts: l.ts || 0, type: 'lesson', data: l }); }
  for (const [uid, evs] of Object.entries(d.careers)) for (const e of evs) {
    remember('career', e.ts || 0, { uid, ...e }, 'c' + uid + e.ts + e.event);
    if ((e.ts || 0) > seen.career && (e.event === 'promote' || e.event === 'born')) events.push({ ts: e.ts, type: 'career', data: { uid, ...e } });
  }
  seen.feed = Math.max(seen.feed, ...d.feed.map((f) => f.ts), 0);
  seen.decision = Math.max(seen.decision, ...d.decisions.map((x) => x.id), 0);
  seen.lesson = Math.max(seen.lesson, ...d.memory.lessons.map((x) => x.id), 0);
  seen.career = Math.max(seen.career, ...Object.values(d.careers).flat().map((e) => e.ts || 0), 0);
  if (!first && !replaying) { events.sort((a, b) => a.ts - b.ts); stagger(events); }

  renderPanel(d);
  if (cardFor) openCard(cardFor, true);
  updateReplayRange();
  first = false;
}

// Many events can land in one poll; space them out so each one can be read.
let queue = [], qTimer = 0;
function stagger(evs) { queue.push(...evs); if (queue.length > 30) queue = queue.slice(-30); }
function drain(dt) {
  qTimer -= dt;
  if (qTimer > 0 || !queue.length) return;
  play(queue.shift()); qTimer = Math.max(0.35, (POLL_MS / 1000) / Math.max(1, queue.length + 1));
}

// ── what each real event looks like in the office ──────────────────────────
function who(id) {
  if (id === 'board') return null;
  if (id === 'chief' || id === 'Chief Governor') return chief;
  return people.get(id) || null;
}
function play(ev) {
  const x = ev.data;
  if (ev.type === 'msg') {
    const a = who(x.from), b = who(x.to);
    if (x.kind === 'talk' && a && b && a.kind === 'agent' && b.kind === 'agent' && !a.path.length) {
      // the sender walks over, says it, and walks back
      const there = standOf(b.agent.uid).add(V3(0.9, 0, -0.2));
      walkTo(a, floorRoute(a.agent.uid, there), () => {
        say(a, x.body, { kind: `to ${x.to}`, wire: x.wire, enc: x.enc });
        arc(a.g.position, b.g.position, C.blue, 0.8, () => x.heard && (pulse(b, C.green), say(b, 'On it.', { kind: 'acted on the tip', cls: 'vote-yes', ms: 2600 })));
        a.busy = 4.2;
        setTimeout(() => walkTo(a, floorRoute(a.agent.uid, there).reverse().concat([a.home])), REDUCED ? 0 : 4200);
      });
    } else if (x.kind === 'talk' && a) {
      say(a, x.body, { kind: `to ${x.to}`, wire: x.wire, enc: x.enc }); if (b) arc(a.g.position, b.g.position, C.blue);
    } else if (x.kind === 'vote') {
      const res = /APPROVED|REJECTED|BLOCKED/i.exec(x.body);
      for (const name of Object.keys(seats)) {
        const m = new RegExp(name + ':\\s*(yes|no|abstain)\\s*(\\(([^)]*)\\))?', 'i').exec(x.body);
        if (m) say(people.get(name), m[3] || m[1], { kind: `${m[1]} — ${clip(x.body.split(' — ')[0], 40)}`, cls: m[1] === 'yes' ? 'vote-yes' : m[1] === 'no' ? 'vote-no' : '', ms: 6000 });
      }
      flashTable(res && /APPROVED/i.test(res[0]) ? C.green : C.red);
    } else if (x.kind === 'board') {
      say(people.get(x.from), x.body, { kind: 'board' });
    } else if (x.kind === 'directive') {
      say(chief, x.body, { kind: 'directive to everyone' }); ripple(chief.g.position, C.chief, 14);
    } else if (x.kind === 'gate') {
      say(chief, x.body, { kind: 'to you' }); arc(chief.g.position, gatePoint, C.red, 1.6);
    } else if (x.kind === 'human') {
      arc(gatePoint, chief.g.position, C.gold, 1.6, () => say(chief, x.body, { kind: 'from you' }));
    } else if (x.kind === 'broadcast') {
      ripple(gatePoint, C.gold, 16);
    }
  } else if (ev.type === 'decision') {
    const m = /^(\S+) → (.*)$/.exec(x.decision || '');
    const p = m && people.get(m[1]);
    if (p && (x.derived_from || []).length) {            // the decision used stored memory
      arc(libraryPoint, p.g.position, C.gold, 1.5, () => say(p, x.why, { kind: `recalled ${x.derived_from.join(', ')}` }));
    } else if (p) {
      say(p, x.why, { kind: 'decided: ' + m[2], ms: 4200 });
    } else if (x.actor === 'board') {
      flashTable(C.gold);
    }
  } else if (ev.type === 'lesson') {
    // a new lesson is written down and filed on the shelf
    arc(chief.g.position, libraryPoint, C.gold, 1.8, () => { toast('New lesson filed in memory'); });
    say(chief, x.lesson, { kind: 'lesson learned' });
  } else if (ev.type === 'career') {
    const p = people.get(x.uid);
    if (p && x.event === 'promote') { burst(p, C.gold); say(p, x.detail, { kind: 'promoted', ms: 4000 }); }
  }
}
let tableFlash = 0, tableColor = C.gold;
function flashTable(c) { tableColor = c; tableFlash = 2.5; tableLight.material.emissive.setHex(c); }

// ── workshop ────────────────────────────────────────────────────────────────
const appColor = { idea: 0xa8977f, building: C.amber, testing: C.blue, done: C.green, failed: C.red };
function syncWorkshop(apps) {
  workshopEmpty.visible = !apps.length;
  appMeshes.forEach((m) => scene.remove(m)); appMeshes.length = 0;
  apps.slice(0, 9).forEach((app, i) => {
    const b = benches[i % 3], m = new THREE.Mesh(new THREE.BoxGeometry(0.6, 0.45, 0.06),
      new THREE.MeshStandardMaterial({ color: 0x101418, emissive: appColor[app.status] ?? C.blue, emissiveIntensity: 0.8 }));
    m.position.set(b.x - 1 + Math.floor(i / 3) * 1, b.y + 0.3, b.z - 0.3); m.userData.pick = { type: 'workshop' };
    scene.add(m); appMeshes.push(m);
    const prev = seen.apps.get(app.id);
    if (!first && prev !== app.status) {
      const p = people.get(app.agent);
      toast(`${app.agent}: "${app.title}" is ${app.status}`);
      if (p && p.kind === 'agent' && !p.path.length) {
        const spot = V3(b.x - 2.4, 0, b.z);
        walkTo(p, floorRoute(p.agent.uid, spot), () => { say(p, app.title, { kind: 'app ' + app.status }); setTimeout(() => walkTo(p, floorRoute(p.agent.uid, spot).reverse().concat([p.home])), 3500); });
      }
    }
    seen.apps.set(app.id, app.status);
  });
}

// ── side panel ──────────────────────────────────────────────────────────────
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
function colorOf(id) {
  if (id === 'chief') return C.chief; if (id === 'you') return C.gold; if (id === 'board') return C.gold;
  if (C[id]) return C[id]; const p = people.get(id); return p ? p.color : 0x888888;
}
const nameOf = (id) => (id === 'chief' ? 'Chief Governor' : id === 'you' ? 'You' : id === 'board' ? 'Board' : id === 'all' ? 'everyone' : id);
function renderPanel(d) {
  const feed = $('tab-feed'); feed.replaceChildren();
  const L = d.language;
  if (L && (L.lexicon || []).length) {                 // the language the agents made for themselves
    feed.appendChild(el('h3', '', 'Their language'));
    feed.appendChild(el('div', 'meta', `${fmt(L.tokens_saved)} tokens saved · ${Math.round((L.sealed_share || 0) * 100)}% of messages encrypted`));
    for (const w of L.lexicon.slice(0, 8)) {
      const it = el('div', 'item'); it.append(el('div', 'wire', w.token), el('div', 'meta', `${w.phrase} · coined by ${w.coined_by} · used ${fmt(w.uses)}×`)); feed.appendChild(it);
    }
    feed.appendChild(el('h3', '', 'Messages'));
  }
  const items = d.feed.slice().reverse();
  if (!items.length) feed.appendChild(el('div', 'empty', 'Nobody has said anything yet.'));
  for (const f of items.slice(0, 60)) {
    const it = el('div', 'item'), w = el('div', 'who');
    const dot = el('span', 'dot'); dot.style.background = css(colorOf(f.from)); w.appendChild(dot);
    w.appendChild(el('b', '', nameOf(f.from)));
    if (f.to) w.append(' → ' + nameOf(f.to));
    w.appendChild(el('span', 'tag', f.kind));
    if (f.kind === 'talk') w.appendChild(el('span', 'tag ' + (f.heard ? 'ok' : ''), f.heard ? 'acted on' : 'not acted on'));
    w.append(' ' + ago(f.ts));
    it.appendChild(w);
    if (f.wire) it.appendChild(el('div', 'wire', (f.enc ? '🔒 ' : '') + f.wire + (f.lang ? `  [${f.lang}]` : '')));
    it.appendChild(el('div', 'txt', f.body));
    if (f.wire && f.tok_plain) it.appendChild(el('div', 'meta', `${f.tok_wire} tokens instead of ${f.tok_plain}` + (f.lang_why ? ` · ${f.lang_why}` : '')));
    feed.appendChild(it);
  }
  const dec = $('tab-decisions'); dec.replaceChildren();
  if (d.gate.length || d.proposals.development || d.proposals.cap) {
    dec.appendChild(el('h3', '', 'Waiting for you'));
    for (const g of d.gate) { const it = el('div', 'item'); it.appendChild(el('div', 'txt', g.action)); it.appendChild(gateButtons(g.unit_id)); dec.appendChild(it); }
    if (d.proposals.development || d.proposals.cap) { const it = el('div', 'item'); const a = el('a', '', 'Board proposals are open on the classic home page'); a.href = '/'; it.appendChild(a); dec.appendChild(it); }
  }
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
  for (const l of d.memory.lessons) {
    const it = el('div', 'item'), w = el('div', 'who');
    w.appendChild(el('b', '', l.source || 'lesson')); w.append(' · turn ' + l.turn);
    it.append(w, el('div', 'txt', l.lesson)); mem.appendChild(it);
  }
}
document.querySelectorAll('.tabs button').forEach((b) => b.addEventListener('click', () => {
  document.querySelectorAll('.tabs button').forEach((x) => x.setAttribute('aria-selected', x === b));
  document.querySelectorAll('.tabbody').forEach((t) => (t.hidden = t.id !== 'tab-' + b.dataset.tab));
}));
$('panelToggle').addEventListener('click', () => {
  const c = $('panel').classList.toggle('collapsed'); document.body.classList.toggle('pcollapsed', c); fitView();
  $('panelToggle').setAttribute('aria-expanded', !c);
});
$('thoughtsChk').addEventListener('change', (e) => document.body.classList.toggle('nothoughts', !e.target.checked));

// the gate buttons use the same console token as the classic console
function gateButtons(uid) {
  const box = el('div', 'btns');
  const out = el('div', 'note');
  const send = async (decision) => {
    out.textContent = 'Sending…';
    const r = await fetch('/api/resume', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Console-Token': localStorage.getItem('ctok') || '' }, body: JSON.stringify({ unit_id: uid, decision }) });
    if (r.status === 401) {
      out.textContent = 'This server needs its console token. Paste it here, then press the button again.';
      const inp = el('input', 'tok'); inp.type = 'password'; inp.placeholder = 'Console token';
      inp.addEventListener('change', () => localStorage.setItem('ctok', inp.value.trim())); out.appendChild(inp);
      return;
    }
    out.textContent = r.ok ? `Done: ${decision}. The office updates in a moment.` : `The engine refused (${r.status}).`;
  };
  const ok = el('button', 'btn go', 'Approve'); ok.addEventListener('click', () => send('approve'));
  const no = el('button', 'btn stop', 'Reject'); no.addEventListener('click', () => send('reject'));
  box.append(ok, no); const wrap = el('div'); wrap.append(box, out); return wrap;
}

// ── detail card: click anyone or anything ──────────────────────────────────
let cardFor = null;
function openCard(pick, refresh) {
  if (!D) return;
  if (refresh && cardFor && cardFor.type === 'gate') return;   // keep a half-typed token
  cardFor = pick; const body = $('cardBody'); body.replaceChildren(); $('card').hidden = false;
  if (pick.type === 'person') {
    const p = people.get(pick.id); if (!p) return closeCard();
    if (p.kind === 'board') return boardCard(body, pick.id);
    if (p.kind === 'chief') return chiefCard(body);
    if (p.kind === 'herald') { body.append(el('h2', '', pick.id), el('div', 'sub', 'Carries an irreversible action to your desk')); body.appendChild(el('div', 'why', p.thought)); body.appendChild(gateButtons(pick.id)); return; }
    const a = p.agent; if (!a) return;
    body.append(el('h2', '', a.uid), el('div', 'sub', `${a.role} · tier ${a.tier} · ${a.task}`));
    const cur = D.tiers[a.tier], next = D.tiers[a.tier + 1];    // promote_at: the score that lifts you OUT of a tier
    if (cur && next && cur.promote_at) body.appendChild(meter(`Next rank: ${next.name}`, a.contribution, cur.promote_at));
    else body.appendChild(el('div', 'note', 'Highest rank reached'));
    body.appendChild(meter('Compute used', a.tokens, a.budget));
    body.appendChild(meter('Health', a.health, 100));
    const dc = D.decisions.find((x) => (x.decision || '').startsWith(a.uid + ' → '));
    body.appendChild(el('h3', '', 'Why it is doing this'));
    const w = el('div', 'why', p.thought || a.task); body.appendChild(w);
    if (dc) {
      body.appendChild(el('div', 'note', `Decided by ${dc.actor}, authorised by ${dc.authorized_by || 'policy'}, turn ${dc.turn}` + ((dc.derived_from || []).length ? ` · used memory: ${dc.derived_from.join(', ')}` : '') + (dc.outcome ? ` · result: ${dc.outcome}` : '')));
    }
    body.appendChild(el('h3', '', 'Career'));
    const ul = el('ul', 'tl');
    for (const e of (D.careers[a.uid] || []).slice().reverse()) { const li = el('li', e.event); li.append(el('b', '', e.event), ` · turn ${e.turn} — ${e.detail}`); ul.appendChild(li); }
    body.appendChild(ul);
    const talk = el('a', '', 'Talk to ' + a.uid + ' in the classic chat'); talk.href = '/chats'; body.appendChild(el('div', 'note')).appendChild(talk);
  } else if (pick.type === 'board') boardCard(body);
  else if (pick.type === 'memory') {
    body.append(el('h2', '', 'Memory'), el('div', 'sub', `${fmt(D.memory.count)} lessons · ${fmt(D.memory.facts)} facts`));
    for (const l of D.memory.lessons) body.appendChild(el('div', 'why', l.lesson));
    if (!D.memory.lessons.length) body.appendChild(el('div', 'empty', 'Empty shelves for now.'));
  } else if (pick.type === 'workshop') {
    body.append(el('h2', '', 'Workshop'), el('div', 'sub', 'Apps the agents choose to build in their sandbox'));
    if (!D.workshop.length) body.appendChild(el('div', 'empty', 'No apps yet.'));
    for (const app of D.workshop) {
      const it = el('div', 'item'); it.append(el('div', 'who', `${app.agent} · ${app.status} · ${ago(app.ts)}`), el('div', 'txt', app.title));
      if (app.url && app.status === 'done') { const a = el('a', '', 'Open the app'); a.href = app.url; a.target = '_blank'; a.rel = 'noopener'; it.appendChild(a); }
      body.appendChild(it);
    }
  } else if (pick.type === 'gate') {
    body.append(el('h2', '', 'Your desk'), el('div', 'sub', 'Irreversible actions wait here for a human'));
    if (!D.gate.length) body.appendChild(el('div', 'empty', 'Nothing is waiting for you.'));
    for (const g of D.gate) { body.appendChild(el('div', 'why', g.action)); body.appendChild(gateButtons(g.unit_id)); }
    if (D.proposals.development || D.proposals.cap) { const a = el('a', '', 'Board proposals are open on the classic home page'); a.href = '/'; body.appendChild(el('div', 'note')).appendChild(a); }
  } else if (pick.type === 'vision') {
    body.append(el('h2', '', D.vision.name), el('div', 'sub', 'The one score every agent works toward'));
    body.appendChild(meter('Progress', D.vision.progress, 100));
    body.appendChild(meter('Compute spent of cap', D.spend.spent, D.spend.cap));
  }
}
function boardCard(body, seat) {
  body.append(el('h2', '', seat || 'The Board'), el('div', 'sub', 'Three seats, quorum of two, each reads different evidence'));
  const votes = D.feed.filter((f) => f.kind === 'vote').slice(-8).reverse();
  if (!votes.length) body.appendChild(el('div', 'empty', 'No votes yet.'));
  for (const v of votes) {
    let txt = v.body;
    if (seat) { const m = new RegExp(seat + ':\\s*(yes|no|abstain)\\s*(\\(([^)]*)\\))?', 'i').exec(v.body); if (m) txt = `${v.body.split(' — ')[0]}: ${m[1]} — ${m[3] || ''}`; }
    const it = el('div', 'item'); it.append(el('div', 'who', ago(v.ts)), el('div', 'txt', txt)); body.appendChild(it);
  }
}
function chiefCard(body) {
  body.append(el('h2', '', 'Chief Governor'), el('div', 'sub', 'Watches the caps, the pace and the stalls'));
  if (D.stall) body.appendChild(el('div', 'why', 'Stall: ' + D.stall));
  for (const f of D.feed.filter((x) => x.from === 'chief').slice(-6).reverse()) { const it = el('div', 'item'); it.append(el('div', 'who', `${f.kind} · ${ago(f.ts)}`), el('div', 'txt', f.body)); body.appendChild(it); }
}
function meter(label, v, max) {
  const m = el('div', 'meter'), l = el('div', 'l'); l.append(el('span', '', label), el('span', '', `${fmt(v)} / ${fmt(max)}`));
  const b = el('div', 'b'), i = el('i'); i.style.width = pct(v, max) + '%'; b.appendChild(i); m.append(l, b); return m;
}
function closeCard() { $('card').hidden = true; cardFor = null; }
$('cardClose').addEventListener('click', closeCard);
addEventListener('keydown', (e) => { if (e.key === 'Escape') closeCard(); });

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

// ── rooms: fly the camera there ─────────────────────────────────────────────
const ZONES = {
  all: [V3(0, 0, -1), V3(0, 35, 40)], floor: [V3(0, 0, 3), V3(0, 14, 17)], board: [V3(-15, 0, -10.5), V3(-11, 9, 0)],
  chief: [V3(15, 0, -11), V3(11, 8, -1)], library: [V3(-19, 1, 2), V3(-9, 8, 9)], workshop: [V3(18, 1, 3), V3(8, 8, 10)], gate: [V3(0, 1, 12.5), V3(0, 7, 22)],
};
// A tall phone screen sees less width, so step the camera back to keep a room in frame.
function zoneView(z) {
  const [t, p] = ZONES[z], a = camera.aspect, k = a < 1.3 ? Math.min(2.4, 1.3 / a) : 1;
  return [t, t.clone().add(p.clone().sub(t).multiplyScalar(k))];
}
let fly = null;
document.querySelectorAll('#zones button').forEach((b) => b.addEventListener('click', () => {
  const [t, p] = zoneView(b.dataset.zone); fly = { t0: controls ? controls.target.clone() : t, p0: camera.position.clone(), t, p, k: 0 };
}));

// ── replay: play back the recorded events from a chosen point ──────────────
let replaying = false, replayQ = [], replayClock = 0;
function updateReplayRange() {
  if (replaying || !history.length) return;
  const span = Date.now() / 1000 - Math.min(...history.map((h) => h.ts || Infinity));
  $('replayRange').dataset.span = span;
  if (+$('replayRange').value === 100) $('replayLbl').textContent = 'Live';
}
$('replayRange').addEventListener('input', (e) => {
  const v = +e.target.value; const span = +e.target.dataset.span || 0;
  $('replayLbl').textContent = v === 100 ? 'Live' : `from ${Math.round(span * (1 - v / 100) / 60)} min ago`;
});
$('replayBtn').addEventListener('click', () => {
  if (replaying) return stopReplay();
  const v = +$('replayRange').value, span = +$('replayRange').dataset.span || 0;
  const from = Date.now() / 1000 - span * (1 - (v === 100 ? 0 : v / 100)) - (v === 100 ? 600 : 0);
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

// ── the frame loop ──────────────────────────────────────────────────────────
const clock = new THREE.Timer();
const tmp = new THREE.Vector3();
function project(obj3, y, elx) {
  tmp.copy(obj3).setY(y).project(camera);
  if (tmp.z > 1 || tmp.x < -1.2 || tmp.x > 1.2 || tmp.y < -1.2 || tmp.y > 1.2) { elx.style.display = 'none'; return false; }
  elx.style.display = '';
  const x = (tmp.x * 0.5 + 0.5) * innerWidth, yy = (-tmp.y * 0.5 + 0.5) * innerHeight;
  elx.style.transform = `translate(${x}px, ${yy}px) translate(-50%, -100%)`; return true;
}
function frame() {
  clock.update(); const dt = Math.min(clock.getDelta(), 0.05), now = performance.now();
  if (fly) {
    fly.k = Math.min(1, fly.k + dt / 1.1); const e = 1 - (1 - fly.k) ** 3;
    camera.position.lerpVectors(fly.p0, fly.p, e); if (controls) controls.target.lerpVectors(fly.t0, fly.t, e);
    if (fly.k >= 1) fly = null;
  }
  controls && controls.update();
  drain(dt); tickReplay(dt);
  for (const p of people.values()) {
    p.t += dt;
    if (p.path.length) {
      const tgt = p.path[0], pos = p.g.position;
      tmp.subVectors(tgt, pos).setY(0); const dist = tmp.length(), step = p.speed * dt;
      if (dist <= step) { pos.copy(tgt); p.path.shift(); if (!p.path.length && p.then) { const f = p.then; p.then = null; f(); } }
      else { pos.addScaledVector(tmp.normalize(), step); p.g.rotation.y = Math.atan2(tmp.x, tmp.z); }
      p.body.position.y = 0.62 + Math.abs(Math.sin(p.t * 9)) * 0.06;
    } else {
      p.g.rotation.y += (p.face - p.g.rotation.y) * Math.min(1, dt * 4);
      const atDesk = p.kind === 'agent' && p.g.position.distanceTo(p.home) < 0.1;
      p.body.position.y = atDesk ? 0.5 + Math.sin(p.t * 12) * 0.015 : 0.62 + Math.sin(p.t * 1.6) * 0.01;  // typing vs standing
      if (p.kind === 'agent' && !atDesk && !p.busy && !p.then) walkTo(p, [p.home]);
    }
    p.busy = Math.max(0, p.busy - dt);
    p.head.position.y = p.body.position.y + 0.74;
    if (project(p.g.position, 2.05, p.el)) {
      const near = camera.position.distanceTo(p.g.position) < 24 || (cardFor && cardFor.id === p.id);
      p.thoughtEl.style.display = near ? '' : 'none';
    }
  }
  for (let i = bubbles.length - 1; i >= 0; i--) {
    const b = bubbles[i];
    if (now > b.until) { b.el.style.opacity = 0; if (now > b.until + 450) { b.el.remove(); bubbles.splice(i, 1); } }
    project(b.p.g.position, 2.9, b.el);
  }
  for (let i = fx.length - 1; i >= 0; i--) { const f = fx[i]; f.t += dt; const k = Math.min(1, f.t / f.dur); f.step(k, dt); if (k >= 1) { f.end(); fx.splice(i, 1); } }
  const on = beacon.userData.on; beaconMat.emissiveIntensity = on ? 1.2 + Math.sin(now / 250) : 0; beaconLight.intensity = on ? 8 + Math.sin(now / 250) * 4 : 0;
  if (tableFlash > 0) { tableFlash -= dt; tableLight.material.emissiveIntensity = 0.2 + Math.max(0, tableFlash) * 0.8; } else tableLight.material.emissive.setHex(C.gold);
  renderer && renderer.render(scene, camera);
}
if (renderer) renderer.setAnimationLoop(frame);
// Keep the office centred in the part of the screen the panel does not cover.
function fitView() {
  const w = innerWidth, h = innerHeight, panel = $('panel').getBoundingClientRect();
  camera.aspect = w / h;
  if (w > 820) camera.setViewOffset(w + panel.width, h, panel.width, 0, w, h);
  else { const ph = h - panel.top; camera.setViewOffset(w, h + ph, 0, ph, w, h); }
  camera.updateProjectionMatrix(); renderer && renderer.setSize(w, h);
}
addEventListener('resize', fitView); fitView();
{ const [t, p] = zoneView('all'); camera.position.copy(p); controls && controls.target.copy(t); }

// ── small formatters ────────────────────────────────────────────────────────
function fmt(n) { return n == null ? '–' : typeof n === 'number' ? n.toLocaleString() : String(n); }
function pct(a, b) { return b ? Math.min(100, Math.round((a / b) * 100)) : 0; }
function clip(s, n) { s = String(s ?? ''); return s.length > n ? s.slice(0, n - 1) + '…' : s; }
function ago(ts) { if (!ts) return ''; const s = Math.max(0, Date.now() / 1000 - ts); return s < 60 ? Math.round(s) + 's ago' : s < 3600 ? Math.round(s / 60) + 'm ago' : Math.round(s / 3600) + 'h ago'; }

window.__office = { people, get data() { return D; }, play };   // for tests and debugging
poll();
