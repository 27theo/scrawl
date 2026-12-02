// Shared helpers for scrawl userscripts. Served by the service at http://127.0.0.1:8765/lib/common.js
// and pulled in with @require. Site scripts must @grant GM_xmlhttpRequest, GM_getValue, GM_setValue,
// GM_registerMenuCommand and @connect 127.0.0.1.
//
// Each button has two independent states:
//   own  — is it already in the collection? checking | missing | found | maybe | offline | notoken
//   job  — a download started from this button: idle | sending | queued | running | done | failed
// A download in progress (or finished) always takes over the button; ownership shows otherwise.

/* global GM_xmlhttpRequest, GM_getValue, GM_setValue, GM_registerMenuCommand */
// eslint-disable-next-line no-unused-vars
const Scrawl = (() => {
  const BASE = 'http://127.0.0.1:8765';
  const POLL_MS = 2000;
  const POLL_LIMIT_MS = 60 * 60 * 1000;
  const LOOKUP_BATCH_DELAY_MS = 50;
  const INDEXING_RETRY_MS = 3000;
  const OFFLINE_RETRY_MS = 15000;
  const OFFLINE_RETRY_LIMIT = 40; // ~10 minutes

  const JOB_LABELS = {
    sending: ['⏳ Sending…', '⏳'],
    queued: ['⏳ Queued', '⏳'],
    running: ['⏳ Downloading…', '⏳'],
    done: ['✓ Saved', '✓'],
    failed: ['✗ Failed', '✗'],
  };
  const BUSY = ['sending', 'queued', 'running'];

  const buttons = new Set();

  // ---------- token ----------

  function getToken() {
    return GM_getValue('token', '');
  }

  function askForToken() {
    const value = prompt(
      'scrawl token\n\nRun "python -m scrawl token" in the scrawl folder (or open ' +
        '%LOCALAPPDATA%\\scrawl\\token.txt) and paste it here:',
      getToken(),
    );
    if (value === null || value.trim() === '') return false;
    GM_setValue('token', value.trim());
    recheckAll();
    return true;
  }

  // ---------- HTTP ----------

  function call(method, path, body, timeout = 15000) {
    return new Promise((resolve, reject) => {
      GM_xmlhttpRequest({
        method,
        url: BASE + path,
        headers: { 'Content-Type': 'application/json', 'X-Scrawl-Token': getToken() },
        data: body ? JSON.stringify(body) : undefined,
        timeout,
        onload: (r) => {
          let json = {};
          try { json = JSON.parse(r.responseText || '{}'); } catch { /* ignore */ }
          resolve({ status: r.status, json });
        },
        onerror: () => reject(new Error('scrawl is not running')),
        ontimeout: () => reject(new Error('scrawl did not respond')),
      });
    });
  }

  async function submit(request) {
    let res = await call('POST', '/jobs', request);
    if (res.status === 401 && askForToken()) res = await call('POST', '/jobs', request);
    if (res.status !== 202) throw new Error(res.json.error || `HTTP ${res.status}`);
    return res.json.id;
  }

  // ---------- collection lookups (batched: one request per page, however many buttons) ----------

  let queue = [];
  let flushTimer = null;
  let nextKey = 1;
  let offlineRetries = 0;

  function queueLookup(btn) {
    const s = btn._scrawl;
    if (!s.lookup) return;
    s.key = s.key || `b${nextKey++}`;
    if (!queue.includes(btn)) queue.push(btn);
    if (!flushTimer) flushTimer = setTimeout(flush, LOOKUP_BATCH_DELAY_MS);
  }

  async function flush() {
    flushTimer = null;
    const batch = queue;
    queue = [];
    const items = [];
    for (const btn of batch) {
      let what;
      try { what = btn._scrawl.lookup(); } catch (e) { console.warn('[scrawl]', e); }
      if (what?.url || what?.hints?.title) items.push({ key: btn._scrawl.key, url: what.url, hints: what.hints || {} });
      else setOwn(btn, 'missing');
    }
    if (!items.length) return;

    let res;
    try {
      res = await call('POST', '/lookup', { items }, 10000);
    } catch {
      batch.forEach((b) => setOwn(b, 'offline'));
      if (offlineRetries++ < OFFLINE_RETRY_LIMIT) setTimeout(() => batch.forEach(queueLookup), OFFLINE_RETRY_MS);
      return;
    }
    offlineRetries = 0;
    if (res.status === 401) return batch.forEach((b) => setOwn(b, 'notoken'));
    if (res.status !== 200) return batch.forEach((b) => setOwn(b, 'missing', { reason: res.json.error }));

    const results = res.json.results || {};
    const retry = [];
    for (const btn of batch) {
      const r = results[btn._scrawl.key];
      if (!r) continue;
      if (r.status === 'indexing') { setOwn(btn, 'checking'); retry.push(btn); } else setOwn(btn, r.status, r);
    }
    if (retry.length) setTimeout(() => retry.forEach(queueLookup), INDEXING_RETRY_MS);
  }

  function recheckAll() {
    for (const btn of buttons) {
      if (!btn.isConnected) { buttons.delete(btn); continue; }
      if (btn._scrawl.lookup && !BUSY.includes(btn._scrawl.job)) {
        btn._scrawl.job = 'idle';
        setOwn(btn, 'checking');
        queueLookup(btn);
      }
    }
  }

  async function rescanNow() {
    for (const btn of buttons) if (btn._scrawl.lookup && !BUSY.includes(btn._scrawl.job)) setOwn(btn, 'checking');
    try {
      await call('POST', '/library/rescan', { wait: 60 }, 65000);
    } catch { /* recheckAll will show offline */ }
    recheckAll();
  }

  GM_registerMenuCommand('Set scrawl token', askForToken);
  GM_registerMenuCommand('Rescan collection now', rescanNow);

  // ---------- UI ----------

  let styled = false;
  function addStyles() {
    if (styled) return;
    styled = true;
    const css = `
      .scrawl-btn { font: inherit; font-size: 12px; line-height: 1.4; cursor: pointer; white-space: nowrap;
        padding: 2px 8px; border-radius: 3px; border: 1px solid currentColor; background: transparent;
        color: inherit; opacity: .85; transition: background-color .15s, color .15s, opacity .15s; }
      .scrawl-btn:hover { opacity: 1; }
      .scrawl-btn.scrawl-big { font-size: 14px; padding: 6px 14px; }
      /* Compact (track-row) buttons fit inside a normal text line so rows keep their height. */
      .scrawl-btn.scrawl-compact { font-size: 11px; line-height: 13px; padding: 0 5px; min-width: 22px;
        vertical-align: middle; }
      /* Bandcamp track rows: button shares the download cell with the hover-only "buy track" link. */
      td.scrawl-dl { white-space: nowrap; text-align: right; line-height: 0; }
      td.scrawl-dl .dl_link { display: inline-block; width: auto; vertical-align: top; line-height: 15px; }
      td.scrawl-dl .scrawl-btn { margin-left: 6px; vertical-align: top; }
      .scrawl-block { margin: 12px 0 18px; }

      /* ownership */
      .scrawl-btn[data-own="checking"] { border-style: dashed; opacity: .55;
        animation: scrawl-pulse 1.2s ease-in-out infinite; }
      .scrawl-btn[data-own="missing"] { border-style: solid; }
      .scrawl-btn[data-own="found"] { background: #2e8b57; border-color: #2e8b57; color: #fff; opacity: 1; }
      .scrawl-btn[data-own="maybe"] { border-color: #d4a017; color: #d4a017; opacity: 1; }
      .scrawl-btn[data-own="offline"], .scrawl-btn[data-own="notoken"] { border-style: dotted; opacity: .45; }
      @keyframes scrawl-pulse { 50% { opacity: .25; } }

      /* downloads override ownership */
      .scrawl-btn[data-state="sending"], .scrawl-btn[data-state="queued"], .scrawl-btn[data-state="running"] {
        cursor: progress; border-style: solid; background: transparent; color: inherit; opacity: .7;
        animation: none; }
      .scrawl-btn[data-state="done"] { background: #2e8b57; border-color: #2e8b57; color: #fff; opacity: 1;
        border-style: solid; animation: none; }
      .scrawl-btn[data-state="failed"] { background: transparent; border-color: #c0392b; color: #c0392b;
        border-style: solid; opacity: 1; animation: none; }
    `;
    const style = document.createElement('style');
    style.textContent = css;
    document.head.appendChild(style);
  }

  function render(btn) {
    const s = btn._scrawl;
    const i = s.compact ? 1 : 0;
    btn.dataset.state = s.job;
    btn.dataset.own = s.own;

    if (s.job !== 'idle') {
      btn.textContent = JOB_LABELS[s.job][i];
      btn.title = s.jobMessage || '';
      return;
    }
    const r = s.result || {};
    switch (s.own) {
      case 'found':
        btn.textContent = s.groupText || (s.compact ? '✓' : '✓ In collection');
        btn.title = r.path ? `In your collection:\n${r.path}\n\nClick to download again anyway` : 'In your collection';
        break;
      case 'maybe':
        btn.textContent = s.compact ? '≈' : '≈ Maybe owned';
        btn.title = `Possibly in your collection (${r.reason || 'similar track'}):\n${r.path}\n\nClick to download`;
        break;
      case 'offline':
        btn.textContent = s.compact ? '⬇' : `${s.label} (scrawl offline)`;
        btn.title = 'scrawl is not running, so the collection could not be checked. Click to try downloading anyway.';
        break;
      case 'notoken':
        btn.textContent = s.compact ? '⬇' : `${s.label} (token needed)`;
        btn.title = 'scrawl needs your token: Tampermonkey menu > Set scrawl token';
        break;
      case 'checking':
        btn.textContent = s.groupText || s.label;
        btn.title = 'Checking your collection… (you can click to download now)';
        break;
      default:
        btn.textContent = s.groupText || s.label;
        btn.title = s.groupTitle || (r.reason ? `Not checked: ${r.reason}` : 'Not in your collection');
    }
  }

  function setOwn(btn, own, result) {
    const s = btn._scrawl;
    s.own = own;
    s.result = result || null;
    render(btn);
    for (const parent of s.parents) updateGroup(parent);
  }

  function setJob(btn, job, message) {
    btn._scrawl.job = job;
    btn._scrawl.jobMessage = message;
    render(btn);
  }

  // A group button (e.g. "download album") summarises its members' ownership.
  function updateGroup(parent) {
    const s = parent._scrawl;
    const members = s.group();
    const n = members.length;
    const owned = members.filter((m) => m._scrawl.own === 'found').length;
    const pending = members.some((m) => m._scrawl.own === 'checking');
    const offline = members.some((m) => ['offline', 'notoken'].includes(m._scrawl.own));
    s.groupTitle = null;
    if (!n) { s.groupText = null; s.own = 'missing'; } else if (pending) {
      s.own = 'checking'; s.groupText = null;
    } else if (offline) {
      s.own = members[0]._scrawl.own; s.groupText = null;
    } else if (owned === n) {
      s.own = 'found'; s.groupText = s.compact ? '✓' : `✓ All ${n} in collection`;
    } else {
      s.own = 'missing';
      s.groupText = owned ? `${s.label} · ${owned}/${n} owned` : null;
      s.groupTitle = owned ? `Downloads the ${n - owned} track${n - owned === 1 ? '' : 's'} you don't have` : null;
    }
    s.result = null;
    render(parent);
  }

  /**
   * Make a download button.
   *   label       idle text, e.g. '⬇ Download'
   *   compact     icon-only labels (for track rows)
   *   big         larger style for page-level buttons
   *   getRequest  () => ({ url, kind: 'track'|'album', site, hints }) — called at click time
   *   lookup      () => ({ url, hints: { artist, title, albumArtist, duration } }) — what to check
   *               the collection for. Omit for buttons that shouldn't check.
   *   group       () => [buttons] — for an album button: its state summarises these buttons
   */
  function button({ label = '⬇ Download', compact = false, big = false, getRequest, lookup, group }) {
    addStyles();
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'scrawl-btn' + (big ? ' scrawl-big' : '') + (compact ? ' scrawl-compact' : '');
    btn._scrawl = {
      label, compact, lookup, group, parents: [], job: 'idle',
      own: lookup || group ? 'checking' : 'missing',
    };
    buttons.add(btn);
    render(btn);

    if (group) {
      // Members may be created before or after the group button.
      setTimeout(() => {
        for (const m of group()) if (!m._scrawl.parents.includes(btn)) m._scrawl.parents.push(btn);
        updateGroup(btn);
      }, 0);
    }
    if (lookup) queueLookup(btn);

    btn.addEventListener('click', async (e) => {
      e.preventDefault();
      e.stopPropagation();
      const s = btn._scrawl;
      if (BUSY.includes(s.job)) return;

      let force = false;
      if (s.own === 'found' || s.job === 'done') {
        const where = s.result?.path ? `\n\n${s.result.path}` : '';
        const what = group ? 'Every track on this album is' : 'This track is';
        if (!confirm(`${what} already in your collection.${where}\n\nDownload anyway?`)) return;
        force = true;
      }

      setJob(btn, 'sending', 'Sending to scrawl…');
      try {
        const request = getRequest();
        request.pageUrl = request.pageUrl || location.href;
        if (force) request.force = true;
        const id = await submit(request);
        setJob(btn, 'queued', `Job ${id}`);
        await poll(id, btn);
      } catch (err) {
        setJob(btn, 'failed', `${err.message} (click to retry)`);
      }
    });
    return btn;
  }

  async function poll(id, btn) {
    const started = Date.now();
    while (Date.now() - started < POLL_LIMIT_MS) {
      await new Promise((r) => setTimeout(r, POLL_MS));
      let res;
      try {
        res = await call('GET', `/jobs/${id}`);
      } catch {
        continue; // service restarting; the job is persisted, keep waiting
      }
      if (res.status !== 200) throw new Error(res.json.error || `HTTP ${res.status}`);
      const job = res.json;
      if (job.state === 'done') {
        setJob(btn, 'done', job.message);
        refreshAfterDownload(btn);
        return;
      }
      if (job.state === 'failed') throw new Error(job.message || 'Download failed');
      setJob(btn, job.state, `Job ${id}: ${job.state}`);
    }
    throw new Error('Gave up waiting; check the scrawl log');
  }

  // The service indexes its own downloads immediately, so a fresh lookup shows them as owned.
  function refreshAfterDownload(btn) {
    const s = btn._scrawl;
    if (s.lookup) queueLookup(btn);
    if (s.group) {
      for (const m of s.group()) {
        if (!BUSY.includes(m._scrawl.job)) { setOwn(m, 'checking'); queueLookup(m); }
      }
    }
  }

  // ---------- page helpers ----------

  /** Run fn now and again whenever the page changes (SPA navigation, lazy rendering).
   *  fn must be idempotent: mark what it has handled, e.g. with a data-scrawl attribute. */
  function observe(fn) {
    let pending = false;
    const run = () => {
      pending = false;
      try { fn(); } catch (e) { console.warn('[scrawl]', e); }
    };
    run();
    new MutationObserver(() => {
      if (!pending) {
        pending = true;
        setTimeout(run, 300);
      }
    }).observe(document.body, { childList: true, subtree: true });
  }

  function absolute(url) {
    return url ? new URL(url, location.href).href : undefined;
  }

  return { button, observe, absolute, setToken: askForToken, rescan: rescanNow };
})();
