# Synapse

One terminal, many coding agents, one project.

Synapse lets Claude Code, Codex, Antigravity and OpenCode work on the same repository as a team, on one computer. You type what you want. One agent plans it, several write code at the same time, and another one checks each result. Synapse keeps them out of each other's files, tests their finished work together, and opens pull requests. Only you merge.

> **Status:** 0.1.1. It works on Windows 11. The Mac app is a **beta**: all tests pass on GitHub's Macs, which also build it, but no person has used it on one yet. On Linux only the tests have run. Pull requests on the real GitHub have not been tried with the finished code, so begin with a project that does not matter. See [what is tested](ARCHITECTURE.md#15-tested-and-not-tested).

## Install

You need [uv](https://docs.astral.sh/uv/) (it also installs Python if that is missing), git 2.38 or newer, and at least one of the four CLIs, logged in. OpenCode has to be version 2. For pull requests you also need the [GitHub CLI](https://cli.github.com), logged in.

**Windows, macOS and Linux**, the command `synapse` and the window `synapse desktop`:

```
uv tool install "synapse-orch[desktop] @ git+https://github.com/adarshkr7/synapse-orch"
```

On Windows, `synapse desktop icon` adds it to the Start menu. From there you can pin it to the taskbar.

**The app for a Mac (beta)** is a disk image of version 0.1.0, on [its release page](https://github.com/adarshkr7/synapse-orch/releases/tag/v0.1.0). Apple does not know who made it, so macOS stops it the first time: open System Settings, Privacy & Security, and click Open Anyway. See [Synapse on a Mac](docs/macos.md).

## Try it without accounts or tokens

```
synapse demo
```

Four simulated agents appear. Type something like "add login and a settings page" and watch it being planned, written, verified and graded.

## Use it

In your project:

```
synapse
```

The first time, it asks before it creates anything, and offers to connect your CLIs to this project. Then:

```
/config test pytest              the command that finished work must pass
/add claude                      open an agent in a new window
/add codex
Add login with email and tests   planned, written, tested and verified by your agents
@4821 which model are you using  questions get an answer
/brief                           see what everyone is doing
/pr                              see what is ready to merge
```

To connect a session that you opened yourself, type `synapse join` in it. Closing Synapse stops nothing; `synapse` opens it again. `synapse doctor` finds common problems.

An agent lives in its terminal, so minimise that window instead of closing it. `/show 4821` brings it to the front. If you did close it, `/resume 4821` opens it again with the same conversation.

## What happens with a prompt

1. **Plan.** One agent decides whether it is one task or several.
2. **Work.** Agents write code at the same time, each in its own copy.
3. **Verify.** After your tests, an agent that did not write the code tries it out. Problems go back to the author.
4. **Grade.** Your own score command, then a judge that wrote none of it, for the whole prompt.
5. **You review.** Every pull request says what was checked and what was not.
6. **Learn.** Mistakes become short lessons in `AGENTS.md` or `CLAUDE.md`, as a change that you merge or close.

This uses more tokens than one agent alone: about two extra turns for a small prompt. `/config skip judge` leaves out a step, and `/config workflow direct` all of them. You need at least two agents for verifying, and three are better.

## Good to know

- **Your own folder is never touched.** Every agent works in its own copy.
- **Agents run as you.** Synapse prevents accidents between agents. It is not a sandbox.
- **Your `.env` stays yours.** Agents get nothing from it until you choose, for each variable, a test value or the real one. See `/env`.
- **Records stay with your project** in `.synapse/`: tasks, decisions and the conversation. In a public repository, Synapse asks before it saves them there.

## More

- [All commands](commands.md)
- [How it works](ARCHITECTURE.md)
- [The desktop app](docs/desktop.md), and [Synapse on a Mac](docs/macos.md)
- [Ideas for later](docs/full-design/ARCHITECTURE.md): several computers, budgets, rollback, debates and votes

## Work on it

```
uv run pytest -n 6
```

## Licence

[MIT](LICENSE)
