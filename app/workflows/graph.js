// Workflow canvas: where nodes and connections go. Pure functions, no drawing and no network.
// Positions in a definition are grid cells [column, row]; row follows the flow. Rotation (0/90/180/270)
// only turns the picture: it never changes the definition or what runs.
(() => {
  const SB = (window.SB = window.SB || {});
  const GRID = 24;          // invisible snap grid, in canvas units
  const R = 28;             // half the node symbol (56 x 56)
  const LABEL_H = 26;       // label bubble under the symbol
  const LABEL_GAP = 8;

  // Colour by kind of node. #39FF14 is kept for real money (L) and is never used here.
  const COLORS = {
    trigger: '#22D3EE',   // cyan
    api: '#3B82F6', read: '#3B82F6', notify: '#60A5FA',    // system / API blue
    agent: '#A855F7', research: '#C084FC',                  // AI purple
    service: '#22C55E',                                     // Python services green
    approval: '#F97316',                                    // human approval orange
    error: '#EF4444',                                       // errors red
    record: '#EC4899',                                      // proposals pink
    condition: '#94A3B8', wait: '#94A3B8', subworkflow: '#94A3B8', transform: '#94A3B8', end: '#64748B',
  };
  const colorOf = (category) => COLORS[category] || '#94A3B8';

  // Flow direction for each rotation, in screen terms (y grows downward).
  const DIRS = { 0: [0, 1], 90: [1, 0], 180: [0, -1], 270: [-1, 0] };
  const ROTATIONS = [0, 90, 180, 270];
  const normRotation = (r) => (ROTATIONS.includes(Number(r)) ? Number(r) : 0);

  const snap = (v) => Math.round(v / GRID) * GRID;

  // Rows by distance from the trigger(s); used only when a definition has no positions for a node.
  function autoCells(defn) {
    const nodes = defn.nodes || [];
    const incoming = new Map(nodes.map((n) => [n.id, 0]));
    (defn.connections || []).forEach((c) => incoming.set(c.to, (incoming.get(c.to) || 0) + 1));
    const depth = new Map();
    const queue = nodes.filter((n) => !incoming.get(n.id)).map((n) => n.id);
    queue.forEach((id) => depth.set(id, 0));
    for (let i = 0; i < queue.length; i++) {
      const id = queue[i];
      (defn.connections || []).filter((c) => c.from === id).forEach((c) => {
        if (!depth.has(c.to)) { depth.set(c.to, depth.get(id) + 1); queue.push(c.to); }
      });
    }
    const perRow = new Map();
    const cells = {};
    nodes.forEach((n) => {
      const row = depth.has(n.id) ? depth.get(n.id) : (Math.max(-1, ...depth.values()) + 1);
      const col = perRow.get(row) || 0;
      perRow.set(row, col + 1);
      cells[n.id] = [col, row];
    });
    return cells;
  }

  // Where the edge leaves (out) or arrives (in) on a node, for a flow direction.
  // Below the symbol sits its label, so a port facing down starts under the label.
  function port(cx, cy, dir, sign) {
    const dx = dir[0] * sign, dy = dir[1] * sign;
    const reach = dy > 0 ? R + LABEL_GAP + LABEL_H + 4 : R + 4;
    return [cx + dx * reach, cy + dy * reach];
  }

  function bezierPoint(p0, c1, c2, p3, t) {
    const u = 1 - t;
    return [0, 1].map((i) => u * u * u * p0[i] + 3 * u * u * t * c1[i] + 3 * u * t * t * c2[i] + t * t * t * p3[i]);
  }

  /**
   * Lay out a definition. Returns { nodes, edges, bounds, rotation }.
   * types: map of node type -> { label, category, built } from /api/node-types.
   */
  function layout(defn, rotation, types) {
    rotation = normRotation(rotation);
    const dir = DIRS[rotation];
    const vertical = rotation === 0 || rotation === 180;
    const flowStep = vertical ? 144 : 216;   // along the flow (room for the label when sideways)
    const crossStep = vertical ? 192 : 144;  // across the flow
    const given = (defn.layout && defn.layout.positions) || {};
    const auto = autoCells(defn);
    const nodes = (defn.nodes || []).map((n) => {
      const cell = Array.isArray(given[n.id]) && given[n.id].length === 2 ? given[n.id] : auto[n.id];
      const u = Number(cell[0]) * crossStep, v = Number(cell[1]) * flowStep;
      const [x, y] = { 0: [u, v], 90: [v, -u], 180: [-u, -v], 270: [-v, u] }[rotation];
      const t = (types && types[n.type]) || {};
      const category = t.category || String(n.type || '').split('.')[0];
      return { id: n.id, name: n.name || n.id, type: n.type, config: n.config || {},
               label: t.label || n.type, category, built: t.built !== false,
               color: colorOf(category), x: snap(x), y: snap(y) };
    });
    const byId = new Map(nodes.map((n) => [n.id, n]));
    const edges = [];
    (defn.connections || []).forEach((c, i) => {
      const a = byId.get(c.from), b = byId.get(c.to);
      if (!a || !b) return;
      const p0 = port(a.x, a.y, dir, 1);
      const p3 = port(b.x, b.y, dir, -1);
      const along = (p3[0] - p0[0]) * dir[0] + (p3[1] - p0[1]) * dir[1];
      const k = Math.max(48, Math.abs(along) / 2);
      const c1 = [p0[0] + dir[0] * k, p0[1] + dir[1] * k];
      const c2 = [p3[0] - dir[0] * k, p3[1] - dir[1] * k];
      const mid = bezierPoint(p0, c1, c2, p3, 0.5);
      const label = c.outcome === 'true' ? 'yes' : c.outcome === 'false' ? 'no' : '';
      edges.push({ key: c.from + '>' + c.to + ':' + i, from: c.from, to: c.to, color: a.color, label,
                   d: `M${p0[0]},${p0[1]} C${c1[0]},${c1[1]} ${c2[0]},${c2[1]} ${p3[0]},${p3[1]}`,
                   mid });
    });
    const xs = nodes.map((n) => n.x), ys = nodes.map((n) => n.y);
    const pad = 96;
    const bounds = nodes.length
      ? { x: Math.min(...xs) - pad, y: Math.min(...ys) - pad,
          w: Math.max(...xs) - Math.min(...xs) + pad * 2, h: Math.max(...ys) - Math.min(...ys) + pad * 2 + LABEL_H }
      : { x: -100, y: -100, w: 200, h: 200 };
    return { nodes, edges, bounds, rotation };
  }

  // The grid cell [column, row] for a point on the canvas: the inverse of layout()'s placement,
  // snapped to the 24-unit grid, so a dragged node lands on the grid whatever the rotation.
  function cellAt(x, y, rotation) {
    rotation = normRotation(rotation);
    const vertical = rotation === 0 || rotation === 180;
    const flowStep = vertical ? 144 : 216, crossStep = vertical ? 192 : 144;
    const [u, v] = { 0: [x, y], 90: [-y, x], 180: [-x, -y], 270: [y, -x] }[rotation];
    const r3 = (n) => Math.round(n * 1000) / 1000;
    return [r3(snap(u) / crossStep), r3(snap(v) / flowStep)];
  }

  SB.graph = { layout, cellAt, colorOf, snap, normRotation, ROTATIONS, GRID, R, LABEL_H, LABEL_GAP, COLORS };
})();
