import { Plugin } from "@opencode/plugin"
import { appendFile, mkdir, readFile } from "node:fs/promises"
import { dirname, join } from "node:path"

// graph-shell-guard: agent-scoped argv allowlist for the graph-only scope.
// Config permissions are the first barrier; this revalidates argv because a
// `*` in a shell resource also matches `/` and would accept e.g.
// `node -e '<code>' tools/graph/graphq.mjs x`.

const AGENT = "graph-only"
const SCRIPT = "tools/graph/graphq.mjs"
const NAV = new Set(["search", "query", "node", "neighbors", "callers", "callees", "path", "read", "stale", "tasks"])
const BAD = /[;&|<>$`'"\\\n\r\t]/
const KEEP_ENV = ["PATH", "HOME", "LANG", "LC_ALL", "TMPDIR"] as const

type Task = { name: string; readonly: boolean; admin?: boolean }

const tokens = (command: string): string[] | undefined => {
  if (BAD.test(command)) return undefined
  const out = command.trim().split(/ +/).filter(Boolean)
  return out.length ? out : undefined
}

export default Plugin.define({
  id: "graph-shell-guard",
  async setup(ctx) {
    const root = ctx.location.directory
    const absScript = join(root, SCRIPT)
    const metricsFile = typeof ctx.options.metrics === "string" ? ctx.options.metrics : undefined

    let tasks = new Map<string, Task>()
    const loadTasks = async () => {
      const next = new Map<string, Task>()
      try {
        const raw = JSON.parse(await readFile(join(root, "tools/graph/tasks.json"), "utf8"))
        for (const task of raw.tasks ?? []) next.set(String(task.name), task)
      } catch {
        // no registry => only navigation subcommands are allowed
      }
      tasks = next
    }
    await loadTasks()

    const mark = async (kind: string) => {
      if (!metricsFile) return
      try {
        await mkdir(dirname(metricsFile), { recursive: true })
        await appendFile(metricsFile, `${JSON.stringify({ t: Date.now(), kind })}\n`)
      } catch {
        // metrics are best effort; never block a command
      }
    }

    const reject = (command: string): string | undefined => {
      const argv = tokens(command)
      if (!argv) return "metacharacter or quoting"
      if (argv[0] !== "node" && !/\/node$/.test(argv[0])) return "interpreter not allowed"
      if (argv[1] !== SCRIPT && argv[1] !== absScript) return "script path not allowed"
      const sub = argv[2]
      if (!sub) return "missing subcommand"
      if (NAV.has(sub)) {
        for (const arg of argv.slice(3)) {
          if (arg.startsWith("/") || arg.includes("..")) return "absolute or parent path argument"
          if (/(^|[\\/])\.env($|[.:/])/.test(arg)) return "secrets file argument"
        }
        return undefined
      }
      if (sub === "refresh") return argv.length === 3 ? undefined : "refresh takes no args"
      if (sub === "task") {
        if (argv.length !== 4) return "task takes exactly one name"
        return tasks.has(argv[3]) ? undefined : "unknown task"
      }
      return "unknown subcommand"
    }

    await ctx.permission.hook("evaluate", async (event) => {
      if (event.agent !== AGENT) return
      if (event.action === "grep" || event.action === "glob") {
        event.effect = "deny"
        event.message = "graph-only: navigate with node tools/graph/graphq.mjs, not grep/glob"
        await mark(event.action)
        return
      }
      if (event.action.startsWith("browse")) {
        if (event.resources.some((r) => /^\d+$/.test(r.trim()))) {
          event.effect = "deny"
          event.message = "graph-only: numeric/foreign browse tab ids are not allowed; use your own named tab"
          await mark("browse-tab-denied")
        }
        return
      }
      if (event.action !== "shell") return
      for (const resource of event.resources) {
        const reason = reject(resource)
        if (reason) {
          event.effect = "deny"
          event.message = `graph-only: shell denied (${reason})`
          await mark("shell-denied")
          return
        }
      }
      await mark("shell-allowed")
    })

    await ctx.shell.hook("create.before", (event) => {
      if (!event.command.includes("graphq.mjs")) return
      event.cwd = root
      event.timeout = Math.min(event.timeout, 120_000)
      const env: Record<string, string | undefined> = {}
      for (const key of KEEP_ENV) env[key] = event.env[key]
      env.TMPDIR = env.TMPDIR ?? "/tmp/opencode"
      event.env = env
    })
  },
})
