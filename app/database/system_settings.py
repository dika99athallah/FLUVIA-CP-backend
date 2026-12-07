from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class SystemSettings(BaseModel):
    system: Text = "Fluvia"
    business: Text = "Barokah Farm"
    notifications: bool = True
    stockAlert: bool = True
    email: Annotated[str, StringConstraints(strip_whitespace=True, max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")] = "halo@fluvia.com"
    whatsapp: Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=30, pattern=r"^[+0-9() .-]+$")] = "6282249741795"
    address: str = Field(default="Jl. Raya Barokan, Kec. Cibalong, Kab. Tasikmalaya, Jawa Barat", max_length=500)
    passwordPolicy: bool = False
    passwordInterval: int = Field(default=90, ge=1, le=365)
    passwordReminder: bool = True
    forcePasswordChange: bool = True


def has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,)).fetchone() is not None


def read_settings(db):
    if not has_table(db, "pengaturan_sistem"):
        return SystemSettings()
    row = db.execute("SELECT data FROM pengaturan_sistem WHERE id=1").fetchone()
    return SystemSettings.model_validate_json(row[0]) if row else SystemSettings()


def write_settings(db, value):
    db.execute("""CREATE TABLE IF NOT EXISTS pengaturan_sistem(
        id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL)""")
    db.execute("""INSERT INTO pengaturan_sistem VALUES(1,?)
               ON CONFLICT(id) DO UPDATE SET data=excluded.data""", (value.model_dump_json(),))
