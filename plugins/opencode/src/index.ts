// OpenCode plugin: run the `svg-mcp` MCP server via the `sharedserver` CLI and
// register its HTTP endpoint with OpenCode.
//
// This is the OpenCode counterpart of svg-mcp's Claude Code plugin (a SessionStart
// shell hook + `claude mcp add`). It mirrors that hook's behaviour exactly:
//
//   1. Stand-down switch — if a combiner already serves svg-mcp (the global
//      MCP_COMBINER switch, or the per-backend MCP_COMBINER_SERVES_SVG_MCP
//      override, which wins), do NOTHING: don't register a standalone entry and
//      don't launch a backend. The combiner owns svg-mcp's lifecycle. This is the
//      parity-critical bit the combiner's own plugin doesn't need.
//   2. Registration — inject a `type: "remote"` entry into OpenCode's `mcp`
//      config via the `config` hook (OpenCode has no static .mcp.json). Not adding
//      an entry IS "removing" it — the hook rebuilds config each start — so the
//      combiner-served branch simply returns without adding.
//   3. Process — drive `sharedserver use … -- <svg-mcp serve argv>` so one warm
//      svg-mcp is running and refcounted (shared across clients), paying its cold
//      start (numpy + pillow) once. `unuse` on exit.
//
// WHICH svg-mcp RUNS (mirrors the CC hook's _serve_argv):
//   SVG_MCP_DEV=<dir>  uv run --project <dir>      (a dev checkout)
//   SVG_MCP_DEV=1      uv run --project <repo>     (in-repo source, if resolvable)
//   version / SVG_MCP_VERSION   uvx svg-mcp@<that version>, as given
//   an svg-mcp on PATH at least this plugin's version
//   default            uvx svg-mcp@<version>, else the latest release with a warning

import { spawn, spawnSync } from "node:child_process"
import { existsSync, readFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"
import type { Plugin } from "@opencode-ai/plugin"
import { resolveSharedserver } from "./sharedserver-resolve.js"

type Options = {
    // ── Registration ──────────────────────────────────────────────
    /** Key under OpenCode's `mcp` config. Default `"svg-mcp"`. */
    mcpName?: string
    /** Explicit MCP URL to register. Default `http://127.0.0.1:<port>/mcp`. */
    url?: string
    /** Register the MCP endpoint with OpenCode. Default `true`. */
    register?: boolean
    /** Inject the svg-mcp diagram-authoring directive into the system prompt.
     *  Default `true`. */
    instructions?: boolean

    // ── Process management ────────────────────────────────────────
    /** Launch/attach svg-mcp via sharedserver. Default `true`.
     *  `false` → registration only (assume something else runs it). */
    manage?: boolean
    /** Explicit path to the `sharedserver` binary. */
    binary?: string
    /** Override SHAREDSERVER_LOCKDIR for child invocations. */
    lockdir?: string
    /** sharedserver instance name. Default `"svg-mcp"`. */
    name?: string
    /** sharedserver grace period, e.g. "30m", "1h". Default `"1h"`. */
    gracePeriod?: string
    /** Capture svg-mcp's stdout/stderr to this path (sharedserver `--log-file`). */
    logFile?: string

    // ── svg-mcp invocation ────────────────────────────────────────
    /** HTTP port svg-mcp serves on. Default `7731` (or `$SVG_MCP_PORT`). */
    port?: number
    /** Pin the PyPI release to serve. Default this package's version (kept in
     *  lockstep with the svg-mcp release), or `$SVG_MCP_VERSION`. */
    version?: string
    /** Dev checkout to `uv run --project <dir>` instead of `uvx`. A path, or
     *  `true`/`"1"` to use the in-repo source. Else `$SVG_MCP_DEV`. */
    dev?: string | boolean

    /** Show TUI toasts for attach/health outcomes. Default `true`. */
    notify?: boolean
}

type LogFn = (level: "info" | "warn" | "error", message: string) => void
type ToastFn = (variant: "success" | "warning" | "error", message: string) => void
type OcClient = Parameters<Plugin>[0]["client"]

const DEFAULT_PORT = 7731
const DEFAULT_NAME = "svg-mcp"
const DEFAULT_GRACE = "1h"

// ── pinned svg-mcp tool version ────────────────────────────────────

/** The svg-mcp PyPI release this plugin runs by default (`uvx svg-mcp@<v>`).
 *  Kept IN LOCKSTEP with the repo release by scripts/bump-version.sh — it
 *  shipped stale at 0.2.6 for several releases, so fresh installs pinned to a
 *  years-old server. Override per-launch with the `version` option or
 *  `$SVG_MCP_VERSION`. */
const SVG_MCP_TOOL_VERSION = "0.13.0-dev.1"

// ── the diagram-authoring directive ────────────────────────────────
// Appended to the system prompt so the agent reaches for svg-mcp's tools instead of
// hand-writing SVG XML (the analogue of the Claude Code plugin's SessionStart
// additionalContext). Canonical source: DIRECTIVE.md at the repo root.
// instructions.txt at this package's root is a committed real copy of it — never a
// symlink (a ../../ link dangles in install caches that copy only the plugin subtree)
// — re-synced by scripts/bump-version.sh at every release, with the npm `prepack`
// copy step kept as a belt for ad-hoc publishes (see package.json `prepack`/`files`).
// We read the copy ONCE here so the published npm package is self-contained without
// duplicating the text in source. A dev/unbuilt run (no copy present) falls back to an
// empty string and simply injects nothing.
const SVG_DIAGRAM_DIRECTIVE: string = (() => {
    try {
        // dist/index.js lives in dist/; the packed copy ships at the package root.
        const here = dirname(fileURLToPath(import.meta.url))
        return readFileSync(join(here, "..", "instructions.txt"), "utf8")
    } catch {
        return ""
    }
})()

/** Repo root guess for `SVG_MCP_DEV=1` — three levels up from dist/index.js
 *  (plugins/opencode/dist → repo root), only if it holds svg-mcp source. */
function inRepoSource(): string | undefined {
    try {
        const root = fileURLToPath(new URL("../../..", import.meta.url))
        return existsSync(join(root, "pyproject.toml")) ? root : undefined
    } catch {
        return undefined
    }
}

// ── stand-down switch (mirrors the CC hook's combiner_serves) ──────

function truthy(v: string | undefined): boolean {
    if (v == null) return false
    return !["", "0", "false", "no", "off"].includes(v.trim().toLowerCase())
}

/** Does a combiner serve `name`? The per-backend `MCP_COMBINER_SERVES_<NAME>`
 *  override wins over the global `MCP_COMBINER` switch (presence, even empty,
 *  counts as an override — matching the CC hook's `+set` test). */
function combinerServes(name: string, env: NodeJS.ProcessEnv): boolean {
    const key = "MCP_COMBINER_SERVES_" + name.toUpperCase().replace(/[-\s]/g, "_")
    if (key in env) return truthy(env[key])
    return truthy(env.MCP_COMBINER)
}

// ── sharedserver binary resolution (ported from opencode-mcp-combiner) ──

// Resolution lives in a module vendored byte-identical from georgeharker/sharedserver
// (scripts/sync-vendored.sh), so the Claude hook's bin/sharedserver and this plugin
// answer "which sharedserver, and why" identically. Floor-only against the latest
// release: svg-mcp consumes sharedserver rather than shipping it, so version lockstep
// between them would be meaningless.
const SHAREDSERVER_MIN_VERSION = "0.6.7"

function resolveBinary(
    override: string | undefined,
    env: NodeJS.ProcessEnv,
    log?: LogFn,
    toast?: ToastFn,
): string | undefined {
    return resolveSharedserver(
        {
            label: "svg-mcp",
            minVersion: SHAREDSERVER_MIN_VERSION,
            installerUrl:
                "https://github.com/georgeharker/sharedserver/releases/latest/download/sharedserver-installer.sh",
        },
        override,
        env,
        log,
        toast,
    )
}

function onPath(cmd: string, env: NodeJS.ProcessEnv): boolean {
    return spawnSync(cmd, ["--version"], { stdio: "ignore", env, timeout: 5_000 }).status === 0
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
function installedNewEnough(want: string, env: NodeJS.ProcessEnv): boolean {
    const r = spawnSync("svg-mcp", ["--version"], { stdio: "pipe", env, encoding: "utf8", timeout: 5_000 })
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

// ── svg-mcp serve argv (mirrors the CC hook's _serve_argv) ─────────

/** Resolve the argv that serves svg-mcp over streamable-http, or undefined when
 *  the required runner (uvx / uv) is missing. */
function resolveServeArgv(
    opts: Options,
    env: NodeJS.ProcessEnv,
    port: number,
): { argv: string[]; missing?: string; pinned?: boolean } {
    const dev = opts.dev ?? env.SVG_MCP_DEV
    // A checkout when uv can run it; otherwise fall through (as bin/svg-mcp does).
    if (dev && onPath("uv", env)) {
        const project =
            typeof dev === "string" && dev !== "1" && existsSync(dev) ? dev : inRepoSource()
        if (!project) {
            // dev requested but no checkout given and no in-repo source (published
            // package has none) — fall through to the published release.
        } else {
            return {
                argv: ["uv", "run", "--project", project, "svg-mcp",
                       "--transport", "streamable-http", "--port", String(port)],
            }
        }
    }
    // An explicit version (option or SVG_MCP_VERSION) means exactly that release; otherwise a
    // current install wins.
    if (!opts.version && !env.SVG_MCP_VERSION && installedNewEnough(SVG_MCP_TOOL_VERSION, env)) {
        return { argv: ["svg-mcp", "--transport", "streamable-http", "--port", String(port)] }
    }
    if (!onPath("uvx", env)) return { argv: [], missing: "uvx" }
    return uvxArgv(opts.version ?? env.SVG_MCP_VERSION,
                   ["--transport", "streamable-http", "--port", String(port)])
}

// ── sharedserver lifecycle (ported) ────────────────────────────────

type PreState = "active" | "grace" | "stopped" | "unknown"

function preCheck(binary: string, name: string, env: NodeJS.ProcessEnv): PreState {
    const result = spawnSync(binary, ["check", name], { stdio: "ignore", env })
    switch (result.status) {
        case 0: return "active"
        case 1: return "grace"
        case 2: return "stopped"
        default: return "unknown"
    }
}

type ServerInfo = { pid?: number; state?: string }

function readServerInfo(binary: string, name: string, env: NodeJS.ProcessEnv): ServerInfo | undefined {
    const result = spawnSync(binary, ["info", name, "--json"], { env })
    if (result.status !== 0) return undefined
    try {
        return JSON.parse(result.stdout.toString()) as ServerInfo
    } catch {
        return undefined
    }
}

function isPidAlive(pid: number): boolean {
    try {
        process.kill(pid, 0)
        return true
    } catch {
        return false
    }
}

type Attached = { binary: string; name: string; env: NodeJS.ProcessEnv }

const attached: Attached[] = []
let cleanupInstalled = false

function installCleanup() {
    if (cleanupInstalled) return
    cleanupInstalled = true

    const drain = () => {
        while (attached.length) {
            const s = attached.pop()!
            spawnSync(s.binary, ["unuse", s.name, "--pid", String(process.pid)], {
                stdio: "ignore",
                env: s.env,
            })
        }
    }

    process.on("exit", drain)
    for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"] as NodeJS.Signals[]) {
        process.on(sig, () => {
            drain()
            process.kill(process.pid, sig)
        })
    }
}

// ── health checks (ported) ─────────────────────────────────────────

function scheduleProcessHealthCheck(
    binary: string, name: string, env: NodeJS.ProcessEnv,
    log: LogFn, toast: ToastFn, delayMs: number,
) {
    setTimeout(() => {
        const info = readServerInfo(binary, name, env)
        if (!info) {
            log("warn", `${name}: process health check returned no data`)
            return
        }
        if (info.state && info.state !== "active") {
            const msg = `${name}: not active after start (state: ${info.state})`
            log("error", msg); toast("error", msg); return
        }
        if (info.pid && !isPidAlive(info.pid)) {
            const msg = `${name}: PID ${info.pid} died shortly after start`
            log("error", msg); toast("error", msg); return
        }
        log("info", `${name}: process healthy (pid=${info.pid}, state=${info.state})`)
    }, delayMs).unref()
}

/** How long the MCP health check keeps re-checking before it reports a problem: a first run
 *  fetches svg-mcp through uvx, which can take ~10 s cold, so a single check at 5 s would
 *  report a server that is merely still starting as failed. */
const MCP_HEALTH_GIVE_UP_MS = 30_000
const MCP_HEALTH_RETRY_MS = 5_000

function scheduleMcpHealthCheck(
    client: OcClient, mcpName: string, log: LogFn, toast: ToastFn, delayMs: number,
    waitedMs = 0,
) {
    setTimeout(() => {
        const waited = waitedMs + delayMs
        const retry = () => {
            if (waited >= MCP_HEALTH_GIVE_UP_MS) return false
            scheduleMcpHealthCheck(client, mcpName, log, toast, MCP_HEALTH_RETRY_MS, waited)
            return true
        }
        client.mcp
            .status()
            .then((res) => {
                const st = res.data?.[mcpName]
                if (!st) {
                    if (!retry()) log("warn", `${mcpName}: not present in OpenCode mcp status yet`)
                    return
                }
                switch (st.status) {
                    case "connected":
                        log("info", `${mcpName}: connected`)
                        toast("success", `${mcpName}: connected`)
                        break
                    case "failed":
                        // Possibly still starting (a cold uvx fetch): re-check before reporting.
                        if (!retry()) toast("error", `${mcpName}: failed — ${st.error ?? "unknown error"}`)
                        break
                    case "needs_auth":
                    case "needs_client_registration":
                        toast("warning", `${mcpName}: ${st.status}`)
                        break
                    default:
                        if (!retry()) log("info", `${mcpName}: status ${st.status}`)
                }
            })
            .catch((err: unknown) => {
                log("warn", `${mcpName}: mcp status check failed: ${err instanceof Error ? err.message : String(err)}`)
            })
    }, delayMs).unref()
}

// ── plugin ─────────────────────────────────────────────────────────

const SvgMcpPlugin: Plugin = async ({ client }, options) => {
    const opts = (options ?? {}) as Options
    const notify = opts.notify !== false

    const log: LogFn = (level, message) => {
        client.app.log({ body: { service: "svg-mcp", level, message } }).catch(() => {})
    }
    const toast: ToastFn = (variant, message) => {
        if (!notify) return
        setTimeout(() => {
            client.tui.showToast({ body: { title: "svg-mcp", message, variant } }).catch(() => {})
        }, 1500).unref()
    }

    const env: NodeJS.ProcessEnv = { ...process.env }
    if (opts.lockdir) env.SHAREDSERVER_LOCKDIR = opts.lockdir

    const portEnv = env.SVG_MCP_PORT ? Number(env.SVG_MCP_PORT) : undefined
    const port = opts.port ?? (portEnv && !Number.isNaN(portEnv) ? portEnv : DEFAULT_PORT)
    const mcpName = opts.mcpName ?? DEFAULT_NAME
    const name = opts.name ?? DEFAULT_NAME
    const register = opts.register !== false
    const wantInstructions = opts.instructions !== false
    const url = opts.url ?? `http://127.0.0.1:${port}/mcp`

    const served = combinerServes(mcpName, env)

    // The registration half — contributed each start. When combiner-served we add
    // nothing (the combiner exposes svg-mcp's tools); a user-defined entry is left
    // untouched either way.
    const configHook = async (cfg: { mcp?: Record<string, unknown> }) => {
        if (!register) return
        cfg.mcp ??= {}
        if (cfg.mcp[mcpName]) {
            log("info", `mcp "${mcpName}" already configured by the user; leaving as-is`)
            return
        }
        if (served) {
            log("info", `a combiner serves "${mcpName}"; not registering a standalone entry`)
            return
        }
        // Present the inbound-auth bearer when SVG_MCP_AUTH_TOKEN is set — the backend
        // (server.py) enforces the same token. This hook runs in-process, so unlike a
        // Claude Code headersHelper it reads the token from the env directly. Unset ⇒
        // no header, open exactly as before.
        const authToken = env.SVG_MCP_AUTH_TOKEN?.trim()
        const headers = authToken ? { Authorization: `Bearer ${authToken}` } : undefined
        cfg.mcp[mcpName] = { type: "remote", url, enabled: true, ...(headers ? { headers } : {}) }
        log("info", `registered mcp "${mcpName}" → ${url}${headers ? " (bearer auth)" : ""}`)
    }

    // The directive: appended to the system prompt each session (analogue of the CC
    // plugin's SessionStart additionalContext). Injected regardless of `served` — the
    // tools are present via the combiner too.
    const systemHook = async (_input: unknown, output: { system: string[] }) => {
        if (!wantInstructions || !SVG_DIAGRAM_DIRECTIVE) return
        output.system.push(SVG_DIAGRAM_DIRECTIVE)
    }

    const hooks = {
        config: configHook,
        "experimental.chat.system.transform": systemHook,
    }

    // The process half — skipped when combiner-served or manage=false.
    if (served) {
        log("info", `a combiner serves "${mcpName}"; not launching a standalone backend`)
        return hooks
    }
    const manage = opts.manage !== false
    if (!manage) {
        log("info", `manage=false; registering ${url} only (assuming svg-mcp is started elsewhere)`)
        scheduleMcpHealthCheck(client, mcpName, log, toast, 5000)
        return hooks
    }

    const binary = resolveBinary(opts.binary, env, log, toast)
    if (!binary) {
        const msg = "sharedserver binary not found; set `binary`/`$SHAREDSERVER_BIN`, or use manage:false"
        log("error", msg); toast("error", msg); return hooks
    }
    const { argv, missing, pinned } = resolveServeArgv(opts, env, port)
    if (missing) {
        const msg = `\`${missing}\` not on PATH; install uv (https://docs.astral.sh/uv/), or use manage:false`
        log("error", msg); toast("error", msg); return hooks
    }

    const useArgs = [
        "use", name,
        "--pid", String(process.pid),
        "--grace-period", opts.gracePeriod ?? DEFAULT_GRACE,
        "--metadata", `opencode-${process.pid}`,
    ]
    if (opts.logFile) useArgs.push("--log-file", opts.logFile)
    useArgs.push("--", ...argv)

    installCleanup()
    const pre = preCheck(binary, name, env)
    // Only when this plugin is STARTING the server does the pinned-release warning matter.
    if (pinned && (pre === "stopped" || pre === "unknown")) {
        pinnedProbeWarning(env, (m) => { log("warn", m); toast("warning", m) })
    }
    const result = spawnSync(binary, useArgs, { stdio: "pipe", env })

    if (result.error) {
        const msg = `${name}: failed to spawn sharedserver (${result.error.message})`
        log("error", msg); toast("error", msg); return hooks
    }
    if (result.status !== 0) {
        const stderr = result.stderr?.toString().trim()
        const msg = `${name}: sharedserver use exited ${result.status}${stderr ? ` (${stderr})` : ""}`
        log("error", msg); toast("error", msg); return hooks
    }

    attached.push({ binary, name, env })
    if (pre === "stopped" || pre === "unknown") {
        log("info", `started svg-mcp "${name}" (${argv.join(" ")})`)
    } else {
        log("info", `attached to running svg-mcp "${name}" (was ${pre})`)
    }

    scheduleProcessHealthCheck(binary, name, env, log, toast, 2500)
    scheduleMcpHealthCheck(client, mcpName, log, toast, 5000)
    return hooks
}

export default SvgMcpPlugin
