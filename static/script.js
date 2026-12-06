(function migrateLegacyStorageKeys() {
  try {
    ['bookmarks', 'hide_migration_notice', 'reading_status', 'theme', 'reader_mode', 'reader_font'].forEach((suffix) => {
      const legacyKey = 'litverse_' + suffix;
      const nextKey = 'qelivra_' + suffix;
      if (localStorage.getItem(nextKey) === null && localStorage.getItem(legacyKey) !== null) {
        localStorage.setItem(nextKey, localStorage.getItem(legacyKey));
      }
    });
  } catch (e) {}
})();

function switchAuthSubTab(mode) {
  const loginTab = document.getElementById('auth-tab-login');
  const signupTab = document.getElementById('auth-tab-signup');
  const loginSub = document.getElementById('auth-sub-login');
  const signupSub = document.getElementById('auth-sub-signup');
  const authShell = document.querySelector('.lv-auth-shell');

  if (mode === 'signup') {
    if (authShell) authShell.classList.add('is-signup');
    if (loginTab) loginTab.classList.remove('active');
    if (signupTab) signupTab.classList.add('active');
    if (loginSub) {
      loginSub.style.display = 'none';
      loginSub.classList.remove('active');
    }
    if (signupSub) {
      signupSub.style.display = 'block';
      signupSub.classList.add('active');
    }
  } else {
    if (authShell) authShell.classList.remove('is-signup');
    if (loginTab) loginTab.classList.add('active');
    if (signupTab) signupTab.classList.remove('active');
    if (loginSub) {
      loginSub.style.display = 'block';
      loginSub.classList.add('active');
    }
    if (signupSub) {
      signupSub.style.display = 'none';
      signupSub.classList.remove('active');
    }
  }
}

function showSection(id) {
  let targetId = id;
  let subMode = null;

  if (id === 'login' || id === 'signup') {
    targetId = 'auth';
    subMode = id;
  }

  if (targetId === 'landing' && !document.getElementById('landing')) {
    targetId = 'books';
  }

  const target = document.getElementById(targetId);
  if (!target) return;

  const sections = document.querySelectorAll('.panel');
  sections.forEach((section) => section.classList.remove('active'));
  target.classList.add('active');

  document.querySelectorAll('.nav-link').forEach((button) => {
    const isActive = button.dataset.section === id || button.dataset.section === targetId;
    button.classList.toggle('active', isActive);
  });

  if (subMode) {
    switchAuthSubTab(subMode);
  }

  if (id === 'favorites') {
    renderFavorites();
  }
  if (id === 'downloads') {
    refreshDownloadsPanel();
  }
}

function requireLoginPrompt(event, message) {
  if (document.body.dataset.loggedIn === 'true') {
    return true;
  }
  if (event) event.preventDefault();
  const msg = message || 'Please sign in to access Qelivra.';
  if (document.getElementById('auth')) {
    showSection('login');
    showToast(msg);
    const authEl = document.getElementById('auth');
    if (authEl) authEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
  } else {
    window.location.href = '/?section=auth';
  }
  return false;
}

function handleProtectedSearchSubmit(event) {
  if (document.body.dataset.loggedIn === 'true') {
    return true;
  }
  return requireLoginPrompt(event, 'Please sign in to search Qelivra.');
}

function refreshDownloadsPanel() {
  const container = document.getElementById('downloads-list-container');
  const badge = document.getElementById('downloads-count-badge');
  if (!container || document.body.dataset.loggedIn !== 'true') return;

  fetch('/api/my-downloads')
    .then((res) => (res.ok ? res.json() : null))
    .then((data) => {
      if (!data || !Array.isArray(data.downloads)) return;
      const items = data.downloads;
      if (badge) badge.textContent = `${items.length} downloaded`;

      container.innerHTML = '';
      if (items.length === 0) {
        const empty = document.createElement('p');
        empty.className = 'empty-state';
        empty.textContent = "You haven't downloaded any books yet. Download any book and it will appear here!";
        container.appendChild(empty);
        return;
      }

      const ul = document.createElement('ul');
      ul.className = 'download-list';
      items.forEach((dl) => {
        const li = document.createElement('li');
        const infoDiv = document.createElement('div');
        const strong = document.createElement('strong');
        const titleLink = document.createElement('a');
        titleLink.href = `/book/${dl.book_id}`;
        titleLink.style.color = 'var(--text)';
        titleLink.style.textDecoration = 'none';
        titleLink.textContent = dl.book_title || 'Book';
        strong.appendChild(titleLink);

        const small = document.createElement('small');
        const datePart = dl.downloaded_at ? ` • Downloaded ${String(dl.downloaded_at).slice(0, 10)}` : '';
        small.textContent = `${dl.author || 'Unknown Author'} • ${dl.category_name || 'General'}${datePart}`;

        infoDiv.appendChild(strong);
        infoDiv.appendChild(small);

        li.appendChild(infoDiv);
        ul.appendChild(li);
      });
      container.appendChild(ul);
    })
    .catch(() => {});
}

function showToast(message) {
  let toast = document.getElementById('app-toast');
  if (!toast) {
    toast = document.createElement('div');
    toast.id = 'app-toast';
    toast.className = 'app-toast';
    document.body.appendChild(toast);
  }
  toast.textContent = message;
  toast.classList.add('visible');
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => {
    toast.classList.remove('visible');
  }, 2600);
}

function getCsrfToken() {
  return document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
}

function shareBook(bookId, title) {
  const url = `${window.location.origin}/book/${bookId}`;
  const shareTitle = title || 'Qelivra';
  if (navigator.share) {
    navigator.share({
      title: shareTitle,
      text: `Check out "${shareTitle}" on Qelivra:`,
      url: url,
    }).catch(() => {});
  } else if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(url)
      .then(() => showToast('📋 Book link copied to clipboard!'))
      .catch(() => showToast(url));
  } else {
    showToast(url);
  }
}

function copySetupSql() {
  const box = document.getElementById('setup-sql-text');
  if (!box) return;
  box.select();
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(box.value)
      .then(() => showToast('📋 SQL copied! Paste in Supabase SQL Editor.'))
      .catch(() => document.execCommand('copy'));
  } else {
    document.execCommand('copy');
    showToast('📋 SQL copied!');
  }
}

function syncBookStateToServer(bookId, payload) {
  if (document.body.dataset.loggedIn !== 'true') return Promise.resolve();
  return fetch('/api/user-book-states', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-CSRF-Token': getCsrfToken(),
    },
    body: JSON.stringify({ book_id: Number(bookId), ...payload }),
  }).catch(() => {});
}

function getBookmarks() {
  try {
    return JSON.parse(localStorage.getItem('qelivra_bookmarks') || '[]');
  } catch (e) {
    return [];
  }
}

function saveBookmarks(bookmarks) {
  try {
    localStorage.setItem('qelivra_bookmarks', JSON.stringify(bookmarks));
  } catch (e) {}
}

function toggleBookmark(bookId) {
  let bookmarks = getBookmarks();
  const bidStr = bookId.toString();
  const index = bookmarks.indexOf(bidStr);
  const isFav = index < 0;
  if (index >= 0) {
    bookmarks.splice(index, 1);
  } else {
    bookmarks.push(bidStr);
  }
  saveBookmarks(bookmarks);
  updateBookmarkUI();
  syncBookStateToServer(bookId, { is_favorite: isFav });
  showToast(isFav ? '❤️ Saved to Favorites' : 'Removed from Favorites');
}

function updateBookmarkUI() {
  const bookmarks = getBookmarks();
  document.querySelectorAll('.bookmark-btn').forEach((btn) => {
    const bid = btn.dataset.bookId;
    const isBookmarked = bookmarks.includes(bid.toString());
    btn.classList.toggle('active', isBookmarked);
    btn.textContent = isBookmarked ? '❤️' : '♡';
  });
}

function renderFavorites() {
  const bookmarks = getBookmarks();
  const favContainer = document.getElementById('favorites-grid-container');
  const noFavMsg = document.getElementById('no-favorites-msg');
  if (!favContainer) return;

  const allBookCards = document.querySelectorAll('#books-grid-container .lv-book-card, #books-grid-container .book-card');
  let count = 0;

  favContainer.querySelectorAll('.lv-book-card, .book-card').forEach((card) => card.remove());

  allBookCards.forEach((card) => {
    const bid = card.dataset.bookId;
    if (bookmarks.includes(bid.toString())) {
      const clone = card.cloneNode(true);
      clone.style.display = '';
      const bookmarkBtn = clone.querySelector('.bookmark-btn');
      if (bookmarkBtn) {
        bookmarkBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          toggleBookmark(bid);
          renderFavorites();
        });
      }
      const previewBtn = clone.querySelector('.preview-trigger');
      if (previewBtn) {
        previewBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          const title = previewBtn.dataset.bookTitle || 'Book';
          openPreviewModal(bid, title);
        });
      }
      const shareBtn = clone.querySelector('.share-book-btn');
      if (shareBtn) {
        shareBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          shareBook(shareBtn.dataset.bookId, shareBtn.dataset.bookTitle);
        });
      }
      favContainer.appendChild(clone);
      count++;
    }
  });

  if (noFavMsg) {
    noFavMsg.style.display = count === 0 ? 'block' : 'none';
  }
}

function openPreviewModal(bookId, title) {
  const previewModal = document.getElementById('preview-modal');
  const previewFrame = document.getElementById('preview-frame');
  const modalTitle = document.getElementById('modal-title');
  const newtabBtn = document.getElementById('preview-newtab-btn');

  if (!previewModal || !previewFrame) return;
  const previewUrl = `/preview/${bookId}`;
  previewFrame.src = previewUrl;
  if (modalTitle) modalTitle.textContent = title ? `Preview — ${title}` : 'Book Preview';
  if (newtabBtn) newtabBtn.href = previewUrl;
  previewModal.classList.remove('hidden');
}

function closePreviewModal() {
  const previewModal = document.getElementById('preview-modal');
  const previewFrame = document.getElementById('preview-frame');
  if (previewModal) previewModal.classList.add('hidden');
  if (previewFrame) previewFrame.src = '';
}

function populateEditModal(btn) {
  const modal = document.getElementById('edit-book-modal');
  const form = document.getElementById('edit-book-form');
  if (!modal || !form) return;

  const id = btn.dataset.bookId;
  form.action = `/admin/edit-book/${id}`;
  document.getElementById('edit-book-title').value = btn.dataset.title || '';
  const origEl = document.getElementById('edit-book-original-title');
  if (origEl) origEl.value = btn.dataset.originalTitle || '';
  document.getElementById('edit-book-author').value = btn.dataset.author || '';
  const aboutEl = document.getElementById('edit-book-about-author');
  if (aboutEl) aboutEl.value = btn.dataset.aboutAuthor || '';
  const catEl = document.getElementById('edit-book-category');
  const subEl = document.getElementById('edit-book-subcategory');
  if (catEl) catEl.value = btn.dataset.categoryId || '';
  if (subEl) {
    filterSubcategorySelect(subEl);
    subEl.value = btn.dataset.subcategoryId || '';
  }
  const typeEl = document.getElementById('edit-book-type');
  if (typeEl) typeEl.value = btn.dataset.bookType || 'Book';
  const pubEl = document.getElementById('edit-book-publisher');
  if (pubEl) pubEl.value = btn.dataset.publisher || '';
  const serEl = document.getElementById('edit-book-series');
  if (serEl) serEl.value = btn.dataset.seriesName || '';
  const volEl = document.getElementById('edit-book-volume');
  if (volEl) volEl.value = btn.dataset.volumeNumber || '';
  document.getElementById('edit-book-description').value = btn.dataset.description || '';
  const langEl = document.getElementById('edit-book-language');
  if (langEl) langEl.value = btn.dataset.language || 'English';
  const isbnEl = document.getElementById('edit-book-isbn');
  if (isbnEl) isbnEl.value = btn.dataset.isbn || '';
  const yearEl = document.getElementById('edit-book-year');
  if (yearEl) yearEl.value = btn.dataset.publicationYear || '';
  const pagesEl = document.getElementById('edit-book-pages');
  if (pagesEl) pagesEl.value = btn.dataset.pageCount || '';
  const tagsEl = document.getElementById('edit-book-tags');
  if (tagsEl) tagsEl.value = btn.dataset.tags || '';
  const allowDlEl = document.getElementById('edit-book-allow-download');
  if (allowDlEl) allowDlEl.checked = btn.dataset.allowDownload !== 'false';
  const pickEl = document.getElementById('edit-book-editors-pick');
  if (pickEl) pickEl.checked = btn.dataset.editorsPick === 'true';
  const awardEl = document.getElementById('edit-book-award-winner');
  if (awardEl) awardEl.checked = btn.dataset.awardWinner === 'true';

  modal.classList.remove('hidden');
}

async function autofillFromIsbn() {
  const isbnInput = document.getElementById('upload-book-isbn');
  const btn = document.getElementById('autofill-isbn-btn');
  const rawIsbn = (isbnInput?.value || '').replace(/[^0-9Xx]/g, '');
  if (!rawIsbn) {
    showToast('Enter an ISBN-10 or ISBN-13 first.');
    return;
  }
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Searching...';
  }
  try {
    const res = await fetch(`https://openlibrary.org/api/books?bibkeys=ISBN:${rawIsbn}&format=json&jscmd=data`);
    const data = await res.json();
    const record = data[`ISBN:${rawIsbn}`];
    if (!record) {
      showToast('No Open Library match found for that ISBN.');
      return;
    }
    const titleEl = document.getElementById('upload-book-title');
    const authorEl = document.getElementById('upload-book-author');
    const yearEl = document.getElementById('upload-book-year');
    const pagesEl = document.getElementById('upload-book-pages');
    if (titleEl && record.title && !titleEl.value) titleEl.value = record.title;
    if (authorEl && Array.isArray(record.authors) && record.authors.length && !authorEl.value) {
      authorEl.value = record.authors.map((a) => a.name).join(', ');
    }
    if (yearEl && record.publish_date && !yearEl.value) {
      const m = String(record.publish_date).match(/\d{4}/);
      if (m) yearEl.value = m[0];
    }
    if (pagesEl && record.number_of_pages && !pagesEl.value) {
      pagesEl.value = record.number_of_pages;
    }
    showToast('✅ Metadata autofilled from Open Library!');
  } catch (err) {
    showToast('Could not reach Open Library lookup.');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = '🔍 Autofill';
    }
  }
}

function filterSubcategorySelect(subSelect) {
  if (!subSelect) return;
  const catId = subSelect.dataset.subcategoryFor;
  const catSelect = catId ? document.getElementById(catId) : null;
  if (!catSelect) return;
  const selectedOpt = catSelect.options[catSelect.selectedIndex];
  const catName = selectedOpt ? (selectedOpt.dataset.catName || '').trim().toLowerCase() : '';

  Array.from(subSelect.options).forEach((opt) => {
    if (!opt.value) {
      opt.hidden = false;
      opt.disabled = false;
      return;
    }
    const optCat = (opt.dataset.catName || '').trim().toLowerCase();
    const visible = !catName || !optCat || optCat === catName;
    opt.hidden = !visible;
    opt.disabled = !visible;
  });

  const currOpt = subSelect.options[subSelect.selectedIndex];
  if (currOpt && currOpt.value && currOpt.disabled) {
    subSelect.value = '';
  }
}

function dismissAdminMigrationNotice() {
  const el = document.getElementById('admin-migration-notice');
  if (el) el.style.display = 'none';
  try {
    localStorage.setItem('qelivra_hide_migration_notice', '1');
  } catch (e) {}
}

function closeEditModal() {
  const modal = document.getElementById('edit-book-modal');
  if (modal) modal.classList.add('hidden');
}

document.addEventListener('DOMContentLoaded', () => {
  if (localStorage.getItem('qelivra_hide_migration_notice') === '1') {
    const noticeEl = document.getElementById('admin-migration-notice');
    if (noticeEl) noticeEl.style.display = 'none';
  }

  const prefLayoutSelect = document.getElementById('pref-layout-select');
  if (prefLayoutSelect) {
    const savedLayout = localStorage.getItem('qelivra_default_layout');
    if (savedLayout === 'horizontal' || savedLayout === 'grid') {
      prefLayoutSelect.value = savedLayout;
    }
  }

  document.querySelectorAll('select[data-subcategory-for]').forEach((subSel) => {
    const catSel = document.getElementById(subSel.dataset.subcategoryFor);
    filterSubcategorySelect(subSel);
    if (catSel) {
      catSel.addEventListener('change', () => filterSubcategorySelect(subSel));
    }
  });

  const navToggle = document.getElementById('lv-nav-toggle');
  const navLinks = document.getElementById('lv-nav-links');
  if (navToggle && navLinks) {
    navToggle.addEventListener('click', () => {
      const open = navLinks.classList.toggle('is-open');
      navToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
      navToggle.textContent = open ? '✕' : '☰';
    });
  }
  const isMainPage = document.getElementById('landing') || document.getElementById('books') || document.getElementById('auth');
  if (isMainPage) {
    const defaultSection = document.body.dataset.defaultSection || (document.body.classList.contains('logged-in') ? 'books' : 'landing');
    showSection(defaultSection);
  }

  document.querySelectorAll('.nav-link').forEach((button) => {
    button.addEventListener('click', () => {
      const target = button.dataset.section;
      if (target) showSection(target);
    });
  });

  const tabGroups = [
    {
      tabs: document.querySelectorAll('.admin-tab'),
      panels: document.querySelectorAll('.admin-panel'),
    },
    {
      tabs: document.querySelectorAll('.settings-tab'),
      panels: document.querySelectorAll('.settings-panel'),
    },
  ];

  tabGroups.forEach(({ tabs, panels }) => {
    tabs.forEach((tab) => {
      tab.addEventListener('click', () => {
        const target = tab.dataset.target;
        if (!target) return;

        tabs.forEach((item) => item.classList.toggle('active', item === tab));
        panels.forEach((panel) => {
          panel.classList.toggle('active', panel.id === target);
        });
      });
    });
  });

  const adminUserSearch = document.getElementById('admin-user-search-input');
  if (adminUserSearch) {
    adminUserSearch.addEventListener('input', () => {
      const q = adminUserSearch.value.trim().toLowerCase();
      document.querySelectorAll('#admin-users-list .admin-item').forEach((row) => {
        const hay = row.dataset.userSearch || '';
        row.style.display = (!q || hay.includes(q)) ? '' : 'none';
      });
    });
  }

  // Hydrate server-synced bookmarks & reading statuses when logged in
  if (document.body.dataset.loggedIn === 'true' && document.body.dataset.userStates) {
    try {
      const serverStates = JSON.parse(document.body.dataset.userStates);
      if (Array.isArray(serverStates.bookmarks)) {
        saveBookmarks(serverStates.bookmarks.map(String));
      }
      if (serverStates.statuses && typeof serverStates.statuses === 'object') {
        localStorage.setItem('qelivra_reading_status', JSON.stringify(serverStates.statuses));
      }
    } catch (e) {}
  }

  // Bookmark initialization & event handlers
  updateBookmarkUI();
  document.querySelectorAll('.bookmark-btn').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      toggleBookmark(btn.dataset.bookId);
    });
  });

  // Refresh My Downloads panel automatically when any download link is clicked
  document.addEventListener('click', (e) => {
    const dlLink = e.target.closest('a[href*="/download/"]');
    if (dlLink) {
      setTimeout(refreshDownloadsPanel, 800);
      setTimeout(refreshDownloadsPanel, 2500);
    }
  });

  // Share button handlers
  document.querySelectorAll('.share-book-btn').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      shareBook(btn.dataset.bookId, btn.dataset.bookTitle);
    });
  });

  // Auto-dismiss flash alerts after 2 seconds
  document.querySelectorAll('.flash').forEach((flashEl) => {
    setTimeout(() => {
      flashEl.style.transition = 'opacity 0.4s ease, transform 0.4s ease';
      flashEl.style.opacity = '0';
      flashEl.style.transform = 'translateY(-6px)';
      setTimeout(() => {
        if (flashEl.parentNode) flashEl.remove();
      }, 400);
    }, 2000);
  });

  // Preview modal handlers
  document.querySelectorAll('.preview-trigger').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      openPreviewModal(btn.dataset.bookId, btn.dataset.bookTitle);
    });
  });

  const closePreviewBtn = document.getElementById('close-preview-modal');
  if (closePreviewBtn) closePreviewBtn.addEventListener('click', closePreviewModal);

  const previewModal = document.getElementById('preview-modal');
  if (previewModal) {
    previewModal.addEventListener('click', (e) => {
      if (e.target === previewModal) closePreviewModal();
    });
  }

  // Edit modal handlers
  document.querySelectorAll('.edit-book-trigger').forEach((btn) => {
    btn.addEventListener('click', () => populateEditModal(btn));
  });

  const closeEditBtn = document.getElementById('close-edit-modal');
  if (closeEditBtn) closeEditBtn.addEventListener('click', closeEditModal);

  // Theme Toggle (Dark / Light Mode)
  const themeBtn = document.getElementById('theme-toggle');
  const savedTheme = localStorage.getItem('qelivra_theme') || 'dark';

  if (savedTheme === 'light') {
    document.body.classList.add('light-theme');
    if (themeBtn) themeBtn.textContent = '☀️ Light';
  } else {
    if (themeBtn) themeBtn.textContent = '🌙 Dark';
  }

  if (themeBtn) {
    themeBtn.addEventListener('click', () => {
      document.body.classList.toggle('light-theme');
      const isLight = document.body.classList.contains('light-theme');
      themeBtn.textContent = isLight ? '☀️ Light' : '🌙 Dark';
      localStorage.setItem('qelivra_theme', isLight ? 'light' : 'dark');
    });
  }

  // Preview Modal Fullscreen Toggle
  const fsBtn = document.getElementById('preview-fullscreen-btn');
  const modalBox = document.getElementById('preview-modal-box');
  if (fsBtn && modalBox) {
    fsBtn.addEventListener('click', () => {
      modalBox.classList.toggle('is-fullscreen');
      fsBtn.textContent = modalBox.classList.contains('is-fullscreen') ? '🗗 Compress' : '⛶ Fullscreen';
    });
  }

  // Reading Status Tracker Logic
  function getReadingStatuses() {
    try {
      return JSON.parse(localStorage.getItem('qelivra_reading_status') || '{}');
    } catch (e) {
      return {};
    }
  }

  function updateReadingStatusUI() {
    const statuses = getReadingStatuses();
    document.querySelectorAll('.status-select').forEach((select) => {
      const bid = select.dataset.bookId;
      const status = statuses[bid] || '';
      select.value = status;

      const badge = document.getElementById(`status-pill-${bid}`);
      if (badge) {
        if (status === 'reading') {
          badge.textContent = '📖 Reading';
          badge.className = 'status-pill-badge reading';
          badge.style.display = 'inline-block';
        } else if (status === 'completed') {
          badge.textContent = '✅ Completed';
          badge.className = 'status-pill-badge completed';
          badge.style.display = 'inline-block';
        } else if (status === 'want') {
          badge.textContent = '📌 Want to Read';
          badge.className = 'status-pill-badge want';
          badge.style.display = 'inline-block';
        } else {
          badge.style.display = 'none';
        }
      }
    });
  }

  updateReadingStatusUI();

  document.querySelectorAll('.status-select').forEach((select) => {
    select.addEventListener('change', () => {
      const bid = select.dataset.bookId;
      const val = select.value;
      const statuses = getReadingStatuses();
      if (val) {
        statuses[bid] = val;
      } else {
        delete statuses[bid];
      }
      localStorage.setItem('qelivra_reading_status', JSON.stringify(statuses));
      updateReadingStatusUI();
      syncBookStateToServer(bid, { reading_status: val });
      showToast(val ? '📖 Reading status updated!' : 'Reading status cleared');
    });
  });

  // Live client-side search, language & category filtering
  const searchInput = document.getElementById('live-search-input');
  const langSelect = document.getElementById('filter-language-select');
  const sortSelect = document.getElementById('sort-books-select');
  const catPills = document.querySelectorAll('.cat-pill');
  const bookGrid = document.getElementById('books-grid-container');
  const bookCountBadge = document.getElementById('book-count-badge');

  function filterAndSortBooks() {
    if (!bookGrid) return;
    const query = (searchInput?.value || '').toLowerCase().trim();
    const selectedLang = (langSelect?.value || 'ALL').toLowerCase();
    const activePill = document.querySelector('.cat-pill.active');
    const selectedCategory = activePill ? activePill.dataset.category : 'ALL';
    const sortVal = sortSelect?.value || 'recent';

    const cards = Array.from(bookGrid.querySelectorAll('.lv-book-card, .book-card'));
    let visibleCount = 0;

    cards.forEach((card) => {
      const text = `${card.textContent} ${card.dataset.isbn || ''} ${card.dataset.tags || ''} ${card.dataset.language || ''}`.toLowerCase();
      const cardCategory = card.dataset.category || '';
      const cardLang = (card.dataset.language || 'English').toLowerCase();
      const matchesSearch = !query || text.includes(query);
      const matchesCategory = selectedCategory === 'ALL' || cardCategory === selectedCategory;
      const matchesLang = selectedLang === 'all' || cardLang === selectedLang;

      if (matchesSearch && matchesCategory && matchesLang) {
        card.style.display = '';
        visibleCount++;
      } else {
        card.style.display = 'none';
      }
    });

    cards.sort((a, b) => {
      if (sortVal === 'rating') {
        return (parseFloat(b.dataset.rating) || 0) - (parseFloat(a.dataset.rating) || 0);
      } else if (sortVal === 'downloads') {
        return (parseInt(b.dataset.downloads) || 0) - (parseInt(a.dataset.downloads) || 0);
      } else if (sortVal === 'title') {
        return (a.dataset.title || '').localeCompare(b.dataset.title || '');
      } else if (sortVal === 'author') {
        return (a.dataset.author || '').localeCompare(b.dataset.author || '');
      } else {
        return (parseInt(b.dataset.bookId) || 0) - (parseInt(a.dataset.bookId) || 0);
      }
    });

    cards.forEach((card) => bookGrid.appendChild(card));

    if (bookCountBadge) {
      bookCountBadge.textContent = `${visibleCount} title${visibleCount === 1 ? '' : 's'}`;
    }
  }

  if (searchInput) searchInput.addEventListener('input', filterAndSortBooks);
  if (langSelect) langSelect.addEventListener('change', filterAndSortBooks);
  if (sortSelect) sortSelect.addEventListener('change', filterAndSortBooks);

  // Global Header Search Autocomplete & Notifications Dropdown
  const globalSearchInput = document.getElementById('global-search-input');
  const suggestBox = document.getElementById('global-search-suggest');
  if (globalSearchInput && suggestBox) {
    let suggestTimer = null;
    globalSearchInput.addEventListener('click', (evt) => {
      if (document.body.dataset.loggedIn !== 'true') {
        globalSearchInput.blur();
        requireLoginPrompt(evt, 'Please sign in to search Qelivra.');
      }
    });
    globalSearchInput.addEventListener('input', (evt) => {
      if (document.body.dataset.loggedIn !== 'true') {
        globalSearchInput.value = '';
        globalSearchInput.blur();
        requireLoginPrompt(evt, 'Please sign in to search Qelivra.');
        return;
      }
      clearTimeout(suggestTimer);
      const val = globalSearchInput.value.trim();
      if (!val) {
        suggestBox.classList.add('hidden');
        suggestBox.innerHTML = '';
        return;
      }
      suggestTimer = setTimeout(async () => {
        try {
          const res = await fetch(`/api/search-suggest?q=${encodeURIComponent(val)}`);
          const data = await res.json();
          const items = data.suggestions || [];
          if (!items.length) {
            suggestBox.classList.add('hidden');
            return;
          }
          suggestBox.innerHTML = '';
          items.forEach((item) => {
            const a = document.createElement('a');
            a.href = item.url;
            a.className = 'lv-suggest-item';
            const titleEl = document.createElement('strong');
            titleEl.textContent = item.label;
            const subEl = document.createElement('small');
            subEl.textContent = item.sub || '';
            a.appendChild(titleEl);
            a.appendChild(subEl);
            suggestBox.appendChild(a);
          });
          suggestBox.classList.remove('hidden');
        } catch (e) {}
      }, 180);
    });
    document.addEventListener('click', (e) => {
      if (!globalSearchInput.contains(e.target) && !suggestBox.contains(e.target)) {
        suggestBox.classList.add('hidden');
      }
    });
  }

  const notifBtn = document.getElementById('notif-toggle-btn');
  const notifDrop = document.getElementById('notif-dropdown');
  if (notifBtn && notifDrop) {
    notifBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      notifDrop.classList.toggle('hidden');
    });
    document.addEventListener('click', (e) => {
      if (!notifDrop.contains(e.target) && e.target !== notifBtn) {
        notifDrop.classList.add('hidden');
      }
    });
  }

  // Reader Studio controls (PDF, EPUB, Manga/CBZ, TXT, Bookmarks, Notes)
  if (document.body.classList.contains('reader-studio-body')) {
    const bookId = document.body.dataset.bookId;
    const fileFormat = (document.body.dataset.fileFormat || 'pdf').toLowerCase();
    const modeBtns = document.querySelectorAll('.reader-mode-btn');
    const savedMode = localStorage.getItem('qelivra_reader_mode') || 'dark';
    const applyReaderMode = (mode) => {
      document.body.classList.remove('reader-mode-sepia', 'reader-mode-light');
      if (mode === 'sepia') document.body.classList.add('reader-mode-sepia');
      if (mode === 'light') document.body.classList.add('reader-mode-light');
      modeBtns.forEach((b) => b.classList.toggle('active', b.dataset.readerMode === mode));
      localStorage.setItem('qelivra_reader_mode', mode);
    };
    applyReaderMode(savedMode);
    modeBtns.forEach((btn) => btn.addEventListener('click', () => applyReaderMode(btn.dataset.readerMode)));

    const saveProgressBtn = document.getElementById('save-reader-progress-btn');
    const pageInput = document.getElementById('reader-last-page');
    const pctInput = document.getElementById('reader-progress-pct');
    const barFill = document.getElementById('reader-progress-bar-fill');
    const persistProgress = async (page, pct) => {
      if (pageInput) pageInput.value = page;
      if (pctInput) pctInput.value = pct;
      if (barFill) barFill.style.width = `${pct}%`;
      await syncBookStateToServer(bookId, {
        last_page: page,
        progress_pct: pct,
        reading_status: pct >= 100 ? 'completed' : 'reading',
      });
    };
    if (saveProgressBtn && bookId) {
      saveProgressBtn.addEventListener('click', async () => {
        const last_page = Math.max(1, parseInt(pageInput?.value || '1', 10) || 1);
        const progress_pct = Math.max(0, Math.min(100, parseInt(pctInput?.value || '0', 10) || 0));
        await persistProgress(last_page, progress_pct);
        showToast(`📖 Saved page ${last_page} (${progress_pct}%)`);
      });
    }

    const readerFsBtn = document.getElementById('reader-fullscreen-btn');
    if (readerFsBtn) {
      readerFsBtn.addEventListener('click', () => {
        if (!document.fullscreenElement) {
          document.documentElement.requestFullscreen?.().catch(() => {});
        } else {
          document.exitFullscreen?.().catch(() => {});
        }
      });
    }

    const drawerToggle = document.getElementById('reader-drawer-toggle');
    const sideDrawer = document.getElementById('reader-side-drawer');
    if (drawerToggle && sideDrawer) {
      drawerToggle.addEventListener('click', () => sideDrawer.classList.toggle('hidden'));
    }

    // Font Size Controls for EPUB / TXT
    let readerFontPx = parseInt(localStorage.getItem('qelivra_reader_font') || '18', 10);
    const applyFontSize = () => {
      const target = document.getElementById('epub-chapter-content') || document.getElementById('txt-reader-content');
      if (target) target.style.fontSize = `${readerFontPx}px`;
      localStorage.setItem('qelivra_reader_font', String(readerFontPx));
    };
    applyFontSize();
    document.getElementById('reader-font-inc')?.addEventListener('click', () => {
      readerFontPx = Math.min(30, readerFontPx + 2);
      applyFontSize();
    });
    document.getElementById('reader-font-dec')?.addEventListener('click', () => {
      readerFontPx = Math.max(13, readerFontPx - 2);
      applyFontSize();
    });

    // EPUB Chapter Loader
    if (fileFormat === 'epub') {
      const sel = document.getElementById('epub-chapter-select');
      const contentEl = document.getElementById('epub-chapter-content');
      let chapters = [];
      let curIdx = Math.max(0, (parseInt(pageInput?.value || '1', 10) || 1) - 1);
      const renderChapter = (idx) => {
        if (!chapters.length || !contentEl) return;
        curIdx = Math.max(0, Math.min(chapters.length - 1, idx));
        const ch = chapters[curIdx];
        contentEl.innerHTML = ch.html;
        if (sel) sel.value = String(curIdx);
        const pct = Math.round(((curIdx + 1) / chapters.length) * 100);
        if (pageInput) pageInput.value = curIdx + 1;
        if (pctInput) pctInput.value = pct;
        if (barFill) barFill.style.width = `${pct}%`;
        contentEl.scrollTop = 0;
      };
      fetch(`/api/book/${bookId}/epub-chapters`)
        .then((r) => {
          if (!r.ok) throw new Error(`HTTP ${r.status}`);
          return r.json();
        })
        .then((data) => {
          chapters = data.chapters || [];
          if (!chapters.length) {
            if (contentEl) contentEl.textContent = 'No readable chapters found in this EPUB.';
            return;
          }
          if (sel) {
            sel.innerHTML = '';
            chapters.forEach((ch, i) => {
              const opt = document.createElement('option');
              opt.value = String(i);
              opt.textContent = `${i + 1}. ${ch.title}`;
              sel.appendChild(opt);
            });
            sel.addEventListener('change', () => renderChapter(parseInt(sel.value, 10)));
          }
          renderChapter(curIdx);
          document.getElementById('epub-prev-btn')?.addEventListener('click', () => renderChapter(curIdx - 1));
          document.getElementById('epub-next-btn')?.addEventListener('click', () => renderChapter(curIdx + 1));
        })
        .catch(() => {
          if (contentEl) contentEl.textContent = 'Failed to load EPUB chapters.';
        });
    }

    // TXT Loader
    if (fileFormat === 'txt') {
      const txtEl = document.getElementById('txt-reader-content');
      fetch(`/preview/${bookId}`)
        .then((r) => {
          if (!r.ok) throw new Error(`HTTP ${r.status}`);
          return r.text();
        })
        .then((txt) => { if (txtEl) txtEl.textContent = txt; })
        .catch(() => { if (txtEl) txtEl.textContent = 'Could not load text file.'; });
    }

    // Manga / Comics Loader (Scroll / Paged / LTR & RTL / Zoom)
    if (fileFormat === 'cbz' || fileFormat === 'image') {
      const stage = document.getElementById('comic-pages-stage');
      const pagedBar = document.getElementById('comic-paged-bar');
      const counterEl = document.getElementById('comic-page-counter');
      let pages = [];
      let curPage = Math.max(0, (parseInt(pageInput?.value || '1', 10) || 1) - 1);
      let viewMode = 'vertical';
      let isRtlManga = document.body.dataset.isRtl === 'true';
      let zoomPct = 100;

      const renderComic = () => {
        if (!stage) return;
        stage.innerHTML = '';
        stage.className = `lv-comic-stage mode-${viewMode}`;
        if (!pages.length) {
          stage.textContent = 'No images found inside this comic archive.';
          return;
        }
        if (viewMode === 'vertical') {
          pagedBar?.classList.add('hidden');
          pages.forEach((src, i) => {
            const img = document.createElement('img');
            img.src = src;
            img.alt = `Page ${i + 1}`;
            img.loading = 'lazy';
            img.style.width = `${zoomPct}%`;
            stage.appendChild(img);
          });
        } else {
          pagedBar?.classList.remove('hidden');
          curPage = Math.max(0, Math.min(pages.length - 1, curPage));
          const img = document.createElement('img');
          img.src = pages[curPage];
          img.alt = `Page ${curPage + 1}`;
          img.style.width = `${zoomPct}%`;
          stage.appendChild(img);
          if (counterEl) counterEl.textContent = `${curPage + 1} / ${pages.length}`;
          const pct = Math.round(((curPage + 1) / pages.length) * 100);
          if (pageInput) pageInput.value = curPage + 1;
          if (pctInput) pctInput.value = pct;
          if (barFill) barFill.style.width = `${pct}%`;
        }
      };

      fetch(`/api/book/${bookId}/comic-pages`)
        .then((r) => {
          if (!r.ok) throw new Error(`HTTP ${r.status}`);
          return r.json();
        })
        .then((data) => {
          pages = data.pages || [];
          renderComic();
        })
        .catch(() => { if (stage) stage.textContent = 'Failed to load comic pages.'; });

      document.getElementById('manga-mode-vertical')?.addEventListener('click', (e) => {
        viewMode = 'vertical';
        e.target.classList.add('active');
        document.getElementById('manga-mode-paged')?.classList.remove('active');
        renderComic();
      });
      document.getElementById('manga-mode-paged')?.addEventListener('click', (e) => {
        viewMode = 'paged';
        e.target.classList.add('active');
        document.getElementById('manga-mode-vertical')?.classList.remove('active');
        renderComic();
      });
      const dirBtn = document.getElementById('manga-dir-toggle');
      if (dirBtn) {
        dirBtn.textContent = isRtlManga ? 'RTL' : 'LTR';
        dirBtn.addEventListener('click', () => {
          isRtlManga = !isRtlManga;
          dirBtn.textContent = isRtlManga ? 'RTL' : 'LTR';
          showToast(`Manga direction: ${dirBtn.textContent}`);
        });
      }
      document.getElementById('comic-prev-btn')?.addEventListener('click', () => {
        curPage += isRtlManga ? 1 : -1;
        renderComic();
      });
      document.getElementById('comic-next-btn')?.addEventListener('click', () => {
        curPage += isRtlManga ? -1 : 1;
        renderComic();
      });
      document.getElementById('manga-zoom-in')?.addEventListener('click', () => {
        zoomPct = Math.min(180, zoomPct + 15);
        renderComic();
      });
      document.getElementById('manga-zoom-out')?.addEventListener('click', () => {
        zoomPct = Math.max(50, zoomPct - 15);
        renderComic();
      });
    }

    // Reader Bookmarks & Notes
    document.getElementById('add-bookmark-btn')?.addEventListener('click', async () => {
      const page_number = Math.max(1, parseInt(pageInput?.value || '1', 10) || 1);
      const label = document.getElementById('bookmark-label-input')?.value.trim() || `Page ${page_number}`;
      const res = await fetch(`/api/book/${bookId}/bookmarks`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrfToken() },
        body: JSON.stringify({ page_number, label }),
      });
      if (res.ok) {
        const data = await res.json();
        renderReaderBookmarksList(data.bookmarks || []);
        const inp = document.getElementById('bookmark-label-input');
        if (inp) inp.value = '';
        showToast('🔖 Page bookmarked!');
      }
    });

    document.getElementById('add-note-btn')?.addEventListener('click', async () => {
      const page_number = Math.max(1, parseInt(pageInput?.value || '1', 10) || 1);
      const noteEl = document.getElementById('reader-note-input');
      const note_text = noteEl?.value.trim() || '';
      if (!note_text) return;
      const res = await fetch(`/api/book/${bookId}/notes`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrfToken() },
        body: JSON.stringify({ page_number, note_text }),
      });
      if (res.ok) {
        const data = await res.json();
        renderReaderNotesList(data.notes || []);
        if (noteEl) noteEl.value = '';
        showToast('📝 Note saved!');
      }
    });
  }

  const sidebarCats = document.querySelectorAll('.sidebar-cat-btn');

  function setActiveCategory(categoryName) {
    catPills.forEach((p) => p.classList.toggle('active', p.dataset.category === categoryName));
    sidebarCats.forEach((b) => b.classList.toggle('active', b.dataset.category === categoryName));
    filterAndSortBooks();
  }

  catPills.forEach((pill) => {
    pill.addEventListener('click', () => {
      setActiveCategory(pill.dataset.category || 'ALL');
    });
  });

  sidebarCats.forEach((btn) => {
    btn.addEventListener('click', () => {
      showSection('books');
      setActiveCategory(btn.dataset.category || 'ALL');
    });
  });
});

// Digital Patron ID Card Modal functions
function openIdCardModal(name, no, inst, phone, country, tier, photoUrl, dept) {
  const modal = document.getElementById('idcard-modal');
  if (!modal) return;

  const cleanName = (name || 'Patron').trim();
  const rawNo = String(no || '784912').replace(/^QL-/i, '').trim() || '784912';
  const cleanCountry = (country || 'Global').trim() || 'Global';
  const cleanInst = (inst || 'Qelivra Global Network').trim() || 'Qelivra Global Network';
  const cleanPhone = (phone || '—').trim() || '—';
  const cleanTier = (tier || 'Worldwide Digital Access').trim() || 'Worldwide Digital Access';
  const cleanDept = (dept || '').trim();
  const cleanPhoto = (photoUrl || '').trim();

  const nameEl = document.getElementById('card-student-name');
  if (nameEl) nameEl.textContent = cleanName;

  const avatarImg = document.getElementById('card-avatar-img');
  const avatarInitials = document.getElementById('card-avatar-initials');
  const parts = cleanName.split(/\s+/);
  const initials = parts.length >= 2
    ? (parts[0][0] + parts[1][0]).toUpperCase()
    : cleanName.slice(0, 2).toUpperCase();
  if (avatarInitials) avatarInitials.textContent = initials || 'QL';

  if (avatarImg && cleanPhoto) {
    avatarImg.src = cleanPhoto;
    avatarImg.classList.remove('hidden');
    if (avatarInitials) avatarInitials.classList.add('hidden');
    avatarImg.onerror = () => {
      avatarImg.classList.add('hidden');
      if (avatarInitials) avatarInitials.classList.remove('hidden');
    };
  } else if (avatarImg) {
    avatarImg.removeAttribute('src');
    avatarImg.classList.add('hidden');
    if (avatarInitials) avatarInitials.classList.remove('hidden');
  }

  const noEl = document.getElementById('card-student-no');
  if (noEl) noEl.textContent = `QL-${rawNo}`;
  const countryEl = document.getElementById('card-country');
  if (countryEl) countryEl.textContent = cleanCountry;
  const instEl = document.getElementById('card-institution');
  if (instEl) instEl.textContent = cleanInst;
  const deptRow = document.getElementById('card-dept-row');
  const deptEl = document.getElementById('card-dept');
  if (deptRow && deptEl) {
    if (cleanDept) {
      deptEl.textContent = cleanDept;
      deptRow.classList.remove('hidden');
    } else {
      deptRow.classList.add('hidden');
    }
  }
  const phoneEl = document.getElementById('card-phone');
  if (phoneEl) phoneEl.textContent = cleanPhone;
  const tierEl = document.getElementById('card-tier');
  if (tierEl) tierEl.textContent = cleanTier;

  const mrzEl = document.getElementById('card-mrz-line');
  if (mrzEl) {
    const mrzName = cleanName.toUpperCase().replace(/[^A-Z0-9]+/g, '<').replace(/^<+|<+$/g, '').slice(0, 18) || 'PATRON';
    const mrzRegion = cleanCountry.toUpperCase().replace(/[^A-Z]/g, '').slice(0, 3).padEnd(3, 'X');
    mrzEl.textContent = `P<QLV${mrzRegion}${mrzName}<<QL${rawNo}`.slice(0, 38).padEnd(38, '<');
  }

  modal.classList.remove('hidden');
}

function closeIdCardModal() {
  const modal = document.getElementById('idcard-modal');
  if (modal) modal.classList.add('hidden');
}

// Forgot Password Modal functions
function openForgotPasswordModal() {
  const modal = document.getElementById('forgot-password-modal');
  if (modal) {
    modal.classList.remove('hidden');
  }
}

function closeForgotPasswordModal() {
  const modal = document.getElementById('forgot-password-modal');
  if (modal) {
    modal.classList.add('hidden');
  }
}

// Recent Activity Modal functions
function openActivityModal() {
  const modal = document.getElementById('activity-modal');
  if (modal) modal.classList.remove('hidden');
}

function closeActivityModal() {
  const modal = document.getElementById('activity-modal');
  if (modal) modal.classList.add('hidden');
}

// Register PWA Service Worker & Install Prompt
let deferredPrompt = null;

function isAppRunningStandalone() {
  return window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone === true;
}

function syncInstallButtonState() {
  const btn = document.getElementById('install-app-btn');
  const nativeAction = document.getElementById('native-install-action');
  if (isAppRunningStandalone()) {
    if (btn) btn.style.display = 'none';
    if (nativeAction) nativeAction.style.display = 'none';
    return;
  }
  if (nativeAction) {
    nativeAction.style.display = deferredPrompt ? 'block' : 'none';
  }
}

window.addEventListener('DOMContentLoaded', syncInstallButtonState);

window.addEventListener('beforeinstallprompt', (e) => {
  e.preventDefault();
  deferredPrompt = e;
  const btn = document.getElementById('install-app-btn');
  if (btn && !isAppRunningStandalone()) {
    btn.style.display = 'inline-flex';
  }
  syncInstallButtonState();
});

window.addEventListener('appinstalled', () => {
  deferredPrompt = null;
  closeInstallAppModal();
  const btn = document.getElementById('install-app-btn');
  if (btn) {
    btn.textContent = '✅ App Installed';
    btn.disabled = true;
  }
});

async function triggerAppInstall() {
  if (deferredPrompt) {
    try {
      await deferredPrompt.prompt();
      const choiceResult = await deferredPrompt.userChoice;
      if (choiceResult.outcome === 'accepted') {
        console.log('User installed Qelivra app');
      }
      deferredPrompt = null;
      syncInstallButtonState();
      return;
    } catch (err) {
      console.log('Install prompt error:', err);
    }
  }
  openInstallAppModal();
}

async function triggerNativeInstallFromModal() {
  if (!deferredPrompt) return;
  try {
    await deferredPrompt.prompt();
    await deferredPrompt.userChoice;
    deferredPrompt = null;
    syncInstallButtonState();
    closeInstallAppModal();
  } catch (err) {
    console.log('Native install failed:', err);
  }
}

function openInstallAppModal() {
  const modal = document.getElementById('install-app-modal');
  if (modal) {
    syncInstallButtonState();
    modal.classList.remove('hidden');
  }
}

function closeInstallAppModal() {
  const modal = document.getElementById('install-app-modal');
  if (modal) {
    modal.classList.add('hidden');
  }
}

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    closeInstallAppModal();
    closeForgotPasswordModal();
    closePreviewModal();
    closeEditModal();
    closeIdCardModal();
    closeActivityModal();
  }
});

async function markNotificationsRead() {
  try {
    await fetch('/api/notifications/read', {
      method: 'POST',
      headers: { 'X-CSRF-Token': getCsrfToken() },
    });
    document.querySelectorAll('.lv-notif-badge').forEach((el) => el.remove());
    document.querySelectorAll('.lv-notif-item.unread').forEach((el) => el.classList.remove('unread'));
  } catch (e) {}
}

function jumpToReaderPage(pageNum) {
  const pageInput = document.getElementById('reader-last-page');
  if (pageInput) pageInput.value = pageNum;
  const frame = document.getElementById('reader-frame');
  if (frame) {
    const base = frame.src.split('#')[0];
    frame.src = `${base}#page=${pageNum}`;
  }
  showToast(`Jumped to page ${pageNum}`);
}

function renderReaderBookmarksList(bookmarks) {
  const ul = document.getElementById('reader-bookmarks-list');
  if (!ul) return;
  ul.innerHTML = '';
  if (!bookmarks.length) {
    ul.innerHTML = '<li class="meta">No bookmarks yet.</li>';
    return;
  }
  bookmarks.forEach((bm) => {
    const li = document.createElement('li');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'text-link-btn';
    btn.textContent = `Page ${bm.page_number} — ${bm.label}`;
    btn.onclick = () => jumpToReaderPage(bm.page_number);
    const del = document.createElement('button');
    del.type = 'button';
    del.className = 'text-link-btn';
    del.textContent = '✕';
    del.onclick = () => deleteReaderBookmark(bm.id);
    li.appendChild(btn);
    li.appendChild(del);
    ul.appendChild(li);
  });
}

async function deleteReaderBookmark(bmId) {
  const bookId = document.body.dataset.bookId;
  const res = await fetch(`/api/book/${bookId}/bookmarks`, {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrfToken() },
    body: JSON.stringify({ id: bmId }),
  });
  if (res.ok) {
    const data = await res.json();
    renderReaderBookmarksList(data.bookmarks || []);
  }
}

function renderReaderNotesList(notes) {
  const ul = document.getElementById('reader-notes-list');
  if (!ul) return;
  ul.innerHTML = '';
  if (!notes.length) {
    ul.innerHTML = '<li class="meta">No notes yet.</li>';
    return;
  }
  notes.forEach((nt) => {
    const li = document.createElement('li');
    const wrap = document.createElement('div');
    const sm = document.createElement('small');
    sm.className = 'meta';
    sm.textContent = `Page ${nt.page_number}`;
    const p = document.createElement('p');
    p.style.margin = '2px 0 0';
    p.textContent = nt.note_text;
    wrap.appendChild(sm);
    wrap.appendChild(p);
    const del = document.createElement('button');
    del.type = 'button';
    del.className = 'text-link-btn';
    del.textContent = '✕';
    del.onclick = () => deleteReaderNote(nt.id);
    li.appendChild(wrap);
    li.appendChild(del);
    ul.appendChild(li);
  });
}

async function deleteReaderNote(noteId) {
  const bookId = document.body.dataset.bookId;
  const res = await fetch(`/api/book/${bookId}/notes`, {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrfToken() },
    body: JSON.stringify({ id: noteId }),
  });
  if (res.ok) {
    const data = await res.json();
    renderReaderNotesList(data.notes || []);
  }
}

async function requestOtpPayload(payload) {
  const res = await fetch('/api/otp/send', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrfToken() },
    body: JSON.stringify(payload),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.ok) {
    throw new Error(data.error || 'Could not send OTP.');
  }
  return data;
}

function initOtpDigitWidgets() {
  document.querySelectorAll('.lv-otp-digits').forEach((group) => {
    const targetId = group.dataset.otpTarget;
    const hiddenInput = targetId ? document.getElementById(targetId) : null;
    const boxes = Array.from(group.querySelectorAll('.lv-otp-digit'));
    if (!boxes.length || !hiddenInput) return;

    const syncHidden = () => {
      const code = boxes.map((b) => b.value.replace(/\D/g, '')).join('');
      hiddenInput.value = code;
      boxes.forEach((b) => b.classList.toggle('is-filled', b.value !== ''));
      group.classList.remove('is-error');
    };

    boxes.forEach((box, idx) => {
      box.addEventListener('input', () => {
        const clean = box.value.replace(/\D/g, '');
        if (clean.length > 1) {
          clean.slice(0, boxes.length - idx).split('').forEach((ch, offset) => {
            if (boxes[idx + offset]) boxes[idx + offset].value = ch;
          });
          syncHidden();
          const nextIdx = Math.min(boxes.length - 1, idx + clean.length);
          boxes[nextIdx].focus();
          return;
        }
        box.value = clean;
        syncHidden();
        if (clean && idx < boxes.length - 1) {
          boxes[idx + 1].focus();
        }
      });

      box.addEventListener('keydown', (evt) => {
        if (evt.key === 'Backspace' && !box.value && idx > 0) {
          boxes[idx - 1].value = '';
          syncHidden();
          boxes[idx - 1].focus();
        } else if (evt.key === 'ArrowLeft' && idx > 0) {
          evt.preventDefault();
          boxes[idx - 1].focus();
        } else if (evt.key === 'ArrowRight' && idx < boxes.length - 1) {
          evt.preventDefault();
          boxes[idx + 1].focus();
        }
      });

      box.addEventListener('paste', (evt) => {
        const text = (evt.clipboardData || window.clipboardData)?.getData('text') || '';
        const digits = text.replace(/\D/g, '').slice(0, boxes.length);
        if (!digits) return;
        evt.preventDefault();
        digits.split('').forEach((ch, i) => {
          if (boxes[i]) boxes[i].value = ch;
        });
        syncHidden();
        boxes[Math.min(boxes.length - 1, digits.length - 1)].focus();
      });
    });

    const form = group.closest('form');
    if (form && group.dataset.otpOptional !== 'true') {
      form.addEventListener('submit', (evt) => {
        syncHidden();
        if (hiddenInput.value.length !== 6) {
          evt.preventDefault();
          group.classList.add('is-error');
          const firstEmpty = boxes.find((b) => !b.value) || boxes[0];
          firstEmpty.focus();
          showToast('Please enter the 6-digit verification code.');
        }
      });
    }
  });
}

document.addEventListener('DOMContentLoaded', initOtpDigitWidgets);

function startOtpCooldown(btn, defaultLabel) {
  if (!btn) return;
  if (btn._otpTimer) clearInterval(btn._otpTimer);
  let remaining = 30;
  btn.disabled = true;
  btn.textContent = `Resend in ${remaining}s`;
  btn._otpTimer = setInterval(() => {
    remaining -= 1;
    if (remaining <= 0) {
      clearInterval(btn._otpTimer);
      btn._otpTimer = null;
      btn.disabled = false;
      btn.textContent = defaultLabel || 'Resend code';
    } else {
      btn.textContent = `Resend in ${remaining}s`;
    }
  }, 1000);
}

function renderOtpPreview(statusEl, items) {
  if (!statusEl) return;
  const item = items && items[0];
  if (!item) return;
  statusEl.innerHTML = '';

  const textSpan = document.createElement('span');
  textSpan.textContent = `✓ Verification code sent to ${item.masked}`;
  statusEl.appendChild(textSpan);

  if (item.preview_code) {
    const chip = document.createElement('span');
    chip.className = 'lv-otp-dev-chip';
    chip.append('Code: ');
    const code = document.createElement('code');
    code.textContent = item.preview_code;
    chip.appendChild(code);
    statusEl.appendChild(chip);
  }
  statusEl.classList.remove('hidden');
}

async function sendSignupOtps(btn) {
  const email = document.getElementById('signup-email-input')?.value?.trim() || '';
  const statusEl = document.getElementById('signup-otp-preview');
  try {
    const data = await requestOtpPayload({ purpose: 'signup', email });
    renderOtpPreview(statusEl, [data.email]);
    startOtpCooldown(btn, 'Resend code');
    document.querySelector('#signup-otp-digits .lv-otp-digit')?.focus();
    showToast(`Verification code sent to ${data.email.masked}`);
  } catch (err) {
    showToast(err.message);
  }
}

async function sendLoginInlineOtps(btn) {
  const username = document.getElementById('login-identifier-input')?.value?.trim() || '';
  const password = document.getElementById('login-password-input')?.value || '';
  const statusEl = document.getElementById('login-otp-preview');
  const fieldsEl = document.getElementById('login-otp-fields');
  try {
    const data = await requestOtpPayload({ purpose: 'login', username, password });
    if (data.admin_bypass) {
      if (statusEl) statusEl.classList.add('hidden');
      if (fieldsEl) fieldsEl.classList.add('hidden');
      showToast('Admin accounts sign in directly — click Sign In.');
      return;
    }
    renderOtpPreview(statusEl, [data.email]);
    if (fieldsEl) fieldsEl.classList.remove('hidden');
    startOtpCooldown(btn, 'Resend code');
    document.querySelector('#login-otp-digits .lv-otp-digit')?.focus();
    showToast(`Verification code sent to ${data.email.masked}`);
  } catch (err) {
    showToast(err.message);
  }
}

async function resendPendingLoginOtps(btn) {
  const statusEl = document.getElementById('login-verify-preview');
  try {
    const data = await requestOtpPayload({ purpose: 'login' });
    renderOtpPreview(statusEl, [data.email]);
    startOtpCooldown(btn, 'Resend code');
    document.querySelector('#login-verify-digits .lv-otp-digit')?.focus();
    showToast(`New verification code sent to ${data.email.masked}`);
  } catch (err) {
    showToast(err.message);
  }
}

async function sendForgotOtp(btn) {
  const contact = document.getElementById('forgot-contact-input')?.value?.trim() || '';
  const statusEl = document.getElementById('forgot-otp-preview');
  try {
    const data = await requestOtpPayload({ purpose: 'forgot', contact });
    renderOtpPreview(statusEl, [data.email]);
    startOtpCooldown(btn, 'Resend code');
    document.querySelector('#forgot-otp-digits .lv-otp-digit')?.focus();
    showToast(`Reset code sent to ${data.email.masked}`);
  } catch (err) {
    showToast(err.message);
  }
}

async function sendSettingsOtp(btn) {
  const statusEl = document.getElementById('settings-otp-preview');
  try {
    const data = await requestOtpPayload({ purpose: 'settings_password' });
    renderOtpPreview(statusEl, [data.email]);
    startOtpCooldown(btn, 'Resend code');
    document.querySelector('#settings-otp-digits .lv-otp-digit')?.focus();
    showToast(`Verification code sent to ${data.email.masked}`);
  } catch (err) {
    showToast(err.message);
  }
}

async function sendVisitorPassOtps(btn) {
  const email = document.getElementById('visitor-email-input')?.value?.trim() || '';
  const statusEl = document.getElementById('visitor-otp-preview');
  try {
    const data = await requestOtpPayload({ purpose: 'visitor_pass', email });
    renderOtpPreview(statusEl, [data.email]);
    startOtpCooldown(btn, 'Resend code');
    document.querySelector('#visitor-otp-digits .lv-otp-digit')?.focus();
    showToast(`Verification code sent to ${data.email.masked}`);
  } catch (err) {
    showToast(err.message);
  }
}

if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js', { scope: '/' })
      .then((reg) => {
        console.log('PWA Service Worker registered:', reg.scope);
        reg.update();
      })
      .catch((err) => console.log('Service Worker registration failed:', err));
  });
}