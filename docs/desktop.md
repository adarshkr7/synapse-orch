# The desktop app

`synapse desktop` opens Synapse in a window of its own. It shows and does the same as the terminal interface, and both can be open at the same time.

It is a second client of the background process. It makes no decisions about agents or tasks: it shows what the events say, and sends what you type or click as the same commands.

## 1. What is on the screen

```
┌──────────────────────────────────────────────────────────┬──────────────────────┐
│ ✳ shop      Agents 3   Tasks 5   Files 2   Environment … │ Needs you (2)        │
├──────────────────────────────────────────────────────────┤  4821 asks: …        │
│ Ship version 2 of the API                  Open an agent │  [ your answer  ]    │
│ A3 Add login with email     ▬▬ ▬▬ ▭▭ ▭▭ ▭▭ ▭▭  Verifying │                      │
│  ✳  4821 claude-opus          ✳  7192 codex-gpt          │ Ready to merge (1)   │
│     T7 Fix the login bug  ───(     T9 Add rate limits    │  T5 …  [Open]        │
│     adding a test                waiting for src/auth.py ├──────────────────────┤
│                                                          │ 4821 replies: …      │
│                                                          │ Activity             │
│  T10 waits for a free agent                              │  or one agent        │
│ ┌──────────────────────────────────────────────────────┐ │  or one task         │
│ │ Best agent ▾  Type what you want done          Send  │ │                      │
│ └──────────────────────────────────────────────────────┘ │                      │
└──────────────────────────────────────────────────────────┴──────────────────────┘
```

| Part | Why it is there |
|---|---|
| **Field of agents** | The centre of the app. Every agent is drawn as a nerve cell, with its four digits as its name, because those are what you type. |
| **Needs you** | Always visible, on every page of the app, and the only thing in marigold. You answer in place. |
| **Prompts under way** | Above the agents: each prompt that is not finished, with its six steps. You see at a glance how far it is. |
| **Replies** | An answer to a question stays above the activity, in full, until you close it or an hour has passed. |
| **Prompt** | Always at the bottom. The button at its left shows who will get the task. |
| **Right column, lower part** | The activity. Clicking an agent or a task opens it here, so the field stays in view. |
| **Pages** | Agents, tasks, files, environment, report, history, settings and help. |

### The cells

The drawing is made from the agent's code, so an agent always looks the same and no two look alike. The kind of cell shows the CLI, so colour is never the only sign:

| CLI | Cell |
|---|---|
| Claude Code | Stellate: arms in every direction |
| Codex | Pyramidal: a triangle with one long arm |
| Antigravity | Purkinje: a wide fan that grows upwards |
| OpenCode | Bipolar: a slanting spindle with a tree at both ends |

Movement always means something, and nothing else moves:

| You see | It means |
|---|---|
| Signals run through the arms | It is working |
| A turning ring | Its work is being checked |
| Marigold core with a slow pulse | It needs you |
| A line to another cell that ends in a gap | It waits for a file that the other one holds |
| Two bars, a square, only an outline | Paused, stopped, closed |
| A light travels from the prompt to a cell | That agent got the task |

The signals come in short waves: one when something changes, and one every few seconds while the agent works. Movement without a pause would keep the processor busy all day, because the web view draws the whole window again for every step. For the same reason at most 20 cells move at once: when more agents work, they take turns.

With "reduce motion" switched on, the same signs stand still. They also stand still while the window is hidden or Synapse is not reachable. Everything a cell shows is also written next to it.

### The steps of a prompt

Each prompt has a line of six segments, drawn like the sheath of a nerve fibre: plan, work, verify, grade, you, learn. The signal runs from your prompt to your review.

| Segment | Meaning |
|---|---|
| Filled | Done |
| Filled in part, with a slow signal | Under way. The words next to the line say what is happening and who does it. |
| Outline | Not yet |
| Only a thin thread | Left out. The reason is shown when you open the prompt. |
| Marigold | It is your turn |

Clicking the line opens the prompt in the right column: every step with who did it and what they said, the tasks, the grade and the score. In the list of tasks and on the cards for merging, each task says **verified** and by whom, or **not verified** and why. The two never differ only in colour.

### Effort

Choose how hard an agent thinks when you open it, or later in its details. Only levels that its model has are offered. A change takes effect with its next task. What each step of the workflow should get is a setting.

### When space is short

- The field chooses the number of columns itself. Few agents are drawn large, with their latest steps; many are drawn small. If they still do not fit, the field scrolls.
- Next to the name, the least important part gives way first: the computer, then "simulated", then the time. The four digits and the status always stay.
- Of more than three prompts under way, two are shown: first the ones that need you, then the newest. All of them are on the page "Tasks".
- Tasks of the same prompt that are ready to merge share one card, so its grade and score are said once.
- Of more than three tasks that are ready to merge, only the first ones are listed, so that a question is never pushed out of sight.

### The compact view

For many agents. The switch **Compact** above the field turns it on and off, and the choice is kept.

- **Everyone at once.** Each agent is its cell, its four digits and one word: the task it works on, or its status. The size follows from the space, so that 100 agents fit into a normal window. Only when a cell would be too small to recognise does the field scroll.
- **An agent keeps its place** while its status changes, so you can find it again without reading.
- **Counts instead of searching.** A row above the field shows how many agents work, wait, need you or are idle. A click shows only those.
- **What needs you stands out** as a marigold tile. Idle agents are paler.
- **Details on demand.** Pointing at an agent shows its task and what it is doing. A click opens it at the right, and the right mouse button opens its menu.
- **The activity is grouped.** The same kind of news within one minute becomes one line, such as "38 agents started a task". Clicking it shows the single lines. Questions, answers, problems and messages always stay lines of their own.

### Keyboard

| Key | Does |
|---|---|
| Any letter | Goes to the prompt, wherever you are |
| `Enter`, `Shift+Enter` | Send, new line. The same in every dialog |
| `Tab` | Completes agents and commands in the prompt, and otherwise moves on |
| `Up`, `Down` | Earlier prompts, or the choice in a list |
| Arrow keys | In the compact view, from agent to agent. `Enter` opens one |
| `Esc` | Closes what is open, then goes back to the agents |

A question about something that cannot be taken back starts on "No", so that one `Enter` too many does nothing.

### Look

- **Symbol:** four agents, one in each colour, reach for the same signal. The drawings are [logo.svg](logo.svg) and, for small sizes, [small-logo.svg](small-logo.svg). The terminal shows it with line characters.
- **Colours:** one flat, quiet ground with no picture behind it, in graphite, petrol or midnight, each light and dark. Graphite is the default: it is neutral, so the only colours are those of the agents. Marigold is reserved for what needs you. Each CLI keeps the hue it has in the terminal.
- **Type:** Manrope, one variable font, shipped with the app. Commands, paths and settings use the system's monospaced font.
- **Glass:** only what floats above something is glass: the prompt, below which agents and pages pass, menus and dialogs. Everything else lies flat on the ground. "Needs you" is a solid marigold card.
- **The colour, glass or solid** and **dark or light** are chosen with the switch at the top. Dark and light follow the system until then. If the system asks for less transparency or more contrast, everything is solid.

### The page "Environment"

Here you manage the project's `.env` files, without an editor. The rules behind it are in [ARCHITECTURE.md, section 7](../ARCHITECTURE.md#environment-files).

- **One block per file, one row per variable.** Values are hidden behind dots, always eight of them, so that they do not tell how long a value is.
- **"Agents get"** has three choices: nothing, a test value, the real value. Every new variable starts with nothing. If the value you choose does not exist yet, the app asks for it.
- **Add, change and delete.** Changing the real value or deleting changes your own file, and the app says so. Deleting asks first.
- **Names from the example file** that no `.env` file sets are listed with a button to add them.
- **Notices** tell you if git does not ignore a file. A file that is in git is only listed, because it cannot be changed here.
- **When an agent asks for a variable,** "Needs you" has no field for an answer, because answers are recorded. "Choose a value" opens this page at that variable. The agent goes on by itself as soon as it gets something.

A value is never in the page unless you asked for that one, and it does not stay ([section 3](#3-security)).

## 2. How it talks to the background process

```mermaid
flowchart LR
  PAGE["Page in the window"] -->|"a short list of calls"| APP["Desktop process"]
  APP -->|"only what changed"| PAGE
  APP <-->|"wire.py, with the secret"| CORE["Synapse process"]
  TUI["Terminal interface"] <--> CORE
```

- **The desktop process holds the state**, built from events by the same `State.apply` as everywhere else. It follows events and reconnects in the same way as the terminal interface.
- **The page gets only what changed.** Events are collected for a moment, the affected agents and tasks are compared with what the page already has, and the differences are sent. A long history is read once, and the page only ever holds its newest part. With 50,000 events a project opened in about 1.5 seconds, and the window stayed smooth.
- **Commands go through the same `Console`** as in the terminal, also when you click. So wording, refusals and questions such as "Remove it?" are the same in both.
- **Texts come from `views.py`.** Its colours are translated into names, so that both light and dark have enough contrast.
- **When the background process stops unexpectedly,** the app says so, dims the field, starts it again and carries on. After `/shutdown` it says that Synapse has ended and offers to start it again.
- **Closing the window ends nothing.** The agents go on, as with the terminal interface.

## 3. Security

Agents may have read a hostile page or issue, so everything they write is treated as hostile. One string that ran as a program in this window could approve its own request.

1. **Text stays text.** The page has one function that creates elements, and it only sets text. There is no `innerHTML`, and the browser is told to refuse it.
2. **Strict Content-Security-Policy:** only the app's own files, nothing inline, nothing from the internet.
3. **The page can call only the functions in one list.** pywebview's own bridge is left empty, so a page from elsewhere would find nothing to call.
4. **The secret never reaches the page.** Neither does any file path that it could choose freely: projects are opened by picking them in the system's folder window or from the list of recent ones.
5. **No navigation away.** The window refuses to load anything but its own address. On Windows and macOS the web view itself enforces this; on Linux the app returns to its own page. A pull request opens in your normal browser. The page only names the task; the address comes from the state and must be `https`.
6. **The page is served on 127.0.0.1 only.** Every address contains a random token that is new at each start, and `Host`, `Origin` and `Sec-Fetch-Site` are checked, so other websites and other users' programs are refused.
8. **Values from `.env` come one at a time.** The list of variables has names only. A value reaches the page as the direct answer to a click on that variable, and in no other way: not in the stream, a title, a log or a message. It leaves the page when you hide it, go to another page or project, when the window has been hidden for a minute, and after 60 seconds at the latest. The field in which you change a value counts from the last key you pressed; then its window closes and nothing is saved.

## 4. First start and choosing a project

Started inside a project, the app opens that one. Otherwise it shows the projects you used recently, a folder picker, and the demo.

In a new project it asks the same as `synapse` does in the terminal, one step at a time: create a repository, make the first commit (with files over 50 MB and anything that looks like a password pointed out), and connect the CLIs.

The recent projects are read from Synapse's own folder. The only thing the app stores itself is `~/.synapse/desktop.json`: dark or light, glass or solid, compact or not, and the size of the window.

## 5. Files

```
src/synapse/desktop/
  __init__.py   main(): what "synapse desktop" calls
  start_menu.py the entry in the Start menu of Windows: "synapse desktop icon"
  window.py     the system's window: icon, title bar, folder picker, no navigation
  server.py     serves the page and its calls, and nobody else
  app.py        the functions that the page may call, and which screen is shown
  session.py    one open project: follows events, runs commands
  picture.py    the state as data for the page, and what changed since last time
  project.py    recent projects and the steps of a first start
  page/
    logo.png, logo.ico   the symbol, for macOS and Linux, and for Windows
    small-logo.png       a simpler drawing of it, for 48 pixels and less
    index.html  app.css  *.js  fonts/
```

There is no build step. `pywebview` is the only extra dependency (`synapse-orch[desktop]`). It uses WebView2 on Windows, and the system's own web view on macOS and Linux.

## 6. Tests

`tests/test_desktop.py` starts the real background process with simulated agents and never shows a window. It covers who may talk to the app, the list of calls, using a project from start to end, the steps of a prompt, replies, questions and decisions, a crash of the background process, the first start and choosing a project, and the entry in the Start menu.

Two tests load the real page in a hidden window. One looks for values from `.env` that stay longer than they may. The other fills every place with hostile text: names of files, questions, prompts, replies, tasks, answers and errors. That one fails if any of it becomes part of the page, or if the page can be led elsewhere. Without `pywebview` the file is skipped.

So far the app has been tried on Windows 11 only. What is different on a Mac, and how to build Synapse.app: [macos.md](macos.md).
