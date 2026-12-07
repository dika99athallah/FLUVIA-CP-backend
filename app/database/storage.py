"""Koneksi dan perbedaan SQL antara SQLite dan PostgreSQL untuk FLUVIA."""

from contextlib import contextmanager, closing
from datetime import date, datetime, timezone
from pathlib import Path
import os
import sqlite3

DATABASE = Path(__file__).resolve().parents[2] / "fluvia.sqlite3"
POSTGRES_TABLES = (
    "admin_accounts", "admin_sessions", "akses_transaksi", "pesanan", "checkout_request",
    "katalog_produk", "mutasi_stok", "aktivitas_admin", "customer_feedback", "website_content",
    "pengaturan_stok", "pengaturan_sistem",
)

try:
    import psycopg
    from psycopg.types.json import set_json_loads
except ModuleNotFoundError as error:
    if error.name != "psycopg":
        raise
    psycopg = None

INTEGRITY_ERRORS = (sqlite3.IntegrityError,) + ((psycopg.errors.UniqueViolation,) if psycopg else ())
DATABASE_ERRORS = (sqlite3.Error, RuntimeError) + ((psycopg.Error,) if psycopg else ())


def engine():
    value = os.getenv("FLUVIA_DB_ENGINE", "sqlite").strip().lower()
    if value not in ("sqlite", "postgresql"):
        raise RuntimeError("FLUVIA_DB_ENGINE harus sqlite atau postgresql.")
    return value


def postgres_config():
    return {
        "host": os.getenv("PGHOST", "127.0.0.1"),
        "port": os.getenv("PGPORT", "5432"),
        "dbname": os.getenv("PGDATABASE", "fluvia_uji"),
        "user": os.getenv("PGUSER", "fluvia_app"),
    }


def read_value(value):
    # Preserve the UTC timestamp and JSON text formats returned by SQLite.
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).replace(tzinfo=None).isoformat(" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    return value


class Row:
    def __init__(self, columns, values):
        self.values = tuple(map(read_value, values))
        self.columns = columns

    def keys(self):
        return self.columns.keys()

    def __getitem__(self, key):
        return self.values[self.columns[key] if isinstance(key, str) else key]

    def __iter__(self):
        return iter(self.values)


def postgres_rows(cursor):
    columns = {column.name: index for index, column in enumerate(cursor.description or ())}
    return lambda values: Row(columns, values)


class PostgresConnection:
    def __init__(self):
        if psycopg is None:
            raise RuntimeError("Driver PostgreSQL belum terpasang. Instal requirements.txt.")
        self.connection = psycopg.connect(
            **postgres_config(), autocommit=True, row_factory=postgres_rows,
            cursor_factory=psycopg.ClientCursor, connect_timeout=5,
            options="-c TimeZone=UTC -c search_path=public",
        )
        set_json_loads(lambda raw: bytes(raw).decode("utf8"), self.connection)

    def execute(self, query, params=None):
        # Application SQL uses qmark placeholders. Values still go through psycopg binding.
        if params is not None:
            query = query.replace("%", "%%").replace("?", "%s")
        return self.connection.execute(query, params)

    def close(self):
        self.connection.close()


def is_postgres(db):
    return isinstance(db, PostgresConnection)


def connect(path=None):
    if engine() == "postgresql":
        return PostgresConnection()
    db = sqlite3.connect(path or DATABASE)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


@contextmanager
def transaction(db, *, write=True):
    if is_postgres(db):
        with db.connection.transaction():
            if write:
                # Keep the same write serialization as SQLite BEGIN IMMEDIATE for orders and stock.
                db.execute("SELECT pg_advisory_xact_lock(1179407958)")
            else:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            yield
    else:
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield


def has_table(db, name):
    if is_postgres(db):
        query = "SELECT 1 FROM pg_catalog.pg_tables WHERE schemaname='public' AND tablename=?"
    else:
        query = "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?"
    return db.execute(query, (name,)).fetchone() is not None


def order_column(db):
    return "urutan" if is_postgres(db) else "rowid"


def jakarta_day(db, column):
    return f"({column} AT TIME ZONE 'Asia/Jakarta')::date::text" if is_postgres(db) else f"date({column}, '+7 hours')"


def json_value(db, column, *keys):
    if is_postgres(db):
        return f"{column} #>> '{{{','.join(keys)}}}'"
    return f"json_extract({column}, '$.{'.'.join(keys)}')"


def check_connection():
    with closing(connect()) as db:
        db.execute("SELECT 1").fetchone()
        if is_postgres(db):
            missing = [table for table in POSTGRES_TABLES if not has_table(db, table)]
            if missing:
                raise RuntimeError("Skema PostgreSQL belum siap: " + ", ".join(missing))
