// Workflows screen (inside a project): the list, then one workflow on the canvas. View Mode only:
// nothing here saves, runs or switches anything. Which system runs a job is still switched on the server
// (runbook section W), so the app can't start a workflow and its classic job at the same time.
(() => {
  const SB = (window.SB = window.SB || {});
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const ROT_KEY = 'sb-canvas-rotation';
  const STATUS_WORDS = { COMPLETED: 'Finished', FAILED: 'Failed', RUNNING: 'Running', WAITING: 'Waiting', QUEUED: 'Queued', CANCELLED: 'Cancelled' };
  const statusTag = (s) => el('span', s === 'COMPLETED' ? 'tag ok' : s === 'FAILED' ? 'tag bad' : 'tag warn', STATUS_WORDS[s] || s);
  const fmt = (iso) => (SB.fmtTime ? SB.fmtTime(iso) : iso || '');

  async function getJSON(path) {
    const res = await fetch(path, { cache: 'no-store', credentials: 'same-origin', headers: { Accept: 'application/json' } });
    let data = {};
    try { data = await res.json(); } catch (_) {}
    if (!res.ok) { const err = new Error(data.error || 'HTTP ' + res.status); err.status = res.status; throw err; }
    return data;
  }
  const enc = encodeURIComponent;

  // ---------- Rotation (Settings; this device only; presentation only) ----------
  function savedRotation() { try { const v = localStorage.getItem(ROT_KEY); return v == null ? null : SB.graph.normRotation(v); } catch (_) { return null; } }
  function drawRotationSetting() {
    const r = savedRotation() ?? 0;
    document.querySelectorAll('[data-rotation]').forEach((b) => b.classList.toggle('active', Number(b.dataset.rotation) === r));
  }
  document.querySelectorAll('[data-rotation]').forEach((b) => b.addEventListener('click', () => {
    try { localStorage.setItem(ROT_KEY, b.dataset.rotation); } catch (_) {}
    drawRotationSetting();
    if (state.defn) draw();
  }));

  // ---------- State ----------
  const state = {
    project: null, list: null, types: null,
    id: null, detail: null, defn: null,
    runId: null, runStatus: null, runCache: new Map(),
    selected: null, canvas: null, timer: null,
  };

  function banner(id, text, kind) {
    const b = $(id);
    b.hidden = !text;
    if (text) { b.className = 'banner ' + (kind || 'warn'); b.textContent = text; }
  }

  async function loadTypes() {
    if (state.types) return state.types;
    const data = await getJSON('api/node-types');
    state.types = Object.fromEntries((data.node_types || []).map((t) => [t.type, t]));
    return state.types;
  }

  // ---------- List ----------
  async function loadList() {
    const project = SB.app && SB.app.project();
    state.project = project;
    try {
      const data = await getJSON('api/workflows?project=' + enc(project || ''));
      if (state.project !== project) return;
      state.list = data.workflows || [];
      banner('wfBanner', '');
      drawList();
    } catch (e) {
      banner('wfBanner', e.status === 503 ? "Workflows aren't running on this server yet. They arrive with the next deploy."
        : "Can't load workflows. Check Tailscale is on.", e.status === 503 ? 'warn' : 'bad');
      if (!state.list) $('wfCards').replaceChildren();
    }
  }
  function card(w) {
    const c = el('button', 'card project');
    c.type = 'button';
    c.setAttribute('aria-label', 'Open workflow ' + w.name);
    const mark = el('span', 'pmark wf-pmark');
    mark.appendChild(el('span', null, 'v' + (w.latest_version || 1)));
    c.appendChild(mark);
    const h = el('h3', null, w.name || w.id);
    if (w.last_execution) h.appendChild(statusTag(w.last_execution.status));
    c.appendChild(h);
    c.appendChild(el('span', 'chev', '\u203A'));
    if (w.description) c.appendChild(el('p', 'pabout', w.description));
    const meta = el('span', 'pmeta');
    if (w.jobs && w.jobs.length) meta.appendChild(el('span', 'tag ok', 'Runs the job now'));
    else if (w.replaces_job) meta.appendChild(el('span', 'tag', 'Not in use: the classic job runs'));
    if (w.last_execution) meta.appendChild(el('span', null, 'Last run ' + fmt(w.last_execution.started_at || w.last_execution.finished_at) + (w.last_execution.dry ? ' (dry run)' : '')));
    else meta.appendChild(el('span', null, 'Never run'));
    c.appendChild(meta);
    c.addEventListener('click', () => open(w.id));
    return c;
  }
  function drawList() {
    const items = (state.list || []).map(card);
    $('wfCards').replaceChildren(...items);
    if (!items.length) $('wfCards').appendChild(el('p', 'empty', 'This project has no workflows yet.'));
  }

  // ---------- One workflow ----------
  async function open(id, version) {
    state.id = id; state.version = version || null; state.runId = null; state.runStatus = null; state.selected = null;
    $('wfList').hidden = true; $('wfDetail').hidden = false;
    $('wfInsp').hidden = true;
    $('wfName').textContent = (state.list || []).find((w) => w.id === id)?.name || id;
    window.scrollTo(0, 0);
    await loadDetail(version);
  }
  function closeDetail() {
    state.id = null; state.version = null; state.detail = null; state.defn = null; state.selected = null;
    state.edit = false; state.dirty = false; state.draft = null;
    exitFull();
    $('wfDetail').hidden = true; $('wfList').hidden = false;
    loadList();
  }
  async function loadDetail(version) {
    const id = state.id;
    if (!id) return;
    if (version) state.version = version;
    version = state.version;
    try {
      const [, detail, runs] = await Promise.all([
        loadTypes(),
        getJSON('api/workflows/' + enc(id) + (version ? '?version=' + enc(version) : '')),
        getJSON('api/executions?workflow=' + enc(id) + '&limit=10'),
      ]);
      if (state.id !== id) return;
      state.detail = detail;
      state.defn = detail.definition;
      state.runs = runs.executions || [];
      banner('wfDetailBanner', '');
      draw();
    } catch (e) {
      banner('wfDetailBanner', e.status === 404 ? 'This workflow no longer exists.' : "Can't load this workflow. Check Tailscale is on.", 'bad');
    }
  }

  function draw() {
    const d = state.detail, defn = state.edit ? state.draft : state.defn;
    $('wfName').textContent = defn.name || defn.id;
    $('wfAbout').textContent = defn.description || '';
    const tags = $('wfTags');
    tags.replaceChildren(el('span', 'tag', 'Version ' + state.defn.version),
      state.edit ? el('span', 'tag warn', state.dirty ? 'Editing: not saved yet' : 'Editing') : el('span', 'tag p', 'View'));
    if (d.runs_job) tags.appendChild(el('span', 'tag ok', 'Runs the ' + d.runs_job.replace(/_/g, ' ') + ' job now'));
    else if (defn.replaces_job) tags.appendChild(el('span', 'tag', 'Not in use: the classic ' + defn.replaces_job.replace(/_/g, ' ') + ' job runs'));
    if (!state.edit) banner('wfProblems', (d.problems || []).length ? "Can't run as it is: " + d.problems.join(' ') : '', 'warn');

    // Versions picker, only when there is more than one.
    const vs = d.versions || [];
    const sel = $('wfVersion');
    sel.hidden = vs.length < 2 || state.edit;
    if (vs.length > 1) {
      sel.replaceChildren(...vs.map((v) => { const o = el('option', null, 'Version ' + v.version); o.value = v.version; return o; }));
      sel.value = String(defn.version);
    }

    // Which run colours the canvas: the newest, unless one was picked below.
    const run = state.edit ? null : state.runId ? (state.runs || []).find((r) => r.id === state.runId) : d.last_execution;
    state.run = run || null;
    drawCanvas();
    $('wfRunNote').textContent = state.edit
      ? 'Edit Mode: drag a node to move it, tap it to change it. Nothing is kept until you save.'
      : run ? 'Showing the run from ' + fmt(run.started_at) + (run.dry ? ' (dry run)' : '') + '. Greyed nodes were not reached.'
        : 'No runs yet. Colours show what each node is.';
    drawEditBar();
    drawRuns();
    if (state.selected && !state.edit) select(state.selected, true);
  }

  function rotationOf(defn) { return savedRotation() ?? SB.graph.normRotation(defn.layout && defn.layout.orientation); }
  function drawCanvas() {
    const defn = state.edit ? state.draft : state.defn;
    const nodeStatus = state.edit ? {} : state.runId ? state.runStatus || {} : state.detail.node_status || {};
    const rotation = rotationOf(defn);
    const lay = SB.graph.layout(defn, rotation, state.types);
    state.lay = lay;
    if (!state.canvas) {
      state.canvas = SB.canvas.create($('wfHost'), {
        onSelect: select,
        canDrag: () => state.edit,
        onDrag: (id, x, y, done) => {
          SB.editor.move(state.draft, id, SB.graph.cellAt(x, y, rotationOf(state.draft)));
          changed(!done);
        },
      });
    }
    const key = defn.id + ':' + state.defn.version;
    const rotated = state.lastRotation !== rotation || state.lastId !== key;
    state.canvas.render(lay, nodeStatus, !!state.run);
    if (rotated) { state.lastRotation = rotation; state.lastId = key; requestAnimationFrame(state.canvas.fit); }
    state.canvas.selected(state.selected);
  }

  // ---------- Edit Mode ----------
  function changed(canvasOnly) {
    state.dirty = true;
    drawCanvas();
    if (!canvasOnly) draw();
    else drawEditBar();
  }
  function drawEditBar() {
    const editing = state.edit;
    $('wfEditBar').hidden = !editing;
    $('wfEdit').hidden = editing;
    $('wfEdit').disabled = !state.defn;
    $('wfModeLabel').textContent = editing ? 'EDIT' : 'VIEW';
    $('wfStage').classList.toggle('editing', editing);
    if (!editing) return;
    $('wfSave').textContent = 'Save as version ' + (state.defn.version + 1);
    $('wfSave').disabled = !state.dirty || state.saving;
    $('wfDiscard').textContent = state.dirty ? 'Discard changes' : 'Stop editing';
  }
  function latestVersion() { return Math.max(...(state.detail.versions || []).map((v) => v.version), state.defn.version); }
  function startEdit() {
    if (!state.defn) return;
    // Only the newest version can be edited, so a save can't quietly undo a later change.
    if (state.defn.version !== latestVersion()) {
      saveMsg('This is version ' + state.defn.version + '. Pick version ' + latestVersion() + ' (the newest) to edit it.', 'warn');
      return;
    }
    state.edit = true; state.dirty = false; state.saving = false;
    state.draft = SB.editor.clone(state.defn);
    state.runId = null; state.runStatus = null; state.selected = null;
    $('wfInsp').hidden = true;
    saveMsg('');
    draw();
  }
  function stopEdit() {
    state.edit = false; state.dirty = false; state.draft = null; state.selected = null;
    $('wfInsp').hidden = true;
    saveMsg('');
    draw();
  }
  function saveMsg(text, kind, problems) {
    const b = $('wfSaveMsg');
    b.hidden = !text;
    b.className = 'banner wf-savemsg ' + (kind || '');
    b.replaceChildren();
    if (!text) return;
    b.appendChild(el('div', null, text));
    if (problems && problems.length) {
      const ul = el('ul', 'wf-problems');
      problems.forEach((p) => ul.appendChild(el('li', null, p)));
      b.appendChild(ul);
    }
  }
  async function save() {
    if (!state.edit || !state.dirty || state.saving) return;
    state.saving = true; drawEditBar();
    saveMsg('Saving…');
    try {
      const res = await fetch('api/workflows/' + enc(state.id) + '/versions', {
        method: 'POST', cache: 'no-store', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify({ base_version: state.defn.version, definition: state.draft }),
      });
      let data = {};
      try { data = await res.json(); } catch (_) {}
      if (res.ok) {
        state.edit = false; state.dirty = false; state.draft = null; state.selected = null;
        $('wfInsp').hidden = true;
        state.version = null;
        await loadDetail();
        saveMsg('Saved as version ' + data.version + '.' + (data.runs_jobs && data.runs_jobs.length
          ? ' It runs ' + data.runs_jobs.join(', ').replace(/_/g, ' ') + ', so the next run uses it.'
          : ' Nothing was switched on.'), 'ok');
        return;
      }
      if (res.status === 403 || res.status === 405) saveMsg("Saving isn't switched on on the server yet. Your changes are still here.", 'warn');
      else saveMsg(data.error || 'Not saved (HTTP ' + res.status + ').', res.status === 409 ? 'warn' : 'bad', data.problems);
    } catch (_) {
      saveMsg("Can't reach your server. Is Tailscale on? Your changes are still here.", 'bad');
    } finally {
      state.saving = false; drawEditBar();
    }
  }
  function openPalette() {
    const box = $('wfInsp');
    SB.editor.palette(box, {
      types: state.types,
      close: () => { box.hidden = true; },
      add: (type, label) => {
        const id = SB.editor.addNode(state.draft, type, label, state.selected);
        state.selected = id;
        changed();
        select(id);
      },
    });
    box.hidden = false; box.scrollTop = 0;
  }
  $('wfSaveMsg').addEventListener('click', () => { $('wfSaveMsg').hidden = true; });
  $('wfEdit').addEventListener('click', startEdit);
  $('wfDiscard').addEventListener('click', stopEdit);
  $('wfSave').addEventListener('click', save);
  $('wfAdd').addEventListener('click', openPalette);

  function drawRuns() {
    const items = (state.runs || []).map((r) => {
      const li = el('li', 'wf-run' + ((state.runId || (state.detail.last_execution || {}).id) === r.id ? ' active' : ''));
      li.tabIndex = 0;
      li.setAttribute('role', 'button');
      const left = el('span', 'wf-run-main');
      left.appendChild(statusTag(r.status));
      if (r.dry) left.appendChild(el('span', 'tag p', 'Dry run'));
      const summary = ((r.result || {}).summary || '').replace(/^dry run: /, '');
      left.appendChild(el('span', 'small', summary || r.trigger || ''));
      li.appendChild(left);
      li.appendChild(el('span', 'muted small', fmt(r.started_at)));
      if (r.error) li.appendChild(el('span', 'wf-run-err small', r.error));
      const pickRun = () => showRun(r.id);
      li.addEventListener('click', pickRun);
      li.addEventListener('keydown', (e) => { if (e.key === 'Enter') pickRun(); });
      return li;
    });
    $('wfRuns').replaceChildren(...items);
    if (!items.length) $('wfRuns').appendChild(el('li', 'muted', 'No runs in the last 30 days.'));
  }

  async function runDetail(id) {
    if (state.runCache.has(id)) return state.runCache.get(id);
    const run = await getJSON('api/executions/' + enc(id));
    if (['COMPLETED', 'FAILED', 'CANCELLED'].includes(run.status)) state.runCache.set(id, run);
    return run;
  }
  async function showRun(id) {
    const latest = (state.detail.last_execution || {}).id;
    if (id === latest) { state.runId = null; state.runStatus = null; draw(); return; }
    try {
      const run = await runDetail(id);
      const ns = {};
      (run.nodes || []).forEach((n) => { ns[n.node_id] = { status: n.status, duration_ms: n.duration_ms, finished_at: n.finished_at, error: n.error }; });
      state.runId = id; state.runStatus = ns;
      draw();
    } catch (_) { banner('wfDetailBanner', "Couldn't load that run.", 'bad'); }
  }

  function select(id, keep) {
    state.selected = id;
    const box = $('wfInsp');
    if (state.edit) {
      if (!id || !state.draft.nodes.some((n) => n.id === id)) { box.hidden = true; return; }
      SB.editor.panel(box, {
        draft: state.draft, nodeId: id, types: state.types,
        changed: () => changed(),
        close: () => { state.selected = null; state.canvas.selected(null); box.hidden = true; },
      });
      box.hidden = false;
      if (!keep) box.scrollTop = 0;
      return;
    }
    const node = id && state.lay && state.lay.nodes.find((n) => n.id === id);
    if (!node) { box.hidden = true; return; }
    const ns = state.runId ? state.runStatus || {} : state.detail.node_status || {};
    const run = state.run;
    SB.inspector.render(box, {
      node, status: ns[id], execution: run,
      loadRun: run ? () => runDetail(run.id) : null,
      close: () => { state.selected = null; state.canvas.selected(null); box.hidden = true; },
    });
    box.hidden = false;
    if (!keep) box.scrollTop = 0;
  }

  // ---------- Toolbar: zoom, fit, fullscreen ----------
  function exitFull() { document.body.classList.remove('wf-fullscreen'); $('wfStage').classList.remove('full'); $('wfFull').textContent = 'Full screen'; if (state.canvas) requestAnimationFrame(state.canvas.fit); }
  $('wfZoomIn').addEventListener('click', () => state.canvas && state.canvas.zoom(1.25));
  $('wfZoomOut').addEventListener('click', () => state.canvas && state.canvas.zoom(0.8));
  $('wfFit').addEventListener('click', () => state.canvas && state.canvas.fit());
  $('wfFull').addEventListener('click', () => {
    const on = !$('wfStage').classList.contains('full');
    if (!on) return exitFull();
    $('wfStage').classList.add('full'); document.body.classList.add('wf-fullscreen');
    $('wfFull').textContent = 'Exit full screen';
    if (state.canvas) requestAnimationFrame(state.canvas.fit);
  });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && $('wfStage').classList.contains('full')) exitFull(); });
  $('wfBack').addEventListener('click', () => {
    if (state.edit && state.dirty) { saveMsg('You have changes that aren’t saved. Save them, or tap Discard changes first.', 'warn'); return; }
    if (state.edit) stopEdit();
    closeDetail();
  });
  $('wfVersion').addEventListener('change', (e) => { state.runId = null; state.runStatus = null; loadDetail(e.target.value); });

  // ---------- Screen life cycle ----------
  function visible() { return $('screen-workflows').classList.contains('active') && !(SB.app && SB.app.locked()); }
  function tick() {
    if (!visible() || document.hidden) return;
    if (state.id) { if (!state.runId && !state.edit) loadDetail(); }
    else loadList();
  }
  document.addEventListener('sb:screen', (e) => {
    clearInterval(state.timer);
    if (e.detail.name !== 'workflows') { exitFull(); return; }
    const project = SB.app && SB.app.project();
    if (project !== state.project) { state.list = null; if (state.id) closeDetail(); }
    if (!state.id) loadList(); else if (!state.edit) loadDetail();
    state.timer = setInterval(tick, 15000);
  });
  document.addEventListener('sb:lock', () => { exitFull(); clearInterval(state.timer); });
  drawRotationSetting();
})();
