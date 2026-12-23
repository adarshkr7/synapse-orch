# Synapse commands: laptop version

> **Status:** everything on this page works. To try it without accounts or tokens, run `synapse demo`. How the commands behave underneath is in [ARCHITECTURE.md](ARCHITECTURE.md). Commands for several computers, budgets, rollback, debates, votes and group chats are in the [full design](docs/full-design/commands.md) and come later.

## Quick start

```
synapse                          open Synapse in your project
/goal Ship version 2 of the API
/config test pytest              the command that finished work must pass
/add claude opus                 start an agent in a new terminal window
Add login with email and tests   one agent plans it, others write, another one checks
which database do we use?        a question gets an answer, and nothing is changed
/brief                           see what everyone is doing
/stop all                        stop everyone
```

There are three places to type commands: [Synapse](#1-inside-synapse), [your terminal](#2-in-your-terminal), and [an agent's session](#3-inside-an-agents-session).

---

## 1. Inside Synapse

- **Agents** have codes like `claude-opus-4821`. The four digits are enough: `/stop 4821`.
- **Tasks** have numbers like `T7`.
- **A prompt** and everything done for it is an ask, such as `A3`. You need its number only for prompts that became several tasks.
- **Jobs** such as `J5` are what agents do besides writing: planning, verifying, grading and collecting lessons.
- Where a command accepts agents, you can list several (`/stop 4821 7192`) or use `all`.
- `[brackets]` mean optional. `a|b` means choose one.
- **A command typed on its own is always safe.** It shows information or asks what you mean. Acting on every agent needs the word `all`.

### Give work

| Command | What it does |
|---|---|
| any text | One agent turns it into one or more tasks, and each goes to the best agent. Synapse shows why it chose that agent. |
| `@agent text` | Creates one task for that agent only, without a planner |
| a question | One agent answers it, or the one you named: `@4821 which model are you using`. Nobody edits files. |
| `@all question` | Asks every agent a question and shows the answers together. Nobody edits files. |
| `/goal [text]` | Sets the goal that every agent works towards. Without text, shows it. `/goal clear` removes it. |
| `/issue number` | Treats a GitHub issue like a prompt. The pull request links back to it. If the author has no write access, you see the text and approve it first. |

**What happens with a prompt:** plan, work, tests, verification by another agent, a grade for the whole, then your review. Afterwards, mistakes become lessons for next time. See [the workflow](ARCHITECTURE.md#9-the-workflow), and [Settings](#settings) to leave out steps.

**What counts as a question?** A question mark at the end, or an opening question word. "Can you add a login page?" is a request, so it is work. If Synapse guesses wrong, the agent corrects it. The answer appears in full in the activity.

`@all` is only for questions, because giving everyone the same coding task creates duplicate work and conflicts. Free agents answer straight away, and busy ones after their current task.

When an agent accepts a task, it states what it will change and what counts as done. You can see this in `/brief` and correct it early.

### See what is happening

| Command | What it does |
|---|---|
| `/brief [agent\|all]` | On its own, shows everyone: computer, current task, latest progress, files and time spent. With an agent, opens its full view. Uses no tokens. `/breif` works too. |
| `/tasks [task\|ask]` | Shows every ask with its steps and its tasks, or everything about one of them: who planned it, what was verified and tried, the grade, and what was left out |
| `/files` | Shows which agent holds which files or shared things, and who is waiting |
| `/report` | Opens the shared report, which updates itself |
| `/history [task\|agent\|date]` | Shows the saved conversation, including messages between agents |

Example of `/brief`:

```
claude-opus-4821    this computer    working   12 min
  T7  Fix the login timeout bug
  Now: adding a test for expired sessions
  Files: src/auth.py, tests/test_auth.py

codex-gpt-7192      this computer    waiting   3 min
  T9  Add rate limits to the API
  Now: waiting for src/auth.py, held by claude-opus-4821

antigravity-gemini-3921   this computer    idle
  Last: T5  Update the setup guide (pull request #18)
```

### Control agents

| Command | What it does |
|---|---|
| `/add cli [model] [effort] [count]` | Opens new agents in visible terminal windows, for example `/add codex 2` or `/add claude opus high`. The CLIs are `claude`, `codex`, `antigravity` (or `agy`) and `opencode`. For OpenCode, write the model as `opencode models` lists it: `/add opencode anthropic/claude-sonnet-5-5`. |
| `/show agent` | Brings an agent's terminal to the front, for example to answer a question of its CLI there. In the desktop app, double-click the agent. On a Mac it brings the terminal program to the front, and on Linux you have to look for the window yourself. |
| `/effort agent\|all level` | How hard an agent's model thinks, from its next task, in the same conversation. The levels are the ones its model has, such as `low`, `medium`, `high`, `xhigh` and `max`; Synapse refuses any other and lists them. `default` leaves it to the CLI again. |
| `/pause agent\|all` | Lets an agent finish its current task, then gives it nothing new |
| `/stop agent\|all` | Stops the work, saves it and holds the task |
| `/resume agent\|all` | Continues after `/pause`, `/stop` or a restart, in the same conversation |
| `/role agent text` | Describes what an agent is responsible for, which guides task choice |
| `/restart agent` | Starts an agent again with an empty conversation, keeping its code. Useful before unrelated work, because long conversations cost more. |
| `/remove agent` | Disconnects an agent. Its task goes back in the queue. |

**Changing the effort** never interrupts a task. Claude Code, Codex and Antigravity can only be told when they start, so before its next task the agent's CLI starts again in the same window with the same conversation (on macOS and Linux in a new window). OpenCode is told while it runs. A session that you opened yourself is never started again: `/effort` then says what to type in its window. More effort uses more of your limit.

**How fast is `/stop`?** Agents that Synapse opened stop at once. A session you opened yourself stops at its next step, so a long-running command finishes first.

### Manage tasks

| Command | What it does |
|---|---|
| `/assign task agent` | Moves a task to an agent. If someone has started it, they are stopped first and their saved work is handed over. Also works for jobs, but nobody can verify their own work. |
| `/priority task low\|normal\|high\|urgent` | Changes how soon a task is picked up |
| `/deps [task task]` | Shows what waits for what. `/deps T8 T7` makes T8 wait for T7. T8 can start once T7 passes its checks, even before you merge it. |
| `/retry task [text]` | Sends a task back to its agent with your comments. Works for held tasks and open pull requests. |
| `/cancel task\|ask\|job` | Drops a task and closes its pull request. Its branch is kept. With an ask, drops everything that is unfinished in it. With a job, leaves out that step: `/cancel J5`. |

### Check results

| Command | What it does |
|---|---|
| `/pr [task]` | Lists pull requests and their checks, and finished tasks waiting for an earlier merge. With a task, shows its changes, its checks, what it was tested together with, and a link to open it in your browser. |
| `/check task` | Runs the tests again, and has the work verified if that was left out |

There is deliberately no command to merge. You do that on GitHub.

### Records

Synapse keeps an organised `.synapse/` folder in your repository with the conversation, tasks, decisions and report. See [what it contains](ARCHITECTURE.md#13-records-and-settings).

| Command | What it does |
|---|---|
| `/note text` | Saves something every agent should know, such as "the API must stay on version 2" |
| `/decision text` | Saves a decision and its reason |
| `/save` | Saves the latest records to GitHub now. This also happens after every merge and at shutdown. |

### Approvals

| Command | What it does |
|---|---|
| `/approvals` | Lists everything waiting for your decision or answer |
| `/answer number text` | Answers an agent's question. It continues straight away. |
| `/approve number` | Allows it |
| `/deny number [reason]` | Refuses it and tells the agent why |

These things appear here:

- **Questions** agents ask you.
- **Plans** with several tasks, if you chose `/config workflow ask`. Refuse with a reason, and the plan is made again.
- **Work that a verifier or judge still finds fault with** after it was sent back. Approve to take it as it is, marked as not verified. Deny with your words to send it back.
- **Held tasks.** An agent stopped without finishing, failed its checks 5 times, or kept repeating the same failure. Also tasks held because the project's tests were already broken. Those are tried again by themselves when `main` changes.
- **Recovered work.** Newer work on a task whose pull request you merged or closed meanwhile. Approve to use it. If you deny, the branch is still kept.
- **Something that looks like a password**, if you want to allow a false alarm.
- **Text from strangers.** Issues by people without write access, before an agent sees them.
- **Commands from a project's `config.toml`**, before they run on your computer.

When a CLI asks permission to run something, that question appears in the agent's own window, and you answer it there. Synapse shows that the agent is waiting. Antigravity gives no signal for this, so if its agent stands still, look at its window.

### General

| Command | What it does |
|---|---|
| `/help [command]` | Shows all commands, or details for one |
| `/config [name] [value]` | Shows or changes [settings](#settings) |
| `/env [name] [real\|test\|nothing]` | Shows the variables in your `.env` files and what agents get of each. Never shows a value. With a name, changes what agents get. New variables start with `nothing`. |
| `/clear` | Clears the activity list on screen. Nothing is deleted. |
| `/quit` | Closes the window. **Agents keep working.** Run `synapse` to return. |
| `/shutdown` | Stops all agents and Synapse |

Synapse asks you to confirm `/shutdown`, and `/remove` or `/cancel` when work is in progress. It never asks before `/stop`.

### Keys

| Key | What it does |
|---|---|
| `Enter` | Send |
| `Ctrl+J` | New line |
| `Tab` | Complete a command, agent or task |
| `Up` / `Down` | Earlier prompts |
| `Page Up` / `Page Down` | Scroll the activity list |
| `Esc` | Close a panel |
| `Ctrl+C` | Clear the text. Press twice to close the window; agents keep working. |

---

## 2. In your terminal

| Command | What it does |
|---|---|
| `synapse` | Opens Synapse for this project, starting it if needed. If the folder has no git repository, it offers to create one. |
| `synapse demo` | Tries Synapse with simulated agents. Needs no accounts and uses no tokens. Finished tasks are "merged" by themselves, because nobody has to review them. |
| `synapse desktop [demo]` | Opens Synapse in a [window of its own](docs/desktop.md) instead of the terminal. Both can be open at the same time. |
| `synapse desktop icon` | Windows only. Adds Synapse to the Start menu, from where you can pin it to the taskbar. It replaces only its own entry. To remove it, delete the entry there. |
| `synapse status` | Prints agents and tasks without opening the interface |
| `synapse report` | Prints the shared report |
| `synapse log [--verify]` | Prints the history. `--verify` checks it for damage or tampering. |
| `synapse shutdown` | Stops all agents and Synapse |
| `synapse connect` | Connects the CLIs on this computer to this project. `synapse` offers this the first time. |
| `synapse disconnect` | Removes exactly what `synapse connect` added |
| `synapse doctor` | Finds problems with CLIs, logins, git and branch protection, and suggests fixes |
| `synapse --version`, `synapse --help` | Version and help |

---

## 3. Inside an agent's session

This is the same in Claude Code, Codex, Antigravity and OpenCode. Type these as a normal message:

| Message | What it does |
|---|---|
| `synapse join [as role]` | Connects this session and gives it a code. Example: `synapse join as tester` |
| `synapse status` | Shows this session's code, task and files |
| `synapse pause` | Finishes the current task, then takes no new ones |
| `synapse takeover` | Gives you control now, even during a task. The task waits for you, and so do its files, unless another agent needs them after 15 minutes. |
| `synapse resume` | Hands control back after `pause` or `takeover` |
| `synapse leave` | Disconnects. Unfinished work goes back in the queue and its branch is kept. |

**Using a session while it waits for work:** press `Esc` first, then type. When you are done, it goes back to waiting by itself. If you type without pressing `Esc`, your message may be held until the wait ends. In OpenCode you can type at any time.

**Closing an OpenCode window that you opened yourself** does not end its session, because OpenCode keeps it running in the background. Type `synapse leave` first, or use `/remove`.

---

## 4. What agents can do themselves

People do not type these. Synapse gives them to connected agents as tools. Antigravity 1.6 does not show such tools to its model during the first turn in a window, so its agents may also run them as a command, `synapse-tool`. That command runs without a question, and nothing else does.

| Tool | What it does |
|---|---|
| `accept` | Confirms a task with its one-time code, and states which files it expects to change and what counts as done. Nothing in the project can be read or changed before this. |
| `plan` | Only when planning: adds one task to the plan, with what counts as done and which earlier ones it needs |
| `reply` | Only when planning: the prompt was a question, and this is the answer |
| `finding` | Only when verifying or grading: one problem, with evidence |
| `verdict` | Only when verifying or grading: pass or fail, what was tried, and for a judge the grade |
| `lesson` | Only when collecting lessons: one lesson, and which old one it replaces |
| `report` | Adds a progress note to the shared report, and saves the work so far |
| `finish` | Says the work is done, or gives the answer to a question. The checks start when the turn ends. |
| `ask` | Asks you a question. The agent is woken by your `/answer`. |
| `message` | Sends information to another agent. It arrives with that agent's next step. |
| `lock` | Requests several files at once, or a shared thing such as the benchmark. If they are not free, the agent is woken when they are. Single files are locked automatically when edited. |
| `variable` | Asks you for an environment variable that is missing or held back. The agent is woken when it is there. |
| `remember` | Saves a finding, a decision, or an idea that was tried and how it turned out, for the other agents |

---

## Settings

Set these with `/config name value`. `.synapse/config.toml` is a readable copy, so editing that file changes nothing.

| Name | Default | Meaning |
|---|---|---|
| `test` | none | The command that must pass before a pull request, such as `pytest` |
| `workflow` | `full` | `full`: plan, work, verify, grade, learn. `ask`: the same, but you approve every plan with several tasks first. `direct`: each prompt is one task, checked only by your tests. |
| `skip` | none | Steps to leave out: `plan`, `verify`, `judge`, `lessons`. For example `/config skip judge lessons`. Each step uses your agents' tokens, see [what it costs](ARCHITECTURE.md#what-it-costs). |
| `effort` | none | How hard agents think at each step: `/config effort verify high, plan xhigh`. Steps: `plan`, `work`, `verify`, `judge`, `lessons`. A step without a level uses what you chose for the agent. A model without that level gets the next lower one. |
| `score` | none | A command that measures the result, such as `python bench.py`. The last number it prints is the score. It runs on the finished work of a prompt and on `main`, and the judge sees both. |
| `setup` | none | A command that prepares a workspace, such as `npm ci`. Runs at the start of each task and before tests. |
| `copy` | none | Ignored files each workspace needs, such as a local database. For `.env` files, use `/env`. |
| `link` | none | Large folders to share instead of copying, such as `data/`. Agents cannot edit them. |
| `resource` | none | Something only one agent may use at a time: `/config resource benchmark "python bench*"`. Matching commands lock it by themselves. |
| `edits` | `ask` | May agents in windows that Synapse opened edit files without asking you there: `ask` or `allow`. Even with `allow`, they can only edit their own copy. |
| `windows` | `minimised` | How agents' terminals open: `minimised` or `front`. The first one of each CLI in a project always opens in front, because the CLI may ask whether you trust the folder. |
| `records` | `repo` | Where the conversation and other records are kept: `repo` or `local` (this computer only). Synapse asks first in a public repository. |
| `notify` | `on` | Desktop notification when something needs you |
| `keep-awake` | `on` | Keeps the laptop awake while agents work, except on battery |
