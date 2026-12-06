"""Domain constants, multilingual catalog metadata, UI translations, and shelf/recommendation builders for Qelivra."""

BRAND_NAME = "Qelivra"
BRAND_TAGLINE = "One World. Millions of Stories."

DEFAULT_LANGUAGES = [
    {"code": "en", "name": "English", "native_name": "English", "is_rtl": False},
    {"code": "ta", "name": "Tamil", "native_name": "தமிழ்", "is_rtl": False},
    {"code": "hi", "name": "Hindi", "native_name": "हिन्दी", "is_rtl": False},
    {"code": "ml", "name": "Malayalam", "native_name": "മലയാളം", "is_rtl": False},
    {"code": "te", "name": "Telugu", "native_name": "తెలుగు", "is_rtl": False},
    {"code": "kn", "name": "Kannada", "native_name": "ಕನ್ನಡ", "is_rtl": False},
    {"code": "bn", "name": "Bengali", "native_name": "বাংলা", "is_rtl": False},
    {"code": "mr", "name": "Marathi", "native_name": "मराठी", "is_rtl": False},
    {"code": "ja", "name": "Japanese", "native_name": "日本語", "is_rtl": False},
    {"code": "ko", "name": "Korean", "native_name": "한국어", "is_rtl": False},
    {"code": "zh", "name": "Chinese", "native_name": "中文", "is_rtl": False},
    {"code": "fr", "name": "French", "native_name": "Français", "is_rtl": False},
    {"code": "es", "name": "Spanish", "native_name": "Español", "is_rtl": False},
    {"code": "de", "name": "German", "native_name": "Deutsch", "is_rtl": False},
]

RTL_LANGUAGE_NAMES = {lang["name"].lower() for lang in DEFAULT_LANGUAGES if lang["is_rtl"]}
RTL_LANGUAGE_CODES = {lang["code"].lower() for lang in DEFAULT_LANGUAGES if lang["is_rtl"]}

WORLD_COUNTRIES = [
    "Argentina", "Australia", "Austria", "Bangladesh", "Belgium", "Brazil",
    "Canada", "Chile", "China", "Colombia", "Czech Republic", "Denmark",
    "Egypt", "Finland", "France", "Germany", "Ghana", "Greece",
    "Hong Kong SAR", "India", "Indonesia", "Ireland", "Israel", "Italy",
    "Japan", "Kenya", "Malaysia", "Mexico", "Morocco", "Nepal",
    "Netherlands", "New Zealand", "Nigeria", "Norway", "Pakistan", "Peru",
    "Philippines", "Poland", "Portugal", "Qatar", "Saudi Arabia", "Singapore",
    "South Africa", "South Korea", "Spain", "Sri Lanka", "Sweden", "Switzerland",
    "Taiwan", "Thailand", "Turkey", "United Arab Emirates", "United Kingdom",
    "United States", "Vietnam", "Other Country / Region",
]

INTL_DIAL_CODES = [
    ("+1", "+1 US/CA"),
    ("+44", "+44 UK"),
    ("+91", "+91 IN"),
    ("+61", "+61 AU"),
    ("+81", "+81 JP"),
    ("+82", "+82 KR"),
    ("+65", "+65 SG"),
    ("+49", "+49 DE"),
    ("+33", "+33 FR"),
    ("+34", "+34 ES"),
    ("+39", "+39 IT"),
    ("+31", "+31 NL"),
    ("+41", "+41 CH"),
    ("+46", "+46 SE"),
    ("+971", "+971 UAE"),
    ("+966", "+966 SA"),
    ("+86", "+86 CN"),
    ("+60", "+60 MY"),
    ("+62", "+62 ID"),
    ("+63", "+63 PH"),
    ("+66", "+66 TH"),
    ("+84", "+84 VN"),
    ("+55", "+55 BR"),
    ("+52", "+52 MX"),
    ("+27", "+27 ZA"),
    ("+234", "+234 NG"),
    ("+254", "+254 KE"),
    ("+20", "+20 EG"),
    ("+880", "+880 BD"),
    ("+94", "+94 LK"),
]


def split_intl_phone(raw_phone, default_code="+1"):
    """Split an international phone string into (dial_code, local_number)."""
    val = str(raw_phone or "").strip()
    if not val:
        return default_code, ""
    for code, _label in sorted(INTL_DIAL_CODES, key=lambda x: len(x[0]), reverse=True):
        if val.startswith(code):
            return code, val[len(code):].lstrip(" -")
    return default_code, val

CATEGORY_TAXONOMY = [
    {
        "name": "Academic",
        "sort_order": 1,
        "subcategories": [
            "School Books",
            "College Books",
            "Engineering",
            "Computer Science",
            "Mathematics",
            "Physics",
            "Chemistry",
            "Medical",
            "Management",
            "Competitive Exams",
        ],
    },
    {
        "name": "Literature",
        "sort_order": 2,
        "subcategories": [
            "Novels",
            "Short Stories",
            "Poetry",
            "Classic Literature",
            "Modern Literature",
            "Historical Fiction",
        ],
    },
    {
        "name": "Fiction",
        "sort_order": 3,
        "subcategories": [
            "Fantasy",
            "Mystery",
            "Thriller",
            "Horror",
            "Romance",
            "Adventure",
            "Science Fiction",
            "Crime Fiction",
        ],
    },
    {
        "name": "Manga and Comics",
        "sort_order": 4,
        "subcategories": [
            "Japanese Manga",
            "Korean Manhwa",
            "Chinese Manhua",
            "Webtoons",
            "Graphic Novels",
            "Superhero Comics",
            "Original Comics",
        ],
    },
    {
        "name": "Creator Publications",
        "sort_order": 5,
        "subcategories": [
            "Independent Authors",
            "Independent Artists",
            "Self-Published Books",
            "Original Stories",
            "Illustrated Stories",
        ],
    },
    {
        "name": "Knowledge",
        "sort_order": 6,
        "subcategories": [
            "Technology",
            "Science",
            "History",
            "Psychology",
            "Philosophy",
            "Business",
        ],
    },
]

BOOK_TYPES = [
    "Book",
    "Textbook",
    "Novel",
    "Manga",
    "Manhwa",
    "Manhua",
    "Webtoon",
    "Graphic Novel",
    "Comic",
    "Short Story",
    "Poetry",
    "Research / Reference",
    "Independent Publication",
]

ALLOWED_BOOK_EXTENSIONS = {
    ".pdf",
    ".epub",
    ".cbz",
    ".zip",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".txt",
}

READABLE_FORMATS = {"pdf", "epub", "cbz", "zip", "image", "txt"}

UI_LANGUAGES = [
    {"code": "en", "label": "English"},
    {"code": "ta", "label": "தமிழ் (Tamil)"},
    {"code": "hi", "label": "हिन्दी (Hindi)"},
    {"code": "ja", "label": "日本語 (Japanese)"},
    {"code": "es", "label": "Español (Spanish)"},
    {"code": "fr", "label": "Français (French)"},
]

UI_TRANSLATIONS = {
    "en": {
        "nav_home": "Home",
        "nav_discover": "Discover",
        "nav_categories": "Categories",
        "nav_languages": "Languages",
        "nav_manga": "Manga",
        "nav_creators": "Creators",
        "nav_bookshelf": "My Bookshelf",
        "nav_authors": "Authors",
        "nav_community": "Community",
        "nav_library": "My Library",
        "nav_creator_hub": "Creator Hub",
        "search_placeholder": "Search title, author, ISBN, tags, language...",
        "hero_cta_explore": "Explore Catalog",
        "hero_cta_join": "Join Qelivra Free",
        "read_now": "Read Now",
        "download": "Download",
        "view_all": "View All",
    },
    "ta": {
        "nav_home": "முகப்பு",
        "nav_discover": "கண்டறியவும்",
        "nav_categories": "பிரிவுகள்",
        "nav_languages": "மொழிகள்",
        "nav_manga": "மங்கா",
        "nav_creators": "படைப்பாளர்கள்",
        "nav_bookshelf": "என் நூலகம்",
        "nav_authors": "எழுத்தாளர்கள்",
        "nav_community": "சமூகம்",
        "nav_library": "என் நூலகம்",
        "nav_creator_hub": "படைப்பாளர் மையம்",
        "search_placeholder": "நூல், எழுத்தாளர், ISBN, மொழி தேடுக...",
        "hero_cta_explore": "நூலகத்தைக் காண்க",
        "hero_cta_join": "இலவசமாக இணையுங்கள்",
        "read_now": "இப்போது படிக்க",
        "download": "பதிவிறக்கம்",
        "view_all": "அனைத்தும்",
    },
    "hi": {
        "nav_home": "होम",
        "nav_discover": "खोजें",
        "nav_categories": "श्रेणियाँ",
        "nav_languages": "भाषाएँ",
        "nav_manga": "मंगा",
        "nav_creators": "रचनाकार",
        "nav_bookshelf": "मेरी किताबें",
        "nav_authors": "लेखक",
        "nav_community": "समुदाय",
        "nav_library": "मेरा पुस्तकालय",
        "nav_creator_hub": "क्रिएटर हब",
        "search_placeholder": "पुस्तक, लेखक, ISBN, भाषा खोजें...",
        "hero_cta_explore": "संग्रह देखें",
        "hero_cta_join": "मुफ्त जुड़ें",
        "read_now": "अभी पढ़ें",
        "download": "डाउनलोड",
        "view_all": "सभी देखें",
    },
    "ja": {
        "nav_home": "ホーム",
        "nav_discover": "見つける",
        "nav_categories": "カテゴリー",
        "nav_languages": "言語",
        "nav_manga": "マンガ",
        "nav_creators": "クリエイター",
        "nav_bookshelf": "マイ本棚",
        "nav_authors": "著者",
        "nav_community": "コミュニティ",
        "nav_library": "マイライブラリ",
        "nav_creator_hub": "クリエイターハブ",
        "search_placeholder": "タイトル、著者、ISBN、言語で検索...",
        "hero_cta_explore": "カタログを見る",
        "hero_cta_join": "無料登録",
        "read_now": "今すぐ読む",
        "download": "ダウンロード",
        "view_all": "すべて見る",
    },
    "es": {
        "nav_home": "Inicio",
        "nav_discover": "Descubrir",
        "nav_categories": "Categorías",
        "nav_languages": "Idiomas",
        "nav_manga": "Manga",
        "nav_creators": "Creadores",
        "nav_bookshelf": "Mi Estante",
        "nav_authors": "Autores",
        "nav_community": "Comunidad",
        "nav_library": "Mi Biblioteca",
        "nav_creator_hub": "Centro Creador",
        "search_placeholder": "Buscar título, autor, ISBN, idioma...",
        "hero_cta_explore": "Explorar Catálogo",
        "hero_cta_join": "Únete Gratis",
        "read_now": "Leer Ahora",
        "download": "Descargar",
        "view_all": "Ver Todo",
    },
    "fr": {
        "nav_home": "Accueil",
        "nav_discover": "Découvrir",
        "nav_categories": "Catégories",
        "nav_languages": "Langues",
        "nav_manga": "Manga",
        "nav_creators": "Créateurs",
        "nav_bookshelf": "Ma Bibliothèque",
        "nav_authors": "Auteurs",
        "nav_community": "Communauté",
        "nav_library": "Ma Bibliothèque",
        "nav_creator_hub": "Espace Créateur",
        "search_placeholder": "Rechercher titre, auteur, ISBN, langue...",
        "hero_cta_explore": "Explorer le Catalogue",
        "hero_cta_join": "Rejoindre Qelivra",
        "read_now": "Lire",
        "download": "Télécharger",
        "view_all": "Voir Tout",
    },
    "ar": {
        "nav_home": "الرئيسية",
        "nav_discover": "استكشف",
        "nav_categories": "التصنيفات",
        "nav_languages": "اللغات",
        "nav_manga": "المانغا",
        "nav_creators": "المبدعون",
        "nav_bookshelf": "رف كتبي",
        "nav_authors": "المؤلفون",
        "nav_community": "المجتمع",
        "nav_library": "مكتبتي",
        "nav_creator_hub": "مركز المبدعين",
        "search_placeholder": "ابحث بالعنوان أو المؤلف أو اللغة...",
        "hero_cta_explore": "تصفح المكتبة",
        "hero_cta_join": "انضم مجاناً",
        "read_now": "اقرأ الآن",
        "download": "تحميل",
        "view_all": "عرض الكل",
    },
}


def get_ui_strings(lang_code):
    code = (lang_code or "en").strip().lower()
    base = dict(UI_TRANSLATIONS["en"])
    if code in UI_TRANSLATIONS:
        base.update(UI_TRANSLATIONS[code])
    return base


def detect_file_format(filename):
    if not filename or "." not in filename:
        return "unknown"
    ext = "." + filename.rsplit(".", 1)[1].lower()
    if ext == ".pdf":
        return "pdf"
    if ext == ".epub":
        return "epub"
    if ext in {".cbz", ".zip"}:
        return "cbz"
    if ext in {".png", ".jpg", ".jpeg", ".webp"}:
        return "image"
    if ext == ".txt":
        return "txt"
    return ext.lstrip(".")


def is_rtl_language(language_name):
    val = (language_name or "").strip().lower()
    return val in RTL_LANGUAGE_NAMES or val in RTL_LANGUAGE_CODES


def compute_recommendations(books, user_states=None, downloaded_ids=None, preferred_languages=None, limit=12):
    """Transparent rule-based book recommender using reading history, categories, languages, authors, and ratings."""
    if not books:
        return []
    user_states = user_states or {}
    bookmarks = set(str(x) for x in user_states.get("bookmarks", []))
    statuses = user_states.get("statuses", {})
    downloaded_ids = set(str(x) for x in (downloaded_ids or set()))
    pref_langs = {l.strip().lower() for l in (preferred_languages or []) if l and l.strip()}

    engaged_ids = bookmarks | downloaded_ids | set(statuses.keys())
    fav_categories = {}
    fav_authors = {}
    fav_langs = {}

    for b in books:
        bid = str(b.get("id"))
        if bid in engaged_ids:
            cat = (b.get("category_name") or "").strip().lower()
            auth = (b.get("author") or "").strip().lower()
            lang = (b.get("language") or "English").strip().lower()
            if cat:
                fav_categories[cat] = fav_categories.get(cat, 0) + 1
            if auth:
                fav_authors[auth] = fav_authors.get(auth, 0) + 1
            if lang:
                fav_langs[lang] = fav_langs.get(lang, 0) + 1

    scored = []
    for b in books:
        bid = str(b.get("id"))
        cat = (b.get("category_name") or "").strip().lower()
        auth = (b.get("author") or "").strip().lower()
        lang = (b.get("language") or "English").strip().lower()
        rating = float(b.get("avg_rating") or 0)
        reviews = int(b.get("review_count") or 0)
        downloads = int(b.get("download_count") or 0)

        score = (rating * 2.0) + min(reviews, 20) * 0.3 + min(downloads, 50) * 0.08
        if cat in fav_categories:
            score += 3.5 * fav_categories[cat]
        if auth in fav_authors:
            score += 4.0 * fav_authors[auth]
        if lang in fav_langs:
            score += 2.0 * fav_langs[lang]
        if lang in pref_langs:
            score += 3.0
        if b.get("is_editors_pick"):
            score += 1.5
        if bid in engaged_ids:
            score -= 2.5  # Prefer surfacing fresh discoveries first

        scored.append((score, b))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [b for _, b in scored[:limit]]


def _is_academic(book):
    cat = (book.get("category_name") or "").lower()
    sub = (book.get("subcategory_name") or "").lower()
    btype = (book.get("book_type") or "").lower()
    keywords = ("academic", "school", "college", "engineering", "math", "physics", "chemistry", "medical", "computer", "exam", "lesson", "textbook")
    return btype == "textbook" or any(k in cat or k in sub for k in keywords)


def _is_manga_family(book, sub_filter=None):
    cat = (book.get("category_name") or "").lower()
    sub = (book.get("subcategory_name") or "").lower()
    btype = (book.get("book_type") or "").lower()
    tags = (book.get("tags") or "").lower()
    if sub_filter:
        return sub_filter in sub or sub_filter in btype or sub_filter in tags or sub_filter in cat
    return any(k in cat or k in sub or k in btype or k in tags for k in ("manga", "manhwa", "manhua", "webtoon", "comic", "graphic novel"))


def build_homepage_shelves(books, user_states=None, downloaded_ids=None, preferred_languages=None, recent_download_counts=None):
    """Build the 15 dynamic Qelivra discovery shelves strictly from real database records."""
    user_states = user_states or {"bookmarks": [], "statuses": {}, "progress": {}}
    statuses = user_states.get("statuses", {})
    progress = user_states.get("progress", {})
    recent_download_counts = recent_download_counts or {}

    continue_ids = {
        str(bid)
        for bid, st in statuses.items()
        if st == "reading"
    } | {
        str(bid)
        for bid, p in progress.items()
        if int((p or {}).get("progress_pct") or 0) < 100
    }

    continue_reading = [b for b in books if str(b.get("id")) in continue_ids][:12]
    recommended = compute_recommendations(
        books,
        user_states=user_states,
        downloaded_ids=downloaded_ids,
        preferred_languages=preferred_languages,
        limit=12,
    )
    trending_week = sorted(
        books,
        key=lambda b: (
            int(recent_download_counts.get(b.get("id"), 0)),
            int(b.get("download_count") or 0),
            float(b.get("avg_rating") or 0),
        ),
        reverse=True,
    )[:12]
    popular_books = sorted(
        books,
        key=lambda b: (int(b.get("download_count") or 0), int(b.get("review_count") or 0), float(b.get("avg_rating") or 0)),
        reverse=True,
    )[:12]
    new_arrivals = sorted(
        books,
        key=lambda b: (b.get("uploaded_at") or "", int(b.get("id") or 0)),
        reverse=True,
    )[:12]
    recently_added = list(new_arrivals)
    editors_picks = [b for b in books if b.get("is_editors_pick")][:12]
    award_winning = [b for b in books if b.get("is_award_winner")][:12]
    popular_manga = [b for b in books if _is_manga_family(b, "manga")][:12]
    trending_manhwa = [b for b in books if _is_manga_family(b, "manhwa") or _is_manga_family(b, "webtoon")][:12]
    independent_creators = [
        b
        for b in books
        if b.get("creator_id")
        or "creator" in (b.get("category_name") or "").lower()
        or "independent" in (b.get("subcategory_name") or "").lower()
        or "independent" in (b.get("book_type") or "").lower()
    ][:12]
    academic_essentials = [b for b in books if _is_academic(b)][:12]
    tamil_literature = [b for b in books if (b.get("language") or "").strip().lower() == "tamil"][:12]
    international_fiction = [
        b
        for b in books
        if (b.get("language") or "English").strip().lower() != "english"
        or "fiction" in (b.get("category_name") or "").lower()
        or "literature" in (b.get("category_name") or "").lower()
    ][:12]
    hidden_gems = sorted(
        [b for b in books if float(b.get("avg_rating") or 0) >= 3.5 or int(b.get("download_count") or 0) <= 10],
        key=lambda b: (float(b.get("avg_rating") or 0), -int(b.get("download_count") or 0), int(b.get("id") or 0)),
        reverse=True,
    )[:12]

    return [
        {"key": "continue-reading", "title": "Continue Reading", "subtitle": "Pick up right where you left off", "books": continue_reading, "filter_url": "/my-library?tab=reading", "requires_auth": True},
        {"key": "recommended", "title": "Recommended For You", "subtitle": "Matched to your languages, categories, and reading history", "books": recommended, "filter_url": "/discover?sort=rating"},
        {"key": "trending-week", "title": "Trending This Week", "subtitle": "Fastest rising titles across Qelivra readers", "books": trending_week, "filter_url": "/discover?sort=downloads"},
        {"key": "popular", "title": "Popular Books", "subtitle": "Most downloaded and reviewed across the library", "books": popular_books, "filter_url": "/discover?sort=downloads"},
        {"key": "new-arrivals", "title": "New Arrivals", "subtitle": "Freshly published editions and new uploads", "books": new_arrivals, "filter_url": "/discover?sort=recent"},
        {"key": "recently-added", "title": "Recently Added", "subtitle": "Latest additions to the catalog", "books": recently_added, "filter_url": "/discover?sort=recent"},
        {"key": "editors-picks", "title": "Editor's Picks", "subtitle": "Curated selections from our editorial board", "books": editors_picks, "filter_url": "/discover?featured=editors"},
        {"key": "award-winning", "title": "Award-Winning Books", "subtitle": "Recognized works of distinction", "books": award_winning, "filter_url": "/discover?featured=awards"},
        {"key": "popular-manga", "title": "Popular Manga", "subtitle": "Japanese manga and illustrated volumes", "books": popular_manga, "filter_url": "/manga?type=manga"},
        {"key": "trending-manhwa", "title": "Trending Manhwa", "subtitle": "Korean manhwa & vertical-scroll webtoons", "books": trending_manhwa, "filter_url": "/manga?type=manhwa"},
        {"key": "independent-creators", "title": "Independent Creators", "subtitle": "Original stories by independent authors and artists", "books": independent_creators, "filter_url": "/discover?type=Independent+Publication"},
        {"key": "academic-essentials", "title": "Academic Essentials", "subtitle": "Textbooks, engineering, medical & exam prep", "books": academic_essentials, "filter_url": "/categories/academic"},
        {"key": "tamil-literature", "title": "Tamil Literature", "subtitle": "தமிழ் இலக்கியம் & படைப்புகள்", "books": tamil_literature, "filter_url": "/languages/Tamil"},
        {"key": "international-fiction", "title": "International Fiction", "subtitle": "Stories spanning languages and cultures", "books": international_fiction, "filter_url": "/categories/fiction"},
        {"key": "hidden-gems", "title": "Hidden Gems", "subtitle": "Highly rated works waiting to be discovered", "books": hidden_gems, "filter_url": "/discover?sort=rating"},
    ]
