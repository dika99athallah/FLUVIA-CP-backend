# FLUVIA-CP

Backend capstone FLUVIA menggunakan FastAPI.

## PostgreSQL lokal

1. Siapkan PostgreSQL dan buat database kosong `fluvia_uji` dengan pemilik `fluvia_app`. Gunakan akun `fluvia_app` untuk aplikasi.
2. Instal dependensi di virtual environment Python dengan `python -m pip install -r requirements.txt`.
3. Untuk memigrasikan backup SQLite, jalankan pemeriksaan berikut dari folder repo. Ganti `file-backup.sqlite3` dengan path salinan backup.

   ```powershell
   python scripts/import_sqlite.py "file-backup.sqlite3"
   ```

   Gunakan `--pesanan` diikuti nomor pesanan dari backup jika ingin mencocokkan nominalnya. Tambahkan `--import` untuk membuat skema dan mengimpor ke `fluvia_uji`. Skrip meminta password secara interaktif. Kalau `psql` belum tersedia di PATH, atur `FLUVIA_PG_BIN` ke folder bin PostgreSQL atau gunakan `--psql` dengan path executable.

4. Jalankan backend dari folder repo.

   ```powershell
   python -m app.run_postgres
   ```

   Launcher memakai `127.0.0.1:5432`, database `fluvia_uji`, dan akun `fluvia_app` secara default. Cek `http://127.0.0.1:8000/health/db` untuk memastikan `engine` bernilai `postgresql`. Perintah `python -m uvicorn app.main:app --reload` tetap memakai SQLite secara default. Pengaturan `PGHOST`, `PGPORT`, `PGDATABASE`, dan `PGUSER` dapat dipakai untuk memilih koneksi PostgreSQL aplikasi.

5. Untuk backup PostgreSQL, siapkan `pg_dump`, `pg_restore`, dan `psql` di PATH atau set `FLUVIA_PG_BIN`. Fitur Uji Pemulihan memerlukan database kosong terpisah `fluvia_restore_uji` yang dimiliki `fluvia_app`. Hasil uji di database itu dibatalkan setelah verifikasi.

Simpan password, file SQLite, dan arsip backup di luar Git.
