"""Storage, fallback SQLite persistence, and document format extractors (EPUB/CBZ) for LitVerse."""

import html
import io
import re
import sqlite3
import time
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from threading import Lock

from litverse_catalog import CATEGORY_TAXONOMY, DEFAULT_LANGUAGES

_remote_missing_lock = Lock()
_remote_missing_tables = {}
REMOTE_MISSING_TTL = 300.0


def utc_now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_missing_table_or_col_error(err):
    msg = str(err)
    return (
        "PGRST205" in msg
        or "PGRST204" in msg
        or "42P01" in msg
        or "42703" in msg
        or "does not exist" in msg.lower()
        or "schema cache" in msg.lower()
    )


def is_remote_table_missing(supabase, table_name):
    """Return True if this Supabase client recently reported table_name missing (PGRST205/42P01)."""
    if not supabase or not table_name:
        return False
    now = time.monotonic()
    with _remote_missing_lock:
        entry = _remote_missing_tables.get(id(supabase))
        if not entry or entry.get("client") is not supabase:
            return False
        ts = entry["tables"].get(table_name)
        return ts is not None and (now - ts) < REMOTE_MISSING_TTL


def mark_remote_table_missing(supabase, table_name):
    """Remember that table_name is unavailable on this Supabase client to skip repeated slow HTTP errors."""
    if not supabase or not table_name:
        return
    now = time.monotonic()
    with _remote_missing_lock:
        key = id(supabase)
        entry = _remote_missing_tables.get(key)
        if not entry or entry.get("client") is not supabase:
            entry = {"client": supabase, "tables": {}}
            _remote_missing_tables[key] = entry
        entry["tables"][table_name] = now


def clear_remote_table_cache(supabase=None, table_name=None):
    with _remote_missing_lock:
        if supabase is None:
            _remote_missing_tables.clear()
            return
        entry = _remote_missing_tables.get(id(supabase))
        if not entry or entry.get("client") is not supabase:
            return
        if table_name:
            entry["tables"].pop(table_name, None)
        else:
            _remote_missing_tables.pop(id(supabase), None)


def get_local_conn(local_db_path):
    """Return a SQLite connection with all LitVerse fallback feature tables ensured."""
    conn = sqlite3.connect(local_db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS author_bios (
            book_id INTEGER PRIMARY KEY,
            about_author TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS book_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            username TEXT,
            title TEXT NOT NULL,
            author TEXT,
            category_name TEXT,
            notes TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS announcements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            badge TEXT NOT NULL DEFAULT 'Notice',
            is_pinned INTEGER NOT NULL DEFAULT 1,
            created_by INTEGER,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS user_book_states (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            book_id INTEGER NOT NULL,
            is_favorite INTEGER NOT NULL DEFAULT 0,
            reading_status TEXT NOT NULL DEFAULT '',
            last_page INTEGER NOT NULL DEFAULT 1,
            progress_pct INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            UNIQUE (user_id, book_id)
        );
        CREATE TABLE IF NOT EXISTS subcategories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category_id INTEGER NOT NULL,
            category_name TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL,
            slug TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 100,
            UNIQUE (category_id, name)
        );
        CREATE TABLE IF NOT EXISTS languages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL UNIQUE,
            native_name TEXT NOT NULL,
            is_rtl INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 100
        );
        CREATE TABLE IF NOT EXISTS creator_profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL UNIQUE,
            username TEXT DEFAULT '',
            pen_name TEXT NOT NULL,
            bio TEXT DEFAULT '',
            avatar_path TEXT DEFAULT '',
            languages TEXT DEFAULT 'English',
            website_url TEXT DEFAULT '',
            social_links TEXT DEFAULT '',
            is_verified INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS creator_applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            username TEXT DEFAULT '',
            pen_name TEXT NOT NULL,
            creator_type TEXT NOT NULL DEFAULT 'Independent Author',
            languages TEXT DEFAULT 'English',
            portfolio_url TEXT DEFAULT '',
            bio TEXT NOT NULL,
            rights_confirmed INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'pending',
            reviewed_by INTEGER,
            created_at TEXT NOT NULL,
            reviewed_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS user_shelves (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            description TEXT DEFAULT '',
            is_public INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            UNIQUE (user_id, name)
        );
        CREATE TABLE IF NOT EXISTS shelf_books (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shelf_id INTEGER NOT NULL,
            book_id INTEGER NOT NULL,
            added_at TEXT NOT NULL,
            UNIQUE (shelf_id, book_id)
        );
        CREATE TABLE IF NOT EXISTS reading_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            book_id INTEGER NOT NULL,
            last_page INTEGER NOT NULL DEFAULT 1,
            progress_pct INTEGER NOT NULL DEFAULT 0,
            last_opened_at TEXT NOT NULL,
            UNIQUE (user_id, book_id)
        );
        CREATE TABLE IF NOT EXISTS reading_bookmarks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            book_id INTEGER NOT NULL,
            page_number INTEGER NOT NULL DEFAULT 1,
            label TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS reading_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            book_id INTEGER NOT NULL,
            page_number INTEGER NOT NULL DEFAULT 1,
            note_text TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS book_comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            user_name TEXT DEFAULT 'Reader',
            content TEXT NOT NULL,
            is_hidden INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS author_follows (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            author_name TEXT NOT NULL,
            creator_id INTEGER,
            created_at TEXT NOT NULL,
            UNIQUE (user_id, author_name)
        );
        CREATE TABLE IF NOT EXISTS content_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            reporter_name TEXT DEFAULT 'Reader',
            target_type TEXT NOT NULL DEFAULT 'book',
            target_id INTEGER NOT NULL,
            reason TEXT NOT NULL,
            details TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            link TEXT DEFAULT '/',
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS book_extended_meta (
            book_id INTEGER PRIMARY KEY,
            original_title TEXT DEFAULT '',
            subcategory_name TEXT DEFAULT '',
            book_type TEXT DEFAULT 'Book',
            publisher TEXT DEFAULT '',
            series_name TEXT DEFAULT '',
            volume_number TEXT DEFAULT '',
            language TEXT DEFAULT 'English',
            isbn TEXT DEFAULT '',
            publication_year INTEGER,
            page_count INTEGER,
            tags TEXT DEFAULT '',
            allow_download INTEGER NOT NULL DEFAULT 1,
            approval_status TEXT NOT NULL DEFAULT 'approved',
            is_editors_pick INTEGER NOT NULL DEFAULT 0,
            is_award_winner INTEGER NOT NULL DEFAULT 0,
            creator_id INTEGER,
            file_format TEXT DEFAULT 'pdf'
        );
        """
    )
    for col_sql in (
        "ALTER TABLE user_book_states ADD COLUMN last_page INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE user_book_states ADD COLUMN progress_pct INTEGER NOT NULL DEFAULT 0",
    ):
        try:
            conn.execute(col_sql)
        except sqlite3.OperationalError:
            pass
    return conn


def slugify_text(value):
    return re.sub(r"[\W_]+", "-", str(value or "")).strip("-").lower()


def seed_taxonomy_and_languages(supabase, local_db_path):
    """Ensure default category taxonomy, subcategories, and 15 languages exist without overwriting existing records."""
    if supabase:
        try:
            existing_cats = supabase.table("categories").select("*").execute().data or []
            cat_by_name = {c["name"].strip().lower(): c for c in existing_cats if c.get("name")}
            for grp in CATEGORY_TAXONOMY:
                cname = grp["name"]
                if cname.lower() not in cat_by_name:
                    try:
                        res = supabase.table("categories").insert({
                            "name": cname,
                            "parent_group": cname,
                            "slug": slugify_text(cname),
                            "sort_order": grp["sort_order"],
                        }).execute()
                    except Exception:
                        res = supabase.table("categories").insert({"name": cname}).execute()
                    if res.data:
                        cat_by_name[cname.lower()] = res.data[0]
                cat_row = cat_by_name.get(cname.lower())
                if cat_row and not is_remote_table_missing(supabase, "subcategories"):
                    try:
                        existing_subs = supabase.table("subcategories").select("name").eq("category_id", cat_row["id"]).execute().data or []
                        existing_sub_names = {s["name"].strip().lower() for s in existing_subs if s.get("name")}
                        for idx, sub_name in enumerate(grp["subcategories"], start=1):
                            if sub_name.lower() not in existing_sub_names:
                                supabase.table("subcategories").insert({
                                    "category_id": cat_row["id"],
                                    "name": sub_name,
                                    "slug": slugify_text(sub_name),
                                    "sort_order": idx,
                                }).execute()
                    except Exception as exc:
                        if is_missing_table_or_col_error(exc):
                            mark_remote_table_missing(supabase, "subcategories")
            if not is_remote_table_missing(supabase, "languages"):
                try:
                    supabase.table("languages").delete().eq("code", "ar").execute()
                    existing_langs = supabase.table("languages").select("code").execute().data or []
                    existing_codes = {l["code"].lower() for l in existing_langs if l.get("code")}
                    for idx, lang in enumerate(DEFAULT_LANGUAGES, start=1):
                        if lang["code"].lower() not in existing_codes:
                            supabase.table("languages").insert({
                                "code": lang["code"],
                                "name": lang["name"],
                                "native_name": lang["native_name"],
                                "is_rtl": lang["is_rtl"],
                                "is_active": True,
                                "sort_order": idx,
                            }).execute()
                except Exception as exc:
                    if is_missing_table_or_col_error(exc):
                        mark_remote_table_missing(supabase, "languages")
        except Exception:
            pass

    # Always ensure SQLite fallback has languages & subcategories ready
    conn = get_local_conn(local_db_path)
    try:
        with conn:
            conn.execute("DELETE FROM languages WHERE LOWER(code) = 'ar' OR LOWER(name) = 'arabic'")
            for idx, lang in enumerate(DEFAULT_LANGUAGES, start=1):
                conn.execute(
                    "INSERT OR IGNORE INTO languages (code, name, native_name, is_rtl, is_active, sort_order) VALUES (?, ?, ?, ?, 1, ?)",
                    (lang["code"], lang["name"], lang["native_name"], 1 if lang["is_rtl"] else 0, idx),
                )
            for grp_idx, grp in enumerate(CATEGORY_TAXONOMY, start=1):
                for sub_idx, sub_name in enumerate(grp["subcategories"], start=1):
                    conn.execute(
                        "INSERT OR IGNORE INTO subcategories (category_id, category_name, name, slug, sort_order) VALUES (?, ?, ?, ?, ?)",
                        (grp_idx, grp["name"], sub_name, slugify_text(sub_name), sub_idx),
                    )
    finally:
        conn.close()


def _sanitize_epub_html(raw_html):
    """Strip scripts, iframes, and event handlers from EPUB XHTML for safe inline reading."""
    cleaned = re.sub(r"<(script|style|iframe|object|embed)\b[^>]*>.*?</\1>", "", raw_html, flags=re.I | re.S)
    cleaned = re.sub(r"\son[a-z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", cleaned, flags=re.I)
    body_match = re.search(r"<body[^>]*>(.*?)</body>", cleaned, flags=re.I | re.S)
    return (body_match.group(1) if body_match else cleaned).strip()


def extract_epub_chapters(raw_bytes):
    """Extract ordered readable chapters from an EPUB archive using stdlib zipfile + XML."""
    chapters = []
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        names = set(zf.namelist())
        opf_path = None
        if "META-INF/container.xml" in names:
            c_xml = ET.fromstring(zf.read("META-INF/container.xml"))
            for elem in c_xml.iter():
                if elem.tag.endswith("rootfile") and elem.attrib.get("full-path"):
                    opf_path = elem.attrib["full-path"]
                    break
        spine_files = []
        if opf_path and opf_path in names:
            base_dir = opf_path.rsplit("/", 1)[0] + "/" if "/" in opf_path else ""
            opf_xml = ET.fromstring(zf.read(opf_path))
            manifest = {}
            for item in opf_xml.iter():
                if item.tag.endswith("item"):
                    iid = item.attrib.get("id")
                    href = item.attrib.get("href")
                    mtype = item.attrib.get("media-type", "")
                    if iid and href and ("html" in mtype or href.lower().endswith((".xhtml", ".html", ".htm"))):
                        manifest[iid] = base_dir + href.lstrip("/")
            for itemref in opf_xml.iter():
                if itemref.tag.endswith("itemref"):
                    ref_id = itemref.attrib.get("idref")
                    if ref_id in manifest and manifest[ref_id] in names:
                        spine_files.append(manifest[ref_id])

        if not spine_files:
            spine_files = sorted(n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")))

        for idx, path in enumerate(spine_files, start=1):
            raw_text = zf.read(path).decode("utf-8", errors="replace")
            title_match = re.search(r"<title[^>]*>(.*?)</title>", raw_text, flags=re.I | re.S)
            heading_match = re.search(r"<h[12][^>]*>(.*?)</h[12]>", raw_text, flags=re.I | re.S)
            raw_title = (heading_match.group(1) if heading_match else (title_match.group(1) if title_match else "")) or ""
            clean_title = re.sub(r"<[^>]+>", "", html.unescape(raw_title)).strip() or f"Chapter {idx}"
            body_html = _sanitize_epub_html(raw_text)
            if body_html:
                chapters.append({"index": len(chapters) + 1, "title": clean_title[:120], "html": body_html})
    return chapters


def list_comic_pages(raw_bytes, filename):
    """Return sorted image entry names inside a CBZ/ZIP archive, or ['single'] for standalone image files."""
    lower = (filename or "").lower()
    if lower.endswith((".png", ".jpg", ".jpeg", ".webp")):
        return [filename]
    pages = []
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            nm = info.filename
            if "__MACOSX" in nm or nm.rsplit("/", 1)[-1].startswith("."):
                continue
            if nm.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
                pages.append(nm)
    # Natural sort for page_1, page_2, page_10
    pages.sort(key=lambda s: [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)])
    return pages


def read_comic_page_bytes(raw_bytes, filename, page_idx):
    """Return (image_bytes, filename) for page_idx (0-based) from CBZ/ZIP or standalone image."""
    lower = (filename or "").lower()
    if lower.endswith((".png", ".jpg", ".jpeg", ".webp")):
        return raw_bytes, filename
    pages = list_comic_pages(raw_bytes, filename)
    if not pages or page_idx < 0 or page_idx >= len(pages):
        raise IndexError("Comic page out of range")
    target = pages[page_idx]
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        return zf.read(target), target
