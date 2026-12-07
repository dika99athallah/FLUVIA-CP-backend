from contextlib import closing

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from app.database.storage import is_postgres, transaction
from app.core.akses_transaksi import connect, require_admin, require_superadmin

router = APIRouter(prefix="/api/v1/admin/pengaturan/stok", tags=["Pengaturan stok"])
DEFAULT_MINIMUM_STOCK = 10


class StockSettings(BaseModel):
    minimumStock: int = Field(ge=0, le=1_000_000_000, strict=True)


def prepare(db):
    if is_postgres(db):
        return
    db.execute("""CREATE TABLE IF NOT EXISTS pengaturan_stok(
        id INTEGER PRIMARY KEY CHECK(id = 1),
        minimum_stock INTEGER NOT NULL CHECK(minimum_stock >= 0)
    )""")


def minimum_stock(db):
    prepare(db)
    saved = db.execute("SELECT minimum_stock FROM pengaturan_stok WHERE id=1").fetchone()
    return saved[0] if saved else DEFAULT_MINIMUM_STOCK


@router.get("", response_model=StockSettings, dependencies=[Depends(require_admin)])
def stock_settings(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with closing(connect()) as db:
        return StockSettings(minimumStock=minimum_stock(db))


@router.put("", response_model=StockSettings, dependencies=[Depends(require_superadmin)])
def save_stock_settings(settings: StockSettings):
    with closing(connect()) as db, transaction(db):
        prepare(db)
        db.execute("""INSERT INTO pengaturan_stok(id,minimum_stock) VALUES(1,?)
                   ON CONFLICT(id) DO UPDATE SET minimum_stock=excluded.minimum_stock""",
                   (settings.minimumStock,))
    return settings
