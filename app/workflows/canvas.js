// Workflow canvas: draws a laid-out workflow as SVG, with zoom, pan and fullscreen. View only.
// Connections are static curves coloured by the node they come from. Everything is built with DOM calls
// (textContent, never innerHTML), so names from the server can't inject markup.
(() => {
  const SB = (window.SB = window.SB || {});
  const NS = 'http://www.w3.org/2000/svg';
  const MIN_K = 0.25, MAX_K = 3;

  const svgEl = (tag, attrs, parent) => {
    const e = document.createElementNS(NS, tag);
    Object.entries(attrs || {}).forEach(([k, v]) => e.setAttribute(k, String(v)));
    if (parent) parent.appendChild(e);
    return e;
  };

  // Small symbols per kind of node, drawn in a 24 x 24 box.
  const GLYPHS = {
    trigger: 'M12 3v4M12 17v4M3 12h4M17 12h4M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z',
    api: 'M4 12h6M14 12h6M10 8l-4 4 4 4M14 8l4 4-4 4',
    read: 'M5 6c0-1.7 3.1-3 7-3s7 1.3 7 3-3.1 3-7 3-7-1.3-7-3zM5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3',
    agent: 'M12 3l2.2 4.8L19 10l-4.8 2.2L12 17l-2.2-4.8L5 10l4.8-2.2zM18 16l1 2 2 1-2 1-1 2-1-2-2-1 2-1z',
    service: 'M8 7l-5 5 5 5M16 7l5 5-5 5M13.5 5l-3 14',
    record: 'M7 3h7l4 4v14H7zM14 3v4h4M10 12h5M10 16h5',
    condition: 'M12 3l8 9-8 9-8-9z',
    approval: 'M5 13l4 4L19 7',
    notify: 'M4 6h16v10H9l-5 4z',
    wait: 'M12 7v5l3 2M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z',
    subworkflow: 'M4 5h7v6H4zM13 13h7v6h-7zM11 8h4v5',
    transform: 'M4 8h12l-3-3M20 16H8l3 3',
    research: 'M10 4a6 6 0 1 0 0 12 6 6 0 0 0 0-12zM15 15l5 5',
    error: 'M12 3l10 18H2zM12 10v4M12 17v.5',
    end: 'M7 7h10v10H7z',
  };

  const STATUS_LOOK = {
    COMPLETED: { fill: '#16A34A', mark: 'M8 12.5l2.5 2.5L16 9.5', title: 'Finished' },
    FAILED: { fill: '#DC2626', mark: 'M9 9l6 6M15 9l-6 6', title: 'Failed' },
    RUNNING: { fill: '#F59E0B', mark: 'M8 12h.01M12 12h.01M16 12h.01', title: 'Running' },
    WAITING: { fill: '#F59E0B', mark: 'M12 8v4l2 2', title: 'Waiting' },
    QUEUED: { fill: '#64748B', mark: 'M8 12h8', title: 'Queued' },
  };

  /**
   * create(host, { onSelect }) -> { render(layout, nodeStatus, ran), fit(), zoom(f), selected(id), destroy() }
   * ran: true when node_status comes from a real execution, so nodes it never reached are shown dimmed.
   */
  function create(host, opts) {
    opts = opts || {};
    const wrap = document.createElement('div');
    wrap.className = 'wf-canvas';
    const svg = svgEl('svg', { class: 'wf-svg', role: 'img', 'aria-label': 'Workflow diagram' }, wrap);
    const defs = svgEl('defs', {}, svg);
    const world = svgEl('g', {}, svg);
    host.replaceChildren(wrap);

    const view = { k: 1, x: 0, y: 0 };
    let current = null;
    let selectedId = null;

    function apply() { world.setAttribute('transform', `translate(${view.x},${view.y}) scale(${view.k})`); }
    function size() { const r = svg.getBoundingClientRect(); return [r.width || 1, r.height || 1]; }

    function fit() {
      if (!current) return;
      const [w, full] = size();
      const top = 52;                      // keep clear of the toolbar
      const h = Math.max(1, full - top);
      const b = current.bounds;
      view.k = Math.max(MIN_K, Math.min(1.4, Math.min(w / b.w, h / b.h)));
      view.x = (w - b.w * view.k) / 2 - b.x * view.k;
      view.y = top + (h - b.h * view.k) / 2 - b.y * view.k;
      apply();
    }
    function zoomAt(f, cx, cy) {
      const k = Math.max(MIN_K, Math.min(MAX_K, view.k * f));
      const real = k / view.k;
      view.x = cx - (cx - view.x) * real;
      view.y = cy - (cy - view.y) * real;
      view.k = k;
      apply();
    }
    function zoom(f) { const [w, h] = size(); zoomAt(f, w / 2, h / 2); }

    function marker(color) {
      const id = 'wf-arrow-' + color.replace('#', '');
      if (!defs.querySelector('#' + id)) {
        const m = svgEl('marker', { id, viewBox: '0 0 10 10', refX: 8, refY: 5, markerWidth: 7, markerHeight: 7, orient: 'auto-start-reverse', markerUnits: 'strokeWidth' }, defs);
        svgEl('path', { d: 'M0,0 L10,5 L0,10 z', fill: color }, m);
      }
      return 'url(#' + id + ')';
    }

    function render(lay, nodeStatus, ran) {
      const first = !current;
      current = lay;
      nodeStatus = nodeStatus || {};
      world.replaceChildren();
      const g = SB.graph;

      const edges = svgEl('g', { class: 'wf-edges' }, world);
      lay.edges.forEach((e) => {
        const reached = !ran || (nodeStatus[e.from] && nodeStatus[e.to]);
        const path = svgEl('path', { d: e.d, fill: 'none', stroke: e.color, 'stroke-width': 2.2, 'marker-end': marker(e.color),
                                     class: 'wf-edge' + (reached ? '' : ' dim') }, edges);
        path.dataset.from = e.from; path.dataset.to = e.to;
        if (e.label) {
          const lg = svgEl('g', { class: 'wf-edge-label' + (reached ? '' : ' dim') }, edges);
          const w = e.label.length * 7.5 + 14;
          svgEl('rect', { x: e.mid[0] - w / 2, y: e.mid[1] - 10, width: w, height: 20, rx: 10, fill: '#0B0F17', stroke: e.color, 'stroke-width': 1.2 }, lg);
          const t = svgEl('text', { x: e.mid[0], y: e.mid[1] + 4, 'text-anchor': 'middle', fill: '#E5E7EB', 'font-size': 11, 'font-weight': 700 }, lg);
          t.textContent = e.label;
        }
      });

      const nodes = svgEl('g', { class: 'wf-nodes' }, world);
      lay.nodes.forEach((n) => {
        const st = nodeStatus[n.id];
        const dim = ran && !st;
        const ng = svgEl('g', { class: 'wf-node' + (dim ? ' dim' : '') + (n.id === selectedId ? ' selected' : ''),
                                tabindex: 0, role: 'button', transform: `translate(${n.x},${n.y})` }, nodes);
        ng.dataset.id = n.id;
        ng.setAttribute('aria-label', n.name + ', ' + n.label + (st ? ', ' + st.status.toLowerCase() : ''));
        svgEl('rect', { class: 'wf-hit', x: -g.R - 8, y: -g.R - 8, width: g.R * 2 + 16, height: g.R * 2 + g.LABEL_GAP + g.LABEL_H + 16, fill: 'transparent' }, ng);
        svgEl('rect', { class: 'wf-sel', x: -g.R - 5, y: -g.R - 5, width: g.R * 2 + 10, height: g.R * 2 + 10, rx: 19, fill: 'none', stroke: n.color, 'stroke-width': 2 }, ng);
        svgEl('rect', { x: -g.R, y: -g.R, width: g.R * 2, height: g.R * 2, rx: 16, fill: '#10151F', stroke: n.color,
                        'stroke-width': 2, 'stroke-dasharray': n.built ? 'none' : '5 4' }, ng);
        svgEl('rect', { x: -g.R + 2, y: -g.R + 2, width: g.R * 2 - 4, height: g.R * 2 - 4, rx: 14, fill: n.color, opacity: 0.14 }, ng);
        const glyph = svgEl('g', { transform: 'translate(-14,-14) scale(1.1667)' }, ng);
        svgEl('path', { d: GLYPHS[n.category] || GLYPHS.end, fill: 'none', stroke: n.color, 'stroke-width': 1.9, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }, glyph);

        // Label bubble under the symbol.
        const name = n.name.length > 22 ? n.name.slice(0, 21) + '\u2026' : n.name;
        const w = Math.max(56, name.length * 6.9 + 18);
        const ly = g.R + g.LABEL_GAP;
        svgEl('rect', { x: -w / 2, y: ly, width: w, height: g.LABEL_H - 4, rx: 11, fill: '#161C28', stroke: '#2A3242', 'stroke-width': 1 }, ng);
        const t = svgEl('text', { x: 0, y: ly + 15, 'text-anchor': 'middle', fill: '#E5E7EB', 'font-size': 12, 'font-weight': 600 }, ng);
        t.textContent = name;

        if (!n.built) {
          const lt = svgEl('text', { x: 0, y: -g.R - 8, 'text-anchor': 'middle', fill: '#94A3B8', 'font-size': 10, 'font-weight': 700 }, ng);
          lt.textContent = 'NOT BUILT YET';
        }
        const look = st && STATUS_LOOK[st.status];
        if (look) {
          const b = svgEl('g', { transform: `translate(${g.R - 4},${-g.R + 4})` }, ng);
          svgEl('title', {}, b).textContent = look.title;
          svgEl('circle', { r: 10, fill: look.fill, stroke: '#0B0F17', 'stroke-width': 2 }, b);
          svgEl('path', { d: look.mark, transform: 'translate(-12,-12)', fill: 'none', stroke: '#fff', 'stroke-width': 2.4, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }, b);
        }
      });
      if (first) requestAnimationFrame(fit);
    }

    function selected(id) {
      selectedId = id;
      world.querySelectorAll('.wf-node').forEach((g) => g.classList.toggle('selected', g.dataset.id === id));
    }

    // ---- Pointer: tap a node to inspect it, drag to pan, pinch or wheel to zoom ----
    const pts = new Map();
    let moved = 0, pinch = null, downNode = null, drag = null;
    const toWorld = (cx, cy) => { const r = svg.getBoundingClientRect(); return [(cx - r.left - view.x) / view.k, (cy - r.top - view.y) / view.k]; };
    svg.addEventListener('pointerdown', (e) => {
      svg.setPointerCapture?.(e.pointerId);
      pts.set(e.pointerId, [e.clientX, e.clientY]);
      moved = 0;
      const ng = e.target.closest && e.target.closest('.wf-node');
      downNode = pts.size === 1 && ng ? ng.dataset.id : null;
      drag = null;
      // Edit Mode: dragging a node moves it (the picture only) instead of panning.
      if (downNode && opts.canDrag && opts.canDrag(downNode)) {
        const n = current && current.nodes.find((m) => m.id === downNode);
        const [wx, wy] = toWorld(e.clientX, e.clientY);
        if (n) drag = { id: downNode, dx: n.x - wx, dy: n.y - wy };
      }
      if (pts.size === 2) {
        drag = null;
        const [a, b] = [...pts.values()];
        pinch = { d: Math.hypot(a[0] - b[0], a[1] - b[1]), k: view.k };
      }
    });
    svg.addEventListener('pointermove', (e) => {
      const last = pts.get(e.pointerId);
      if (!last) return;
      const now = [e.clientX, e.clientY];
      pts.set(e.pointerId, now);
      if (pts.size === 2 && pinch) {
        const [a, b] = [...pts.values()];
        const r = svg.getBoundingClientRect();
        const d = Math.hypot(a[0] - b[0], a[1] - b[1]);
        zoomAt((pinch.k * d / pinch.d) / view.k, (a[0] + b[0]) / 2 - r.left, (a[1] + b[1]) / 2 - r.top);
        moved += 10;
        return;
      }
      const dx = now[0] - last[0], dy = now[1] - last[1];
      moved += Math.abs(dx) + Math.abs(dy);
      if (drag) {
        if (moved < 8) return;
        const [wx, wy] = toWorld(now[0], now[1]);
        opts.onDrag(drag.id, wx + drag.dx, wy + drag.dy, false);
        return;
      }
      view.x += dx; view.y += dy;
      apply();
    });
    const up = (e) => {
      pts.delete(e.pointerId);
      if (pts.size < 2) pinch = null;
      if (drag && moved >= 8) {
        const [wx, wy] = toWorld(e.clientX, e.clientY);
        opts.onDrag(drag.id, wx + drag.dx, wy + drag.dy, true);
      }
      if (pts.size === 0) drag = null;
      if (pts.size === 0 && moved < 8) {
        if (downNode) { selected(downNode); opts.onSelect && opts.onSelect(downNode); }
        else if (opts.onSelect) { selected(null); opts.onSelect(null); }
      }
      downNode = null;
    };
    svg.addEventListener('pointerup', up);
    svg.addEventListener('pointercancel', (e) => { pts.delete(e.pointerId); pinch = null; downNode = null; drag = null; });
    svg.addEventListener('wheel', (e) => {
      e.preventDefault();
      const r = svg.getBoundingClientRect();
      zoomAt(Math.exp(-e.deltaY * 0.0015), e.clientX - r.left, e.clientY - r.top);
    }, { passive: false });
    svg.addEventListener('keydown', (e) => {
      const ng = e.target.closest && e.target.closest('.wf-node');
      if (ng && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); selected(ng.dataset.id); opts.onSelect && opts.onSelect(ng.dataset.id); }
    });

    let resizeTimer = null;
    const ro = window.ResizeObserver ? new ResizeObserver(() => { clearTimeout(resizeTimer); resizeTimer = setTimeout(fit, 80); }) : null;
    if (ro) ro.observe(svg);

    return { render, fit, zoom, selected, el: wrap, destroy() { if (ro) ro.disconnect(); host.replaceChildren(); } };
  }

  SB.canvas = { create };
})();
