// Phoenix 2.0 — the Office view: the organisation as a familiar workplace.
// Desks, a boardroom, a governor's office, a memory library, a client desk, a workshop and your desk.
import { THREE, scene, LOW, REDUCED, C, V3, mat, box, textTexture, floorLabel, arc, ripple, burst, pulse,
  makeLabel, say, toast, agentColor, roleName, SEATS, appChanged, fmt, clip } from './ui.js';

export function createOffice() {
  scene.background = new THREE.Color(0xf4f6fa);
  scene.fog = new THREE.Fog(0xf4f6fa, 130, 280);
  scene.add(new THREE.HemisphereLight(0xffffff, 0xd8d2c8, 1.3));
  const sun = new THREE.DirectionalLight(0xfffaf0, 2.0);
  sun.position.set(-18, 34, 20); sun.castShadow = !LOW; sun.shadow.mapSize.set(2048, 2048);
  Object.assign(sun.shadow.camera, { left: -28, right: 28, top: 22, bottom: -22, near: 1, far: 90 });
  scene.add(sun);

  //   boardroom (NW)   goal wall (N)   governor (NE)
  //   memory (W)       work floor      workshop (E)
  //   client desk (SW) your desk — the gate (S)
  const FW = 46, FD = 32;
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(FW, FD), mat(0xe6dccb, { roughness: 0.9 }));
  floor.rotation.x = -Math.PI / 2; floor.receiveShadow = true; scene.add(floor);
  const rug = (w, d, x, z, c) => { const r = new THREE.Mesh(new THREE.PlaneGeometry(w, d), mat(c, { roughness: 1 })); r.rotation.x = -Math.PI / 2; r.position.set(x, 0.01, z); r.receiveShadow = true; scene.add(r); };
  // each room has its own colour, the same one its button carries
  rug(13, 9, -15, -10, 0xd7f0f4); rug(13, 9, 15, -10, 0xeee2f7); rug(9, 9, -17.5, 1.5, 0xfff0d4);
  rug(9, 12, 17.5, 3, 0xe4efff); rug(22, 13.5, 0, 3.2, 0xffffff); rug(10, 4, 0, 12.8, 0xffe3e3); rug(9, 4.5, -17.5, 11.5, 0xdff3e4);
  box(FW, 3.2, 0.3, 0xffffff, 0, 1.6, -FD / 2);
  box(0.3, 1.2, FD, 0xffffff, -FW / 2, 0.6, 0); box(0.3, 1.2, FD, 0xffffff, FW / 2, 0.6, 0);
  const glass = new THREE.MeshStandardMaterial({ color: 0xbfe3f5, transparent: true, opacity: 0.25, roughness: 0.1, depthWrite: false });
  for (const sx of [-1, 1]) { box(12.6, 2.4, 0.08, glass, sx * 15.2, 1.2, -5.3); box(0.08, 2.4, 10.4, glass, sx * 8.9, 1.2, -10.5); box(12.6, 0.08, 0.12, 0xd1d5dc, sx * 15.2, 2.4, -5.3); }
  floorLabel('Boardroom', -15, -6.3, 7, 0, 'rgba(14,116,144,.7)'); floorLabel('Governor', 15, -6.3, 7, 0, 'rgba(137,68,171,.7)'); floorLabel('Memory', -17.5, 5.4, 6, 0, 'rgba(178,80,0,.7)');
  floorLabel('Workshop', 17.5, 8.4, 6, 0, 'rgba(0,102,204,.7)'); floorLabel('Your desk · the gate', 0, 14.6, 9, 0, 'rgba(215,0,21,.7)'); floorLabel('Client desk', -17.5, 14.2, 6, 0, 'rgba(31,122,53,.75)');

  // the goal wall
  const scv = document.createElement('canvas'); scv.width = 1024; scv.height = 384;
  const stex = new THREE.CanvasTexture(scv); stex.colorSpace = THREE.SRGBColorSpace;
  const screen = new THREE.Mesh(new THREE.PlaneGeometry(14, 5.25), new THREE.MeshBasicMaterial({ map: stex }));
  screen.position.set(0, 3.2, -FD / 2 + 0.2); scene.add(screen); box(14.4, 5.6, 0.2, 0xd1d5dc, 0, 3.2, -FD / 2 + 0.08);
  screen.userData.pick = { type: 'vision' };
  function drawScreen(d) {
    const g = scv.getContext('2d');
    const F = '-apple-system, BlinkMacSystemFont, \"Helvetica Neue\", Inter, system-ui, sans-serif';
    g.fillStyle = '#ffffff'; g.fillRect(0, 0, 1024, 384);
    g.fillStyle = '#6e6e73'; g.font = '500 28px ' + F; g.fillText('The goal', 40, 56);
    g.fillStyle = '#1d1d1f'; g.font = '600 46px ' + F; g.fillText(clip(d.vision.name, 38), 40, 116);
    const p = Math.max(0, Math.min(100, d.vision.progress || 0));
    g.fillStyle = '#f2f2f7'; g.fillRect(40, 150, 944, 28);
    const pg = g.createLinearGradient(40, 0, 984, 0); pg.addColorStop(0, '#30d158'); pg.addColorStop(1, '#0a84ff');
    g.fillStyle = d.vision.goal_met ? '#34c759' : pg; g.fillRect(40, 150, 9.44 * p, 28);
    g.fillStyle = '#1d1d1f'; g.font = '600 64px ' + F; g.fillText(p + '%', 40, 262);
    g.font = '30px ' + F; g.fillStyle = '#6e6e73';
    const J = d.jobs || { accepted: 0, total: 0, open: 0 };
    g.fillText(`client jobs  ${J.accepted} accepted · ${J.open} open · ${J.total} total`, 260, 240);
    g.fillText(`turn ${fmt(d.turn)}  ·  ${d.agents.length} at work  ·  ${d.retired} retired  ·  ${fmt(d.memory.count)} lessons`, 260, 290);
    if (d.stall) { g.fillStyle = '#d70015'; g.fillText('Stalled: ' + clip(d.stall, 52), 40, 350); }
    stex.needsUpdate = true;
  }

  // client desk: the job board
  const jcv = document.createElement('canvas'); jcv.width = 512; jcv.height = 512;
  const jtex = new THREE.CanvasTexture(jcv); jtex.colorSpace = THREE.SRGBColorSpace;
  const jboard = new THREE.Mesh(new THREE.PlaneGeometry(4.4, 4.4), new THREE.MeshBasicMaterial({ map: jtex }));
  jboard.position.set(-17.5, 2.6, 9.6); scene.add(jboard); box(4.6, 4.6, 0.12, 0xd1d5dc, -17.5, 2.6, 9.5);
  jboard.userData.pick = { type: 'jobs' };
  box(3, 0.9, 1, 0xe5e5ea, -17.5, 0.45, 12); const jdesk = box(3.2, 0.08, 1.2, 0xd9c4a3, -17.5, 0.92, 12); jdesk.userData.pick = { type: 'jobs' };
  const JC = { open: '#aeaeb2', 'in progress': '#ff9500', drafting: '#ff9500', 'in review': '#0a84ff', delivered: '#0a84ff', accepted: '#34c759', rejected: '#ff3b30' };
  function drawJobs(J) {
    const g = jcv.getContext('2d'); const F = '-apple-system, BlinkMacSystemFont, \"Helvetica Neue\", Inter, system-ui, sans-serif';
    g.fillStyle = '#ffffff'; g.fillRect(0, 0, 512, 512);
    g.fillStyle = '#1d1d1f'; g.font = '600 30px ' + F; g.fillText('Client jobs', 24, 46);
    g.font = '20px ' + F; g.fillStyle = '#6e6e73'; g.fillText(`${J.accepted}/${J.total} accepted`, 300, 46);
    const items = J.items.slice(-12).reverse();
    if (!items.length) { g.fillStyle = '#6e6e73'; g.fillText('No client jobs yet', 24, 100); }
    items.forEach((j, i) => {
      const y = 92 + i * 34; g.fillStyle = JC[j.status] || '#aeaeb2'; g.beginPath(); g.arc(30, y - 8, 7, 0, Math.PI * 2); g.fill();
      g.fillStyle = '#1d1d1f'; g.fillText(clip(j.title, 28), 46, y - 2); g.fillStyle = '#6e6e73'; g.fillText(clip(j.agent || j.status, 10), 380, y - 2);
    });
    jtex.needsUpdate = true;
  }
  const clientPoint = V3(-17.5, 0, 13.3);

  // boardroom
  const boardC = V3(-15, 0, -10.5);
  const table = new THREE.Mesh(new THREE.CylinderGeometry(2.3, 2.3, 0.12, 40), mat(0xd9c4a3, { roughness: 0.4 }));
  table.position.set(boardC.x, 0.82, boardC.z); table.castShadow = table.receiveShadow = true; scene.add(table); box(0.5, 0.8, 0.5, 0xc9b08a, boardC.x, 0.4, boardC.z);
  const tableLight = new THREE.Mesh(new THREE.CylinderGeometry(0.5, 0.5, 0.04, 24), new THREE.MeshStandardMaterial({ color: 0xffffff, emissive: C.gold, emissiveIntensity: 0.1 }));
  tableLight.position.set(boardC.x, 0.9, boardC.z); scene.add(tableLight);
  table.userData.pick = tableLight.userData.pick = { type: 'board' };
  box(3.4, 0.1, 1.5, 0xd9c4a3, 15, 0.8, -11.5); box(3.2, 0.78, 1.3, 0xc9b08a, 15, 0.39, -11.5);

  // memory library
  const shelves = [];
  for (const z of [-1.5, 4]) { box(0.6, 3.2, 4.6, 0xffffff, -21.6, 1.6, z); for (let i = 0; i < 4; i++) { const y = 0.5 + i * 0.75; box(0.62, 0.06, 4.6, 0xe5e5ea, -21.5, y - 0.05, z); shelves.push({ y, z }); } }
  const BOOKS = 80, books = new THREE.InstancedMesh(new THREE.BoxGeometry(0.34, 0.5, 0.14), new THREE.MeshStandardMaterial({ roughness: 0.7 }), BOOKS);
  books.count = 0; books.castShadow = !LOW; scene.add(books); books.userData.pick = { type: 'memory' };
  const hues = [0xff3b30, 0x34c759, 0xff9500, 0x0a84ff, 0xaf52de, 0x30b0c7, 0xffcc00, 0xff2d55];
  function setBooks(n) {
    n = Math.min(BOOKS, n); const mx = new THREE.Matrix4(), col = new THREE.Color();
    for (let i = books.count; i < n; i++) { const s = shelves[Math.floor(i / 10) % shelves.length]; mx.makeTranslation(-21.35, s.y + 0.22, s.z - 2 + (i % 10) * 0.42); books.setMatrixAt(i, mx); books.setColorAt(i, col.setHex(hues[i % hues.length])); }
    books.count = n; books.instanceMatrix.needsUpdate = true; if (books.instanceColor) books.instanceColor.needsUpdate = true;
  }
  const ldesk = box(2.6, 0.1, 1.2, 0xd9c4a3, -17, 0.8, 1.5); box(2.4, 0.78, 1.0, 0xc9b08a, -17, 0.39, 1.5); ldesk.userData.pick = { type: 'memory' };
  const libraryPoint = V3(-19.6, 0, 1.5);

  // workshop
  const benches = [];
  for (let i = 0; i < 3; i++) { const z = -1 + i * 3.6; const b = box(3.2, 0.1, 1.4, 0xf2f2f7, 18.5, 0.95, z); box(3.0, 0.9, 1.2, 0xd1d5dc, 18.5, 0.45, z); b.userData.pick = { type: 'workshop' }; benches.push(V3(18.5, 1.0, z)); }
  const appMeshes = [], appSeen = new Map();
  const wsEmpty = new THREE.Mesh(new THREE.PlaneGeometry(6, 1.5), new THREE.MeshBasicMaterial({ map: textTexture('No apps yet', { color: 'rgba(60,60,67,.45)' }), transparent: true, depthWrite: false }));
  wsEmpty.rotation.x = -Math.PI / 2; wsEmpty.position.set(17.5, 0.04, 6.2); scene.add(wsEmpty);

  // your desk
  const gdesk = box(6, 1.1, 1.2, 0xffffff, 0, 0.55, 12.6); box(6.2, 0.08, 1.4, 0xd9c4a3, 0, 1.12, 12.6); gdesk.userData.pick = { type: 'gate' };
  const beaconMat = new THREE.MeshStandardMaterial({ color: 0xffd1cf, emissive: C.red, emissiveIntensity: 0 });
  const beacon = new THREE.Mesh(new THREE.CylinderGeometry(0.25, 0.3, 0.5, 20), beaconMat); beacon.position.set(2.3, 1.42, 12.6); scene.add(beacon); beacon.userData.pick = { type: 'gate' };
  const beaconLight = new THREE.PointLight(C.red, 0, 10); beaconLight.position.set(2.3, 2.2, 12.6); scene.add(beaconLight);
  const gatePoint = V3(0, 0, 11.2), door = V3(-12, 0, 15.5);

  // ── desks and people ─────────────────────────────────────────────────────
  const COLS = 5, COLW = 4.4, ROWD = 3.4, FX = -8.8, FZ = -1.5;
  const slotOf = new Map(), freeSlots = [];
  const deskPos = (s) => V3(FX + (s % COLS) * COLW, 0, FZ + Math.floor(s / COLS) * ROWD);
  const takeSlot = (uid) => { if (slotOf.has(uid)) return; freeSlots.sort((a, b) => a - b); slotOf.set(uid, freeSlots.length ? freeSlots.shift() : slotOf.size + freeSlots.length); };
  const bodyGeo = new THREE.CapsuleGeometry(0.3, 0.62, 6, 14), headGeo = new THREE.SphereGeometry(0.26, 20, 14), ringGeo = new THREE.RingGeometry(0.42, 0.52, 32);
  const people = new Map(), desks = new Map();
  function person(id, color, pick, label = id) {
    const g = new THREE.Group();
    const body = new THREE.Mesh(bodyGeo, mat(color, { roughness: 0.6 })); body.position.y = 0.62; body.castShadow = !LOW;
    const head = new THREE.Mesh(headGeo, mat(0xf2d3b3, { roughness: 0.7 })); head.position.y = 1.36; head.castShadow = !LOW;
    const ring = new THREE.Mesh(ringGeo, new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.8, depthWrite: false })); ring.rotation.x = -Math.PI / 2; ring.position.y = 0.02;
    g.add(body, head, ring); scene.add(g); body.userData.pick = head.userData.pick = pick;
    const p = { id, g, body, head, ring, color, path: [], speed: 3.2, home: V3(0, 0, 0), face: 0, busy: 0, t: Math.random() * 10 };
    p.pos = () => (people.get(id) === p ? p.g.position : null);
    p.label = makeLabel(p.pos); p.label.id = id; p.label.setName(label);
    people.set(id, p); return p;
  }
  const drop = (p) => { scene.remove(p.g); p.label.remove(); people.delete(p.id); };
  const walk = (p, pts, then) => { p.path = pts.map((v) => v.clone()); p.then = then; };
  const seatA = { Prudence: -Math.PI * 0.75, Growth: -Math.PI * 0.25, Ledger: Math.PI * 0.5 };
  for (const name of SEATS) {
    const p = person(name, C[name], { type: 'board', id: name }); p.kind = 'board';
    p.home.set(boardC.x + Math.cos(seatA[name]) * 3, 0, boardC.z + Math.sin(seatA[name]) * 3); p.g.position.copy(p.home);
    p.face = Math.atan2(boardC.x - p.home.x, boardC.z - p.home.z);
  }
  const chief = person('chief', C.chief, { type: 'chief' }, 'Chief Governor'); chief.kind = 'chief'; chief.home.set(15, 0, -12.9); chief.g.position.copy(chief.home);
  function makeDesk(uid, tier) {
    const pos = deskPos(slotOf.get(uid)), g = new THREE.Group(); g.position.copy(pos);
    const w = 1.7 + Math.min(tier, 4) * 0.25, pick = { type: 'agent', id: uid };
    const top = new THREE.Mesh(new THREE.BoxGeometry(w, 0.08, 1), mat(0xe8dcc8, { roughness: 0.5 })); top.position.y = 0.78;
    const legs = new THREE.Mesh(new THREE.BoxGeometry(w - 0.1, 0.76, 0.9), mat(0xffffff)); legs.position.y = 0.38;
    const monMat = new THREE.MeshStandardMaterial({ color: 0x1d1d1f, emissive: C.blue, emissiveIntensity: 0.9 });
    const mon = new THREE.Mesh(new THREE.BoxGeometry(0.9, 0.55, 0.05), monMat); mon.position.set(0, 1.15, -0.3);
    const chair = new THREE.Mesh(new THREE.BoxGeometry(0.6, 0.5, 0.6), mat(0x3a3a3c)); chair.position.set(0, 0.25, 0.85);
    for (const m of [top, legs, mon, chair]) { m.castShadow = !LOW; m.receiveShadow = true; m.userData.pick = pick; }
    g.add(top, legs, mon, chair); scene.add(g); desks.set(uid, { g, monMat, pos });
  }
  const seatOf = (uid) => desks.get(uid).pos.clone().add(V3(0, 0, 0.85));
  const standOf = (uid) => desks.get(uid).pos.clone().add(V3(0, 0, 1.7));
  const route = (uid, to) => { const s = standOf(uid), ax = s.x + COLW / 2; return [s, V3(ax, 0, s.z), V3(ax, 0, to.z), to]; };

  let tableFlash = 0, gateOn = false;
  const flashTable = (c) => { tableFlash = 2.5; tableLight.material.emissive.setHex(c); };

  return {
    name: 'office', title: 'Office',
    intro: 'The organisation as a workplace. Every person here is a real agent or office in the engine, and everything they do comes from its records.',
    zones: {
      all: { label: 'Whole office', target: V3(0, 0, -1), pos: V3(0, 35, 40) }, floor: { label: 'Work floor', target: V3(0, 0, 3), pos: V3(0, 14, 17) },
      board: { label: 'Boardroom', target: V3(-15, 0, -10.5), pos: V3(-11, 9, 0) }, chief: { label: 'Governor', target: V3(15, 0, -11), pos: V3(11, 8, -1) },
      library: { label: 'Memory', target: V3(-19, 1, 1.5), pos: V3(-9, 8, 8) }, clients: { label: 'Client desk', target: V3(-17.5, 1.5, 10), pos: V3(-9, 7, 20) },
      workshop: { label: 'Workshop', target: V3(18, 1, 3), pos: V3(8, 8, 10) }, gate: { label: 'Your desk', target: V3(0, 1, 12.5), pos: V3(0, 7, 22) },
    },
    legend: [
      [C.villager, 'A person at a desk', 'One agent, in its own colour. A higher rank gets a wider desk.'],
      [C.blue, 'Screen colour', 'Blue: working. Amber: waiting for orders. Green: running a step. Red: overworked.'],
      [C.gold, 'Orange burst', 'An agent was promoted for the value it added.'],
      [C.blue, 'Walk and speech bubble', 'An agent walked over to tell a colleague something. A green pulse means the colleague acted on it.'],
      [C.Prudence, 'Boardroom', 'Three board seats vote on anything that could run away. Each bubble is a seat’s real vote and reason.'],
      [C.chief, 'Governor', 'Watches caps and stalls. A purple ripple is a directive to everyone.'],
      [C.gold, 'Memory shelves', 'One book per lesson the team has learned. An orange arc from here means a decision used stored memory.'],
      [C.green, 'Client desk', 'The job board: every client job, who has it, and whether the client accepted it.'],
      [C.red, 'Your desk', 'A red beacon means something that cannot be undone is waiting for your decision.'],
    ],
    sync(d, first) {
      drawScreen(d); drawJobs(d.jobs || { items: [], accepted: 0, total: 0, open: 0 }); setBooks(d.memory.count);
      const live = new Set(d.agents.map((a) => a.uid));
      for (const a of d.agents) {
        let p = people.get(a.uid);
        if (!p) {
          takeSlot(a.uid); makeDesk(a.uid, a.tier);
          p = person(a.uid, agentColor(a.uid), { type: 'agent', id: a.uid }); p.kind = 'agent'; p.tier = a.tier; p.role = a.role;
          p.home.copy(seatOf(a.uid)); p.face = Math.PI;
          if (first) p.g.position.copy(p.home); else { p.g.position.copy(door); walk(p, [V3(door.x, 0, 11), V3(standOf(a.uid).x + COLW / 2, 0, 11), ...route(a.uid, p.home).reverse()]); }
        }
        if (a.tier !== p.tier || a.role !== p.role) {
          if (!first && a.tier > (p.tier ?? 0)) { burst(p.g.position, C.gold); toast(`${a.uid} promoted to ${roleName(a.role)}`); }
          p.tier = a.tier; p.role = a.role; p.color = agentColor(a.uid); p.body.material = mat(p.color, { roughness: 0.6 }); p.ring.material.color.setHex(p.color);
          scene.remove(desks.get(a.uid).g); makeDesk(a.uid, a.tier);
        }
        p.label.setName(a.uid, roleName(a.role)); p.agent = a;
        desks.get(a.uid).monMat.emissive.setHex(a.overwork ? C.red : a.status === 'awaiting_approval' ? C.amber : a.status === 'running' ? C.green : C.blue);
      }
      for (const [id, p] of people) if (p.kind === 'agent' && !live.has(id)) {
        p.kind = 'leaving'; const dk = desks.get(id); if (dk) { scene.remove(dk.g); desks.delete(id); freeSlots.push(slotOf.get(id)); slotOf.delete(id); }
        if (!first) toast(`${id} retired`);
        walk(p, [p.g.position.clone().setZ(11), V3(door.x, 0, 11), door], () => drop(p));
      }
      const gid = new Set(d.gate.map((g) => g.unit_id));
      for (const g of d.gate) {
        if (!people.has(g.unit_id)) {
          const h = person(g.unit_id, C.herald, { type: 'gate' }); h.kind = 'herald'; h.home.copy(gatePoint);
          if (first) h.g.position.copy(gatePoint); else { h.g.position.copy(door); walk(h, [V3(door.x, 0, 11), gatePoint]); toast('A decision is waiting at your desk'); }
        }
        people.get(g.unit_id).label.setThought(g.action);
      }
      for (const [id, p] of people) if (p.kind === 'herald' && !gid.has(id)) { p.kind = 'leaving'; walk(p, [V3(door.x, 0, 11), door], () => drop(p)); }
      gateOn = d.gate.length > 0 || d.proposals.development || d.proposals.cap;
      const why = new Map(); for (const dc of d.decisions) { const m = /^(\S+) → /.exec(dc.decision || ''); if (m && !why.has(m[1])) why.set(m[1], dc.why); }
      for (const a of d.agents) people.get(a.uid).label.setThought(why.get(a.uid) || (d.careers[a.uid] || []).slice(-1)[0]?.detail || a.task);
      chief.label.setThought(d.stall ? 'Stall: ' + d.stall : 'Keeping the team on the goal');
      wsEmpty.visible = !d.workshop.length; appMeshes.forEach((m) => scene.remove(m)); appMeshes.length = 0;
      const AC = { idea: 0xaeaeb2, building: C.amber, testing: C.blue, done: C.green, failed: C.red };
      d.workshop.slice(0, 9).forEach((app, i) => {
        const b = benches[i % 3], m = new THREE.Mesh(new THREE.BoxGeometry(0.6, 0.45, 0.06), new THREE.MeshStandardMaterial({ color: AC[app.status] ?? C.blue, emissive: AC[app.status] ?? C.blue, emissiveIntensity: 0.3 }));
        m.position.set(b.x - 1 + Math.floor(i / 3), b.y + 0.3, b.z - 0.3); m.userData.pick = { type: 'workshop' }; scene.add(m); appMeshes.push(m);
        if (appSeen.has(app.id) && appSeen.get(app.id) !== app.status) {
          appChanged(app); const p = people.get(app.agent);
          if (p && p.kind === 'agent' && !p.path.length) { const spot = V3(b.x - 2.4, 0, b.z); walk(p, route(p.agent.uid, spot), () => { say(p.pos, app.title, { kind: 'app ' + app.status }); setTimeout(() => walk(p, route(p.agent.uid, spot).reverse().concat([p.home])), 3500); }); }
        }
        appSeen.set(app.id, app.status);
      });
    },
    play(ev) {
      const x = ev.data;
      if (ev.type === 'msg') {
        const a = x.from === 'chief' ? chief : people.get(x.from), b = x.to === 'chief' ? chief : people.get(x.to);
        if (x.kind === 'talk' && a && b && a.kind === 'agent' && b.kind === 'agent' && !a.path.length) {
          const there = standOf(b.agent.uid).add(V3(0.9, 0, -0.2));
          walk(a, route(a.agent.uid, there), () => {
            say(a.pos, x.body, { kind: `to ${x.to}`, wire: x.wire, enc: x.enc });
            arc(a.g.position, b.g.position, C.blue, 0.8, () => x.heard && (pulse(b.g.position, C.green), say(b.pos, 'On it.', { kind: 'acted on the tip', cls: 'vote-yes', ms: 2600 })));
            a.busy = 4.2; setTimeout(() => walk(a, route(a.agent.uid, there).reverse().concat([a.home])), REDUCED ? 0 : 4200);
          });
        } else if (x.kind === 'talk' && a) { say(a.pos, x.body, { kind: `to ${x.to}`, wire: x.wire, enc: x.enc }); if (b) arc(a.g.position, b.g.position, C.blue); }
        else if (x.kind === 'vote') {
          for (const s of SEATS) { const m = new RegExp(s + ':\\s*(yes|no|abstain)\\s*(\\(([^)]*)\\))?', 'i').exec(x.body); if (m) say(people.get(s).pos, m[3] || m[1], { kind: `${m[1]} — ${clip(x.body.split(' — ')[0], 40)}`, cls: m[1] === 'yes' ? 'vote-yes' : m[1] === 'no' ? 'vote-no' : '', ms: 6000 }); }
          flashTable(/APPROVED/i.test(x.body) ? C.green : C.red);
        } else if (x.kind === 'board') say(people.get(x.from)?.pos, x.body, { kind: 'board' });
        else if (x.kind === 'directive') { say(chief.pos, x.body, { kind: 'directive to everyone' }); ripple(chief.g.position, C.chief, 14); }
        else if (x.kind === 'gate') { say(chief.pos, x.body, { kind: 'to you' }); arc(chief.g.position, gatePoint, C.red, 1.6); }
        else if (x.kind === 'human') arc(gatePoint, chief.g.position, C.gold, 1.6, () => say(chief.pos, x.body, { kind: 'from you' }));
        else if (x.kind === 'broadcast') { if (a && a.kind === 'agent') say(a.pos, x.body, { kind: 'to everyone' }); ripple(a ? a.g.position : gatePoint, C.gold, 16); }
      } else if (ev.type === 'decision') {
        const m = /^(\S+) → (.*)$/.exec(x.decision || ''), p = m && people.get(m[1]);
        if (p && /^write brief/.test(m[2])) arc(clientPoint, p.g.position, 0x5ac8fa, 1.6, () => say(p.pos, x.why, { kind: m[2] }));
        else if (p && (x.derived_from || []).length) arc(libraryPoint, p.g.position, C.gold, 1.5, () => say(p.pos, x.why, { kind: `recalled ${x.derived_from.join(', ')}` }));
        else if (p) say(p.pos, x.why, { kind: 'decided: ' + m[2], ms: 4200 });
        else if (/brief|client|deliver/i.test(x.decision || '')) arc(clientPoint, gatePoint, C.gold, 1.4);
        else if (x.actor === 'board') flashTable(C.gold);
      } else if (ev.type === 'lesson') { arc(chief.g.position, libraryPoint, C.gold, 1.8, () => toast('New lesson filed in memory')); say(chief.pos, x.lesson, { kind: 'lesson learned' }); }
      else if (ev.type === 'career' && x.event === 'promote') { const p = people.get(x.uid); if (p) { burst(p.g.position, C.gold); say(p.pos, x.detail, { kind: 'promoted', ms: 4000 }); } }
    },
    frame(dt, now) {
      const tmp = new THREE.Vector3();
      for (const p of people.values()) {
        p.t += dt;
        if (p.path.length) {
          const tgt = p.path[0], pos = p.g.position; tmp.subVectors(tgt, pos).setY(0); const dist = tmp.length(), step = p.speed * dt;
          if (dist <= step) { pos.copy(tgt); p.path.shift(); if (!p.path.length && p.then) { const f = p.then; p.then = null; f(); } }
          else { pos.addScaledVector(tmp.normalize(), step); p.g.rotation.y = Math.atan2(tmp.x, tmp.z); }
          p.body.position.y = 0.62 + Math.abs(Math.sin(p.t * 9)) * 0.06;
        } else {
          p.g.rotation.y += (p.face - p.g.rotation.y) * Math.min(1, dt * 4);
          const atDesk = p.kind === 'agent' && p.g.position.distanceTo(p.home) < 0.1;
          p.body.position.y = atDesk ? 0.5 + Math.sin(p.t * 12) * 0.015 : 0.62 + Math.sin(p.t * 1.6) * 0.01;
          if (p.kind === 'agent' && !atDesk && !p.busy && !p.then) walk(p, [p.home]);
        }
        p.busy = Math.max(0, p.busy - dt); p.head.position.y = p.body.position.y + 0.74;
      }
      beaconMat.emissiveIntensity = gateOn ? 1.2 + Math.sin(now / 250) : 0; beaconLight.intensity = gateOn ? 8 + Math.sin(now / 250) * 4 : 0;
      if (tableFlash > 0) { tableFlash -= dt; tableLight.material.emissiveIntensity = 0.2 + Math.max(0, tableFlash) * 0.8; } else tableLight.material.emissive.setHex(C.gold);
    },
  };
}
