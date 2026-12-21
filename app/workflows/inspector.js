// Node panel: what a node is, how it is set up, and what it did on the chosen run. Read only.
(() => {
  const SB = (window.SB = window.SB || {});
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const pretty = (v) => { try { return JSON.stringify(v, null, 2); } catch (_) { return String(v); } };

  function row(list, k, v) {
    const li = el('li');
    li.appendChild(el('span', null, k));
    li.appendChild(el('span', 'muted', v));
    list.appendChild(li);
  }

  // Plain words for a node's settings (only the built types; anything else shows as JSON).
  function describe(node) {
    const c = node.config || {};
    switch (node.type) {
      case 'trigger.schedule': return c.daily_at ? 'Every day at ' + c.daily_at + ' (Perth)' : c.every_minutes ? 'Every ' + c.every_minutes + ' minutes' : '';
      case 'trigger.manual': return 'Started by hand';
      case 'api.aitos': return 'Asks AI-TOS: ' + (c.action || '?') + (c.retry ? ' (tries ' + (c.retry.tries || 1) + ' times)' : '');
      case 'flow.condition': return c.if ? 'If ' + c.if.path + ' ' + String(c.if.op).replace('_', ' ') + (c.if.value !== undefined ? ' ' + c.if.value : '') : '';
      case 'notify.discord': return 'Posts to Discord' + (c.each ? ', one message for each of ' + c.each : '');
      case 'flow.end': return 'Ends the run';
      default: return '';
    }
  }

  /**
   * render(box, { node, status, execution, loadRun, close })
   * status: this node's entry in node_status; execution: the run being shown (without node details);
   * loadRun(): Promise of that run with its node details (inputs, outputs, errors).
   */
  function render(box, o) {
    const n = o.node;
    box.replaceChildren();
    const head = el('div', 'row between');
    const title = el('h3', 'wf-insp-title', n.name);
    const sw = el('span', 'wf-swatch'); sw.style.background = n.color;
    title.prepend(sw);
    head.appendChild(title);
    const x = el('button', 'hbtn', 'Close'); x.type = 'button'; x.addEventListener('click', o.close);
    head.appendChild(x);
    box.appendChild(head);

    const tags = el('div', 'row');
    tags.appendChild(el('span', 'tag', n.label));
    if (!n.built) tags.appendChild(el('span', 'tag warn', 'Not built yet: a workflow with this node cannot run'));
    const st = o.status;
    if (st) tags.appendChild(el('span', st.status === 'COMPLETED' ? 'tag ok' : st.status === 'FAILED' ? 'tag bad' : 'tag warn',
      { COMPLETED: 'Finished', FAILED: 'Failed', RUNNING: 'Running', WAITING: 'Waiting', QUEUED: 'Queued' }[st.status] || st.status));
    else if (o.execution) tags.appendChild(el('span', 'tag', 'Not reached on this run'));
    box.appendChild(tags);

    const what = describe(n);
    if (what) box.appendChild(el('p', 'small', what));

    const list = el('ul', 'list');
    row(list, 'Node id', n.id);
    row(list, 'Type', n.type);
    if (st && st.duration_ms != null) row(list, 'Took', st.duration_ms < 1000 ? st.duration_ms + ' ms' : (st.duration_ms / 1000).toFixed(1) + ' s');
    if (st && st.finished_at) row(list, 'Finished', SB.fmtTime ? SB.fmtTime(st.finished_at) : st.finished_at);
    box.appendChild(list);
    if (st && st.error) { const b = el('div', 'banner bad small', st.error); box.appendChild(b); }

    if (Object.keys(n.config || {}).length) {
      const d = el('details', 'wf-details');
      d.appendChild(el('summary', null, 'Settings'));
      d.appendChild(el('pre', 'wf-pre', pretty(n.config)));
      box.appendChild(d);
    }

    if (st && o.loadRun) {
      const d = el('details', 'wf-details');
      d.appendChild(el('summary', null, 'Inputs and outputs on this run'));
      const body = el('div', null);
      d.appendChild(body);
      let loaded = false;
      d.addEventListener('toggle', async () => {
        if (!d.open || loaded) return;
        loaded = true;
        body.replaceChildren(el('p', 'muted small', 'Loading\u2026'));
        try {
          const run = await o.loadRun();
          const tries = (run.nodes || []).filter((r) => r.node_id === n.id);
          body.replaceChildren();
          if (!tries.length) { body.appendChild(el('p', 'muted small', 'No record of this node on this run.')); return; }
          tries.forEach((t) => {
            if (tries.length > 1) body.appendChild(el('p', 'label', 'Try ' + t.attempt + ': ' + t.status));
            body.appendChild(el('p', 'label', 'Input'));
            body.appendChild(el('pre', 'wf-pre', pretty(t.inputs)));
            body.appendChild(el('p', 'label', 'Output'));
            body.appendChild(el('pre', 'wf-pre', pretty(t.outputs)));
            if (t.error) body.appendChild(el('div', 'banner bad small', t.error));
          });
          body.appendChild(el('p', 'muted small', 'Secrets are masked by the server and long values are cut.'));
        } catch (_) {
          loaded = false;
          body.replaceChildren(el('p', 'muted small', "Couldn't load this run. Is Tailscale on?"));
        }
      });
      box.appendChild(d);
    }
  }

  SB.inspector = { render, describe };
})();
