import json
from contextlib import closing
from pathlib import Path
from typing import Annotated, Literal
from secrets import randbelow
from uuid import UUID
from hashlib import sha256

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field, StringConstraints
from app.database.storage import connect, is_postgres, transaction


router = APIRouter(prefix="/api/v1", tags=["Pesanan"])
DB_PATH = Path(__file__).resolve().parents[3] / "fluvia.sqlite3"
Teks = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Pelanggan(BaseModel):
    nama: Teks
    whatsapp: str = Field(pattern=r"^(0|62)[0-9]{9,13}$")
    alamat: Teks
    kota: Teks
    provinsi: Teks
    area: Literal["Pulau Jawa", "Luar Pulau Jawa"]
    catatan: str = ""


class ItemPesanan(BaseModel):
    harga: int | None = Field(default=None, ge=0)
    id: Teks
    qty: int = Field(ge=1, strict=True)


class Pesanan(BaseModel):
    requestId: UUID | None = None
    customer: Pelanggan
    items: list[ItemPesanan] = Field(min_length=1, max_length=100)
    paymentMethod: Literal["dp", "lunas"]


def siapkan_tabel(db):
    if is_postgres(db):
        return
    db.execute("""
        CREATE TABLE IF NOT EXISTS pesanan (
            nomor TEXT PRIMARY KEY,
            data TEXT NOT NULL,
            dibuat TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)


@router.post("/pesanan", status_code=201)
def buat_pesanan(pesanan: Pesanan):
    from .produk import reserve, log_stock
    with closing(connect(DB_PATH)) as db, transaction(db):
        siapkan_tabel(db)
        request_id = str(pesanan.requestId) if pesanan.requestId else None
        if request_id:
            if not is_postgres(db):
                db.execute("CREATE TABLE IF NOT EXISTS checkout_request(id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, hasil TEXT NOT NULL)")
            fingerprint = sha256(pesanan.model_dump_json().encode()).hexdigest()
            previous = db.execute("SELECT fingerprint,hasil FROM checkout_request WHERE id=?", (request_id,)).fetchone()
            if previous:
                if previous[0] != fingerprint:
                    raise HTTPException(409, "Data checkout sudah berubah.")
                return json.loads(previous[1])
        items = reserve(db, pesanan.items)
        total = sum(i["qty"] * i["harga"] for i in items)
        bibit = sum(i["qty"] * i["harga"] for i in items if i["kategori"] == "bibit")
        if pesanan.paymentMethod == "dp" and not bibit:
            raise HTTPException(422, "DP hanya tersedia untuk pesanan bibit.")
        uses_dp = pesanan.paymentMethod == "dp"
        bayar = total - bibit + (bibit + 1) // 2 if uses_dp else total
        hasil = {
            "status": "menunggu_konfirmasi",
            "total": total,
            "dibayarSekarang": bayar,
            "dpPercentage": 50 if uses_dp else None,
            "sisa": total - bayar,
        }
        for _ in range(32):
            digits = f"{randbelow(100_000_000):08d}"
            nomor = f"FLV-{digits[:4]}-{digits[4:]}"
            hasil["nomor"] = nomor
            data = {**pesanan.model_dump(exclude={"requestId"}), **hasil, "stokDipesan": True, "items": items, "totalBibit": bibit, "totalPendukung": total-bibit}
            cursor = db.execute(
                "INSERT INTO pesanan (nomor, data) VALUES (?, ?) ON CONFLICT(nomor) DO NOTHING",
                (nomor, json.dumps(data, ensure_ascii=False)),
            )
            if cursor.rowcount == 1:
                break
        else:
            raise HTTPException(503, "Nomor pesanan belum tersedia. Coba lagi.")
        for item in items:
            after = db.execute("SELECT stock FROM katalog_produk WHERE id=?", (item["id"],)).fetchone()[0]
            log_stock(db, item["id"], after + item["qty"], after, "Checkout", nomor)
        hasil.update(items=items, totalBibit=bibit, totalPendukung=total-bibit)
        if request_id:
            db.execute("INSERT INTO checkout_request VALUES(?,?,?)", (request_id, fingerprint, json.dumps(hasil)))
    return hasil

class PencarianPesanan(BaseModel):
    nomor: Teks
    wa: str = Field(pattern=r"^(0|62)[0-9]{9,13}$")


def wa_baku(wa: str) -> str:
    return "62" + wa[1:] if wa.startswith("0") else wa


@router.post("/pesanan/status")
def cek_status(pencarian: PencarianPesanan, response: Response):
    nomor = pencarian.nomor.upper().lstrip("#")
    with closing(connect(DB_PATH)) as db:
        siapkan_tabel(db)
        row = db.execute("SELECT data, dibuat FROM pesanan WHERE nomor = ?", (nomor,)).fetchone()

    pesanan = json.loads(row[0]) if row else None
    if not pesanan or wa_baku(pesanan["customer"]["whatsapp"]) != wa_baku(pencarian.wa):
        raise HTTPException(404, "Nomor pesanan atau WhatsApp tidak cocok.")

    response.headers["Cache-Control"] = "no-store"
    return detail_pesanan(pesanan, row[1])


def detail_pesanan(pesanan, dibuat):
    items = pesanan["items"]
    if "harga" not in items[0]:
        # Pesanan sebelum snapshot katalog hanya berisi bibit patin.
        item, = items
        items = [{**item, "nama": "Bibit Patin 3–5 Inci", "kategori": "bibit",
                  "harga": pesanan["total"] // item["qty"], "satuan": "ekor", "keterangan": "Ukuran 3–5 inci"}]
    return {**pesanan, "items": items, "tanggal": dibuat.replace(" ", "T") + "Z",
            "whatsapp": wa_baku(pesanan["customer"]["whatsapp"]),
            "totalBibit": pesanan.get("totalBibit", pesanan["total"]), "totalPendukung": pesanan.get("totalPendukung", 0),
            "verifiedAmount": pesanan.get("verifiedAmount", 0), "confirmationSent": pesanan.get("confirmationSent", False)}
