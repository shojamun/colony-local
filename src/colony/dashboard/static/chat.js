// The Chat tab: conversations with Colony. The server's stream says what changed; a chat that was
// open before shows at once from what is kept here, and then catches up.
"use strict";
const REQUEST_STATE = { queued:"waiting its turn", running:"being worked on", dead:"went wrong" };
const $chat = id => document.getElementById(id);
const chatBox = $chat("chatText"), thread = $chat("thread");
let chatNow = localStorage.getItem("colony.chat") || "", chatList = [], found = null, stream = null, readyAt = 0;
const turnsOf = new Map(), shown = new Map(), unfolded = new Set();   // chat -> its turns; turn -> its element; opened details
const drafts = JSON.parse(localStorage.getItem("colony.drafts") || "{}");
const seenAt = JSON.parse(localStorage.getItem("colony.seen") || "{}");
const firstVisit = Number(localStorage.getItem("colony.since")) || Date.now() / 1000;
localStorage.setItem("colony.since", firstVisit);   // chats from before that aren't news
const post = (url, body, method = "POST") => fetch(url, { method, headers:{ "Content-Type":"application/json" }, body:JSON.stringify(body || {}) })
  .then(r => { if (!r.ok) throw r; return r.status === 204 ? null : r.json(); });
const chatNote = t => { $chat("chatNote").textContent = t; };

// --- an answer's text: a little Markdown, built as elements, so nothing in it can run ---
function inline(text) {
  const out = [], mark = /`([^`\n]+)`|\*\*([^*\n]+)\*\*|(?<![\w*])\*([^*\s][^*\n]*)\*(?!\w)|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>"')\]]+)/g;
  let at = 0;
  for (const m of text.matchAll(mark)) {
    out.push(text.slice(at, m.index)); at = m.index + m[0].length;
    const url = m[5] || (m[6] || "").replace(/[.,;:!?]+$/, "");
    if (m[1]) out.push(el("code", { textContent:m[1] }));
    else if (m[2]) out.push(el("b", { textContent:m[2] }));
    else if (m[3]) out.push(el("em", { textContent:m[3] }));
    else { out.push(el("a", { href:url, target:"_blank", rel:"noopener noreferrer", textContent:m[4] || url })); if (m[6]) at -= m[6].length - url.length; }
  }
  return [...out, text.slice(at)];
}
function markdown(text) {
  const out = [], lines = text.split("\n");
  for (let i = 0; i < lines.length;) {
    const line = lines[i], bullet = /^\s*(?:[-*]|\d+[.)])\s+/;
    if (/^\s*```/.test(line)) {
      const code = []; i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) code.push(lines[i++]);
      i++; out.push(el("pre", { textContent:code.join("\n") }));
    } else if (/^#{1,4} /.test(line)) { out.push(el("h4", {}, ...inline(line.replace(/^#+ /, "")))); i++; }
    else if (bullet.test(line)) {
      const list = el(/^\s*\d/.test(line) ? "ol" : "ul", {});
      if (list.tagName === "OL") list.start = parseInt(line, 10);
      while (i < lines.length && bullet.test(lines[i])) list.append(el("li", {}, ...inline(lines[i++].replace(bullet, ""))));
      out.push(list);
    } else if (!line.trim()) i++;
    else {
      const para = [];
      while (i < lines.length && lines[i].trim() && !bullet.test(lines[i]) && !/^(\s*```|#{1,4} )/.test(lines[i])) para.push(lines[i++]);
      out.push(el("p", { className:"said" }, ...inline(para.join("\n"))));
    }
  }
  return out;
}

// --- one message and its answer ---
const spent = s => s < 90 ? `${Math.round(s)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
const count = n => n < 1000 ? n : `${(n / 1000).toFixed(1)}k`;
function requestFile(id, name) {
  const url = `/requests/${id}/${name}`, short = name.split("/").pop();
  return el("a", { href:url, target:"_blank", rel:"noopener" }, name.endsWith(".png") ? el("img", { src:url, alt:short, className:"handed" }) : short);
}
function folded(key, title, ...kids) {
  const d = el("details", { open:unfolded.has(key) }, el("summary", { textContent:title }), ...kids);
  d.ontoggle = () => { if (d.open) unfolded.add(key); else unfolded.delete(key); };
  return d;
}
const stepList = steps => el("ul", { className:"steps" }, ...steps.map(s => el("li", { textContent:s.text })));
const small = (label, onclick, title) => el("button", { type:"button", className:"small", textContent:label, onclick, title:title || "" });

function working(t) {
  const live = t.live || { steps:[], text:"" }, steps = live.steps;
  const crew = (t.progress || []).map(s => s.crew).filter(Boolean).pop();
  const now = t.state === "queued" ? (t.error ? "Something went wrong. Trying once more" : "Waiting its turn") : steps.length ? steps[steps.length - 1].text : "Reading your message";
  const line = el("div", { className:"doing" }, el("span", { className:"pulse" }), el("span", { textContent:now + (crew ? ` (${crew})` : "") }));
  if (t.live) line.append(el("span", { className:"src clock" }));
  if (t.live) { line.lastChild.dataset.began = live.began; line.lastChild.dataset.first = steps.length ? "" : "1"; }
  const stop = small("Stop", () => { stop.disabled = true; stop.textContent = "Stopping"; post(`/requests/${t.id}/stop`).catch(() => { stop.disabled = false; stop.textContent = "Stop"; }); }, "End this now. What is finished stays.");
  line.append(stop);
  return [line, steps.length > 1 ? folded(`${t.id}:steps`, `${steps.length} steps so far`, stepList(steps)) : "", ...(live.text ? [el("div", { className:"typing" }, ...markdown(live.text))] : [])];
}
function answered(t) {
  const a = t.answer, one = a.steps.length === 1;
  const head = a.status === "done" ? "" : el("p", { className:"verdict", textContent:{ partly:"Partly done.", planned:"Planned, not built yet.", "not done":"Not done.", stopped:"You stopped this." }[a.status] + (a.missing ? ` ${a.missing}` : "") });
  const parts = a.steps.flatMap(s => [one && s.ok ? "" : el("h4", { textContent:`${s.team.replace("_", " ")}${s.ok ? "" : ": not done"}` }), ...markdown(s.said),
    s.files.length ? el("div", { className:"files" }, ...s.files.map(f => requestFile(t.id, f))) : ""]);
  const again = small("Do it again", () => send(t.request, t.id), "The same request once more, from scratch");
  const all = () => a.steps.map(s => s.said).join("\n\n");
  const copy = small("Copy", () => navigator.clipboard.writeText(all()).then(() => { copy.textContent = "Copied"; }, () => { copy.textContent = "Couldn't copy"; }));
  const facts = a.reused ? "You asked this before, so this is that answer" : [a.seconds ? spent(a.seconds) : "", a.tokens ? `${count(a.tokens)} tokens` : ""].filter(Boolean).join(" \u00b7 ");
  const foot = el("div", { className:"foot" }, el("span", { className:"src", textContent:facts }), a.steps.length && navigator.clipboard ? copy : "", again);
  return [head, ...parts, foot, (a.activity || []).length ? folded(`${t.id}:steps`, `How it went, ${a.activity.length} steps`, stepList(a.activity)) : ""];
}
function turnNode(t) {
  const body = t.answer ? answered(t) : t.state === "dead" ? [el("p", { className:"verdict", textContent:"This went wrong twice, so it was given up." }),
    folded(`${t.id}:error`, "What went wrong", el("pre", { textContent:t.error || "" })), el("div", { className:"foot" }, small("Try again", () => send(t.request, t.id)))] : working(t);
  return el("article", { className:"turn" }, el("div", { className:"mine said", textContent:t.request, title:new Date(t.asked * 1000).toLocaleString() }), el("div", { className:"theirs" }, ...body));
}
function clocks() {
  document.querySelectorAll("#thread .clock").forEach(c => {
    const s = Math.max(0, Date.now() / 1000 - c.dataset.began);
    c.textContent = spent(s);
    if (c.dataset.first && s > 6) c.previousSibling.textContent = "Getting the model ready";   // reading takes a second
  });
}

function drawThread() {
  const turns = [...(turnsOf.get(chatNow) || new Map()).values()].sort((a, b) => a.asked - b.asked);
  shown.clear();
  thread.replaceChildren(...(turns.length ? turns.map(t => { const n = turnNode(t); shown.set(t.id, n); return n; })
    : [chatNow ? el("p", { className:"note", textContent:"Loading..." }) : welcome()]));
  clocks(); thread.scrollTop = thread.scrollHeight;
}
function welcome() {
  const ideas = ["What can you do for me?", "Why does honey never spoil? Give me the sources", "Draw a 32x32 icon of a lighthouse", "Write a function that checks whether a password is strong"];
  return el("div", { className:"welcome" }, el("p", { textContent:"Ask for anything in plain words. The front desk answers, or gives it to research, writing, the experts, art or code." }),
    ...ideas.map(i => el("button", { type:"button", textContent:i, onclick:() => { chatBox.value = i; grow(); chatBox.focus(); } })));
}
function putTurn(t) {
  const turns = turnsOf.get(chatNow) || new Map(), old = shown.get(t.id), low = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 80;
  turnsOf.set(chatNow, turns); turns.set(t.id, t);
  const node = turnNode(t);
  if (old) old.replaceWith(node);
  else { if (!shown.size) thread.replaceChildren(); thread.append(node); }
  shown.set(t.id, node); clocks();
  if (low || !old) thread.scrollTop = thread.scrollHeight;   // unless they are reading further up
}

// --- the list of chats ---
function drawList() {
  const list = found || chatList, now = chatList.find(c => c.id === chatNow);
  $chat("chatRows").replaceChildren(...(list.length ? list.map(c => {
    const fresh = !c.open && c.id !== chatNow && c.updated_at > (seenAt[c.id] || firstVisit);
    return el("li", {}, el("button", { type:"button", className:"chatRow" + (c.id === chatNow ? " on" : ""), onclick:() => openChat(c.id), ariaCurrent:c.id === chatNow ? "true" : null },
      el("span", { className:"name", textContent:c.title }),
      el("span", { className:"src" }, c.open ? el("span", { className:"pulse" }) : fresh ? el("b", { textContent:"new \u00b7 " }) : "", c.open ? "working" : `${c.pinned ? "pinned \u00b7 " : ""}${ago(c.updated_at)}`)));
  }) : [el("li", { className:"note", textContent:found ? "Nothing found." : "No chats yet." })]));
  const chat = now || (found || []).find(c => c.id === chatNow);
  $chat("chatTools").hidden = !chat;
  if (!chat) return;
  if (document.activeElement !== $chat("chatTitle")) $chat("chatTitle").value = chat.title;
  $chat("chatPin").textContent = chat.pinned ? "Unpin" : "Pin";
  $chat("chatArchive").textContent = chat.archived ? "Bring back" : "Archive";
  $chat("chatSave").href = `/chats/${chat.id}/export`;
  if (!chat.open) { seenAt[chat.id] = Date.now() / 1000; localStorage.setItem("colony.seen", JSON.stringify(seenAt)); }
}
let searchTimer = null;
function search() {
  const q = $chat("chatFind").value.trim(), old = $chat("chatOld").ariaPressed === "true";
  clearTimeout(searchTimer);
  if (!q && !old) { found = null; drawList(); return; }
  searchTimer = setTimeout(() => getJson(`/chats?q=${encodeURIComponent(q)}&archived=${old}`).then(l => { found = l; drawList(); }).catch(() => {}), 200);
}

// --- opening, sending ---
function openChat(id) {
  chatNow = id; localStorage.setItem("colony.chat", id);
  $chat("askView").classList.remove("listing");
  chatBox.value = drafts[id] || ""; grow(); chatNote("");
  drawThread(); drawList(); listen();
}
function listen() {
  if (stream) stream.close();
  const id = chatNow;
  stream = new EventSource(`/chats/stream?chat=${encodeURIComponent(id)}`);
  stream.onopen = () => { if ($chat("chatNote").textContent.startsWith("Lost")) chatNote(""); };
  stream.onerror = () => chatNote("Lost the connection. Trying again...");   // the browser does
  stream.onmessage = m => {
    if (id !== chatNow) return;
    const news = JSON.parse(m.data);
    if (news.turn) { putTurn(news.turn); return; }
    chatList = news.chats;
    if (id && !turnsOf.has(id) && !chatList.some(c => c.id === id) && !found) {       // its last chat is archived or gone
      getJson(`/chats?archived=true`).then(l => { if (id === chatNow && !l.some(c => c.id === id)) openChat(""); });
    }
    drawList();
  };
}
function send(words, again) {
  words = words.trim();
  if (words.length < 2) { chatNote("Write a few words first."); return Promise.resolve(); }
  const id = chatNow;
  $chat("chatSend").disabled = true; chatNote("");
  return post(id ? `/chats/${id}/messages` : "/chats", { request:words, ...(again ? { again } : {}) }).then(r => {
    if (!again) { delete drafts[id]; keepDrafts(); if (id === chatNow) { chatBox.value = ""; grow(); } }
    if (!id && id === chatNow) openChat(r.chat);
    thread.scrollTop = thread.scrollHeight;
  }).catch(() => chatNote("Not sent. Try again.")).finally(() => { $chat("chatSend").disabled = false; });
}
function keepDrafts() { localStorage.setItem("colony.drafts", JSON.stringify(drafts)); }
function grow() { chatBox.style.height = "auto"; chatBox.style.height = `${Math.min(chatBox.scrollHeight + 2, innerHeight * 0.35)}px`; }
function getReady() {                              // the model takes half a minute to load, so it starts before the message is written
  if (Date.now() - readyAt < 45000) return;
  readyAt = Date.now(); post("/chats/ready").catch(() => {});
}
function change(fields) { return post(`/chats/${chatNow}`, fields, "PATCH").then(() => { if (found) search(); }).catch(() => chatNote("That didn't work. Try again.")); }

function showChats() { drawThread(); drawList(); listen(); search(); getReady(); grow(); if (matchMedia("(pointer:fine)").matches) chatBox.focus(); }
function hideChats() { if (stream) stream.close(); stream = null; }
function startChat() {
  $chat("askForm").onsubmit = e => { e.preventDefault(); send(chatBox.value); };
  chatBox.oninput = () => { drafts[chatNow] = chatBox.value; if (!chatBox.value) delete drafts[chatNow]; keepDrafts(); grow(); getReady(); };
  chatBox.onkeydown = e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing && matchMedia("(pointer:fine)").matches) { e.preventDefault(); if (!$chat("chatSend").disabled) send(chatBox.value); } };
  $chat("chatNew").onclick = () => { openChat(""); chatBox.focus(); };
  $chat("chatBack").onclick = () => $chat("askView").classList.add("listing");
  $chat("chatFind").oninput = search;
  $chat("chatOld").onclick = e => { const on = e.target.ariaPressed !== "true"; e.target.ariaPressed = String(on); e.target.textContent = on ? "Back to current chats" : "Show archived chats"; search(); };
  $chat("chatPin").onclick = () => change({ pinned:$chat("chatPin").textContent === "Pin" });
  $chat("chatArchive").onclick = () => { const away = $chat("chatArchive").textContent === "Archive"; change({ archived:away }).then(() => { if (away) openChat(""); }); };
  $chat("chatTitle").onchange = e => { if (e.target.value.trim()) change({ title:e.target.value.trim() }); };
  $chat("chatTitle").onkeydown = e => { if (e.key === "Enter") e.target.blur(); if (e.key === "Escape") { e.stopPropagation(); drawList(); e.target.blur(); } };
  document.addEventListener("visibilitychange", () => { if (view === "askView") { if (document.hidden) hideChats(); else listen(); } });
  setInterval(clocks, 1000);
}
