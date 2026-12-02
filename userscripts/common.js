// Shared helpers for scrawl userscripts. Served by the service at http://127.0.0.1:8765/lib/common.js
// and pulled in with @require. Site scripts must @grant GM_xmlhttpRequest, GM_getValue, GM_setValue,
// GM_registerMenuCommand and @connect 127.0.0.1.

/* global GM_xmlhttpRequest, GM_getValue, GM_setValue, GM_registerMenuCommand */
// eslint-disable-next-line no-unused-vars
const Scrawl = (() => {
  const BASE = 'http://127.0.0.1:8765';
  const POLL_MS = 2000;
  const POLL_LIMIT_MS = 60 * 60 * 1000;

  const LABELS = {
    sending: '⏳ Sending…',
    queued: '⏳ Queued',
    running: '⏳ Downloading…',
    done: '✓ Saved',
    failed: '✗ Failed',
  };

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
    if (value !== null) GM_setValue('token', value.trim());
    return value !== null && value.trim() !== '';
  }

  GM_registerMenuCommand('Set scrawl token', askForToken);

  // ---------- HTTP ----------

  function call(method, path, body) {
    return new Promise((resolve, reject) => {
      GM_xmlhttpRequest({
        method,
        url: BASE + path,
        headers: { 'Content-Type': 'application/json', 'X-Scrawl-Token': getToken() },
        data: body ? JSON.stringify(body) : undefined,
        timeout: 15000,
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

  // ---------- UI ----------

  let styled = false;
  function addStyles() {
    if (styled) return;
    styled = true;
    const css = `
      .scrawl-btn { font: inherit; font-size: 12px; line-height: 1.4; cursor: pointer; white-space: nowrap;
        padding: 2px 8px; border-radius: 3px; border: 1px solid currentColor; background: transparent;
        color: inherit; opacity: .8; }
      .scrawl-btn:hover { opacity: 1; }
      .scrawl-btn[data-state="sending"], .scrawl-btn[data-state="queued"],
      .scrawl-btn[data-state="running"] { cursor: progress; opacity: .6; }
      .scrawl-btn[data-state="done"] { color: #2e8b57; opacity: 1; }
      .scrawl-btn[data-state="failed"] { color: #c0392b; opacity: 1; }
      .scrawl-btn.scrawl-big { font-size: 14px; padding: 6px 14px; }
      .scrawl-block { margin: 12px 0 18px; }
    `;
    const style = document.createElement('style');
    style.textContent = css;
    document.head.appendChild(style);
  }

  /**
   * Make a download button.
   *   label       idle text, e.g. '⬇ Download'
   *   getRequest  () => ({ url, kind: 'track'|'album', site, hints }) — called at click time so
   *               it reads the page as it is then
   *   big         larger style for page-level buttons
   */
  function button({ label = '⬇ Download', getRequest, big = false }) {
    addStyles();
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'scrawl-btn' + (big ? ' scrawl-big' : '');
    btn.textContent = label;
    btn.title = 'Download with scrawl';
    btn.dataset.state = 'idle';

    const setState = (state, message) => {
      btn.dataset.state = state;
      btn.textContent = LABELS[state] || label;
      if (message) btn.title = message;
    };

    btn.addEventListener('click', async (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (['sending', 'queued', 'running'].includes(btn.dataset.state)) return;
      setState('sending', 'Sending to scrawl…');
      try {
        const request = getRequest();
        request.pageUrl = request.pageUrl || location.href;
        const id = await submit(request);
        setState('queued', `Job ${id}`);
        await poll(id, setState);
      } catch (err) {
        setState('failed', `${err.message} (click to retry)`);
      }
    });
    return btn;
  }

  async function poll(id, setState) {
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
      if (job.state === 'done') return setState('done', job.message);
      if (job.state === 'failed') throw new Error(job.message || 'Download failed');
      setState(job.state, `Job ${id}: ${job.state}`);
    }
    throw new Error('Gave up waiting; check the scrawl log');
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

  return { button, observe, absolute, setToken: askForToken };
})();
