from contextlib import closing
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, StringConstraints
from app.database.storage import is_postgres, transaction
from app.core.akses_transaksi import connect, require_admin

router = APIRouter(prefix="/api/v1", tags=["Feedback"])
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class Feedback(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    comment: Text
    publishConsent: bool = False
    rating: int = Field(ge=1, le=5, strict=True)


class StatusFeedback(BaseModel):
    status: Literal["Baru", "Ditinjau", "Diarsipkan"]


def prepare(db):
    if is_postgres(db):
        return
    db.execute("""CREATE TABLE IF NOT EXISTS customer_feedback(
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, comment TEXT NOT NULL,
        rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5), status TEXT NOT NULL DEFAULT 'Baru',
        submitted TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        publish_consent INTEGER NOT NULL DEFAULT 0)""")


def feedback_row(row):
    return dict(id=row["id"], name=row["name"], initials="".join(i[0] for i in row["name"].split()[:2]).upper(),
                date=row["submitted"].replace(" ","T")+"Z", rating=row["rating"], comment=row["comment"],
                product="Umum", status=row["status"], publishConsent=bool(row["publish_consent"]))


@router.post("/feedback", status_code=201)
def create(body: Feedback):
    with closing(connect()) as db, transaction(db):
        prepare(db)
        cursor = db.execute("INSERT INTO customer_feedback(name,comment,rating,publish_consent) VALUES(?,?,?,?) RETURNING id",
                            (body.name, body.comment, body.rating, body.publishConsent))
        return {"id": cursor.fetchone()[0]}


@router.get("/admin/feedback", dependencies=[Depends(require_admin)])
def list_feedback(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with closing(connect()) as db:
        prepare(db)
        return [feedback_row(row) for row in db.execute("SELECT * FROM customer_feedback ORDER BY id DESC")]


@router.patch("/admin/feedback/{key}", dependencies=[Depends(require_admin)])
def update_status(key: int, body: StatusFeedback):
    with closing(connect()) as db, transaction(db):
        prepare(db)
        if db.execute("UPDATE customer_feedback SET status=? WHERE id=?", (body.status, key)).rowcount != 1:
            raise HTTPException(404, "Feedback tidak ditemukan.")
        return feedback_row(db.execute("SELECT * FROM customer_feedback WHERE id=?", (key,)).fetchone())


@router.delete("/admin/feedback/{key}", status_code=204, dependencies=[Depends(require_admin)])
def delete_feedback(key: int):
    with closing(connect()) as db, transaction(db):
        prepare(db)
        if db.execute("DELETE FROM customer_feedback WHERE id=?", (key,)).rowcount != 1:
            raise HTTPException(404, "Feedback tidak ditemukan.")
