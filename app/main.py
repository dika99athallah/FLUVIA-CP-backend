import os

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from app.database.storage import DATABASE_ERRORS, check_connection, engine
from app.api.v1.aktivitas import router as aktivitas_router
from app.api.v1.auth import router as auth_router
from app.api.v1.backup import router as backup_router
from app.api.v1.dashboard import router as dashboard_router
from app.api.v1.feedback import router as feedback_router
from app.api.v1.konten import router as konten_router
from app.api.v1.pengaturan import router as settings_router
from app.api.v1.pengaturan_stok import router as pengaturan_stok_router
from app.api.v1.produk import router as produk_router
from app.api.v1.router import router
from app.api.v1.transaksi import router as transaksi_router

app = FastAPI(title="FLUVIA API")
for api in (router, transaksi_router, produk_router, auth_router, feedback_router, konten_router, aktivitas_router, pengaturan_stok_router, backup_router, settings_router, dashboard_router):
    app.include_router(api)


@app.middleware("http")
async def protect_browser_writes(request: Request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        allowed = os.getenv("FLUVIA_ALLOWED_ORIGINS",
            "http://localhost:3000,http://127.0.0.1:3000,http://localhost:8000,http://127.0.0.1:8000")
        if origin and origin not in {value.strip() for value in allowed.split(",")}:
            return JSONResponse({"detail":"Asal request tidak diizinkan."}, status_code=403)
    return await call_next(request)


@app.get("/health")
def health():
    return {"status": "ok"}



@app.get("/health/db")
def database_health():
    try:
        check_connection()
        return {"status": "ok", "engine": engine()}
    except DATABASE_ERRORS as error:
        raise HTTPException(503, "Koneksi database atau skema belum siap.") from error
