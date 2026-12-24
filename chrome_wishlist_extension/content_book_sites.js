// Unified Content Script for Book Product Pages (Amazon, Barnes & Noble, Springer Link, Goodreads, O'Reilly, No Starch, + Custom Sites)
// Replaces the 3 separate Tampermonkey scripts AND adds live MyLibrary status + Anna's Archive live checker!

(function () {
  'use strict';

  // Skip if we are on an Amazon Wishlist page (handled by content_amazon.js)
  if (/\/(?:hz\/wishlist|gp\/registry\/wishlist|wishlist)/i.test(window.location.pathname)) {
    return;
  }

  let currentSettings = {
    mylibraryBaseUrl: 'http://192.168.1.43:8080/mylibrary',
    annasBaseUrl: '',
    zlibBaseUrl: 'https://singlelogin.re',
    showZlibButton: false,
    customSites: []
  };

  function normalizeAnnasUrl(raw) {
    const s = String(raw || '').trim().replace(/\/+$/, '');
    if (!s) return '';
    if (!/^https?:\/\//i.test(s)) {
      return `https://${s}`;
    }
    return s;
  }

  function isCurrentPageConfiguredAnnasHost() {
    const clean = normalizeAnnasUrl(currentSettings.annasBaseUrl);
    if (!clean) return false;
    try {
      const wantHost = new URL(clean).hostname.toLowerCase().replace(/^www\./, '');
      const curHost = String(window.location.hostname || '').toLowerCase().replace(/^www\./, '');
      return Boolean(wantHost && curHost && (curHost === wantHost || curHost.endsWith(`.${wantHost}`)));
    } catch (_) {
      return false;
    }
  }

  let currentBookState = null;
  let dismissedKeys = new Set();
  let lastCheckedHref = '';
  let pageObserver = null;
  const searchCardStateMap = new Map();

  function isExtensionContextValid() {
    try {
      return Boolean(typeof chrome !== 'undefined' && chrome.runtime && chrome.runtime.id);
    } catch (_) {
      return false;
    }
  }

  function teardownInvalidatedContext() {
    if (pageObserver) {
      try {
        pageObserver.disconnect();
      } catch (_) { }
      pageObserver = null;
    }
  }

  function safeSendMessage(message, callback) {
    if (!isExtensionContextValid()) {
      teardownInvalidatedContext();
      if (typeof callback === 'function') {
        callback({ ok: false, error: 'Extension was updated/reloaded — please refresh this MyLibrary tab (F5) and try again.' });
      }
      return;
    }
    try {
      chrome.runtime.sendMessage(message, (resp) => {
        try {
          const lastErr = chrome.runtime && chrome.runtime.lastError;
          if (lastErr) {
            if (/context invalidated/i.test(lastErr.message || '')) {
              teardownInvalidatedContext();
              if (typeof callback === 'function') {
                callback({ ok: false, error: 'Extension was updated/reloaded — please refresh this MyLibrary tab (F5) and try again.' });
              }
              return;
            }
            if (typeof callback === 'function') {
              callback(resp || { ok: false, error: lastErr.message || 'Extension message error' });
            }
            return;
          }
        } catch (_) {
          teardownInvalidatedContext();
          if (typeof callback === 'function') {
            callback({ ok: false, error: 'Extension context invalidated — please refresh this tab (F5).' });
          }
          return;
        }
        if (typeof callback === 'function') callback(resp);
      });
    } catch (e) {
      teardownInvalidatedContext();
      if (typeof callback === 'function') {
        callback({ ok: false, error: (e && e.message) || 'Extension context invalidated — please refresh this tab (F5).' });
      }
    }
  }

  function runLongBackgroundJob(payload, callback) {
    if (!isExtensionContextValid()) {
      teardownInvalidatedContext();
      if (typeof callback === 'function') {
        callback({ ok: false, error: 'Extension was updated/reloaded — please refresh this MyLibrary tab (F5) and try again.' });
      }
      return;
    }
    let finished = false;
    let heartbeatTimer = null;
    let port = null;
    const finish = (resp) => {
      if (finished) return;
      finished = true;
      if (heartbeatTimer) {
        clearInterval(heartbeatTimer);
        heartbeatTimer = null;
      }
      if (port) {
        try { port.disconnect(); } catch (_) {}
        port = null;
      }
      if (typeof callback === 'function') callback(resp);
    };
    try {
      port = chrome.runtime.connect({ name: 'mylibrary-ku-job' });
      port.onMessage.addListener((msg) => {
        if (!msg) return;
        if (msg.type === 'PONG') return;
        if (msg.type === 'KU_JOB_PROGRESS') {
          window.postMessage({
            source: 'MYLIBRARY_EXTENSION_PROGRESS',
            text: msg.text || '',
            level: msg.level || 'info'
          }, '*');
          return;
        }
        if (msg.type === 'JOB_RESULT') {
          finish(msg.result || { ok: false, error: 'Empty response from MyLibrary extension background worker' });
        }
      });
      port.onDisconnect.addListener(() => {
        const lastErr = chrome.runtime && chrome.runtime.lastError;
        if (!finished) {
          // Fallback to safeSendMessage if background worker is still on older code prior to chrome://extensions reload
          safeSendMessage(payload, (fallbackResp) => {
            finish(fallbackResp || {
              ok: false,
              error: (lastErr && lastErr.message) || 'Extension background worker disconnected — click Reload (↻) in chrome://extensions and retry.'
            });
          });
        }
      });
      // 15-second heartbeat keeps MV3 service worker and Port alive well past Chrome's 30s idle cutoff
      heartbeatTimer = setInterval(() => {
        if (port && !finished) {
          try { port.postMessage({ type: 'PING' }); } catch (_) {}
        }
      }, 15000);
      port.postMessage({ type: 'START_JOB', payload });
    } catch (err) {
      safeSendMessage(payload, finish);
    }
  }

  function escapeHtml(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function loadSettingsAndDismissed() {
    return new Promise((resolve) => {
      if (!isExtensionContextValid()) {
        teardownInvalidatedContext();
        resolve();
        return;
      }
      try {
        chrome.storage.sync.get(
          {
            mylibraryBaseUrl: 'http://192.168.1.43:8080/mylibrary',
            annasArchiveUrl: '',
            zlibBaseUrl: 'https://singlelogin.re',
            showZlibButton: false,
            customSites: []
          },
          (syncItems) => {
            if (!isExtensionContextValid()) {
              teardownInvalidatedContext();
              resolve();
              return;
            }
            const safeSync = syncItems || {};
            currentSettings = {
              mylibraryBaseUrl: String(safeSync.mylibraryBaseUrl || 'http://192.168.1.43:8080/mylibrary').replace(/\/+$/, ''),
              annasBaseUrl: normalizeAnnasUrl(safeSync.annasArchiveUrl),
              zlibBaseUrl: String(safeSync.zlibBaseUrl || 'https://singlelogin.re').replace(/\/+$/, ''),
              showZlibButton: Boolean(safeSync.showZlibButton),
              customSites: Array.isArray(safeSync.customSites) ? safeSync.customSites : []
            };
            try {
              chrome.storage.local.get({ dismissedWishlistFalsePositives: [] }, (localItems) => {
                const safeLocal = localItems || {};
                const list = Array.isArray(safeLocal.dismissedWishlistFalsePositives)
                  ? safeLocal.dismissedWishlistFalsePositives
                  : [];
                dismissedKeys = new Set(list.map(String));
                resolve();
              });
            } catch (_) {
              resolve();
            }
          }
        );
      } catch (_) {
        teardownInvalidatedContext();
        resolve();
      }
    });
  }

  function saveDismissedKeys() {
    if (!isExtensionContextValid()) {
      teardownInvalidatedContext();
      return;
    }
    try {
      chrome.storage.local.set({ dismissedWishlistFalsePositives: Array.from(dismissedKeys) });
    } catch (_) {
      teardownInvalidatedContext();
    }
  }

  function isBookDismissed(book) {
    if (!book) return false;
    return (
      (book.isbnDigits && dismissedKeys.has(book.isbnDigits)) ||
      (book.asin && dismissedKeys.has(book.asin)) ||
      dismissedKeys.has(book.key)
    );
  }

  function renderTopTitleIndicator(book) {
    const existingPill = document.getElementById('mylib-title-status-pill');
    if (existingPill) existingPill.remove();

    if (!book || !book.libResult) return;

    // Find the main H1 title element on the page to attach a clean inline indicator badge
    const titleEl =
      document.getElementById('productTitle') ||
      document.getElementById('ebooksProductTitle') ||
      document.querySelector('#pdp-header-info > h1') ||
      document.querySelector('div.app-article-masthead--book__info > h1, h1[data-test="book-title"]') ||
      document.querySelector('h1');

    if (!titleEl) return;

    const lib = book.libResult;
    const dismissed = isBookDismissed(book);
    const inLib = Boolean(lib.in_library && !dismissed);
    const ownedSources = Array.isArray(lib.owned_sources) ? lib.owned_sources : [];
    const searchQ = lib.search_query || book.isbnDigits || book.title;
    const mylibUrl = `${currentSettings.mylibraryBaseUrl}/?q=${encodeURIComponent(searchQ)}`;

    const pill = document.createElement('a');
    pill.id = 'mylib-title-status-pill';
    pill.href = mylibUrl;
    pill.target = '_blank';
    pill.rel = 'noopener';

    if (inLib) {
      const fmts = (lib.formats && lib.formats.length > 0) ? lib.formats.join(', ') : 'BOOK';
      const ownedExtra = ownedSources.length > 0 ? ` + Owned on ${ownedSources.join(' & ')}` : '';
      pill.className = 'mylib-title-pill mylib-title-pill-owned';
      pill.textContent = `✅ In MyLibrary (${fmts})${ownedExtra}`;
      pill.title = 'This book is in your MyLibrary catalog! Click to open in MyLibrary.';
    } else if (ownedSources.length > 0) {
      pill.className = 'mylib-title-pill mylib-title-pill-owned';
      pill.textContent = `🏛️ Owned on ${ownedSources.join(' & ')}`;
      pill.title = `You own this title on ${ownedSources.join(' & ')}! Click to search in MyLibrary.`;
    } else {
      const hasOtherEd = Array.isArray(lib.other_editions) && lib.other_editions.length > 0;
      pill.className = 'mylib-title-pill mylib-title-pill-missing';
      pill.textContent = hasOtherEd ? '⚠️ Different Edition in MyLibrary' : '❌ Not in MyLibrary';
      pill.title = hasOtherEd
        ? 'An older/different edition with this title is in MyLibrary, but not this edition.'
        : 'Not found in MyLibrary — click to search MyLibrary.';
    }

    titleEl.appendChild(document.createTextNode(' '));
    titleEl.appendChild(pill);
  }

  function renderBookPageWidget(book) {
    if (!book || !book.anchorEl) return;

    let container = document.getElementById('mylibrary-bookpage-widget');
    if (!container) {
      container = document.createElement('div');
      container.id = 'mylibrary-bookpage-widget';
      container.className = 'mylib-bookpage-widget';
      const safeAnchor = (book.anchorEl.closest && book.anchorEl.closest('a')) || book.anchorEl;
      if (safeAnchor.parentNode) {
        safeAnchor.parentNode.insertBefore(container, safeAnchor.nextSibling);
      } else {
        safeAnchor.appendChild(container);
      }
    }

    const lib = book.libResult;
    const annas = book.annasResult;
    const dismissed = isBookDismissed(book);

    const isbnForAnnas = book.isbnRaw || book.isbnDigits || (lib && lib.primary_isbn) || '';
    const isbnDigits = book.isbnDigits || (lib && lib.primary_isbn) || '';
    const titleForAnnas = book.title || (lib && lib.cleaned_title) || '';
    const authorForAnnas = (book.author || (lib && lib.cleaned_author) || '').replace(/^by\s*:?\s+/i, '').trim();
    const firstAuthor = authorForAnnas.split(/\s*(?:,|;|&|\band\b)\s*/i)[0].trim();
    const searchQ = (lib && lib.search_query) || isbnDigits || titleForAnnas || book.asin;
    const mylibSearchUrl = `${currentSettings.mylibraryBaseUrl}/?q=${encodeURIComponent(searchQ)}`;
    const mylibAuthorUrl = firstAuthor
      ? `${currentSettings.mylibraryBaseUrl}/?q=${encodeURIComponent('author:"' + firstAuthor + '"')}`
      : '';

    const hasAnnas = Boolean(currentSettings.annasBaseUrl);
    const annasIsbnUrl = hasAnnas && isbnForAnnas
      ? `${currentSettings.annasBaseUrl}/search?index=&page=1&q=${encodeURIComponent(isbnForAnnas)}`
      : '';
    const annasTitleUrl = hasAnnas
      ? (titleForAnnas
        ? `${currentSettings.annasBaseUrl}/search?index=&page=1&q=${encodeURIComponent(titleForAnnas)}`
        : `${currentSettings.annasBaseUrl}/`)
      : '';
    const annasAuthorUrl = hasAnnas && authorForAnnas
      ? `${currentSettings.annasBaseUrl}/search?index=&page=1&q=${encodeURIComponent(authorForAnnas)}`
      : '';
    const zlibUrl = isbnForAnnas
      ? `${currentSettings.zlibBaseUrl}/s/${encodeURIComponent(isbnForAnnas)}`
      : `${currentSettings.zlibBaseUrl}/s/${encodeURIComponent(titleForAnnas)}`;

    container.classList.remove('mylib-owned', 'mylib-missing');

    // 1. MyLibrary Live Status Indicator Banner
    let libStatusHtml = `
      <div class="mylib-bp-status-row">
        <span class="mylib-badge" style="background:rgba(148,163,184,0.2); color:#cbd5e1;">
          ⏳ Checking MyLibrary${isbnDigits ? ` (ISBN ${escapeHtml(isbnDigits)})` : ''}...
        </span>
      </div>
    `;
    let detailsHtml = '';

    if (lib) {
      const ownedSources = Array.isArray(lib.owned_sources) ? lib.owned_sources : [];
      const ownedBadgeHtml = ownedSources.length > 0
        ? `<span class="mylib-badge" style="background:rgba(16,185,129,0.22); border:1px solid rgba(52,211,153,0.65); color:#6ee7b7; font-size:13px; padding:5px 11px;" title="Imported from your ${escapeHtml(ownedSources.join(' & '))} Owned Titles library">🏛️ Owned on ${escapeHtml(ownedSources.join(' & '))}</span>`
        : '';

      if (lib.in_library && !dismissed) {
        container.classList.add('mylib-owned');
        const fmts = (lib.formats && lib.formats.length > 0) ? lib.formats.join(', ') : (lib.item_types || ['BOOK']).join(', ');
        const enrTag = lib.is_enriched ? ' · ✨ Enriched' : '';
        const matchViaLabel = (lib.match_type === 'isbn' || lib.match_type === 'asin')
          ? `Exact ${lib.match_type.toUpperCase()}`
          : (lib.match_type === 'title_author' ? 'Title/Author Match' : 'Title Only Match');

        libStatusHtml = `
          <div class="mylib-bp-status-row">
            <a href="${escapeHtml(mylibSearchUrl)}" target="_blank" rel="noopener" class="mylib-badge mylib-badge-in-lib" style="font-size:13px; padding:5px 11px;">
              ✅ In MyLibrary (${escapeHtml(fmts)}${enrTag} · ${escapeHtml(matchViaLabel)}) ↗
            </a>
            ${ownedBadgeHtml}
            <button type="button" class="mylib-badge mylib-badge-annas-none" id="mylib-bp-dismiss-fp" title="Mark as False Positive (e.g. different edition)">
              ✕ False Positive
            </button>
          </div>
        `;

        const matchLines = (lib.matches || []).slice(0, 3).map((m) => {
          const itemUrl = `${currentSettings.mylibraryBaseUrl}/?q=${encodeURIComponent(m.isbn || m.title)}`;
          const metaBits = [];
          if (m.pub_date) metaBits.push(`📅 ${escapeHtml(m.pub_date)}`);
          if (m.isbn) metaBits.push(`ISBN: ${escapeHtml(m.isbn)}`);
          const metaSuffix = metaBits.length ? ` <span style="color:#94a3b8;">(${metaBits.join(' · ')})</span>` : '';
          const dlLinks = (m.files || []).slice(0, 2).map((f) => {
            const dlUrl = `${currentSettings.mylibraryBaseUrl.replace(/\/mylibrary$/, '')}${f.download_url}`;
            return `<a href="${escapeHtml(dlUrl)}" target="_blank" rel="noopener">[Download ${escapeHtml(f.file_format || 'File')}]</a>`;
          }).join(' ');
          return `<div>📖 <strong>${escapeHtml(m.title)}</strong> — ${escapeHtml(m.authors)}${metaSuffix} <a href="${escapeHtml(itemUrl)}" target="_blank" rel="noopener">View</a> ${dlLinks}</div>`;
        });
        if (matchLines.length > 0) {
          detailsHtml = `<div class="mylib-match-details">${matchLines.join('')}</div>`;
        }
      } else {
        if (ownedSources.length > 0) {
          container.classList.add('mylib-owned');
        } else {
          container.classList.add('mylib-missing');
        }
        libStatusHtml = `
          <div class="mylib-bp-status-row">
            ${ownedBadgeHtml}
            <a href="${escapeHtml(mylibSearchUrl)}" target="_blank" rel="noopener" class="mylib-badge mylib-badge-not-in-lib" style="font-size:13px; padding:5px 11px;">
              ❌ Not in MyLibrary${dismissed ? ' (Dismissed False Positive)' : ''} ↗
            </a>
            ${dismissed ? `<button type="button" class="mylib-badge mylib-badge-annas-none" id="mylib-bp-undo-fp">↩ Undo</button>` : ''}
          </div>
        `;
        const otherEds = Array.isArray(lib.other_editions) ? lib.other_editions : [];
        if (otherEds.length > 0) {
          const otherLines = otherEds.slice(0, 2).map((oe) => {
            const oeUrl = `${currentSettings.mylibraryBaseUrl}/?q=${encodeURIComponent(oe.isbn || oe.title)}`;
            const reasonStr = oe.note ? ` — <span style="color:#fbbf24;">${escapeHtml(oe.note)}</span>` : '';
            const yrStr = oe.pub_date ? ` (${escapeHtml(oe.pub_date)})` : '';
            return `<div>ℹ️ Different edition in MyLibrary: <strong>${escapeHtml(oe.title)}</strong>${yrStr}${reasonStr} <a href="${escapeHtml(oeUrl)}" target="_blank" rel="noopener">View</a></div>`;
          });
          detailsHtml = `<div class="mylib-match-details">${otherLines.join('')}</div>`;
        }
      }
    }

    // 2. Action Buttons + Optional Anna's Archive Live Checker (hidden when Anna's Archive URL parameter is blank)
    let annasLiveHtml = '';
    if (hasAnnas) {
      if (annas) {
        if (annas.checking) {
          annasLiveHtml = `<span class="mylib-bp-btn mylib-bp-btn-checking">⏳ Checking Anna's Archive...</span>`;
        } else if (annas.ok && annas.found) {
          const fmtStr = (annas.formats && annas.formats.length) ? ` (${annas.formats.join('/')})` : '';
          const topHref = (annas.topMatch && annas.topMatch.url) ? annas.topMatch.url : (annas.searchUrl || annasIsbnUrl || annasTitleUrl);
          annasLiveHtml = `
            <a href="${escapeHtml(topHref)}" target="_blank" rel="noopener" class="mylib-bp-btn mylib-bp-btn-annas-hit" title="Found on Anna's Archive via ${escapeHtml(annas.matchedBy || 'ISBN/Title')}">
              ✅ Anna's: ${annas.count} match${annas.count === 1 ? '' : 'es'}${escapeHtml(fmtStr)} ⬇
            </a>
          `;
        } else if (annas.ok && !annas.found) {
          annasLiveHtml = `
            <span class="mylib-bp-btn mylib-bp-btn-annas-miss" title="0 automatic matches on Anna's Archive">
              Anna's: 0 matches
            </span>
          `;
        }
      } else {
        annasLiveHtml = `
          <button type="button" class="mylib-bp-btn mylib-bp-btn-annas-check" id="mylib-bp-btn-check-annas" title="Check Anna's Archive in background by ISBN and Title">
            🔍 Check Anna's Live
          </button>
        `;
      }
    }

    const isbnBtnText = isbnForAnnas
      ? `Open in Anna's Archive (${isbnForAnnas})`
      : `Open in Anna's Archive (No ISBN)`;

    const shortAuthorLabel = firstAuthor
      ? (firstAuthor.length > 24 ? `${firstAuthor.slice(0, 22)}…` : firstAuthor)
      : 'Author';

    const annasButtonsHtml = hasAnnas
      ? `
        <button type="button" class="mylib-bp-btn mylib-bp-btn-annas-isbn" id="mylib-bp-open-isbn" title="${isbnForAnnas ? `Open ${escapeHtml(annasIsbnUrl)}` : 'No ISBN-13 found on this page'}">
          ${escapeHtml(isbnBtnText)}
        </button>
        <button type="button" class="mylib-bp-btn mylib-bp-btn-annas-title" id="mylib-bp-open-title" title="Search Title on ${escapeHtml(currentSettings.annasBaseUrl)}">
          Search Title in Anna's
        </button>
        <button type="button" class="mylib-bp-btn mylib-bp-btn-annas-author" id="mylib-bp-open-author" title="${authorForAnnas ? `Search Author (${escapeHtml(authorForAnnas)}) on ${escapeHtml(currentSettings.annasBaseUrl)}` : 'No Author found on this page'}">
          👤 Search Author in Anna's (${escapeHtml(shortAuthorLabel)})
        </button>
      `
      : '';
    const mylibAuthorBtnHtml = mylibAuthorUrl
      ? `
        <button type="button" class="mylib-bp-btn mylib-bp-btn-mylib-author" id="mylib-bp-open-author-mylib" title="Search Author (${escapeHtml(firstAuthor)}) in MyLibrary">
          📚 Author in MyLibrary (${escapeHtml(shortAuthorLabel)})
        </button>
      `
      : '';
    const zlibBtnHtml = currentSettings.showZlibButton
      ? `
        <button type="button" class="mylib-bp-btn mylib-bp-btn-zlib" id="mylib-bp-open-zlib" title="Open in Z-Library (${escapeHtml(zlibUrl)})">
          Open in Z-Library
        </button>
      `
      : '';
    const buttonsRowInner = `${annasButtonsHtml}${mylibAuthorBtnHtml}${annasLiveHtml}${zlibBtnHtml}`.trim();

    container.innerHTML = `
      <div class="mylib-bp-header">
        <span class="mylib-bp-site-tag">📚 MyLibrary · ${escapeHtml(book.siteName)}</span>
        ${authorForAnnas ? `<span class="mylib-bp-meta-pill" title="Detected Author(s)">👤 ${escapeHtml(authorForAnnas)}</span>` : ''}
        ${book.pub_year ? `<span class="mylib-bp-meta-pill">📅 ${escapeHtml(book.pub_year)}</span>` : ''}
        ${book.edition ? `<span class="mylib-bp-meta-pill">${escapeHtml(book.edition)}</span>` : ''}
      </div>
      ${libStatusHtml}
      ${detailsHtml}
      ${buttonsRowInner ? `<div class="mylib-bp-buttons-row">${buttonsRowInner}</div>` : ''}
    `;

    // Wire button click handlers (matching the user's Tampermonkey scripts)
    const btnIsbn = container.querySelector('#mylib-bp-open-isbn');
    if (btnIsbn) {
      btnIsbn.addEventListener('click', () => {
        if (!isbnForAnnas) {
          alert('No ISBN-13 Found on this page. Use "Search Title in Anna\'s" to search by Title.');
        } else {
          window.open(annasIsbnUrl, '_blank', 'noopener');
        }
      });
    }

    const btnTitle = container.querySelector('#mylib-bp-open-title');
    if (btnTitle) {
      btnTitle.addEventListener('click', () => {
        if (!titleForAnnas) {
          alert('No Title Found.');
        } else {
          window.open(annasTitleUrl, '_blank', 'noopener');
        }
      });
    }

    const btnAuthor = container.querySelector('#mylib-bp-open-author');
    if (btnAuthor) {
      btnAuthor.addEventListener('click', () => {
        if (!authorForAnnas) {
          alert('No Author Found on this page.');
        } else {
          window.open(annasAuthorUrl, '_blank', 'noopener');
        }
      });
    }

    const btnAuthorMylib = container.querySelector('#mylib-bp-open-author-mylib');
    if (btnAuthorMylib) {
      btnAuthorMylib.addEventListener('click', () => {
        if (mylibAuthorUrl) {
          window.open(mylibAuthorUrl, '_blank', 'noopener');
        }
      });
    }

    const btnZlib = container.querySelector('#mylib-bp-open-zlib');
    if (btnZlib) {
      btnZlib.addEventListener('click', () => {
        if (!isbnForAnnas && !titleForAnnas) {
          alert('No ISBN-13 or Title Found.');
        } else {
          window.open(zlibUrl, '_blank', 'noopener');
        }
      });
    }

    const btnCheckAnnas = container.querySelector('#mylib-bp-btn-check-annas');
    if (btnCheckAnnas) {
      btnCheckAnnas.addEventListener('click', () => {
        checkBookOnAnnasLive(book);
      });
    }

    const btnDismiss = container.querySelector('#mylib-bp-dismiss-fp');
    if (btnDismiss) {
      btnDismiss.addEventListener('click', () => {
        if (book.isbnDigits) dismissedKeys.add(book.isbnDigits);
        if (book.asin) dismissedKeys.add(book.asin);
        dismissedKeys.add(book.key);
        saveDismissedKeys();
        renderBookPageWidget(book);
        renderTopTitleIndicator(book);
      });
    }

    const btnUndo = container.querySelector('#mylib-bp-undo-fp');
    if (btnUndo) {
      btnUndo.addEventListener('click', () => {
        if (book.isbnDigits) dismissedKeys.delete(book.isbnDigits);
        if (book.asin) dismissedKeys.delete(book.asin);
        dismissedKeys.delete(book.key);
        saveDismissedKeys();
        renderBookPageWidget(book);
        renderTopTitleIndicator(book);
      });
    }

    renderTopTitleIndicator(book);
  }

  function checkBookInMyLibrary(book) {
    const payload = [
      {
        key: book.key,
        asin: book.asin || '',
        isbn: book.isbnDigits || book.isbnRaw || '',
        pub_year: book.pub_year || null,
        edition: book.edition || '',
        title: book.title || '',
        author: book.author || '',
        wishlist_name: book.siteName || 'Book Page'
      }
    ];

    safeSendMessage({ type: 'CHECK_MYLIBRARY_BATCH', books: payload }, (resp) => {
      if (!resp || !resp.ok || !resp.data || !Array.isArray(resp.data.results) || !resp.data.results[0]) {
        book.libResult = { in_library: false, error: (resp && resp.error) || 'Offline' };
        renderBookPageWidget(book);
        return;
      }
      if (resp.mylibraryBaseUrl) currentSettings.mylibraryBaseUrl = resp.mylibraryBaseUrl;
      if (typeof resp.annasBaseUrl === 'string') currentSettings.annasBaseUrl = normalizeAnnasUrl(resp.annasBaseUrl);
      if (Array.isArray(resp.enrichedBooks) && resp.enrichedBooks[0]) {
        const eb = resp.enrichedBooks[0];
        if (!book.title && eb.title) book.title = eb.title;
        if (!book.author && eb.author) book.author = eb.author;
        if (!book.pub_year && eb.pub_year) book.pub_year = eb.pub_year;
      }

      book.libResult = resp.data.results[0];
      renderBookPageWidget(book);
    });
  }

  function checkBookOnAnnasLive(book) {
    if (!currentSettings.annasBaseUrl) return;
    book.annasResult = { checking: true };
    renderBookPageWidget(book);

    const lib = book.libResult || {};
    const payloadBook = {
      key: book.key,
      asin: book.asin || '',
      isbn: book.isbnDigits || book.isbnRaw || '',
      primary_isbn: lib.primary_isbn || book.isbnDigits || '',
      isbns: lib.isbns || (book.isbnDigits ? [book.isbnDigits] : []),
      title: lib.cleaned_title || book.title,
      base_title: lib.base_title || book.title,
      author: lib.cleaned_author || book.author
    };

    safeSendMessage({ type: 'CHECK_ANNAS_SINGLE', book: payloadBook }, (res) => {
      book.annasResult = res || { ok: false, error: 'No response' };
      renderBookPageWidget(book);
    });
  }

  function renderSearchCardBadge(card) {
    if (!card) return;
    const targets = card.mountEls && card.mountEls.size > 0
      ? Array.from(card.mountEls)
      : (card.mountEl ? [card.mountEl] : []);
    if (targets.length === 0) return;

    const lib = card.libResult;
    const annasBase = currentSettings.annasBaseUrl;
    const hasAnnas = Boolean(annasBase);
    const mylibBase = currentSettings.mylibraryBaseUrl;
    const searchQ = (lib && lib.search_query) || card.isbnDigits || card.title;
    const mylibUrl = `${mylibBase}/?q=${encodeURIComponent(searchQ)}`;
    const isbnQuery = card.isbnRaw || card.isbnDigits || '';
    const annasQuery = isbnQuery || card.title;
    const annasUrl = hasAnnas ? `${annasBase}/search?q=${encodeURIComponent(annasQuery)}` : '';
    const annasTitleUrl = (hasAnnas && isbnQuery && card.title)
      ? `${annasBase}/search?q=${encodeURIComponent(card.title)}`
      : '';
    const firstAuthor = card.author ? card.author.split(/\s*(?:,|;|&|\band\b)\s*/i)[0].trim() : '';
    const annasAuthorUrl = (hasAnnas && firstAuthor) ? `${annasBase}/search?q=${encodeURIComponent(firstAuthor)}` : '';
    const mylibAuthorUrl = firstAuthor ? `${mylibBase}/?q=${encodeURIComponent('author:"' + firstAuthor + '"')}` : '';

    let statusHtml = `<span style="color:#94a3b8; font-weight:600;">⏳ Checking MyLibrary...</span>`;
    let ownedCardHtml = '';
    let borderColor = 'rgba(56,189,248,0.35)';
    if (lib) {
      const ownedSources = Array.isArray(lib.owned_sources) ? lib.owned_sources : [];
      if (ownedSources.length > 0) {
        borderColor = 'rgba(16,185,129,0.65)';
        ownedCardHtml = `<span style="border:1px solid rgba(52,211,153,0.6); background:rgba(16,185,129,0.22); color:#6ee7b7; border-radius:4px; padding:2px 6px; font-size:10.5px; font-weight:700;" title="Owned on ${escapeHtml(ownedSources.join(' & '))}">🏛️ Owned (${escapeHtml(ownedSources.join(' & '))})</span>`;
      }
      if (lib.error && !ownedSources.length) {
        borderColor = 'rgba(250,204,21,0.5)';
        statusHtml = `<button type="button" data-retry-card="1" style="cursor:pointer; border:1px solid rgba(250,204,21,0.5); background:rgba(234,179,8,0.2); color:#fde047; border-radius:4px; padding:2px 6px; font-size:10.5px; font-weight:700;">⚠️ Retry Check ↻</button>`;
      } else if (lib.in_library) {
        const fmts = (lib.formats && lib.formats.length > 0) ? lib.formats.join(', ') : 'BOOK';
        borderColor = 'rgba(34,197,94,0.6)';
        statusHtml = `<button type="button" data-open-url="${escapeHtml(mylibUrl)}" style="cursor:pointer; border:1px solid rgba(74,222,128,0.5); background:rgba(34,197,94,0.22); color:#4ade80; border-radius:4px; padding:2px 6px; font-size:10.5px; font-weight:700;">✅ In MyLibrary (${escapeHtml(fmts)}) ↗</button>`;
      } else if (Array.isArray(lib.other_editions) && lib.other_editions.length > 0) {
        if (!ownedSources.length) borderColor = 'rgba(250,204,21,0.55)';
        statusHtml = `<button type="button" data-open-url="${escapeHtml(mylibUrl)}" title="A different edition/year with this title is in MyLibrary" style="cursor:pointer; border:1px solid rgba(250,204,21,0.5); background:rgba(234,179,8,0.2); color:#fde047; border-radius:4px; padding:2px 6px; font-size:10.5px; font-weight:700;">⚠️ Diff. Edition in MyLibrary ↗</button>`;
      } else {
        if (!ownedSources.length) borderColor = 'rgba(248,113,113,0.45)';
        statusHtml = `<button type="button" data-open-url="${escapeHtml(mylibUrl)}" style="cursor:pointer; border:1px solid rgba(248,113,113,0.4); background:rgba(239,68,68,0.16); color:#fca5a5; border-radius:4px; padding:2px 6px; font-size:10.5px; font-weight:700;">❌ Not in MyLibrary ↗</button>`;
      }
    }

    const annasBtnLabel = isbnQuery ? `🔍 Anna's (${escapeHtml(isbnQuery)}) ↗` : `🔍 Anna's ↗`;
    const annasBtnHtml = hasAnnas
      ? `<button type="button" data-open-url="${escapeHtml(annasUrl)}" title="Search ${escapeHtml(annasQuery)} on Anna's Archive" style="cursor:pointer; border:1px solid rgba(56,189,248,0.45); background:rgba(56,189,248,0.18); color:#7dd3fc; border-radius:4px; padding:2px 6px; font-size:10.5px; font-weight:700;">${annasBtnLabel}</button>`
      : '';
    const annasTitleBtnHtml = annasTitleUrl
      ? `<button type="button" data-open-url="${escapeHtml(annasTitleUrl)}" title="Search Title (${escapeHtml(card.title)}) on Anna's Archive" style="cursor:pointer; border:1px solid rgba(56,189,248,0.35); background:rgba(14,165,233,0.14); color:#bae6fd; border-radius:4px; padding:2px 6px; font-size:10.5px; font-weight:700;">📖 Title in Anna's ↗</button>`
      : '';
    const shortAuthor = firstAuthor ? (firstAuthor.length > 18 ? firstAuthor.slice(0, 16) + '…' : firstAuthor) : '';
    const authorBtnHtml = firstAuthor
      ? (annasAuthorUrl
        ? `<button type="button" data-open-url="${escapeHtml(annasAuthorUrl)}" title="Search Author (${escapeHtml(firstAuthor)}) on Anna's Archive" style="cursor:pointer; border:1px solid rgba(192,132,252,0.45); background:rgba(168,85,247,0.18); color:#d8b4fe; border-radius:4px; padding:2px 6px; font-size:10.5px; font-weight:700;">👤 ${escapeHtml(shortAuthor)} (Anna's) ↗</button>`
        : '') +
        `<button type="button" data-open-url="${escapeHtml(mylibAuthorUrl)}" title="Search Author (${escapeHtml(firstAuthor)}) in MyLibrary" style="cursor:pointer; border:1px solid rgba(129,140,248,0.45); background:rgba(99,102,241,0.18); color:#c7d2fe; border-radius:4px; padding:2px 6px; font-size:10.5px; font-weight:700;">📚 ${escapeHtml(shortAuthor)} (MyLib) ↗</button>`
      : '';

    const badgeBoxClass = 'mylib-search-card-bar';
    targets.forEach((mountEl) => {
      if (!mountEl || !mountEl.isConnected) return;
      try {
        const cs = window.getComputedStyle(mountEl);
        if (cs && cs.display && cs.display.includes('flex') && cs.flexDirection === 'row') {
          mountEl.style.flexWrap = 'wrap';
        }
            // Ensure fixed-height / overflow:hidden shop cards (e.g. link.springer.com/shop) expand to show the badge bar
            let cur = mountEl;
            for (let d = 0; d < 4 && cur && cur !== document.body; d++) {
              const curCs = window.getComputedStyle(cur);
              if (curCs && (curCs.overflow === 'hidden' || curCs.overflowY === 'hidden')) {
                cur.style.maxHeight = 'none';
                cur.style.height = 'auto';
              }
              if (cur === card.cardEl) break;
              cur = cur.parentElement;
            }
          } catch (_) { }
          let bar = mountEl.querySelector(`.${badgeBoxClass}`);
          if (!bar) {
            bar = document.createElement('div');
            bar.className = badgeBoxClass;
            bar.style.cssText =
            'position:relative; z-index:10; width:100%; flex:0 0 100%; grid-column:1 / -1; box-sizing:border-box; margin-top:6px; padding:5px 7px; border-radius:6px; background:rgba(15,23,42,0.94); border:1px solid rgba(56,189,248,0.35); display:flex; flex-wrap:wrap; align-items:center; gap:5px; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; font-size:11px; line-height:1.25;';
            bar.addEventListener('click', (e) => {
              e.stopPropagation();
            });
            mountEl.appendChild(bar);
          }
          bar.style.borderColor = borderColor;
          bar.innerHTML = `${statusHtml}${ownedCardHtml}${annasBtnHtml}${annasTitleBtnHtml}${authorBtnHtml}`;
          bar.querySelectorAll('button[data-open-url]').forEach((btn) => {
            btn.addEventListener('click', (e) => {
              e.preventDefault();
              e.stopPropagation();
              const target = btn.getAttribute('data-open-url');
              if (target) window.open(target, '_blank', 'noopener');
            });
          });
          bar.querySelectorAll('button[data-retry-card]').forEach((btn) => {
            btn.addEventListener('click', (e) => {
              e.preventDefault();
              e.stopPropagation();
              card.libResult = null;
              card.requestedAt = 0;
              renderSearchCardBadge(card);
              scanSearchCardsOnPage(new URL(window.location.href));
            });
          });
        });
  }

  function scanSearchCardsOnPage(url) {
    if (!window.MyLibSiteAdapters || typeof window.MyLibSiteAdapters.extractSearchCardsFromPage !== 'function') {
      return;
    }
    const cards = window.MyLibSiteAdapters.extractSearchCardsFromPage(document, url);
    if (!cards || cards.length === 0) return;

    const toCheck = [];
    const now = Date.now();
    cards.forEach((c) => {
      const existing = searchCardStateMap.get(c.key);
      if (existing) {
        if (!existing.mountEls) existing.mountEls = new Set();
        if (c.mountEl) existing.mountEls.add(c.mountEl);
        existing.mountEl = c.mountEl;
        renderSearchCardBadge(existing);
        if (!existing.libResult && now - (existing.requestedAt || 0) > 15000) {
          existing.requestedAt = now;
          toCheck.push(existing);
        }
      } else {
        c.mountEls = new Set(c.mountEl ? [c.mountEl] : []);
        c.requestedAt = now;
        searchCardStateMap.set(c.key, c);
        renderSearchCardBadge(c);
        toCheck.push(c);
      }
    });

    if (toCheck.length > 0) {
      const batchSize = 100;
      for (let i = 0; i < toCheck.length; i += batchSize) {
        const slice = toCheck.slice(i, i + batchSize);
        const payload = slice.map((c) => ({
          key: c.key,
          isbn: c.isbnDigits || c.isbnRaw || '',
          pub_year: c.pub_year || null,
          edition: c.edition || '',
          title: c.title || '',
          author: c.author || '',
          wishlist_name: `${c.siteName || 'Publisher'} Search`
        }));

        safeSendMessage({ type: 'CHECK_MYLIBRARY_BATCH', books: payload }, (resp) => {
          if (!resp || !resp.ok || !resp.data || !Array.isArray(resp.data.results)) {
            slice.forEach((c) => {
              c.libResult = { in_library: false, error: 'Offline' };
              renderSearchCardBadge(c);
            });
            return;
          }
          if (resp.mylibraryBaseUrl) currentSettings.mylibraryBaseUrl = resp.mylibraryBaseUrl;
          if (typeof resp.annasBaseUrl === 'string') currentSettings.annasBaseUrl = normalizeAnnasUrl(resp.annasBaseUrl);

          resp.data.results.forEach((r, idx) => {
            const cardEntry = searchCardStateMap.get(String(r.key));
            if (cardEntry) {
              const eb = Array.isArray(resp.enrichedBooks) ? resp.enrichedBooks[idx] : null;
              if (eb) {
                if (!cardEntry.title && eb.title) cardEntry.title = eb.title;
                if (!cardEntry.author && eb.author) cardEntry.author = eb.author;
                if (!cardEntry.pub_year && eb.pub_year) cardEntry.pub_year = eb.pub_year;
              }
              cardEntry.libResult = r;
              renderSearchCardBadge(cardEntry);
            }
          });
        });
      }
    }
  }

  let isAutoSyncingOwnedPage = false;

  async function tryPacktEntitlementsApiFetch() {
    const foundBooks = [];
    try {
      // 1. First try Packt's same-origin cookie-authenticated endpoint on subscription.packtpub.com
      if (/^subscription\.packtpub\.com$/i.test(window.location.hostname)) {
        let totalCount = 1500;
        const limit = 100;
        for (let offset = 0; offset < totalCount + limit; offset += limit) {
          const url = `https://subscription.packtpub.com/api/entitlements/users/me/owned?sort=createdAt%3Adesc&search=&limit=${limit}&offset=${offset}`;
          const r = await fetch(url, { credentials: 'include' });
          if (!r.ok) break;
          const d = await r.json();
          if (typeof d.count === 'number' && d.count > 0) totalCount = d.count;
          const rows = Array.isArray(d.data) ? d.data : [];
          if (rows.length === 0) break;
          rows.forEach((row) => {
            const sp = row.simplifiedProduct || {};
            const isbnsObj = sp.isbns || {};
            const isbn13 = String(sp.isbn13 || isbnsObj.print || isbnsObj.ebook || row.productId || '').replace(/[^0-9Xx]/g, '');
            const linkAuthors = Array.isArray(sp.linkAuthors) ? sp.linkAuthors.map((a) => a && a.author).filter(Boolean) : [];
            const pType = String(sp.type || sp.defaultType || '').toLowerCase();
            const is_video = pType.includes('video');
            const readUrl = sp.readUrl ? (sp.readUrl.startsWith('http') ? sp.readUrl : `https://subscription.packtpub.com${sp.readUrl}`) : '';
            foundBooks.push({
              isbn: isbn13,
              title: sp.title || row.productName || 'Untitled',
              author: linkAuthors.join(', ') || '',
              is_video,
              cover_image_url: sp.coverImage || sp.smallImage || '',
              web_reader_url: readUrl
            });
          });
          if (foundBooks.length >= totalCount || rows.length < limit) break;
        }
        if (foundBooks.length > 0) return foundBooks;
      }
    } catch (_) { }
    return foundBooks;
  }

  function collectOwnedBooksFromDom(sourceLabel) {
    const url = new URL(window.location.href);
    const cards = (window.MyLibSiteAdapters && window.MyLibSiteAdapters.extractSearchCardsFromPage(document, url)) || [];
    const byKey = new Map();

    cards.forEach((c) => {
      const k = c.isbnDigits || c.title;
      if (!k) return;
      byKey.set(k, {
        isbn: c.isbnDigits || c.isbnRaw || '',
        title: c.title || '',
        author: c.author || '',
        pub_year: c.pub_year || null
      });
    });

    // Also fallback-scan any links/rows on subscription.packtpub.com/owned or library.springer.com
    if (/packt/i.test(sourceLabel)) {
      document.querySelectorAll('a[href*="/product/"], a[href*="/book/"], a[href*="/video/"], img[src*="static.packt-cdn.com/products/"]').forEach((el) => {
        const srcOrHref = el.getAttribute('href') || el.getAttribute('src') || '';
        const m = srcOrHref.match(/(97[89][0-9]{10})/);
        const isbn = m ? m[1] : '';
        const row = el.closest('tr, li, article, .product-card, [class*="card"], [class*="owned"]') || el.parentElement;
        const titleEl = row && row.querySelector('h2, h3, h4, h5, [class*="title"], strong');
        const title =
          (titleEl && titleEl.textContent.replace(/\s+/g, ' ').trim()) ||
          (el.getAttribute('alt') || el.textContent || '').replace(/\s+/g, ' ').trim();
        const k = isbn || title;
        if (k && !byKey.has(k)) {
          byKey.set(k, { isbn, title });
        }
      });
    } else if (/springer/i.test(sourceLabel)) {
      document.querySelectorAll('a[href*="link.springer.com"], a[href*="/book/"], a[href*="978-"], [data-test*="book"]').forEach((el) => {
        const href = el.getAttribute('href') || '';
        const m = href.match(/(97[89][0-9\-]{10,14})/);
        const isbn = m ? m[1].replace(/[^0-9]/g, '') : '';
        const row = el.closest('tr, li, article, .c-card, [class*="card"], [class*="book"]') || el.parentElement;
        const titleEl = (row && row.querySelector('h2, h3, h4, [class*="title"]')) || el;
        const title = (titleEl && titleEl.textContent.replace(/\s+/g, ' ').trim()) || '';
        if ((isbn || title.length >= 4) && !/download\s+pdf|download\s+epub/i.test(title)) {
          const k = isbn || title;
          if (!byKey.has(k)) {
            byKey.set(k, { isbn, title });
          }
        }
      });
    }

    return Array.from(byKey.values());
  }

  function ensureOwnedLibrarySyncToolbar(url) {
    const isPacktOwned = /(^|\.)packtpub\.com$/i.test(url.hostname) && /^\/owned/i.test(url.pathname);
    const isSpringerLibrary = /^library\.springer\.com$/i.test(url.hostname);
    if (!isPacktOwned && !isSpringerLibrary) return;

    const sourceLabel = isPacktOwned ? 'Packt' : 'Springer';
    let bar = document.getElementById('mylib-owned-sync-toolbar');
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'mylib-owned-sync-toolbar';
      bar.style.cssText =
        'position:sticky; top:0; z-index:9999; margin:10px auto; max-width:1280px; padding:11px 16px; border-radius:10px; background:linear-gradient(135deg,#0f172a 0%,#064e3b 100%); color:#f8fafc; border:1px solid rgba(52,211,153,0.6); box-shadow:0 8px 24px rgba(2,6,23,0.45); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px;';

      bar.innerHTML = `
        <div style="display:flex; align-items:center; flex-wrap:wrap; gap:10px;">
          <span style="font-weight:800; font-size:14px; color:#6ee7b7;">🏛️ MyLibrary · ${escapeHtml(sourceLabel)} Owned Titles Importer</span>
          <span id="mylib-owned-sync-status" style="font-size:12px; color:#d1fae5; background:rgba(6,78,59,0.75); border:1px solid rgba(52,211,153,0.4); padding:3px 9px; border-radius:999px;">
            Scanning page...
          </span>
        </div>
        <div style="display:flex; align-items:center; flex-wrap:wrap; gap:8px;">
          <button type="button" id="mylib-btn-import-owned-now" style="cursor:pointer; padding:6px 12px; border-radius:6px; border:1px solid #34d399; background:rgba(16,185,129,0.28); color:#ecfdf5; font-weight:700; font-size:12px;">
            📥 Import Visible Owned Titles
          </button>
          <button type="button" id="mylib-btn-autopage-owned" style="cursor:pointer; padding:6px 12px; border-radius:6px; border:1px solid #38bdf8; background:rgba(56,189,248,0.22); color:#e0f2fe; font-weight:700; font-size:12px;" title="Automatically scroll and click through all pagination pages to import every owned title">
            ⏬ Auto-Scan All Pages &amp; Import
          </button>
        </div>
      `;

      const hostTarget = document.querySelector('main, #main, .container, body') || document.body;
      hostTarget.insertBefore(bar, hostTarget.firstChild);

      bar.querySelector('#mylib-btn-import-owned-now').addEventListener('click', () => {
        runOwnedPageImport(sourceLabel, false);
      });
      bar.querySelector('#mylib-btn-autopage-owned').addEventListener('click', () => {
        runOwnedPageImport(sourceLabel, true);
      });
    }

    // Automatically import any visible owned titles on the current page
    const visibleBooks = collectOwnedBooksFromDom(sourceLabel);
    if (visibleBooks.length > 0 && Number(bar.dataset.lastImportedCount || '0') !== visibleBooks.length) {
      bar.dataset.lastImportedCount = String(visibleBooks.length);
      safeSendMessage({ type: 'IMPORT_OWNED_TITLES', source: sourceLabel, books: visibleBooks }, (resp) => {
        const statusEl = document.getElementById('mylib-owned-sync-status');
        if (statusEl && resp && resp.ok) {
          const srcTotal = isPacktOwned ? resp.packtCount : resp.springerCount;
          statusEl.textContent = `✅ Auto-Imported ${visibleBooks.length} on page · Total ${sourceLabel} Owned: ${srcTotal}`;
        }
        scanSearchCardsOnPage(url);
      });
    } else if (visibleBooks.length === 0 && !bar.dataset.checkedInitialStats) {
      bar.dataset.checkedInitialStats = '1';
      safeSendMessage({ type: 'GET_OWNED_STATS' }, (resp) => {
        const statusEl = document.getElementById('mylib-owned-sync-status');
        if (statusEl && resp && resp.ok) {
          const srcTotal = isPacktOwned ? resp.packtCount : resp.springerCount;
          statusEl.textContent = `Total ${sourceLabel} Owned Saved: ${srcTotal} — click Import when titles load`;
        }
      });
    }
  }

  async function runOwnedPageImport(sourceLabel, autoPaginate = false) {
    const statusEl = document.getElementById('mylib-owned-sync-status');
    const autoBtn = document.getElementById('mylib-btn-autopage-owned');
    if (autoPaginate && isAutoSyncingOwnedPage) {
      isAutoSyncingOwnedPage = false;
      if (autoBtn) autoBtn.textContent = '⏬ Auto-Scan All Pages & Import';
      return;
    }

    if (autoPaginate) {
      isAutoSyncingOwnedPage = true;
      if (autoBtn) autoBtn.textContent = '⏹ Stop Auto-Scan';
    }

    const accumulated = new Map();
    const addBooks = (list) => {
      list.forEach((b) => {
        const k = b.isbn || b.title;
        if (k && !accumulated.has(k)) accumulated.set(k, b);
      });
    };

    if (/packt/i.test(sourceLabel)) {
      if (statusEl) statusEl.textContent = '⏳ Checking Packt account entitlements & page DOM...';
      const apiBooks = await tryPacktEntitlementsApiFetch();
      addBooks(apiBooks);
    }

    let pageNum = 1;
    while (true) {
      // Scroll to bottom to trigger any lazy-loaded cards
      window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' });
      await new Promise((r) => setTimeout(r, 850));
      window.scrollTo({ top: 0, behavior: 'smooth' });

      const domBooks = collectOwnedBooksFromDom(sourceLabel);
      addBooks(domBooks);

      if (statusEl) {
        statusEl.textContent = `⏳ Importing ${accumulated.size} ${sourceLabel} owned titles (page ${pageNum})...`;
      }

      await new Promise((resolve) => {
        safeSendMessage(
          { type: 'IMPORT_OWNED_TITLES', source: sourceLabel, books: Array.from(accumulated.values()) },
          (resp) => {
            if (statusEl && resp && resp.ok) {
              const srcTotal = /packt/i.test(sourceLabel) ? resp.packtCount : resp.springerCount;
              statusEl.textContent = `✅ Synced ${accumulated.size} titles (Total ${sourceLabel} Owned: ${srcTotal})`;
            }
            resolve();
          }
        );
      });

      if (!autoPaginate || !isAutoSyncingOwnedPage) break;

      // Look for an active "Next" pagination button or link
      const nextBtn = Array.from(
        document.querySelectorAll(
          'a[rel="next"], button[aria-label*="Next" i], a[aria-label*="Next" i], .pagination-next a, .page-item:not(.disabled) a.page-link, [class*="pagination"] button:not([disabled])'
        )
      ).find((el) => {
        const txt = (el.textContent || el.getAttribute('aria-label') || '').trim();
        const isDisabled =
          el.hasAttribute('disabled') ||
          el.getAttribute('aria-disabled') === 'true' ||
          /\bdisabled\b/i.test(el.className || '') ||
          (el.parentElement && /\bdisabled\b/i.test(el.parentElement.className || ''));
        return !isDisabled && (/^(?:next|›|»|>)$/i.test(txt) || /next\s*page/i.test(txt));
      });

      if (!nextBtn || pageNum >= 50) break;
      pageNum += 1;
      nextBtn.click();
      await new Promise((r) => setTimeout(r, 1800));
    }

    isAutoSyncingOwnedPage = false;
    if (autoBtn) autoBtn.textContent = '⏬ Auto-Scan All Pages & Import';
    scanSearchCardsOnPage(new URL(window.location.href));
  }

  function tryMountBookPage() {
    if (!isExtensionContextValid()) {
      teardownInvalidatedContext();
      return;
    }
    if (isCurrentPageConfiguredAnnasHost()) {
      return;
    }
    if (!window.MyLibSiteAdapters) return;
    const url = new URL(window.location.href);

    // Mount Owned Titles Importer toolbar if on subscription.packtpub.com/owned or library.springer.com
    ensureOwnedLibrarySyncToolbar(url);

    // Also scan multi-card search / catalog pages (Pearson+, McGraw-Hill, Cengage, Wiley, Manning, Packt, Springer Library)
    scanSearchCardsOnPage(url);

    const adapter = window.MyLibSiteAdapters.findMatchingSiteAdapter(document, url, currentSettings.customSites);
    if (!adapter) return;

    const extracted = window.MyLibSiteAdapters.extractBookDetailsWithAdapter(adapter, document, url);
    if (!extracted.anchorEl || (!extracted.title && !extracted.isbnDigits)) return;

    const hrefKey = `${url.origin}${url.pathname}?ean=${url.searchParams.get('ean') || ''}`;
    if (lastCheckedHref === hrefKey && document.getElementById('mylibrary-bookpage-widget')) {
      return;
    }
    lastCheckedHref = hrefKey;

    currentBookState = {
      ...extracted,
      key: extracted.isbnDigits || extracted.asin || extracted.title || 'book_page',
      libResult: null,
      annasResult: null
    };

    renderBookPageWidget(currentBookState);
    checkBookInMyLibrary(currentBookState);
  }

  async function init() {
    if (!isExtensionContextValid()) return;
    await loadSettingsAndDismissed();
    tryMountBookPage();

    // Support automatic background sync when opened with ?mylib_autosync=1 from the extension popup
    try {
      const initUrl = new URL(window.location.href);
      if (initUrl.searchParams.get('mylib_autosync') === '1') {
        const isPacktOwned = /(^|\.)packtpub\.com$/i.test(initUrl.hostname) && /^\/owned/i.test(initUrl.pathname);
        const isSpringerLib = /^library\.springer\.com$/i.test(initUrl.hostname);
        if (isPacktOwned || isSpringerLib) {
          setTimeout(() => {
            runOwnedPageImport(isPacktOwned ? 'Packt' : 'Springer', true);
          }, 1800);
        }
      }
    } catch (_) { }

    // Listen for live setting changes from the extension popup (e.g. switching Anna's Archive URL)
    try {
      if (isExtensionContextValid() && chrome.storage && chrome.storage.onChanged) {
        chrome.storage.onChanged.addListener((changes, area) => {
          if (!isExtensionContextValid()) {
            teardownInvalidatedContext();
            return;
          }
          if (area === 'sync') {
            loadSettingsAndDismissed().then(() => {
              if (currentBookState) {
                renderBookPageWidget(currentBookState);
              } else {
                tryMountBookPage();
              }
              searchCardStateMap.forEach((card) => renderSearchCardBadge(card));
            });
          }
        });
      }
    } catch (_) { }

    // Observe SPA / format-switcher updates (e.g. switching Hardcover <-> Kindle <-> eBook on B&N or Amazon)
    let debounceTimer = null;
    pageObserver = new MutationObserver(() => {
      if (!isExtensionContextValid()) {
        if (debounceTimer) clearTimeout(debounceTimer);
        teardownInvalidatedContext();
        return;
      }
      if (debounceTimer) clearTimeout(debounceTimer);
      debounceTimer = setTimeout(() => {
        if (!isExtensionContextValid()) {
          teardownInvalidatedContext();
          return;
        }
        tryMountBookPage();
      }, 400);
    });
    if (document.body) {
      pageObserver.observe(document.body, { childList: true, subtree: true });
    }

    // Bridge messages from the MyLibrary web UI (top-level frame only, never iframes)
    if (window.top === window.self) {
      window.addEventListener('message', (ev) => {
        if (!ev || !ev.data || ev.data.source !== 'MYLIBRARY_WEB_UI') return;
        const reqId = ev.data.reqId || '';
        const action = ev.data.action || '';
        if (action === 'PING_EXTENSION') {
          safeSendMessage({ type: 'PING_BACKGROUND' }, (bgResp) => {
            const bgOk = Boolean(bgResp && bgResp.ok && bgResp.supportsKuAutomation);
            window.postMessage({
              source: 'MYLIBRARY_EXTENSION',
              reqId,
              ok: true,
              version: bgOk ? (bgResp.bgVersion || '1.5.5') : '1.4.0 (background worker needs Reload ↻ in chrome://extensions)',
              supportsKuAutomation: bgOk
            }, '*');
          });
          return;
        }
      if (action === 'CHECK_ANNAS_SINGLE' || action === 'OPEN_ANNAS_SESSION_TAB') {
        safeSendMessage(
          {
            type: action,
            book: ev.data.book || {}
          },
          (resp) => {
            window.postMessage(
              {
                source: 'MYLIBRARY_EXTENSION',
                reqId,
                ...(resp || { ok: false, error: 'No response from MyLibrary extension background worker' })
              },
              '*'
            );
          }
        );
        return;
      }
      if (action === 'CANCEL_KU_AUTOMATION') {
        safeSendMessage({ type: 'CANCEL_KU_AUTOMATION' }, (resp) => {
          window.postMessage(
            {
              source: 'MYLIBRARY_EXTENSION',
              reqId,
              ...(resp || { ok: true, cancelled: true })
            },
            '*'
          );
        });
        return;
      }
      if (action === 'RETURN_ALL_KU' || action === 'RETURN_AND_CHECKOUT_KU_AUDIO') {
        runLongBackgroundJob(
          {
            type: action,
            items: ev.data.items || [],
            targetCount: ev.data.targetCount || 19,
            returnFirst: ev.data.returnFirst !== false,
            mylibraryBaseUrl: ev.data.mylibraryBaseUrl || ''
          },
          (resp) => {
            window.postMessage(
              {
                source: 'MYLIBRARY_EXTENSION',
                reqId,
                ...(resp || { ok: false, error: 'No response from MyLibrary extension background worker' })
              },
              '*'
            );
          }
        );
        return;
      }
      if (action === 'SYNC_AUDIBLE_LIBRARY') {
        runLongBackgroundJob(
          {
            type: 'SYNC_AUDIBLE_LIBRARY',
            mylibraryBaseUrl: ev.data.mylibraryBaseUrl || ''
          },
          (resp) => {
            window.postMessage(
              {
                source: 'MYLIBRARY_EXTENSION',
                reqId,
                ...(resp || { ok: false, error: 'No response from MyLibrary extension background worker' })
              },
              '*'
            );
          }
        );
        return;
      }
      if (action === 'SYNC_KU_HISTORY') {
        runLongBackgroundJob(
          {
            type: 'SYNC_KU_HISTORY',
            incremental: ev.data.incremental !== false,
            stopAfterKnown: ev.data.stopAfterKnown || 5,
            knownKeys: ev.data.knownKeys || [],
            knownAsins: ev.data.knownAsins || [],
            mylibraryBaseUrl: ev.data.mylibraryBaseUrl || ''
          },
          (resp) => {
            window.postMessage(
              {
                source: 'MYLIBRARY_EXTENSION',
                reqId,
                ...(resp || { ok: false, error: 'No response from MyLibrary extension background worker' })
              },
              '*'
            );
          }
        );
        return;
      }
      if (action === 'FETCH_MYCD_DEVICES' || action === 'DELIVER_TO_KINDLE_BATCH' || action === 'DEREGISTER_MYCD_DEVICES') {
        safeSendMessage(
          {
            type: action,
            csrfToken: ev.data.csrfToken || '',
            items: ev.data.items || [],
            devicesToRemove: ev.data.devicesToRemove || [],
            keepDeviceAccountID: ev.data.keepDeviceAccountID || '',
            keepDeviceAccountIDs: ev.data.keepDeviceAccountIDs || [],
            keepDeviceNames: ev.data.keepDeviceNames || [],
            deviceAccountID: ev.data.deviceAccountID || '',
            deviceSerialNumber: ev.data.deviceSerialNumber || ''
          },
          (resp) => {
            window.postMessage(
              {
                source: 'MYLIBRARY_EXTENSION',
                reqId,
                ...(resp || { ok: false, error: 'No response from MyLibrary extension background worker' })
              },
              '*'
            );
          }
        );
      }
    });
    }

    // If we are on Amazon Manage Your Content & Devices (/hz/mycd/digital-console/alldevices or /device-details),
    // mount a floating "MyLibrary Device & Download Cleaner" banner that drives the real page!
    if (/amazon\.com\/hz\/mycd\/digital-console/i.test(location.href)) {
      mountMycdDeviceCleanerBanner();
    }

    // If we are on Amazon Audible Matchmaker (/hz/audible/matchmaker or /gp/audible/matchmaker),
    // augment every matched audiobook offer with MyLibrary NAS Audiobook, Purchased Audible, and Kindle+ Audio status!
    if (window.top === window.self && /amazon\.[a-z.]+\/(?:hz|gp)\/audible\/matchmaker/i.test(location.href)) {
      initAmazonMatchmakerEnhancer();
    }
  }

  function initAmazonMatchmakerEnhancer() {
    if (window.__mylibMatchmakerInitialized) return;
    window.__mylibMatchmakerInitialized = true;

    const mmItemsByKey = new Map(); // asin -> entry
    const mmDpCacheKey = 'mylib_mm_dp_probe_v1';
    let mmDpCache = {};
    try {
      mmDpCache = JSON.parse(sessionStorage.getItem(mmDpCacheKey) || '{}') || {};
    } catch (_) {
      mmDpCache = {};
    }
    const saveMmDpCache = () => {
      try {
        sessionStorage.setItem(mmDpCacheKey, JSON.stringify(mmDpCache));
      } catch (_) {}
    };

    let activeFilter = 'all'; // 'all' | 'candidates' | 'human_voice' | 'ku_audio' | 'ku_any' | 'on_mylib_need_audio' | 'on_mylib_any' | 'not_on_mylib' | 'have_audio'
    const mmScopeStorageKey = 'mylibrary_matchmaker_scope_v1';
    let mylibScopeFilter = 'all'; // 'all' | 'hide_have_audio' | 'hide_on_mylib' | 'only_on_mylib'
    try {
      const savedScope = sessionStorage.getItem(mmScopeStorageKey);
      if (savedScope && ['all', 'hide_have_audio', 'hide_on_mylib', 'only_on_mylib'].includes(savedScope)) {
        mylibScopeFilter = savedScope;
      }
    } catch (_) {}

    let isLoadingAllMore = false;
    let isDeepProbing = false;
    let deepProbeAborted = false;
    let pendingCheckQueue = [];
    let checkBatchInFlight = false;
    let isKuBatchRunning = false;
    let activeCheckingOutAsin = '';
    const MM_KU_BATCH_STORAGE_KEY = 'mylibrary_ku_batch_state_v1';

    function loadMmKuBatchState() {
      return new Promise((resolve) => {
        try {
          if (typeof chrome !== 'undefined' && chrome.storage && chrome.storage.local) {
            chrome.storage.local.get({ [MM_KU_BATCH_STORAGE_KEY]: null }, (res) => {
              resolve((res && res[MM_KU_BATCH_STORAGE_KEY]) || null);
            });
            return;
          }
        } catch (_) {}
        resolve(null);
      });
    }

    function saveMmKuBatchState(st) {
      return new Promise((resolve) => {
        try {
          if (typeof chrome !== 'undefined' && chrome.storage && chrome.storage.local) {
            if (!st) {
              chrome.storage.local.remove(MM_KU_BATCH_STORAGE_KEY, () => {
                refreshMmKuContinueButtonUI();
                resolve();
              });
            } else {
              st.updatedAt = Date.now();
              chrome.storage.local.set({ [MM_KU_BATCH_STORAGE_KEY]: st }, () => {
                refreshMmKuContinueButtonUI();
                resolve();
              });
            }
            return;
          }
        } catch (_) {}
        resolve();
      });
    }

    async function refreshMmKuContinueButtonUI() {
      const wrap = document.getElementById('mylib-mm-ku-in-progress-wrap');
      const lbl = document.getElementById('mylib-mm-ku-continue-lbl');
      if (!wrap || !lbl) return;
      const st = await loadMmKuBatchState();
      if (!st) {
        wrap.style.display = 'none';
        return;
      }
      const doneSet = new Set([...(st.borrowedAsins || []), ...(st.skippedAsins || [])]);
      const remCands = (st.candidates || []).filter((c) => c && c.asin && !doneSet.has(String(c.asin).toUpperCase()));
      const remGoal = Math.max(0, (st.totalGoal || 19) - (st.borrowedAsins || []).length);
      if (remGoal <= 0 || remCands.length === 0) {
        await saveMmKuBatchState(null);
        wrap.style.display = 'none';
        return;
      }
      const borrowedSoFar = (st.borrowedAsins || []).length;
      lbl.textContent = `▶ Continue In-Progress (${borrowedSoFar}/${st.totalGoal || 19} done · ${remGoal} left)`;
      wrap.style.display = 'inline-flex';
    }

    function injectMatchmakerStyles() {
      if (document.getElementById('mylib-matchmaker-styles')) return;
      const st = document.createElement('style');
      st.id = 'mylib-matchmaker-styles';
      st.textContent = `
        #mylib-matchmaker-toolbar {
          background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%);
          color: #f8fafc;
          border: 1px solid rgba(56, 189, 248, 0.45);
          border-radius: 12px;
          padding: 12px 16px;
          margin: 10px auto 16px auto;
          max-width: 1240px;
          box-shadow: 0 10px 28px rgba(0, 0, 0, 0.28);
          font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
          font-size: 13px;
        }
        .mylib-mm-pill {
          display: inline-flex;
          align-items: center;
          gap: 5px;
          padding: 5px 11px;
          border-radius: 999px;
          font-size: 12px;
          font-weight: 700;
          cursor: pointer;
          border: 1px solid rgba(148, 163, 184, 0.35);
          background: rgba(30, 41, 59, 0.85);
          color: #cbd5e1;
          transition: all 0.15s ease;
        }
        .mylib-mm-pill:hover {
          border-color: rgba(125, 211, 252, 0.7);
          color: #fff;
        }
        .mylib-mm-pill.active {
          box-shadow: 0 0 0 2px rgba(56, 189, 248, 0.45);
          color: #fff;
        }
        .mylib-mm-action-btn {
          display: inline-flex;
          align-items: center;
          gap: 5px;
          padding: 5px 11px;
          border-radius: 8px;
          font-size: 12px;
          font-weight: 700;
          cursor: pointer;
          border: 1px solid rgba(56, 189, 248, 0.55);
          background: rgba(14, 165, 233, 0.22);
          color: #e0f2fe;
        }
        .mylib-mm-action-btn:hover {
          background: rgba(14, 165, 233, 0.36);
        }
        .mylib-mm-action-btn:disabled {
          opacity: 0.55;
          cursor: default;
        }
        .mylib-mm-card-panel {
          margin: 8px 0 10px 0;
          padding: 8px 10px;
          border-radius: 10px;
          background: #0f172a;
          color: #f1f5f9;
          border: 1.5px solid #334155;
          font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
          font-size: 12px;
          line-height: 1.4;
          text-align: left;
          box-shadow: 0 4px 12px rgba(15, 23, 42, 0.16);
        }
        .mylib-mm-card-panel.state-have-audio {
          border-color: #22c55e;
          background: linear-gradient(135deg, #052e16 0%, #0f172a 100%);
        }
        .mylib-mm-card-panel.state-ku-audio {
          border-color: #f97316;
          background: linear-gradient(135deg, #431407 0%, #0f172a 100%);
        }
        .mylib-mm-card-panel.state-candidate {
          border-color: #38bdf8;
          background: linear-gradient(135deg, #0c4a6e 0%, #0f172a 100%);
        }
        .mylib-mm-tag {
          display: inline-flex;
          align-items: center;
          gap: 4px;
          padding: 2px 8px;
          border-radius: 999px;
          font-size: 11px;
          font-weight: 700;
          text-decoration: none !important;
          white-space: nowrap;
        }
        .mylib-mm-dimmed-buy .mm-buy-button {
          opacity: 0.5;
        }
        .mylib-mm-scope-pill {
          display: inline-flex;
          align-items: center;
          gap: 4px;
          padding: 3px 9px;
          border-radius: 999px;
          font-size: 11px;
          font-weight: 700;
          cursor: pointer;
          border: 1px solid rgba(148, 163, 184, 0.32);
          background: rgba(15, 23, 42, 0.72);
          color: #cbd5e1;
          transition: all 0.15s ease;
        }
        .mylib-mm-scope-pill:hover {
          border-color: rgba(125, 211, 252, 0.68);
          color: #fff;
        }
        .mylib-mm-scope-pill.active {
          background: rgba(56, 189, 248, 0.24);
          border-color: rgba(56, 189, 248, 0.85);
          color: #f0f9ff;
          box-shadow: 0 0 0 1px rgba(56, 189, 248, 0.35);
        }
        #mylib-mm-ku-tools-drawer {
          margin-top: 10px;
          padding: 10px 12px;
          border-radius: 10px;
          background: linear-gradient(135deg, rgba(67, 20, 7, 0.55) 0%, rgba(15, 23, 42, 0.92) 100%);
          border: 1px solid rgba(251, 146, 60, 0.55);
          display: none;
          flex-direction: column;
          gap: 8px;
        }
        .mylib-mm-ku-btn {
          display: inline-flex;
          align-items: center;
          gap: 5px;
          padding: 6px 11px;
          border-radius: 8px;
          font-size: 11.8px;
          font-weight: 700;
          cursor: pointer;
          transition: all 0.15s ease;
          white-space: nowrap;
        }
        .mylib-mm-ku-btn:disabled {
          opacity: 0.55;
          cursor: default;
        }
      `;
      (document.head || document.documentElement).appendChild(st);
    }

    function classifyEntry(entry) {
      const lib = entry.libResult || {};
      const aud = lib.audio_status || {};
      const probe = entry.dpProbe || {};

      const hasNasAudio = Boolean(aud.has_nas_audiobook);
      const purchasedAudible = Boolean(aud.purchased_on_audible);
      const inAudiblePlus = Boolean(aud.in_audible_plus);
      const alreadyHaveAudio = hasNasAudio || purchasedAudible;

      const isKuAudio = Boolean(aud.is_kindle_plus_audio || probe.is_kindle_plus_audio);
      const isKuAny = Boolean(aud.is_kindle_plus || probe.is_kindle_plus || isKuAudio);
      const hasNasEbook = Boolean(aud.has_nas_ebook || (lib.in_library && !hasNasAudio));
      const inMyLibraryAny = Boolean(hasNasAudio || hasNasEbook || lib.in_library);
      const onMyLibraryNeedAudio = Boolean(hasNasEbook && !alreadyHaveAudio);
      const notOnMyLibrary = !inMyLibraryAny;
      const kindleAsin = aud.avail_amazon_asin || probe.kindle_asin || '';
      const isVirtualVoice = /virtual\s+voice/i.test(entry.narrator || '');
      const isBuyCandidate = !alreadyHaveAudio && !isKuAudio;

      return {
        hasNasAudio,
        purchasedAudible,
        inAudiblePlus,
        alreadyHaveAudio,
        isKuAudio,
        isKuAny,
        hasNasEbook,
        inMyLibraryAny,
        onMyLibraryNeedAudio,
        notOnMyLibrary,
        kindleAsin,
        isVirtualVoice,
        isBuyCandidate,
        aud,
        probe
      };
    }

    function setMmKuStatusLine(html, borderColor) {
      const el = document.getElementById('mylib-mm-ku-status-line');
      if (!el) return;
      if (!html) {
        el.style.display = 'none';
        el.innerHTML = '';
        return;
      }
      el.style.display = 'block';
      el.style.borderColor = borderColor || 'rgba(251, 146, 60, 0.55)';
      el.innerHTML = html;
    }

    function refreshMatchmakerAllCardsCheck() {
      const allEntries = Array.from(mmItemsByKey.values());
      allEntries.forEach((e) => {
        if (!pendingCheckQueue.includes(e)) pendingCheckQueue.push(e);
      });
      pumpMyLibraryCheckQueue();
    }

    async function collectEligibleMatchmakerKuCandidates(mode) {
      const wantAnyKu = (mode === 'ku_any');
      const eligibleEntries = [];
      for (const entry of mmItemsByKey.values()) {
        const c = classifyEntry(entry);
        if (c.alreadyHaveAudio) continue;
        if (wantAnyKu ? !c.isKuAny : !c.isKuAudio) continue;
        eligibleEntries.push(entry);
      }

      // Ensure each eligible Matchmaker card has its paired Kindle Edition B0... ASIN resolved
      const out = [];
      const seenAsins = new Set();
      for (let i = 0; i < eligibleEntries.length; i++) {
        const ent = eligibleEntries[i];
        let c = classifyEntry(ent);
        if (!c.kindleAsin && (!ent.dpProbe || !ent.dpProbe.checked) && !deepProbeAborted) {
          setMmKuStatusLine(`⚡ Resolving paired Kindle Edition ASIN (${i + 1}/${eligibleEntries.length}): <strong>${escapeHtml(ent.title.slice(0, 42))}</strong>...`, 'rgba(56,189,248,0.55)');
          await probeSingleMatchmakerOfferOnAmazon(ent);
          c = classifyEntry(ent);
        }
        const borrowAsin = (c.kindleAsin || (ent.altAsins && ent.altAsins[0]) || ent.asin || '').trim().toUpperCase();
        if (!borrowAsin || !/^B[0-9A-Z]{9}$/.test(borrowAsin) || seenAsins.has(borrowAsin)) continue;
        seenAsins.add(borrowAsin);
        const catId = (ent.libResult && ent.libResult.matched_items && ent.libResult.matched_items[0] && ent.libResult.matched_items[0].id) || '';
        out.push({
          asin: borrowAsin,
          title: ent.title || borrowAsin,
          author: ent.author || '',
          has_audiobook: Boolean(c.isKuAudio),
          catalog_item_id: catId
        });
      }
      return out;
    }

    async function runMatchmakerKuBatchCheckout({ returnFirst = true, matchmakerOnly = false } = {}, btnEl = null) {
      if (isKuBatchRunning) return;
      const existingSt = await loadMmKuBatchState();
      if (returnFirst && !matchmakerOnly && existingSt && (existingSt.borrowedAsins || []).length > 0 && (existingSt.borrowedAsins || []).length < (existingSt.totalGoal || 19)) {
        const doneN = existingSt.borrowedAsins.length;
        const leftN = (existingSt.totalGoal || 19) - doneN;
        if (!window.confirm(
          `⚠️ You have an unfinished batch in progress (${doneN}/19 already borrowed — ${leftN} left)!\n\n` +
          `• Click CANCEL and use the green "▶ Continue In-Progress (${doneN}/19 done · ${leftN} left)" button to KEEP your ${doneN} borrowed book(s) and finish the remaining ${leftN}.\n` +
          `• Or click OK only if you want to RETURN everything and start a brand-new batch of 19.`
        )) {
          refreshMmKuContinueButtonUI();
          return;
        }
      }

      const isAnyKuTab = (activeFilter === 'ku_any');
      const sourceShelf = isAnyKuTab ? 'avail_ku' : 'avail_ku_audio';
      const targetDesc = matchmakerOnly
        ? `free Kindle+ ${isAnyKuTab ? '' : 'Audio '}titles on this Matchmaker page`
        : `next 19 free Kindle+ ${isAnyKuTab ? '' : 'Audio '}titles (prioritizing this Matchmaker page first, then MyLibrary's Kindle+ ${isAnyKuTab ? 'Available' : 'Audio Available'} shelf)`;
      const step2Txt = returnFirst
        ? '2. Return ALL currently active Kindle+ borrows & Audible+ loans\n'
        : '2. KEEP your currently borrowed Kindle+ books (no returns)\n';

      if (!window.confirm(
        'This will:\n' +
        '1. Sync newly added NAS audiobooks (U:\\Media\\Audiobooks) & clear downloaded titles\n' +
        step2Txt +
        `3. Borrow ${matchmakerOnly ? 'all eligible' : 'up to 19'} ${targetDesc} (strictly $0.00 free KU borrows only — never buys anything)\n\n` +
        'Proceed?'
      )) {
        return;
      }

      isKuBatchRunning = true;
      if (btnEl) btnEl.disabled = true;
      try {
        setMmKuStatusLine('🔄 Step 1/3: Syncing NAS Audiobooks (<code>U:\\Media\\Audiobooks</code>) &amp; clearing newly downloaded titles...', 'rgba(56,189,248,0.55)');
        await new Promise((resolve) => safeSendMessage({ type: 'RECONCILE_KU_AND_NAS_AUDIO' }, resolve));

        setMmKuStatusLine(`🔍 Step 2/3: Collecting ${escapeHtml(targetDesc)}...`, 'rgba(251,146,60,0.55)');
        const mmCandidates = await collectEligibleMatchmakerKuCandidates(isAnyKuTab ? 'ku_any' : 'ku_audio');
        const combined = [...mmCandidates];
        const seenAsins = new Set(combined.map((x) => x.asin));

        if (!matchmakerOnly) {
          const preferIds = mmCandidates.map((x) => x.catalog_item_id).filter(Boolean);
          const nextResp = await new Promise((resolve) => {
            safeSendMessage({
              type: 'FETCH_NEXT_KU_AUDIO_CANDIDATES',
              limit: 40,
              source: sourceShelf,
              preferIds
            }, resolve);
          });
          const extra = (nextResp && Array.isArray(nextResp.items)) ? nextResp.items : [];
          for (const item of extra) {
            const a = String(item.asin || '').trim().toUpperCase();
            if (!a || seenAsins.has(a)) continue;
            seenAsins.add(a);
            combined.push({
              asin: a,
              title: item.title || a,
              author: item.author || '',
              has_audiobook: Boolean(item.has_audiobook)
            });
          }
        }

        if (!combined.length) {
          await saveMmKuBatchState(null);
          setMmKuStatusLine('✅ No remaining eligible free Kindle+ Audio titles left to borrow!', 'rgba(74,222,128,0.65)');
          return;
        }

        const goalCount = matchmakerOnly ? Math.min(19, combined.length) : 19;
        await saveMmKuBatchState({
          shelf: `matchmaker_${sourceShelf}`,
          totalGoal: goalCount,
          returnsDone: !Boolean(returnFirst),
          borrowedAsins: [],
          skippedAsins: [],
          candidates: combined.map((c) => ({
            asin: String(c.asin || '').toUpperCase(),
            title: c.title || '',
            author: c.author || ''
          }))
        });

        const actionVerb = returnFirst ? 'Returning active KU borrows, then checking out' : 'Keeping current borrows &amp; checking out';
        setMmKuStatusLine(
          `⏳ Step 3/3: ${actionVerb} up to <strong>${goalCount}</strong> free <code>$0.00</code> Kindle+ title(s) (${mmCandidates.length} from Matchmaker${!matchmakerOnly ? ` + ${Math.max(0, combined.length - mmCandidates.length)} from MyLibrary shelf` : ''})... ` +
          `<span style="color:#94a3b8;">(If Amazon shows an "I am human" check, clear it in the opened tab to auto-resume.)</span>`,
          'rgba(251,146,60,0.65)'
        );

        const extResp = await new Promise((resolve) => {
          safeSendMessage({
            type: 'RETURN_AND_CHECKOUT_KU_AUDIO',
            returnFirst: Boolean(returnFirst),
            targetCount: goalCount,
            items: combined
          }, resolve);
        });

        const latest = (await loadMmKuBatchState()) || { totalGoal: goalCount, borrowedAsins: [], skippedAsins: [], candidates: combined };
        if (extResp) {
          if (extResp.returnedCount > 0 || Boolean(returnFirst)) latest.returnsDone = true;
          if (Array.isArray(extResp.borrowedItems)) {
            extResp.borrowedItems.forEach((b) => {
              const a = String((b && b.asin) || '').toUpperCase();
              if (a && !latest.borrowedAsins.includes(a)) latest.borrowedAsins.push(a);
            });
          }
          if (Array.isArray(extResp.skippedItems)) {
            extResp.skippedItems.forEach((s) => {
              const a = String((s && s.asin) || '').toUpperCase();
              if (a && !latest.skippedAsins.includes(a)) latest.skippedAsins.push(a);
            });
          }
        }

        const totalDoneNow = (latest.borrowedAsins || []).length;
        const stillLeft = Math.max(0, (latest.totalGoal || goalCount) - totalDoneNow);

        if (!extResp || !extResp.ok) {
          await saveMmKuBatchState(latest);
          setMmKuStatusLine(
            `⚠️ Paused (${totalDoneNow}/${latest.totalGoal || goalCount} borrowed — ${stillLeft} left): ${escapeHtml((extResp && extResp.error) || 'Stopped')}. Click <strong>▶ Continue In-Progress</strong> anytime to finish!`,
            'rgba(251,191,36,0.65)'
          );
          return;
        }

        if (stillLeft > 0 && extResp.stoppedReason && !extResp.hitBorrowLimit) {
          await saveMmKuBatchState(latest);
          setMmKuStatusLine(
            `⏸ Paused at <strong>${totalDoneNow}/${latest.totalGoal || goalCount}</strong> borrowed (${escapeHtml(extResp.stoppedReason)}). Click <strong>▶ Continue In-Progress</strong> to finish the rest!`,
            'rgba(251,191,36,0.65)'
          );
          return;
        }

        await saveMmKuBatchState(null);
        const retSummary = returnFirst ? `Returned <strong>${extResp.returnedCount || 0}</strong> previous borrow(s) &amp; ` : '';
        const stopExtra = extResp.stoppedReason ? ` <span style="color:#fcd34d;">(${escapeHtml(extResp.stoppedReason)})</span>` : '';
        setMmKuStatusLine(
          `✅ ${retSummary}Borrowed <strong>${extResp.borrowedCount || totalDoneNow}</strong> free Kindle+ audiobook title(s)!${stopExtra} Use the <strong>📋 Just Borrowed List</strong> below to Copy &amp; select them in Epubor Audible.`,
          'rgba(74,222,128,0.65)'
        );
        await loadAndRenderMmJustBorrowedPanel(true);
        refreshMatchmakerAllCardsCheck();
      } catch (err) {
        setMmKuStatusLine(`❌ Checkout error: ${escapeHtml(err && err.message ? err.message : String(err))}`, 'rgba(248,113,113,0.65)');
      } finally {
        isKuBatchRunning = false;
        if (btnEl) btnEl.disabled = false;
        refreshMmKuContinueButtonUI();
      }
    }

    async function continueMatchmakerKuBatch(btnEl) {
      if (isKuBatchRunning) return;
      const st = await loadMmKuBatchState();
      if (!st) {
        refreshMmKuContinueButtonUI();
        return;
      }
      const doneSet = new Set([...(st.borrowedAsins || []), ...(st.skippedAsins || [])]);
      const remCandidates = (st.candidates || []).filter((c) => c && c.asin && !doneSet.has(String(c.asin).toUpperCase()));
      const remTarget = Math.max(0, (st.totalGoal || 19) - (st.borrowedAsins || []).length);
      if (remTarget <= 0 || !remCandidates.length) {
        await saveMmKuBatchState(null);
        return;
      }
      const doReturnFirst = !Boolean(st.returnsDone) && (st.borrowedAsins || []).length === 0;
      isKuBatchRunning = true;
      if (btnEl) btnEl.disabled = true;
      try {
        setMmKuStatusLine(
          `▶ Continuing batch (${(st.borrowedAsins || []).length}/${st.totalGoal || 19} already borrowed — checking out remaining <strong>${remTarget}</strong> without returning your new borrows)...`,
          'rgba(52,211,153,0.65)'
        );
        const extResp = await new Promise((resolve) => {
          safeSendMessage({
            type: 'RETURN_AND_CHECKOUT_KU_AUDIO',
            returnFirst: doReturnFirst,
            targetCount: remTarget,
            items: remCandidates
          }, resolve);
        });
        const latest = (await loadMmKuBatchState()) || st;
        if (extResp) {
          if (doReturnFirst || extResp.returnedCount > 0) latest.returnsDone = true;
          if (Array.isArray(extResp.borrowedItems)) {
            extResp.borrowedItems.forEach((b) => {
              const a = String((b && b.asin) || '').toUpperCase();
              if (a && !latest.borrowedAsins.includes(a)) latest.borrowedAsins.push(a);
            });
          }
          if (Array.isArray(extResp.skippedItems)) {
            extResp.skippedItems.forEach((s) => {
              const a = String((s && s.asin) || '').toUpperCase();
              if (a && !latest.skippedAsins.includes(a)) latest.skippedAsins.push(a);
            });
          }
        }
        const totalDoneNow = (latest.borrowedAsins || []).length;
        const stillLeft = Math.max(0, (latest.totalGoal || 19) - totalDoneNow);
        if (!extResp || !extResp.ok || (stillLeft > 0 && extResp.stoppedReason && !extResp.hitBorrowLimit)) {
          await saveMmKuBatchState(latest);
          setMmKuStatusLine(
            `⏸ Paused at <strong>${totalDoneNow}/${latest.totalGoal || 19}</strong> borrowed (${escapeHtml((extResp && (extResp.stoppedReason || extResp.error)) || 'Stopped')}). Click <strong>▶ Continue In-Progress</strong> anytime to finish!`,
            'rgba(251,191,36,0.65)'
          );
          return;
        }
        await saveMmKuBatchState(null);
        setMmKuStatusLine(
          `✅ Batch complete! Total borrowed in this batch: <strong>${totalDoneNow}</strong>. Use the <strong>📋 Just Borrowed List</strong> below to Copy &amp; select them in Epubor Audible!`,
          'rgba(74,222,128,0.65)'
        );
        await loadAndRenderMmJustBorrowedPanel(true);
        refreshMatchmakerAllCardsCheck();
      } finally {
        isKuBatchRunning = false;
        if (btnEl) btnEl.disabled = false;
        refreshMmKuContinueButtonUI();
      }
    }

    async function loadAndRenderMmJustBorrowedPanel(autoOpen = false) {
      return new Promise((resolve) => {
        safeSendMessage({ type: 'FETCH_CURRENT_KU_BORROWED' }, (resp) => {
          const items = (resp && Array.isArray(resp.current_items)) ? resp.current_items : [];
          const cntEls = [
            document.getElementById('mm-cnt-just-borrowed-top'),
            document.getElementById('mm-cnt-just-borrowed-drawer')
          ];
          cntEls.forEach((el) => {
            if (el) el.textContent = String(items.length);
          });
          const panel = document.getElementById('mylib-mm-just-borrowed-panel');
          const listWrap = document.getElementById('mylib-mm-just-borrowed-rows');
          if (!panel || !listWrap) {
            resolve(items);
            return;
          }
          if (autoOpen) {
            panel.style.display = 'block';
          }
          if (!items.length) {
            listWrap.innerHTML = `<div style="color:#94a3b8; font-size:11.5px;">No active Kindle+ borrows recorded right now. Click <strong>🎧 Return All &amp; Get Next 19</strong> (or <strong>↻ Sync KU Updates</strong>) to populate this list.</div>`;
            resolve(items);
            return;
          }
          chrome.storage.local.get({ mylibrary_epubor_checked_asins: {} }, (stRes) => {
            const chkMap = (stRes && stRes.mylibrary_epubor_checked_asins) || {};
            listWrap.innerHTML = items.map((it, idx) => {
              const asin = String(it.asin || '').trim().toUpperCase();
              const fullTitle = String(it.title || asin);
              const shortCopy = fullTitle.split(':')[0].split('(')[0].trim() || fullTitle;
              const isOnNas = Boolean(it.in_mylibrary_audiobook);
              const isChecked = Boolean(chkMap[asin]);
              return (
                `<div style="display:flex; align-items:center; justify-content:space-between; gap:6px; padding:4px 8px; border-radius:7px; background:rgba(15,23,42,0.88); border:1px solid ${isOnNas ? 'rgba(34,197,94,0.5)' : 'rgba(148,163,184,0.28)'};">` +
                  `<label style="display:flex; align-items:center; gap:6px; min-width:0; flex:1; cursor:pointer;">` +
                    `<input type="checkbox" class="mylib-mm-epubor-chk" data-asin="${escapeHtml(asin)}" ${isChecked ? 'checked' : ''} style="accent-color:#34d399; cursor:pointer;">` +
                    `<span style="color:#94a3b8; font-weight:700; font-size:11px; flex-shrink:0;">#${idx + 1}</span>` +
                    `<span style="font-weight:700; font-size:11.8px; color:${isOnNas ? '#86efac' : '#f8fafc'}; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;" title="${escapeHtml(fullTitle + (it.author ? ' — ' + it.author : '') + ' (' + asin + ')')}">${escapeHtml(fullTitle)}</span>` +
                  `</label>` +
                  `<div style="display:flex; align-items:center; gap:5px; flex-shrink:0;">` +
                    (isOnNas ? `<span style="font-size:10.5px; font-weight:700; color:#4ade80; padding:1px 6px; border-radius:999px; background:rgba(22,163,74,0.22); border:1px solid rgba(74,222,128,0.45);">✓ On NAS</span>` : '') +
                    `<button type="button" class="mylib-mm-epubor-copy-btn" data-copy="${escapeHtml(shortCopy)}" title="Copy '${escapeHtml(shortCopy)}' to paste into Epubor Audible's Search book box" style="padding:2px 8px; border-radius:6px; font-size:11px; font-weight:700; cursor:pointer; background:rgba(56,189,248,0.2); border:1px solid rgba(56,189,248,0.55); color:#bae6fd;">Copy</button>` +
                  `</div>` +
                `</div>`
              );
            }).join('');

            listWrap.querySelectorAll('.mylib-mm-epubor-chk').forEach((cb) => {
              cb.addEventListener('change', () => {
                const a = cb.getAttribute('data-asin') || '';
                chrome.storage.local.get({ mylibrary_epubor_checked_asins: {} }, (cur) => {
                  const nextMap = Object.assign({}, (cur && cur.mylibrary_epubor_checked_asins) || {});
                  if (cb.checked) nextMap[a] = true;
                  else delete nextMap[a];
                  chrome.storage.local.set({ mylibrary_epubor_checked_asins: nextMap });
                });
              });
            });
            listWrap.querySelectorAll('.mylib-mm-epubor-copy-btn').forEach((btn) => {
              btn.addEventListener('click', () => {
                const txt = btn.getAttribute('data-copy') || '';
                if (navigator.clipboard && navigator.clipboard.writeText) {
                  navigator.clipboard.writeText(txt);
                }
                const prev = btn.textContent;
                btn.textContent = '✓ Copied';
                setTimeout(() => { btn.textContent = prev; }, 1200);
              });
            });
            resolve(items);
          });
        });
      });
    }

    function ensureMatchmakerToolbar() {
      if (document.getElementById('mylib-matchmaker-toolbar')) return;
      injectMatchmakerStyles();
      const anchor =
        document.querySelector('.mm-gallary-main') ||
        document.querySelector('.adbl-mm-gallery-core') ||
        document.getElementById('a-page');
      if (!anchor || !anchor.parentElement) return;

      const bar = document.createElement('div');
      bar.id = 'mylib-matchmaker-toolbar';
      bar.innerHTML = `
        <div style="display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px; margin-bottom:9px;">
          <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
            <span style="font-size:14px; font-weight:800; color:#38bdf8;">🎧 MyLibrary Audible Matchmaker Assistant</span>
            <span id="mylib-mm-probe-status" style="font-size:11.5px; color:#94a3b8;">Scanning Matchmaker offers...</span>
          </div>
          <div style="display:flex; align-items:center; gap:7px; flex-wrap:wrap;">
            <button type="button" id="mylib-mm-btn-just-borrowed-top" class="mylib-mm-action-btn" style="border-color:rgba(52,211,153,0.68); background:rgba(16,185,129,0.22); color:#a7f3d0;" title="Show/hide the numbered checklist of titles currently borrowed on Kindle+ with 1-click Copy buttons for finding them in Epubor Audible">
              📋 Just Borrowed List (<span id="mm-cnt-just-borrowed-top">0</span>)
            </button>
            <button type="button" id="mylib-mm-btn-load-all" class="mylib-mm-action-btn" title="Automatically click 'Load More...' until all of your Matchmaker offers are loaded and checked against MyLibrary">
              ⏬ Load All Offers
            </button>
            <button type="button" id="mylib-mm-btn-probe-ku" class="mylib-mm-action-btn" style="border-color:rgba(251,146,60,0.6); background:rgba(234,88,12,0.22); color:#fed7aa;" title="Check paired Amazon Kindle pages for unchecked offers to detect free Kindle+ &amp; Kindle+ w/ Audio">
              ⚡ Verify Live Kindle+ Status
            </button>
            <button type="button" id="mylib-mm-btn-export-csv" class="mylib-mm-action-btn" style="border-color:rgba(148,163,184,0.45); background:rgba(51,65,85,0.55); color:#e2e8f0;" title="Export scanned Matchmaker offers &amp; MyLibrary status to CSV">
              📄 Export CSV
            </button>
          </div>
        </div>
        <div style="display:flex; flex-wrap:wrap; align-items:center; gap:7px;">
          <button type="button" class="mylib-mm-pill active" data-mm-filter="all" title="Show all Matchmaker offers (respecting the MyLibrary Filter on the right)">
            All (<span id="mm-cnt-all">0</span>)
          </button>
          <button type="button" class="mylib-mm-pill" data-mm-filter="candidates" style="border-color:rgba(56,189,248,0.55); color:#bae6fd;" title="Offers you do NOT already own on NAS/Audible and that are NOT free in Kindle+ w/ Audio">
            🛒 Worth Considering (<span id="mm-cnt-candidates">0</span>)
          </button>
          <button type="button" class="mylib-mm-pill" data-mm-filter="human_voice" style="border-color:rgba(52,211,153,0.5); color:#a7f3d0;" title="Worth Considering offers narrated by a human narrator (excludes Virtual Voice)">
            🎙️ Human Narrator (<span id="mm-cnt-human">0</span>)
          </button>
          <button type="button" class="mylib-mm-pill" data-mm-filter="ku_audio" style="border-color:rgba(249,115,22,0.65); color:#fdba74;" title="Available FREE ($0.00) with Kindle+ Read &amp; Listen — click to filter &amp; open the Get Next 19 / KU Audio batch checkout tools!">
            ⚡🎧 Free in Kindle+ Audio (<span id="mm-cnt-ku-audio">0</span>)
          </button>
          <button type="button" class="mylib-mm-pill" data-mm-filter="ku_any" style="border-color:rgba(45,212,191,0.55); color:#5eead4;" title="In Kindle+ (ebook free; click to filter &amp; open Kindle+ batch tools)">
            ⚡ In Kindle+ (<span id="mm-cnt-ku-any">0</span>)
          </button>
          <button type="button" class="mylib-mm-pill" data-mm-filter="on_mylib_need_audio" style="border-color:rgba(56,189,248,0.55); color:#7dd3fc;" title="Books whose EPUB/PDF ebook is ALREADY on MyLibrary NAS, and you still need the Audiobook">
            📖 On MyLibrary · Need Audio (<span id="mm-cnt-mylib-need-audio">0</span>)
          </button>
          <button type="button" class="mylib-mm-pill" data-mm-filter="on_mylib_any" style="border-color:rgba(167,139,250,0.55); color:#ddd6fe;" title="Offers already on MyLibrary NAS (either Ebook or Audiobook)">
            📚 Already on MyLibrary (<span id="mm-cnt-on-mylib">0</span>)
          </button>
          <button type="button" class="mylib-mm-pill" data-mm-filter="not_on_mylib" style="border-color:rgba(148,163,184,0.45); color:#cbd5e1;" title="Cloud-only Kindle books NOT yet saved on your MyLibrary NAS (neither Ebook nor Audiobook)">
            ☁️ Not on MyLibrary (<span id="mm-cnt-not-mylib">0</span>)
          </button>
          <button type="button" class="mylib-mm-pill" data-mm-filter="have_audio" style="border-color:rgba(34,197,94,0.55); color:#86efac;" title="Books where you ALREADY have the Audiobook on your NAS or Purchased on Audible — skip buying!">
            ✅ Already Have Audiobook (<span id="mm-cnt-have-audio">0</span>)
          </button>
        </div>

        <div style="display:flex; flex-wrap:wrap; align-items:center; gap:6px; margin-top:8px; padding-top:8px; border-top:1px solid rgba(148,163,184,0.18);">
          <span style="font-size:11.5px; font-weight:700; color:#94a3b8; margin-right:2px;">MyLibrary Filter:</span>
          <button type="button" class="mylib-mm-scope-pill" data-mm-scope="all" title="Show all items in the selected category above">
            Show All
          </button>
          <button type="button" class="mylib-mm-scope-pill" data-mm-scope="hide_have_audio" title="Hide books where you ALREADY have the Audiobook in MyLibrary NAS or Purchased on Audible">
            🚫 Hide Already Have Audio (<span id="mm-scope-cnt-hide-audio">0</span> hidden)
          </button>
          <button type="button" class="mylib-mm-scope-pill" data-mm-scope="hide_on_mylib" title="Hide ALL books already on MyLibrary NAS (whether Ebook or Audiobook)">
            🚫 Hide Already on MyLibrary (<span id="mm-scope-cnt-hide-mylib">0</span> hidden)
          </button>
          <button type="button" class="mylib-mm-scope-pill" data-mm-scope="only_on_mylib" title="Show ONLY books that are already on your MyLibrary NAS">
            📚 Only Already on MyLibrary (<span id="mm-scope-cnt-only-mylib">0</span>)
          </button>
        </div>

        <div id="mylib-mm-ku-tools-drawer">
          <div style="display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px;">
            <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
              <span style="font-size:12.5px; font-weight:800; color:#fb923c;">⚡🎧 Kindle+ Audio Batch Tools</span>
              <span id="mylib-mm-ku-eligible-pill" style="font-size:11px; font-weight:700; padding:2px 8px; border-radius:999px; background:rgba(15,23,42,0.8); border:1px solid rgba(251,146,60,0.55); color:#fdba74;">
                0 eligible on Matchmaker
              </span>
              <button type="button" id="mylib-mm-ku-guide-btn" style="padding:2px 8px; border-radius:999px; font-size:11px; font-weight:700; cursor:pointer; background:rgba(56,189,248,0.16); border:1px solid rgba(56,189,248,0.48); color:#7dd3fc;" title="Show or hide quick cheat-sheet explaining each Kindle+ button">
                ? Button Guide
              </button>
            </div>
            <div style="display:flex; flex-wrap:wrap; align-items:center; gap:6px;">
              <span id="mylib-mm-ku-in-progress-wrap" style="display:none; align-items:center; gap:4px;">
                <button type="button" id="mylib-mm-btn-ku-continue" class="mylib-mm-ku-btn" style="background:linear-gradient(135deg, rgba(16,185,129,0.42), rgba(5,150,105,0.36)); border:1px solid rgba(52,211,153,0.92); color:#ecfdf5;" title="Continue your interrupted 19-book Kindle+ checkout right where it stopped (keeps already-borrowed books and checks out only the remaining slots)">
                  <span id="mylib-mm-ku-continue-lbl">▶ Continue In-Progress</span>
                </button>
                <button type="button" id="mylib-mm-btn-ku-clear-prog" class="mylib-mm-ku-btn" style="padding:6px 8px; background:rgba(148,163,184,0.18); border:1px solid rgba(148,163,184,0.45); color:#cbd5e1;" title="Discard saved partial-batch progress without returning or borrowing anything">
                  &times;
                </button>
              </span>
              <button type="button" id="mylib-mm-btn-ku-next-19" class="mylib-mm-ku-btn" style="background:linear-gradient(135deg, rgba(234,88,12,0.42), rgba(168,85,247,0.36)); border:1px solid rgba(251,146,60,0.88); color:#fff7ed;" title="1) Syncs U:\\Media\\Audiobooks, 2) returns ALL active Kindle+ borrows &amp; Audible+ loans, and 3) checks out the next 19 free $0.00 Kindle+ Audio books (starting with eligible Free in Kindle+ Audio titles on this Matchmaker page, then filling from MyLibrary's Kindle+ Audio Available shelf)">
                🎧 Return All &amp; Get Next 19
              </button>
              <button type="button" id="mylib-mm-btn-ku-page-only" class="mylib-mm-ku-btn" style="background:rgba(249,115,22,0.24); border:1px solid rgba(251,146,60,0.68); color:#fed7aa;" title="Borrow ONLY the eligible $0.00 Free in Kindle+ Audio titles shown on this Matchmaker page (keeps your existing KU borrows)">
                ⚡ Borrow Matchmaker Free Only (<span id="mm-cnt-ku-borrow-page">0</span>)
              </button>
              <button type="button" id="mylib-mm-btn-ku-topup-19" class="mylib-mm-ku-btn" style="background:rgba(16,185,129,0.22); border:1px solid rgba(52,211,153,0.68); color:#a7f3d0;" title="Keep your currently borrowed Kindle+ books (no returns) and borrow additional free $0.00 KU Audio books up to Amazon's 20-book limit">
                ➕ Top Up Next 19 (Keep Current)
              </button>
              <button type="button" id="mylib-mm-btn-just-borrowed-drawer" class="mylib-mm-ku-btn" style="background:rgba(16,185,129,0.24); border:1px solid rgba(52,211,153,0.72); color:#a7f3d0;" title="Show/hide the numbered checklist of titles currently borrowed on Kindle+ with 1-click Copy buttons for finding &amp; selecting them in Epubor Audible">
                📋 Just Borrowed (<span id="mm-cnt-just-borrowed-drawer">0</span>)
              </button>
              <button type="button" id="mylib-mm-btn-ku-clear-dl" class="mylib-mm-ku-btn" style="background:rgba(74,222,128,0.18); border:1px solid rgba(74,222,128,0.58); color:#86efac;" title="Scan U:\\Media\\Audiobooks on NAS for newly converted audiobooks, auto-fix -Author folder names &amp; .asin markers, and refresh all Matchmaker card badges">
                🧹 Clear Off Downloaded / Re-Match
              </button>
              <button type="button" id="mylib-mm-btn-ku-return-all" class="mylib-mm-ku-btn" style="background:rgba(244,63,94,0.18); border:1px solid rgba(244,63,94,0.58); color:#fda4af;" title="Return ALL currently active Kindle+ borrows on Amazon KU Central and remove active Audible+ loans without borrowing anything new">
                ↩ Return All Active KU
              </button>
              <button type="button" id="mylib-mm-btn-ku-sync" class="mylib-mm-ku-btn" style="background:rgba(56,189,248,0.18); border:1px solid rgba(56,189,248,0.55); color:#bae6fd;" title="Sync newly borrowed/returned Kindle+ titles from Amazon KU Central into MyLibrary">
                ↻ Sync KU Updates
              </button>
            </div>
          </div>
          <div id="mylib-mm-ku-quick-guide" style="display:none; font-size:11.5px; line-height:1.45; padding:8px 10px; border-radius:8px; background:rgba(2,6,23,0.85); border:1px solid rgba(56,189,248,0.38); color:#cbd5e1;">
            <div><strong style="color:#fed7aa;">🎧 Return All &amp; Get Next 19:</strong> Syncs <code>U:\Media\Audiobooks</code>, returns finished KU &amp; Audible+ loans, and borrows 19 free <code>$0.00</code> KU audiobooks (starting with Matchmaker's free KU Audio offers, then filling from MyLibrary's <em>Kindle+ Audio Available</em> shelf).</div>
            <div><strong style="color:#fed7aa;">⚡ Borrow Matchmaker Free Only:</strong> Borrows just the free <code>$0.00</code> KU Audio books on this Matchmaker page without returning your current KU books.</div>
            <div><strong style="color:#a7f3d0;">➕ Top Up Next 19 (Keep Current):</strong> Fills remaining open KU slots up to Amazon's 20-book limit without returning current borrows.</div>
            <div><strong style="color:#6ee7b7;">▶ Continue In-Progress:</strong> Appears automatically if a batch paused mid-run — finishes remaining slots without returning new borrows.</div>
            <div><strong style="color:#86efac;">🧹 Clear Off Downloaded / Re-Match:</strong> Click right after copying converted audiobooks into <code>U:\Media\Audiobooks</code> to mark them owned here and in MyLibrary.</div>
          </div>
          <div id="mylib-mm-ku-status-line" style="display:none; font-size:12px; padding:6px 10px; border-radius:8px; background:rgba(2,6,23,0.78); border:1px solid rgba(251,146,60,0.5); color:#f1f5f9;"></div>
        </div>

        <div id="mylib-mm-just-borrowed-panel" style="display:none; margin-top:10px; padding:10px 12px; border-radius:10px; background:rgba(2,6,23,0.92); border:1px solid rgba(52,211,153,0.55); color:#f1f5f9;">
          <div style="display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; margin-bottom:8px;">
            <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
              <strong style="font-size:12.5px; color:#6ee7b7;">📋 Just Borrowed / Active KU Loans for Epubor Audible</strong>
              <span style="font-size:11.3px; color:#94a3b8;">Click <strong>Copy</strong> on each row &amp; paste (<code>Ctrl+V</code>) into Epubor Audible's <em>Search book</em> box — tick the checkbox as you queue them!</span>
            </div>
            <div style="display:flex; align-items:center; gap:6px;">
              <button type="button" id="mylib-mm-just-borrowed-refresh" style="padding:2px 8px; border-radius:6px; font-size:11px; font-weight:700; cursor:pointer; background:rgba(56,189,248,0.18); border:1px solid rgba(56,189,248,0.5); color:#bae6fd;">↻ Refresh List</button>
              <button type="button" id="mylib-mm-just-borrowed-close" style="background:none; border:none; color:#94a3b8; cursor:pointer; font-size:16px; line-height:1;" title="Close list">&times;</button>
            </div>
          </div>
          <div id="mylib-mm-just-borrowed-rows" style="display:grid; grid-template-columns:repeat(auto-fill, minmax(330px, 1fr)); gap:5px; max-height:260px; overflow-y:auto; padding-right:4px;"></div>
        </div>
      `;
      anchor.parentElement.insertBefore(bar, anchor);

      const syncDrawerVisibility = () => {
        const drawer = document.getElementById('mylib-mm-ku-tools-drawer');
        if (drawer) {
          drawer.style.display = (activeFilter === 'ku_audio' || activeFilter === 'ku_any') ? 'flex' : 'none';
        }
        refreshMmKuContinueButtonUI();
      };

      const syncScopeButtonsUI = () => {
        bar.querySelectorAll('.mylib-mm-scope-pill').forEach((sp) => {
          sp.classList.toggle('active', sp.getAttribute('data-mm-scope') === mylibScopeFilter);
        });
      };
      syncScopeButtonsUI();

      bar.querySelectorAll('.mylib-mm-pill').forEach((btn) => {
        btn.addEventListener('click', () => {
          activeFilter = btn.getAttribute('data-mm-filter') || 'all';
          bar.querySelectorAll('.mylib-mm-pill').forEach((p) => p.classList.toggle('active', p === btn));
          syncDrawerVisibility();
          applyMatchmakerFilter();
        });
      });

      bar.querySelectorAll('.mylib-mm-scope-pill').forEach((sp) => {
        sp.addEventListener('click', () => {
          mylibScopeFilter = sp.getAttribute('data-mm-scope') || 'all';
          try { sessionStorage.setItem(mmScopeStorageKey, mylibScopeFilter); } catch (_) {}
          syncScopeButtonsUI();
          applyMatchmakerFilter();
        });
      });

      const guideBtn = document.getElementById('mylib-mm-ku-guide-btn');
      if (guideBtn) {
        guideBtn.addEventListener('click', () => {
          const g = document.getElementById('mylib-mm-ku-quick-guide');
          if (g) g.style.display = (g.style.display === 'none' ? 'block' : 'none');
        });
      }
      const next19Btn = document.getElementById('mylib-mm-btn-ku-next-19');
      if (next19Btn) {
        next19Btn.addEventListener('click', () => runMatchmakerKuBatchCheckout({ returnFirst: true, matchmakerOnly: false }, next19Btn));
      }
      const pageOnlyBtn = document.getElementById('mylib-mm-btn-ku-page-only');
      if (pageOnlyBtn) {
        pageOnlyBtn.addEventListener('click', () => runMatchmakerKuBatchCheckout({ returnFirst: false, matchmakerOnly: true }, pageOnlyBtn));
      }
      const topupBtn = document.getElementById('mylib-mm-btn-ku-topup-19');
      if (topupBtn) {
        topupBtn.addEventListener('click', () => runMatchmakerKuBatchCheckout({ returnFirst: false, matchmakerOnly: false }, topupBtn));
      }
      const contBtn = document.getElementById('mylib-mm-btn-ku-continue');
      if (contBtn) {
        contBtn.addEventListener('click', () => continueMatchmakerKuBatch(contBtn));
      }
      const clrProgBtn = document.getElementById('mylib-mm-btn-ku-clear-prog');
      if (clrProgBtn) {
        clrProgBtn.addEventListener('click', () => saveMmKuBatchState(null));
      }
      const toggleJustBorrowedPanel = () => {
        const p = document.getElementById('mylib-mm-just-borrowed-panel');
        if (!p) return;
        const willShow = (p.style.display === 'none' || !p.style.display);
        p.style.display = willShow ? 'block' : 'none';
        if (willShow) loadAndRenderMmJustBorrowedPanel(false);
      };
      const jbTopBtn = document.getElementById('mylib-mm-btn-just-borrowed-top');
      if (jbTopBtn) jbTopBtn.addEventListener('click', toggleJustBorrowedPanel);
      const jbDrwBtn = document.getElementById('mylib-mm-btn-just-borrowed-drawer');
      if (jbDrwBtn) jbDrwBtn.addEventListener('click', toggleJustBorrowedPanel);
      const jbRefBtn = document.getElementById('mylib-mm-just-borrowed-refresh');
      if (jbRefBtn) jbRefBtn.addEventListener('click', () => loadAndRenderMmJustBorrowedPanel(true));
      const jbClsBtn = document.getElementById('mylib-mm-just-borrowed-close');
      if (jbClsBtn) {
        jbClsBtn.addEventListener('click', () => {
          const p = document.getElementById('mylib-mm-just-borrowed-panel');
          if (p) p.style.display = 'none';
        });
      }
      loadAndRenderMmJustBorrowedPanel(false);

      const clrDlBtn = document.getElementById('mylib-mm-btn-ku-clear-dl');
      if (clrDlBtn) {
        clrDlBtn.addEventListener('click', () => {
          clrDlBtn.disabled = true;
          setMmKuStatusLine('🧹 Scanning <code>U:\\Media\\Audiobooks</code> on NAS, auto-fixing folder names &amp; <code>.asin</code> markers, and refreshing Matchmaker cards...', 'rgba(74,222,128,0.55)');
          safeSendMessage({ type: 'RECONCILE_KU_AND_NAS_AUDIO' }, (resp) => {
            clrDlBtn.disabled = false;
            if (resp && resp.ok) {
              setMmKuStatusLine('✅ NAS Audiobooks synced &amp; re-linked! Updating Matchmaker badges &amp; Just Borrowed list...', 'rgba(74,222,128,0.65)');
              loadAndRenderMmJustBorrowedPanel(false);
              refreshMatchmakerAllCardsCheck();
            } else {
              setMmKuStatusLine(`⚠️ Could not reconcile NAS Audiobooks: ${escapeHtml((resp && resp.error) || 'Error')}`, 'rgba(251,191,36,0.65)');
            }
          });
        });
      }
      const retAllBtn = document.getElementById('mylib-mm-btn-ku-return-all');
      if (retAllBtn) {
        retAllBtn.addEventListener('click', () => {
          if (!window.confirm('Return ALL currently active Kindle+ borrows on Amazon KU Central and remove active Audible+ loans?')) return;
          retAllBtn.disabled = true;
          setMmKuStatusLine('↩ Opening Amazon Kindle+ Central &amp; returning all active borrows...', 'rgba(244,63,94,0.55)');
          safeSendMessage({ type: 'RETURN_ALL_KU' }, (resp) => {
            retAllBtn.disabled = false;
            if (resp && resp.ok) {
              setMmKuStatusLine(`✅ Returned <strong>${resp.returnedCount || 0}</strong> active Kindle+ / Audible+ loan(s).${resp.stoppedReason ? ' ' + escapeHtml(resp.stoppedReason) : ''}`, 'rgba(74,222,128,0.65)');
            } else {
              setMmKuStatusLine(`⚠️ Return failed: ${escapeHtml((resp && resp.error) || 'Error')}`, 'rgba(251,191,36,0.65)');
            }
          });
        });
      }
      const syncKuBtn = document.getElementById('mylib-mm-btn-ku-sync');
      if (syncKuBtn) {
        syncKuBtn.addEventListener('click', () => {
          syncKuBtn.disabled = true;
          setMmKuStatusLine('↻ Sweeping latest Kindle+ Central borrows into MyLibrary...', 'rgba(56,189,248,0.55)');
          safeSendMessage({ type: 'SYNC_KU_HISTORY', incremental: true }, (resp) => {
            syncKuBtn.disabled = false;
            if (resp && resp.ok) {
              setMmKuStatusLine(`✅ Synced <strong>${resp.fetchedCount || 0}</strong> recent Kindle+ item(s) into MyLibrary! Refreshing badges...`, 'rgba(74,222,128,0.65)');
              refreshMatchmakerAllCardsCheck();
            } else {
              setMmKuStatusLine(`⚠️ KU Sync failed: ${escapeHtml((resp && resp.error) || 'Error')}`, 'rgba(251,191,36,0.65)');
            }
          });
        });
      }

      window.addEventListener('message', async (ev) => {
        if (!ev || !ev.data || ev.data.source !== 'MYLIBRARY_EXTENSION_PROGRESS') return;
        const txt = String(ev.data.text || '');
        const isWarn = ev.data.level === 'warn';
        setMmKuStatusLine(`${isWarn ? '⏸ ' : '⏳ '}${escapeHtml(txt)}`, isWarn ? 'rgba(251,191,36,0.7)' : 'rgba(56,189,248,0.55)');

        const st = await loadMmKuBatchState();
        if (st) {
          let changed = false;
          if (/^Returned\s+\d+\s+active Kindle\+/i.test(txt)) {
            st.returnsDone = true;
            changed = true;
          }
          const mChk = txt.match(/^Checking out\s+\d+\/\d+:\s*(.+?)\.\.\.$/i);
          if (mChk) {
            const snippet = mChk[1].trim().toLowerCase();
            const hit = (st.candidates || []).find((c) => c && c.title && c.title.toLowerCase().startsWith(snippet.slice(0, 18)));
            if (hit && hit.asin) activeCheckingOutAsin = String(hit.asin).toUpperCase();
          }
          const mBor = txt.match(/^Borrowed\s+\d+\/\d+(?:\s+\[([A-Z0-9]{10})\])?:/i);
          if (mBor) {
            st.returnsDone = true;
            const aCode = (mBor[1] || activeCheckingOutAsin || '').toUpperCase();
            if (aCode && !st.borrowedAsins.includes(aCode)) {
              st.borrowedAsins.push(aCode);
              changed = true;
            }
            activeCheckingOutAsin = '';
          }
          const mSkip = txt.match(/^Skipped\s+\[([A-Z0-9]{10})\]:/i);
          if (mSkip) {
            const sCode = mSkip[1].toUpperCase();
            if (sCode && !st.skippedAsins.includes(sCode)) {
              st.skippedAsins.push(sCode);
              changed = true;
            }
          }
          if (changed) await saveMmKuBatchState(st);
        }
      });

      const loadAllBtn = document.getElementById('mylib-mm-btn-load-all');
      if (loadAllBtn) {
        loadAllBtn.addEventListener('click', () => autoLoadAllMatchmakerOffers(loadAllBtn));
      }
      const probeBtn = document.getElementById('mylib-mm-btn-probe-ku');
      if (probeBtn) {
        probeBtn.addEventListener('click', () => runLiveKindlePlusProbePass(true));
      }
      const csvBtn = document.getElementById('mylib-mm-btn-export-csv');
      if (csvBtn) {
        csvBtn.addEventListener('click', exportMatchmakerCsv);
      }
    }

    function updateMatchmakerToolbarCounts() {
      let total = 0;
      let candidates = 0;
      let human = 0;
      let haveAudio = 0;
      let kuAudio = 0;
      let kuAudioEligible = 0;
      let kuAny = 0;
      let kuAnyEligible = 0;
      let onMylibAny = 0;
      let onMylibNeedAudio = 0;
      let notOnMylib = 0;
      let checkedCnt = 0;

      mmItemsByKey.forEach((entry) => {
        total += 1;
        if (entry.libResult) checkedCnt += 1;
        const c = classifyEntry(entry);
        if (c.alreadyHaveAudio) haveAudio += 1;
        if (c.inMyLibraryAny) onMylibAny += 1;
        if (c.onMyLibraryNeedAudio) onMylibNeedAudio += 1;
        if (c.notOnMyLibrary) notOnMylib += 1;
        if (c.isKuAudio) {
          kuAudio += 1;
          if (!c.alreadyHaveAudio) kuAudioEligible += 1;
        }
        if (c.isKuAny) {
          kuAny += 1;
          if (!c.alreadyHaveAudio) kuAnyEligible += 1;
        }
        if (c.isBuyCandidate) {
          candidates += 1;
          if (!c.isVirtualVoice) human += 1;
        }
      });

      const setTxt = (id, val) => {
        const el = document.getElementById(id);
        if (el) el.textContent = String(val);
      };
      setTxt('mm-cnt-all', total);
      setTxt('mm-cnt-candidates', candidates);
      setTxt('mm-cnt-human', human);
      setTxt('mm-cnt-have-audio', haveAudio);
      setTxt('mm-cnt-ku-audio', kuAudio);
      setTxt('mm-cnt-ku-any', kuAny);
      setTxt('mm-cnt-mylib-need-audio', onMylibNeedAudio);
      setTxt('mm-cnt-on-mylib', onMylibAny);
      setTxt('mm-cnt-not-mylib', notOnMylib);
      setTxt('mm-scope-cnt-hide-audio', haveAudio);
      setTxt('mm-scope-cnt-hide-mylib', onMylibAny);
      setTxt('mm-scope-cnt-only-mylib', onMylibAny);

      const isAnyKuTab = (activeFilter === 'ku_any');
      const eligCnt = isAnyKuTab ? kuAnyEligible : kuAudioEligible;
      setTxt('mm-cnt-ku-borrow-page', eligCnt);
      const eligPill = document.getElementById('mylib-mm-ku-eligible-pill');
      if (eligPill) {
        eligPill.textContent = isAnyKuTab
          ? `${kuAny} in Kindle+ on Matchmaker (${kuAnyEligible} missing audiobook)`
          : `${kuAudio} Free KU Audio on Matchmaker (${kuAudioEligible} missing audiobook)`;
      }

      const stEl = document.getElementById('mylib-mm-probe-status');
      if (stEl && !isDeepProbing && !isLoadingAllMore) {
        stEl.textContent = `Checked ${checkedCnt}/${total} offers · ${onMylibAny} on MyLibrary (${haveAudio} w/ audio) · ${kuAudio} free in KU Audio`;
      }
    }

    function applyMatchmakerFilter() {
      mmItemsByKey.forEach((entry) => {
        if (!entry.cardEl) return;
        const c = classifyEntry(entry);
        let show = true;
        if (activeFilter === 'candidates') show = c.isBuyCandidate;
        else if (activeFilter === 'human_voice') show = c.isBuyCandidate && !c.isVirtualVoice;
        else if (activeFilter === 'have_audio') show = c.alreadyHaveAudio;
        else if (activeFilter === 'ku_audio') show = c.isKuAudio;
        else if (activeFilter === 'ku_any') show = c.isKuAny;
        else if (activeFilter === 'on_mylib_need_audio') show = c.onMyLibraryNeedAudio;
        else if (activeFilter === 'on_mylib_any') show = c.inMyLibraryAny;
        else if (activeFilter === 'not_on_mylib') show = c.notOnMyLibrary;

        // Apply composable MyLibrary scope filter (unless the active category pill explicitly targets that exact subset)
        if (show && mylibScopeFilter !== 'all') {
          if (mylibScopeFilter === 'hide_have_audio' && activeFilter !== 'have_audio') {
            if (c.alreadyHaveAudio) show = false;
          } else if (mylibScopeFilter === 'hide_on_mylib' && activeFilter !== 'on_mylib_any' && activeFilter !== 'on_mylib_need_audio' && activeFilter !== 'have_audio') {
            if (c.inMyLibraryAny) show = false;
          } else if (mylibScopeFilter === 'only_on_mylib' && activeFilter !== 'not_on_mylib') {
            if (!c.inMyLibraryAny) show = false;
          }
        }
        entry.cardEl.style.display = show ? '' : 'none';
      });
      updateMatchmakerToolbarCounts();
    }

    function renderMatchmakerCard(entry) {
      if (!entry || !entry.upgradeBox) return;
      let panel = entry.upgradeBox.querySelector('.mylib-mm-card-panel');
      if (!panel) {
        panel = document.createElement('div');
        panel.className = 'mylib-mm-card-panel';
        const priceAnchor =
          entry.upgradeBox.querySelector('.adbl-upgrade-price') ||
          entry.upgradeBox.querySelector('.mm-upgrade-row');
        if (priceAnchor && priceAnchor.parentElement) {
          priceAnchor.parentElement.insertBefore(panel, priceAnchor);
        } else {
          entry.upgradeBox.appendChild(panel);
        }
      }

      panel.classList.remove('state-have-audio', 'state-ku-audio', 'state-candidate');
      entry.upgradeBox.classList.remove('mylib-mm-dimmed-buy');

      if (!entry.libResult) {
        panel.innerHTML = `<span style="color:#94a3b8;">⏳ Checking MyLibrary &amp; Kindle+ status...</span>`;
        return;
      }

      const baseUrl = (currentSettings.mylibraryBaseUrl || 'http://192.168.1.43:8080/mylibrary').replace(/\/+$/, '');
      const c = classifyEntry(entry);
      const aud = c.aud;
      const probe = c.probe;
      const tags = [];
      const notes = [];

      // 1. Primary Audiobook Ownership / Kindle+ Audio Status
      if (c.hasNasAudio) {
        panel.classList.add('state-have-audio');
        entry.upgradeBox.classList.add('mylib-mm-dimmed-buy');
        const nasQ = encodeURIComponent((aud.nas_audiobook && aud.nas_audiobook.title) || entry.title || entry.asin);
        const nasUrl = `${baseUrl}/?shelf=audiobooks&q=${nasQ}`;
        tags.push(
          `<a href="${escapeHtml(nasUrl)}" target="_blank" rel="noopener" class="mylib-mm-tag" style="background:#16a34a; color:#fff;" title="Already downloaded &amp; indexed in U:\\Media\\Audiobooks — click to open in MyLibrary">` +
          `✅🎧 Have NAS Audiobook ↗</a>`
        );
        notes.push(`<div style="color:#86efac; font-weight:700; margin-top:4px;">⚠ Skip upgrade — already in your NAS Audiobooks!</div>`);
      } else if (c.purchasedAudible) {
        panel.classList.add('state-have-audio');
        entry.upgradeBox.classList.add('mylib-mm-dimmed-buy');
        const audUrl = `${baseUrl}/?shelf=audible&q=${encodeURIComponent(entry.title || entry.asin)}`;
        tags.push(
          `<a href="${escapeHtml(audUrl)}" target="_blank" rel="noopener" class="mylib-mm-tag" style="background:#7e22ce; color:#f3e8ff;" title="Already purchased in your Audible account">` +
          `✅🎧 Purchased on Audible ↗</a>`
        );
      } else if (c.inAudiblePlus) {
        tags.push(
          `<span class="mylib-mm-tag" style="background:rgba(168,85,247,0.28); border:1px solid #c084fc; color:#e9d5ff;">` +
          `🎧 In Audible+ Loan</span>`
        );
      }

      if (c.isKuAudio) {
        if (!c.alreadyHaveAudio) {
          panel.classList.add('state-ku-audio');
          entry.upgradeBox.classList.add('mylib-mm-dimmed-buy');
        }
        const kuHref = c.kindleAsin ? `https://www.amazon.com/dp/${encodeURIComponent(c.kindleAsin)}` : `https://www.amazon.com/dp/${encodeURIComponent(entry.asin)}`;
        tags.push(
          `<a href="${escapeHtml(kuHref)}" target="_blank" rel="noopener" class="mylib-mm-tag" style="background:#ea580c; color:#fff;" title="Included FREE ($0.00) with Kindle+ Read &amp; Listen! Click to open the Kindle+ page.">` +
          `⚡🎧 FREE in Kindle+ w/ Audio ↗</a>`
        );
        if (!c.alreadyHaveAudio) {
          notes.push(`<div style="color:#fdba74; font-weight:700; margin-top:4px;">💡 Free via Kindle+ Read &amp; Listen — no need to buy ${escapeHtml(entry.upgradePrice || 'upgrade')}!</div>`);
        }
      } else if (c.isKuAny) {
        const kuHref = c.kindleAsin ? `https://www.amazon.com/dp/${encodeURIComponent(c.kindleAsin)}` : '';
        const stateBit = aud.ku_loan_state ? ` · ${aud.ku_loan_state}` : '';
        const tagInner = `⚡ Kindle+ Ebook${escapeHtml(stateBit)}`;
        tags.push(
          kuHref
            ? `<a href="${escapeHtml(kuHref)}" target="_blank" rel="noopener" class="mylib-mm-tag" style="background:rgba(20,184,166,0.25); border:1px solid #2dd4bf; color:#99f6e4;" title="Ebook is in Kindle+; Audible narration is a separate add-on">${tagInner} ↗</a>`
            : `<span class="mylib-mm-tag" style="background:rgba(20,184,166,0.25); border:1px solid #2dd4bf; color:#99f6e4;">${tagInner}</span>`
        );
      } else if (probe.checked) {
        tags.push(
          `<span class="mylib-mm-tag" style="background:rgba(51,65,85,0.7); color:#cbd5e1;" title="Verified on live Amazon Kindle product page: not in Kindle Unlimited">` +
          `Not in Kindle+</span>`
        );
      }

      if (!c.alreadyHaveAudio && !c.isKuAudio) {
        panel.classList.add('state-candidate');
        tags.unshift(
          `<span class="mylib-mm-tag" style="background:#0284c7; color:#fff;">` +
          `🛒 Missing Audiobook${entry.upgradePrice ? ' · ' + escapeHtml(entry.upgradePrice) : ''}</span>`
        );
      }

      // 2. NAS Ebook status
      const searchHref = `${baseUrl}/?q=${encodeURIComponent(entry.title || entry.asin)}`;
      if (c.hasNasEbook) {
        const eFmts = ((entry.libResult && entry.libResult.formats) || []).filter((f) => !['M4B', 'MP3', 'M4A'].includes(f)).join('/') || 'Ebook';
        tags.push(
          `<a href="${escapeHtml(searchHref)}" target="_blank" rel="noopener" class="mylib-mm-tag" style="background:rgba(56,189,248,0.2); border:1px solid rgba(56,189,248,0.5); color:#bae6fd;" title="You have the ebook on your NAS — click to view in MyLibrary">` +
          `📖 NAS ${escapeHtml(eFmts)} ↗</a>`
        );
      } else {
        tags.push(
          `<a href="${escapeHtml(searchHref)}" target="_blank" rel="noopener" class="mylib-mm-tag" style="background:rgba(71,85,105,0.45); color:#94a3b8;" title="No local ebook matched on NAS — click to search MyLibrary">` +
          `☁️ No NAS Ebook ↗</a>`
        );
      }

      // 3. Narrator & Series badges
      if (c.isVirtualVoice) {
        tags.push(
          `<span class="mylib-mm-tag" style="background:rgba(148,163,184,0.2); border:1px solid rgba(148,163,184,0.4); color:#cbd5e1;" title="AI-synthesized Virtual Voice narration">` +
          `🤖 Virtual Voice</span>`
        );
      }
      if (aud.price_dropped && aud.prev_matchmaker_price) {
        tags.push(
          `<span class="mylib-mm-tag" style="background:rgba(16,185,129,0.28); border:1px solid #34d399; color:#a7f3d0;" title="Matchmaker upgrade price dropped from ${escapeHtml(aud.prev_matchmaker_price)}">` +
          `↓ Was ${escapeHtml(aud.prev_matchmaker_price)}</span>`
        );
      }
      if (aud.series_title) {
        const posStr = aud.series_position ? ` #${aud.series_position}` : '';
        tags.push(
          `<span class="mylib-mm-tag" style="background:rgba(139,92,246,0.22); border:1px solid rgba(167,139,250,0.48); color:#ddd6fe;">` +
          `📚 ${escapeHtml(aud.series_title + posStr)}</span>`
        );
      }

      panel.innerHTML = `<div style="display:flex; flex-wrap:wrap; gap:5px; align-items:center;">${tags.join('')}</div>${notes.join('')}`;
    }

    function extractMatchmakerEntriesFromDom() {
      const upgradeRows = Array.from(document.querySelectorAll('.mm-upgrade-row[data-asin]'));
      const newOnes = [];

      upgradeRows.forEach((upgRow) => {
        const asin = (upgRow.getAttribute('data-asin') || '').trim().toUpperCase();
        if (!asin || mmItemsByKey.has(asin)) return;

        const upgradeBox = upgRow.closest('.adbl-mm-upgrade') || upgRow.parentElement;
        const cardEl = upgRow.closest('.a-column.a-span5') || upgRow.closest('.l-mm-upgrade') || upgradeBox;

        const titleEl = (cardEl && cardEl.querySelector(`[id="mm-title-${asin}"], [id^="mm-title-"], h4`)) || null;
        const title = (
          (titleEl && titleEl.textContent) ||
          upgRow.getAttribute('data-title') ||
          ''
        ).replace(/\s+/g, ' ').trim();
        if (!title) return;

        let author = '';
        let narrator = '';
        const bylineEl = upgradeBox ? upgradeBox.querySelector('span.a-color-secondary') : null;
        if (bylineEl) {
          const lines = (bylineEl.innerText || bylineEl.textContent || '')
            .split(/\r?\n/)
            .map((s) => s.replace(/\s+/g, ' ').trim())
            .filter(Boolean);
          for (const ln of lines) {
            if (/^by\s+/i.test(ln) && !author) {
              author = ln.replace(/^by\s+/i, '').trim();
            } else if (/^narrated\s+by\s+/i.test(ln) && !narrator) {
              narrator = ln.replace(/^narrated\s+by\s+/i, '').trim();
            }
          }
        }

        const upgPriceEl = cardEl ? cardEl.querySelector(`[id="mm-upgrade-price-${asin}"], [id^="mm-upgrade-price-"]`) : null;
        const listPriceEl = cardEl ? cardEl.querySelector(`[id="mm-list-price-${asin}"], [id^="mm-list-price-"]`) : null;
        const upgradePrice = upgPriceEl ? upgPriceEl.textContent.replace(/\s+/g, ' ').trim() : '';
        const listPrice = listPriceEl ? listPriceEl.textContent.replace(/\s+/g, ' ').trim() : '';

        // Also extract any paired ASIN inside data-play-audiosample-cloud-player JSON (`cloudPlayerUrl?asin=...&amazonAsin=...`)
        const altAsins = new Set();
        if (cardEl) {
          const sampleSpan = cardEl.querySelector('[data-play-audiosample-cloud-player]');
          if (sampleSpan) {
            const rawJson = sampleSpan.getAttribute('data-play-audiosample-cloud-player') || '';
            const matches = rawJson.match(/\b(B[0-9A-Z]{9})\b/gi) || [];
            matches.forEach((m) => {
              const up = m.toUpperCase();
              if (up !== asin) altAsins.add(up);
            });
          }
        }

        const cachedProbe = mmDpCache[asin] || null;
        if (cachedProbe && cachedProbe.kindle_asin) {
          altAsins.add(cachedProbe.kindle_asin);
        }

        const entry = {
          key: asin,
          asin,
          altAsins: Array.from(altAsins),
          isbn: (cachedProbe && cachedProbe.isbn) || '',
          title,
          author,
          narrator,
          upgradePrice,
          listPrice,
          upgRow,
          upgradeBox,
          cardEl,
          libResult: null,
          dpProbe: cachedProbe
        };

        mmItemsByKey.set(asin, entry);
        renderMatchmakerCard(entry);
        newOnes.push(entry);
      });

      return newOnes;
    }

    function queueEntriesForMyLibraryCheck(entries) {
      if (!entries || !entries.length) return;
      entries.forEach((e) => {
        if (!pendingCheckQueue.includes(e)) pendingCheckQueue.push(e);
      });
      pumpMyLibraryCheckQueue();
    }

    function pumpMyLibraryCheckQueue() {
      if (checkBatchInFlight || pendingCheckQueue.length === 0) return;
      checkBatchInFlight = true;
      const batch = pendingCheckQueue.splice(0, 25);

      const payload = batch.map((e) => ({
        key: e.key,
        asin: e.asin,
        alt_asins: e.altAsins,
        isbn: e.isbn || '',
        title: e.title,
        author: e.author,
        is_audible_query: true,
        wishlist_name: 'Audible Matchmaker'
      }));

      safeSendMessage({ type: 'CHECK_MYLIBRARY_BATCH', books: payload }, (resp) => {
        checkBatchInFlight = false;
        const batchFailed = !resp || resp.ok === false || !resp.data || resp.data.ok === false;
        if (batchFailed) {
          const retryable = batch.filter((e) => (e._checkRetryCount || 0) < 2);
          if (retryable.length > 0) {
            retryable.forEach((e) => { e._checkRetryCount = (e._checkRetryCount || 0) + 1; });
            pendingCheckQueue.unshift(...retryable);
            setTimeout(pumpMyLibraryCheckQueue, 2200);
            return;
          }
        }
        const results = (resp && resp.data && Array.isArray(resp.data.results)) ? resp.data.results : [];
        const byKey = new Map(results.map((r) => [String(r.key), r]));

        batch.forEach((e) => {
          e.libResult = byKey.get(e.key) || { in_library: false, audio_status: {} };
          renderMatchmakerCard(e);
        });
        updateMatchmakerToolbarCounts();
        applyMatchmakerFilter();

        if (pendingCheckQueue.length > 0) {
          pumpMyLibraryCheckQueue();
        } else {
          // Automatically kick off a gentle live Kindle+ probe for any visible items not yet checked in DB
          runLiveKindlePlusProbePass(false);
        }
      });
    }

    function parseKindlePlusSignalsFromDoc(doc) {
      const bodyTxt = (doc.body ? (doc.body.innerText || doc.body.textContent || '') : '').replace(/\s+/g, ' ');
      const buyboxEl = doc.getElementById('buybox') || doc.getElementById('rightCol') || doc.getElementById('centerCol') || doc.body;
      const buyboxTxt = (buyboxEl ? (buyboxEl.innerText || buyboxEl.textContent || '') : '').replace(/\s+/g, ' ');

      const hasKuLogo = Boolean(
        doc.querySelector('#ku-logo, .ku-logo, .a-icon-kindle-unlimited, img[alt*="Kindle Unlimited" i], img[alt*="Kindle+" i], img[src*="21I32Rj92SL"], img[src*="11zl3rerDjL"]')
      );
      const hasReadFreeBtn = /\b(Read for Free|Borrow for Free|Included with your Kindle Unlimited|Kindle Unlimited\s*\$0\.00)\b/i.test(buyboxTxt);
      const hasReadListenFree = /\b(Read and Listen for Free|Read & Listen for Free|with Audible Narration for \$0\.00|Audible Narration Included)\b/i.test(buyboxTxt) ||
        Boolean(doc.querySelector('img[src*="21I32Rj92SL"]'));

      return {
        is_kindle_plus: Boolean(hasKuLogo || hasReadFreeBtn || hasReadListenFree),
        is_kindle_plus_audio: Boolean(hasReadListenFree)
      };
    }

    async function probeSingleMatchmakerOfferOnAmazon(entry) {
      if (!entry || !entry.asin || deepProbeAborted) return null;
      if (mmDpCache[entry.asin] && mmDpCache[entry.asin].checked) {
        entry.dpProbe = mmDpCache[entry.asin];
        return entry.dpProbe;
      }

      try {
        const r1 = await fetch(`/dp/${encodeURIComponent(entry.asin)}`, {
          method: 'GET',
          credentials: 'same-origin'
        });
        if (!r1.ok || /\/ap\/signin|\/checkpoint\/|validatecaptcha/i.test(r1.url || '')) {
          deepProbeAborted = true;
          return null;
        }
        const html1 = await r1.text();
        if (/enter the characters you see below|api-services-support@amazon\.com/i.test(html1)) {
          deepProbeAborted = true;
          return null;
        }
        const doc1 = new DOMParser().parseFromString(html1, 'text/html');

        let kindleAsin = '';
        let printIsbn = '';
        let swatchSaysKu = false;

        const swatchLinks = Array.from(doc1.querySelectorAll('#tmmSwatches a[href*="/dp/"], #formats a[href*="/dp/"], .swatchElement a[href*="/dp/"]'));
        for (const a of swatchLinks) {
          const href = a.getAttribute('href') || '';
          const m = href.match(/\/dp\/([A-Z0-9]{10})(?:[/?&#]|$)/i);
          if (!m) continue;
          const code = m[1].toUpperCase();
          const boxTxt = ((a.closest('li, .swatchElement') || a).innerText || a.textContent || '').replace(/\s+/g, ' ');
          if (/tmm_kin_swatch|kindle/i.test(href + ' ' + boxTxt) && /^B[0-9A-Z]{9}$/.test(code) && code !== entry.asin) {
            if (!kindleAsin) kindleAsin = code;
            if (/kindle\s*unlimited|\$0\.00/i.test(boxTxt) || (a.closest('li, .swatchElement') || a).querySelector('.a-icon-kindle-unlimited')) {
              swatchSaysKu = true;
            }
          } else if (/^[0-9]{9}[0-9X]$/.test(code) && !printIsbn) {
            printIsbn = code;
          }
        }

        let isKu = swatchSaysKu;
        let isKuAudio = false;

        // Fetch the paired Kindle Edition product page to check "Read and Listen for Free" (Kindle+ w/ Audio)
        if (kindleAsin && !deepProbeAborted) {
          await new Promise((res) => setTimeout(res, 550));
          const r2 = await fetch(`/dp/${encodeURIComponent(kindleAsin)}`, {
            method: 'GET',
            credentials: 'same-origin'
          });
          if (r2.ok && !/\/ap\/signin|\/checkpoint\/|validatecaptcha/i.test(r2.url || '')) {
            const html2 = await r2.text();
            if (!/enter the characters you see below/i.test(html2)) {
              const doc2 = new DOMParser().parseFromString(html2, 'text/html');
              const sig = parseKindlePlusSignalsFromDoc(doc2);
              isKu = Boolean(isKu || sig.is_kindle_plus);
              isKuAudio = Boolean(sig.is_kindle_plus_audio);
            } else {
              deepProbeAborted = true;
            }
          }
        }

        const probeRes = {
          checked: true,
          kindle_asin: kindleAsin,
          isbn: printIsbn,
          is_kindle_plus: isKu,
          is_kindle_plus_audio: isKuAudio,
          ts: Date.now()
        };
        mmDpCache[entry.asin] = probeRes;
        saveMmDpCache();
        entry.dpProbe = probeRes;

        let needRecheck = false;
        if (kindleAsin && !entry.altAsins.includes(kindleAsin)) {
          entry.altAsins.push(kindleAsin);
          needRecheck = true;
        }
        if (printIsbn && !entry.isbn) {
          entry.isbn = printIsbn;
          needRecheck = true;
        }
        if (needRecheck && !(entry.libResult && entry.libResult.audio_status && entry.libResult.audio_status.has_nas_audiobook)) {
          queueEntriesForMyLibraryCheck([entry]);
        }
        return probeRes;
      } catch (_) {
        return null;
      }
    }

    async function runLiveKindlePlusProbePass(forceAllUnchecked) {
      if (isDeepProbing || deepProbeAborted) return;
      const targets = Array.from(mmItemsByKey.values()).filter((e) => {
        if (!e.libResult) return false;
        const aud = e.libResult.audio_status || {};
        if (aud.has_nas_audiobook || aud.purchased_on_audible || aud.is_kindle_plus_audio) return false;
        if (aud.availability_checked && !forceAllUnchecked) return false;
        if (e.dpProbe && e.dpProbe.checked) return false;
        return true;
      });
      if (!targets.length) return;

      isDeepProbing = true;
      const btn = document.getElementById('mylib-mm-btn-probe-ku');
      const stEl = document.getElementById('mylib-mm-probe-status');
      if (btn) btn.disabled = true;

      for (let i = 0; i < targets.length; i++) {
        if (deepProbeAborted) break;
        const ent = targets[i];
        if (stEl) {
          stEl.textContent = `⚡ Checking live Kindle+ Audio (${i + 1}/${targets.length}): ${ent.title.slice(0, 36)}...`;
        }
        await probeSingleMatchmakerOfferOnAmazon(ent);
        renderMatchmakerCard(ent);
        updateMatchmakerToolbarCounts();
        applyMatchmakerFilter();
        await new Promise((res) => setTimeout(res, 650));
      }

      isDeepProbing = false;
      if (btn) btn.disabled = false;
      updateMatchmakerToolbarCounts();
    }

    async function autoLoadAllMatchmakerOffers(btnEl) {
      if (isLoadingAllMore) {
        isLoadingAllMore = false;
        if (btnEl) btnEl.textContent = '⏬ Load All Offers';
        return;
      }
      isLoadingAllMore = true;
      if (btnEl) btnEl.textContent = '⏹ Stop Loading';
      const stEl = document.getElementById('mylib-mm-probe-status');

      for (let step = 0; step < 60 && isLoadingAllMore; step++) {
        const loadWrap = document.getElementById('adbl-mm-load-more');
        const cs = loadWrap ? window.getComputedStyle(loadWrap) : null;
        if (
          !loadWrap ||
          loadWrap.offsetParent === null ||
          !cs ||
          cs.display === 'none' ||
          cs.visibility === 'hidden' ||
          loadWrap.classList.contains('aok-hidden') ||
          loadWrap.classList.contains('a-hidden')
        ) {
          break;
        }
        const prevCnt = mmItemsByKey.size;
        const clickable = loadWrap.querySelector('input, button, a, .a-button-inner') || loadWrap;
        if (stEl) stEl.textContent = `⏬ Loading more Matchmaker offers (${prevCnt} loaded so far)...`;
        clickable.click();

        let grew = false;
        for (let w = 0; w < 16; w++) {
          await new Promise((res) => setTimeout(res, 350));
          const added = extractMatchmakerEntriesFromDom();
          if (added.length > 0) {
            queueEntriesForMyLibraryCheck(added);
            grew = true;
            break;
          }
        }
        if (!grew) break;
        await new Promise((res) => setTimeout(res, 450));
      }

      isLoadingAllMore = false;
      if (btnEl) btnEl.textContent = '✅ All Offers Loaded';
      updateMatchmakerToolbarCounts();
    }

    function exportMatchmakerCsv() {
      const cols = [
        'Title', 'Author', 'Narrator', 'Audible ASIN', 'Kindle ASIN', 'ISBN',
        'Upgrade Price', 'List Price', 'Have NAS Audiobook', 'Purchased on Audible',
        'Free in Kindle+ Audio', 'In Kindle+', 'Have NAS Ebook', 'Series'
      ];
      const rows = [cols];
      mmItemsByKey.forEach((e) => {
        const c = classifyEntry(e);
        const ser = c.aud.series_title ? `${c.aud.series_title}${c.aud.series_position ? ' #' + c.aud.series_position : ''}` : '';
        rows.push([
          e.title,
          e.author,
          e.narrator,
          e.asin,
          c.kindleAsin,
          e.isbn || ((e.libResult && e.libResult.primary_isbn) || ''),
          e.upgradePrice,
          e.listPrice,
          c.hasNasAudio ? 'YES' : 'NO',
          c.purchasedAudible ? 'YES' : 'NO',
          c.isKuAudio ? 'YES' : 'NO',
          c.isKuAny ? 'YES' : 'NO',
          c.hasNasEbook ? 'YES' : 'NO',
          ser
        ]);
      });
      const csv = rows
        .map((r) => r.map((v) => `"${String(v || '').replace(/"/g, '""')}"`).join(','))
        .join('\n');
      const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'mylibrary_audible_matchmaker.csv';
      a.click();
      URL.revokeObjectURL(url);
    }

    ensureMatchmakerToolbar();
    const initial = extractMatchmakerEntriesFromDom();
    if (initial.length > 0) {
      queueEntriesForMyLibraryCheck(initial);
    }
    updateMatchmakerToolbarCounts();

    let mmMutTimer = null;
    const mmObserver = new MutationObserver(() => {
      if (!isExtensionContextValid()) {
        mmObserver.disconnect();
        return;
      }
      if (mmMutTimer) clearTimeout(mmMutTimer);
      mmMutTimer = setTimeout(() => {
        ensureMatchmakerToolbar();
        const added = extractMatchmakerEntriesFromDom();
        if (added.length > 0) {
          queueEntriesForMyLibraryCheck(added);
        }
      }, 350);
    });
    if (document.body) {
      mmObserver.observe(document.body, { childList: true, subtree: true });
    }
  }

  function mountMycdDeviceCleanerBanner() {
    if (document.getElementById('mylibrary-mycd-cleaner-bar')) return;

    const KEEP_IDS = new Set([
      'A101329625FBGFO0QECXO', // JAMES's Kindle for Windows = PC (_8YLYgU)
      'A015285311F3W73S7EA31', // JAMES's 18th Android Device = Tab S11 (_RfOPZk)
      'A018607231PVOX7INFXHE', // JAMES's 12th Android Device = Galaxy S25 Ultra (_GNgiXh)
      'A0440102192GKG2EE19T3', // JAMES's 8th Android Device = Tab S8 Ultra (_vlEewv)
      'A02063483UBXG3PKOGGOX', // Jimmy's tablet = Tab A8
      'A05507311ZARZZO8ORYGN'  // JAMES's Main = Cloud Reader
    ]);
    const KEEP_NAMES = new Set([
      "james's kindle for windows",
      "jimmy's tab s11",
      "jimmy's galaxy s25 ultra",
      "jimmy's tab s8 ultra",
      "jimmy's tab a8",
      "james's kindle for web",
      "pc",
      "tab s11",
      "galaxy s25 ultra",
      "tab s8 ultra",
      "tab a8",
      "cloud reader"
    ]);

    const RENAME_BY_ID = {
      'A101329625FBGFO0QECXO': 'PC',
      'A015285311F3W73S7EA31': 'Tab S11',
      'A018607231PVOX7INFXHE': 'Galaxy S25 Ultra',
      'A0440102192GKG2EE19T3': 'Tab S8 Ultra',
      'A02063483UBXG3PKOGGOX': 'Tab A8',
      'A05507311ZARZZO8ORYGN': 'Cloud Reader'
    };
    const RENAME_BY_OLD_NAME = {
      "james's kindle for windows": 'PC',
      "james's 19th android device": 'Tab A8',
      "james's 12th android device": 'Galaxy S25 Ultra',
      "james's 8th android device": 'Tab S8 Ultra',
      "jimmy's tablet": 'Tab A8',
      "james's main": 'Cloud Reader'
    };

    const bar = document.createElement('div');
    bar.id = 'mylibrary-mycd-cleaner-bar';
    bar.style.cssText = 'position:fixed; bottom:18px; right:18px; z-index:2147483647; width:440px; background:linear-gradient(135deg,#0f172a,#1e293b); color:#f8fafc; border:2px solid #a855f7; border-radius:14px; padding:14px 16px; box-shadow:0 16px 40px rgba(0,0,0,0.65); font-family:system-ui,-apple-system,sans-serif; font-size:13px;';
    bar.innerHTML = `
      <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:8px;">
        <strong style="color:#d8b4fe; font-size:14px;">📚 MyLibrary Kindle Device Manager</strong>
        <button id="ml-mycd-close" style="background:transparent; border:none; color:#94a3b8; cursor:pointer; font-size:16px;">✕</button>
      </div>
      <div style="color:#cbd5e1; font-size:12px; line-height:1.45; margin-bottom:10px;">
        <strong>Active Devices Mapping:</strong><br>
        • <code>PC</code> (JAMES's Kindle for Windows)<br>
        • <code>Tab S11</code> (18th Android) &nbsp;• <code>Galaxy S25 Ultra</code> (12th Android)<br>
        • <code>Tab S8 Ultra</code> (8th Android) &nbsp;• <code>Tab A8</code> (Jimmy's tablet) &nbsp;• <code>Cloud Reader</code>
      </div>
      <div style="display:flex; gap:8px; flex-wrap:wrap;">
        <button id="ml-mycd-rename-btn" style="flex:1; background:linear-gradient(135deg,#0284c7,#0369a1); color:#fff; border:none; border-radius:8px; padding:8px 10px; font-weight:700; cursor:pointer; font-size:12px;">
          ✏️ Rename Active Devices on Amazon
        </button>
        <button id="ml-mycd-run-btn" style="flex:1; background:linear-gradient(135deg,#9333ea,#7e22ce); color:#fff; border:none; border-radius:8px; padding:8px 10px; font-weight:700; cursor:pointer; font-size:12px;">
          🚀 Deregister Unused Devices
        </button>
      </div>
      <div id="ml-mycd-status" style="margin-top:9px; font-size:12px; color:#38bdf8; display:none; max-height:160px; overflow-y:auto;"></div>
    `;
    document.body.appendChild(bar);
    document.getElementById('ml-mycd-close').onclick = () => bar.remove();

    document.getElementById('ml-mycd-rename-btn').onclick = async () => {
      const btn = document.getElementById('ml-mycd-rename-btn');
      const st = document.getElementById('ml-mycd-status');
      btn.disabled = true;
      st.style.display = 'block';
      st.innerHTML = '⏳ Renaming active devices on Amazon...';

      let csrf = window.csrfToken || '';
      if (!csrf) {
        const m = document.documentElement.innerHTML.match(/csrfToken\s*[=:]\s*["']([^"']+)["']/i);
        if (m) csrf = m[1];
      }

      try {
        const b1 = new URLSearchParams({
          activity: 'GetDevicesOverview',
          activityInput: JSON.stringify({ surfaceType: 'Desktop' }),
          clientId: 'MYCD_WebService',
          csrfToken: csrf
        });
        const r1 = await fetch('https://www.amazon.com/hz/mycd/digital-console/ajax', {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8' },
          body: b1.toString(),
          credentials: 'include'
        });
        const j1 = await r1.json();
        const rawDevs = ((j1.GetDevicesOverview || {}).deviceList || []);
        const kindleDevs = rawDevs.filter(d => ['KINDLE_APP', 'FIRE_TABLET', 'KINDLE'].includes(d.deviceFamily));

        let renamedCount = 0;
        const logs = [];

        for (const d of kindleDevs) {
          const aid = String(d.deviceAccountID || '').trim();
          const oldName = String(d.deviceName || '').trim();
          const targetName = RENAME_BY_ID[aid] || RENAME_BY_OLD_NAME[oldName.toLowerCase()];
          if (!targetName || oldName === targetName) continue;

          const dsn = d.deviceSerialNumber || '';
          const dt = d.deviceTypeID || '';
          let ok = false;

          // 1. Try MYCD ajax EditDeviceName / RenameDevice / UpdateDeviceName
          for (const actName of ['EditDeviceName', 'UpdateDeviceName', 'RenameDevice', 'SetDeviceName']) {
            try {
              const b = new URLSearchParams({
                activity: actName,
                activityInput: JSON.stringify({
                  deviceSerialNumber: dsn,
                  deviceType: dt,
                  deviceTypeID: dt,
                  deviceAccountId: aid,
                  deviceAccountID: aid,
                  deviceName: targetName,
                  newDeviceName: targetName,
                  surfaceType: 'Desktop'
                }),
                clientId: 'MYCD_WebService',
                csrfToken: csrf
              });
              const r = await fetch('https://www.amazon.com/hz/mycd/digital-console/ajax', {
                method: 'POST',
                headers: { 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8' },
                body: b.toString(),
                credentials: 'include'
              });
              const j = await r.json();
              const sub = j[actName] || j;
              if (r.status === 200 && (sub.success === true || j.success === true)) {
                ok = true;
                break;
              }
            } catch (_) { }
          }

          // 2. Fallback: click the "Edit" link next to the device name in the DOM table!
          if (!ok) {
            const rows = Array.from(document.querySelectorAll('tr, div, li')).filter(el => {
              const t = (el.innerText || '');
              return t.includes(oldName) && /edit/i.test(t) && t.length < 600;
            }).sort((a, b) => (a.innerText || '').length - (b.innerText || '').length);

            if (rows.length > 0) {
              const row = rows[0];
              const editLink = Array.from(row.querySelectorAll('a, button, span[role="button"], div[role="button"]'))
                .find(el => /^edit$/i.test((el.innerText || '').trim()));
              if (editLink) {
                editLink.click();
                await new Promise(r => setTimeout(r, 450));
                const input = row.querySelector('input[type="text"], input:not([type="hidden"]):not([type="checkbox"])')
                  || document.querySelector('input[value*="' + oldName.slice(0, 8) + '"], input[type="text"]');
                if (input) {
                  const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                  nativeSetter.call(input, targetName);
                  input.dispatchEvent(new Event('input', { bubbles: true }));
                  input.dispatchEvent(new Event('change', { bubbles: true }));
                  await new Promise(r => setTimeout(r, 250));
                  const saveBtn = Array.from(document.querySelectorAll('button, a, span[role="button"], div[role="button"], input[type="submit"]'))
                    .find(el => /^(save|submit|update|confirm)$/i.test((el.innerText || el.value || '').trim()) && el.offsetParent !== null);
                  if (saveBtn) {
                    saveBtn.click();
                    ok = true;
                    await new Promise(r => setTimeout(r, 700));
                  }
                }
              }
            }
          }

          if (ok) {
            renamedCount++;
            logs.push(`✓ ${oldName} → <strong>${targetName}</strong>`);
          } else {
            logs.push(`⚠ Could not auto-rename ${oldName} (click Edit next to it to paste "${targetName}")`);
          }
        }

        st.innerHTML = `<strong style="color:#4ade80;">✅ Renamed ${renamedCount} device(s)!</strong><br>` + logs.join('<br>');
      } catch (err) {
        st.innerHTML = `❌ Error: ${err}`;
      }
      btn.disabled = false;
    };

    document.getElementById('ml-mycd-run-btn').onclick = async () => {
      const btn = document.getElementById('ml-mycd-run-btn');
      const st = document.getElementById('ml-mycd-status');
      btn.disabled = true;
      st.style.display = 'block';
      st.innerHTML = '⏳ Extracting CSRF token and querying registered Kindle devices...';

      let csrf = window.csrfToken || '';
      if (!csrf) {
        const m = document.documentElement.innerHTML.match(/csrfToken\s*[=:]\s*["']([^"']+)["']/i);
        if (m) csrf = m[1];
      }
      if (!csrf) {
        st.innerHTML = '❌ Could not find csrfToken on page. Please refresh the page and sign in if prompted.';
        btn.disabled = false;
        return;
      }

      try {
        const b1 = new URLSearchParams({
          activity: 'GetDevicesOverview',
          activityInput: JSON.stringify({ surfaceType: 'Desktop' }),
          clientId: 'MYCD_WebService',
          csrfToken: csrf
        });
        const r1 = await fetch('https://www.amazon.com/hz/mycd/digital-console/ajax', {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8' },
          body: b1.toString(),
          credentials: 'include'
        });
        const j1 = await r1.json();
        const rawDevs = ((j1.GetDevicesOverview || {}).deviceList || []);
        const kindleDevs = rawDevs.filter(d => ['KINDLE_APP', 'FIRE_TABLET', 'KINDLE'].includes(d.deviceFamily));

        const toRemove = kindleDevs.filter(d => {
          const aid = String(d.deviceAccountID || '').trim();
          const dn = String(d.deviceName || '').trim().toLowerCase();
          const dtStr = String(d.deviceTypeString || '').trim().toLowerCase();
          if (dtStr.includes('cloud reader')) return false;
          return !KEEP_IDS.has(aid) && !KEEP_NAMES.has(dn);
        });

        st.innerHTML = `Found ${kindleDevs.length} Kindle devices (${toRemove.length} unused to deregister, ${kindleDevs.length - toRemove.length} active to keep)...`;

        // Also inspect loaded scripts on this MYCD page to find exact activity name for deregistering
        let discoveredActivity = 'DeregisterDevice';
        const scripts = Array.from(document.querySelectorAll('script[src]')).map(s => s.src);
        for (const u of scripts) {
          try {
            const txt = await (await fetch(u)).text();
            const actMatches = txt.match(/["']([A-Za-z0-9_]*[Dd]eregister[A-Za-z0-9_]*)["']/g);
            if (actMatches && actMatches.length) {
              console.log('[MyLibrary MYCD] Discovered deregister strings in bundle:', actMatches);
            }
          } catch (_) { }
        }

        let deregCount = 0;
        const logs = [];
        for (const d of toRemove) {
          const dsn = d.deviceSerialNumber || '';
          const dt = d.deviceTypeID || '';
          const aid = d.deviceAccountID || '';
          let ok = false;
          let lastErr = '';

          // Try candidate MYCD activity / param formats
          const attempts = [
            {
              url: 'https://www.amazon.com/hz/mycd/digital-console/ajax',
              body: new URLSearchParams({
                activity: 'DeregisterDevice',
                activityInput: JSON.stringify({
                  deviceSerialNumber: dsn,
                  deviceType: dt,
                  deviceTypeID: dt,
                  deviceAccountId: aid,
                  deviceAccountID: aid,
                  surfaceType: 'Desktop'
                }),
                clientId: 'MYCD_WebService',
                csrfToken: csrf
              })
            },
            {
              url: 'https://www.amazon.com/hz/mycd/ajax',
              body: new URLSearchParams({
                clientId: 'MYCD_WebService',
                csrfToken: csrf,
                data: JSON.stringify({
                  param: {
                    DeregisterDevice: {
                      deviceSerialNumber: dsn,
                      deviceType: dt,
                      deviceTypeID: dt,
                      deviceAccountId: aid,
                      deviceAccountID: aid
                    }
                  }
                })
              })
            },
            {
              url: 'https://www.amazon.com/hz/mycd/ajax',
              body: new URLSearchParams({
                clientId: 'MYCD_WebService',
                csrfToken: csrf,
                data: JSON.stringify({
                  param: {
                    Deregister: {
                      deviceSerialNumber: dsn,
                      deviceType: dt,
                      deviceAccountId: aid
                    }
                  }
                })
              })
            }
          ];

          for (const att of attempts) {
            try {
              const r = await fetch(att.url, {
                method: 'POST',
                headers: { 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8' },
                body: att.body.toString(),
                credentials: 'include'
              });
              const j = await r.json();
              const sub = j.DeregisterDevice || j.Deregister || j;
              if (r.status === 200 && (sub.success === true || j.success === true)) {
                ok = true;
                break;
              } else {
                lastErr = JSON.stringify(j).slice(0, 120);
              }
            } catch (e) {
              lastErr = String(e);
            }
          }

          if (ok) {
            deregCount++;
            logs.push(`✓ Deregistered: ${d.deviceName}`);
          } else {
            logs.push(`⚠ ${d.deviceName}: ${lastErr}`);
          }
          st.innerHTML = `Processed ${logs.length}/${toRemove.length} (${deregCount} deregistered)...<br>` + logs.slice(-5).join('<br>');
        }

        // If API attempts returned an error, auto-click the DOM Deregister buttons on /devicedetails!
        if (deregCount === 0 && toRemove.length > 0) {
          st.innerHTML += `<br>🔍 Clicking Deregister buttons on page for unused devices...`;
          let domClicked = 0;
          const allEls = Array.from(document.querySelectorAll('div, tr, li, section, article'));
          for (const d of toRemove) {
            const dn = (d.deviceName || '').trim();
            if (!dn) continue;
            // Find the smallest container holding this deviceName AND a Deregister button
            const matchingContainers = allEls.filter(el => {
              const t = (el.innerText || '');
              return t.includes(dn) && /deregister/i.test(t) && t.length < 900;
            }).sort((a, b) => (a.innerText || '').length - (b.innerText || '').length);

            if (matchingContainers.length > 0) {
              const box = matchingContainers[0];
              const dBtn = Array.from(box.querySelectorAll('button, a, span[role="button"], div[role="button"], input[type="button"], input[type="submit"]'))
                .find(b => /^deregister$/i.test((b.innerText || b.value || '').trim()));
              if (dBtn) {
                dBtn.click();
                await new Promise(r => setTimeout(r, 650));
                const confirmBtn = Array.from(document.querySelectorAll('button, a, span[role="button"], div[role="button"], input[type="button"], input[type="submit"]'))
                  .find(b => b !== dBtn && /^deregister$/i.test((b.innerText || b.value || '').trim()) && b.offsetParent !== null);
                if (confirmBtn) {
                  confirmBtn.click();
                  domClicked++;
                  await new Promise(r => setTimeout(r, 900));
                }
              }
            }
          }
          st.innerHTML = `<strong style="color:#4ade80;">✅ Done! Deregistered ${deregCount + domClicked} unused devices. Kept your 6 active devices!</strong><br>` + logs.join('<br>');
        } else {
          st.innerHTML = `<strong style="color:#4ade80;">✅ Done! Deregistered ${deregCount} unused devices. Kept your 6 active devices!</strong><br>` + logs.join('<br>');
        }
      } catch (err) {
        st.innerHTML = `❌ Error: ${err}`;
      }
      btn.disabled = false;
    };
  }

  // Listen for MyLibrary Kindle+ automation commands from background.js (top-level frame ONLY — never inside iframes!)
  if (window.top === window.self && typeof chrome !== 'undefined' && chrome.runtime && chrome.runtime.onMessage) {
    const showKuOverlayBanner = (text, bgColor) => {
      try {
        let el = document.getElementById('mylibrary-ku-runner-banner');
        if (!el) {
          el = document.createElement('div');
          el.id = 'mylibrary-ku-runner-banner';
          el.style.cssText = 'position:fixed;top:12px;right:12px;z-index:2147483647;max-width:460px;padding:10px 14px;border-radius:10px;font-family:system-ui,sans-serif;font-size:13px;font-weight:700;color:#fff;box-shadow:0 8px 24px rgba(0,0,0,0.45);border:1px solid rgba(251,146,60,0.75);';
          (document.body || document.documentElement).appendChild(el);
        }
        el.style.background = bgColor || 'rgba(15,23,42,0.95)';
        el.textContent = text;
      } catch (_) {}
    };

    const isAmazonCheckpointOrSignIn = () => {
      const href = (location.href || '').toLowerCase();
      const bodyTxt = (document.body ? (document.body.innerText || '') : '').toLowerCase();
      if (href.includes('/checkpoint/') || href.includes('/ap/signin') || href.includes('/errors/validatecaptcha')) {
        return true;
      }
      if (bodyTxt.includes('check the box to continue') || bodyTxt.includes('enter the characters you see below')) {
        return true;
      }
      return false;
    };

    chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
      if (!msg || !msg.type) return false;

      if (msg.type === 'KU_JOB_PROGRESS') {
        window.postMessage({
          source: 'MYLIBRARY_EXTENSION_PROGRESS',
          text: msg.text || '',
          level: msg.level || 'info'
        }, '*');
        sendResponse({ ok: true });
        return false;
      }

      if (msg.type === 'EXEC_SYNC_KU_HISTORY_ON_PAGE') {
        (async () => {
          try {
            if (isAmazonCheckpointOrSignIn()) {
              showKuOverlayBanner('⏸ MyLibrary KU Sweep paused — please clear Amazon verification; it will resume automatically.', 'rgba(180,83,9,0.96)');
              sendResponse({ ok: false, checkpoint: true });
              return;
            }
            const incremental = msg.incremental !== false;
            const stopAfterKnown = Math.max(1, parseInt(msg.stopAfterKnown || 5, 10));
            const knownKeysSet = new Set((msg.knownKeys || []).map((k) => String(k).toUpperCase()));
            const knownAsinsSet = new Set((msg.knownAsins || []).map((a) => String(a).toUpperCase()));

            const sendProg = (text) => {
              showKuOverlayBanner(text, 'rgba(15,23,42,0.95)');
              try { chrome.runtime.sendMessage({ type: 'KU_FORWARD_PROGRESS', originTabId: msg.originTabId, text }); } catch (_) {}
            };

            const parseContainerItems = (rootEl) => {
              const out = [];
              const nodes = rootEl.querySelectorAll('div.item[id^="item-"]');
              nodes.forEach((node) => {
                const asin = (node.id || '').replace(/^item-/i, '').trim().toUpperCase();
                if (!asin) return;
                let title = '';
                const hid = node.querySelector(`#itemTitle-${asin}`);
                if (hid && hid.textContent) title = hid.textContent.replace(/\s+/g, ' ').trim();
                if (!title) {
                  const img = node.querySelector('a.kuCoverImageLink img[alt]');
                  if (img) title = (img.getAttribute('alt') || '').replace(/,\s*\d+\s+of\s+\d+\s*$/i, '').replace(/\s+/g, ' ').trim();
                }
                if (!title) {
                  const sp = node.querySelector('.a-size-base-plus.a-text-bold');
                  if (sp) title = (sp.textContent || '').replace(/\s+/g, ' ').trim();
                }
                if (!title) return;
                let author = 'Unknown Author';
                const spans = node.querySelectorAll('.a-span5 span.a-size-base');
                for (const s of spans) {
                  const txt = (s.textContent || '').replace(/\s+/g, ' ').trim();
                  if (/^by\s+/i.test(txt)) {
                    author = txt.replace(/^by\s+/i, '').trim() || 'Unknown Author';
                    break;
                  }
                }
                const badgeImg = node.querySelector('img[alt*="Kindle+" i], img[src*="21I32Rj92SL"], img[src*="11zl3rerDjL"]');
                const badgeSrc = badgeImg ? (badgeImg.getAttribute('src') || '') : '';
                const hasAudiobook = /21I32Rj92SL/i.test(badgeSrc) || (badgeImg && badgeImg.naturalWidth > 70);
                const col3 = node.querySelector('.desktopThirdColumn');
                const col3Txt = col3 ? (col3.innerText || '') : (node.innerText || '');
                const dm = col3Txt.match(/Borrowed\s+on:\s*([^\n\r]+)/i);
                const borrowedOn = dm && dm[1] ? dm[1].trim() : '';
                const isReturned = /\bReturned\b/i.test(col3Txt) && !node.querySelector(`#returnActionContainer-${asin}:not(.aok-hidden)`);
                out.push({
                  asin,
                  title,
                  author,
                  has_audiobook: Boolean(hasAudiobook),
                  borrowed_on: borrowedOn,
                  status: isReturned ? 'Returned' : 'Current'
                });
              });
              return out;
            };

            // Try to extract CSRF token from live page DOM / HTML for fast same-origin POST /kindle-dbs/hz/ajax/getLoans
            let csrfToken = '';
            const metaCsrf = document.querySelector('meta[name="anti-csrftoken-a2z"], input[name="anti-csrftoken-a2z"]');
            if (metaCsrf) csrfToken = (metaCsrf.getAttribute('content') || metaCsrf.value || '').trim();
            if (!csrfToken) {
              const rawHtml = document.documentElement ? document.documentElement.innerHTML : '';
              for (const pat of [
                /anti-csrftoken-a2z["']?\s*[:=]\s*["']([^"']+)["']/i,
                /["']x-csrftoken["']\s*[:=]\s*["']([^"']+)["']/i,
                /&quot;csrfToken&quot;\s*:\s*&quot;([^&]+)&quot;/i,
                /"csrfToken"\s*:\s*"([^"]+)"/i,
                /csrfToken\s*[:=]\s*["']([^"']+)["']/i
              ]) {
                const m = rawHtml.match(pat);
                if (m && m[1]) {
                  csrfToken = m[1].trim();
                  break;
                }
              }
            }

            const collected = [];
            const seenKey = new Set();
            let consecutiveKnown = 0;
            let stoppedEarly = false;
            let pagesFetched = 0;

            const ingestBatch = (batch) => {
              for (const it of batch) {
                const keyUp = `${it.asin}|${it.borrowed_on}`.toUpperCase();
                if (seenKey.has(keyUp)) continue;
                seenKey.add(keyUp);
                collected.push(it);
                if (incremental && (knownKeysSet.has(keyUp) || (!it.borrowed_on && knownAsinsSet.has(it.asin)))) {
                  consecutiveKnown += 1;
                  if (consecutiveKnown >= stopAfterKnown) {
                    stoppedEarly = true;
                    return false;
                  }
                } else {
                  consecutiveKnown = 0;
                }
              }
              return true;
            };

            // Strategy A: Fast same-origin POST /kindle-dbs/hz/ajax/getLoans (from inside amazon.com!)
            let apiWorked = false;
            const maxPages = incremental ? 100 : 400;
            const parser = new DOMParser();
            for (let pageIdx = 0; pageIdx < maxPages; pageIdx++) {
              const startIndex = pageIdx * 20;
              const headers = {
                'Content-Type': 'application/json',
                'Accept': 'text/html, */*; q=0.01',
                'X-Requested-With': 'XMLHttpRequest'
              };
              if (csrfToken) headers['x-csrftoken'] = csrfToken;

              let r;
              try {
                r = await fetch('/kindle-dbs/hz/ajax/getLoans', {
                  method: 'POST',
                  headers,
                  credentials: 'include',
                  body: JSON.stringify({
                    programChannelPairs: [{ programName: 'KINDLE_UNLIMITED', channelName: 'ALL_YOU_CAN_READ' }],
                    includeActive: true,
                    includeExpired: true,
                    startIndex,
                    sortField: 'DATE',
                    sortDirection: 'DESCENDING',
                    queryToken: null
                  })
                });
              } catch (_) {
                break;
              }
              if (!r || !r.ok) {
                break;
              }
              const htmlChunk = await r.text();
              const docChunk = parser.parseFromString(htmlChunk, 'text/html');
              const batch = parseContainerItems(docChunk);
              if (!batch.length) {
                if (pageIdx > 0) apiWorked = true;
                break;
              }
              apiWorked = true;
              pagesFetched += 1;
              const keepGoing = ingestBatch(batch);
              const lastDate = batch[batch.length - 1] ? batch[batch.length - 1].borrowed_on : '';
              if (pagesFetched === 1 || pagesFetched % 3 === 0 || !keepGoing) {
                const audioCnt = collected.filter((x) => x.has_audiobook).length;
                sendProg(`📚 KU Sweep (API): page ${pagesFetched} — ${collected.length.toLocaleString()} titles (${audioCnt.toLocaleString()} w/ audio)${lastDate ? ', down to ' + lastDate : ''}...`);
              }
              if (!keepGoing || batch.length < 20) break;
              await new Promise((res) => setTimeout(res, 160));
            }

            // Strategy B: Fallback to real page infinite scrolling if API returned 400/403 (uses Amazon's own JS + token!)
            if (!apiWorked) {
              const scrollPass = async (passLabel) => {
                sendProg(`📚 KU Sweep (${passLabel}): scrolling Kindle+ Central...`);
                let prevDomCount = 0;
                let stagnantRounds = 0;
                for (let round = 0; round < 350; round++) {
                  if (isAmazonCheckpointOrSignIn()) {
                    return { checkpoint: true };
                  }
                  const domItems = parseContainerItems(document);
                  const keepGoing = ingestBatch(domItems);
                  pagesFetched = Math.max(pagesFetched, Math.ceil(domItems.length / 20));
                  const audioCnt = collected.filter((x) => x.has_audiobook).length;
                  const lastDate = domItems.length ? domItems[domItems.length - 1].borrowed_on : '';
                  if (round === 0 || round % 3 === 0 || !keepGoing) {
                    sendProg(`📚 KU Sweep (${passLabel}): ${collected.length.toLocaleString()} titles (${audioCnt.toLocaleString()} w/ audio)${lastDate ? ', at ' + lastDate : ''}...`);
                  }
                  if (!keepGoing) break;
                  if (domItems.length === prevDomCount) {
                    stagnantRounds += 1;
                    if (stagnantRounds >= 7) break;
                    // Gentle scroll nudge to re-trigger Amazon's IntersectionObserver
                    window.scrollTo(0, Math.max(0, document.body.scrollHeight - 600));
                    await new Promise((res) => setTimeout(res, 250));
                  } else {
                    stagnantRounds = 0;
                    prevDomCount = domItems.length;
                  }
                  window.scrollTo(0, document.body.scrollHeight);
                  await new Promise((res) => setTimeout(res, 1400));
                }
                return { checkpoint: false };
              };

              const p1 = await scrollPass('Newest-Oldest');
              if (p1.checkpoint) {
                sendResponse({ ok: false, checkpoint: true });
                return;
              }
              // On Full Sweep, also flip Sort to "Borrow Date: Oldest-Newest" to capture older history if Amazon caps single-pass scroll
              if (!incremental) {
                window.scrollTo(0, 0);
                await new Promise((res) => setTimeout(res, 500));
                const sortSel = document.querySelector('select[aria-label*="sortLoans" i], #sortLoansDropdown, select[id*="sort" i]');
                let switched = false;
                if (sortSel && sortSel.options) {
                  const oldOpt = Array.from(sortSel.options).find((o) => /oldest-newest/i.test(o.textContent || o.value || ''));
                  if (oldOpt) {
                    sortSel.value = oldOpt.value;
                    sortSel.dispatchEvent(new Event('change', { bubbles: true }));
                    switched = true;
                  }
                }
                if (!switched) {
                  const sortTrigger = Array.from(document.querySelectorAll('span.a-dropdown-prompt, span[data-action="a-dropdown-button"]'))
                    .find((el) => /newest-oldest/i.test((el.innerText || '').trim()));
                  if (sortTrigger) {
                    sortTrigger.click();
                    await new Promise((res) => setTimeout(res, 450));
                    const oldLink = Array.from(document.querySelectorAll('a.a-dropdown-link, li.a-dropdown-item a'))
                      .find((a) => /oldest-newest/i.test((a.innerText || '').trim()) && a.offsetParent !== null);
                    if (oldLink) {
                      oldLink.click();
                      switched = true;
                    }
                  }
                }
                if (switched) {
                  await new Promise((res) => setTimeout(res, 2200));
                  const p2 = await scrollPass('Oldest-Newest');
                  if (p2.checkpoint) {
                    sendResponse({ ok: false, checkpoint: true });
                    return;
                  }
                }
              }
            }

            const finalAudio = collected.filter((x) => x.has_audiobook).length;
            showKuOverlayBanner(`✅ Captured ${collected.length.toLocaleString()} KU titles (${finalAudio.toLocaleString()} w/ audio) — saving to MyLibrary...`, 'rgba(21,128,61,0.95)');
            sendResponse({
              ok: true,
              items: collected,
              pagesFetched,
              stoppedEarly,
              usedApi: apiWorked
            });
          } catch (err) {
            sendResponse({ ok: false, error: err ? err.message : 'KU sweep error on page' });
          }
        })();
        return true;
      }

      if (msg.type === 'EXEC_RETURN_ALL_KU_ON_PAGE') {
        (async () => {
          try {
            const sendProg = (text, level = 'info') => {
              showKuOverlayBanner(text, level === 'warn' ? 'rgba(180,83,9,0.96)' : 'rgba(15,23,42,0.95)');
              try {
                chrome.runtime.sendMessage({ type: 'KU_FORWARD_PROGRESS', originTabId: msg.originTabId, text, level });
              } catch (_) {}
            };

            if (isAmazonCheckpointOrSignIn()) {
              sendProg('⏸ MyLibrary KU Return paused — please clear Amazon verification; it will resume automatically.', 'warn');
              sendResponse({ ok: false, checkpoint: true });
              return;
            }
            // Switch Loan State dropdown to "Current" (supports both native <select> and Amazon AUI dropdown)
            const stateSel = document.querySelector('select[aria-label*="Loan State" i], #loanStateDropdown, select[name*="loanState" i], select[id*="loanState" i]');
            if (stateSel && stateSel.options) {
              const curOpt = Array.from(stateSel.options).find((o) => /current|active/i.test(o.textContent || o.value || ''));
              if (curOpt && stateSel.value !== curOpt.value) {
                sendProg('Switching Amazon Kindle+ filter to Current active borrows...');
                stateSel.value = curOpt.value;
                stateSel.dispatchEvent(new Event('change', { bubbles: true }));
                await new Promise((r) => setTimeout(r, 1800));
              }
            }
            // Also try Amazon's AUI dropdown trigger if no visible Return buttons yet
            if (!document.querySelector('div[id^="returnActionContainer-"]')) {
              const auiTrigger = Array.from(document.querySelectorAll('span.a-dropdown-prompt, span[data-action="a-dropdown-button"]'))
                .find((el) => /^(all|returned)$/i.test((el.innerText || '').trim()));
              if (auiTrigger) {
                auiTrigger.click();
                await new Promise((r) => setTimeout(r, 450));
                const curLink = Array.from(document.querySelectorAll('a.a-dropdown-link, li.a-dropdown-item a'))
                  .find((a) => /^current$/i.test((a.innerText || '').trim()) && a.offsetParent !== null);
                if (curLink) {
                  sendProg('Filtering Kindle+ Central to Current active borrows...');
                  curLink.click();
                  await new Promise((r) => setTimeout(r, 2000));
                }
              }
            }

            const returnedAsins = [];
            const failedAsins = [];
            let scrollNudges = 0;
            // Repeatedly find visible Return buttons on the page (up to 40 safety cap)
            for (let pass = 0; pass < 40; pass++) {
              if (isAmazonCheckpointOrSignIn()) {
                sendProg('⏸ MyLibrary KU Return paused — please clear Amazon verification; it will resume automatically.', 'warn');
                sendResponse({ ok: false, checkpoint: true, returnedAsins, failedAsins });
                return;
              }
              const containers = Array.from(document.querySelectorAll('div[id^="returnActionContainer-"]')).filter((c) => {
                if (c.classList.contains('aok-hidden')) return false;
                const st = window.getComputedStyle(c);
                return st && st.display !== 'none' && st.visibility !== 'hidden' && c.offsetParent !== null;
              });
              if (!containers.length) {
                if (scrollNudges < 2) {
                  scrollNudges += 1;
                  window.scrollTo(0, document.body.scrollHeight);
                  await new Promise((r) => setTimeout(r, 1400));
                  continue;
                }
                break;
              }

              let clickedAny = false;
              for (const box of containers) {
                const asin = (box.id || '').replace(/^returnActionContainer-/i, '').trim().toUpperCase();
                const btn = box.querySelector(`#returnButton-${asin} input.a-button-input, #returnButton-${asin}, input[type="submit"]`);
                if (!btn || btn.offsetParent === null) continue;
                const titleNode = document.getElementById(`itemTitle-${asin}`);
                const titleTxt = titleNode && titleNode.textContent ? titleNode.textContent.replace(/\s+/g, ' ').trim().slice(0, 42) : asin;
                sendProg(`↩ Returning Kindle+ borrow #${returnedAsins.length + 1}: ${titleTxt} (${asin})...`);
                btn.click();
                clickedAny = true;

                // Wait up to 8s for #successMessage-ASIN to appear or container to hide
                const succEl = document.getElementById(`successMessage-${asin}`);
                let confirmed = false;
                for (let w = 0; w < 24; w++) {
                  await new Promise((r) => setTimeout(r, 330));
                  if (succEl && !succEl.classList.contains('aok-hidden')) {
                    confirmed = true;
                    break;
                  }
                  if (box.classList.contains('aok-hidden') || box.offsetParent === null) {
                    confirmed = true;
                    break;
                  }
                }
                if (confirmed) {
                  returnedAsins.push(asin);
                  try {
                    chrome.runtime.sendMessage({ type: 'KU_BOOK_RETURNED', asin, originTabId: msg.originTabId });
                  } catch (_) {}
                } else {
                  failedAsins.push(asin);
                }
                await new Promise((r) => setTimeout(r, 650));
              }
              if (!clickedAny) break;
              await new Promise((r) => setTimeout(r, 700));
            }

            showKuOverlayBanner(`✅ Returned ${returnedAsins.length} active Kindle+ title(s).`, 'rgba(21,128,61,0.95)');
            sendResponse({ ok: true, returnedAsins, failedAsins, returnedCount: returnedAsins.length });
          } catch (err) {
            sendResponse({ ok: false, error: err ? err.message : 'Return failed' });
          }
        })();
        return true;
      }

      if (msg.type === 'EXEC_REMOVE_AUDIBLE_PLUS_LOANS_ON_PAGE') {
        (async () => {
          try {
            const sendProg = (text, level = 'info') => {
              showKuOverlayBanner(text, level === 'warn' ? 'rgba(180,83,9,0.96)' : 'rgba(15,23,42,0.95)');
              try {
                chrome.runtime.sendMessage({ type: 'KU_FORWARD_PROGRESS', originTabId: msg.originTabId, text, level });
              } catch (_) {}
            };

            const hrefLow = (location.href || '').toLowerCase();
            if (isAmazonCheckpointOrSignIn() || hrefLow.includes('/sign-in') || hrefLow.includes('/signin')) {
              sendResponse({ ok: true, skippedSignIn: true, removedAsins: [] });
              return;
            }

            const removedAsins = [];
            for (let pass = 0; pass < 35; pass++) {
              const rows = Array.from(document.querySelectorAll('div[id^="adbl-library-content-row-"], .adbl-library-content-row'));
              let targetBtn = null;
              let targetAsin = '';
              let targetTitle = '';
              for (const row of rows) {
                if (!row || row.offsetParent === null) continue;
                // Never touch purchased audiobooks that have a direct Download link
                if (row.querySelector('a[href*="/download" i], a[href*="cds.audible" i]')) continue;
                const btn = row.querySelector('button[data-testid="library-remove-book-button"], .return-book-button button');
                if (!btn || btn.offsetParent === null) continue;
                const btnTxt = (btn.innerText || btn.textContent || '').replace(/\s+/g, ' ').trim();
                if (!/^Remove$/i.test(btnTxt)) continue;
                const asinEl = row.querySelector('[data-asin]');
                targetAsin = (
                  row.getAttribute('data-asin') ||
                  (asinEl ? asinEl.getAttribute('data-asin') : '') ||
                  (row.id || '').replace(/^adbl-library-content-row-/i, '') ||
                  ''
                ).trim().toUpperCase();
                if (targetAsin && removedAsins.includes(targetAsin)) continue;
                const titleEl = Array.from(row.querySelectorAll('.bc-size-headline3, .bc-list-item a[href*="/pd/"], a[href*="/pd/"]'))
                  .find((a) => ((a.innerText || '').trim().length > 0));
                targetTitle = titleEl ? titleEl.innerText.replace(/\s+/g, ' ').trim().slice(0, 42) : (targetAsin || 'Audible+ Loan');
                targetBtn = btn;
                break;
              }
              if (!targetBtn) break;
              sendProg(`↩ Removing Audible+ loan #${removedAsins.length + 1}: ${targetTitle}${targetAsin ? ' (' + targetAsin + ')' : ''}...`);
              targetBtn.click();
              for (let w = 0; w < 18; w++) {
                await new Promise((r) => setTimeout(r, 250));
                if (!targetBtn.isConnected || targetBtn.offsetParent === null) break;
              }
              if (targetAsin) removedAsins.push(targetAsin);
              await new Promise((r) => setTimeout(r, 450));
            }

            if (removedAsins.length > 0) {
              showKuOverlayBanner(`✅ Removed ${removedAsins.length} active Audible+ loan(s).`, 'rgba(21,128,61,0.95)');
            }
            sendResponse({ ok: true, removedAsins, removedCount: removedAsins.length });
          } catch (err) {
            sendResponse({ ok: false, error: err ? err.message : 'Audible+ remove failed', removedAsins: [] });
          }
        })();
        return true;
      }

      if (msg.type === 'EXEC_SYNC_AUDIBLE_ON_PAGE') {
        (async () => {
          try {
            const sendProg = (text, level = 'info') => {
              showKuOverlayBanner(text, level === 'warn' ? 'rgba(180,83,9,0.96)' : 'rgba(15,23,42,0.95)');
              try {
                chrome.runtime.sendMessage({ type: 'KU_FORWARD_PROGRESS', originTabId: msg.originTabId, text, level });
              } catch (_) {}
            };

            const hrefLow = (location.href || '').toLowerCase();
            if (isAmazonCheckpointOrSignIn() || hrefLow.includes('/sign-in') || hrefLow.includes('/signin')) {
              sendProg('⏸ Audible sign-in required — please sign in in this Audible tab; sync will resume automatically.', 'warn');
              sendResponse({ ok: false, checkpoint: true });
              return;
            }

            const parseAudibleDoc = (rootDoc) => {
              const out = [];
              const rows = rootDoc.querySelectorAll('div[id^="adbl-library-content-row-"], .adbl-library-content-row');
              rows.forEach((row) => {
                const asinInput = row.querySelector('[data-asin]');
                let asin = (row.getAttribute('data-asin') || (asinInput ? asinInput.getAttribute('data-asin') : '') || '').trim().toUpperCase();
                const pdLinks = Array.from(row.querySelectorAll('a[href*="/pd/"], a[href*="/podcast/"]'));
                const hasPodcastHref = pdLinks.some((a) => {
                  const h = a.getAttribute('href') || '';
                  return /\/podcast\/|-Podcast\/[A-Z0-9]{10}/i.test(h);
                });
                const rowText = row.innerText || row.textContent || '';
                if (hasPodcastHref || /\bView\s+episodes\b|\bPodcast\s+episodes\b/i.test(rowText)) {
                  return;
                }
                // Skip locked/expired Audible Plus Catalog loans ("🔒 Unavailable" + "Remove")
                // Note: On DOMParser pages (page >= 2), row.innerText includes hidden .bc-hidden elements that contain "Download",
                // so inspect non-hidden badge/button elements directly rather than checking !/Download/.test(rowText)!
                const isInsideHidden = (el) => Boolean(el && el.closest && el.closest('.bc-hidden, [hidden], [aria-hidden="true"], script, style'));
                const badgeAndBtnEls = Array.from(
                  row.querySelectorAll('button, a.bc-button, span.bc-button-text, span.bc-text, [id*="unavailable" i], [class*="unavailable" i], [id*="remove-from-library" i]')
                ).filter((el) => !isInsideHidden(el));
                const hasUnavailableBadge =
                  Boolean(row.querySelector('input[name*="isUnavailable" i][value="true" i]')) ||
                  badgeAndBtnEls.some((el) => /^Unavailable$/i.test((el.textContent || '').replace(/\s+/g, ' ').trim()));
                if (hasUnavailableBadge) {
                  return;
                }
                const hasDownloadLink = Boolean(row.querySelector('a[href*="/download" i], a[href*="cds.audible" i]'));
                const hasRemoveFromLibraryBtn = badgeAndBtnEls.some((el) => /^Remove(\s+from\s+library)?$/i.test((el.textContent || '').replace(/\s+/g, ' ').trim()));
                if (hasRemoveFromLibraryBtn && !hasDownloadLink) {
                  return;
                }
                if (!asin) {
                  const pdLink = row.querySelector('a[href*="/pd/"]');
                  const mPd = pdLink && (pdLink.getAttribute('href') || '').match(/\/pd\/[^/?#]*?([A-Z0-9]{10})(?:[/?#]|$)/i);
                  if (mPd) asin = mPd[1].toUpperCase();
                }
                const titleEl = row.querySelector('.bc-size-headline3, a[href*="/pd/"]:not(:has(img)), .bc-list-item a[href*="/pd/"], .bc-text-bold');
                const authorEl = row.querySelector('.authorLabel a, li.authorLabel');
                const imgEl = row.querySelector('img.bc-pub-block, img');
                const isPlus = /Included in Plus|Audible Plus/i.test(rowText) || hasRemoveFromLibraryBtn;
                const isFinished = /\bFinished\b/i.test(rowText);
                const timeLeftMatch = rowText.match(/(\d+h\s*\d*m|\d+m)\s+left/i);
                const rawTitle = titleEl ? (titleEl.textContent || '').replace(/\s+/g, ' ').trim() : '';
                if (!rawTitle) return;
                const author = authorEl
                  ? (authorEl.textContent || '').replace(/^\s*By:\s*/i, '').replace(/\s+/g, ' ').trim() || 'Unknown Author'
                  : 'Unknown Author';
                out.push({
                  asin,
                  title: rawTitle,
                  authors: author,
                  item_type: 'AUDIBLE',
                  origin_type: isPlus ? 'AUDIBLE_PLUS' : 'AUDIBLE_PURCHASE',
                  is_kindle_plus: Boolean(isPlus),
                  badge_label: isPlus ? 'Audible+ (Plus Catalog)' : 'Purchased on Audible',
                  short_badge: isPlus ? 'Audible+' : 'Purchased on Audible',
                  cover_image_url: imgEl ? (imgEl.getAttribute('src') || '') : '',
                  percentage_read: isFinished ? 100 : (timeLeftMatch ? 50 : 0),
                  has_bookmarks: Boolean(isFinished || timeLeftMatch),
                  annotations_count: 0,
                  last_annotated_date: '',
                  notes_preview: isFinished ? 'Finished' : (timeLeftMatch ? timeLeftMatch[0] : ''),
                  web_reader_url: asin ? `https://www.audible.com/pd/${asin}` : ''
                });
              });
              return out;
            };

            // If landed on audible.com homepage without /library/titles (e.g. signed out banner), check sign-in link
            let firstRows = parseAudibleDoc(document);
            if (!firstRows.length && document.querySelector('a[href*="/sign-in"], a[href*="/ap/signin"]')) {
              sendProg('⏸ Please click Sign In on Audible in this tab — sync will auto-resume once your library loads.', 'warn');
              sendResponse({ ok: false, checkpoint: true });
              return;
            }

            const collected = [];
            const seen = new Set();
            const addBatch = (batch) => {
              let added = 0;
              for (const it of batch) {
                const k = (it.asin || it.title).toUpperCase();
                if (seen.has(k)) continue;
                seen.add(k);
                it.recency_rank = collected.length + 1;
                collected.push(it);
                added += 1;
              }
              return added;
            };

            addBatch(firstRows);
            let pagesFetched = 1;
            sendProg(`🎧 Audible Sweep: page 1 — ${collected.length} Audible title(s) found...`);

            const basePath = location.pathname.includes('/library/audiobooks') ? '/library/audiobooks' : '/library/titles';
            if (firstRows.length >= 50) {
              const parser = new DOMParser();
              for (let pageNum = 2; pageNum <= 50; pageNum++) {
                const r = await fetch(`${basePath}?pageSize=50&page=${pageNum}`, {
                  method: 'GET',
                  credentials: 'include'
                });
                if (!r.ok) break;
                const html = await r.text();
                const doc = parser.parseFromString(html, 'text/html');
                const batch = parseAudibleDoc(doc);
                if (!batch.length) break;
                const added = addBatch(batch);
                pagesFetched += 1;
                sendProg(`🎧 Audible Sweep: page ${pagesFetched} — ${collected.length} Audible title(s) found...`);
                if (added === 0 || batch.length < 50) break;
                await new Promise((res) => setTimeout(res, 180));
              }
            }

            const purchasedCnt = collected.filter((x) => x.origin_type === 'AUDIBLE_PURCHASE').length;
            showKuOverlayBanner(`✅ Captured ${collected.length} Audible title(s) (${purchasedCnt} Purchased) — comparing vs MyLibrary Audiobooks...`, 'rgba(21,128,61,0.95)');
            sendResponse({ ok: true, items: collected, pagesFetched, purchasedCount: purchasedCnt });
          } catch (err) {
            sendResponse({ ok: false, error: err ? err.message : 'Audible sweep failed' });
          }
        })();
        return true;
      }

      if (msg.type === 'EXEC_BORROW_KU_PRODUCT_ON_PAGE') {
        (async () => {
          try {
            const labelPrefix = msg.progressLabel ? `[${msg.progressLabel}] ` : '';
            if (isAmazonCheckpointOrSignIn()) {
              showKuOverlayBanner(`⏸ ${labelPrefix}Amazon verification required — please check "I am human" & Continue; MyLibrary will resume automatically.`, 'rgba(180,83,9,0.96)');
              sendResponse({ ok: true, status: 'checkpoint' });
              return;
            }
            const hrefLow = (location.href || '').toLowerCase();
            const bodyTxt = document.body ? (document.body.innerText || '') : '';

            if (hrefLow.includes('thankyoupage') && hrefLow.includes('kindle_unlimited')) {
              showKuOverlayBanner(`✅ ${labelPrefix}Confirmed borrowed via Kindle+!`, 'rgba(21,128,61,0.95)');
              sendResponse({ ok: true, status: 'confirmed' });
              return;
            }
            if (/return title to continue|maximum number of titles you can borrow/i.test(bodyTxt)) {
              showKuOverlayBanner(`⚠️ ${labelPrefix}Kindle+ 20-title borrow limit reached! Stopped safely.`, 'rgba(180,83,9,0.96)');
              sendResponse({ ok: true, status: 'limit_reached' });
              return;
            }

            const hasAmazonOopsModal = (txt) => {
              const oopsRe = /oops!\s*something went wrong|something went wrong\.\s*please return to the page and try again|we'?re sorry.*something went wrong/i;
              const modalOopsRe = /oops!\s*something went wrong|something went wrong|please return to the page and try again|unable to process your request/i;
              const modals = document.querySelectorAll('.a-popover-modal, .a-modal-scroller, [role="dialog"], .a-alert-error');
              for (const m of modals) {
                if (m.closest('.aok-hidden, [aria-hidden="true"]')) continue;
                const st = window.getComputedStyle(m);
                if (!st || st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') < 0.05) continue;
                const rect = m.getBoundingClientRect();
                if (!(rect.width > 10 && rect.height > 10 && rect.bottom > 0 && rect.right > 0)) continue;
                const mTxt = (m.innerText || '').trim();
                if (mTxt && modalOopsRe.test(mTxt)) return true;
              }
              return oopsRe.test(txt || '');
            };

            // Strictly find ONLY a free $0.00 Kindle Unlimited / Kindle+ borrow button (NEVER any Buy/paid button!)
            const forbiddenRe = /\b(buy|purchase|1-click|order|cart|credit|pay|subscribe|trial|join)\b|\$[1-9]\d*/i;
            const allowedLabelRe = /^(add to library|read and listen for free|read for free|borrow for free)(\s*\(\$0\.00\))?$/i;

            const getBtnLabel = (el) => {
              // On Amazon AUI buttons (<span class="a-button-inner"><input class="a-button-input"><span class="a-button-text">Add to library</span></span>),
              // always prefer the visible .a-button-text sibling or aria-labelledby target before input.value (which defaults to "Submit").
              const ann = el.parentElement && el.parentElement.querySelector('.a-button-text');
              if (ann && ann.innerText && ann.innerText.trim()) {
                return ann.innerText.replace(/\s+/g, ' ').trim();
              }
              const labelledBy = (el.getAttribute('aria-labelledby') || '').trim();
              if (labelledBy) {
                const txt = labelledBy.split(/\s+/).map((id) => {
                  const n = document.getElementById(id);
                  return n ? (n.innerText || n.textContent || '').trim() : '';
                }).filter(Boolean).join(' ').replace(/\s+/g, ' ').trim();
                if (txt) return txt;
              }
              const aria = (el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
              if (aria) return aria;
              const inner = (el.innerText || '').replace(/\s+/g, ' ').trim();
              if (inner) return inner;
              const val = (el.value || '').replace(/\s+/g, ' ').trim();
              return (val && val.toLowerCase() !== 'submit') ? val : '';
            };

            const isVisible = (el) => {
              if (!el) return false;
              const st = window.getComputedStyle(el);
              if (!st || st.display === 'none' || st.visibility === 'hidden') return false;
              const rect = el.getBoundingClientRect();
              return (rect.width > 0 && rect.height > 0) || el.offsetParent !== null;
            };

            const hasKuContext = (el) => {
              let node = el;
              for (let depth = 0; depth < 7 && node; depth++) {
                const txt = (node.innerText || '').toLowerCase();
                if (
                  txt.includes('kindle unlimited') ||
                  txt.includes('kindle+') ||
                  txt.includes('included with your membership') ||
                  txt.includes('read and listen for free') ||
                  txt.includes('$0.00') ||
                  node.querySelector('img[src*="21I32Rj92SL"], img[src*="11zl3rerDjL"], img[alt*="Kindle+"]')
                ) {
                  return true;
                }
                node = node.parentElement;
              }
              return false;
            };

            const findVisibleBorrowButton = () => {
              // 1. Check explicit Amazon borrow submit inputs first, then outer button wrappers
              const prioritySelectors = [
                '#borrow-button input[type="submit"]',
                'input[name="submit.borrow"]',
                '#borrow-button',
                '#ku-borrow-button',
                '#kindle-unlimited-borrow-button'
              ];
              for (const sel of prioritySelectors) {
                const cand = document.querySelector(sel);
                if (!cand || !isVisible(cand)) continue;
                const lbl = getBtnLabel(cand);
                if (forbiddenRe.test(lbl)) continue;
                if (allowedLabelRe.test(lbl) || hasKuContext(cand)) {
                  return { btn: cand, label: lbl || 'Add to library' };
                }
              }

              // 2. Fallback scan of visible buttons matching exact free KU borrow text + KU container context
              const allCands = Array.from(document.querySelectorAll('input[type="submit"], button, a.a-button-text, span.a-button-inner input'));
              for (const cand of allCands) {
                if (!isVisible(cand)) continue;
                const lbl = getBtnLabel(cand);
                if (!lbl || forbiddenRe.test(lbl)) continue;
                if (allowedLabelRe.test(lbl) && hasKuContext(cand)) {
                  return { btn: cand, label: lbl };
                }
              }
              return null;
            };

            const isPurchasedOwned = /you purchased this item on|order details|already purchased/i.test(bodyTxt);

            if (msg.verifyOnly === true) {
              if (hasAmazonOopsModal(bodyTxt)) {
                showKuOverlayBanner(`⚠️ ${labelPrefix}Amazon error ("Oops! Something went wrong") — borrow did NOT succeed.`, 'rgba(180,83,9,0.96)');
                sendResponse({ ok: true, status: 'oops_error', error: 'Amazon "Oops! Something went wrong" modal' });
                return;
              }
              const stillHasBtn = findVisibleBorrowButton();
              if (!stillHasBtn && !isPurchasedOwned && /added to your library|you borrowed this|you have borrowed this title|borrowed through kindle unlimited|successfully borrowed|return (?:this )?title|\bread now\b|\blisten now\b/i.test(bodyTxt)) {
                showKuOverlayBanner(`✅ ${labelPrefix}Confirmed borrowed via Kindle+!`, 'rgba(21,128,61,0.95)');
                sendResponse({ ok: true, status: 'confirmed' });
                return;
              }
              sendResponse({ ok: true, status: 'not_confirmed' });
              return;
            }

            if (hasAmazonOopsModal(bodyTxt)) {
              showKuOverlayBanner(`⚠️ ${labelPrefix}Amazon error ("Oops! Something went wrong") — borrow did NOT succeed.`, 'rgba(180,83,9,0.96)');
              sendResponse({ ok: true, status: 'oops_error', error: 'Amazon "Oops! Something went wrong" modal' });
              return;
            }

            const foundBtn = findVisibleBorrowButton();
            const targetBtn = foundBtn ? foundBtn.btn : null;
            const targetLabel = foundBtn ? foundBtn.label : '';

            if (!targetBtn) {
              // Check if an Audible format tab loaded and #tmmSwatches has a paired Kindle Edition link
              const kinSwatch = document.querySelector('#tmmSwatches a[href*="tmm_kin_swatch"][href*="/dp/"], #formats a[href*="tmm_kin_swatch"][href*="/dp/"]');
              if (kinSwatch) {
                const mKin = (kinSwatch.getAttribute('href') || '').match(/\/dp\/(B[0-9A-Z]{9})(?:[/?&#]|$)/i);
                const kAsin = mKin ? mKin[1].toUpperCase() : '';
                if (kAsin && kAsin !== String(msg.asin || '').toUpperCase()) {
                  sendResponse({ ok: true, status: 'switch_to_kindle_asin', kindleAsin: kAsin });
                  return;
                }
              }

              const isExplicitKuLoan = !isPurchasedOwned && /you borrowed this (?:book|title|item)|you have borrowed this title|borrowed through kindle unlimited/i.test(bodyTxt);
              if (isExplicitKuLoan) {
                showKuOverlayBanner(`ℹ️ ${labelPrefix}Active Kindle+ loan already in your library.`, 'rgba(30,64,175,0.95)');
                sendResponse({ ok: true, status: 'already_borrowed', isActiveKuBorrow: true });
                return;
              }
              if (isPurchasedOwned || /\bread now\b|already in your kindle library/i.test(bodyTxt)) {
                showKuOverlayBanner(`⏭ ${labelPrefix}Already own Kindle ebook (Amazon hides free KU borrow) — skipping to next.`, 'rgba(71,85,105,0.95)');
                sendResponse({ ok: true, status: 'already_owned_ebook' });
                return;
              }
              showKuOverlayBanner(`⏭ ${labelPrefix}Not available for free Kindle+ borrow — skipping safely.`, 'rgba(71,85,105,0.95)');
              sendResponse({ ok: true, status: 'not_in_ku' });
              return;
            }

            showKuOverlayBanner(`📥 ${labelPrefix}Borrowing for free (${targetLabel})...`, 'rgba(15,23,42,0.95)');
            targetBtn.click();

            // Briefly check if an inline borrow-limit or Amazon error modal pops up without page navigation
            await new Promise((r) => setTimeout(r, 1600));
            const afterTxt = document.body ? (document.body.innerText || '') : '';
            if (/return title to continue|maximum number of titles you can borrow/i.test(afterTxt)) {
              showKuOverlayBanner(`⚠️ ${labelPrefix}Kindle+ 20-title borrow limit reached! Stopped safely.`, 'rgba(180,83,9,0.96)');
              sendResponse({ ok: true, status: 'limit_reached' });
              return;
            }
            if (hasAmazonOopsModal(afterTxt)) {
              showKuOverlayBanner(`⚠️ ${labelPrefix}Amazon error ("Oops! Something went wrong") — borrow did NOT succeed.`, 'rgba(180,83,9,0.96)');
              sendResponse({ ok: true, status: 'oops_error', error: 'Amazon "Oops! Something went wrong" modal' });
              return;
            }
            sendResponse({ ok: true, status: 'clicked', buttonText: targetLabel });
          } catch (err) {
            sendResponse({ ok: false, status: 'error', error: err ? err.message : 'Borrow step error' });
          }
        })();
        return true;
      }

      return false;
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();

