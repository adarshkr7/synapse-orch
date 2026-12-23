// The right column: what needs you, and below it the activity, one agent or one task.

import { $, button, dialog, el, keyed, line, menu, pieces, text } from "./dom.js";
import { cell } from "./cell.js";
import { call } from "./bridge.js";
import { agentMenu, compact, rests } from "./field.js";
import { address, say } from "./prompt.js";
import { agents, go, now, number, run, tasks } from "./main.js";
import { sheath, sure } from "./steps.js";

const name = (code) => (now.agents[code] ? el("button", { type: "button", class: `link b l-${now.agents[code].cli}`, on: { click: () => showDetail("agent", code) } }, code) : el("b", {}, code));
const askLink = (id) => el("button", { type: "button", class: "link", on: { click: () => showDetail("ask", id) } }, id);
const taskLink = (id) => el("button", { type: "button", class: "link", on: { click: () => showDetail("task", id) } }, id);

// ---- what needs you ----

let allReady = false;

export function drawNeeds() {
  const waiting = agents().filter((a) => a.mood === "needs" && !Object.values(now.approvals).some((x) => x.agent === a.code && x.kind === "question"));
  const lost = agents().filter((a) => a.lost).map((a) => a.code);
  const ready = tasks().filter((t) => t.status === "in review").sort((a, b) => number(a) - number(b));
  const few = ready.length > 3 && !allReady ? ready.slice(0, 2) : ready;
  const things = [
    ...Object.values(now.approvals).map((x) => ({ key: `n${x.number}`, approval: x })),
    ...waiting.map((a) => ({ key: `w${a.code}`, window: { code: a.code, doing: a.doing } })),
    ...(lost.length ? [{ key: "lost", lost }] : []),
    ...together(few),
    ...(ready.length > 3 ? [{ key: "more", more: ready.length }] : []),
  ];
  const box = $("needs"), had = box.count ?? 0, urgent = Object.keys(now.approvals).length + waiting.length + (lost.length ? 1 : 0);
  box.hidden = !things.length;
  if (urgent > had) box.scrollTop = 0;
  box.count = urgent;
  if (!box.firstChild) box.append(el("h2"), el("div", { class: "things" }));
  text(box.firstChild, urgent ? (urgent === 1 ? "1 thing needs you" : `${urgent} things need you`) : ready.length === 1 ? "1 task is ready to merge" : `${ready.length} tasks are ready to merge`);
  const inside = box.contains(document.activeElement);
  keyed(box.lastChild, things, (x) => x.key, (x, old) => {
    const node = x.approval ? approval(x.approval) : x.lost ? stopped(x.lost) : x.merge ? merge(x.merge) : x.all ? mergeAll(x.all) : x.more ? el("article", {}, button(allReady ? "Show fewer" : `Show all ${x.more} that are ready to merge`, () => { allReady = !allReady; drawNeeds(); }, { class: "quiet" })) : inWindow(x.window);
    const before = old?.querySelector("textarea"), after = node.querySelector("textarea");
    if (before && after) after.value = before.value; // what you were typing stays
    return node;
  });
  if (inside && document.activeElement === document.body) $("words").focus(); // not on the next question, where Enter would answer it
}

function approval(x) {
  const who = x.agent ? name(x.agent) : null, link = x.task ? taskLink(x.task) : x.ask ? askLink(x.ask) : null;
  const about = link && x.kind !== "plan" ? el("p", { class: "about" }, "About ", link, ` ${x.about}`) : null;
  const heading = x.kind === "held" && x.task ? el("h3", {}, taskLink(x.task), ` ${x.title}`) : el("h3", {}, who, who ? ` ${x.title}` : x.title);
  const words = el("p", { class: "said" }, x.text);
  if (x.variable) { // no field for an answer: answers are recorded, and values must not be
    return el("article", {}, heading, words, about, el("div", { class: "buttons" }, button("Choose a value", () => go("environment", x.variable), { class: "strong" }), button("Go on without it", () => run(`/deny ${x.number}`), { class: "quiet" })));
  }
  if (x.kind === "question") {
    const reply = el("textarea", { rows: 2, placeholder: x.yes[0].toUpperCase() + x.yes.slice(1), "aria-label": `Your answer to ${x.agent}` });
    const send = () => (reply.value.trim() ? run(`/answer ${x.number} ${reply.value.trim()}`) : reply.focus());
    reply.addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) { event.preventDefault(); send(); } });
    return el("article", {}, heading, words, about, reply, el("div", { class: "buttons" }, button("Send answer", send, { class: "strong" }), button("No, go on without it", () => run(`/deny ${x.number}`), { class: "quiet" })));
  }
  const why = el("textarea", { rows: 2, placeholder: "Reason (optional)", "aria-label": "Reason" });
  const deny = () => run(`/deny ${x.number} ${why.value.trim()}`.trim());
  why.addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); deny(); } });
  const reason = el("div", { class: "reason", hidden: true }, why, el("div", { class: "buttons" }, button("Deny", deny, { class: "strong" }), button("Back", () => swap(false), { class: "quiet" })));
  const choices = el("div", { class: "choices" },
    el("button", { type: "button", class: "strong", on: { click: () => run(`/approve ${x.number}`) } }, "Approve", el("small", {}, x.yes)),
    el("button", { type: "button", class: "quiet", on: { click: () => swap(true) } }, "Deny", el("small", {}, x.no)));
  const swap = (open) => { reason.hidden = !open; choices.hidden = open; (open ? why : choices.firstChild).focus(); };
  return el("article", {}, heading, words, x.kind === "held" ? el("p", { class: "about" }, x.about) : about, choices, reason);
}

const inWindow = (x) => el("article", {}, el("h3", {}, name(x.code), " waits in its window"), el("p", { class: "said" }, x.doing), el("p", { class: "about" }, "Answer it there. Its terminal may be minimised."),
  el("div", { class: "buttons" }, button("Show its window", () => run(`/show ${x.code}`), { class: "strong" })));

// An agent lives in its terminal. Whoever closes that often does not know.
function stopped(codes) {
  const one = codes.length === 1, all = codes.length > 4 ? [...codes.slice(0, 3).map(name), `${codes.length - 3} more`] : codes.map(name);
  return el("article", {}, el("h3", {}, one ? "An agent stopped" : `${codes.length} agents stopped`),
    el("p", { class: "said" }, ...all.flatMap((x, i) => [i ? (i === all.length - 1 ? " and " : ", ") : "", x]), one ? " stopped, because its window was closed." : " stopped, because their windows were closed."),
    el("p", { class: "about" }, one ? "The terminal is the agent, so minimise it instead. Its conversation and its files are still there." : "The terminals are the agents, so minimise them instead. Their conversations and files are still there."),
    el("div", { class: "buttons" }, button(one ? "Open it again" : "Open them again", () => run(`/resume ${codes.join(" ")}`), { class: "strong" }), button(one ? "Leave it closed" : "Leave them closed", () => call("leave_closed", { agents: codes.join(" ") }), { class: "quiet" })));
}

// Tasks of the same prompt belong together: what is said about all of it is said once.
function together(ready) {
  const groups = new Map();
  for (const t of ready) groups.set(t.ask ?? t.id, [...(groups.get(t.ask ?? t.id) ?? []), t]);
  return [...groups].map(([id, all]) => (all.length > 1 ? { key: `g${id}`, all } : { key: `m${all[0].id}`, merge: all[0] }));
}

const upper = (words) => words && words[0].toUpperCase() + words.slice(1);

function merge(t, alone = true) {
  return el(alone ? "article" : "div", { class: "merge" }, el("h3", {}, taskLink(t.id), ` ${t.text}`), sure(t), alone && t.ask ? el("p", { class: "about" }, "Part of ", askLink(t.ask), t.whole ? `, ${t.whole}` : "") : t.whole && alone ? el("p", { class: "about" }, upper(t.whole)) : null,
    t.note ? el("p", { class: "about" }, t.note) : null, el("div", { class: "buttons" }, mergeButton(t, "strong"), button("Send back", () => sendBack(t.id), { class: "quiet" })));
}

function mergeAll(all) {
  const [{ ask, whole }] = all;
  return el("article", { class: "merge" }, el("h3", {}, askLink(ask), ` ${now.asks[ask]?.text ?? ""}`), whole ? el("p", { class: "about" }, upper(whole)) : null, all.map((t) => merge(t, false)));
}

function mergeButton(t, look) {
  if (t.link) return button("Open pull request", () => call("open_pull_request", { task: t.id }), { icon: "out", class: look });
  return el("div", { class: "command" }, el("code", { title: t.merge }, t.merge), button("Copy", () => navigator.clipboard.writeText(t.merge).then(() => say("Copied. Run it in your own checkout."), () => say("It could not be copied.", true)), { icon: "copy", small: true, class: "round" }));
}

function sendBack(id) {
  const words = el("textarea", { rows: 4, placeholder: "What should be different?" });
  dialog(`Send ${id} back`, el("div", {}, el("p", {}, "It goes back to its agent, with your comments."), words), { yes: "Send back", submit: async (close) => { if (await run(`/retry ${id} ${words.value.trim()}`.trim())) close(); } });
}

// ---- replies ----

const closed = new Set(); // the ones you have read

export function drawReplies() {
  const box = $("replies"), open = new Map();
  for (const r of now.replies) if (!closed.has(`${now.root} ${r.id}`)) open.set(r.to, [...(open.get(r.to) ?? []), r]);
  box.hidden = !open.size;
  if (!box.firstChild) box.append(el("div", { class: "things" }));
  keyed(box.firstChild, [...open.entries()].reverse(), ([to]) => to, ([, found]) => {
    const close = button("Close", () => { found.forEach((r) => closed.add(`${now.root} ${r.id}`)); drawReplies(); $("words").focus(); }, { icon: "close", small: true, class: "round" });
    const [first] = found, one = found.length === 1;
    return el("article", { class: "reply" }, close, el("button", { type: "button", class: "asked", on: { click: () => showDetail("task", first.id) } }, first.question),
      found.map((r) => el("div", {}, el("h3", {}, name(r.agent), one ? " replies" : "", el("time", {}, r.at)), el("p", { class: "said" }, r.text))));
  });
}

// ---- activity ----

const KEPT = 400;
let kept = []; // the lines as they came, for when the view changes

// In the compact view, news of these kinds becomes one line for each minute. Everything else always keeps a line of its own.
const TOGETHER = {
  "task.created": "tasks from you", "task.offered": "agents got a task", "task.accepted": "agents started a task", "task.progress": "notes on progress",
  "task.checking": "agents finished, their work is being checked", "task.passed": "tasks passed all checks", "task.in_review": "tasks are ready for you to merge", "task.done": "tasks are done",
  "task.returned": "tasks went back to their agents", "lock.waiting": "agents wait for files", "agent.opening": "agents are being opened", "agent.joined": "agents joined", "agent.reopened": "agents are back",
};
const latest = new Map(); // kind -> its newest line

function lineOf([at, parts, kind], quietly) {
  const words = compact() && TOGETHER[kind], same = words && latest.get(kind);
  if (same && same.at === at) {
    if (!same.list) {
      same.count = 1;
      same.list = el("div", { class: "single" }, el("p", {}, pieces(same.parts)));
      same.node.lastChild.replaceWith(el("details", {}, same.title = el("summary"), same.list));
    }
    same.list.append(el("p", {}, pieces(parts)));
    if (same.list.children.length > KEPT) same.list.firstChild.remove();
    text(same.title, `${++same.count} ${words}`);
    return null;
  }
  const node = el("li", { class: quietly ? null : "new" }, el("time", {}, at), el("span", {}, pieces(parts)));
  if (words) latest.set(kind, { at, node, parts });
  return node;
}

addEventListener("layout", () => { const lines = kept; resetActivity(lines); });

export function resetActivity(lines) {
  kept = [];
  latest.clear();
  $("activity").replaceChildren(el("div", { class: "head" }, el("h2", {}, "Activity"), button("History", () => go("history"), { class: "quiet small" })), el("ol", { class: "lines", tabindex: 0, "aria-label": "Activity" }),
    button("Newest", () => bottom(), { icon: "down", class: "newest small", hidden: true }));
  const list = $("activity").querySelector("ol");
  let top = 0, size = "";
  const measured = () => `${list.clientWidth} ${list.clientHeight} ${list.scrollHeight}`;
  list.addEventListener("scroll", () => {
    if (list.scrollHeight - list.scrollTop - list.clientHeight < 60) { following = true; $("activity").querySelector(".newest").hidden = true; }
    else if (list.scrollTop < top && size === measured()) following = false; // you scrolled up, and it was not just a new layout
    top = list.scrollTop;
    size = measured();
  });
  new ResizeObserver(() => { if (following) bottom(); }).observe(list); // something that needs you takes some of its room
  addLines(lines, true);
}

let following = true; // the newest line stays in view

function bottom() {
  const list = $("activity").querySelector("ol");
  following = true;
  list.scrollTop = list.scrollHeight;
}

export function addLines(lines, quietly = false) {
  const list = $("activity").querySelector("ol");
  list.querySelector(".none")?.remove();
  kept = [...kept, ...lines].slice(-KEPT);
  list.append(...lines.map((x) => lineOf(x, quietly)).filter(Boolean));
  while (list.children.length > KEPT) list.firstChild.remove();
  if (!list.children.length) list.append(el("li", { class: "none" }, "Everything that happens appears here."));
  if (following || quietly) bottom();
  else $("activity").querySelector(".newest").hidden = false;
}

export const scrollSide = (way) => {
  const list = $("detail").hidden ? $("activity").querySelector("ol") : $("detail").querySelector(".body");
  list?.scrollBy({ top: way * list.clientHeight * 0.85, behavior: "auto" });
};

// ---- one agent, one task or one prompt ----

let shown = { kind: "", of: "" }, asked = 0;

export function showDetail(kind, of = "") {
  shown = { kind, of };
  const box = $("detail");
  box.hidden = !kind;
  $("activity").hidden = Boolean(kind);
  box.replaceChildren();
  box.was = "";
  if (!kind) return following && bottom();
  drawDetail(null);
}

export async function drawDetail(change) {
  const { kind, of } = shown, box = $("detail");
  if (!kind || (change && !change.agents && !change.tasks && !change.asks && !change.files && !change.approvals)) return;
  const thing = { agent: now.agents, task: now.tasks, ask: now.asks }[kind][of];
  if (kind === "agent" && !thing) return showDetail(""); // it was removed
  const mine = ++asked, words = JSON.stringify([thing, kind === "task" ? now.order : 0]);
  const rows = await call("look", { kind, of }).catch(() => null);
  if (mine !== asked || shown.of !== of) return;
  if (!rows) return showDetail("");
  if (box.was !== words || !box.firstChild) {
    const open = box.contains(document.activeElement) && document.activeElement.matches("select, input, textarea");
    if (!open || !box.firstChild) {
      box.was = words;
      box.replaceChildren(...(kind === "agent" ? agentHead(thing) : kind === "ask" ? askHead(of, thing) : taskHead(of, thing)), el("div", { class: "body", tabindex: 0 }));
    }
  }
  const body = box.lastChild, at = body.scrollTop;
  body.replaceChildren(...rows.slice(kind === "task" ? 0 : 1).map(line));
  body.scrollTop = at;
}

const closeButton = () => button("Back to the activity", () => showDetail(""), { icon: "close", small: true, class: "round" });

function agentHead(a) {
  const picture = cell(a.code, a.cli);
  picture.dataset.mood = a.mood;
  picture.classList.toggle("paused", a.paused);
  const more = button("More", () => menu(more, agentMenu(a.code)), { class: "quiet small", "aria-haspopup": "menu" }), rest = rests(a);
  return [
    el("div", { class: "head agent-head", "data-mood": a.mood, "data-cli": a.cli }, picture, el("div", {}, el("h2", {}, a.digits), el("p", {}, a.name), el("p", { class: "soft" }, a.model && a.model !== a.name.split("-").at(-1) ? `${a.cli_name}, ${a.model}` : a.cli_name)), closeButton()),
    el("div", { class: "buttons" }, button("Give it a task", () => address(a.code), { class: "strong small" }), a.window ? button("Show its window", () => run(`/show ${a.code}`), { class: "quiet small" }) : null,
      rest ? button("Resume", () => run(`/resume ${a.code}`), { class: "quiet small" }) : button("Pause", () => run(`/pause ${a.code}`), { class: "quiet small" }),
      a.status !== "stopped" ? button("Stop", () => run(`/stop ${a.code}`), { class: "quiet small" }) : null, more),
    a.levels.length ? el("div", { class: "picks" }, pick("Effort, from its next task", [["default", "As its CLI is set"], ...a.levels.map((x) => [x, x])], (level) => `/effort ${a.code} ${level}`, a.chosen || "default")) : null,
  ].filter(Boolean);
}

function pick(label, items, choose, chosen = "") {
  const list = el("select", {}, items.map(([value, words]) => el("option", { value }, words)));
  list.value = chosen;
  list.addEventListener("change", async () => { const value = list.value; list.blur(); if (value) await run(choose(value)); $("detail").was = ""; drawDetail(null); });
  return el("label", {}, label, list);
}

const priority = (id, x) => pick("Priority", ["low", "normal", "high", "urgent"].map((p) => [p, p]), (level) => `/priority ${id} ${level}`, x.priority);
const past = (id) => button("History", () => go("history", id), { class: "quiet small" });

function askHead(id, a) {
  const head = el("div", { class: "head" }, el("h2", {}, `Prompt ${id.slice(1)}`), closeButton());
  if (!a) return [head, el("div", { class: "buttons" }, past(id))];
  return [head, sheath(a.steps, true), el("div", { class: "buttons" }, past(id), button("Cancel prompt", () => run(`/cancel ${id}`), { class: "quiet small risky" })), el("div", { class: "picks" }, priority(id, a))];
}

function taskHead(id, t) {
  const head = el("div", { class: "head" }, el("h2", {}, `${t?.job ? "Job" : "Task"} ${id.slice(1)}`), closeButton());
  if (!t || t.over) return [head, el("div", { class: "buttons" }, past(id))];
  if (t.job) return [head, el("div", { class: "buttons" }, past(id), button("Leave this step out", () => run(`/cancel ${id}`), { class: "quiet small risky" }))];
  const others = tasks().filter((o) => !o.over && o.id !== id && !o.question).sort((a, b) => number(a) - number(b));
  const finished = t.status === "in review" || t.status === "passed", early = t.status === "queued" || t.status === "held";
  return [head,
    t.status === "in review" ? el("div", { class: "buttons" }, mergeButton(t, "strong small")) : null,
    el("div", { class: "buttons" },
      t.status === "held" || finished ? button(t.status === "held" ? "Try again" : "Send back", () => sendBack(id), { class: "quiet small" }) : null,
      finished ? button("Check again", () => run(`/check ${id}`), { class: "quiet small" }) : null,
      past(id),
      button("Cancel task", () => run(`/cancel ${id}`), { class: "quiet small risky" })),
    t.question ? null : el("div", { class: "picks" },
      pick("Agent", [["", t.agent ?? "Best agent"], ...agents().filter((a) => a.code !== t.agent).map((a) => [a.code, a.code])], (code) => `/assign ${id} ${code}`),
      priority(id, t),
      early && others.length ? pick("Wait for", [["", t.waits.length ? t.waits.join(", ") : "nothing"], ...others.filter((o) => !t.waits.includes(o.id)).map((o) => [o.id, `${o.id} ${o.text.slice(0, 40)}`])], (on) => `/deps ${id} ${on}`) : null),
  ].filter(Boolean);
}
