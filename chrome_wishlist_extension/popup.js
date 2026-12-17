const DEFAULT_SETTINGS = {
  mylibraryBaseUrl: 'http://192.168.1.43:8080/mylibrary',
  annasArchiveUrl: '',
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

function updateAnnasUiVisibility(annasUrl) {
  const clean = normalizeAnnasUrl(annasUrl);
  const headingEl = document.getElementById('popup-heading');
  if (headingEl) {
    headingEl.textContent = clean ? "📚 MyLibrary + Anna's Archive" : '📚 MyLibrary Companion';
  }
  const clearBtn = document.getElementById('btn-clear-annas');
  if (clearBtn) {
    clearBtn.style.display = clean ? '' : 'none';
  }
  const quickAnnas = document.getElementById('quick-annas-link');
  if (quickAnnas) {
    if (clean) {
      quickAnnas.style.display = '';
      quickAnnas.href = `${clean}/`;
      quickAnnas.textContent = `↗ Open Anna's Archive (${clean.replace(/^https?:\/\//i, '')})`;
    } else {
      quickAnnas.style.display = 'none';
      quickAnnas.removeAttribute('href');
    }
  }
  const badgeAnnas = document.getElementById('badge-annas-site');
  if (badgeAnnas) {
    if (clean) {
      badgeAnnas.style.display = 'inline-flex';
      badgeAnnas.href = `${clean}/`;
    } else {
      badgeAnnas.style.display = 'none';
      badgeAnnas.removeAttribute('href');
    }
  }
}

function renderCustomSitesList(customSites) {
  const listEl = document.getElementById('custom-sites-list');
  if (!listEl) return;
  listEl.innerHTML = '';

  const sites = Array.isArray(customSites) ? customSites : [];
  sites.forEach((site, idx) => {
    const hostClean = String(site.hostPattern || '').replace(/^https?:\/\//i, '').replace(/\/.*$/, '');
    const pathClean = site.pathPattern ? (site.pathPattern.startsWith('/') ? site.pathPattern : `/${site.pathPattern}`) : '/';
    const siteHref = `https://${hostClean}${pathClean}`;
    const row = document.createElement('div');
    row.className = 'custom-site-item';
    row.innerHTML = `
      <a href="${siteHref}" target="_blank" rel="noopener" class="site-badge" title="Open ${siteHref} in a new tab">
        ✓ <strong>${site.name || hostClean}</strong> <span style="color:#cbd5e1;">(${hostClean})</span> ↗
      </a>
      <button type="button" class="custom-site-del" data-idx="${idx}">✕ Remove</button>
    `;
    listEl.appendChild(row);
  });

  listEl.querySelectorAll('.custom-site-del').forEach((btn) => {
    btn.addEventListener('click', () => {
      const idx = parseInt(btn.getAttribute('data-idx'), 10);
      chrome.storage.sync.get({ customSites: [] }, (items) => {
        const next = (Array.isArray(items.customSites) ? items.customSites : []).filter((_, i) => i !== idx);
        chrome.storage.sync.set({ customSites: next }, () => {
          renderCustomSitesList(next);
        });
      });
    });
  });
}

document.addEventListener('DOMContentLoaded', () => {
  const libInput = document.getElementById('mylibrary-url');
  const annasInput = document.getElementById('annas-url');
  const showZlibCheckbox = document.getElementById('show-zlib');
  const zlibWrap = document.getElementById('zlib-url-wrap');
  const zlibInput = document.getElementById('zlib-url');
  const statusEl = document.getElementById('status-msg');
  const quickMylib = document.getElementById('quick-mylib-link');

  function saveAllSettings(customStatusMsg) {
    const mylibraryBaseUrl = libInput.value.trim().replace(/\/+$/, '');
    const annasArchiveUrl = normalizeAnnasUrl(annasInput.value);
    annasInput.value = annasArchiveUrl;
    const zlibBaseUrl = zlibInput.value.trim().replace(/\/+$/, '');
    const showZlibButton = Boolean(showZlibCheckbox.checked);

    chrome.storage.sync.set(
      { mylibraryBaseUrl, annasArchiveUrl, annasBaseUrl: annasArchiveUrl, zlibBaseUrl, showZlibButton },
      () => {
        updateAnnasUiVisibility(annasArchiveUrl);
        if (quickMylib && mylibraryBaseUrl) {
          quickMylib.href = `${mylibraryBaseUrl}/`;
        }
        statusEl.textContent =
          customStatusMsg ||
          (annasArchiveUrl
            ? `✅ Saved! Anna's Archive set to ${annasArchiveUrl}`
            : "✅ Saved! Anna's Archive URL is blank (all Anna's Archive features hidden).");
        statusEl.style.color = '#4ade80';
      }
    );
  }

  chrome.storage.sync.get(DEFAULT_SETTINGS, (items) => {
    libInput.value = items.mylibraryBaseUrl || DEFAULT_SETTINGS.mylibraryBaseUrl;
    annasInput.value = normalizeAnnasUrl(items.annasArchiveUrl);
    zlibInput.value = items.zlibBaseUrl || DEFAULT_SETTINGS.zlibBaseUrl;
    showZlibCheckbox.checked = Boolean(items.showZlibButton);
    zlibWrap.style.display = showZlibCheckbox.checked ? 'block' : 'none';
    updateAnnasUiVisibility(annasInput.value);
    if (statusEl) {
      statusEl.textContent = annasInput.value
        ? `Ready. Automatically checks MyLibrary & adds Anna's Archive buttons (${annasInput.value}).`
        : "Ready. Automatically checks MyLibrary on book pages and wishlists. (Anna's Archive hidden)";
    }
    renderCustomSitesList(items.customSites || []);
  });

  function refreshOwnedStatsInPopup() {
    chrome.runtime.sendMessage({ type: 'GET_OWNED_STATS' }, (resp) => {
      if (!resp || !resp.ok) return;
      const packtEl = document.getElementById('cnt-owned-packt');
      const springerEl = document.getElementById('cnt-owned-springer');
      const totalEl = document.getElementById('owned-totals-pill');
      if (packtEl) packtEl.textContent = String(resp.packtCount || 0);
      if (springerEl) springerEl.textContent = String(resp.springerCount || 0);
      if (totalEl) totalEl.textContent = `${resp.totalCount || 0} Owned`;
    });
  }
  refreshOwnedStatsInPopup();

  const clearOwnedBtn = document.getElementById('btn-clear-owned');
  if (clearOwnedBtn) {
    clearOwnedBtn.addEventListener('click', () => {
      chrome.runtime.sendMessage({ type: 'CLEAR_OWNED_TITLES' }, () => {
        refreshOwnedStatsInPopup();
        statusEl.textContent = '🗑 Cleared cached Packt & Springer owned titles.';
        statusEl.style.color = '#fbbf24';
      });
    });
  }

  const clearAnnasBtn = document.getElementById('btn-clear-annas');
  if (clearAnnasBtn) {
    clearAnnasBtn.addEventListener('click', () => {
      annasInput.value = '';
      saveAllSettings("✅ Cleared Anna's Archive URL — all Anna's Archive features are now hidden.");
    });
  }

  const exampleAnnasEl = document.getElementById('annas-example-url');
  if (exampleAnnasEl) {
    exampleAnnasEl.addEventListener('click', () => {
      annasInput.value = (exampleAnnasEl.textContent || '').trim();
      updateAnnasUiVisibility(annasInput.value);
      annasInput.focus();
    });
  }

  annasInput.addEventListener('input', () => {
    updateAnnasUiVisibility(annasInput.value);
  });

  showZlibCheckbox.addEventListener('change', () => {
    zlibWrap.style.display = showZlibCheckbox.checked ? 'block' : 'none';
    saveAllSettings();
  });

  document.getElementById('btn-save').addEventListener('click', () => {
    saveAllSettings();
  });

  document.getElementById('btn-test').addEventListener('click', async () => {
    const mylibraryBaseUrl = libInput.value.trim().replace(/\/+$/, '');
    statusEl.textContent = '⏳ Testing MyLibrary API connection...';
    statusEl.style.color = '#cbd5e1';
    try {
      const r = await fetch(`${mylibraryBaseUrl}/api/wishlist/check/?title=A+Field+Guide+for+Science+Writers`);
      const data = await r.json();
      if (data && data.ok) {
        const hit = data.item && data.item.in_library;
        statusEl.textContent = `✅ Connected to MyLibrary! Test lookup works (in_library=${hit}).`;
        statusEl.style.color = '#4ade80';
      } else {
        statusEl.textContent = '⚠️ Reached server, but unexpected JSON response.';
        statusEl.style.color = '#fbbf24';
      }
    } catch (err) {
      statusEl.textContent = `❌ Connection failed: ${err.message}`;
      statusEl.style.color = '#f87171';
    }
  });

  // Add Custom Book Site handler
  document.getElementById('btn-add-site').addEventListener('click', () => {
    const name = document.getElementById('cs-name').value.trim();
    const hostPattern = document.getElementById('cs-host').value.trim().replace(/^https?:\/\//i, '').replace(/\/.*$/, '');
    const pathPattern = document.getElementById('cs-path').value.trim();
    const imageSelector = document.getElementById('cs-image').value.trim() || 'h1';
    const titleSelector = document.getElementById('cs-title').value.trim() || 'h1';
    const rawIsbnRule = document.getElementById('cs-isbn-sel').value.trim();

    if (!hostPattern) {
      statusEl.textContent = '⚠️ Please enter a Domain / Host (e.g. manning.com).';
      statusEl.style.color = '#fbbf24';
      return;
    }

    let isbnUrlParam = '';
    let isbnSelector = '';
    if (rawIsbnRule.startsWith('?')) {
      isbnUrlParam = rawIsbnRule.replace(/^\?/, '').replace(/=.*$/, '').trim();
    } else {
      isbnSelector = rawIsbnRule;
    }

    const newSite = {
      id: `custom_${Date.now()}`,
      name: name || hostPattern,
      hostPattern,
      pathPattern,
      imageSelector,
      titleSelector,
      isbnSelector,
      isbnUrlParam
    };

    chrome.storage.sync.get({ customSites: [] }, (items) => {
      const next = [...(Array.isArray(items.customSites) ? items.customSites : []), newSite];
      chrome.storage.sync.set({ customSites: next }, () => {
        renderCustomSitesList(next);
        document.getElementById('cs-name').value = '';
        document.getElementById('cs-host').value = '';
        document.getElementById('cs-path').value = '';
        document.getElementById('cs-isbn-sel').value = '';
        document.getElementById('add-site-details').open = false;
        statusEl.textContent = `✅ Added custom book site: ${newSite.name} (${hostPattern})`;
        statusEl.style.color = '#4ade80';
      });
    });
  });
});
