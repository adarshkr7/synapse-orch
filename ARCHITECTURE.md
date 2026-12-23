# Synapse architecture: laptop version

Synapse lets Claude Code, Codex, Antigravity and OpenCode work on one project as a team, on **one computer**.

You type what you want in one terminal. One agent breaks it down into tasks, several write code at the same time, and another one checks each result. Synapse keeps them out of each other's way, tests their finished work together, and opens pull requests. You look only at work that has been checked, and you decide what gets merged.

The CLIs think and write code. Everything between them is Synapse's own engineering: ordering, scheduling, locking, routing and recovery. **Synapse itself contains no AI and calls none.** Planning, verifying and grading are jobs that it offers to your connected agents, like any other task.

**Not in this version:** several computers, budgets, rollback, debates, votes and group chats. They are designed in [docs/full-design](docs/full-design/ARCHITECTURE.md), and [section 16](#16-room-for-later) shows how they fit in later without rebuilding.

**How to read this.** [Section 3](#3-the-pipeline) is the whole pipeline on one page. Every later section explains one part of it.

## 1. Rules that must never break

1. **Nothing recorded is lost.** Once Synapse confirms something, a crash cannot undo it.
2. **One lock per file.** Two agents never hold the lock on the same file.
3. **One owner per task.** Late requests from an agent that lost its task are refused.
4. **Synapse never merges.** Only you change `main`.
5. **Your own checkout is never touched.** Agents work in separate folders.
6. **Synapse sends nothing anywhere except to your GitHub repository**: checked work, and the project's records. The CLIs talk to their own providers as usual.
7. **Every decision can be explained.** Synapse can always say why an agent got a task or was refused a file.
8. **Nothing is called verified that was not.** Only an agent that did not work on it can verify it. A step that was left out is always named.

## 2. The parts

```mermaid
flowchart LR
  YOU(["You"]) <--> TUI["Terminal interface"]
  TUI <--> CORE["Synapse process"]
  CORE --> LOG[("Event log")]
  subgraph SESSIONS["One per agent, in its own terminal window"]
    CLI["Claude Code, Codex, Antigravity or OpenCode"]
    HELP["Hook helper"]
    LINK["Session link"]
    CLI --> HELP
    CLI <--> LINK
  end
  HELP <--> CORE
  LINK <--> CORE
  CORE --> WS["Workspaces: one folder per agent, one for checks"]
  CORE -->|"checked work only"| GH[("GitHub")]
```

| Part | How many | Job |
|---|---|---|
| **Synapse process** | One per project, in the background | Makes every decision, keeps the event log, and does all git work, checks and pull requests |
| **Terminal interface** | One | Shows everything and sends your commands. Holds no logic. Closing it stops nothing. The [desktop app](docs/desktop.md) is a second one that works the same way. |
| **Hook helper** | Started by the CLI for each event | Asks "may this happen?" before every tool call, and holds the session between tasks |
| **Session link** | One per session, started by the CLI | Gives the agent its tools: `accept`, `finish`, `lock` and others |

- **All parts talk over this computer's local address only**, with a secret that is created at every start. Nothing listens to the network.
- **There is only ever one Synapse process per project.** It holds a file lock on the event log. A second one sees that and connects to the first instead.
- **Permission checks never use the agent's tools.** An agent can call its tools itself, so nothing it could use to approve its own edit is one.
- **OpenCode has a plugin instead of the helper and the link.** One file does the work of both, inside OpenCode, see section 11.
- **The helper is a small C program**, compiled once on your computer. A whole check took 28 ms on this laptop. Without a C compiler, a Python version does the same in about 100 ms.

## 3. The pipeline

### From your prompt to your review

```mermaid
flowchart LR
  ASK(["Your prompt"]) --> PLAN["1. Plan: one agent breaks it down into tasks"]
  PLAN --> WORK["2. Work: agents write code at the same time"]
  WORK --> TEST{{"Your tests"}}
  TEST --> VERIFY["3. Verify: another agent tries it out"]
  VERIFY --> JUDGE["4. Grade: score command, then a judge"]
  JUDGE --> YOU(["5. You review and merge"])
  YOU --> LEARN["6. Learn: mistakes become lessons"]
  TEST -.->|"fails"| WORK
  VERIFY -.->|"problems, at most twice"| WORK
  JUDGE -.->|"falls short, at most once"| WORK
  LEARN -.->|"a change that you merge"| ASK
```

| # | Step | Who | What comes out |
|---|---|---|---|
| 1 | **Plan** | One agent | "This is one task", or a list of tasks with what counts as done and what depends on what |
| 2 | **Work** | As many agents as there is work for | A commit per task that passes your tests, alone and with all other finished work |
| 3 | **Verify** | An agent that did not work on the task | A pass, or problems with evidence, which go back to the author |
| 4 | **Grade** | Your `score` command, then an agent that wrote none of it | A grade from 0 to 10 for the whole prompt, not for each task |
| 5 | **Review** | You | Pull requests, each saying what was checked and what was not |
| 6 | **Learn** | One agent, now and then | Short lessons in a marked section of `AGENTS.md` or `CLAUDE.md`, as a change that you merge or close |

Your prompt is kept as an **ask**, such as A3, and everything that is done for it belongs to it. [Section 9](#9-the-workflow) has the details. Steps can be switched off, and `/config workflow direct` leaves out all of them except work and review.

**A question gets an answer, not a pull request.** If your prompt is clearly a question, the steps above are skipped: one agent answers, and nobody edits files ([section 9](#questions)).

### One task

```mermaid
sequenceDiagram
  actor You
  participant S as Synapse
  participant A as Agent
  participant G as GitHub
  A->>S: turn ended, waiting for work
  You->>S: Fix the login bug
  S->>S: save as T7, choose the agent, prepare its workspace
  S->>A: offer T7 with a one-time code
  A->>S: accept, with files and what counts as done
  loop every tool call
    A->>S: may I?
    S-->>A: yes, or no with the reason
  end
  A->>S: finish, then ends its turn
  S->>S: lock, scan, commit, merge main
  S->>S: test alone, then with all other finished work
  Note over S,A: another agent verifies this exact commit
  S->>G: open pull request
  You->>G: merge
```

| # | Step | What happens | If it goes wrong |
|---|---|---|---|
| 1 | **Ask** | Your prompt is saved before anything else happens. It becomes one task, or several after planning. | After a crash it is still there. |
| 2 | **Choose** | The router picks a free agent ([section 6](#6-choosing-the-agent)). | No suitable agent: the task waits and you see why. |
| 3 | **Offer** | Synapse prepares the agent's workspace, including the project's `setup` command. Then the waiting session receives the task, the workspace path and a one-time code. | `setup` fails: the task is held with the error. Not accepted within 2 minutes: offered again. After 2 misses the agent is paused and the task goes to another one. |
| 4 | **Accept** | The agent calls `accept` with the code, the files it expects to change, and what counts as done. Free files are locked, and it is told who holds the others. | An old code is refused. Repeating the current one gives the same answer, in case the first was lost in a crash. |
| 5 | **Work** | Every tool call is checked first ([section 7](#7-keeping-agents-apart)). | A refusal always says what to do instead. |
| 6 | **Need a locked file** | The edit is refused. The agent does its other parts, then calls `lock` and ends its turn. It is woken when the file is free, with the newest finished version already in its workspace. | Two agents waiting for each other: the newer request gives way. |
| 7 | **Save** | On every `report`, before every merge into the workspace, and every 10 minutes if files changed: scan for secrets, then commit to the task's work branch. Work branches stay on this computer. | The scan finds something: nothing is committed, and the agent must remove it. |
| 8 | **Finish** | The agent calls `finish`. From then on every tool call is refused, and the checks start when its turn ends. It keeps its task, workspace and locks while they run. | It ends its turn without finishing: it is reminded 3 times, then the task is held and you are told. |
| 9 | **Check** | Lock, scan, commit, merge `main`, test alone, test together with all other finished work ([section 8](#8-checks)). | The task goes back to the same agent with the exact reason. After 5 failed rounds it is held and you are told. |
| 10 | **Passed** | Locks are freed and the agent is free for its next task. Another agent verifies the work, and a judge grades it once the whole ask is there ([section 9](#9-the-workflow)). | Problems go back to the author. If nobody can verify or grade it, it goes on and says so. |
| 11 | **Pull request** | If everything it is built on is merged, the checked commit is pushed as `synapse/T7` and the pull request opens. Otherwise it waits for that. | After a crash, Synapse asks GitHub whether it exists before trying again. |
| 12 | **You decide** | Merge with any method: the task is done. Close it: the task is cancelled. Send it back with `/retry`. | You merge or close it while its agent is changing it: that counts at once, and the agent is stopped. |
| 13 | **After a merge** | Tasks built on it take in the new `main`, are checked again, and their pull requests open. | An open pull request now conflicts: that task goes back to its agent. |

**One way to wait.** An agent never waits inside a tool call, because those can time out. It ends its turn, and the hook that runs at the end of a turn holds the session, using no tokens. The next task, a freed file, your answer and a failed check all arrive this way.

**One thing at a time.** An agent has one workspace, and one task or job in it. It is free again when its task has passed the tests. It does not wait for the verifier.

## 4. States

### Tasks

```mermaid
stateDiagram-v2
  [*] --> Queued
  Queued --> Offered: agent chosen
  Offered --> Active: accept
  Offered --> Queued: not accepted
  Active --> Checking: finish
  Active --> Done: question answered or nothing changed
  Active --> Queued: session closed, reassigned, or gave way
  Active --> Held: stopped or stuck
  Checking --> Passed: all checks passed
  Checking --> Queued: check failed
  Checking --> Held: failed 5 times, or tests were already broken
  Passed --> InReview: verified and graded, pull request opened
  Passed --> Checking: checked again
  Passed --> Queued: problems found, or update failed
  InReview --> Checking: checked again
  InReview --> Queued: changes needed
  InReview --> Held: sent back 5 times
  InReview --> Done: you merge
  InReview --> Cancelled: you close it
  Held --> Queued: resume, retry or approve
  Queued --> Held: needs you
```

Not drawn: `/cancel` moves any unfinished task to Cancelled and closes its pull request. A pull request that you merge or close ends its task in every state.

- **Held** always has a reason and means "waiting for you". The one exception is a task held because the tests were already broken: it is tried again by itself when `main` changes.
- **Queued to Held** happens when a task needs your approval, its setup failed, or a task it waited for was cancelled.
- **A failed check** returns the task to its agent straight away, even if that agent is paused. It keeps its workspace and locks. If the agent was stopped during the checks, the task is held instead.
- **A task sent back from a pull request** is its own agent's next task. If that agent is paused, stopped or closed, anyone can take it.
- **A new attempt continues from the newest version of the work.** If the agent's workspace already holds this task, it is used exactly as it is, including edits that are not saved yet. Otherwise the last save is used.
- **Attempt numbers only go up.** They rise with every offer, and whenever a task leaves its agent. Every request carries one, and an old one is refused. This enforces rule 3.
- **Questions** get a workspace at the latest `main`, with all editing refused. The answer is the text given to `finish`, and then the task is done.
- **Passed** covers the time in which another agent verifies the work and a judge grades it. The interface says which of the two it is waiting for.

**Two things send an open pull request back by themselves:** a failed GitHub check, and a conflict with `main`. Each commit can be sent back only once, and these rounds count towards the limit of 5, so a check that can never pass does not run all night.

### Jobs

Planning, verifying, grading and collecting lessons are **jobs**. They have their own numbers, such as J5, and go through the same offer, accept and reminder as tasks, so everything in this document about lost sessions and crashes is true for them too. They differ in three ways:

- **A job never changes the project.** Editing tools are refused, nothing in the workspace is saved, and it is emptied before the next task. A job cannot lead to a commit.
- **A job is never put on hold.** If an agent gives up or its session ends, another one gets the job. If nobody can do it, the step is left out and marked as not done.
- **A job ends when what it is about changes.** If T7 goes back to its author, nobody finishes verifying the old version.

### Agents

| State | Meaning |
|---|---|
| Idle | Waiting for work |
| Working | Has a task or a job |
| Waiting | For a file, your answer, its checks, or your permission in its window. The reason is always shown. |
| With you | You typed in its session. Your request comes first. |
| Stopped | By `/stop`. Every request from it is refused until `/resume`. |
| Closed | Its session has ended. `/resume` opens it again in the same conversation. If nobody asked for that, for example because you closed its terminal, Synapse says so and offers to open it again. |

**Paused** is a separate mark: the agent finishes its task and gets no new one.

An agent's code is its model name plus four digits, such as `claude-opus-4821`. The digits are unique in the project and never reused. A session that is reopened keeps its code.

## 5. The event log

The heart of Synapse is a single-threaded loop. It takes one request at a time, decides, **saves the decision to disk, and only then** applies it and tells anyone. That order is what makes rule 1 true.

- **Each record** has a number, time, kind, details, format version, and a hash covering the record before it. Damage breaks the chain and is found at startup.
- **State is only ever computed by replaying the log**, through one function that uses no clock, no randomness and no files. The same log always gives the same state.
- **The interface runs the same function**, so `/brief` costs nothing and the report writes itself.
- **Slow work never runs in the loop.** Git, tests and GitHub calls run beside it, so they cannot delay a lock or a `/stop`.
- **Work outside Synapse** (commits, pushes, pull requests) is recorded before and after. After a crash, Synapse looks at what really happened before doing anything again.
- **Storage** is SQLite, writing through to disk on every commit. It is in `~/.synapse/`, not in the project, because common cleanup commands such as `git clean -fdx` would delete it there.

## 6. Choosing the agent

No model call is used, so routing is instant, free and repeatable.

1. **Who can?** Idle, and not paused, stopped or closed. `@agent` limits it to one.
2. **Who fits?** A score from 0 to 1:

```
score = 0.6 * files     recently changed the files involved
      + 0.3 * role      its /role description matches
      + 0.1 * words     its recent work uses the same words (BM25)
      - 0.2             if another agent holds one of those files
```

   The **files involved** are those named in the prompt and those changed by tasks it depends on. If there are none, that part is 0.

3. **Match.** All free agents and ready tasks are matched together, and the best overall combination wins.
4. **Wait for an expert, but not forever.** A task waits for a busy agent only if that agent scores at least 0.3 higher than the best free one, and only up to a deadline: urgent never, high 2 minutes, normal 5, low 20.

The deadline starts when the task first becomes ready and never restarts. Overdue tasks go first, earliest deadline first, so every task starts as long as a suitable agent becomes free.

**Jobs are chosen differently**, because the best author of a change is the wrong one to check it:

| Job | Who may never do it | Who is preferred |
|---|---|---|
| Plan | | Whoever fits the prompt best, as for a task |
| Verify | Everyone who worked on this task | Who verified it last time, then another CLI, then another model |
| Grade | Everyone who worked on any task of the ask | Who graded it last time, then someone who verified none of it, then another CLI or model |
| Lessons | | Anyone who is free |

- **Roles count.** An agent whose `/role` mentions planning, verifying, grading or lessons is preferred for that job.
- **Finishing comes before starting.** At the same priority, verifying, grading and planning go before new tasks, and lessons go last.
- **One agent is kept out of an ask with several tasks,** if at least three are available. It gets no task of this ask, so that somebody is left to judge it. It can still verify, and work on something else. This stops when a task has waited too long.

Every choice shows its reasons, and `@4821` or `/assign` always overrides it. Only the author can never become the verifier. The numbers are starting values, to be changed only after many recorded results.

**How hard the agent thinks.** Each agent has the level you chose for it, or none, and each step of the workflow can want its own (`/config effort`). When a task is given out:

1. The step's level counts, otherwise the agent's own. If its model lacks that level, the next lower one is used.
2. An agent that already runs at the wanted level scores 0.15 higher, which saves a restart.
3. If the chosen agent runs at another level, its CLI starts again first, with the same conversation, and the task is kept for it for up to 5 minutes. Only this one agent restarts, and nobody is restarted while they have a task.

On Windows the new CLI takes over the old one's window. The levels come from the CLIs themselves: Codex and OpenCode list them for each model. Claude Code reports at the end of each turn which level it really used, and `/brief` shows that.

## 7. Keeping agents apart

### Workspaces

Each agent works in its own git worktree, `.synapse/local/worktrees/<agent>/`. It is prepared when the agent joins and reused for every task, because creating one took 8 seconds in a 5,000-file project and reusing it 0.3. One more, `.synapse/local/check/`, is used only for checks.

- **It is inside the project folder** because a CLI's sandbox may only allow writes below the folder it was opened in. The folder is added to git's private ignore list, so nothing in your checkout changes.
- **Setup.** Git puts only tracked files into a worktree, so a project can add what is missing: `setup` (a command such as `npm ci`), `copy` (ignored files, such as a local database) and `link` (large folders such as `data/`, shared and read-only for agents). `setup` runs whenever a workspace moves to different code: at the start of a task, and before tests. Copied and linked paths can never be committed.
- **Nothing is left behind.** Before a workspace changes to another task, anything unsaved is saved to the old task's branch. If the scan finds a secret there, that workspace is not used until you have dealt with it.
- **Removal.** Links are removed first, then the worktree. In a test, removing a worktree that still had a link **deleted the original folder's contents**.

### Environment files

`.env` files hold what differs between computers, and often passwords. **You decide for each variable what agents get:**

| Choice | What is in the agents' `.env` |
|---|---|
| **Nothing** (every new variable starts here) | Only its name, in a comment, so that an agent knows it can ask |
| **A test value** | The value you gave for agents, such as a test database |
| **The real one** | The same value as in your file |

- **Your file stays the original.** You can edit it in Synapse or in any editor. Synapse notices changes within a few seconds.
- **Agents get a file that Synapse writes**, never a copy of yours. Comments are left out, because old keys often hide there. A change reaches all workspaces at once, also when you take a value back.
- **Tests see what agents see.** Otherwise an agent could write a test that prints the real value.
- **An agent asks with `variable`** when it needs one. You see that request like any other question. It goes on by itself as soon as the variable is there.
- **Values are never recorded.** Your choices and test values are in `~/.synapse/`, readable only by you. The event log and the records contain names only. Where an agent's text contains a real value that looks private, it is replaced before it is saved. An answer that looks like a password is refused, with a hint to put it in `.env`.
- **Real values are never committed.** The scan before each commit also looks for them.
- **A `.env` that is tracked by git** cannot be held back, because it comes with the code. Synapse points that out.

This prevents accidents. A value you share can be read by the agent and by its AI provider, and agents run as you ([section 14](#14-trust)).

### The gate

Before every tool call, the helper asks Synapse. These are all the rules:

| Tool call | Allowed when |
|---|---|
| Anything in the project, before `accept` | Never. The workspace may still change at that moment. |
| Read | The path is in the agent's own workspace, in a linked folder, or outside the project. Never `~/.synapse/`. |
| Edit | The path is in its own workspace, not in `.synapse/`, the agent holds or gets the lock, and it has seen the newest version. Files in the system's temporary folder are fine too. |
| Command | It starts with `cd` to its own workspace, and is not a git or `gh` command that changes something |
| Anything, when stopped or after `finish` | Never |

**Synapse does all committing, branching and pushing.** Agents only edit files and run commands.

**Seen the newest version.** If a file changed since the agent last read it, its first edit is refused with "read it again". Without this rule, Antigravity overwrote Claude's finished change with an old copy in our test.

**Sessions that have not joined are never restricted.** Joined sessions are listed in a small file, so for any other session the helper says yes without even contacting Synapse.

**When you type your own request in a joined session**, these rules apply only to `.synapse/local/`. Everywhere else, the session behaves as if Synapse were not installed.

**If the check itself breaks,** the helper starts Synapse if it is not running. If that fails too, it still answers "no", and Claude Code is set to block when a hook fails. In OpenCode, a check that fails is a no as well. Codex and Antigravity continue if a hook crashes completely, and command text can be disguised. The checks in section 8 catch what gets through, because they look at what was really changed.

### Locks

- **Single files only.** Folders and descriptions in `accept` are information, not locks.
- **Reading needs no lock**, because everyone has their own copy.
- **Real paths.** Different spellings, letter case or symbolic links lead to the same lock. On a Mac this includes the two ways in which it can store an accent.
- **Automatic.** The first edit of a file locks it. `lock` asks for several at once, and gives all or none.
- **First come, first served.** Someone already waiting goes first.
- **Numbered.** Each lock has a number that only goes up.
- **Freed** when the task has passed its checks, or leaves its agent for any reason. After `/stop` they are freed only when the session has really ended or reached its next step, so two agents can never both believe they have the file.
- **Waiting in a circle.** Synapse looks for loops whenever someone starts waiting. The newest request gives way: its work is saved, its locks are freed, and it continues after the other task.
- **Waiting for you.** If an agent has waited 15 minutes for a permission, an answer or a merge, and someone else needs its files, its task is held and the files are freed.

**A lock comes with the newest finished version.** If finished work that is not merged yet changed the file, that work is first merged into the workspace. The task is now **built on** the other one.

**Building on someone's work includes keeping its promise.** The agent is told what the earlier task was asked to do, and that it must stay true. Without this, Antigravity fixed a failing test by weakening Claude's change.

At most 3 unmerged tasks can be stacked. Beyond that, a task waits for a merge.

**The lower task goes first.** If T9 is built on T7 and T7 is sent back, T9 stops counting as finished. T7 can take any file it needs, without T9's changes, and is not tested against T9. When T7 passes again, T9 takes in the new version and is checked again. If it no longer fits, it goes back to its agent. So two tasks can never wait for each other's merge.

**Shared things that are not files**, such as a benchmark, the GPU or a test database, are locked the same way. `/config resource benchmark "python bench*"` lets one agent at a time run matching commands. The lock ends with the command. Each agent also gets its own port number, so two test servers do not collide.

## 8. Checks

One task at a time, in the order they finish, so a laptop never runs two test suites for Synapse at once.

1. **Lock** every file the task changed that has no lock now, such as one changed by a shell command. If someone else holds it, the task goes back to the agent, which calls `lock` and waits as usual. "Changed" means in the task's own commits. What Synapse merged in does not count.
2. **Scan** for keys and passwords. **Nothing is ever committed before it is scanned**, and only Synapse commits, so a secret cannot get into the history. Only you can allow a false alarm.
3. **Commit** to the work branch.
4. **Merge the latest `main`** into it.
5. **Test it alone.** The exact commit is tested in the check workspace, not in the agent's. A file that exists only in the agent's folder cannot make a test pass by accident. Python's compiled copies of changed files are removed first, because they could make the tests run the old code.
6. **Test it together with all other finished, unmerged work.** Two changes can each pass alone, merge without conflict and still break each other. Skipped when there is no other finished work.

A result counts for one exact commit. Without a `test` command, steps 5 and 6 only check that everything merges, and Synapse says so in the pull request.

**A task that changed nothing is not checked.** What its agent wrote is shown to you as a reply ([section 9](#questions)).

**When tests fail:**

1. The tests run again on the same code. If they pass now, they are unreliable. That is reported to you, and nobody is blamed.
2. The tests run without this task. If they still fail, the problem was there before. The task is held with that reason, and tried again by itself when `main` changes. Checking continues with the next task, so a task that repairs the problem can pass.
3. Otherwise the task goes back to its agent. In step 6, the finished work it clashes with is merged into its workspace first, so the agent can see and fix the clash. Always the task that finished last goes back.

**When a merge conflicts,** the task goes back to its agent with both versions marked in the file. `finish` is refused while any mark is left. This is the same for every merge into a workspace, and it needs no git knowledge from the agent.

## 9. The workflow

The kernel decides every step from facts: which agents are there, who wrote what, which commit passed. Agents only do the jobs. Each job has its own tool to answer with, and an answer in ordinary text counts for nothing.

| Job | Its tools | Its copy of the project |
|---|---|---|
| **Plan** | `plan` once per task, then `finish`. Or `reply`, if it was only a question. | The latest `main` |
| **Verify** | `finding` once per problem, then `verdict` | Exactly the commit that passed the tests |
| **Grade** | `finding`, then `verdict` with a grade | One commit with the whole ask in it |
| **Lessons** | `lesson` once per lesson, then `finish` | The latest `main` |

### Planning

The planner looks at the project and decides whether your prompt is one task or several. The question is not whether one agent could manage it, but whether the parts can be built and tried out separately.

- **Small prompts stay small.** For one task the planner says only what counts as done. The task then carries your own words, unchanged, and usually goes to the planner itself, because it has just read the code.
- **Several tasks:** at most 8. Each has a description, what counts as done, and the earlier tasks of the plan that it needs. A task can start as soon as the ones it needs have passed the tests.
- **Every worker sees your own prompt** next to its part, and a list of the other parts.
- **You do not have to approve a plan.** It appears at once, and you can cancel or change tasks while they run. If you want to see each plan with several tasks first, choose `/config workflow ask`. A plan that you refuse with a reason is made again.

**No planner is needed** when you chose the agent yourself (`@4821 text`), when only one agent is connected, and for a clear question. An issue (`/issue 12`) is planned like a prompt. If a stranger wrote it, you approve it before any agent sees it, planners included.

### Verifying

Once a task has passed the tests, another agent gets a job: check this commit end to end. It sees your prompt, what counts as done, the changed files and what the author says about them. It runs the project, tries unusual cases, and answers in one of two ways:

- **Pass**, with a sentence about what it tried. Small remarks can be added. You see them, and nobody has to act on them.
- **Problems**, each with evidence, such as the command it ran and what came out. They go back to the author, who fixes them or explains in `finish` why one is wrong. After the tests, the same verifier looks again if it can.

**Twice at most.** If the third look still finds problems, the task goes to you with the open points. `/approve` takes the work as it is, marked as not verified. `/deny` with your words sends it back.

**A pass belongs to a version of the work.** When Synapse only merges in a newer `main` or other finished work, and all tests pass again, the pass stays and the interface says so. When the author changes anything, it is gone. When somebody else pushes to the pull request, it is gone too, and `/check` starts a new verification.

### Grading

Grading starts when every task of the ask has passed the tests and has been looked at.

1. **Evals.** All tasks of the ask are merged into one commit. If you have set `/config score`, that command runs on this commit and on `main` without it. The last number it prints is the score. A failing command is reported, and blames nobody.
2. **Judge.** An agent that wrote none of it compares this commit with your prompt and with what counts as done. It gives a grade from 0 to 10, and says whether the ask is fulfilled.

If the judge says no, the problems go back to the tasks that they name, once. If it still says no after that, you get the grade and its reasons, and decide as above.

**An ask with one task is not judged separately.** Its verifier has already compared the whole of it with your prompt, so a second look would cost a turn and add little. Its score is still measured.

### What you get to see

A pull request opens only when its task has been through the steps before. It starts with what was checked:

> **Verified** by codex-gpt-7192: started the server, logged in with an expired session, got the new message.
> **Graded** 8 of 10 by antigravity-gemini-3921. Score 0.82, before 0.79.

**Nothing waits forever, and nothing pretends.** If a step cannot be done, the work goes on and says which step is missing and why:

| Why a step is left out | When |
|---|---|
| Nobody else is connected, or everyone else worked on it | At once |
| Everyone who could do it is paused, stopped, closed or used by you | After 10 minutes |
| Everyone who could do it is busy | After 60 minutes |
| Another task of the same ask is on hold and waits for you | At once, and only for the grade. The grade follows when that task is finished. |
| You switched the step off, or cancelled the job (`/cancel J5`) | At once |

The clock for this stands still while no agent is open at all, so nothing is skipped because you closed the laptop.

### Learning

Synapse collects mistakes as facts while it works: failed tests, problems found by verifiers and judges, pull requests that you closed, and comments that you sent with `/retry` or `/deny`. No AI is needed for that.

After three of them, or after one comment or refusal by you, and when no other work is waiting, one agent gets the job of turning them into lessons: at most three at a time, one sentence each, only things that will help again.

**Lessons steer every agent, so none of them takes effect without you.** They arrive as an ordinary change, such as T12, with its own pull request. It touches only this section:

```
<!-- synapse:lessons:start -->
## Lessons from earlier work

- Run `npm run build` before the tests, because they import the built files.
<!-- synapse:lessons:end -->
```

- **Nothing outside the marks is ever changed.** What you change or delete between them stays that way.
- **It stays short:** at most 15 lessons of 200 characters. A new one can replace an old one, and has to when the section is full. Repetitions are refused.
- **Close the pull request** and its lessons are dropped. The next job is told that you refused them. `/retry T12 text` has them written again with your comment.
- **A lesson is plain text on one line.** Links to other files (`@file`), headings, comments and anything that looks like a password are refused.

| File | Read by | Synapse writes to it |
|---|---|---|
| `AGENTS.md` | Codex, Antigravity, OpenCode, and Claude Code if there is no `CLAUDE.md` | If it exists, or if neither file exists. Also if only `CLAUDE.md` exists, and Codex or Antigravity work here but not OpenCode. |
| `CLAUDE.md` | Claude Code, and OpenCode if there is no `AGENTS.md` | Only if it exists and does not include `AGENTS.md` |

Synapse never creates a `CLAUDE.md`, because that would make Claude Code ignore an existing `AGENTS.md`. For the same reason it creates no `AGENTS.md` that would hide `CLAUDE.md` from OpenCode. Agents read these files when a session starts, so `/restart` makes one read them again.

### Questions

A question must never turn into a change that nobody asked for, and its answer must not get lost.

- **Clear questions are recognised when you send them**, without AI: a question mark at the end, or an opening question word, as in "which model are you using". Nobody edits files, nothing is tested, and no other step follows. With `@4821` that agent answers, otherwise the one that fits best.
- **A request that is worded as a question is work**: "can you add a login page?".
- **A wrong guess is corrected by the agent.** If a question turns out to need changes, the agent accepts it with the files it wants to change, or calls `lock`, and it becomes an ordinary task. The other way round, the planner can answer with `reply`, and an agent with a task can answer with `finish` and change nothing.
- **The answer is shown to you in full** as a reply, in both interfaces and in the conversation record. The same is true for every task that ends without a changed file: what the agent wrote is the result, so it is never "in review". Such a task is not tested or verified either, because there is nothing to test.

### What it costs

| | Extra turns by agents |
|---|---|
| A question, or `/config workflow direct` | None |
| A prompt that is one task | 2: a short one for the plan, one for the verifier |
| An ask with 4 tasks | 6: the plan, 4 verifiers, the judge |
| Problems found | 2 for each round: the author, then the verifier again |
| Lessons | 1 after three mistakes, or after your comment |

`/config skip judge lessons` leaves out single steps. The tests and the score use no tokens.

## 10. Pull requests

| Branch | Where | Purpose |
|---|---|---|
| `synapse/work/T7-1` | This computer only | Saves for attempt 1 of T7 |
| `synapse/T7` | GitHub | The pull request. It only ever moves to a commit that passed every check. |
| `synapse/records` | GitHub | The project's records ([section 13](#13-records-and-settings)) |

**Synapse opens every pull request** with your GitHub login, through the `gh` program, always against `main`. The description lists what was verified and graded and what was not, the agent, what counted as done, the test result, and which other tasks it was tested with.

**A pull request opens only when its work has been through the steps in section 9, and everything it is built on is merged.** So each one shows only its own changes, and they cannot be merged in the wrong order. `/pr` also lists finished tasks that are waiting for this.

**After you merge,** tasks built on it take in the new `main`. Squash and rebase merges replace commits, which makes git report conflicts that are not real, or drop a change without saying so. Synapse avoids both by telling git exactly what the two sides already share: the old `main` plus the merged work.

**After you close one without merging,** the task is cancelled. Every task built on it is rebuilt from the current `main` plus only its own commits, so rejected work never reaches `main` through another task. Finished ones are rebuilt and tested at once. Ones still being worked on go back to their agent in the rebuilt form. A task that was waiting for the cancelled one and had not started is held.

Synapse looks at open pull requests about once a minute. Work branches are deleted after the merge. Branches of cancelled tasks are kept.

**Without GitHub,** everything works the same, except that finished tasks are listed in `/pr` as branches. You merge them with git, and a task is done when `main` contains it.

**A folder without git:** `synapse` offers to create a repository, and to leave out large files, because GitHub refuses files over 100 MB.

## 11. Sessions

### Joining

1. The first time you run `synapse` in a project, it finds the CLIs on this computer and asks whether to connect them. It adds its hooks and tools **for this project only**, in files that git ignores. The CLIs may ask you once to trust them, and whether you trust the folder. Synapse never answers that for you.

   **Where a window opens.** The terminal is the agent: closing it ends the agent. So that nobody has to close it, windows open minimised (`/config windows front` changes that), and `/show` brings one to the front. The first window of a CLI in a project always opens in front, because of the questions above.
2. **A session you opened yourself:** type `synapse join` in it.
3. **A session Synapse opens:** `/add claude opus`. It appears in a new, visible terminal window and has already joined.

If the project already tracks a CLI's settings file, your own settings for that CLI are used instead, limited to this folder. `synapse disconnect` removes exactly what was added.

The one-time code in each offer ties the agent's tools to its session, so Synapse always knows which agent is calling.

### What each CLI provides

| Synapse needs to | Claude Code | Codex | Antigravity | OpenCode |
|---|---|---|---|---|
| Notice `synapse join` | `UserPromptSubmit` | `UserPromptSubmit` | `PreInvocation` | `prompt` |
| Refuse a tool call | `PreToolUse` | `PreToolUse` | `PreToolUse` | `execute.before` |
| Give work to a waiting session | `Stop`, held until there is work | `Stop`, the same | `Stop`, the same | Starts the next turn itself |
| Notice that the conversation was shortened | `SessionStart` | `SessionStart` | No signal | `session.compaction.ended` |
| Notice that it asks you for permission | `PermissionRequest` | `PermissionRequest` | No signal | `evaluate` |
| Notice it ran out of quota | `StopFailure` | No signal found | No signal found | `session.execution.failed` |

Where there is no signal, a general rule covers it: the briefing is repeated with every task, and the stuck rule below catches the rest. If Antigravity seems to stand still, look at its window: it may be asking you something. Adding a CLI means writing one translator for its hook format.

**Antigravity's first prompt.** Synapse opens the other CLIs with `synapse join` on their command line. Antigravity 1.6 sometimes sends such a prompt a moment before it has loaded the project's hooks, and then that whole turn passes without Synapse. In our tests this happened to one of three new windows. On Windows, Synapse therefore starts it without a prompt, waits until its log says that the hooks are loaded, and then types the line. That is after its login and after its question whether you trust the folder. Enter is pressed only if the line can be read on the screen, so it never answers a question. On macOS and Linux the prompt still goes on the command line. If an agent does not join there, Synapse tells you after 20 seconds what to type.

**Antigravity and tools.** In an open window, Antigravity 1.6 does not show connected tools to its model during the first turn, and Synapse keeps an agent in one turn. So its agents can also call the same tools as a command, `synapse-tool`. Synapse lets exactly one such command through without a question. Anything added to it, such as a second command, is asked about as usual.

**OpenCode.** Version 2 loads plugins instead of running a program for each event. So Synapse adds one file, `.opencode/plugins/synapse.js`, and needs neither the helper nor a tool server for it.

- **Nothing is held.** A waiting session is simply idle, and you can type in it at any time. When there is work, the plugin starts the next turn, and the window shows one line, such as "Synapse: T3".
- **Its sub-agents and its code mode are checked too.** Every tool call they make passes the same plugin and counts as the session's own.
- **If Synapse cannot be reached,** the plugin does what the helper does: it starts Synapse again, and until then refuses every tool call of a joined session.
- **Windows opened by Synapse are complete in themselves** (`opencode --standalone`), so closing one ends its agent. Sessions you open yourself run in OpenCode's shared background service. They go on after you close the window, so type `synapse leave` first, or use `/remove`.
- **Models are written as OpenCode lists them,** such as `/add opencode anthropic/claude-sonnet-5-5`. The part after the slash is enough if it is clear. OpenCode accepts any name and only fails later, so Synapse looks it up first.
- **Version 1 is not supported,** because its plugins work differently. `synapse connect` says so.

**Editing without a question.** In windows that Synapse opened, each CLI asks you before the first edit, as usual. `/config edits allow` lets agents edit their own copy without asking. OpenCode normally does not ask at all, unless your own settings say so.

### Stop and resume

`/stop` takes effect in this order:

1. Every further request from the agent is refused.
2. For sessions Synapse opened, the CLI is ended at once. In other sessions the agent stops at its next step, so a long command finishes first. The interface shows "stopping" until then. An agent that is only waiting for work simply stays waiting.
3. The work is saved, the locks are freed, and the task is held.

`/resume` reopens **the same conversation** and offers the task again. While the session is opening, its task waits for it, for as long as the limits in section 6 allow. If you closed a session that you had opened yourself, Synapse shows the command that reopens it.

### Using a joined session yourself

- **Press Esc, then type.** The session is free at once. When that turn ends, it goes back to waiting. In OpenCode you do not need Esc.
- **Typing without Esc** may be held until the wait ends. If a task arrives at the same moment and is ignored, it is offered again.
- **`synapse takeover`** gives you control even during a task. The task and its locks wait for `synapse resume`, under the 15-minute rule in section 7.

### Stuck or gone

| Sign | What Synapse does |
|---|---|
| The same command fails 3 times with the same error, or a file is changed back twice | Tells the agent once. If it continues, the task is held. |
| Nothing for 15 minutes, with no command running and no reason to wait | Same |
| The session's process ends | The work is saved at once from its workspace, and the task goes back in the queue. A session can end without telling its hooks, so Synapse watches the process itself. |
| Its CLI says it is out of quota | The work is saved, the task goes back in the queue, and the agent is paused until `/resume`. |

You get a desktop notification when something needs you.

## 12. When the laptop sleeps, restarts or crashes

| Event | What happens |
|---|---|
| You close the Synapse window | Nothing stops. `synapse` opens it again. |
| You close the lid | Everything freezes and continues when it wakes. Timers count only time that Synapse was running, and start again after a restart, so nobody is wrongly counted as stuck. |
| Agents are working and the laptop is plugged in | Synapse keeps it awake. On battery it does not. |
| The Synapse process crashes | The next hook, or `synapse`, starts it again. It replays the log, checks what really happened to unfinished git and GitHub work, and continues. |
| The laptop restarts or loses power | Run `synapse`. Files in the workspaces are still there. All agents are shown as closed, and `/resume all` reopens their conversations. |
| No internet | Agents pause because their CLIs do. Pushes and pull requests are tried again until they work. Before each try, Synapse looks whether the last one got through after all. |
| `/shutdown` | Stops everyone, saves the work and the records, and exits. If you run `synapse` before that is done, it waits and then starts again. Joined sessions behave normally again. Nothing restarts Synapse until you run `synapse`, and tasks stay held until `/resume all`. |

## 13. Records and settings

**What agents know.** Each task comes with a briefing: the goal, the task, who is working nearby, which files to avoid, what the work it builds on must keep true, relevant notes, and ideas that already failed. It has a size limit. After a CLI shortens a conversation, it is sent again. **Notes from other agents are information, not instructions**, and are marked that way. The same is true for plans, findings and what an author says about its work: they are quoted line by line with the agent's name, so that they cannot pass for Synapse or for you.

**The folder in your repository**, so the history of the work stays with the code:

```
.synapse/
  README.md         explains this folder
  config.toml       a copy of the settings
  goal.md           the current goal, and earlier ones
  report.md         what is done, in progress and blocked
  decisions.md      choices made, with reasons
  knowledge.md      conventions and known bugs
  attempts.md       ideas that were tried, and how they turned out
  team.md           the agents, and what each has worked on
  conversations/    one file per day
  asks/             one file per prompt: plan, tasks, what was verified, grade
  tasks/            one file per task: prompt, agent, progress, files, result, pull request
  local/            ignored by git: workspaces only
```

- **The event log is the only source.** These files are generated from it. Agents add to them with `remember`, you with `/note` and `/decision`.
- **They reach `main` through one standing pull request** from `synapse/records`, which you merge when you like. For the live version, use `/report`.
- **Settings change only through `/config`.** `config.toml` is read only when Synapse starts in a project that has no log yet, and any commands in it need your yes first.
- **Saved:** prompts, reports, questions, messages between agents, approvals and decisions. **Not saved:** what you type privately in a session, full command output, agents' reasoning, keys, and home folder paths.
- **Everything in it is visible to everyone who can see the repository, and git history is hard to erase.** In a public repository, Synapse shows a preview and asks first. Text that looks like a key or password is replaced. `/config records local` keeps everything on this computer.

## 14. Trust

- **Agents run as you, on your computer.** The gate prevents accidents and careless agents. It cannot stop a program that is determined to get around it. The CLIs' own permission questions and sandboxes stay on. Synapse skips a question only for its own tools, and for edits if you chose `/config edits allow`.
- **Agents cannot** merge, approve, change settings, or use git to change anything.
- **Verifiers and judges cannot change the work.** Their editing tools are refused, and nothing in their copy is ever committed. Their commands run as you, like all others, so the same limits apply to them as to every agent.
- **A verifier can be wrong or careless.** It is a second look, not a proof. You see what it says it tried.
- **Agents cannot give each other instructions unnoticed.** A plan becomes tasks that you see, findings go to an author who may disagree, and lessons take effect only when you merge them.
- **A CLI's permission questions appear in its own window**, and you answer them there. Verifiers and judges run commands too, so they ask as well, unless you allowed such commands in that CLI. Synapse shows that the agent is waiting, except for Antigravity, which gives no signal.
- **Sessions opened by Synapse start without your GitHub login.** Ones you opened yourself still have it, so the gate refuses `gh` and git commands that change something. `synapse doctor` also checks that `main` is protected on GitHub.
- **Text from strangers needs your approval.** Issues by people without write access are shown to you before any agent sees them.
- **Text from agents is cleaned before display**, so it cannot send control codes to your terminal.

## 15. Tested and not tested

All on this laptop with Windows 11, on 2026-12-22 and 2026-12-23.

**Automated, repeated after every change.** 391 tests, 5 of which need a Mac, among them:

- **The nine difficult situations on the real code**, with the real background process, real git, the real helper and tools. Only the AI and GitHub are stand-ins. Examples: rejecting work that others had built on, a `main` that was already broken, and a squash merge that would have dropped a change.
- **36,000 random requests with crashes injected**, also in the middle of a decision, and with secrets, conflicts and failed checks at random. The rules in section 1 are checked after every one.
- **The six steps of the workflow** with stand-ins for all four CLIs: planning, findings that go back, grading, lessons, and questions with wrong guesses in both directions. The random requests include verifiers, judges and refused plans. Nothing was verified by its author, called verified without a pass, or left without an end.
- **Terminals** that are opened, closed, stopped and resumed, with a stand-in for the CLI. They are invisible, so the tests do not disturb whoever uses the computer.
- **The real OpenCode plugin**, inside a stand-in for OpenCode that behaves as version 2.2 did when it was tried.
- **The background process is killed again and again while agents work.** Every confirmed task is finished exactly once.

**By hand, with the real Claude Code 2.1, Codex 0.179 and Antigravity 1.6 in open windows:** all three were opened by Synapse and joined by themselves. They finished five tasks. One waited for another's files and then continued with that work merged in. The background process was killed three times and came back in at most 2.5 seconds. A window that was closed in the middle of a task came back with the same conversation.

**OpenCode 2.2 in the same way,** with a free model: two windows were opened by Synapse and joined by themselves. They finished four tasks, one of them after waiting for the other's files. Work went on after the background process was killed, a closed window came back with its conversation, and an edit outside the agent's copy was refused.

**The workflow with real agents,** with small models: Claude Code planned, all three CLIs verified work of another one, and Antigravity graded a prompt with two tasks. A comment sent with `/retry` was fixed, verified again, and became a lesson in `AGENTS.md`. With OpenCode, planning, work and verifying were tried. The verifiers ran the project with unusual input. On the way the planner's instructions were corrected, because it never split anything.

**The effort option with all four CLIs.** Claude Code, Codex and Antigravity started again in the same window with the new effort and answered a question about their earlier conversation or the project. That took 4 to 19 seconds for Claude Code and Codex. OpenCode changed it while it ran. A level that a model does not have was refused.

**The real GitHub** was tested before the code was written, with throwaway programs that follow these rules, in a private repository that was deleted afterwards: opening and finding pull requests, all three merge methods, a stacked task after a squash merge, conflicts, a closed pull request and a failed check. In the same way, all three CLIs waited 65 minutes and then did their next task.

| Speed | Measured | Target |
|---|---|---|
| Permission check, whole helper | 28 ms | under 50 ms |
| Permission check, through the OpenCode plugin | 16 ms | under 50 ms |
| Saving one event safely | 0.8 ms | under 5 ms |
| Matching 40 tasks with 20 agents | 7 ms | under 10 ms |
| Replaying 100,000 events at startup | 3 s | under 3 s |
| Starting the background process | 1 s | under 3 s |
| Reusing a workspace, 5,000 files | 0.3 s | under 1 s |

| Not tested yet | What to expect |
|---|---|
| Synapse's own code with the real GitHub | It uses the same `gh` commands as the test in the private repository. Try it first in a project that does not matter. |
| Synapse in the hands of a person with a Mac | On GitHub's machines with macOS 26 and 27 all tests pass, also the page in a hidden window. Nobody has looked at it there or used real agents. See [macos.md](docs/macos.md). |
| Linux | Only the tests have run there, no real agents. |
| Waits longer than 65 minutes | Synapse reopens its own sessions. Others show "asleep" until you type something. |
| A whole working day on a real project | Expect small surprises. The work itself is safe on its branches. |
| Verifiers that find real problems | The way back to the author is tested with stand-ins. The real agents wrote correct code in the short try, so there was nothing to find. |
| Whether OpenAI's and Google's terms allow this use of a personal login. Anthropic's published rules allow it with the unmodified Claude Code. | Use an API key for that CLI |

## 16. Room for later

These choices cost nothing now and keep the full design possible:

- **The core makes decisions only.** It has no git, network, screen or clock in it. Several computers add a connection in front of it, not changes inside it.
- **Attempt and lock numbers are already checked on every request**, which is what makes late messages from another computer harmless.
- **Every record has a format version**, and every agent has a computer name, which is always this one for now.
- **Jobs are ordinary tasks with a kind.** Debates and votes need new kinds, not a new mechanism.
- **The interfaces are only clients.** The terminal and the desktop app use the same connection, and more can follow.

## 17. Code and build order

```
src/synapse/
  cli.py          the synapse command
  core/           decisions only: no git, network, screen or clock
    kernel.py     every request and what follows from it
    state.py      what is true now, computed from the log
    log.py        the event log
    workflow.py   the steps of an ask: what is next, who may do it, what is missing
    effort.py     how hard agents think: which level a task gets
    locks.py  paths.py  router.py  settings.py  texts.py
  host/           the background process
    service.py    receives requests, starts the slow work
    wire.py       how the parts talk
    hooks.py      answers the CLIs' hooks
    gate.py       may this tool call happen?
    work.py       order of saves, checks, pull requests and merges
    workspaces.py  git.py  checks.py  scan.py  github.py  records.py
    envfiles.py   .env files, and what agents get of them
    lessons.py    the marked section in AGENTS.md and CLAUDE.md
    same_window.py  starts a CLI again in its own window (Windows)
    show_window.py  brings an agent's window to the front (Windows)
    type_into.py  types "synapse join" into a window (Windows)
    mac.py        what is different on a Mac
    processes.py  places.py  demo.py
  agents/         what runs beside the CLIs
    helper.c      the hook helper (helper.py where there is no compiler)
    link.py       the agents' tools (tool.py: the same as a command)
    opencode.js   the plugin that is both of these for OpenCode
    sessions.py   opens windows
    connect.py    synapse connect, disconnect and doctor
    adapters/     one translator per CLI, and the simulated agent
  tui/            terminal interface
  desktop/        desktop app, see docs/desktop.md
```

- **Built with** Python 3.12+, SQLite, git and Textual.
- **Looking things up in git is fast**, because one git program stays open for it. Starting a new one costs about 60 ms on Windows, and an answer from the open one 0.7 ms.

| Step | What was built | Done when | |
|---|---|---|---|
| **1. Core and interface** | Event log, states, locks, router, offers, background process, terminal interface, simulated agents | Killing it at any moment loses nothing recorded and repeats nothing | Done |
| **2. Real sessions** | Joining, `/add`, helper, session link, workspaces, gate, stop and resume | Two real agents finish two tasks and recover from an interruption | Done |
| **3. Safe finishing** | Checks, combined tests, stacked work, pull requests, records, secret scan | The nine difficult situations pass | Done |
| **4. The workflow** | Asks, planning, verifying, grading, lessons, questions with answers | Nothing is verified by its author, shown as verified without a pass, or stuck | Done |
| **5. Release** | One day of use on a real project, a test with the real GitHub, then publishing | You say so | Open |

Every command is described in [commands.md](commands.md).
