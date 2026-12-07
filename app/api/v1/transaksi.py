import json
import sqlite3
from contextlib import closing
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from app.core.akses_transaksi import require_admin
from . import router as orders
from .aktivitas import record_activity

router = APIRouter(prefix="/api/v1/admin/pesanan", dependencies=[Depends(require_admin)], tags=["Transaksi admin"])
NEXT = {"pembayaran_diverifikasi": "diproses", "diproses": "siap_dikirim", "siap_dikirim": "selesai"}


class Perubahan(BaseModel):
    aksi: Literal["konfirmasi", "verifikasi", "lanjut", "batalkan"]
    statusAwal: str
    nominalAwal: int = Field(ge=0)
    totalTerverifikasi: int | None = Field(default=None, ge=0, strict=True)


@router.get("")
def daftar(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with closing(sqlite3.connect(orders.DB_PATH)) as db:
        orders.siapkan_tabel(db)
        return [orders.detail_pesanan(json.loads(data), dibuat) for data, dibuat in
                db.execute("SELECT data, dibuat FROM pesanan ORDER BY dibuat DESC, rowid DESC")]


@router.patch("/{nomor}")
def ubah(nomor: str, perubahan: Perubahan, response: Response, user=Depends(require_admin)):
    response.headers["Cache-Control"] = "no-store"
    with closing(sqlite3.connect(orders.DB_PATH)) as db, db:
        orders.siapkan_tabel(db)
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT data, dibuat FROM pesanan WHERE nomor=?", (nomor,)).fetchone()
        if not row:
            raise HTTPException(404, "Pesanan tidak ditemukan.")
        data = json.loads(row[0])
        status = data["status"]
        paid = data.get("verifiedAmount", 0)
        if (status, paid) != (perubahan.statusAwal, perubahan.nominalAwal):
            raise HTTPException(409, "Pesanan sudah berubah. Muat ulang daftar.")
        if status in ("selesai", "dibatalkan"):
            raise HTTPException(409, "Pesanan sudah ditutup.")
        if perubahan.aksi == "konfirmasi":
            if status != "menunggu_konfirmasi":
                raise HTTPException(409, "Pesanan ini sudah melewati tahap konfirmasi.")
            data["status"] = "menunggu_pembayaran"
            data["confirmationSent"] = True
        elif perubahan.aksi == "verifikasi":
            if status == "menunggu_konfirmasi":
                raise HTTPException(409, "Konfirmasikan pesanan sebelum memverifikasi pembayaran.")
            value = perubahan.totalTerverifikasi
            if value is None or not paid < value <= data["total"]:
                raise HTTPException(422, "Total terverifikasi harus bertambah dan tidak melebihi nilai pesanan.")
            data["verifiedAmount"] = value
            if status == "menunggu_pembayaran" and value >= data["dibayarSekarang"]:
                data["status"] = "pembayaran_diverifikasi"
        elif perubahan.aksi == "batalkan":
            if paid or status not in ("menunggu_konfirmasi", "menunggu_pembayaran"):
                raise HTTPException(409, "Pembatalan hanya tersedia sebelum pembayaran diverifikasi.")
            if data.get("stokDipesan"):
                from .produk import log_stock, seed
                seed(db)
                for item in data["items"]:
                    db.execute("UPDATE katalog_produk SET stock=stock+?,revision=revision+1,updated=CURRENT_TIMESTAMP WHERE id=?",
                               (item["qty"], item["id"]))
                    after = db.execute("SELECT stock FROM katalog_produk WHERE id=?", (item["id"],)).fetchone()[0]
                    log_stock(db, item["id"], after-item["qty"], after, "Pembatalan", nomor)
                data["stokDipesan"] = False
            data["status"] = "dibatalkan"
        else:
            if status not in NEXT or (status == "diproses" and paid != data["total"]):
                raise HTTPException(409, "Periksa tahap pesanan dan pelunasan sebelum pengiriman.")
            data["status"] = NEXT[status]
        db.execute("UPDATE pesanan SET data=? WHERE nomor=?", (json.dumps(data, ensure_ascii=False), nomor))
        if perubahan.aksi == "konfirmasi":
            record_activity(db, user, category="Pesanan", action="Konfirmasi pesanan", target_id=nomor)
        elif perubahan.aksi == "verifikasi":
            verified = data["verifiedAmount"]
            record_activity(db, user, category="Pesanan", action="Verifikasi transfer",
                            target_id=nomor, amount=verified - paid, verified_total=verified)
        elif perubahan.aksi == "batalkan":
            record_activity(db, user, category="Pesanan", action="Batalkan pesanan", target_id=nomor)
        else:
            label = {"diproses": "Proses pesanan", "siap_dikirim": "Tandai siap dikirim", "selesai": "Selesaikan pesanan"}
            record_activity(db, user, category="Pesanan", action=label[data["status"]], target_id=nomor)
        return orders.detail_pesanan(data, row[1])


@router.get("/ringkasan")
def ringkasan(response: Response, mulai: date | None = None, sampai: date | None = None):
    if mulai and sampai and mulai > sampai:
        raise HTTPException(422, "Rentang tanggal tidak valid.")
    response.headers["Cache-Control"] = "no-store"
    with closing(sqlite3.connect(orders.DB_PATH)) as db:
        orders.siapkan_tabel(db)
        row = db.execute("""
            SELECT COUNT(*),
                   COALESCE(SUM(CASE WHEN json_extract(data,'$.status')='dibatalkan' THEN 1 ELSE 0 END),0),
                   COALESCE(SUM(CASE WHEN json_extract(data,'$.status')!='dibatalkan' THEN json_extract(data,'$.total') ELSE 0 END),0),
                   COALESCE(SUM(json_extract(data,'$.verifiedAmount')),0)
            FROM pesanan WHERE date(dibuat,'+7 hours') BETWEEN ? AND ?
        """, (str(mulai or date.min), str(sampai or date.max))).fetchone()
    return dict(jumlah=row[0], batal=row[1], nilai=row[2], diterima=row[3])
