"""Akses lokal modul transaksi sampai autentikasi tim tersedia."""
import getpass
import hashlib
import hmac
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import Depends, HTTPException
from fastapi.security import HTTPBasic, HTTPBasicCredentials

DB = Path(__file__).resolve().parents[2] / "fluvia.sqlite3"
basic = HTTPBasic(realm="FLUVIA transaksi")


def digest(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000)


def require_admin(credentials: HTTPBasicCredentials = Depends(basic)):
    with closing(sqlite3.connect(DB)) as db:
        available = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='akses_transaksi'").fetchone()
        row = db.execute("SELECT salt, hash FROM akses_transaksi WHERE id=1").fetchone() if available else None
    if not row:
        raise HTTPException(503, "Siapkan akun transaksi di terminal backend terlebih dahulu.")
    if not hmac.compare_digest(digest(credentials.password, row[0]), row[1]) or credentials.username != "admin":
        raise HTTPException(401, "Akun transaksi tidak cocok.", headers={"WWW-Authenticate": 'Basic realm="FLUVIA transaksi"'})


def setup():
    password = getpass.getpass("Password lokal untuk admin transaksi (minimal 12 karakter): ")
    if len(password) < 12 or password != getpass.getpass("Ulangi password: "):
        raise SystemExit("Password terlalu pendek atau tidak cocok.")
    salt = secrets.token_bytes(16)
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS akses_transaksi(id INTEGER PRIMARY KEY, salt BLOB, hash BLOB)")
        db.execute("INSERT OR REPLACE INTO akses_transaksi VALUES (1, ?, ?)", (salt, digest(password, salt)))
    print("Akun admin transaksi sudah siap.")


if __name__ == "__main__":
    setup()
