"""Dual-channel (Email + Phone) OTP challenge generation, storage, and delivery for LitVerse."""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import smtplib
import time
import urllib.parse
import urllib.request
from email.message import EmailMessage

from litverse_store import get_local_conn

OTP_TTL_SECONDS = 600
OTP_MAX_ATTEMPTS = 5
VALID_OTP_PURPOSES = {"login", "signup", "forgot", "settings_password", "visitor_pass"}
VALID_OTP_CHANNELS = {"email", "phone"}


def normalize_email(value):
    return str(value or "").strip().lower()


def is_valid_email(value):
    cleaned = normalize_email(value)
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", cleaned))


def normalize_phone(value):
    raw = str(value or "").strip()
    if not raw:
        return ""
    digits = re.sub(r"\D", "", raw)
    if len(digits) < 7 or len(digits) > 15:
        return ""
    return ("+" + digits) if raw.startswith("+") else digits


def phone_digits(value):
    return re.sub(r"\D", "", str(value or ""))


def mask_email(email):
    cleaned = normalize_email(email)
    if "@" not in cleaned:
        return cleaned
    local, domain = cleaned.split("@", 1)
    prefix = local[:2] if len(local) > 2 else local[:1]
    return f"{prefix}***@{domain}"


def mask_phone(phone):
    digits = phone_digits(phone)
    if len(digits) <= 4:
        return "****"
    return ("*" * max(4, len(digits) - 4)) + digits[-4:]


def has_live_email_config():
    return bool((os.environ.get("SMTP_HOST") or "").strip())


def has_live_sms_config():
    twilio_ok = all(
        (os.environ.get(k) or "").strip()
        for k in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM_NUMBER")
    )
    fast2sms_ok = bool((os.environ.get("FAST2SMS_API_KEY") or "").strip())
    return twilio_ok or fast2sms_ok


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


def _hash_otp_code(secret_key, purpose, channel, target, code):
    msg = f"{purpose}:{channel}:{target}:{str(code).strip()}".encode("utf-8")
    return hmac.new(str(secret_key).encode("utf-8"), msg, hashlib.sha256).hexdigest()


def _deliver_email_otp(to_email, code, purpose):
    smtp_host = (os.environ.get("SMTP_HOST") or "").strip()
    if not smtp_host or not to_email:
        return False, "preview"
    smtp_port = int(os.environ.get("SMTP_PORT", 587))
    smtp_user = (os.environ.get("SMTP_USER") or "").strip()
    smtp_pass = (os.environ.get("SMTP_PASS") or "").strip()
    smtp_from = (os.environ.get("SMTP_FROM") or smtp_user or "no-reply@litverse.local").strip()

    purpose_labels = {
        "login": "Login Verification",
        "signup": "Account Registration",
        "forgot": "Password Reset",
        "settings_password": "Password Update",
        "visitor_pass": "Digital Visitor Pass Verification",
    }
    label = purpose_labels.get(purpose, "Account Verification")
    msg = EmailMessage()
    msg["Subject"] = f"LitVerse {label} OTP: {code}"
    msg["From"] = smtp_from
    msg["To"] = to_email
    msg.set_content(
        f"Your LitVerse {label} verification code is: {code}\n\n"
        "This code expires in 10 minutes. Never share your OTP with anyone."
    )
    with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
        server.starttls()
        if smtp_user and smtp_pass:
            server.login(smtp_user, smtp_pass)
        server.send_message(msg)
    return True, "smtp"


def _deliver_sms_otp(to_phone, code, purpose):
    sid = (os.environ.get("TWILIO_ACCOUNT_SID") or "").strip()
    token = (os.environ.get("TWILIO_AUTH_TOKEN") or "").strip()
    from_num = (os.environ.get("TWILIO_FROM_NUMBER") or "").strip()
    if sid and token and from_num and to_phone:
        url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
        body_text = f"LitVerse OTP ({purpose}): {code}. Valid for 10 minutes."
        data = urllib.parse.urlencode({"To": to_phone, "From": from_num, "Body": body_text}).encode("utf-8")
        auth = base64.b64encode(f"{sid}:{token}".encode("utf-8")).decode("ascii")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            if 200 <= resp.status < 300:
                return True, "twilio"

    fast_key = (os.environ.get("FAST2SMS_API_KEY") or "").strip()
    if fast_key and to_phone:
        digits = phone_digits(to_phone)[-10:]
        payload = json.dumps({"route": "otp", "variables_values": str(code), "numbers": digits}).encode("utf-8")
        req = urllib.request.Request(
            "https://www.fast2sms.com/dev/bulkV2",
            data=payload,
            headers={"authorization": fast_key, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            if 200 <= resp.status < 300:
                return True, "fast2sms"

    return False, "preview"


def issue_otp_challenge(local_db_path, secret_key, purpose, channel, target, suppress_preview=False):
    """Create, store, and dispatch (or preview in dev mode) a 6-digit OTP challenge."""
    if purpose not in VALID_OTP_PURPOSES or channel not in VALID_OTP_CHANNELS:
        raise ValueError("Unsupported OTP purpose or channel")

    norm_target = normalize_email(target) if channel == "email" else normalize_phone(target)
    if not norm_target:
        raise ValueError(f"Valid {channel} is required for verification.")

    code = f"{secrets.randbelow(900000) + 100000}"
    now = time.time()
    code_hash = _hash_otp_code(secret_key, purpose, channel, norm_target, code)

    conn = get_local_conn(local_db_path)
    try:
        _ensure_otp_table(conn)
        with conn:
            conn.execute(
                "UPDATE otp_challenges SET consumed = 1 WHERE purpose = ? AND channel = ? AND target = ? AND consumed = 0",
                (purpose, channel, norm_target),
            )
            conn.execute(
                "DELETE FROM otp_challenges WHERE expires_at < ?",
                (now - 3600,),
            )
            conn.execute(
                "INSERT INTO otp_challenges (purpose, channel, target, code_hash, expires_at, attempts, consumed, created_at) VALUES (?, ?, ?, ?, ?, 0, 0, ?)",
                (purpose, channel, norm_target, code_hash, now + OTP_TTL_SECONDS, now),
            )
    finally:
        conn.close()

    sent_live = False
    provider = "preview"
    delivery_error = None
    try:
        if channel == "email":
            sent_live, provider = _deliver_email_otp(norm_target, code, purpose)
        else:
            sent_live, provider = _deliver_sms_otp(norm_target, code, purpose)
    except Exception as exc:
        delivery_error = str(exc)
        sent_live = False
        provider = "preview"

    masked = mask_email(norm_target) if channel == "email" else mask_phone(norm_target)
    return {
        "channel": channel,
        "target": norm_target,
        "masked": masked,
        "sent_live": sent_live,
        "provider": provider,
        "preview_code": None if (sent_live or suppress_preview) else code,
        "delivery_error": delivery_error,
    }


def check_otp_challenge(local_db_path, secret_key, purpose, channel, target, submitted_code, consume=True):
    """Verify submitted 6-digit OTP for (purpose, channel, target). Returns (ok, error_message)."""
    norm_target = normalize_email(target) if channel == "email" else normalize_phone(target)
    code = re.sub(r"\s+", "", str(submitted_code or ""))
    if not norm_target:
        return False, f"Valid {channel} is required."
    if not re.match(r"^\d{6}$", code):
        return False, f"Please enter the 6-digit {channel} OTP."

    now = time.time()
    conn = get_local_conn(local_db_path)
    try:
        _ensure_otp_table(conn)
        row = conn.execute(
            "SELECT * FROM otp_challenges WHERE purpose = ? AND channel = ? AND target = ? AND consumed = 0 ORDER BY id DESC LIMIT 1",
            (purpose, channel, norm_target),
        ).fetchone()
        if not row:
            return False, f"No active {channel} OTP found. Please request a new OTP."
        if row["expires_at"] < now:
            with conn:
                conn.execute("UPDATE otp_challenges SET consumed = 1 WHERE id = ?", (row["id"],))
            return False, f"Your {channel} OTP has expired. Please request a new code."
        if row["attempts"] >= OTP_MAX_ATTEMPTS:
            with conn:
                conn.execute("UPDATE otp_challenges SET consumed = 1 WHERE id = ?", (row["id"],))
            return False, f"Too many incorrect {channel} OTP attempts. Please request a new code."

        expected_hash = _hash_otp_code(secret_key, purpose, channel, norm_target, code)
        if not hmac.compare_digest(row["code_hash"], expected_hash):
            new_attempts = int(row["attempts"]) + 1
            with conn:
                conn.execute(
                    "UPDATE otp_challenges SET attempts = ?, consumed = ? WHERE id = ?",
                    (new_attempts, 1 if new_attempts >= OTP_MAX_ATTEMPTS else 0, row["id"]),
                )
            return False, f"Incorrect {channel} OTP."

        if consume:
            with conn:
                conn.execute("UPDATE otp_challenges SET consumed = 1 WHERE id = ?", (row["id"],))
        return True, None
    finally:
        conn.close()


def consume_otp_challenges(local_db_path, pairs):
    """Consume active OTP challenges cleanly after multi-channel validation succeeds."""
    if not pairs:
        return
    conn = get_local_conn(local_db_path)
    try:
        _ensure_otp_table(conn)
        with conn:
            for purpose, channel, target in pairs:
                norm_target = normalize_email(target) if channel == "email" else normalize_phone(target)
                conn.execute(
                    "UPDATE otp_challenges SET consumed = 1 WHERE purpose = ? AND channel = ? AND target = ? AND consumed = 0",
                    (purpose, channel, norm_target),
                )
    finally:
        conn.close()
