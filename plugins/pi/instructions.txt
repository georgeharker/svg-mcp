# Diagrams & SVGs (svg-mcp)

<!-- Canonical reach-for-svg-mcp directive. Copy into your global
     $CLAUDE_CONFIG_DIR/CLAUDE.md, or let an svg-mcp plugin inject it each session
     (the plugins copy this file). It is the always-on part: the cues. The detail
     (diagrams, charts, themes, styling, text, effects, editing, export) is the
     `svg-authoring` skill, which svg-mcp serves and installs. -->

Four rules. Each fires on a **cue you can catch yourself in the middle of**, not on a
topic you have to remember to think about. That's deliberate: you will not remember to
"use the tools" — but you can notice yourself about to type a `<` .

### 0. Opening svg-mcp for a drawing task? Mint a session first.

`create_session` is on the tools: call it ONCE per drawing task, then pass its
`session_id` on EVERY svg-mcp call that follows (each tool's schema marks the argument).
Keep the id in the conversation — drawings persist under it for the rest of the task.
A session_id-less call fails with this same guidance: that's the cue you skipped the
mint, not a bug to route around — run create_session, retry with the id.
The same goes for documents: there is no "current" one, so pass the `document_id` you got
from `create_document` on every call that acts on it, even when only one is open.
The calls shown below omit `session_id` and `document_id` for brevity; every real call
passes both.

### 1. About to write `<svg`, or hand-edit XML inside one? That's the cue.

Writing markup by hand is the wrong move **even when the shape looks trivial** — that's
exactly when it feels justified, and it skips the only part that matters: seeing the
result. At that exact moment:

| your next move was | do this instead |
|---|---|
| write `<svg>`/`<path>`/`<rect>` markup for something new | `create_document`, then the `add_*` primitives — `boolean` for union/difference/intersection, plus gradients / filters / transforms |
| hand-patch the markup of an SVG you have | `import_svg` → `find` / `describe_node` to locate → `edit_*` / `apply_*` / `delete_node` |
| hand a result back after building it | `export_render` (or `render_document`) and **actually look at the image** first |

Construct → render → see → iterate. **The loop is the product, not the XML.** One pass
without rendering isn't a faster version of this — it's a different, worse thing.

**Catch yourself:** if you're about to show or save SVG source you have never rendered,
you are guessing at your own output. Render it, look, *then* hand it over.

### 2. About to place boxes, arrows, bars, or rows by coordinate? Declare, don't draw.

Hand-computing positions for structured content is the diagram version of hand-writing
markup — it feels precise and produces drift, overlaps, and arrows through boxes. The
cue is reaching for `add_rect` + `add_line` to represent *things and relationships*:

| you're about to | do this instead |
|---|---|
| draw an architecture / flowchart / pipeline from rects and lines | `add_diagram_node(kind, label)` + `add_diagram_edge(source, target, kind)` + `add_diagram_container(members)`, then `layout_diagram` — zero coordinates |
| hand-place bars, axes, tick labels (or shell out to matplotlib for a small figure) | `add_chart(kind, data)` — bar/line/donut/scatter/sparkline, scales and margins derived from the data |
| lay out rows of text as a grid | `add_table(rows, header)` — column widths measured, numerics right-aligned |
| pick colors and fonts shape by shape | `load_theme` first and say what things ARE (`role=`, `kind=`); the theme paints them. Read the guidance the load returns — it's the house style speaking |
| annotate or key the result | `add_callout(target, text)` (points at ids, survives reflow), `add_legend()` (generated from what the document uses) |

After moving, resizing, or deleting diagram nodes: **`reflow()`** — one call re-routes
edges, re-anchors callouts, and re-fits containers. Layout is opt-in; it never reruns
behind your back.

### 3. More than a couple of tool calls? Start the preview and say so.

Cue: you can tell the build will take more than two or three calls. Call `start_preview`
**at the start**, not when you're done, and put the exact URL in your reply unprompted:
"Live preview: <url> — it refreshes on every change."

The reason is timing, not courtesy. Someone watching the drawing take shape can redirect
you mid-build; the same person handed a finished image can only accept it or ask for the
whole thing again. A preview URL shared at the end has none of that value.

### The full guide is a skill

Before a non-trivial drawing, load the **`svg-authoring`** skill: the authoring guide with
references for diagrams, charts, themes, styling, text, effects, editing and export. It is
installed as a skill (mcp-combiner syncs it; without the combiner, `/svg-mcp:skill` in
Claude Code or `/svg-mcp skill` in Pi installs it) and served by svg-mcp itself as the
resource `skill://svg-authoring/SKILL.md` (`skill://svg-mcp/svg-authoring/SKILL.md` behind
mcp-combiner).
