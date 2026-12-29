"use strict";
// Runs the dashboard's floor without a browser and says what happened. Started by playtest.py in a
// process that may not read or write files, use the network or start programs. Stdin has the
// scripts, the art and a scene; nothing is drawn, only watched.
const vm = require("node:vm");
let input = "";
process.stdin.on("data", d => { input += d; }).on("end", async () => {
  const out = await run(JSON.parse(input));
  process.stdout.write(JSON.stringify(out));
});

// Notes when one of the lines in `added` runs. Only where a statement starts, and a note that
// would break the code is left out.
function noted(name, code, added, ran) {
  const lines = code.split("\n");
  for (const n of added) {
    let above = n - 1;
    while (above > 0 && /^\s*(\/\/.*)?$/.test(lines[above - 1])) above--;
    const before = above ? lines[above - 1].replace(/\s*\/\/ .*$/, "") : ";", line = lines[n - 1];
    if (!/[;{}]\s*$/.test(before) || /^\s*($|\/\/|function |async |\})/.test(line)) continue;
    lines[n - 1] = `ranLine("${name}", ${n}); ${line}`;
    try { new vm.Script(lines.join("\n")); ran[`${name}:${n}`] = 0; } catch { lines[n - 1] = line; }
  }
  return lines.join("\n");
}

function run({ scripts, assets, scene, minutes, added, trace }) {
  const ran = {};
  let n0 = 0, t = 1000, seed = 7, nextFrame = null, news = null, built = null;
  const timers = [], errors = [], start = 1.75e12;
  const seen = { pictures:{}, did:{}, how:{}, stops:{}, fields:{}, words:{}, steps:0, alone:0 }, drawn = {}, last = {}, blank = new Set(), places = new Set(), changed = {}, noop = () => {};
  const element = extra => {
    const own = { style:{ setProperty:noop }, dataset:{}, textContent:"", value:"", hidden:false, width:1200, height:800, options:[], children:[],
      classList:{ add:noop, remove:noop, toggle:noop, contains:() => false }, append:noop, replaceChildren:noop,
      getBoundingClientRect:() => ({ x:0, y:0, left:0, top:0, right:1200, bottom:800, width:1200, height:800 }),
      getContext:() => pen, closest:() => null, querySelectorAll:() => [], ...extra };
    return new Proxy(own, { get:(o, k) => k in o || typeof k === "symbol" ? o[k] : k.startsWith("on") ? null : () => element() });
  };
  const pen = new Proxy({ measureText:s => ({ width:7 * String(s).length }), drawImage:(img, x, y, wide, high) => {
    if (!Number.isFinite(x) || !Number.isFinite(y)) throw new Error("drawImage at a place that is not a number");
    if (typeof img.src !== "string") return;
    if (Math.max(wide || img.naturalWidth, high || img.naturalHeight) > 60) guarded(() => { throw new Error(`a picture is drawn ${wide || img.naturalWidth} pixels wide, over half the room: a tile is 28. drawOnThing draws the picture of each frame already, in its size`); });
    const key = Math.round(x / 40) + "," + Math.round(y / 40);
    if (world().things[0] !== built) {               // a rebuild hangs the first pictures again: nobody changed them
      built = world().things[0];
      for (const k of Object.keys(drawn)) delete drawn[k];
    }
    if (drawn[key] && drawn[key] !== img.src) {
      seen.pictures[t] = (seen.pictures[t] || 0) + 1;   // by moment: a rebuild changes all of them at once
      places.add(key);
      const w = world(), frames = w.things.filter(x => x.prop === "frame");
      if (!Object.values(w.walkers).some(a => { const [ax, ay] = a.path[a.i]; return frames.some(x => Math.abs(x.x - ax) + Math.abs(x.y - ay) <= 2); })) seen.alone += 1;
      changed[key] = (changed[key] || []).filter(x => t - x < 2000).concat(t);
      if (changed[key].length > 5) guarded(() => { throw new Error("the picture in a frame flickers: it changed 6 times within 2 seconds"); });
    }
    drawn[key] = img.src; last[key] = t;
  } }, { get:(o, k) => k in o ? o[k] : (...a) => {
    if (a.some(v => typeof v === "number" && !Number.isFinite(v))) throw new Error(`${String(k)} at a place that is not a number: hand on a thing or an agent, or its x and y`);
    return { addColorStop:noop, data:new Uint8ClampedArray(4), width:1, height:1 };
  }, set:(o, k, v) => {
    if (/#ff00ff|rgba?\(255, ?0, ?255\b/.test(v)) guarded(() => { throw new Error(`it uses a colour that isn't there. These are, or write one like "#ffd36b": ${vm.runInContext("Object.keys(art.palette.colors)", ctx).join(", ")}`); });
    return true;
  } });
  const answers = { "/dashboard/assets":assets, "/proposals":{ proposals:[] }, "/health":{ paused:null },
    "/requests?drawings=true":[...Array(6)].map((_, i) => ({ id:"r" + i, ts:start / 1000, request:"picture " + i, answer:{ steps:[{ files:[`p${i}.png`] }] } })) };
  class FakeDate extends Date { constructor(...a) { super(...(a.length ? a : [start + t])); } static now() { return start + t; } }
  const math = Object.create(Math, { random:{ value:() => (seed = (seed * 16807) % 2147483647) / 2147483647 } });
  for (const k of Object.getOwnPropertyNames(Math)) if (k !== "random") Object.defineProperty(math, k, { value:Math[k] });
  const later = (f, ms, every) => { timers.push({ f, at:t + (ms || 0), every }); return timers.length; };
  const busy = scene.agents[scene.agents.length - 1];   // one is at work all the time, and has to stay there
  if (busy) busy.activity = "thinking";
  const box = {
    document:element({ getElementById:id => (byId[id] = byId[id] || element()), createElement:() => element(), hidden:false, activeElement:null, documentElement:element() }),
    location:{ search:"", href:"" }, localStorage:{ getItem:() => null, setItem:noop }, performance:{ now:() => t }, Date:FakeDate, Math:math,
    matchMedia:() => ({ matches:false, addEventListener:noop }), addEventListener:noop, removeEventListener:noop, devicePixelRatio:1, innerWidth:1200, innerHeight:800,
    requestAnimationFrame:f => { nextFrame = f; return 1; }, cancelAnimationFrame:noop, getComputedStyle:() => element(),
    setTimeout:(f, ms) => later(f, ms), setInterval:(f, ms) => later(f, ms, ms), clearTimeout:n => { if (timers[n - 1]) timers[n - 1].at = Infinity; },
    fetch:url => url in answers ? Promise.resolve({ ok:true, json:() => Promise.resolve(answers[url]) }) : new Promise(noop), console:{ log:noop, warn:noop, error:noop, info:noop },
    Image:class { constructor() { this.complete = true; this.naturalWidth = this.naturalHeight = 1024; } },
    EventSource:class { constructor() { news = this; } }, ResizeObserver:class { observe() {} disconnect() {} }, URLSearchParams, structuredClone, startChat:noop, getReady:noop, hideChats:noop, ranLine:(name, n) => { ran[`${name}:${n}`]++; },
  };
  const byId = {};
  box.clearInterval = box.clearTimeout; box.window = box; box.globalThis = box; box.self = box;
  const ctx = vm.createContext(box, { codeGeneration:{ strings:false, wasm:false } });
  const at = e => { const m = /(\w+\.\w+):(\d+)/.exec(e.stack || ""); return `${e.name}: ${e.message}` + (m ? ` (${m[1]} line ${m[2]})` : ""); };
  const guarded = f => { try { f(); } catch (e) { const s = at(e); if (errors.length < 5 && !errors.includes(s)) errors.push(s); } };
  process.on("unhandledRejection", e => guarded(() => { throw e; }));
  for (const [name, code] of scripts) guarded(() => vm.runInContext(noted(name, code, added[name] || [], ran), ctx, { filename:name }));
  const world = vm.runInContext("() => ({ things, walkers, pictures, moving, motes })", ctx);
  // Nobody clicks here, so nothing may open, and the visitor's own figure has nothing to say.
  const alone = " by itself, and nobody clicked. use(t) and USES are for the clicks of whoever looks on. For an agent, call happens(t): it shows at the thing t what using it does, and nothing else";
  for (const [f, what] of [["openCard", () => "it opens a window"], ["showView", () => "it leaves the floor for another page"], ["say", w => w && "me" in w && "the figure of whoever looks on speaks"]]) {
    const real = ctx[f];
    if (typeof real === "function") ctx[f] = (...a) => { const said = t > 3000 && what(a[0]); if (said) guarded(() => { throw new Error(said + alone); }); return said ? undefined : real(...a); };
  }
  const lost = () => {                             // agents walked to a frame, and forgot why on the way
    for (const w of Object.values(world().walkers)) {
      const a = scene.agents.find(x => x.name === w.a.name) || w.a;
      for (const k of Object.keys(w.a)) if (typeof w.a[k] !== "object" && w.a[k] !== a[k])
        guarded(() => { throw new Error(`w.a.${k} was set to ${JSON.stringify(w.a[k])}, and the server's news replaces w.a every 5 seconds, so that is forgotten on the way. Note it on w itself, as w.something`); });
    }
  };
  const tell = () => (n0++ ? lost() : 0, news) && news.onmessage && guarded(() => news.onmessage({ data:JSON.stringify({ scene, new:[] }) }));
  const note = (into, key) => { into[key] = (into[key] || 0) + 1; };
  const was = new Map(), walking = new Map(), examples = {};
  const sample = o => JSON.stringify(o, (k, v) => k === "route" ? undefined : k === "path" ? v.slice(-2) : k === "img" ? "an Image" : v);
  const flat = o => Object.entries(o).filter(([k, v]) => !["x", "y", "me", "cat"].includes(k) && (v === null || typeof v !== "object") && typeof v !== "function");
  // Reading what an object doesn't have gives undefined, and no error. The prototype hears of it.
  // That is slow, so only for the first minute.
  const missing = {}, has = {}, heard = new Map(), deaf = 61000;
  const listen = (kind, o) => {
    if (!o || typeof o !== "object") return;
    has[kind] = has[kind] || new Set();
    for (const k of Object.keys(o)) has[kind].add(k);
    if (t > deaf) { if (heard.has(o)) { Object.setPrototypeOf(o, heard.get(o)); heard.delete(o); } return; }
    if (heard.has(o)) return;
    const base = Object.getPrototypeOf(o);
    heard.set(o, base);
    Object.setPrototypeOf(o, new Proxy(base, { get:(to, k, self) => {
      if (!(k in to) && typeof k === "string" && k !== "toJSON") {
        const name = `${kind}.${k}`;
        missing[name] = missing[name] || new Set();
        if (trace.includes(name)) { const from = /(\w+\.js):(\d+)/.exec(new Error().stack.replaceAll("playtest.js", "")); missing[name].add(from ? from[1] + ":" + from[2] : ""); }   // slow, so only for these
      }
      return Reflect.get(to, k, self);
    } }));
  };
  const names = new Map(), old = new WeakSet();    // what stood there first: flowers bloom when watered
  const nameOf = x => { const k = x.x + "," + x.y; if (!names.has(k)) names.set(k, x.prop); return names.get(k); };
  const beside = (w, x) => Object.values(w.walkers).some(a => { const [ax, ay] = a.path[a.path.length - 1]; return !w.moving(a) && Math.abs(x.x - ax) + Math.abs(x.y - ay) <= 1; });
  const how = (x, what) => { const k = nameOf(x); note(seen.did, k); (seen.how[k] = seen.how[k] || []).includes(what) || seen.how[k].push(what); };
  let atLast = false, stood = null;
  function watch() {
    if (!atLast && world().pictures.length) {      // where counting goes wrong, and not in hours
      const w = world(), frames = w.things.filter(x => x.prop === "frame");
      for (const x of frames) x.n = w.pictures.length - 1;
      for (const k of Object.keys(drawn)) { delete drawn[k]; delete last[k]; }
      atLast = frames.length > 0;
    }
    for (const k of Object.keys(last)) if (t - last[k] > 5000) blank.add(k);
    const w = world();
    w.things.forEach(nameOf);
    const anew = w.things[0] !== stood;
    stood = w.things[0];
    for (const [kind, all] of [["a thing", w.things], ["an agent", Object.values(w.walkers)], ["a picture", w.pictures]]) for (const o of all) listen(kind, o);
    for (const x of w.things) {
      const place = `${x.prop} ${x.x},${x.y}`;     // a rebuild makes the things anew, and loses what was noted on them
      const old = was.get(place), now = Object.fromEntries(flat(x));
      if (old) for (const [k, v] of Object.entries(now)) if (old[k] !== v && !Number.isNaN(v) && !(anew && k === "n")) {
        note(seen.fields, `${x.prop}.${k}`);
        if (beside(w, x)) how(x, k);
      }
      was.set(place, now);
    }
    const fresh = w.motes.filter(m => !old.has(m));  // sparks, drops and smoke, many at once at one thing
    fresh.forEach(m => old.add(m));
    if (fresh.length > 4) for (const x of w.things)
      if (fresh.filter(m => Math.abs(m.x / 28 - x.x - 0.5) < 0.9 && Math.abs(m.y / 28 - x.y - 0.5) < 1.2).length > 4 && beside(w, x)) how(x, String(fresh[0].color));
    for (const a of Object.values(w.walkers)) {
      const goes = w.moving(a);
      if (busy && a.a.name === busy.name && (goes || a.target + "" !== scene.stations[busy.station] + ""))
        guarded(() => { throw new Error('an agent that is at work was sent away from its desk. Send only idle ones: do it in think(w, now), after its first lines, which return for all others'); });
      if (goes) seen.steps += 1;
      if (walking.get(a) && !goes) {
        const [cx, cy] = a.path[a.path.length - 1];
        for (const p of new Set(w.things.filter(x => Math.abs(x.x - cx) + Math.abs(x.y - cy) <= 1).map(x => x.prop))) {
          note(seen.stops, p);
          examples[p] = examples[p] || `the agent, with the last two tiles of its path: ${sample(a)}; the ${p}: ${sample(w.things.find(x => x.prop === p && Math.abs(x.x - cx) + Math.abs(x.y - cy) <= 1))}`;
        }
        if (a.pose) note(seen.words, "pose " + a.pose);
      }
      walking.set(a, goes);
    }
  }
  return new Promise(done => {
    let n = 0;
    const total = minutes * 600;
    (function some() {                              // in slices, so that promises get their turn
      for (let i = 0; i < 50 && n < total; i++, n++) {
        t += 100;
        for (const x of timers) if (x.at <= t) { x.at = x.every ? t + x.every : Infinity; guarded(x.f); }
        if (n % 50 === 0) tell();
        const f = nextFrame; nextFrame = null;
        if (f) guarded(() => f(t));
        if (errors.length && !nextFrame) nextFrame = f;
        if (n > 20) guarded(watch);
      }
      if (n < total) setImmediate(some); else {
        const w = world(), shown = Object.values(last), empty = shown.filter(x => t - x > 5000).length;
        if (blank.size) errors.push(`${blank.size} frames that had a picture were empty for a while: the number of a picture has to stay below pictures.length`);
        const thing = p => sample(w.things.find(x => x.prop === p) || {}), [name, walker] = Object.entries(w.walkers)[0] || ["", {}];
        const shapes = [`things, a list: ${thing("lamp")}, ${thing("frame")}, ...`, `walkers["${name}"]: ${sample(walker)}`, `pictures, a list: ${sample(w.pictures[0] || {})}, ...`];
        const unset = Object.fromEntries(Object.entries(missing).filter(([x]) => { const [kind, k] = x.split("."); return !has[kind].has(k); }).map(([x, from]) => [x, [...from]]));
        done({ errors, unset, ran, framed:shown.length - empty, places:places.size, shapes, examples, props:[...new Set(names.values())].sort(), pictures:Object.values(seen.pictures), did:seen.did, how:seen.how, stops:seen.stops, fields:seen.fields, poses:seen.words, steps:seen.steps, alone:seen.alone, agents:Object.keys(w.walkers).length });
      }
    })();
  });
}
