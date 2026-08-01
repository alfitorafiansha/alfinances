# Aplikasi Keuangan Pribadi (Multi-User)

Aplikasi input & monitoring keuangan pribadi, dibuat dengan **Streamlit**
(tampilan web), **PostgreSQL via Supabase** (penyimpanan data permanen),
berbasis **periode penggajian**, dengan **akun sendiri per pengguna** dan
**rekap email otomatis** di akhir setiap periode.

> **Kenapa PostgreSQL, bukan SQLite?** Versi awal aplikasi ini pakai SQLite
> (file database biasa). Masalahnya, Streamlit Community Cloud tidak
> menyimpan file secara permanen — setiap kali aplikasi di-redeploy atau
> kontainernya di-refresh, file SQLite lokal ikut hilang, sehingga akun yang
> sudah didaftarkan bisa "hilang" tiba-tiba. PostgreSQL di Supabase hidup di
> server terpisah, jadi datanya tetap aman walau aplikasi Streamlit-nya
> sendiri di-restart, tidur, atau di-redeploy.

## Konsep Utama

### 1. Akun per Pengguna
Setiap orang daftar sendiri (email + password). Semua data — periode,
pendapatan, kebutuhan, liburan, pengeluaran — terpisah total per akun.
Password disimpan dalam bentuk ter-hash (PBKDF2-SHA256, bukan teks polos).

### 2. Periode Penggajian
Karena gajian biasanya turun tanggal 24-26, satu "periode pemakaian uang"
mencakup dua bulan kalender berbeda. Contoh: gajian 25 Juli sampai sehari
sebelum gajian berikutnya di 25 Agustus, disebut periode **"Juli-Agustus
2026"** (31 hari).

- **Pendapatan** dicatat sebagai "Gaji bulan Juli", tapi dipakai untuk
  membiayai periode **"Juli-Agustus 2026"**.
- **Jatah harian** = sisa anggaran ÷ sisa hari periode, otomatis ter-update
  setiap ada pengeluaran baru.

### 3. Rekap Email Otomatis
Saat sebuah periode berakhir (tanggal akhir periode sudah lewat), aplikasi
akan mengirim email rekap ke alamat email pemilik akun berisi:
- Rincian pendapatan (per komponen)
- Total pendapatan, kebutuhan bulanan, estimasi liburan
- Total pengeluaran & sisa anggaran akhir periode
- Saran alokasi: **10% dana darurat** dan **10% investasi** dari total pendapatan

**⚠️ Cara kerja pengiriman (penting untuk dipahami):** Streamlit tidak
punya penjadwal otomatis yang jalan sendiri 24 jam di background. Jadi
pengecekan "apakah ada periode yang baru berakhir dan belum dikirim
rekapnya" dilakukan **setiap kali ada siapa pun yang membuka aplikasi ini**
(dibatasi maksimal sekali per jam supaya tidak berat/kena limit Gmail).
Ini berlaku untuk SEMUA akun sekaligus, bukan cuma akun yang sedang login.

## Fitur Pendapatan: Nominal Tetap vs Dikalikan

- **Nominal Tetap** — untuk Gaji Pokok, Tunjangan Jabatan, dll.
- **Dikalikan** — untuk Tunjangan Kehadiran yang dihitung per hari. Masukkan
  nominal per hari dan jumlah hari masuk, total dihitung otomatis.

## Reset Password (Lupa Password)

Di layar login, ada tab **❓ Lupa Password**:

1. User masukkan email, klik **Kirim Link Reset**.
2. Kalau email itu terdaftar, sistem membuat token unik (berlaku **1 jam**)
   dan mengirim email berisi tombol "Reset Password Saya". Pesan yang
   tampil di layar **sengaja dibuat sama** baik email terdaftar atau tidak,
   supaya orang tidak bisa menebak-nebak email siapa saja yang punya akun.
3. User klik link → diarahkan ke halaman reset password → masukkan password
   baru → password lama otomatis tidak berlaku lagi.
4. Token hanya bisa dipakai **satu kali**, kedaluwarsa otomatis setelah 1 jam.

**Penting:** isi `app_base_url` di Secrets sesuai URL aplikasi Anda, supaya
link di email mengarah ke tempat yang benar (bukan `localhost`).

---

## Setup Database (WAJIB — aplikasi tidak akan jalan tanpa ini)

### 1. Buat Project Supabase

1. Buka [supabase.com](https://supabase.com), daftar/login (bisa pakai akun GitHub).
2. Klik **New Project**, isi nama project (mis. `alfinance`), buat password
   database yang kuat (**catat password ini baik-baik**, akan dipakai lagi),
   pilih region terdekat (mis. Singapore untuk Indonesia).
3. Tunggu beberapa menit sampai project selesai dibuat.

### 2. Ambil Connection String

1. Di dashboard project, buka **Settings** (ikon gerigi) → **Database**.
2. Cari bagian **Connection string**, pilih tab **URI**.
3. Pilih mode **Transaction** (bukan "Session") — mode ini didesain untuk
   pola banyak koneksi pendek seperti Streamlit, port-nya **6543**.
4. Salin connection string-nya, formatnya seperti:
   ```
   postgresql://postgres.xxxxxxxxxxxx:[YOUR-PASSWORD]@aws-0-xxxx.pooler.supabase.com:6543/postgres
   ```
5. Ganti `[YOUR-PASSWORD]` dengan password yang Anda buat di langkah 1.

### 3. Isi ke Secrets

**Lokal**, di `.streamlit/secrets.toml`:
```toml
database_url = "postgresql://postgres.xxxxx:PASSWORD@aws-0-xxxx.pooler.supabase.com:6543/postgres"
```

**Streamlit Cloud**, di menu **Settings > Secrets**, baris yang sama.

Setelah ini diisi, jalankan aplikasi seperti biasa — tabel-tabel yang
dibutuhkan (`users`, `pay_periods`, dst) akan **dibuat otomatis** saat
pertama kali aplikasi jalan (lewat `db.init_db()`), tidak perlu bikin
tabel manual di Supabase.

### ⚠️ Yang Perlu Diketahui: Project Gratis Supabase Bisa "Dipause"

Project gratis Supabase **otomatis dipause kalau tidak ada aktivitas sama
sekali selama 7 hari berturut-turut**. Data Anda **tidak hilang** (tetap
tersimpan), tapi aplikasi tidak akan bisa connect ke database sampai
di-"Restore" manual lewat dashboard Supabase (tinggal klik satu tombol,
prosesnya beberapa menit).

Kalau aplikasi Anda dipakai rutin (ada yang buka setiap beberapa hari),
ini harusnya tidak pernah jadi masalah. Kalau khawatir, ini juga sekaligus
alasan bagus untuk upgrade ke paket berbayar Supabase nanti kalau aplikasi
sudah dipakai serius oleh banyak orang.

---

## Cara Menjalankan (Lokal)

1. Install library:
   ```
   pip install -r requirements.txt
   ```
2. Pastikan `database_url` sudah diisi di `.streamlit/secrets.toml` (lihat
   bagian Setup Database di atas — **wajib**, aplikasi akan menampilkan
   halaman error dengan instruksi kalau ini belum diisi).
3. Jalankan:
   ```
   streamlit run app.py
   ```
4. Buka `http://localhost:8501`, daftar akun lewat tab **📝 Daftar Akun Baru**, lalu login.
5. Buat periode penggajian pertama lewat sidebar.

**Catatan:** kalau Anda belum setting kredensial Gmail, fitur rekap email
dan reset password akan dilewati diam-diam (tidak error) — tapi berarti
belum benar-benar mengirim email sampai kredensialnya diisi.

## Struktur File

- `app.py` — aplikasi utama: koneksi database, autentikasi, navigasi, semua halaman
- `db.py` — akses database PostgreSQL (users, periode, pendapatan, dst)
- `emailer.py` — penyusun konten rekap & reset password (HTML) & pengirim email lewat Gmail SMTP
- `requirements.txt` — daftar library yang dibutuhkan (termasuk `psycopg2-binary` untuk koneksi PostgreSQL)
- `secrets.toml.example` — contoh semua kredensial yang dibutuhkan
- `.gitignore` — mencegah file sensitif ikut ter-upload ke GitHub

## Menu Aplikasi

1. **📊 Dashboard** — ringkasan pendapatan, kebutuhan, sisa anggaran, jatah
   harian, grafik tren, dan preview saran dana darurat/investasi.
2. **💵 Pendapatan** — input komponen gaji (nominal tetap atau dikalikan).
3. **🏠 Kebutuhan & Liburan** — kebutuhan tetap, estimasi liburan, anggaran periode.
4. **📅 Anggaran Harian** — catat pengeluaran per tanggal, jatah harian otomatis.
5. **📥 Export Excel** — unduh data ke `.xlsx` (termasuk kolom saran dana darurat & investasi).
6. **🛡️ Admin** *(hanya muncul untuk email di secret `admin_emails`)* —
   daftar semua akun, statistik global, dan rincian keuangan lengkap per user.

   ⚠️ Halaman ini menampilkan data keuangan pribadi orang lain — jaga
   kerahasiaan akses ke akun admin Anda.

## Setup Kredensial Gmail (wajib untuk fitur email)

1. Siapkan **satu** akun Gmail khusus untuk mengirim (bukan Gmail pribadi Anda).
2. Aktifkan verifikasi 2 langkah: https://myaccount.google.com/security
3. Buka https://myaccount.google.com/apppasswords, buat App Password baru
   (kategori "Mail"), salin 16 karakternya.
4. Isi `gmail_address` dan `gmail_app_password` di Secrets (lokal atau Streamlit Cloud).

## Setup Akun Admin

Tambahkan di Secrets, isi dengan email yang Anda pakai untuk daftar akun
di aplikasi ini sendiri:
```toml
admin_emails = "email-anda@gmail.com"
```
Bisa lebih dari satu, dipisah koma: `admin_emails = "a@x.com, b@y.com"`.

## Ringkasan Lengkap Isi Secrets

```toml
database_url = "postgresql://postgres.xxxxx:PASSWORD@aws-0-xxxx.pooler.supabase.com:6543/postgres"
app_base_url = "https://alfinance.streamlit.app"
gmail_address = "alfinance.noreply@gmail.com"
gmail_app_password = "app_password_16_karakter"
admin_emails = "email-anda@gmail.com"
```

## Deploy ke Web (Streamlit Community Cloud)

1. Upload folder ini ke repository GitHub.
2. Buka https://share.streamlit.io, login dengan GitHub, pastikan aplikasi
   Streamlit sudah diberi akses ke repo Anda.
3. Klik **New app**, pilih repo & branch `main`, file utama `app.py`.
4. Di **Settings > Secrets**, isi kelima baris di atas.
5. Deploy — aplikasi bisa diakses siapa saja lewat link yang diberikan,
   masing-masing bisa daftar akun sendiri, dan **data tidak akan hilang**
   lagi walau aplikasi di-redeploy di kemudian hari.

**Karena terbuka untuk umum**, beberapa hal di luar kode ini (tanggung
jawab Anda sebagai pengelola aplikasi):
- Sebaiknya buat pemberitahuan kebijakan privasi sederhana, karena Anda
  menyimpan data pribadi & keuangan orang lain.
- Kalau nanti pengguna makin banyak dan butuh domain sendiri / hosting lebih
  stabil, pertimbangkan pindah ke Railway/Render (kode Python-nya tidak
  perlu berubah, tinggal pindah tempat hosting — database Supabase-nya bisa
  tetap dipakai sama seperti sebelumnya karena sudah terpisah dari hosting
  aplikasinya).

## Backup Data

Meski Supabase jauh lebih tahan lama dibanding SQLite di Streamlit Cloud,
tetap disarankan backup berkala: Supabase dashboard → **Database** →
**Backups** (paket gratis tidak dapat backup otomatis, jadi lakukan manual
sesekali lewat **Database → Backups → Download** atau `pg_dump` kalau
familiar, terutama sebelum melakukan perubahan besar ke struktur data).

## Pengembangan Lanjutan (opsional)

- Kategori pengeluaran untuk analisis lebih detail
- Ringkasan lintas periode / grafik tren antar periode
- Halaman kebijakan privasi & syarat penggunaan
- Migrasi hosting ke Railway/Render + domain sendiri (database Supabase tetap sama)
- Rekap email dijadwalkan presisi lewat GitHub Actions (sekarang bergantung
  ada-tidaknya kunjungan ke app, karena Streamlit tidak punya scheduler bawaan)
