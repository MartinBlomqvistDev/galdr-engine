"use strict";
/* The map. It asks the server for the files every so often and draws what they hold. */
const $ = s => document.querySelector(s);
const NS = "http://www.w3.org/2000/svg";
const WIDTH = 300, HEIGHT = 200, FAR = 0.42, EVERY = 700, FRESH = 6000;

function el(tag, props, ...kids) {
  const made = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "onclick") made.addEventListener("click", value);
    else if (key === "at") { for (const [side, px] of Object.entries(value)) made.style[side] = `${px}px`; }
    else if (key === "data") Object.assign(made.dataset, value);
    else made.setAttribute(key, value === true ? "" : value);
  }
  made.append(...kids.flat(2).filter(kid => kid !== null && kid !== undefined && kid !== false && kid !== ""));
  return made;
}

let M = null, part = "", picked = null, turn = null, tab = "content", query = "";
let drag = null, pinch = null, waiting = null, before = null, lost = false, asked = 0;
const V = { s: 1, x: 0, y: 0 }, fresh = new Map(), fingers = new Map();
const canvas = $("#canvas"), narrow = () => innerWidth <= 860;

// ---- the map's data ----
const scene = ref => M.scenes.find(s => s.ref === ref);
const keyOf = link => `${link.source}>${link.target}`;
const linkOf = key => M.links.find(link => keyOf(link) === key);
const partOf = ref => ref.slice(0, ref.lastIndexOf("/"));
const boxes = () => Object.keys(M.places).filter(ref => partOf(ref) === part);
const box = ref => ({ x: M.places[ref][0], y: M.places[ref][1], w: WIDTH, h: HEIGHT });

/* Titles often open with the evening's name. On the map that says nothing, so it is left out. */
function nameOf(ref) {
  const found = scene(ref);
  if (!found) return ref.slice(ref.lastIndexOf("/") + 1);
  const head = title => (title.match(/^[^—:]+[—:]\s+/) || [""])[0], own = head(found.title);
  const same = M.scenes.filter(s => s.part === found.part && head(s.title) === own).length;
  return own && same > 2 ? found.title.slice(own.length) : found.title;
}
const outcomeName = id => WORDS.outcomes[id] || id;
function wayName(way) {
  const parts = [way.kind === "action" ? way.label.replace(/\.$/, "") : way.kind === "trigger" ? WORDS.trigger(way.id) : WORDS[way.kind]];
  if (way.outcome) parts.push(outcomeName(way.outcome));
  if (way.encounter) parts.push(WORDS.fight(way.encounter, outcomeName(way.exit)));
  return parts.join(", ");
}
const direction = way => way.via && scene(way.via) ? scene(way.via).direction.trim() : "";
const hit = text => !query || text.toLowerCase().includes(query);

// ---- the surface ----
function shift() {
  const world = $("#world"), far = V.s < FAR;
  world.style.transform = `translate(${V.x}px,${V.y}px) scale(${V.s})`;
  world.style.setProperty("--name", `${Math.min(44, Math.max(20, 12.5 / V.s))}px`);
  world.style.setProperty("--count", `${Math.min(42, Math.max(18, 11.5 / V.s))}px`);
  if (world.classList.contains("far") !== far) { world.classList.toggle("far", far); drawWays(); }
}
function zoom(s, px, py) {
  s = Math.min(2, Math.max(0.08, s));
  V.x = px - (px - V.x) * s / V.s; V.y = py - (py - V.y) * s / V.s; V.s = s; shift();
}
function showAll() {
  const all = boxes().map(box); if (!all.length) return;
  const x = Math.min(...all.map(b => b.x)) - 50, y = Math.min(...all.map(b => b.y)) - 70;
  const w = Math.max(...all.map(b => b.x + b.w)) + 50 - x, h = Math.max(...all.map(b => b.y + b.h)) + 50 - y;
  V.s = Math.min(1, canvas.clientWidth / w, canvas.clientHeight / h);
  V.x = (canvas.clientWidth - w * V.s) / 2 - x * V.s; V.y = (canvas.clientHeight - h * V.s) / 2 - y * V.s; shift();
}
/* Moves the view only as far as is needed to see a box. */
function showBox(ref) {
  if (!M.places[ref]) return;
  if (V.s < 0.2) V.s = 0.6;
  const b = box(ref), left = b.x * V.s + V.x, top = b.y * V.s + V.y, w = b.w * V.s, h = b.h * V.s, edge = 30;
  if (left < edge || left + w > canvas.clientWidth - edge) V.x = canvas.clientWidth / 2 - (b.x + b.w / 2) * V.s;
  if (top < edge || top + h > canvas.clientHeight - edge) V.y = canvas.clientHeight / 2 - (b.y + b.h / 2) * V.s;
  shift();
}

const SIDES = { right: [1, 0], left: [-1, 0], bottom: [0, 1], top: [0, -1] };
/* The line between two boxes: straight between the sides that face each other, or the first bend
   that keeps clear of the boxes in between. Four points, as a cubic curve. */
function line(link, all) {
  const a = box(link.source), b = box(link.target);
  const right = b.x - a.x - a.w, left = a.x - b.x - b.w, down = b.y - a.y - a.h, up = a.y - b.y - b.h;
  const across = Math.max(right, left) >= Math.max(down, up);
  const [from, to] = across ? (right >= left ? ["right", "left"] : ["left", "right"]) : (down >= up ? ["bottom", "top"] : ["top", "bottom"]);
  const back = M.links.some(l => l.source === link.target && l.target === link.source);
  const aside = back ? (link.source < link.target ? -30 : 30) : 0;
  const end = (r, side) => [r.x + r.w / 2 * (1 + SIDES[side][0]) + (SIDES[side][0] ? 0 : aside), r.y + r.h / 2 * (1 + SIDES[side][1]) + (SIDES[side][0] ? aside : 0)];
  const p = end(a, from), q = end(b, to);
  // Two boxes that overlap along the way get a level line instead of a slanting one.
  const level = (k, size) => { const low = Math.max(a[k], b[k]), high = Math.min(a[k] + a[size], b[k] + b[size]); return high - low > 60 ? (low + high) / 2 + aside : null; };
  const same = across ? level("y", "h") : level("x", "w");
  if (same !== null) p[across ? 1 : 0] = q[across ? 1 : 0] = same;
  const between = f => [p[0] + (q[0] - p[0]) * f, p[1] + (q[1] - p[1]) * f];
  const tries = [[p, between(1 / 3), between(2 / 3), q]];
  for (const bend of [160, -160, 280, -280, 430, -430]) tries.push([p, ...[1 / 3, 2 / 3].map(f => { const c = between(f); return across ? [c[0], c[1] + bend] : [c[0] + bend, c[1]]; }), q]);
  for (const side of ["right", "left", "bottom", "top"]) {
    const s = end(a, side), t = end(b, side), [dx, dy] = SIDES[side], out = 90 + Math.hypot(t[0] - s[0], t[1] - s[1]) / 5;
    const far = dx ? Math.max(s[0] * dx, t[0] * dx) + out : Math.max(s[1] * dy, t[1] * dy) + out;
    tries.push(dx ? [s, [far * dx, s[1]], [far * dx, t[1]], t] : [s, [s[0], far * dy], [t[0], far * dy], t]);
  }
  const others = all.filter(r => (r.x !== a.x || r.y !== a.y) && (r.x !== b.x || r.y !== b.y));
  const edge = [Math.min(...all.map(r => r.x)) - 60, Math.min(...all.map(r => r.y)) - 60, Math.max(...all.map(r => r.x + r.w)) + 60, Math.max(...all.map(r => r.y + r.h)) + 60];
  // A point on a box costs most; one outside everything costs a little, so that a bend stays in view.
  const cost = c => { let n = 0; for (let i = 1; i < 24; i++) { const [x, y] = along(c, i / 24); if (others.some(r => x > r.x - 8 && x < r.x + r.w + 8 && y > r.y - 8 && y < r.y + r.h + 8)) n += 10; if (x < edge[0] || y < edge[1] || x > edge[2] || y > edge[3]) n++; } return n; };
  let best = null, least = Infinity;
  for (const c of tries) { const n = cost(c); if (n < least) { best = c; least = n; } if (!n) break; }
  return best;
}
const along = ([a, b, c, d], t) => { const u = 1 - t; return [0, 1].map(k => u * u * u * a[k] + 3 * u * u * t * b[k] + 3 * u * t * t * c[k] + t * t * t * d[k]); };
function stroke(d, kind) { const p = document.createElementNS(NS, "path"); p.setAttribute("d", d); if (kind) p.setAttribute("class", kind); return p; }
const meet = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

function drawWays() {
  if (!M) return;
  const svg = $("#lines"), ways = $("#ways"), all = boxes().map(box), taken = [...all], far = V.s < FAR;
  svg.replaceChildren(); ways.replaceChildren();
  for (const link of M.links) {
    if (!(M.places[link.source] && M.places[link.target]) || partOf(link.source) !== part || partOf(link.target) !== part) continue;
    const key = keyOf(link), on = picked && picked.key === key ? " picked" : "";
    if (link.source === link.target) { const b = box(link.source); ways.append(wayBox(link, key, on, { left: b.x + b.w / 2, top: b.y - 6 }, "home")); continue; }
    const c = line(link, all), [ex, ey] = c[3], [nx, ny] = along(c, 0.96), length = Math.hypot(ex - nx, ey - ny) || 1;
    const ux = (ex - nx) / length, uy = (ey - ny) / length, hx = ex - ux * 15, hy = ey - uy * 15;
    svg.append(stroke(`M${c[0]}C${c[1]} ${c[2]} ${hx},${hy}`, on.trim()), stroke(`M${ex},${ey}L${hx - uy * 8},${hy + ux * 8}L${hx + uy * 8},${hy - ux * 8}Z`, "head" + on));
    // The widest box with a free place on the line; failing that the middle of it.
    const size = far ? [[Math.max(60, 26 / V.s), Math.max(30, 16 / V.s), ""]] : [[214, 92, "wide"], [96, 38, ""]];
    let put = null;
    for (const [w, h, kind] of size) for (const t of [0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8]) {
      const [cx, cy] = along(c, t), r = { x: cx - w / 2, y: cy - h / 2, w, h };
      if (!put && !taken.some(b => meet(r, b))) { put = { left: cx, top: cy, kind }; taken.push(r); }
    }
    if (!put) { const [left, top] = along(c, 0.5); put = { left, top, kind: "" }; }
    ways.append(wayBox(link, key, on, { left: put.left, top: put.top }, put.kind));
  }
}
function wayBox(link, key, on, at, kind) {
  const [count, word] = (kind === "home" ? WORDS.backHere(link.ways.length) : WORDS.ways(link.ways.length)).split(/ (?=\D+$)/);
  const said = link.ways.map(direction).find(Boolean), text = link.ways.map(way => `${wayName(way)} ${direction(way)}`).join(" ");
  return el("button", { class: `way ${kind}${on}${hit(text) ? "" : " dim"}`, at, data: { key }, "aria-label": `${WORDS.way(nameOf(link.source), nameOf(link.target))}, ${WORDS.ways(link.ways.length)}` },
    el("b", {}, kind === "home" ? [el("span", { class: "near" }, WORDS.backHere(link.ways.length)), el("span", { class: "onlyfar" }, "")] : [count, el("span", { class: "near" }, ` ${word}`)]),
    kind === "wide" ? el("span", { class: said ? "clip dir" : "clip" }, said || wayName(link.ways[0])) : null);
}

/* A place gets a ground of its own only where no other scene stands on it. */
function drawAreas() {
  const groups = [], all = boxes().filter(scene);
  for (const ref of all) {
    const b = box(ref), place = scene(ref).place; if (!place) continue;
    const near = groups.filter(g => g.place === place && g.refs.some(r => { const o = box(r); return Math.max(b.x - o.x - o.w, o.x - b.x - b.w) < 300 && Math.max(b.y - o.y - o.h, o.y - b.y - b.h) < 160; }));
    const joined = { place, refs: [ref, ...near.flatMap(g => g.refs)] };
    for (const g of near) groups.splice(groups.indexOf(g), 1);
    groups.push(joined);
  }
  $("#areas").replaceChildren(...groups.flatMap(g => {
    const own = g.refs.map(box), x = Math.min(...own.map(b => b.x)) - 28, y = Math.min(...own.map(b => b.y)) - 50;
    const r = { x, y, w: Math.max(...own.map(b => b.x + b.w)) + 28 - x, h: Math.max(...own.map(b => b.y + b.h)) + 24 - y };
    if (g.refs.length < 2 || boxes().some(ref => !g.refs.includes(ref) && meet(r, box(ref)))) return [];
    return [el("div", { class: "area", at: { left: r.x, top: r.y, width: r.w, height: r.h } }, el("span", {}, g.place))];
  }));
}

function sceneBox(ref) {
  const s = scene(ref), [left, top] = M.places[ref], on = picked && picked.ref === ref ? " picked" : "";
  if (!s) return el("section", { class: `scene missing${on}`, at: { left, top }, tabindex: 0, data: { ref } }, el("h2", {}, nameOf(ref)), el("div", { class: "foot" }, WORDS.notWritten));
  const found = M.findings.find(f => f.scene === ref && WORDS.findings[f.code].short && f.severe) || M.findings.find(f => f.scene === ref && WORDS.findings[f.code].short);
  const wrong = s.stale || M.issues.some(i => i.scene === ref) ? WORDS.stale : found ? WORDS.findings[found.code].short : "";
  const rolls = s.actions.filter(a => a.ability || a.dc).length;
  return el("section", { class: `scene${on}${fresh.has(ref) ? " new" : ""}${hit(JSON.stringify(s)) ? "" : " dim"}`, at: { left, top }, tabindex: 0, data: { ref }, "aria-label": nameOf(ref) },
    el("h2", {}, nameOf(ref)), el("div", { class: "place" }, s.place),
    s.opening.length || s.arrival.length ? el("div", { class: "part written" }, el("div", { class: "clip" }, s.opening.length ? s.opening[0][1] : s.arrival[0])) : s.direction.trim() ? el("div", { class: "part dir" }, el("div", { class: "clip" }, s.direction)) : null,
    el("div", { class: "foot" }, el("span", {}, s.end ? el("span", { class: "last" }, WORDS.end) : !s.actions.length && M.links.some(l => l.source === ref && l.ways.some(way => way.kind === "route")) ? WORDS.passes : WORDS.choices(s.actions.length) + (rolls ? `, ${WORDS.rolls(rolls)}` : "")), wrong ? el("span", { class: "wrong" }, wrong) : null));
}
function draw() {
  $("#scenes").replaceChildren(...boxes().map(sceneBox));
  drawAreas(); drawWays(); panel();
}

// ---- the panel ----
function choose(what, to) {
  picked = what; if (to) tab = to;
  const ref = what && (what.ref || linkOf(what.key).source);
  if (ref && scene(ref) && (!turn || turn.scene !== ref || what.key)) turn = what.key ? turnOf(linkOf(what.key), linkOf(what.key).ways[0]) : { scene: ref, how: "enter" };
  draw(); $("#inside").scrollTop = 0;
}
/* A folded scene is drawn on a way, so that is where it is shown. */
function goTo(ref) {
  const s = scene(ref), link = s && s.folded && M.links.find(l => l.ways.some(way => way.via === ref));
  if (partOf(ref) !== part && M.parts.some(p => p.id === partOf(ref))) { part = partOf(ref); parts(); }
  choose(link ? { key: keyOf(link) } : { ref }, "content"); showBox(link ? link.source : ref);
}
const toScene = ref => el("button", { class: "link", onclick: () => goTo(ref) }, nameOf(ref));
function copyButton(text) {
  const button = el("button", { class: "button" }, WORDS.copy);
  button.onclick = async () => { try { await navigator.clipboard.writeText(text); button.textContent = WORDS.copied; } catch { getSelection().selectAllChildren(button.parentElement.previousElementSibling); } setTimeout(() => { button.textContent = WORDS.copy; }, 1500); };
  return button;
}
const named = (text, ...more) => [el("div", { class: "name" }, text), el("div", { class: "buttons" }, copyButton(text), more)];
function turnOf(link, way) {
  if (way.kind === "walk") return { scene: link.source, how: "say", to: way.via || link.target };
  if (way.kind !== "action") return { scene: link.source, how: "enter" };
  const action = (scene(link.source) || { actions: [] }).actions.find(a => a.id === way.id), own = action && action.outcomes.some(o => o.outcome === way.outcome);
  return { scene: link.source, how: "say", action: way.id, outcome: own ? way.outcome : "" };
}

function panel() {
  $("#tabs").replaceChildren(...Object.entries(WORDS.tabs).map(([id, name]) => el("button", { role: "tab", "aria-selected": String(tab === id), onclick: () => { tab = id; panel(); $("#inside").scrollTop = 0; } }, id === "check" && M.issues.length + M.findings.length ? `${name} (${M.issues.length + M.findings.length})` : name)));
  const inside = $("#inside");
  if (tab === "check") return void inside.replaceChildren(...checks());
  if (tab === "reads") return void reads();
  if (!picked) return void inside.replaceChildren(el("p", {}, WORDS.nothing));
  inside.replaceChildren(...(picked.key ? wayPanel(linkOf(picked.key)) : scenePanel(picked.ref)));
}
function scenePanel(ref) {
  const s = scene(ref);
  const onward = M.links.filter(l => l.source === ref), into = M.links.filter(l => l.target === ref);
  const list = (links, end) => el("ul", { class: "rows" }, links.map(l => el("li", {}, el("button", { class: "link", onclick: () => choose({ key: keyOf(l) }, "content") }, nameOf(l[end])), ` ${WORDS.ways(l.ways.length)}`)));
  if (!s) return [el("h2", {}, nameOf(ref)), el("p", {}, WORDS.notWritten), ...named(`scenes/${ref}.yaml`), el("h3", {}, WORDS.into), list(into, "source")];
  return [
    el("h2", {}, nameOf(ref)), s.place ? el("p", { class: "soft" }, s.place) : null, ...named(s.file), el("p", { class: "soft" }, WORDS.copyHelp),
    ...M.issues.filter(i => i.scene === ref).map(issue), ...M.findings.filter(f => f.scene === ref).map(f => finding(f, false)),
    s.enter_when ? el("p", {}, `${WORDS.enterWhen} `, el("span", { class: "name" }, s.enter_when)) : null,
    el("h3", {}, WORDS.opening), s.opening.length ? s.opening.map(([, text]) => el("div", { class: "written" }, text)) : el("p", { class: "soft" }, WORDS.noOpening),
    s.arrival.length ? [el("h3", {}, WORDS.arrival), ...s.arrival.map(text => el("div", { class: "written" }, text))] : null,
    el("h3", {}, WORDS.direction), s.direction.trim() ? el("div", { class: "dir" }, s.direction.trim()) : el("p", { class: "soft" }, WORDS.noDirection),
    s.max_words ? el("p", { class: "soft" }, WORDS.maxWords(s.max_words)) : null,
    s.actions.length ? [el("h3", {}, WORDS.actions), el("ul", { class: "list" }, s.actions.map(a => actionRow(s, a)))] : null,
    s.events.length ? [el("h3", {}, WORDS.events), el("ul", { class: "list" }, s.events.map(e => el("li", {}, el("b", {}, e.id), el("div", { class: "soft" }, WORDS.when(""), el("span", { class: "name" }, e.when)), e.lines.map(text => el("div", { class: "written" }, text)))))] : null,
    onward.length ? [el("h3", {}, WORDS.onward), list(onward, "target")] : null,
    into.length ? [el("h3", {}, WORDS.into), list(into, "source")] : null,
  ].flat().filter(Boolean);
}
function actionRow(s, a) {
  const what = [a.skill, WORDS.abilities[a.ability] || a.ability].filter(Boolean).join(", ");
  return el("li", {}, el("b", {}, a.label), a.narration.trim() ? el("div", {}, a.narration.trim()) : null,
    what || a.dc ? el("div", { class: "soft" }, WORDS.roll(what, a.dc)) : null,
    a.available_when ? el("div", { class: "soft" }, `${WORDS.offeredWhen} `, el("span", { class: "name" }, a.available_when)) : null,
    a.examples.length ? el("div", { class: "soft" }, `${WORDS.saysLike}: ${a.examples.slice(0, 3).join(" / ")}`) : null,
    el("ul", { class: "rows" }, a.outcomes.map(o => el("li", {}, o.outcome ? `${outcomeName(o.outcome)}: ` : "",
      o.leads_to.map((to, i) => [i ? ", " : `${WORDS.toScene} `, toScene(to)]), o.stays ? (o.leads_to.length ? `, ${WORDS.stays}` : WORDS.stays) : "",
      o.lines.map(text => el("div", { class: "written" }, text)), " ",
      el("button", { class: "link", onclick: () => { turn = { scene: s.ref, how: "say", action: a.id, outcome: o.outcome }; tab = "reads"; panel(); } }, `(${WORDS.tabs.reads})`)))));
}
const readsButton = (link, way) => el("button", { class: "button", onclick: () => { turn = turnOf(link, way); tab = "reads"; panel(); } }, WORDS.tabs.reads);
function wayPanel(link) {
  const file = `scenes/${link.source}.yaml`;
  return [el("h2", {}, WORDS.way(nameOf(link.source), nameOf(link.target))), el("p", { class: "soft" }, WORDS.copyHelp),
    el("ul", { class: "list" }, link.ways.map(way => el("li", {}, el("b", {}, wayName(way)),
      way.when.length ? el("div", { class: "soft" }, way.when.map(c => el("div", {}, "", WORDS.when(""), el("span", { class: "name" }, c)))) : null,
      way.via && scene(way.via) ? [el("h3", {}, WORDS.between), el("div", { class: "dir" }, scene(way.via).direction.trim()), named(`scenes/${way.via}.yaml`, readsButton(link, way))] : named([file, [way.id || way.kind, way.outcome].filter(Boolean).join(", ")].join(": "), readsButton(link, way))))),
    el("p", {}), [...new Set([link.source, link.target])].map(ref => el("p", {}, toScene(ref)))];
}

function issue(i) {
  const text = [i.message, i.suggestion ? WORDS.meant(i.suggestion) : ""].filter(Boolean).join(" ");
  const kids = [el("b", {}, i.line ? `${i.file}, ${WORDS.line(i.line)}` : i.file), text];
  return i.scene && scene(i.scene) ? el("button", { class: "finding severe", onclick: () => goTo(i.scene) }, kids) : el("div", { class: "finding severe" }, kids);
}
function finding(f, go = true) {
  const words = WORDS.findings[f.code];
  const kids = [el("b", {}, words.head(nameOf(f.scene))), words.text(f.detail)];
  return go ? el("button", { class: `finding${f.severe ? " severe" : ""}`, onclick: () => goTo(f.scene) }, kids) : el("div", { class: `finding${f.severe ? " severe" : ""}` }, kids);
}
function checks() {
  const list = [...M.findings].sort((a, b) => b.severe - a.severe);
  return [el("h2", {}, WORDS.things(M.issues.length + list.length)), el("p", {}, M.checking ? WORDS.checking : M.plays ? WORDS.checkOk : WORDS.checkBroken),
    ...M.issues.map(issue), ...list.map(f => finding(f)),
    M.warnings.length ? el("details", {}, el("summary", {}, `${WORDS.warnings} (${M.warnings.length})`), M.warnings.map(w => el("div", { class: "message" }, w))) : null].filter(Boolean);
}

/* What the narrator reads in one turn, as the engine puts it together. */
async function reads() {
  const inside = $("#inside"), s = turn && scene(turn.scene), mine = ++asked;
  if (!s) return void inside.replaceChildren(el("p", {}, WORDS.nothing));
  if (!M.plays) return void inside.replaceChildren(el("h2", {}, nameOf(s.ref)), el("p", {}, M.checking ? WORDS.checking : WORDS.readsBroken));
  const turns = [[WORDS.comesIn, { how: "enter" }], ...(s.end ? [] : [[WORDS.other, { how: "say" }]]),
    ...s.actions.flatMap(a => a.outcomes.map(o => [a.label + (o.outcome ? `, ${outcomeName(o.outcome)}` : ""), { how: "say", action: a.id, outcome: o.outcome }]))];
  if (turn.to) turns.push([`${WORDS.walk}: ${nameOf(turn.to)}`, { how: "say", to: turn.to }]);
  const same = t => ["how", "action", "outcome", "to"].every(k => (t[k] || "") === (turn[k] || ""));
  const pick = el("select", { "aria-label": WORDS.pickTurn }, turns.map(([name, t], i) => el("option", { value: i, selected: same(t) }, name)));
  pick.onchange = () => { turn = { scene: s.ref, ...turns[pick.value][1] }; reads(); };
  const ask = new URLSearchParams(Object.entries({ scene: s.ref, how: turn.how, action: turn.action, outcome: turn.outcome, to: turn.to }).filter(([, v]) => v));
  let got; try { const answer = await fetch(`/api/turn?${ask}`); if (!answer.ok) throw new Error(answer.status); got = await answer.json(); } catch { got = null; }
  if (mine !== asked || tab !== "reads") return;
  const top = inside.scrollTop;
  inside.replaceChildren(el("h2", {}, nameOf(s.ref)), el("p", { class: "soft" }, WORDS.readsHelp), pick, ...(got ? heard(got) : [el("p", {}, WORDS.noAnswer)]));
  inside.scrollTop = top;
}
function heard(got) {
  if (!got.offered) return [el("p", {}, WORDS.notOffered)];
  const narrated = got.heard.some(h => h.source === "narrator");
  return [
    got.problem ? el("div", { class: "finding severe" }, WORDS.cannotAsk(got.problem)) : null,
    !got.heard.length ? el("p", {}, WORDS.silent) : null,
    ...got.heard.flatMap(h => h.source === "written" ? [el("h3", {}, WORDS.written), el("div", { class: "written" }, h.text)] : [el("h3", {}, WORDS.narrator(nameOf(h.scene))), ...request(h)]),
    !narrated && !got.problem ? el("p", {}, WORDS.notAsked) : null, got.ends_in ? el("p", { class: "soft" }, WORDS.endsIn(nameOf(got.ends_in))) : null].filter(Boolean);
}
function request(h) {
  const own = (scene(h.scene) || { direction: "" }).direction.trim(), last = h.messages.length - 1;
  const marked = text => { const at = own ? text.indexOf(own) : -1; return at < 0 ? [text] : [text.slice(0, at), el("span", { class: "dir" }, own), text.slice(at + own.length)]; };
  const system = h.messages.filter(m => m.role === "system"), past = h.messages.slice(0, last).filter(m => m.role !== "system");
  return [el("details", { open: true }, el("summary", {}, WORDS.now), el("div", { class: "message" }, h.messages[last] ? marked(h.messages[last].content) : "")),
    el("details", { open: true }, el("summary", {}, WORDS.rules), system.map(m => el("div", { class: "message" }, marked(m.content)))),
    past.length ? el("details", {}, el("summary", {}, WORDS.before), past.map(m => el("div", { class: "message" }, m.content))) : null].filter(Boolean);
}

// ---- mouse, finger and keyboard ----
const point = e => { const r = canvas.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
canvas.addEventListener("pointerdown", e => {
  if (e.button) return;
  fingers.set(e.pointerId, point(e));
  if (fingers.size === 2) { const [a, b] = [...fingers.values()]; pinch = { d: Math.hypot(a.x - b.x, a.y - b.y) || 1, s: V.s }; drag = null; return; }
  const card = e.target.closest(".scene"), way = e.target.closest(".way"), p = point(e);
  drag = { p, x: V.x, y: V.y, ref: card && card.dataset.ref, key: way && way.dataset.key, from: card && [...M.places[card.dataset.ref]], moved: false };
});
addEventListener("pointermove", e => {
  if (!fingers.has(e.pointerId)) return;
  const p = point(e); fingers.set(e.pointerId, p);
  if (pinch && fingers.size === 2) { const [a, b] = [...fingers.values()]; zoom(pinch.s * Math.hypot(a.x - b.x, a.y - b.y) / pinch.d, (a.x + b.x) / 2, (a.y + b.y) / 2); return; }
  if (!drag) return;
  const dx = p.x - drag.p.x, dy = p.y - drag.p.y;
  if (!drag.moved) { if (Math.hypot(dx, dy) < 6) return; drag.moved = true; canvas.classList.add("moving"); }
  if (!drag.ref) { V.x = drag.x + dx; V.y = drag.y + dy; shift(); return; }
  M.places[drag.ref] = [Math.round(drag.from[0] + dx / V.s), Math.round(drag.from[1] + dy / V.s)];
  const card = document.querySelector(`.scene[data-ref="${drag.ref}"]`);
  card.style.left = `${M.places[drag.ref][0]}px`; card.style.top = `${M.places[drag.ref][1]}px`;
  drawAreas(); drawWays();
});
function drop(e) {
  if (!fingers.delete(e.pointerId)) return;
  if (fingers.size < 2) pinch = null;
  const was = drag; drag = null; canvas.classList.remove("moving");
  if (was && was.moved && was.ref) keep([was.ref]);
  else if (was && !was.moved && e.type === "pointerup") { if (was.ref) choose({ ref: was.ref }, tab === "check" ? "content" : undefined); else if (was.key) choose({ key: was.key }, tab === "check" ? "content" : undefined); else if (picked) choose(null); }
  if (waiting && !drag) take(waiting);
}
addEventListener("pointerup", drop); addEventListener("pointercancel", drop);
canvas.addEventListener("wheel", e => {
  e.preventDefault(); const p = point(e);
  // A mouse wheel zooms and a trackpad moves, as people are used to from other boards.
  const wheel = !e.shiftKey && !e.deltaX && (e.deltaMode === 1 || Math.abs(e.deltaY) >= 100);
  if (e.ctrlKey || e.metaKey || wheel) zoom(V.s * Math.exp(-(e.deltaMode === 1 ? e.deltaY * 33 : e.deltaY) * 0.0022), p.x, p.y);
  else { V.x -= e.shiftKey ? e.deltaY : e.deltaX; V.y -= e.shiftKey ? 0 : e.deltaY; shift(); }
}, { passive: false });
/* The browser scrolls a focused box into view by itself; the surface has a view of its own. */
canvas.addEventListener("scroll", () => { V.x -= canvas.scrollLeft; V.y -= canvas.scrollTop; canvas.scrollLeft = canvas.scrollTop = 0; shift(); });
canvas.addEventListener("focusin", e => { if (e.target.matches(".scene:focus-visible")) showBox(e.target.dataset.ref); });
canvas.addEventListener("keydown", e => {
  const card = e.target.closest(".scene"), way = e.target.closest(".way");
  if ((e.key === "Enter" || e.key === " ") && (card || way)) { e.preventDefault(); choose(card ? { ref: card.dataset.ref } : { key: way.dataset.key }); refocus(card, way); return; }
  const step = { ArrowLeft: [-20, 0], ArrowRight: [20, 0], ArrowUp: [0, -20], ArrowDown: [0, 20] }[e.key];
  if (step && card) { e.preventDefault(); const ref = card.dataset.ref; M.places[ref] = [M.places[ref][0] + step[0], M.places[ref][1] + step[1]]; draw(); refocus(card); keep([ref]); }
});
function refocus(card, way) { const again = card ? document.querySelector(`.scene[data-ref="${card.dataset.ref}"]`) : way ? document.querySelector(`.way[data-key="${way.dataset.key}"]`) : null; if (again) again.focus({ preventScroll: true }); }

// ---- the server ----
const send = (path, body) => fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
function keep(refs) {
  before = null; buttons();
  send("/api/places", { part, places: Object.fromEntries(refs.map(ref => [ref, M.places[ref]])) }).catch(() => alarm(true));
}
$("#arrange").onclick = async () => {
  const old = Object.fromEntries(boxes().map(ref => [ref, M.places[ref]]));
  try {
    if (before) { Object.assign(M.places, before); await send("/api/places", { part, places: before }); before = null; }
    else { Object.assign(M.places, await (await send("/api/arrange", { part })).json()); before = old; }
  } catch { alarm(true); }
  buttons(); draw(); showAll();
};
function alarm(on) { lost = on; $("#alarm").hidden = !on; $("#alarm").textContent = on ? WORDS.noAnswer : ""; }
async function look() {
  try {
    const got = await (await fetch(`/api/map?seen=${M && !lost ? M.revision : 0}`)).json();
    if (lost) alarm(false);
    if (got.scenes) { if (drag) waiting = got; else take(got); }
  } catch { alarm(true); }
  setTimeout(look, !lost && M && M.checking ? 0 : EVERY);
}
/* A new map replaces the old one where it stands: the view does not move. */
function take(got) {
  const old = M; M = got; waiting = null;
  if (!M.parts.some(p => p.id === part)) part = (M.parts[0] || { id: "" }).id;
  if (picked && (picked.ref ? !(scene(picked.ref) || M.places[picked.ref]) : !linkOf(picked.key))) picked = null;
  if (turn && !scene(turn.scene)) turn = null;
  const was = old && new Map(old.scenes.map(s => [s.ref, JSON.stringify(s)]));
  const changed = old ? M.scenes.filter(s => was.get(s.ref) !== JSON.stringify(s)).map(s => s.ref) : [];
  for (const ref of changed) { clearTimeout(fresh.get(ref)); fresh.set(ref, setTimeout(() => { fresh.delete(ref); draw(); }, FRESH)); }
  parts(); draw();
  if (!old) showAll();
  if (changed.length) { const news = $("#news"); news.hidden = false; news.textContent = WORDS.changed(changed.map(nameOf).join(", ")); news.onclick = () => goTo(changed[0]); }
}
function parts() {
  document.title = `${M.title}, GALDR`; $("#title").textContent = M.title;
  $("#part").replaceChildren(...M.parts.map(p => el("option", { value: p.id, selected: p.id === part }, `${p.id}, ${WORDS.scenes(p.scenes)}`)));
}

// ---- the row at the top ----
function buttons() { $("#arrange").textContent = before ? WORDS.undoArrange : WORDS.arrange; }
function theme(name) { document.documentElement.dataset.theme = name; $("#theme").textContent = name === "dark" ? WORDS.light : WORDS.dark; }
const centre = () => [canvas.clientWidth / 2, canvas.clientHeight / 2];
$("#in").onclick = () => zoom(V.s * 1.3, ...centre()); $("#out").onclick = () => zoom(V.s / 1.3, ...centre());
$("#in").setAttribute("aria-label", WORDS.zoomIn); $("#out").setAttribute("aria-label", WORDS.zoomOut);
$("#all").textContent = WORDS.showAll; $("#all").onclick = showAll;
$("#search").placeholder = WORDS.searchFor; $("#search").setAttribute("aria-label", WORDS.searchLabel);
$("#search").oninput = e => { query = e.target.value.trim().toLowerCase(); draw(); };
$("#part").setAttribute("aria-label", WORDS.evening); canvas.setAttribute("aria-label", WORDS.map);
$("#part").onchange = e => { part = e.target.value; picked = turn = before = null; buttons(); draw(); showAll(); };
$("#theme").onclick = () => { const name = document.documentElement.dataset.theme === "dark" ? "light" : "dark"; theme(name); localStorage.setItem("galdr-theme", name); };
$("#panelbutton").textContent = WORDS.panel;
$("#panelbutton").onclick = () => { const bare = $("#desk").classList.toggle("bare"); $("#panelbutton").classList.toggle("on", !bare); $("#panelbutton").setAttribute("aria-pressed", String(!bare)); };
theme(localStorage.getItem("galdr-theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));
buttons(); if (narrow()) $("#panelbutton").click();
look();
