// The prompt: always there, with completion, earlier prompts, and a sign of who will get the task.

import { $, el, icon, line, menu } from "./dom.js";
import { cell } from "./cell.js";
import { call } from "./bridge.js";
import { agents, now, run } from "./main.js";
import { scrollSide } from "./side.js";

const words = el("textarea", { id: "words", rows: 1, placeholder: "Type what you want done, @agent to choose who, / for commands", "aria-label": "Prompt", autocomplete: "off", spellcheck: "false",
  role: "combobox", "aria-expanded": "false", "aria-controls": "hints", "aria-autocomplete": "list" });
const to = el("button", { type: "button", id: "to", "aria-haspopup": "menu", on: { click: () => choose() } });
const hints = el("div", { id: "hints", role: "listbox", "aria-label": "Suggestions", hidden: true });
const said = el("div", { id: "said", role: "status", title: "Click to close", hidden: true, on: { click: () => { if (getSelection().isCollapsed) said.hidden = true; } } }); // you may want to copy from it
const send = el("button", { type: "button", id: "send", class: "strong", on: { click: () => submit() } }, icon("send"), "Send");
$("prompt").append(said, hints, el("div", { class: "box" }, to, words, send));

// ---- what Synapse says back ----

let fading = 0;

export function say(reply, wrong = false) {
  clearTimeout(fading);
  const lines = typeof reply === "string" ? (reply ? [[[reply, wrong ? "stop" : ""]]] : []) : reply;
  said.hidden = !lines.length;
  said.replaceChildren(el("div", {}, lines.map(line)));
  if (lines.length) fading = setTimeout(() => { said.hidden = true; }, 6000 + 60 * said.textContent.length);
}

// ---- who gets it ----

const addressed = () => /^@(\S+)(?=\s|$)/.exec(words.value)?.[1].toLowerCase();

export function drawPrompt() {
  const who = addressed(), a = who && agents().find((x) => x.code === who || x.digits === who), command = words.value.startsWith("/");
  const label = command ? "Command" : who === "all" ? "Everyone" : a ? a.digits : "Best agent", was = JSON.stringify([label, a?.code]);
  if (to.was === was) return;
  to.was = was;
  to.replaceChildren(...[a ? cell(a.code, a.cli, { small: true }) : null, el("span", {}, label), icon("down")].filter(Boolean));
  to.title = a ? `Only ${a.code} gets this` : command ? "This is a command" : who === "all" ? "Every agent answers. Nobody edits files." : "Synapse picks the agent that fits best";
}

function choose() {
  menu(to, [
    { label: "Best agent", note: "Synapse picks who fits best", run: () => address("") },
    ...agents().map((a) => ({ label: a.code, note: a.status, sign: cell(a.code, a.cli, { small: true }), run: () => address(a.code) })),
    now.order.length ? "-" : null,
    now.order.length ? { label: "Everyone", note: "A question. Nobody edits files.", run: () => address("all") } : null,
  ]);
}

export function address(code) {
  const rest = words.value.startsWith("/") ? "" : words.value.replace(/^@\S*\s*/, "");
  put(code ? `@${code} ${rest}` : rest);
  words.focus();
}

// ---- typing ----

const earlier = [];
let at = 0, found = [], chosen = -1, asked = 0, looking = false;

function put(value) {
  words.value = value;
  words.setSelectionRange(value.length, value.length);
  changed();
}

function changed() {
  words.style.height = "auto";
  words.classList.toggle("long", words.scrollHeight > 172);
  words.style.height = `${Math.min(words.scrollHeight, 172)}px`;
  drawPrompt();
  suggest();
}

async function suggest() {
  const value = words.value, mine = ++asked;
  if (looking || !/^[/@]/.test(value) || value.includes("\n")) return show([]);
  const got = await call("suggest", { line: value }).catch(() => []);
  if (mine === asked && words.value === value) show(got.length === 1 && got[0][0].trim() === value.trim() ? [] : got);
}

function show(list) {
  found = list;
  chosen = -1;
  hints.hidden = !list.length;
  words.setAttribute("aria-expanded", String(Boolean(list.length)));
  hints.replaceChildren(...list.map(([value, note], i) => el("div", { role: "option", id: `hint-${i}`, on: { pointerdown: (event) => { event.preventDefault(); take(i); } } },
    el("b", {}, value.trim().split(" ").at(-1)), el("span", {}, note))));
  mark();
}

function mark() {
  [...hints.children].forEach((node, i) => { node.setAttribute("aria-selected", String(i === chosen)); node.classList.toggle("next", i === Math.max(chosen, 0)); });
  hints.children[Math.max(chosen, 0)]?.scrollIntoView({ block: "nearest" });
  chosen >= 0 ? words.setAttribute("aria-activedescendant", `hint-${chosen}`) : words.removeAttribute("aria-activedescendant");
}

function take(i) {
  put(found[i][0]);
  words.focus();
}

function submit() {
  const value = words.value.trim();
  if (!value) return words.focus();
  if (earlier.at(-1) !== value) earlier.push(value);
  at = earlier.length;
  looking = false;
  put("");
  words.focus();
  run(value);
}

words.addEventListener("input", () => { looking = false; at = earlier.length; changed(); });
words.addEventListener("blur", () => show([]));
words.addEventListener("focus", () => suggest());
words.addEventListener("keydown", (event) => {
  if (event.isComposing || event.keyCode === 229) return; // 229: the Enter that ends an input method, which Safari reports late
  const { key } = event, open = !hints.hidden, before = words.value.slice(0, words.selectionStart), after = words.value.slice(words.selectionEnd);
  const done = () => { event.preventDefault(); event.stopPropagation(); };
  if (key === "Enter" && !event.shiftKey && !event.ctrlKey) { done(); open && chosen >= 0 ? take(chosen) : submit(); }
  else if (event.ctrlKey && key.toLowerCase() === "j") { done(); words.setRangeText("\n", words.selectionStart, words.selectionEnd, "end"); changed(); }
  else if (key === "Tab" && !event.shiftKey && open) { done(); take(Math.max(chosen, 0)); }
  else if (key === "Escape" && (open || words.value)) { done(); open ? show([]) : put(""); }
  else if (key === "PageUp" || key === "PageDown") { done(); scrollSide(key === "PageUp" ? -1 : 1); }
  else if (key === "ArrowUp" && open) { done(); chosen = (Math.max(chosen, 0) - 1 + found.length) % found.length; mark(); }
  else if (key === "ArrowDown" && open) { done(); chosen = (chosen + 1) % found.length; mark(); }
  else if ((key === "ArrowUp" && !before.includes("\n") && at > 0) || (key === "ArrowDown" && !after.includes("\n") && at < earlier.length)) {
    done();
    at += key === "ArrowUp" ? -1 : 1;
    looking = true; // earlier prompts must not open the suggestions, which need the same keys
    put(earlier[at] ?? "");
  }
});

drawPrompt();
