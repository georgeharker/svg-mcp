// Pi extension: run the `svg-mcp` MCP server via the `sharedserver` CLI and inject the
// diagram-authoring directive into the system prompt.
//
// It is the Pi counterpart of svg-mcp's Claude Code and OpenCode plugins, and mirrors
// their behaviour:
//
//   1. Stand-down switch — if a combiner already serves svg-mcp (global MCP_COMBINER, or
//      the per-backend MCP_COMBINER_SERVES_SVG_MCP override, which wins), do NOT launch
//      a standalone backend. The combiner owns svg-mcp's lifecycle. Only the launch is
//      gated — the directive applies either way, since svg-mcp's tools are present via
//      the combiner too.
//   2. Process — on `session_start`, drive `sharedserver use … -- <svg-mcp serve argv>`
//      so one warm svg-mcp is running and refcounted (shared across clients), paying its
//      cold start (numpy + pillow) once. Released on `session_shutdown` when
//      `reason === "quit"` (reload/resume/fork keep the process and re-attach).
//   3. Directive — append the diagram-authoring text to the system prompt via
//      `before_agent_start` (analogue of CC's additionalContext / OpenCode's
//      system.transform).
//
// WHICH svg-mcp RUNS (mirrors the OpenCode plugin's resolveServeArgv):
//   default            uvx svg-mcp@<version>      (published release, pinned)
//   SVG_MCP_DEV=<dir>  uv run --project <dir>     (a dev checkout)
//   SVG_MCP_DEV=1      uv run --project <repo>    (in-repo source, if resolvable)
//
// MCP registration itself (pointing pi-mcp-adapter at svg-mcp) is a single mcp.json
// entry — see mcp.json.example and the README; static, and unnecessary when
// combiner-served. The sharedserver resolution is ported from plugins/opencode.

import { spawn, spawnSync } from "node:child_process"
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs"
import { homedir } from "node:os"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"
import type {
    AutocompleteItem,
    ExtensionAPI,
    ExtensionCommandContext,
    ExtensionContext,
    SessionShutdownEvent,
} from "./pi.js"
import { resolveSharedserver } from "./sharedserver-resolve.js"

const DEFAULT_PORT = 7731
const DEFAULT_NAME = "svg-mcp"
const DEFAULT_GRACE = "1h"
// Floor-only against sharedserver's latest release: svg-mcp consumes sharedserver rather
// than shipping it. Kept equal to the sibling plugins' value.
const SHAREDSERVER_MIN_VERSION = "0.6.7"
// The svg-mcp PyPI release this extension runs by default (`uvx svg-mcp@<v>`). Override
// per-launch with $SVG_MCP_VERSION. Kept IN LOCKSTEP with the repo release by
// scripts/bump-version.sh — a plugin shipped un-updated here served svg-mcp@0.2.6 for
// several releases. (Track the release this tag publishes; `latest` is not published
// to the pi extension store, so users on `@latest` can still miss releases.)
const SVG_MCP_TOOL_VERSION = "0.13.0-dev.0"

type LogFn = (level: "info" | "warn" | "error", message: string) => void

// ── the diagram-authoring directive ────────────────────────────────
// Appended to the system prompt so the agent reaches for svg-mcp's tools instead of
// hand-writing SVG XML. Canonical source: DIRECTIVE.md at the repo root; a
// release-time `prepack` copies it to this package's root as instructions.txt (see
// package.json). A dev/unbuilt run without the copy falls back to empty and injects
// nothing.
const SVG_DIAGRAM_DIRECTIVE: string = (() => {
    try {
        const here = dirname(fileURLToPath(import.meta.url))
        return readFileSync(join(here, "..", "instructions.txt"), "utf8")
    } catch {
        return ""
    }
})()
const DIRECTIVE_MARKER = SVG_DIAGRAM_DIRECTIVE.split("\n", 1)[0] ?? ""

// ── env configuration ──────────────────────────────────────────────
// svg-mcp's tool knobs use the shared SVG_MCP_* namespace (as its OpenCode plugin does),
// so a user's SVG_MCP_PORT/VERSION/DEV apply across every client. Pi-extension-specific
// toggles use PI_SVG_MCP_*.

function env(name: string): string | undefined {
    const v = process.env[name]
    return v !== undefined && v !== "" ? v : undefined
}

// ── stand-down switch (mirrors the CC hook's combiner_serves) ──────

function truthy(v: string | undefined): boolean {
    if (v == null) return false
    return !["", "0", "false", "no", "off"].includes(v.trim().toLowerCase())
}

/** Does a combiner serve `name`? The per-backend `MCP_COMBINER_SERVES_<NAME>` override
 *  wins over the global `MCP_COMBINER` switch (presence, even empty, counts). Shared
 *  cross-tool switches — NOT PI_-namespaced. */
function combinerServes(name: string): boolean {
    const key = "MCP_COMBINER_SERVES_" + name.toUpperCase().replace(/[-\s]/g, "_")
    if (key in process.env) return truthy(process.env[key])
    return truthy(process.env.MCP_COMBINER)
}

function onPath(cmd: string): boolean {
    return spawnSync(cmd, ["--version"], { stdio: "ignore", env: process.env, timeout: 5_000 }).status === 0
}

/** Repo-root guess for `SVG_MCP_DEV=1` — three levels up from dist/index.js
 *  (plugins/pi/dist → repo root), only if it holds svg-mcp source. */
function inRepoSource(): string | undefined {
    try {
        const root = fileURLToPath(new URL("../../..", import.meta.url))
        return existsSync(join(root, "pyproject.toml")) ? root : undefined
    } catch {
        return undefined
    }
}

// ── an svg-mcp already installed: used when at least this plugin's version ──
// The same rule as the Claude plugin's launcher and SessionStart hook (and cribsheet's
// plugins): an explicit override first, then an svg-mcp on PATH only if `svg-mcp --version`
// is at least the pinned version, else `uvx svg-mcp@<pinned version>`. A stale install is
// skipped rather than run against a plugin that expects newer behaviour. Versions compare by
// their dotted-numeric prefix, as the bash `version_ge` does (0.12.0-dev.4 counts as 0.12.0).

function numericPrefix(version: string): number[] {
    const head = version.match(/^[0-9.]*/)?.[0] ?? ""
    return head.split(".").slice(0, 3).map((part) => Number.parseInt(part, 10) || 0)
}

/** True when `have`'s dotted-numeric prefix is >= `want`'s. */
function versionGe(have: string, want: string): boolean {
    const a = numericPrefix(have)
    const b = numericPrefix(want)
    for (let i = 0; i < 3; i++) {
        const x = a[i] ?? 0
        const y = b[i] ?? 0
        if (x !== y) return x > y
    }
    return true
}

/** True when an `svg-mcp` on PATH reports at least `want` (any version when `want` is empty). */
function installedNewEnough(want: string): boolean {
    const r = spawnSync("svg-mcp", ["--version"], { stdio: "pipe", env: process.env, encoding: "utf8", timeout: 5_000 })
    if (r.error || r.status !== 0) return false
    const have = (r.stdout ?? "").trim().split(/\s+/).pop() ?? ""
    return !want || (have !== "" && versionGe(have, want))
}

// ── the pinned release, unless it can't be fetched ──
// When `uvx svg-mcp@<pin>` can't be fetched (a failed PyPI publish, say), try the latest
// release with a warning rather than starting no server: the rule every svg-mcp, cribsheet
// and mcp-combiner plugin follows. The plugin never waits on uvx for this: the uvx route is
// ONE command that decides for itself when it runs (like the Claude launcher), so a slow cold
// fetch is just slow, never a failure. The visible warning comes from pinnedProbeWarning(), a
// background run of the same probe started only when this plugin is starting the server.
// Only the plugin's own pin falls back; an explicit version is used as given.
const PIN_LAUNCHER = [
    'pin="$1"; shift',
    'if uvx "svg-mcp@$pin" --version >/dev/null 2>&1; then exec uvx "svg-mcp@$pin" "$@"; fi',
    'echo "svg-mcp: the pinned release svg-mcp@$pin could not be fetched; trying the latest release" >&2',
    'exec uvx svg-mcp "$@"',
].join("\n")

const pinnedFallbackWarning = (pin: string) =>
    `svg-mcp: the pinned release svg-mcp@${pin} could not be fetched; trying the latest release`

/** The uvx argv for `tail`: an explicit version as given; the plugin's pin through the
 *  self-deciding launcher (`pinned`: worth the background fallback check); plain `svg-mcp`
 *  when there is no pin. */
function uvxArgv(explicit: string | undefined, tail: string[]): { argv: string[]; pinned?: boolean } {
    if (explicit) return { argv: ["uvx", `svg-mcp@${explicit}`, ...tail] }
    const pin = SVG_MCP_TOOL_VERSION
    if (!pin) return { argv: ["uvx", "svg-mcp", ...tail] }
    return { argv: ["sh", "-c", PIN_LAUNCHER, "svg-mcp-launcher", pin, ...tail], pinned: true }
}

/** Without blocking: probe the pin and call `warn` if uvx ran and couldn't fetch it. A probe
 *  that is killed or can't start says nothing (the launcher still decides correctly). */
function pinnedProbeWarning(env: NodeJS.ProcessEnv, warn: (msg: string) => void): void {
    const pin = SVG_MCP_TOOL_VERSION
    if (!pin) return
    const child = spawn("uvx", [`svg-mcp@${pin}`, "--version"],
        { stdio: "ignore", env, timeout: 120_000 })  // a stalled uvx never outlives the host
    child.on("error", () => {})
    child.on("exit", (code, signal) => {
        if (signal === null && code !== null && code !== 0) warn(pinnedFallbackWarning(pin))
    })
    child.unref()
}

/** Resolve the argv that serves svg-mcp over streamable-http, or a `missing` runner. */
function resolveServeArgv(port: string): { argv: string[]; missing?: string; pinned?: boolean } {
    const dev = env("SVG_MCP_DEV")
    // A checkout when uv can run it; otherwise fall through (as bin/svg-mcp and the skill verb do).
    if (dev && onPath("uv")) {
        const project = dev !== "1" && existsSync(dev) ? dev : inRepoSource()
        if (project) {
            return {
                argv: ["uv", "run", "--project", project, "svg-mcp", "--transport", "streamable-http", "--port", port],
            }
        }
        // dev requested but no checkout given and no in-repo source — fall through.
    }
    // An explicit SVG_MCP_VERSION means exactly that release; otherwise a current install wins.
    if (!env("SVG_MCP_VERSION") && installedNewEnough(SVG_MCP_TOOL_VERSION)) {
        return { argv: ["svg-mcp", "--transport", "streamable-http", "--port", port] }
    }
    if (!onPath("uvx")) return { argv: [], missing: "uvx" }
    return uvxArgv(env("SVG_MCP_VERSION"), ["--transport", "streamable-http", "--port", port])
}

// ── sharedserver lifecycle ─────────────────────────────────────────

type Attachment = { binary: string; name: string }
let attachment: Attachment | null = null

/** Process-global guard — jiti loads extensions with moduleCache:false, so every
 *  session bind (parent + each subagent child) re-instantiates this module with
 *  fresh state; a module-level flag resets and stacks another handler per bind.
 *  Symbol.for survives the isolation, installing the handlers once per process. */
const CLEANUP_GUARD = Symbol.for("pi-svg-mcp:cleanup-installed")

function installProcessCleanup() {
    const g = globalThis as Record<symbol, boolean | undefined>
    if (g[CLEANUP_GUARD]) return
    g[CLEANUP_GUARD] = true
    process.on("exit", () => detach())
    for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"] as NodeJS.Signals[]) {
        const handler = () => {
            detach()
            // Remove our listener before re-raising: re-killing with the handler
            // still installed re-delivers the signal to it forever (loop verified —
            // ctrl+c wedged pi instead of exiting). Gone, the re-raise falls
            // through to the default disposition and terminates.
            process.removeListener(sig, handler)
            process.kill(process.pid, sig)
        }
        process.on(sig, handler)
    }
}

function detach() {
    if (!attachment) return
    const { binary, name } = attachment
    attachment = null
    spawnSync(binary, ["unuse", name, "--pid", String(process.pid)], { stdio: "ignore", env: process.env })
}

// ── the extension ──────────────────────────────────────────────────

export default function svgMcp(pi: ExtensionAPI): void {
    const notify = env("PI_SVG_MCP_NOTIFY") !== "false"
    const wantInstructions = env("PI_SVG_MCP_INSTRUCTIONS") !== "false"
    const manage = env("PI_SVG_MCP_MANAGE") !== "false"
    const name = env("PI_SVG_MCP_NAME") ?? DEFAULT_NAME
    const served = combinerServes(name)

    // ── directive: appended every turn (dup-guarded across turns) ──
    pi.on("before_agent_start", (event) => {
        if (!wantInstructions || !SVG_DIAGRAM_DIRECTIVE) return
        // A named prompt section where Pi supports it. Returning a systemPrompt instead makes
        // it a fixed forced text, so changes later handlers make to systemPromptOptions (skills,
        // other sections) never reach the model; sections are diffed by Pi per turn.
        const opts = event.systemPromptOptions
        if (opts && opts.forceSystemPrompt === undefined) {
            opts.sections = { ...(opts.sections ?? {}), "svg-mcp": SVG_DIAGRAM_DIRECTIVE }
            return
        }
        // Older Pi, or another extension already forced the prompt: append, without
        // stacking duplicates across turns (the chained prompt carries forward).
        if (DIRECTIVE_MARKER && event.systemPrompt.includes(DIRECTIVE_MARKER)) return
        return { systemPrompt: `${event.systemPrompt}\n\n${SVG_DIAGRAM_DIRECTIVE}` }
    })

    // ── /svg-mcp command: inspect the extension (verb: system-prompt) ──
    pi.registerCommand("svg-mcp", {
        description:
            "svg-mcp extension — verbs: system-prompt (show the injected directive), install-config [path] (write mcp.json), skill [install|uninstall|status] (the svg-authoring skill in ~/.agents/skills)",
        getArgumentCompletions: (prefix) => completeVerbs(prefix),
        handler: (args, ctx) => {
            const [verb, ...rest] = args.trim().split(/\s+/)
            if (verb === "" || verb === "system-prompt") {
                showDirective(ctx, "svg-mcp", SVG_DIAGRAM_DIRECTIVE, wantInstructions)
                return
            }
            if (verb === "install-config") {
                installConfig(ctx, rest.join(" ") || undefined)
                return
            }
            if (verb === "skill") {
                runSkills(ctx, rest[0] ?? "install")
                return
            }
            ctx.ui?.notify?.(`svg-mcp: unknown verb "${verb}". Try: system-prompt, install-config, skill`, "warn")
        },
    })

    // Combiner-served or manage=false: nothing to launch. The directive still applies.
    if (served || !manage) return

    // ── process: launch on session_start, release on session_shutdown("quit") ──
    pi.on("session_start", (_event, ctx) => {
        if (attachment) return

        const log = makeLog(ctx, notify)
        const binary = resolveSharedserver(
            {
                label: "svg-mcp",
                minVersion: SHAREDSERVER_MIN_VERSION,
                installerUrl:
                    "https://github.com/georgeharker/sharedserver/releases/latest/download/sharedserver-installer.sh",
            },
            env("SHAREDSERVER_BIN"),
            process.env,
            log,
        )
        if (!binary) {
            log("error", "sharedserver binary not found; set $SHAREDSERVER_BIN, or PI_SVG_MCP_MANAGE=false")
            return
        }

        const port = env("SVG_MCP_PORT") ?? String(DEFAULT_PORT)
        const { argv, missing, pinned } = resolveServeArgv(port)
        if (missing) {
            log(
                "error",
                `\`${missing}\` not on PATH; install uv (https://docs.astral.sh/uv/), or PI_SVG_MCP_MANAGE=false`,
            )
            return
        }

        const grace = env("PI_SVG_MCP_GRACE") ?? DEFAULT_GRACE
        const useArgs = [
            "use",
            name,
            "--pid",
            String(process.pid),
            "--grace-period",
            grace,
            "--metadata",
            `pi-${process.pid}`,
        ]
        const logFile = env("PI_SVG_MCP_LOG")
        if (logFile && logFile !== "none") useArgs.push("--log-file", logFile)
        useArgs.push("--", ...argv)

        installProcessCleanup()
        // Only when this session is STARTING the server (sharedserver check: 0 active, 1 in
        // grace) does the pinned-release warning matter; attaching sessions pay nothing.
        if (pinned) {
            const pre = spawnSync(binary, ["check", name], { stdio: "ignore", env: process.env, timeout: 5_000 })
            if (pre.status !== 0 && pre.status !== 1) pinnedProbeWarning(process.env, (m) => log("warn", m))
        }
        const result = spawnSync(binary, useArgs, { stdio: "pipe", env: process.env })
        if (result.error) {
            log("error", `${name}: failed to spawn sharedserver (${result.error.message})`)
            return
        }
        if (result.status !== 0) {
            const stderr = result.stderr?.toString().trim()
            log("error", `${name}: sharedserver use exited ${result.status}${stderr ? ` (${stderr})` : ""}`)
            return
        }

        attachment = { binary, name }
        log("info", `svg-mcp "${name}" attached on port ${port} (${argv.join(" ")})`)
    })

    pi.on("session_shutdown", (event: SessionShutdownEvent) => {
        if (event.reason === "quit") detach()
    })
}

// ── helpers ────────────────────────────────────────────────────────

// The verbs the extension's slash command understands. `system-prompt` shows the
// directive this extension injects — the show-command pattern from pi-custom-system-prompt,
// since `before_agent_start` injections are per-turn and never appear in Pi's own
// `/system-prompt` (which reports the base prompt only).
const COMMAND_VERBS = ["system-prompt", "install-config", "skill"]
function completeVerbs(prefix: string): AutocompleteItem[] | null {
    const p = prefix.trim()
    const matches = COMMAND_VERBS.filter((v) => v.startsWith(p))
    return matches.length ? matches.map((v) => ({ value: v, label: v })) : null
}

// ── /svg-mcp skill [install|uninstall|status]: the svg-authoring skill on disk ──
// Pi reads ~/.agents/skills, the contract's `agents` target. Runs the server's own CLI
// (`svg-mcp skills <action> --target agents`), resolved like the server launch: a checkout
// under SVG_MCP_DEV, else an installed svg-mcp if new enough, else `uvx svg-mcp@<pinned>`.
const SKILL_ACTIONS = ["install", "uninstall", "status"]

function skillsArgv(action: string): { argv: string[]; missing?: string; pinned?: boolean } {
    const tail = ["skills", action, "--target", "agents"]
    const dev = env("SVG_MCP_DEV")
    if (dev && onPath("uv")) {
        // A dev checkout when uv can run it; otherwise fall through to the pinned release.
        const project = dev !== "1" && existsSync(dev) ? dev : inRepoSource()
        if (project) return { argv: ["uv", "run", "--project", project, "svg-mcp", ...tail] }
    }
    if (!env("SVG_MCP_VERSION") && installedNewEnough(SVG_MCP_TOOL_VERSION)) {
        return { argv: ["svg-mcp", ...tail] }
    }
    if (!onPath("uvx")) return { argv: [], missing: "uvx" }
    // The launcher's own fallback warning arrives on stderr, which the verb reports.
    return uvxArgv(env("SVG_MCP_VERSION"), tail)
}

function runSkills(ctx: ExtensionCommandContext, action: string): void {
    const notify = (msg: string, level: "info" | "warn" | "error") => ctx.ui?.notify?.(msg, level)
    if (!SKILL_ACTIONS.includes(action)) {
        notify(`svg-mcp skill: unknown action "${action}". Try: ${SKILL_ACTIONS.join(", ")}`, "warn")
        return
    }
    const { argv, missing } = skillsArgv(action)
    if (missing) {
        notify(`svg-mcp skill: \`${missing}\` not on PATH; install uv (https://docs.astral.sh/uv/)`, "error")
        return
    }
    const [cmd, ...args] = argv
    const result = spawnSync(cmd, args, { stdio: "pipe", env: process.env, encoding: "utf8" })
    const out = `${result.stdout ?? ""}${result.stderr ?? ""}`.trim()
    if (result.error) notify(`svg-mcp skill: ${result.error.message}`, "error")
    else notify(out || `svg-mcp skill ${action}: done`, result.status === 0 ? "info" : "warn")
}

// ── /svg-mcp install-config: write the pi-mcp-adapter mcp.json entry ──
// A USER-INVOKED write — on request, merge the svg-mcp entry into pi-mcp-adapter's
// mcp.json, wired for svg-mcp's optional inbound bearer auth:
//
//   { "url": "…/mcp", "auth": "bearer", "bearerTokenEnv": "SVG_MCP_AUTH_TOKEN" }
//
// - auth:"bearer" → the adapter attaches `Authorization: Bearer <token>` (it gates the
//   header on `auth === "bearer"`, NOT on bearerTokenEnv alone), AND makes
//   supportsOAuth() false so a wrong/missing token surfaces as an honest 401 rather
//   than a Dynamic-Client-Registration 404.
// - bearerTokenEnv → names the env var the token is read from at connect (nothing
//   written to disk). The backend enforces only when SVG_MCP_AUTH_TOKEN is set on ITS
//   side; unset ⇒ open, the env var is unset here too so no header is sent. The one
//   shape is correct whether or not auth is enabled. Ported from mcp-companion's
//   /mcp-combiner install-config.

function expandHome(p: string): string {
    if (p === "~") return homedir()
    if (p.startsWith("~/")) return join(homedir(), p.slice(2))
    return p
}

/** The URL the adapter should reach svg-mcp at — 127.0.0.1:<port>/mcp with the same
 *  port defaults the backend serves on ($SVG_MCP_PORT, else 7731). */
function defaultSvgUrl(): string {
    let port = DEFAULT_PORT
    const raw = env("SVG_MCP_PORT")
    if (raw !== undefined) {
        const n = Number(raw)
        if (Number.isInteger(n) && n > 0) port = n
    }
    return `http://127.0.0.1:${port}/mcp`
}

function installConfig(ctx: ExtensionCommandContext, pathArg?: string): void {
    const target = pathArg ? expandHome(pathArg) : join(homedir(), ".config", "mcp", "mcp.json")
    const key = DEFAULT_NAME

    // Read + parse existing (tolerate absence; refuse to clobber non-JSON).
    let doc: Record<string, unknown> = {}
    if (existsSync(target)) {
        try {
            const parsed = JSON.parse(readFileSync(target, "utf8"))
            if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
                ctx.ui?.notify?.(`svg-mcp: ${target} is not a JSON object; not overwriting`, "error")
                return
            }
            doc = parsed as Record<string, unknown>
        } catch (e) {
            ctx.ui?.notify?.(`svg-mcp: ${target} is not valid JSON; not overwriting (${e})`, "error")
            return
        }
    }

    const servers = (doc.mcpServers ??= {}) as Record<string, Record<string, unknown>>
    const prev = (servers[key] ?? {}) as Record<string, unknown>
    const before = JSON.stringify(prev)
    // Preserve any existing url and other fields; only ensure the auth-wiring keys.
    servers[key] = {
        ...prev,
        url: typeof prev.url === "string" && prev.url ? prev.url : defaultSvgUrl(),
        auth: "bearer",
        bearerTokenEnv: "SVG_MCP_AUTH_TOKEN",
    }
    const existed = before !== "{}" && Object.keys(prev).length > 0
    const changed = before !== JSON.stringify(servers[key])

    try {
        mkdirSync(dirname(target), { recursive: true })
        writeFileSync(target, `${JSON.stringify(doc, null, 2)}\n`, "utf8")
    } catch (e) {
        ctx.ui?.notify?.(`svg-mcp: failed to write ${target} (${e})`, "error")
        return
    }

    const what = !existed ? "added" : changed ? "updated" : "already configured"
    ctx.ui?.notify?.(
        `svg-mcp: ${what} "${key}" in ${target}\n` +
            `Sends "Authorization: Bearer $SVG_MCP_AUTH_TOKEN" when that env var is set ` +
            `(auth:"bearer" both sends the token and suppresses OAuth probing). ` +
            `Run /reload so pi-mcp-adapter re-reads mcp.json.`,
        "info",
    )
}

const SHOW_LIMIT = 1600
function showDirective(ctx: ExtensionCommandContext, label: string, directive: string, enabled: boolean): void {
    if (!directive) {
        ctx.ui?.notify?.(`${label}: no directive bundled (instructions.txt missing)`, "warn")
        return
    }
    const head = enabled
        ? `${label} directive — injected into the system prompt on every turn (before_agent_start):`
        : `${label} directive — injection is DISABLED this session; it would be:`
    const body =
        directive.length > SHOW_LIMIT
            ? `${directive.slice(0, SHOW_LIMIT)}\n\n… (${directive.length} chars total)`
            : directive
    ctx.ui?.notify?.(`${head}\n\n${body}`, "info")
}

function makeLog(ctx: ExtensionContext, notify: boolean): LogFn {
    return (level, message) => {
        const line = `svg-mcp: ${message}`
        if (notify && ctx.hasUI && ctx.ui?.notify) {
            ctx.ui.notify(line, level === "error" ? "error" : level === "warn" ? "warn" : "info")
        } else if (level === "error" || level === "warn") {
            process.stderr.write(`${line}\n`)
        }
    }
}
