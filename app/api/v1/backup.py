"""Backup dan uji pemulihan ke database terpisah."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.database.storage import engine
from app.core import akses_transaksi as auth
from app.database import postgres_backup

router = APIRouter(
    prefix="/api/v1/superadmin/backup",
    dependencies=[Depends(auth.require_superadmin)],
    tags=["Backup dan pemulihan"],
)
REQUIRED_TABLES = {"admin_accounts"}
DATA_TABLES = ("pesanan", "katalog_produk", "aktivitas_admin", "admin_accounts", "customer_feedback")


class RestoreCheck(BaseModel):
    nomor: str = Field(default="", max_length=80)


def directory():
    root = auth.DB.parent / "backups"
    return root / "postgres" if engine() == "postgresql" else root


def file_extension():
    return ".dump" if engine() == "postgresql" else ".sqlite3"


def open_readonly(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}


def validate(db):
    if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
        raise ValueError("Pemeriksaan integritas database gagal.")
    if not REQUIRED_TABLES <= tables(db):
        raise ValueError("File ini tidak berisi skema database FLUVIA.")


def snapshot(source, target, *, export=False):
    deadline = time.monotonic() + 20

    def check_progress(status, remaining, total):
        if remaining and time.monotonic() > deadline:
            raise TimeoutError("Database sedang sibuk. Coba ulangi.")

    with closing(open_readonly(source)) as current, closing(sqlite3.connect(target)) as copy:
        current.backup(copy, pages=256, progress=check_progress, sleep=0.05)
        with copy:
            validate(copy)
            if export and "admin_sessions" in tables(copy):
                copy.execute("DELETE FROM admin_sessions")
        if export:
            copy.execute("VACUUM")


def locate(key: UUID):
    path = directory() / f"fluvia-{key.hex}{file_extension()}"
    if not path.is_file():
        raise HTTPException(404, "Backup tidak ditemukan.")
    return path


def describe(path):
    info = path.stat()
    key = UUID(hex=path.stem.removeprefix("fluvia-"))
    return {
        "id": str(key),
        "filename": path.name,
        "bytes": info.st_size,
        "createdAt": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(),
    }


@router.get("")
def list_backups(response: Response):
    response.headers["Cache-Control"] = "no-store"
    backups = []
    for path in directory().glob(f"fluvia-*{file_extension()}"):
        try:
            backups.append(describe(path))
        except (FileNotFoundError, ValueError):
            continue
    return sorted(backups, key=lambda item: item["createdAt"], reverse=True)


@router.post("", status_code=201)
def create_backup(response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        root = directory()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = root / f"fluvia-{uuid4().hex}{file_extension()}"
        with TemporaryDirectory(dir=root, prefix="pending-") as temp:
            scratch = Path(temp) / ("backup" + file_extension())
            if engine() == "postgresql":
                postgres_backup.export(scratch)
            else:
                snapshot(auth.DB, scratch, export=True)
            scratch.replace(target)
        return describe(target)
    except (OSError, sqlite3.Error, ValueError) as error:
        raise HTTPException(503, "Backup gagal dibuat. Periksa ruang penyimpanan dan coba lagi.") from error


@router.get("/{key}/unduh")
def download(key: UUID):
    path = locate(key)
    return FileResponse(path, filename=path.name, media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.post("/{key}/uji")
def check_restore(key: UUID, body: RestoreCheck, response: Response):
    response.headers["Cache-Control"] = "no-store"
    source = locate(key)
    if engine() == "postgresql":
        try:
            return postgres_backup.verify(source, body.nomor.strip().upper().lstrip("#"), DATA_TABLES)
        except (ValueError, KeyError, IndexError) as error:
            raise HTTPException(422, "Uji pemulihan PostgreSQL gagal. Pastikan database fluvia_restore_uji sudah disiapkan dan kosong.") from error
    with TemporaryDirectory(prefix="fluvia-restore-") as temp:
        restored = Path(temp) / "restore.sqlite3"
        try:
            snapshot(source, restored)
            with closing(open_readonly(restored)) as db:
                available = tables(db)
                counts = {
                    table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    if table in available else 0
                    for table in DATA_TABLES
                }
                order = None
                if body.nomor.strip() and "pesanan" in available:
                    row = db.execute("SELECT nomor, data FROM pesanan WHERE nomor=?",
                                     (body.nomor.strip().upper().lstrip("#"),)).fetchone()
                    if row:
                        import json
                        data = json.loads(row[1])
                        order = {"nomor": row[0], "total": data["total"],
                                 "verifiedAmount": data.get("verifiedAmount", 0), "status": data["status"]}
        except (OSError, sqlite3.Error, ValueError, KeyError) as error:
            raise HTTPException(422, "Salinan gagal diverifikasi atau file backup rusak.") from error
    return {"integrity": "ok", "counts": counts, "order": order}


def restore_download():
    parser = argparse.ArgumentParser(description="Pulihkan backup FLUVIA ke file SQLite baru.")
    parser.add_argument("backup", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        with TemporaryDirectory(dir=args.output.resolve().parent, prefix="fluvia-restore-") as temp:
            restored = Path(temp) / "restore.sqlite3"
            snapshot(args.backup, restored, export=True)
            # Hard link dibuat atomik dan gagal jika tujuan sudah ada.
            args.output.hardlink_to(restored)
    except FileExistsError:
        parser.exit(1, "Tujuan sudah ada. Pilih nama file baru.\n")
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"Pemulihan gagal: {error}\n")
    print(f"Database hasil pemulihan siap: {args.output.resolve()}")


if __name__ == "__main__":
    restore_download()
