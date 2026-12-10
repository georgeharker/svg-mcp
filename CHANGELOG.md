# Changelog

All notable changes to svg-mcp and its plugins (Claude Code, OpenCode, Pi), which are
released together under one version. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [0.13.1] - 2026-12-10

### Fixed
- Feedback mode: text in the browser now uses the fonts resvg used for the PNG, so highlights
  and picking land on the letters you see. Generic families map to resvg's defaults
  (`sans-serif` → Arial, `serif` → Times New Roman, `monospace` → Courier New, …) and names
  resvg doesn't know (`system-ui` and friends) fall through as resvg does. Text with no font
  or size uses resvg's defaults (Times New Roman, 12) instead of the page's font, which also
  makes the SVG view match the PNG.
- Feedback mode: highlights on theme-styled text (titles, subtitles, callout text, table
  text) kept the page's font and baseline and drew small and off the letters; they now keep
  the text's own layout.
- Stars and polygons are built through a typed helper over inkex's own star path, so the type
  checker no longer flags a fractional `rounded`; the output is unchanged.

## [0.13.0] - 2026-12-07

Changes since 0.12.1. The `0.13.0-dev.*` entries below record the dev series in detail.

### Added
- **Feedback mode in the live preview.** Press Feedback (or F) and mark the drawing: hover
  outlines what's under the pointer, a click picks it (a diagram or chart object, otherwise
  the shape itself, by its name; Alt-click cycles through what's stacked there and steps up
  through named groups), and a drag picks everything the rectangle touches. Picking uses the
  real shapes, not their bounding boxes. Comment on each mark; marks wait in a collapsible
  panel on the right, survive a reload, and can be copied as a prompt instead. **Send** or
  **Send & End**; each send shows Sent, Seen, Working and Done as the model reads it, edits and
  replies, and the replies appear in the panel. A banner says when the model is waiting.
- `get_feedback`, `wait_for_feedback`, `reply_feedback` and `end_feedback`: the model's side of
  the review loop. `wait_for_feedback` blocks until the person sends (or returns
  `status: "waiting"` after `timeout_s`; nothing is lost), and every result carries counts,
  the ids no longer in the document, and the next calls to make. Comments are framed as text
  from the page, not instructions.
- The `svg://<token>/<document>/feedback` resource lists what has been sent and not yet taken,
  without taking it, and is announced as updated on every send, delivery and end.
  `start_preview` returns its URI as `feedback`.

### Security
- Sending feedback needs the web login when the preview is reachable from other machines
  (with login off, only this machine can send), must come from the preview page itself (same
  origin, a per-page token, JSON), and is size- and rate-limited.
- A browser signed in through a preview link's ticket is admitted to that preview only. Its
  cookie used to open every preview on the server, because the scope check was skipped.
- The preview shows a drawing without running it: the SVG view is parsed and stripped of
  scripts, `foreignObject`, event handlers, `javascript:` links and `href` animations, and the
  drawing's own CSS is confined to the drawing, so an imported file can't restyle the page.

### Changed
- The server reports its own version (the startup banner and `serverInfo` showed fastmcp's).
- The preview page lives in `src/svg_mcp/web/` (HTML and two scripts) instead of a Python
  string; it is still served as one self-contained page.

### Fixed
- Text with a font that has no Unicode character map no longer crashes text layout: its
  characters fall back to the font's missing-glyph shape.
- A request to the preview whose body never arrives no longer ties up a server thread, and
  routine client disconnects no longer print tracebacks.

## [0.13.0-dev.1] - 2026-12-07

### Fixed
- Feedback mode: clicking a plain shape (a rect, circle, path or text drawn with the
  primitives) picked nothing; only diagram and chart objects were recognised. A click now
  finds the shape itself, named by its name (unnamed text by its words), and Alt-click steps
  up through the named groups it sits in. Imported SVG elements with an id are found too.

## [0.13.0-dev.0] - 2026-12-07

### Added
- **Feedback mode in the live preview.** Press Feedback (or F), click objects or drag a
  rectangle to mark them, comment on each mark, and send the pending set to the model.
  Picking uses the real shapes, not their bounding boxes. Marks wait in a collapsible panel on
  the right, survive a reload, and can be copied as a prompt instead. Each send shows Sent,
  Seen, Working and Done as the model reads it, edits and replies; replies appear in the panel.
- `get_feedback`, `wait_for_feedback`, `reply_feedback` and `end_feedback`: the model's side of
  the review loop. `wait_for_feedback` blocks until the person sends (or times out with
  `status: "waiting"`), and every result carries counts, ids no longer in the document, and
  the next calls to make. Comments are framed as text from the page, not instructions.
- The `svg://<token>/<document>/feedback` resource lists what the person has sent and the
  model hasn't taken yet, without taking it, and is announced as updated (on the
  `subscriptions/listen` stream) on every send, delivery and end. `start_preview` returns its
  URI as `feedback`.

### Security
- Sending feedback needs the web login when the preview is reachable from other machines
  (with login off, only this machine can send), must come from the preview page itself (same
  origin, a per-page token, JSON), and is size- and rate-limited.

### Changed
- The preview page's SVG view is parsed and stripped of scripts, `foreignObject`, event
  handlers and `javascript:` links before it is shown, instead of being assigned as HTML.

## [0.12.1] - 2026-12-01

### Changed
- One launcher decides which svg-mcp the Claude Code plugin runs: `bin/svg-mcp` (replacing
  `bin/svg-mcp-skills`) holds the whole rule, and both the SessionStart hook and
  `/svg-mcp:skill` use it. The hook hands it to sharedserver, so the choice is made only when
  the server actually starts; sessions that attach to a running server no longer resolve
  anything. The same shape as cribsheet's `bin/crib`.
- `/svg-mcp:skill` runs `bin/svg-mcp skills --target claude $ARGUMENTS`: a target you type
  still wins, and no action still means install.
- README: one "Which svg-mcp the plugins run" section describes the rule for every plugin.

### Fixed
- Pi and OpenCode no longer wait at startup while the pinned release downloads (up to a
  minute on a cold cache). The launched command decides between the pinned and the latest
  release itself, and the fallback warning comes from a background check, run only when
  this session is starting the server.
- A slow download is never mistaken for a missing release, so a slow link no longer drops
  the pin.
- The Claude hook no longer refuses to start without `uv` when a new-enough `svg-mcp` is
  installed; it warns only when nothing can run. Its fallback check runs only when this
  session starts the server, and gives up after 5 seconds (the download carries on).
- Checks of an installed `svg-mcp --version` give up after 5 seconds, so a hung install
  can't hang the launcher or `/svg-mcp:skill`.
- `SVG_MCP_VERSION` without `uv` no longer runs some other installed version: nothing runs,
  and the hook says why.
- `SVG_MCP_DEV` without `uv` falls through to the release in every plugin, instead of Pi's
  and OpenCode's server launch refusing to start.
- The launcher looks past itself on PATH (it is also named `svg-mcp`) to a real install.
  Input piped into the launcher reaches the svg-mcp it runs.

## [0.12.0] - 2026-11-30

Changes since 0.11.2. The `0.12.0-dev.*` entries below record the dev series in detail.

### Added
- The authoring guide is now the **`svg-authoring`** skill, shipped in the package and served
  under the MCP skills extension (SEP-2640): `skill://svg-authoring/SKILL.md` plus one reference
  file per topic, and `skills/list` / `skills/get` on 2026-era sessions. Behind mcp-combiner the
  URIs are `skill://svg-mcp/svg-authoring/...`.
- `svg-mcp skills [install|uninstall|status] [--target claude|agents|all]` installs the skill
  into a client's skills folder (`$CLAUDE_CONFIG_DIR/skills` or `~/.claude/skills`;
  `~/.agents/skills` for Pi and OpenCode), with no action meaning install. Each copy carries a
  `.installed-by` marker; the installer leaves a copy mcp-combiner manages alone, skips one it
  didn't install, and never deletes an existing copy when an update fails. The same installer as
  cribsheet's.
- `/svg-mcp:skill` in Claude Code and `/svg-mcp skill` in Pi run it from the client.
- `svg-mcp --version`.
- README: how to install the skill when svg-mcp runs without mcp-combiner, per client, and the
  Pi and OpenCode READMEs gain a skill section.

### Changed
- The server's MCP instructions shrink from about 22,000 characters to a short preamble (the
  session and document contract, render-and-look, the preview) that points at the skill.
- `CLAUDE.md.example` is renamed **`DIRECTIVE.md`**: the always-on directive every plugin
  injects. It is lighter (about 2.2 KB, down from 5 KB): the three cues with one catch-yourself
  line each, the session and document contract, and a pointer to the skill.
- Pi: the directive is added as a named system-prompt section (`svg-mcp`) instead of a whole
  new prompt, so skills and sections other extensions add (such as mcp-combiner's live skills)
  still reach the model.
- One rule for which svg-mcp every plugin runs (Claude Code, Pi, OpenCode): an explicit
  override or dev checkout; else an `svg-mcp` on PATH at least the plugin's version; else
  `uvx svg-mcp@<plugin version>`; and if that pinned release can't be fetched, the latest
  release with a warning instead of no server. An explicit `SVG_MCP_VERSION` is used as given.
  The Pi and OpenCode plugins previously never used an installed svg-mcp.
- Requires fastmcp 4.2.6 or later (was 4.1.5), for the MCP skills extension.
- Releases test the tagged commit before publishing anything, and refuse a tag that doesn't
  match `pyproject.toml`; dev tags publish as prereleases.

### Fixed
- The Claude SessionStart hook always exits 0 and always emits the directive. An `svg-mcp` on
  PATH that failed `--version` (every 0.11.x, which had no `--version`) aborted the hook, which
  then lost the directive; any abort is now reported in the session message instead.
- OpenCode's MCP health check keeps re-checking for up to 30 seconds, so a first run that
  fetches svg-mcp through `uvx` isn't reported as failed while it is still starting.

## [0.12.0-dev.6] - 2026-11-30

### Fixed
- Every plugin (the Claude launcher and SessionStart hook, Pi, OpenCode) falls back to the
  latest release, with a warning, when the pinned release can't be fetched (a failed PyPI
  publish, say), instead of starting no server. The Claude hook reports it in the session
  message; Pi logs it; OpenCode logs it and shows a toast. An explicit `SVG_MCP_VERSION` is
  used as given. The same rule as cribsheet's and mcp-combiner's plugins.

## [0.12.0-dev.5] - 2026-11-30

### Fixed
- The Claude SessionStart hook always exits 0. An abort under `set -e` used to pass its
  non-zero status on, and Claude Code documents hook JSON as processed only on exit 0. The
  directive is still emitted, and the abort is reported in the payload's message. Same as
  cribsheet's hook.
- The Pi and OpenCode plugins use an `svg-mcp` already on PATH when it is at least the
  plugin's version, as the Claude launcher does, and otherwise `uvx` at the pinned version.
  They never used an installed `svg-mcp` before. An explicit `SVG_MCP_VERSION` still means
  exactly that release.
- OpenCode's MCP health check keeps re-checking for up to 30 seconds before reporting a
  failure, so a first run that fetches svg-mcp through `uvx` isn't reported as failed while
  it is still starting.

## [0.12.0-dev.4] - 2026-11-30

### Changed
- The always-on directive is lighter: the three cues (hand-written SVG, coordinates for
  structured content, preview early), each with one catch-yourself line, the session and
  document contract, and a pointer to the `svg-authoring` skill for the detail. About 2.2 KB,
  down from 5 KB. A test pins the cues and a size cap, so a later trim can't move them into
  the skill (a skill only loads once the model already thinks of svg-mcp).
- The release workflows test the tagged commit before publishing: the PyPI release runs the
  full suite first and refuses a tag that doesn't match `pyproject.toml`; the Pi and OpenCode
  releases publish only after that suite passes; a dev tag's GitHub release is marked
  prerelease. Matches cribsheet.
- `CLAUDE.md.example` is renamed `DIRECTIVE.md`, matching cribsheet: it is the always-on
  directive every plugin injects (Claude Code, Pi, OpenCode), not a Claude-only file. Its
  header now says the detail lives in the `svg-authoring` skill. The plugins still ship it
  as `instructions.txt`.

## [0.12.0-dev.3] - 2026-11-29

### Fixed
- Pi: the directive is added as a named system-prompt section (`svg-mcp`) instead of being
  returned as a whole new prompt. Pi treats a returned prompt as fixed, so skills and
  sections other extensions added afterwards (such as mcp-combiner's live skills) never
  reached the model. Older Pi, or a prompt another extension already fixed, still gets the
  directive appended.

## [0.12.0-dev.2] - 2026-11-29

### Changed
- `svg-mcp skills` with no action installs, matching cribsheet's `crib skills`.
- The skill installer is kept in diff with cribsheet's: the same code with only the names
  changed, so fixes port between them.

## [0.12.0-dev.1] - 2026-11-29

### Fixed
- `/svg-mcp:skill status` and `uninstall` ran `install`: Claude Code substitutes only
  `$ARGUMENTS`, not `${ARGUMENTS:-…}`. A target you type is no longer overridden either.
- `svg-mcp --transport http skills …` started the server; `skills` now works after other
  options, and unknown arguments are still errors.
- The Claude launcher and SessionStart hook exited silently when an `svg-mcp` on PATH
  failed `--version`, instead of falling back to `uvx`.
- `svg-mcp skills install` crashed on an unwritable skills folder; it now reports a skip.
  Skip warnings go to stderr, and a symlinked skill folder is named as such.
- A failed update could delete the existing install when the old copy couldn't be put
  back. It is now kept, and the message says where.
- Pi: with `SVG_MCP_DEV` set but no `uv`, the skill verb falls back to `uvx`.

### Changed
- The `svg-authoring` skill regains what the split condensed away: session ownership by
  transport, the preview trigger phrases, giving the preview URL exactly as returned (it
  carries the login ticket), and the basic primitives and `import_svg`.

## [0.12.0-dev.0] - 2026-11-28

### Added
- The authoring guide is now the **`svg-authoring`** skill, shipped in the package and served
  under the MCP skills extension (SEP-2640): `skill://svg-authoring/SKILL.md` plus one reference
  file per topic, and `skills/list` / `skills/get` on 2026-era sessions.
- `svg-mcp skills install|uninstall|status [--target claude|agents|all]`, and the slash
  commands `/svg-mcp:skill` (Claude Code) and `/svg-mcp skill` (Pi), install it into a client's
  skills folder with a `.installed-by` marker, following mcp-combiner's skills-distribution
  contract: a copy mcp-combiner manages is left alone, and an unmarked or foreign one is skipped.
- `svg-mcp --version`. The Claude plugin already relied on it to decide whether an `svg-mcp`
  on PATH is new enough; without it, the plugin always fell back to `uvx`.

### Changed
- The server's MCP instructions shrink from about 22,000 characters to a short preamble (the
  session and document contract, render-and-look, the preview) that points at the skill.
  The always-on directive (`CLAUDE.md.example`, renamed `DIRECTIVE.md` in dev.4) gains a
  pointer to the skill.
- Requires fastmcp 4.2.6 or later (was 4.1.5), for the MCP skills extension.

## [0.11.2] - 2026-11-24

### Fixed
- `GET /health` exists: it answers `{"status": "ok"}` without authentication. The README and
  the bearer middleware already treated it as an open route, but nothing served it (404).

### Added
- README: running svg-mcp in a container, including why inkex needs a compiler on Linux
  (PyGObject; lxml < 6 has no Python 3.14 wheels) and a two-stage Python 3.13 build.

## [0.11.1] - 2026-11-24

### Added
- `preview_public_url`: where browsers reach the live preview behind a reverse proxy
  (e.g. `https://host.example/svg/`). `start_preview` hands out links under it; a path
  prefix is honoured on every route, page request, login redirect, login form and cookie
  path, whether or not the proxy strips it; and its host counts as this machine's name.

## [0.11.0] - 2026-11-23

### Changed
- **Breaking:** every tool that touches session state needs a `session_id` from
  `create_session`, on every client and transport. Stdio and handshake-era HTTP clients no
  longer get documents tied to their connection implicitly; a call without a `session_id` is
  rejected with guidance. A session created over a handshake-era HTTP connection still
  belongs to that connection: only it can use the id, and the session ends when it
  disconnects. Over stdio the process is the isolation (one client per server).
- **Breaking:** there is no active document. Every tool that acts on a document takes a
  required `document_id`. `set_active_document` is removed, and `import_svg`'s `into_active`
  is replaced by `document_id` (replace that document's content).
- **Breaking:** resources are scoped to the session by a token (a hash of the session id):
  `svg://<token>/documents`, `svg://<token>/<document_id>/svg` and `/render`. Tools return
  them (`create_document` and `import_svg` give `resources`; `list_documents` and
  `current_context` give `index`). A session owned by its connection only reads from it.
- **Breaking:** the live preview has one page per document, `/<token>/<document_id>/`, and an
  index at `/<token>/`. `start_preview` takes a `document_id` and returns that page's `url` plus
  the `index`. A page stays on its document.
- Ending a session (`end_session`, disconnect, idle reaping) also drops its live-preview
  snapshot, so its pages stop serving the drawing. `set_preview_backdrop` needs a session.
  The preview `index` URL carries a login ticket like the document URL, and the index page
  hides the drawing controls. Preview watchers of unknown tokens leave no state behind.
- The widget's resource URI is shared by every session, so it is now sent only on the
  caller's own stream, not the listen bus.
- `session_id` is a required, non-null argument in every session-state tool's schema, so
  clients see it as mandatory. The `X-Svg-Mcp-Session` header is removed (nothing used it).
  Tools that touch no session state (`list_fonts`, `render_svg`, `render_backends`,
  `export_formats`, `measure_text`) no longer take a `session_id`.
- The live preview answers an unknown or ended token, an unknown document's data and an
  unsupported export format with one identical 404, so existing tokens and documents can't
  be told apart from made-up ones. A page whose session ended shows "session ended".
- A call still running when its session ends can no longer bring the session back: it is
  refused instead of recreating the documents, and it can't republish the preview.
- Refused resource reads (unknown token, ended session, a session owned by another
  connection, a document that isn't open) all give the same error and never list
  documents.
- `start_preview` no longer takes a `host`: the preview binds to the configured
  `preview_host` (loopback by default), so the model can't choose the exposure.
- Style keys are documented as the CSS property names (`stroke-width`, `font-size`), the
  only spelling the published schema accepts. The instructions used to list the snake_case
  field names, which schema-validating clients such as mcp-combiner reject.
- `list_documents` returns `{document_ids, index}`; `current_context` returns the session and
  its open documents, without an outline.

### Fixed
- `set_document_metadata` never worked: inkex 1.4.1 exposes the metadata fields as
  read-only properties, so every field failed. svg-mcp now writes Inkscape's RDF block itself,
  and `title` also sets the root `<title>` that browsers and screen readers use.

## [0.10.7] - 2026-11-09

### Added
- `CHANGELOG.md`, shipped in the Pi package so Pi lists what changed after an update.

### Changed
- The README's configuration example keeps settings for one server (`transport`, `port`,
  `[web_auth]`) out of the shared `~/.config/svg-mcp/config.toml`, in a separate file that
  server's launch selects with `$SVG_MCP_CONFIG`. Every launch reads the shared file,
  including the stdio servers MCP clients start themselves.
- When the config file turns the web login on and no password is set, the startup error
  names the file and explains why other launches fail.

## [0.10.6] - 2026-11-08

### Security
- A request counts as "this machine" (and skips the preview login) only when its `Host`
  header also names this machine: `localhost`, one of its addresses, its tailnet name, or
  the preview's bind host. A DNS-rebinding page that points its own domain at `127.0.0.1`
  now gets the login.

### Fixed
- The refresh of this machine's addresses never started, so only loopback counted as
  local and LAN or tailnet browsers were asked to log in even with `exempt_local` on.

## [0.10.5] - 2026-11-08

### Added
- A TOML config file: `~/.config/svg-mcp/config.toml` (or `$SVG_MCP_CONFIG`). Every
  setting can go there; `web_auth` is a `[web_auth]` table. CLI flags and env vars still
  override it. Unknown keys stop startup instead of being ignored.
- Transport, host, port, shutdown grace and the preview's settings are now ordinary
  settings, so the config file can set them.

### Fixed
- A raw `password` inside the `web_auth` block was never hashed, so password mode failed
  to start with it.
- The 0.10.4 package included a stray editor backup of `webauth.py`.

### Changed
- The README documents env vars as `SVG_MCP_` plus the setting name, with JSON for
  `web_auth`; the double-underscore form still works but is no longer documented.
- Documented the tunnel caveat: an `ssh -L` or `socat` tunnel, `tailscale serve --tcp`, or
  any forwarder that drops `X-Forwarded-For` makes every browser look local. Set
  `exempt_local: false` behind one.

## [0.10.4] - 2026-11-08

### Changed
- The web login code now mirrors mcp-combiner's, so a fix in one can be copied to the
  other. Login rate limiting counts per address and overall, and an expired ticket never
  signs a browser in.
- New `web_auth.ticket_uses` setting (default 1).

## [0.10.3] - 2026-11-08

### Changed
- This machine's addresses (interfaces and tailnet) are looked up again every minute, so
  a roaming laptop stays recognised. Until the first lookup, only loopback counts.
- A browser connecting from loopback counts as this machine again, matching mcp-combiner.

## [0.10.2] - 2026-11-08

### Security
- Login hardening: a cap on logins in flight per address and overall, at most two
  password checks at once, one-time tickets, logout by POST only, and stricter checks on
  the signing-key file.

## [0.10.1] - 2026-11-08

### Added
- Optional browser login for the live preview (`web_auth`), compatible with toucan and
  mcp-combiner: one password, session cookies, and sign-in tickets on the URLs
  `start_preview` hands out.
- `SVG_MCP_WEB_PASSWORD`: give the password raw and svg-mcp hashes it at startup.
- `svg-mcp hash-password` prints a hash for `web_auth.password_hash`.

## [0.10.0] - 2026-11-03

### Added
- Support for 2026-era stateless MCP sessions: `create_session` and `end_session`, with
  the session owned by the connection that created it.
- `subscriptions/listen`, so document changes reach clients between tool calls.

### Changed
- Idle HTTP sessions now expire after 24 hours instead of never.

## [0.10.0-dev.2] - 2026-11-03

### Changed
- Session guidance in the server instructions for chats behind mcp-combiner.

## [0.10.0-dev.1] - 2026-11-02

### Added
- `subscriptions/listen` (2026 era).

## [0.10.0-dev.0] - 2026-11-02

### Added
- Minted session ids for 2026-era stateless clients.

### Changed
- Idle HTTP sessions expire after 24 hours.

## [0.9.0] - 2026-11-01

### Changed
- **Breaking:** requires fastmcp 4 and mcp 2 (`fastmcp>=4.1.5,<5`).

### Fixed
- Exports no longer try to fsync a directory on Windows.

[0.13.1]: https://github.com/georgeharker/svg-mcp/compare/v0.13.0...v0.13.1
[0.13.0]: https://github.com/georgeharker/svg-mcp/compare/v0.12.1...v0.13.0
[0.13.0-dev.1]: https://github.com/georgeharker/svg-mcp/compare/v0.13.0-dev.0...v0.13.0-dev.1
[0.13.0-dev.0]: https://github.com/georgeharker/svg-mcp/compare/v0.12.1...v0.13.0-dev.0
[0.12.1]: https://github.com/georgeharker/svg-mcp/compare/v0.12.0...v0.12.1
[0.12.0]: https://github.com/georgeharker/svg-mcp/compare/v0.11.2...v0.12.0
[0.12.0-dev.6]: https://github.com/georgeharker/svg-mcp/compare/v0.12.0-dev.5...v0.12.0-dev.6
[0.12.0-dev.5]: https://github.com/georgeharker/svg-mcp/compare/v0.12.0-dev.4...v0.12.0-dev.5
[0.12.0-dev.4]: https://github.com/georgeharker/svg-mcp/compare/v0.12.0-dev.3...v0.12.0-dev.4
[0.12.0-dev.3]: https://github.com/georgeharker/svg-mcp/compare/v0.12.0-dev.2...v0.12.0-dev.3
[0.12.0-dev.2]: https://github.com/georgeharker/svg-mcp/compare/v0.12.0-dev.1...v0.12.0-dev.2
[0.12.0-dev.1]: https://github.com/georgeharker/svg-mcp/compare/v0.12.0-dev.0...v0.12.0-dev.1
[0.12.0-dev.0]: https://github.com/georgeharker/svg-mcp/compare/v0.11.2...v0.12.0-dev.0
[0.11.2]: https://github.com/georgeharker/svg-mcp/compare/v0.11.1...v0.11.2
[0.11.1]: https://github.com/georgeharker/svg-mcp/compare/v0.11.0...v0.11.1
[0.11.0]: https://github.com/georgeharker/svg-mcp/compare/v0.10.7...v0.11.0
[0.10.7]: https://github.com/georgeharker/svg-mcp/compare/v0.10.6...v0.10.7
[0.10.6]: https://github.com/georgeharker/svg-mcp/compare/v0.10.5...v0.10.6
[0.10.5]: https://github.com/georgeharker/svg-mcp/compare/v0.10.4...v0.10.5
[0.10.4]: https://github.com/georgeharker/svg-mcp/compare/v0.10.3...v0.10.4
[0.10.3]: https://github.com/georgeharker/svg-mcp/compare/v0.10.2...v0.10.3
[0.10.2]: https://github.com/georgeharker/svg-mcp/compare/v0.10.1...v0.10.2
[0.10.1]: https://github.com/georgeharker/svg-mcp/compare/v0.10.0...v0.10.1
[0.10.0]: https://github.com/georgeharker/svg-mcp/compare/v0.9.0...v0.10.0
[0.10.0-dev.2]: https://github.com/georgeharker/svg-mcp/compare/v0.10.0-dev.1...v0.10.0-dev.2
[0.10.0-dev.1]: https://github.com/georgeharker/svg-mcp/compare/v0.10.0-dev.0...v0.10.0-dev.1
[0.10.0-dev.0]: https://github.com/georgeharker/svg-mcp/compare/v0.9.0...v0.10.0-dev.0
[0.9.0]: https://github.com/georgeharker/svg-mcp/compare/v0.8.2...v0.9.0
