from contextlib import closing
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response

from app.database.storage import is_postgres, jakarta_day, transaction
from app.core.akses_transaksi import connect, require_superadmin

router = APIRouter(
    prefix="/api/v1/superadmin/aktivitas",
    dependencies=[Depends(require_superadmin)],
    tags=["Monitoring aktivitas"],
)
Category = Literal["Pesanan", "Akun Admin"]


def prepare(db):
    if is_postgres(db):
        return
    db.execute("""CREATE TABLE IF NOT EXISTS aktivitas_admin (
        id INTEGER PRIMARY KEY,
        actor_id TEXT NOT NULL,
        actor_name TEXT NOT NULL,
        actor_role TEXT NOT NULL,
        category TEXT NOT NULL,
        action TEXT NOT NULL,
        target_id TEXT NOT NULL,
        target_name TEXT,
        amount INTEGER,
        verified_total INTEGER,
        occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")


def record_activity(db, actor, *, category, action, target_id,
                    target_name=None, amount=None, verified_total=None):
    prepare(db)
    db.execute("""INSERT INTO aktivitas_admin
        (actor_id, actor_name, actor_role, category, action, target_id, target_name, amount, verified_total)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", (
            actor["id"], actor["name"], actor["role"], category, action, target_id,
            target_name, amount, verified_total,
        ))


@router.get("")
def list_activity(
    response: Response,
    actor: Annotated[str | None, Query(max_length=64)] = None,
    category: Category | None = None,
    day: date | None = None,
    q: Annotated[str, Query(max_length=160)] = "",
    page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
):
    response.headers["Cache-Control"] = "no-store"
    with closing(connect()) as db:
        prepare(db)
        return query_activity(db, actor, category, day, q, page)


def query_activity(db, actor, category, day, q, page):
    conditions = []
    params = []
    for column, value in (("actor_id", actor), ("category", category), (jakarta_day(db, "occurred_at"), day)):
        if value is not None:
            conditions.append(column + " = ?")
            params.append(str(value))
    term = q.strip().lower()
    if term:
        contains = "strpos" if is_postgres(db) else "instr"
        conditions.append(f"""{contains}(lower(actor_name || ' ' || action || ' ' || target_id ||
            ' ' || coalesce(target_name, '') || ' ' || category), ?) > 0""")
        params.append(term)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    page_size = 25
    with transaction(db, write=False):
        total = db.execute("SELECT COUNT(*) FROM aktivitas_admin" + where, params).fetchone()[0]
        entries = db.execute("""SELECT id, actor_name AS name, actor_role AS role, category,
            action, target_id AS "targetId", target_name AS "targetName", amount,
            verified_total AS "verifiedTotal", occurred_at AS "occurredAt"
            FROM aktivitas_admin""" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
            [*params, page_size, (page - 1) * page_size])
        actors = db.execute("""SELECT actor_id AS id, actor_name AS name, actor_role AS role
            FROM aktivitas_admin WHERE id IN (SELECT max(id) FROM aktivitas_admin GROUP BY actor_id)
            ORDER BY actor_name, actor_id""")
        return {
            "items": [{**dict(row), "occurredAt": row["occurredAt"].replace(" ", "T") + "Z"} for row in entries],
            "total": total,
            "pageSize": page_size,
            "actors": [dict(row) for row in actors],
        }
