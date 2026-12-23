// The agents: one cell each, with what it is doing right now beside it.

import { $, button, dialog, el, keyed, menu, pieces, svg, text } from "./dom.js";
import { cell, fire } from "./cell.js";
import { call } from "./bridge.js";
import { agents, answer, asks, go, now, run, tasks, number } from "./main.js";
import { showDetail } from "./side.js";
import { askRow, moreRow } from "./steps.js";
import { address } from "./prompt.js";

const tiles = new Map(); // code -> the parts of its tile
export const compact = () => document.documentElement.dataset.layout === "compact";
let only = ""; // in the compact view: which of STATES to show, or everyone

export function drawField() {
  drawGoal();
  drawAsks();
  drawQueue();
  const field = $("field"), people = agents();
  field.classList.toggle("empty", !people.length);
  if (!people.length) {
    tiles.clear();
    if (!field.querySelector(".nobody")) field.replaceChildren(nobody());
    return;
  }
  field.querySelector(".nobody")?.remove();
  if (!field.querySelector(".links")) field.prepend(svg("svg", { class: "links", "aria-hidden": "true" }));
  for (const [code, tile] of tiles) if (!now.agents[code]) { tile.node.remove(); tiles.delete(code); }
  for (const a of people) {
    const tile = tiles.get(a.code) ?? makeTile(a);
    const words = JSON.stringify(a);
    if (tile.was !== words) { tile.was = words; fill(tile, a); }
  }
  field.classList.toggle("compact", compact());
  drawStates(people);
  arrange();
}

// ---- the compact view ----

const STATES = { needs: "Need you", working: "Working", checking: "Being checked", waiting: "Waiting", yours: "With you", idle: "Idle", stopped: "Paused or stopped" };
const KIN = { offered: "working", opening: "working", closed: "stopped" };
const stateOf = (a) => (a.paused && a.mood === "idle" ? "stopped" : KIN[a.mood] ?? a.mood);

function drawStates(people) {
  const box = $("states"), counts = {};
  box.hidden = !compact();
  if (!compact()) only = "";
  for (const a of people) counts[stateOf(a)] = (counts[stateOf(a)] ?? 0) + 1;
  if (!box.hidden) {
    const shown = [["", "Everyone", people.length], ...Object.entries(STATES).map(([name, label]) => [name, label, counts[name] ?? 0]).filter(([name, , count]) => count || name === only)];
    keyed(box, shown.map((x) => [...x, x[0] === only]), ([name]) => `s${name}`, ([name, label, count, here], old) => {
      const node = old ?? el("button", { type: "button", class: "state", "data-state": name, on: { click: () => { only = name === only ? "" : name; drawField(); } } }, el("b"), el("span", {}, label));
      text(node.firstChild, String(count));
      node.setAttribute("aria-pressed", String(here)); // the same element, so it keeps the focus
      return node;
    });
  }
  for (const a of people) tiles.get(a.code).node.hidden = Boolean(only) && stateOf(a) !== only;
  let nobody = $("field").querySelector(".none");
  if (only && !counts[only]) nobody ?? $("field").append(el("p", { class: "none" }, "Nobody at the moment."));
  else nobody?.remove();
  reach();
}

// One stop for the Tab key, and the arrow keys from there on: nobody wants to press Tab a hundred times.
function reach(to = null) {
  const seen = [...tiles.values()].filter((t) => !t.node.hidden), at = to ?? seen.find((t) => t.portrait.contains(document.activeElement)) ?? seen.find((t) => t.portrait.tabIndex === 0) ?? seen[0];
  for (const t of tiles.values()) {
    t.portrait.tabIndex = !compact() || t === at ? 0 : -1;
    t.digits.tabIndex = compact() ? -1 : 0;
  }
  to?.portrait.focus();
}

$("field").addEventListener("keydown", (event) => {
  const seen = [...tiles.values()].filter((t) => !t.node.hidden), at = seen.findIndex((t) => t.portrait === document.activeElement), columns = Number($("field").style.getPropertyValue("--columns"));
  const step = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: columns, ArrowUp: -columns }[event.key];
  if (!compact() || at < 0 || !step) return;
  event.preventDefault();
  if (seen[at + step]) reach(seen[at + step]);
});

// What an agent does, beside its cell, while you point at it.
let peeked = "";

function peek(code = "") {
  let box = $("peek");
  peeked = compact() && !document.querySelector(".menu") ? code : "";
  const tile = tiles.get(peeked), a = now.agents[peeked];
  if (!tile || !a) return box?.remove();
  if (!box) document.body.append(box = el("div", { id: "peek", role: "tooltip" }));
  box.dataset.mood = a.mood;
  box.dataset.cli = a.cli;
  const about = a.task ?? a.last;
  box.replaceChildren(...[el("p", { class: "code" }, a.code), el("p", {}, el("span", { class: "status" }, statusOf(a)), [a.paused && a.status !== "stopped" ? "paused" : "", a.since, a.simulated ? "simulated" : ""].filter(Boolean).map((x) => `, ${x}`)),
    about ? el("p", { class: a.task ? "about" : "about past" }, el("b", {}, about.id), ` ${about.text}`) : null, tile.doing.textContent ? el("p", { class: "now" }, tile.doing.textContent) : null, a.files.length ? el("p", { class: "now" }, el("code", {}, a.files[0].replace("resource:", "")), a.files.length > 1 ? ` and ${a.files.length - 1} more` : "") : null].filter(Boolean));
  const t = tile.node.getBoundingClientRect(), b = box.getBoundingClientRect();
  box.style.left = `${Math.max(12, Math.min(t.left + t.width / 2 - b.width / 2, innerWidth - b.width - 12))}px`;
  box.style.top = `${t.bottom + b.height + 10 < innerHeight ? t.bottom + 4 : t.top - b.height - 4}px`;
}
$("field").addEventListener("scroll", () => peek());

function switchLayout() {
  const name = compact() ? "full" : "compact";
  document.documentElement.dataset.layout = name;
  call("layout", { name }).catch(() => {});
  peek();
  drawField();
  $("goal").querySelector(".switch").focus();
  dispatchEvent(new Event("layout"));
}

// ---- one agent ----

export const rests = (a) => a.status === "stopped" || a.status === "closed" || a.paused; // "Resume" is what it needs next

function makeTile(a) {
  const picture = cell(a.code, a.cli), parts = {};
  const part = (name, tag = "p", options = {}) => (parts[name] = el(tag, { class: name, ...options }));
  const node = el("article", { class: "agent", "data-cli": a.cli },
    el("button", { type: "button", class: "portrait", "aria-label": `Show everything about ${a.code}`, on: { click: () => showDetail("agent", a.code) } }, picture),
    el("div", { class: "about" },
      part("who", "div"),
      part("task", "button", { type: "button" }), part("doing"), part("holds"), part("notes", "ol"), part("brief")),
    part("controls", "div"));
  const tile = { node, picture, ...parts, portrait: node.firstChild, digits: el("button", { type: "button", class: "digits", title: a.code, on: { click: () => showDetail("agent", a.code) } }, a.digits), status: el("span", { class: "status" }) };
  tile.who.append(el("div", { class: "name" }, tile.digits, el("span", { class: "kind" }, a.name), tile.status));
  node.addEventListener("dblclick", (event) => { if (now.agents[a.code]?.window && !event.target.closest(".controls, .task")) run(`/show ${a.code}`); });
  tile.task.addEventListener("click", () => showDetail("task", tile.task.dataset.id));
  node.addEventListener("contextmenu", (event) => { event.preventDefault(); peek(); menu(tile.portrait, agentMenu(a.code)); });
  for (const [name, code] of [["pointerenter", a.code], ["pointerleave", ""], ["focusin", a.code], ["focusout", ""], ["pointerdown", ""]]) node.addEventListener(name, () => { if (name !== "focusin" || tile.portrait.matches(":focus-visible")) peek(code); });
  tiles.set(a.code, tile);
  $("field").append(node);
  return tile;
}

const SAYS = { opening: "opening", checking: "being checked", offered: "getting ready", needs: "needs you", waiting: "waiting", working: "working" };
const SHORT = { offered: "starting", checking: "checking" }; // where only one word fits
const statusOf = (a) => (a.stopping ? "stopping" : SAYS[a.mood] ?? a.status);

function fill(tile, a) {
  const { node, picture } = tile;
  const doing = `${a.mood} ${a.doing}`, moved = tile.did && tile.did !== doing;
  tile.did = doing;
  node.dataset.mood = picture.dataset.mood = a.mood;
  if (moved) fire(picture);
  picture.classList.toggle("paused", a.paused);
  text(tile.status, statusOf(a));
  text(tile.brief, a.mood === "working" && a.task && !a.stopping ? a.task.id : a.paused && a.mood === "idle" ? "paused" : a.stopping ? "stopping" : SHORT[a.mood] ?? statusOf(a));
  tile.portrait.setAttribute("aria-label", `Show everything about ${a.code}, ${statusOf(a)}`);
  keyed(tile.who, [null, ...[a.paused && a.status !== "stopped" ? "paused" : "", a.since, a.simulated ? "simulated" : "", a.computer].filter(Boolean)], (x) => x ?? "name", (x) => (x === null ? tile.who.firstChild : el("span", {}, x)));
  const about = a.task ?? a.last;
  tile.task.hidden = !about;
  tile.task.classList.toggle("past", !a.task);
  if (about) {
    tile.task.dataset.id = about.id;
    tile.task.replaceChildren(el("b", {}, about.id), ` ${about.text}`);
    tile.task.title = about.text;
  }
  const before = a.last && (a.last.status === "held" ? "on hold" : a.last.status);
  node.classList.toggle("rests", rests(a));
  const replied = !a.task && a.last?.reply;
  tile.doing.classList.toggle("reply", Boolean(replied && !a.doing));
  text(tile.doing, a.doing || (replied ? `Replied: ${replied}` : "") || (a.task ? "" : rests(a) ? before ?? "" : before ? `${before}, ready for the next task` : a.status === "idle" ? "ready for work" : ""));
  tile.doing.title = a.doing || replied || "";
  tile.holds.hidden = !a.files.length;
  const names = a.files.map((path) => path.replace("resource:", ""));
  tile.holds.replaceChildren(...names.slice(0, 3).map((path) => el("code", { title: path }, path)), ...(names.length > 3 ? [el("span", {}, `and ${names.length - 3} more`)] : []));
  tile.notes.replaceChildren(...a.notes.slice(0, -1).reverse().map(([at, words]) => el("li", {}, el("time", {}, at), el("span", {}, words))));
  controls(tile, a);
  if (peeked === a.code) peek(a.code);
}

function controls(tile, a) {
  const rest = rests(a), shown = JSON.stringify([rest, a.stopping, a.mood === "opening", a.status]);
  if (tile.shown === shown) return; // keeps the focus where it is
  tile.shown = shown;
  const more = button("More", () => menu(more, agentMenu(a.code)), { icon: "more", small: true, class: "round", "aria-haspopup": "menu" });
  tile.controls.replaceChildren(...[
    rest && a.mood !== "opening" ? button("Resume", () => run(`/resume ${a.code}`), { icon: "play", class: "small always", title: `Resume ${a.code}` }) : null,
    a.status !== "stopped" && a.status !== "closed" && !a.paused ? button("Pause after this task", () => run(`/pause ${a.code}`), { icon: "pause", small: true, class: "round" }) : null,
    a.status !== "stopped" ? button("Stop now", () => run(`/stop ${a.code}`), { icon: "stop", small: true, class: "round" }) : null, more].filter(Boolean));
}

export function agentMenu(code) {
  const a = now.agents[code];
  if (!a) return [];
  const rest = rests(a);
  return [
    { label: "Give it a task", run: () => address(code) },
    a.window && { label: "Show its window", note: "Or double-click the agent", run: () => run(`/show ${code}`) },
    { label: "Show everything", run: () => showDetail("agent", code) },
    { label: "History", run: () => go("history", code) },
    "-",
    rest ? { label: "Resume", run: () => run(`/resume ${code}`) } : { label: "Pause", note: "Finishes its task first", run: () => run(`/pause ${code}`) },
    a.status !== "stopped" && { label: "Stop now", note: "Saves the work and holds the task", run: () => run(`/stop ${code}`) },
    { label: "Restart", note: "Empty conversation, same code and task", run: () => run(`/restart ${code}`) },
    { label: "Change its role", run: () => changeRole(code) },
    "-",
    { label: "Remove", note: "Its task goes back in the queue", risky: true, run: () => run(`/remove ${code}`) },
  ].filter(Boolean);
}

function changeRole(code) {
  const words = el("textarea", { rows: 3, placeholder: "For example: the tests, and anything about the login" });
  words.value = now.agents[code]?.role ?? "";
  dialog(`What is ${code} responsible for?`, el("div", {}, el("p", {}, "This guides who gets which task."), words), {
    yes: "Save the role",
    submit: async (close) => { if (words.value.trim() && await run(`/role ${code} ${words.value.trim()}`)) close(); },
  });
}

// ---- opening agents ----

export function openAgents(cli = "claude") {
  const model = el("input", { type: "text", placeholder: "The one you normally use", autocomplete: "off", spellcheck: "false", maxlength: 60 });
  const count = el("input", { type: "number", min: 1, max: 8, value: 1, inputmode: "numeric" }), role = el("input", { type: "text", placeholder: "Optional, such as: tests and documentation", maxlength: 300 });
  const effort = el("select", {}), why = el("small");
  let asked = 0;
  const levels = async () => { // each model has its own
    const mine = ++asked, found = await call("levels", { cli, model: model.value.trim() }).catch(() => []), was = effort.value;
    if (mine !== asked) return;
    effort.replaceChildren(el("option", { value: "" }, "As its CLI is set"), ...found.map((x) => el("option", {}, x)));
    effort.value = found.includes(was) ? was : "";
    effort.disabled = !found.length;
    text(why, found.length ? "" : cli === "opencode" && !model.value.trim() ? "Depends on the model, so name one first." : "This model has no levels.");
  };
  model.addEventListener("change", levels);
  const hint = el("small"), wrong = el("p", { class: "wrong", role: "alert", hidden: true });
  const pick = (name) => {
    cli = name;
    for (const card of cards.children) card.setAttribute("aria-checked", String(card.dataset.cli === name)), (card.tabIndex = card.dataset.cli === name ? 0 : -1);
    text(hint, now.clis.find((c) => c.cli === name)?.models ?? "");
    levels();
  };
  const cards = el("div", { class: "clis", role: "radiogroup", "aria-label": "Which CLI" }, now.clis.map((c) =>
    el("button", { type: "button", role: "radio", "data-cli": c.cli, on: { click: () => pick(c.cli) } }, cell(`${c.cli}-0000`, c.cli), c.name)));
  cards.addEventListener("keydown", (event) => {
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
    if (!step) return;
    event.preventDefault();
    const names = now.clis.map((c) => c.cli), next = names[(names.indexOf(cli) + step + names.length) % names.length];
    pick(next);
    cards.querySelector(`[data-cli="${next}"]`).focus();
  });
  pick(cli);
  dialog("Open agents", el("div", { class: "fields" }, cards,
    el("label", {}, "Model", model, hint), el("label", {}, "How many", count), el("label", { class: "wide" }, "Effort", effort, why), el("label", { class: "wide" }, "Role", role),
    el("p", { class: "wide soft" }, now.demo ? "This is the demo, so they are simulated and use no AI." : "Each one opens in a terminal window of its own."), wrong), {
    yes: "Open",
    submit: async (close) => {
      try {
        const reply = await call("open_agents", { cli, model: model.value.trim(), count: Number(count.value) || 1, role: role.value.trim(), effort: effort.value });
        if (reply.said?.flat().some(([, look]) => look === "wait")) { // refused: say why, where you are looking
          wrong.hidden = false;
          wrong.replaceChildren(...reply.said.flatMap(pieces));
          return;
        }
        close();
        answer(reply);
      } catch (problem) { wrong.hidden = false; text(wrong, problem.message); }
    },
  }, "open").box.querySelector('[aria-checked="true"]').focus();
}

function nobody() {
  return el("div", { class: "nobody" }, el("div", { class: "trio" }, now.clis.map((c) =>
    el("button", { type: "button", "data-cli": c.cli, on: { click: () => openAgents(c.cli) } }, cell(`${c.cli}-0000`, c.cli), el("span", {}, `Open ${c.name}`)))),
  el("h2", {}, "Nobody is here yet"), el("p", {}, "Open one or more agents, then type below what you want done. Tasks you type now wait for the first one."));
}

// ---- goal and queue ----

function drawGoal() {
  const goal = now.facts.goal, box = $("goal"), was = JSON.stringify([goal, now.order.length > 0, compact()]);
  if (box.was === was) return;
  box.was = was;
  const edit = () => {
    const words = el("textarea", { rows: 3, placeholder: "For example: ship version 2 of the API" });
    words.value = goal;
    dialog("The goal", el("div", {}, el("p", {}, "Every agent works towards it. Leave it empty to remove it."), words), {
      yes: "Save the goal", submit: async (close) => { if (await run(`/goal ${words.value.trim() || "clear"}`)) close(); },
    });
  };
  const all = button("All agents", () => menu(all, [
    { label: "Pause all", note: "Everyone finishes the current task", run: () => run("/pause all") },
    { label: "Resume all", run: () => run("/resume all") },
    { label: "Stop all", note: "Saves the work and holds the tasks", run: () => run("/stop all") },
    "-",
    { label: "Ask everyone a question", note: "Nobody edits files", run: () => address("all") },
  ]), { class: "quiet", "aria-haspopup": "menu" });
  box.replaceChildren(el("button", { type: "button", class: goal ? "words" : "words none", title: goal || null, on: { click: edit } }, goal || "Set a goal that everyone works towards"),
    ...(now.order.length ? [el("button", { type: "button", class: "switch", role: "switch", "aria-checked": String(compact()), title: "Shows many agents at once, small", on: { click: switchLayout } }, "Compact"), all] : []), button("Open an agent", () => openAgents(), { icon: "plus", class: "strong" }));
}

// The prompts that are not finished, with their steps. Most of the room belongs to the agents.
function drawAsks() {
  const all = asks(), box = $("asks"), shown = all.length > 3 ? all.slice(0, 2) : all;
  box.hidden = !all.length;
  keyed(box, [...shown, ...(all.length > shown.length ? [{ id: "more", more: all.length - shown.length }] : [])], (a) => a.id, (a) => (a.more ? moreRow(a.more, () => go("tasks")) : askRow(a)));
}

function drawQueue() {
  const waiting = tasks().filter((t) => t.status === "queued").sort((a, b) => number(a) - number(b)), box = $("queue");
  const shown = waiting.slice(0, 3).map((t) => [t.id, t.text, t.note, t.priority]);
  const rest = waiting.length - shown.length;
  box.hidden = !waiting.length;
  keyed(box, [...shown, ...(rest ? [["more", rest]] : [])], ([id]) => id, ([id, words, note, priority]) => id === "more"
    ? el("button", { type: "button", class: "queued", on: { click: () => go("tasks") } }, `and ${words} more waiting`)
    : el("button", { type: "button", class: "queued", on: { click: () => showDetail("task", id) } }, el("b", {}, id), el("span", { class: "title" }, words), el("span", { class: "why" }, priority === "normal" ? note : `${priority}, ${note}`)));
}

// ---- where everything goes ----

const WIDE = 330, HIGH = 100; // the smallest size at which a tile can be read

const NARROW = 56, WORDS = 38, SMALLEST = 28, LARGEST = 96; // a compact tile: its least width, the height of its two lines, and its cell

// As many columns as give the largest cells.
function arrangeCompact(field, count, w, h) {
  let best = { size: 0, columns: 1 };
  for (let columns = 1; columns <= Math.max(1, Math.floor(w / NARROW)); columns++) {
    const size = Math.min(w / columns - 6, h / Math.ceil(count / columns) - WORDS, LARGEST);
    if (size >= best.size) best = { size, columns };
  }
  if (best.size < SMALLEST) best = { size: SMALLEST, columns: Math.max(1, Math.floor(w / NARROW)) }; // now it scrolls
  field.style.setProperty("--columns", best.columns);
  field.style.setProperty("--cell", `${Math.floor(best.size)}px`);
  field.classList.remove("roomy", "tall", "tight");
  const links = field.querySelector(".links");
  links.replaceChildren();
  links.style.height = "0"; // or it would keep the height of the other view
  links.was = "";
}

function arrange() {
  const field = $("field"), count = [...tiles.values()].filter((t) => !t.node.hidden).length, w = field.clientWidth - 24, h = field.clientHeight - 8;
  if (!count || w <= 0) return;
  if (compact()) return arrangeCompact(field, count, w, h);
  let best = { scale: 0, columns: 1 };
  for (let columns = 1; columns <= Math.min(count, 4); columns++) {
    const scale = Math.min(w / columns / WIDE, h / Math.ceil(count / columns) / HIGH);
    if (w / columns >= 290 && scale > best.scale + 0.01) best = { scale, columns };
  }
  const scale = Math.max(0.94, Math.min(2.5, best.scale)), high = h / Math.ceil(count / best.columns);
  field.style.setProperty("--columns", best.columns);
  field.style.setProperty("--scale", scale.toFixed(2));
  field.style.setProperty("--cell", `${Math.round(Math.max(80, Math.min(w / best.columns * (best.columns > 1 ? 0.28 : 0.36), high * 0.86)))}px`);
  field.classList.toggle("roomy", scale >= 1.4);
  field.classList.toggle("tall", high >= 74 * scale + 44); // room for a second line of a long text
  const spare = high - 40 - 74 * scale; // room below the usual lines
  field.dataset.notes = scale < 1.4 ? 0 : Math.max(0, Math.min(5, Math.floor(spare / 22)));
  field.classList.toggle("tight", best.scale < 0.94);
  connect();
}

// A line from everyone who waits for a file to the one who holds it. It ends in a gap: nothing gets across yet.
function connect() {
  const field = $("field"), links = field.querySelector(".links"), from = field.getBoundingClientRect();
  const wanted = agents().flatMap((a) => (a.mood === "waiting" ? a.waits.map((b) => [a.code, b]) : [])).filter(([a, b]) => tiles.has(a) && tiles.has(b));
  const place = (code) => {
    const box = tiles.get(code).picture.getBoundingClientRect(), [x, y] = tiles.get(code).picture.centre;
    const words = tiles.get(code).node.querySelector(".about").getBoundingClientRect(), tile = tiles.get(code).node.getBoundingClientRect(), down = field.scrollTop - from.top;
    return {
      x: box.left - from.left + field.scrollLeft + box.width * x, y: box.top + down + box.height * y, left: box.left - from.left + field.scrollLeft, size: box.width,
      above: Math.max(tile.top + 2, Math.min(box.top, words.top) - 4) + down, below: Math.min(tile.bottom - 2, Math.max(box.bottom, words.bottom) + 4) + down, // clear of the words
    };
  };
  const drawn = wanted.map(([a, b]) => {
    const p = place(a), q = place(b), r = 14, up = q.y < p.y || (q.y === p.y), edge = up ? p.above : p.below, x = Math.max(6, q.left - 8), side = Math.sign(x - p.x) || 1, down = Math.sign(q.y - edge) || 1;
    const start = p.y + (up ? -1 : 1) * p.size * 0.16;
    const d = `M${p.x} ${start}V${edge + (up ? r : -r)}Q${p.x} ${edge} ${p.x + side * r} ${edge}H${x - side * r}Q${x} ${edge} ${x} ${edge + down * r}V${q.y - down * r}Q${x} ${q.y} ${x + r} ${q.y}H${q.x - q.size * 0.2}`;
    return { d, end: [q.x - q.size * 0.2, q.y], cli: now.agents[a].cli };
  });
  const words = JSON.stringify(drawn);
  links.style.height = "0"; // it must not count when the height of the rest is measured
  links.style.height = `${field.scrollHeight - 1}px`;
  if (links.was === words) return;
  links.was = words;
  links.replaceChildren(...drawn.map(({ d, end, cli }) => {
    const group = svg("g", { "data-cli": cli }, svg("path", { d }), svg("path", { d: `M${end[0] + 1} ${end[1] - 6}Q${end[0] + 7} ${end[1]} ${end[0] + 1} ${end[1] + 6}`, class: "bulb" }));
    return group;
  }));
}

new ResizeObserver(() => { if (now.page === "agents") arrange(); }).observe($("field"));

// A light travels from the prompt to the agent that got the task.
export function light(code) {
  const tile = tiles.get(code);
  if (!tile || tile.node.hidden || now.page !== "agents" || document.hidden || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const to = tile.picture.getBoundingClientRect(), [x, y] = tile.picture.centre, from = $("prompt").getBoundingClientRect();
  const dot = el("div", { class: "light", "data-cli": tile.node.dataset.cli });
  document.body.append(dot);
  const a = [from.left + 60, from.top + 10], b = [to.left + to.width * x, to.top + to.height * y];
  dot.animate([
    { transform: `translate(${a[0]}px, ${a[1]}px) scale(.4)`, opacity: 0 },
    { transform: `translate(${a[0]}px, ${a[1] - 14}px) scale(1)`, opacity: 1, offset: 0.2 },
    { transform: `translate(${b[0]}px, ${b[1]}px) scale(1)`, opacity: 1, offset: 0.9 },
    { transform: `translate(${b[0]}px, ${b[1]}px) scale(2.4)`, opacity: 0 },
  ], { duration: 900, easing: "cubic-bezier(.5,0,.2,1)" }).finished.finally(() => dot.remove());
}
