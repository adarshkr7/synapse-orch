// The only place that creates elements. Text from outside always becomes a text node, never HTML.

const ALLOWED = new Set(["class", "id", "type", "title", "role", "tabindex", "for", "placeholder", "rows", "name", "min", "max", "step", "autocomplete",
  "autocapitalize", "autocorrect", "spellcheck", "maxlength", "list", "value", "width", "height", "alt", "inputmode", "open"]);

function set(node, name, value) {
  if (value === null || value === undefined || value === false) return;
  if (name === "on") for (const [event, run] of Object.entries(value)) node.addEventListener(event, run);
  else if (name === "disabled" || name === "hidden" || name === "checked") node[name] = Boolean(value);
  else if (ALLOWED.has(name) || /^(aria|data)-[a-z-]+$/.test(name)) node.setAttribute(name, value === true ? "" : String(value));
  else throw new Error(`the attribute ${name} is not allowed`);
}

export function el(tag, options = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(options)) set(node, name, value);
  node.append(...children.flat(3).filter((c) => c !== null && c !== undefined && c !== false && c !== ""));
  return node;
}

// Drawings are made of numbers and fixed words only.
export function svg(tag, options = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(options)) node.setAttribute(name, String(value));
  node.append(...children);
  return node;
}

export const $ = (id) => document.getElementById(id);

export function text(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

// Keep a list of elements in step with a list of things. Elements whose thing is unchanged are not touched.
export function keyed(parent, things, key, make) {
  const have = parent.keyed ??= new Map(), wanted = new Set();
  let before = null;
  for (const thing of things) {
    const id = String(key(thing)), now = JSON.stringify(thing);
    wanted.add(id);
    let old = have.get(id);
    if (!old || old.was !== now) {
      const node = make(thing, old?.node);
      if (old && old.node !== node) old.node.replaceWith(node);
      have.set(id, old = { node, was: now });
    }
    const next = before ? before.nextSibling : parent.firstChild;
    if (next !== old.node) parent.insertBefore(old.node, next);
    before = old.node;
  }
  for (const [id, old] of [...have]) if (!wanted.has(id)) { old.node.remove(); have.delete(id); }
}

// ---- icons ----

const ICONS = {
  pause: "M7 4.5v11M13 4.5v11", stop: "M5.5 5.5h9v9h-9z", play: "M6.5 4.5l9 5.5-9 5.5z", more: "M4.5 10h.01M10 10h.01M15.5 10h.01", close: "M5 5l10 10M15 5L5 15",
  plus: "M10 4v12M4 10h12", down: "M5.5 8l4.5 4.5L14.5 8", send: "M10 16V4.5M5 9.5l5-5 5 5", out: "M8 5H4.5v10.5H15V12M11 4.5h4.5V9M15.5 4.5L9 11", copy: "M7 7V4h9v9h-3M4 7h9v9H4z",
  folder: "M3 6V15.5h14V7H10L8.5 5H3z", back: "M12 4.5L6.5 10l5.5 5.5",
  light: "M10 6.8a3.2 3.2 0 1 0 0 6.4a3.2 3.2 0 1 0 0-6.4zM10 2.5v1.6M10 15.9v1.6M2.5 10h1.6M15.9 10h1.6M4.7 4.7l1.1 1.1M14.2 14.2l1.1 1.1M15.3 4.7l-1.1 1.1M5.8 14.2l-1.1 1.1",
  dark: "M16 11.8A6.6 6.6 0 0 1 8.2 4a6.6 6.6 0 1 0 7.8 7.8z", system: "M3 4.5h14v9H3zM7.5 16.5h5M10 13.5v3",
  show: "M2.5 10S5.5 5 10 5s7.5 5 7.5 5-3 5-7.5 5-7.5-5-7.5-5zM10 8.2a1.8 1.8 0 1 0 0 3.6a1.8 1.8 0 1 0 0-3.6z", hide: "M2.5 10S5.5 5 10 5s7.5 5 7.5 5-3 5-7.5 5-7.5-5-7.5-5zM4.5 16L15.5 4",
  edit: "M4 16l.9-3.6 8-8 2.7 2.7-8 8zM11.2 6.1l2.7 2.7", delete: "M4 6h12M8 6V4h4v2M5.8 6l.7 10h7l.7-10M8.6 9v4.2M11.4 9v4.2",
  settings: "M3 6h8M15 6h2M3 14h2M9 14h8M13 4v4M7 12v4", help: "M7.4 7.6a2.7 2.7 0 1 1 3.9 2.5c-.9.5-1.3 1-1.3 1.9M10 14.8h.01",
};

export function icon(name) {
  return svg("svg", { viewBox: "0 0 20 20", class: name === "more" ? "icon dots" : "icon", "aria-hidden": "true" }, svg("path", { d: ICONS[name] }));
}

export function button(label, run, options = {}) {
  const { icon: sign, small, ...rest } = options;
  return el("button", { type: "button", ...rest, title: small ? label : rest.title, "aria-label": small ? label : null, on: { click: run } }, sign ? icon(sign) : null, small ? null : label);
}

// ---- texts with looks: [text, looks, link] ----

const LOOKS = new Set(["b", "dim", "go", "wait", "yours", "stop", "off", "check", "pass", "claude", "codex", "antigravity", "opencode"]);
let follow = () => {};
export const whenFollowed = (run) => { follow = run; };

function piece([words, look = "", kind = ""]) {
  const looks = look.split(" ").filter((x) => LOOKS.has(x)).map((x) => "l-" + x).join(" ");
  if (kind === "agent" || kind === "task" || kind === "ask") {
    return el("button", { type: "button", class: `link ${looks}`, on: { click: (event) => { event.stopPropagation(); follow(kind, words); } } }, words);
  }
  return looks ? el("span", { class: looks }, words) : document.createTextNode(words);
}

export function pieces(parts) {
  const shown = parts.map(piece);
  parts.forEach(([, , kind], i) => { // a line may break after a link, but not before the comma that follows it
    const next = shown[i + 1];
    if (!kind || next?.nodeType !== Node.TEXT_NODE || !/^[,.:;)]/.test(next.data)) return;
    shown[i + 1] = next.splitText(1);
    shown[i] = el("span", { class: "whole" }, shown[i], next);
  });
  return shown;
}

// A line from the terminal, set for reading: padding becomes columns, a bold line becomes a heading.
export function line(parts) {
  if (!parts.length) return el("div", { class: "gap" });
  const [first, ...rest] = parts;
  if (!rest.length && first[1] === "b" && !first[2]) return el("h2", {}, first[0]);
  if (first[1] === "dim" && (/\S {2,}$/.test(first[0]) || (first[0].length === 12 && first[0].endsWith(" "))) && rest.length) return el("div", { class: "row" }, el("span", { class: "label" }, first[0].trim()), el("span", {}, pieces(rest)));
  if (/^[✓●○–!] \w+ {2,}$/.test(first[0]) && rest.length) return el("div", { class: "row" }, el("span", {}, piece([first[0].trim(), first[1]])), el("span", {}, pieces(rest)));
  const depth = /^ */.exec(first[0])[0].length;
  const shown = parts.map(([words, look, kind], i) => {
    const plain = i ? words : words.trimStart();
    if (/\S {2,}$/.test(words) && words.length < 14) {
      const col = el("span", { class: "col" }, piece([plain.trimEnd(), look, kind]));
      col.style.minWidth = `${words.length * 0.62}em`;
      return col;
    }
    return piece([plain, look, kind]);
  });
  // "T7" and its padding arrive as two pieces, because only the first can be clicked.
  if (parts[0][2] && parts[1] && /^ {2,}$/.test(parts[1][0])) {
    const col = el("span", { class: "col" }, shown[0]);
    col.style.minWidth = `${(parts[0][0].length + parts[1][0].length) * 0.62}em`;
    shown.splice(0, 2, col);
  }
  return el("div", { class: `line${depth ? " in" : ""}` }, shown);
}

// ---- menus and dialogs ----

export function menu(anchor, items) {
  document.querySelector(".menu")?.dispatchEvent(new Event("leave"));
  const box = el("div", { class: "menu", role: "menu" });
  const leave = (back) => {
    box.remove();
    removeEventListener("pointerdown", outside, true);
    removeEventListener("resize", leave);
    anchor.setAttribute("aria-expanded", "false");
    if (back === true) anchor.focus();
  };
  const outside = (event) => { if (!box.contains(event.target) && !anchor.contains(event.target)) leave(); };
  for (const item of items.filter(Boolean)) {
    if (item === "-") box.append(el("hr"));
    else box.append(el("button", { type: "button", role: "menuitem", class: item.risky ? "risky" : null, disabled: item.disabled, on: { click: () => { leave(true); item.run(); } } },
      item.sign ?? null, el("span", {}, item.label, item.note ? el("small", {}, item.note) : null)));
  }
  box.addEventListener("leave", leave);
  box.addEventListener("keydown", (event) => {
    const all = [...box.querySelectorAll("button:enabled")], at = all.indexOf(document.activeElement);
    const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: all.length - 1 }[event.key];
    if (event.key === "Escape" || event.key === "Tab") { event.preventDefault(); event.stopPropagation(); leave(true); }
    else if (to !== undefined) { event.preventDefault(); all[(to + all.length) % all.length].focus(); }
  });
  document.body.append(box);
  const a = anchor.getBoundingClientRect(), b = box.getBoundingClientRect();
  box.style.left = `${Math.max(8, Math.min(a.left, innerWidth - b.width - 8))}px`;
  box.style.top = `${a.bottom + b.height + 6 < innerHeight ? a.bottom + 4 : Math.max(8, a.top - b.height - 4)}px`;
  anchor.setAttribute("aria-expanded", "true");
  box.querySelector("button")?.focus();
  addEventListener("pointerdown", outside, true);
  addEventListener("resize", leave);
}

export function dialog(title, body, actions, name = "") {
  const box = el("dialog", { class: `dialog ${name}`, "aria-label": title });
  const close = () => { box.close(); box.remove(); };
  const form = el("form", { on: { submit: (event) => { event.preventDefault(); actions.submit?.(close); } } }, el("h1", {}, title), body,
    el("div", { class: "buttons" }, button(actions.no ?? "Cancel", close, { class: "quiet" }), el("button", { type: "submit", class: actions.risky ? "strong risky" : "strong" }, actions.yes)));
  box.append(form);
  form.addEventListener("keydown", (event) => { // the same as in the prompt: Enter sends, Shift+Enter begins a new line
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229 && event.target.matches("textarea")) { event.preventDefault(); form.requestSubmit(); }
  });
  box.addEventListener("cancel", (event) => { event.preventDefault(); close(); });
  box.addEventListener("pointerdown", (event) => { if (event.target === box) close(); });
  document.body.append(box);
  box.showModal();
  // A question about something that cannot be taken back begins on the no, so that one Enter too many does nothing.
  (actions.risky ? form.querySelector(".buttons .quiet") : form.querySelector("input, textarea, select") ?? form.querySelector("[type=submit]")).focus();
  return { box, form, close };
}
