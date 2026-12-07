"""Jalankan FastAPI lokal dengan PostgreSQL dan password yang dimasukkan di terminal."""

import argparse
import os
from getpass import getpass

import uvicorn

from app.database.storage import DATABASE_ERRORS, check_connection


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    os.environ["FLUVIA_DB_ENGINE"] = "postgresql"
    if not os.getenv("PGPASSWORD"):
        os.environ["PGPASSWORD"] = getpass("Password PostgreSQL fluvia_app: ")
    try:
        check_connection()
    except DATABASE_ERRORS as error:
        parser.exit(1, f"Koneksi atau skema PostgreSQL gagal. Periksa password dan database yang dipilih.\n{error}\n")

    print("Koneksi PostgreSQL dan tabel FLUVIA siap.")
    uvicorn.run("app.main:app", host="127.0.0.1", port=args.port, reload=True)


if __name__ == "__main__":
    main()
