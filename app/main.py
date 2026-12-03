from fastapi import FastAPI
from app.api.v1.router import router

app = FastAPI(title="FLUVIA API")
from app.api.v1.transaksi import router as transaksi_router

app.include_router(router)
app.include_router(transaksi_router)
from app.api.v1.produk import router as produk_router
app.include_router(produk_router)


@app.get("/health")
def health():
    return {"status": "ok"}
