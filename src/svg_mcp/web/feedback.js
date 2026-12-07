// svg-mcp preview: Feedback mode (design: "Preview feedback mode").
//
// The person presses Feedback (or F), marks the drawing (click an object, Alt-click to cycle
// through what is stacked there, drag a rectangle, Shift-click to add to the open card),
// comments on each mark, and sends. Marks wait in the pending set on the right until sent;
// the model reads them with get_feedback / wait_for_feedback and replies into the
// conversation below. Uses the page's globals (stage, view, base, docBase, docId, prefix,
// gen, scale, es) and svgPick (pick.js).
(() => {
  if (!docId) return;  // the session index shows links, not a drawing
  const P = window.svgPick;
  const STORE_KEY = 'svgmcp.feedback.' + base + '/' + docId;
  const COLLAPSE_KEY = 'svgmcp.feedback.collapsed';
  const $ = (id) => document.getElementById(id);
  const toggle = $('fb-toggle'), panel = $('fb-panel'), banner = $('fb-banner');
  const list = $('fb-pending'), convo = $('fb-convo'), statusLine = $('fb-status');
  const message = $('fb-message'), note = $('fb-note'), countBadge = $('fb-count');

  let on = false;          // Feedback mode
  let L = null;            // picking layers (pick.js), present only in Feedback mode
  let state = null;        // the server's view: conversation, waiting, ended_by, csrf
  let hoverId = null;      // the object under the pointer
  let focusMark = -1;      // a pending mark being looked at in the panel
  let card = null;         // the open comment card: {items, region, el}
  let press = null;        // a pointer press in progress: {x, y, band}
  let cycle = null;        // the last click, for Alt-click cycling: {x, y, list, i}
  let spaceDown = false;
  let pending = load();    // {marks: [{items, region, comment}], message}

  // ── pending set: kept per document in this tab, so a reload loses nothing ──
  function load() {
    try {
      const raw = JSON.parse(sessionStorage.getItem(STORE_KEY) || 'null');
      if (raw && Array.isArray(raw.marks)) return { marks: raw.marks, message: raw.message || '' };
    } catch {
      sessionStorage.removeItem(STORE_KEY);  // a corrupt entry: start empty
    }
    return { marks: [], message: '' };
  }
  function save() {
    try {
      sessionStorage.setItem(STORE_KEY, JSON.stringify(pending));
    } catch {
      say('This tab could not keep your unsent marks; send them before reloading.');
    }
  }

  // ── words for objects ──
  function kindWord(kind) {
    return ({ 'diagram-node': 'node', 'diagram-edge': 'edge', 'diagram-container': 'container',
              'callout-card': 'card' })[kind] || kind || 'object';
  }
  function labelOf(id) {
    if (!L) return id;
    const el = P.find(L, id);
    if (!el) return id;
    const d = P.ownerOf(el);
    return (d && d.label) || id;
  }
  function describe(item) {
    let s = kindWord(item.kind);
    if (item.kind === 'diagram-edge' && (item.source || item.target)) {
      s += ' ' + labelOf(item.source || '?') + ' → ' + labelOf(item.target || '?');
    } else if (item.label) {
      s += ' “' + item.label + '”';
    }
    if (item.part) {
      const part = L && P.find(L, item.part);
      const label = part && part.getAttribute('data-slice');
      s += label ? ', slice “' + label + '”' : ' (part ' + item.part + ')';
    }
    return s;
  }
  function stale(item) { return !!L && !P.find(L, item.id); }

  // ── layers and drawing ──
  async function buildLayers() {
    if (!on) return;
    const content = [...stage.children].find((c) => !c.classList.contains('pick-layer'));
    if (!content) return;
    let text;
    try {
      const r = await fetch(docBase + '/svg?v=' + gen, { cache: 'no-store' });
      if (!r.ok) return;
      text = await r.text();
    } catch {
      return;
    }
    if (!on) return;
    const box = content.getBoundingClientRect();
    L = P.layers(stage, text, box.width / scale, box.height / scale);
    draw();
    renderPanel();
  }
  function dropLayers() {
    stage.querySelectorAll('.pick-layer').forEach((n) => n.remove());
    L = null;
  }

  const SVG_NS = 'http://www.w3.org/2000/svg';
  function pin(n, region, cls) {
    const r = 9 / scale;
    const g = document.createElementNS(SVG_NS, 'g');
    g.setAttribute('class', 'fb-pin ' + cls);
    if (region.w > 0 || region.h > 0) {
      const box = document.createElementNS(SVG_NS, 'rect');
      for (const [k, v] of [['x', region.x], ['y', region.y], ['width', region.w], ['height', region.h]]) {
        box.setAttribute(k, v);
      }
      box.setAttribute('class', 'fb-region');
      g.appendChild(box);
    }
    // The pin sits up and to the right of its anchor (a rectangle's top-right corner), on a
    // short leader, so it never covers the thing it marks.
    const ax = region.x + (region.w || 0), ay = region.y;
    const cx = ax + 14 / scale, cy = ay - 14 / scale;
    const lead = document.createElementNS(SVG_NS, 'line');
    for (const [k, v] of [['x1', ax], ['y1', ay], ['x2', cx], ['y2', cy]]) lead.setAttribute(k, v);
    lead.setAttribute('class', 'fb-lead');
    g.appendChild(lead);
    const c = document.createElementNS(SVG_NS, 'circle');
    c.setAttribute('cx', cx); c.setAttribute('cy', cy); c.setAttribute('r', r);
    const t = document.createElementNS(SVG_NS, 'text');
    t.setAttribute('x', cx); t.setAttribute('y', cy);
    t.setAttribute('font-size', 11 / scale);
    t.textContent = String(n);
    g.append(c, t);
    L.hl.appendChild(g);
  }
  function draw() {
    if (!L) return;
    L.hl.replaceChildren();
    pending.marks.forEach((m, i) => {
      for (const item of m.items) P.outline(L, item.part || item.id, i === focusMark ? 'hl-focus' : 'hl-mark');
      pin(i + 1, m.region, i === focusMark ? 'focus' : '');
    });
    if (card) {
      for (const item of card.items) P.outline(L, item.part || item.id, 'hl-sel');
      pin(pending.marks.length + 1, card.region, 'new');
    }
    if (hoverId && !(card && card.items.some((i) => (i.part || i.id) === hoverId))) {
      P.outline(L, hoverId, 'hl-hover');
    }
  }

  // ── the comment card ──
  function openCard(items, region, x, y) {
    closeCard();
    const make = (tag, cls, text) => {
      const n = document.createElement(tag);
      if (cls) n.className = cls;
      if (text) n.textContent = text;
      return n;
    };
    const el = make('div');
    el.id = 'fb-card';
    const area = make('textarea');
    area.rows = 3;
    area.placeholder = 'What should change here?';
    const row = make('div', 'fb-row');
    row.append(
      make('span', 'fb-hint', 'Enter adds · Shift+Enter new line · Esc cancels'),
      make('button', 'fb-cancel', 'Cancel'),
      make('button', 'fb-add primary', 'Add'),
    );
    el.append(make('div', 'fb-chips'), area, row);
    document.body.append(el);
    card = { items, region, el };
    renderChips(el.querySelector('.fb-chips'), card.items, () => { renderCardChips(); draw(); });
    const w = 320, h = el.offsetHeight || 150;
    el.style.left = Math.max(8, Math.min(x + 14, innerWidth - w - 8)) + 'px';
    el.style.top = Math.max(8, Math.min(y + 14, innerHeight - h - 8)) + 'px';
    const ta = el.querySelector('textarea');
    ta.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); addCard(); }
      else if (e.key === 'Escape') { e.preventDefault(); closeCard(); }
    });
    el.querySelector('.fb-add').onclick = addCard;
    el.querySelector('.fb-cancel').onclick = closeCard;
    ta.focus();
    draw();
  }
  function renderCardChips() {
    if (card) renderChips(card.el.querySelector('.fb-chips'), card.items, () => { renderCardChips(); draw(); });
  }
  function closeCard() {
    if (card) card.el.remove();
    card = null;
    draw();
  }
  function addCard() {
    if (!card) return;
    const comment = card.el.querySelector('textarea').value;
    if (!comment.trim() && !card.items.length) { closeCard(); return; }
    pending.marks.push({ items: card.items, region: card.region, comment });
    save();
    closeCard();
    renderPanel();
  }

  // chips: one per caught item, × removes it from the list it came from
  function renderChips(host, items, changed) {
    host.replaceChildren();
    if (!items.length) {
      const empty = document.createElement('span');
      empty.className = 'fb-chip none';
      empty.textContent = 'no object: this point on the drawing';
      host.appendChild(empty);
      return;
    }
    items.forEach((item, i) => {
      const chip = document.createElement('span');
      chip.className = 'fb-chip' + (stale(item) ? ' stale' : '');
      chip.title = item.id + (stale(item) ? ' (no longer in the drawing)' : '');
      chip.textContent = describe(item);
      const x = document.createElement('button');
      x.className = 'fb-x';
      x.textContent = '×';
      x.title = 'leave this out';
      x.onclick = (e) => { e.stopPropagation(); items.splice(i, 1); changed(); };
      chip.appendChild(x);
      chip.onmouseenter = () => { hoverId = item.part || item.id; draw(); };
      chip.onmouseleave = () => { hoverId = null; draw(); };
      host.appendChild(chip);
    });
  }

  // ── pointer: pick, drag, cycle; space- or middle-drag still pans ──
  view.addEventListener('pointerdown', (e) => {
    if (!on || !L || e.button !== 0 || spaceDown) return;
    e.stopImmediatePropagation();  // not a pan
    e.preventDefault();
    press = { x: e.clientX, y: e.clientY, band: null };
    view.setPointerCapture(e.pointerId);
  }, true);
  view.addEventListener('pointermove', (e) => {
    if (!on || !L) return;
    if (press) {
      const dx = e.clientX - press.x, dy = e.clientY - press.y;
      if (!press.band && Math.hypot(dx, dy) > 4) {
        press.band = document.createElement('div');
        press.band.id = 'fb-band';
        document.body.appendChild(press.band);
      }
      if (press.band) {
        Object.assign(press.band.style, {
          left: Math.min(e.clientX, press.x) + 'px', top: Math.min(e.clientY, press.y) + 'px',
          width: Math.abs(dx) + 'px', height: Math.abs(dy) + 'px',
        });
      }
      return;
    }
    const top = P.pickAt(L, e.clientX, e.clientY)[0];
    const id = top ? (top.part || top.id) : null;
    if (id !== hoverId) { hoverId = id; draw(); }
  }, true);
  view.addEventListener('pointerup', (e) => {
    if (!press) return;
    e.stopImmediatePropagation();
    const p = press;
    press = null;
    if (view.hasPointerCapture(e.pointerId)) view.releasePointerCapture(e.pointerId);
    if (p.band) {
      const r = p.band.getBoundingClientRect();
      p.band.remove();
      const items = P.pickRect(L, { left: r.left, top: r.top, right: r.right, bottom: r.bottom });
      const a = P.toDoc(L, r.left, r.top), b = P.toDoc(L, r.right, r.bottom);
      const region = { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y),
                       w: Math.abs(b.x - a.x), h: Math.abs(b.y - a.y) };
      if (card && e.shiftKey) { merge(items); return; }
      openCard(items, region, e.clientX, e.clientY);
      return;
    }
    const found = P.pickAt(L, e.clientX, e.clientY);
    const same = cycle && Math.hypot(cycle.x - e.clientX, cycle.y - e.clientY) < 4;
    const i = e.altKey && same && found.length ? (cycle.i + 1) % found.length : 0;
    cycle = { x: e.clientX, y: e.clientY, i };
    const items = found.length ? [found[i]] : [];
    if (card && e.shiftKey) { merge(items); return; }
    const pt = P.toDoc(L, e.clientX, e.clientY);
    openCard(items, { x: pt.x, y: pt.y, w: 0, h: 0 }, e.clientX, e.clientY);
    if (e.altKey && found.length > 1) say('Alt-click again for the next of ' + found.length + ' objects here.');
  }, true);
  function merge(items) {
    for (const it of items) {
      if (!card.items.some((c) => c.id === it.id && (c.part || '') === (it.part || ''))) card.items.push(it);
    }
    renderCardChips();
    draw();
  }

  // ── keys: F toggles, Esc closes the card then leaves the mode, Space pans ──
  const typing = (t) => t && (t.closest('textarea, input, select, [contenteditable]'));
  document.addEventListener('keydown', (e) => {
    if (typing(e.target)) return;
    if ((e.key === 'f' || e.key === 'F') && !e.metaKey && !e.ctrlKey && !e.altKey) {
      e.preventDefault(); setOn(!on);
    } else if (e.key === 'Escape' && on) {
      e.preventDefault();
      if (card) closeCard(); else setOn(false);
    } else if (e.key === ' ' && on) {
      e.preventDefault(); spaceDown = true; view.classList.add('fb-panning');
    }
  });
  document.addEventListener('keyup', (e) => {
    if (e.key === ' ') { spaceDown = false; view.classList.remove('fb-panning'); }
  });

  // ── the mode ──
  function setOn(value) {
    on = value;
    document.body.classList.toggle('fb-on', on);
    toggle.classList.toggle('on', on);
    toggle.setAttribute('aria-pressed', String(on));
    if (on) buildLayers(); else { closeCard(); hoverId = null; dropLayers(); }
    renderBanner();
  }
  toggle.onclick = () => setOn(!on);
  $('fb-review').onclick = () => setOn(true);
  $('fb-collapse').onclick = () => {
    const collapsed = !panel.classList.contains('collapsed');
    panel.classList.toggle('collapsed', collapsed);
    try { localStorage.setItem(COLLAPSE_KEY, collapsed ? '1' : ''); } catch { /* not kept */ }
  };
  try { panel.classList.toggle('collapsed', localStorage.getItem(COLLAPSE_KEY) === '1'); } catch { /* default */ }

  // ── the panel ──
  function say(text) { note.textContent = text || ''; }
  function renderBanner() {
    const show = !!(state && state.waiting && !state.ended_by && !on);
    banner.hidden = !show;
  }
  function renderStatus() {
    if (!state) { statusLine.textContent = ''; return; }
    let text, cls;
    if (state.ended_by) {
      text = 'Review ended' + (state.ended_by === 'user' ? ' (you ended it)' : ' by svg-mcp');
      cls = 'ended';
    } else if (state.waiting) {
      text = 'svg-mcp is waiting for your feedback'; cls = 'waiting';
    } else if (state.queued) {
      text = 'Sent; svg-mcp hasn’t looked yet'; cls = 'queued';
    } else {
      text = 'No model is listening: what you send waits until it looks'; cls = 'idle';
    }
    statusLine.textContent = text;
    statusLine.className = 'fb-status ' + cls;
  }
  function renderPanel() {
    countBadge.textContent = String(pending.marks.length);
    countBadge.hidden = !pending.marks.length;
    renderStatus();
    list.replaceChildren();
    if (!pending.marks.length) {
      const empty = document.createElement('p');
      empty.className = 'fb-empty';
      empty.textContent = on ? 'Click an object or drag a rectangle to mark it.'
                             : 'Press Feedback (or F) to mark the drawing.';
      list.appendChild(empty);
    }
    pending.marks.forEach((m, i) => {
      const row = document.createElement('div');
      row.className = 'fb-mark' + (i === focusMark ? ' focus' : '');
      const head = document.createElement('div');
      head.className = 'fb-mark-head';
      const num = document.createElement('span');
      num.className = 'fb-num';
      num.textContent = String(i + 1);
      const chips = document.createElement('div');
      chips.className = 'fb-chips';
      renderChips(chips, m.items, () => { save(); renderPanel(); draw(); });
      const del = document.createElement('button');
      del.className = 'fb-x';
      del.textContent = '×';
      del.title = 'remove this mark';
      del.onclick = () => { pending.marks.splice(i, 1); focusMark = -1; save(); renderPanel(); draw(); };
      head.append(num, chips, del);
      const ta = document.createElement('textarea');
      ta.rows = 2;
      ta.value = m.comment;
      ta.placeholder = 'comment';
      ta.oninput = () => { m.comment = ta.value; save(); };
      row.append(head, ta);
      row.onmouseenter = () => { focusMark = i; draw(); };
      row.onmouseleave = () => { focusMark = -1; draw(); };
      list.appendChild(row);
    });
    message.value = pending.message;
    const ended = !!(state && state.ended_by);
    for (const id of ['fb-send', 'fb-send-end']) $(id).disabled = ended;
    renderConversation();
  }
  message.oninput = () => { pending.message = message.value; save(); };

  const RECEIPTS = { queued: 'Sent', seen: 'Seen', working: 'Working', done: 'Done' };
  function renderConversation() {
    convo.replaceChildren();
    for (const entry of (state && state.conversation) || []) {
      const row = document.createElement('div');
      row.className = 'fb-entry ' + entry.role;
      if (entry.role === 'model') {
        const who = document.createElement('div');
        who.className = 'fb-who';
        who.textContent = 'svg-mcp';
        const body = document.createElement('div');
        body.className = 'fb-text';
        body.textContent = entry.text;  // plain text, never HTML
        row.append(who, body);
      } else {
        const who = document.createElement('div');
        who.className = 'fb-who';
        who.textContent = 'You · ' + entry.marks.length + (entry.marks.length === 1 ? ' mark' : ' marks')
          + (entry.ends_review ? ' · ended the review' : '');
        const steps = document.createElement('div');
        steps.className = 'fb-receipts';
        const order = ['queued', 'seen', 'working', 'done'];
        const reached = order.indexOf(entry.receipt);
        for (const [k, i] of order.map((k, i) => [k, i])) {
          const s = document.createElement('span');
          s.className = 'fb-step' + (i <= reached ? ' lit' : '');
          s.textContent = RECEIPTS[k];
          steps.appendChild(s);
        }
        const body = document.createElement('div');
        body.className = 'fb-text';
        const lines = entry.marks.map((m) => m.n + '. ' + (m.comment || '(no comment)'));
        if (entry.message) lines.push(entry.message);
        body.textContent = lines.join('\n');
        row.append(who, body, steps);
      }
      convo.appendChild(row);
    }
    convo.scrollTop = convo.scrollHeight;
  }

  // ── talking to the server ──
  async function loadState() {
    try {
      const r = await fetch(docBase + '/feedback', { cache: 'no-store' });
      if (!r.ok) return;
      state = await r.json();
    } catch {
      return;
    }
    renderPanel();
    renderBanner();
  }

  async function send(end) {
    if (!pending.marks.length && !pending.message.trim() && !end) {
      say('Nothing to send yet: mark the drawing, or write a message.');
      return;
    }
    if (card) addCard();
    if (!state) await loadState();
    const body = JSON.stringify({
      marks: pending.marks.map((m) => ({ comment: m.comment, items: m.items, region: m.region })),
      message: pending.message, end,
    });
    let r;
    try {
      r = await fetch(docBase + '/feedback', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Svg-Mcp-Csrf': (state && state.csrf) || '' },
        body,
      });
    } catch {
      say('Could not reach the preview server; your marks are kept.');
      return;
    }
    if (r.ok) {
      pending = { marks: [], message: '' };
      save();
      focusMark = -1;
      say(end ? 'Sent, and the review is ended.' : 'Sent.');
      draw();
      await loadState();
      return;
    }
    const why = (await r.text()).trim();
    if (r.status === 401) {
      note.replaceChildren('Log in to send: ');
      const a = document.createElement('a');
      a.href = prefix + '/auth/login?next=' + encodeURIComponent(location.pathname);
      a.textContent = 'log in';
      note.appendChild(a);
      note.append(' (your marks are kept in this tab).');
    } else {
      say((why || 'The send was refused') + ' (your marks are kept).');
    }
    if (r.status === 409 || r.status === 403) await loadState();
  }
  $('fb-send').onclick = () => send(false);
  $('fb-send-end').onclick = () => send(true);

  // Copy as prompt: the pending set as text to paste into any chat.
  $('fb-copy').onclick = async () => {
    const lines = ['Feedback on svg-mcp document "' + docId + '", marked in the live preview:'];
    pending.marks.forEach((m, i) => {
      const what = m.items.map((it) => describe(it) + ' [id ' + (it.part || it.id) + ']').join(', ')
        || 'a point on the drawing';
      lines.push((i + 1) + '. ' + what + ': ' + (m.comment.trim() || '(no comment)'));
      const r = m.region;
      lines.push('   at x=' + r.x.toFixed(1) + ', y=' + r.y.toFixed(1)
        + (r.w || r.h ? ', ' + r.w.toFixed(1) + '×' + r.h.toFixed(1) : ''));
    });
    if (pending.message.trim()) lines.push(pending.message.trim());
    const text = lines.join('\n');
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = document.createElement('textarea');
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    say('Copied ' + pending.marks.length + (pending.marks.length === 1 ? ' mark' : ' marks') + ' as a prompt.');
  };

  // ── live updates ──
  window.svgFeedback = {
    afterRender() { if (on) buildLayers(); },
  };
  if (es) es.addEventListener('feedback', loadState);
  addEventListener('resize', () => { if (on) buildLayers(); });

  renderPanel();
  loadState();
})();
