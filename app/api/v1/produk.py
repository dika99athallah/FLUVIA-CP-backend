import json
import os
from contextlib import closing
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from app.database.storage import connect, is_postgres, json_value, order_column, transaction
from app.core.akses_transaksi import require_admin
from . import router as orders
from .pengaturan_stok import minimum_stock

router = APIRouter(prefix="/api/v1", tags=["Katalog"])
CATEGORY = {"Bibit": "bibit", "Pakan": "pakan", "Vitamin": "vitamin", "Obat Ikan": "obat"}


class Product(BaseModel):
    name: str = Field(min_length=1, max_length=240, pattern=r"\S")
    category: Literal["Bibit", "Pakan", "Vitamin", "Obat Ikan"]
    price: int = Field(ge=0, le=1_000_000_000)
    stock: int = Field(ge=0, le=1_000_000_000)
    unit: str = Field(min_length=1, max_length=60, pattern=r"\S")
    minimum: int | None = Field(default=None, ge=0)
    minOrder: int = Field(ge=1)
    step: int = Field(ge=1)
    active: bool
    imageUrl: str | None = Field(default=None, max_length=1_100_000, pattern=r"^(/images/|data:image/(jpeg|png|webp);base64,)")
    description: str = Field(default="", max_length=20000)
    revision: int = Field(default=0, ge=0)


def log_stock(db, key, before, after, jenis, catatan):
    if before == after:
        return
    db.execute("""INSERT INTO mutasi_stok(produk,sebelum,sesudah,jenis,catatan)
                  VALUES(?,?,?,?,?)""", (key, before, after, jenis, catatan))


def seed(db):
    if not is_postgres(db):
        db.execute("""CREATE TABLE IF NOT EXISTS katalog_produk(
            id TEXT PRIMARY KEY, data TEXT NOT NULL, stock INTEGER NOT NULL CHECK(stock>=0),
            revision INTEGER NOT NULL DEFAULT 1, updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        db.execute("""CREATE TABLE IF NOT EXISTS mutasi_stok(id INTEGER PRIMARY KEY, produk TEXT NOT NULL,
               sebelum INTEGER NOT NULL, sesudah INTEGER NOT NULL, jenis TEXT NOT NULL, catatan TEXT NOT NULL,
               dibuat TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    if db.execute("SELECT 1 FROM katalog_produk LIMIT 1").fetchone():
        return
    products = json.loads(Path(__file__).with_name("produk_awal.json").read_text(encoding="utf8"))
    source = os.getenv("FLUVIA_KATALOG_JSON")
    if source:
        categories = {v:k for k,v in CATEGORY.items()}
        products = [{"id":p["id"],"nama":p["nama"],"kategori":categories[p["kategori"]],"stok":p["stok"],
                     "harga":p["harga"],"satuanStok":p["satuan"],"minimum":p["minimum"],"step":p["step"],
                     "spesifikasi":p["keterangan"],"aktif":p.get("aktif",True)}
                    for p in json.loads(Path(source).read_text(encoding="utf-8-sig"))]
    for p in products:
        record = dict(name=p["nama"], category=p["kategori"], price=p["harga"], unit=p["satuanStok"],
                      minOrder=p["minimum"], step=p["step"], minimum=None, active=p.get("aktif",True),
                      description="\n\n".join(p.get("deskripsi",[])), imageUrl=p.get("img"),
                      metadata={k:p[k] for k in ("spesifikasi","grosir","luarJawa","kegunaan","aturanPakaiLabel","aturanPakai") if k in p})
        db.execute("INSERT INTO katalog_produk(id,data,stock) VALUES(?,?,?) ON CONFLICT(id) DO NOTHING",
                   (p["id"],json.dumps(record,ensure_ascii=False),p["stok"]))


def record(row):
    key, data, stock, revision, updated = (row[field] for field in ("id", "data", "stock", "revision", "updated"))
    return dict(json.loads(data), id=key, stock=stock, revision=revision, lastUpdated=updated)


def public(p):
    return {**p.get("metadata",{}), "id":p["id"], "nama":p["name"], "kategori":p["category"],
            "spesifikasi":p.get("metadata",{}).get("spesifikasi",""), "harga":p["price"], "stok":p["stock"],
            "satuanStok":p["unit"], "satuanHarga":p["unit"], "minimum":p["minOrder"], "step":p["step"],
            "img":p.get("imageUrl"), "deskripsi":p["description"].split("\n\n") if p["description"] else None}


def katalog():
    with closing(connect(orders.DB_PATH)) as db, transaction(db):
        seed(db)
        return [record(r) for r in db.execute(f"SELECT * FROM katalog_produk ORDER BY {order_column(db)}")]


@router.get("/produk")
def produk(response: Response):
    response.headers["Cache-Control"]="no-store"
    return [public(p) for p in katalog() if p["active"]]


@router.get("/admin/produk", dependencies=[Depends(require_admin)])
def daftar(response: Response):
    response.headers["Cache-Control"]="no-store"
    return katalog()


def save(p, key=None):
    creating = key is None
    key = key or "p-"+uuid4().hex
    data = p.model_dump(exclude={"stock","revision"})
    with closing(connect(orders.DB_PATH)) as db, transaction(db):
        seed(db)
        if creating:
            if "minimum" not in p.model_fields_set:
                data["minimum"] = minimum_stock(db)
            db.execute("INSERT INTO katalog_produk(id,data,stock) VALUES(?,?,?)",(key,json.dumps(data),p.stock))
        else:
            row=db.execute("SELECT * FROM katalog_produk WHERE id=?",(key,)).fetchone()
            if not row:
                raise HTTPException(404,"Produk tidak ditemukan.")
            old=record(row)
            if old["revision"] != p.revision:
                raise HTTPException(409,"Harga atau stok sudah berubah. Tutup form lalu muat ulang produk.")
            data["metadata"]=old.get("metadata",{})
            db.execute("UPDATE katalog_produk SET data=?,stock=?,revision=revision+1,updated=CURRENT_TIMESTAMP WHERE id=?",
                       (json.dumps(data),p.stock,key))
        log_stock(db, key, 0 if creating else old["stock"], p.stock,
                  "Saldo awal" if creating else ("Stok masuk" if p.stock > old["stock"] else "Koreksi stok"), "Admin")
        return record(db.execute("SELECT * FROM katalog_produk WHERE id=?",(key,)).fetchone())


@router.post("/admin/produk",status_code=201,dependencies=[Depends(require_admin)])
def tambah(p: Product):
    return save(p)


@router.put("/admin/produk/{key}",dependencies=[Depends(require_admin)])
def edit(key: str,p: Product):
    return save(p,key)


def reserve(db, items):
    seed(db)
    seen=set()
    result=[]
    for item in items:
        row=db.execute("SELECT * FROM katalog_produk WHERE id=?",(item.id,)).fetchone()
        p=record(row) if row else None
        if not p or not p["active"] or not p["price"]:
            raise HTTPException(422,"Produk belum tersedia untuk dibeli.")
        if item.id in seen or not p["minOrder"]<=item.qty<=p["stock"] or (item.qty-p["minOrder"])%p["step"]:
            raise HTTPException(422,"Jumlah tidak sesuai minimum, kelipatan, atau stok terbaru.")
        if item.harga is not None and item.harga != p["price"]:
            raise HTTPException(422,"Harga berubah. Hapus produk dari keranjang dan tambahkan kembali dari katalog.")
        seen.add(item.id)
        db.execute("UPDATE katalog_produk SET stock=stock-?,revision=revision+1,updated=CURRENT_TIMESTAMP WHERE id=?",(item.qty,item.id))
        result.append(dict(id=item.id,nama=p["name"],kategori=CATEGORY[p["category"]],harga=p["price"],qty=item.qty,
                           satuan=p["unit"],keterangan=p.get("metadata",{}).get("spesifikasi",""),gambar=p.get("imageUrl")))
    return result

@router.get("/admin/produk/riwayat",dependencies=[Depends(require_admin)])
def riwayat(response: Response):
    response.headers["Cache-Control"]="no-store"
    with closing(connect(orders.DB_PATH)) as db, transaction(db):
        seed(db)
        name = json_value(db, "k.data", "name")
        return [dict(r) for r in db.execute(f"""
            SELECT m.id, m.dibuat, {name} AS nama,
                   m.sebelum,m.sesudah,m.jenis,m.catatan
            FROM mutasi_stok m JOIN katalog_produk k ON k.id=m.produk
            ORDER BY m.id DESC LIMIT 100""")]
