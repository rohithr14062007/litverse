import os
import re
import unittest

os.environ.setdefault("FLASK_SECRET_KEY", "test-secret-key-for-litverse-suite")

import app as litverse_app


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
    def list(self, path=""):
        return []

    def upload(self, path, data, opts=None):
        return {"path": path}

    def remove(self, paths):
        return paths

    def create_signed_url(self, path, expires_in, options=None):
        return {}


class _FakeStorage:
    def from_(self, bucket_name):
        return _FakeStorageBucket()

    def list_buckets(self):
        return []


class _FakeSupabase:
    def __init__(self):
        self.db = {
            "users": [],
            "categories": [{"id": 1, "name": "Others"}],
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
                    "uploaded_at": "2026-12-03T00:00:00Z",
                }
            ],
            "reviews": [],
            "download_history": [],
            "student_entries": [],
            "book_requests": [],
            "announcements": [],
            "user_book_states": [],
        }
        self.storage = _FakeStorage()

    def table(self, name):
        return _FakeQuery(self.db, name)


class LitVerseAppTests(unittest.TestCase):
    def setUp(self):
        self.orig_supabase = litverse_app.supabase
        litverse_app.supabase = _FakeSupabase()
        litverse_app._db_initialized = True
        litverse_app.invalidate_meta_cache()
        litverse_app._rate_buckets.clear()
        litverse_app.app.config["TESTING"] = True
        litverse_app.app.config["WTF_CSRF_ENABLED"] = True
        self.client = litverse_app.app.test_client()

    def tearDown(self):
        litverse_app.supabase = self.orig_supabase

    def _extract_csrf(self, html_bytes):
        m = re.search(rb'name="csrf_token"\s+value="([^"]+)"', html_bytes)
        self.assertIsNotNone(m, "Expected csrf_token hidden input in HTML")
        return m.group(1).decode("utf-8")

    def test_home_branding_and_security_headers(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"LitVerse", resp.data)
        self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(resp.headers.get("X-Frame-Options"), "SAMEORIGIN")
        self.assertEqual(resp.headers.get("Referrer-Policy"), "strict-origin-when-cross-origin")

    def test_health_and_seo_routes(self):
        self.assertEqual(self.client.get("/health").status_code, 200)
        robots = self.client.get("/robots.txt")
        self.assertEqual(robots.status_code, 200)
        self.assertIn(b"Sitemap:", robots.data)
        sitemap = self.client.get("/sitemap.xml")
        self.assertEqual(sitemap.status_code, 200)
        self.assertIn(b"<urlset", sitemap.data)

    def test_legal_and_404_pages(self):
        for route in ("/privacy", "/terms", "/copyright"):
            r = self.client.get(route)
            self.assertEqual(r.status_code, 200)
            self.assertIn(b"LitVerse", r.data)
        not_found = self.client.get("/nonexistent-page-xyz")
        self.assertEqual(not_found.status_code, 404)
        self.assertIn(b"Page Not Found", not_found.data)

    def test_csrf_blocks_unauthenticated_post_without_token(self):
        resp = self.client.post("/login", data={"username": "a", "password": "b"})
        self.assertEqual(resp.status_code, 302)

    def test_register_login_and_international_visitor_pass(self):
        home_resp = self.client.get("/")
        token = self._extract_csrf(home_resp.data)

        reg = self.client.post(
            "/register",
            data={
                "csrf_token": token,
                "name": "Alice Reader",
                "email": "alice@example.org",
                "username": "alicereader",
                "phone": "+1 555 010 9988",
                "role": "student",
                "password": "securepassword123",
            },
            follow_redirects=True,
        )
        self.assertEqual(reg.status_code, 200)
        self.assertIn(b"Registration successful", reg.data)

        token2 = self._extract_csrf(reg.data)
        entry = self.client.post(
            "/submit-details",
            data={
                "csrf_token": token2,
                "name": "Alice Reader",
                "email": "alice@example.org",
                "phone1": "+1 555 010 9988",
                "institution_name": "Global Open University",
                "address": "221B Baker Street, London, UK",
                "pincode": "NW1 6XE",
                "nationality": "United Kingdom",
            },
            follow_redirects=True,
        )
        self.assertEqual(entry.status_code, 200)
        self.assertIn(b"Your details were saved successfully", entry.data)

        reader = self.client.get("/read/1")
        self.assertEqual(reader.status_code, 200)
        self.assertIn(b"LitVerse Reader", reader.data)

        api_state = self.client.post(
            "/api/user-book-states",
            json={"book_id": 1, "last_page": 14, "progress_pct": 35, "reading_status": "reading"},
            headers={"X-CSRF-Token": token2},
        )
        self.assertEqual(api_state.status_code, 200)
        payload = api_state.get_json()
        self.assertEqual(payload["progress"]["1"]["last_page"], 14)
        self.assertEqual(payload["progress"]["1"]["progress_pct"], 35)

    def test_forgot_password_never_overwrites_without_verification(self):
        litverse_app.supabase.db["users"].append(
            {
                "id": 99,
                "name": "Bob",
                "email": "bob@example.com",
                "username": "bob",
                "password_hash": "unchanged-hash",
                "role": "student",
                "is_admin": False,
            }
        )
        token = self._extract_csrf(self.client.get("/").data)
        resp = self.client.post(
            "/forgot-password",
            data={"csrf_token": token, "account_id": "bob", "new_password": "hacked"},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(litverse_app.supabase.db["users"][0]["password_hash"], "unchanged-hash")


if __name__ == "__main__":
    unittest.main()
