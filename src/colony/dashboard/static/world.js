"use strict";
// The floor's engine: the camera, and drawing the world, its light and the agents.
// What can be done in the world is in play.js; the panels and tabs are in index.html.
const T = 28, PX = 2, SPEED = 3.2, BREAK_CHANCE = 0.45;   // tile px, art pixel px, tiles/s
const ROOM_NAMES = { workshop:"WORKSHOP", management:"MANAGEMENT", system:"SYSTEM", breakroom:"BREAKROOM",
                     library:"LIBRARY", observatory:"OBSERVATORY", garden:"GARDEN", lobby:"LOBBY", gallery:"GALLERY" };
const SHADE = 0.58;                                     // how much of the art's darkness is used: lower is brighter
const LEISURE = ["breakroom", "library", "observatory", "garden", "lobby", "gallery"];
const cv = document.getElementById("floor"), g = cv.getContext("2d");
let W = 0, H = 0;                                       // the world, in world pixels
const cam = { x:0, y:0, z:1, tx:0, ty:0, tz:1 };        // centre and zoom, and where they are heading
let scene = null, assets = null, art = null, artVersion = null;
let walkers = {}, effects = [], toasts = [], motes = [], seenBadges = null;
let bg = null, dark = document.createElement("canvas"), walk = null, things = [], lights = [], last = performance.now();

// --- small helpers ---
const rnd = (a, b) => a + Math.random() * (b - a);
const pick = xs => xs[Math.floor(Math.random() * xs.length)];
const col = c => (c && c[0] === "#") ? c : (art.palette.colors[c] || "#ff00ff");
function rgba(hex, a) {
  const n = parseInt(col(hex).slice(1), 16);
  return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
}
function roomOf(x, y) {
  for (const [k, [rx, ry]] of Object.entries(scene.rooms)) if (x >= rx && x < rx + 14 && y >= ry && y < ry + 7) return k;
  return null;
}
function curve(name, t) {
  const c = assets.curves[name], x = Math.max(0, Math.min(1, t)) * (c.length - 1);
  const i = Math.floor(x), f = x - i;
  return i >= c.length - 1 ? c[c.length - 1] : c[i] + (c[i + 1] - c[i]) * f;
}

// --- the camera: what part of the world the canvas shows ---
let DPR = 1, SW = 0, SH = 0, placed = false;             // screen size in CSS pixels
const still = matchMedia("(prefers-reduced-motion: reduce)");
function resize() {
  const box = cv.getBoundingClientRect();
  if (!box.width || !box.height) return;                  // another tab is open
  const whole = cam.tz <= fitZoom() * 1.02;
  DPR = Math.min(2, window.devicePixelRatio || 1); SW = box.width; SH = box.height;
  cv.width = Math.round(SW * DPR); cv.height = Math.round(SH * DPR);
  dark.width = Math.ceil(cv.width / 2); dark.height = Math.ceil(cv.height / 2);   // soft anyway: half is enough
  if (!W) return;
  if (!placed) { placed = true; if (SW < 760) showRoom("lobby", true); else showAll(true); }
  else if (whole) showAll(true);
  aim(cam.tx, cam.ty, cam.tz);
}
const fitZoom = () => W && SW ? Math.min(SW / W, SH / H) : 0;
function aim(x, y, z, now) {                              // look here; never far past the world's edge
  z = Math.max(fitZoom(), Math.min(4, z));
  const hw = SW / z / 2, hh = SH / z / 2;
  cam.tz = z;
  cam.tx = hw * 2 >= W ? W / 2 : Math.max(hw, Math.min(W - hw, x));
  cam.ty = hh * 2 >= H ? H / 2 : Math.max(hh, Math.min(H - hh, y));
  if (now || still.matches) Object.assign(cam, { x:cam.tx, y:cam.ty, z:cam.tz });
}
function moveCamera(dt) {
  const k = 1 - Math.exp(-dt * 9);
  cam.x += (cam.tx - cam.x) * k; cam.y += (cam.ty - cam.y) * k; cam.z += (cam.tz - cam.z) * k;
}
function look(ctx, scale) {
  const z = cam.z * DPR * scale;
  ctx.setTransform(z, 0, 0, z, cv.width * scale / 2 - cam.x * z, cv.height * scale / 2 - cam.y * z);
}
const toScreen = (x, y) => [(x - cam.x) * cam.z + SW / 2, (y - cam.y) * cam.z + SH / 2];
const toWorld = (x, y) => [(x - SW / 2) / cam.z + cam.x, (y - SH / 2) / cam.z + cam.y];
function inView(x, y, r) {
  const hw = SW / cam.z / 2 + r, hh = SH / cam.z / 2 + r;
  return Math.abs(x - cam.x) < hw && Math.abs(y - cam.y) < hh;
}
function showAll(now) { aim(W / 2, H / 2, 0, now); }
function showRoom(name, now) {
  const [rx, ry] = scene.rooms[name];
  aim((rx + 7) * T, (ry + 3) * T, Math.min(SW / (15 * T), SH / (9 * T)), now);
}

// --- art data -> canvases (rebuilt only when the art changes) ---
const spriteCache = new Map();
function spriteCanvas(s) {
  if (spriteCache.has(s)) return spriteCache.get(s);
  const c = document.createElement("canvas"); c.width = s.rows[0].length * PX; c.height = s.rows.length * PX;
  const x = c.getContext("2d");
  s.rows.forEach((row, y) => [...row].forEach((ch, i) => {
    if (ch === ".") return; x.fillStyle = col(s.ramp[+ch]); x.fillRect(i * PX, y * PX, PX, PX);
  }));
  spriteCache.set(s, c); return c;
}
function floorRoom(x, y) {               // doorways take the floor of the room they open into
  return roomOf(x, y) || roomOf(x, y + 1) || roomOf(x + 1, y) || roomOf(x - 1, y) || roomOf(x, y - 1);
}
function buildBackground() {
  spriteCache.clear();
  W = scene.grid[0].length * T; H = scene.grid.length * T;
  bg = document.createElement("canvas"); bg.width = W; bg.height = H;
  const b = bg.getContext("2d"), grid = scene.grid, P = art.palette.colors;
  b.fillStyle = P.void; b.fillRect(0, 0, W, H);
  const wallAt = (x, y) => y < 0 || y >= grid.length || x < 0 || x >= grid[0].length || grid[y][x] === "#";
  for (let y = 0; y < grid.length; y++) for (let x = 0; x < grid[0].length; x++) {
    if (!wallAt(x, y)) { b.drawImage(spriteCanvas(art.tiles.floors[floorRoom(x, y)]), x * T, y * T); continue; }
    if (!wallAt(x, y + 1)) {                                    // a wall face we look at
      b.drawImage(spriteCanvas(art.tiles.wall), x * T, y * T);
      b.fillStyle = P.wall_top; b.fillRect(x * T, y * T, T, 4);
      b.fillStyle = rgba("wall_shadow", 0.5); b.fillRect(x * T, y * T + T - 3, T, 3);
    } else {                                                    // wall seen from above
      b.fillStyle = P.wall_shadow; b.fillRect(x * T, y * T, T, T);
      b.fillStyle = rgba("wall_top", 0.35);
      if (!wallAt(x, y - 1)) b.fillRect(x * T, y * T, T, 2);
      if (!wallAt(x - 1, y)) b.fillRect(x * T, y * T, 2, T);
      if (!wallAt(x + 1, y)) b.fillRect(x * T + T - 2, y * T, 2, T);
    }
  }
  for (let y = 0; y < grid.length; y++) for (let x = 0; x < grid[0].length; x++) {   // contact shadows
    if (wallAt(x, y)) continue;
    if (wallAt(x, y - 1)) { const gr = b.createLinearGradient(0, y * T, 0, y * T + 12);
      gr.addColorStop(0, rgba("wall_shadow", 0.75)); gr.addColorStop(1, rgba("wall_shadow", 0));
      b.fillStyle = gr; b.fillRect(x * T, y * T, T, 12); }
    if (wallAt(x - 1, y)) { b.fillStyle = rgba("wall_shadow", 0.35); b.fillRect(x * T, y * T, 5, T); }
    if (wallAt(x + 1, y)) { b.fillStyle = rgba("wall_shadow", 0.25); b.fillRect(x * T + T - 4, y * T, 4, T); }
  }
  for (const [k, [rx, ry]] of Object.entries(scene.rooms)) {      // room tints and name plaques
    const name = ROOM_NAMES[k], px = rx * T + 7 * T, py = (ry - 1) * T + 4;
    b.font = "bold 9px ui-monospace, Consolas, monospace";
    const w = b.measureText(name).width + 12;
    b.fillStyle = "#000"; b.fillRect(px - w / 2 - 1, py + 4, w + 2, 15);
    b.fillStyle = P.trim; b.fillRect(px - w / 2, py + 5, w, 13);
    b.fillStyle = rgba("wall_shadow", 0.9); b.fillRect(px - w / 2 + 1, py + 6, w - 2, 11);
    b.fillStyle = P.light_warm; b.fillText(name, px - w / 2 + 6, py + 15);
  }
  // things that stand on the floor: station furniture and decor
  things = [];
  for (const [x, y, kind] of assets.fixtures) things.push({ x, y, prop: kind, fixture: true });
  for (const p of art.decor.placements) things.push({ x: p.x, y: p.y, prop: p.prop });
  const solid = new Set(things.map(t => t.x + "," + t.y));
  walk = grid.map((row, y) => [...row].map((c, x) => c === "#" || solid.has(x + "," + y)));
  dressThings();
  lights = things.filter(t => art.props.props[t.prop].light).map(t => {
    const L = art.props.props[t.prop].light, s = art.props.props[t.prop].sprite;
    return { x: t.x * T + T / 2, y: (t.y + 1) * T - s.rows.length * PX * 0.7, r: L.radius * T, color: L.color,
             flicker: L.flicker, seed: Math.random() * 100, thing: t };
  });
  resize();
  document.documentElement.style.setProperty("--panel", art.palette.colors.panel);
  for (const [v, k] of [["--text", "text"], ["--trim", "trim"], ["--warm", "light_warm"], ["--cool", "light_cool"],
                        ["--accent", "accent"], ["--void", "void"], ["--line", "wall"]])
    document.documentElement.style.setProperty(v, art.palette.colors[k]);
}

// --- walking: client-side routes on the walk grid (walls, furniture and decor are solid) ---
function bfs(from, to) {
  const key = p => p[0] + "," + p[1], prev = new Map([[key(from), null]]), q = [from];
  while (q.length) {
    const c = q.shift();
    if (c[0] === to[0] && c[1] === to[1]) break;
    for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      const n = [c[0] + dx, c[1] + dy];
      if (n[1] < 0 || n[1] >= walk.length || n[0] < 0 || n[0] >= walk[0].length) continue;
      const free = !walk[n[1]][n[0]] || (n[0] === to[0] && n[1] === to[1]);
      if (free && !prev.has(key(n))) { prev.set(key(n), c); q.push(n); }
    }
  }
  if (!prev.has(key(to))) return [from];
  const path = []; for (let c = to; c; c = prev.get(key(c))) path.push(c);
  return path.reverse();
}
const moving = w => w.i < w.path.length - 1;
function cellOf(w) { return w.path[Math.min(w.i + (w.f > 0.5 ? 1 : 0), w.path.length - 1)]; }  // the tile it is on
function goTo(w, target) {                         // an agent, the cat or you walks to tile [x, y], or beside what stands there; it is there when !moving(w)
  const from = cellOf(w);
  w.path = bfs(from, target); w.i = 0; w.f = 0; w.target = target;
  if (w.path.length > 1 && walk[target[1]][target[0]]) w.path.pop();   // beside the stove, not in the fire
}
function sendTo(w, now, spot, pose, seconds, then) {   // from think: walk to [x, y], stay so long in the pose, and then() runs there
  goTo(w, spot); w.wandering = true; w.pose = pose; w.then = then || null;
  w.idleUntil = now + seconds + w.path.length / SPEED;
}
function updateWalker(a) {                         // at each news from the server, for each of its agents: walkers[name] is where it is
  const home = scene.stations[a.station];
  let w = walkers[a.name];
  if (!w) {
    w = walkers[a.name] = { a, path:[home], i:0, f:0, hop:-1, face:1, target:home, idleUntil:rnd(2, 6),
                            pose:"stand", seed:Math.random() * 10, wandering:false };
  }
  w.a = a;                                         // w.a is the server's, new every 5 seconds: what the page notes about an agent goes on w
  if (a.activity !== "idle") { w.wandering = false; w.then = null; }   // work comes first
  const atHome = w.target[0] === home[0] && w.target[1] === home[1];
  if (!w.wandering && !atHome) { goTo(w, home); w.pose = "stand"; }   // idle and on its way somewhere: w.wandering = true, or it is called home
}
function interaction(w) {
  return art.idle.interactions[w.a.activity] || null;
}
function think(w, now) {                          // idle agents wander between the room's idle spots
  if (w.a.activity !== "idle" || moving(w)) return;
  if (partying(w, now) || now < w.idleUntil) return;
  if (w.then) { const then = w.then; w.then = null; then(); return; }

  if (Math.random() < 0.01) {
    const targets = things.filter(t => ["flowers", "stove", "globe"].includes(t.prop));
    if (targets.length > 0) {
      const target = pick(targets);
      sendTo(w, now, [target.x, target.y], pick(art.idle.beats[0].poses), rnd(3, 6), () => {
        happens(target);
      });
      return;
    }
  }

  const homeRoom = roomOf(...scene.stations[w.a.station]) || "breakroom";
  const room = Math.random() < BREAK_CHANCE ? pick(LEISURE) : homeRoom;
  const beats = art.idle.beats.filter(b => b.room === room);
  if (!beats.length) { w.idleUntil = now + 5; return; }
  const beat = pick(beats), taken = new Set(Object.values(walkers).filter(o => o !== w).map(o => o.target + ""));
  const spots = beat.spots.filter(s => !taken.has(s + ""));
  if (!spots.length) { w.idleUntil = now + 3; return; }
  sendTo(w, now, pick(spots), pick(beat.poses), rnd(beat.min_s, beat.max_s));
}
function advance(w, dt, speed) {                   // one step along its path
  if (!moving(w)) return;
  w.f += dt * speed;
  while (w.f >= 1 && moving(w)) { w.f -= 1; w.i += 1; }
  if (!moving(w)) w.f = 0;
}
function step(dt, now) {                           // every frame: moves everyone
  for (const w of Object.values(walkers)) {
    think(w, now);
    if (w.hop >= 0) { w.hop += dt / 0.6; if (w.hop > 1) w.hop = -1; }
    if (w.pose === "pace" && !moving(w) && w.a.activity === "idle" && Math.random() < dt * 0.6) {
      const [x, y] = cellOf(w), opts = [[x + 1, y], [x - 1, y]].filter(([a, b]) => !walk[b][a]);
      if (opts.length) { const t = w.target; goTo(w, pick(opts)); w.target = t; }
    }
    advance(w, dt, SPEED);
  }
  play(dt, now);
  effects = effects.filter(e => (e.t += dt) < e.frames.length / assets.fps);
  toasts = toasts.filter(t => (t.t += dt) < 3.5);
  stepMotes(dt);
}
function pos(w) {                                  // where it is now, in tiles
  const p = w.path[w.i], n = w.path[Math.min(w.i + 1, w.path.length - 1)], e = w.steady ? w.f : curve("smooth", w.f);
  if (n[0] !== p[0]) w.face = n[0] > p[0] ? 1 : -1;
  return [p[0] + (n[0] - p[0]) * e, p[1] + (n[1] - p[1]) * e];
}

// --- particles: ambient per room, plus what agents do at furniture ---
function spawn(kind, x, y, color, vy, life, extra = {}) {
  motes.push({ kind, x, y, vx: rnd(-6, 6), vy, life, t: 0, color, seed: Math.random() * 6, ...extra });
}
function stepMotes(dt) {
  if (!art) return;
  for (const a of art.decor.ambient) {
    if (Math.random() > a.rate * dt) continue;
    const [rx, ry] = scene.rooms[a.room];
    let x = (rx + Math.random() * 14) * T, y = (ry + Math.random() * 7) * T;
    if (a.kind === "embers") {                        // embers rise from lit things in the room
      const src = lights.filter(l => roomOf(l.thing.x, l.thing.y) === a.room);
      if (src.length) { const l = pick(src); x = l.x + rnd(-6, 6); y = l.y + rnd(-4, 4); }
    }
    if (a.kind === "drips") y = (ry + rnd(0, 0.5)) * T;
    spawn(a.kind, x, y, a.color, a.speed * T, a.life_s * rnd(0.7, 1.2));
  }
  for (const m of motes) {
    m.t += dt;
    m.x += (m.vx + Math.sin(m.t * 2 + m.seed) * (m.kind === "motes" ? 6 : 10)) * dt;
    m.y += m.vy * dt; if (m.g) m.vy += m.g * dt;
  }
  motes = motes.filter(m => m.t < m.life);
  if (motes.length > 600) motes.splice(0, motes.length - 600);
}
function drawMotes() {
  g.globalCompositeOperation = "lighter";
  for (const m of motes) {
    const life = m.t / m.life, a = Math.sin(Math.PI * life) * (m.kind === "motes" ? 0.5 : 0.9);
    g.fillStyle = rgba(m.color, a);
    if (m.kind === "hearts") { g.fillRect(m.x, m.y, 2, 4); g.fillRect(m.x + 4, m.y, 2, 4); g.fillRect(m.x + 1, m.y + 2, 4, 4); }
    else if (m.kind === "drips") g.fillRect(m.x, m.y, 1, 4);
    else if (m.kind === "spores") { const s = 2 + Math.sin(m.t * 5 + m.seed); g.fillRect(m.x, m.y, s, s); }
    else if (m.kind === "sparks") g.fillRect(m.x, m.y, 2, 2);
    else if (m.kind === "pages") { g.fillStyle = rgba("paper", a); g.fillRect(m.x, m.y, 4, 3); }
    else if (m.kind === "steam") { g.fillStyle = `rgba(200,200,220,${a * 0.25})`; g.beginPath();
      g.arc(m.x, m.y, 3 + m.t * 6, 0, 7); g.fill(); }
    else g.fillRect(m.x, m.y, m.kind === "embers" ? 2 : 1.5, m.kind === "embers" ? 2 : 1.5);
  }
  g.globalCompositeOperation = "source-over";
}
function furnitureOf(w) {                          // the station furniture right north of an agent
  const [x, y] = cellOf(w);
  return things.find(t => t.fixture && t.x === x && t.y === y - 1);
}
function workEffects(w, dt, time) {
  const it = interaction(w);
  if (!it || moving(w)) return;
  const f = furnitureOf(w), [ax, ay] = pos(w), fx = (f ? f.x : ax) * T + T / 2, fy = (f ? f.y : ay - 1) * T + T / 2;
  if (it.effect === "sparks" && Math.random() < dt * 14)
    spawn("sparks", fx + rnd(-8, 8), fy, pick(["glow", "light_warm", "#ffffff"]), rnd(-90, -40), rnd(0.3, 0.6), { g: 260, vx: rnd(-60, 60) });
  if (it.effect === "pages" && Math.random() < dt * 1.5)
    spawn("pages", ax * T + T / 2, ay * T, "paper", -18, 1.6);
  if (it.effect === "steam" && Math.random() < dt * 5)
    spawn("steam", ax * T + T / 2, ay * T, "#ffffff", -22, 1.4);
}

// --- lighting: darkness everywhere, with holes cut by lights and coloured glow added back ---
function lightList(time) {
  const out = [];
  const pausedDim = scene.paused ? 0.45 : 1;
  for (const l of lights) {
    if (l.thing.off || !inView(l.x, l.y, l.r * 1.6)) continue;
    const fl = 1 - l.flicker * 0.18 * (Math.sin(time * 9 + l.seed) * 0.5 + Math.sin(time * 23 + l.seed * 3) * 0.5 + 1) / 2;
    let boost = 1;
    const user = Object.values(walkers).find(w => !moving(w) && furnitureOf(w) === l.thing && interaction(w));
    if (user || l.thing.lit > time) boost = 1.35 + 0.15 * Math.sin(time * 20);
    out.push({ x: l.x, y: l.y, r: l.r * fl * boost * pausedDim, color: l.color, a: Math.min(1, 0.62 * boost) });
  }
  for (const w of Object.values(walkers)) {         // everyone carries a little light
    const [x, y] = pos(w), it = interaction(w);
    out.push({ x: x * T + T / 2, y: y * T + T / 2, r: T * 1.6, color: "light_warm", a: 0.18 });
    if (it && it.effect === "glow") out.push({ x: x * T + T / 2, y: y * T, r: T * (2 + 0.3 * Math.sin(time * 4)), color: "accent", a: 0.5 });
    if (it && it.effect === "scan" && !moving(w)) out.push({ x: x * T + T / 2, y: y * T - 4, r: T * 2.2, color: "light_cool", a: 0.6 });
  }
  out.push(...extraLights(time));
  for (const e of effects) out.push({ x: e.x, y: e.y, r: T * 2.5, color: e.light, a: 0.8 * (1 - e.t / 1.2) });
  return out;
}
function drawLighting(time) {
  const d = dark.getContext("2d"), L = lightList(time);
  d.setTransform(1, 0, 0, 1, 0, 0); d.globalCompositeOperation = "source-over"; d.clearRect(0, 0, dark.width, dark.height);
  look(d, dark.width / cv.width);
  const depth = Math.min(0.97, art.decor.darkness * SHADE + (scene.paused ? 0.12 : 0));
  d.fillStyle = rgba("void", depth); d.fillRect(0, 0, W, H);
  for (const [k, [rx, ry]] of Object.entries(scene.rooms)) {     // each room's shadows take its tint
    const tint = art.decor.tint[k];
    if (tint) { d.clearRect(rx * T, ry * T, 14 * T, 7 * T); d.fillStyle = rgba(tint, depth); d.fillRect(rx * T, ry * T, 14 * T, 7 * T); }
  }
  d.globalCompositeOperation = "destination-out";
  for (const l of L) {
    const gr = d.createRadialGradient(l.x, l.y, 0, l.x, l.y, l.r);
    gr.addColorStop(0, `rgba(0,0,0,${Math.min(1, l.a * 1.5)})`); gr.addColorStop(0.35, `rgba(0,0,0,${l.a * 0.8})`);
    gr.addColorStop(0.7, `rgba(0,0,0,${l.a * 0.25})`);
    gr.addColorStop(1, "rgba(0,0,0,0)");
    d.fillStyle = gr; d.fillRect(l.x - l.r, l.y - l.r, l.r * 2, l.r * 2);
  }
  g.setTransform(1, 0, 0, 1, 0, 0); g.imageSmoothingEnabled = true; g.drawImage(dark, 0, 0, cv.width, cv.height);
  look(g, 1);
  g.globalCompositeOperation = "lighter";
  for (const l of L) {
    const gr = g.createRadialGradient(l.x, l.y, 0, l.x, l.y, l.r * 0.9);
    gr.addColorStop(0, rgba(l.color, 0.3 * l.a)); gr.addColorStop(0.5, rgba(l.color, 0.08 * l.a)); gr.addColorStop(1, rgba(l.color, 0));
    g.fillStyle = gr; g.fillRect(l.x - l.r, l.y - l.r, l.r * 2, l.r * 2);
  }
  g.globalCompositeOperation = "source-over";
}

// --- agents and props, drawn in depth order ---
function drawThing(t, time) {
  const p = art.props.props[t.prop], c = spriteCanvas(p.sprite);
  const x = t.x * T + T / 2 - c.width / 2, y = (t.y + 1) * T - c.height;
  g.fillStyle = "rgba(0,0,0,0.35)"; g.fillRect(x + 2, (t.y + 1) * T - 3, c.width - 4, 3);
  const shake = t.shake > time ? Math.round(Math.sin(time * 60) * 2) : 0;
  if (t === hovered) { g.filter = "brightness(1.6)"; }
  g.drawImage(c, Math.round(x) + shake, Math.round(y));
  if (t === hovered) g.filter = "none";
  drawOnThing(t, x + shake, y, time);
  if (t.prop === "test_bench") {                    // the screen scrolls while someone tests here
    const user = Object.values(walkers).find(w => !moving(w) && furnitureOf(w) === t && w.a.activity === "testing");
    if (user) { const ly = y + 8 + ((time * 30) % 10); g.fillStyle = rgba("light_cool", 0.8); g.fillRect(x + 6, ly, c.width - 12, 2); }
  }
}
function figureOf(w) {                              // in the clothes they chose; unpacked when first seen
  const f = assets.sprites[w.a.called];
  if (Array.isArray(f.at)) {
    const [dx, dy] = f.at, dots = rows => rows.flatMap((r, y) => [...r].flatMap((k, x) => k === "." ? [] : [[x + dx, y + dy, f.palette[k]]]));
    f.walk = f.walk.map(dots); f.idle = f.idle.map(dots); f.at = null;
  }
  return f;
}
function poseFrame(w, time) {
  const frames = figureOf(w);
  if (moving(w)) return { px: frames.walk[Math.floor(time * 8) % 4], dy: 0 };
  const it = interaction(w), pose = it ? it.pose : w.pose;
  let px = frames.idle[Math.floor(time * 1.5 + w.seed) % 2], dy = 0, extra = [];
  const hands = px.filter(([x, y]) => y >= 7 && y <= 8 && (x === 0 || x === 1 || x === 8 || x === 9));
  if (pose === "sit") { px = px.filter(([, y]) => y < 9); dy = 4; extra.push([2, 9, "#2e2018"], [3, 9, "#2e2018"], [6, 9, "#2e2018"], [7, 9, "#2e2018"]); }
  if (pose === "read") extra.push(...[[3, 7], [4, 7], [5, 7], [6, 7], [3, 8], [6, 8]].map(([x, y]) => [x, y, col(x < 5 ? "paper" : "red")]));
  if (pose === "tinker" && Math.floor(time * 7 + w.seed) % 2) px = px.map(([x, y, c]) => hands.some(h => h[0] === x && h[1] === y) ? [x, y - 1, c] : [x, y, c]);
  if (pose === "stretch" && (time + w.seed) % 3 < 1) px = px.map(([x, y, c]) => hands.some(h => h[0] === x && h[1] === y) ? [x, y - 7, c] : [x, y, c]);
  const flip = pose === "look" && Math.floor((time + w.seed) / 1.7) % 2 === 1;
  if (pose === "sip") { const up = (time + w.seed) % 4 < 1; extra.push([8, up ? 4 : 7, col("trim")], [8, up ? 5 : 8, col("trim")]); }
  return { px: px.concat(extra), dy, flip };
}
function drawAgent(w, time, bubbles) {             // every frame
  const [x, y] = pos(w), lift = w.hop >= 0 ? curve("hop", w.hop) * 14 : 0;
  const { px, dy, flip } = poseFrame(w, time);
  const ox = Math.round(x * T + T / 2 - 10), oy = Math.round(y * T + T - 24 - lift + dy);
  g.fillStyle = "rgba(0,0,0,0.45)"; g.beginPath(); g.ellipse(x * T + T / 2, y * T + T - 2, 8, 3, 0, 0, 7); g.fill();
  if (watched && watched === w.a.name) { g.strokeStyle = col("light_warm"); g.lineWidth = 2; g.beginPath(); g.ellipse(x * T + T / 2, y * T + T - 2, 12, 5, 0, 0, 7); g.stroke(); }
  const face = ((w.a.activity !== "idle" && !moving(w)) ? 1 : w.face) * (flip ? -1 : 1);
  for (const [sx, sy, c] of px) {
    g.fillStyle = c;
    g.fillRect(ox + (face < 0 ? 9 - sx : sx) * PX, oy + sy * PX, PX, PX);
  }
  if (w.a.team) { g.fillStyle = "#000"; g.fillRect(ox + 19, oy - 1, 9, 10); g.fillStyle = assets.team_colors[Math.min(w.a.team, assets.team_colors.length) - 1]; g.fillRect(ox + 20, oy, 7, 8);
    g.fillStyle = "#fff"; g.font = "bold 8px ui-monospace, Consolas, monospace"; g.fillText(w.a.team, ox + 21, oy + 7); }
  const said = w.say && w.say.until > time ? w.say.lines : w.a.bubble;
  if (said.length && (w.say || !moving(w))) bubbles.push([said, ox + 10, oy - 6]);
}
function drawWorld(time) {
  const list = things.filter(t => inView(t.x * T, t.y * T, 80)).map(t => [(t.y + 1) * T, () => drawThing(t, time)]);
  for (const w of Object.values(walkers)) { const [, y] = pos(w); list.push([(y + 1) * T + 1, () => drawAgent(w, time, bubbles)]); }
  const bubbles = [];
  list.push(...drawGuests(time, bubbles));
  list.sort((a, b) => a[0] - b[0]).forEach(([, f]) => f());
  return bubbles;
}
function drawName(w) {                              // on the screen too; from afar only on whoever you follow
  if (w === hovered || (cam.z < 1.3 && watched !== w.a.name)) return;
  const [x, y] = pos(w), [cx, top] = toScreen(x * T + T / 2, y * T + T);
  if (cx < 0 || cx > SW || top < 0 || top > SH) return;
  g.font = "11px ui-monospace, Consolas, monospace";
  const wide = g.measureText(w.a.called).width;
  g.fillStyle = "rgba(0,0,0,0.6)"; g.fillRect(Math.round(cx - wide / 2 - 3), Math.round(top + 1), Math.round(wide + 6), 14);
  g.fillStyle = col(watched === w.a.name ? "light_warm" : "text"); g.fillText(w.a.called, Math.round(cx - wide / 2), Math.round(top + 12));
}
function drawBubble(lines, wx, wy) {                 // drawn on the screen, so it reads at any zoom
  const [sx, top] = toScreen(wx, wy), cx = Math.round(sx);
  if (cx < 0 || cx > SW || top < 0 || top > SH) return;
  g.font = "12px ui-monospace, Consolas, monospace";
  const w = Math.max(...lines.map(l => g.measureText(l).width)) + 12, h = lines.length * 14 + 7;
  const x = Math.round(Math.max(2, Math.min(SW - w - 2, cx - w / 2))), y = Math.round(top - h - 6);
  g.fillStyle = "#000"; g.fillRect(x - 1, y - 1, w + 2, h + 2);
  g.fillStyle = col("panel"); g.fillRect(x, y, w, h);
  g.fillStyle = col("trim"); g.fillRect(x, y, w, 1); g.fillRect(cx - 3, y + h, 6, 2); g.fillRect(cx - 1, y + h + 2, 2, 2);
  g.fillStyle = col("text"); lines.forEach((l, i) => g.fillText(l, x + 6, y + 14 + i * 14));
}
function drawEffects() {
  g.globalCompositeOperation = "lighter";
  for (const e of effects) {
    const frame = e.frames[Math.min(e.frames.length - 1, Math.floor(e.t * assets.fps))];
    frame.forEach(([x, y, a], i) => {
      g.globalAlpha = a; g.fillStyle = e.colors[i % e.colors.length];
      g.fillRect(e.x + x - 2, e.y + y - 2, e.size, e.size);
    });
  }
  g.globalAlpha = 1; g.globalCompositeOperation = "source-over";
}
function drawVignette() {
  const gr = g.createRadialGradient(SW / 2, SH / 2, Math.min(SW, SH) * 0.45, SW / 2, SH / 2, Math.max(SW, SH) * 0.68);
  gr.addColorStop(0, "rgba(0,0,0,0)"); gr.addColorStop(1, "rgba(0,0,0,0.3)");
  g.fillStyle = gr; g.fillRect(0, 0, SW, SH);
}
function drawOverlay() {
  if (scene.paused) banner("PAUSED: " + (scene.pause_reason || "a game has the GPU"), col("light_warm"), 30, true);
  toasts.forEach((t, i) => {
    const y = 60 + i * 34 - Math.max(0, (t.t - 3) * 60);
    g.globalAlpha = Math.min(1, (3.5 - t.t) * 2);
    g.fillStyle = "#000"; g.fillRect(SW / 2 - 161, y - 21, 322, 30);
    g.fillStyle = col("panel"); g.fillRect(SW / 2 - 160, y - 20, 320, 28);
    g.strokeStyle = col("light_warm"); g.strokeRect(SW / 2 - 157.5, y - 17.5, 315, 23);
    banner("\u2605 ACHIEVEMENT: " + t.name, col("light_warm"), y);
    g.globalAlpha = 1;
  });
}
function banner(msg, color, y, boxed) {
  g.font = "bold 14px ui-monospace, Consolas, monospace";
  const w = g.measureText(msg).width;
  if (boxed) { g.fillStyle = "rgba(0,0,0,0.7)"; g.fillRect((SW - w) / 2 - 12, y - 18, w + 24, 26); }
  g.fillStyle = color; g.fillText(msg, (SW - w) / 2, y);
}
function frame(t) {
  const dt = Math.min(0.1, (t - last) / 1000), time = t / 1000; last = t;
  if (scene && assets && art && bg && !document.getElementById("floorView").hidden) {
    step(dt, time);
    for (const w of Object.values(walkers)) workEffects(w, dt, time);
    moveCamera(dt);
    g.setTransform(1, 0, 0, 1, 0, 0); g.fillStyle = col("void"); g.fillRect(0, 0, cv.width, cv.height);
    g.imageSmoothingEnabled = false; look(g, 1);
    g.drawImage(bg, 0, 0);
    const bubbles = drawWorld(time);
    drawLighting(time); g.imageSmoothingEnabled = false; drawMotes(); drawRipples(); drawEffects();
    g.setTransform(DPR, 0, 0, DPR, 0, 0);                     // from here on in screen pixels
    drawVignette(); drawMap(); drawLabels(time);
    if (scene) Object.values(walkers).forEach(drawName);
    for (const b of bubbles) drawBubble(...b);
    drawOverlay();
  }
  requestAnimationFrame(frame);
}
