"""Sesi Admin dan Super Admin untuk portal FLUVIA."""

import argparse
import getpass
import hashlib
import hmac
import math
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated

from fastapi import Cookie, Depends, HTTPException

from app.database.system_settings import read_settings

DB = Path(__file__).resolve().parents[2] / "fluvia.sqlite3"
SESSION_COOKIE = "fluvia_session"
SESSION_SECONDS = 8 * 60 * 60


def digest(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000)


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def connect():
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def ensure_accounts(db):
    db.execute("""CREATE TABLE IF NOT EXISTS admin_accounts(
        id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
        role TEXT NOT NULL CHECK(role IN ('admin','superadmin')),
        active INTEGER NOT NULL CHECK(active IN (0,1)),
        salt BLOB NOT NULL, hash BLOB NOT NULL, photo TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, last_login TEXT, password_changed_at TEXT)""")
    if not any(column[1] == "password_changed_at" for column in db.execute("PRAGMA table_info(admin_accounts)")):
        try:
            db.execute("ALTER TABLE admin_accounts ADD COLUMN password_changed_at TEXT")
        except sqlite3.OperationalError:
            if not any(column[1] == "password_changed_at" for column in db.execute("PRAGMA table_info(admin_accounts)")):
                raise
    db.execute("""CREATE TABLE IF NOT EXISTS admin_sessions(
        token TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES admin_accounts(id) ON DELETE CASCADE,
        expires INTEGER NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS admin_sessions_account ON admin_sessions(account)")
    db.execute("CREATE INDEX IF NOT EXISTS admin_sessions_expiry ON admin_sessions(expires)")


def import_legacy(db):
    if db.execute("SELECT 1 FROM admin_accounts WHERE id='legacy-admin'").fetchone():
        return
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='akses_transaksi'").fetchone():
        db.execute("""INSERT OR IGNORE INTO admin_accounts(id,name,email,role,active,salt,hash,password_changed_at)
            SELECT 'legacy-admin','Nadia Sari','nadia@fluvia.id','admin',1,salt,hash,CURRENT_TIMESTAMP
            FROM akses_transaksi WHERE id=1""")


def public_account(row):
    return dict(id=row["id"], name=row["name"], email=row["email"], role=row["role"],
                active=bool(row["active"]), photo=row["photo"], created=row["created"], lastLogin=row["last_login"],
                hasPassword=bool(row["hash"]))


def require_session(token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None):
    if not token or len(token) != 43:
        raise HTTPException(401, "Silakan login kembali.")
    with closing(connect()) as db:
        ensure_accounts(db)
        account = db.execute("""SELECT a.* FROM admin_accounts a JOIN admin_sessions s ON a.id=s.account
            WHERE s.token=? AND s.expires>? AND a.active=1""", (token_hash(token), int(time.time()))).fetchone()
        if account is None:
            raise HTTPException(401, "Silakan login kembali.")
        return session_account(db, account)


def session_account(db, account):
    user = public_account(account)
    settings = read_settings(db)
    changed = account["password_changed_at"]
    if settings.passwordPolicy and user["role"] == "admin" and changed:
        expiration = datetime.fromisoformat(changed).replace(tzinfo=timezone.utc) + timedelta(days=settings.passwordInterval)
        time_left = (expiration - datetime.now(timezone.utc)).total_seconds()
        user["passwordChangeRequired"] = settings.forcePasswordChange and time_left <= 0
        if settings.passwordReminder:
            user["passwordDaysLeft"] = max(0, math.ceil(time_left / 86400))
    return user


def require_admin(user=Depends(require_session)):
    if user.get("passwordChangeRequired"):
        raise HTTPException(403, "Password kedaluwarsa. Ganti password untuk melanjutkan.")
    return user


def require_superadmin(user=Depends(require_admin)):
    if user["role"] != "superadmin":
        raise HTTPException(403, "Hanya Super Admin yang bisa mengakses fitur ini.")
    return user


def setup():
    parser = argparse.ArgumentParser(description="Buat atau atur ulang akun portal dari terminal lokal.")
    parser.add_argument("--superadmin", action="store_true")
    parser.add_argument("--email")
    options = parser.parse_args()
    role = "superadmin" if options.superadmin else "admin"
    default_email = "superadmin@fluvia.id" if options.superadmin else "nadia@fluvia.id"
    email = (options.email or default_email).strip().lower()
    if len(email) > 254 or "@" not in email or any(c.isspace() for c in email):
        raise SystemExit("Email tidak valid.")
    password = getpass.getpass(f"Password {email} (12–128 karakter): ")
    if not 12 <= len(password) <= 128 or password != getpass.getpass("Ulangi password: "):
        raise SystemExit("Panjang password tidak sesuai atau konfirmasi berbeda.")
    salt = secrets.token_bytes(16)
    hashed = digest(password, salt)
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        ensure_accounts(db)
        import_legacy(db)
        existing = db.execute("SELECT id,role FROM admin_accounts WHERE email=?", (email,)).fetchone()
        if existing and existing["role"] != role:
            raise SystemExit("Email sudah dipakai oleh peran lain. Pakai email khusus untuk setiap peran.")
        if existing:
            db.execute("UPDATE admin_accounts SET salt=?,hash=?,active=1,password_changed_at=CURRENT_TIMESTAMP WHERE id=?", (salt, hashed, existing["id"]))
            db.execute("DELETE FROM admin_sessions WHERE account=?", (existing["id"],))
        else:
            name = "Super Admin" if options.superadmin else "Admin FLUVIA"
            account_id = "legacy-admin" if email == "nadia@fluvia.id" and not db.execute(
                "SELECT 1 FROM admin_accounts WHERE id='legacy-admin'").fetchone() else secrets.token_hex(16)
            db.execute("""INSERT INTO admin_accounts(id,name,email,role,active,salt,hash,password_changed_at)
                          VALUES(?,?,?,?,1,?,?,CURRENT_TIMESTAMP)""", (account_id, name, email, role, salt, hashed))
    print(f"Akun {email} ({role}) siap dipakai.")


if __name__ == "__main__":
    setup()
