// ==UserScript==
// @name         scrawl: Bandcamp
// @namespace    scrawl
// @version      0.2.2
// @description  Adds scrawl download buttons to Bandcamp album and track pages
// @match        https://*.bandcamp.com/album/*
// @match        https://*.bandcamp.com/track/*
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

  const SITE = 'bandcamp';

  // Bandcamp embeds the page's data as JSON on a <script> tag; far sturdier than scraping text.
  function readJson(attr) {
    const el = document.querySelector(`script[data-${attr}]`);
    try { return el ? JSON.parse(el.dataset[attr]) : null; } catch { return null; }
  }

  function artUrl(tralbum) {
    // _10 is Bandcamp's 1200px JPEG; the service crops and resizes it.
    if (tralbum?.art_id) return `https://f4.bcbits.com/img/a${tralbum.art_id}_10.jpg`;
    return document.querySelector('meta[property="og:image"]')?.content;
  }

  function albumTitle(tralbum) {
    if (tralbum?.item_type === 'album') return tralbum.current?.title;
    return readJson('embed')?.album_title
      || document.querySelector('#name-section .fromAlbum')?.textContent.trim()
      || undefined;
  }

  // Page-level buttons go directly above the "supported by" section. Pages with no supporters
  // don't have that section, so fall back to below the share/wishlist bar under the cover art.
  function placeBlock(block) {
    const supported = document.querySelector('.collected-by');
    if (supported) return supported.before(block);
    const share = document.querySelector('.middleColumn .share-panel-wrapper-desktop')
      || document.querySelector('#tralbumArt');
    if (share) return share.after(block);
    document.querySelector('#trackInfoInner, #trackInfo')?.append(block);
  }

  function addPageButton(tralbum) {
    if (document.querySelector('[data-scrawl="page"]')) return;
    const isAlbum = tralbum.item_type === 'album';
    const block = document.createElement('div');
    block.className = 'scrawl-block';
    block.dataset.scrawl = 'page';

    const trackHints = () => {
      const info = tralbum.trackinfo?.[0] || {};
      return {
        title: info.title || tralbum.current?.title,
        artist: info.artist || tralbum.artist,
        album: albumTitle(tralbum),
        albumArtist: tralbum.artist,
        trackNumber: info.track_num ?? undefined,
        duration: info.duration || undefined,
        artUrl: artUrl(tralbum),
      };
    };

    block.append(Scrawl.button({
      big: true,
      label: isAlbum ? '⬇ Download album' : '⬇ Download track',
      // Album: summarise the track rows. Track page: check this track.
      group: isAlbum ? () => [...document.querySelectorAll('[data-scrawl="row"]')] : undefined,
      lookup: isAlbum ? undefined : () => ({ url: Scrawl.absolute(tralbum.url), hints: trackHints() }),
      getRequest: () => {
        const t = readJson('tralbum') || tralbum;
        const url = Scrawl.absolute(t.url) || location.href.split(/[?#]/)[0];
        if (isAlbum) {
          return {
            url, kind: 'album', site: SITE,
            hints: { album: t.current?.title, artist: t.artist, albumArtist: t.artist, artUrl: artUrl(t) },
            // Lets the service skip owned tracks using the same details the row buttons checked.
            tracks: (t.trackinfo || []).filter((x) => x.title_link).map((x) => ({
              url: Scrawl.absolute(x.title_link), title: x.title, artist: x.artist || t.artist,
              duration: x.duration || undefined,
            })),
          };
        }
        return { url, kind: 'track', site: SITE, hints: trackHints() };
      },
    }));
    placeBlock(block);
  }

  function addTrackRowButtons(tralbum) {
    const byNumber = new Map((tralbum.trackinfo || []).map((t) => [String(t.track_num), t]));
    document.querySelectorAll('#track_table tr.track_row_view').forEach((row) => {
      if (row.querySelector('[data-scrawl="row"]')) return;
      const link = row.querySelector('.title-col a[href*="/track/"]');
      if (!link) return; // unreleased / non-streamable tracks have no page to download
      const num = (row.getAttribute('rel') || '').match(/tracknum=(\d+)/)?.[1];
      const info = byNumber.get(num) || {};

      const url = Scrawl.absolute(link.getAttribute('href'));
      const hints = {
        title: info.title || row.querySelector('.track-title')?.textContent.trim(),
        artist: info.artist || tralbum.artist,
        album: tralbum.current?.title,
        albumArtist: tralbum.artist,
        trackNumber: info.track_num ?? num,
        duration: info.duration || undefined,
        artUrl: artUrl(tralbum),
      };

      const btn = Scrawl.button({
        label: '⬇',
        compact: true,
        lookup: () => ({ url, hints }),
        getRequest: () => ({ url, kind: 'track', site: SITE, hints }),
      });
      btn.dataset.scrawl = 'row';

      // Bandcamp's download column is wider than its right-aligned, hover-only "buy track" link,
      // so the button fits beside it on the same line without widening the table or the rows.
      let cell = row.querySelector('td.download-col');
      if (!cell) {
        cell = document.createElement('td');
        row.append(cell);
      }
      cell.classList.add('scrawl-dl');
      cell.append(btn);
    });
  }

  Scrawl.observe(() => {
    const tralbum = readJson('tralbum');
    if (!tralbum) return;
    // Rows first, so the album button can summarise them.
    if (tralbum.item_type === 'album') addTrackRowButtons(tralbum);
    addPageButton(tralbum);
  });
})();
