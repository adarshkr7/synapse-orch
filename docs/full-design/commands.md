# Synapse commands

> **For later.** This is the full design, with several computers and group features. What is being built now is the laptop version: [../../commands.md](../../commands.md).

> **Status:** this is the design. None of these commands work yet. How they behave underneath is in [ARCHITECTURE.md](ARCHITECTURE.md). The **Step** column shows the [build step](#build-steps) in which each one arrives.

There are three places to type commands:

| Where | Who uses it | Looks like |
|---|---|---|
| [Synapse](#1-inside-synapse) | The person running the orchestrator | `/stop 4821` |
| [Your terminal](#2-in-your-terminal) | Everyone | `synapse connect` |
| [A CLI session](#3-inside-a-claude-code-codex-or-antigravity-session) | Anyone who connects their own agent | `synapse join` |

## Quick start

```
synapse                          open Synapse in your project
/goal Ship version 2 of the API
/add claude opus                 start an agent in a new terminal window
Fix the login timeout bug        Synapse picks the right agent
/brief                           see what everyone is doing
/stop all                        stop everyone
```

---

## 1. Inside Synapse

### Naming agents and tasks

- **Agents** have codes like `claude-opus-4821`. The four digits are enough: `/stop 4821`.
- **Tasks** have numbers like `T7`.
- Where a command accepts agents, you can list several (`/stop 4821 7192`) or use `all`.
- `[brackets]` mean optional. `a|b` means choose one.
- **A command typed on its own is always safe.** It shows information or asks what you mean. Acting on every agent needs the word `all`.

### Give work

| Command | What it does | Step |
|---|---|---|
| any text | Creates a task and gives it to the best agent. Synapse shows why it chose that agent. | 2 |
| `@agent text` | Creates a task for that agent only | 2 |
| `@all question` | Asks every agent a question and shows the answers together. Nobody edits files. | 2 |
| `/goal [text]` | Sets the goal that every agent works towards. Without text, shows it. `/goal clear` removes it. | 2 |
| `/issue number` | Turns a GitHub issue into a task. The pull request links back to it. If the author has no write access, you see the text and approve it first. | 3 |

`@all` is only for questions, because giving everyone the same coding task creates duplicate work and conflicts. Free agents answer straight away, and busy ones after their current task. For work, type it normally or use `@agent`.

When an agent accepts a task, it states what it will change and what counts as done. You can see this in `/brief` and correct it early.

### See what is happening

| Command | What it does | Step |
|---|---|---|
| `/brief [agent\|all]` | On its own, shows everyone: owner and computer, current task, latest progress, files and time spent. With an agent, opens its full view. Uses no tokens. `/breif` works too. | 2 |
| `/tasks [task]` | Shows the task list, or everything about one task | 2 |
| `/files` | Shows which agent holds which files or shared things, such as the benchmark lock, and who is waiting | 2 |
| `/report` | Opens the shared report, which updates itself | 2 |
| `/history [task\|agent\|date]` | Shows the saved conversation, including messages between agents. `/history replay` steps through everything that happened (step 5). | 2 |

Example of `/brief`:

```
claude-opus-4821    You, this computer         working   12 min
  T7  Fix the login timeout bug
  Now: adding a test for expired sessions
  Files: src/auth.py, tests/test_auth.py

gpt-codex-7192      Priya, work-laptop         waiting   3 min
  T9  Add rate limits to the API
  Now: waiting for src/auth.py, held by claude-opus-4821

gemini-3921         Sam, home-pc               idle
  Last: T5  Update the setup guide (pull request #18)
```

If an agent's computer is not responding, its entry says when it was last heard from.

### Control agents

| Command | What it does | Step |
|---|---|---|
| `/add cli [model] [count]` | Opens new agents in visible terminal windows, for example `/add codex 2` | 2 simulated, 3 real |
| `/pause agent\|all` | Lets an agent finish its current task, then gives it nothing new | 2 |
| `/stop agent\|all` | Stops the work, saves it and holds the task. Its files are unlocked once the session has really stopped. | 2 |
| `/resume agent\|all` | Continues after `/pause` or `/stop`, in the same conversation | 2 |
| `/role agent text` | Describes what an agent is responsible for, which guides task choice | 2 |
| `/restart agent` | Starts an agent again with an empty conversation, keeping its code. Useful before unrelated work, because long conversations cost more. Only for agents Synapse opened; for others, it asks the owner. | 3 |
| `/remove agent` | Disconnects an agent. Its task goes back in the queue. | 2 |

**How fast is `/stop`?** Agents that Synapse started stop at once. A session someone else opened stops at its next step, so a long-running command finishes first.

### Limits and undo

| Command | What it does | Step |
|---|---|---|
| `/budget [agent\|all] [amount\|off] [hard]` | Limits how much agents may use. On its own, shows what each agent has used and has left. | 5 |
| `/checkpoint [name]` | Saves the state of every agent's branch, all tasks and the goal. Without a name, lists saved checkpoints. | 5 |
| `/rollback name [task]` | Returns everything, or one task, to a checkpoint | 5 |

**Budget amounts:** `500k` (tokens), `2h` (working time), `10 tasks`, or `$5`. Time and tasks work for every agent. Tokens and money only work where the CLI reports them, and money is an estimate, not your bill.

Synapse warns you at 80%. At the limit, the agent finishes its current task and then pauses. A long task can go well past the limit. Add `hard` to stop at the agent's next step instead, which may leave the task unfinished.

**Rollback is safe to try.** It saves a checkpoint first, so you can undo it. It never changes `main` or merged work, and it deletes nothing.

### Manage tasks

| Command | What it does | Step |
|---|---|---|
| `/assign task agent` | Moves a task to an agent. If someone has started it, they are stopped first and their saved work is handed over. | 2 |
| `/priority task low\|normal\|high\|urgent` | Changes how soon a task is picked up | 2 |
| `/deps [task task]` | Shows what waits for what. `/deps T8 T7` makes T8 wait for T7. T8 can start once T7 passes its checks, even before you merge it. | 2 |
| `/retry task [text]` | Sends a task back to its agent with your comments. Works for held tasks and open pull requests. | 2 |
| `/cancel task` | Drops a task and closes its pull request. Its branch is kept. | 2 |

### Check results

| Command | What it does | Step |
|---|---|---|
| `/pr [task]` | Lists pull requests and their checks. Also lists finished tasks waiting for an earlier merge. With a task, shows its changes, its checks, what it was tested together with, and a link to open it in your browser. | 3 |
| `/check task` | Runs the final checks again: locks, merge with `main`, and tests together with all other finished work | 3 |
| `/review task [agent]` | Asks a different agent to review the work. Nobody reviews their own. Without a name, Synapse picks one that has been good at finding that author's mistakes. | 6 |

There is deliberately no command to merge. You do that on GitHub. If a teammate's review requests changes, a GitHub check fails, or it conflicts with `main`, it goes back to its agent by itself (step 5). Other comments are only shown to you. To send something back yourself, use `/retry`.

### Records

Synapse keeps an organised `.synapse/` folder in your repository with the conversation, tasks, decisions and report. See [what it contains](ARCHITECTURE.md#13-records-and-settings).

| Command | What it does | Step |
|---|---|---|
| `/note text` | Saves something every agent should know, such as "the API must stay on version 2" | 2 |
| `/decision text` | Saves a decision and its reason | 2 |
| `/save` | Saves the latest records to GitHub now. This also happens after every merge and at shutdown. | 3 |

### Approvals

| Command | What it does | Step |
|---|---|---|
| `/approvals` | Lists everything waiting for your decision or answer | 3 |
| `/answer number text` | Answers an agent's question. It continues straight away. | 3 |
| `/approve number` | Allows it | 3 |
| `/deny number [reason]` | Refuses it and tells the agent why | 3 |

These things appear here:

- **Questions** agents ask you.
- **Tasks between agents.** Agents may give each other tasks without asking you **if the task is related to what the receiving agent is doing**. Unrelated tasks wait here, and so does anything beyond 5 agent-created tasks from one of your prompts.
- **Recovered work.** If an agent disappeared or came back too late, its unfinished changes wait here. Approve to use them. If you deny, the branch is still kept.
- **Text from strangers.** Issues and comments written by people without write access, before an agent sees them.
- **Code from forks** (step 4), before it runs on anyone else's computer.
- **Held tasks.** An agent stopped without finishing, failed its checks 5 times, or kept repeating the same failure (step 5). Also tasks held because the project's tests were already broken. Those are tried again by themselves when `main` changes.

Two things are answered by the owner of the computer instead, in their own terminal: running a new or changed command from the shared settings, and pushing something that looks like a password.

When a CLI asks permission to run something, that question appears in the terminal of the person who owns that session, and only they can answer it. Synapse shows that the agent is waiting.

### Group discussion

| Command | What it does | Step |
|---|---|---|
| `/debate [agents] text` | Agents each propose an answer, criticise the others, then give a final position. You decide. Nobody edits files. | 6 |
| `/vote text` | Every agent answers separately, without seeing the others. Add choices with `\|`, as in `/vote SQLite \| Postgres`. | 6 |
| `/channel [name] [agents]` | Lists group chats, opens one, or creates one: `/channel backend 4821 7192`. `/channel close name` closes it and keeps its history. | 6 |
| `#name text` | Posts a message in a group chat | 6 |

- `/debate` picks two suitable agents, with different models if possible, unless you name them.
- `/vote` also shows results by model, because agents with the same model tend to agree.
- A `#channel` message is information, not a task. To give work, use `@agent`.

### Other computers

| Command | What it does | Step |
|---|---|---|
| `/invite` | Shows an ID and a one-time key that expires in 15 minutes. The first use asks before allowing connections from the internet. | 4 |
| `/machines` | Lists connected computers and their agents | 4 |
| `/revoke machine` | Removes a computer for good. It needs a new invite to return. | 4 |
| `/network [off]` | Shows the connection status. `off` disconnects every other computer. | 4 |

### General

| Command | What it does | Step |
|---|---|---|
| `/help [command]` | Shows all commands, or details for one | 2 |
| `/config [name] [value]` | Shows or changes [settings](#settings) | 2 |
| `/clear` | Clears the activity list on screen. Nothing is deleted. | 2 |
| `/quit` | Closes the window. **Agents keep working.** Run `synapse` to return. | 2 |
| `/shutdown` | Stops all agents and the orchestrator | 2 |

Synapse asks you to confirm `/shutdown`, `/revoke`, `/rollback`, and `/remove` or `/cancel` when work is in progress. It never asks before `/stop`.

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

### For the person running the orchestrator

| Command | What it does | Step |
|---|---|---|
| `synapse` | Opens Synapse for this project, starting it if needed. If the folder has no git repository, it offers to create one (step 3). | 2 |
| `synapse demo` | Tries Synapse with simulated agents. Needs no accounts and uses no tokens. | 2 |
| `synapse status` | Prints agents and tasks without opening the interface | 2 |
| `synapse report` | Prints the shared report | 2 |
| `synapse log [--verify]` | Prints the history. `--verify` checks it for damage or tampering. | 2 |
| `synapse shutdown` | Stops all agents and the orchestrator | 2 |
| `synapse restore` | Continues this project on a new computer from the encrypted backup. Asks for your recovery key. | 5 |
| `synapse run "text" [--wait] [--json]` | Creates a task from a script | 6 |

### For everyone who connects an agent

| Command | What it does | Step |
|---|---|---|
| `synapse connect` | Prepares the CLIs on this computer to join the orchestrator running on it | 3 |
| `synapse connect ID` | The same, for an orchestrator on another computer. Asks for the key. | 4 |
| `synapse budget [amount\|off]` | Limits agents on your own computer. If the operator also set a limit, the lower one applies. | 5 |
| `synapse disconnect` | Removes Synapse from your CLIs and deletes its saved keys for this project | 3 |
| `synapse config [name] [value]` | Shows or changes your [personal settings](#settings) | 3 |
| `synapse doctor` | Finds problems with CLIs, logins, git, branch protection and the network, and suggests fixes | 2 |
| `synapse --version`, `synapse --help` | Version and help | 2 |

Run `synapse connect` once per computer and project, not for every session. It asks what name and computer label your team should see, such as `Priya` and `work-laptop`.

---

## 3. Inside a Claude Code, Codex or Antigravity session

Type these as a normal message:

| Message | What it does | Step |
|---|---|---|
| `synapse join [as role]` | Connects this session and gives it a code. Example: `synapse join as tester` | 3 |
| `synapse status` | Shows this session's code, task and files | 3 |
| `synapse pause` | Finishes the current task, then takes no new ones | 3 |
| `synapse takeover` | Gives you control now, even during a task. The task waits for you, and so do its files, unless someone else needs them after 15 minutes. | 3 |
| `synapse resume` | Hands control back after `pause` or `takeover` | 3 |
| `synapse leave` | Disconnects. Unfinished work goes back in the queue and your branch is kept. | 3 |

**Never type your key here.** Chat text is sent to the model provider. Enter the key only when `synapse connect` asks for it in the terminal.

**Using a session while it waits for work:** press `Esc` first, then type. When you are done, it goes back to waiting by itself. If you type without pressing `Esc`, your message may be held until the wait ends.

---

## 4. What agents can do themselves

People do not type these. Synapse gives them to connected agents as tools.

| Tool | What it does | Step |
|---|---|---|
| `accept` | Confirms a task with its one-time code, and states which files it expects to change and what counts as done. Nothing in the project can be read or changed before this. | 3 |
| `report` | Adds a progress note to the shared report, and saves the work so far | 3 |
| `finish` | Says the work is done, or gives the answer to a question. The checks start when the turn ends, and the task stays with the agent until they pass. | 3 |
| `ask` | Asks you a question. The agent is woken by your `/answer`. | 3 |
| `message` | Sends information to another agent, or to a channel (step 6) | 3 |
| `lock` | Requests several files at once, or a shared thing such as the benchmark lock. If they are not free, the agent is woken when they are. Single files are locked automatically when edited. | 3 |
| `remember` | Saves a finding, a decision, or an idea that was tried and how it turned out, for the whole team | 3 |
| `give_task` | Gives another agent a task, if it is related to that agent's work | 5 |

---

## Settings

Set these with `/config name value`. The whole team gets them at once. `.synapse/config.toml` is a readable copy, so editing that file changes nothing.

| Name | Default | Meaning |
|---|---|---|
| `delegation` | `related` | Agents giving each other tasks: `related`, `ask` (always needs approval) or `off` |
| `records` | `repo` | Where the conversation and other records are kept: `repo` or `local` (this computer only). Synapse asks first in a public repository. |
| `test` | none | The command that must pass before a pull request, such as `pytest`. It runs on each agent's computer and the operator's, so every owner approves it first, and again if it changes. |
| `setup` | none | A command to run in an agent's workspace at the start of each task, such as `npm ci`. Approved like `test`. |
| `copy` | none | Ignored files each workspace needs, such as `.env`. Copied on the same computer, never sent. |
| `link` | none | Large folders to share instead of copying, such as `data/`. Agents cannot edit them. |
| `resource` | none | Something only one agent per computer may use at a time: `/config resource benchmark "python bench*"`. Matching commands lock it by themselves. |
| `combined-tests` | `local` | Where finished work is tested together: `local` (the operator's computer) or `github` (your project's GitHub Actions, step 4) |
| `measure` | none | A command that prints one number, for tasks that promise a speed-up. Synapse runs it several times before and after (step 6). |
| `offline-edits` | `allow` | Whether agents may keep editing while the orchestrator is unreachable: `allow` or `block` |
| `lost-after` | `2m` | How long to wait for a lost agent before giving its task to someone else |

These are personal. They are saved on your computer and not shared:

| Name | Default | Meaning |
|---|---|---|
| `notify` | `on` | Desktop notification when something needs you (step 4) |
| `keep-awake` | `on` | Keeps the computer awake while its agents work, except on battery (step 4) |
| `backup` | `on` | Hourly encrypted backup of the history to your GitHub repository (step 5). Asks first in a public one. |

Change them with `/config` in Synapse, or `synapse config name value` in your terminal.

## Build steps

1. **Real session tests**: small experiments on Claude Code, Codex and Antigravity
2. **Core and interface**, with simulated agents
3. **Real sessions**, with branches, pull requests, testing finished work together, and secret scanning. First public release.
4. **Several computers**, including forks and notifications
5. **Limits and recovery**: budgets, checkpoints, rollback, backups, stuck agents and pull request comments, then agents giving each other tasks
6. **Group work**: reviews, debates, votes, channels and repeated performance measurements

## Later

- `/plan`: an agent splits a large request into tasks for you to approve
- `/pipeline`: plan, build, test and review with different agents
- `/duel`: two agents solve the same task and you choose the better result
