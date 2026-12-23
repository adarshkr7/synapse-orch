// A stand-in for OpenCode that runs Synapse's real plugin: node opencode.mjs PLUGIN FOLDER SESSION
// One request per line comes in, one answer per line goes out. It behaves as OpenCode 2.2 did when it was tried.
import { createInterface } from "node:readline"
import { pathToFileURL } from "node:url"

const [plugin, directory, first] = process.argv.slice(2)
const sessions = new Map([[first, { id: first, location: { directory }, model: { providerID: "opencode", id: "big-pickle", variant: "default" } }]])
const hooks = {}
const tools = new Map()
const subscribers = new Set()
let heard = [] // what the model was told since the last look
let started = [] // turns that Synapse started
let busy = false
let cleanup

const hook = (domain) => async (name, callback) => ((hooks[`${domain}.${name}`] = callback), { dispose: async () => {} })
const emit = (type, data) => subscribers.forEach((push) => push({ type, data }))

function begin(text) {
  busy = true
  started.push(text)
  emit("session.execution.started", { sessionID: first })
}

const ctx = {
  app: { version: "2.2.5" },
  location: { directory, project: { directory } },
  tool: { hook: hook("tool"), transform: async (change) => change({ add: (tool) => tools.set(tool.name, tool) }) },
  permission: { hook: hook("permission") },
  session: {
    hook: hook("session"),
    async get({ sessionID }) {
      if (!sessions.has(sessionID)) throw new Error(`Session not found: ${sessionID}`)
      return structuredClone(sessions.get(sessionID))
    },
    async switchModel({ sessionID, model }) {
      sessions.get(sessionID).model = model
    },
    async synthetic({ text, description, resume }) {
      heard.push({ text, description })
      if (resume !== false && !busy) begin(text)
    },
    async wait() {
      while (busy) await new Promise((done) => setTimeout(done, 20))
    },
  },
  event: {
    async *subscribe({ types, signal }) {
      const queue = []
      let wake = () => {}
      const push = (event) => (types.includes(event.type) && queue.push(event), wake())
      subscribers.add(push)
      signal.addEventListener("abort", () => (subscribers.delete(push), wake()))
      while (!signal.aborted) {
        while (queue.length) yield queue.shift()
        await new Promise((done) => (wake = done))
      }
    },
  },
}

const told = () => heard.splice(0).map((x) => x.text).join("\n")

const does = {
  async load() {
    await cleanup?.()
    cleanup = await (await import(`${pathToFileURL(plugin)}?${Math.random()}`)).default.setup(ctx)
    return {}
  },
  async prompt({ text }) {
    const event = { sessionID: first, messageID: "m", prompt: { text }, delivery: "steer" }
    await hooks["session.prompt"](event)
    if (!busy) begin(text)
    started = []
    const { providerID, id, variant } = sessions.get(first).model
    return { text: told(), prompt: event.prompt.text, model: `${providerID}/${id}${variant && variant !== "default" ? `#${variant}` : ""}` }
  },
  async before({ tool, input, session = first }) {
    try {
      await hooks["tool.execute.before"]({ tool, sessionID: session, agent: "build", messageID: "m", id: "c", input })
      return {}
    } catch (error) {
      return { no: error.message }
    }
  },
  async after({ tool, input, session = first, exit = 0, output = "", error }) {
    const what = error ? { status: "error", error: { message: error } } : { status: "completed", result: { output: tool === "shell" ? { exit, output } : undefined, content: [] } }
    await hooks["tool.execute.after"]({ tool, sessionID: session, agent: "build", messageID: "m", id: "c", input, ...what })
    return { text: told() }
  },
  async use({ name, input, session = first }) {
    try {
      const { content } = await tools.get(`synapse_${name}`).execute(input, { sessionID: session, signal: new AbortController().signal })
      return { text: content, failed: false }
    } catch (error) {
      return { text: error.message, failed: true }
    }
  },
  async permission({ action, resources, effect = "ask" }) {
    const event = { sessionID: first, action, resources, effect }
    await hooks["permission.evaluate"](event)
    return { effect: event.effect }
  },
  async tools({ session = first }) {
    const event = { sessionID: session, tools: Object.fromEntries([...tools.keys(), "read"].map((x) => [x, {}])) }
    await hooks["session.context"](event)
    return { tools: Object.keys(event.tools) }
  },
  async end() {
    busy = false
    emit("session.execution.succeeded", { sessionID: first })
    return {}
  },
  async fail(error) {
    busy = false
    emit("session.execution.failed", { sessionID: first, error })
    return {}
  },
  async compact() {
    emit("session.compaction.ended", { sessionID: first })
    await new Promise((done) => setTimeout(done, 700))
    return { text: told() }
  },
  async child({ id }) {
    sessions.set(id, { id, parentID: first, location: { directory } })
    return {}
  },
  async hear() {
    while (!started.length) await new Promise((done) => setTimeout(done, 10))
    const lines = heard.splice(0)
    started = []
    const { providerID, id, variant } = sessions.get(first).model
    return { model: `${providerID}/${id}${variant ? `#${variant}` : ""}`, text: lines.map((x) => x.text).join("\n"), headings: lines.map((x) => x.description) }
  },
}

for await (const line of createInterface({ input: process.stdin })) {
  const { do: name, ...args } = JSON.parse(line)
  does[name](args).then(
    (answer) => process.stdout.write(JSON.stringify(answer) + "\n"),
    (error) => process.stdout.write(JSON.stringify({ broken: String(error?.stack ?? error) }) + "\n"),
  )
}
process.exit(0)
