"""Email OTP challenge generation, storage, and SMTP delivery (with dev preview fallback) for Qelivra."""

import hashlib
import hmac
import os
import re
import secrets
import smtplib
import time
from email.message import EmailMessage

from flask import has_request_context, session

from qelivra_store import get_local_conn

OTP_TTL_SECONDS = 600
OTP_MAX_ATTEMPTS = 5
VALID_OTP_PURPOSES = {"login", "signup", "forgot", "settings_password", "visitor_pass"}
VALID_OTP_CHANNELS = {"email"}


def normalize_email(value):
    return str(value or "").strip().lower()


def is_valid_email(value):
    cleaned = normalize_email(value)
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", cleaned))


def mask_email(email):
    cleaned = normalize_email(email)
    if "@" not in cleaned:
        return cleaned
    local, domain = cleaned.split("@", 1)
    prefix = local[:2] if len(local) > 2 else local[:1]
    return f"{prefix}***@{domain}"


def has_live_email_config():
    return bool((os.environ.get("SMTP_HOST") or "").strip())


def _ensure_otp_table(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS otp_challenges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            purpose TEXT NOT NULL,
            channel TEXT NOT NULL,
            target TEXT NOT NULL,
            code_hash TEXT NOT NULL,
            expires_at REAL NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            consumed INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL
        )
        """
    )


def _hash_otp_code(secret_key, purpose, target, code):
    msg = f"{purpose}:email:{target}:{str(code).strip()}".encode("utf-8")
    return hmac.new(str(secret_key).encode("utf-8"), msg, hashlib.sha256).hexdigest()


def _deliver_email_otp(to_email, code, purpose):
    smtp_host = (os.environ.get("SMTP_HOST") or "").strip()
    if not smtp_host or not to_email:
        return False, "preview"
    # Never dispatch external SMTP for non-routable local/placeholder domains (e.g. admin@qelivra.local)
    if normalize_email(to_email).endswith((".local", ".invalid", ".test", ".localhost")):
        return False, "preview"
    smtp_port = int(os.environ.get("SMTP_PORT", 587))
    smtp_user = (os.environ.get("SMTP_USER") or "").strip()
    smtp_pass = (os.environ.get("SMTP_PASS") or "").strip()
    smtp_from = (os.environ.get("SMTP_FROM") or smtp_user or "no-reply@qelivra.local").strip()

    purpose_labels = {
        "login": "Login Verification",
        "signup": "Account Registration",
        "forgot": "Password Reset",
        "settings_password": "Password Update",
        "visitor_pass": "Digital Visitor Pass Verification",
    }
    label = purpose_labels.get(purpose, "Account Verification")
    msg = EmailMessage()
    msg["Subject"] = f"Qelivra {label} OTP: {code}"
    msg["From"] = smtp_from
    msg["To"] = to_email
    msg.set_content(
        f"Your Qelivra {label} verification code is: {code}\n\n"
        "This code expires in 10 minutes. Never share your OTP with anyone."
    )
    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=10) as server:
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
            server.starttls()
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    return True, "smtp"


def _resolve_session_store(session_store):
    if session_store is not None:
        return session_store
    if has_request_context():
        return session
    return None


def issue_otp_challenge(local_db_path, secret_key, purpose, channel, target, suppress_preview=False, session_store=None):
    """Create, store, and email (or preview in dev mode) a 6-digit Email OTP challenge."""
    if purpose not in VALID_OTP_PURPOSES or channel not in VALID_OTP_CHANNELS:
        raise ValueError("Unsupported OTP purpose or channel")

    norm_target = normalize_email(target)
    if not is_valid_email(norm_target):
        raise ValueError("Valid email address is required for verification.")

    code = f"{secrets.randbelow(900000) + 100000}"
    now = time.time()
    expires_at = now + OTP_TTL_SECONDS
    code_hash = _hash_otp_code(secret_key, purpose, norm_target, code)

    conn = get_local_conn(local_db_path)
    try:
        _ensure_otp_table(conn)
        with conn:
            conn.execute(
                "UPDATE otp_challenges SET consumed = 1 WHERE purpose = ? AND channel = 'email' AND target = ? AND consumed = 0",
                (purpose, norm_target),
            )
            conn.execute(
                "DELETE FROM otp_challenges WHERE expires_at < ?",
                (now - 3600,),
            )
            conn.execute(
                "INSERT INTO otp_challenges (purpose, channel, target, code_hash, expires_at, attempts, consumed, created_at) VALUES (?, 'email', ?, ?, ?, 0, 0, ?)",
                (purpose, norm_target, code_hash, expires_at, now),
            )
    finally:
        conn.close()

    # Store HMAC-hashed challenge in Flask signed session too so Vercel multi-instance lambdas verify cleanly
    store = _resolve_session_store(session_store)
    if store is not None:
        tokens = dict(store.get("_otp_tokens") or {})
        tokens = {k: v for k, v in tokens.items() if float(v.get("exp") or 0) > now}
        tokens[f"{purpose}:{norm_target}"] = {"h": code_hash, "exp": expires_at, "att": 0}
        if len(tokens) > 5:
            oldest_key = min(tokens, key=lambda k: float(tokens[k].get("exp") or 0))
            tokens.pop(oldest_key, None)
        store["_otp_tokens"] = tokens

    sent_live = False
    provider = "preview"
    delivery_error = None
    try:
        sent_live, provider = _deliver_email_otp(norm_target, code, purpose)
    except Exception as exc:
        delivery_error = str(exc)
        print(f"Warning: Email OTP SMTP delivery failed: {exc}")
        sent_live = False
        provider = "preview"

    return {
        "channel": "email",
        "target": norm_target,
        "masked": mask_email(norm_target),
        "sent_live": sent_live,
        "provider": provider,
        "preview_code": None if (sent_live or suppress_preview) else code,
        "delivery_error": delivery_error,
    }


def check_otp_challenge(local_db_path, secret_key, purpose, channel, target, submitted_code, consume=True, session_store=None):
    """Verify submitted 6-digit Email OTP for (purpose, target). Returns (ok, error_message)."""
    norm_target = normalize_email(target)
    code = re.sub(r"\s+", "", str(submitted_code or ""))
    if not is_valid_email(norm_target):
        return False, "Valid email address is required."
    if not re.match(r"^\d{6}$", code):
        return False, "Please enter the 6-digit email OTP."

    now = time.time()
    expected_hash = _hash_otp_code(secret_key, purpose, norm_target, code)
    store = _resolve_session_store(session_store)
    sess_key = f"{purpose}:{norm_target}"
    tokens = dict(store.get("_otp_tokens") or {}) if store is not None else {}
    session_entry = tokens.get(sess_key)

    conn = get_local_conn(local_db_path)
    try:
        _ensure_otp_table(conn)
        row = conn.execute(
            "SELECT * FROM otp_challenges WHERE purpose = ? AND channel = 'email' AND target = ? AND consumed = 0 ORDER BY id DESC LIMIT 1",
            (purpose, norm_target),
        ).fetchone()
        # In serverless multi-instance setups (e.g. Vercel), a Resend on Lambda B updates the
        # signed session cookie before Lambda A sees it; prefer the signed session entry if
        # SQLite still holds an older unconsumed hash.
        if row and (not session_entry or hmac.compare_digest(row["code_hash"], str(session_entry.get("h") or ""))):
            if row["expires_at"] < now:
                with conn:
                    conn.execute("UPDATE otp_challenges SET consumed = 1 WHERE id = ?", (row["id"],))
                return False, "Your email OTP has expired. Please request a new code."
            if row["attempts"] >= OTP_MAX_ATTEMPTS:
                with conn:
                    conn.execute("UPDATE otp_challenges SET consumed = 1 WHERE id = ?", (row["id"],))
                return False, "Too many incorrect email OTP attempts. Please request a new code."
            if not hmac.compare_digest(row["code_hash"], expected_hash):
                new_attempts = int(row["attempts"]) + 1
                with conn:
                    conn.execute(
                        "UPDATE otp_challenges SET attempts = ?, consumed = ? WHERE id = ?",
                        (new_attempts, 1 if new_attempts >= OTP_MAX_ATTEMPTS else 0, row["id"]),
                    )
                return False, "Incorrect email OTP."
            if consume:
                with conn:
                    conn.execute("UPDATE otp_challenges SET consumed = 1 WHERE id = ?", (row["id"],))
                if store is not None and "_otp_tokens" in store:
                    tokens.pop(sess_key, None)
                    store["_otp_tokens"] = tokens
            return True, None
        if row and session_entry:
            with conn:
                conn.execute("UPDATE otp_challenges SET consumed = 1 WHERE id = ?", (row["id"],))
    finally:
        conn.close()

    # Cross-instance serverless fallback: verify HMAC challenge from Flask signed session cookie
    if store is not None and session_entry:
        entry = session_entry
        if float(entry.get("exp") or 0) < now:
            tokens.pop(sess_key, None)
            store["_otp_tokens"] = tokens
            return False, "Your email OTP has expired. Please request a new code."
        if int(entry.get("att") or 0) >= OTP_MAX_ATTEMPTS:
            tokens.pop(sess_key, None)
            store["_otp_tokens"] = tokens
            return False, "Too many incorrect email OTP attempts. Please request a new code."
        if not hmac.compare_digest(str(entry.get("h") or ""), expected_hash):
            att = int(entry.get("att") or 0) + 1
            if att >= OTP_MAX_ATTEMPTS:
                tokens.pop(sess_key, None)
            else:
                entry = dict(entry)
                entry["att"] = att
                tokens[sess_key] = entry
            store["_otp_tokens"] = tokens
            return False, "Incorrect email OTP."
        if consume:
            tokens.pop(sess_key, None)
            store["_otp_tokens"] = tokens
        return True, None

    return False, "No active email OTP found. Please request a new OTP."


def consume_otp_challenges(local_db_path, pairs, session_store=None):
    """Consume active Email OTP challenges cleanly after validation succeeds."""
    if not pairs:
        return
    store = _resolve_session_store(session_store)
    if store is not None and "_otp_tokens" in store:
        tokens = dict(store.get("_otp_tokens") or {})
        for purpose, _channel, target in pairs:
            tokens.pop(f"{purpose}:{normalize_email(target)}", None)
        store["_otp_tokens"] = tokens
    conn = get_local_conn(local_db_path)
    try:
        _ensure_otp_table(conn)
        with conn:
            for purpose, _channel, target in pairs:
                norm_target = normalize_email(target)
                conn.execute(
                    "UPDATE otp_challenges SET consumed = 1 WHERE purpose = ? AND channel = 'email' AND target = ? AND consumed = 0",
                    (purpose, norm_target),
                )
    finally:
        conn.close()
