"""Impor salinan database FLUVIA ke PostgreSQL uji lokal."""

import argparse
from contextlib import closing
from getpass import getpass
import io
import json
import os
from pathlib import Path
import re
from shutil import which
import sqlite3
import subprocess

TABLES = {
    "admin_accounts": "id name email role active salt hash photo created last_login password_changed_at",
    "akses_transaksi": "id salt hash",
    "pesanan": "nomor data dibuat",
    "checkout_request": "id fingerprint hasil",
    "katalog_produk": "id data stock revision updated",
    "mutasi_stok": "id produk sebelum sesudah jenis catatan dibuat",
    "aktivitas_admin": "id actor_id actor_name actor_role category action target_id target_name amount verified_total occurred_at",
    "customer_feedback": "id name comment rating status submitted publish_consent",
    "website_content": "id draft published revision",
    "pengaturan_stok": "id minimum_stock",
    "pengaturan_sistem": "id data",
}
REQUIRED = {"pesanan", "katalog_produk", "admin_accounts"}
OPTIONAL_LEGACY_COLUMNS = {
    ("admin_accounts", "password_changed_at"): "NULL",
}
IDENTITY_TABLES = ("mutasi_stok", "aktivitas_admin", "customer_feedback")
SCHEMA = Path(__file__).resolve().parents[1] / "app" / "database" / "postgres.sql"


def find_psql():
    binary_dir = os.getenv("FLUVIA_PG_BIN")
    if binary_dir:
        executable = Path(binary_dir) / ("psql.exe" if os.name == "nt" else "psql")
        if executable.is_file():
            return str(executable)
    return which("psql")


def table_rows(db, name, columns):
    existing = {row[1] for row in db.execute(f"PRAGMA table_info({name})")}
    selection = []
    for col in columns:
        if col in existing:
            selection.append(col)
        elif (name, col) in OPTIONAL_LEGACY_COLUMNS:
            selection.append(OPTIONAL_LEGACY_COLUMNS[name, col])
        else:
            raise ValueError(f"Kolom {name}.{col} belum tersedia di salinan SQLite.")
    return db.execute(f"SELECT {', '.join(selection)} FROM {name} ORDER BY rowid")


def copy_field(value):
    if value is None:
        return r"\N"
    value = "\\x" + value.hex() if isinstance(value, bytes) else str(value)
    if "\x00" in value:
        raise ValueError("Backup berisi karakter NUL yang tidak didukung kolom PostgreSQL.")
    return value.replace("\\", "\\\\").replace("\t", r"\t").replace("\n", r"\n").replace("\r", r"\r")


def prepare(path, number, include_data):
    counts = dict.fromkeys(TABLES, 0)
    sql = io.StringIO()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            raise ValueError("Integritas backup SQLite gagal.")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        missing = REQUIRED - tables
        if missing:
            raise ValueError("Tabel FLUVIA belum lengkap: " + ", ".join(sorted(missing)))
        unknown = {table for table in tables if not table.startswith("sqlite_")} - TABLES.keys() - {"admin_sessions"}
        if unknown:
            raise ValueError("Tabel belum ada di pemetaan impor: " + ", ".join(sorted(unknown)))

        if include_data:
            sql.write("""SET client_encoding = 'UTF8';
SET LOCAL TIME ZONE 'UTC';
SET LOCAL search_path = public, pg_catalog;
DO $$
BEGIN
    IF current_database() <> 'fluvia_uji' OR current_user <> 'fluvia_app' THEN
        RAISE EXCEPTION 'Gunakan database fluvia_uji dengan akun fluvia_app.';
    END IF;
END $$;
""")
            sql.write(SCHEMA.read_text(encoding="utf8") + "\n")
        for name, layout in TABLES.items():
            if name not in tables:
                continue
            columns = layout.split()
            rows = table_rows(db, name, columns)
            if include_data:
                sql.write(f"COPY {name} ({', '.join(columns)}) FROM STDIN;\n")
            for row in rows:
                if include_data:
                    sql.write("\t".join(copy_field(value) for value in row) + "\n")
                counts[name] += 1
            if include_data:
                sql.write("\\.\n")

        sample = None
        if number:
            row = db.execute("SELECT data FROM pesanan WHERE nomor=?", (number,)).fetchone()
            if not row:
                raise ValueError("Nomor pesanan pembanding tidak ditemukan di backup.")
            details = json.loads(row[0])
            sample = (int(details["total"]), int(details.get("verifiedAmount", 0)))

    if include_data:
        for table in IDENTITY_TABLES:
            sql.write(f"""SELECT setval(pg_get_serial_sequence('{table}', 'id'),
    GREATEST(COALESCE(MAX(id), 0), 1), COALESCE(MAX(id), 0) > 0) FROM {table};
""")
        sql.write("DO $$ BEGIN\n")
        for table, count in counts.items():
            sql.write(f"""
    IF (SELECT count(*) FROM {table}) <> {count} THEN
        RAISE EXCEPTION 'Jumlah data pada {table} berbeda dari backup.';
    END IF;
""")
        if sample:
            total, verified = sample
            sql.write(f"""
    IF NOT EXISTS (SELECT 1 FROM pesanan
        WHERE nomor = '{number}' AND (data->>'total')::bigint = {total}
        AND COALESCE((data->>'verifiedAmount')::bigint, 0) = {verified}) THEN
        RAISE EXCEPTION 'Nominal pesanan pembanding berbeda dari backup.';
    END IF;
""")
        sql.write("END $$;\n")
    return counts, sample, sql.getvalue()


def restore(sql, password, psql, port=5432):
    # Hanya proses psql yang mewarisi password. SQL berisi data backup dan dikirim lewat stdin.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
    env.update(PGPASSWORD=password, PGCLIENTENCODING="UTF8", PGSSLMODE="prefer")
    return subprocess.run(
        [str(psql), "-X", "-q", "-w", "-h", "127.0.0.1", "-p", str(port),
         "-U", "fluvia_app", "-d", "fluvia_uji", "--single-transaction",
         "--set=ON_ERROR_STOP=1", "--set=VERBOSITY=terse", "--file=-"],
        env=env, input=sql.encode("utf8"), capture_output=True, check=False,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path, help="Path file backup SQLite yang sudah diunduh")
    parser.add_argument("--pesanan", help="Nomor pesanan yang akan dicocokkan")
    parser.add_argument("--import", action="store_true", dest="apply", help="Tulis ke database fluvia_uji")
    parser.add_argument("--psql", type=Path, help="Lokasi psql jika belum tersedia di PATH")
    args = parser.parse_args()
    if args.pesanan and not re.fullmatch(r"FLV-[A-Z0-9]+(?:-[A-Z0-9]+)*", args.pesanan):
        parser.error("Nomor pesanan harus diawali FLV- dan hanya memuat huruf kapital, angka, atau tanda hubung.")
    if not args.backup.is_file():
        parser.error("File backup SQLite tidak ditemukan.")
    psql = args.psql or find_psql()
    if args.apply and (not psql or not Path(psql).is_file()):
        parser.error("psql tidak ditemukan. Atur FLUVIA_PG_BIN atau gunakan --psql.")
    try:
        counts, sample, sql = prepare(args.backup, args.pesanan, args.apply)
    except (sqlite3.Error, ValueError, OSError, KeyError) as error:
        parser.exit(1, f"Gagal membaca backup: {error}\n")
    print(f"Backup: {args.backup.name}", flush=True)
    for table, count in counts.items():
        print(f"  {table:<20} {count}")
    if sample:
        print(f"  {args.pesanan}: total {sample[0]:,}, terverifikasi {sample[1]:,}")
    if not args.apply:
        print("Pemeriksaan SQLite selesai.")
        return
    result = restore(sql, getpass("Password PostgreSQL untuk fluvia_app: "), psql)
    if result.returncode:
        error = result.stderr.decode("utf8", errors="replace").strip()
        parser.exit(1, f"Impor tidak selesai. PostgreSQL membatalkan transaksi.\n{error}\n")
    print("Impor selesai. Jumlah baris dan nominal pesanan pembanding cocok di PostgreSQL.")


if __name__ == "__main__":
    main()
