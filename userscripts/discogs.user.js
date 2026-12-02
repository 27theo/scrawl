// ==UserScript==
// @name         scrawl: Discogs
// @namespace    scrawl
// @version      0.2.1
// @description  Adds scrawl download buttons to the YouTube videos on Discogs release and master pages
// @match        https://www.discogs.com/*
// @require      http://127.0.0.1:8765/lib/common.js
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_registerMenuCommand
// @connect      127.0.0.1
// @run-at       document-idle
// ==/UserScript==

/* global Scrawl */
(() => {
  'use strict';

  const SITE = 'youtube';
  // Optional language prefix (/de/, /pt-BR/...), then the page type and its id.
  const PAGE_PATH = /^\/(?:[a-z]{2}(?:-[A-Za-z]{2})?\/)?(release|master)\/(\d+)/;

  // ---------- release details ----------

  // Discogs appends " (19)" to tell artists with the same name apart, and "*" to name variations.
  const cleanArtist = (name) => (name || '').replace(/\s*\(\d+\)\s*$/, '').replace(/\*$/, '').trim();

  function joinArtists(list) {
    // joiningText is what goes after each name: "&", ",", "Feat.", "Vs"...
    return (list || [])
      .map((a, i) => cleanArtist(a.displayName) + (i < list.length - 1 ? ` ${(a.joiningText || ',').trim()} ` : ''))
      .join('')
      .replace(/\s+,/g, ',')
      .replace(/\s+/g, ' ')
      .trim();
  }

  function parseDuration(text) {
    const parts = (text || '').trim().split(':').map(Number);
    if (!parts.length || parts.some(Number.isNaN)) return undefined;
    return parts.reduce((acc, n) => acc * 60 + n, 0) || undefined;
  }

  // The page ships its data as an Apollo cache in <script id="dsdata">. It describes the page as
  // first loaded, so it is only used while the URL still points at that page (Discogs navigates
  // client-side); otherwise the details come from the rendered page.
  function fromDsdata(type, id) {
    let cache;
    try { cache = JSON.parse(document.getElementById('dsdata')?.textContent || '{}').data; } catch { return null; }
    if (!cache) return null;
    const deref = (x) => (x && x.__ref ? cache[x.__ref] : x);

    let release = cache[`Release:{"discogsId":${id}}`];
    const master = type === 'master' ? cache[`MasterRelease:{"discogsId":${id}}`] : null;
    if (master) release = deref(master.keyRelease);
    if (!release || (type === 'master' && !master)) return null;

    const tracks = [];
    const addTrack = (ref) => {
      const t = deref(ref);
      if (!t) return;
      if (t.trackType === 'TRACK') tracks.push(t);
      else if (t.subTracks) t.subTracks.forEach(addTrack); // index tracks group their parts
    };
    (release.tracks || []).forEach(addTrack);

    const videos = new Map();
    for (const v of [...(master?.videos || []), ...(release.videos || [])]) {
      if (v?.youtubeId) videos.set(v.youtubeId, { title: v.title, duration: v.duration || undefined });
    }

    return {
      artist: joinArtists(release.primaryArtists),
      album: release.title,
      year: (release.released || '').match(/^\d{4}/)?.[0],
      tracks: tracks.map((t) => ({
        position: t.position || '',
        title: t.title,
        artist: joinArtists(t.primaryArtists),
        duration: t.durationInSeconds || undefined,
      })),
      videos,
    };
  }

  function fromPage() {
    const h1 = document.querySelector('h1');
    const artist = [...(h1?.querySelectorAll('a[href*="/artist/"]') || [])].map((a) => cleanArtist(a.textContent));
    const album = (h1?.textContent || '').split(' – ').slice(1).join(' – ').trim();
    const tracks = [...document.querySelectorAll('tr[data-track-position]')].map((row) => ({
      position: row.dataset.trackPosition,
      title: row.querySelector('td[class*="trackTitle"] span')?.textContent.trim(),
      artist: [...row.querySelectorAll('td[class*="artist"] a')].map((a) => cleanArtist(a.textContent)).join(', '),
      duration: parseDuration(row.querySelector('td[class*="duration"]')?.textContent),
    })).filter((t) => t.title);
    const year = document.querySelector('a[href*="year="]')?.href.match(/year=(\d{4})/)?.[1];
    return { artist: artist.join(', '), album, year, tracks, videos: new Map() };
  }

  function releaseInfo(type, id) {
    const info = fromDsdata(type, id) || fromPage();
    info.artUrl = document.querySelector('meta[property="og:image"]')?.content;
    // White labels often have several tracks called "Untitled": keep their names (and files) apart.
    const counts = new Map();
    for (const t of info.tracks) counts.set(norm(t.title), (counts.get(norm(t.title)) || 0) + 1);
    info.tracks.forEach((t, i) => {
      t.number = i + 1;
      t.name = counts.get(norm(t.title)) > 1 && t.position ? `${t.title} (${t.position})` : t.title;
    });
    return info;
  }

  // ---------- which track is this video? ----------

  function norm(text) {
    return (text || '').normalize('NFKD').replace(/[̀-ͯ]/g, '').toLowerCase()
      .replace(/&/g, ' and ').replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
  }

  const escape = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

  // Scores each track against the video's title and length. Uploaders rarely use Discogs' exact
  // title, and white labels repeat titles, so the side/position ("(A)", "B2", "WAX10001B") and the
  // length count too. Returns the best track only when it clearly wins.
  function matchTrack(video, tracks) {
    const vt = ` ${norm(video.title)} `;
    const scored = tracks.map((t) => {
      let score = 0;
      const title = norm(t.title);
      if (title && vt.includes(` ${title} `)) score += 3;
      if (t.position) {
        const pos = escape(t.position);
        // Case-sensitive: a lone "A" in a title is more often a word than side A.
        if (new RegExp(`(^|[^A-Za-z0-9])${pos}($|[^A-Za-z0-9])|\\d${pos}($|[^A-Za-z0-9])`).test(video.title)) score += 2;
      }
      if (video.duration && t.duration) {
        const diff = Math.abs(video.duration - t.duration);
        if (diff <= 4) score += 2;
        else if (diff <= 10) score += 1;
        else if (diff > 30) score -= 2;
      }
      return { t, score };
    }).sort((a, b) => b.score - a.score);
    const [best, next] = scored;
    if (!best || best.score < 3 || (next && next.score === best.score)) return null;
    return best.t;
  }

  // "1. Artist - Title [CAT001]" -> artist and title, for videos that match no track.
  function parseVideoTitle(title, fallbackArtist) {
    const t = title.replace(/^\s*\d{1,2}[.)]\s+/, '').replace(/(\s*\[[^\]]*\])+\s*$/, '').trim();
    const dash = t.split(/\s+[-–—]\s+/);
    if (dash.length >= 2) return { artist: cleanArtist(dash[0]), title: dash.slice(1).join(' - ') };
    return { artist: fallbackArtist, title: t || title };
  }

  function hintsFor(video, info) {
    const track = matchTrack(video, info.tracks);
    const common = {
      album: info.album, albumArtist: info.artist, year: info.year, artUrl: info.artUrl,
      duration: video.duration,
    };
    if (track) {
      return {
        ...common,
        title: track.name,
        artist: track.artist || info.artist,
        trackNumber: track.number,
        // Discogs' own length when it has one, so the collection check agrees with other copies.
        duration: track.duration || video.duration,
      };
    }
    return { ...common, ...parseVideoTitle(video.title, info.artist) };
  }

  // ---------- buttons ----------

  let styled = false;
  function addStyles() {
    if (styled) return;
    styled = true;
    const style = document.createElement('style');
    style.textContent = `
      li.scrawl-video { position: relative; }
      /* Sits in the empty space under the video title, aligned with the title text. */
      li.scrawl-video > .scrawl-btn { position: absolute; bottom: 4px; left: var(--scrawl-left, 126px);
        max-width: calc(100% - var(--scrawl-left, 126px) - 4px); overflow: hidden; text-overflow: ellipsis; }
    `;
    document.head.appendChild(style);
  }

  function alignButton(li) {
    const btn = li.querySelector(':scope > .scrawl-btn');
    const title = li.querySelector('[class^="title_"], [class*=" title_"]');
    if (!btn || !title) return;
    const left = title.getBoundingClientRect().left - li.getBoundingClientRect().left
      + parseFloat(getComputedStyle(title).paddingLeft || '0');
    if (left > 0) li.style.setProperty('--scrawl-left', `${Math.round(left)}px`);
  }

  function addVideoButtons(type, id) {
    const items = document.querySelectorAll('#release-videos ul li');
    if (!items.length) return;
    let info = null;
    items.forEach((li) => {
      const thumb = li.querySelector('img[src*="ytimg.com/vi/"]');
      const youtubeId = thumb?.src.match(/\/vi\/([\w-]{6,})\//)?.[1];
      const existing = li.querySelector(':scope > .scrawl-btn');
      if (existing && existing.dataset.video === `${type}${id}:${youtubeId}`) return alignButton(li);
      existing?.remove();
      if (!youtubeId) return;

      info = info || releaseInfo(type, id);
      const listed = info.videos.get(youtubeId) || {};
      const video = {
        title: listed.title || li.querySelector('[class^="title_"], [class*=" title_"]')?.textContent.trim() || '',
        duration: listed.duration || parseDuration(li.querySelector('[class^="duration_"], [class*=" duration_"]')?.textContent),
      };
      const url = `https://www.youtube.com/watch?v=${youtubeId}`;
      const hints = hintsFor(video, info);

      addStyles();
      const btn = Scrawl.button({
        label: '⬇ Download',
        lookup: () => ({ url, hints }),
        getRequest: () => ({ url, kind: 'track', site: SITE, hints }),
      });
      btn.dataset.video = `${type}${id}:${youtubeId}`;
      btn.setAttribute('aria-label', `Download as ${hints.artist ? `${hints.artist} - ` : ''}${hints.title}`);
      li.classList.add('scrawl-video');
      li.append(btn);
      alignButton(li);
    });
  }

  window.addEventListener('resize', () => document.querySelectorAll('li.scrawl-video').forEach(alignButton));

  Scrawl.observe(() => {
    const m = location.pathname.match(PAGE_PATH);
    if (m) addVideoButtons(m[1], m[2]);
  });
})();
