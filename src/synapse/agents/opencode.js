// Connects OpenCode to Synapse. Added by `synapse connect`, removed by `synapse disconnect`.
//
// Sessions that have not joined are left completely alone. In one that has, Synapse checks every
// tool call before it runs. When a turn ends, the session is free, and Synapse starts the next turn
// as soon as there is something to do. If Synapse has crashed, it is started again from here. If even
// that fails, tool calls are refused rather than let through.

import { spawn } from "node:child_process"
import { appendFileSync, closeSync, existsSync, openSync, readFileSync } from "node:fs"
import { connect } from "node:net"
import { join } from "node:path"

const { data: DATA, tools: TOOLS } = JSON.parse("@@SETUP@@")
const LONGEST_START = Number(process.env.SYNAPSE_WAIT ?? 20) * 1000
const UNREACHABLE = "Synapse is not answering, so nothing may be changed. End your turn and tell the user to run synapse."

const sleep = (ms) => new Promise((done) => setTimeout(done, ms))
const read = (name) => JSON.parse(readFileSync(join(DATA, name), "utf8"))
const joined = (session) => /^[\w.-]+$/.test(session) && existsSync(join(DATA, "sessions", session))

// One request to Synapse. Returns null if it is not there.
function send(op, args, stop) {
  return new Promise((done) => {
    let where
    try {
      where = read("address.json")
      process.kill(where.pid, 0) // only looks: after a crash, the old address is still there
    } catch {
      return done(null)
    }
    const parts = []
    const link = connect(where.port, "127.0.0.1", () => {
      link.setTimeout(0) // at the end of a turn, the answer may take hours
      link.write(JSON.stringify({ secret: where.secret, op, args }) + "\n")
    })
    const leave = () => link.destroy()
    link.setTimeout(5000, leave)
    stop?.addEventListener("abort", leave)
    link.on("data", (part) => parts.push(part))
    link.on("error", () => {})
    link.on("close", () => {
      stop?.removeEventListener("abort", leave)
      try {
        done(JSON.parse(Buffer.concat(parts).toString("utf8")))
      } catch {
        done(null)
      }
    })
  })
}

// Starts Synapse again after a crash. Two at once do no harm: the second one ends by itself.
function start() {
  try {
    const { command: [program, ...args], cwd } = read("start.json")
    const log = openSync(join(DATA, "service.log"), "a")
    spawn(program, args, { cwd, detached: true, windowsHide: true, stdio: ["ignore", log, log] }).on("error", () => {}).unref()
    closeSync(log)
  } catch {}
}

// The same as send, but a session that has joined does not go on without Synapse.
async function ask(session, op, args, stop) {
  let answer = await send(op, args, stop)
  let until = Date.now() + LONGEST_START
  const again = () => !answer && !stop?.aborted && joined(session) && Date.now() < until
  if (again()) start()
  while (again()) {
    await sleep(250)
    const began = Date.now()
    answer = await send(op, args, stop)
    const took = Date.now() - began
    until += took // it answered for a while, so this is a new crash
    if (took > 5000 && again()) start()
  }
  return answer
}

const nameOf = (model) => (model ? `${model.providerID}/${model.id}${model.variant && model.variant !== "default" ? `#${model.variant}` : ""}` : "")

function modelOf(name) {
  const [plain, variant] = name.split("#")
  const cut = plain.indexOf("/")
  return { providerID: plain.slice(0, cut), id: plain.slice(cut + 1), ...(variant ? { variant } : {}) }
}

// The line that you see in the window. The whole text goes to the model.
function heading(text) {
  const offer = /^You have a Synapse \w+: (T\d+)\.\s+(.*)/m.exec(text)
  const first = offer ? `${offer[1]} ${offer[2]}` : text.replace(/^Message from Synapse: /, "").split("\n")[0]
  return `Synapse: ${first.length > 90 ? first.slice(0, 89) + "…" : first}`
}

export default {
  id: "synapse",
  async setup(ctx) {
    const owners = new Map()
    const waiting = new Map()
    const turns = new Map() // how many began since this was loaded
    const over = new AbortController()

    // The session that you see. Its sub-agents work in sessions of their own.
    async function owner(id) {
      if (!owners.has(id)) {
        const { parentID } = await ctx.session.get({ sessionID: id })
        owners.set(id, parentID ? await owner(parentID) : id)
      }
      return owners.get(id)
    }

    async function hook(event, id, more = {}, stop) {
      const raw = { session: id, folder: ctx.location.directory, ...more }
      const found = await ask(id, "hook", { cli: "opencode", event, pid: process.pid, raw }, stop)
      return found?.answer ?? (joined(id) && !stop?.aborted ? { no: UNREACHABLE } : {})
    }

    // Tells the model something. If it is idle, this starts a turn, unless "quietly".
    const say = (id, text, quietly) =>
      ctx.session.synthetic({ sessionID: id, text, description: heading(text), ...(quietly ? { resume: false } : {}) })

    function begins(id) {
      turns.set(id, (turns.get(id) ?? 0) + 1)
      leave(id)
    }

    function leave(id) {
      waiting.get(id)?.abort()
      waiting.delete(id)
    }

    // The turn is over. Synapse answers when there is something to do.
    async function wait(id) {
      leave(id)
      const stop = new AbortController()
      waiting.set(id, stop)
      const { go, model } = await hook("End", id, {}, stop.signal)
      if (waiting.get(id) !== stop) return // you typed something in the meantime, so this is offered again later
      waiting.delete(id)
      if (go && model) await ctx.session.switchModel({ sessionID: id, model: modelOf(model) })
      if (go) await say(id, go)
    }

    await ctx.tool.transform((editor) => {
      for (const { name, description, inputSchema } of TOOLS) {
        editor.add({
          name: `synapse_${name}`,
          description,
          input: inputSchema,
          options: { codemode: false },
          async execute(given, { sessionID }) {
            const found = await ask(sessionID, "use", { session: sessionID, name, given })
            if (!found || found.refused) throw new Error(found?.refused ?? UNREACHABLE)
            return { content: found.text || "Done." }
          },
        })
      }
    })

    // Only the sessions that joined see these tools, and not their sub-agents.
    await ctx.session.hook("context", (event) => {
      if (!joined(event.sessionID)) for (const { name } of TOOLS) delete event.tools[`synapse_${name}`]
    })

    await ctx.session.hook("prompt", async (event) => {
      const id = event.sessionID
      const typed = event.prompt.text
      if (!joined(id) && !/synapse/i.test(typed)) return
      const info = await ctx.session.get({ sessionID: id })
      if (info.parentID) return // written by the agent, for its sub-agent
      begins(id)
      const { tell, model } = await hook("Prompt", id, { text: typed, model: nameOf(info.model) })
      if (model && model !== nameOf(info.model)) await ctx.session.switchModel({ sessionID: id, model: modelOf(model) })
      if (tell) await say(id, /^\W*synapse\s/i.test(typed) ? `${tell}\n(The message below was meant for Synapse, and Synapse has dealt with it.)` : tell, true)
    })

    await ctx.tool.hook("execute.before", async (event) => {
      const id = await owner(event.sessionID)
      if (!joined(id)) return
      const { no } = await hook("Before", id, { tool: event.tool, input: short(event.input) })
      if (no) throw new Error(no)
    })

    await ctx.tool.hook("execute.after", async (event) => {
      const id = await owner(event.sessionID)
      if (!joined(id)) return
      const { exit, output } = event.result?.output ?? {}
      const error = event.status === "error" ? event.error.message : exit ? `exit code ${exit}\n${output}` : ""
      const { tell } = await hook("After", id, { tool: event.tool, input: short(event.input), error: error.slice(-4000) })
      if (tell) await say(id, tell)
    })

    await ctx.permission.hook("evaluate", async (event) => {
      if (event.effect !== "ask" && event.action !== "question") return
      const id = await owner(event.sessionID)
      if (!joined(id)) return
      const { yes } = await hook("Permission", id, { action: event.action, resources: event.resources })
      if (yes) event.effect = "allow"
    })

    async function happened(type, id, data) {
      if (type === "session.execution.started") return begins(id)
      const turn = turns.get(id)
      const ended = () => turns.get(id) === turn && wait(id) // unless you have already typed the next prompt
      const info = await ctx.session.get({ sessionID: id }).catch(() => null)
      if (info && info.location.directory !== ctx.location.directory) return // OpenCode runs this plugin once for each folder
      if (type === "session.execution.succeeded") return ended()
      if (type === "session.execution.failed") {
        await hook("Failed", id, { type: data.error?.type, message: data.error?.message, status: data.error?.status })
        return ended()
      }
      if (type === "session.compaction.ended") {
        const { tell } = await hook("Compacted", id)
        if (tell) await say(id, tell, true)
      }
      if (type === "session.deleted") await hook("Closed", id)
    }

    const types = ["started", "succeeded", "failed"].map((x) => `session.execution.${x}`).concat("session.compaction.ended", "session.deleted")
    const problem = (error) => over.signal.aborted || appendFileSync(join(DATA, "opencode.log"), `${new Date().toISOString()} ${error?.stack ?? error}\n`)
    ;(async () => {
      while (!over.signal.aborted) {
        try {
          for await (const { type, data } of ctx.event.subscribe({ types, signal: over.signal })) {
            if (joined(data.sessionID)) happened(type, data.sessionID, data).catch(problem)
          }
        } catch (error) {
          problem(error)
        }
        await sleep(1000)
      }
    })()

    // OpenCode loads its plugins again when a file of its own changes. Sessions that were waiting go on waiting.
    ;(async () => {
      for (const id of (await send("sessions", { pid: process.pid }))?.sessions ?? []) {
        const info = await ctx.session.get({ sessionID: id })
        if (info.location.directory !== ctx.location.directory) continue
        ctx.session.wait({ sessionID: id }).then(() => turns.has(id) || waiting.has(id) || over.signal.aborted || wait(id)).catch(problem)
      }
    })().catch(problem)

    return () => {
      over.abort()
      for (const id of [...waiting.keys()]) leave(id)
    }
  },
}

// Synapse needs the names of files, not what is in them.
function short(input) {
  if (!input || typeof input !== "object") return input
  const { content, oldString, newString, ...rest } = input
  return rest
}
