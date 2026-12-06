import io
import os
import re
import tempfile
import unittest
import zipfile

from werkzeug.security import generate_password_hash

os.environ.setdefault("FLASK_SECRET_KEY", "test-secret-key-for-qelivra-suite")

import app as qelivra_app
from qelivra_store import extract_epub_chapters, list_comic_pages, read_comic_page_bytes


class _FakeResponse:
    def __init__(self, data=None, count=None):
        self.data = data if data is not None else []
        self.count = count if count is not None else len(self.data)


class _FakeQuery:
    def __init__(self, db, table_name):
        self.db = db
        self.table_name = table_name
        self.op = "select"
        self.payload = None
        self.filters = []

    def select(self, *args, **kwargs):
        self.op = "select"
        return self

    def insert(self, payload):
        self.op = "insert"
        self.payload = payload
        return self

    def update(self, payload):
        self.op = "update"
        self.payload = payload
        return self

    def delete(self):
        self.op = "delete"
        return self

    def eq(self, col, val):
        self.filters.append(("eq", col, val))
        return self

    def ilike(self, col, val):
        self.filters.append(("ilike", col, val))
        return self

    def gte(self, col, val):
        self.filters.append(("gte", col, val))
        return self

    def or_(self, expr):
        return self

    def order(self, *args, **kwargs):
        return self

    def limit(self, n):
        return self

    def _matches(self, row):
        for kind, col, val in self.filters:
            rv = row.get(col)
            if kind == "eq" and rv != val:
                return False
            if kind == "ilike" and str(rv or "").lower() != str(val or "").lower():
                return False
            if kind == "gte" and str(rv or "") < str(val or ""):
                return False
        return True

    def execute(self):
        rows = self.db.setdefault(self.table_name, [])
        if self.op == "select":
            matched = [dict(r) for r in rows if self._matches(r)]
            return _FakeResponse(matched)
        if self.op == "insert":
            item = dict(self.payload)
            item.setdefault("id", len(rows) + 1)
            item.setdefault("created_at", "2026-12-03T00:00:00Z")
            item.setdefault("uploaded_at", "2026-12-03T00:00:00Z")
            rows.append(item)
            return _FakeResponse([dict(item)])
        if self.op == "update":
            updated = []
            for r in rows:
                if self._matches(r):
                    r.update(self.payload)
                    updated.append(dict(r))
            return _FakeResponse(updated)
        if self.op == "delete":
            kept = []
            deleted = []
            for r in rows:
                if self._matches(r):
                    deleted.append(dict(r))
                else:
                    kept.append(r)
            self.db[self.table_name] = kept
            return _FakeResponse(deleted)
        return _FakeResponse([])


class _FakeStorageBucket:
    def __init__(self, files):
        self.files = files

    def list(self, path=""):
        return []

    def upload(self, path, data, opts=None):
        self.files[path] = data
        return {"path": path}

    def download(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def remove(self, paths):
        for p in paths:
            self.files.pop(p, None)
        return paths

    def create_signed_url(self, path, expires_in, options=None):
        return {}


class _FakeStorage:
    def __init__(self):
        self.files = {}

    def from_(self, bucket_name):
        return _FakeStorageBucket(self.files)

    def list_buckets(self):
        return []


class _FakeSupabase:
    def __init__(self):
        self.db = {
            "users": [
                {
                    "id": 1,
                    "name": "Administrator",
                    "email": "admin@qelivra.local",
                    "username": "admin",
                    "phone": "+15550000001",
                    "password_hash": generate_password_hash("admin-pass-123"),
                    "role": "admin",
                    "is_admin": True,
                    "is_creator": True,
                    "is_suspended": False,
                }
            ],
            "categories": [
                {"id": 1, "name": "Academic", "sort_order": 1},
                {"id": 2, "name": "Manga and Comics", "sort_order": 4},
                {"id": 3, "name": "Literature", "sort_order": 2},
            ],
            "books": [
                {
                    "id": 1,
                    "title": "Introduction to Algorithms",
                    "filename": "algo.pdf",
                    "original_name": "algo.pdf",
                    "author": "Thomas Cormen",
                    "description": "Classic CS textbook.",
                    "category_id": 1,
                    "language": "English",
                    "book_type": "Textbook",
                    "approval_status": "approved",
                    "allow_download": True,
                    "uploaded_at": "2026-12-03T00:00:00Z",
                },
                {
                    "id": 2,
                    "title": "Ponniyin Selvan",
                    "original_title": "பொன்னியின் செல்வன்",
                    "filename": "ps.epub",
                    "original_name": "ps.epub",
                    "author": "Kalki",
                    "description": "Tamil historical classic.",
                    "category_id": 3,
                    "language": "Tamil",
                    "book_type": "Novel",
                    "approval_status": "approved",
                    "allow_download": True,
                    "uploaded_at": "2026-12-03T00:00:00Z",
                },
                {
                    "id": 3,
                    "title": "Tokyo Neon",
                    "filename": "tokyo.cbz",
                    "original_name": "tokyo.cbz",
                    "author": "Kenji Sato",
                    "description": "Japanese manga anthology.",
                    "category_id": 2,
                    "language": "Japanese",
                    "book_type": "Manga",
                    "approval_status": "approved",
                    "allow_download": False,
                    "uploaded_at": "2026-12-03T00:00:00Z",
                },
            ],
            "reviews": [],
            "download_history": [],
            "student_entries": [],
            "book_requests": [],
            "announcements": [],
            "user_book_states": [],
        }
        self.storage = _FakeStorage()
        # Seed sample EPUB & CBZ in fake storage
        self.storage.files["ps.epub"] = _build_sample_epub()
        self.storage.files["tokyo.cbz"] = _build_sample_cbz()

    def table(self, name):
        return _FakeQuery(self.db, name)


def _build_sample_epub():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        zf.writestr("OEBPS/content.opf", '<package xmlns="http://www.idpf.org/2007/opf"><manifest><item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="c1"/></spine></package>')
        zf.writestr("OEBPS/ch1.xhtml", "<html><head><title>Ch 1</title></head><body><h1>Chapter One</h1><p>Welcome to Qelivra EPUB Reader.</p><script>alert(1)</script></body></html>")
    return buf.getvalue()


def _build_sample_cbz():
    buf = io.BytesIO()
    # 1x1 PNG bytes
    tiny_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc```\xf8\x0f\x00\x01\x04\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("page_02.png", tiny_png)
        zf.writestr("page_01.png", tiny_png)
    return buf.getvalue()


class QelivraAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.orig_supabase = qelivra_app.supabase
        self.orig_local_db = qelivra_app.LOCAL_DB_PATH
        self.orig_smtp_host = os.environ.pop("SMTP_HOST", None)
        qelivra_app.LOCAL_DB_PATH = os.path.join(self.tmp_dir.name, "test_books.db")
        qelivra_app.supabase = _FakeSupabase()
        qelivra_app._db_initialized = False
        qelivra_app.invalidate_meta_cache()
        qelivra_app._rate_buckets.clear()
        qelivra_app.app.config["TESTING"] = True
        qelivra_app.app.config["WTF_CSRF_ENABLED"] = True
        self.client = qelivra_app.app.test_client()

    def tearDown(self):
        if self.orig_smtp_host is not None:
            os.environ["SMTP_HOST"] = self.orig_smtp_host
        qelivra_app.supabase = self.orig_supabase
        qelivra_app.LOCAL_DB_PATH = self.orig_local_db
        self.tmp_dir.cleanup()

    def _extract_csrf(self, html_bytes):
        m = re.search(rb'name="csrf_token"\s+value="([^"]+)"', html_bytes)
        self.assertIsNotNone(m, "Expected csrf_token hidden input in HTML")
        return m.group(1).decode("utf-8")

    def _register_and_login_reader(self, username="alicereader", email="alice@example.org", phone="+1 555 010 9988"):
        home_resp = self.client.get("/")
        token = self._extract_csrf(home_resp.data)
        otp_resp = self.client.post(
            "/api/otp/send",
            json={"purpose": "signup", "email": email},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(otp_resp.status_code, 200)
        otp_json = otp_resp.get_json()
        reg = self.client.post(
            "/register",
            data={
                "csrf_token": token,
                "name": "Alice Reader",
                "email": email,
                "username": username,
                "phone": phone,
                "role": "student",
                "password": "securepassword123",
                "email_otp": otp_json["email"]["preview_code"],
            },
            follow_redirects=True,
        )
        self.assertEqual(reg.status_code, 200)
        return self._extract_csrf(reg.data)

    def test_home_branding_tagline_shelves_and_security_headers(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Qelivra", resp.data)
        self.assertIn(b"One World. Millions of Stories.", resp.data)
        self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(resp.headers.get("X-Frame-Options"), "SAMEORIGIN")
        self.assertEqual(resp.headers.get("Referrer-Policy"), "strict-origin-when-cross-origin")

    def test_health_seo_and_legal_routes(self):
        self.assertEqual(self.client.get("/health").status_code, 200)
        self.assertIn(b"Sitemap:", self.client.get("/robots.txt").data)
        self.assertIn(b"<urlset", self.client.get("/sitemap.xml").data)
        for route in ("/privacy", "/terms", "/copyright"):
            self.assertEqual(self.client.get(route).status_code, 200)
        self.assertEqual(self.client.get("/nonexistent-xyz").status_code, 404)

    def test_multilingual_discover_categories_and_manga_pages(self):
        # Logged-out users are gated behind login for discovery, categories, languages, manga, authors, and search
        for protected_path in ("/discover", "/categories", "/languages", "/manga", "/authors", "/community", "/book/1"):
            r = self.client.get(protected_path)
            self.assertEqual(r.status_code, 302)
            self.assertIn("section=auth", r.location)
        self.assertEqual(self.client.get("/api/search-suggest?q=Ponniyin").status_code, 401)

        # Logged-in readers go straight to Discover without a Home tab
        self._register_and_login_reader()
        home_redir = self.client.get("/")
        self.assertEqual(home_redir.status_code, 302)
        self.assertIn("/discover", home_redir.location)
        disc_resp = self.client.get("/discover?q=Ponniyin&language=Tamil")
        self.assertEqual(disc_resp.status_code, 200)
        self.assertNotIn(b">Home<", disc_resp.data)
        self.assertIn(b"Ponniyin Selvan", self.client.get("/languages/Tamil").data)
        langs_html = self.client.get("/languages").data
        self.assertIn(b"Japanese", langs_html)
        self.assertNotIn(b"/languages/Arabic", langs_html)
        self.assertNotIn(b"<strong>Arabic</strong>", langs_html)
        self.assertNotIn(b">AR<", langs_html)
        self.assertIn(b"Introduction to Algorithms", self.client.get("/categories/academic").data)
        cats_resp = self.client.get("/categories")
        self.assertNotIn(b"Manga and Comics", cats_resp.data)
        self.assertNotIn(b"Tokyo Neon", cats_resp.data)
        manga_cat_redir = self.client.get("/categories/manga-and-comics")
        self.assertEqual(manga_cat_redir.status_code, 302)
        self.assertIn("/manga", manga_cat_redir.location)
        manga_page = self.client.get("/manga?type=manga")
        self.assertIn(b"Tokyo Neon", manga_page.data)
        self.assertIn(b"Superhero Comics", manga_page.data)
        suggest = self.client.get("/api/search-suggest?q=Ponniyin")
        self.assertEqual(suggest.status_code, 200)
        self.assertEqual(len(suggest.get_json()["suggestions"]), 1)

        # Authenticated pages keep navbar search unlocked and highlight active bookshelf routes
        for auth_page in ("/settings", "/my-downloads", "/activity"):
            page_resp = self.client.get(auth_page)
            self.assertEqual(page_resp.status_code, 200)
            self.assertIn(b'data-logged-in="true"', page_resp.data)
        self.assertIn(b'href="/my-library" class="lv-nav-item active"', self.client.get("/my-downloads").data)

    def test_epub_and_cbz_extractors_and_reader_endpoints(self):
        chapters = extract_epub_chapters(_build_sample_epub())
        self.assertEqual(len(chapters), 1)
        self.assertIn("Chapter One", chapters[0]["html"])
        self.assertNotIn("<script>", chapters[0]["html"])

        pages = list_comic_pages(_build_sample_cbz(), "tokyo.cbz")
        self.assertEqual(pages, ["page_01.png", "page_02.png"])
        img_bytes, name = read_comic_page_bytes(_build_sample_cbz(), "tokyo.cbz", 0)
        self.assertEqual(name, "page_01.png")
        self.assertTrue(img_bytes.startswith(b"\x89PNG"))

        token = self._register_and_login_reader()
        epub_api = self.client.get("/api/book/2/epub-chapters")
        self.assertEqual(epub_api.status_code, 200)
        self.assertEqual(len(epub_api.get_json()["chapters"]), 1)

        cbz_api = self.client.get("/api/book/3/comic-pages")
        self.assertEqual(cbz_api.status_code, 200)
        self.assertEqual(cbz_api.get_json()["count"], 2)
        self.assertEqual(self.client.get("/api/book/3/comic-page/0").status_code, 200)

        # Download restricted title (allow_download=False) redirects reader to /read/3
        dl_resp = self.client.get("/download/3")
        self.assertEqual(dl_resp.status_code, 302)
        self.assertIn("/read/3", dl_resp.location)

        # Bookmarks & Notes inside Reader Studio
        bm_resp = self.client.post(
            "/api/book/1/bookmarks",
            json={"page_number": 7, "label": "Important Proof"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(bm_resp.status_code, 200)
        self.assertEqual(len(bm_resp.get_json()["bookmarks"]), 1)

        note_resp = self.client.post(
            "/api/book/1/notes",
            json={"page_number": 7, "note_text": "Review Big-O notation."},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(note_resp.status_code, 200)
        self.assertEqual(len(note_resp.get_json()["notes"]), 1)

    def test_personal_shelves_community_and_creator_workflow(self):
        token = self._register_and_login_reader()
        # Create custom shelf & add book
        self.assertEqual(
            self.client.post(
                "/shelves/create",
                data={"csrf_token": token, "name": "My Engineering Books", "description": "CS Core", "is_public": "on"},
                follow_redirects=True,
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/shelves/1/add",
                data={"csrf_token": token, "book_id": "1"},
                follow_redirects=True,
            ).status_code,
            200,
        )
        lib = self.client.get("/my-library?tab=shelves")
        self.assertIn(b"My Engineering Books", lib.data)
        self.assertIn(b"Introduction to Algorithms", lib.data)

        # Community discussion, follow author, report
        self.client.post("/book/1/comment", data={"csrf_token": token, "content": "Great book!"}, follow_redirects=True)
        self.client.post("/author/follow", data={"csrf_token": token, "author_name": "Kalki"}, follow_redirects=True)
        self.client.post("/book/1/report", data={"csrf_token": token, "reason": "Wrong Metadata", "details": "Test"}, follow_redirects=True)
        comm = self.client.get("/community")
        self.assertEqual(comm.status_code, 200)
        self.assertIn(b"Great book!", comm.data)

        # Apply for Creator Hub
        self.client.post(
            "/creator-hub/apply",
            data={
                "csrf_token": token,
                "pen_name": "Alice Ink",
                "creator_type": "Independent Author",
                "languages": "English, Tamil",
                "bio": "Writing speculative fiction.",
                "rights_confirmed": "on",
            },
            follow_redirects=True,
        )

        # Admin logs in directly without Email OTP and approves creator application
        self.client.get("/logout")
        admin_csrf = self._extract_csrf(self.client.get("/?section=auth").data)
        self.client.post(
            "/login",
            data={
                "csrf_token": admin_csrf,
                "username": "admin",
                "password": "admin-pass-123",
            },
            follow_redirects=True,
        )
        admin_page = self.client.get("/admin")
        self.assertEqual(admin_page.status_code, 200)
        self.assertIn(b"Alice Ink", admin_page.data)
        self.assertNotIn(b'href="/discover"', admin_page.data)
        self.assertNotIn(b'href="/my-library"', admin_page.data)
        self.assertNotIn(b'href="/creator-hub"', admin_page.data)

        admin_csrf2 = self._extract_csrf(admin_page.data)
        self.client.post(
            "/admin/creator-application/1",
            data={"csrf_token": admin_csrf2, "action": "approve"},
            follow_redirects=True,
        )
        self.assertIn(b"Alice Ink", self.client.get("/authors").data)

        # Admin cannot delete own Admin account, can remove a user cleanly in-app and stay on Users tab
        refuse_admin = self.client.post(
            "/admin/delete-user-by-account",
            data={"csrf_token": admin_csrf2, "account": "admin"},
            follow_redirects=True,
        )
        self.assertIn(b"Administrator accounts cannot be deleted", refuse_admin.data)
        self.assertIn(b'<section id="users-tab" class="admin-panel active">', refuse_admin.data)

        del_user = self.client.post(
            "/admin/delete-user-by-account",
            data={"csrf_token": admin_csrf2, "account": "alicereader"},
            follow_redirects=True,
        )
        self.assertEqual(del_user.status_code, 200)
        self.assertIn(b"was permanently removed", del_user.data)
        self.assertIn(b'<section id="users-tab" class="admin-panel active">', del_user.data)
        self.assertFalse(any(u.get("username") == "alicereader" for u in qelivra_app.supabase.db["users"]))
        self.assertNotIn(b"Alice Ink", self.client.get("/authors").data)

    def test_csrf_and_forgot_password_security(self):
        resp = self.client.post("/login", data={"username": "a", "password": "b"})
        self.assertEqual(resp.status_code, 302)
        token = self._extract_csrf(self.client.get("/").data)
        self.client.post(
            "/forgot-password",
            data={"csrf_token": token, "account_id": "admin", "new_password": "hacked"},
            follow_redirects=True,
        )
        admin_row = qelivra_app.supabase.db["users"][0]
        self.assertNotEqual(admin_row["password_hash"], "hacked")

    def test_email_otp_flows(self):
        # 1. Signup fails without valid Email OTP and rejects wrong OTP
        csrf = self._extract_csrf(self.client.get("/?section=auth").data)
        bad_reg = self.client.post(
            "/register",
            data={
                "csrf_token": csrf,
                "name": "Bob Tester",
                "email": "bob@example.org",
                "username": "bobtester",
                "phone": "+1 555 234 5678",
                "password": "password123",
                "email_otp": "000000",
            },
            follow_redirects=True,
        )
        self.assertIn(b"No active email OTP found", bad_reg.data)
        self.assertEqual(self.client.get("/discover").status_code, 302)

        self.client.post(
            "/api/otp/send",
            json={"purpose": "signup", "email": "bob@example.org"},
            headers={"X-CSRF-Token": csrf},
        )
        missing_phone = self.client.post(
            "/register",
            data={
                "csrf_token": csrf,
                "name": "Bob Tester",
                "email": "bob@example.org",
                "username": "bobtester",
                "password": "password123",
                "email_otp": "000000",
            },
            follow_redirects=True,
        )
        self.assertIn(b"mobile number", missing_phone.data)
        wrong_reg = self.client.post(
            "/register",
            data={
                "csrf_token": csrf,
                "name": "Bob Tester",
                "email": "bob@example.org",
                "username": "bobtester",
                "phone": "+1 555 234 5678",
                "password": "password123",
                "email_otp": "000000",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Incorrect email OTP", wrong_reg.data)

        # 1b. Non-routable .local email falls back to preview even if SMTP_HOST is set
        orig_host = os.environ.get("SMTP_HOST")
        os.environ["SMTP_HOST"] = "smtp.example.invalid"
        try:
            local_res = qelivra_app.lv_otp.issue_otp_challenge(
                qelivra_app.LOCAL_DB_PATH, qelivra_app.app.config["SECRET_KEY"], "login", "email", "admin@qelivra.local"
            )
            self.assertFalse(local_res["sent_live"])
            self.assertIsNotNone(local_res["preview_code"])
        finally:
            if orig_host is None:
                os.environ.pop("SMTP_HOST", None)
            else:
                os.environ["SMTP_HOST"] = orig_host

        # 2. Valid Signup Email OTP + Visitor Digital Pass Email OTP
        csrf = self._register_and_login_reader(username="bobtester", email="bob@example.org", phone="+1 555 234 5678")
        bad_pass = self.client.post(
            "/submit-details",
            data={
                "csrf_token": csrf,
                "name": "Bob Tester",
                "email": "bob@example.org",
                "institution_name": "Qelivra Academy",
                "phone1": "+91 98765 43210",
                "address": "12 Library Lane",
                "email_otp": "111111",
            },
            follow_redirects=True,
        )
        self.assertIn(b"No active email OTP found", bad_pass.data)
        v_otps = self.client.post(
            "/api/otp/send",
            json={"purpose": "visitor_pass", "email": "bob@example.org"},
            headers={"X-CSRF-Token": csrf},
        ).get_json()
        good_pass = self.client.post(
            "/submit-details",
            data={
                "csrf_token": csrf,
                "name": "Bob Tester",
                "email": "bob@example.org",
                "institution_name": "Qelivra Academy",
                "phone1": "+91 98765 43210",
                "address": "12 Library Lane",
                "email_otp": v_otps["email"]["preview_code"],
            },
            follow_redirects=True,
        )
        self.assertIn(b"Digital Visitor Pass has been generated", good_pass.data)
        self.assertEqual(len(qelivra_app.supabase.db["student_entries"]), 1)

        # 3. Logged-in Settings password update via Email OTP
        s_otp = self.client.post(
            "/api/otp/send",
            json={"purpose": "settings_password"},
            headers={"X-CSRF-Token": csrf},
        ).get_json()
        pw_ok = self.client.post(
            "/settings/change-password",
            data={
                "csrf_token": csrf,
                "otp_code": s_otp["email"]["preview_code"],
                "new_password": "newpassfromsettings1",
                "confirm_password": "newpassfromsettings1",
            },
            follow_redirects=True,
        )
        self.assertIn(b"changed successfully", pw_ok.data)

        # 4. Logout & Forgot Password via Email OTP
        self.client.get("/logout")
        csrf2 = self._extract_csrf(self.client.get("/?section=auth").data)
        f_otp = self.client.post(
            "/api/otp/send",
            json={"purpose": "forgot", "contact": "bob@example.org"},
            headers={"X-CSRF-Token": csrf2},
        ).get_json()
        reset_ok = self.client.post(
            "/forgot-password/verify-otp",
            data={
                "csrf_token": csrf2,
                "contact": "bob@example.org",
                "otp_code": f_otp["email"]["preview_code"],
                "new_password": "resetviaemailotp2",
                "confirm_password": "resetviaemailotp2",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Password reset verified with Email OTP", reset_ok.data)

        # 5. Step-2 Login Redirect + Email OTP verification
        step2 = self.client.post(
            "/login",
            data={"csrf_token": csrf2, "username": "bob@example.org", "password": "resetviaemailotp2"},
            follow_redirects=True,
        )
        self.assertEqual(step2.status_code, 200)
        self.assertIn(b"Verify Email OTP", step2.data)
        codes = re.findall(rb"<code>(\d{6})</code>", step2.data)
        self.assertEqual(len(codes), 1)
        csrf3 = self._extract_csrf(step2.data)
        logged = self.client.post(
            "/login/verify-otp",
            data={
                "csrf_token": csrf3,
                "email_otp": codes[0].decode("utf-8"),
            },
            follow_redirects=True,
        )
        self.assertEqual(logged.status_code, 200)
        self.assertIn(b"Discover Catalog | Qelivra", logged.data)
        self.assertIn(b'data-logged-in="true"', logged.data)
        self.assertEqual(self.client.get("/discover").status_code, 200)

        # 6. Vercel serverless cross-instance resilience: verify OTP works even if /tmp SQLite is cleared OR another instance still holds an older unconsumed code
        self.client.get("/logout")
        csrf4 = self._extract_csrf(self.client.get("/?section=auth").data)
        s_res1 = self.client.post(
            "/api/otp/send",
            json={"purpose": "signup", "email": "verceluser@example.org"},
            headers={"X-CSRF-Token": csrf4},
        )
        self.assertEqual(s_res1.status_code, 200)
        db_instance_a = qelivra_app.LOCAL_DB_PATH
        qelivra_app.LOCAL_DB_PATH = os.path.join(self.tmp_dir.name, "fresh_lambda_instance.db")
        s_res2 = self.client.post(
            "/api/otp/send",
            json={"purpose": "signup", "email": "verceluser@example.org"},
            headers={"X-CSRF-Token": csrf4},
        )
        self.assertEqual(s_res2.status_code, 200)
        v_code = s_res2.get_json()["email"]["preview_code"]
        # Route verify back to Instance A which still has s_res1's unconsumed hash
        qelivra_app.LOCAL_DB_PATH = db_instance_a
        v_reg = self.client.post(
            "/register",
            data={
                "csrf_token": csrf4,
                "name": "Vercel User",
                "email": "verceluser@example.org",
                "username": "verceluser",
                "phone": "+1 555 234 5678",
                "password": "vercelpass123",
                "email_otp": v_code,
            },
            follow_redirects=True,
        )
        self.assertEqual(v_reg.status_code, 200)
        self.assertIn(b"Discover Catalog | Qelivra", v_reg.data)

    def test_visitor_profile_and_pass_photo(self):
        csrf = self._register_and_login_reader(username="photopatron", email="photo@example.org", phone="+1 555 234 5678")
        prof = self.client.get("/profile")
        self.assertEqual(prof.status_code, 200)
        self.assertIn(b"Digital Library Pass", prof.data)

        orig_upload = qelivra_app.UPLOAD_FOLDER
        qelivra_app.UPLOAD_FOLDER = self.tmp_dir.name
        try:
            # Tiny valid 1x1 PNG bytes
            png_bytes = (
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
                b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
                b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
            )
            up = self.client.post(
                "/profile/photo",
                data={
                    "csrf_token": csrf,
                    "photo": (io.BytesIO(png_bytes), "avatar.png"),
                },
                content_type="multipart/form-data",
                follow_redirects=True,
            )
            self.assertEqual(up.status_code, 200)
            self.assertIn(b"/user-avatar/", up.data)

            uid = qelivra_app.supabase.db["users"][-1]["id"]
            av_res = self.client.get(f"/user-avatar/{uid}")
            self.assertEqual(av_res.status_code, 200)
            self.assertTrue(av_res.data.startswith(b"\x89PNG"))

            # Verify visitor pass also reflects photo & balanced 2-row grid
            entry_res = self.client.get("/?section=entry")
            self.assertEqual(entry_res.status_code, 200)
            self.assertIn(b"lv-pass-grid-4", entry_res.data)
            self.assertIn(f"/user-avatar/{uid}".encode("utf-8"), entry_res.data)
        finally:
            qelivra_app.UPLOAD_FOLDER = orig_upload


if __name__ == "__main__":
    unittest.main()
