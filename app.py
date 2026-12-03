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

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, send_file, send_from_directory, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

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
    SECRET_KEY=os.environ.get("FLASK_SECRET_KEY", "litverse-secret-2026"),
    UPLOAD_FOLDER=UPLOAD_FOLDER,
    MAX_CONTENT_LENGTH=50 * 1024 * 1024,
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=IS_PRODUCTION,
    WTF_CSRF_ENABLED=True,
)

SITE_NAME = "LitVerse"
_rate_buckets = defaultdict(deque)
_rate_lock = Lock()
_meta_lock = Lock()
_meta_cache = {
    "covers": {"ts": 0.0, "data": None},
    "bios": {"ts": 0.0, "data": None},
}
META_CACHE_TTL = 30.0


def invalidate_meta_cache(kind=None):
    with _meta_lock:
        if kind in ("covers", "bios"):
            _meta_cache[kind]["ts"] = 0.0
            _meta_cache[kind]["data"] = None
        else:
            for k in _meta_cache:
                _meta_cache[k]["ts"] = 0.0
                _meta_cache[k]["data"] = None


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
    return {
        "csrf_token": get_csrf_token,
        "site_name": SITE_NAME,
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
    """Ensure default categories exist in Supabase."""
    global _db_initialized
    if _db_initialized or not supabase:
        return
    
    default_categories = ["Story Books", "Lesson Books", "Mathematics Books", "Others"]
    try:
        # Check and insert missing categories
        existing = supabase.table("categories").select("name").execute()
        existing_names = {row["name"] for row in existing.data}
        
        for cat_name in default_categories:
            if cat_name not in existing_names:
                supabase.table("categories").insert({"name": cat_name}).execute()
        
        # Ensure admin user exists
        admin_username = (os.environ.get("ADMIN_USERNAME") or "admin").strip()
        admin_email = (os.environ.get("ADMIN_EMAIL") or "admin@litverse.local").strip()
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
    try:
        response = supabase.table("users").select("*").eq("id", user_id).execute()
        return response.data[0] if response.data else None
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
        if cached["data"] is not None and (now - cached["ts"]) < META_CACHE_TTL:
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
        _meta_cache["covers"] = {"ts": now, "data": dict(cover_map)}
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
        if cached["data"] is not None and (now - cached["ts"]) < META_CACHE_TTL:
            return dict(cached["data"])

    result = {}
    if supabase:
        try:
            raw = download_storage_file(AUTHOR_META_PATH)
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, dict):
                result = {str(k): str(v) for k, v in data.items() if v}
                with _meta_lock:
                    _meta_cache["bios"] = {"ts": now, "data": dict(result)}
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
    if supabase:
        try:
            res = supabase.table("announcements").select("*").order("is_pinned", desc=True).order("created_at", desc=True).limit(limit).execute()
            return res.data or []
        except Exception as e:
            if not is_missing_table_error(e):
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


def get_book_requests(user_id=None):
    if supabase:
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
            if not is_missing_table_error(e):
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
    if supabase:
        try:
            try:
                res = supabase.table("user_book_states").select("book_id, is_favorite, reading_status, last_page, progress_pct").eq("user_id", user_id).execute()
            except Exception:
                res = supabase.table("user_book_states").select("book_id, is_favorite, reading_status").eq("user_id", user_id).execute()
            rows = res.data or []
        except Exception as e:
            if not is_missing_table_error(e):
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
    try:
        response = supabase.table("categories").select("*").order("name").execute()
        return response.data or []
    except Exception as e:
        print(f"Error getting categories: {e}")
        return []


def get_books(search=None, category_id=None):
    if not supabase:
        return []
    try:
        query = supabase.table("books").select("*, users(username), categories(name)")
        
        if search:
            search_lower = search.strip().lower()
            query = query.or_(f"title.ilike.%{search_lower}%,author.ilike.%{search_lower}%")
        
        if category_id:
            query = query.eq("category_id", category_id)
        
        response = query.order("uploaded_at", desc=True).order("id", desc=True).execute()
        
        # Transform response to match expected format
        books = []
        rev_data = {}
        dl_data = {}
        try:
            rev_res = supabase.table("reviews").select("book_id, rating").execute()
            for r in (rev_res.data or []):
                bid = r["book_id"]
                if bid not in rev_data:
                    rev_data[bid] = []
                rev_data[bid].append(r["rating"])
        except Exception:
            pass

        try:
            dl_res = supabase.table("download_history").select("book_id").execute()
            for d in (dl_res.data or []):
                bid = d["book_id"]
                dl_data[bid] = dl_data.get(bid, 0) + 1
        except Exception:
            pass

        cover_map = get_cover_map()
        author_bios = get_author_bios()
        for book in response.data or []:
            book_item = dict(book)
            book_item["uploader"] = book.get("users", {}).get("username", "Unknown") if isinstance(book.get("users"), dict) else "Unknown"
            book_item["category_name"] = book.get("categories", {}).get("name", "Others") if isinstance(book.get("categories"), dict) else "Others"
            ratings = rev_data.get(book["id"], [])
            book_item["review_count"] = len(ratings)
            book_item["avg_rating"] = round(sum(ratings) / len(ratings), 1) if ratings else 0.0
            book_item["download_count"] = dl_data.get(book["id"], 0)
            book_item["has_cover"] = book["id"] in cover_map
            book_item["about_author"] = author_bios.get(str(book["id"]), "")
            books.append(book_item)
        
        return books
    except Exception as e:
        print(f"Error getting books: {e}")
        return []


def get_book_by_id(book_id):
    if not supabase:
        return None
    try:
        response = supabase.table("books").select("*, users(username), categories(name)").eq("id", book_id).execute()
        if not response.data:
            return None
        book = response.data[0]
        book["uploader"] = book.get("users", {}).get("username", "Unknown") if isinstance(book.get("users"), dict) else "Unknown"
        book["category_name"] = book.get("categories", {}).get("name", "Others") if isinstance(book.get("categories"), dict) else "Others"
        book["has_cover"] = book_id in get_cover_map()
        book["about_author"] = get_author_bios().get(str(book_id), "")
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
    
    activity = []
    
    try:
        # Recent users
        users = supabase.table("users").select("name, created_at").order("created_at", desc=True).limit(limit).execute()
        for user in users.data or []:
            activity.append({
                "kind": "user",
                "label": f"New user: {user['name']}",
                "created_at": user.get("created_at"),
            })
        
        # Recent books
        books = supabase.table("books").select("title, uploaded_at").order("uploaded_at", desc=True).limit(limit).execute()
        for book in books.data or []:
            activity.append({
                "kind": "book",
                "label": f"New book: {book['title']}",
                "created_at": book.get("uploaded_at"),
            })
        
        # Recent downloads
        downloads = supabase.table("download_history").select("*, books(title)").order("downloaded_at", desc=True).limit(limit).execute()
        for dl in downloads.data or []:
            activity.append({
                "kind": "download",
                "label": f"Downloaded: {dl.get('books', {}).get('title', 'Unknown')}",
                "created_at": dl.get("downloaded_at"),
            })
        
        # Recent reviews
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


def get_student_entries():
    if not supabase:
        return []
    try:
        response = supabase.table("student_entries").select("*, users(username, phone, role)").order("id", desc=True).execute()
        
        entries = []
        for entry in response.data or []:
            user_data = entry.get("users", {}) if isinstance(entry.get("users"), dict) else {}
            entry_item = {
                "id": entry.get("id"),
                "name": entry.get("name"),
                "username": user_data.get("username", "Unknown"),
                "email": entry.get("email"),
                "phone": entry.get("phone1") or user_data.get("phone", ""),
                "institution": entry.get("institution_name"),
                "student_id": entry.get("student_no"),
                "role": user_data.get("role", "student"),
            }
            entries.append(entry_item)
        
        return entries
    except Exception as e:
        print(f"Error getting student entries: {e}")
        return []


@app.route("/")
def home():
    if not supabase:
        flash(
            _supabase_init_error
            or "Supabase credentials are missing. Add SUPABASE_URL and SUPABASE_KEY in environment variables.",
            "error",
        )
    user = get_user_by_id(session.get("user_id"))
    if user and user.get("is_admin"):
        return redirect(url_for("admin_dashboard"))

    section = request.args.get("section", "", type=str).strip()
    search_term = request.args.get("q", "", type=str).strip()
    selected_category_id = request.args.get("category_id", "", type=int) or None
    selected_language = request.args.get("language", "", type=str).strip()
    page = max(1, request.args.get("page", 1, type=int) or 1)
    per_page = 24
    books = get_books(search=search_term, category_id=selected_category_id)
    if selected_language:
        books = [b for b in books if (b.get("language") or "English").strip().lower() == selected_language.lower()]
    available_languages = sorted({(b.get("language") or "English").strip() for b in books if (b.get("language") or "English").strip()})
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

    default_section = section or ("books" if user else "landing")
    categories = get_categories()
    announcements = get_announcements(limit=5)
    my_requests = get_book_requests(user_id=user["id"]) if user else []
    user_downloads = get_download_history(user_id=user["id"]) if user else []
    user_states = get_user_book_states(user["id"]) if user else {"bookmarks": [], "statuses": {}, "progress": {}}
    high_rated_books = sorted(
        books,
        key=lambda b: (float(b.get("avg_rating") or 0), int(b.get("review_count") or 0), int(b.get("download_count") or 0)),
        reverse=True,
    )
    authors_directory = get_authors_directory(books)
    library_stats = {
        "total_books": len(books),
        "total_categories": len(categories),
        "total_downloads": sum(b.get("download_count", 0) for b in books),
        "total_reviews": sum(b.get("review_count", 0) for b in books),
    }

    return render_template(
        "index.html",
        current_user=user,
        logged_in=bool(user),
        owner_logged=bool(user and user.get("is_admin")),
        books=books,
        high_rated_books=high_rated_books,
        user_downloads=user_downloads,
        authors_directory=authors_directory,
        downloaded_book_ids=downloaded_book_ids,
        student_entry=student_entry,
        categories=categories,
        selected_category_id=selected_category_id,
        selected_language=selected_language,
        available_languages=available_languages,
        page=page,
        total_pages=total_pages,
        search_term=search_term,
        recent_activity=get_recent_activity(),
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
    return URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="litverse-password-reset")


def send_password_reset_email(to_email, username, reset_url):
    smtp_host = (os.environ.get("SMTP_HOST") or "").strip()
    if not smtp_host or not to_email:
        return False
    smtp_port = int(os.environ.get("SMTP_PORT", 587))
    smtp_user = (os.environ.get("SMTP_USER") or "").strip()
    smtp_pass = (os.environ.get("SMTP_PASS") or "").strip()
    smtp_from = (os.environ.get("SMTP_FROM") or smtp_user or "no-reply@litverse.local").strip()

    msg = EmailMessage()
    msg["Subject"] = "LitVerse Password Reset"
    msg["From"] = smtp_from
    msg["To"] = to_email
    msg.set_content(
        f"Hello {username},\n\n"
        "A password reset was requested for your LitVerse account.\n"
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
            "Self-service email reset is not configured yet. Please contact your LitVerse administrator to reset your password.",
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

    session.clear()
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    role = get_user_role(user)
    session["role"] = role
    session["logged_in"] = True
    session["is_admin"] = bool(user.get("is_admin"))
    flash("Login successful.", "success")
    if user.get("is_admin"):
        return redirect(url_for("admin_dashboard"))
    return redirect(url_for("home"))


@app.route("/register", methods=["POST"])
def register():
    if is_rate_limited(f"register:{get_client_ip()}", limit=10, window_seconds=300):
        flash("Too many signup attempts. Please wait a few minutes and try again.", "error")
        return redirect(url_for("home", section="auth"))

    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip()
    username = request.form.get("username", "").strip()
    phone = request.form.get("phone", "").strip()
    role = request.form.get("role", "student").strip().lower()
    password = request.form.get("password", "").strip()

    if not all([name, email, username, password]):
        flash("Please fill in all required fields.", "error")
        return redirect(url_for("home"))

    if role not in {"student", "other"}:
        role = "student"

    if get_user_by_username(username):
        flash("This username is already taken.", "error")
        return redirect(url_for("home"))

    if not supabase:
        flash("Database error. Please try again later.", "error")
        return redirect(url_for("home"))
    
    try:
        supabase.table("users").insert({
            "name": name,
            "email": email,
            "username": username,
            "password_hash": generate_password_hash(password),
            "role": role,
            "phone": phone or None,
        }).execute()
    except Exception as e:
        if "duplicate" in str(e).lower():
            flash("A user with that email already exists.", "error")
        else:
            flash(f"Registration error: {e}", "error")
        return redirect(url_for("home"))

    user = get_user_by_username(username)
    session.clear()
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    session["role"] = get_user_role(user)
    session["logged_in"] = True
    session["is_admin"] = bool(user.get("is_admin"))
    flash("Registration successful! You can now download books.", "success")
    return redirect(url_for("home"))


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("home"))


@app.route("/settings")
def settings_page():
    if not session.get("user_id"):
        flash("Please log in to access your settings.", "error")
        return redirect(url_for("home"))

    return render_template(
        "settings.html",
        current_user=get_user_by_id(session.get("user_id")),
        logged_in=True,
        owner_logged=bool(session.get("is_admin")),
    )


@app.route("/settings/update-profile", methods=["POST"])
def update_profile():
    if not session.get("user_id"):
        flash("Please log in to update your profile.", "error")
        return redirect(url_for("home"))

    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip()
    phone = request.form.get("phone", "").strip()

    if not name or not email:
        flash("Name and email are required.", "error")
        return redirect(url_for("settings_page"))

    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("settings_page"))

    try:
        supabase.table("users").update({
            "name": name,
            "email": email,
            "phone": phone or None,
        }).eq("id", session["user_id"]).execute()
        flash("Profile updated successfully.", "success")
    except Exception as e:
        flash(f"Error updating profile: {e}", "error")

    return redirect(url_for("settings_page"))


@app.route("/settings/change-password", methods=["POST"])
def change_password():
    if not session.get("user_id"):
        flash("Please log in to change your password.", "error")
        return redirect(url_for("home"))

    current_password = request.form.get("current_password", "").strip()
    new_password = request.form.get("new_password", "").strip()
    confirm_password = request.form.get("confirm_password", "").strip()

    if not current_password or not new_password or not confirm_password:
        flash("Please fill in all password fields.", "error")
        return redirect(url_for("settings_page"))

    if new_password != confirm_password:
        flash("New password and confirmation password do not match.", "error")
        return redirect(url_for("settings_page"))

    if len(new_password) < 6:
        flash("New password must be at least 6 characters long.", "error")
        return redirect(url_for("settings_page"))

    user = get_user_by_id(session["user_id"])
    if not user or not check_password_hash(user["password_hash"], current_password):
        flash("Your current password is incorrect.", "error")
        return redirect(url_for("settings_page"))

    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("settings_page"))
    
    try:
        supabase.table("users").update({
            "password_hash": generate_password_hash(new_password)
        }).eq("id", session["user_id"]).execute()
        flash("Your password was changed successfully.", "success")
    except Exception as e:
        flash(f"Error changing password: {e}", "error")
    
    return redirect(url_for("settings_page"))


def is_admin_user(user):
    """Return True if the user record represents an administrator account."""
    if not user:
        return False
    return bool(user.get("is_admin")) or str(user.get("username", "")).strip().lower() == "admin"


def delete_user_by_id(user_id):
    """Permanently delete a user and all dependent records/files from Supabase."""
    uploaded_books = supabase.table("books").select("id, filename").eq("uploaded_by", user_id).execute()
    uploaded_book_ids = [book["id"] for book in uploaded_books.data or []]

    if uploaded_book_ids:
        for book_id in uploaded_book_ids:
            supabase.table("reviews").delete().eq("book_id", book_id).execute()
            supabase.table("download_history").delete().eq("book_id", book_id).execute()

        for book in uploaded_books.data or []:
            file_path = os.path.join(UPLOAD_FOLDER, book["filename"])
            if os.path.exists(file_path):
                os.remove(file_path)
            else:
                remove_storage_file(book["filename"])
            remove_book_cover(book["id"])

        supabase.table("books").delete().eq("uploaded_by", user_id).execute()

    supabase.table("reviews").delete().eq("user_id", user_id).execute()
    supabase.table("download_history").delete().eq("user_id", user_id).execute()
    supabase.table("student_entries").delete().eq("user_id", user_id).execute()
    for tbl in ("book_requests", "user_book_states"):
        try:
            supabase.table(tbl).delete().eq("user_id", user_id).execute()
        except Exception:
            pass
    supabase.table("users").delete().eq("id", user_id).execute()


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
        return redirect(url_for("settings_page"))

    if not confirm_delete:
        flash("Please confirm that you want to permanently delete your account.", "error")
        return redirect(url_for("settings_page"))

    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("settings_page"))
    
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
    email = request.form.get("email", "").strip()
    date_of_birth = request.form.get("date_of_birth", "").strip()
    fathers_name = request.form.get("fathers_name", "").strip()
    mothers_name = request.form.get("mothers_name", "").strip()
    phone1 = request.form.get("phone1", "").strip()
    phone2 = request.form.get("phone2", "").strip()
    emergency_contact = request.form.get("emergency_contact", "").strip()
    address = request.form.get("address", "").strip()
    pincode = request.form.get("pincode", "").strip()
    institution_name = request.form.get("institution_name", "").strip()
    blood_group = request.form.get("blood_group", "").strip()
    nationality = request.form.get("nationality", "").strip()
    aadhaar_number = request.form.get("aadhaar_number", "").strip()
    religion = request.form.get("religion", "").strip()
    parent_occupation = request.form.get("parent_occupation", "").strip()

    mandatory_fields = [name, email, phone1, address, institution_name]
    if not all(mandatory_fields):
        flash("Name, email, primary phone, institution, and address are required.", "error")
        return redirect(url_for("home"))

    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("home"))

    student_no = str(random.randint(100000, 999999))

    try:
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
        flash("Your details were saved successfully.", "success")
    except Exception as e:
        flash(f"Error saving details: {e}", "error")
    
    return redirect(url_for("home"))


def _book_metadata_from_form():
    """Extract optional catalog metadata fields from upload/edit book forms."""
    meta = {}
    language = (request.form.get("language") or "English").strip() or "English"
    isbn = (request.form.get("isbn") or "").strip()
    tags = (request.form.get("tags") or "").strip()
    pub_year = request.form.get("publication_year", type=int)
    page_count = request.form.get("page_count", type=int)
    meta["language"] = language
    if isbn:
        meta["isbn"] = isbn
    if tags:
        meta["tags"] = tags
    if pub_year:
        meta["publication_year"] = pub_year
    if page_count:
        meta["page_count"] = page_count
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
        if "PGRST204" in msg or "42703" in msg or "column" in msg.lower():
            fallback_payload = {k: v for k, v in payload.items() if k in core_keys}
            if action == "insert":
                return supabase.table("books").insert(fallback_payload).execute()
            return supabase.table("books").update(fallback_payload).eq("id", book_id).execute()
        raise


@app.route("/upload", methods=["POST"])
def upload_file():
    if not session.get("is_admin"):
        flash("Only the admin can upload books.", "error")
        return redirect(url_for("home"))

    title = request.form.get("title", "").strip()
    author = request.form.get("author", "").strip()
    about_author = request.form.get("about_author", "").strip()
    description = request.form.get("description", "").strip()
    category_id = request.form.get("category_id", "", type=int) or None
    uploaded = request.files.get("file")
    
    if not uploaded or uploaded.filename == "":
        flash("Please choose a file to upload.", "error")
        return redirect(url_for("home"))

    original_name = uploaded.filename
    safe_name = secure_filename(original_name)
    if not safe_name:
        flash("Invalid file name.", "error")
        return redirect(url_for("home"))

    filename = f"{uuid.uuid4().hex}_{safe_name}"

    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("home"))

    storage_uploaded = False
    try:
        supabase.storage.from_(STORAGE_BUCKET).upload(
            filename,
            uploaded.read(),
            {
                "content-type": uploaded.mimetype or "application/octet-stream",
                "upsert": False,
            },
        )
        storage_uploaded = True

        # Verify category exists, default to Others if not
        if category_id:
            existing_category = supabase.table("categories").select("id").eq("id", category_id).execute()
            if not existing_category.data:
                others = supabase.table("categories").select("id").eq("name", "Others").execute()
                category_id = others.data[0]["id"] if others.data else None
        else:
            others = supabase.table("categories").select("id").eq("name", "Others").execute()
            category_id = others.data[0]["id"] if others.data else None

        book_payload = {
            "title": title or os.path.splitext(original_name)[0],
            "filename": filename,
            "original_name": original_name,
            "author": author or "Unknown Author",
            "description": description or "No description available.",
            "category_id": category_id,
            "uploaded_by": session["user_id"],
            **_book_metadata_from_form(),
        }
        inserted = _write_book_with_fallback("insert", book_payload)

        cover_file = request.files.get("cover")
        if cover_file and cover_file.filename and inserted.data:
            try:
                upload_book_cover(inserted.data[0]["id"], cover_file)
            except Exception as cover_err:
                print(f"Warning: Book uploaded, but cover upload failed: {cover_err}")
        if about_author and inserted.data:
            save_author_bio(inserted.data[0]["id"], about_author)
        
        flash(f"{title or original_name} uploaded successfully!", "success")
    except Exception as e:
        if storage_uploaded:
            remove_storage_file(filename)
        flash(f"Error uploading book to Supabase bucket '{STORAGE_BUCKET}': {e}", "error")
    
    return redirect(url_for("home"))


@app.route("/book/<int:book_id>")
def book_details(book_id):
    book = get_book_by_id(book_id)
    if not book:
        flash("Book not found.", "error")
        return redirect(url_for("home"))

    author_name = (book.get("author") or "").strip().lower()
    author_books = [
        b for b in get_books()
        if b.get("id") != book_id and (b.get("author") or "").strip().lower() == author_name and author_name
    ]

    return render_template(
        "book_details.html",
        book=book,
        author_books=author_books,
        reviews=get_book_reviews(book_id),
        current_user=get_user_by_id(session.get("user_id")),
        logged_in=bool(session.get("user_id")),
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

    book_requests = get_book_requests()
    announcements = get_announcements(limit=20)

    stats = {
        "total_users": len(get_users()),
        "total_books": len(get_books()),
        "total_categories": len(get_categories()),
        "total_downloads": conn_total("downloads"),
        "total_reviews": conn_total("reviews"),
        "pending_requests": sum(1 for r in book_requests if r.get("status") == "pending"),
    }

    return render_template(
        "admin.html",
        books=get_books(),
        users=get_users(),
        student_entries=get_student_entries(),
        current_user=get_user_by_id(session.get("user_id")),
        categories=get_categories(),
        stats=stats,
        recent_activity=get_recent_activity(),
        all_reviews=get_all_reviews(),
        book_requests=book_requests,
        announcements=announcements,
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
        return redirect(url_for("admin_dashboard"))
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
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/remove-other-users", methods=["POST"])
def admin_remove_other_users():
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("admin_dashboard"))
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
    return redirect(url_for("admin_dashboard"))


@app.route("/download/<int:book_id>")
def download_book(book_id):
    if not session.get("user_id"):
        flash("Please log in to download books.", "error")
        return redirect(url_for("home"))

    if not supabase:
        flash("Database error.", "error")
        return redirect(url_for("home"))

    try:
        book = supabase.table("books").select("*").eq("id", book_id).execute()
        if not book.data:
            flash("Book not found.", "error")
            return redirect(url_for("home"))
        
        book_data = book.data[0]
        # Record download without blocking file delivery if history insert fails
        try:
            supabase.table("download_history").insert({
                "user_id": session["user_id"],
                "book_id": book_id,
            }).execute()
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
        flash("Please log in to open the LitVerse Reader.", "error")
        return redirect(url_for("home", section="auth"))
    book = get_book_by_id(book_id)
    if not book:
        abort(404)
    user = get_user_by_id(session.get("user_id"))
    user_states = get_user_book_states(user["id"]) if user else {"bookmarks": [], "statuses": {}, "progress": {}}
    return render_template(
        "reader.html",
        book=book,
        current_user=user,
        user_states=user_states,
        book_progress=user_states.get("progress", {}).get(str(book_id), {"last_page": 1, "progress_pct": 0}),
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
        payload = {
            "title": title,
            "author": author,
            "description": description,
            **_book_metadata_from_form(),
        }
        if category_id:
            payload["category_id"] = int(category_id)
        _write_book_with_fallback("update", payload, book_id=book_id)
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
    cw.writerow(["ID", "Name", "Student No", "Branch", "Year", "Phone1", "Phone2", "Emergency", "Address", "Pincode", "Created At"])
    for e in entries:
        cw.writerow([e.get("id"), e.get("name"), e.get("student_no"), e.get("branch"), e.get("year"), e.get("phone1"), e.get("phone2"), e.get("emergency_contact"), e.get("address"), e.get("pincode"), e.get("created_at")])
    return send_file(io.BytesIO(si.getvalue().encode("utf-8")), mimetype="text/csv", as_attachment=True, download_name="student_visitors.csv")


@app.route("/admin/export/downloads")
def export_downloads():
    if not session.get("is_admin"):
        flash("Unauthorized", "error")
        return redirect(url_for("home"))
    import csv
    history = get_download_history()
    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(["ID", "Book Title", "User", "Downloaded At"])
    for d in history:
        cw.writerow([d.get("id"), d.get("book_title"), d.get("user_name"), d.get("downloaded_at")])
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
    return render_template("error.html", code=404, title="Page Not Found", message="The page or book you requested could not be found in LitVerse."), 404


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