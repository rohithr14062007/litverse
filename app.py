import hmac
import io
import json
import mimetypes
import os
import random
import re
import secrets
import smtplib
import sqlite3
import tempfile
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from threading import Lock
from dotenv import load_dotenv
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from supabase import create_client

from flask import Flask, abort, flash, g, has_request_context, jsonify, redirect, render_template, request, send_file, send_from_directory, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from qelivra_catalog import (
    ALLOWED_BOOK_EXTENSIONS,
    BOOK_TYPES,
    BRAND_NAME,
    BRAND_TAGLINE,
    INTL_DIAL_CODES,
    READABLE_FORMATS,
    UI_LANGUAGES,
    WORLD_COUNTRIES,
    build_homepage_shelves,
    compute_recommendations,
    detect_file_format,
    get_ui_strings,
    is_rtl_language,
    split_intl_phone,
)
from qelivra_store import (
    extract_epub_chapters,
    get_local_conn,
    is_missing_table_or_col_error,
    is_remote_table_missing,
    list_comic_pages,
    mark_remote_table_missing,
    read_comic_page_bytes,
    seed_taxonomy_and_languages,
    slugify_text,
)
import qelivra_services as lv_svc
import qelivra_otp as lv_otp

BASE_DIR = os.path.abspath(os.path.dirname(__file__))

# Load environment variables from local env files if present.
for env_name in ("supabase.env", ".env"):
    env_file_path = os.path.join(BASE_DIR, env_name)
    if os.path.isfile(env_file_path):
        load_dotenv(env_file_path, override=True)

supabase_url = (os.environ.get("SUPABASE_URL") or "").strip().strip('"').strip("'")
supabase_key = (
    os.environ.get("SUPABASE_SECRET_KEY")
    or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    or os.environ.get("SUPABASE_KEY")
    or os.environ.get("SUPABASE_PUBLISHABLE_KEY")
    or os.environ.get("SUPABASE_ANON_KEY")
    or ""
).strip().strip('"').strip("'")

supabase = None
_supabase_init_error = None
if supabase_url and supabase_key:
    try:
        supabase = create_client(supabase_url, supabase_key)
    except Exception as exc:
        _supabase_init_error = f"Could not initialize Supabase client: {exc}"
        print(f"Warning: {_supabase_init_error}")
else:
    _supabase_init_error = (
        "Supabase credentials not found in environment. "
        f"URL: {bool(supabase_url)}, KEY: {bool(supabase_key)}"
    )
    print(f"Warning: {_supabase_init_error}")

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

IS_SERVERLESS = bool(
    os.environ.get("VERCEL")
    or os.environ.get("VERCEL_ENV")
    or os.environ.get("AWS_LAMBDA_FUNCTION_NAME")
)
WRITABLE_DIR = (
    tempfile.gettempdir()
    if (IS_SERVERLESS or not os.access(BASE_DIR, os.W_OK))
    else BASE_DIR
)
UPLOAD_FOLDER = os.path.join(WRITABLE_DIR, "uploads")
LOCAL_DB_PATH = os.path.join(WRITABLE_DIR, "books.db")
STORAGE_BUCKET = (
    os.environ.get("SUPABASE_STORAGE_BUCKET")
    or os.environ.get("SUPABASE_BUCKET")
    or "Litverse Files"
).strip() or "Litverse Files"
COVER_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
try:
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
except OSError:
    UPLOAD_FOLDER = os.path.join(tempfile.gettempdir(), "uploads")
    LOCAL_DB_PATH = os.path.join(tempfile.gettempdir(), "books.db")
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)

IS_PRODUCTION = bool(
    os.environ.get("RENDER")
    or os.environ.get("VERCEL")
    or os.environ.get("RAILWAY_ENVIRONMENT")
    or os.environ.get("FORCE_HTTPS")
)

app.config.update(
    SECRET_KEY=os.environ.get("FLASK_SECRET_KEY", "qelivra-secret-2026"),
    UPLOAD_FOLDER=UPLOAD_FOLDER,
    MAX_CONTENT_LENGTH=50 * 1024 * 1024,
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=IS_PRODUCTION,
    SEND_FILE_MAX_AGE_DEFAULT=3600,
    WTF_CSRF_ENABLED=True,
)

SITE_NAME = "Qelivra"
_rate_buckets = defaultdict(deque)
_rate_lock = Lock()
_meta_lock = Lock()
_meta_cache = {
    "covers": {"ts": 0.0, "data": None, "client": None},
    "bios": {"ts": 0.0, "data": None, "client": None},
}
META_CACHE_TTL = 60.0

_catalog_lock = Lock()
_catalog_cache = {}
CATALOG_CACHE_TTL = 20.0
_user_cache = {}
USER_CACHE_TTL = 10.0


def invalidate_user_cache(user_id=None):
    with _catalog_lock:
        if user_id is None:
            _user_cache.clear()
        else:
            _user_cache.pop(user_id, None)
    if has_request_context():
        req_cache = getattr(g, "_user_by_id_cache", None)
        if req_cache is not None:
            if user_id is None:
                req_cache.clear()
            else:
                req_cache.pop(user_id, None)


def invalidate_meta_cache(kind=None):
    with _meta_lock:
        if kind in ("covers", "bios"):
            _meta_cache[kind]["ts"] = 0.0
            _meta_cache[kind]["data"] = None
            _meta_cache[kind]["client"] = None
        else:
            for k in _meta_cache:
                _meta_cache[k]["ts"] = 0.0
                _meta_cache[k]["data"] = None
                _meta_cache[k]["client"] = None
    invalidate_catalog_cache("books_public")


def invalidate_catalog_cache(kind=None):
    with _catalog_lock:
        if kind:
            _catalog_cache.pop(kind, None)
        else:
            _catalog_cache.clear()


def _get_catalog_cached(kind, loader):
    now = time.monotonic()
    with _catalog_lock:
        entry = _catalog_cache.get(kind)
        if entry and entry.get("client") is supabase and (now - entry.get("ts", 0.0)) < CATALOG_CACHE_TTL:
            data = entry["data"]
            return [dict(r) for r in data] if isinstance(data, list) else dict(data)
    data = loader()
    with _catalog_lock:
        _catalog_cache[kind] = {
            "client": supabase,
            "ts": time.monotonic(),
            "data": [dict(r) for r in data] if isinstance(data, list) else dict(data),
        }
    return [dict(r) for r in data] if isinstance(data, list) else dict(data)


def get_csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def is_rate_limited(key, limit=12, window_seconds=300):
    now = time.monotonic()
    with _rate_lock:
        q = _rate_buckets[key]
        while q and now - q[0] > window_seconds:
            q.popleft()
        if len(q) >= limit:
            return True
        q.append(now)
        return False


def get_client_ip():
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return forwarded or request.remote_addr or "unknown"


@app.context_processor
def inject_global_template_vars():
    ui_lang = session.get("ui_lang") or "en"
    uid = session.get("user_id")
    cur_user = get_user_by_id(uid) if uid else None
    notifs = lv_svc.get_user_notifications(supabase, LOCAL_DB_PATH, uid, limit=8) if uid else []
    unread_count = sum(1 for n in notifs if not n.get("is_read"))
    return {
        "csrf_token": get_csrf_token,
        "site_name": BRAND_NAME,
        "brand_tagline": BRAND_TAGLINE,
        "ui_lang": ui_lang,
        "ui_languages": UI_LANGUAGES,
        "ui": get_ui_strings(ui_lang),
        "user_notifications": notifs,
        "unread_notifications_count": unread_count,
        "is_creator": bool(session.get("is_creator") or session.get("is_admin")),
        "current_user_has_avatar": bool(cur_user and cur_user.get("avatar_url")),
        "avatar_ver": session.get("avatar_ver") or 1,
        "global_languages": lv_svc.get_languages(supabase, LOCAL_DB_PATH, active_only=True),
        "world_countries": WORLD_COUNTRIES,
        "intl_dial_codes": INTL_DIAL_CODES,
        "split_intl_phone": split_intl_phone,
        "book_types_list": BOOK_TYPES,
        "current_year": datetime.now(timezone.utc).year,
    }


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if request.is_secure:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.template_filter("slugify")
def slugify_filter(s):
    if not s:
        return ""
    return re.sub(r"[\W_]+", "-", str(s)).strip("-").lower()

_db_initialized = False

def init_db():
    """Ensure default categories, subcategories, languages, and admin user exist in Supabase/local DB."""
    global _db_initialized
    if _db_initialized:
        return
    if not supabase:
        seed_taxonomy_and_languages(None, LOCAL_DB_PATH)
        _db_initialized = True
        return

    try:
        seed_taxonomy_and_languages(supabase, LOCAL_DB_PATH)

        # Ensure admin user exists
        admin_username = (os.environ.get("ADMIN_USERNAME") or "admin").strip()
        admin_email = (os.environ.get("ADMIN_EMAIL") or "admin@qelivra.local").strip()
        admin_password = (os.environ.get("ADMIN_PASSWORD") or "admin@1406").strip()
        admin_check = supabase.table("users").select("id").eq("username", admin_username).execute()
        if not admin_check.data:
            supabase.table("users").insert({
                "name": "Administrator",
                "email": admin_email,
                "username": admin_username,
                "password_hash": generate_password_hash(admin_password),
                "role": "admin",
                "phone": "0000000000",
                "is_admin": True
            }).execute()
        _db_initialized = True
    except Exception as e:
        print(f"Warning: Could not initialize database: {e}")


@app.before_request
def setup_session_and_db():
    if app.config.get("WTF_CSRF_ENABLED", True) and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        session_token = session.get("_csrf_token") or ""
        submitted = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
        if not session_token or not submitted or not hmac.compare_digest(str(session_token), str(submitted)):
            if request.path.startswith("/api/") or request.is_json:
                return jsonify({"error": "Invalid or missing CSRF token."}), 403
            flash("Your session form expired. Please refresh and try again.", "error")
            return redirect(request.referrer or url_for("home"))
    init_db()
    if "user_id" in session:
        session.permanent = True


def get_user_by_id(user_id):
    if not user_id or not supabase:
        return None
    if has_request_context():
        cache = getattr(g, "_user_by_id_cache", None)
        if cache is None:
            cache = {}
            g._user_by_id_cache = cache
        if user_id in cache:
            return dict(cache[user_id]) if cache[user_id] else None
    now = time.monotonic()
    with _catalog_lock:
        entry = _user_cache.get(user_id)
        if entry and entry.get("client") is supabase and (now - entry.get("ts", 0.0)) < USER_CACHE_TTL:
            user = dict(entry["data"]) if entry.get("data") else None
            if has_request_context():
                g._user_by_id_cache[user_id] = dict(user) if user else None
            return user
    try:
        response = supabase.table("users").select("*").eq("id", user_id).execute()
        user = response.data[0] if response.data else None
        with _catalog_lock:
            _user_cache[user_id] = {"client": supabase, "ts": time.monotonic(), "data": dict(user) if user else None}
        if has_request_context():
            g._user_by_id_cache[user_id] = dict(user) if user else None
        return user
    except Exception as e:
        print(f"Error getting user by ID: {e}")
        return None


def remove_storage_file(filename):
    """Remove a file from Storage, ignoring cleanup errors during a larger operation."""
    if not filename or not supabase:
        return
    try:
        supabase.storage.from_(STORAGE_BUCKET).remove([filename])
    except Exception as e:
        print(f"Warning: Could not remove storage object {filename}: {e}")


def download_storage_file(filename):
    """Download file bytes from STORAGE_BUCKET, falling back to other project buckets if needed."""
    if not filename or not supabase:
        raise ValueError("Missing filename or Supabase client.")
    last_error = None
    tried = []
    candidates = [STORAGE_BUCKET, "Litverse Files", "My Files", "books"]
    for bucket in candidates:
        if not bucket or bucket in tried:
            continue
        tried.append(bucket)
        try:
            return supabase.storage.from_(bucket).download(filename)
        except Exception as e:
            last_error = e
    try:
        for b in supabase.storage.list_buckets() or []:
            bname = getattr(b, "name", None) or (b.get("name") if isinstance(b, dict) else None)
            if not bname or bname in tried:
                continue
            tried.append(bname)
            try:
                return supabase.storage.from_(bname).download(filename)
            except Exception as e:
                last_error = e
    except Exception:
        pass
    raise last_error or FileNotFoundError(f"Object {filename} not found in Supabase storage.")


def create_signed_storage_url(filename, expires_in=300, download_name=None):
    """Return a short-lived signed URL for a Supabase Storage object, or None."""
    if not filename or not supabase:
        return None
    candidates = [STORAGE_BUCKET, "Litverse Files", "My Files", "books"]
    seen = set()
    options = {"download": download_name} if download_name else None
    for bucket in candidates:
        if not bucket or bucket in seen:
            continue
        seen.add(bucket)
        try:
            res = (
                supabase.storage.from_(bucket).create_signed_url(filename, expires_in, options)
                if options
                else supabase.storage.from_(bucket).create_signed_url(filename, expires_in)
            )
            if isinstance(res, dict):
                url = res.get("signedURL") or res.get("signedUrl") or res.get("signed_url")
                if url:
                    return url
        except Exception:
            continue
    return None


def get_cover_map():
    """Return mapping of book_id -> storage object path for uploaded book covers (TTL-cached)."""
    now = time.monotonic()
    with _meta_lock:
        cached = _meta_cache["covers"]
        if cached["data"] is not None and cached.get("client") is supabase and (now - cached["ts"]) < META_CACHE_TTL:
            return dict(cached["data"])

    cover_map = {}
    if not supabase:
        return cover_map
    try:
        items = supabase.storage.from_(STORAGE_BUCKET).list("covers") or []
        for item in items:
            name = item.get("name") if isinstance(item, dict) else getattr(item, "name", "")
            if not name or not name.startswith("book_"):
                continue
            rest = name[5:]
            bid_str = rest.split("_", 1)[0].split(".", 1)[0]
            if bid_str.isdigit():
                cover_map[int(bid_str)] = f"covers/{name}"
    except Exception:
        pass
    with _meta_lock:
        _meta_cache["covers"] = {"ts": now, "data": dict(cover_map), "client": supabase}
    return cover_map


def remove_book_cover(book_id):
    """Remove any stored cover image for a book ID from Supabase Storage."""
    cover_path = get_cover_map().get(book_id)
    if cover_path:
        remove_storage_file(cover_path)
        invalidate_meta_cache("covers")


def upload_book_cover(book_id, cover_file):
    """Upload a cover image to Supabase Storage under covers/book_<id>_<hex>.<ext>."""
    if not cover_file or not cover_file.filename or not supabase:
        return False
    ext = os.path.splitext(secure_filename(cover_file.filename))[1].lower()
    if ext not in COVER_EXTENSIONS:
        return False
    raw = cover_file.read()
    if not raw:
        return False
    remove_book_cover(book_id)
    obj_path = f"covers/book_{book_id}_{uuid.uuid4().hex[:8]}{ext}"
    supabase.storage.from_(STORAGE_BUCKET).upload(
        obj_path,
        raw,
        {
            "content-type": cover_file.mimetype or mimetypes.guess_type(obj_path)[0] or "image/png",
            "upsert": "true",
        },
    )
    invalidate_meta_cache("covers")
    return True


AUTHOR_META_PATH = "meta/book_authors.json"


def get_author_bios():
    """Load book_id -> about_author mapping from Supabase Storage (TTL-cached, with local fallback)."""
    now = time.monotonic()
    with _meta_lock:
        cached = _meta_cache["bios"]
        if cached["data"] is not None and cached.get("client") is supabase and (now - cached["ts"]) < META_CACHE_TTL:
            return dict(cached["data"])

    result = {}
    if supabase:
        try:
            raw = download_storage_file(AUTHOR_META_PATH)
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, dict):
                result = {str(k): str(v) for k, v in data.items() if v}
                with _meta_lock:
                    _meta_cache["bios"] = {"ts": now, "data": dict(result), "client": supabase}
                return result
        except Exception:
            pass
    conn = None
    try:
        conn = _get_local_conn()
        conn.execute(
            "CREATE TABLE IF NOT EXISTS author_bios (book_id INTEGER PRIMARY KEY, about_author TEXT NOT NULL)"
        )
        rows = conn.execute("SELECT book_id, about_author FROM author_bios").fetchall()
        result = {str(r["book_id"]): r["about_author"] for r in rows if r["about_author"]}
        with _meta_lock:
            _meta_cache["bios"] = {"ts": now, "data": dict(result), "client": supabase}
        return result
    except Exception:
        return {}
    finally:
        if conn:
            conn.close()


def save_author_bio(book_id, bio):
    """Persist or delete about_author text for a book ID in Supabase Storage + local fallback."""
    bios = get_author_bios()
    key = str(book_id)
    clean_bio = (bio or "").strip()
    if clean_bio:
        bios[key] = clean_bio
    else:
        bios.pop(key, None)

    invalidate_meta_cache("bios")
    if supabase:
        try:
            payload = json.dumps(bios, ensure_ascii=False).encode("utf-8")
            try:
                supabase.storage.from_(STORAGE_BUCKET).remove([AUTHOR_META_PATH])
            except Exception:
                pass
            supabase.storage.from_(STORAGE_BUCKET).upload(
                AUTHOR_META_PATH,
                payload,
                {"content-type": "application/json", "upsert": "true"},
            )
            return
        except Exception as e:
            print(f"Warning: Could not persist author bio in Storage: {e}")

    conn = None
    try:
        conn = _get_local_conn()
        with conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS author_bios (book_id INTEGER PRIMARY KEY, about_author TEXT NOT NULL)"
            )
            if clean_bio:
                conn.execute(
                    "INSERT INTO author_bios (book_id, about_author) VALUES (?, ?) "
                    "ON CONFLICT(book_id) DO UPDATE SET about_author = excluded.about_author",
                    (book_id, clean_bio),
                )
            else:
                conn.execute("DELETE FROM author_bios WHERE book_id = ?", (book_id,))
    except Exception as e:
        print(f"Warning: Could not persist local author bio: {e}")
    finally:
        if conn:
            conn.close()


def get_authors_directory(books):
    """Group library books by author with aggregated counts and author bio."""
    directory = {}
    for book in books or []:
        author_name = (book.get("author") or "Unknown Author").strip() or "Unknown Author"
        key = author_name.lower()
        if key not in directory:
            directory[key] = {
                "name": author_name,
                "bio": book.get("about_author") or "",
                "books": [],
                "total_downloads": 0,
            }
        if not directory[key]["bio"] and book.get("about_author"):
            directory[key]["bio"] = book.get("about_author")
        directory[key]["books"].append(book)
        directory[key]["total_downloads"] += int(book.get("download_count") or 0)
    return sorted(directory.values(), key=lambda a: (-len(a["books"]), a["name"].lower()))


def is_missing_table_error(err):
    msg = str(err)
    return "PGRST205" in msg or "42P01" in msg or "does not exist" in msg.lower()


def _get_local_conn():
    conn = sqlite3.connect(LOCAL_DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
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


def _utc_now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_missing_feature_tables():
    """Return names of optional Supabase feature tables not yet created via supabase_setup.sql."""
    missing = []
    if not supabase:
        return missing
    for tbl in ("book_requests", "announcements", "user_book_states"):
        try:
            supabase.table(tbl).select("id").limit(1).execute()
        except Exception as e:
            if is_missing_table_error(e):
                missing.append(tbl)
    return missing


def get_announcements(limit=10):
    def _load():
        if supabase and not is_remote_table_missing(supabase, "announcements"):
            try:
                res = supabase.table("announcements").select("*").order("is_pinned", desc=True).order("created_at", desc=True).limit(limit).execute()
                return res.data or []
            except Exception as e:
                if is_missing_table_error(e):
                    mark_remote_table_missing(supabase, "announcements")
                else:
                    print(f"Error getting announcements: {e}")
        conn = None
        try:
            conn = _get_local_conn()
            rows = conn.execute(
                "SELECT * FROM announcements ORDER BY is_pinned DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        except Exception:
            return []
        finally:
            if conn:
                conn.close()

    if limit == 10:
        return _get_catalog_cached("announcements_10", _load)
    if limit == 5:
        return _get_catalog_cached("announcements_5", _load)
    return _load()


def get_book_requests(user_id=None):
    if supabase and not is_remote_table_missing(supabase, "book_requests"):
        try:
            q = supabase.table("book_requests").select("*, users(username, name)")
            if user_id:
                q = q.eq("user_id", user_id)
            res = q.order("created_at", desc=True).execute()
            items = []
            for r in res.data or []:
                u = r.get("users") or {}
                item = dict(r)
                item["requester"] = (u.get("name") or u.get("username")) if isinstance(u, dict) else "Student"
                items.append(item)
            return items
        except Exception as e:
            if is_missing_table_error(e):
                mark_remote_table_missing(supabase, "book_requests")
            else:
                print(f"Error getting book requests: {e}")
    conn = None
    try:
        conn = _get_local_conn()
        if user_id:
            rows = conn.execute("SELECT * FROM book_requests WHERE user_id = ? ORDER BY id DESC", (user_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM book_requests ORDER BY id DESC").fetchall()
        return [{**dict(r), "requester": r["username"] or "Student"} for r in rows]
    except Exception:
        return []
    finally:
        if conn:
            conn.close()


def get_user_book_states(user_id):
    if not user_id:
        return {"bookmarks": [], "statuses": {}, "progress": {}}
    rows = []
    if supabase and not is_remote_table_missing(supabase, "user_book_states"):
        try:
            try:
                res = supabase.table("user_book_states").select("book_id, is_favorite, reading_status, last_page, progress_pct").eq("user_id", user_id).execute()
            except Exception:
                res = supabase.table("user_book_states").select("book_id, is_favorite, reading_status").eq("user_id", user_id).execute()
            rows = res.data or []
        except Exception as e:
            if is_missing_table_error(e):
                mark_remote_table_missing(supabase, "user_book_states")
            else:
                print(f"Error getting user book states: {e}")
            rows = None
    else:
        rows = None
    if rows is None:
        conn = None
        try:
            conn = _get_local_conn()
            rows = [dict(r) for r in conn.execute("SELECT book_id, is_favorite, reading_status, last_page, progress_pct FROM user_book_states WHERE user_id = ?", (user_id,)).fetchall()]
        except Exception:
            rows = []
        finally:
            if conn:
                conn.close()
    bookmarks = [str(r["book_id"]) for r in rows if r.get("is_favorite")]
    statuses = {str(r["book_id"]): r["reading_status"] for r in rows if r.get("reading_status")}
    progress = {
        str(r["book_id"]): {
            "last_page": int(r.get("last_page") or 1),
            "progress_pct": int(r.get("progress_pct") or 0),
        }
        for r in rows
        if (r.get("last_page") and int(r.get("last_page")) > 1) or (r.get("progress_pct") and int(r.get("progress_pct")) > 0)
    }
    return {"bookmarks": bookmarks, "statuses": statuses, "progress": progress}


def get_user_by_username(username, raise_on_error=False):
    if not username or not supabase:
        return None
    try:
        clean_name = str(username).strip()
        res_uname = supabase.table("users").select("*").ilike("username", clean_name).execute()
        if res_uname.data:
            return res_uname.data[0]
        res_email = supabase.table("users").select("*").ilike("email", clean_name).execute()
        return res_email.data[0] if res_email.data else None
    except Exception as e:
        print(f"Error getting user by username: {e}")
        if raise_on_error:
            raise
        return None


def _complete_user_login(user):
    """Populate authenticated session state after password + Email OTP verification."""
    session.clear()
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    role = get_user_role(user)
    session["role"] = role
    session["logged_in"] = True
    session["is_admin"] = bool(user.get("is_admin"))
    session["email_verified"] = not is_admin_user(user)
    creator_prof = lv_svc.get_creator_by_user(supabase, LOCAL_DB_PATH, user["id"])
    session["is_creator"] = bool(user.get("is_creator") or creator_prof)
    if user.get("preferred_ui_lang"):
        session["ui_lang"] = user["preferred_ui_lang"]
    flash("Login successful." if is_admin_user(user) else "Email verified. Login successful.", "success")
    if user.get("is_admin"):
        return redirect(url_for("admin_dashboard"))
    return redirect(url_for("discover_page"))


def get_user_role(user):
    if not user:
        return "student"
    if user.get("is_admin"):
        return "admin"
    role = (user.get("role") or "student").strip().lower()
    return role if role in {"student", "other"} else "student"


def conn_total(query_type, **kwargs):
    """Get count from Supabase tables."""
    if not supabase:
        return 0
    try:
        if query_type == "downloads":
            response = supabase.table("download_history").select("id", count="exact").execute()
            return response.count if hasattr(response, 'count') else len(response.data or [])
        elif query_type == "reviews":
            response = supabase.table("reviews").select("id", count="exact").execute()
            return response.count if hasattr(response, 'count') else len(response.data or [])
        return 0
    except Exception as e:
        print(f"Error getting count: {e}")
        return 0


def get_categories():
    if not supabase:
        return []

    def _load():
        try:
            try:
                response = supabase.table("categories").select("*").order("sort_order").order("name").execute()
            except Exception:
                response = supabase.table("categories").select("*").order("name").execute()
            return response.data or []
        except Exception as e:
            print(f"Error getting categories: {e}")
            return []

    return _get_catalog_cached("categories", _load)


def _enrich_book_row(book, rev_data=None, dl_data=None, cover_map=None, author_bios=None, ext_meta_map=None, sub_map=None):
    """Merge Supabase book record with fallback extended metadata, ratings, downloads, and reader capabilities."""
    bid = book["id"]
    book_item = dict(book)
    ext = (ext_meta_map or {}).get(bid, {})
    for field in (
        "original_title", "book_type", "publisher", "series_name", "volume_number",
        "language", "isbn", "publication_year", "page_count", "tags", "creator_id",
    ):
        if not book_item.get(field) and ext.get(field):
            book_item[field] = ext[field]
    if "allow_download" not in book_item or book_item.get("allow_download") is None:
        book_item["allow_download"] = bool(ext.get("allow_download", 1))
    if not book_item.get("approval_status"):
        book_item["approval_status"] = ext.get("approval_status") or "approved"
    if not book_item.get("is_editors_pick"):
        book_item["is_editors_pick"] = bool(ext.get("is_editors_pick", 0))
    if not book_item.get("is_award_winner"):
        book_item["is_award_winner"] = bool(ext.get("is_award_winner", 0))
    if not book_item.get("language"):
        book_item["language"] = "English"
    if not book_item.get("book_type"):
        book_item["book_type"] = "Book"

    sub_id = book_item.get("subcategory_id")
    book_item["subcategory_name"] = (
        (sub_map or {}).get(sub_id)
        or ext.get("subcategory_name")
        or ""
    )

    book_item["uploader"] = book.get("users", {}).get("username", "Unknown") if isinstance(book.get("users"), dict) else "Unknown"
    book_item["category_name"] = book.get("categories", {}).get("name", "Others") if isinstance(book.get("categories"), dict) else "Others"

    if rev_data is not None:
        ratings = rev_data.get(bid, [])
        book_item["review_count"] = len(ratings)
        book_item["avg_rating"] = round(sum(ratings) / len(ratings), 1) if ratings else 0.0
    if dl_data is not None:
        book_item["download_count"] = dl_data.get(bid, 0)

    if cover_map is not None:
        book_item["has_cover"] = bid in cover_map
    if author_bios is not None:
        book_item["about_author"] = author_bios.get(str(bid), "")

    fmt = book_item.get("file_format") or detect_file_format(book_item.get("original_name") or book_item.get("filename"))
    book_item["file_format"] = fmt
    book_item["is_readable"] = fmt in READABLE_FORMATS
    book_item["is_rtl"] = is_rtl_language(book_item.get("language"))
    return book_item


def get_books(search=None, category_id=None, include_unapproved=False):
    if not supabase:
        return []

    def _load():
        try:
            query = supabase.table("books").select("*, users(username), categories(name)")
            if search:
                search_lower = search.strip().lower()
                query = query.or_(f"title.ilike.%{search_lower}%,author.ilike.%{search_lower}%")
            if category_id:
                query = query.eq("category_id", category_id)

            response = query.order("uploaded_at", desc=True).order("id", desc=True).execute()
            raw_rows = response.data or []
            if not raw_rows:
                return []

            rev_data = {}
            dl_data = {}
            try:
                rev_res = supabase.table("reviews").select("book_id, rating").execute()
                for r in (rev_res.data or []):
                    rev_data.setdefault(r["book_id"], []).append(r["rating"])
            except Exception:
                pass
            try:
                dl_res = supabase.table("download_history").select("book_id").execute()
                for d in (dl_res.data or []):
                    dl_data[d["book_id"]] = dl_data.get(d["book_id"], 0) + 1
            except Exception:
                pass

            cover_map = get_cover_map()
            author_bios = get_author_bios()
            ext_meta_map = lv_svc.get_all_book_extended_meta(LOCAL_DB_PATH)
            subs = lv_svc.get_subcategories(supabase, LOCAL_DB_PATH)
            sub_map = {s["id"]: s["name"] for s in subs if s.get("id")}

            books = []
            for book in raw_rows:
                item = _enrich_book_row(book, rev_data, dl_data, cover_map, author_bios, ext_meta_map, sub_map)
                if not include_unapproved and item.get("approval_status") not in ("approved", "", None):
                    continue
                books.append(item)
            return books
        except Exception as e:
            print(f"Error getting books: {e}")
            return []

    if search is None and category_id is None and not include_unapproved:
        return _get_catalog_cached("books_public", _load)
    return _load()


def get_book_by_id(book_id):
    if not supabase:
        return None
    try:
        response = supabase.table("books").select("*, users(username), categories(name)").eq("id", book_id).execute()
        if not response.data:
            return None
        ext_meta_map = lv_svc.get_all_book_extended_meta(LOCAL_DB_PATH)
        subs = lv_svc.get_subcategories(supabase, LOCAL_DB_PATH)
        sub_map = {s["id"]: s["name"] for s in subs if s.get("id")}
        book = _enrich_book_row(
            response.data[0],
            cover_map=get_cover_map(),
            author_bios=get_author_bios(),
            ext_meta_map=ext_meta_map,
            sub_map=sub_map,
        )
        try:
            rev_res = supabase.table("reviews").select("rating").eq("book_id", book_id).execute()
            ratings = [r["rating"] for r in (rev_res.data or [])]
            book["review_count"] = len(ratings)
            book["avg_rating"] = round(sum(ratings) / len(ratings), 1) if ratings else 0.0
        except Exception:
            book["review_count"] = 0
            book["avg_rating"] = 0.0

        try:
            dl_res = supabase.table("download_history").select("id", count="exact").eq("book_id", book_id).execute()
            book["download_count"] = dl_res.count if hasattr(dl_res, 'count') else len(dl_res.data or [])
        except Exception:
            book["download_count"] = 0

        return book
    except Exception as e:
        print(f"Error getting book: {e}")
        return None


def get_book_reviews(book_id):
    if not supabase:
        return []
    try:
        res = supabase.table("reviews").select("*, users(username, name)").eq("book_id", book_id).order("created_at", desc=True).execute()
        reviews = []
        for r in res.data or []:
            user_info = r.get("users") or {}
            item = dict(r)
            item["user_name"] = (
                r.get("user_name")
                or (user_info.get("name") if isinstance(user_info, dict) else None)
                or (user_info.get("username") if isinstance(user_info, dict) else None)
                or "Student"
            )
            reviews.append(item)
        return reviews
    except Exception as e:
        print(f"Error getting reviews: {e}")
        return []


def get_users():
    if not supabase:
        return []
    try:
        response = supabase.table("users").select("*").order("id", desc=True).execute()
        return response.data or []
    except Exception as e:
        print(f"Error getting users: {e}")
        return []


def get_download_history(user_id=None):
    if not supabase:
        return []
    try:
        query = supabase.table("download_history").select("*, books(id, title, author, categories(name)), users(id, username)")
        
        if user_id:
            query = query.eq("user_id", user_id)
        
        response = query.order("downloaded_at", desc=True).execute()
        
        downloads = []
        for dl in response.data or []:
            book_info = dl.get("books") or {}
            if not book_info.get("id"):
                continue
            user_info = dl.get("users") or {}
            cat_info = book_info.get("categories") or {}
            dl_item = {
                "id": dl.get("id"),
                "downloaded_at": dl.get("downloaded_at"),
                "book_id": book_info.get("id"),
                "book_title": book_info.get("title", "Unknown"),
                "author": book_info.get("author", "Unknown"),
                "user_id": user_info.get("id"),
                "username": user_info.get("username", "Unknown"),
                "category_name": cat_info.get("name", "Others") if isinstance(cat_info, dict) else "Others",
            }
            downloads.append(dl_item)
        
        return downloads
    except Exception as e:
        print(f"Error getting download history: {e}")
        return []


def get_recent_activity(limit=8):
    if not supabase:
        return []

    def _load():
        activity = []
        try:
            users = supabase.table("users").select("name, created_at").order("created_at", desc=True).limit(limit).execute()
            for user in users.data or []:
                activity.append({
                    "kind": "user",
                    "label": f"New user: {user['name']}",
                    "created_at": user.get("created_at"),
                })

            books = supabase.table("books").select("title, uploaded_at").order("uploaded_at", desc=True).limit(limit).execute()
            for book in books.data or []:
                activity.append({
                    "kind": "book",
                    "label": f"New book: {book['title']}",
                    "created_at": book.get("uploaded_at"),
                })

            downloads = supabase.table("download_history").select("*, books(title)").order("downloaded_at", desc=True).limit(limit).execute()
            for dl in downloads.data or []:
                activity.append({
                    "kind": "download",
                    "label": f"Downloaded: {dl.get('books', {}).get('title', 'Unknown')}",
                    "created_at": dl.get("downloaded_at"),
                })

            reviews = supabase.table("reviews").select("*, books(title)").order("created_at", desc=True).limit(limit).execute()
            for review in reviews.data or []:
                activity.append({
                    "kind": "review",
                    "label": f"Review: {review.get('books', {}).get('title', 'Unknown')}",
                    "created_at": review.get("created_at"),
                })

            activity.sort(key=lambda x: x.get("created_at") or "", reverse=True)
            return activity[:limit]
        except Exception as e:
            print(f"Error getting recent activity: {e}")
            return []

    if limit == 8:
        return _get_catalog_cached("recent_activity_8", _load)
    return _load()


def get_student_entries():
    if not supabase:
        return []
    try:
        response = supabase.table("student_entries").select("*, users(username, phone, role, avatar_url)").order("id", desc=True).execute()
        
        entries = []
        for entry in response.data or []:
            user_data = entry.get("users", {}) if isinstance(entry.get("users"), dict) else {}
            entry_item = {
                "id": entry.get("id"),
                "user_id": entry.get("user_id"),
                "name": entry.get("name"),
                "username": user_data.get("username", "Unknown"),
                "email": entry.get("email"),
                "phone": entry.get("phone1") or user_data.get("phone", ""),
                "institution": entry.get("institution_name"),
                "department": entry.get("parent_occupation") or "",
                "nationality": entry.get("nationality") or "Global",
                "student_id": entry.get("student_no"),
                "role": user_data.get("role", "student"),
                "has_avatar": bool(user_data.get("avatar_url")),
            }
            entries.append(entry_item)
        
        return entries
    except Exception as e:
        print(f"Error getting student entries: {e}")
        return []


def _build_subcategories_by_category_name(categories, subcategories):
    """Map lowercase category name to its ordered subcategory names, with taxonomy fallback."""
    from qelivra_catalog import CATEGORY_TAXONOMY

    cat_id_to_name = {c.get("id"): (c.get("name") or "").strip().lower() for c in categories}
    by_name = {}
    for sub in subcategories:
        cname = (sub.get("category_name") or cat_id_to_name.get(sub.get("category_id")) or "").strip().lower()
        name = (sub.get("name") or "").strip()
        if cname and name and name not in by_name.get(cname, []):
            by_name.setdefault(cname, []).append(name)
    for tax in CATEGORY_TAXONOMY:
        tname = tax["name"].strip().lower()
        if not by_name.get(tname):
            by_name[tname] = list(tax["subcategories"])
    return by_name


def _get_recent_download_counts(days=7):
    if not supabase:
        return {}

    def _load():
        counts = {}
        try:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            rows = supabase.table("download_history").select("book_id, downloaded_at").gte("downloaded_at", cutoff).execute().data or []
            for r in rows:
                bid = r.get("book_id")
                if bid:
                    counts[bid] = counts.get(bid, 0) + 1
        except Exception:
            pass
        return counts

    if days == 7:
        return _get_catalog_cached("recent_dl_7", _load)
    return _load()


@app.route("/")
def home():
    if not supabase:
        flash(
            _supabase_init_error
            or "Supabase credentials are missing. Add SUPABASE_URL and SUPABASE_KEY in environment variables.",
            "error",
        )
    user = get_user_by_id(session.get("user_id"))
    if user and user.get("is_suspended"):
        session.clear()
        flash("Your account has been suspended. Please contact the Qelivra administrator.", "error")
        user = None
    if user and user.get("is_admin"):
        return redirect(url_for("admin_dashboard"))

    section = request.args.get("section", "", type=str).strip()
    if user and section not in {"requests", "entry", "favorites", "high-rated"}:
        return redirect(url_for("discover_page"))
    search_term = request.args.get("q", "", type=str).strip()
    selected_category_id = request.args.get("category_id", "", type=int) or None
    selected_language = request.args.get("language", "", type=str).strip()
    page = max(1, request.args.get("page", 1, type=int) or 1)
    per_page = 24
    all_books = get_books()
    books = list(all_books)
    if search_term:
        q_low = search_term.lower()
        books = [
            b for b in books
            if any(
                q_low in str(b.get(k) or "").lower()
                for k in ("title", "original_title", "author", "category_name", "subcategory_name", "language", "isbn", "tags", "publisher", "series_name", "publication_year")
            )
        ]
    if selected_category_id:
        books = [b for b in books if b.get("category_id") == selected_category_id]
    if selected_language:
        books = [b for b in books if (b.get("language") or "English").strip().lower() == selected_language.lower()]
    available_languages = sorted({(b.get("language") or "English").strip() for b in all_books if (b.get("language") or "English").strip()})
    total_filtered = len(books)
    total_pages = max(1, (total_filtered + per_page - 1) // per_page)
    page = min(page, total_pages)
    student_entry = None
    downloaded_book_ids = set()
    
    if user and supabase and not user.get("is_admin"):
        try:
            response = supabase.table("student_entries").select("*").eq("user_id", user["id"]).order("id", desc=True).limit(1).execute()
            student_entry = response.data[0] if response.data else None
        except Exception as e:
            print(f"Error getting student entry: {e}")

        try:
            dl_res = supabase.table("download_history").select("book_id").eq("user_id", user["id"]).execute()
            downloaded_book_ids = {r["book_id"] for r in (dl_res.data or [])}
        except Exception as e:
            print(f"Error getting user downloaded books: {e}")

    default_section = section or "books"
    categories = get_categories()
    subcategories = lv_svc.get_subcategories(supabase, LOCAL_DB_PATH)
    sub_by_cat_name = _build_subcategories_by_category_name(categories, subcategories)
    announcements = get_announcements(limit=5)
    my_requests = get_book_requests(user_id=user["id"]) if user else []
    user_downloads = get_download_history(user_id=user["id"]) if user else []
    user_states = get_user_book_states(user["id"]) if user else {"bookmarks": [], "statuses": {}, "progress": {}}
    high_rated_books = sorted(
        all_books,
        key=lambda b: (float(b.get("avg_rating") or 0), int(b.get("review_count") or 0), int(b.get("download_count") or 0)),
        reverse=True,
    )
    authors_directory = get_authors_directory(all_books)
    creator_profiles = lv_svc.get_creator_profiles(supabase, LOCAL_DB_PATH)
    pref_langs = [x.strip() for x in (user.get("preferred_book_langs") or "").split(",") if x.strip()] if user else []
    recent_dl_counts = _get_recent_download_counts(days=7)
    homepage_shelves = build_homepage_shelves(
        all_books,
        user_states=user_states,
        downloaded_ids=downloaded_book_ids,
        preferred_languages=pref_langs,
        recent_download_counts=recent_dl_counts,
    )
    library_stats = {
        "total_books": len(all_books),
        "total_categories": len(categories),
        "total_languages": len(lv_svc.get_languages(supabase, LOCAL_DB_PATH, active_only=True)),
        "total_creators": len(creator_profiles),
        "total_downloads": sum(b.get("download_count", 0) for b in all_books),
        "total_reviews": sum(b.get("review_count", 0) for b in all_books),
    }
    language_counts = {}
    category_counts = {}
    for b in all_books:
        lng = (b.get("language") or "English").strip().lower()
        language_counts[lng] = language_counts.get(lng, 0) + 1
        cid = b.get("category_id")
        if cid:
            category_counts[cid] = category_counts.get(cid, 0) + 1
    featured_hero_books = sorted(
        all_books,
        key=lambda b: (
            1 if b.get("is_editors_pick") else 0,
            1 if b.get("is_award_winner") else 0,
            1 if b.get("has_cover") else 0,
            float(b.get("avg_rating") or 0),
            int(b.get("download_count") or 0),
            int(b.get("id") or 0),
        ),
        reverse=True,
    )[:3]
    shelf_map = {s["key"]: s for s in homepage_shelves}

    return render_template(
        "index.html",
        current_user=user,
        logged_in=bool(user),
        owner_logged=bool(user and user.get("is_admin")),
        books=books,
        all_books=all_books,
        featured_hero_books=featured_hero_books,
        homepage_shelves=homepage_shelves,
        shelf_map=shelf_map,
        high_rated_books=high_rated_books,
        user_downloads=user_downloads,
        authors_directory=authors_directory,
        creator_profiles=creator_profiles,
        downloaded_book_ids=downloaded_book_ids,
        student_entry=student_entry,
        categories=categories,
        category_counts=category_counts,
        subcategories=subcategories,
        sub_by_cat_name=sub_by_cat_name,
        selected_category_id=selected_category_id,
        selected_language=selected_language,
        available_languages=available_languages,
        language_counts=language_counts,
        page=page,
        total_pages=total_pages,
        search_term=search_term,
        recent_activity=[],
        announcements=announcements,
        my_requests=my_requests,
        user_states=user_states,
        library_stats=library_stats,
        default_section=default_section,
    )


@app.route("/high-rated")
def high_rated_page():
    return redirect(url_for("home", section="high-rated"))


def _reset_serializer():
    return URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="qelivra-password-reset")


def send_password_reset_email(to_email, username, reset_url):
    smtp_host = (os.environ.get("SMTP_HOST") or "").strip()
    if not smtp_host or not to_email:
        return False
    smtp_port = int(os.environ.get("SMTP_PORT", 587))
    smtp_user = (os.environ.get("SMTP_USER") or "").strip()
    smtp_pass = (os.environ.get("SMTP_PASS") or "").strip()
    smtp_from = (os.environ.get("SMTP_FROM") or smtp_user or "no-reply@qelivra.local").strip()

    msg = EmailMessage()
    msg["Subject"] = "Qelivra Password Reset"
    msg["From"] = smtp_from
    msg["To"] = to_email
    msg.set_content(
        f"Hello {username},\n\n"
        "A password reset was requested for your Qelivra account.\n"
        f"Click the link below within 30 minutes to set a new password:\n\n{reset_url}\n\n"
        "If you did not request this, you can safely ignore this email.\n"
    )
    with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
        server.starttls()
        if smtp_user and smtp_pass:
            server.login(smtp_user, smtp_pass)
        server.send_message(msg)
    return True


@app.route("/forgot-password", methods=["POST"])
def forgot_password():
    if is_rate_limited(f"forgot:{get_client_ip()}", limit=8, window_seconds=300):
        flash("Too many reset requests. Please wait a few minutes and try again.", "error")
        return redirect(url_for("home", section="auth"))

    account_id = request.form.get("account_id", "").strip()
    if not account_id:
        account_id = request.form.get("username", "").strip() or request.form.get("email", "").strip()

    if not account_id:
        flash("Please enter your username or registered email address.", "error")
        return redirect(url_for("home", section="auth"))

    if not supabase:
        flash("Database error. Please try again later.", "error")
        return redirect(url_for("home", section="auth"))

    smtp_configured = bool((os.environ.get("SMTP_HOST") or "").strip())
    if not smtp_configured:
        flash(
            "Self-service email reset is not configured yet. Please contact your Qelivra administrator to reset your password.",
            "info",
        )
        return redirect(url_for("home", section="auth"))

    user = get_user_by_username(account_id)
    if user and user.get("email"):
        try:
            token = _reset_serializer().dumps({"uid": user["id"], "email": user["email"]})
            reset_url = url_for("reset_password_token", token=token, _external=True)
            send_password_reset_email(user["email"], user.get("username") or user.get("name") or "Reader", reset_url)
        except Exception as e:
            print(f"Error sending password reset email: {e}")

    flash(
        "If an account matches that username or email, a password reset link has been sent (valid for 30 minutes).",
        "success",
    )
    return redirect(url_for("home", section="auth"))


@app.route("/api/otp/send", methods=["POST"])
def api_send_otp():
    """Issue Email OTP challenges for signup, login, forgot password, settings, or visitor pass."""
    if is_rate_limited(f"otp:{get_client_ip()}", limit=25, window_seconds=300):
        return jsonify({"error": "Too many OTP requests. Please wait a few minutes and try again."}), 429

    data = request.get_json(silent=True) or request.form.to_dict() or {}
    purpose = str(data.get("purpose") or "").strip().lower()
    if purpose not in lv_otp.VALID_OTP_PURPOSES:
        return jsonify({"error": "Invalid verification purpose."}), 400

    secret = app.config["SECRET_KEY"]

    if purpose == "signup":
        email = lv_otp.normalize_email(data.get("email"))
        if not lv_otp.is_valid_email(email):
            return jsonify({"error": "Please enter a valid email address first."}), 400
        if supabase and get_user_by_username(email):
            return jsonify({"error": "An account with this email already exists."}), 400
        email_res = lv_otp.issue_otp_challenge(LOCAL_DB_PATH, secret, "signup", "email", email)
        session["_signup_otp_target"] = email_res["target"]
        return jsonify({"ok": True, "email": email_res})

    if purpose == "visitor_pass":
        if not session.get("logged_in") or session.get("is_admin"):
            return jsonify({"error": "Please sign in as a visitor to verify your Digital Pass."}), 401
        email = lv_otp.normalize_email(data.get("email"))
        if not lv_otp.is_valid_email(email):
            return jsonify({"error": "Please enter a valid email address first."}), 400
        email_res = lv_otp.issue_otp_challenge(LOCAL_DB_PATH, secret, "visitor_pass", "email", email)
        session["_visitor_otp_target"] = email_res["target"]
        return jsonify({"ok": True, "email": email_res})

    if purpose == "login":
        identifier = str(data.get("username") or "").strip()
        password = str(data.get("password") or "").strip()
        pending = session.get("_pending_login")
        user = None
        if pending and not identifier and not password:
            user = get_user_by_id(pending.get("uid"))
        else:
            if not identifier or not password:
                return jsonify({"error": "Enter your username/email and password first."}), 400
            try:
                user = get_user_by_username(identifier, raise_on_error=True)
            except Exception as exc:
                return jsonify({"error": f"Database error: {exc}"}), 500
            if not user or not check_password_hash(user.get("password_hash", ""), password):
                return jsonify({"error": "Invalid username or password."}), 401
            if user.get("is_suspended"):
                return jsonify({"error": "This account has been suspended."}), 403
        if not user:
            return jsonify({"error": "Session expired. Please re-enter your login credentials."}), 401
        if is_admin_user(user):
            return jsonify({"ok": True, "admin_bypass": True})

        target_email = lv_otp.normalize_email(data.get("email") or user.get("email"))
        if not lv_otp.is_valid_email(target_email):
            return jsonify({"error": "No valid email found on this account."}), 400

        email_res = lv_otp.issue_otp_challenge(LOCAL_DB_PATH, secret, "login", "email", target_email)
        session["_login_otp_target"] = {"uid": user["id"], "email": email_res["target"]}
        return jsonify({"ok": True, "email": email_res})

    if purpose == "forgot":
        contact = str(data.get("contact") or data.get("account_id") or "").strip()
        if not contact:
            return jsonify({"error": "Please enter your registered email or username."}), 400
        user = get_user_by_username(contact)
        target = lv_otp.normalize_email(user.get("email")) if user else ""
        if not user or not lv_otp.is_valid_email(target):
            return jsonify({"error": "No registered account found with that email or username."}), 404
        res = lv_otp.issue_otp_challenge(LOCAL_DB_PATH, secret, "forgot", "email", target)
        session["_forgot_otp"] = {"uid": user["id"], "target": res["target"], "ts": time.time()}
        return jsonify({"ok": True, "email": res})

    if purpose == "settings_password":
        uid = session.get("user_id")
        if not uid:
            return jsonify({"error": "Please log in first."}), 401
        user = get_user_by_id(uid)
        if not user:
            return jsonify({"error": "User not found."}), 404
        target = lv_otp.normalize_email(user.get("email"))
        if not lv_otp.is_valid_email(target):
            return jsonify({"error": "No valid email found on your profile."}), 400
        res = lv_otp.issue_otp_challenge(LOCAL_DB_PATH, secret, "settings_password", "email", target)
        session["_settings_pwd_otp"] = {"uid": user["id"], "target": res["target"], "ts": time.time()}
        return jsonify({"ok": True, "email": res})

    return jsonify({"error": "Unsupported OTP request."}), 400


@app.route("/forgot-password/verify-otp", methods=["POST"])
def forgot_password_verify_otp():
    if is_rate_limited(f"forgot_verify:{get_client_ip()}", limit=12, window_seconds=300):
        flash("Too many reset attempts. Please wait a few minutes.", "error")
        return redirect(url_for("home", section="auth"))

    contact = (request.form.get("contact") or "").strip()
    otp_code = (request.form.get("otp_code") or "").strip()
    new_password = (request.form.get("new_password") or "").strip()
    confirm_password = (request.form.get("confirm_password") or "").strip()

    if not contact or not otp_code:
        flash("Please enter your email/username and 6-digit Email OTP.", "error")
        return redirect(url_for("home", section="auth"))
    if not new_password or len(new_password) < 6:
        flash("New password must be at least 6 characters long.", "error")
        return redirect(url_for("home", section="auth"))
    if new_password != confirm_password:
        flash("New password and confirmation password do not match.", "error")
        return redirect(url_for("home", section="auth"))
    if not supabase:
        flash("Database error. Please try again later.", "error")
        return redirect(url_for("home", section="auth"))

    user = get_user_by_username(contact)
    if not user:
        pending = session.get("_forgot_otp") or {}
        if pending.get("uid"):
            user = get_user_by_id(pending["uid"])
    if not user:
        flash("Account not found for the provided Email/Username.", "error")
        return redirect(url_for("home", section="auth"))

    ok, err_msg = lv_otp.check_otp_challenge(
        LOCAL_DB_PATH, app.config["SECRET_KEY"], "forgot", "email", user.get("email"), otp_code, consume=True
    )
    if not ok:
        flash(err_msg, "error")
        return redirect(url_for("home", section="auth"))

    try:
        supabase.table("users").update({"password_hash": generate_password_hash(new_password)}).eq("id", user["id"]).execute()
        invalidate_user_cache(user["id"])
        session.pop("_forgot_otp", None)
        flash("Password reset verified with Email OTP! Please log in with your new password.", "success")
    except Exception as exc:
        flash(f"Error resetting password: {exc}", "error")
    return redirect(url_for("home", section="auth"))


@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password_token(token):
    try:
        data = _reset_serializer().loads(token, max_age=1800)
    except SignatureExpired:
        flash("This password reset link has expired. Please request a new one.", "error")
        return redirect(url_for("home", section="auth"))
    except BadSignature:
        flash("Invalid password reset link.", "error")
        return redirect(url_for("home", section="auth"))

    if request.method == "GET":
        return render_template("reset_password.html", token=token)

    new_password = request.form.get("new_password", "").strip()
    confirm_password = request.form.get("confirm_password", "").strip()
    if not new_password or new_password != confirm_password:
        flash("Passwords do not match.", "error")
        return render_template("reset_password.html", token=token)
    if len(new_password) < 6:
        flash("Password must be at least 6 characters long.", "error")
        return render_template("reset_password.html", token=token)

    if not supabase:
        flash("Database error. Please try again later.", "error")
        return redirect(url_for("home", section="auth"))

    try:
        supabase.table("users").update({
            "password_hash": generate_password_hash(new_password)
        }).eq("id", data["uid"]).execute()
        invalidate_user_cache(data["uid"])
        flash("Your password has been updated. Please log in.", "success")
    except Exception as e:
        flash(f"Error updating password: {e}", "error")
    return redirect(url_for("home", section="auth"))


@app.route("/login", methods=["POST"])
def login():
    if is_rate_limited(f"login:{get_client_ip()}", limit=15, window_seconds=300):
        flash("Too many login attempts. Please wait a few minutes and try again.", "error")
        return redirect(url_for("home", section="auth"))

    username = request.form.get("username", "").strip()
    password = request.form.get("password", "").strip()
    email_otp = request.form.get("email_otp", "").strip()

    if not username or not password:
        flash("Please enter both username/email and password.", "error")
        return redirect(url_for("home", section="auth"))

    try:
        user = get_user_by_username(username, raise_on_error=True)
    except Exception as e:
        flash(f"Unable to connect to Supabase database. Please check if your Supabase project is active. ({e})", "error")
        return redirect(url_for("home", section="auth"))

    if not user or not check_password_hash(user.get("password_hash", ""), password):
        flash("Invalid username or password.", "error")
        return redirect(url_for("home", section="auth"))

    if user.get("is_suspended"):
        flash("This account has been suspended. Please contact the administrator.", "error")
        return redirect(url_for("home", section="auth"))

    if is_admin_user(user):
        return _complete_user_login(user)

    login_target = session.get("_login_otp_target") or {}
    if login_target.get("uid") != user["id"]:
        login_target = {}
    target_email = lv_otp.normalize_email(login_target.get("email") or user.get("email"))

    if email_otp:
        ok_e, err_e = lv_otp.check_otp_challenge(
            LOCAL_DB_PATH, app.config["SECRET_KEY"], "login", "email", target_email, email_otp, consume=True
        )
        if not ok_e:
            flash(err_e, "error")
            return redirect(url_for("home", section="auth"))
        return _complete_user_login(user)

    # Password verified — proceed to Step 2 Email OTP verification
    email_res = (
        lv_otp.issue_otp_challenge(LOCAL_DB_PATH, app.config["SECRET_KEY"], "login", "email", target_email)
        if lv_otp.is_valid_email(target_email)
        else None
    )
    session["_pending_login"] = {
        "uid": user["id"],
        "email": target_email,
        "ts": time.time(),
        "email_preview": email_res.get("preview_code") if email_res else None,
    }
    return redirect(url_for("login_verify_otp"))


@app.route("/login/verify-otp", methods=["GET", "POST"])
def login_verify_otp():
    pending = session.get("_pending_login")
    if not pending or (time.time() - float(pending.get("ts") or 0)) > 600:
        session.pop("_pending_login", None)
        flash("Login verification session expired. Please sign in again.", "error")
        return redirect(url_for("home", section="auth"))

    user = get_user_by_id(pending.get("uid"))
    if not user or user.get("is_suspended"):
        session.pop("_pending_login", None)
        flash("Please sign in again.", "error")
        return redirect(url_for("home", section="auth"))

    target_email = lv_otp.normalize_email(pending.get("email") or user.get("email"))

    if request.method == "POST":
        email_otp = request.form.get("email_otp", "").strip()
        ok_e, err_e = lv_otp.check_otp_challenge(
            LOCAL_DB_PATH, app.config["SECRET_KEY"], "login", "email", target_email, email_otp, consume=True
        )
        if not ok_e:
            flash(err_e, "error")
            return render_template(
                "login_verify.html",
                masked_email=lv_otp.mask_email(target_email),
                email_preview=pending.get("email_preview"),
            )
        session.pop("_pending_login", None)
        return _complete_user_login(user)

    return render_template(
        "login_verify.html",
        masked_email=lv_otp.mask_email(target_email),
        email_preview=pending.get("email_preview"),
    )


@app.route("/register", methods=["POST"])
def register():
    if is_rate_limited(f"register:{get_client_ip()}", limit=10, window_seconds=300):
        flash("Too many signup attempts. Please wait a few minutes and try again.", "error")
        return redirect(url_for("home", section="auth"))

    name = request.form.get("name", "").strip()
    email = lv_otp.normalize_email(request.form.get("email", ""))
    username = request.form.get("username", "").strip()
    phone_code = request.form.get("phone_code", "").strip()
    phone_raw = request.form.get("phone", "").strip()
    phone = f"{phone_code} {phone_raw}".strip() if (phone_raw and phone_code and not phone_raw.startswith("+")) else phone_raw
    role = request.form.get("role", "student").strip().lower()
    preferred_ui_lang = request.form.get("preferred_ui_lang") or session.get("ui_lang") or "en"
    preferred_ui_lang = str(preferred_ui_lang).strip().lower()
    if preferred_ui_lang not in {u["code"] for u in UI_LANGUAGES}:
        preferred_ui_lang = "en"
    password = request.form.get("password", "").strip()
    email_otp = request.form.get("email_otp", "").strip()

    if not all([name, email, username, phone_raw, password]):
        flash("Please fill in name, email, username, mobile number, and password.", "error")
        return redirect(url_for("home", section="auth"))

    ok_e, err_e = lv_otp.check_otp_challenge(
        LOCAL_DB_PATH, app.config["SECRET_KEY"], "signup", "email", email, email_otp, consume=False
    )
    if not ok_e:
        flash(err_e, "error")
        return redirect(url_for("home", section="auth"))

    if role not in {"student", "other"}:
        role = "student"

    if get_user_by_username(username):
        flash("This username is already taken.", "error")
        return redirect(url_for("home", section="auth"))
    if get_user_by_username(email):
        flash("An account with that email already exists.", "error")
        return redirect(url_for("home", section="auth"))

    if not supabase:
        flash("Database error. Please try again later.", "error")
        return redirect(url_for("home", section="auth"))

    try:
        supabase.table("users").insert({
            "name": name,
            "email": email,
            "username": username,
            "password_hash": generate_password_hash(password),
            "role": role,
            "phone": phone or None,
            "preferred_ui_lang": preferred_ui_lang,
        }).execute()
    except Exception as e:
        if "duplicate" in str(e).lower():
            flash("A user with that email already exists.", "error")
        else:
            flash(f"Registration error: {e}", "error")
        return redirect(url_for("home", section="auth"))

    lv_otp.consume_otp_challenges(LOCAL_DB_PATH, [("signup", "email", email)])
    user = get_user_by_username(username)
    if not user:
        flash("Account created. Please sign in to continue.", "success")
        return redirect(url_for("home", section="auth"))
    session.clear()
    session.permanent = True
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    session["role"] = get_user_role(user)
    session["logged_in"] = True
    session["is_admin"] = bool(user.get("is_admin"))
    session["is_creator"] = bool(user.get("is_creator"))
    session["email_verified"] = True
    session["ui_lang"] = user.get("preferred_ui_lang") or preferred_ui_lang
    flash("Email verified! Registration successful. Welcome to Qelivra.", "success")
    return redirect(url_for("discover_page"))


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("home"))


def _save_user_avatar(uid, file_storage):
    """Validate, persist, and register a user's profile / Digital Pass photo."""
    if not file_storage or not file_storage.filename:
        return False, None, "Please select an image file (PNG, JPG, WEBP, or GIF)."
    ext = os.path.splitext(secure_filename(file_storage.filename))[1].lower()
    if ext not in COVER_EXTENSIONS:
        return False, None, "Unsupported image format. Please upload PNG, JPG, WEBP, or GIF."
    raw = file_storage.read()
    if not raw:
        return False, None, "Uploaded image file is empty."
    if len(raw) > 5 * 1024 * 1024:
        return False, None, "Profile photo must be 5 MB or smaller."

    obj_name = f"user_{uid}_{uuid.uuid4().hex[:8]}{ext}"
    obj_path = f"avatars/{obj_name}"
    local_avatar_dir = os.path.join(UPLOAD_FOLDER, "avatars")
    try:
        os.makedirs(local_avatar_dir, exist_ok=True)
        with open(os.path.join(local_avatar_dir, obj_name), "wb") as fp:
            fp.write(raw)
    except OSError:
        pass

    if supabase:
        try:
            supabase.storage.from_(STORAGE_BUCKET).upload(
                obj_path,
                raw,
                {"content-type": file_storage.mimetype or "image/png", "upsert": "true"},
            )
        except Exception as exc:
            print(f"Warning: User avatar cloud upload failed: {exc}")
        try:
            supabase.table("users").update({"avatar_url": obj_path}).eq("id", uid).execute()
            invalidate_user_cache(uid)
        except Exception as exc:
            return False, None, f"Could not save profile photo: {exc}"

    session["avatar_ver"] = int(time.time())
    return True, obj_path, None


@app.route("/user-avatar/<int:user_id>")
def user_avatar(user_id):
    user = get_user_by_id(user_id)
    path = user.get("avatar_url") if user else None
    if not path:
        abort(404)
    local_rel = os.path.normpath(path).lstrip("\\/")
    local_path = os.path.join(UPLOAD_FOLDER, local_rel)
    if os.path.isfile(local_path):
        with open(local_path, "rb") as fp:
            local_bytes = fp.read()
        resp = send_file(io.BytesIO(local_bytes), mimetype=mimetypes.guess_type(path)[0] or "image/png")
        resp.headers["Cache-Control"] = "public, max-age=300"
        return resp
    signed = create_signed_storage_url(path, expires_in=3600)
    if signed:
        return redirect(signed)
    try:
        data = download_storage_file(path)
        resp = send_file(io.BytesIO(data), mimetype=mimetypes.guess_type(path)[0] or "image/png")
        resp.headers["Cache-Control"] = "public, max-age=300"
        return resp
    except Exception:
        abort(404)


@app.route("/profile")
def profile_page():
    uid = session.get("user_id")
    if not uid:
        flash("Please sign in to view your Qelivra profile.", "error")
        return redirect(url_for("home", section="auth"))
    user = get_user_by_id(uid)
    if not user:
        session.clear()
        return redirect(url_for("home", section="auth"))

    student_entry = None
    if supabase:
        try:
            se_res = supabase.table("student_entries").select("*").eq("user_id", uid).order("id", desc=True).limit(1).execute()
            student_entry = se_res.data[0] if se_res.data else None
        except Exception:
            student_entry = None

    user_states = get_user_book_states(uid)
    user_shelves = lv_svc.get_user_shelves(supabase, LOCAL_DB_PATH, uid)
    user_downloads = get_download_history(uid)
    bookmarks = user_states.get("bookmarks") or []
    statuses = user_states.get("statuses") or {}
    completed_count = sum(1 for v in statuses.values() if v == "completed")

    return render_template(
        "profile.html",
        current_user=user,
        student_entry=student_entry,
        user_states=user_states,
        shelves_count=len(user_shelves),
        downloads_count=len(user_downloads),
        bookmarks_count=len(bookmarks),
        completed_count=completed_count,
        logged_in=True,
    )


@app.route("/profile/photo", methods=["POST"])
def upload_profile_photo():
    uid = session.get("user_id")
    if not uid:
        flash("Please sign in to update your photo.", "error")
        return redirect(url_for("home", section="auth"))
    ok, _path, err = _save_user_avatar(uid, request.files.get("photo"))
    if ok:
        flash("Profile & Digital Pass photo updated!", "success")
    else:
        flash(err or "Could not upload profile photo.", "error")
    next_section = request.form.get("next", "").strip()
    if next_section == "entry":
        return redirect(url_for("home", section="entry"))
    return redirect(url_for("profile_page"))


@app.route("/profile/remove-photo", methods=["POST"])
def remove_profile_photo():
    uid = session.get("user_id")
    if not uid:
        return redirect(url_for("home", section="auth"))
    if supabase:
        try:
            user = get_user_by_id(uid)
            old_path = user.get("avatar_url") if user else None
            if old_path:
                remove_storage_file(old_path)
            supabase.table("users").update({"avatar_url": None}).eq("id", uid).execute()
            invalidate_user_cache(uid)
            session.pop("avatar_ver", None)
            flash("Profile photo removed.", "info")
        except Exception as exc:
            flash(f"Could not remove photo: {exc}", "error")
    return redirect(url_for("profile_page"))


@app.route("/settings")
def settings_page():
    if not session.get("user_id"):
        flash("Please log in to access your settings.", "error")
        return redirect(url_for("home"))

    valid_tabs = {"profile-tab", "password-tab", "preferences-tab", "delete-tab", "admin-settings-tab"}
    active_tab = request.args.get("tab", "profile-tab").strip()
    if active_tab not in valid_tabs:
        active_tab = "profile-tab"
    if active_tab == "admin-settings-tab" and not session.get("is_admin"):
        active_tab = "profile-tab"

    return render_template(
        "settings.html",
        current_user=get_user_by_id(session.get("user_id")),
        logged_in=True,
        owner_logged=bool(session.get("is_admin")),
        active_tab=active_tab,
    )


@app.route("/settings/update-profile", methods=["POST"])
def update_profile():
    if not session.get("user_id"):
        flash("Please log in to update your profile.", "error")
        return redirect(url_for("home"))

    name = request.form.get("name", "").strip()
    email = lv_otp.normalize_email(request.form.get("email", ""))
    phone = request.form.get("phone", "").strip()

    if not name or not email:
        flash("Name and email are required.", "error")
        return redirect(url_for("settings_page", tab="profile-tab"))
    if not lv_otp.is_valid_email(email):
        flash("Please enter a valid email address.", "error")
        return redirect(url_for("settings_page", tab="profile-tab"))

    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("settings_page", tab="profile-tab"))

    try:
        supabase.table("users").update({
            "name": name,
            "email": email,
            "phone": phone or None,
        }).eq("id", session["user_id"]).execute()
        invalidate_user_cache(session["user_id"])
        flash("Profile updated successfully.", "success")
    except Exception as e:
        flash(f"Error updating profile: {e}", "error")

    return redirect(url_for("settings_page", tab="profile-tab"))


@app.route("/settings/change-password", methods=["POST"])
def change_password():
    if not session.get("user_id"):
        flash("Please log in to change your password.", "error")
        return redirect(url_for("home"))

    otp_code = request.form.get("otp_code", "").strip()
    current_password = request.form.get("current_password", "").strip()
    new_password = request.form.get("new_password", "").strip()
    confirm_password = request.form.get("confirm_password", "").strip()

    if not new_password or not confirm_password:
        flash("Please fill in your new password and confirmation.", "error")
        return redirect(url_for("settings_page", tab="password-tab"))

    if new_password != confirm_password:
        flash("New password and confirmation password do not match.", "error")
        return redirect(url_for("settings_page", tab="password-tab"))

    if len(new_password) < 6:
        flash("New password must be at least 6 characters long.", "error")
        return redirect(url_for("settings_page", tab="password-tab"))

    user = get_user_by_id(session["user_id"])
    if not user:
        flash("Account not found.", "error")
        return redirect(url_for("settings_page", tab="password-tab"))

    if current_password and not check_password_hash(user["password_hash"], current_password):
        flash("Your current password is incorrect.", "error")
        return redirect(url_for("settings_page", tab="password-tab"))

    ok_otp, err_otp = lv_otp.check_otp_challenge(
        LOCAL_DB_PATH, app.config["SECRET_KEY"], "settings_password", "email", user.get("email"), otp_code, consume=True
    )
    if not ok_otp:
        flash(err_otp, "error")
        return redirect(url_for("settings_page", tab="password-tab"))

    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("settings_page", tab="password-tab"))

    try:
        supabase.table("users").update({
            "password_hash": generate_password_hash(new_password)
        }).eq("id", session["user_id"]).execute()
        invalidate_user_cache(session["user_id"])
        session.pop("_settings_pwd_otp", None)
        flash("Email OTP verified. Your password was changed successfully.", "success")
    except Exception as e:
        flash(f"Error changing password: {e}", "error")

    return redirect(url_for("settings_page", tab="password-tab"))


def is_admin_user(user):
    """Return True if the user record represents an administrator account."""
    if not user:
        return False
    return bool(user.get("is_admin")) or str(user.get("username", "")).strip().lower() == "admin"


def delete_user_by_id(user_id):
    """Permanently delete a user and all dependent records/files from Supabase and local SQLite fallback."""
    uploaded_books = supabase.table("books").select("id, filename").eq("uploaded_by", user_id).execute()
    uploaded_book_ids = [book["id"] for book in uploaded_books.data or []]

    if uploaded_book_ids:
        for book_id in uploaded_book_ids:
            supabase.table("reviews").delete().eq("book_id", book_id).execute()
            supabase.table("download_history").delete().eq("book_id", book_id).execute()
            for b_tbl in ("user_book_states", "book_comments", "shelf_books", "reading_history", "reading_bookmarks", "reading_notes"):
                if not is_remote_table_missing(supabase, b_tbl):
                    try:
                        supabase.table(b_tbl).delete().eq("book_id", book_id).execute()
                    except Exception as exc:
                        if is_missing_table_error(exc):
                            mark_remote_table_missing(supabase, b_tbl)

        for book in uploaded_books.data or []:
            file_path = os.path.join(UPLOAD_FOLDER, book["filename"])
            if os.path.exists(file_path):
                os.remove(file_path)
            else:
                remove_storage_file(book["filename"])
            remove_book_cover(book["id"])

        supabase.table("books").delete().eq("uploaded_by", user_id).execute()
        invalidate_catalog_cache("books_public")

    supabase.table("reviews").delete().eq("user_id", user_id).execute()
    supabase.table("download_history").delete().eq("user_id", user_id).execute()
    supabase.table("student_entries").delete().eq("user_id", user_id).execute()
    if not is_remote_table_missing(supabase, "user_shelves"):
        try:
            shelves = supabase.table("user_shelves").select("id").eq("user_id", user_id).execute().data or []
            for sh in shelves:
                supabase.table("shelf_books").delete().eq("shelf_id", sh["id"]).execute()
        except Exception as exc:
            if is_missing_table_error(exc):
                mark_remote_table_missing(supabase, "user_shelves")
    for tbl in (
        "book_requests",
        "user_book_states",
        "user_shelves",
        "creator_profiles",
        "creator_applications",
        "book_comments",
        "author_follows",
        "content_reports",
        "notifications",
        "reading_history",
        "reading_bookmarks",
        "reading_notes",
    ):
        if not is_remote_table_missing(supabase, tbl):
            try:
                supabase.table(tbl).delete().eq("user_id", user_id).execute()
            except Exception as exc:
                if is_missing_table_error(exc):
                    mark_remote_table_missing(supabase, tbl)
    supabase.table("users").delete().eq("id", user_id).execute()

    # Clean local SQLite fallback rows for this user & any uploaded books
    conn = None
    try:
        conn = _get_local_conn()
        with conn:
            for bid in uploaded_book_ids:
                for b_tbl in ("author_bios", "user_book_states", "book_comments", "shelf_books", "reading_history", "reading_bookmarks", "reading_notes", "book_extended_meta"):
                    try:
                        conn.execute(f"DELETE FROM {b_tbl} WHERE book_id = ?", (bid,))
                    except sqlite3.OperationalError:
                        pass
            conn.execute("DELETE FROM shelf_books WHERE shelf_id IN (SELECT id FROM user_shelves WHERE user_id = ?)", (user_id,))
            for u_tbl in (
                "book_requests",
                "user_book_states",
                "user_shelves",
                "creator_profiles",
                "creator_applications",
                "book_comments",
                "author_follows",
                "content_reports",
                "notifications",
                "reading_history",
                "reading_bookmarks",
                "reading_notes",
            ):
                try:
                    conn.execute(f"DELETE FROM {u_tbl} WHERE user_id = ?", (user_id,))
                except sqlite3.OperationalError:
                    pass
    finally:
        if conn:
            conn.close()

    lv_svc.invalidate_service_cache("creator_profiles")
    invalidate_user_cache(user_id)


@app.route("/settings/delete-account", methods=["POST"])
def delete_account():
    if not session.get("user_id"):
        flash("Please log in to delete your account.", "error")
        return redirect(url_for("home"))

    if session.get("is_admin"):
        flash("The Administrator account cannot be deleted.", "error")
        return redirect(url_for("settings_page"))

    password = request.form.get("delete_password", "").strip()
    confirm_delete = request.form.get("confirm_delete", "").strip().lower() in {"on", "true", "1", "yes"}

    user = get_user_by_id(session["user_id"])
    if not user or not check_password_hash(user["password_hash"], password):
        flash("Your password is required to delete your account.", "error")
        return redirect(url_for("settings_page", tab="delete-tab"))

    if not confirm_delete:
        flash("Please confirm that you want to permanently delete your account.", "error")
        return redirect(url_for("settings_page", tab="delete-tab"))

    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("settings_page", tab="delete-tab"))
    
    user_id = session["user_id"]
    
    try:
        delete_user_by_id(user_id)
        session.clear()
        flash("Your account and related data were permanently deleted.", "success")
    except Exception as e:
        flash(f"Error deleting account: {e}", "error")
    
    return redirect(url_for("home"))


@app.route("/submit-details", methods=["POST"])
def submit_details():
    if not session.get("logged_in") or session.get("is_admin"):
        flash("Only students or other users can submit details.", "error")
        return redirect(url_for("home"))

    name = request.form.get("name", "").strip()
    email = lv_otp.normalize_email(request.form.get("email", ""))
    date_of_birth = request.form.get("date_of_birth", "").strip()
    fathers_name = request.form.get("fathers_name", "").strip()
    mothers_name = request.form.get("mothers_name", "").strip()
    phone_code = request.form.get("phone_code", "").strip()
    phone1_raw = request.form.get("phone1", "").strip()
    phone1 = f"{phone_code} {phone1_raw}".strip() if (phone1_raw and phone_code and not phone1_raw.startswith("+")) else phone1_raw
    phone2 = request.form.get("phone2", "").strip()
    emergency_contact = request.form.get("emergency_contact", "").strip()
    address = request.form.get("address", "").strip()
    pincode = request.form.get("pincode", "").strip()
    institution_name = request.form.get("institution_name", "").strip()
    blood_group = request.form.get("blood_group", "").strip()
    nationality = request.form.get("nationality", "").strip() or "Global"
    aadhaar_number = request.form.get("aadhaar_number", "").strip()
    religion = request.form.get("religion", "").strip()
    parent_occupation = request.form.get("parent_occupation", "").strip()

    mandatory_fields = [name, email, phone1, address, institution_name]
    if not all(mandatory_fields):
        flash("Name, email, primary phone, institution, and address are required.", "error")
        return redirect(url_for("home", section="entry"))

    email_otp = request.form.get("email_otp", "").strip()
    ok_e, err_e = lv_otp.check_otp_challenge(
        LOCAL_DB_PATH, app.config["SECRET_KEY"], "visitor_pass", "email", email, email_otp, consume=False
    )
    if not ok_e:
        flash(err_e, "error")
        return redirect(url_for("home", section="entry"))

    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("home", section="entry"))

    student_no = str(random.randint(100000, 999999))

    try:
        avatar_file = request.files.get("avatar")
        if avatar_file and avatar_file.filename:
            ok_img, _img_path, err_img = _save_user_avatar(session["user_id"], avatar_file)
            if not ok_img:
                flash(err_img or "Could not save uploaded photo, continuing with pass.", "info")

        supabase.table("student_entries").insert({
            "user_id": session["user_id"],
            "name": name,
            "email": email,
            "date_of_birth": date_of_birth,
            "fathers_name": fathers_name,
            "mothers_name": mothers_name,
            "phone1": phone1,
            "phone2": phone2,
            "emergency_contact": emergency_contact,
            "address": address,
            "pincode": pincode,
            "institution_name": institution_name,
            "blood_group": blood_group,
            "nationality": nationality,
            "aadhaar_number": aadhaar_number,
            "religion": religion,
            "parent_occupation": parent_occupation,
            "student_no": student_no,
        }).execute()
        lv_otp.consume_otp_challenges(LOCAL_DB_PATH, [("visitor_pass", "email", email)])
        flash("Email verified! Your Digital Visitor Pass has been generated.", "success")
    except Exception as e:
        flash(f"Error saving details: {e}", "error")

    return redirect(url_for("home", section="entry"))


def _book_metadata_from_form():
    """Extract optional catalog metadata fields from upload/edit book forms."""
    meta = {}
    language = (request.form.get("language") or "English").strip() or "English"
    original_title = (request.form.get("original_title") or "").strip()
    book_type = (request.form.get("book_type") or "Book").strip() or "Book"
    publisher = (request.form.get("publisher") or "").strip()
    series_name = (request.form.get("series_name") or "").strip()
    volume_number = (request.form.get("volume_number") or "").strip()
    isbn = (request.form.get("isbn") or "").strip()
    tags = (request.form.get("tags") or "").strip()
    pub_year = request.form.get("publication_year", type=int)
    page_count = request.form.get("page_count", type=int)
    subcategory_id = request.form.get("subcategory_id", type=int) or None
    if request.form.get("has_allow_download_field") == "1":
        allow_download = request.form.get("allow_download") in {"on", "true", "1", "yes"}
    else:
        allow_download = request.form.get("allow_download", "on") in {"on", "true", "1", "yes"}
    is_editors_pick = request.form.get("is_editors_pick") in {"on", "true", "1", "yes"}
    is_award_winner = request.form.get("is_award_winner") in {"on", "true", "1", "yes"}

    meta["language"] = language
    meta["book_type"] = book_type
    meta["allow_download"] = allow_download
    if original_title:
        meta["original_title"] = original_title
    if publisher:
        meta["publisher"] = publisher
    if series_name:
        meta["series_name"] = series_name
    if volume_number:
        meta["volume_number"] = volume_number
    if isbn:
        meta["isbn"] = isbn
    if tags:
        meta["tags"] = tags
    if pub_year:
        meta["publication_year"] = pub_year
    if page_count:
        meta["page_count"] = page_count
    if subcategory_id:
        meta["subcategory_id"] = subcategory_id
    if session.get("is_admin"):
        meta["is_editors_pick"] = is_editors_pick
        meta["is_award_winner"] = is_award_winner
    return meta


def _write_book_with_fallback(action, payload, book_id=None):
    """Insert or update a book row, falling back to core columns if optional columns aren't migrated yet."""
    core_keys = {"title", "filename", "original_name", "author", "description", "category_id", "uploaded_by"}
    try:
        if action == "insert":
            return supabase.table("books").insert(payload).execute()
        return supabase.table("books").update(payload).eq("id", book_id).execute()
    except Exception as exc:
        msg = str(exc)
        if is_missing_table_or_col_error(exc) or "column" in msg.lower():
            fallback_payload = {k: v for k, v in payload.items() if k in core_keys}
            if action == "insert":
                return supabase.table("books").insert(fallback_payload).execute()
            return supabase.table("books").update(fallback_payload).eq("id", book_id).execute()
        raise
    finally:
        invalidate_catalog_cache("books_public")


def _handle_book_upload(creator_profile=None, redirect_endpoint="home"):
    """Shared book/publication upload pipeline for Admin and verified Independent Creators."""
    title = request.form.get("title", "").strip()
    author = request.form.get("author", "").strip()
    about_author = request.form.get("about_author", "").strip()
    description = request.form.get("description", "").strip()
    category_id = request.form.get("category_id", "", type=int) or None
    uploaded = request.files.get("file")

    if not uploaded or uploaded.filename == "":
        flash("Please choose a file to upload.", "error")
        return redirect(url_for(redirect_endpoint))

    original_name = uploaded.filename
    ext = os.path.splitext(original_name)[1].lower()
    if ext not in ALLOWED_BOOK_EXTENSIONS:
        flash(f"Unsupported file type '{ext}'. Allowed: {', '.join(sorted(ALLOWED_BOOK_EXTENSIONS))}.", "error")
        return redirect(url_for(redirect_endpoint))

    safe_name = secure_filename(original_name) or f"publication{ext}"
    filename = f"{uuid.uuid4().hex}_{safe_name}"

    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for(redirect_endpoint))

    raw_bytes = uploaded.read()
    if not raw_bytes:
        flash("Uploaded file is empty.", "error")
        return redirect(url_for(redirect_endpoint))

    storage_uploaded = False
    try:
        supabase.storage.from_(STORAGE_BUCKET).upload(
            filename,
            raw_bytes,
            {
                "content-type": uploaded.mimetype or mimetypes.guess_type(original_name)[0] or "application/octet-stream",
                "upsert": False,
            },
        )
        storage_uploaded = True

        if category_id:
            existing_category = supabase.table("categories").select("id").eq("id", category_id).execute()
            if not existing_category.data:
                category_id = None
        if not category_id:
            others = supabase.table("categories").select("id").limit(1).execute()
            category_id = others.data[0]["id"] if others.data else None

        meta = _book_metadata_from_form()
        fmt = detect_file_format(original_name)
        is_admin = bool(session.get("is_admin"))
        approval_status = "approved" if is_admin else "pending"
        default_author = creator_profile["pen_name"] if creator_profile else "Unknown Author"

        book_payload = {
            "title": title or os.path.splitext(original_name)[0],
            "filename": filename,
            "original_name": original_name,
            "author": author or default_author,
            "description": description or "No description available.",
            "category_id": category_id,
            "uploaded_by": session["user_id"],
            "file_format": fmt,
            "file_size": len(raw_bytes),
            "approval_status": approval_status,
            **meta,
        }
        if creator_profile and creator_profile.get("id"):
            book_payload["creator_id"] = creator_profile["id"]

        inserted = _write_book_with_fallback("insert", book_payload)
        new_book_id = inserted.data[0]["id"] if inserted.data else None

        if new_book_id:
            subs = lv_svc.get_subcategories(supabase, LOCAL_DB_PATH)
            sub_name = next((s["name"] for s in subs if s.get("id") == meta.get("subcategory_id")), "")
            lv_svc.save_book_extended_meta(
                LOCAL_DB_PATH,
                new_book_id,
                {**book_payload, "subcategory_name": sub_name},
            )
            cover_file = request.files.get("cover")
            if cover_file and cover_file.filename:
                try:
                    upload_book_cover(new_book_id, cover_file)
                except Exception as cover_err:
                    print(f"Warning: Book uploaded, but cover upload failed: {cover_err}")
            if about_author:
                save_author_bio(new_book_id, about_author)

        if is_admin:
            flash(f"'{book_payload['title']}' published successfully!", "success")
        else:
            flash(f"'{book_payload['title']}' submitted for moderator approval!", "success")
    except Exception as e:
        if storage_uploaded:
            remove_storage_file(filename)
        flash(f"Error uploading book to Supabase bucket '{STORAGE_BUCKET}': {e}", "error")

    return redirect(url_for(redirect_endpoint))


@app.route("/upload", methods=["POST"])
def upload_file():
    if not session.get("is_admin"):
        flash("Only administrators can upload here. Creators can publish from Creator Hub.", "error")
        return redirect(url_for("home"))
    return _handle_book_upload(creator_profile=None, redirect_endpoint="admin_dashboard")


@app.route("/book/<int:book_id>")
def book_details(book_id):
    user, login_redirect = _require_reader_login("Please log in to view book details.")
    if login_redirect:
        return login_redirect
    book = get_book_by_id(book_id)
    if not book:
        flash("Book not found.", "error")
        return redirect(url_for("home"))

    uid = session.get("user_id")
    if book.get("approval_status") not in ("approved", "", None) and not session.get("is_admin") and book.get("uploaded_by") != uid:
        flash("This publication is pending moderation review.", "info")
        return redirect(url_for("home"))

    all_books = get_books()
    author_name = (book.get("author") or "").strip().lower()
    author_books = [
        b for b in all_books
        if b.get("id") != book_id and (b.get("author") or "").strip().lower() == author_name and author_name
    ]
    related_books = [
        b for b in all_books
        if b.get("id") != book_id and (
            b.get("category_name") == book.get("category_name")
            or (b.get("language") or "English") == (book.get("language") or "English")
        )
    ][:8]
    followed_authors = lv_svc.get_followed_authors(supabase, LOCAL_DB_PATH, uid) if uid else set()
    follower_counts = lv_svc.get_author_follower_counts(supabase, LOCAL_DB_PATH)
    creator_profile = lv_svc.get_creator_by_id(supabase, LOCAL_DB_PATH, book["creator_id"]) if book.get("creator_id") else None

    return render_template(
        "book_details.html",
        book=book,
        author_books=author_books,
        related_books=related_books,
        reviews=get_book_reviews(book_id),
        comments=lv_svc.get_book_comments(supabase, LOCAL_DB_PATH, book_id),
        user_shelves=lv_svc.get_user_shelves(supabase, LOCAL_DB_PATH, uid) if uid else [],
        user_states=get_user_book_states(uid) if uid else {"bookmarks": [], "statuses": {}, "progress": {}},
        is_following_author=(book.get("author") or "") in followed_authors,
        author_follower_count=follower_counts.get(book.get("author") or "", 0),
        creator_profile=creator_profile,
        current_user=get_user_by_id(uid),
        logged_in=bool(uid),
    )


@app.route("/cover/<int:book_id>")
def book_cover(book_id):
    cover_path = get_cover_map().get(book_id)
    if not cover_path:
        return "Cover not found", 404
    signed = create_signed_storage_url(cover_path, expires_in=3600)
    if signed:
        return redirect(signed)
    try:
        data = download_storage_file(cover_path)
        mime = mimetypes.guess_type(cover_path)[0] or "image/png"
        resp = send_file(io.BytesIO(data), mimetype=mime)
        resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp
    except Exception:
        return "Cover not found", 404


def get_all_reviews():
    if not supabase:
        return []
    try:
        res = supabase.table("reviews").select("*, books(title), users(username, name)").order("created_at", desc=True).execute()
        reviews = []
        for r in res.data or []:
            book_info = r.get("books") or {}
            user_info = r.get("users") or {}
            item = {
                "id": r.get("id"),
                "book_id": r.get("book_id"),
                "book_title": book_info.get("title", "Unknown Book") if isinstance(book_info, dict) else "Unknown Book",
                "user_name": r.get("user_name") or (user_info.get("name") if isinstance(user_info, dict) else None) or (user_info.get("username") if isinstance(user_info, dict) else None) or "Anonymous",
                "rating": r.get("rating", 5),
                "comment": r.get("comment", ""),
                "created_at": r.get("created_at"),
            }
            reviews.append(item)
        return reviews
    except Exception as e:
        print(f"Error getting all reviews: {e}")
        return []


@app.route("/admin")
def admin_dashboard():
    if not session.get("is_admin"):
        flash("You need admin access to view the dashboard.", "error")
        return redirect(url_for("home"))

    all_books = get_books(include_unapproved=True)
    book_requests = get_book_requests()
    announcements = get_announcements(limit=20)
    subcategories = lv_svc.get_subcategories(supabase, LOCAL_DB_PATH)
    languages = lv_svc.get_languages(supabase, LOCAL_DB_PATH, active_only=False)
    creator_apps = lv_svc.get_creator_applications(supabase, LOCAL_DB_PATH)
    creator_profiles = lv_svc.get_creator_profiles(supabase, LOCAL_DB_PATH)
    content_reports = lv_svc.get_content_reports(supabase, LOCAL_DB_PATH)
    pending_books = [b for b in all_books if b.get("approval_status") == "pending"]
    recent_comments = lv_svc.get_recent_community_comments(supabase, LOCAL_DB_PATH, limit=40)

    lang_counts = {}
    for b in all_books:
        lg = (b.get("language") or "English").strip() or "English"
        lang_counts[lg] = lang_counts.get(lg, 0) + 1
    language_stats = sorted(lang_counts.items(), key=lambda x: -x[1])

    all_users = get_users()
    stats = {
        "total_users": len(all_users),
        "total_books": len(all_books),
        "total_categories": len(get_categories()),
        "total_creators": len(creator_profiles),
        "total_downloads": conn_total("downloads"),
        "total_reviews": conn_total("reviews"),
        "pending_requests": sum(1 for r in book_requests if r.get("status") == "pending"),
        "pending_creator_apps": sum(1 for a in creator_apps if a.get("status") == "pending"),
        "open_reports": sum(1 for r in content_reports if r.get("status") == "open"),
        "pending_books": len(pending_books),
    }

    needs_schema_migration = False
    if supabase:
        for check_tbl in ("subcategories", "creator_applications", "content_reports"):
            if is_remote_table_missing(supabase, check_tbl):
                needs_schema_migration = True
                break
            try:
                supabase.table(check_tbl).select("id").limit(1).execute()
            except Exception as exc:
                if is_missing_table_or_col_error(exc):
                    mark_remote_table_missing(supabase, check_tbl)
                    needs_schema_migration = True
                    break

    valid_tabs = {
        "inventory-tab", "upload-tab", "moderation-tab", "creators-tab",
        "categories-tab", "languages-tab", "requests-tab", "notices-tab",
        "users-tab", "students-tab", "reviews-tab",
    }
    active_tab = request.args.get("tab", "inventory-tab").strip()
    if active_tab not in valid_tabs:
        active_tab = "inventory-tab"

    return render_template(
        "admin.html",
        books=all_books,
        pending_books=pending_books,
        users=all_users,
        student_entries=get_student_entries(),
        current_user=get_user_by_id(session.get("user_id")),
        categories=get_categories(),
        subcategories=subcategories,
        languages=languages,
        language_stats=language_stats,
        creator_applications=creator_apps,
        creator_profiles=creator_profiles,
        content_reports=content_reports,
        recent_comments=recent_comments,
        stats=stats,
        recent_activity=get_recent_activity(),
        all_reviews=get_all_reviews(),
        book_requests=book_requests,
        announcements=announcements,
        needs_schema_migration=needs_schema_migration,
        active_tab=active_tab,
    )


@app.route("/delete-book/<int:book_id>", methods=["POST"])
def delete_book(book_id):
    if not session.get("is_admin"):
        flash("Only the admin can remove books.", "error")
        return redirect(url_for("home"))

    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("admin_dashboard"))

    try:
        book = supabase.table("books").select("*").eq("id", book_id).execute()
        if book.data:
            book_data = book.data[0]
            # Remove dependent rows first when foreign keys are not configured
            # with cascading deletes in Supabase.
            supabase.table("reviews").delete().eq("book_id", book_id).execute()
            supabase.table("download_history").delete().eq("book_id", book_id).execute()
            try:
                supabase.table("user_book_states").delete().eq("book_id", book_id).execute()
            except Exception:
                pass
            file_path = os.path.join(UPLOAD_FOLDER, book_data["filename"])
            if os.path.exists(file_path):
                os.remove(file_path)
            else:
                remove_storage_file(book_data.get("filename"))
            remove_book_cover(book_id)
            save_author_bio(book_id, "")
            
            supabase.table("books").delete().eq("id", book_id).execute()
            invalidate_catalog_cache("books_public")
            flash(f"{book_data['title']} was removed.", "success")
        else:
            flash("Book not found.", "error")
    except Exception as e:
        flash(f"Error deleting book: {e}", "error")

    return redirect(url_for("admin_dashboard"))


@app.route("/admin/delete-user/<int:user_id>", methods=["POST"])
def admin_delete_user(user_id):
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("admin_dashboard", tab="users-tab"))
    try:
        user = get_user_by_id(user_id)
        if not user:
            flash("User not found.", "error")
        elif is_admin_user(user):
            flash("Administrator accounts cannot be deleted.", "error")
        else:
            delete_user_by_id(user_id)
            flash(f"User '{user.get('username')}' was removed.", "success")
    except Exception as e:
        flash(f"Error deleting user: {e}", "error")
    return redirect(url_for("admin_dashboard", tab="users-tab"))


@app.route("/admin/delete-user-by-account", methods=["POST"])
def admin_delete_user_by_account():
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("admin_dashboard", tab="users-tab"))
    identifier = request.form.get("account", "").strip()
    if not identifier:
        flash("Please enter a username or email to remove.", "error")
        return redirect(url_for("admin_dashboard", tab="users-tab"))
    try:
        user = get_user_by_username(identifier)
        if not user:
            flash(f"No user found matching '{identifier}'.", "error")
        elif is_admin_user(user):
            flash("Administrator accounts cannot be deleted.", "error")
        else:
            delete_user_by_id(user["id"])
            flash(f"User '@{user.get('username')}' ({user.get('email')}) was permanently removed.", "success")
    except Exception as e:
        flash(f"Error removing user: {e}", "error")
    return redirect(url_for("admin_dashboard", tab="users-tab"))


@app.route("/admin/remove-other-users", methods=["POST"])
def admin_remove_other_users():
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("admin_dashboard", tab="users-tab"))
    try:
        users = get_users()
        removed_count = 0
        for user in users:
            if not is_admin_user(user):
                delete_user_by_id(user["id"])
                removed_count += 1
        if removed_count == 0:
            flash("No non-admin users found to remove.", "info")
        else:
            flash(f"Removed {removed_count} non-admin user(s). Only Admin remains.", "success")
    except Exception as e:
        flash(f"Error removing non-admin users: {e}", "error")
    return redirect(url_for("admin_dashboard", tab="users-tab"))


@app.route("/download/<int:book_id>")
def download_book(book_id):
    if not session.get("user_id"):
        flash("Please log in to download books.", "error")
        return redirect(url_for("home"))

    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("home"))

    try:
        book_data = get_book_by_id(book_id)
        if not book_data:
            flash("Book not found.", "error")
            return redirect(url_for("home"))
        if not book_data.get("allow_download", True) and not session.get("is_admin"):
            flash("The publisher has enabled online reading only for this title.", "info")
            return redirect(url_for("read_book", book_id=book_id))
        # Record download without blocking file delivery if history insert fails
        try:
            supabase.table("download_history").insert({
                "user_id": session["user_id"],
                "book_id": book_id,
            }).execute()
            invalidate_catalog_cache("books_public")
            invalidate_catalog_cache("recent_dl_7")
        except Exception as log_err:
            print(f"Warning: Could not record download history: {log_err}")

        download_name = book_data.get("original_name") or book_data["filename"]
        local_path = os.path.join(UPLOAD_FOLDER, book_data["filename"])
        if os.path.isfile(local_path):
            return send_from_directory(
                UPLOAD_FOLDER,
                book_data["filename"],
                as_attachment=True,
                download_name=download_name,
            )

        signed = create_signed_storage_url(book_data["filename"], expires_in=300, download_name=download_name)
        if signed:
            return redirect(signed)

        file_data = download_storage_file(book_data["filename"])
        return send_file(
            io.BytesIO(file_data),
            as_attachment=True,
            download_name=download_name,
            mimetype=mimetypes.guess_type(download_name)[0] or "application/octet-stream",
        )
    except Exception as e:
        flash(f"Error downloading book: {e}", "error")
        return redirect(url_for("home"))


@app.route("/my-downloads")
def my_downloads():
    if not session.get("user_id"):
        flash("Please log in to view your download history.", "error")
        return redirect(url_for("home"))

    return render_template(
        "my_downloads.html",
        downloads=get_download_history(user_id=session["user_id"]),
        current_user=get_user_by_id(session.get("user_id")),
        logged_in=True,
    )


@app.route("/preview/<int:book_id>")
def preview_book(book_id):
    if not session.get("user_id"):
        flash("Please log in to preview books.", "error")
        return redirect(url_for("home"))
    if not supabase:
        return "Database error", 500
    try:
        book = supabase.table("books").select("*").eq("id", book_id).execute()
        if not book.data:
            return "Book not found", 404
        book_data = book.data[0]
        local_path = os.path.join(UPLOAD_FOLDER, book_data["filename"])
        mime = mimetypes.guess_type(book_data.get("original_name") or book_data["filename"])[0] or "application/pdf"
        if os.path.isfile(local_path):
            return send_from_directory(UPLOAD_FOLDER, book_data["filename"], mimetype=mime)
        signed = create_signed_storage_url(book_data["filename"], expires_in=600)
        if signed:
            return redirect(signed)
        file_data = download_storage_file(book_data["filename"])
        return send_file(io.BytesIO(file_data), mimetype=mime)
    except Exception as e:
        return f"Preview error: {e}", 500


@app.route("/read/<int:book_id>")
def read_book(book_id):
    if not session.get("user_id"):
        flash("Please log in to open the Qelivra Reader.", "error")
        return redirect(url_for("home", section="auth"))
    book = get_book_by_id(book_id)
    if not book:
        abort(404)
    user = get_user_by_id(session.get("user_id"))
    user_states = get_user_book_states(user["id"]) if user else {"bookmarks": [], "statuses": {}, "progress": {}}
    prog = user_states.get("progress", {}).get(str(book_id), {"last_page": 1, "progress_pct": 0})
    lv_svc.record_reading_history(
        supabase,
        LOCAL_DB_PATH,
        user["id"],
        book_id,
        last_page=prog.get("last_page", 1),
        progress_pct=prog.get("progress_pct", 0),
    )
    bookmarks = lv_svc.get_reading_bookmarks(supabase, LOCAL_DB_PATH, user["id"], book_id)
    notes = lv_svc.get_reading_notes(supabase, LOCAL_DB_PATH, user["id"], book_id)
    return render_template(
        "reader.html",
        book=book,
        current_user=user,
        user_states=user_states,
        book_progress=prog,
        reader_bookmarks=bookmarks,
        reader_notes=notes,
    )


@app.route("/submit-review/<int:book_id>", methods=["POST"])
def submit_review(book_id):
    if not session.get("user_id"):
        flash("Please log in to submit a review.", "error")
        return redirect(url_for("home"))
    rating = int(request.form.get("rating", 5))
    comment = request.form.get("comment", "").strip()
    user = get_user_by_id(session["user_id"])
    if not user:
        flash("User error.", "error")
        return redirect(url_for("book_details", book_id=book_id))
    try:
        supabase.table("reviews").insert({
            "book_id": book_id,
            "user_id": session["user_id"],
            "rating": rating,
            "comment": comment
        }).execute()
        invalidate_catalog_cache("books_public")
        flash("Review submitted successfully!", "success")
    except Exception as e:
        flash(f"Error submitting review: {e}", "error")
    return redirect(url_for("book_details", book_id=book_id))


@app.route("/admin/edit-book/<int:book_id>", methods=["POST"])
def edit_book(book_id):
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    title = request.form.get("title", "").strip()
    author = request.form.get("author", "").strip()
    about_author = request.form.get("about_author", "").strip()
    category_id = request.form.get("category_id")
    description = request.form.get("description", "").strip()
    try:
        meta = _book_metadata_from_form()
        payload = {
            "title": title,
            "author": author,
            "description": description,
            **meta,
        }
        if category_id:
            payload["category_id"] = int(category_id)
        _write_book_with_fallback("update", payload, book_id=book_id)
        subs = lv_svc.get_subcategories(supabase, LOCAL_DB_PATH)
        sub_name = next((s["name"] for s in subs if s.get("id") == meta.get("subcategory_id")), "")
        existing_book = get_book_by_id(book_id) or {}
        lv_svc.save_book_extended_meta(
            LOCAL_DB_PATH,
            book_id,
            {
                **existing_book,
                **payload,
                "subcategory_name": sub_name,
            },
        )
        save_author_bio(book_id, about_author)
        cover_file = request.files.get("cover")
        if cover_file and cover_file.filename:
            upload_book_cover(book_id, cover_file)
        flash("Book updated successfully.", "success")
    except Exception as e:
        flash(f"Error updating book: {e}", "error")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/delete-review/<int:review_id>", methods=["POST"])
def admin_delete_review(review_id):
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    try:
        supabase.table("reviews").delete().eq("id", review_id).execute()
        invalidate_catalog_cache("books_public")
        flash("Review deleted successfully.", "success")
    except Exception as e:
        flash(f"Error deleting review: {e}", "error")
    return redirect(url_for("admin_dashboard"))


@app.route("/request-book", methods=["POST"])
def submit_book_request():
    if not session.get("user_id"):
        flash("Please log in to request a book.", "error")
        return redirect(url_for("home"))
    title = request.form.get("title", "").strip()
    author = request.form.get("author", "").strip()
    category_name = request.form.get("category_name", "").strip() or "Others"
    notes = request.form.get("notes", "").strip()
    if not title:
        flash("Please enter the requested book title.", "error")
        return redirect(url_for("home", section="requests"))

    payload = {
        "user_id": session["user_id"],
        "title": title,
        "author": author or None,
        "category_name": category_name,
        "notes": notes or None,
        "status": "pending",
    }
    saved_to_supabase = False
    if supabase:
        try:
            supabase.table("book_requests").insert(payload).execute()
            saved_to_supabase = True
        except Exception as e:
            if not is_missing_table_error(e):
                flash(f"Error submitting book request: {e}", "error")
                return redirect(url_for("home", section="requests"))
    if not saved_to_supabase:
        conn = _get_local_conn()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO book_requests (user_id, username, title, author, category_name, notes, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (session["user_id"], session.get("username", "Student"), title, author, category_name, notes, "pending", _utc_now_iso()),
                )
        finally:
            conn.close()
    flash(f"Request for '{title}' submitted! The Admin will review it soon.", "success")
    return redirect(url_for("home", section="requests"))


@app.route("/admin/request-status/<int:req_id>", methods=["POST"])
def admin_update_request_status(req_id):
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    action = request.form.get("status", "fulfilled").strip().lower()
    if action not in {"pending", "fulfilled", "dismissed", "delete"}:
        action = "fulfilled"
    handled_remote = False
    if supabase:
        try:
            if action == "delete":
                supabase.table("book_requests").delete().eq("id", req_id).execute()
            else:
                supabase.table("book_requests").update({"status": action}).eq("id", req_id).execute()
            handled_remote = True
        except Exception as e:
            if not is_missing_table_error(e):
                flash(f"Error updating request: {e}", "error")
                return redirect(url_for("admin_dashboard"))
    if not handled_remote:
        conn = _get_local_conn()
        try:
            with conn:
                if action == "delete":
                    conn.execute("DELETE FROM book_requests WHERE id = ?", (req_id,))
                else:
                    conn.execute("UPDATE book_requests SET status = ? WHERE id = ?", (action, req_id))
        finally:
            conn.close()
    flash("Book request updated.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/announcement", methods=["POST"])
def admin_create_announcement():
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    title = request.form.get("title", "").strip()
    message = request.form.get("message", "").strip()
    badge = request.form.get("badge", "Notice").strip() or "Notice"
    is_pinned = request.form.get("is_pinned") in {"on", "true", "1", "yes"}
    if not title or not message:
        flash("Title and message are required for an announcement.", "error")
        return redirect(url_for("admin_dashboard"))
    saved_remote = False
    if supabase:
        try:
            supabase.table("announcements").insert({
                "title": title,
                "message": message,
                "badge": badge,
                "is_pinned": is_pinned,
                "created_by": session.get("user_id"),
            }).execute()
            saved_remote = True
        except Exception as e:
            if not is_missing_table_error(e):
                flash(f"Error posting announcement: {e}", "error")
                return redirect(url_for("admin_dashboard"))
    if not saved_remote:
        conn = _get_local_conn()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO announcements (title, message, badge, is_pinned, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (title, message, badge, 1 if is_pinned else 0, session.get("user_id"), _utc_now_iso()),
                )
        finally:
            conn.close()
    invalidate_catalog_cache("announcements_5")
    invalidate_catalog_cache("announcements_10")
    flash("Library announcement posted!", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/announcement/delete/<int:ann_id>", methods=["POST"])
def admin_delete_announcement(ann_id):
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    handled_remote = False
    if supabase:
        try:
            supabase.table("announcements").delete().eq("id", ann_id).execute()
            handled_remote = True
        except Exception as e:
            if not is_missing_table_error(e):
                flash(f"Error deleting announcement: {e}", "error")
                return redirect(url_for("admin_dashboard"))
    if not handled_remote:
        conn = _get_local_conn()
        try:
            with conn:
                conn.execute("DELETE FROM announcements WHERE id = ?", (ann_id,))
        finally:
            conn.close()
    invalidate_catalog_cache("announcements_5")
    invalidate_catalog_cache("announcements_10")
    flash("Announcement removed.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/api/my-downloads")
def api_my_downloads():
    user_id = session.get("user_id")
    if not user_id:
        return jsonify({"error": "Not authenticated"}), 401
    return jsonify({"downloads": get_download_history(user_id=user_id)})


@app.route("/api/user-book-states", methods=["GET", "POST"])
def api_user_book_states():
    user_id = session.get("user_id")
    if not user_id:
        return jsonify({"error": "Not authenticated"}), 401

    if request.method == "GET":
        return jsonify(get_user_book_states(user_id))

    data = request.get_json(silent=True) or {}
    book_id = data.get("book_id")
    if not book_id:
        return jsonify({"error": "book_id required"}), 400
    book_id = int(book_id)

    current = get_user_book_states(user_id)
    is_fav = str(book_id) in current["bookmarks"]
    status = current["statuses"].get(str(book_id), "")
    existing_prog = current.get("progress", {}).get(str(book_id), {})
    last_page = int(existing_prog.get("last_page", 1))
    progress_pct = int(existing_prog.get("progress_pct", 0))

    if "is_favorite" in data:
        is_fav = bool(data["is_favorite"])
    if "reading_status" in data:
        candidate = str(data["reading_status"] or "").strip().lower()
        status = candidate if candidate in {"", "reading", "completed", "want"} else status
    if "last_page" in data:
        try:
            last_page = max(1, int(data["last_page"]))
        except (TypeError, ValueError):
            pass
    if "progress_pct" in data:
        try:
            progress_pct = max(0, min(100, int(data["progress_pct"])))
        except (TypeError, ValueError):
            pass

    saved_remote = False
    if supabase:
        try:
            existing = supabase.table("user_book_states").select("id").eq("user_id", user_id).eq("book_id", book_id).execute()
            full_payload = {
                "is_favorite": is_fav,
                "reading_status": status,
                "last_page": last_page,
                "progress_pct": progress_pct,
                "updated_at": _utc_now_iso(),
            }
            core_payload = {
                "is_favorite": is_fav,
                "reading_status": status,
                "updated_at": _utc_now_iso(),
            }
            if existing.data:
                try:
                    supabase.table("user_book_states").update(full_payload).eq("id", existing.data[0]["id"]).execute()
                except Exception:
                    supabase.table("user_book_states").update(core_payload).eq("id", existing.data[0]["id"]).execute()
            else:
                try:
                    supabase.table("user_book_states").insert({"user_id": user_id, "book_id": book_id, **full_payload}).execute()
                except Exception:
                    supabase.table("user_book_states").insert({"user_id": user_id, "book_id": book_id, **core_payload}).execute()
            saved_remote = True
        except Exception as e:
            if not is_missing_table_error(e):
                return jsonify({"error": str(e)}), 500

    if not saved_remote:
        conn = _get_local_conn()
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO user_book_states (user_id, book_id, is_favorite, reading_status, last_page, progress_pct, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id, book_id) DO UPDATE SET
                        is_favorite = excluded.is_favorite,
                        reading_status = excluded.reading_status,
                        last_page = excluded.last_page,
                        progress_pct = excluded.progress_pct,
                        updated_at = excluded.updated_at
                    """,
                    (user_id, book_id, 1 if is_fav else 0, status, last_page, progress_pct, _utc_now_iso()),
                )
        finally:
            conn.close()
    if "last_page" in data or "progress_pct" in data:
        lv_svc.record_reading_history(supabase, LOCAL_DB_PATH, user_id, book_id, last_page=last_page, progress_pct=progress_pct)
    return jsonify(get_user_book_states(user_id))


@app.route("/admin/add-category", methods=["POST"])
def add_category():
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    name = request.form.get("name", "").strip()
    if name:
        try:
            supabase.table("categories").insert({"name": name}).execute()
            invalidate_catalog_cache("categories")
            flash(f"Category '{name}' added successfully.", "success")
        except Exception as e:
            flash(f"Error adding category: {e}", "error")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/delete-category/<int:category_id>", methods=["POST"])
def delete_category(category_id):
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    try:
        supabase.table("categories").delete().eq("id", category_id).execute()
        invalidate_catalog_cache("categories")
        invalidate_catalog_cache("books_public")
        flash("Category deleted successfully.", "success")
    except Exception as e:
        flash(f"Error deleting category: {e}", "error")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/export/students")
def export_students():
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    import csv
    entries = get_student_entries()
    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(["ID", "Name", "Username", "Email", "Phone", "Institution", "Pass ID", "Role"])
    for e in entries:
        cw.writerow([
            e.get("id"),
            e.get("name"),
            e.get("username"),
            e.get("email"),
            e.get("phone"),
            e.get("institution"),
            e.get("student_id"),
            e.get("role"),
        ])
    return send_file(io.BytesIO(si.getvalue().encode("utf-8")), mimetype="text/csv", as_attachment=True, download_name="qelivra_passes.csv")


@app.route("/admin/export/downloads")
def export_downloads():
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    import csv
    history = get_download_history()
    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(["ID", "Book Title", "Author", "Category", "User", "Downloaded At"])
    for d in history:
        cw.writerow([
            d.get("id"),
            d.get("book_title"),
            d.get("author"),
            d.get("category_name"),
            d.get("username"),
            d.get("downloaded_at"),
        ])
    return send_file(io.BytesIO(si.getvalue().encode("utf-8")), mimetype="text/csv", as_attachment=True, download_name="download_history.csv")


@app.route("/admin/export/users")
def export_users():
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    import csv
    users = get_users()
    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(["ID", "Username", "Name", "Email", "Phone", "Role", "Is Admin", "Created At"])
    for u in users:
        cw.writerow([
            u.get("id"),
            u.get("username"),
            u.get("name"),
            u.get("email"),
            u.get("phone"),
            u.get("role"),
            u.get("is_admin"),
            u.get("created_at"),
        ])
    return send_file(
        io.BytesIO(si.getvalue().encode("utf-8")),
        mimetype="text/csv",
        as_attachment=True,
        download_name="user_details_export.csv",
    )


@app.route("/activity")
def recent_activity_page():
    if not session.get("user_id") and not session.get("logged_in") and not session.get("is_admin"):
        flash("Please log in to view activity.", "error")
        return redirect(url_for("home"))
    return render_template(
        "activity.html",
        recent_activity=get_recent_activity(limit=50),
    )


@app.route("/uploads/<path:filename>")
def served_file(filename):
    local_path = os.path.join(UPLOAD_FOLDER, filename)
    if os.path.isfile(local_path):
        return send_from_directory(UPLOAD_FOLDER, filename)
    try:
        file_data = download_storage_file(filename)
        return send_file(
            io.BytesIO(file_data),
            as_attachment=True,
            download_name=filename,
            mimetype=mimetypes.guess_type(filename)[0] or "application/octet-stream",
        )
    except Exception as e:
        return f"File not found: {e}", 404


@app.route("/manifest.json")
def serve_manifest():
    return send_from_directory(
        os.path.join(BASE_DIR, "static"),
        "manifest.json",
        mimetype="application/manifest+json",
        max_age=0,
    )


@app.route("/sw.js")
def serve_sw():
    response = send_from_directory(
        os.path.join(BASE_DIR, "static"),
        "sw.js",
        mimetype="application/javascript",
        max_age=0,
    )
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Service-Worker-Allowed"] = "/"
    return response


@app.route("/favicon.ico")
def serve_favicon():
    return send_from_directory(
        os.path.join(BASE_DIR, "static"),
        "icon-192.png",
        mimetype="image/png",
    )


def _load_book_bytes(book_data):
    """Fetch raw bytes for a book from local uploads or Supabase Storage."""
    local_path = os.path.join(UPLOAD_FOLDER, book_data["filename"])
    if os.path.isfile(local_path):
        with open(local_path, "rb") as fh:
            return fh.read()
    return download_storage_file(book_data["filename"])


def _require_reader_login(message="Please log in to access Qelivra."):
    uid = session.get("user_id")
    if not uid:
        flash(message, "error")
        return None, redirect(url_for("home", section="auth"))
    user = get_user_by_id(uid)
    if not user or user.get("is_suspended"):
        session.clear()
        flash("Please log in to continue.", "error")
        return None, redirect(url_for("home", section="auth"))
    return user, None


@app.route("/discover")
def discover_page():
    user, login_redirect = _require_reader_login("Please log in to discover the library catalog.")
    if login_redirect:
        return login_redirect
    q = request.args.get("q", "", type=str).strip()
    cat_param = request.args.get("category", "", type=str).strip()
    sub_param = request.args.get("subcategory", "", type=str).strip()
    lang_param = request.args.get("language", "", type=str).strip()
    type_param = request.args.get("type", "", type=str).strip()
    author_param = request.args.get("author", "", type=str).strip()
    year_param = request.args.get("year", type=int)
    min_rating = request.args.get("min_rating", type=float) or 0.0
    sort_param = request.args.get("sort", "recent", type=str).strip()
    featured = request.args.get("featured", "", type=str).strip()
    page = max(1, request.args.get("page", 1, type=int) or 1)
    per_page = 24

    all_books = get_books()
    filtered = []
    q_low = q.lower()
    for b in all_books:
        if q_low:
            haystack = " ".join(
                str(b.get(k) or "")
                for k in ("title", "original_title", "author", "category_name", "subcategory_name", "language", "isbn", "tags", "publisher", "series_name", "publication_year", "description")
            ).lower()
            if q_low not in haystack:
                continue
        if cat_param and cat_param.lower() not in (b.get("category_name") or "").lower() and str(b.get("category_id") or "") != cat_param:
            continue
        if sub_param and sub_param.lower() != (b.get("subcategory_name") or "").lower():
            continue
        if lang_param and lang_param.lower() != (b.get("language") or "English").lower():
            continue
        if type_param and type_param.lower() != (b.get("book_type") or "Book").lower():
            continue
        if author_param and author_param.lower() not in (b.get("author") or "").lower():
            continue
        if year_param and b.get("publication_year") != year_param:
            continue
        if min_rating and float(b.get("avg_rating") or 0) < min_rating:
            continue
        if featured == "editors" and not b.get("is_editors_pick"):
            continue
        if featured == "awards" and not b.get("is_award_winner"):
            continue
        filtered.append(b)

    if sort_param == "rating":
        filtered.sort(key=lambda b: (float(b.get("avg_rating") or 0), int(b.get("review_count") or 0)), reverse=True)
    elif sort_param == "downloads":
        filtered.sort(key=lambda b: (int(b.get("download_count") or 0), float(b.get("avg_rating") or 0)), reverse=True)
    elif sort_param == "title":
        filtered.sort(key=lambda b: (b.get("title") or "").lower())
    elif sort_param == "author":
        filtered.sort(key=lambda b: (b.get("author") or "").lower())
    else:
        filtered.sort(key=lambda b: (b.get("uploaded_at") or "", int(b.get("id") or 0)), reverse=True)

    total = len(filtered)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, total_pages)
    paged_books = filtered[(page - 1) * per_page : page * per_page]

    return render_template(
        "discover.html",
        current_user=user,
        logged_in=bool(user),
        books=paged_books,
        total_results=total,
        page=page,
        total_pages=total_pages,
        categories=get_categories(),
        subcategories=lv_svc.get_subcategories(supabase, LOCAL_DB_PATH),
        languages=lv_svc.get_languages(supabase, LOCAL_DB_PATH, active_only=True),
        filters={
            "q": q,
            "category": cat_param,
            "subcategory": sub_param,
            "language": lang_param,
            "type": type_param,
            "author": author_param,
            "year": year_param or "",
            "min_rating": min_rating or "",
            "sort": sort_param,
            "featured": featured,
        },
        user_states=get_user_book_states(user["id"]) if user else {"bookmarks": [], "statuses": {}, "progress": {}},
    )


@app.route("/api/search-suggest")
def api_search_suggest():
    if not session.get("user_id"):
        return jsonify({"error": "Authentication required", "login_url": url_for("home", section="auth"), "suggestions": []}), 401
    q = (request.args.get("q") or "").strip().lower()
    if len(q) < 1:
        return jsonify({"suggestions": []})
    books = get_books()
    suggestions = []
    seen = set()
    for b in books:
        title = b.get("title") or ""
        author = b.get("author") or ""
        isbn = b.get("isbn") or ""
        if q in title.lower() or q in (b.get("original_title") or "").lower() or q in author.lower() or (isbn and q in isbn.lower()) or q in (b.get("tags") or "").lower():
            key = ("book", b["id"])
            if key not in seen:
                seen.add(key)
                suggestions.append({
                    "kind": "book",
                    "label": title,
                    "sub": f"{author} • {b.get('language') or 'English'}",
                    "url": url_for("book_details", book_id=b["id"]),
                })
        if len(suggestions) >= 8:
            break
    return jsonify({"suggestions": suggestions})


@app.route("/categories")
@app.route("/categories/<slug>")
def categories_page(slug=None):
    user, login_redirect = _require_reader_login("Please log in to browse categories.")
    if login_redirect:
        return login_redirect
    if slug and slug.lower() in {"manga", "manga-and-comics", "comics"}:
        return redirect(url_for("manga_hub_page"))
    all_categories = get_categories()
    categories = [c for c in all_categories if "manga" not in (c.get("name") or "").lower()]
    subcategories = lv_svc.get_subcategories(supabase, LOCAL_DB_PATH)
    sub_by_cat_name = _build_subcategories_by_category_name(categories, subcategories)
    all_books = [b for b in get_books() if not _is_manga_book(b)]
    cat_counts = {}
    for b in all_books:
        cid = b.get("category_id")
        if cid:
            cat_counts[cid] = cat_counts.get(cid, 0) + 1

    selected_sub = (request.args.get("sub") or "").strip()
    selected_cat = None
    filtered_books = all_books
    if slug:
        slug_low = slug.lower()
        for c in categories:
            if slugify_text(c.get("name")) == slug_low:
                selected_cat = c
                break
        if selected_cat:
            filtered_books = [b for b in all_books if b.get("category_id") == selected_cat["id"]]
        else:
            filtered_books = [b for b in all_books if slug_low in slugify_text(b.get("category_name")) or slug_low in slugify_text(b.get("subcategory_name"))]

    if selected_sub:
        sub_low = selected_sub.lower()
        filtered_books = [b for b in filtered_books if (b.get("subcategory_name") or "").strip().lower() == sub_low]

    selected_subs = sub_by_cat_name.get((selected_cat.get("name") or "").strip().lower(), []) if selected_cat else []

    return render_template(
        "categories.html",
        current_user=user,
        logged_in=bool(user),
        categories=categories,
        cat_counts=cat_counts,
        sub_by_cat_name=sub_by_cat_name,
        selected_cat=selected_cat,
        selected_slug=slug,
        selected_sub=selected_sub,
        selected_subs=selected_subs,
        books=filtered_books,
        user_states=get_user_book_states(user["id"]) if user else {"bookmarks": [], "statuses": {}, "progress": {}},
    )


@app.route("/languages")
@app.route("/languages/<lang_ref>")
def languages_page(lang_ref=None):
    user, login_redirect = _require_reader_login("Please log in to browse world languages.")
    if login_redirect:
        return login_redirect
    languages = lv_svc.get_languages(supabase, LOCAL_DB_PATH, active_only=True)
    all_books = get_books()
    lang_counts = {}
    for b in all_books:
        lg = (b.get("language") or "English").strip() or "English"
        lang_counts[lg.lower()] = lang_counts.get(lg.lower(), 0) + 1

    selected_lang = None
    filtered_books = all_books
    if lang_ref:
        ref_low = lang_ref.strip().lower()
        for lg in languages:
            if lg["code"].lower() == ref_low or lg["name"].lower() == ref_low:
                selected_lang = lg
                break
        target_name = selected_lang["name"].lower() if selected_lang else ref_low
        filtered_books = [b for b in all_books if (b.get("language") or "English").strip().lower() == target_name]

    return render_template(
        "languages.html",
        current_user=user,
        logged_in=bool(user),
        languages=languages,
        lang_counts=lang_counts,
        selected_lang=selected_lang,
        selected_ref=lang_ref,
        books=filtered_books,
        user_states=get_user_book_states(user["id"]) if user else {"bookmarks": [], "statuses": {}, "progress": {}},
    )


def _is_manga_book(book):
    hay = f"{book.get('category_name','')} {book.get('subcategory_name','')} {book.get('book_type','')} {book.get('tags','')}".lower()
    return any(k in hay for k in ("manga", "manhwa", "manhua", "webtoon", "comic", "graphic novel"))


def _manga_tab_key(label):
    low = (label or "").strip().lower()
    for token in ("japanese manga", "korean manhwa", "chinese manhua", "webtoon", "graphic novel", "superhero comic", "original comic"):
        if token in low:
            if "manga" in low and "japanese" in low:
                return "manga"
            if "manhwa" in low:
                return "manhwa"
            if "manhua" in low:
                return "manhua"
            if "webtoon" in low:
                return "webtoon"
            if "graphic" in low:
                return "graphic"
            if "superhero" in low:
                return "superhero"
            if "original" in low:
                return "original comic"
    return low


@app.route("/manga")
def manga_hub_page():
    user, login_redirect = _require_reader_login("Please log in to access Manga & Graphic Novels.")
    if login_redirect:
        return login_redirect
    type_filter = (request.args.get("type") or "").strip().lower()
    categories = get_categories()
    subcategories = lv_svc.get_subcategories(supabase, LOCAL_DB_PATH)
    sub_by_cat_name = _build_subcategories_by_category_name(categories, subcategories)
    manga_sub_names = sub_by_cat_name.get("manga and comics", [])

    all_manga = [b for b in get_books() if _is_manga_book(b)]
    manga_tabs = [{"key": "", "label": "All", "count": len(all_manga)}]
    seen_keys = {""}
    for sub_name in manga_sub_names:
        key = _manga_tab_key(sub_name)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        cnt = sum(
            1 for b in all_manga
            if key in f"{b.get('category_name','')} {b.get('subcategory_name','')} {b.get('book_type','')} {b.get('tags','')}".lower()
        )
        manga_tabs.append({"key": key, "label": sub_name, "count": cnt})

    manga_books = []
    for b in all_manga:
        hay = f"{b.get('category_name','')} {b.get('subcategory_name','')} {b.get('book_type','')} {b.get('tags','')}".lower()
        if type_filter and type_filter not in hay:
            continue
        manga_books.append(b)
    return render_template(
        "manga.html",
        current_user=user,
        logged_in=bool(user),
        books=manga_books,
        manga_tabs=manga_tabs,
        type_filter=type_filter,
        user_states=get_user_book_states(user["id"]) if user else {"bookmarks": [], "statuses": {}, "progress": {}},
    )


@app.route("/authors")
def authors_page():
    user, login_redirect = _require_reader_login("Please log in to view creators and authors.")
    if login_redirect:
        return login_redirect
    all_books = get_books()
    authors = get_authors_directory(all_books)
    creators = lv_svc.get_creator_profiles(supabase, LOCAL_DB_PATH)
    follower_counts = lv_svc.get_author_follower_counts(supabase, LOCAL_DB_PATH)
    followed = lv_svc.get_followed_authors(supabase, LOCAL_DB_PATH, user["id"]) if user else set()
    return render_template(
        "authors.html",
        current_user=user,
        logged_in=bool(user),
        authors=authors,
        creators=creators,
        follower_counts=follower_counts,
        followed_authors=followed,
    )


@app.route("/creator/<int:creator_id>")
def creator_profile_page(creator_id):
    user, login_redirect = _require_reader_login("Please log in to view creator profiles.")
    if login_redirect:
        return login_redirect
    creator = lv_svc.get_creator_by_id(supabase, LOCAL_DB_PATH, creator_id)
    if not creator:
        abort(404)
    all_books = get_books()
    creator_books = [
        b for b in all_books
        if b.get("creator_id") == creator_id
        or (b.get("author") or "").strip().lower() == (creator.get("pen_name") or "").strip().lower()
    ]
    followed = lv_svc.get_followed_authors(supabase, LOCAL_DB_PATH, user["id"]) if user else set()
    follower_counts = lv_svc.get_author_follower_counts(supabase, LOCAL_DB_PATH)
    return render_template(
        "creator_profile.html",
        current_user=user,
        logged_in=bool(user),
        creator=creator,
        books=creator_books,
        is_following=creator["pen_name"] in followed,
        follower_count=follower_counts.get(creator["pen_name"], 0),
    )


@app.route("/creator-avatar/<int:creator_id>")
def creator_avatar(creator_id):
    creator = lv_svc.get_creator_by_id(supabase, LOCAL_DB_PATH, creator_id)
    path = creator.get("avatar_path") if creator else None
    if not path:
        abort(404)
    signed = create_signed_storage_url(path, expires_in=3600)
    if signed:
        return redirect(signed)
    try:
        data = download_storage_file(path)
        return send_file(io.BytesIO(data), mimetype=mimetypes.guess_type(path)[0] or "image/png")
    except Exception:
        abort(404)


@app.route("/creator-hub")
def creator_hub_page():
    uid = session.get("user_id")
    if not uid:
        flash("Please log in to access the Qelivra Creator Hub.", "error")
        return redirect(url_for("home", section="auth"))
    user = get_user_by_id(uid)
    creator = lv_svc.get_creator_by_user(supabase, LOCAL_DB_PATH, uid)
    apps = lv_svc.get_creator_applications(supabase, LOCAL_DB_PATH, user_id=uid)
    all_books = get_books(include_unapproved=True)
    my_books = [b for b in all_books if b.get("uploaded_by") == uid or (creator and b.get("creator_id") == creator.get("id"))]
    total_downloads = sum(int(b.get("download_count") or 0) for b in my_books)
    follower_counts = lv_svc.get_author_follower_counts(supabase, LOCAL_DB_PATH)
    followers = follower_counts.get(creator["pen_name"], 0) if creator else 0
    return render_template(
        "creator_hub.html",
        current_user=user,
        logged_in=True,
        creator=creator,
        applications=apps,
        my_books=my_books,
        total_downloads=total_downloads,
        followers=followers,
        categories=get_categories(),
        subcategories=lv_svc.get_subcategories(supabase, LOCAL_DB_PATH),
        languages=lv_svc.get_languages(supabase, LOCAL_DB_PATH, active_only=True),
    )


@app.route("/creator-hub/apply", methods=["POST"])
def creator_apply():
    uid = session.get("user_id")
    if not uid:
        return redirect(url_for("home", section="auth"))
    pen_name = request.form.get("pen_name", "").strip()
    creator_type = request.form.get("creator_type", "Independent Author").strip()
    languages = request.form.get("languages", "English").strip() or "English"
    portfolio_url = request.form.get("portfolio_url", "").strip()
    bio = request.form.get("bio", "").strip()
    rights_confirmed = request.form.get("rights_confirmed") in {"on", "true", "1", "yes"}
    if not pen_name or not bio or not rights_confirmed:
        flash("Pen name, bio, and content ownership confirmation are required.", "error")
        return redirect(url_for("creator_hub_page"))
    lv_svc.submit_creator_application(
        supabase, LOCAL_DB_PATH, uid, session.get("username", ""), pen_name, creator_type, languages, portfolio_url, bio, rights_confirmed
    )
    flash("Creator application submitted! Our moderation team will review it shortly.", "success")
    return redirect(url_for("creator_hub_page"))


@app.route("/creator-hub/profile", methods=["POST"])
def creator_update_profile():
    uid = session.get("user_id")
    if not uid or not (session.get("is_creator") or session.get("is_admin") or lv_svc.get_creator_by_user(supabase, LOCAL_DB_PATH, uid)):
        flash("Creator access required.", "error")
        return redirect(url_for("creator_hub_page"))
    pen_name = request.form.get("pen_name", "").strip()
    bio = request.form.get("bio", "").strip()
    languages = request.form.get("languages", "English").strip() or "English"
    website_url = request.form.get("website_url", "").strip()
    social_links = request.form.get("social_links", "").strip()
    if not pen_name:
        flash("Pen name is required.", "error")
        return redirect(url_for("creator_hub_page"))

    avatar_path = None
    avatar_file = request.files.get("avatar")
    if avatar_file and avatar_file.filename and supabase:
        ext = os.path.splitext(secure_filename(avatar_file.filename))[1].lower()
        if ext in COVER_EXTENSIONS:
            raw = avatar_file.read()
            if raw:
                obj = f"avatars/creator_{uid}_{uuid.uuid4().hex[:8]}{ext}"
                try:
                    supabase.storage.from_(STORAGE_BUCKET).upload(obj, raw, {"content-type": avatar_file.mimetype or "image/png", "upsert": "true"})
                    avatar_path = obj
                except Exception as exc:
                    print(f"Warning: Avatar upload failed: {exc}")

    lv_svc.upsert_creator_profile(
        supabase, LOCAL_DB_PATH, uid, session.get("username", ""), pen_name, bio, languages, website_url, social_links, avatar_path=avatar_path
    )
    flash("Creator profile updated.", "success")
    return redirect(url_for("creator_hub_page"))


@app.route("/creator-hub/publish", methods=["POST"])
def creator_publish():
    uid = session.get("user_id")
    if not uid:
        return redirect(url_for("home", section="auth"))
    creator = lv_svc.get_creator_by_user(supabase, LOCAL_DB_PATH, uid)
    if not (session.get("is_admin") or session.get("is_creator") or creator):
        flash("Your creator application must be approved before publishing.", "error")
        return redirect(url_for("creator_hub_page"))
    if request.form.get("rights_confirmed") not in {"on", "true", "1", "yes"}:
        flash("You must confirm that you own or have permission to distribute this publication.", "error")
        return redirect(url_for("creator_hub_page"))
    return _handle_book_upload(creator_profile=creator, redirect_endpoint="creator_hub_page")


@app.route("/creator-hub/delete/<int:book_id>", methods=["POST"])
def creator_delete_book(book_id):
    uid = session.get("user_id")
    if not uid:
        return redirect(url_for("home"))
    book = get_book_by_id(book_id)
    if not book or (book.get("uploaded_by") != uid and not session.get("is_admin")):
        flash("Unauthorized.", "error")
        return redirect(url_for("creator_hub_page"))
    try:
        supabase.table("reviews").delete().eq("book_id", book_id).execute()
        supabase.table("download_history").delete().eq("book_id", book_id).execute()
        remove_storage_file(book.get("filename"))
        remove_book_cover(book_id)
        supabase.table("books").delete().eq("id", book_id).execute()
        invalidate_catalog_cache("books_public")
        flash("Publication removed.", "success")
    except Exception as exc:
        flash(f"Could not delete publication: {exc}", "error")
    return redirect(url_for("creator_hub_page"))


@app.route("/my-library")
def my_library_page():
    uid = session.get("user_id")
    if not uid:
        flash("Please log in to view My Library.", "error")
        return redirect(url_for("home", section="auth"))
    user = get_user_by_id(uid)
    all_books = get_books()
    book_by_id = {b["id"]: b for b in all_books}
    states = get_user_book_states(uid)
    bookmarks_set = {int(bid) for bid in states.get("bookmarks", []) if str(bid).isdigit()}
    statuses = states.get("statuses", {})

    favorites = [b for b in all_books if b["id"] in bookmarks_set]
    reading = [b for b in all_books if statuses.get(str(b["id"])) == "reading"]
    want_to_read = [b for b in all_books if statuses.get(str(b["id"])) == "want"]
    completed = [b for b in all_books if statuses.get(str(b["id"])) == "completed"]
    downloads = get_download_history(user_id=uid)
    history_rows = lv_svc.get_reading_history(supabase, LOCAL_DB_PATH, uid, limit=30)
    reading_history = []
    for h in history_rows:
        b = book_by_id.get(h["book_id"])
        if b:
            reading_history.append({**b, "last_page": h.get("last_page", 1), "progress_pct": h.get("progress_pct", 0), "last_opened_at": h.get("last_opened_at", "")})
    shelves = lv_svc.get_user_shelves(supabase, LOCAL_DB_PATH, uid)
    for sh in shelves:
        sh["books"] = [book_by_id[bid] for bid in sh.get("book_ids", []) if bid in book_by_id]

    stats = {
        "favorites": len(favorites),
        "reading": len(reading),
        "want": len(want_to_read),
        "completed": len(completed),
        "downloads": len(downloads),
        "shelves": len(shelves),
    }
    return render_template(
        "my_library.html",
        current_user=user,
        logged_in=True,
        active_tab=request.args.get("tab", "favorites"),
        favorites=favorites,
        reading=reading,
        want_to_read=want_to_read,
        completed=completed,
        downloads=downloads,
        reading_history=reading_history,
        shelves=shelves,
        all_books=all_books,
        stats=stats,
        user_states=states,
    )


@app.route("/shelves/create", methods=["POST"])
def create_shelf():
    uid = session.get("user_id")
    if not uid:
        return redirect(url_for("home", section="auth"))
    name = request.form.get("name", "").strip()
    description = request.form.get("description", "").strip()
    is_public = request.form.get("is_public") in {"on", "true", "1", "yes"}
    if not name:
        flash("Shelf name is required.", "error")
        return redirect(url_for("my_library_page", tab="shelves"))
    lv_svc.create_user_shelf(supabase, LOCAL_DB_PATH, uid, name, description, is_public)
    flash(f"Shelf '{name}' created!", "success")
    return redirect(url_for("my_library_page", tab="shelves"))


@app.route("/shelves/<int:shelf_id>/add", methods=["POST"])
def add_to_shelf(shelf_id):
    uid = session.get("user_id")
    if not uid:
        return redirect(url_for("home", section="auth"))
    book_id = request.form.get("book_id", type=int)
    if book_id:
        lv_svc.add_book_to_shelf(supabase, LOCAL_DB_PATH, uid, shelf_id, book_id)
        flash("Added book to shelf.", "success")
    return redirect(request.referrer or url_for("my_library_page", tab="shelves"))


@app.route("/shelves/<int:shelf_id>/remove", methods=["POST"])
def remove_from_shelf(shelf_id):
    uid = session.get("user_id")
    if not uid:
        return redirect(url_for("home"))
    book_id = request.form.get("book_id", type=int)
    if book_id:
        lv_svc.remove_book_from_shelf(supabase, LOCAL_DB_PATH, uid, shelf_id, book_id)
        flash("Removed book from shelf.", "success")
    return redirect(url_for("my_library_page", tab="shelves"))


@app.route("/shelves/<int:shelf_id>/delete", methods=["POST"])
def delete_shelf(shelf_id):
    uid = session.get("user_id")
    if not uid:
        return redirect(url_for("home"))
    lv_svc.delete_user_shelf(supabase, LOCAL_DB_PATH, uid, shelf_id)
    flash("Shelf deleted.", "success")
    return redirect(url_for("my_library_page", tab="shelves"))


@app.route("/community")
def community_page():
    user, login_redirect = _require_reader_login("Please log in to join the reading community.")
    if login_redirect:
        return login_redirect
    all_books = get_books()
    book_by_id = {b["id"]: b for b in all_books}
    public_lists = lv_svc.get_public_reading_lists(supabase, LOCAL_DB_PATH, limit=12)
    for lst in public_lists:
        lst["books"] = [book_by_id[bid] for bid in lst.get("book_ids", []) if bid in book_by_id]
    recent_comments = lv_svc.get_recent_community_comments(supabase, LOCAL_DB_PATH, limit=25)
    recent_reviews = get_all_reviews()[:15]
    recommendations = compute_recommendations(all_books, limit=8)
    return render_template(
        "community.html",
        current_user=user,
        logged_in=bool(user),
        public_lists=public_lists,
        recent_comments=recent_comments,
        recent_reviews=recent_reviews,
        recommendations=recommendations,
        announcements=get_announcements(limit=5),
    )


@app.route("/book/<int:book_id>/comment", methods=["POST"])
def post_book_comment(book_id):
    uid = session.get("user_id")
    if not uid:
        flash("Please log in to post a comment.", "error")
        return redirect(url_for("book_details", book_id=book_id))
    content = request.form.get("content", "").strip()
    if not content:
        flash("Comment cannot be empty.", "error")
        return redirect(url_for("book_details", book_id=book_id))
    user = get_user_by_id(uid)
    lv_svc.add_book_comment(supabase, LOCAL_DB_PATH, book_id, uid, (user.get("name") or user.get("username")) if user else "Reader", content)
    flash("Discussion comment posted!", "success")
    return redirect(url_for("book_details", book_id=book_id))


@app.route("/book/<int:book_id>/report", methods=["POST"])
def report_book_content(book_id):
    uid = session.get("user_id")
    if not uid:
        flash("Please log in to submit a report.", "error")
        return redirect(url_for("book_details", book_id=book_id))
    reason = request.form.get("reason", "").strip()
    details = request.form.get("details", "").strip()
    if not reason:
        flash("Please specify a reason.", "error")
        return redirect(url_for("book_details", book_id=book_id))
    lv_svc.submit_content_report(supabase, LOCAL_DB_PATH, uid, session.get("username", "Reader"), "book", book_id, reason, details)
    flash("Thank you. Your report has been sent to the Qelivra moderation team.", "success")
    return redirect(url_for("book_details", book_id=book_id))


@app.route("/author/follow", methods=["POST"])
def follow_author():
    uid = session.get("user_id")
    if not uid:
        flash("Please log in to follow authors.", "error")
        return redirect(request.referrer or url_for("authors_page"))
    author_name = request.form.get("author_name", "").strip()
    creator_id = request.form.get("creator_id", type=int)
    following = lv_svc.toggle_author_follow(supabase, LOCAL_DB_PATH, uid, author_name, creator_id=creator_id)
    flash(f"{'Now following' if following else 'Unfollowed'} {author_name}.", "success")
    return redirect(request.referrer or url_for("authors_page"))


@app.route("/api/book/<int:book_id>/epub-chapters")
def api_epub_chapters(book_id):
    if not session.get("user_id"):
        return jsonify({"error": "Not authenticated"}), 401
    book = get_book_by_id(book_id)
    if not book or book.get("file_format") != "epub":
        return jsonify({"error": "EPUB not available"}), 404
    try:
        raw = _load_book_bytes(book)
        chapters = extract_epub_chapters(raw)
        return jsonify({"chapters": chapters})
    except Exception as exc:
        return jsonify({"error": f"Could not parse EPUB: {exc}"}), 500


@app.route("/api/book/<int:book_id>/comic-pages")
def api_comic_pages(book_id):
    if not session.get("user_id"):
        return jsonify({"error": "Not authenticated"}), 401
    book = get_book_by_id(book_id)
    if not book or book.get("file_format") not in {"cbz", "image"}:
        return jsonify({"error": "Comic pages not available"}), 404
    try:
        raw = _load_book_bytes(book)
        pages = list_comic_pages(raw, book.get("original_name") or book["filename"])
        return jsonify({"count": len(pages), "pages": [url_for("api_comic_page_image", book_id=book_id, page_idx=i) for i in range(len(pages))]})
    except Exception as exc:
        return jsonify({"error": f"Could not read comic archive: {exc}"}), 500


@app.route("/api/book/<int:book_id>/comic-page/<int:page_idx>")
def api_comic_page_image(book_id, page_idx):
    if not session.get("user_id"):
        abort(401)
    book = get_book_by_id(book_id)
    if not book or book.get("file_format") not in {"cbz", "image"}:
        abort(404)
    try:
        raw = _load_book_bytes(book)
        img_bytes, name = read_comic_page_bytes(raw, book.get("original_name") or book["filename"], page_idx)
        mime = mimetypes.guess_type(name)[0] or "image/png"
        resp = send_file(io.BytesIO(img_bytes), mimetype=mime)
        resp.headers["Cache-Control"] = "private, max-age=1800"
        return resp
    except Exception:
        abort(404)


@app.route("/api/book/<int:book_id>/bookmarks", methods=["GET", "POST", "DELETE"])
def api_book_bookmarks(book_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"error": "Not authenticated"}), 401
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        page = max(1, int(data.get("page_number") or 1))
        label = str(data.get("label") or "").strip()[:80]
        lv_svc.add_reading_bookmark(supabase, LOCAL_DB_PATH, uid, book_id, page, label)
    elif request.method == "DELETE":
        data = request.get_json(silent=True) or {}
        bm_id = data.get("id")
        if bm_id:
            lv_svc.delete_reading_bookmark(supabase, LOCAL_DB_PATH, uid, bm_id)
    return jsonify({"bookmarks": lv_svc.get_reading_bookmarks(supabase, LOCAL_DB_PATH, uid, book_id)})


@app.route("/api/book/<int:book_id>/notes", methods=["GET", "POST", "DELETE"])
def api_book_notes(book_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"error": "Not authenticated"}), 401
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        page = max(1, int(data.get("page_number") or 1))
        note_text = str(data.get("note_text") or "").strip()
        if note_text:
            lv_svc.add_reading_note(supabase, LOCAL_DB_PATH, uid, book_id, page, note_text[:1000])
    elif request.method == "DELETE":
        data = request.get_json(silent=True) or {}
        note_id = data.get("id")
        if note_id:
            lv_svc.delete_reading_note(supabase, LOCAL_DB_PATH, uid, note_id)
    return jsonify({"notes": lv_svc.get_reading_notes(supabase, LOCAL_DB_PATH, uid, book_id)})


@app.route("/api/notifications")
def api_notifications():
    uid = session.get("user_id")
    if not uid:
        return jsonify({"notifications": []})
    return jsonify({"notifications": lv_svc.get_user_notifications(supabase, LOCAL_DB_PATH, uid)})


@app.route("/api/notifications/read", methods=["POST"])
def api_notifications_read():
    uid = session.get("user_id")
    if uid:
        lv_svc.mark_notifications_read(supabase, LOCAL_DB_PATH, uid)
    return jsonify({"ok": True})


@app.route("/api/ui-language", methods=["POST"])
def api_ui_language():
    data = request.get_json(silent=True) or {}
    code = str(data.get("code") or request.form.get("code") or "en").strip().lower()
    valid = {l["code"] for l in UI_LANGUAGES}
    if code not in valid:
        code = "en"
    session["ui_lang"] = code
    uid = session.get("user_id")
    if uid and supabase:
        try:
            supabase.table("users").update({"preferred_ui_lang": code}).eq("id", uid).execute()
            invalidate_user_cache(uid)
        except Exception:
            pass
    if request.is_json:
        return jsonify({"ui_lang": code})
    return redirect(request.referrer or url_for("home"))


@app.route("/admin/book-approval/<int:book_id>", methods=["POST"])
def admin_book_approval(book_id):
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    status = request.form.get("status", "approved").strip().lower()
    if status not in {"approved", "rejected", "pending"}:
        status = "approved"
    book = get_book_by_id(book_id)
    if book:
        try:
            _write_book_with_fallback("update", {"approval_status": status}, book_id=book_id)
        except Exception:
            pass
        lv_svc.save_book_extended_meta(LOCAL_DB_PATH, book_id, {**book, "approval_status": status})
        invalidate_catalog_cache("books_public")
        if book.get("uploaded_by"):
            lv_svc.create_notification(
                supabase,
                LOCAL_DB_PATH,
                book["uploaded_by"],
                f"Publication {status.title()}",
                f"'{book['title']}' has been {status} by Qelivra moderation.",
                link=url_for("book_details", book_id=book_id) if status == "approved" else "/creator-hub",
            )
        flash(f"Publication '{book['title']}' marked as {status}.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/book-feature/<int:book_id>", methods=["POST"])
def admin_book_feature(book_id):
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    field = request.form.get("field", "is_editors_pick")
    if field not in {"is_editors_pick", "is_award_winner"}:
        field = "is_editors_pick"
    book = get_book_by_id(book_id)
    if book:
        new_val = not bool(book.get(field))
        try:
            _write_book_with_fallback("update", {field: new_val}, book_id=book_id)
        except Exception:
            pass
        lv_svc.save_book_extended_meta(LOCAL_DB_PATH, book_id, {**book, field: new_val})
        invalidate_catalog_cache("books_public")
        flash("Book highlight updated.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/creator-application/<int:app_id>", methods=["POST"])
def admin_review_creator(app_id):
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    action = request.form.get("action", "approve").strip().lower()
    lv_svc.review_creator_application(supabase, LOCAL_DB_PATH, app_id, action, session.get("user_id"))
    invalidate_user_cache()
    flash(f"Creator application {action}d.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/subcategory/add", methods=["POST"])
def admin_add_subcategory():
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    cat_id = request.form.get("category_id", type=int)
    name = request.form.get("name", "").strip()
    if cat_id and name:
        lv_svc.create_subcategory(supabase, LOCAL_DB_PATH, cat_id, name)
        flash(f"Subcategory '{name}' added.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/subcategory/delete/<int:sub_id>", methods=["POST"])
def admin_delete_subcategory(sub_id):
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    lv_svc.delete_subcategory(supabase, LOCAL_DB_PATH, sub_id)
    flash("Subcategory removed.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/language/add", methods=["POST"])
def admin_add_language():
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    code = request.form.get("code", "").strip()
    name = request.form.get("name", "").strip()
    native_name = request.form.get("native_name", "").strip()
    is_rtl = request.form.get("is_rtl") in {"on", "true", "1", "yes"}
    if code and name:
        lv_svc.add_language(supabase, LOCAL_DB_PATH, code, name, native_name or name, is_rtl=is_rtl)
        flash(f"Language '{name}' added.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/language/toggle/<int:lang_id>", methods=["POST"])
def admin_toggle_language(lang_id):
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    lv_svc.toggle_language(supabase, LOCAL_DB_PATH, lang_id)
    flash("Language status updated.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/report/<int:report_id>", methods=["POST"])
def admin_handle_report(report_id):
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    status = request.form.get("status", "resolved").strip().lower()
    if status not in {"resolved", "dismissed", "delete"}:
        status = "resolved"
    lv_svc.update_report_status(supabase, LOCAL_DB_PATH, report_id, status)
    flash("Report updated.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/comment/delete/<int:comment_id>", methods=["POST"])
def admin_delete_comment(comment_id):
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    lv_svc.delete_book_comment(supabase, LOCAL_DB_PATH, comment_id)
    flash("Comment removed.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/user-control/<int:user_id>", methods=["POST"])
def admin_user_control(user_id):
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    action = request.form.get("action", "")
    user = get_user_by_id(user_id)
    if not user or is_admin_user(user):
        flash("Cannot modify this user.", "error")
        return redirect(url_for("admin_dashboard", tab="users-tab"))
    try:
        if action == "toggle_suspend":
            supabase.table("users").update({"is_suspended": not bool(user.get("is_suspended"))}).eq("id", user_id).execute()
            invalidate_user_cache(user_id)
            flash(f"Updated suspension status for @{user.get('username')}.", "success")
        elif action == "toggle_creator":
            new_state = not bool(user.get("is_creator"))
            supabase.table("users").update({"is_creator": new_state}).eq("id", user_id).execute()
            invalidate_user_cache(user_id)
            if new_state:
                lv_svc.upsert_creator_profile(supabase, LOCAL_DB_PATH, user_id, user.get("username", ""), user.get("name") or user.get("username") or "Creator")
            flash(f"Updated creator permission for @{user.get('username')}.", "success")
    except Exception as exc:
        flash(f"Could not update user (ensure SQL migration was run): {exc}", "error")
    return redirect(url_for("admin_dashboard", tab="users-tab"))


@app.route("/privacy")
def privacy_page():
    return render_template("legal.html", doc_type="privacy")


@app.route("/terms")
def terms_page():
    return render_template("legal.html", doc_type="terms")


@app.route("/copyright")
def copyright_page():
    return render_template("legal.html", doc_type="copyright")


@app.route("/robots.txt")
def robots_txt():
    sitemap_url = url_for("sitemap_xml", _external=True)
    body = f"User-agent: *\nAllow: /\nDisallow: /admin\nDisallow: /api/\nSitemap: {sitemap_url}\n"
    return app.response_class(body, mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap_xml():
    urls = [
        url_for("home", _external=True),
        url_for("privacy_page", _external=True),
        url_for("terms_page", _external=True),
        url_for("copyright_page", _external=True),
    ]
    for b in get_books():
        urls.append(url_for("book_details", book_id=b["id"], _external=True))
    xml_items = "".join(f"<url><loc>{u}</loc></url>" for u in urls)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{xml_items}</urlset>'
    return app.response_class(xml, mimetype="application/xml")


@app.errorhandler(404)
def not_found_error(err):
    return render_template("error.html", code=404, title="Page Not Found", message="The page or book you requested could not be found in Qelivra."), 404


@app.errorhandler(500)
def server_error(err):
    return render_template("error.html", code=500, title="Server Error", message="Something unexpected happened on our side. Please try again in a moment."), 500


@app.route("/health")
def health_check():
    if not supabase:
        return {
            "status": "error",
            "supabase_connected": False,
            "error": _supabase_init_error or "Supabase client not initialized.",
        }, 503
    try:
        supabase.table("users").select("id").limit(1).execute()
        return {"status": "ok", "supabase_connected": True}, 200
    except Exception as e:
        return {"status": "error", "supabase_connected": False, "error": str(e)}, 503


if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", 2111))
    app.run(debug=False, host="0.0.0.0", port=port)
