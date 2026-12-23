// The other pages: tasks, files, report, history, settings and help.

import { $, button, dialog, el, keyed, line, pieces, svg, text } from "./dom.js";
import { cell } from "./cell.js";
import { call } from "./bridge.js";
import { drawEnvironment } from "./environment.js";
import { showDetail } from "./side.js";
import { answer, asks, go, now, number, run, tasks } from "./main.js";
import { askRow, sure } from "./steps.js";

export const PAGES = {
  agents: { tab: "Agents" },
  tasks: { tab: "Tasks", needs: ["tasks", "agents", "asks"], draw: drawTasks },
  files: { tab: "Files", needs: ["files", "agents"], draw: drawFiles },
  environment: { tab: "Environment", needs: ["approvals"], draw: drawEnvironment },
  report: { tab: "Report", needs: ["tasks", "facts", "lines"], draw: drawReport },
  history: { tab: "History", draw: drawHistory },
  settings: { needs: ["settings"], draw: drawSettings },
  help: { draw: drawHelp },
  panel: { needs: ["tasks", "agents", "facts", "files", "approvals"], draw: drawPanel },
};

export function drawPage(change) {
  const page = PAGES[now.page];
  if (!change || page.needs?.some((name) => name in change)) page.draw(!change);
}

const who = (code) => {
  const a = now.agents[code];
  return el("button", { type: "button", class: `link agent-link l-${a?.cli ?? ""}`, on: { click: () => showDetail("agent", code) } }, a ? cell(code, a.cli, { small: true }) : null, code);
};

// ---- tasks ----

const GROUPS = [["On hold", ["held"]], ["In progress", ["checking", "active", "offered"]], ["Waiting", ["queued"]], ["Finished, not merged yet", ["passed", "in review"]], ["Done", ["done"]], ["Cancelled", ["cancelled"]]];
const SHOWN = 60;
let everything = false;

function drawTasks() {
  const box = $("tasks");
  if (!box.firstChild) {
    box.append(el("div", { class: "tools" }, el("h1", {}, "Tasks"), button("From a GitHub issue", issue, { class: "quiet" })), el("p", { class: "none" }, "No tasks yet. Type below what you want done."),
      el("section", { class: "asks" }, el("h2"), el("div", { class: "rows" })),
      el("div", { class: "graph" }, svg("svg", { class: "arcs", "aria-hidden": "true" }), el("div", { class: "groups" })), el("p", { class: "legend" }, "Lines on the left: a full line is built on the other task, a dashed one waits for it."));
  }
  const groups = GROUPS.map(([title, states]) => {
    const over = states[0] === "done" || states[0] === "cancelled";
    const found = tasks().filter((t) => states.includes(t.status)).sort((a, b) => states.indexOf(a.status) - states.indexOf(b.status) || (over ? number(b) - number(a) : number(a) - number(b)));
    return { title, count: found.length, tasks: over && !everything ? found.slice(0, SHOWN) : found };
  }).filter((g) => g.count);
  const under = asks(), above = box.querySelector(".asks");
  box.querySelector(".none").hidden = groups.length + under.length > 0;
  above.hidden = !under.length;
  text(above.firstChild, `Prompts under way (${under.length})`);
  keyed(above.lastChild, under, (a) => a.id, askRow);
  const parent = box.querySelector(".groups");
  keyed(parent, groups.map((g) => g.title), (x) => x, (title) => el("section", {}, el("h2", {}), el("div", { class: "rows" })));
  groups.forEach((g, i) => {
    const section = parent.children[i];
    text(section.firstChild, `${g.title} (${g.count})`);
    keyed(section.lastChild, g.tasks, (t) => t.id, taskRow);
    const more = section.querySelector(".more");
    if (g.tasks.length < g.count && !more) section.append(button("Show all of them", () => { everything = true; drawTasks(); }, { class: "quiet more" }));
    if (g.tasks.length === g.count) more?.remove();
  });
  drawArcs();
}

function taskRow(t) {
  const a = now.agents[t.agent];
  return el("div", { class: "task-row", "data-id": t.id },
    el("button", { type: "button", class: "title", on: { click: () => showDetail("task", t.id) } }, el("b", {}, t.id), el("span", {}, t.text)),
    el("p", { class: "note" }, t.note), el("div", { class: "facts" }, sure(t), t.priority !== "normal" ? el("b", { class: "priority" }, t.priority) : null, t.question ? el("span", {}, "question") : null, t.agent ? (a ? who(t.agent) : el("span", {}, t.agent)) : null),
    el("span", { class: `state l-${t.look}` }, t.status));
}

function drawArcs() {
  const box = $("tasks"), arcs = box.querySelector(".arcs"), graph = box.querySelector(".graph");
  if (box.hidden) return;
  const from = graph.getBoundingClientRect().top, at = {}, lines = [];
  for (const row of graph.querySelectorAll(".task-row")) { const r = row.getBoundingClientRect(); at[row.dataset.id] = r.top - from + 17; }
  for (const t of tasks()) {
    if (t.over) continue;
    for (const [others, kind] of [[t.stack, "built"], [t.waits, "waits"]]) for (const o of others) if (at[o] !== undefined && at[t.id] !== undefined && !(kind === "waits" && t.stack.includes(o))) lines.push([at[t.id], at[o], kind]);
  }
  // A task that waits and is waited for has both ends of a line, a little apart.
  const starts = new Set(lines.map(([y]) => y)), ends = new Set(lines.map(([, z]) => z));
  for (const x of lines) { const both = [x[0], x[1]].map((y) => (starts.has(y) && ends.has(y) ? 5 : 0)); x[0] += both[0]; x[1] -= both[1]; }
  box.querySelector(".legend").hidden = !lines.length;
  graph.classList.toggle("linked", lines.length > 0);
  const drawn = JSON.stringify(lines);
  if (arcs.was === drawn) return;
  arcs.was = drawn;
  arcs.style.height = `${graph.offsetHeight}px`;
  arcs.replaceChildren(...lines.flatMap(([y, z, kind]) => {
    const deep = Math.min(26, 10 + Math.abs(z - y) / 14), way = Math.sign(z - y);
    return [svg("path", { class: kind, d: `M34 ${y}C${34 - deep * 1.3} ${y} ${34 - deep * 1.3} ${z - way * 2} 30 ${z}` }), svg("circle", { cx: 34, cy: y, r: 2.5 }), svg("path", { class: "cup", d: `M33 ${z - 5}Q38 ${z} 33 ${z + 5}` })];
  }));
}
new ResizeObserver(() => { if (now.page === "tasks" && $("tasks").firstChild) drawArcs(); }).observe($("tasks"));

function issue() {
  const field = el("input", { type: "number", min: 1, placeholder: "Number", inputmode: "numeric" });
  dialog("Task from a GitHub issue", el("div", {}, el("p", {}, "The pull request links back to it. If a stranger wrote it, you see the text first."), field), {
    yes: "Create the task", submit: async (close) => { if (field.value && await run(`/issue ${Number(field.value)}`)) close(); },
  });
}

// ---- files ----

function drawFiles() {
  const box = $("files"), { held, waiting } = now.files;
  if (!box.firstChild) box.append(el("div", { class: "tools" }, el("h1", {}, "Files")), el("p", { class: "none" }, "No files are locked. The first edit of a file locks it for that agent."), el("div", { class: "locks" }));
  box.querySelector(".none").hidden = held.length + waiting.length > 0;
  const rows = held.map((x) => ({ ...x, wait: waiting.filter((w) => w.paths.includes(x.path)).map((w) => w.agent) }));
  const free = waiting.filter((w) => !w.paths.some((p) => held.some((x) => x.path === p))).map((w) => ({ path: w.paths.join(", "), agent: null, wait: [w.agent] }));
  keyed(box.querySelector(".locks"), [...rows, ...free], (x) => x.path, (x) => el("div", { class: "lock" }, el("code", {}, x.path),
    x.agent ? el("div", { class: "facts" }, who(x.agent), el("button", { type: "button", class: "link", on: { click: () => showDetail("task", x.task) } }, x.task)) : el("div"),
    x.wait.length ? el("p", { class: "queue-for" }, x.wait.map((code) => el("span", {}, who(code), x.agent ? " waits for it" : " waits until you merge something"))) : null));
}

// ---- report, history, help, and whatever else the terminal shows ----

function reader(box, title, ...tools) {
  if (!box.firstChild) box.append(el("div", { class: "tools" }, el("h1", {}, title), tools), el("div", { class: "text" }));
  return box.querySelector(".text");
}

let due = 0;
async function fill(where, kind, fresh) {
  if (!fresh && Date.now() < due) return; // often enough for reading
  due = Date.now() + 700;
  const rows = await call("look", { kind, of: "" }).catch(() => null);
  if (rows) where.replaceChildren(...rows.map(line));
}

function write(kind) {
  const words = el("textarea", { rows: 4, placeholder: kind === "note" ? "For example: the API must stay on version 2" : "For example: we use SQLite, because it needs no server" });
  dialog(kind === "note" ? "A note for every agent" : "A decision and its reason", el("div", {}, words), { yes: "Save", submit: async (close) => { if (words.value.trim() && await run(`/${kind} ${words.value.trim()}`)) close(); } });
}

function drawReport(fresh) {
  fill(reader($("report"), "Report", button("Add a note", () => write("note"), { class: "quiet" }), button("Add a decision", () => write("decision"), { class: "quiet" }),
    button("Save the records", () => run("/save"), { class: "quiet", title: "Brings the records in the repository up to date now" })), "report", fresh);
}

function drawPanel(fresh) {
  const box = $("panel");
  if (fresh) box.replaceChildren();
  fill(reader(box, now.of || "Synapse", button("Close", () => go("agents"), { class: "quiet" })), "panel", fresh);
}

function drawHelp() {
  const box = $("help");
  if (box.firstChild) return;
  const rows = now.help.map((parts) => {
    const m = parts.length === 1 && /^ +(\S.*?) {2,}(.+)$/.exec(parts[0][0]);
    if (!m) return line(parts);
    const start = /^\/\w+/.exec(m[1])?.[0];
    return el("div", { class: "row" }, start ? el("button", { type: "button", class: "usage", title: "Put it in the prompt", on: { click: () => type(`${start} `) } }, m[1]) : el("code", { class: "usage" }, m[1]), el("span", {}, m[2]));
  });
  reader(box, "Help").append(...rows);
}

function type(words) {
  $("words").value = words;
  $("words").focus();
  $("words").dispatchEvent(new Event("input"));
}

let past = { what: null, before: 0 };

function drawHistory(fresh) {
  const box = $("history");
  if (!box.firstChild) {
    const field = el("input", { type: "search", id: "what", placeholder: "Task, agent or date", "aria-label": "Task, agent or date", autocomplete: "off", spellcheck: "false" });
    const form = el("form", { on: { submit: (event) => { event.preventDefault(); look(); } } }, field, el("button", { type: "submit", class: "quiet" }, "Show"));
    const look = () => (field.value.trim() ? run(`/history ${field.value.trim()}`) : go("history"));
    field.addEventListener("search", () => { if (!field.value) go("history"); });
    box.append(el("div", { class: "tools" }, el("h1", {}, "History"), form), el("div", { class: "older" }), el("div", { class: "text past" }));
  }
  if (!fresh) return;
  $("what").value = now.of;
  past = { what: now.of, before: 0 };
  box.querySelector(".past").replaceChildren();
  older(true);
}

async function older(first) {
  const { what, before } = past, box = $("history"), list = box.querySelector(".past");
  const got = await call("history", { what, before }).catch(() => ({ rows: [], more: 0 }));
  if (past.what !== what || past.before !== before) return;
  past.before = got.more;
  const height = box.scrollHeight, nodes = [];
  let day = "";
  for (const [date, at, parts] of got.rows) {
    if (date !== day) nodes.push(el("h2", {}, day = date));
    nodes.push(el("div", { class: "event" }, el("time", {}, at), el("span", {}, pieces(parts))));
  }
  if (!first && list.firstChild?.textContent === day) list.firstChild.remove(); // the same day goes on
  list.prepend(...(nodes.length || !first ? nodes : [el("p", { class: "none" }, what ? `Nothing about ${what} yet.` : "Nothing has happened yet.")]));
  box.querySelector(".older").replaceChildren(...(got.more ? [button("Show earlier", () => older(false), { class: "quiet" })] : []));
  box.scrollTop = first ? box.scrollHeight : box.scrollHeight - height + box.scrollTop;
}

// ---- settings ----

function drawSettings() {
  const box = $("settings");
  if (!box.firstChild) {
    box.append(el("div", { class: "tools" }, el("h1", {}, "Settings")), el("div", { class: "options" }), el("div", { class: "option" }, el("div", {}, el("h2", {}, "Claude Code, Codex, Antigravity and OpenCode"),
      el("p", {}, now.demo ? "The demo uses simulated agents, so there is nothing to connect." : "Connects the ones on this computer to this project, or repairs the connection.")),
    el("div", {}, button("Connect", () => answer(call("connect")), { class: "quiet", disabled: now.demo }))));
  }
  keyed(box.querySelector(".options"), now.settings, (s) => s.name, (s) => el("div", { class: "option" }, el("div", {}, el("h2", {}, s.name), el("p", {}, s.meaning)), s.choices.length ? choice(s) : s.several ? several(s) : s.entries ? shared(s) : written(s)));
}

const change = (name, value) => answer(call("configure", { name, value }));

function choice(s) {
  return el("div", { class: "segments", role: "radiogroup", "aria-label": s.name }, s.choices.map((c) => el("button", { type: "button", role: "radio", "aria-checked": String(c === s.value), on: { click: () => c !== s.value && change(s.name, c) } }, c)));
}

function several(s) {
  return el("div", { class: "segments", role: "group", "aria-label": s.name }, s.several.map(([name, on]) =>
    el("button", { type: "button", role: "checkbox", "aria-checked": String(on), on: { click: () => change(s.name, s.several.filter(([n, was]) => (n === name) !== was).map(([n]) => n).join(", ")) } }, name)));
}

function written(s) {
  const field = el("input", { type: "text", placeholder: "not set", "aria-label": s.name, autocomplete: "off", spellcheck: "false" }), save = el("button", { type: "submit", class: "strong", disabled: true }, "Save");
  field.value = s.value;
  field.addEventListener("input", () => { save.disabled = field.value.trim() === s.value; });
  return el("form", { on: { submit: (event) => { event.preventDefault(); change(s.name, field.value.trim()); } } }, field, save);
}

function shared(s) {
  const name = el("input", { type: "text", placeholder: "Name", "aria-label": "Name", autocomplete: "off", spellcheck: "false", class: "short" }), pattern = el("input", { type: "text", placeholder: "python bench*", "aria-label": "Command", autocomplete: "off", spellcheck: "false" });
  return el("div", {}, s.entries.map(([n, p]) => el("p", { class: "entry" }, el("b", {}, n), el("code", {}, p), button(`Remove ${n}`, () => change(s.name, `${n} off`), { icon: "close", small: true, class: "round" }))),
    el("form", { on: { submit: (event) => { event.preventDefault(); if (name.value.trim() && pattern.value.trim()) change(s.name, `${name.value.trim()} "${pattern.value.trim()}"`); } } }, name, pattern, el("button", { type: "submit", class: "strong" }, "Add")));
}
