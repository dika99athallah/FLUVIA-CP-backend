from contextlib import closing
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, field_validator

from app.database.storage import is_postgres, transaction
from app.core.akses_transaksi import connect, require_admin
from .feedback import prepare as prepare_feedback

router = APIRouter(prefix="/api/v1", tags=["Konten"])


def safe_link(value):
    if value and ("\\" in value or any(ord(c) < 32 for c in value) or not (
        value.startswith(("#", "https://")) or (value.startswith("/") and not value.startswith("//"))
    )):
        raise ValueError("Gunakan tautan halaman lokal atau HTTPS.")
    return value


class Entry(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=300, pattern=r"\S")
    body: str = Field(min_length=1, max_length=6000, pattern=r"\S")
    active: bool


class Banner(Entry):
    name: str
    label: str
    primaryText: str
    primaryLink: str
    secondaryText: str
    secondaryLink: str
    image: str = Field(max_length=2_900_000, pattern=r"^(data:image/(jpeg|png|webp);base64,|/images/|$)")
    imageAlt: str
    _check_link = field_validator("primaryLink", "secondaryLink")(safe_link)


class Faq(Entry):
    category: str


class About(BaseModel):
    name: str
    label: str
    title: str
    body: str
    year: str
    info: str
    image: str = Field(max_length=2_900_000, pattern=r"^(data:image/(jpeg|png|webp);base64,|/images/|$)")
    points: list[str] = Field(max_length=20)


class Cta(BaseModel):
    label: str
    title: str
    body: str
    button: str
    link: str
    active: bool
    _check_link = field_validator("link")(safe_link)


class Footer(BaseModel):
    brand: str
    description: str
    home: str
    products: str
    faq: str
    feedback: str
    phone: str = Field(max_length=30, pattern=r"^[+0-9() .-]*$")
    address: str
    hours: str
    maps: str
    instagram: str
    copyright: str
    shipping: str
    _check_link = field_validator("home", "products", "faq", "feedback", "maps", "instagram")(safe_link)


class Content(BaseModel):
    banners: list[Banner] = Field(max_length=20)
    advantages: list[Entry] = Field(max_length=20)
    steps: list[Entry] = Field(max_length=20)
    faqs: list[Faq] = Field(max_length=100)
    about: About
    cta: Cta
    footer: Footer
    featured: list[str] = Field(max_length=30)
    reviews: list[str] = Field(max_length=100)
    reviewCount: Literal["1", "2", "3", "4"]
    reviewOrder: Literal["Terbaru terlebih dahulu", "Terlama terlebih dahulu"]


class ContentEdit(BaseModel):
    content: Content
    revision: int = Field(ge=0)
    mode: Literal["draft", "publish"]


def state(db):
    if not is_postgres(db):
        db.execute("""CREATE TABLE IF NOT EXISTS website_content(
            id INTEGER PRIMARY KEY CHECK(id=1), draft TEXT, published TEXT, revision INTEGER NOT NULL)""")
    row = db.execute("SELECT draft,published,revision FROM website_content WHERE id=1").fetchone()
    return {
        "draft": json.loads(row["draft"]) if row and row["draft"] else None,
        "published": json.loads(row["published"]) if row and row["published"] else None,
        "revision": row["revision"] if row else 0,
    }


@router.get("/admin/konten", dependencies=[Depends(require_admin)])
def admin_content(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with closing(connect()) as db:
        return state(db)


@router.put("/admin/konten", dependencies=[Depends(require_admin)])
def save_content(body: ContentEdit):
    encoded = body.content.model_dump_json()
    if len(encoded.encode()) > 8_000_000:
        raise HTTPException(413, "Ukuran konten melebihi batas. Perkecil gambar.")
    with closing(connect()) as db, transaction(db):
        current = state(db)
        if body.revision != current["revision"]:
            raise HTTPException(409, "Konten sudah diubah. Muat ulang sebelum menyimpan.")
        draft = encoded if body.mode == "draft" else None
        published = encoded if body.mode == "publish" else (
            json.dumps(current["published"]) if current["published"] else None
        )
        db.execute("""INSERT INTO website_content(id,draft,published,revision) VALUES(1,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET draft=excluded.draft,published=excluded.published,revision=excluded.revision""",
                   (draft, published, body.revision + 1))
        return state(db)


@router.get("/konten")
def public_content(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with closing(connect()) as db:
        content = state(db)["published"]
        reviews = []
        if content and content["reviews"]:
            prepare_feedback(db)
            ids = content["reviews"]
            placeholders = ",".join("?" for _ in ids)
            query = f"""SELECT name AS nama,comment AS kutipan,rating
                        FROM customer_feedback WHERE status='Ditinjau' AND publish_consent=TRUE
                        AND id IN ({placeholders}) ORDER BY id"""
            if content["reviewOrder"] == "Terbaru terlebih dahulu":
                query += " DESC"
            reviews = [dict(row) for row in db.execute(query, ids)][:int(content["reviewCount"])]
        return {"content":content,"reviews":reviews}
