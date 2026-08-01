"""
app.py
Aplikasi Keuangan Pribadi - Streamlit + SQLite (multi-user + rekap email)

Cara jalankan (dari VS Code terminal):
    pip install -r requirements.txt
    streamlit run app.py

FITUR UTAMA
- Setiap orang bikin akun sendiri (email + password), data terpisah per akun.
- Periode Penggajian (bukan bulan kalender) karena gajian sekitar tanggal 24-26.
- Pendapatan mendukung mode "Nominal Tetap" dan "Dikalikan" (mis. tunjangan per hari).
- Jatah harian dihitung dari sisa anggaran / sisa hari periode, update otomatis.
- Export ke Excel.
- Rekap email otomatis dikirim ke masing-masing user saat periode mereka berakhir
  (dicek setiap kali ada yang membuka aplikasi ini, dengan pembatasan maksimal
  sekali per jam supaya tidak membebani server / kena rate limit Gmail).
"""

import hmac
import io
from datetime import date, datetime, timedelta

import pandas as pd
import streamlit as st

import db
import emailer

st.set_page_config(page_title="Keuangan Pribadi", page_icon="💰", layout="wide")

try:
    _database_url = st.secrets.get("database_url")
except Exception:
    _database_url = None

if not _database_url:
    st.title("⚠️ Database Belum Dikonfigurasi")
    st.error(
        "Secret `database_url` belum diisi. Aplikasi ini sekarang memakai PostgreSQL "
        "(Supabase) supaya data tidak hilang saat aplikasi di-redeploy atau tidur."
    )
    st.markdown(
        "**Cara mengisinya:**\n"
        "1. Buat project gratis di [supabase.com](https://supabase.com)\n"
        "2. Buka **Settings > Database > Connection string > URI** (pilih mode **Transaction**)\n"
        "3. Salin connection string-nya, isi password project Anda di dalamnya\n"
        "4. Tambahkan ke `.streamlit/secrets.toml` (lokal) atau menu **Settings > Secrets** "
        "(Streamlit Cloud):\n"
        "```toml\n"
        'database_url = "postgresql://postgres.xxxxx:PASSWORD@aws-0-xxxx.pooler.supabase.com:6543/postgres"\n'
        "```"
    )
    st.stop()

db.configure(_database_url)

try:
    db.init_db()
except Exception as e:
    st.title("⚠️ Gagal Terhubung ke Database")
    st.error(f"Detail error: {e}")
    st.info(
        "Cek lagi: apakah `database_url` sudah benar (password tidak salah ketik), "
        "dan apakah project Supabase Anda masih aktif (project gratis Supabase otomatis "
        "'dipause' kalau tidak ada aktivitas sama sekali selama 7 hari berturut-turut — "
        "data Anda tetap aman, tinggal klik 'Restore Project' di dashboard Supabase)."
    )
    st.stop()


# ==================== UTILITAS ====================

def format_rupiah(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return "Rp 0"
    sign = "-" if x < 0 else ""
    return f"{sign}Rp {abs(x):,.0f}".replace(",", ".")


# ==================== PENGIRIMAN REKAP TERTUNDA (dicek tiap ada yang buka app) ====================

def maybe_send_pending_recaps():
    """
    Dicek setiap kali aplikasi dibuka siapa pun (bahkan sebelum login), supaya
    semua user kebagian pengecekan meski mereka sendiri tidak sedang login.
    Dibatasi maksimal sekali per jam lewat app_meta supaya tidak berat.
    """
    try:
        gmail_address = st.secrets.get("gmail_address")
        gmail_app_password = st.secrets.get("gmail_app_password")
    except Exception:
        gmail_address, gmail_app_password = None, None

    if not gmail_address or not gmail_app_password:
        return  # kredensial belum diset, lewati diam-diam (mis. saat development lokal)

    last_check = db.get_meta("last_recap_check")
    now = datetime.utcnow()
    if last_check:
        try:
            last_dt = datetime.fromisoformat(last_check)
            if (now - last_dt).total_seconds() < 3600:
                return
        except ValueError:
            pass

    db.set_meta("last_recap_check", now.isoformat())

    pending = db.get_periods_pending_recap()
    for p in pending:
        ringkasan = db.hitung_ringkasan(p)
        income_items = db.get_income_items(p["id"])
        html = emailer.build_recap_html(p, ringkasan, income_items)
        subject = f"📊 Rekap Keuangan — {p['period_label']}"
        ok, err = emailer.send_email(p["user_email"], subject, html, gmail_address, gmail_app_password)
        if ok:
            db.mark_recap_sent(p["id"])


maybe_send_pending_recaps()


# ==================== RESET PASSWORD (halaman terpisah via link email) ====================

def get_app_base_url():
    try:
        return st.secrets.get("app_base_url", "http://localhost:8501")
    except Exception:
        return "http://localhost:8501"


def show_reset_password_page(token):
    st.title("🔒 Reset Password")

    info = db.validate_reset_token(token)
    if not info:
        st.error("Link reset ini tidak valid atau sudah kedaluwarsa (link hanya berlaku 1 jam sejak diminta).")
        if st.button("⬅️ Kembali ke Halaman Login"):
            st.query_params.clear()
            st.rerun()
        st.stop()

    st.caption(f"Mengatur ulang password untuk akun: **{info['user_email']}**")

    with st.form("form_reset_password"):
        new_pw = st.text_input("Password Baru (min. 6 karakter)", type="password")
        new_pw2 = st.text_input("Ulangi Password Baru", type="password")
        submitted = st.form_submit_button("Simpan Password Baru")
        if submitted:
            if new_pw != new_pw2:
                st.error("Password dan ulangi password tidak sama.")
            else:
                ok, err = db.reset_password_with_token(token, new_pw)
                if ok:
                    st.success("✅ Password berhasil diubah!")
                    st.session_state["_reset_done"] = True
                else:
                    st.error(err)

    if st.session_state.get("_reset_done"):
        if st.button("⬅️ Lanjut ke Halaman Login"):
            st.session_state.pop("_reset_done", None)
            st.query_params.clear()
            st.rerun()

    st.stop()


_reset_token_param = st.query_params.get("reset_token")
if _reset_token_param:
    show_reset_password_page(_reset_token_param)


# ==================== AUTENTIKASI: LOGIN / DAFTAR / LUPA PASSWORD ====================

def show_auth_screen():
    st.title("💰 Keuangan Pribadi")
    st.caption("Kelola pendapatan, pengeluaran, dan anggaran harian sesuai periode gajian Anda.")

    tab_login, tab_daftar, tab_lupa = st.tabs(["🔑 Login", "📝 Daftar Akun Baru", "❓ Lupa Password"])

    with tab_login:
        with st.form("form_login"):
            email = st.text_input("Email", key="login_email")
            password = st.text_input("Password", type="password", key="login_password")
            submitted = st.form_submit_button("Login")
            if submitted:
                user = db.authenticate_user(email, password)
                if user:
                    st.session_state["user"] = {"id": user["id"], "email": user["email"]}
                    st.rerun()
                else:
                    st.error("Email atau password salah.")

    with tab_daftar:
        with st.form("form_daftar"):
            email = st.text_input("Email", key="daftar_email")
            password = st.text_input("Password (min. 6 karakter)", type="password", key="daftar_password")
            password2 = st.text_input("Ulangi Password", type="password", key="daftar_password2")
            submitted = st.form_submit_button("Daftar")
            if submitted:
                if password != password2:
                    st.error("Password dan ulangi password tidak sama.")
                else:
                    user_id, err = db.create_user(email, password)
                    if err:
                        st.error(err)
                    else:
                        st.success("Akun berhasil dibuat! Silakan login lewat tab 🔑 Login.")

    with tab_lupa:
        st.caption("Masukkan email akun Anda, kami akan kirim link reset password (berlaku 1 jam).")
        with st.form("form_lupa_password"):
            email = st.text_input("Email", key="lupa_email")
            submitted = st.form_submit_button("Kirim Link Reset")
            if submitted:
                token = db.create_password_reset_token(email)
                if token:
                    try:
                        gmail_address = st.secrets.get("gmail_address")
                        gmail_app_password = st.secrets.get("gmail_app_password")
                    except Exception:
                        gmail_address, gmail_app_password = None, None

                    if gmail_address and gmail_app_password:
                        reset_link = f"{get_app_base_url()}?reset_token={token}"
                        html = emailer.build_reset_password_html(reset_link)
                        emailer.send_email(
                            email.strip().lower(), "🔒 Reset Password - Keuangan Pribadi",
                            html, gmail_address, gmail_app_password,
                        )
                # Pesan generik SELALU sama, baik email terdaftar maupun tidak,
                # supaya tidak bisa dipakai menebak-nebak email siapa saja yang punya akun.
                st.success("Jika email tersebut terdaftar, link reset password sudah dikirim. Silakan cek inbox (dan folder Spam).")


if "user" not in st.session_state:
    show_auth_screen()
    st.stop()

current_user = st.session_state["user"]


def get_admin_emails():
    try:
        raw = st.secrets.get("admin_emails", "")
    except Exception:
        raw = ""
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


is_admin = current_user["email"].lower() in get_admin_emails()


# ==================== SIDEBAR: AKUN, PILIH / BUAT PERIODE ====================

st.sidebar.title("💰 Keuangan Pribadi")
st.sidebar.caption(f"Masuk sebagai: **{current_user['email']}**")
if st.sidebar.button("🚪 Logout"):
    del st.session_state["user"]
    st.rerun()

st.sidebar.markdown("---")

all_periods = db.get_all_periods(current_user["id"])

if not all_periods:
    st.sidebar.warning("Belum ada periode penggajian. Buat dulu di bawah ini.")
    selected_period_id = None
else:
    period_labels = {p["id"]: p["period_label"] for p in all_periods}
    current = db.find_current_period(current_user["id"])
    default_id = current["id"] if current else all_periods[0]["id"]
    ids = list(period_labels.keys())
    selected_period_id = st.sidebar.selectbox(
        "Pilih Periode",
        ids,
        index=ids.index(default_id) if default_id in ids else 0,
        format_func=lambda pid: period_labels[pid],
    )

with st.sidebar.expander("➕ Tambah Periode Baru", expanded=(not all_periods)):
    st.caption("Periode dihitung dari tanggal gajian sampai sehari sebelum gajian berikutnya.")
    default_start = date.today()
    start_input = st.date_input("Gajian periode ini, tanggal berapa?", value=default_start, key="period_start")
    default_next = date(default_start.year + (1 if default_start.month == 12 else 0),
                         1 if default_start.month == 12 else default_start.month + 1,
                         min(default_start.day, 28))
    next_input = st.date_input("Perkiraan gajian bulan depan, tanggal berapa?", value=default_next, key="period_next")

    if next_input <= start_input:
        st.error("Tanggal gajian berikutnya harus setelah tanggal gajian periode ini.")
    else:
        preview_end = next_input - timedelta(days=1)
        preview_label = db.build_period_label(start_input, preview_end)
        preview_days = (preview_end - start_input).days + 1
        st.caption(f"Preview: periode **{preview_label}**, {preview_days} hari (s/d {preview_end.strftime('%d %b %Y')}).")
        if st.button("Buat Periode"):
            new_id = db.add_period(current_user["id"], start_input, next_input)
            st.success(f"Periode '{preview_label}' dibuat.")
            st.session_state["_just_created_period"] = new_id
            st.rerun()

if "_just_created_period" in st.session_state:
    selected_period_id = st.session_state.pop("_just_created_period")

if selected_period_id is None:
    if is_admin:
        st.sidebar.info("Anda belum punya periode sendiri, tapi menu Admin tetap bisa diakses.")
        page = "🛡️ Admin"
        period = None
    else:
        st.title(f"👋 Halo, {current_user['email']}")
        st.info("Silakan buat periode penggajian pertama Anda lewat menu di sidebar sebelah kiri.")
        st.stop()
else:
    period = db.get_period(selected_period_id)

    # Guard: pastikan periode yang dipilih benar-benar milik user ini
    if not db.period_belongs_to_user(selected_period_id, current_user["id"]):
        st.error("Periode tidak ditemukan atau bukan milik akun ini.")
        st.stop()

    menu_options = ["📊 Dashboard", "💵 Pendapatan", "🏠 Kebutuhan & Liburan", "📅 Anggaran Harian", "📥 Export Excel"]
    if is_admin:
        menu_options.append("🛡️ Admin")

    page = st.sidebar.radio("Menu", menu_options)

st.sidebar.markdown("---")
if period is not None:
    st.sidebar.caption(f"Periode aktif: **{period['period_label']}**")
    st.sidebar.caption(f"({period['start_date']} s/d {period['end_date']}, {db.days_in_period(period)} hari)")
    if period["recap_sent"]:
        st.sidebar.caption("✅ Rekap email periode ini sudah terkirim.")

    with st.sidebar.expander("🗑️ Hapus periode ini"):
        st.caption("Menghapus periode akan menghapus semua data pendapatan, kebutuhan, liburan, dan pengeluaran di dalamnya. Tidak bisa dibatalkan.")
        if st.button("Hapus Periode Ini", type="primary"):
            db.delete_period(selected_period_id)
            st.rerun()


# ==================== HALAMAN: DASHBOARD ====================

if page == "📊 Dashboard":
    st.title(f"📊 Dashboard — {period['period_label']}")
    st.caption(f"Gaji bulan {period['salary_month_label']} membiayai periode ini ({db.days_in_period(period)} hari)")

    r = db.hitung_ringkasan(period)

    col1, col2, col3 = st.columns(3)
    col1.metric("Total Pendapatan", format_rupiah(r["pendapatan"]))
    col2.metric("Kebutuhan Bulanan", format_rupiah(r["kebutuhan"]))
    col3.metric("Sisa Setelah Kebutuhan", format_rupiah(r["sisa_setelah_kebutuhan"]))

    col4, col5, col6 = st.columns(3)
    col4.metric("Estimasi Liburan", format_rupiah(r["liburan"]))
    col5.metric("Sisa Setelah Liburan", format_rupiah(r["sisa_setelah_liburan"]))
    col6.metric("Anggaran Periode Ini", format_rupiah(r["anggaran_periode"]))

    st.markdown("---")
    st.subheader("📅 Status Anggaran Harian")

    jatah, sisa_hari = db.hitung_jatah_harian(period, r["sisa_anggaran"])

    colA, colB, colC = st.columns(3)
    colA.metric("Total Pengeluaran s/d hari ini", format_rupiah(r["total_pengeluaran"]))
    colB.metric("Sisa Anggaran Periode", format_rupiah(r["sisa_anggaran"]))
    colC.metric(f"Jatah Harian ({sisa_hari} hari tersisa)", format_rupiah(jatah))

    if r["sisa_anggaran"] < 0:
        st.error(f"⚠️ Anggaran periode ini sudah minus! Pengeluaran melebihi jatah {format_rupiah(r['anggaran_periode'])}.")
    elif jatah < 30_000:
        st.warning("⚠️ Jatah harian mulai tipis, perlu lebih hemat sisa periode ini.")

    with st.container(border=True):
        st.markdown("##### 💡 Saran Alokasi (10% Dana Darurat & 10% Investasi)")
        c1, c2 = st.columns(2)
        c1.metric("Dana Darurat (10% Pendapatan)", format_rupiah(r["pendapatan"] * emailer.EMERGENCY_FUND_PCT))
        c2.metric("Investasi (10% Pendapatan)", format_rupiah(r["pendapatan"] * emailer.INVESTMENT_PCT))
        st.caption("Saran umum, bukan nasihat keuangan personal. Rincian ini juga akan dikirim lewat email rekap saat periode berakhir.")

    expenses = db.get_daily_expenses(period["id"])
    if expenses:
        df = pd.DataFrame(expenses)
        df["expense_date"] = pd.to_datetime(df["expense_date"])
        df = df.sort_values("expense_date")
        daily_sum = df.groupby("expense_date")["amount"].sum().reset_index()
        daily_sum["kumulatif"] = daily_sum["amount"].cumsum()
        daily_sum["sisa_anggaran"] = r["anggaran_periode"] - daily_sum["kumulatif"]

        st.markdown("#### Tren Sisa Anggaran Harian")
        chart_df = daily_sum.set_index("expense_date")[["sisa_anggaran"]]
        chart_df.columns = ["Sisa Anggaran"]
        st.line_chart(chart_df)

        st.markdown("#### Pengeluaran per Hari")
        bar_df = daily_sum.set_index("expense_date")[["amount"]]
        bar_df.columns = ["Pengeluaran"]
        st.bar_chart(bar_df)
    else:
        st.info("Belum ada data pengeluaran harian untuk periode ini. Input di menu 📅 Anggaran Harian.")


# ==================== HALAMAN: PENDAPATAN ====================

elif page == "💵 Pendapatan":
    st.title(f"💵 Pendapatan — Gaji Bulan {period['salary_month_label']}")
    st.caption(f"Gaji ini digunakan untuk membiayai periode {period['period_label']}.")

    mode_pilihan = st.radio(
        "Jenis input",
        ["Nominal Tetap", "Dikalikan (misal per hari)"],
        horizontal=True,
        help="Pakai 'Dikalikan' untuk komponen seperti Tunjangan Kehadiran yang dihitung per hari masuk.",
    )

    if mode_pilihan == "Nominal Tetap":
        with st.form("form_income_flat", clear_on_submit=True):
            c1, c2 = st.columns([2, 1])
            nama = c1.text_input("Nama Komponen (mis. Gaji Pokok, Tunjangan Jabatan)")
            jumlah = c2.number_input("Jumlah (Rp)", min_value=0, step=50_000, format="%d")
            submitted = st.form_submit_button("➕ Tambah")
            if submitted and nama and jumlah > 0:
                db.add_income_item(period["id"], nama, mode="flat", amount=jumlah)
                st.success(f"'{nama}' ditambahkan.")
                st.rerun()
    else:
        with st.form("form_income_multiplier", clear_on_submit=True):
            nama = st.text_input("Nama Komponen (mis. Tunjangan Kehadiran)")
            c1, c2 = st.columns(2)
            unit_amount = c1.number_input("Nominal per Satuan (Rp)", min_value=0, step=5_000, format="%d")
            quantity = c2.number_input("Jumlah / Kali (mis. hari masuk)", min_value=0, step=1, format="%d")
            if unit_amount and quantity:
                st.caption(f"Preview total: {format_rupiah(unit_amount)} × {quantity} = **{format_rupiah(unit_amount * quantity)}**")
            submitted = st.form_submit_button("➕ Tambah")
            if submitted and nama and unit_amount > 0 and quantity > 0:
                db.add_income_item(period["id"], nama, mode="per_unit", unit_amount=unit_amount, quantity=quantity)
                st.success(f"'{nama}' ditambahkan.")
                st.rerun()

    items = db.get_income_items(period["id"])
    if items:
        rows = []
        for it in items:
            rincian = f"{format_rupiah(it['unit_amount'])} x {int(it['quantity'])}" if it["mode"] == "per_unit" else "-"
            rows.append({"ID": it["id"], "Komponen": it["name"], "Rincian": rincian, "Jumlah": format_rupiah(it["amount"])})
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

        del_id = st.selectbox("Hapus item (pilih ID)", [None] + [i["id"] for i in items])
        if del_id and st.button("🗑️ Hapus"):
            db.delete_income_item(del_id)
            st.rerun()

        st.metric("Total Pendapatan Periode Ini", format_rupiah(db.total_income(period["id"])))
    else:
        st.info("Belum ada komponen pendapatan untuk periode ini.")


# ==================== HALAMAN: KEBUTUHAN & LIBURAN ====================

elif page == "🏠 Kebutuhan & Liburan":
    st.title(f"🏠 Kebutuhan & Liburan — {period['period_label']}")

    tab1, tab2, tab3 = st.tabs(["Kebutuhan Bulanan", "Estimasi Liburan", "Anggaran Periode"])

    with tab1:
        st.caption("Keperluan tetap sepanjang periode ini: cicilan, listrik, internet, dsb.")
        with st.form("form_needs", clear_on_submit=True):
            c1, c2 = st.columns([2, 1])
            nama = c1.text_input("Nama Kebutuhan")
            jumlah = c2.number_input("Jumlah (Rp)", min_value=0, step=50_000, format="%d", key="needs_amount")
            if st.form_submit_button("➕ Tambah") and nama and jumlah > 0:
                db.add_monthly_need(period["id"], nama, jumlah)
                st.rerun()

        items = db.get_monthly_needs(period["id"])
        if items:
            df = pd.DataFrame(items)[["id", "name", "amount"]]
            df.columns = ["ID", "Kebutuhan", "Jumlah"]
            df["Jumlah"] = df["Jumlah"].apply(format_rupiah)
            st.dataframe(df, use_container_width=True, hide_index=True)

            del_id = st.selectbox("Hapus item (pilih ID)", [None] + [i["id"] for i in items], key="del_needs")
            if del_id and st.button("🗑️ Hapus", key="btn_del_needs"):
                db.delete_monthly_need(del_id)
                st.rerun()

            st.metric("Total Kebutuhan Periode Ini", format_rupiah(db.total_monthly_needs(period["id"])))
        else:
            st.info("Belum ada data kebutuhan untuk periode ini.")

    with tab2:
        st.caption("Estimasi keperluan selama liburan (tiket, hotel, jajan, dsb).")
        with st.form("form_vacation", clear_on_submit=True):
            c1, c2 = st.columns([2, 1])
            desc = c1.text_input("Deskripsi")
            jumlah = c2.number_input("Jumlah (Rp)", min_value=0, step=50_000, format="%d", key="vac_amount")
            if st.form_submit_button("➕ Tambah") and desc and jumlah > 0:
                db.add_vacation_item(period["id"], desc, jumlah)
                st.rerun()

        items = db.get_vacation_items(period["id"])
        if items:
            df = pd.DataFrame(items)[["id", "description", "amount"]]
            df.columns = ["ID", "Deskripsi", "Jumlah"]
            df["Jumlah"] = df["Jumlah"].apply(format_rupiah)
            st.dataframe(df, use_container_width=True, hide_index=True)

            del_id = st.selectbox("Hapus item (pilih ID)", [None] + [i["id"] for i in items], key="del_vac")
            if del_id and st.button("🗑️ Hapus", key="btn_del_vac"):
                db.delete_vacation_item(del_id)
                st.rerun()

            st.metric("Total Estimasi Liburan", format_rupiah(db.total_vacation(period["id"])))
        else:
            st.info("Belum ada data estimasi liburan.")

    with tab3:
        st.caption("Anggaran harian untuk periode ini (default Rp 1.500.000, bisa disesuaikan).")
        new_budget = st.number_input(
            "Anggaran Periode (Rp)", min_value=0, step=100_000,
            value=int(period["budget_amount"]), format="%d",
        )
        if st.button("💾 Simpan Anggaran"):
            db.set_period_budget(period["id"], new_budget)
            st.success("Anggaran periode ini disimpan.")
            st.rerun()


# ==================== HALAMAN: ANGGARAN HARIAN ====================

elif page == "📅 Anggaran Harian":
    st.title(f"📅 Anggaran Harian — {period['period_label']}")

    r = db.hitung_ringkasan(period)
    start_d = db._parse(period["start_date"])
    end_d = db._parse(period["end_date"])

    with st.form("form_expense", clear_on_submit=True):
        c1, c2, c3 = st.columns([1, 2, 1])
        tgl = c1.date_input("Tanggal", value=max(min(date.today(), end_d), start_d), min_value=start_d, max_value=end_d)
        desc = c2.text_input("Keterangan (mis. Makan siang, Bensin)")
        jumlah = c3.number_input("Jumlah (Rp)", min_value=0, step=5_000, format="%d", key="exp_amount")
        if st.form_submit_button("➕ Catat Pengeluaran") and jumlah > 0:
            db.add_daily_expense(period["id"], tgl.strftime("%Y-%m-%d"), desc, jumlah)
            st.rerun()

    expenses = db.get_daily_expenses(period["id"])
    if expenses:
        df = pd.DataFrame(expenses)[["id", "expense_date", "description", "amount"]]
        df.columns = ["ID", "Tanggal", "Keterangan", "Jumlah"]
        df_display = df.copy()
        df_display["Jumlah"] = df_display["Jumlah"].apply(format_rupiah)
        st.dataframe(df_display, use_container_width=True, hide_index=True)

        del_id = st.selectbox("Hapus pengeluaran (pilih ID)", [None] + [i["id"] for i in expenses])
        if del_id and st.button("🗑️ Hapus"):
            db.delete_daily_expense(del_id)
            st.rerun()
    else:
        st.info("Belum ada pengeluaran tercatat untuk periode ini.")

    st.markdown("---")
    jatah, sisa_hari = db.hitung_jatah_harian(period, r["sisa_anggaran"])
    col1, col2, col3 = st.columns(3)
    col1.metric("Anggaran Periode", format_rupiah(r["anggaran_periode"]))
    col2.metric("Sisa Anggaran", format_rupiah(r["sisa_anggaran"]))
    col3.metric(f"Jatah Harian ({sisa_hari} hari tersisa)", format_rupiah(jatah))

    if r["sisa_anggaran"] < 0:
        st.error("⚠️ Pengeluaran sudah melebihi anggaran periode ini.")


# ==================== HALAMAN: EXPORT EXCEL ====================

elif page == "📥 Export Excel":
    st.title("📥 Export ke Excel")
    st.caption("Unduh data keuangan Anda dalam format .xlsx, dengan sheet terpisah per periode penggajian.")

    def build_excel_bytes(periods):
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            ringkasan_rows = []
            for p in periods:
                r = db.hitung_ringkasan(p)
                ringkasan_rows.append({
                    "Periode": p["period_label"],
                    "Gaji Bulan": p["salary_month_label"],
                    "Total Hari": db.days_in_period(p),
                    "Total Pendapatan": r["pendapatan"],
                    "Kebutuhan Bulanan": r["kebutuhan"],
                    "Sisa Setelah Kebutuhan": r["sisa_setelah_kebutuhan"],
                    "Estimasi Liburan": r["liburan"],
                    "Sisa Setelah Liburan": r["sisa_setelah_liburan"],
                    "Anggaran Periode": r["anggaran_periode"],
                    "Total Pengeluaran": r["total_pengeluaran"],
                    "Sisa Anggaran Akhir Periode": r["sisa_anggaran"],
                    "Saran Dana Darurat (10%)": r["pendapatan"] * emailer.EMERGENCY_FUND_PCT,
                    "Saran Investasi (10%)": r["pendapatan"] * emailer.INVESTMENT_PCT,
                })
            pd.DataFrame(ringkasan_rows).to_excel(writer, sheet_name="Ringkasan", index=False)

            income_rows, needs_rows, vac_rows = [], [], []
            for p in periods:
                for it in db.get_income_items(p["id"]):
                    rincian = f"{it['unit_amount']} x {it['quantity']}" if it["mode"] == "per_unit" else "-"
                    income_rows.append({
                        "Periode": p["period_label"], "Gaji Bulan": p["salary_month_label"],
                        "Komponen": it["name"], "Rincian": rincian, "Jumlah": it["amount"],
                    })
                for it in db.get_monthly_needs(p["id"]):
                    needs_rows.append({"Periode": p["period_label"], "Kebutuhan": it["name"], "Jumlah": it["amount"]})
                for it in db.get_vacation_items(p["id"]):
                    vac_rows.append({"Periode": p["period_label"], "Deskripsi": it["description"], "Jumlah": it["amount"]})

            pd.DataFrame(income_rows).to_excel(writer, sheet_name="Pendapatan", index=False)
            pd.DataFrame(needs_rows).to_excel(writer, sheet_name="Kebutuhan Bulanan", index=False)
            pd.DataFrame(vac_rows).to_excel(writer, sheet_name="Estimasi Liburan", index=False)

            for p in periods:
                exp = db.get_daily_expenses(p["id"])
                df = pd.DataFrame(exp)[["expense_date", "description", "amount"]] if exp else pd.DataFrame(
                    columns=["expense_date", "description", "amount"]
                )
                df.columns = ["Tanggal", "Keterangan", "Jumlah"]
                sheet_name = f"Pengeluaran {p['period_label']}"[:31]
                df.to_excel(writer, sheet_name=sheet_name, index=False)

        buffer.seek(0)
        return buffer

    mode = st.radio("Pilih cakupan export", ["Hanya periode aktif", "Semua periode"])

    if mode == "Hanya periode aktif":
        periods_to_export = [period]
        filename = f"keuangan_{period['period_label'].replace(' ', '_')}.xlsx"
    else:
        periods_to_export = all_periods
        filename = "keuangan_semua_periode.xlsx"

    excel_bytes = build_excel_bytes(periods_to_export)
    st.download_button(
        label="⬇️ Download Excel",
        data=excel_bytes,
        file_name=filename,
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


# ==================== HALAMAN: ADMIN ====================

elif page == "🛡️ Admin":
    st.title("🛡️ Admin — Semua Pengguna")
    st.caption(
        "Halaman ini hanya bisa diakses akun admin (diset lewat secret `admin_emails`). "
        "Berisi data keuangan seluruh pengguna — mohon dijaga kerahasiaannya."
    )

    stats = db.get_global_stats()
    c1, c2, c3 = st.columns(3)
    c1.metric("Total Akun Terdaftar", stats["total_users"])
    c2.metric("Total Periode Dibuat", stats["total_periods"])
    c3.metric("Total Catatan Pengeluaran", stats["total_expense_entries"])

    c4, c5 = st.columns(2)
    c4.metric("Total Pendapatan Tercatat (semua user)", format_rupiah(stats["total_income_amount"]))
    c5.metric("Total Pengeluaran Tercatat (semua user)", format_rupiah(stats["total_expense_amount"]))

    st.markdown("---")
    st.subheader("👥 Daftar Akun")

    users = db.get_all_users()
    if not users:
        st.info("Belum ada akun terdaftar.")
    else:
        df_users = pd.DataFrame(users)[["id", "email", "created_at", "period_count"]]
        df_users.columns = ["ID", "Email", "Tanggal Daftar", "Jumlah Periode"]
        st.dataframe(df_users, use_container_width=True, hide_index=True)

        st.markdown("---")
        st.subheader("🔍 Rincian Keuangan per User")

        user_options = {u["id"]: u["email"] for u in users}
        selected_uid = st.selectbox(
            "Pilih user untuk dilihat rinciannya",
            list(user_options.keys()),
            format_func=lambda uid: user_options[uid],
        )

        user_periods = db.get_all_periods(selected_uid)
        if not user_periods:
            st.info(f"{user_options[selected_uid]} belum punya periode apa pun.")
        else:
            for p in user_periods:
                with st.expander(f"📅 {p['period_label']}  (gaji bulan {p['salary_month_label']})"):
                    r = db.hitung_ringkasan(p)

                    colA, colB, colC = st.columns(3)
                    colA.metric("Total Pendapatan", format_rupiah(r["pendapatan"]))
                    colB.metric("Total Pengeluaran", format_rupiah(r["total_pengeluaran"]))
                    colC.metric("Sisa Anggaran", format_rupiah(r["sisa_anggaran"]))

                    st.caption(f"Periode: {p['start_date']} s/d {p['end_date']} ({db.days_in_period(p)} hari) "
                               f"| Rekap email: {'✅ sudah terkirim' if p['recap_sent'] else '⏳ belum terkirim'}")

                    income_items = db.get_income_items(p["id"])
                    if income_items:
                        st.markdown("**Rincian Pendapatan:**")
                        rows = []
                        for it in income_items:
                            rincian = f"{format_rupiah(it['unit_amount'])} x {int(it['quantity'])}" if it["mode"] == "per_unit" else "-"
                            rows.append({"Komponen": it["name"], "Rincian": rincian, "Jumlah": format_rupiah(it["amount"])})
                        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

                    needs = db.get_monthly_needs(p["id"])
                    if needs:
                        st.markdown("**Kebutuhan Bulanan:**")
                        rows = [{"Kebutuhan": it["name"], "Jumlah": format_rupiah(it["amount"])} for it in needs]
                        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

                    vacations = db.get_vacation_items(p["id"])
                    if vacations:
                        st.markdown("**Estimasi Liburan:**")
                        rows = [{"Deskripsi": it["description"], "Jumlah": format_rupiah(it["amount"])} for it in vacations]
                        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

                    expenses = db.get_daily_expenses(p["id"])
                    if expenses:
                        st.markdown("**Pengeluaran Harian:**")
                        rows = [{"Tanggal": it["expense_date"], "Keterangan": it["description"], "Jumlah": format_rupiah(it["amount"])} for it in expenses]
                        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
