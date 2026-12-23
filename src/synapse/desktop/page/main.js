// Keeps what the app has told us, and shows the page you are on.

import { $, button, dialog, el, icon, keyed, menu, text, whenFollowed } from "./dom.js";
import { call, listen } from "./bridge.js";
import { forget, leaveEnvironment, refresh } from "./environment.js";
import { drawField, light } from "./field.js";
import { addLines, drawDetail, drawNeeds, drawReplies, resetActivity, showDetail } from "./side.js";
import { drawPage, PAGES } from "./pages.js";
import { drawPrompt, say } from "./prompt.js";
import { showScreen } from "./start.js";

// Everything about the open project. Only this file changes it.
export const now = { agents: {}, tasks: {}, asks: {}, approvals: {}, order: [], replies: [], facts: {}, files: { held: [], waiting: [] }, settings: [], page: "agents", of: "", clis: [], help: [] };

export const agents = () => now.order.map((code) => now.agents[code]).filter(Boolean);
export const tasks = () => Object.values(now.tasks).filter((t) => !t.job); // jobs are part of the steps of a prompt
export const asks = () => Object.values(now.asks).sort((a, b) => b.yours - a.yours || number(b) - number(a));
export const number = (task) => Number(task.id.slice(1));

// ---- news from the app ----

function hear(message) {
  if (message.screen) {
    const open = message.screen.name === "project";
    $("project").hidden = !open;
    $("start").hidden = open;
    if (!open) {
      leaveEnvironment();
      document.querySelectorAll("dialog").forEach((d) => d.remove());
      showScreen(message.screen);
    }
  }
  if (message.all) {
    const { lines, ...all } = message.all;
    Object.assign(now, { agents: {}, tasks: {}, asks: {}, approvals: {}, order: [] }, all);
    $("start").hidden = true;
    $("project").hidden = false;
    text($("where").querySelector("span"), now.project);
    $("where").title = `${now.root}\nChoose another project`;
    resetActivity(lines);
    draw(null);
    if (document.activeElement === document.body) $("words").focus();
  }
  if (message.change) {
    const { agents, tasks, asks, approvals, lines, moments, ...rest } = message.change;
    for (const [name, part] of Object.entries({ agents, tasks, asks, approvals })) {
      for (const [key, value] of Object.entries(part ?? {})) value === null ? delete now[name][key] : (now[name][key] = value);
    }
    Object.assign(now, rest);
    if (lines) addLines(lines);
    draw(message.change);
    for (const moment of moments ?? []) light(moment.agent);
  }
}

// Draw what is on the screen and may have changed. ``change`` is null when everything is new.
function draw(change) {
  const any = (...names) => !change || names.some((name) => name in change);
  document.body.classList.toggle("lost", Boolean(now.trouble));
  $("trouble").hidden = !now.trouble && !now.facts.shutting;
  text($("trouble"), now.trouble || (now.facts.shutting ? "Synapse is shutting down. It saves the work of every agent first." : ""));
  if (any("facts", "agents", "files")) drawTabs();
  if (any("approvals", "agents", "tasks", "order")) drawNeeds();
  if (any("replies", "agents")) drawReplies();
  if (now.page === "agents" ? any("agents", "order", "facts", "tasks", "asks") : false) drawField();
  if (now.page !== "agents") drawPage(change);
  drawDetail(change);
  if (any("agents", "order")) drawPrompt();
}

function drawTabs() {
  const f = now.facts, open = (f.progress ?? 0) + (f.waiting ?? 0) + (f.held ?? 0) + (f.merge ?? 0);
  const counts = { agents: now.order.length, tasks: open, files: now.files.held.length };
  keyed($("tabs"), Object.entries(PAGES).filter(([, p]) => p.tab).map(([name, p]) => [name, p.tab, counts[name] || 0, name === now.page]), ([name]) => name, ([name, label, count, here]) =>
    el("button", { type: "button", class: "tab", "aria-current": here ? "page" : null, on: { click: () => go(name) } }, label, count ? el("span", { class: "count" }, String(count)) : null));
}

export function go(page, of = "") {
  if (page === "needs") return $("needs").hidden ? say("Nothing is waiting for you.") : $("needs").querySelector("textarea, button")?.focus();
  forget();
  now.page = page;
  now.of = of;
  for (const section of $("page").children) section.hidden = section.id !== page;
  drawTabs();
  page === "agents" ? drawField() : drawPage(null);
}

// Show what a command wants to show. Agents and tasks open beside the page.
export function view({ name, of }) {
  ["agent", "task", "ask"].includes(name) ? showDetail(name, of) : go(name, of);
}
whenFollowed((kind, of) => showDetail(kind, of));

// ---- commands: typed or clicked, they all go this way ----

const YES = { remove: "Remove it", cancel: "Cancel it", shutdown: "Shut down" };

export async function answer(work, line = "") {
  let reply;
  try {
    reply = await work;
  } catch (problem) {
    say(problem.message, true);
    return false;
  }
  if (reply.view) view(reply.view);
  if (reply.action === "clear") resetActivity([]);
  if (reply.confirm) ask(reply, line);
  else say(reply.said ?? "");
  return reply;
}

export async function run(line) {
  const reply = await answer(call("run", { line }), line);
  if (line.startsWith("/env ")) refresh();
  return reply;
}

// The same question as in the terminal. "y" and "n" work here too.
function ask(reply, line) {
  const words = (reply.said ?? []).flat().map(([w]) => w).join("");
  let settled = false;
  const settle = (yes) => {
    if (settled) return;
    settled = true;
    answer(call("confirm", { number: reply.confirm, yes }));
  };
  const { box, close } = dialog("Are you sure?", el("p", {}, words), {
    yes: YES[/^\/(\w+)/.exec(line)?.[1]] ?? "Yes", no: "No, leave it", risky: true,
    submit: (close) => { settle(true); close(); },
  }, "ask");
  box.addEventListener("close", () => settle(false));
  box.addEventListener("keydown", (event) => {
    if (event.key.toLowerCase() === "y") { settle(true); close(); }
    if (event.key.toLowerCase() === "n") close();
  });
}

// ---- the top of the window ----

function drawTools() {
  const choices = { system: "Same as the system", light: "Light", dark: "Dark" }, tones = { graphite: "Graphite", petrol: "Petrol", midnight: "Midnight" };
  const root = document.documentElement, options = (all, used, run) => Object.entries(all).map(([name, label]) => ({ label, note: name === used ? "in use" : "", run: () => run(name) }));
  const look = button("Look", () => menu(look, [...options(choices, root.dataset.choice, choose), "-", ...options(tones, root.dataset.tone, tint), "-", ...options({ glass: "Glass", solid: "Solid" }, root.dataset.surface, cover)]), { icon: "light", small: true, class: "round", "aria-haspopup": "menu" });
  const choose = (name) => {
    dispatchEvent(new CustomEvent("choose-theme", { detail: name }));
    call("theme", { name }).catch(() => {});
  };
  const tint = (name) => {
    root.dataset.tone = name;
    call("tone", { name }).catch(() => {});
  };
  const cover = (name) => {
    root.dataset.surface = name;
    call("surface", { name }).catch(() => {});
  };
  addEventListener("themed", () => {
    const choice = root.dataset.choice;
    if (choice === "system") call("theme", { name: choice }).catch(() => {}); // the title bar follows too
  });
  $("tools").append(look, button("Settings", () => go("settings"), { icon: "settings", small: true, class: "round" }), button("Help", () => go("help"), { icon: "help", small: true, class: "round" }));
  $("where").append(icon("down"));
  $("where").addEventListener("click", () => menu($("where"), [
    { label: "Choose another project", note: "The agents here go on working", run: () => call("leave_project") },
    { label: "Close this window", note: "The agents go on working", run: () => run("/quit") },
    "-",
    { label: "Shut down Synapse", note: "Stops every agent and saves their work", risky: true, run: () => run("/shutdown") },
  ]));
}

// ---- keys ----

addEventListener("keydown", (event) => {
  if (event.defaultPrevented || $("project").hidden || document.querySelector("dialog[open]")) return;
  const typing = event.target.closest?.("input, textarea, select");
  if (event.key === "Escape") {
    if (!$("detail").hidden) showDetail("");
    else if (now.page !== "agents") go("agents");
    $("words").focus();
  } else if (!typing && event.key.length === 1 && event.key !== " " && !event.ctrlKey && !event.altKey && !event.metaKey) $("words").focus(); // just start typing
});

// Nothing may be dropped here: a dropped link or file would open in place of the page.
for (const name of ["dragover", "drop"]) addEventListener(name, (event) => event.preventDefault());

drawTools();
call("about").then((found) => Object.assign(now, found)).catch(() => {}).then(() => listen(hear));
