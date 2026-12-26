// Switch Board app. Its own address: https://<tailnet host>:8444/ (served by AI-TOS's Caddy over Tailscale),
// so it installs and opens as a separate app. Its PIN is kept on this device, like the AI-TOS app's.
(() => {
  const APP_VERSION = '8';
  const LOCK_AFTER_MS = 5 * 60 * 1000;
  const $ = (id) => document.getElementById(id);
  const ls = {
    get(k) { try { return localStorage.getItem(k); } catch (_) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (_) {} },
    del(k) { try { localStorage.removeItem(k); } catch (_) {} },
  };
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

  // ---------- Screens ----------
  // After every unlock you first pick a project; until then only the project list (and Settings) can show.
  const SCREENS = ['projects', 'jobs', 'workflows', 'activity', 'settings'];
  let status = null, timer = null;
  const FALLBACK_PROJECTS = [{ id: 'ai-tos', name: 'AI-TOS', about: '' }];
  let project = null;
  const projects = () => (status && Array.isArray(status.projects) && status.projects.length) ? status.projects : FALLBACK_PROJECTS;
  const projectOf = (job) => job.project || 'ai-tos';
  const current = () => projects().find((p) => p.id === project) || null;
  function show() {
    let name = location.hash.slice(1);
    if (!SCREENS.includes(name)) name = 'projects';
    if (!project && (name === 'jobs' || name === 'workflows' || name === 'activity')) name = 'projects';
    SCREENS.forEach((s) => $('screen-' + s).classList.toggle('active', s === name));
    document.querySelectorAll('.tab').forEach((a) => a.classList.toggle('active', a.dataset.screen === name));
    document.body.classList.toggle('picking', name === 'projects');
    document.body.classList.toggle('inproject', !!project);
    $('projectName').textContent = current() ? current().name : '';
    window.scrollTo(0, 0);
    if (!locked()) document.dispatchEvent(new CustomEvent('sb:screen', { detail: { name } }));
  }
  function pick(id) {
    project = id;
    if (status) draw();
    if (location.hash === '#jobs') show(); else location.hash = '#jobs';
  }
  function toProjects() {
    project = null;
    if (location.hash === '#projects') show(); else location.hash = '#projects';
  }
  $('backBtn').addEventListener('click', toProjects);
  // Shared with the workflow canvas modules (app/workflows/*.js), which load after this file.
  window.SB = window.SB || {};
  window.SB.app = { project: () => project, locked: () => locked() };
  window.addEventListener('hashchange', show);
  show();

  // ---------- Light / dark (same 'theme' setting as AI-TOS) ----------
  function applyTheme(t) {
    if (t === 'dark') document.documentElement.dataset.theme = 'dark'; else delete document.documentElement.dataset.theme;
    $('themeColor').setAttribute('content', t === 'dark' ? '#080C14' : '#FFFFFF');
    document.querySelectorAll('[data-theme-choice]').forEach((b) => b.classList.toggle('active', b.dataset.themeChoice === t));
  }
  document.querySelectorAll('[data-theme-choice]').forEach((b) => b.addEventListener('click', () => {
    ls.set('theme', b.dataset.themeChoice); applyTheme(b.dataset.themeChoice);
  }));
  applyTheme(ls.get('theme') === 'dark' ? 'dark' : 'light');
  window.addEventListener('storage', (e) => { if (e.key === 'theme') applyTheme(e.newValue === 'dark' ? 'dark' : 'light'); });

  // ---------- Talking to the server ----------
  async function getStatus() {
    const res = await fetch('api/status', { cache: 'no-store', credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    return res.json();
  }
  async function refresh() {
    if (locked() || gated()) return;
    try {
      status = await getStatus();
      setPill(true);
      draw();
    } catch (_) {
      setPill(false);
      ['jobsBanner', 'projectsBanner'].forEach((id) => {
        const b = $(id);
        b.hidden = false; b.className = 'banner bad';
        b.textContent = "Can't reach Switch Board on your server. Check Tailscale is on, then tap Refresh now in Settings.";
      });
    }
  }
  function setPill(ok) {
    $('statusDot').className = 'dot ' + (ok ? 'live' : 'bad');
    $('statusText').textContent = ok ? 'LIVE' : 'OFFLINE';
  }
  function startPolling() { clearInterval(timer); timer = setInterval(() => { if (!document.hidden) refresh(); }, 15000); refresh(); }

  // ---------- Drawing ----------
  const fmtTime = (iso) => {
    if (!iso) return '';
    const d = new Date(iso);
    if (isNaN(d)) return '';
    return d.toLocaleString(undefined, { weekday: 'short', hour: 'numeric', minute: '2-digit', timeZone: 'Australia/Perth' });
  };
  window.SB.fmtTime = fmtTime;
  const fmtDay = (iso) => {
    const d = new Date(iso);
    if (isNaN(d)) return '';
    return d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', timeZone: 'Australia/Perth' });
  };
  function jobCard(job) {
    const card = el('article', 'card job');
    const h = el('h3', null, job.title);
    if (job.name === 'paper_trading' || job.name === 'price_guard_drill') h.appendChild(el('span', 'tag p', 'P'));
    if (job.last_status === 'failed') h.appendChild(el('span', 'tag bad', 'Last run failed'));
    else if (job.last_status === 'ok') h.appendChild(el('span', 'tag ok', 'OK'));
    card.appendChild(h);

    const sw = el('button', 'sw');
    sw.type = 'button';
    sw.setAttribute('role', 'switch');
    sw.setAttribute('aria-checked', job.on ? 'true' : 'false');
    sw.setAttribute('aria-label', (job.on ? 'Switch off ' : 'Switch on ') + job.title);
    sw.disabled = !job.switchable || !status.can_switch;
    sw.addEventListener('click', () => ask(job));
    card.appendChild(sw);

    card.appendChild(el('p', 'about', job.about));
    const meta = el('div', 'meta');
    meta.appendChild(el('span', null, job.schedule));
    if (job.on && job.next_run) meta.appendChild(el('span', null, '· next ' + fmtTime(job.next_run)));
    if (job.last_run_at) meta.appendChild(el('span', null, '· last ' + fmtTime(job.last_run_at)));
    if (job.failures_today) meta.appendChild(el('span', 'tag warn', job.failures_today + ' failed today'));
    if (!job.switchable && job.why_not) meta.appendChild(el('span', null, '· ' + job.why_not));
    card.appendChild(meta);
    return card;
  }
  function fill(box, items, emptyText) {
    box.replaceChildren(...items);
    if (!items.length) box.appendChild(el('p', 'empty', emptyText));
  }
  function projectCard(p) {
    const card = el('button', 'card project');
    card.type = 'button';
    card.setAttribute('aria-label', 'Open ' + p.name);
    card.appendChild(el('span', 'pmark', p.name.replace(/[^A-Za-z0-9]/g, '').slice(0, 2).toUpperCase()));
    const h = el('h3', null, p.name);
    if (p.last_failed && p.last_failed.length) h.appendChild(el('span', 'tag bad', 'Last run failed'));
    card.appendChild(h);
    card.appendChild(el('span', 'chev', '\u203A'));
    if (p.about) card.appendChild(el('p', 'pabout', p.about));
    const meta = el('span', 'pmeta');
    if (p.jobs) meta.appendChild(el('span', p.on ? 'tag ok' : 'tag', p.on + ' of ' + p.jobs + ' jobs on'));
    else if (p.jobs === 0) meta.appendChild(el('span', 'tag', 'No jobs yet'));
    if (p.failures_today) meta.appendChild(el('span', 'tag warn', p.failures_today + ' failed today'));
    if (p.private) meta.appendChild(el('span', 'tag', 'Private'));
    if (p.pushed_at) meta.appendChild(el('span', null, 'Updated ' + fmtDay(p.pushed_at)));
    if (meta.childNodes.length) card.appendChild(meta);
    card.addEventListener('click', () => pick(p.id));
    return card;
  }
  function draw() {
    const pb = $('projectsBanner');
    pb.hidden = !status.repos_error;
    if (status.repos_error) { pb.className = 'banner warn'; pb.textContent = "Couldn't load your GitHub repos right now (" + status.repos_error + '), so only projects with jobs are listed. It tries again in a few minutes.'; }
    fill($('projectList'), projects().map(projectCard), 'No projects yet.');
    if (project && !current()) { toProjects(); return; }
    $('projectName').textContent = current() ? current().name : '';
    $('jobsSub').textContent = 'Switch ' + (current() ? current().name : 'this project') + "'s jobs on or off. Paper (P) only: nothing here can trade real money (L).";
    const jobs = (status.jobs || []).filter((j) => projectOf(j) === project);
    const cur = current();
    const link = $('repoLink');
    link.hidden = !(cur && cur.url && /^https:\/\/github\.com\//.test(cur.url));
    if (!link.hidden) { link.href = cur.url; link.textContent = cur.url.replace('https://', '') + ' \u2197'; }
    $('noJobs').hidden = jobs.length > 0;
    if (!jobs.length) $('jobsSub').textContent = (cur ? cur.name : 'This project') + (cur && cur.about ? ': ' + cur.about : '');
    $('jobLists').hidden = jobs.length === 0;
    const mine = new Set(jobs.map((j) => j.name));
    fill($('jobsOn'), jobs.filter((j) => j.switchable && j.on).map(jobCard), 'Nothing is switched on.');
    fill($('jobsOff'), jobs.filter((j) => j.switchable && !j.on).map(jobCard), 'Everything is on.');
    fill($('jobsNot'), jobs.filter((j) => !j.switchable).map(jobCard), 'None.');
    const b = $('jobsBanner');
    if (!status.can_switch) {
      b.hidden = false; b.className = 'banner warn';
      b.textContent = "Switching from the app isn't set up on the server yet (runbook step P2). You can still see every job.";
    } else if (!status.discord || !status.discord.main) {
      b.hidden = false; b.className = 'banner warn';
      b.textContent = "Discord isn't set up on the server, so jobs that post there can't be switched on.";
    } else b.hidden = true;

    const log = (status.switch_log || []).filter((c) => mine.has(c.job)).map((c) => {
      const li = el('li');
      const job = jobs.find((j) => j.name === c.job);
      li.appendChild(el('span', null, (job ? job.title : c.job) + ' switched ' + (c.on ? 'ON' : 'OFF')));
      li.appendChild(el('span', 'muted small', fmtTime(c.at)));
      return li;
    });
    fill($('switchLog'), log, 'No switches changed in the app yet.');
    const fails = (status.recent_failures || []).filter((f) => mine.has(f.job)).map((f) => {
      const li = el('li'); li.style.flexDirection = 'column'; li.style.gap = '2px';
      const job = jobs.find((j) => j.name === f.job);
      const top = el('div', 'row between');
      top.appendChild(el('strong', null, job ? job.title : f.job));
      top.appendChild(el('span', 'muted small', fmtTime(f.at)));
      li.appendChild(top);
      li.appendChild(el('span', 'muted small', f.step + ': ' + f.message));
      return li;
    });
    fill($('failList'), fails, 'No failures in the last 30 days.');

    const srv = [
      ['Discord', status.discord && status.discord.main ? 'Set up' : 'Not set up'],
      ['Agents Discord', status.discord && status.discord.agents ? 'Set up' : 'Not set up'],
      ['Email', status.email ? 'Set up' : 'Not set up'],
      ['OpenAI (auditor)', status.openai ? 'Set up' : 'Not set up'],
      ['Runner started', fmtTime(status.started_at)],
    ].map(([k, v]) => { const li = el('li'); li.appendChild(el('span', null, k)); li.appendChild(el('span', 'muted', v)); return li; });
    $('serverList').replaceChildren(...srv);
  }
  $('refreshBtn').addEventListener('click', refresh);

  // ---------- Switching (asks first, every time) ----------
  let pending = null;
  function ask(job) {
    pending = job;
    const on = !job.on;
    $('sheetTitle').textContent = (on ? 'Switch on ' : 'Switch off ') + job.title + '?';
    let text = on
      ? 'It starts on its next scheduled time (' + job.schedule + '). If the same workflow is still on in n8n, switch it off there first or it runs twice.'
      : 'It stops straight away and stays off until you switch it on again.';
    if (job.name === 'error_catcher' && !on) text += ' Job failures will no longer be reported to you.';
    if (job.name === 'paper_trading') text += ' Paper (P) only: no real money.';
    text += ' Discord and AI-TOS get a note of the change.';
    $('sheetText').textContent = text;
    $('sheetErr').textContent = '';
    $('sheetYes').textContent = on ? 'Switch on' : 'Switch off';
    $('sheetYes').className = 'btn ' + (on ? 'primary' : 'danger');
    $('sheetYes').disabled = false;
    $('sheet').hidden = false;
  }
  function closeSheet() { $('sheet').hidden = true; pending = null; }
  $('sheetNo').addEventListener('click', closeSheet);
  $('sheet').addEventListener('click', (e) => { if (e.target === $('sheet')) closeSheet(); });
  $('sheetYes').addEventListener('click', async () => {
    if (!pending || locked()) return;
    const job = pending;
    $('sheetYes').disabled = true;
    try {
      const res = await fetch('api/switches', {
        method: 'POST', cache: 'no-store', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify({ job: job.name, on: !job.on }),
      });
      let data = {};
      try { data = await res.json(); } catch (_) {}
      if (!res.ok) { $('sheetErr').textContent = data.error || ('Not switched (HTTP ' + res.status + ').'); $('sheetYes').disabled = false; return; }
      closeSheet();
      refresh();
    } catch (_) {
      $('sheetErr').textContent = "Can't reach your server. Is Tailscale on?";
      $('sheetYes').disabled = false;
    }
  });

  // ---------- 4-digit PIN lock (same lock as the AI-TOS app) ----------
  // Stored on this device as a salted PBKDF2 hash. Forgot PIN uses AI-TOS's emailed code.
  const PIN_KEY = 'pin';
  const dots = $('pinDots').children, msg = $('lockMsg');
  let mode = 'unlock';
  let entry = '', firstPin = '', busy = false, hiddenAt = 0;
  const toHex = (buf) => Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, '0')).join('');
  const fromHex = (h) => new Uint8Array(h.match(/../g).map((x) => parseInt(x, 16)));
  async function hashPin(pin, saltHex, iter) {
    const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(pin), 'PBKDF2', false, ['deriveBits']);
    const bits = await crypto.subtle.deriveBits({ name: 'PBKDF2', salt: fromHex(saltHex), iterations: iter, hash: 'SHA-256' }, key, 256);
    return toHex(bits);
  }
  function stored() { try { return JSON.parse(ls.get(PIN_KEY) || 'null'); } catch (_) { return null; } }
  function locked() { return document.body.classList.contains('locked'); }
  function setMode(m) {
    mode = m; entry = ''; drawDots();
    $('lockTitle').textContent = { set: 'Choose a 4-digit PIN', confirm: 'Enter it again', unlock: 'Unlock Switch Board', change: 'Enter your current PIN' }[m];
    $('lockNote').textContent = m === 'set' ? 'You will use this PIN to open Switch Board on this device. You can use the same digits as AI-TOS.' : '';
    $('forgotBtn').hidden = m !== 'unlock';
    closeReset();
    $('lockCancel').hidden = !(m === 'change' || (m === 'set' && stored()));
    msg.className = 'lock-msg'; msg.textContent = '';
  }
  function lock(m) {
    closeSheet();
    document.dispatchEvent(new CustomEvent('sb:lock'));
    document.body.classList.add('locked');
    setMode(m || (stored() ? 'unlock' : 'set'));
  }
  function unlock(keepPlace) {
    document.body.classList.remove('locked');
    entry = ''; firstPin = '';
    if (!keepPlace) toProjects();          // every sign-in starts at the project picker
    else show();
    lastActive = Date.now();
    startPolling();
  }
  function drawDots() { for (let i = 0; i < 4; i++) dots[i].classList.toggle('on', i < entry.length); }
  function fail(text) {
    msg.className = 'lock-msg err'; msg.textContent = text;
    $('pinDots').classList.remove('shake'); void $('pinDots').offsetWidth; $('pinDots').classList.add('shake');
    entry = ''; drawDots();
  }
  // Slow down guessing: after 5 wrong tries, wait 30 s, doubling each time (shared with AI-TOS).
  function waitLeft() { return Math.max(0, Number(ls.get('pin-wait-until') || 0) - Date.now()); }
  function wrongTry() {
    const n = Number(ls.get('pin-fails') || 0) + 1;
    ls.set('pin-fails', String(n));
    if (n >= 5) ls.set('pin-wait-until', String(Date.now() + 30000 * Math.pow(2, n - 5)));
    return n;
  }
  async function submit() {
    busy = true;
    try {
      if (mode === 'set') {
        firstPin = entry; setMode('confirm');
      } else if (mode === 'confirm') {
        if (entry !== firstPin) { firstPin = ''; setMode('set'); fail("Those didn't match. Try again."); return; }
        const salt = toHex(crypto.getRandomValues(new Uint8Array(16)));
        const iter = 150000;
        ls.set(PIN_KEY, JSON.stringify({ v: 1, salt, iter, hash: await hashPin(entry, salt, iter) }));
        ls.del('pin-fails'); ls.del('pin-wait-until');
        unlock();
      } else {
        const wait = waitLeft();
        if (wait) { fail('Too many tries. Wait ' + Math.ceil(wait / 1000) + ' s.'); return; }
        const s = stored();
        const ok = s && (await hashPin(entry, s.salt, s.iter)) === s.hash;
        if (!ok) { const n = wrongTry(); fail(n >= 5 ? 'Wrong PIN. Locked for a while.' : 'Wrong PIN.'); return; }
        ls.del('pin-fails'); ls.del('pin-wait-until');
        if (mode === 'change') setMode('set'); else unlock();
      }
    } finally { busy = false; }
  }
  function press(k) {
    if (busy || !locked()) return;
    if (k === 'del') { entry = entry.slice(0, -1); drawDots(); return; }
    if (!/^[0-9]$/.test(k) || entry.length >= 4) return;
    entry += k; drawDots();
    if (entry.length === 4) setTimeout(submit, 120);
  }
  $('keypad').addEventListener('click', (e) => { const b = e.target.closest('button[data-key]'); if (b) press(b.dataset.key); });
  document.addEventListener('keydown', (e) => {
    if (!locked() || document.body.classList.contains('resetting')) return;
    if (/^[0-9]$/.test(e.key)) press(e.key);
    else if (e.key === 'Backspace') press('del');
  });

  // Forgot PIN: the same flow as AI-TOS (it emails a 6-digit code through the AI-TOS server).
  const OWNER_EMAIL_SHA256 = '4db5dd48ce839f14dc003c4ddf72c462119fe66890884a6ed3153306b6c60bf1';
  let emailOk = false, codeSent = false;
  async function sha256Hex(text) { return toHex(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))); }
  function resetMsg(text, bad) { $('resetMsg').className = 'lock-msg' + (bad ? ' err' : ''); $('resetMsg').textContent = text || ''; }
  function drawReset() {
    $('codeStep').hidden = !codeSent;
    $('resetEmail').disabled = codeSent;
    $('resetGo').textContent = codeSent ? 'Reset PIN' : 'Email me a code';
    $('resetGo').disabled = codeSent ? !/^[0-9]{6}$/.test($('resetCode').value) : !emailOk;
  }
  function closeReset() {
    document.body.classList.remove('resetting');
    $('resetPanel').hidden = true;
    $('resetEmail').value = ''; $('resetCode').value = '';
    codeSent = false; resetMsg('');
    checkEmail();
  }
  async function checkEmail() {
    const typed = $('resetEmail').value.trim().toLowerCase();
    const ok = !!typed && !!(window.crypto && crypto.subtle) && (await sha256Hex(typed)) === OWNER_EMAIL_SHA256;
    if (typed !== $('resetEmail').value.trim().toLowerCase()) return;
    emailOk = ok;
    $('resetEmail').classList.toggle('match', emailOk);
    $('resetOk').textContent = emailOk ? '✓ That\'s your email' : '';
    drawReset();
  }
  async function aitosPost(path, body) {
    // AI-TOS's forgot-PIN route (Caddy passes only these two requests on).
    const res = await fetch('/api/v1/' + path, {
      method: 'POST', cache: 'no-store', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: JSON.stringify(body),
    });
    let data = {};
    try { data = await res.json(); } catch (_) {}
    return { ok: res.ok, data };
  }
  $('forgotBtn').addEventListener('click', () => {
    document.body.classList.add('resetting');
    $('resetPanel').hidden = false;
    msg.className = 'lock-msg'; msg.textContent = '';
    $('resetEmail').focus();
  });
  $('resetEmail').addEventListener('input', checkEmail);
  $('resetCode').addEventListener('input', () => { $('resetCode').value = $('resetCode').value.replace(/\D/g, '').slice(0, 6); drawReset(); });
  [$('resetEmail'), $('resetCode')].forEach((i) => i.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !$('resetGo').disabled) $('resetGo').click(); }));
  $('resetCancel').addEventListener('click', closeReset);
  $('resetGo').addEventListener('click', async () => {
    $('resetGo').disabled = true;
    try {
      if (!codeSent) {
        if (!emailOk) return;
        resetMsg('Sending…');
        const r = await aitosPost('pin-reset/request', { email: $('resetEmail').value.trim() });
        if (!r.ok) return resetMsg(r.data.error || "Couldn't send a code. Is Tailscale on?", true);
        codeSent = true;
        resetMsg('Code sent. Check your email (it can take a minute).');
        drawReset();
        $('resetCode').focus();
      } else {
        const r = await aitosPost('pin-reset/verify', { code: $('resetCode').value });
        if (!r.ok) { $('resetCode').value = ''; return resetMsg(r.data.error || "Couldn't check the code. Is Tailscale on?", true); }
        ls.del(PIN_KEY); ls.del('pin-fails'); ls.del('pin-wait-until');
        setMode('set');
        msg.className = 'lock-msg'; msg.textContent = 'Code accepted. Choose a new PIN.';
      }
    } catch (_) {
      resetMsg("Can't reach your server. Is Tailscale on?", true);
    } finally {
      drawReset();
    }
  });
  $('lockCancel').addEventListener('click', () => { if (stored()) unlock(true); });
  $('changePinBtn').addEventListener('click', () => lock('change'));
  $('lockNowBtn').addEventListener('click', () => lock('unlock'));

  // Lock again after 5 minutes away or idle (same as AI-TOS).
  let lastActive = Date.now();
  ['pointerdown', 'keydown', 'scroll'].forEach((ev) => document.addEventListener(ev, () => { lastActive = Date.now(); }, { passive: true }));
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { hiddenAt = Date.now(); return; }
    if (!locked() && hiddenAt && Date.now() - hiddenAt > LOCK_AFTER_MS) lock('unlock');
    else if (!locked()) refresh();
  });
  setInterval(() => { if (!locked() && Date.now() - lastActive > LOCK_AFTER_MS) lock('unlock'); }, 15000);

  if (!window.crypto || !crypto.subtle) {
    lock('unlock');
    $('keypad').querySelectorAll('button').forEach((b) => { b.disabled = true; });
    fail('Open the app from its https:// Tailscale address.');
  } else {
    lock();
  }

  // ---------- Download gate: in a browser tab, only the Download button. It opens once installed. ----------
  let installPrompt = null;
  const installed = () => matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  const isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  function gated() { return document.body.classList.contains('gated'); }
  // The Download button always shows. Where Chrome offers one-press install it installs straight away;
  // otherwise it shows the two steps for this phone.
  function steps() {
    return isIOS
      ? 'On iPhone: tap Share (the square with the arrow), then \u201cAdd to Home Screen\u201d.'
      : 'In Chrome: tap \u22ee (top right), then \u201cInstall app\u201d or \u201cAdd to Home screen\u201d.';
  }
  function drawGate(justInstalled) {
    const on = !installed();
    document.body.classList.toggle('gated', on);
    $('gate').hidden = !on;
    if (!on) return;
    $('gateBtn').hidden = !!justInstalled;
    $('gateMsg').textContent = justInstalled ? 'Downloaded. Open Switch Board from your home screen or apps.' : 'Download the app to use it.';
    if (justInstalled) $('gateSteps').textContent = '';
  }
  window.addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); installPrompt = e; drawGate(); });
  window.addEventListener('appinstalled', () => { installPrompt = null; drawGate(true); });
  $('gateBtn').addEventListener('click', async () => {
    if (!installPrompt) { $('gateSteps').textContent = steps(); return; }
    installPrompt.prompt();
    let accepted = false;
    try { accepted = (await installPrompt.userChoice).outcome === 'accepted'; } catch (_) {}
    installPrompt = null;
    drawGate(accepted);
    if (!accepted) $('gateSteps').textContent = '';
  });
  matchMedia('(display-mode: standalone)').addEventListener?.('change', () => { drawGate(); if (!gated()) refresh(); });
  drawGate();

  // ---------- Auto-update (checks every 5 s and on focus) ----------
  $('aboutVersion').textContent = 'Version ' + APP_VERSION;
  const tried = { get: () => { try { return sessionStorage.getItem('sb-update-tried'); } catch (_) { return null; } },
                  set: (v) => { try { sessionStorage.setItem('sb-update-tried', v); } catch (_) {} } };
  async function checkVersion() {
    try {
      const res = await fetch('version.json?t=' + Date.now(), { cache: 'no-store' });
      if (!res.ok) return;
      const v = String((await res.json()).version || '');
      if (!v || v === APP_VERSION || tried.get() === v) return;
      tried.set(v);
      const reg = await navigator.serviceWorker?.getRegistration();
      if (reg) await reg.update().catch(() => {});
      if (window.caches) { const keys = await caches.keys(); await Promise.all(keys.filter((k) => k.startsWith('switchboard-')).map((k) => caches.delete(k))); }
      location.reload();
    } catch (_) {}
  }
  setInterval(() => { if (!document.hidden) checkVersion(); }, 5000);
  window.addEventListener('focus', checkVersion);
  checkVersion();

  if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => { navigator.serviceWorker.register('sw.js', { scope: './' }).catch(() => {}); });
  }
})();
