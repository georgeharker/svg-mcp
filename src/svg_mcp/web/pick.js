// svg-mcp preview: safe SVG parsing, and picking for Feedback mode.
//
// Picking (design: "Preview picking happens in the browser on real geometry"): two invisible
// copies of the drawing sit over whatever the page shows (the PNG render or the SVG view).
//   exact  — the drawing as drawn; the browser's own hit-testing on the real geometry.
//   tol    — the same, strokes widened to TOL_PX screen pixels (non-scaling), for tolerance.
// A click ranks owners hit on the exact copy (topmost first) before those hit only through
// the tolerance, so a thin line 2px away never beats the label actually under the pointer.
// A drag selects whatever the rectangle INTERSECTS, by real geometry, never bounding boxes.
// Owners are svg-mcp facades, found through the data-* spec each facade's root group carries.
// Verified in Chrome 158 against an svg-mcp fixture (crossing edges, splines, a donut, a zone).
(() => {
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const OWNER_ATTRS = [
    'data-diagram-node', 'data-diagram-edge', 'data-diagram-container', 'data-chart',
    'data-legend', 'data-callout', 'data-callout-card', 'data-table',
  ];
  const OWNER_SEL = OWNER_ATTRS.map((a) => '[' + a + ']').join(',');
  const TOL_PX = 8;     // widened stroke width in screen pixels: ±4px of tolerance
  const SAMPLE_PX = 3;  // spacing of path samples for drags, in screen pixels
  const GEOMETRY = 'path,line,polyline,polygon,rect,circle,ellipse';

  // Parse SVG source into a detached <svg>, with everything executable removed: scripts and
  // foreignObject (HTML inside SVG), every on* handler, and javascript: links. Used for the
  // visible SVG view and the picking layers alike; innerHTML would still fire handlers.
  function parse(text) {
    const doc = new DOMParser().parseFromString(text, 'image/svg+xml');
    const root = doc.documentElement;
    if (!root || root.localName !== 'svg' || doc.getElementsByTagName('parsererror').length) {
      return null;
    }
    root.querySelectorAll('script, foreignObject').forEach((n) => n.remove());
    // SMIL that rewrites a link (animate/set on href) is the known route to a javascript:
    // URL that the attribute check below would never see.
    root.querySelectorAll('animate, set, animateTransform, animateMotion').forEach((n) => {
      const target = (n.getAttribute('attributeName') || '').toLowerCase();
      if (target === 'href' || target === 'xlink:href') n.remove();
    });
    // A drawing's own CSS applies only inside the drawing (see scopeCss).
    root.querySelectorAll('style').forEach((n) => { n.textContent = scopeCss(n.textContent || ''); });
    for (const el of [root, ...root.querySelectorAll('*')]) {
      for (const attr of [...el.attributes]) {
        const name = attr.name.toLowerCase();
        const value = attr.value.replace(/[\s\u0000-\u001f]/g, '').toLowerCase();
        if (name.startsWith('on')) el.removeAttribute(attr.name);
        else if ((name === 'href' || name === 'xlink:href') && value.startsWith('javascript:')) {
          el.removeAttribute(attr.name);
        }
      }
    }
    return document.importNode(root, true);
  }

  // Inline SVG <style> is not scoped: it would style the whole page, so a drawing (an
  // imported file, say) could hide or move the Feedback panel and the receipts. Each sheet
  // becomes one nested block under .svgmcp-scope (CSS nesting), the class of the wrapper
  // every parsed drawing is shown in, so its rules reach only that drawing. @import and
  // external url()s are dropped (no fetches from the preview's origin); :root means the
  // wrapper. svg-mcp's own themes are plain class rules, which nest unchanged.
  function scopeCss(css) {
    const safe = css
      .replace(/@import[^;]*;?/gi, '')
      .replace(/url\(\s*(['"]?)(?!\s*#)[^)]*\)/gi, 'none')
      .replace(/:root\b/g, '&');
    return '.svgmcp-scope {\n' + safe + '\n}';
  }
  // A parsed drawing inside its scope wrapper, ready to show.
  function scoped(svg) {
    const box = document.createElement('div');
    box.className = 'svgmcp-scope';
    box.appendChild(svg);
    return box;
  }

  // The browser and resvg (the PNG) load the same installed font files, so text matches
  // wherever they pick the same family. They differ only on names they resolve differently:
  // generic families (resvg's defaults, `resvg --help`) and names resvg doesn't know
  // (system-ui and friends: it falls through to the next name in the list). Retag each text
  // element with the family list resvg effectively used, so the browser lays the text out in
  // the same font: the highlight sits on the letters you see, and picking matches the PNG.
  // The browser still renders the text itself. Keep in step with the renderer: svg-mcp
  // passes resvg no font settings, so these defaults are resvg's own.
  const RESVG_GENERIC = {
    serif: 'Times New Roman', 'sans-serif': 'Arial', monospace: 'Courier New',
    cursive: 'Comic Sans MS', fantasy: 'Impact',
  };
  // No font-family at all (preview.html's .svgmcp-scope also resets the inherited family and
  // size to resvg's Times New Roman at 12, so the page's own font never leaks in).
  const RESVG_DEFAULT_FAMILY = 'Times New Roman';
  const RESVG_UNKNOWN = /^(system-ui|ui-[a-z-]+|-apple-system|blinkmacsystemfont|emoji|math|fangsong)$/i;

  function matchResvgFonts(svg) {
    for (const el of svg.querySelectorAll('text, tspan, textPath')) {
      const names = getComputedStyle(el).fontFamily.split(',')
        .map((s) => s.trim().replace(/^["']|["']$/g, ''))
        .filter((s) => s && !RESVG_UNKNOWN.test(s))
        .map((s) => RESVG_GENERIC[s.toLowerCase()] || s);
      el.style.fontFamily = (names.length ? names : [RESVG_DEFAULT_FAMILY])
        .map((s) => '"' + s.replace(/"/g, '') + '"').join(', ');
    }
  }

  // The owning facade of an element in a picking layer, with a finer part where there is
  // one (a donut slice). Ids live in data-src on the layers (they must not clash with the
  // visible drawing's ids).
  function idOf(el) { return el.id || el.getAttribute('data-src') || ''; }
  function describe(owner) {
    const attr = OWNER_ATTRS.find((a) => owner.hasAttribute(a));
    let spec = {};
    try {
      spec = JSON.parse(owner.getAttribute(attr) || '{}');
    } catch {
      spec = {};  // a corrupt spec: describe the owner by its id alone
    }
    const out = { id: idOf(owner), kind: attr.slice(5) };
    const label = spec.label || spec.title || spec.text || '';
    if (label) out.label = String(label);
    if (attr === 'data-diagram-edge') {
      if (spec.source) out.source = String(spec.source);
      if (spec.target) out.target = String(spec.target);
    }
    return out;
  }
  // An element's name, as svg-mcp stores it (inkscape:label), for labels on plain shapes.
  function nameOf(el) {
    return el.getAttribute('inkscape:label')
      || el.getAttributeNS('http://www.inkscape.org/namespaces/inkscape', 'label') || '';
  }
  function plain(el, kind) {
    const out = { id: idOf(el), kind };
    // Its name if it has one; text without a name is labelled by its own words.
    let label = nameOf(el);
    if (!label && el.localName === 'text') {
      const words = el.textContent.replace(/\s+/g, ' ').trim();
      label = words.length > 40 ? words.slice(0, 39) + '…' : words;
    }
    if (label) out.label = label;
    return out;
  }

  // What a hit element belongs to, most specific first:
  //   1. a facade (diagram node, edge, chart …), with a slice as its part;
  //   2. otherwise svg-mcp's own primitive (data-prim: rect, circle, path, text …), a text
  //      line (tspan) resolving to its whole text;
  //   3. otherwise the nearest element with an id (an imported SVG without svg-mcp's marks).
  function ownerOf(el) {
    const owner = el.closest(OWNER_SEL);
    if (owner) {
      const d = describe(owner);
      // Only real sub-parts: data-category is stamped on every primitive, so it is no part.
      const part = el.closest('[data-slice]');
      if (part && part !== owner && owner.contains(part)) d.part = idOf(part);
      return d;
    }
    const prim = el.closest('[data-prim]:not([data-prim="tspan"])') || el.closest('[data-prim]');
    if (prim && !prim.classList.contains('pick-layer')) return plain(prim, prim.getAttribute('data-prim'));
    for (let n = el; n && !n.classList.contains('pick-layer'); n = n.parentElement) {
      if (idOf(n)) return plain(n, n.localName);
    }
    return null;
  }

  // The named groups enclosing an element, innermost first: after a shape, Alt-click steps up
  // through them ("rect banner" -> "group header"). Facade groups are owners already.
  function groupsAbove(el) {
    const out = [];
    for (let n = el.parentElement; n && !n.classList.contains('pick-layer'); n = n.parentElement) {
      if (n.localName === 'g' && idOf(n) && nameOf(n) && !n.matches(OWNER_SEL)) {
        out.push(plain(n, 'group'));
      }
    }
    return out;
  }

  // Build (or rebuild) the picking layers over the stage's current content, sized to it.
  // Content that is never drawn by itself, only referenced (url(#…), href): it keeps its
  // ids in the layers, so a clip-path or mask still resolves in PNG mode, where nothing
  // else on the page has those ids. It is never a pick target.
  const REFERENCED = 'defs, clipPath, mask, marker, pattern, linearGradient, radialGradient, '
    + 'filter, symbol';

  function clearLayers(stage) {
    stage.querySelectorAll('.pick-box, .pick-hl').forEach((n) => n.remove());
  }

  function layers(stage, text, width, height) {
    clearLayers(stage);
    const make = (cls) => {
      const svg = parse(text);
      if (!svg) return null;
      svg.removeAttribute('id');
      svg.querySelectorAll('[id]').forEach((n) => {
        if (n.closest(REFERENCED)) return;
        n.setAttribute('data-src', n.id);
        n.removeAttribute('id');
      });
      svg.setAttribute('class', 'pick-layer ' + cls);
      svg.setAttribute('width', width);
      svg.setAttribute('height', height);
      const box = scoped(svg);
      box.classList.add('pick-box');
      stage.appendChild(box);
      return svg;
    };
    const exact = make('pick-exact');
    const tol = make('pick-tol');
    if (!exact || !tol) return null;
    matchResvgFonts(exact);
    matchResvgFonts(tol);
    for (const g of tol.querySelectorAll(GEOMETRY)) {
      const cs = getComputedStyle(g);
      // Only CLOSED shapes count inside (a hollow box is clickable in its middle). An open
      // path, line or polyline answers on its stroke only: its implicit fill region (curve to
      // chord) is not the object, so a click in a spline's bow must not pick it.
      const tag = g.localName;
      const open = tag === 'line' || tag === 'polyline'
        || (tag === 'path' && !/[zZ]\s*$/.test(g.getAttribute('d') || ''));
      g.style.pointerEvents = open ? 'visibleStroke' : 'visible';
      if (cs.stroke !== 'none' || open) {
        g.style.stroke = '#000';
        g.style.strokeWidth = Math.max(TOL_PX, parseFloat(cs.strokeWidth) || 0) + 'px';
        g.style.vectorEffect = 'non-scaling-stroke';
      }
    }
    // The highlight layer: visible, empty, same coordinate system; draws outlines and pins.
    const hl = document.createElementNS(SVG_NS, 'svg');
    hl.setAttribute('class', 'pick-layer pick-hl');
    hl.setAttribute('width', width);
    hl.setAttribute('height', height);
    const vb = exact.getAttribute('viewBox');
    if (vb) hl.setAttribute('viewBox', vb);
    const par = exact.getAttribute('preserveAspectRatio');
    if (par) hl.setAttribute('preserveAspectRatio', par);
    stage.appendChild(hl);
    return { exact, tol, hl };
  }

  // Click: every owner under the point, deduplicated, EXACT hits first (topmost first), then
  // owners hit only through the tolerance. The Alt-click cycle walks this list.
  function pickAt(L, x, y) {
    const seen = new Set(); const exact = []; const near = []; const groups = [];
    const push = (d, into) => {
      const key = d.id + '/' + (d.part || '');
      if (!seen.has(key)) { seen.add(key); into.push(d); }
    };
    const add = (el, into) => {
      const d = ownerOf(el);
      if (!d) return;
      push(d, into);
      for (const g of groupsAbove(el)) groups.push(g);
    };
    const hits = document.elementsFromPoint(x, y);
    for (const h of hits) if (L.exact.contains(h) && h !== L.exact) add(h, exact);
    for (const h of hits) if (L.tol.contains(h) && h !== L.tol) add(h, near);
    // Objects under the point first; the groups they sit in last, so Alt-click steps up.
    const out = exact.concat(near);
    for (const g of groups) push(g, out);
    return out;
  }

  const inRect = (p, r) => p.x >= r.left && p.x <= r.right && p.y >= r.top && p.y <= r.bottom;
  const boxesMeet = (a, b) => a.left <= b.right && a.right >= b.left
    && a.top <= b.bottom && a.bottom >= b.top;
  const toClient = (el, pt) => new DOMPoint(pt.x, pt.y).matrixTransform(el.getScreenCTM());
  const toUser = (el, x, y) => new DOMPoint(x, y).matrixTransform(el.getScreenCTM().inverse());

  // Does this element's real geometry intersect the client-space rectangle?
  function meets(g, r) {
    if (!boxesMeet(g.getBoundingClientRect(), r)) return false;  // cheap prefilter only
    if (g instanceof SVGTextContentElement) {
      const n = g.getNumberOfChars();
      for (let i = 0; i < n; i++) {
        const e = g.getExtentOfChar(i);
        const a = toClient(g, { x: e.x, y: e.y });
        const b = toClient(g, { x: e.x + e.width, y: e.y + e.height });
        const box = { left: Math.min(a.x, b.x), right: Math.max(a.x, b.x),
                      top: Math.min(a.y, b.y), bottom: Math.max(a.y, b.y) };
        if (boxesMeet(box, r)) return true;
      }
      return false;
    }
    if (!(g instanceof SVGGeometryElement)) return false;
    const len = g.getTotalLength();
    const m = g.getScreenCTM();
    const scale = Math.hypot(m.a, m.b) || 1;  // user units -> screen px
    const step = Math.max(SAMPLE_PX / scale, len / 4000);
    for (let s = 0; s <= len; s += step) if (inRect(toClient(g, g.getPointAtLength(s)), r)) return true;
    if (inRect(toClient(g, g.getPointAtLength(len)), r)) return true;
    if (getComputedStyle(g).fill !== 'none') {
      // A rectangle wholly inside a big fill has no outline sample in it: test its centre
      // and corners against the fill.
      const pts = [[(r.left + r.right) / 2, (r.top + r.bottom) / 2], [r.left, r.top],
                   [r.right, r.top], [r.left, r.bottom], [r.right, r.bottom]];
      for (const [x, y] of pts) if (g.isPointInFill(toUser(g, x, y))) return true;
    }
    return false;
  }

  // Drag: every owner whose real geometry the rectangle touches, in document order.
  function pickRect(L, r) {
    const seen = new Set(); const out = [];
    for (const g of L.exact.querySelectorAll(GEOMETRY + ',text')) {
      if (!meets(g, r)) continue;
      const d = ownerOf(g);
      if (!d) continue;
      const key = d.id + '/' + (d.part || '');
      if (!seen.has(key)) { seen.add(key); out.push(d); }
    }
    return out;
  }

  // Client point -> document user units, and back.
  function toDoc(L, x, y) {
    const p = toUser(L.exact, x, y);
    return { x: p.x, y: p.y };
  }
  function fromDoc(L, x, y) {
    return toClient(L.exact, { x, y });
  }

  // The layer element for an id (an owner or a part), or null.
  function find(L, id) {
    return L.exact.querySelector('[data-src="' + CSS.escape(id) + '"]');
  }

  // Draw an outline of one object in the highlight layer, using its real geometry: a copy
  // placed by the object's full transform, every shape stroked and unfilled.
  // What an outline copy must keep from its original's COMPUTED style: everything that
  // decides where text and shapes sit. The highlight layer is outside the drawing's CSS
  // scope (so a drawing can't hide the highlights), so a copy styled only by the drawing's
  // CSS (theme classes: a title's size and weight, a label's baseline) would otherwise
  // fall back to the page's defaults and draw too small, in the wrong place.
  const LAYOUT_PROPS = [
    'font-family', 'font-size', 'font-weight', 'font-style', 'font-stretch', 'font-variant',
    'font-kerning', 'letter-spacing', 'word-spacing', 'text-anchor', 'dominant-baseline',
    'alignment-baseline', 'baseline-shift', 'writing-mode', 'direction', 'unicode-bidi',
    'white-space', 'x', 'y', 'cx', 'cy', 'r', 'rx', 'ry', 'width', 'height', 'd',
    'display', 'visibility',
  ];
  function freezeLayout(src, copy) {
    const from = [src, ...src.querySelectorAll('*')];
    const to = [copy, ...copy.querySelectorAll('*')];
    for (let i = 0; i < from.length && i < to.length; i++) {
      const cs = getComputedStyle(from[i]);
      for (const prop of LAYOUT_PROPS) {
        const value = cs.getPropertyValue(prop);
        if (value) to[i].style.setProperty(prop, value);
      }
    }
  }

  function outline(L, id, cls) {
    const src = find(L, id);
    if (!src) return null;
    const copy = src.cloneNode(true);
    freezeLayout(src, copy);
    copy.removeAttribute('transform');
    const m = L.exact.getScreenCTM().inverse().multiply(src.getScreenCTM());
    const g = document.createElementNS(SVG_NS, 'g');
    g.setAttribute('transform', 'matrix(' + [m.a, m.b, m.c, m.d, m.e, m.f].join(' ') + ')');
    g.setAttribute('class', cls);
    g.appendChild(copy);
    L.hl.appendChild(g);
    return g;
  }

  window.svgPick = { parse, scoped, matchResvgFonts, layers, clearLayers, pickAt, pickRect, toDoc, fromDoc, find, outline, ownerOf };
})();
