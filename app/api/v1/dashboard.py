from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json

from fastapi import APIRouter, Depends, HTTPException, Response

from app.database.storage import has_table, jakarta_day, order_column
from app.core.akses_transaksi import connect, require_admin
from . import router as orders
from .backup import list_backups
from .feedback import feedback_row
from .produk import katalog

router = APIRouter(prefix="/api/v1/admin", tags=["Dashboard"])
JAKARTA = timezone(timedelta(hours=7))


def order_metrics(rows, start):
    current_months = defaultdict(lambda: {"orders": 0, "verified": 0})
    statuses = Counter()
    categories = Counter()
    products = defaultdict(lambda: {"units": 0, "value": 0})
    customers = set()
    latest = []
    value = verified = previous_verified = 0
    for row in rows:
        data = json.loads(row["data"])
        status = data["status"]
        amount = data.get("verifiedAmount", 0)
        if row["day"] < start:
            previous_verified += amount
            continue
        statuses[status] += 1
        month = current_months[row["day"][:7]]
        month["orders"] += 1
        month["verified"] += amount
        verified += amount
        order = orders.detail_pesanan(data, row["dibuat"])
        if len(latest) < 5:
            latest.append(dict(nomor=order["nomor"], customer=order["customer"]["nama"],
                               date=order["tanggal"], status=status, total=order["total"]))
        if status == "dibatalkan":
            continue
        value += order["total"]
        customers.add(order["whatsapp"])
        for item in order["items"]:
            line_value = item["qty"] * item["harga"]
            categories[item["kategori"]] += line_value
            product = products[item["nama"]]
            product["units"] += item["qty"]
            product["value"] += line_value
    ranked = sorted(products.items(), key=lambda entry: entry[1]["value"], reverse=True)
    return dict(statuses=statuses, value=value, verified=verified, previousVerified=previous_verified,
                total=sum(statuses.values()), customers=len(customers), latest=latest, categories=categories,
                products=[{"name": name, **totals} for name, totals in ranked[:5]],
                months=[{"month": month, **current_months[month]} for month in sorted(current_months)])


@router.get("/dashboard")
def dashboard(response: Response, mulai: date | None = None, sampai: date | None = None, user=Depends(require_admin)):
    end = sampai or datetime.now(JAKARTA).date()
    start = mulai or end.replace(day=1)
    if start > end:
        raise HTTPException(422, "Rentang tanggal tidak valid.")
    previous_start = date.fromordinal(max(1, start.toordinal() - (end - start).days - 1))
    response.headers["Cache-Control"] = "no-store"
    products = katalog()
    stock = []
    inventory = defaultdict(Counter)
    for product in products:
        if not product["active"]:
            continue
        count = product["stock"]
        minimum = product["minimum"]
        condition = "Habis" if not count else "Belum diatur" if minimum is None else "Menipis" if count < minimum else "Aman"
        inventory[product["category"]][condition] += 1
        stock.append({field: product[field] for field in ("id", "name", "category", "stock", "unit", "minimum")}
                     | {"condition": condition})
    stock.sort(key=lambda item: ({"Habis": 0, "Menipis": 1, "Belum diatur": 2, "Aman": 3}[item["condition"]], item["name"]))
    with closing(connect()) as db:
        orders.siapkan_tabel(db)
        day = jakarta_day(db, "dibuat")
        rows = db.execute(f"""SELECT data, dibuat, {day} AS day
                            FROM pesanan WHERE {day} BETWEEN ? AND ?
                            ORDER BY dibuat DESC, {order_column(db)} DESC""", (str(previous_start), str(end)))
        metrics = order_metrics(rows, str(start))
        metrics.update(inventory=inventory, stock=stock[:5], activeProducts=len(stock),
                       lowStock=sum(item["condition"] in ("Habis", "Menipis") for item in stock))
        if user["role"] == "superadmin":
            account_counts = db.execute("""SELECT count(*) AS total, coalesce(sum(CASE WHEN active THEN 1 ELSE 0 END), 0) AS active,
                                               max(last_login) AS "lastLogin" FROM admin_accounts WHERE role='admin'""").fetchone()
            activity = db.execute("""SELECT id, actor_name AS name, action, target_id AS "targetId",
                                     occurred_at AS date FROM aktivitas_admin ORDER BY id DESC LIMIT 5""") if has_table(db, "aktivitas_admin") else []
            backups = list_backups(response)
            metrics.update(accounts=dict(account_counts), backup=backups[0] if backups else None,
                           activity=[dict(row) for row in activity])
        else:
            feedback = db.execute("""SELECT * FROM customer_feedback WHERE status!='Diarsipkan'
                                      ORDER BY id DESC LIMIT 5""") if has_table(db, "customer_feedback") else []
            metrics["feedback"] = [feedback_row(row) for row in feedback]
    return metrics
