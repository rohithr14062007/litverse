"""Database services for LitVerse with Supabase primary storage and SQLite fallback."""

import time
from threading import Lock

from litverse_store import (
    get_local_conn,
    is_missing_table_or_col_error,
    is_remote_table_missing,
    mark_remote_table_missing,
    slugify_text,
    utc_now_iso,
)

_svc_cache_lock = Lock()
_svc_cache = {}
SVC_CACHE_TTL = 20.0


def invalidate_service_cache(kind=None):
    with _svc_cache_lock:
        if kind:
            _svc_cache.pop(kind, None)
        else:
            _svc_cache.clear()


def _get_svc_cached(kind, supabase, local_db_path, loader):
    now = time.monotonic()
    with _svc_cache_lock:
        entry = _svc_cache.get(kind)
        if (
            entry
            and entry.get("client") is supabase
            and entry.get("local_db_path") == local_db_path
            and (now - entry.get("ts", 0.0)) < SVC_CACHE_TTL
        ):
            return [dict(r) for r in entry["data"]]
    rows = loader()
    with _svc_cache_lock:
        _svc_cache[kind] = {
            "client": supabase,
            "local_db_path": local_db_path,
            "ts": time.monotonic(),
            "data": [dict(r) for r in rows],
        }
    return [dict(r) for r in rows]


def _table_query(supabase, table_name, fn, local_fn):
    """Execute fn() against Supabase and fall back to local_fn() when optional tables/columns are missing."""
    if supabase and not is_remote_table_missing(supabase, table_name):
        try:
            return fn()
        except Exception as exc:
            if is_missing_table_or_col_error(exc):
                mark_remote_table_missing(supabase, table_name)
            else:
                print(f"Warning [{table_name}]: {exc}")
    return local_fn()


# ==========================================
# SUBCATEGORIES & LANGUAGES
# ==========================================

def get_subcategories(supabase, local_db_path, category_id=None):
    def remote():
        q = supabase.table("subcategories").select("*, categories(name)").order("sort_order").order("name")
        rows = q.execute().data or []
        out = []
        for r in rows:
            item = dict(r)
            cat = r.get("categories") or {}
            item["category_name"] = cat.get("name", "") if isinstance(cat, dict) else ""
            out.append(item)
        return out

    def local():
        conn = get_local_conn(local_db_path)
        try:
            rows = conn.execute("SELECT * FROM subcategories ORDER BY category_id, sort_order, name").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    rows = _get_svc_cached(
        "subcategories",
        supabase,
        local_db_path,
        lambda: _table_query(supabase, "subcategories", remote, local),
    )
    if category_id:
        cid = int(category_id)
        return [r for r in rows if r.get("category_id") == cid]
    return rows


def create_subcategory(supabase, local_db_path, category_id, name, category_name=""):
    slug = slugify_text(name)

    def remote():
        supabase.table("subcategories").insert({
            "category_id": int(category_id),
            "name": name,
            "slug": slug,
        }).execute()
        return True

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO subcategories (category_id, category_name, name, slug) VALUES (?, ?, ?, ?)",
                    (int(category_id), category_name, name, slug),
                )
            return True
        finally:
            conn.close()

    res = _table_query(supabase, "subcategories", remote, local)
    invalidate_service_cache("subcategories")
    return res


def delete_subcategory(supabase, local_db_path, sub_id):
    def remote():
        supabase.table("subcategories").delete().eq("id", int(sub_id)).execute()
        return True

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute("DELETE FROM subcategories WHERE id = ?", (int(sub_id),))
            return True
        finally:
            conn.close()

    res = _table_query(supabase, "subcategories", remote, local)
    invalidate_service_cache("subcategories")
    return res


def get_languages(supabase, local_db_path, active_only=True):
    def remote():
        return supabase.table("languages").select("*").order("sort_order").order("name").execute().data or []

    def local():
        conn = get_local_conn(local_db_path)
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM languages ORDER BY sort_order, name").fetchall()]
        finally:
            conn.close()

    rows = _get_svc_cached(
        "languages",
        supabase,
        local_db_path,
        lambda: _table_query(supabase, "languages", remote, local),
    )
    if active_only:
        return [r for r in rows if bool(r.get("is_active", 1))]
    return rows


def add_language(supabase, local_db_path, code, name, native_name, is_rtl=False):
    def remote():
        supabase.table("languages").insert({
            "code": code.lower(),
            "name": name,
            "native_name": native_name or name,
            "is_rtl": bool(is_rtl),
            "is_active": True,
        }).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO languages (code, name, native_name, is_rtl, is_active) VALUES (?, ?, ?, ?, 1)",
                    (code.lower(), name, native_name or name, 1 if is_rtl else 0),
                )
        finally:
            conn.close()

    _table_query(supabase, "languages", remote, local)
    invalidate_service_cache("languages")


def toggle_language(supabase, local_db_path, lang_id):
    def remote():
        res = supabase.table("languages").select("is_active").eq("id", int(lang_id)).execute()
        if res.data:
            cur = bool(res.data[0].get("is_active", True))
            supabase.table("languages").update({"is_active": not cur}).eq("id", int(lang_id)).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                row = conn.execute("SELECT is_active FROM languages WHERE id = ?", (int(lang_id),)).fetchone()
                if row:
                    conn.execute("UPDATE languages SET is_active = ? WHERE id = ?", (0 if row["is_active"] else 1, int(lang_id)))
        finally:
            conn.close()

    _table_query(supabase, "languages", remote, local)
    invalidate_service_cache("languages")


# ==========================================
# EXTENDED BOOK METADATA FALLBACK
# ==========================================

def save_book_extended_meta(local_db_path, book_id, meta):
    """Store extended book metadata locally so apps keep rich fields even before DB migration."""
    conn = get_local_conn(local_db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO book_extended_meta (
                    book_id, original_title, subcategory_name, book_type, publisher,
                    series_name, volume_number, language, isbn, publication_year,
                    page_count, tags, allow_download, approval_status,
                    is_editors_pick, is_award_winner, creator_id, file_format
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(book_id) DO UPDATE SET
                    original_title = excluded.original_title,
                    subcategory_name = excluded.subcategory_name,
                    book_type = excluded.book_type,
                    publisher = excluded.publisher,
                    series_name = excluded.series_name,
                    volume_number = excluded.volume_number,
                    language = excluded.language,
                    isbn = excluded.isbn,
                    publication_year = excluded.publication_year,
                    page_count = excluded.page_count,
                    tags = excluded.tags,
                    allow_download = excluded.allow_download,
                    approval_status = excluded.approval_status,
                    is_editors_pick = excluded.is_editors_pick,
                    is_award_winner = excluded.is_award_winner,
                    creator_id = excluded.creator_id,
                    file_format = excluded.file_format
                """,
                (
                    int(book_id),
                    meta.get("original_title") or "",
                    meta.get("subcategory_name") or "",
                    meta.get("book_type") or "Book",
                    meta.get("publisher") or "",
                    meta.get("series_name") or "",
                    meta.get("volume_number") or "",
                    meta.get("language") or "English",
                    meta.get("isbn") or "",
                    meta.get("publication_year"),
                    meta.get("page_count"),
                    meta.get("tags") or "",
                    1 if meta.get("allow_download", True) else 0,
                    meta.get("approval_status") or "approved",
                    1 if meta.get("is_editors_pick") else 0,
                    1 if meta.get("is_award_winner") else 0,
                    meta.get("creator_id"),
                    meta.get("file_format") or "pdf",
                ),
            )
    finally:
        conn.close()


def get_all_book_extended_meta(local_db_path):
    conn = get_local_conn(local_db_path)
    try:
        rows = conn.execute("SELECT * FROM book_extended_meta").fetchall()
        return {int(r["book_id"]): dict(r) for r in rows}
    except Exception:
        return {}
    finally:
        conn.close()


# ==========================================
# PERSONAL SHELVES, HISTORY, NOTES & BOOKMARKS
# ==========================================

def get_user_shelves(supabase, local_db_path, user_id):
    if not user_id:
        return []

    def remote():
        shelves = supabase.table("user_shelves").select("*").eq("user_id", int(user_id)).order("created_at", desc=True).execute().data or []
        if not shelves:
            return []
        sb_rows = supabase.table("shelf_books").select("shelf_id, book_id").execute().data or []
        by_shelf = {}
        for row in sb_rows:
            by_shelf.setdefault(row["shelf_id"], []).append(row["book_id"])
        for sh in shelves:
            sh["book_ids"] = by_shelf.get(sh["id"], [])
        return shelves

    def local():
        conn = get_local_conn(local_db_path)
        try:
            shelves = [dict(r) for r in conn.execute("SELECT * FROM user_shelves WHERE user_id = ? ORDER BY id DESC", (int(user_id),)).fetchall()]
            for sh in shelves:
                rows = conn.execute("SELECT book_id FROM shelf_books WHERE shelf_id = ?", (sh["id"],)).fetchall()
                sh["book_ids"] = [r["book_id"] for r in rows]
            return shelves
        finally:
            conn.close()

    return _table_query(supabase, "user_shelves", remote, local)


def get_public_reading_lists(supabase, local_db_path, limit=12):
    def remote():
        shelves = supabase.table("user_shelves").select("*, users(name, username)").eq("is_public", True).order("created_at", desc=True).limit(limit).execute().data or []
        sb_rows = supabase.table("shelf_books").select("shelf_id, book_id").execute().data or []
        by_shelf = {}
        for r in sb_rows:
            by_shelf.setdefault(r["shelf_id"], []).append(r["book_id"])
        for sh in shelves:
            u = sh.get("users") or {}
            sh["curator"] = (u.get("name") or u.get("username")) if isinstance(u, dict) else "Reader"
            sh["book_ids"] = by_shelf.get(sh["id"], [])
        return [sh for sh in shelves if sh["book_ids"]]

    def local():
        conn = get_local_conn(local_db_path)
        try:
            shelves = [dict(r) for r in conn.execute("SELECT * FROM user_shelves WHERE is_public = 1 ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
            for sh in shelves:
                rows = conn.execute("SELECT book_id FROM shelf_books WHERE shelf_id = ?", (sh["id"],)).fetchall()
                sh["book_ids"] = [r["book_id"] for r in rows]
                sh["curator"] = "Community Member"
            return [sh for sh in shelves if sh["book_ids"]]
        finally:
            conn.close()

    return _table_query(supabase, "user_shelves", remote, local)


def create_user_shelf(supabase, local_db_path, user_id, name, description="", is_public=False):
    def remote():
        supabase.table("user_shelves").insert({
            "user_id": int(user_id),
            "name": name,
            "description": description,
            "is_public": bool(is_public),
        }).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO user_shelves (user_id, name, description, is_public, created_at) VALUES (?, ?, ?, ?, ?)",
                    (int(user_id), name, description, 1 if is_public else 0, utc_now_iso()),
                )
        finally:
            conn.close()

    _table_query(supabase, "user_shelves", remote, local)


def delete_user_shelf(supabase, local_db_path, user_id, shelf_id):
    def remote():
        supabase.table("user_shelves").delete().eq("id", int(shelf_id)).eq("user_id", int(user_id)).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute("DELETE FROM shelf_books WHERE shelf_id = ?", (int(shelf_id),))
                conn.execute("DELETE FROM user_shelves WHERE id = ? AND user_id = ?", (int(shelf_id), int(user_id)))
        finally:
            conn.close()

    _table_query(supabase, "user_shelves", remote, local)


def add_book_to_shelf(supabase, local_db_path, user_id, shelf_id, book_id):
    def remote():
        owned = supabase.table("user_shelves").select("id").eq("id", int(shelf_id)).eq("user_id", int(user_id)).execute().data
        if not owned:
            return False
        existing = supabase.table("shelf_books").select("id").eq("shelf_id", int(shelf_id)).eq("book_id", int(book_id)).execute().data
        if not existing:
            supabase.table("shelf_books").insert({"shelf_id": int(shelf_id), "book_id": int(book_id)}).execute()
        return True

    def local():
        conn = get_local_conn(local_db_path)
        try:
            owned = conn.execute("SELECT id FROM user_shelves WHERE id = ? AND user_id = ?", (int(shelf_id), int(user_id))).fetchone()
            if not owned:
                return False
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO shelf_books (shelf_id, book_id, added_at) VALUES (?, ?, ?)",
                    (int(shelf_id), int(book_id), utc_now_iso()),
                )
            return True
        finally:
            conn.close()

    return _table_query(supabase, "shelf_books", remote, local)


def remove_book_from_shelf(supabase, local_db_path, user_id, shelf_id, book_id):
    def remote():
        owned = supabase.table("user_shelves").select("id").eq("id", int(shelf_id)).eq("user_id", int(user_id)).execute().data
        if owned:
            supabase.table("shelf_books").delete().eq("shelf_id", int(shelf_id)).eq("book_id", int(book_id)).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            owned = conn.execute("SELECT id FROM user_shelves WHERE id = ? AND user_id = ?", (int(shelf_id), int(user_id))).fetchone()
            if owned:
                with conn:
                    conn.execute("DELETE FROM shelf_books WHERE shelf_id = ? AND book_id = ?", (int(shelf_id), int(book_id)))
        finally:
            conn.close()

    _table_query(supabase, "shelf_books", remote, local)


def record_reading_history(supabase, local_db_path, user_id, book_id, last_page=1, progress_pct=0):
    if not user_id or not book_id:
        return
    now_iso = utc_now_iso()

    def remote():
        existing = supabase.table("reading_history").select("id").eq("user_id", int(user_id)).eq("book_id", int(book_id)).execute().data
        if existing:
            supabase.table("reading_history").update({
                "last_page": int(last_page),
                "progress_pct": int(progress_pct),
                "last_opened_at": now_iso,
            }).eq("id", existing[0]["id"]).execute()
        else:
            supabase.table("reading_history").insert({
                "user_id": int(user_id),
                "book_id": int(book_id),
                "last_page": int(last_page),
                "progress_pct": int(progress_pct),
                "last_opened_at": now_iso,
            }).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO reading_history (user_id, book_id, last_page, progress_pct, last_opened_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(user_id, book_id) DO UPDATE SET
                        last_page = excluded.last_page,
                        progress_pct = excluded.progress_pct,
                        last_opened_at = excluded.last_opened_at
                    """,
                    (int(user_id), int(book_id), int(last_page), int(progress_pct), now_iso),
                )
        finally:
            conn.close()

    _table_query(supabase, "reading_history", remote, local)


def get_reading_history(supabase, local_db_path, user_id, limit=30):
    if not user_id:
        return []

    def remote():
        return supabase.table("reading_history").select("*").eq("user_id", int(user_id)).order("last_opened_at", desc=True).limit(limit).execute().data or []

    def local():
        conn = get_local_conn(local_db_path)
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM reading_history WHERE user_id = ? ORDER BY last_opened_at DESC LIMIT ?", (int(user_id), limit)).fetchall()]
        finally:
            conn.close()

    return _table_query(supabase, "reading_history", remote, local)


def get_reading_bookmarks(supabase, local_db_path, user_id, book_id):
    def remote():
        return supabase.table("reading_bookmarks").select("*").eq("user_id", int(user_id)).eq("book_id", int(book_id)).order("page_number").execute().data or []

    def local():
        conn = get_local_conn(local_db_path)
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM reading_bookmarks WHERE user_id = ? AND book_id = ? ORDER BY page_number", (int(user_id), int(book_id))).fetchall()]
        finally:
            conn.close()

    return _table_query(supabase, "reading_bookmarks", remote, local)


def add_reading_bookmark(supabase, local_db_path, user_id, book_id, page_number, label=""):
    def remote():
        supabase.table("reading_bookmarks").insert({
            "user_id": int(user_id),
            "book_id": int(book_id),
            "page_number": int(page_number),
            "label": label or f"Page {page_number}",
        }).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO reading_bookmarks (user_id, book_id, page_number, label, created_at) VALUES (?, ?, ?, ?, ?)",
                    (int(user_id), int(book_id), int(page_number), label or f"Page {page_number}", utc_now_iso()),
                )
        finally:
            conn.close()

    _table_query(supabase, "reading_bookmarks", remote, local)


def delete_reading_bookmark(supabase, local_db_path, user_id, bm_id):
    def remote():
        supabase.table("reading_bookmarks").delete().eq("id", int(bm_id)).eq("user_id", int(user_id)).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute("DELETE FROM reading_bookmarks WHERE id = ? AND user_id = ?", (int(bm_id), int(user_id)))
        finally:
            conn.close()

    _table_query(supabase, "reading_bookmarks", remote, local)


def get_reading_notes(supabase, local_db_path, user_id, book_id):
    def remote():
        return supabase.table("reading_notes").select("*").eq("user_id", int(user_id)).eq("book_id", int(book_id)).order("created_at", desc=True).execute().data or []

    def local():
        conn = get_local_conn(local_db_path)
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM reading_notes WHERE user_id = ? AND book_id = ? ORDER BY id DESC", (int(user_id), int(book_id))).fetchall()]
        finally:
            conn.close()

    return _table_query(supabase, "reading_notes", remote, local)


def add_reading_note(supabase, local_db_path, user_id, book_id, page_number, note_text):
    def remote():
        supabase.table("reading_notes").insert({
            "user_id": int(user_id),
            "book_id": int(book_id),
            "page_number": int(page_number),
            "note_text": note_text,
        }).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO reading_notes (user_id, book_id, page_number, note_text, created_at) VALUES (?, ?, ?, ?, ?)",
                    (int(user_id), int(book_id), int(page_number), note_text, utc_now_iso()),
                )
        finally:
            conn.close()

    _table_query(supabase, "reading_notes", remote, local)


def delete_reading_note(supabase, local_db_path, user_id, note_id):
    def remote():
        supabase.table("reading_notes").delete().eq("id", int(note_id)).eq("user_id", int(user_id)).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute("DELETE FROM reading_notes WHERE id = ? AND user_id = ?", (int(note_id), int(user_id)))
        finally:
            conn.close()

    _table_query(supabase, "reading_notes", remote, local)


# ==========================================
# CREATOR HUB & APPLICATIONS
# ==========================================

def get_creator_profiles(supabase, local_db_path):
    def remote():
        return supabase.table("creator_profiles").select("*, users(username, name)").order("id", desc=True).execute().data or []

    def local():
        conn = get_local_conn(local_db_path)
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM creator_profiles ORDER BY id DESC").fetchall()]
        finally:
            conn.close()

    return _get_svc_cached(
        "creator_profiles",
        supabase,
        local_db_path,
        lambda: _table_query(supabase, "creator_profiles", remote, local),
    )


def get_creator_by_user(supabase, local_db_path, user_id):
    if not user_id:
        return None

    def remote():
        res = supabase.table("creator_profiles").select("*").eq("user_id", int(user_id)).execute().data
        return res[0] if res else None

    def local():
        conn = get_local_conn(local_db_path)
        try:
            row = conn.execute("SELECT * FROM creator_profiles WHERE user_id = ?", (int(user_id),)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    return _table_query(supabase, "creator_profiles", remote, local)


def get_creator_by_id(supabase, local_db_path, creator_id):
    def remote():
        res = supabase.table("creator_profiles").select("*").eq("id", int(creator_id)).execute().data
        return res[0] if res else None

    def local():
        conn = get_local_conn(local_db_path)
        try:
            row = conn.execute("SELECT * FROM creator_profiles WHERE id = ?", (int(creator_id),)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    return _table_query(supabase, "creator_profiles", remote, local)


def upsert_creator_profile(supabase, local_db_path, user_id, username, pen_name, bio="", languages="English", website_url="", social_links="", avatar_path=None):
    def remote():
        existing = supabase.table("creator_profiles").select("id").eq("user_id", int(user_id)).execute().data
        payload = {
            "pen_name": pen_name,
            "bio": bio,
            "languages": languages,
            "website_url": website_url,
            "social_links": social_links,
        }
        if avatar_path is not None:
            payload["avatar_path"] = avatar_path
        if existing:
            return supabase.table("creator_profiles").update(payload).eq("id", existing[0]["id"]).execute().data[0]
        payload["user_id"] = int(user_id)
        return supabase.table("creator_profiles").insert(payload).execute().data[0]

    def local():
        conn = get_local_conn(local_db_path)
        try:
            existing = conn.execute("SELECT id FROM creator_profiles WHERE user_id = ?", (int(user_id),)).fetchone()
            with conn:
                if existing:
                    if avatar_path is not None:
                        conn.execute(
                            "UPDATE creator_profiles SET pen_name=?, bio=?, languages=?, website_url=?, social_links=?, avatar_path=? WHERE id=?",
                            (pen_name, bio, languages, website_url, social_links, avatar_path, existing["id"]),
                        )
                    else:
                        conn.execute(
                            "UPDATE creator_profiles SET pen_name=?, bio=?, languages=?, website_url=?, social_links=? WHERE id=?",
                            (pen_name, bio, languages, website_url, social_links, existing["id"]),
                        )
                    row = conn.execute("SELECT * FROM creator_profiles WHERE id = ?", (existing["id"],)).fetchone()
                else:
                    cur = conn.execute(
                        "INSERT INTO creator_profiles (user_id, username, pen_name, bio, avatar_path, languages, website_url, social_links, is_verified, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
                        (int(user_id), username, pen_name, bio, avatar_path or "", languages, website_url, social_links, utc_now_iso()),
                    )
                    row = conn.execute("SELECT * FROM creator_profiles WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)
        finally:
            conn.close()

    row = _table_query(supabase, "creator_profiles", remote, local)
    invalidate_service_cache("creator_profiles")
    return row


def submit_creator_application(supabase, local_db_path, user_id, username, pen_name, creator_type, languages, portfolio_url, bio, rights_confirmed=True):
    def remote():
        supabase.table("creator_applications").insert({
            "user_id": int(user_id),
            "pen_name": pen_name,
            "creator_type": creator_type,
            "languages": languages,
            "portfolio_url": portfolio_url,
            "bio": bio,
            "rights_confirmed": bool(rights_confirmed),
            "status": "pending",
        }).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO creator_applications (user_id, username, pen_name, creator_type, languages, portfolio_url, bio, rights_confirmed, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                    (int(user_id), username, pen_name, creator_type, languages, portfolio_url, bio, 1 if rights_confirmed else 0, utc_now_iso()),
                )
        finally:
            conn.close()

    _table_query(supabase, "creator_applications", remote, local)


def get_creator_applications(supabase, local_db_path, user_id=None):
    def remote():
        q = supabase.table("creator_applications").select("*, users(username, name, email)")
        if user_id:
            q = q.eq("user_id", int(user_id))
        rows = q.order("created_at", desc=True).execute().data or []
        for r in rows:
            u = r.get("users") or {}
            if isinstance(u, dict):
                r["username"] = u.get("username", r.get("username", "User"))
                r["email"] = u.get("email", "")
        return rows

    def local():
        conn = get_local_conn(local_db_path)
        try:
            if user_id:
                rows = conn.execute("SELECT * FROM creator_applications WHERE user_id = ? ORDER BY id DESC", (int(user_id),)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM creator_applications ORDER BY id DESC").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    return _table_query(supabase, "creator_applications", remote, local)


def review_creator_application(supabase, local_db_path, app_id, action, reviewer_id):
    status = "approved" if action == "approve" else "rejected"
    app_row = None

    def remote():
        nonlocal app_row
        res = supabase.table("creator_applications").select("*").eq("id", int(app_id)).execute().data
        if not res:
            return None
        app_row = res[0]
        supabase.table("creator_applications").update({
            "status": status,
            "reviewed_by": int(reviewer_id),
            "reviewed_at": utc_now_iso(),
        }).eq("id", int(app_id)).execute()
        if status == "approved":
            try:
                supabase.table("users").update({"is_creator": True}).eq("id", app_row["user_id"]).execute()
            except Exception:
                pass
        return app_row

    def local():
        nonlocal app_row
        conn = get_local_conn(local_db_path)
        try:
            row = conn.execute("SELECT * FROM creator_applications WHERE id = ?", (int(app_id),)).fetchone()
            if not row:
                return None
            app_row = dict(row)
            with conn:
                conn.execute(
                    "UPDATE creator_applications SET status=?, reviewed_by=?, reviewed_at=? WHERE id=?",
                    (status, int(reviewer_id), utc_now_iso(), int(app_id)),
                )
            return app_row
        finally:
            conn.close()

    row = _table_query(supabase, "creator_applications", remote, local)
    if row and status == "approved":
        profile = upsert_creator_profile(
            supabase,
            local_db_path,
            user_id=row["user_id"],
            username=row.get("username", ""),
            pen_name=row["pen_name"],
            bio=row.get("bio", ""),
            languages=row.get("languages", "English"),
            website_url=row.get("portfolio_url", ""),
        )
        if supabase and profile and profile.get("id"):
            try:
                supabase.table("creator_profiles").update({"is_verified": True}).eq("id", profile["id"]).execute()
            except Exception:
                pass
        create_notification(
            supabase,
            local_db_path,
            row["user_id"],
            "Creator Application Approved",
            f"Welcome to the LitVerse Creator Hub, {row['pen_name']}! You can now publish original works.",
            link="/creator-hub",
        )
    elif row and status == "rejected":
        create_notification(
            supabase,
            local_db_path,
            row["user_id"],
            "Creator Application Update",
            "Your creator application was reviewed and not approved at this time.",
            link="/creator-hub",
        )
    return row


# ==========================================
# COMMUNITY: COMMENTS, FOLLOWS, REPORTS & NOTIFICATIONS
# ==========================================

def get_book_comments(supabase, local_db_path, book_id, include_hidden=False):
    def remote():
        q = supabase.table("book_comments").select("*, users(username, name)").eq("book_id", int(book_id))
        if not include_hidden:
            q = q.eq("is_hidden", False)
        rows = q.order("created_at", desc=True).execute().data or []
        for r in rows:
            u = r.get("users") or {}
            r["user_name"] = (u.get("name") or u.get("username")) if isinstance(u, dict) else "Reader"
        return rows

    def local():
        conn = get_local_conn(local_db_path)
        try:
            sql = "SELECT * FROM book_comments WHERE book_id = ?"
            if not include_hidden:
                sql += " AND is_hidden = 0"
            sql += " ORDER BY id DESC"
            return [dict(r) for r in conn.execute(sql, (int(book_id),)).fetchall()]
        finally:
            conn.close()

    return _table_query(supabase, "book_comments", remote, local)


def get_recent_community_comments(supabase, local_db_path, limit=25):
    def remote():
        rows = supabase.table("book_comments").select("*, users(username, name), books(id, title)").eq("is_hidden", False).order("created_at", desc=True).limit(limit).execute().data or []
        for r in rows:
            u = r.get("users") or {}
            b = r.get("books") or {}
            r["user_name"] = (u.get("name") or u.get("username")) if isinstance(u, dict) else "Reader"
            r["book_title"] = b.get("title", "Book") if isinstance(b, dict) else "Book"
        return rows

    def local():
        conn = get_local_conn(local_db_path)
        try:
            rows = [dict(r) for r in conn.execute("SELECT * FROM book_comments WHERE is_hidden = 0 ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
            for r in rows:
                r["book_title"] = f"Book #{r['book_id']}"
            return rows
        finally:
            conn.close()

    return _table_query(supabase, "book_comments", remote, local)


def add_book_comment(supabase, local_db_path, book_id, user_id, user_name, content):
    def remote():
        supabase.table("book_comments").insert({
            "book_id": int(book_id),
            "user_id": int(user_id),
            "content": content,
            "is_hidden": False,
        }).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO book_comments (book_id, user_id, user_name, content, is_hidden, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                    (int(book_id), int(user_id), user_name, content, utc_now_iso()),
                )
        finally:
            conn.close()

    _table_query(supabase, "book_comments", remote, local)


def delete_book_comment(supabase, local_db_path, comment_id):
    def remote():
        supabase.table("book_comments").delete().eq("id", int(comment_id)).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute("DELETE FROM book_comments WHERE id = ?", (int(comment_id),))
        finally:
            conn.close()

    _table_query(supabase, "book_comments", remote, local)


def toggle_author_follow(supabase, local_db_path, user_id, author_name, creator_id=None):
    clean = (author_name or "").strip()
    if not clean:
        return False

    def remote():
        existing = supabase.table("author_follows").select("id").eq("user_id", int(user_id)).eq("author_name", clean).execute().data
        if existing:
            supabase.table("author_follows").delete().eq("id", existing[0]["id"]).execute()
            return False
        payload = {"user_id": int(user_id), "author_name": clean}
        if creator_id:
            payload["creator_id"] = int(creator_id)
        supabase.table("author_follows").insert(payload).execute()
        return True

    def local():
        conn = get_local_conn(local_db_path)
        try:
            existing = conn.execute("SELECT id FROM author_follows WHERE user_id = ? AND author_name = ?", (int(user_id), clean)).fetchone()
            with conn:
                if existing:
                    conn.execute("DELETE FROM author_follows WHERE id = ?", (existing["id"],))
                    return False
                conn.execute(
                    "INSERT INTO author_follows (user_id, author_name, creator_id, created_at) VALUES (?, ?, ?, ?)",
                    (int(user_id), clean, int(creator_id) if creator_id else None, utc_now_iso()),
                )
                return True
        finally:
            conn.close()

    return _table_query(supabase, "author_follows", remote, local)


def get_followed_authors(supabase, local_db_path, user_id):
    if not user_id:
        return set()

    def remote():
        rows = supabase.table("author_follows").select("author_name").eq("user_id", int(user_id)).execute().data or []
        return {r["author_name"] for r in rows if r.get("author_name")}

    def local():
        conn = get_local_conn(local_db_path)
        try:
            rows = conn.execute("SELECT author_name FROM author_follows WHERE user_id = ?", (int(user_id),)).fetchall()
            return {r["author_name"] for r in rows if r["author_name"]}
        finally:
            conn.close()

    return _table_query(supabase, "author_follows", remote, local)


def get_author_follower_counts(supabase, local_db_path):
    def remote():
        rows = supabase.table("author_follows").select("author_name").execute().data or []
        counts = {}
        for r in rows:
            nm = r.get("author_name")
            if nm:
                counts[nm] = counts.get(nm, 0) + 1
        return counts

    def local():
        conn = get_local_conn(local_db_path)
        try:
            rows = conn.execute("SELECT author_name, COUNT(*) as cnt FROM author_follows GROUP BY author_name").fetchall()
            return {r["author_name"]: r["cnt"] for r in rows}
        finally:
            conn.close()

    return _table_query(supabase, "author_follows", remote, local)


def submit_content_report(supabase, local_db_path, user_id, reporter_name, target_type, target_id, reason, details=""):
    def remote():
        supabase.table("content_reports").insert({
            "user_id": int(user_id) if user_id else None,
            "target_type": target_type,
            "target_id": int(target_id),
            "reason": reason,
            "details": details,
            "status": "open",
        }).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO content_reports (user_id, reporter_name, target_type, target_id, reason, details, status, created_at) VALUES (?, ?, ?, ?, ?, ?, 'open', ?)",
                    (int(user_id) if user_id else None, reporter_name, target_type, int(target_id), reason, details, utc_now_iso()),
                )
        finally:
            conn.close()

    _table_query(supabase, "content_reports", remote, local)


def get_content_reports(supabase, local_db_path):
    def remote():
        rows = supabase.table("content_reports").select("*, users(username, name)").order("created_at", desc=True).execute().data or []
        for r in rows:
            u = r.get("users") or {}
            r["reporter_name"] = (u.get("name") or u.get("username")) if isinstance(u, dict) else "Reader"
        return rows

    def local():
        conn = get_local_conn(local_db_path)
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM content_reports ORDER BY id DESC").fetchall()]
        finally:
            conn.close()

    return _table_query(supabase, "content_reports", remote, local)


def update_report_status(supabase, local_db_path, report_id, status):
    def remote():
        if status == "delete":
            supabase.table("content_reports").delete().eq("id", int(report_id)).execute()
        else:
            supabase.table("content_reports").update({"status": status}).eq("id", int(report_id)).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                if status == "delete":
                    conn.execute("DELETE FROM content_reports WHERE id = ?", (int(report_id),))
                else:
                    conn.execute("UPDATE content_reports SET status = ? WHERE id = ?", (status, int(report_id)))
        finally:
            conn.close()

    _table_query(supabase, "content_reports", remote, local)


def create_notification(supabase, local_db_path, user_id, title, message, link="/"):
    if not user_id:
        return

    def remote():
        supabase.table("notifications").insert({
            "user_id": int(user_id),
            "title": title,
            "message": message,
            "link": link,
            "is_read": False,
        }).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO notifications (user_id, title, message, link, is_read, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                    (int(user_id), title, message, link, utc_now_iso()),
                )
        finally:
            conn.close()

    _table_query(supabase, "notifications", remote, local)


def get_user_notifications(supabase, local_db_path, user_id, limit=15):
    if not user_id:
        return []

    def remote():
        return supabase.table("notifications").select("*").eq("user_id", int(user_id)).order("created_at", desc=True).limit(limit).execute().data or []

    def local():
        conn = get_local_conn(local_db_path)
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT ?", (int(user_id), limit)).fetchall()]
        finally:
            conn.close()

    return _table_query(supabase, "notifications", remote, local)


def mark_notifications_read(supabase, local_db_path, user_id):
    if not user_id:
        return

    def remote():
        supabase.table("notifications").update({"is_read": True}).eq("user_id", int(user_id)).execute()

    def local():
        conn = get_local_conn(local_db_path)
        try:
            with conn:
                conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (int(user_id),))
        finally:
            conn.close()

    _table_query(supabase, "notifications", remote, local)
