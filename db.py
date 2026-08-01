"""
db.py
Modul akses database untuk Aplikasi Keuangan Pribadi (multi-user).

VERSI POSTGRESQL (SUPABASE) — bukan lagi SQLite.
--------------------------------------------------------------------
Kenapa pindah dari SQLite ke PostgreSQL:
Streamlit Community Cloud tidak menyimpan file secara permanen — setiap kali
aplikasi di-redeploy (mis. setelah update kode) atau kontainernya di-refresh,
file SQLite lokal ikut hilang/direset. PostgreSQL di Supabase hidup di server
terpisah, jadi datanya tetap aman walau aplikasi Streamlit-nya sendiri
di-restart, tidur, atau di-redeploy.

CARA KONEKSI
--------------------------------------------------------------------
Modul ini TIDAK menyimpan connection string secara hardcode. Pemanggil
(app.py) WAJIB memanggil db.configure(connection_string) sekali di awal,
sebelum fungsi lain di modul ini dipakai. connection_string didapat dari
dashboard Supabase (Settings > Database > Connection string > URI, gunakan
mode "Transaction" / port 6543 karena cocok untuk banyak koneksi pendek
seperti pola Streamlit yang connect-lalu-close di tiap pemanggilan fungsi).

KONSEP DATA (tidak berubah dari versi sebelumnya)
--------------------------------------------------------------------
1. users              -> akun (email, password ter-hash, salt)
2. pay_periods        -> periode penggajian per user (tanggal, label, anggaran, status rekap)
3. income_items       -> komponen pendapatan per periode
4. monthly_needs      -> keperluan/kebutuhan tetap per periode
5. vacation_estimate  -> estimasi keperluan liburan per periode
6. daily_expenses     -> pengeluaran harian per periode
7. app_meta           -> metadata aplikasi (mis. kapan terakhir cek rekap tertunda)
8. password_resets    -> token reset password (sekali pakai, kedaluwarsa 1 jam)
"""

import binascii
import hashlib
import hmac
import secrets
from datetime import date, datetime, timedelta

DEFAULT_PERIOD_BUDGET = 1_500_000
PBKDF2_ITERATIONS = 200_000
RESET_TOKEN_EXPIRY_MINUTES = 60

BULAN_INDO = [
    "", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
]

_DATABASE_URL = None


def configure(database_url):
    """Wajib dipanggil sekali di awal (dari app.py) sebelum fungsi lain dipakai."""
    global _DATABASE_URL
    _DATABASE_URL = database_url


def get_connection():
    if not _DATABASE_URL:
        raise RuntimeError(
            "Database belum dikonfigurasi. Pastikan secret 'database_url' sudah "
            "diisi dan db.configure() sudah dipanggil sebelum aplikasi berjalan."
        )
    import psycopg2
    import psycopg2.extras
    return psycopg2.connect(_DATABASE_URL, cursor_factory=psycopg2.extras.RealDictCursor)


def _exec(conn, query, params=()):
    """Helper: buka cursor, jalankan query, kembalikan cursor (mirip shortcut conn.execute() di sqlite3)."""
    cur = conn.cursor()
    cur.execute(query, params)
    return cur


def init_db():
    conn = get_connection()

    _exec(conn, """
        CREATE TABLE IF NOT EXISTS users (
            id SERIAL PRIMARY KEY,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            salt TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)

    _exec(conn, """
        CREATE TABLE IF NOT EXISTS pay_periods (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            salary_month_label TEXT NOT NULL,
            period_label TEXT NOT NULL,
            budget_amount DOUBLE PRECISION NOT NULL,
            recap_sent INTEGER NOT NULL DEFAULT 0
        )
    """)

    _exec(conn, """
        CREATE TABLE IF NOT EXISTS income_items (
            id SERIAL PRIMARY KEY,
            period_id INTEGER NOT NULL REFERENCES pay_periods(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'flat',
            unit_amount DOUBLE PRECISION,
            quantity DOUBLE PRECISION,
            amount DOUBLE PRECISION NOT NULL
        )
    """)

    _exec(conn, """
        CREATE TABLE IF NOT EXISTS monthly_needs (
            id SERIAL PRIMARY KEY,
            period_id INTEGER NOT NULL REFERENCES pay_periods(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            amount DOUBLE PRECISION NOT NULL
        )
    """)

    _exec(conn, """
        CREATE TABLE IF NOT EXISTS vacation_estimate (
            id SERIAL PRIMARY KEY,
            period_id INTEGER NOT NULL REFERENCES pay_periods(id) ON DELETE CASCADE,
            description TEXT NOT NULL,
            amount DOUBLE PRECISION NOT NULL
        )
    """)

    _exec(conn, """
        CREATE TABLE IF NOT EXISTS daily_expenses (
            id SERIAL PRIMARY KEY,
            period_id INTEGER NOT NULL REFERENCES pay_periods(id) ON DELETE CASCADE,
            expense_date TEXT NOT NULL,
            description TEXT,
            amount DOUBLE PRECISION NOT NULL
        )
    """)

    _exec(conn, """
        CREATE TABLE IF NOT EXISTS app_meta (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)

    _exec(conn, """
        CREATE TABLE IF NOT EXISTS password_resets (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            token TEXT NOT NULL UNIQUE,
            expires_at TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )
    """)

    conn.commit()
    conn.close()


# ==================== AKUN / AUTENTIKASI ====================

def _hash_password(password, salt_hex=None):
    if salt_hex is None:
        salt = secrets.token_bytes(16)
    else:
        salt = bytes.fromhex(salt_hex)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return binascii.hexlify(dk).decode(), binascii.hexlify(salt).decode()


def _verify_password(password, password_hash, salt_hex):
    dk, _ = _hash_password(password, salt_hex)
    return hmac.compare_digest(dk, password_hash)


def is_valid_email(email):
    return bool(email) and "@" in email and "." in email.split("@")[-1] and " " not in email


def create_user(email, password):
    email = email.strip().lower()
    if not is_valid_email(email):
        return None, "Format email tidak valid."
    if len(password) < 6:
        return None, "Password minimal 6 karakter."

    conn = get_connection()
    existing = _exec(conn, "SELECT id FROM users WHERE email = %s", (email,)).fetchone()
    if existing:
        conn.close()
        return None, "Email ini sudah terdaftar. Silakan login."

    pw_hash, salt = _hash_password(password)
    row = _exec(
        conn,
        "INSERT INTO users (email, password_hash, salt, created_at) VALUES (%s, %s, %s, %s) RETURNING id",
        (email, pw_hash, salt, datetime.utcnow().isoformat()),
    ).fetchone()
    user_id = row["id"]
    conn.commit()
    conn.close()
    return user_id, None


def authenticate_user(email, password):
    email = email.strip().lower()
    conn = get_connection()
    row = _exec(conn, "SELECT * FROM users WHERE email = %s", (email,)).fetchone()
    conn.close()
    if not row:
        return None
    if _verify_password(password, row["password_hash"], row["salt"]):
        return dict(row)
    return None


def get_user(user_id):
    conn = get_connection()
    row = _exec(conn, "SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


# ==================== RESET PASSWORD (via link/token email) ====================

def create_password_reset_token(email):
    email = email.strip().lower()
    conn = get_connection()
    user = _exec(conn, "SELECT id FROM users WHERE email = %s", (email,)).fetchone()
    if not user:
        conn.close()
        return None

    token = secrets.token_urlsafe(32)
    expires_at = (datetime.utcnow() + timedelta(minutes=RESET_TOKEN_EXPIRY_MINUTES)).isoformat()
    _exec(
        conn,
        "INSERT INTO password_resets (user_id, token, expires_at, used, created_at) VALUES (%s, %s, %s, 0, %s)",
        (user["id"], token, expires_at, datetime.utcnow().isoformat()),
    )
    conn.commit()
    conn.close()
    return token


def validate_reset_token(token):
    conn = get_connection()
    row = _exec(
        conn,
        """
        SELECT password_resets.*, users.email AS user_email
        FROM password_resets
        JOIN users ON password_resets.user_id = users.id
        WHERE token = %s
        """,
        (token,),
    ).fetchone()
    conn.close()

    if not row:
        return None
    if row["used"]:
        return None
    if datetime.fromisoformat(row["expires_at"]) < datetime.utcnow():
        return None
    return dict(row)


def reset_password_with_token(token, new_password):
    info = validate_reset_token(token)
    if not info:
        return False, "Link reset tidak valid atau sudah kedaluwarsa. Silakan minta link baru."
    if len(new_password) < 6:
        return False, "Password minimal 6 karakter."

    pw_hash, salt = _hash_password(new_password)
    conn = get_connection()
    _exec(conn, "UPDATE users SET password_hash = %s, salt = %s WHERE id = %s", (pw_hash, salt, info["user_id"]))
    _exec(conn, "UPDATE password_resets SET used = 1 WHERE id = %s", (info["id"],))
    conn.commit()
    conn.close()
    return True, None


# ==================== UTILITAS TANGGAL & LABEL ====================

def _parse(d):
    if isinstance(d, str):
        return datetime.strptime(d, "%Y-%m-%d").date()
    return d


def month_name_id(d):
    d = _parse(d)
    return BULAN_INDO[d.month]


def build_period_label(start_date, end_date):
    start_date, end_date = _parse(start_date), _parse(end_date)
    if start_date.year == end_date.year and start_date.month == end_date.month:
        return f"{month_name_id(start_date)} {start_date.year}"
    if start_date.year == end_date.year:
        return f"{month_name_id(start_date)}-{month_name_id(end_date)} {start_date.year}"
    return f"{month_name_id(start_date)} {start_date.year}-{month_name_id(end_date)} {end_date.year}"


def days_in_period(period):
    start, end = _parse(period["start_date"]), _parse(period["end_date"])
    return (end - start).days + 1


# ==================== PAY PERIODS (per user) ====================

def add_period(user_id, start_date, next_payday_date, budget_amount=None):
    start_date = _parse(start_date)
    next_payday_date = _parse(next_payday_date)
    end_date = next_payday_date - timedelta(days=1)

    salary_month_label = month_name_id(start_date)
    period_label = build_period_label(start_date, end_date)

    if budget_amount is None:
        budget_amount = DEFAULT_PERIOD_BUDGET

    conn = get_connection()
    row = _exec(
        conn,
        """
        INSERT INTO pay_periods (user_id, start_date, end_date, salary_month_label, period_label, budget_amount)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (user_id, start_date.isoformat(), end_date.isoformat(), salary_month_label, period_label, budget_amount),
    ).fetchone()
    period_id = row["id"]
    conn.commit()
    conn.close()
    return period_id


def get_all_periods(user_id):
    conn = get_connection()
    rows = _exec(
        conn, "SELECT * FROM pay_periods WHERE user_id = %s ORDER BY start_date DESC", (user_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_period(period_id):
    conn = get_connection()
    row = _exec(conn, "SELECT * FROM pay_periods WHERE id = %s", (period_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def find_current_period(user_id):
    today = date.today().isoformat()
    conn = get_connection()
    row = _exec(
        conn,
        "SELECT * FROM pay_periods WHERE user_id = %s AND start_date <= %s AND end_date >= %s ORDER BY start_date DESC LIMIT 1",
        (user_id, today, today),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def set_period_budget(period_id, amount):
    conn = get_connection()
    _exec(conn, "UPDATE pay_periods SET budget_amount = %s WHERE id = %s", (amount, period_id))
    conn.commit()
    conn.close()


def delete_period(period_id):
    conn = get_connection()
    _exec(conn, "DELETE FROM pay_periods WHERE id = %s", (period_id,))
    conn.commit()
    conn.close()


def period_belongs_to_user(period_id, user_id):
    conn = get_connection()
    row = _exec(
        conn, "SELECT id FROM pay_periods WHERE id = %s AND user_id = %s", (period_id, user_id)
    ).fetchone()
    conn.close()
    return row is not None


# ==================== INCOME ITEMS (dengan dukungan perkalian) ====================

def add_income_item(period_id, name, mode="flat", unit_amount=None, quantity=None, amount=None):
    if mode == "per_unit":
        amount = (unit_amount or 0) * (quantity or 0)

    conn = get_connection()
    _exec(
        conn,
        """
        INSERT INTO income_items (period_id, name, mode, unit_amount, quantity, amount)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (period_id, name, mode, unit_amount, quantity, amount),
    )
    conn.commit()
    conn.close()


def get_income_items(period_id):
    conn = get_connection()
    rows = _exec(conn, "SELECT * FROM income_items WHERE period_id = %s ORDER BY id", (period_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_income_item(item_id):
    conn = get_connection()
    _exec(conn, "DELETE FROM income_items WHERE id = %s", (item_id,))
    conn.commit()
    conn.close()


def total_income(period_id):
    conn = get_connection()
    val = _exec(
        conn, "SELECT COALESCE(SUM(amount), 0) as total FROM income_items WHERE period_id = %s", (period_id,)
    ).fetchone()["total"]
    conn.close()
    return val


# ==================== MONTHLY NEEDS ====================

def add_monthly_need(period_id, name, amount):
    conn = get_connection()
    _exec(conn, "INSERT INTO monthly_needs (period_id, name, amount) VALUES (%s, %s, %s)", (period_id, name, amount))
    conn.commit()
    conn.close()


def get_monthly_needs(period_id):
    conn = get_connection()
    rows = _exec(conn, "SELECT * FROM monthly_needs WHERE period_id = %s ORDER BY id", (period_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_monthly_need(item_id):
    conn = get_connection()
    _exec(conn, "DELETE FROM monthly_needs WHERE id = %s", (item_id,))
    conn.commit()
    conn.close()


def total_monthly_needs(period_id):
    conn = get_connection()
    val = _exec(
        conn, "SELECT COALESCE(SUM(amount), 0) as total FROM monthly_needs WHERE period_id = %s", (period_id,)
    ).fetchone()["total"]
    conn.close()
    return val


# ==================== VACATION ESTIMATE ====================

def add_vacation_item(period_id, description, amount):
    conn = get_connection()
    _exec(
        conn, "INSERT INTO vacation_estimate (period_id, description, amount) VALUES (%s, %s, %s)",
        (period_id, description, amount),
    )
    conn.commit()
    conn.close()


def get_vacation_items(period_id):
    conn = get_connection()
    rows = _exec(conn, "SELECT * FROM vacation_estimate WHERE period_id = %s ORDER BY id", (period_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_vacation_item(item_id):
    conn = get_connection()
    _exec(conn, "DELETE FROM vacation_estimate WHERE id = %s", (item_id,))
    conn.commit()
    conn.close()


def total_vacation(period_id):
    conn = get_connection()
    val = _exec(
        conn, "SELECT COALESCE(SUM(amount), 0) as total FROM vacation_estimate WHERE period_id = %s", (period_id,)
    ).fetchone()["total"]
    conn.close()
    return val


# ==================== DAILY EXPENSES ====================

def add_daily_expense(period_id, expense_date, description, amount):
    conn = get_connection()
    _exec(
        conn,
        "INSERT INTO daily_expenses (period_id, expense_date, description, amount) VALUES (%s, %s, %s, %s)",
        (period_id, expense_date, description, amount),
    )
    conn.commit()
    conn.close()


def get_daily_expenses(period_id):
    conn = get_connection()
    rows = _exec(
        conn, "SELECT * FROM daily_expenses WHERE period_id = %s ORDER BY expense_date, id", (period_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_daily_expense(item_id):
    conn = get_connection()
    _exec(conn, "DELETE FROM daily_expenses WHERE id = %s", (item_id,))
    conn.commit()
    conn.close()


def total_daily_expenses(period_id, up_to_date=None):
    conn = get_connection()
    if up_to_date:
        val = _exec(
            conn,
            "SELECT COALESCE(SUM(amount), 0) as total FROM daily_expenses WHERE period_id = %s AND expense_date <= %s",
            (period_id, up_to_date),
        ).fetchone()["total"]
    else:
        val = _exec(
            conn, "SELECT COALESCE(SUM(amount), 0) as total FROM daily_expenses WHERE period_id = %s", (period_id,)
        ).fetchone()["total"]
    conn.close()
    return val


# ==================== PERHITUNGAN RINGKASAN & JATAH HARIAN ====================

def hitung_ringkasan(period):
    pid = period["id"]
    pendapatan = total_income(pid)
    kebutuhan = total_monthly_needs(pid)
    sisa_setelah_kebutuhan = pendapatan - kebutuhan
    liburan = total_vacation(pid)
    sisa_setelah_liburan = sisa_setelah_kebutuhan - liburan
    anggaran_periode = period["budget_amount"]
    total_pengeluaran = total_daily_expenses(pid)
    sisa_anggaran = anggaran_periode - total_pengeluaran
    return {
        "pendapatan": pendapatan,
        "kebutuhan": kebutuhan,
        "sisa_setelah_kebutuhan": sisa_setelah_kebutuhan,
        "liburan": liburan,
        "sisa_setelah_liburan": sisa_setelah_liburan,
        "anggaran_periode": anggaran_periode,
        "total_pengeluaran": total_pengeluaran,
        "sisa_anggaran": sisa_anggaran,
    }


def hitung_jatah_harian(period, sisa_anggaran, as_of=None):
    today = as_of or date.today()
    start, end = _parse(period["start_date"]), _parse(period["end_date"])

    if today < start:
        sisa_hari = (end - start).days + 1
    elif today > end:
        sisa_hari = 1
    else:
        sisa_hari = (end - today).days + 1

    sisa_hari = max(sisa_hari, 1)
    return sisa_anggaran / sisa_hari, sisa_hari


# ==================== REKAP EMAIL AKHIR PERIODE ====================

def get_meta(key):
    conn = get_connection()
    row = _exec(conn, "SELECT value FROM app_meta WHERE key = %s", (key,)).fetchone()
    conn.close()
    return row["value"] if row else None


def set_meta(key, value):
    conn = get_connection()
    _exec(
        conn,
        "INSERT INTO app_meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (key, value),
    )
    conn.commit()
    conn.close()


def get_periods_pending_recap():
    today = date.today().isoformat()
    conn = get_connection()
    rows = _exec(
        conn,
        """
        SELECT pay_periods.*, users.email AS user_email
        FROM pay_periods
        JOIN users ON pay_periods.user_id = users.id
        WHERE pay_periods.end_date < %s AND pay_periods.recap_sent = 0
        """,
        (today,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def mark_recap_sent(period_id):
    conn = get_connection()
    _exec(conn, "UPDATE pay_periods SET recap_sent = 1 WHERE id = %s", (period_id,))
    conn.commit()
    conn.close()


# ==================== ADMIN: DAFTAR USER & STATISTIK GLOBAL ====================

def get_all_users():
    conn = get_connection()
    rows = _exec(
        conn,
        """
        SELECT users.id, users.email, users.created_at,
               COUNT(pay_periods.id) AS period_count
        FROM users
        LEFT JOIN pay_periods ON pay_periods.user_id = users.id
        GROUP BY users.id
        ORDER BY users.created_at DESC
        """,
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_global_stats():
    conn = get_connection()
    total_users = _exec(conn, "SELECT COUNT(*) c FROM users").fetchone()["c"]
    total_periods = _exec(conn, "SELECT COUNT(*) c FROM pay_periods").fetchone()["c"]
    total_expense_entries = _exec(conn, "SELECT COUNT(*) c FROM daily_expenses").fetchone()["c"]
    total_expense_amount = _exec(conn, "SELECT COALESCE(SUM(amount), 0) s FROM daily_expenses").fetchone()["s"]
    total_income_amount = _exec(conn, "SELECT COALESCE(SUM(amount), 0) s FROM income_items").fetchone()["s"]
    conn.close()
    return {
        "total_users": total_users,
        "total_periods": total_periods,
        "total_expense_entries": total_expense_entries,
        "total_expense_amount": total_expense_amount,
        "total_income_amount": total_income_amount,
    }
