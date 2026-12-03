function switchAuthSubTab(mode) {
  const loginTab = document.getElementById('auth-tab-login');
  const signupTab = document.getElementById('auth-tab-signup');
  const loginSub = document.getElementById('auth-sub-login');
  const signupSub = document.getElementById('auth-sub-signup');

  if (mode === 'signup') {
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

  const sections = document.querySelectorAll('.panel');
  sections.forEach((section) => section.classList.remove('active'));

  const target = document.getElementById(targetId);
  if (target) target.classList.add('active');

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
  const shareTitle = title || 'LitVerse';
  if (navigator.share) {
    navigator.share({
      title: shareTitle,
      text: `Check out "${shareTitle}" on LitVerse:`,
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
    return JSON.parse(localStorage.getItem('litverse_bookmarks') || '[]');
  } catch (e) {
    return [];
  }
}

function saveBookmarks(bookmarks) {
  try {
    localStorage.setItem('litverse_bookmarks', JSON.stringify(bookmarks));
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

  const allBookCards = document.querySelectorAll('#books-grid-container .book-card');
  let count = 0;

  favContainer.querySelectorAll('.book-card').forEach((card) => card.remove());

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
  document.getElementById('edit-book-author').value = btn.dataset.author || '';
  const aboutEl = document.getElementById('edit-book-about-author');
  if (aboutEl) aboutEl.value = btn.dataset.aboutAuthor || '';
  document.getElementById('edit-book-category').value = btn.dataset.categoryId || '';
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

function closeEditModal() {
  const modal = document.getElementById('edit-book-modal');
  if (modal) modal.classList.add('hidden');
}

document.addEventListener('DOMContentLoaded', () => {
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

  // Hydrate server-synced bookmarks & reading statuses when logged in
  if (document.body.dataset.loggedIn === 'true' && document.body.dataset.userStates) {
    try {
      const serverStates = JSON.parse(document.body.dataset.userStates);
      if (Array.isArray(serverStates.bookmarks)) {
        saveBookmarks(serverStates.bookmarks.map(String));
      }
      if (serverStates.statuses && typeof serverStates.statuses === 'object') {
        localStorage.setItem('litverse_reading_status', JSON.stringify(serverStates.statuses));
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
  const savedTheme = localStorage.getItem('litverse_theme') || 'dark';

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
      localStorage.setItem('litverse_theme', isLight ? 'light' : 'dark');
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
      return JSON.parse(localStorage.getItem('litverse_reading_status') || '{}');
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
      localStorage.setItem('litverse_reading_status', JSON.stringify(statuses));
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

    const cards = Array.from(bookGrid.querySelectorAll('.book-card'));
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

  // Reader Studio controls
  if (document.body.classList.contains('reader-studio-body')) {
    const bookId = document.body.dataset.bookId;
    const modeBtns = document.querySelectorAll('.reader-mode-btn');
    const savedMode = localStorage.getItem('litverse_reader_mode') || 'dark';
    const applyReaderMode = (mode) => {
      document.body.classList.remove('reader-mode-sepia', 'reader-mode-light');
      if (mode === 'sepia') document.body.classList.add('reader-mode-sepia');
      if (mode === 'light') document.body.classList.add('reader-mode-light');
      modeBtns.forEach((b) => b.classList.toggle('active', b.dataset.readerMode === mode));
      localStorage.setItem('litverse_reader_mode', mode);
    };
    applyReaderMode(savedMode);
    modeBtns.forEach((btn) => btn.addEventListener('click', () => applyReaderMode(btn.dataset.readerMode)));

    const saveProgressBtn = document.getElementById('save-reader-progress-btn');
    const pageInput = document.getElementById('reader-last-page');
    const pctInput = document.getElementById('reader-progress-pct');
    const barFill = document.getElementById('reader-progress-bar-fill');
    if (saveProgressBtn && bookId) {
      saveProgressBtn.addEventListener('click', async () => {
        const last_page = Math.max(1, parseInt(pageInput?.value || '1', 10) || 1);
        const progress_pct = Math.max(0, Math.min(100, parseInt(pctInput?.value || '0', 10) || 0));
        if (barFill) barFill.style.width = `${progress_pct}%`;
        await syncBookStateToServer(bookId, {
          last_page,
          progress_pct,
          reading_status: progress_pct >= 100 ? 'completed' : 'reading',
        });
        showToast(`📖 Saved page ${last_page} (${progress_pct}%)`);
      });
    }

    const readerFsBtn = document.getElementById('reader-fullscreen-btn');
    const readerViewport = document.getElementById('reader-viewport');
    if (readerFsBtn && readerViewport) {
      readerFsBtn.addEventListener('click', () => {
        if (!document.fullscreenElement) {
          document.documentElement.requestFullscreen?.().catch(() => {});
        } else {
          document.exitFullscreen?.().catch(() => {});
        }
      });
    }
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

// Digital Visitor ID Card Modal functions
function openIdCardModal(name, no, inst, phone) {
  const modal = document.getElementById('idcard-modal');
  if (!modal) return;

  if (name) {
    document.getElementById('card-student-name').textContent = name;
    const avatarEl = document.getElementById('card-avatar-initials');
    if (avatarEl) {
      const parts = String(name).trim().split(/\s+/);
      const initials = parts.length >= 2
        ? (parts[0][0] + parts[1][0]).toUpperCase()
        : String(name).trim().slice(0, 2).toUpperCase();
      avatarEl.textContent = initials || 'LV';
    }
  }
  if (no) document.getElementById('card-student-no').textContent = no;
  if (inst) document.getElementById('card-institution').textContent = inst;
  if (phone) document.getElementById('card-phone').textContent = phone;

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
        console.log('User installed LitVerse app');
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