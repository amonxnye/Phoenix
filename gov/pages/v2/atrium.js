// Phoenix 2.0 — the Atrium: an office designed for agents, not copied from people.
// Agents don't need desks, so the room is built around the goal. The goal is a core of
// light; agents orbit it, closer the more they have added to it. Thinking, memory, talk
// and decisions are made of light, and the human watches — and decides — from a balcony.
import { THREE, scene, camera, C, V3, mat, textTexture, floorLabel, arc, ripple, burst, pulse,
  makeLabel, say, toast, agentColor, roleName, SEATS, appChanged, clip } from './ui.js';

export function createAtrium() {
  scene.background = new THREE.Color(0xf4f6fa);
  scene.fog = new THREE.Fog(0xf4f6fa, 80, 190);
  scene.add(new THREE.HemisphereLight(0xffffff, 0xdfe4ec, 1.8));
  const key = new THREE.DirectionalLight(0xffffff, 1.6); key.position.set(10, 30, 20); scene.add(key);

  // the hall: a white disc with orbit rings
  const R = 26;
  const floor = new THREE.Mesh(new THREE.CircleGeometry(R, 96), new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 0.55, metalness: 0 }));
  floor.rotation.x = -Math.PI / 2; scene.add(floor);
  for (const r of [6, 10, 14, 18]) {
    const ring = new THREE.Mesh(new THREE.RingGeometry(r - 0.03, r + 0.03, 128), new THREE.MeshBasicMaterial({ color: 0xc7ccd6, transparent: true, opacity: 0.9 }));
    ring.rotation.x = -Math.PI / 2; ring.position.y = 0.01; scene.add(ring);
  }
  const rim = new THREE.Mesh(new THREE.TorusGeometry(R, 0.12, 8, 160), new THREE.MeshBasicMaterial({ color: 0xd8dce4 })); rim.rotation.x = Math.PI / 2; scene.add(rim);
  floorLabel('closer to the core = more value added', 0, 8.6, 9, 0, 'rgba(0,113,227,.5)');

  // the core: the goal itself
  const coreMat = new THREE.MeshStandardMaterial({ color: 0xffb340, emissive: C.gold, emissiveIntensity: 0.3, roughness: 0.25, flatShading: true });
  const core = new THREE.Mesh(new THREE.IcosahedronGeometry(2, 1), coreMat); core.position.y = 3.2; scene.add(core);
  core.userData.pick = { type: 'vision' };
  const coreLight = new THREE.PointLight(C.gold, 30, 40); coreLight.position.y = 3.2; scene.add(coreLight);
  const plinth = new THREE.Mesh(new THREE.CylinderGeometry(2.6, 3, 0.4, 48), mat(0xe9ecf2, { roughness: 0.4 })); plinth.position.y = 0.2; scene.add(plinth);
  plinth.userData.pick = { type: 'vision' };
  let progRing = null;
  function setProgress(p) {
    if (progRing) { scene.remove(progRing); progRing.geometry.dispose(); }
    progRing = new THREE.Mesh(new THREE.RingGeometry(3.3, 3.8, 96, 1, Math.PI / 2, -Math.max(0.001, p / 100) * Math.PI * 2),
      new THREE.MeshBasicMaterial({ color: p >= 100 ? C.green : C.gold, side: THREE.DoubleSide }));
    progRing.rotation.x = -Math.PI / 2; progRing.position.y = 0.42; scene.add(progRing);
    coreMat.emissiveIntensity = 0.15 + (p / 100) * 0.6; coreLight.intensity = 10 + p * 0.5;
  }
  const coreLabel = makeLabel(() => core.position, 2.6); coreLabel.setName('The goal');

  // memory: a tree of light, one branch per lesson
  const treeBase = V3(0, 0, -20);
  const trunk = new THREE.Mesh(new THREE.CylinderGeometry(0.35, 0.6, 7, 12), mat(0xd9c4a3, { roughness: 0.8 })); trunk.position.set(treeBase.x, 3.5, treeBase.z); scene.add(trunk);
  trunk.userData.pick = { type: 'memory' };
  const leaves = [];
  const leafGeo = new THREE.SphereGeometry(0.28, 12, 10);
  function leafPos(i) { const a = i * 2.399, h = 2.5 + (i % 9) * 0.55, r = 1.4 + (i % 5) * 0.6; return V3(treeBase.x + Math.cos(a) * r, h + 1.5, treeBase.z + Math.sin(a) * r * 0.6); }
  function setLeaves(n) {
    n = Math.min(60, n);
    while (leaves.length < n) {
      const i = leaves.length, p = leafPos(i);
      const leaf = new THREE.Mesh(leafGeo, new THREE.MeshStandardMaterial({ color: [C.green, C.gold, C.pink][i % 3], emissive: [C.green, C.gold, C.pink][i % 3], emissiveIntensity: 0.2, roughness: 0.35 }));
      leaf.position.copy(p); leaf.userData.pick = { type: 'memory' };
      const g = new THREE.BufferGeometry().setFromPoints([V3(treeBase.x, p.y - 1.2, treeBase.z), p]);
      const branch = new THREE.Line(g, new THREE.LineBasicMaterial({ color: 0xbfa989, transparent: true, opacity: 0.8 }));
      scene.add(leaf, branch); leaves.push({ leaf, branch, glow: 0 });
    }
  }
  const treeLabel = makeLabel(() => trunk.position, 4.4); treeLabel.setName('Shared memory');
  const lightLeaf = () => { if (!leaves.length) return trunk.position.clone().setY(5); const L = leaves[Math.floor(Math.random() * leaves.length)]; L.glow = 2; return L.leaf.position.clone(); };

  // the board: three pillars; votes rise as light
  const pillars = {};
  SEATS.forEach((s, i) => {
    const pos = V3(-19, 0, -6 + i * 6);
    const p = new THREE.Mesh(new THREE.CylinderGeometry(0.7, 0.9, 6, 20), mat(0xeef0f4, { roughness: 0.45 })); p.position.set(pos.x, 3, pos.z); scene.add(p);
    const capM = new THREE.MeshStandardMaterial({ color: C[s], emissive: C[s], emissiveIntensity: 0.25, roughness: 0.3 });
    const cap = new THREE.Mesh(new THREE.SphereGeometry(0.6, 20, 14), capM); cap.position.set(pos.x, 6.6, pos.z); scene.add(cap);
    const beamM = new THREE.MeshBasicMaterial({ color: C.grey, transparent: true, opacity: 0.55, depthWrite: false });
    const beam = new THREE.Mesh(new THREE.CylinderGeometry(0.95, 0.95, 1, 20, 1, true), beamM); beam.position.set(pos.x, 0, pos.z); beam.scale.y = 0.001; scene.add(beam);
    for (const m of [p, cap]) m.userData.pick = { type: 'board', id: s };
    const top = cap.position.clone();
    const lbl = makeLabel(() => top, 0.9); lbl.setName(s, 'board');
    pillars[s] = { pos, beam, beamM, level: 0, anchor: () => top };
  });
  function vote(seat, v) { const P = pillars[seat]; P.level = 6; P.beamM.color.setHex(v === 'yes' ? C.green : v === 'no' ? C.red : C.grey); }

  // the Chief Governor: a ring that watches the whole hall
  const chiefPos = V3(19, 4, 0);
  const chiefRing = new THREE.Mesh(new THREE.TorusGeometry(1.6, 0.12, 10, 48), new THREE.MeshStandardMaterial({ color: C.chief, emissive: C.chief, emissiveIntensity: 0.3, roughness: 0.3 }));
  chiefRing.position.copy(chiefPos); scene.add(chiefRing);
  const chiefOrb = new THREE.Mesh(new THREE.SphereGeometry(0.7, 24, 16), new THREE.MeshStandardMaterial({ color: C.chief, emissive: C.chief, emissiveIntensity: 0.2, roughness: 0.25 }));
  chiefOrb.position.copy(chiefPos); scene.add(chiefOrb);
  chiefRing.userData.pick = chiefOrb.userData.pick = { type: 'chief' };
  const chiefLbl = makeLabel(() => chiefPos, 1.9); chiefLbl.id = 'chief'; chiefLbl.setName('Chief Governor');
  const chiefAnchor = () => chiefPos;

  // the client portal: briefs arrive here as cards
  const portalPos = V3(-15, 0, 14);
  const portal = new THREE.Mesh(new THREE.TorusGeometry(2.2, 0.15, 10, 64), new THREE.MeshStandardMaterial({ color: 0x5ac8fa, emissive: 0x5ac8fa, emissiveIntensity: 0.3, roughness: 0.3 }));
  portal.position.set(portalPos.x, 2.4, portalPos.z); portal.rotation.y = Math.PI / 4; scene.add(portal);
  portal.userData.pick = { type: 'jobs' };
  const portalLbl = makeLabel(() => portal.position, 2.6); portalLbl.setName('Clients');
  let jobCards = [];
  const JC = { open: 0xaeaeb2, 'in progress': C.amber, drafting: C.amber, 'in review': C.blue, delivered: C.blue, accepted: C.green, rejected: C.red };

  // the workshop: apps float over a platform
  const shopPos = V3(15, 0, 14);
  const shop = new THREE.Mesh(new THREE.CylinderGeometry(2.6, 2.6, 0.3, 40), mat(0xe6eef5, { roughness: 0.4 })); shop.position.set(shopPos.x, 0.15, shopPos.z); scene.add(shop);
  shop.userData.pick = { type: 'workshop' };
  const shopLbl = makeLabel(() => shop.position, 2.2); shopLbl.setName('Workshop');
  let appCubes = []; const appSeen = new Map();

  // your balcony: above the hall, where anything irreversible floats up to you
  const balc = V3(0, 5, 23);
  const deck = new THREE.Mesh(new THREE.BoxGeometry(14, 0.4, 4), mat(0xf2efe9, { roughness: 0.6 })); deck.position.copy(balc); scene.add(deck);
  const rail = new THREE.Mesh(new THREE.BoxGeometry(14, 0.1, 0.1), mat(C.gold, { metalness: 0.6, roughness: 0.3 })); rail.position.set(0, balc.y + 1.1, balc.z - 1.9); scene.add(rail);
  for (let i = -6; i <= 6; i += 2) { const post = new THREE.Mesh(new THREE.BoxGeometry(0.08, 1.1, 0.08), rail.material); post.position.set(i, balc.y + 0.55, balc.z - 1.9); scene.add(post); }
  for (const x of [-6, 6]) { const leg = new THREE.Mesh(new THREE.BoxGeometry(0.5, balc.y, 0.5), mat(0xd9dde5)); leg.position.set(x, balc.y / 2, balc.z); scene.add(leg); }
  deck.userData.pick = { type: 'gate' };
  const balcLbl = makeLabel(() => balc, 1.6); balcLbl.setName('You');
  const balcAnchor = () => balc;
  let gateCards = [];
  function setGate(items, proposals) {
    gateCards.forEach((c) => scene.remove(c)); gateCards = [];
    const all = items.map((g) => g.action).concat(proposals ? ['Board proposals wait on the classic page'] : []);
    all.slice(0, 3).forEach((txt, i) => {
      const m = new THREE.Mesh(new THREE.PlaneGeometry(6, 1.5), new THREE.MeshBasicMaterial({ map: textTexture([{ t: 'Needs you', size: 32, color: '#ff3b30', bold: true }, { t: clip(txt, 40), size: 30 }], { w: 768, h: 192, bg: 'rgba(255,255,255,.97)' }), transparent: true }));
      m.position.set((i - (Math.min(all.length, 3) - 1) / 2) * 6.6, balc.y + 4.5, balc.z + 0.5); m.userData.pick = { type: 'gate' }; m.userData.bob = i; scene.add(m); gateCards.push(m);
    });
  }

  // agents: orbs in orbit. Rings around an orb show its rank.
  const agents = new Map();
  const orbGeo = new THREE.SphereGeometry(0.55, 24, 16);
  function makeAgent(a) {
    const g = new THREE.Group();
    const m = new THREE.MeshStandardMaterial({ color: agentColor(a.uid), emissive: agentColor(a.uid), emissiveIntensity: 0.25, roughness: 0.2 });
    const orb = new THREE.Mesh(orbGeo, m); g.add(orb);
    const pane = new THREE.Mesh(new THREE.PlaneGeometry(1.3, 0.75), new THREE.MeshBasicMaterial({ color: 0x0a84ff, transparent: true, opacity: 0.08, side: THREE.DoubleSide, depthWrite: false }));
    pane.position.y = 1.35; g.add(pane);
    const halos = new THREE.Group(); g.add(halos);
    scene.add(g);
    const A = { uid: a.uid, g, orb, m, pane, halos, tier: -1, angle: 0, r: 18, rT: 18, t: Math.random() * 10 };
    orb.userData.pick = pane.userData.pick = { type: 'agent', id: a.uid };
    A.pos = () => (agents.get(a.uid) === A ? A.g.position : null);
    A.label = makeLabel(A.pos, 2.2); A.label.id = a.uid;
    agents.set(a.uid, A); return A;
  }
  function setRank(A, a) {
    if (A.tier === a.tier) return;
    A.halos.clear();
    for (let i = 0; i <= Math.min(a.tier, 4); i++) {
      const h = new THREE.Mesh(new THREE.TorusGeometry(0.8 + i * 0.18, 0.025, 6, 48), new THREE.MeshBasicMaterial({ color: agentColor(a.uid), transparent: true, opacity: 0.7 }));
      h.rotation.x = Math.PI / 2 + i * 0.35; h.rotation.y = i * 0.6; A.halos.add(h);
    }
    A.m.emissive.setHex(agentColor(a.uid)); A.tier = a.tier;
  }

  // talk threads: one line per pair that spoke; bright when the tip was acted on
  const threads = new Map();
  function setThreads(feed) {
    const pairs = new Map();
    for (const f of feed) if (f.kind === 'talk') { const k = [f.from, f.to].sort().join('|'); const p = pairs.get(k) || { n: 0, heard: 0 }; p.n++; if (f.heard) p.heard++; pairs.set(k, p); }
    for (const [k, T] of threads) if (!pairs.has(k)) { scene.remove(T.line); threads.delete(k); }
    for (const [k, p] of pairs) {
      let T = threads.get(k);
      if (!T) { const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(6), 3)); T = { line: new THREE.Line(g, new THREE.LineBasicMaterial({ transparent: true })), ids: k.split('|') }; scene.add(T.line); threads.set(k, T); }
      T.line.material.color.setHex(p.heard ? C.green : C.blue); T.line.material.opacity = Math.min(0.9, 0.15 + p.n * 0.08 + p.heard * 0.1);
    }
  }

  let last = null;
  const anchor = (id) => (id === 'chief' ? chiefAnchor : id === 'you' ? balcAnchor : pillars[id] ? pillars[id].anchor : agents.get(id)?.pos || null);
  const at = (id) => { const f = anchor(id); return f && f() ? f().clone() : null; };

  return {
    name: 'atrium', title: 'Atrium',
    intro: 'An office designed for agents. The goal is the light at the centre, and everything the team does is drawn in light around it. You watch and decide from the balcony.',
    zones: {
      all: { label: 'From your balcony', target: V3(0, 1, 2), pos: V3(0, 30, 54) }, core: { label: 'The goal', target: V3(0, 3, 0), pos: V3(0, 9, 14) },
      board: { label: 'Board pillars', target: V3(-19, 3, 0), pos: V3(-6, 9, 8) }, chief: { label: 'Governor', target: V3(19, 4, 0), pos: V3(8, 8, 8) },
      library: { label: 'Memory tree', target: V3(0, 4, -20), pos: V3(0, 8, -8) }, clients: { label: 'Clients', target: V3(-15, 2, 14), pos: V3(-6, 8, 24) },
      workshop: { label: 'Workshop', target: V3(15, 1, 14), pos: V3(6, 8, 24) }, gate: { label: 'Needs you', target: V3(0, 7, 22), pos: V3(0, 13, 48) },
    },
    legend: [
      [C.gold, 'The core', 'The goal. It glows brighter as progress rises; the orange ring at its base is the progress bar.'],
      [C.villager, 'An orb', 'One agent, in its own colour. The rings around it show its rank. The closer it orbits the core, the more value it has added.'],
      [0x0a84ff, 'The pane above an orb', 'What the agent is thinking: its stated reason for what it is doing now.'],
      [C.blue, 'A line between orbs', 'Two agents talk. It turns green when tips are acted on, and gets brighter the more they talk.'],
      [C.gold, 'The memory tree', 'One lit branch per lesson the team has learned. A light from the tree to an agent means a decision used memory.'],
      [C.Prudence, 'Three pillars', 'The board. Light rises up a pillar when that seat votes: green yes, red no, grey abstain.'],
      [C.chief, 'The purple ring', 'The Chief Governor. A purple wave is a directive to everyone.'],
      [0x5ac8fa, 'The blue portal', 'Clients. Briefs come in here as cards, coloured by status.'],
      [C.red, 'Red cards over the balcony', 'Decisions that cannot be undone. They wait for you and nobody else.'],
    ],
    sync(d, first) {
      last = d; setProgress(d.vision.progress || 0); setLeaves(d.memory.count); setThreads(d.feed);
      coreLabel.setThought(`${d.vision.name} · ${d.vision.progress}%`);
      treeLabel.setThought(`${d.memory.count} lessons · ${d.memory.facts} facts`);
      const live = new Set(d.agents.map((a) => a.uid));
      const cmax = Math.max(1, ...d.agents.map((a) => a.contribution || 0));
      const ids = d.agents.map((a) => a.uid).sort();
      for (const a of d.agents) {
        let A = agents.get(a.uid);
        if (!A) { A = makeAgent(a); A.angle = (ids.indexOf(a.uid) / Math.max(1, ids.length)) * Math.PI * 2; A.r = first ? 0 : R; if (!first) toast(`${a.uid} joined the team`); }
        if (!first && A.tier >= 0 && a.tier > A.tier) { burst(A.g.position, C.gold); toast(`${a.uid} promoted to ${roleName(a.role)}`); }
        setRank(A, a);
        A.rT = 5.5 + 12 * (1 - (a.contribution || 0) / cmax);
        if (first) A.r = A.rT;
        A.label.setName(a.uid, roleName(a.role)); A.agent = a;
        A.pane.material.opacity = a.status === 'running' ? 0.3 : a.status === 'awaiting_approval' ? 0.08 : 0.16;
      }
      for (const [id, A] of agents) if (!live.has(id)) { scene.remove(A.g); A.label.remove(); agents.delete(id); if (!first) toast(`${id} retired`); }
      const why = new Map(); for (const dc of d.decisions) { const m = /^(\S+) → /.exec(dc.decision || ''); if (m && !why.has(m[1])) why.set(m[1], dc.why); }
      for (const a of d.agents) agents.get(a.uid).label.setThought(why.get(a.uid) || (d.careers[a.uid] || []).slice(-1)[0]?.detail || a.task);
      chiefLbl.setThought(d.stall ? 'Stall: ' + d.stall : 'Keeping the team on the goal');
      setGate(d.gate, d.proposals.development || d.proposals.cap);
      balcLbl.setThought(d.gate.length ? `${d.gate.length} decision${d.gate.length > 1 ? 's' : ''} waiting` : 'Nothing needs you');
      // client briefs
      jobCards.forEach((c) => scene.remove(c)); jobCards = [];
      const J = d.jobs || { items: [] };
      J.items.slice(-8).forEach((j, i) => {
        const c = new THREE.Mesh(new THREE.BoxGeometry(0.9, 0.55, 0.05), new THREE.MeshStandardMaterial({ color: JC[j.status] ?? C.grey, emissive: JC[j.status] ?? C.grey, emissiveIntensity: 0.25 }));
        c.position.set(portalPos.x + 2.5 + (i % 4) * 1.1, 0.8 + Math.floor(i / 4) * 0.8, portalPos.z - 2 + (i % 4) * 0.5); c.rotation.y = Math.PI / 4; c.userData.pick = { type: 'jobs' };
        scene.add(c); jobCards.push(c);
      });
      portalLbl.setThought(J.total ? `${J.accepted} of ${J.total} accepted · ${J.open} open` : 'No client jobs yet');
      // apps
      appCubes.forEach((c) => scene.remove(c)); appCubes = [];
      const AC = { idea: 0xaeaeb2, building: C.amber, testing: C.blue, done: C.green, failed: C.red };
      d.workshop.slice(0, 9).forEach((app, i) => {
        const c = new THREE.Mesh(new THREE.BoxGeometry(0.6, 0.6, 0.6), new THREE.MeshStandardMaterial({ color: AC[app.status] ?? C.blue, emissive: AC[app.status] ?? C.blue, emissiveIntensity: 0.25 }));
        const a = (i / 9) * Math.PI * 2; c.position.set(shopPos.x + Math.cos(a) * 1.6, 1.4 + (i % 3) * 0.5, shopPos.z + Math.sin(a) * 1.6); c.userData.pick = { type: 'workshop' };
        scene.add(c); appCubes.push(c);
        if (appSeen.has(app.id) && appSeen.get(app.id) !== app.status) { appChanged(app); const A = agents.get(app.agent); if (A) arc(A.g.position, c.position, AC[app.status] ?? C.blue, 1.2, null, 0); }
        appSeen.set(app.id, app.status);
      });
      shopLbl.setThought(d.workshop.length ? `${d.workshop.length} apps` : 'No apps yet');
    },
    play(ev) {
      const x = ev.data;
      if (ev.type === 'msg') {
        const a = at(x.from), b = at(x.to);
        if (x.kind === 'talk' && a && b) {
          say(anchor(x.from), x.body, { kind: `to ${x.to}`, wire: x.wire, enc: x.enc, lift: 3.2 });
          arc(a, b, C.blue, 1.1, () => x.heard && (pulse(b.clone().setY(0), C.green), say(anchor(x.to), 'On it.', { kind: 'acted on the tip', cls: 'vote-yes', ms: 2600, lift: 3.2 })), 0);
        } else if (x.kind === 'vote') {
          for (const s of SEATS) {
            const m = new RegExp(s + ':\\s*(yes|no|abstain)\\s*(\\(([^)]*)\\))?', 'i').exec(x.body);
            if (m) { vote(s, m[1].toLowerCase()); say(pillars[s].anchor, m[3] || m[1], { kind: `${m[1]} — ${clip(x.body.split(' — ')[0], 40)}`, cls: m[1] === 'yes' ? 'vote-yes' : m[1] === 'no' ? 'vote-no' : '', ms: 6000, lift: 1.2 }); }
          }
        } else if (x.kind === 'board' && pillars[x.from]) say(pillars[x.from].anchor, x.body, { kind: 'board', lift: 1.2 });
        else if (x.kind === 'directive') { say(chiefAnchor, x.body, { kind: 'directive to everyone', lift: 2 }); ripple(chiefPos.clone().setY(0), C.chief, 22); }
        else if (x.kind === 'gate') { say(chiefAnchor, x.body, { kind: 'to you', lift: 2 }); arc(chiefPos, balc, C.red, 1.8, null, 0); }
        else if (x.kind === 'human') arc(balc, chiefPos, C.gold, 1.8, () => say(chiefAnchor, x.body, { kind: 'from you', lift: 2 }), 0);
        else if (x.kind === 'broadcast') { if (a) say(anchor(x.from), x.body, { kind: 'to everyone', lift: 3.2 }); ripple(V3(0, 0, 0), C.gold, 22); }
      } else if (ev.type === 'decision') {
        const m = /^(\S+) → (.*)$/.exec(x.decision || ''), A = m && agents.get(m[1]);
        if (A && /^write brief/.test(m[2])) arc(portal.position, A.g.position, 0x5ac8fa, 1.6, () => say(A.pos, x.why, { kind: m[2], lift: 3.2 }), 0);
        else if (A && (x.derived_from || []).length) arc(lightLeaf(), A.g.position, C.gold, 1.6, () => say(A.pos, x.why, { kind: `recalled ${x.derived_from.join(', ')}`, lift: 3.2 }), 0);
        else if (A) say(A.pos, x.why, { kind: 'decided: ' + m[2], ms: 4200, lift: 3.2 });
        else if (/brief|client|deliver/i.test(x.decision || '')) arc(portal.position, core.position, C.gold, 1.4, null, 0);
        else if (x.actor === 'board') SEATS.forEach((s) => (pillars[s].level = Math.max(pillars[s].level, 2)));
      } else if (ev.type === 'lesson') { arc(chiefPos, trunk.position.clone().setY(6), C.gold, 1.8, () => toast('A new branch grew on the memory tree'), 0); say(chiefAnchor, x.lesson, { kind: 'lesson learned', lift: 2 }); }
      else if (ev.type === 'career' && x.event === 'promote') { const A = agents.get(x.uid); if (A) { burst(A.g.position.clone().setY(0), C.gold); say(A.pos, x.detail, { kind: 'promoted', ms: 4000, lift: 3.2 }); } }
    },
    frame(dt, now) {
      const t = now / 1000;
      core.rotation.y += dt * 0.25; core.rotation.x = Math.sin(t * 0.3) * 0.2; core.position.y = 3.2 + Math.sin(t * 0.8) * 0.15;
      chiefRing.rotation.y += dt * 0.6; chiefRing.rotation.x = Math.sin(t * 0.5) * 0.4;
      portal.rotation.z += dt * 0.4;
      for (const A of agents.values()) {
        A.t += dt; A.angle += dt * 0.035 * (12 / Math.max(4, A.r)); A.r += (A.rT - A.r) * Math.min(1, dt * 0.8);
        A.g.position.set(Math.cos(A.angle) * A.r, 1.8 + Math.sin(A.t * 1.3) * 0.12, Math.sin(A.angle) * A.r);
        A.halos.rotation.y += dt * (0.4 + A.tier * 0.1);
        A.pane.quaternion.copy(camera.quaternion);
      }
      for (const T of threads.values()) {
        const a = agents.get(T.ids[0]), b = agents.get(T.ids[1]); T.line.visible = !!(a && b);
        if (a && b) { const p = T.line.geometry.attributes.position; p.setXYZ(0, a.g.position.x, a.g.position.y, a.g.position.z); p.setXYZ(1, b.g.position.x, b.g.position.y, b.g.position.z); p.needsUpdate = true; }
      }
      for (const s of SEATS) { const P = pillars[s]; P.level = Math.max(0, P.level - dt * 0.8); P.beam.scale.y = Math.max(0.001, P.level); P.beam.position.y = P.level / 2; }
      for (const L of leaves) { L.glow = Math.max(0, L.glow - dt); L.leaf.scale.setScalar(1 + L.glow * 0.6); }
      gateCards.forEach((c) => { c.position.y = balc.y + 4.5 + Math.sin(t * 1.5 + c.userData.bob) * 0.15; c.quaternion.copy(camera.quaternion); });
    },
  };
}
