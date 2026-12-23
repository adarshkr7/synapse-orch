# Synapse architecture

> **For later.** This is the full design, with several computers and group features. What is being built now is the laptop version: [../../ARCHITECTURE.md](../../ARCHITECTURE.md).

Synapse lets coding agents from different vendors, on different computers, work in one GitHub repository as a team.

- **One person, the operator, runs the orchestrator.** It has the terminal interface and makes every decision.
- **Everyone else runs a small connector.** They open Claude Code, Codex or Antigravity as usual, then join with an ID and key.
- **The operator can also start agents from Synapse**, choosing the CLI and model. They open in visible terminal windows.

The CLIs think and write code. Everything between them is Synapse's own engineering: ordering, scheduling, locking, routing, networking and recovery.

**How to read this document.** [Section 3](#3-the-pipeline) is the whole pipeline on one page. Every later section explains one part of it. Each question has one answer. What has been tested is listed in [section 16](#16-what-has-been-tested), and what has not in [section 17](#17-not-tested-yet).

## 1. Rules that must never break

1. **Nothing recorded is lost.** Once Synapse confirms something, a crash cannot undo it.
2. **One lock per file.** Two agents never hold the lock on the same file.
3. **One owner per task.** Late requests from an agent that lost its task are refused.
4. **Synapse never merges.** Only a person changes `main`.
5. **Synapse never sends a login anywhere.** Each computer uses its own CLI and GitHub logins.
6. **The computer's owner is in charge.** The orchestrator cannot loosen a CLI's permissions on someone else's computer.
7. **Every decision can be explained.** Synapse can always say why an agent got a task or was refused a file.

## 2. The parts

```mermaid
flowchart TB
  subgraph HOST["Operator's computer"]
    TUI["Terminal interface"]
    ORCH["Orchestrator"]
    LOG[("Event log")]
    BR1["Bridge"]
    S1["CLI sessions"]
    TUI <--> ORCH
    ORCH --> LOG
    BR1 <--> ORCH
    S1 <--> BR1
  end
  subgraph REMOTE["Teammate's computer"]
    BR2["Bridge"]
    S2["CLI sessions"]
    S2 <--> BR2
  end
  GH[("GitHub")]
  BR2 <-->|"encrypted connection"| ORCH
  BR1 -->|"work branches"| GH
  BR2 -->|"work branches"| GH
  ORCH -->|"pull requests"| GH
```

| Part | How many | Job | GitHub login it uses |
|---|---|---|---|
| **Orchestrator** | One per project | Decides everything, keeps the event log, runs the final checks, opens pull requests | The operator's |
| **Bridge** | One per project on each computer | Workspaces, saving, secret scan, tests, pushing work branches, the connection to the orchestrator | That computer's owner's |
| **Hook helper** | Started by the CLI for each event | Asks the bridge "may this happen?" before every tool call, and waits for work between turns | None |
| **Session link** | One per session, started by the CLI | Gives the agent its Synapse tools: `accept`, `finish`, `lock` and others | None |
| **Terminal interface** | One | Shows everything and sends commands. Holds no logic. | None |

Code travels only through GitHub. Tasks, locks and progress travel only through the live connection.

**All hooks go through the helper, on every CLI.** An agent can call MCP tools itself, so nothing used for permission checks is one. That leaves the agent nothing to call to approve its own edits. The helper is a small compiled program that takes 27 ms per check on the test laptop. A slower Python version is used where no compiled one exists.

## 3. The pipeline

```mermaid
sequenceDiagram
  actor You
  participant O as Orchestrator
  participant B as Bridge
  participant A as Agent
  participant G as GitHub
  A->>B: turn ended, waiting for work
  You->>O: Fix the login bug
  O->>O: save as T7, choose the agent
  B->>B: prepare the workspace
  O->>A: offer T7 with a one-time code
  A->>O: accept, with files and what counts as done
  O-->>A: accepted, files locked
  loop every tool call
    A->>B: may I?
    B->>O: only if a new lock is needed
    B-->>A: yes, or no with the reason
  end
  A->>O: finish, then ends its turn
  B->>B: scan, commit, merge main, test
  B->>G: push work branch
  O->>O: check that exact commit, alone and with other finished work
  O->>G: open pull request
  You->>G: merge
```

| # | Step | Where | What happens | If it goes wrong |
|---|---|---|---|---|
| 1 | **Ask** | Orchestrator | Your prompt is saved as a task before anything else happens. | After a crash it is still there. |
| 2 | **Choose** | Orchestrator | The router picks a free agent ([section 6](#6-choosing-the-agent)). | No suitable agent: the task waits and you see why. |
| 3 | **Offer** | Agent's session | The bridge prepares the workspace on a new work branch, including the project's `setup` command. Then the waiting session receives the task, the workspace path and a one-time code. | `setup` fails: the task is held with the error. Not accepted within 2 minutes of being shown: offered again. After 2 misses the agent is paused, its owner is told, and the task goes to another agent. |
| 4 | **Accept** | Bridge | The agent calls `accept` with the code, the files it expects to change, and what counts as done. The named files that are free are locked, and the agent is told who holds the others. | An old or repeated code is refused. |
| 5 | **Work** | Agent's session | Every tool call is checked first ([section 7](#7-keeping-agents-apart)). | A refusal always says what to do instead. |
| 6 | **Need a locked file** | Agent's session | The edit is refused. The agent does its other parts, then calls `lock` and ends its turn. It is woken when the file is free, with the newest finished version already in its workspace. | Two agents waiting for each other: the newer request gives way. |
| 7 | **Save** | Bridge | On every `report`, before every merge into the workspace, and every 10 minutes if files changed, work is scanned for secrets, committed and pushed to the work branch. | The scan finds something: nothing is committed, and the agent must remove it. |
| 8 | **Finish** | Agent's session | The agent calls `finish`. From then on every tool call is refused, and the checks start when its turn ends. It keeps its task, workspace and locks while they run. | It ends its turn without finishing: it is reminded 3 times, then the task is held and you are told. |
| 9 | **Check, part 1** | Bridge | Lock any changed file that is not locked yet, scan, commit, push, merge the latest `main`, run the tests. | The task goes back to the same agent with the exact reason. |
| 10 | **Check, part 2** | Orchestrator | On the pushed commit only: every changed file was locked by this task, it merges with `main`, and it passes the tests **together with all other finished work** ([section 8](#8-checks)). | Same. After 5 failed rounds the task is held and you are told. |
| 11 | **Passed** | Orchestrator | Locks are freed and the agent is free for its next task. | |
| 12 | **Pull request** | Orchestrator | If everything it builds on is merged, `synapse/T7` is moved to the checked commit and the pull request opens. Otherwise it waits for that. | After a crash, GitHub is asked whether it exists before trying again. |
| 13 | **You decide** | GitHub | Merge with any method: the task is done. Close it: the task is cancelled. Ask for changes: it goes back to its agent. | You merge or close it while its agent is changing it: that counts at once. The agent is stopped, and its newer work appears in `/approvals`. |
| 14 | **After a merge** | Orchestrator | Tasks built on it get the new `main`, are checked again, and their pull requests open. Records are saved. | An open pull request now conflicts: that task goes back to its agent. |

**One way to wait.** An agent never waits inside a tool call, because those can time out. It ends its turn, and the hook that runs at the end of a turn holds the session, using no tokens. The next task, a freed file, an answer from you and a failed check all arrive this way.

**One task at a time.** An agent has one workspace and one task until that task has passed its checks.

## 4. States

### Tasks

```mermaid
stateDiagram-v2
  [*] --> Queued
  Queued --> Offered: agent chosen
  Offered --> Active: accept
  Offered --> Queued: not accepted
  Active --> Checking: finish
  Active --> Queued: agent lost, reassigned, or gave way
  Active --> Held: stopped or stuck
  Active --> Done: question answered or nothing changed
  Checking --> Queued: check failed
  Checking --> Held: failed 5 times, or tests were already broken
  Checking --> Passed: all checks passed
  Passed --> InReview: pull request opened
  Passed --> Queued: update or rebuild failed
  Passed --> Checking: checked again
  InReview --> Checking: checked again
  InReview --> Done: you merge
  InReview --> Queued: changes needed
  InReview --> Held: sent back 5 times
  InReview --> Cancelled: you close it
  Held --> Queued: resume, retry or approve
  Queued --> Held: needs you
```

Not drawn: `/cancel` moves any unfinished task to Cancelled and closes its pull request. A pull request that you merge or close ends its task in every state. "Checked again" repeats part 2 only.

- **Held** always has a reason and means "waiting for you". The one exception is a task held because the tests were already broken: it is tried again by itself when `main` changes.
- **Queued to Held** happens when a task needs your approval, its setup failed, or a task it waited for was cancelled.
- **A failed check** returns the task to its agent straight away, even if that agent is paused. The agent keeps its workspace and locks. If it was stopped during the checks, the task is held instead.
- **A task sent back from a pull request** first waits for its own agent to be free, and is that agent's next task. If the agent is paused, stopped or gone, anyone can take it.
- **A new attempt continues from the newest version of the work.** If the agent's workspace already holds this task, it is used exactly as it is, including edits that are not saved yet. Otherwise the last save is used.
- **Attempt numbers only go up.** They rise with every offer, and whenever a task leaves its agent. Every request carries one, and an old one is refused. This enforces rule 3.
- **Questions** (`@all`, `/review`, debates, votes) get a workspace at the latest `main`, or at the commit under review. The answer is the text given to `finish`. Then the task is done. The same applies to a task that changed no files.

**Three things send an open pull request back:** a teammate's review that requests changes, a failed GitHub check, or a conflict with `main`. Other comments are shown to you and do not restart work. Each commit can be sent back only once, and these rounds count towards the limit of 5, so a check that can never pass does not run all night. To send something back yourself, use `/retry T7` with your comments, because GitHub does not let people request changes on pull requests opened with their own account.

### Agents

| State | Meaning |
|---|---|
| Idle | Waiting for work |
| Working | Has a task |
| Waiting | For a file, an answer from you, its checks, or its owner's permission. The reason is always shown. |
| With its owner | The owner typed in the session. Their request comes first. |
| Stopped | By `/stop`. Every request from it is refused until `/resume`. |

Two separate yes/no marks can apply in any state: **connected** and **paused**. Paused means it finishes its task and gets no new one.

An agent's code is its model name plus four digits, such as `claude-opus-4821`. The digits are unique in the project and never reused. A session that reconnects keeps its code. The owner's name and computer are shown everywhere the agent is, and are tied to that computer's key, so they cannot be faked.

## 5. The event log

The orchestrator's core is a single-threaded loop. It takes one request at a time, decides, **saves the decision to disk, and only then** applies it and tells anyone. That order is what makes rule 1 true.

- **Each record** has a number, time, kind, details, format version, leader number, and a hash covering the record before it. Damage breaks the chain and is found at startup.
- **State is only ever computed by replaying the log**, through one function that uses no clock, no randomness and no files. The same log always gives the same state.
- **The interface runs the same function**, so `/brief` needs no network request, and the report writes itself.
- **Slow work never runs in the loop.** Git, tests and GitHub calls run beside it, so they cannot delay a lock or a `/stop`.
- **Actions on GitHub** are recorded before and after. After a crash, Synapse asks GitHub what happened before doing anything again.
- **Storage** is SQLite, writing through to disk on every commit. If replay gets slow, snapshots are added and the full log is kept.

The log is kept in `~/.synapse/`, not in the repository folder, because common cleanup commands such as `git clean -fdx` would delete it there.

## 6. Choosing the agent

No model call is used, so routing is instant, free and repeatable.

1. **Who can?** Connected, idle, not paused or stopped, and within budget. `@agent` limits it to one.
2. **Who fits?** A score from 0 to 1:

```
score = 0.6 * files     recently changed the files involved
      + 0.3 * role      its /role description matches
      + 0.1 * words     its recent work uses the same words (BM25)
      - 0.2             if another agent holds one of those files
```

   The **files involved** are those named in the prompt and those changed by tasks it depends on. If there are none, that part is 0.

3. **Match.** All free agents and ready tasks are matched together, and the best overall combination wins.
4. **Wait for an expert, but not forever.** A task waits for a busy agent only if that agent scores at least 0.3 higher than the best free one, and only up to a deadline:

| Priority | Urgent | High | Normal | Low |
|---|---|---|---|---|
| Longest wait | none | 2 min | 5 min | 20 min |

The deadline starts when the task first becomes ready and never restarts. Overdue tasks go first, earliest deadline first, so every task starts as long as a suitable agent becomes free. Synapse never guesses how long a task will take.

Every choice shows its reasons, and `@4821` or `/assign` always overrides it. The numbers above are starting values. Results are recorded, and the values change only after many tasks.

## 7. Keeping agents apart

### Workspaces

Each agent works in its own git worktree, `.synapse/local/worktrees/<agent>/`. It is prepared when the agent joins and reused for every task, because creating one took 8 seconds in a 5,000-file project and reusing it 0.3.

- **It is inside the repository** because a CLI's sandbox may only allow writes below the folder it was opened in.
- **Your own checkout is never touched.** Sessions are opened there, but reading, editing and running commands for a task happen only in the workspace.
- **Setup.** Git puts only tracked files into a worktree, so projects can add what is missing: `setup` (a command such as `npm ci`, run at the start of each task, and before tests that follow a merge), `copy` (ignored files such as `.env`) and `link` (large folders such as `data/`, shared and read-only for agents). Copied and linked paths are added to git's local ignore list, so they can never be committed. The workspace for combined tests gets the same setup.
- **Nothing is left behind.** Before a workspace changes to another task, anything unsaved is saved to the old task's branch. If the scan finds a secret there, that workspace is not used until its owner has dealt with it.
- **Removal.** Links are removed first, then the worktree. In a test, removing a worktree that still had a link **deleted the original folder's contents**.

### The gate

Before every tool call, the helper asks the bridge. The bridge answers from what the orchestrator has told it, and only contacts the orchestrator when a new lock is needed. These are all the rules:

| Tool call | Allowed when |
|---|---|
| Anything in the project, before `accept` | Never. The workspace may still change at that moment. |
| Read | The path is in the agent's own workspace, in a linked folder, or outside the project. Never `~/.synapse/`. |
| Edit | The path is in its own workspace, not in `.synapse/`, the agent holds or gets the lock, and it has seen the newest version |
| Command | It starts with `cd` to its own workspace, and is not a git or `gh` command that changes something |
| Anything, when stopped or after `finish` | Never |

**Synapse does all committing, branching and pushing.** Agents only edit files and run commands.

**Seen the newest version.** If a file changed since the agent last read it, its first edit is refused with "read it again". Without this rule, Antigravity overwrote Claude's finished change with an old copy in our test.

**Sessions that have not joined are never restricted.** The helper sees that and says yes.

**If the check itself breaks,** the helper starts the bridge if it is not running. If that fails too, it still answers "no", and Claude Code is set to block when a hook fails. Codex and Antigravity continue if a hook crashes completely, and command text can be disguised. The checks in section 8 catch what gets through, because they look at what was really pushed.

When the owner types their own request, these rules apply only to `.synapse/local/`. Everywhere else, the session behaves as if Synapse were not installed.

### Locks

- **Single files only.** Folders, patterns and descriptions in `accept` are information, not locks.
- **Reading needs no lock**, because everyone has their own copy.
- **Real paths.** Different spellings, letter case or symbolic links lead to the same lock.
- **Automatic.** The first edit of a file locks it. `lock` asks for several at once, and gives all or none.
- **First come, first served.** Someone already waiting goes first.
- **Numbered.** Each lock has a number that only goes up.
- **Freed** when the task has passed its checks, or leaves its agent for any reason. After `/stop` they are freed only when the session has really ended, so two agents can never both believe they have the file.
- **Taken back only with confirmation.** Because the bridge answers from its own copy, the orchestrator gives a file to someone else only after the bridge has confirmed that it stopped allowing edits, or after its computer counts as lost ([section 11](#11-the-network)).
- **Waiting in a circle.** Synapse looks for loops whenever someone starts waiting. The newest request gives way: its work is saved, its locks are freed, and it continues after the other task.
- **Waiting for a person.** If an agent has waited 15 minutes for any person (a permission, an answer, a merge) and someone else needs its files, its task is held and the files are freed.

**A lock comes with the newest finished version.** If finished work that is not merged yet changed the file, that work is first merged into the workspace. The task is now **built on** the other one.

**Building on someone's work includes keeping its promise.** The agent is told what the earlier task was asked to do, and that it must stay true. Without this, Antigravity fixed a failing test by weakening Claude's change.

At most 3 unmerged tasks can be stacked. Beyond that, a task waits for a merge.

**The lower task goes first.** If T9 is built on T7 and T7 is sent back, T9 stops counting as finished. T7 can take any file it needs, without T9's changes, and is not tested against T9. When T7 passes again, T9 takes in the new version and is checked again. If it no longer fits, it goes back to its agent. So two tasks can never wait for each other's merge.

**Shared things that are not files**, such as a benchmark, the GPU or a test database, can be named in the settings and are locked the same way. `/config resource benchmark "python bench*"` allows one agent per computer at a time to run matching commands. The lock ends with the command. Each agent also gets its own port number in its briefing.

## 8. Checks

**Part 1, on the agent's computer.** In this order:

1. Lock every file the task changed that has no lock now, such as one changed by a shell command. If someone else holds it, the task goes back to the agent, which calls `lock` and waits as usual.
2. Scan for keys and passwords. If something is found, the task goes back to the agent. **Nothing is ever committed before it is scanned**, and only the bridge commits, so a secret cannot get into the history. A false alarm can only be allowed by the owner of that computer.
3. Commit and push the work branch.
4. Merge the latest `main`, push, and run the project's tests.

**Part 2, on the operator's computer**, looking only at what GitHub received and not at what the agent says:

1. Every file the task changed was locked by the task, in this attempt or an earlier one. "Changed" means in its own commits. What Synapse merged in does not count.
2. It merges with the latest `main`.
3. **It passes the tests together with all other finished, unmerged work.** Two changes can each pass alone, merge without conflict and still break each other.

Tasks go through part 2 one at a time, in the order they finish. A result counts for one exact commit.

**When tests fail,** in either part:

1. The tests run again on the same code. If they pass now, they are unreliable. That is reported to you, and nobody is blamed.
2. The tests run without this task. If they still fail, the problem was there before. The task is held with that reason, and tried again by itself when `main` changes. Checking continues with the next task, so a task that repairs the problem can pass.
3. Otherwise the task goes back to its agent. In part 2, the finished work it clashes with is merged into its workspace first, so the agent can see and fix the clash. Always the task that finished last goes back.

**When a merge conflicts,** the task goes back to its agent with both versions marked in the file. `finish` is refused while any mark is left. This is the same for every merge into a workspace, and it needs no git knowledge from the agent.

**Commands that come from the project's settings** (`test`, `setup`, `resource`) and the `copy` and `link` lists run or act on teammates' computers. Each computer's owner approves them the first time and whenever they change. Paths must be inside the project.

**Where combined tests run.** They run code written by other people's agents on the operator's computer. Synapse says so before the first computer is invited. `/config combined-tests github` avoids that: the combined work is pushed to the branch `synapse/check`, and the result of the project's own GitHub Actions on that commit is used.

**Performance tasks need more than one good number.** If the project sets `measure`, a command that prints one number, a task that promises a speed-up is measured 5 times before and 5 times after, alternating, one measurement at a time per computer. It counts only if the gain is at least twice the normal variation. Otherwise it is reported as "no clear difference".

## 9. Pull requests

**Branches**

| Branch | Written by | Purpose |
|---|---|---|
| `synapse/work/T7-1` | The bridge | Saves for attempt 1. Each attempt has its own, so a late computer cannot disturb the current one. |
| `synapse/T7` | The orchestrator | The pull request. It only ever moves to a commit that passed every check. |
| `synapse/check` | The orchestrator | Combined work for GitHub Actions, only if you choose that |
| `synapse/records` | The orchestrator | The project's records (section 13) |

**The orchestrator opens every pull request**, always against `main`, with the operator's GitHub login. The description lists the agent, its owner, what counted as done, the test result and which other tasks it was tested with.

**A pull request opens only when everything it is built on is merged.** So each one shows only its own changes, and they cannot be merged in the wrong order. `/pr` also lists finished tasks that are waiting for this.

**After you merge,** tasks built on it take in the new `main`. Squash and rebase merges replace commits, which makes git report conflicts that are not real, or drop a change without saying so. Synapse avoids both by telling git exactly what the two sides already share: the old `main` plus the merged work. All three of GitHub's merge methods worked this way in local git. Other open pull requests are left alone unless they now conflict.

**After you close one without merging,** the task is cancelled. Every task built on it is rebuilt from the current `main` plus only its own commits, so rejected work never reaches `main` through another task. Finished ones are rebuilt and tested at once. Ones still being worked on go back to their agent in the rebuilt form. A task that was waiting for the cancelled one and had not started is held.

Synapse looks at open pull requests about once a minute. Work branches are deleted after the merge. Branches of cancelled tasks are kept.

**A folder without git:** `synapse` offers to create a repository, and to leave out large files, because GitHub refuses files over 100 MB.

**Without GitHub,** Synapse works on one computer. "Passed" tasks are listed in `/pr`, you merge their branches with git, and a task is done when `main` contains it.

## 10. Sessions

### Joining

Once per computer and project, in a normal terminal:

```
synapse connect SYN-82KD-19XZ
Key: ********
```

Then type `synapse join` in any Claude Code, Codex or Antigravity session opened in the project. For the operator, `synapse` does the first step by itself, and `/add` opens sessions that have already joined.

- **The key is typed in the terminal, never in the chat**, because chat text goes to the model provider.
- **`synapse connect` adds hooks and tools for this project only**, in files that git ignores. If the project already tracks such a file, the user's own settings for that CLI are used instead, limited to this folder. `synapse disconnect` removes exactly what was added.
- **The CLIs may ask the owner once** to trust the new hooks and tools.
- **How Synapse knows which session is calling a tool:** the one-time code in each offer ties the tools to that session.
- **The bridge** starts with the first session and stops 10 minutes after the last one. On the operator's computer it runs as long as the orchestrator does, and restarts it if it crashes.

### What each CLI provides

| Synapse needs to | Claude Code | Codex | Antigravity |
|---|---|---|---|
| Notice `synapse join` | `UserPromptSubmit` | `UserPromptSubmit` | `PreInvocation` |
| Refuse a tool call | `PreToolUse` | `PreToolUse` | `PreToolUse` |
| Hold the session and give work | `Stop` | `Stop` | `Stop` |
| Notice that the conversation was shortened | `SessionStart` | `SessionStart` | No signal |
| Notice it ran out of quota | `StopFailure` | No signal found | No signal found |

Where there is no signal, a general rule covers it: the briefing is repeated with every task, and the stuck rule below catches the rest. Adding a CLI means writing one translator for its hook format.

### Stop and resume

`/stop` takes effect in this order:

1. Every further request from the agent is refused.
2. For sessions Synapse opened, the CLI process is ended at once. In other sessions the agent is stopped at its next step, so a long command finishes first. The interface shows "stopping" until then.
3. The bridge saves the work, the locks are freed, and the task is held.

`/resume` reopens **the same conversation** and offers the task again. All three CLIs continued correctly this way. If a session's owner closed it, they are asked to reopen it.

Checks that are already running finish. `/shutdown` stops everyone, saves the records and a backup, and exits. Tasks stay held until `/resume all`.

### The owner using their session

- **Press Esc, then type.** The session is free at once. When that turn ends, it goes back to waiting.
- **Typing without Esc** may be held until the wait ends. If a task arrives at the same moment and is ignored, it is offered again.
- **`synapse takeover`** gives the owner control even during a task. The task and its locks wait for `synapse resume`, under the 15-minute rule in section 7.

### Stuck, silent or gone

| Sign | What Synapse does |
|---|---|
| The same command fails 3 times with the same error, or a file is changed back twice | Tells the agent once. If it continues, the task is held. |
| Nothing for 15 minutes, with no command running and no reason to wait | Same |
| The session's process ends | The task goes back in the queue, continuing from the last save. A session can end without telling its hooks, so the bridge watches the process itself. |
| Its CLI says it is out of quota | The work is saved, the task goes back in the queue, and the agent is paused until `/resume`. |
| Its computer is unreachable | See section 11 |

You get a desktop notification when something needs you. The bridge keeps a computer awake while its agents work, except on battery.

## 11. The network

### Finding and joining

The ID **finds** the orchestrator. The key **lets a computer in**.

1. The orchestrator's current address is stored in the repository under a hidden git reference, `refs/synapse/leader`, encrypted with the ID and signed.
2. `/invite` creates a random 128-bit key that works once and expires in 15 minutes.
3. Both sides prove that they know the key, tied to that exact connection. Then each stores the other's permanent public key, and the invite is no longer needed.
4. `/revoke` removes one computer and cuts its connection at once.

Traffic is encrypted end to end, so a tunnel provider sees only scrambled data. The cryptography comes from a reviewed library.

The connection goes through a free Cloudflare tunnel by default. The same connection also works over a local network or a small relay you host yourself.

### Delivery

Messages are numbered, kept until confirmed, and sent again after a reconnect. The orchestrator stores the last number it handled together with the effects, so every message takes effect **exactly once**.

### When something fails

A heartbeat runs every 5 seconds. A computer counts as unreachable after 20 seconds and lost after 2 more minutes.

| Failure | What happens |
|---|---|
| Short network drop | Agents keep working. Messages are stored and sent later. |
| Computer lost | Its tasks go back in the queue, continuing from their last save. Its locks are freed. |
| It returns too late | Its attempt number is old, so its requests are refused. Its unfinished work appears in `/approvals`, where you can use it or leave it. |
| Orchestrator crashes | It restarts and replays the log. Everyone gets the full 2 minutes to return. |
| Orchestrator's computer wakes from sleep | Same as a restart, so nobody is wrongly counted as lost. |
| Orchestrator is off for hours | Agents finish their current task and wait. |

**Editing while disconnected** is allowed and marked unconfirmed. When the connection returns, the bridge asks for locks on everything that was changed. If someone else has a file, the agent waits, gets that version, and fits its work to it.

### Moving the orchestrator to another computer

An encrypted backup goes to the hidden reference every hour, at shutdown, and after `/revoke`. Each contains only what is new, plus the orchestrator's identity key. The recovery key is shown once, during setup. In a public repository, Synapse asks first.

If the old computer still works, run `/shutdown` there first. That makes a fresh backup, so nothing is lost. `synapse restore` on the other computer then:

1. Takes over by raising the **leader number** on the hidden reference. Git accepts only one update, so two computers cannot both take over. The old orchestrator looks at this reference once a minute, and before it opens or moves a pull request. When it sees a higher number, it stops itself. If other computers have joined and it cannot reach GitHub, it gives out no new work until it can.
2. Reads all Synapse branches and pull requests from GitHub, and continues task numbers after the highest one.
3. Waits 2 minutes before giving out work, which is longer than the old one needs to notice. In that time each bridge reports its current tasks, locks and commits.

Attempt, lock and message numbers are compared together with the leader number, so numbers used after the last backup cannot be confused with new ones. Bridges obey only the highest leader number they have seen. At worst, one hour of history is lost, and no code.

### Versions

Both sides state their version when connecting. The orchestrator accepts the current and the previous one, and otherwise says which side to update. An older Synapse refuses to open a newer log.

### People without write access

They work from their own fork, and their bridge pushes there. Their code is not run, tested or built on by anyone else until you approve it in `/approvals`. An approval covers one exact commit, so new code needs a new one. The orchestrator then copies that commit to a branch in the main repository and continues as usual.

## 12. What agents know

**The briefing.** Each task comes with the goal, the task, who is working nearby, which files to avoid, what the work it builds on must keep true, and relevant notes. It has a size limit. After a CLI shortens a conversation, the briefing is sent again.

**Notes from other agents are information, not instructions**, and are marked that way. This lowers the risk of hostile text spreading between agents, but cannot remove it. That is why approvals and merging stay with people.

**Ideas that failed.** Agents record what they tried, the result and the evidence. Similar entries are included in later briefings. A failed idea may be tried again only if the agent says what is different.

**Questions to you.** `ask` puts a question in `/approvals`. The agent ends its turn and is woken by `/answer`.

**Agents giving each other tasks.** Allowed if the task is related to what the receiving agent is doing, judged by facts: its accepted files, its locks, and what it recently changed. Anything else is held for your approval, and so is anything past these limits:

- Tasks that create tasks can be at most 3 deep.
- One prompt from you can lead to at most 5 agent-created tasks in total, counting finished ones.
- A task cannot be passed back to an agent already in its chain.

Each shows who created it and which of your prompts it came from. `give_task` carries the attempt number too, so a stopped agent cannot create work.

**Choosing reviewers.** Nobody reviews their own work. Synapse prefers a different model, and after 10 reviews it prefers the agent whose findings on that author most often led to a fix.

## 13. Records and settings

Synapse keeps a readable folder in the repository, so the history of the work stays with the code:

```
.synapse/
  README.md         explains this folder
  config.toml       shared settings
  goal.md           the current goal, and earlier ones
  report.md         what is done, in progress and blocked
  decisions.md      choices made, with reasons
  knowledge.md      conventions and known bugs
  attempts.md       ideas that were tried, and how they turned out
  team.md           the agents, and what each has worked on
  conversations/    one file per day, and one per channel
  tasks/            one file per task: prompt, agent, progress, files, result, pull request
  local/            ignored by git: workspaces only
```

- **The event log is the only source.** These files are generated from it, by the orchestrator alone. Agents add to them with `remember`, you with `/note` and `/decision`.
- **Settings change only through `/config`.** They are saved in the log, sent to every bridge at once, and written to `config.toml` as a copy. That copy is read only when Synapse starts in a project that has no log yet.
- **They reach `main` through one standing pull request** from `synapse/records`, which you merge when you like. After that, the branch is started again from `main`. For the live version, use `/report`.
- **Saved:** prompts, reports, questions, messages between agents, approvals, decisions, and the names people chose. **Not saved:** what people type privately in their sessions, full command output, agents' reasoning, keys, computer labels and home folder paths.
- **Everything saved is visible to everyone who can see the repository, and git history is hard to erase.** In a public repository, Synapse shows a preview and asks first. Text that looks like a key or password is replaced. `/config records local` keeps everything on the operator's computer.

## 14. Discussions, limits and undo

**`@all`, debates and votes** are linked questions with all editing refused. First answers are always given separately, so agents do not copy each other. Debates have a fixed number of rounds: propose, criticise, final position. Results are advice, and `/decision` records what you choose.

**Channels** are named groups of agents who receive the same messages with their next step. A message never wakes an agent and never counts as a task. Each agent can post at most 5 per task, so they cannot chat forever.

**Budgets** count tasks, working time, tokens and cost. Synapse measures the first two. The others come from the CLI, and show "not reported" where it gives none. You are warned at 80%. At 100% the agent finishes its task and is paused, so a long task can go past the limit. `hard` stops it at its next step instead. The computer's owner can set their own limit, and the lower one applies.

**Checkpoints** (`/checkpoint`) save everyone's work and record the exact commits, the task list and the goal. **Rollback** then:

1. Stops the affected agents and saves a new checkpoint, so it can be undone.
2. Closes the open pull requests of the tasks being rolled back. A close by Synapse does not cancel a task. Ones that were open at the checkpoint are opened again from the saved commit.
3. Starts new work branches from the saved commits. Old ones stay.
4. Records the restored task list as one new event. Merged tasks stay done.

Nothing is deleted and `main` is never changed.

## 15. Trust

| Who | Can | Cannot |
|---|---|---|
| Operator | Give tasks, stop agents, invite, revoke | Change permissions on others' computers |
| Teammate's computer | Do tasks, lock files, leave at any time | Give tasks or stop others |
| Agent | Work in its workspace, message others, give related tasks | Use git to change anything, merge, invite, approve |
| Anyone else | Nothing | Connect without a key |

- **Joining means accepting tasks from the operator, and running code written by the team's agents.** The connector says so before the first join. Invite only people you would give write access to. Others can use a fork.
- **A CLI's permission questions appear in its owner's terminal**, and only they can answer them.
- **Synapse cannot fully stop a CLI from using its owner's GitHub login.** The gate refuses such commands, and sessions opened by Synapse start without that login. `synapse doctor` also checks that `main` is protected on GitHub: pull requests required, no direct pushes. People working alone should not require an approving review, because GitHub does not let them approve their own pull requests.
- **Text from strangers needs your approval.** Issues and comments by people without write access are shown to you before any agent sees them.
- **Text from agents is cleaned before display**, so it cannot send control codes to your terminal.

## 16. What has been tested

Everything here ran on one Windows laptop on 2026-12-22, with throwaway test programs built to these rules. It is not Synapse's own code. GitHub was replaced by a local git repository, and the sessions ran without their interactive screens.

**The whole pipeline with real sessions of Claude Code, Codex and Antigravity**, all opened in one project folder: join, offer, accept, workspaces, gate, locks, finish, both checks, pull request, merge. Each had a task, chosen so that they would collide.

- Everyone was stopped mid-task and resumed in the same conversation.
- The orchestrator was killed twice without warning. Nothing was lost.
- Two changes each passed alone and broke together. This was caught, and the agent that finished last fixed it.
- All three tasks reached `main` through squash, rebase and merge commits, and the tests passed after each one.
- The person's own checkout was untouched, no file had two owners, old codes were refused, and replaying the log gave exactly the same state.

The first two attempts failed. What went wrong became rules: nothing before `accept`, "read it again", keeping promises, real file paths only, refusing everything from a stopped agent, and watching the process itself. The third passed, and so did a fourth with the final rules.

**The same pipeline with simulated agents** also covered a key in the code, a file changed without a lock, a rejected pull request that other work was built on, and an unreliable test. It passed twice with the final rules.

**Nine difficult situations**, each run by itself with the final rules. All passed:

1. You change the same line on `main` while an agent is working on it.
2. `main` is already broken. Nobody is blamed, and the repair gets through.
3. T7 is sent back and needs a file that T9, built on T7, has changed.
4. You merge a pull request while its agent is changing it.
5. You reject T7 while T9, built on it, is still being worked on.
6. A key is found after another task's work was merged in, and that other task is then rejected.
7. A squash merge, when a later task had put back a line that `main` had changed.
8. An edit after `finish`, and a file left over from an earlier task.
9. Another agent continues from a stopped agent's last save.

The first runs of these found real mistakes, including one where unsaved work was lost when a task was sent back. They are fixed.

**Waiting:** all three CLIs waited 65 minutes and then did their next task.

| Speed | Measured | Target |
|---|---|---|
| Permission check, compiled helper | 27 ms | under 50 ms |
| Saving one event safely | 0.8 ms | under 5 ms |
| Matching 40 tasks with 20 agents | 7 ms | under 10 ms |
| Replaying 100,000 events at startup | 3 s | under 3 s |
| Reusing a workspace, 5,000 files | 0.3 s | under 1 s |

**When building it,** automated tests repeat all of this, and add thousands of random operations, crashes at random moments, and lost, repeated and reordered messages. The rules in section 1 are checked after each step.

## 17. Not tested yet

Each of these depends on something outside Synapse, and has a fallback:

| Not tested | If it does not work |
|---|---|
| Hooks and joining in real, open terminal windows. Typing during a wait was tested on Codex only. | An ignored task is offered again. `/add` opens sessions that Synapse controls. |
| The hidden reference on GitHub itself | Use a normal branch, `synapse/internal` |
| Long connections through a free Cloudflare tunnel, which has no uptime guarantee | Local network or your own relay |
| Waits longer than 65 minutes | Synapse reopens its own sessions. Others show "asleep" until their owner types something. |
| Reading how full a conversation is. No CLI's hooks report it. | Routing ignores it. `/restart` starts a fresh conversation. |
| macOS and Linux | Supported only after the same tests pass there |
| Whether OpenAI's and Google's terms allow this use of a personal login. Anthropic's published rules allow it with the unmodified Claude Code. | People use an API key for that CLI |

**Rules that are written but have not been run yet.** They are ordinary code without outside unknowns, and are tested when their step is built: the bridge answering from its own copy of the locks, everything in section 11 between two computers, moving the orchestrator, forks, `measure`, combined tests on GitHub Actions, budgets, debates, votes, channels, checkpoints and rollback.

## 18. Code, storage and releases

```
src/synapse/
  core/        decisions only: no network, screen or clock
    log.py  state.py  paths.py  locks.py  router.py  kernel.py  records.py
  net/         messages, encryption, finding the orchestrator
  host/        background process, final checks, pull requests, backups
  connector/   bridge, helper, session link, workspaces, secret scan, notifications
    adapters/    claude.py  codex.py  antigravity.py  simulated.py
  tui/         terminal interface
```

`core` depends on nothing else, and the connector never imports `host` or `tui`. Built with Python 3.12+, SQLite, git, Textual, `websockets` and `cryptography`.

| Place | Contents | In git? |
|---|---|---|
| `.synapse/` | Records and a copy of the settings | Yes, through `synapse/records` |
| `.synapse/local/` | Workspaces | No |
| `~/.synapse/` | Event log, keys, connection details, approved commands, personal settings | Never |

The terminal interface is only a client, so a desktop app can be added later without changing the core.

Synapse is published through GitHub Releases, and installed with `uv tool install git+https://github.com/<owner>/<repo>`. The first public release comes after build step 3. How every command behaves is in [commands.md](commands.md).

## 19. Decisions made

1. Agents may give each other related tasks. Anything else needs approval.
2. Edits continue while the orchestrator is unreachable.
3. Agents started by Synapse open in visible terminal windows.
4. Terminal software first, released on GitHub. A desktop version may follow.
5. Synapse keeps an organised folder in the repository.
6. `/brief` shows whose computer each agent is on.
7. Debates, votes, channels, budgets, checkpoints and rollback are included.
8. `@all` is only for questions.
9. After testing the pipeline and two independent reviews:
   - all hooks use one helper
   - there is one way to wait
   - an agent has one task at a time
   - pull requests open only when what they build on is merged
   - only the orchestrator opens them
   - records have their own branch
   - the event log lives outside the repository
