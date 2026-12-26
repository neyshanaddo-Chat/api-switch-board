// Edit Mode: changes a working copy (draft) of a workflow on this device. Nothing reaches the server
// until Save, and the server checks the whole definition again before it keeps a new version.
// Saving never switches a job on: which system runs a job is still the owner's command on the server.
(() => {
  const SB = (window.SB = window.SB || {});
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const clone = (v) => JSON.parse(JSON.stringify(v));

  function uniqueId(draft, type) {
    const base = String(type || 'node').split('.').pop().replace(/[^a-z0-9_]/g, '_').slice(0, 40) || 'node';
    const taken = new Set((draft.nodes || []).map((n) => n.id));
    for (let i = 1; ; i++) { const id = base + '_' + i; if (!taken.has(id)) return id; }
  }
  function ensureLayout(draft) {
    draft.layout = draft.layout || {};
    draft.layout.positions = draft.layout.positions || {};
    return draft.layout.positions;
  }
  function move(draft, id, cell) { ensureLayout(draft)[id] = cell; }
  function addNode(draft, type, label, nearId) {
    const id = uniqueId(draft, type);
    draft.nodes.push({ id, type, name: label || type, config: {} });
    const pos = ensureLayout(draft);
    const near = nearId && pos[nearId];
    const rows = Object.values(pos).map((p) => p[1]);
    pos[id] = near ? [near[0] + 1, near[1] + 1] : [0, (rows.length ? Math.max(...rows) : -1) + 1];
    return id;
  }
  function removeNode(draft, id) {
    draft.nodes = draft.nodes.filter((n) => n.id !== id);
    draft.connections = (draft.connections || []).filter((c) => c.from !== id && c.to !== id);
    if (draft.layout && draft.layout.positions) delete draft.layout.positions[id];
  }
  function connect(draft, from, to, outcome) {
    draft.connections = draft.connections || [];
    if (draft.connections.some((c) => c.from === from && c.to === to && (c.outcome || '') === (outcome || ''))) return;
    const c = { from, to };
    if (outcome) c.outcome = outcome;
    draft.connections.push(c);
  }
  function disconnect(draft, index) { draft.connections.splice(index, 1); }

  function field(label, input) {
    const wrap = el('label', 'wf-field');
    wrap.appendChild(el('span', 'label', label));
    wrap.appendChild(input);
    return wrap;
  }
  function btn(text, cls, onClick) {
    const b = el('button', 'hbtn' + (cls ? ' ' + cls : ''), text);
    b.type = 'button';
    b.addEventListener('click', onClick);
    return b;
  }

  /**
   * panel(box, { draft, nodeId, types, changed(), close() }): edit one node of the draft.
   * changed() is called after every change so the canvas redraws and Save lights up.
   */
  function panel(box, o) {
    const d = o.draft;
    const node = d.nodes.find((n) => n.id === o.nodeId);
    box.replaceChildren();
    if (!node) return;
    const t = (o.types || {})[node.type] || {};
    const head = el('div', 'row between');
    head.appendChild(el('h3', 'wf-insp-title', 'Edit node'));
    head.appendChild(btn('Done', '', o.close));
    box.appendChild(head);
    const tags = el('div', 'row');
    tags.appendChild(el('span', 'tag', t.label || node.type));
    if (t.built === false) tags.appendChild(el('span', 'tag warn', 'Not built yet: saves as a draft, can\u2019t run'));
    box.appendChild(tags);

    const name = el('input', 'wf-input');
    name.value = node.name || '';
    name.maxLength = 80;
    name.addEventListener('input', () => { node.name = name.value; o.changed(); });
    box.appendChild(field('Name', name));

    const cfg = el('textarea', 'wf-input wf-code');
    cfg.rows = 6;
    cfg.spellcheck = false;
    cfg.value = JSON.stringify(node.config || {}, null, 2);
    const cfgMsg = el('p', 'muted small', 'Settings as JSON. Credentials stay on the server and are refused here.');
    cfg.addEventListener('input', () => {
      try {
        const v = JSON.parse(cfg.value || '{}');
        if (!v || typeof v !== 'object' || Array.isArray(v)) throw new Error();
        node.config = v; cfgMsg.textContent = 'OK.'; cfgMsg.className = 'muted small'; o.changed();
      } catch (_) { cfgMsg.textContent = "That isn't valid JSON yet, so it isn't kept."; cfgMsg.className = 'small wf-err'; }
    });
    box.appendChild(field('Settings', cfg));
    box.appendChild(cfgMsg);

    // Connections out of this node.
    box.appendChild(el('p', 'label', 'Goes next to'));
    const outs = el('ul', 'list');
    (d.connections || []).forEach((c, i) => {
      if (c.from !== node.id) return;
      const li = el('li');
      const target = d.nodes.find((n) => n.id === c.to);
      li.appendChild(el('span', null, (c.outcome ? (c.outcome === 'true' ? 'If yes: ' : 'If no: ') : '') + (target ? target.name : c.to)));
      li.appendChild(btn('Remove', '', () => { disconnect(d, i); o.changed(); panel(box, o); }));
      outs.appendChild(li);
    });
    if (!outs.childNodes.length) outs.appendChild(el('li', 'muted', 'Nothing yet.'));
    box.appendChild(outs);
    const others = d.nodes.filter((n) => n.id !== node.id && !String(n.type).startsWith('trigger.'));
    if (others.length) {
      const row = el('div', 'row');
      const to = el('select', 'wf-input');
      others.forEach((n) => { const op = el('option', null, n.name); op.value = n.id; to.appendChild(op); });
      row.appendChild(to);
      let outcome = null;
      if (node.type === 'flow.condition') {
        outcome = el('select', 'wf-input');
        [['true', 'If yes'], ['false', 'If no']].forEach(([v, l]) => { const op = el('option', null, l); op.value = v; outcome.appendChild(op); });
        row.appendChild(outcome);
      }
      row.appendChild(btn('Connect', '', () => { connect(d, node.id, to.value, outcome && outcome.value); o.changed(); panel(box, o); }));
      box.appendChild(row);
    }

    const danger = el('div', 'row');
    danger.appendChild(btn('Delete node', 'wf-danger', () => { removeNode(d, node.id); o.changed(); o.close(); }));
    box.appendChild(danger);
  }

  /** palette(box, { types, add(type, label), close() }): pick a node type to add. */
  function palette(box, o) {
    box.replaceChildren();
    const head = el('div', 'row between');
    head.appendChild(el('h3', 'wf-insp-title', 'Add a node'));
    head.appendChild(btn('Close', '', o.close));
    box.appendChild(head);
    box.appendChild(el('p', 'muted small', 'Nodes marked \u201cnot built yet\u201d can be drawn and saved, but a workflow with one can\u2019t run.'));
    const list = Object.values(o.types || {}).sort((a, b) => (b.built - a.built) || a.label.localeCompare(b.label));
    const grid = el('div', 'wf-palette');
    list.forEach((t) => {
      const b = el('button', 'wf-pal');
      b.type = 'button';
      const sw = el('span', 'wf-swatch'); sw.style.background = SB.graph.colorOf(t.category);
      b.appendChild(sw);
      b.appendChild(el('span', null, t.label));
      if (!t.built) b.appendChild(el('span', 'muted small', 'not built yet'));
      b.addEventListener('click', () => o.add(t.type, t.label));
      grid.appendChild(b);
    });
    box.appendChild(grid);
  }

  SB.editor = { clone, move, addNode, removeNode, connect, disconnect, panel, palette, uniqueId };
})();
