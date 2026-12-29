"use strict";
// What can be done in the world: you walk around in it, and every thing, agent and room reacts.
// Nothing here changes what the agents do, except a request sent at the front desk.
// Lamps, flowers and where you are belong to this browser only.
const BADGES = {
  "first-job":"the first job that passed its tests", "clean-code":"code without a single lint issue",
  "comeback":"a job that passed after failing first", "big-brain":"the bigger model was called in",
  "game-on":"stepped aside so a game could have the graphics card", "streak-5":"five jobs passed in a row",
};
const ROLES = {
  executor:["Executor", "Writes the code a job asks for."], tester:["Tester", "Runs the tests and says what broke."],
  lead:["Squad lead", "Keeps one squad on track."], researcher:["Researcher", "Looks things up, also on the web."],
  manager:["Manager", "Plans the work and answers questions."], best_practice:["Best-practice reviewer", "Has the last word on new art and code."],
  quality:["Quality", "Scores finished work out of 10."], art_director:["Art director", "Decides how things should look."],
  reporter:["Reporter", "Writes the reports in the library."], log_reviewer:["Resolver", "Reads the logs and fixes what keeps going wrong."],
  efficiency:["Efficiency", "Looks for ways to make Colony faster and better."], front_desk:["Front desk", "Takes your requests and finds the right teams."],
  auditor:["Auditor", "Checks once a day that Colony itself is sound: timing, efficiency, code and security."],
};
const IDLE_WORDS = ["all quiet", "waiting for work", "just thinking", "nice lantern", "need anything?", "taking a break"];
const LAMPS = ["lamp", "lantern", "crystal", "mushrooms"];
const cat = { cat:true, path:[[8, 19]], i:0, f:0, face:1, target:[8, 19], until:0, asleep:false, likes:0 };
const me = { me:true, steady:true, path:[[23, 18]], i:0, f:0, hop:-1, face:1, target:[23, 18], pose:"stand", seed:0,
             a:{ name:"you", called:"you", role:"you", team:0, activity:"idle", bubble:[], station:"" } };
const held = new Set();
let tapped = null;                                // a key pressed and let go between two frames still counts
let hovered = null, follow = null, party = 0, ripples = [], pictures = [], plans = [], mapBox = null, shownBadges = "";
let clock = performance.now() / 1000, cardNow = null, watched = null;   // watched: the agent whose card is open

const kept = (k, v) => { try { return v === undefined ? JSON.parse(localStorage.getItem("colony." + k)) : localStorage.setItem("colony." + k, JSON.stringify(v)); } catch { return null; } };
let off = new Set(kept("off") || []), watered = kept("watered") || {};
const keyOf = t => t.x + "," + t.y;
const titleCase = s => s[0].toUpperCase() + s.slice(1).replace(/_/g, " ");
const getJson = url => fetch(url).then(r => { if (!r.ok) throw new Error(r.status); return r.json(); });

// --- the wing joins the art in use ---
function withWing(a, w) {
  if (!w) return a;
  return { ...a, tiles:{ ...a.tiles, floors:{ ...a.tiles.floors, ...w.floors } }, props:{ props:{ ...a.props.props, ...w.props } },
    decor:{ ...a.decor, placements:[...a.decor.placements, ...w.placements], ambient:[...a.decor.ambient, ...w.ambient], tint:{ ...a.decor.tint, ...w.tint } },
    idle:{ ...a.idle, beats:[...a.idle.beats, ...w.beats] } };
}
function dressThings() {                          // each build of the floor: switches, flowers, trophies, frames
  let frame = 0, stand = 0;
  for (const t of things) {
    t.off = off.has(keyOf(t));
    if (t.prop === "flowers" && Date.now() - (watered[keyOf(t)] || 0) < 864e5) t.prop = "bloom";
    if (t.prop === "frame") t.n = frame++;           // which frame it is: it shows pictures[t.n], always the same one
    if (t.prop === "trophy") { t.badge = Object.keys(BADGES)[stand++]; if (scene.achievements.includes(t.badge)) t.prop = "trophy_won"; }
  }
  shownBadges = scene.achievements + "";
}

// --- cards: what a thing or an agent has to say ---
function openCard(title, body, live) { watched = null; document.getElementById("card").classList.remove("right"); cardNow = { title, body, live }; drawCard(); }
function drawCard() {
  const box = document.getElementById("card"), kids = cardNow.body();
  box.replaceChildren(el("div", { className:"row top" }, el("h3", { id:"cardTitle", textContent:cardNow.title }),
    el("button", { textContent:"\u2715", ariaLabel:"Close", onclick:closeCard })), ...kids);
  box.hidden = false;
}
function refreshCard() {                          // redrawn only when it says something new
  if (!cardNow || !cardNow.live) return;
  const text = el("div", {}, ...cardNow.body()).textContent, box = document.getElementById("card");
  if (!box.textContent.endsWith(text)) drawCard();
}
function closeCard() { cardNow = null; watched = null; document.getElementById("card").hidden = true; }
function loadCard(title, url, body) {             // the same card, filled when the answer is there
  openCard(title, () => [el("p", { className:"note", textContent:"One moment..." })]);
  const mine = cardNow, fill = b => { if (cardNow === mine) { mine.body = b; drawCard(); } };
  getJson(url).then(d => fill(() => body(d))).catch(() => fill(() => [el("p", { textContent:"Colony didn't answer. Try again in a moment." })]));
}
const para = (s, cls) => el("p", { textContent:s, className:cls || "" });
const button = (s, f) => el("button", { textContent:s, onclick:f });
const row = (...b) => el("div", { className:"row" }, ...b);
const bullets = xs => el("ul", {}, ...xs.map(x => el("li", { textContent:x })));

const DOING = { thinking:"Thinking", testing:"Running tests", asking:"Asking a question", answering:"Answering a question", working:"Working", triaging:"Deciding what to do next", rejected:"Starting over", pausing:"Making room for a game", refusing:"Refusing", "asking you":"Asking you" };
const DREAMS = { sit:"sitting down for a bit", read:"reading a book", tinker:"tinkering with something", stretch:"stretching", look:"looking around", sip:"having a warm drink", pace:"pacing up and down", stand:"standing around" };
const secs = ts => Math.max(1, Math.round(Date.now() / 1000 - ts));
function portrait(cv2, w, tick) {                 // a close-up of the little figure
  const c = cv2.getContext("2d"), p = 5;
  c.clearRect(0, 0, cv2.width, cv2.height);
  for (const [x, y, k] of figureOf(w).idle[tick % 2]) { c.fillStyle = k; c.fillRect((x + 1) * p, (y + 3) * p, p, p); }
}
function agentCard(w) {                           // over their shoulder: it stays up to date while it is open
  const name = w.a.name, [title, what] = ROLES[w.a.role], who = () => walkers[name] || w;
  const face = el("canvas", { width:60, height:75, className:"face", ariaHidden:"true" });
  const doing = el("p", { className:"doing" }), on = el("p", { className:"on" }), screen = el("pre", { className:"screen", ariaLabel:"What they are writing" });
  const recent = el("ul", { className:"recent" }), where = para("", "note"), chat = button("Open the chat", () => { openChat(chat.dataset.id); showView("askView"); });
  const trail = button("", () => { follow = follow === who() ? null : who(); if (follow) aim(cam.tx, cam.ty, Math.max(cam.tz, 2)); paint(); });
  let seen = null, failed = false, tick = 0;
  const put = (n, s) => { if (n.textContent !== s) n.textContent = s; };    // the same buttons all along, so no click gets lost
  function paint() {
    const now = who(), room = roomOf(...cellOf(now)), idle = now.a.activity === "idle" && !(seen && seen.busy);
    portrait(face, now, scene.paused ? 0 : tick);
    put(doing, scene.paused ? "Paused, taking a break" : seen && seen.busy ? `${seen.text ? "Writing" : "Thinking"}, ${secs(seen.since)} s so far`
      : !idle ? DOING[now.a.activity] || "Working" : moving(now) ? "Free, off for a walk" : `Free, ${DREAMS[now.pose] || "standing around"}`);
    put(on, seen && seen.on && !idle ? `For: ${seen.on}` : ""); on.hidden = !on.textContent;
    const text = seen && seen.busy ? seen.text : "", low = screen.scrollHeight - screen.scrollTop - screen.clientHeight < 30;
    screen.hidden = !text; put(screen, text); if (low) screen.scrollTop = screen.scrollHeight;
    chat.hidden = !(seen && seen.chat && !idle); chat.dataset.id = (seen && seen.chat) || "";
    const lines = !seen ? [failed ? "Couldn't look just now. Trying again." : "One moment..."]
      : seen.recent.length ? seen.recent.map((r, i, all) => `${ago(r.ts)}: ${r.text}${r.on && r.on !== (all[i - 1] || {}).on ? `, for "${r.on}"` : ""}`) : ["Nothing lately."];
    if (lines.join("\n") !== recent.dataset.said) { recent.dataset.said = lines.join("\n"); recent.replaceChildren(...lines.map(l => el("li", { textContent:l }))); }
    put(where, `In the ${{ management:"management office", system:"system room" }[room] || room || "doorway"}.`); put(trail, follow === now ? "Stop following" : "Follow");
  }
  openCard(`${w.a.called}, ${title.toLowerCase()}${w.a.team ? ` of squad ${w.a.team}` : ""}`, () => [el("div", { className:"who" }, face, el("div", {}, doing, on, where)), screen, el("h4", { textContent:"Lately" }), recent, para(what, "note"), para(`\u201c${figureOf(w).says}\u201d`, "says"), row(chat, trail)]);
  const mine = cardNow; watched = name; paint();
  document.getElementById("card").classList.toggle("right", toScreen(pos(who())[0] * T, 0)[0] < SW / 2);   // not on top of them
  async function look() {
    if (cardNow !== mine) return;
    if (!document.hidden && view === "floorView") {
      try { seen = await getJson(`/dashboard/agents/${encodeURIComponent(name)}`); failed = false; } catch { failed = true; }
      if (cardNow !== mine) return;
      tick++; paint();
    }
    setTimeout(look, 700);
  }
  look();
}
function askCard() {
  openCard("Front desk", () => {
    const box = el("textarea", { rows:4, maxLength:4000, ariaLabel:"Your request" }), note = el("p", { className:"note", role:"status" });
    const send = button("Send", () => {
      if (!box.value.trim()) { note.textContent = "Say what you need first."; return; }
      send.disabled = true;
      post("/chats", { request:box.value })
        .then(r => { box.value = ""; note.replaceChildren("Sent. You can watch them work on it. ", button("Open the chat", () => { openChat(r.chat); showView("askView"); }));
          if (walkers.front_desk) { walkers.front_desk.hop = 0; say(walkers.front_desk, "on it!"); } })
        .catch(() => { note.textContent = "Not sent. Try again."; }).finally(() => { send.disabled = false; });
    });
    getReady();
    if (matchMedia("(pointer:fine)").matches) setTimeout(() => box.focus(), 0);     // a phone's keyboard would cover it
    return [para("What can we do for you? Research, writing, art or code, in plain words."), box, note, row(send, button("Earlier chats", () => showView("askView")))];
  });
}
function boardCard() {
  loadCard("Notice board", "/requests", list => [list.length ? bullets(list.slice(0, 6).map(q =>
    `${q.request.slice(0, 70)}${q.request.length > 70 ? "..." : ""}: ${q.answer ? q.answer.status : REQUEST_STATE[q.state] || q.state}`)) : para("Nothing asked yet."),
    row(button("Read the answers", () => showView("askView")), button("Ask something", askCard))]);
}
function pictureCard(t) {
  const p = pictures[t.n];
  openCard(p ? "Made by the art team" : "An empty frame", () => p ? [el("img", { src:p.url, alt:p.request }), para(p.request), para(ago(p.ts), "note")]
    : [para("The next picture you ask for will hang here."), row(button("Ask for one", askCard))]);
}
function orreryCard() {
  openCard("Orrery", () => [para(plans.length ? `Each planet is something Colony plans to improve in itself. ${plans.length} are going round:` : "No plans are going round."),
    bullets(plans.slice(0, 8).map(p => p.title)), row(button("All plans", () => showView("plansView")))]);
}
function machineCard() {
  openCard("Machine room", () => {
    const s = Object.values(scene.stats), sum = k => s.reduce((n, x) => n + (x[k] || 0), 0);
    return [para(`${sum("calls")} model calls and ${sum("tokens")} tokens by the workers on the floor.`), para("Last 30 minutes: " + scene.timeline.spark),
      row(button("All numbers", () => { closeCard(); document.querySelector('[data-show="stats"]').click(); }))];
  }, true);
}
function coreCard() {
  loadCard("The core", "/history", h => [para(h.now.loop ? `Improving itself: ${h.now.loop.text}.` : "The improvement loop hasn't started."),
    h.now.loop ? para(ago(h.now.loop.ts), "note") : "", row(button("History", () => showView("historyView")))]);
}
function lecternCard() {
  if (!reports.length) { openCard("Lectern", () => [para("No reports yet.")]); return; }
  const r = reports[0];
  loadCard("The latest report", "/reports/" + r.id, d => [para(`${d.title}, ${when(r.created)}`, "note"),
    para(d.narrative ? d.narrative.summary : `${r.headline.done} of ${r.headline.jobs} jobs done.`), row(button("Read all of it", () => showView("journal", r.id)))]);
}
function inboxCard() {
  loadCard("Inbox", "/inbox", list => [list.length ? para("Colony couldn't settle these by itself:") : para("No questions for you."),
    bullets(list.slice(0, 6).map(m => `${m.body.job || "A question"}: ${m.body.question || m.body.why || ""}`))]);
}
function deskCard(t) {                            // whose place is this?
  const at = Object.entries(scene.stations).filter(([, [x, y]]) => x === t.x && y === t.y + 1).map(([k]) => k);
  const w = Object.values(walkers).find(o => furnitureOf(o) === t && !moving(o)) || Object.values(walkers).find(o => at.includes("desk_" + o.a.name));
  if (w) agentCard(w); else openCard("A free place", () => [para("Nobody works here right now. More squads start when there is more work.")]);
}

// --- things: what each is called, what using it is called, and what it does ---
function rebuild() { hovered = null; buildBackground(); }
function toggle(t) {
  if (off.has(keyOf(t))) off.delete(keyOf(t)); else off.add(keyOf(t));
  t.off = off.has(keyOf(t)); kept("off", [...off]);
}
function burstAt(t, color, kind = "sparks", n = 14, up = -70) {  // particles at a thing
  for (let i = 0; i < n; i++) spawn(kind, t.x * T + T / 2 + rnd(-12, 12), t.y * T + rnd(-14, 10), color, rnd(up, up / 3), rnd(0.6, 1.5), { vx:rnd(-34, 34), g:kind === "sparks" ? 90 : 0 });
}
function water(t) {
  watered[keyOf(t)] = Date.now(); kept("watered", watered);
  burstAt(t, "#ff9fd0", "spores", 16, -40); if (t.prop === "flowers") rebuild();
}
function sit(t) {                                  // you sit down
  const c = [t.x, t.y]; me.path = [cellOf(me), c]; me.i = 1; me.f = 0; me.target = c; me.pose = "sit"; say(me, "ahh.");
}
function gong(t) {
  party = clock + 20; t.lit = party; ripples.push({ x:t.x * T + T / 2, y:t.y * T - 8, t:0, color:"light_warm", r:260 });
  const free = Object.values(walkers).filter(w => w.a.activity === "idle").length;
  say(me, scene.paused ? "shh, they rest" : free ? `${free} are coming!` : "all busy");
}
const rattle = t => { t.shake = clock + 0.5; burstAt(t, "#8a7a66", "motes", 8, -20); };
const SHOWS = {                                    // what is seen at a thing that someone uses
  lamp:toggle, lantern:toggle, crystal:toggle, mushrooms:toggle, flowers:water, bloom:water, plant:water, fern:water,
  globe:t => { t.shake = clock + 1; burstAt(t, "#a8d8f0", "spores", 12, -30); },
  tree:t => { t.shake = clock + 0.6; burstAt(t, "#a8f0a0", "spores", 34, 26); },
  pond:t => { ripples.push({ x:t.x * T + T / 2, y:t.y * T + 12, t:0, color:"light_cool", r:26, flat:true }); t.scared = clock + 2; },
  stove:t => { t.lit = clock + 12; burstAt(t, "glow", "embers", 30, -60); },
  pipes:t => { t.shake = clock + 0.4; burstAt(t, "#ffffff", "steam", 10, -40); },
  server:t => { t.lit = clock + 3; }, trophy_won:t => burstAt(t, "light_warm"),
  core:t => { t.lit = clock + 4; ripples.push({ x:t.x * T + T / 2, y:t.y * T, t:0, color:"accent", r:200 }); },
};
function happens(t) {                              // an agent or you use a thing, and this shows there: flowers get watered, the stove flares up, the globe spins. No window, no words
  const show = SHOWS[t.prop] || (USES[t.prop] ? null : rattle);
  if (show) show(t);
}
const USES = {
  lamp:["Lamp", "switch", toggle], lantern:["Lantern", "switch", toggle], crystal:["Crystal", "touch", toggle], mushrooms:["Mushrooms", "touch", toggle],
  bookshelf:["Bookshelf", "read the reports", () => showView("journal")], tall_shelf:["Bookshelf", "read the reports", () => showView("journal")],
  lectern:["Lectern", "read the latest report", lecternCard], globe:["Globe", "spin", t => { happens(t); say(me, "round it goes"); }],
  armchair:["Armchair", "sit down", sit], bench:["Bench", "sit down", sit], couch:["Couch", "sit down", sit],
  telescope:["Telescope", "look at the plans", () => showView("plansView")], orrery:["Orrery", "look closer", orreryCard],
  tree:["Glow tree", "shake", happens],
  pond:["Pond", "touch the water", happens],
  flowers:["Flower bed", "water", water], bloom:["Flowers", "water", water], plant:["Plant", "water", water], fern:["Fern", "water", water],
  gong:["Gong", "ring: free agents come over", gong], counter:["Front desk", "ask for something", askCard], board:["Notice board", "see the requests", boardCard],
  frame:["Picture", "look closer", pictureCard], server:["Server", "check the numbers", t => { happens(t); machineCard(); }],
  trophy:["Empty stand", "read the sign", t => openCard("Not won yet", () => [para(`Reserved for ${t.badge}: ${BADGES[t.badge]}.`)])],
  trophy_won:["Trophy", "admire", t => { happens(t); openCard(titleCase(t.badge), () => [para(`Won for ${BADGES[t.badge]}.`)]); }],
  core:["The core", "ask what Colony is doing", t => { happens(t); coreCard(); }],
  stove:["Stove", "stoke the fire", t => { happens(t); say(me, "warm!"); }],
  pipes:["Pipes", "knock", happens],
  inbox:["Inbox", "read the questions for you", inboxCard], desk:["Desk", "see whose it is", deskCard],
  workbench:["Workbench", "see who is here", deskCard], test_bench:["Test bench", "see who is here", deskCard],
};
const RATTLE = ["", "rattle", t => { happens(t); say(me, pick(["empty", "something rolls", "just nails"])); }];
const useOf = x => x.cat ? ["The cat", "pet"] : x.a ? [x.me ? "You" : `${x.a.called}, ${ROLES[x.a.role][0].toLowerCase()}`, x.me ? "" : "look over their shoulder"] : [(USES[x.prop] || RATTLE)[0] || titleCase(x.prop), (USES[x.prop] || RATTLE)[1]];
function use(x) {
  if (x.cat) return pet();
  if (x.a) { x.hop = 0; if (x.a.activity === "idle" && !scene.paused) say(x, pick(IDLE_WORDS)); return x.me ? undefined : agentCard(x); }
  return (USES[x.prop] || RATTLE)[2](x);
}
function say(w, text) { w.say = { lines:[text], until:clock + 2.5 }; }  // a bubble over an agent, the cat or you, for a moment
function pet() {
  cat.asleep = false; cat.likes = clock + 25; cat.until = 0; say(cat, pick(["purr", "mrrp", "prrrr"]));
  const [x, y] = pos(cat);
  for (let i = 0; i < 6; i++) spawn("hearts", x * T + T / 2 + rnd(-8, 8), y * T + 6, "#ff7fa8", rnd(-34, -16), rnd(0.8, 1.6));
}

// --- each frame: you, the cat, the party ---
const isFree = (x, y) => y >= 0 && y < walk.length && x >= 0 && x < walk[0].length && !walk[y][x];
function walkTo(x, y) { me.pose = "stand"; goTo(me, [x, y]); follow = me; }  // you walk there
function walkBeside(t) {                           // you walk to a thing
  const spots = [[0, 1], [1, 0], [-1, 0], [1, 1], [-1, 1], [0, -1]].map(([dx, dy]) => [t.x + dx, t.y + dy]).filter(c => isFree(...c));
  if (spots.length) { me.pose = "stand"; goTo(me, spots[0]); }
}
const STEPS = { ArrowUp:[0, -1], ArrowDown:[0, 1], ArrowLeft:[-1, 0], ArrowRight:[1, 0], w:[0, -1], s:[0, 1], a:[-1, 0], d:[1, 0] };
function steer() {
  if (moving(me) || !(held.size || tapped)) return;
  const [x, y] = cellOf(me), want = tapped ? [tapped] : [...held].reverse();
  tapped = null;
  for (const k of want) {
    const [dx, dy] = STEPS[k];
    if (dx) me.face = dx;
    if (isFree(x + dx, y + dy)) { me.path = [[x, y], [x + dx, y + dy]]; me.i = 0; me.f = 0; me.target = me.path[1]; me.pose = "stand"; follow = me; return; }
  }
}
function catLife(dt) {                             // every frame: what the cat does
  advance(cat, dt, cat.likes > clock ? 5 : 2.2);
  if (moving(cat) || clock < cat.until) return;
  if (cat.likes > clock) { const [x, y] = cellOf(me), c = pick([[x + 1, y], [x - 1, y], [x, y + 1]].filter(p => isFree(...p)).concat([[x, y]])); goTo(cat, c); cat.until = clock + 1; return; }
  cat.asleep = !cat.asleep && Math.random() < 0.5;
  if (cat.asleep) { cat.until = clock + rnd(10, 25); return; }
  goTo(cat, pick(pick(art.idle.beats).spots)); cat.until = clock + rnd(2, 8);
}
function partying(w, now) {                       // idle agents come to the gong and dance
  if (now > party || scene.paused) { w.guest = false; return false; }
  if (!w.guest) {
    const spots = []; for (let x = 16; x < 23; x++) for (const y of [20, 21, 22]) if (isFree(x, y)) spots.push([x, y]);
    const taken = new Set(Object.values(walkers).map(o => o.target + "")), open = spots.filter(s => !taken.has(s + ""));
    w.guest = true; w.then = null; w.wandering = true; w.pose = "stretch"; goTo(w, pick(open.length ? open : spots)); w.idleUntil = party + rnd(0, 3);
  } else if (w.hop < 0 && Math.random() < 0.02) w.hop = 0;
  return true;
}
function play(dt, now) {                           // every frame: what goes on by itself
  clock = now;
  steer(); advance(me, dt, 7); steer(); catLife(dt);
  if (me.hop >= 0) { me.hop += dt / 0.6; if (me.hop > 1) me.hop = -1; }
  ripples = ripples.filter(r => (r.t += dt) < 1.4);
  if (follow) { const [x, y] = pos(follow); aim((x + 0.5) * T, (y + 0.5) * T, cam.tz); }
  if (scene.achievements + "" !== shownBadges) rebuild();
}

// --- light: your lantern, the sky over the garden and observatory, the party ---
function daylight() {                             // 0 at night, 1 at noon, by this computer's clock
  const d = new Date(), h = d.getHours() + d.getMinutes() / 60;
  return Math.max(0, Math.sin((h - 6) / 12 * Math.PI));
}
function extraLights(time) {
  const [x, y] = pos(me), sun = daylight(), at = (cx, cy, r, color, a) => ({ x:cx * T, y:cy * T, r:r * T, color, a });
  const out = [at(x + 0.5, y + 0.3, 3.2 + 0.1 * Math.sin(time * 8), "light_warm", 0.55)];
  for (const cx of [5, 11]) out.push(at(cx, 20, 6, sun > 0.05 ? "#ffe9b0" : "#8fb0ff", sun > 0.05 ? 0.25 + 0.5 * sun : 0.22));
  out.push(at(38, 12, 8, sun > 0.05 ? "#bcd8ff" : "#8f9fff", 0.2));
  if (time < party) ["#ff5fa2", "#5fe0ff", "#ffd36b", "#8dff9a"].forEach((c, i) => {
    const a = time * 1.8 + i * Math.PI / 2; out.push(at(20 + Math.cos(a) * 3.5, 20.5 + Math.sin(a) * 2, 3.2, c, 0.7)); });
  return out.filter(l => inView(l.x, l.y, l.r));
}

// --- drawing: what lives on the things, you, the cat, and the labels ---
function drawOnThing(t, x, y, time) {
  if (t.prop === "frame") {
    const p = pictures[t.n];
    if (p && p.img.complete && p.img.naturalWidth) {
      const k = Math.min(36 / p.img.naturalWidth, 32 / p.img.naturalHeight), w = p.img.naturalWidth * k, h = p.img.naturalHeight * k;
      g.drawImage(p.img, x + 8 + (36 - w) / 2, y + 8 + (32 - h) / 2, w, h);
    }
  }
  if (t.prop === "orrery") plans.slice(0, 9).forEach((p, i) => {
    const a = time * (0.7 - i * 0.05) + i * 2.4, r = 16 + i * 4;
    g.fillStyle = col(p.build && ["testing", "ready"].includes(p.build.state) ? "glow" : p.status === "accepted" ? "light_warm" : "light_cool");
    const s = 3 + Math.round(p.weight / 4); g.fillRect(Math.round(x + 28 + Math.cos(a) * r - s / 2), Math.round(y + 18 + Math.sin(a) * r * 0.4 - s / 2), s, s);
  });
  if (t.prop === "pond") for (let i = 0; i < 3; i++) {
    const a = time * (t.scared > time ? 3 : 0.5) * (i % 2 ? -1 : 1) + i * 2.1, fx = x + 28 + Math.cos(a) * (10 + i * 3), fy = y + 16 + Math.sin(a) * 5;
    g.fillStyle = ["#ff9a4a", "#ffe0b0", "#ff6b6b"][i]; g.fillRect(Math.round(fx), Math.round(fy), 5, 2);
  }
}
const CAT = { sit:["..........", ".......k.k", ".......kkk", "k......kek", "k...kkkkkk", ".kkkkkkkk.", "..kkkkkkk.", "..k.k.k.k."],
              nap:["..........", "..........", "..........", "..........", "....kkk...", "..kkkkkkk.", ".kkkkkkkkk", ".kkkkkkkk."] };
function drawCat(time, bubbles) {
  const [x, y] = pos(cat), rows = CAT[cat.asleep ? "nap" : "sit"], ox = Math.round(x * T + 4), oy = Math.round(y * T + T - 17 - (moving(cat) && Math.sin(time * 14) > 0 ? 1 : 0));
  g.fillStyle = "rgba(0,0,0,0.4)"; g.fillRect(ox + 2, oy + 15, 16, 2);
  rows.forEach((line, j) => [...line].forEach((c, i) => { if (c === ".") return;
    g.fillStyle = c === "e" ? col("light_warm") : hovered === cat ? "#8a7a98" : "#5d5068"; g.fillRect(ox + (cat.face < 0 ? 9 - i : i) * PX, oy + j * PX, PX, PX); }));
  if (cat.say && cat.say.until > time) bubbles.push([cat.say.lines, ox + 10, oy]);
  else if (cat.asleep && time % 3 < 1.5) bubbles.push([["z z"], ox + 10, oy + 6]);
}
function drawGuests(time, bubbles) {
  const depth = w => (pos(w)[1] + 1) * T + 1;
  return [[depth(me), () => drawAgent(me, time, bubbles)], [depth(cat), () => drawCat(time, bubbles)]];
}
function drawRipples() {
  for (const r of ripples) {
    const k = r.t / 1.4; g.strokeStyle = rgba(r.color, (1 - k) * 0.7); g.lineWidth = 2; g.beginPath();
    g.ellipse(r.x, r.y, r.r * k, r.r * k * (r.flat ? 0.45 : 0.8), 0, 0, 7); g.stroke();
  }
}
function tag(text, x, y, color) {
  g.font = "12px ui-monospace, Consolas, monospace";
  const w = g.measureText(text).width + 14, cx = Math.max(w / 2 + 4, Math.min(SW - w / 2 - 4, x)), cy = Math.max(26, Math.min(SH - 8, y));
  g.fillStyle = "rgba(0,0,0,.85)"; g.fillRect(cx - w / 2, cy - 18, w, 22); g.strokeStyle = col("trim"); g.lineWidth = 1; g.strokeRect(cx - w / 2 + 0.5, cy - 17.5, w - 1, 21);
  g.fillStyle = col(color); g.fillText(text, cx - w / 2 + 7, cy - 3);
}
function boxOf(x) {                               // where it is drawn, in world pixels
  if (x.path) { const [cx, cy] = pos(x), h = x.cat ? 18 : 26; return [cx * T + 2, (cy + 1) * T - h, T - 4, h]; }
  const r = art.props.props[x.prop].sprite.rows, w = r[0].length * PX, h = r.length * PX;
  return [x.x * T + T / 2 - w / 2, (x.y + 1) * T - h, w, h];
}
function near() {                                 // what E would use
  const [x, y] = cellOf(me); let best = null, least = 2.05;
  for (const t of [cat, ...Object.values(walkers), ...things]) {
    const [tx, ty] = t.path ? pos(t) : [t.x, t.y], d = Math.hypot(tx - x, ty - y);
    if (d < least) { least = d; best = t; }
  }
  return best;
}
function drawLabels(time) {
  const show = (x, key) => { const [name, verb] = useOf(x), [bx, by, bw] = boxOf(x), [sx, sy] = toScreen(bx + bw / 2, by);
    tag(key ? `E  ${verb}` : verb ? `${name}: ${verb}` : name, sx, sy - 6, key ? "light_warm" : "text"); };
  if (hovered) show(hovered, false);
  else if (document.activeElement === cv && !moving(me)) { const n = near(); if (n) show(n, true); }
}
function drawMap() {                              // where in the world you are looking; click it to go there
  mapBox = null;
  if (cam.z <= fitZoom() * 1.15) return;
  const w = Math.min(160, SW * 0.34), k = w / W, h = H * k, x = SW - w - 10, y = SH - h - 10;
  mapBox = [x, y, w, h, k];
  g.fillStyle = "rgba(0,0,0,.75)"; g.fillRect(x - 3, y - 3, w + 6, h + 6);
  for (const [name, [rx, ry]] of Object.entries(scene.rooms)) { g.fillStyle = rgba(roomOf(...cellOf(me)) === name ? "trim" : "wall_top", 0.75); g.fillRect(x + rx * T * k, y + ry * T * k, 14 * T * k, 7 * T * k); }
  for (const a of [...Object.values(walkers), me]) { const [ax, ay] = pos(a); g.fillStyle = a.me ? "#ffffff" : a.a.activity === "idle" ? rgba("text", 0.55) : col("glow"); g.fillRect(x + ax * T * k, y + ay * T * k, 3, 3); }
  const [l, t] = toWorld(0, 0), [r, b] = toWorld(SW, SH);
  g.strokeStyle = col("light_warm"); g.lineWidth = 1;
  g.strokeRect(x + Math.max(0, l) * k + 0.5, y + Math.max(0, t) * k + 0.5, (Math.min(W, r) - Math.max(0, l)) * k - 1, (Math.min(H, b) - Math.max(0, t)) * k - 1);
}

// --- mouse, finger and keyboard ---
function hit(sx, sy) {                            // what is under this point: front first
  const [x, y] = toWorld(sx, sy), pad = 3;
  const over = t => { const [bx, by, bw, bh] = boxOf(t); return x >= bx - pad && x < bx + bw + pad && y >= by - pad && y < by + bh + pad; };
  const depth = t => t.path ? pos(t)[1] + 0.5 : t.y;
  return [cat, ...Object.values(walkers), ...things].filter(over).sort((a, b) => depth(b) - depth(a))[0] || null;
}
function nearestAgent(sx, sy) {                   // a finger is wider than an agent on a small screen
  let best = null, least = 24;
  for (const w of Object.values(walkers)) {
    const [bx, by, bw, bh] = boxOf(w), [ax, ay] = toScreen(bx + bw / 2, by + bh / 2), d = Math.hypot(ax - sx, ay - sy);
    if (d < least) { least = d; best = w; }
  }
  return best;
}
function click(sx, sy, touch) {
  if (mapBox && sx > mapBox[0] && sy > mapBox[1] && sx < mapBox[0] + mapBox[2] && sy < mapBox[1] + mapBox[3]) {
    follow = null; aim((sx - mapBox[0]) / mapBox[4], (sy - mapBox[1]) / mapBox[4], cam.tz); return;
  }
  const x = (touch && nearestAgent(sx, sy)) || hit(sx, sy);
  if (x) { if (!x.path) walkBeside(x); use(x); return; }
  const [wx, wy] = toWorld(sx, sy), c = [Math.floor(wx / T), Math.floor(wy / T)];
  closeCard();
  if (isFree(...c)) { walkTo(...c); ripples.push({ x:(c[0] + 0.5) * T, y:(c[1] + 0.8) * T, t:0.7, color:"light_warm", r:18, flat:true }); }
}
function zoomAt(k, sx = SW / 2, sy = SH / 2) {
  const [x, y] = toWorld(sx, sy), z = Math.max(fitZoom(), Math.min(4, cam.tz * k));
  aim(x - (sx - SW / 2) / z, y - (sy - SH / 2) / z, z);
}
function pointers() {
  const down = new Map(); let moved = 0, spread = 0;
  const apart = () => { const [a, b] = [...down.values()]; return Math.hypot(a[0] - b[0], a[1] - b[1]); };
  cv.onpointerdown = e => { cv.setPointerCapture(e.pointerId); down.set(e.pointerId, [e.offsetX, e.offsetY]); if (down.size === 1) moved = 0; else { spread = apart(); moved = 99; } };
  cv.onpointermove = e => {
    const was = down.get(e.pointerId);
    if (!was) { hovered = e.pointerType === "mouse" && scene && bg ? hit(e.offsetX, e.offsetY) : null; cv.style.cursor = hovered ? "pointer" : "grab"; return; }
    down.set(e.pointerId, [e.offsetX, e.offsetY]);
    if (down.size === 2) { const now = apart(), [a, b] = [...down.values()]; if (spread) zoomAt(now / spread, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2); spread = now; return; }
    const dx = e.offsetX - was[0], dy = e.offsetY - was[1]; moved += Math.abs(dx) + Math.abs(dy);
    if (moved > 6) { follow = null; hovered = null; aim(cam.tx - dx / cam.z, cam.ty - dy / cam.z, cam.tz); }
  };
  cv.onpointerup = e => { const tap = down.delete(e.pointerId) && moved <= 6; spread = 0; if (tap && scene && bg) click(e.offsetX, e.offsetY, e.pointerType === "touch"); };
  cv.onpointercancel = e => { down.delete(e.pointerId); spread = 0; };
  cv.onpointerleave = () => { if (!down.size) hovered = null; };
  cv.addEventListener("wheel", e => { e.preventDefault(); zoomAt(Math.exp(-e.deltaY * 0.0015), e.offsetX, e.offsetY); }, { passive:false });
}
function keys() {
  cv.onkeydown = e => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    if (STEPS[k]) { held.add(k); if (!e.repeat) tapped = k; }
    else if (k === "e" || k === "Enter" || k === " ") { const n = near(); if (n && !e.repeat) use(n); }
    else if (k === "+" || k === "=") zoomAt(1.3); else if (k === "-") zoomAt(1 / 1.3); else return;
    e.preventDefault();
  };
  cv.onkeyup = e => held.delete(e.key.length === 1 ? e.key.toLowerCase() : e.key);
  cv.onblur = () => held.clear();
}

// --- what the gallery and the orrery show ---
function loadPictures() {                          // at the start and once a minute
  getJson("/requests?drawings=true").then(list => {
    const found = list.flatMap(q => q.answer ? q.answer.steps.flatMap(s => s.files.filter(f => f.endsWith(".png")).map(f => ({ url:`/requests/${q.id}/${f}`, request:q.request, ts:q.ts }))) : [])
      .filter(p => !p.url.endsWith("-large.png")).slice(0, 6);   // the same drawing, bigger
    pictures = found.map(p => pictures.find(o => o.url === p.url) || { ...p, img:Object.assign(new Image(), { src:p.url }) });
  }).catch(() => {});
  getJson("/proposals").then(d => { plans = d.proposals.filter(p => p.status === "open" || p.status === "accepted"); }).catch(() => {});
}
function startPlay() {
  pointers(); keys(); loadPictures(); setInterval(loadPictures, 60000);
  const go = document.getElementById("goRoom");
  go.append(...Object.entries(ROOM_NAMES).map(([k, v]) => el("option", { value:k, textContent:v[0] + v.slice(1).toLowerCase() })));
  go.onchange = () => { follow = null; if (go.value === "all") showAll(); else if (go.value) showRoom(go.value); go.value = ""; };
  document.getElementById("zoomIn").onclick = () => zoomAt(1.4);
  document.getElementById("zoomOut").onclick = () => zoomAt(1 / 1.4);
  const stage = document.getElementById("stage"), big = document.getElementById("bigFloor");
  big.hidden = !stage.requestFullscreen;
  big.onclick = () => { if (document.fullscreenElement) document.exitFullscreen(); else stage.requestFullscreen(); };
  document.onfullscreenchange = () => { big.textContent = document.fullscreenElement ? "Leave full screen" : "Full screen"; };
  new ResizeObserver(resize).observe(cv);
}
