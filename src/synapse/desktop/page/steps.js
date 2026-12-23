// The six steps of a prompt, drawn like the sheath of a nerve fibre: the signal runs from your prompt to your review.

import { button, el } from "./dom.js";
import { fire } from "./cell.js";
import { showDetail } from "./side.js";

const HOW = { done: "done", now: "under way", next: "not yet", out: "left out", yours: "your turn" };

export function sheath(steps, big = false) {
  const says = steps.map(([, label, how, words]) => `${label}: ${HOW[how]}${words ? `, ${words}` : ""}`);
  const fibre = el("span", { class: big ? "sheath big" : "sheath", role: "img", "aria-label": says.join(". "), "data-mood": steps.some(([, , how]) => how === "now") ? "working" : null },
    steps.map(([, label, how], i) => el("span", { class: "part", "data-how": how, title: says[i] }, el("i"), big ? el("span", { class: "label" }, label === "You" && how === "yours" ? "Your turn" : label) : null)));
  if (fibre.dataset.mood) fire(fibre);
  return fibre;
}

// One line about a prompt: what you asked, how far it is, and what is happening right now.
export function askRow(a) {
  return el("button", { type: "button", class: "ask", "data-yours": a.yours || null, on: { click: () => showDetail("ask", a.id) } },
    el("b", {}, a.id), el("span", { class: "title" }, a.text), sheath(a.steps), el("span", { class: "now", title: a.now || null }, el("b", {}, a.at), a.now ? ` ${a.now}` : ""));
}

export const moreRow = (count, run) => button(`and ${count} more under way`, run, { class: "ask more" });

// Never by colour alone: a sign, and the words "verified by" or "not verified".
export const sure = (t) => (t.verified ? el("p", { class: t.sure ? "sure" : "sure not" }, t.verified[0].toUpperCase() + t.verified.slice(1)) : null);
