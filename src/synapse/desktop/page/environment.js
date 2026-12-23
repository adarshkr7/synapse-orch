// The project's .env files, and what agents get of them.
// A value is in this page only after you asked for that one, and never for long: see "values in the page".

import { $, button, dialog, el, icon, keyed, text } from "./dom.js";
import { call } from "./bridge.js";
import { now } from "./main.js";
import { say } from "./prompt.js";

const GIVES = [["nothing", "Nothing"], ["test", "Test value"], ["real", "Real value"]];
const NAMES = { real: "real value", test: "test value" };

let files = []; // names and choices, as the app sends them
let asked = 0, left = 0, wanted = "";

// ---- values in the page ----

const DOTS = "••••••••"; // always eight, so that they do not tell how long it is
const LONGEST = 60_000; // on the screen, and also in a window that you do not see

const places = new Set(); // every place with a value in it: { until, empty }
let ticking = 0, unseen = document.hidden ? Date.now() : 0;

function hold(empty) {
  const place = { until: Date.now() + LONGEST, empty };
  places.add(place);
  ticking ||= setInterval(tick, 500);
  return place;
}

function release(place) {
  if (places.delete(place)) place.empty();
  if (!places.size) ticking = clearInterval(ticking) ?? 0;
}

function tick() {
  const at = Date.now(); // the time of day, so that it also counts while the computer sleeps
  for (const place of [...places]) if (at >= place.until || (unseen && at - unseen >= LONGEST)) release(place);
}

document.addEventListener("visibilitychange", () => {
  tick();
  unseen = document.hidden ? unseen || Date.now() : 0;
});

// You left the page: nothing stays, and an answer that is still on its way is not shown.
export function forget() {
  left++;
  for (const place of [...places]) release(place);
}

// You left the project: its names go as well.
export function leaveEnvironment() {
  forget();
  asked++;
  files = [];
  $("environment").replaceChildren();
}

const read = (v, which) => call("env_value", { file: v.file, name: v.name, which });

// ---- the page ----

export function drawEnvironment(fresh) {
  const box = $("environment");
  if (!box.firstChild) {
    box.append(el("div", { class: "tools" }, el("h1", {}, "Environment")), el("p", { class: "intro" }, "Agents can read whatever you give them, and so can their AI provider."),
      el("p", { class: "wrong", role: "alert", hidden: true }), el("div", { class: "env-files" }));
  }
  if (fresh) [wanted, now.of] = [now.of, ""];
  refresh();
}

export async function refresh() {
  if (now.page !== "environment" || $("project").hidden) return;
  const mine = ++asked, wrong = $("environment").querySelector(".wrong");
  let found;
  try {
    found = await call("env");
  } catch (problem) {
    if (mine === asked) { text(wrong, problem.message); wrong.hidden = false; }
    return;
  }
  if (mine !== asked || now.page !== "environment") return;
  wrong.hidden = true;
  const inGit = new Set(found.filter((f) => f.tracked).map((f) => f.file));
  files = found.filter((f) => f.tracked || !inGit.has(f.file)); // never twice, and never with buttons that change a file in git
  draw();
  if (wanted) find();
}
addEventListener("focus", refresh); // you may have changed the file in your editor

function draw() {
  const list = $("environment").querySelector(".env-files"), here = document.activeElement?.dataset?.at;
  const asking = Object.fromEntries(Object.values(now.approvals).filter((x) => x.variable).map((x) => [x.variable, x.agent]));
  keyed(list, files.map(({ file, tracked }) => ({ file, tracked })), (f) => `${f.tracked} ${f.file}`, ({ file, tracked }) => el("section", {},
    el("div", { class: "env-head" }, el("h2", {}, el("code", {}, file)), tracked ? null : button("Add a variable", () => add(file), { icon: "plus", class: "quiet", "data-at": `${file} add` })),
    el("p", { class: "notice" }), el("p", { class: "none" }), el("div", { class: "variables" }), el("div", { class: "missing" })));
  files.forEach((f, i) => {
    const [, notice, none, rows, missing] = list.children[i].children;
    text(notice, f.tracked ? "This file is in git, so everybody with the repository sees all of it, and so do agents. It cannot be changed here."
      : f.exists && !f.ignored ? "git does not ignore this file, so it could be committed by accident. Add it to .gitignore." : "");
    text(none, f.variables.length ? "" : f.exists ? "Nothing in it yet." : "There is no such file yet. It is created when you add a variable.");
    keyed(rows, f.variables.map((v) => ({ ...v, file: f.file, tracked: f.tracked, by: asking[v.name] ?? "" })), (v) => v.name, variable);
    const open = f.missing.filter((name) => !f.variables.some((v) => v.name === name)); // one with only a test value is in the list already
    keyed(missing, open.length ? [open] : [], () => "", (names) => el("div", {}, el("p", {}, "The example file names these too, but no .env file sets them:"),
      el("div", { class: "buttons" }, names.map((name) => button(name, () => add(f.file, name), { icon: "plus", class: "quiet", title: `Add ${name}`, "data-at": `${f.file} missing ${name}` })))));
  });
  if (here && !document.activeElement?.dataset?.at) [...list.querySelectorAll("[data-at]")].find((x) => x.dataset.at === here)?.focus({ preventScroll: true });
}

// An agent asked for this one.
function find() {
  const name = wanted, row = [...$("environment").querySelectorAll(".variable")].find((x) => x.dataset.name === name && x.querySelector(".segments"));
  wanted = "";
  if (!row) return add("", name);
  row.scrollIntoView({ block: "center" });
  row.querySelector(".segments button").focus({ preventScroll: true });
}

function variable(v) {
  const at = (what) => `${v.file} ${v.name} ${what}`;
  const name = el("div", { class: "called" }, el("code", {}, v.name), v.by && v.give === "nothing" ? el("span", { class: "badge" }, `${v.by} asks for it`) : null);
  if (v.tracked) return el("div", { class: "variable", "data-name": v.name }, name);
  return el("div", { class: "variable", "data-name": v.name }, name,
    el("div", { class: "gives" }, el("span", {}, "Agents get"), el("div", { class: "segments", role: "radiogroup", "aria-label": `What agents get of ${v.name}` },
      GIVES.map(([how, label]) => el("button", { type: "button", role: "radio", "aria-checked": String(v.give === how), "data-at": at(how), on: { click: () => v.give !== how && give(v, how) } }, label)))),
    button(`Delete ${v.name}`, () => remove(v), { icon: "delete", small: true, class: "round", "data-at": at("delete") }),
    el("div", { class: "values" }, value(v, "real", at), v.test ? value(v, "test", at) : null));
}

function value(v, which, at) {
  const has = which === "test" || (v.set && !v.empty), words = el("code", {}, has ? DOTS : v.set ? "empty" : "not in your file");
  const box = el("div", { class: has ? "value" : "value nothing" }, el("span", {}, which === "real" ? "Real value" : "Test value"), words);
  let place = null, asking = false;
  const sign = (open) => {
    const label = `${open ? "Hide" : "Show"} the ${NAMES[which]} of ${v.name}`;
    eye.replaceChildren(icon(open ? "hide" : "show"));
    eye.title = label;
    eye.setAttribute("aria-label", label);
    box.classList.toggle("open", open);
  };
  const eye = button("Show", async () => {
    if (place) return release(place);
    if (asking) return;
    const visit = left;
    asking = true;
    try {
      const found = await read(v, which);
      if (visit !== left || !words.isConnected) return;
      place = hold(() => { place = null; words.textContent = DOTS; sign(false); });
      words.textContent = found;
      sign(true);
    } catch (problem) {
      say(problem.message, true);
    } finally {
      asking = false;
    }
  }, { icon: "show", small: true, class: "round", "data-at": at(`show ${which}`) });
  sign(false);
  if (has) box.append(eye);
  box.append(button(`Change the ${NAMES[which]} of ${v.name}`, () => enter(v, which), { icon: "edit", small: true, class: "round", "data-at": at(`edit ${which}`) }));
  return box;
}

// ---- changing something ----

// Several requests, one after the other. Says what happened, or shows in ``wrong`` why it did not.
async function send(steps, wrong) {
  const said = [];
  try {
    for (const [name, args] of steps) said.push([[await call(name, args), ""]]);
    say(said);
    return true;
  } catch (problem) {
    if (wrong) { text(wrong, problem.message); wrong.hidden = false; } else say(problem.message, true);
    return false;
  } finally {
    refresh();
  }
}

function give(v, how) {
  if (how === "test" ? !v.test : how === "real" && !v.set) return enter(v, how, true);
  send([["env_give", { file: v.file, name: v.name, how }]]);
}

function remove(v) {
  const words = v.set ? `This deletes it from ${v.file}, which is your own file.${v.test ? " Its test value goes too." : ""} Synapse keeps no copy.` : "This deletes its test value. Your own file does not have this variable.";
  dialog(`Delete ${v.name}?`, el("p", {}, words), {
    yes: "Delete it", no: "No, leave it", risky: true, submit: (close) => { close(); send([["env_remove", { file: v.file, name: v.name }]]); },
  }, "ask");
}

// A field for a value. With a value in it, its dialog closes when nobody has typed for a minute.
function field(label, masked = false) {
  const words = el("textarea", { rows: 3, "aria-label": label, autocomplete: "off", autocapitalize: "off", autocorrect: "off", spellcheck: "false", class: masked ? "masked" : null });
  const node = el("div", { class: "secret" }, words);
  let place = null, close = () => {};
  const typed = () => {
    if (place) place.until = Date.now() + LONGEST;
    else if (words.value) place = hold(() => { place = null; words.value = ""; close(); });
  };
  words.addEventListener("input", typed);
  if (masked) {
    const box = el("input", { type: "checkbox", on: { change: () => words.classList.toggle("masked", !box.checked) } });
    node.append(el("label", { class: "check" }, box, "Show it"));
  }
  return {
    node, words,
    fill: (found) => { words.value = found; typed(); return words.value; },
    get: () => (/^[^\n]*\n$/.test(words.value) ? words.value.slice(0, -1) : words.value), // the end of a line often comes along when you paste
    within: (form) => {
      close = () => { if (form.box.isConnected) { form.close(); say("The value was put away, because nothing was typed for a minute. Nothing was changed."); } };
      form.box.addEventListener("close", () => { close = () => {}; if (place) release(place); words.value = ""; });
    },
  };
}

const HINT = "Shift+Enter begins a new line.";

// The value of a variable that is in the list. ``use``: agents get it from then on.
async function enter(v, which, use = false) {
  const has = which === "test" ? v.test : v.set && !v.empty, visit = left, words = field(`The ${NAMES[which]} of ${v.name}`, has), wrong = el("p", { class: "wrong", role: "alert", hidden: true });
  let before = null;
  const form = dialog(`${which === "real" ? "Real" : "Test"} value of ${v.name}`, el("div", {},
    el("p", {}, which === "real" ? `This changes ${v.file}, which is your own file.${v.give === "real" || use ? " Agents get this value." : ""}` : "Agents get this instead of the real one. Your own file stays as it is."), words.node, el("small", {}, HINT), wrong), {
    yes: "Save", submit: async (close) => {
      const value = words.get(), steps = [];
      if (has && before === null) return; // not there yet
      if (!value && (which === "test" || use)) { text(wrong, "Enter a value first."); wrong.hidden = false; return words.words.focus(); }
      if (which === "test") steps.push(["env_test", { file: v.file, name: v.name, value }]);
      else if (words.words.value !== before) steps.push(["env_set", { file: v.file, name: v.name, value }]);
      if (which === "real" && use) steps.push(["env_give", { file: v.file, name: v.name, how: "real" }]);
      if (!steps.length || await send(steps, wrong)) close();
    },
  });
  words.within(form);
  if (!has) return;
  try {
    const found = await read(v, which);
    if (visit === left && form.box.isConnected) before = words.fill(found);
  } catch (problem) {
    text(wrong, problem.message);
    wrong.hidden = false;
  }
}

// A new variable. ``file`` is empty if an agent asked for it and there are several files to choose from.
function add(file, name = "") {
  const own = files.filter((f) => !f.tracked).map((f) => f.file);
  if (!own.length) return say(`${name} cannot be added here, because this project's .env file is in git. Create another one in your editor, such as .env.local, and it appears on this page.`, true);
  const by = Object.values(now.approvals).find((x) => x.variable === name && name)?.agent;
  const called = el("input", { type: "text", placeholder: "NAME", "aria-label": "Name", autocomplete: "off", autocapitalize: "off", autocorrect: "off", spellcheck: "false" });
  called.value = name;
  const where = !file && own.length > 1 ? el("select", { "aria-label": "File" }, own.map((f) => el("option", { value: f }, f))) : null;
  const real = field("Real value"), test = field("Test value"), wrong = el("p", { class: "wrong", role: "alert", hidden: true });
  const testing = el("div", { class: "part", hidden: true }, el("b", {}, "Test value"), test.node, el("small", {}, "Agents get this instead of the real one, which you may leave empty."));
  let how = "nothing", sure = false;
  const choices = GIVES.map(([key, label]) => el("button", { type: "button", role: "radio", "aria-checked": String(key === how), on: { click: () => {
    how = key;
    choices.forEach((x, i) => x.setAttribute("aria-checked", String(GIVES[i][0] === how)));
    testing.hidden = how !== "test";
    if (how === "test") test.words.focus();
  } } }, label));
  const refuse = (words, node) => { text(wrong, words); wrong.hidden = false; node.focus(); };
  const form = dialog(name ? `Add ${name}` : "Add a variable", el("div", { class: "parts" },
    by ? el("p", {}, `${by} waits for it, and goes on by itself as soon as it gets a test value or the real one.`) : null,
    name ? null : el("div", { class: "part" }, el("b", {}, "Name"), called), where ? el("div", { class: "part" }, el("b", {}, "File"), where) : null,
    el("div", { class: "part" }, el("b", {}, "Real value"), real.node, el("small", {}, `Is written to ${where ? "that file" : file || own[0] || ".env"}, which is your own file. ${HINT}`)),
    el("div", { class: "part" }, el("b", {}, "Agents get"), el("div", { class: "segments", role: "radiogroup", "aria-label": "What agents get" }, choices)), testing, wrong), {
    yes: "Add it", submit: async (close) => {
      const to = { file: file || where?.value || own[0] || ".env", name: called.value.trim() };
      if (!to.name) return refuse("What is it called?", called);
      if (files.some((f) => f.file === to.file && f.variables.some((v) => v.name === to.name))) return refuse(`${to.name} is already in the list. Change it there.`, called);
      if (how === "real" && !real.get()) return refuse("Enter the real value first.", real.words);
      if (how === "test" && !test.get()) return refuse("Enter the test value first.", test.words);
      if (how === "nothing" && !real.get() && !sure) {
        sure = true; // Enter after the name should not be enough
        return refuse("It has no value yet. Enter one, or press the button again to add it empty.", real.words);
      }
      const steps = [];
      if (how !== "test" || real.get()) steps.push(["env_set", { ...to, value: real.get() }]);
      if (how === "test") steps.push(["env_test", { ...to, value: test.get() }]);
      if (how === "real") steps.push(["env_give", { ...to, how }]);
      if (await send(steps, wrong)) close();
    },
  });
  real.within(form);
  test.within(form);
  if (name) real.words.focus();
}
