from contextlib import closing
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from app.database.storage import has_table, is_postgres, json_value, transaction
from app.core.akses_transaksi import connect, require_admin, require_superadmin
from app.database.system_settings import SystemSettings, read_settings, write_settings

router = APIRouter(prefix="/api/v1", tags=["Pengaturan sistem"])
SCOPES = {
    "Profil Sistem": ("system", "business"),
    "Pengaturan Notifikasi": ("notifications", "stockAlert"),
    "Informasi Umum": ("email", "whatsapp", "address"),
    "Keamanan & Kebijakan Password": ("passwordPolicy", "passwordInterval", "passwordReminder", "forcePasswordChange"),
}


class Update(BaseModel):
    section: Literal["Profil Sistem", "Pengaturan Notifikasi", "Informasi Umum", "Keamanan & Kebijakan Password"]
    settings: SystemSettings


def whatsapp_digits(value):
    number = "".join(c for c in value if c.isascii() and c.isdigit())
    if number.startswith("0"):
        number = "62" + number[1:]
    return number if number.startswith("62") and 10 <= len(number) <= 15 else ""


@router.get("/superadmin/pengaturan", dependencies=[Depends(require_superadmin)])
def settings(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with closing(connect()) as db:
        return read_settings(db)


@router.put("/superadmin/pengaturan", dependencies=[Depends(require_superadmin)])
def save_settings(body: Update):
    fields = SCOPES[body.section]
    if body.section == "Informasi Umum" and not whatsapp_digits(body.settings.whatsapp):
        raise HTTPException(422, "Gunakan nomor WhatsApp Indonesia yang valid.")
    with closing(connect()) as db, transaction(db):
        current = read_settings(db)
        updated = current.model_copy(update=body.settings.model_dump(include=set(fields)))
        write_settings(db, updated)
        if updated.passwordPolicy and not current.passwordPolicy:
            db.execute("""UPDATE admin_accounts SET password_changed_at =
                        COALESCE(password_changed_at,CURRENT_TIMESTAMP) WHERE role='admin'""")
        return updated


@router.get("/pengaturan/info")
def public_info(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with closing(connect()) as db:
        defaults = SystemSettings()
        settings = read_settings(db)
        info = settings.model_dump(include={"system", "business", "email", "whatsapp", "address"})
        if has_table(db, "website_content"):
            phone = json_value(db, "published", "footer", "phone")
            address = json_value(db, "published", "footer", "address")
            footer = db.execute(f"""SELECT {phone} AS phone, {address} AS address
                                   FROM website_content WHERE id=1""").fetchone()
            if footer and settings.whatsapp == defaults.whatsapp and whatsapp_digits(footer["phone"] or ""):
                info["whatsapp"] = footer["phone"]
            if footer and settings.address == defaults.address and footer["address"]:
                info["address"] = footer["address"]
        info["whatsappNumber"] = whatsapp_digits(info["whatsapp"])
        return info


@router.get("/admin/pengaturan/notifikasi", dependencies=[Depends(require_admin)])
def notifications(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with closing(connect()) as db:
        settings = read_settings(db)
        pending = 0
        low_stock = 0
        if settings.notifications and has_table(db, "pesanan"):
            status = json_value(db, "data", "status")
            pending = db.execute(f"""SELECT count(*) FROM pesanan
                WHERE {status}='menunggu_konfirmasi'""").fetchone()[0]
        if settings.stockAlert and has_table(db, "katalog_produk"):
            active = json_value(db, "data", "active")
            if is_postgres(db):
                active = f"CAST(({active}) AS BOOLEAN)"
            minimum = json_value(db, "data", "minimum")
            low_stock = db.execute(f"""SELECT count(*) FROM katalog_produk
                WHERE {active} AND (stock=0 OR stock<CAST(({minimum}) AS BIGINT))""").fetchone()[0]
        return {"notifications": settings.notifications, "stockAlert": settings.stockAlert,
                "pendingOrders": pending, "lowStockProducts": low_stock}
