import hmac
import os
import secrets
import time
from contextlib import closing
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from pydantic import BaseModel, Field, StringConstraints

from app.database.storage import INTEGRITY_ERRORS, transaction
from app.core.akses_transaksi import (
    SESSION_COOKIE, SESSION_SECONDS, connect, digest, ensure_accounts, import_legacy,
    public_account, require_admin, require_session, require_superadmin, session_account, token_hash,
)

from .aktivitas import record_activity

router = APIRouter(prefix="/api/v1", tags=["Akses admin"])
Email = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Password = Annotated[str, Field(min_length=12, max_length=128)]


class Login(BaseModel):
    email: Email
    password: str = Field(min_length=1, max_length=128)


class Profil(BaseModel):
    name: Name
    email: Email
    photo: str = Field(default="", max_length=1_100_000, pattern=r"^(data:image/(jpeg|png|webp);base64,|$)")


class PasswordChange(BaseModel):
    current: str = Field(min_length=1, max_length=128)
    newPassword: Password


class AccountEdit(BaseModel):
    name: Name
    email: Email
    active: bool = True
    password: Password | None = None


def cookie_secure():
    return os.getenv("FLUVIA_SECURE_COOKIE") == "1"


@router.post("/auth/login")
def login(body: Login, response: Response):
    with closing(connect()) as db, transaction(db):
        ensure_accounts(db)
        import_legacy(db)
        row = db.execute("SELECT * FROM admin_accounts WHERE lower(email)=lower(?)", (body.email,)).fetchone()
        calculated = digest(body.password, row["salt"] if row else bytes(16))
        if not row or not hmac.compare_digest(calculated, row["hash"]) or not row["active"]:
            raise HTTPException(401, "Email atau password tidak cocok.")
        now = int(time.time())
        token = secrets.token_urlsafe(32)
        db.execute("DELETE FROM admin_sessions WHERE expires<=?", (now,))
        db.execute("INSERT INTO admin_sessions VALUES(?,?,?)",
                   (token_hash(token), row["id"], now + SESSION_SECONDS))
        db.execute("UPDATE admin_accounts SET last_login=CURRENT_TIMESTAMP WHERE id=?", (row["id"],))
        account = session_account(db, db.execute("SELECT * FROM admin_accounts WHERE id=?", (row["id"],)).fetchone())
    response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="strict", secure=cookie_secure(), max_age=SESSION_SECONDS)
    response.headers["Cache-Control"] = "no-store"
    return account


@router.get("/auth/session")
def session(response: Response, user=Depends(require_session)):
    response.headers["Cache-Control"] = "no-store"
    return user


@router.post("/auth/logout", status_code=204)
def logout(response: Response, token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None):
    if token:
        with closing(connect()) as db, transaction(db):
            ensure_accounts(db)
            db.execute("DELETE FROM admin_sessions WHERE token=?", (token_hash(token),))
    response.delete_cookie(SESSION_COOKIE, httponly=True, samesite="strict", secure=cookie_secure())


@router.put("/auth/profile")
def update_profile(body: Profil, user=Depends(require_admin)):
    with closing(connect()) as db, transaction(db):
        try:
            db.execute("UPDATE admin_accounts SET name=?,email=?,photo=? WHERE id=?",
                       (body.name, body.email, body.photo, user["id"]))
        except INTEGRITY_ERRORS as e:
            raise HTTPException(409, "Email sudah digunakan.") from e
        return public_account(db.execute("SELECT * FROM admin_accounts WHERE id=?", (user["id"],)).fetchone())


@router.put("/auth/password", status_code=204)
def update_password(body: PasswordChange, response: Response, user=Depends(require_session)):
    with closing(connect()) as db, transaction(db):
        row = db.execute("SELECT salt,hash FROM admin_accounts WHERE id=?", (user["id"],)).fetchone()
        if not hmac.compare_digest(digest(body.current, row["salt"]), row["hash"]):
            raise HTTPException(422, "Password saat ini tidak cocok.")
        salt = secrets.token_bytes(16)
        db.execute("UPDATE admin_accounts SET salt=?,hash=?,password_changed_at=CURRENT_TIMESTAMP WHERE id=?", (salt, digest(body.newPassword, salt), user["id"]))
        db.execute("DELETE FROM admin_sessions WHERE account=?", (user["id"],))
    response.delete_cookie(SESSION_COOKIE, httponly=True, samesite="strict", secure=cookie_secure())


@router.get("/superadmin/akun", dependencies=[Depends(require_superadmin)])
def accounts(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with closing(connect()) as db:
        return [public_account(row) for row in db.execute("SELECT * FROM admin_accounts WHERE role='admin' ORDER BY created,id")]


@router.post("/superadmin/akun", status_code=201, dependencies=[Depends(require_superadmin)])
def create_account(body: AccountEdit):
    if not body.password:
        raise HTTPException(422, "Password awal wajib diisi.")
    key = secrets.token_hex(16)
    salt = secrets.token_bytes(16)
    with closing(connect()) as db, transaction(db):
        try:
            db.execute("""INSERT INTO admin_accounts(id,name,email,role,active,salt,hash,password_changed_at)
                       VALUES(?,?,?,'admin',?,?,?,CURRENT_TIMESTAMP)""",
                       (key, body.name, body.email, body.active, salt, digest(body.password, salt)))
        except INTEGRITY_ERRORS as e:
            raise HTTPException(409, "Email sudah digunakan.") from e
        return public_account(db.execute("SELECT * FROM admin_accounts WHERE id=?", (key,)).fetchone())


@router.put("/superadmin/akun/{key}")
def edit_account(key: str, body: AccountEdit, user=Depends(require_superadmin)):
    with closing(connect()) as db, transaction(db):
        previous = db.execute("SELECT active FROM admin_accounts WHERE id=? AND role='admin'", (key,)).fetchone()
        if previous is None:
            raise HTTPException(404, "Akun Admin tidak ditemukan.")
        try:
            db.execute("UPDATE admin_accounts SET name=?,email=?,active=? WHERE id=? AND role='admin'",
                                (body.name, body.email, body.active, key))
        except INTEGRITY_ERRORS as e:
            raise HTTPException(409, "Email sudah digunakan.") from e
        if body.password:
            salt = secrets.token_bytes(16)
            db.execute("UPDATE admin_accounts SET salt=?,hash=?,password_changed_at=CURRENT_TIMESTAMP WHERE id=?", (salt, digest(body.password, salt), key))
        if not body.active or body.password:
            db.execute("DELETE FROM admin_sessions WHERE account=?", (key,))
        if previous["active"] and not body.active:
            record_activity(db, user, category="Akun Admin", action="Nonaktifkan akun Admin",
                            target_id=key, target_name=body.name)
        return public_account(db.execute("SELECT * FROM admin_accounts WHERE id=?", (key,)).fetchone())
