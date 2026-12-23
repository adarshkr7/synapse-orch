// Before a project is open: choosing one, the steps of a first start, waiting, and what went wrong.

import { $, button, el } from "./dom.js";
import { cell } from "./cell.js";
import { call } from "./bridge.js";

const file = (name) => el("li", {}, el("code", {}, name));
const act = (name, args) => (event) => { event.currentTarget.disabled = true; call(name, args).catch((problem) => showScreen({ name: "problem", text: problem.message })); };
const few = (names) => el("ul", { class: "names" }, names.slice(0, 5).map(file), names.length > 5 ? el("li", {}, `and ${names.length - 5} more`) : null);

const SCREENS = {
  start: ({ recent, said }) => [
    said ? el("p", { class: "told", role: "status" }, said) : null,
    el("h1", {}, "Open a project"),
    recent.length ? el("div", { class: "recent" }, recent.map((p) => el("button", { type: "button", on: { click: act("open_project", { id: p.id }) } },
      el("b", {}, p.name), el("small", {}, p.demo ? "demo with simulated agents" : p.root), el("span", { class: p.running ? "running" : null }, p.running ? "running now" : p.used)))) : el("p", {}, "Choose the folder of a project. If it has no git repository yet, Synapse helps you create one."),
    el("div", { class: "buttons" }, button("Choose a folder", () => call("choose_folder").catch(() => {}), { icon: "folder", class: recent.length ? "quiet" : "strong" }),
      recent.some((p) => p.demo) ? null : button("Try the demo", act("open_demo"), { class: "quiet", title: "Simulated agents: no accounts, no tokens" })),
  ],
  setup: (s) => [steps(s.step), ...(s.said ? [el("p", { class: "told bad", role: "alert" }, s.said)] : []), ...SETUP[s.step](s)],
  opening: ({ project, read, trouble }) => [el("h1", {}, `Opening ${project}`), el("p", { role: "status" }, trouble || (read ? `Reading the history: ${read.toLocaleString("en")} events` : "Starting Synapse"))],
  problem: ({ project, text }) => [el("h1", {}, project ? `${project} could not be opened` : "Something went wrong"), el("p", { class: "told bad", role: "alert" }, text),
    el("div", { class: "buttons" }, button("Try again", act("again"), { class: "strong" }), button("Choose another project", act("leave_project"), { class: "quiet" }))],
  ended: ({ project }) => [el("h1", {}, "Synapse has shut down"), el("p", {}, `Everything in ${project} is saved. The agents are stopped, and their tasks wait for you.`),
    el("div", { class: "buttons" }, button("Start it again", act("again"), { class: "strong" }), button("Choose another project", act("leave_project"), { class: "quiet" }), button("Close this window", () => call("close"), { class: "quiet" }))],
};

const no = { yes: false, leave_out_large: false, with_secrets: false };

const SETUP = {
  looking: ({ project }) => [el("h1", {}, project), el("p", { role: "status" }, "Looking through the files")],
  repository: ({ project, root }) => [el("h1", {}, "Create a git repository?"), el("p", {}, `${project} has none, and agents need one: each of them works on its own copy.`), el("p", { class: "path" }, el("code", {}, root)),
    el("div", { class: "buttons" }, button("Create the repository", act("setup", { ...no, step: "repository", yes: true }), { class: "strong" }), button("Not now", act("setup", { ...no, step: "repository" }), { class: "quiet" }))],
  commit: ({ files, large, secrets, root }) => {
    const leave = el("input", { type: "checkbox", checked: true }), anyway = el("input", { type: "checkbox" });
    const go = button("Commit", (event) => act("setup", { step: "commit", yes: true, leave_out_large: large.length > 0 && leave.checked, with_secrets: anyway.checked })(event), { class: "strong", disabled: secrets.length > 0 });
    const count = () => { const n = files - (leave.checked ? large.length : 0); go.textContent = n === 1 ? "Commit 1 file" : `Commit ${n} files`; };
    leave.addEventListener("change", count);
    anyway.addEventListener("change", () => { go.disabled = secrets.length > 0 && !anyway.checked; });
    count();
    return [el("h1", {}, "Make the first commit?"), el("p", {}, "This repository has no commit yet, and agents need one to start from."), el("p", { class: "path" }, el("code", {}, root)),
      large.length ? el("div", { class: "warning" }, el("h2", {}, "These files are over 50 MB"), el("p", {}, "GitHub warns about them or refuses them."), few(large), el("label", { class: "check" }, leave, "Leave them out, by adding them to .gitignore")) : null,
      secrets.length ? el("div", { class: "warning" }, el("h2", {}, "These look like keys or passwords"), el("p", {}, "Better add them to .gitignore first. What is committed once is hard to erase."), few(secrets), el("label", { class: "check" }, anyway, "Commit them anyway")) : null,
      el("div", { class: "buttons" }, go, secrets.length || large.length ? button("Look again", act("again"), { class: "quiet" }) : null, button("Not now", act("setup", { ...no, step: "commit" }), { class: "quiet" }))];
  },
  connect: ({ found, project }) => (found.length
    ? [el("h1", {}, `Connect ${found.length === 1 ? found[0] : `${found.slice(0, -1).join(", ")} and ${found.at(-1)}`}?`), el("p", {}, `This adds Synapse's hooks and tools for ${project} only, to files that git ignores. You can take it back with: synapse disconnect`),
      el("div", { class: "buttons" }, button("Connect", act("setup", { ...no, step: "connect", yes: true }), { class: "strong" }), button("Not now", act("setup", { ...no, step: "connect" }), { class: "quiet" }))]
    : [el("h1", {}, "No coding agent was found"), el("p", {}, "Synapse works with Claude Code, Codex, Antigravity and OpenCode. Install one of them, then connect it in the settings."),
      el("div", { class: "buttons" }, button("Open Synapse", act("setup", { ...no, step: "connect" }), { class: "strong" }))]),
  connected: ({ told }) => [el("h1", {}, "Ready to go"), el("ul", { class: "told-list" }, told.map((x) => el("li", {}, x))), el("div", { class: "buttons" }, button("Open Synapse", act("again"), { class: "strong" }))],
};

function steps(step) {
  const names = ["Repository", "First commit", "Connect"], at = { repository: 0, commit: 1, connect: 2, connected: 3 }[step];
  if (at === undefined) return null;
  return el("ol", { class: "steps" }, names.map((name, i) => el("li", { "aria-current": i === at ? "step" : null, class: i < at ? "past" : null }, name)));
}

export function showScreen(screen) {
  const box = $("start"), same = box.dataset.screen === screen.name;
  if (!same) {
    box.dataset.screen = screen.name;
    // One cell for each kind of agent.
    const art = el("div", { class: "art", "aria-hidden": "true" }, [["claude-start-28", "claude"], ["codex-start-4", "codex"], ["antigravity-start-3", "antigravity"], ["opencode-start-1", "opencode"]].map(([code, cli]) => cell(code, cli)));
    for (const picture of art.children) picture.dataset.mood = screen.name === "opening" ? "working" : screen.name === "ended" || screen.name === "problem" ? "closed" : "idle";
    box.replaceChildren(art, el("div", { class: "words" }));
  }
  const words = box.querySelector(".words");
  words.replaceChildren(el("div", { class: "brand" }, el("img", { class: "logo", alt: "", width: 34, height: 34 }), "Synapse"), ...(SCREENS[screen.name] ?? SCREENS.problem)(screen).filter(Boolean));
  words.querySelector(".logo").src = "small-logo.png";
  if (!same || !box.contains(document.activeElement)) box.focus();
}
