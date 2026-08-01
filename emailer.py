"""
emailer.py
Modul penyusun konten & pengirim email rekap akhir periode.

Dipisah dari db.py dan app.py supaya:
- Bisa dites tanpa perlu Streamlit aktif (build_recap_html tidak bergantung ke st.secrets).
- Kredensial SMTP tetap jadi tanggung jawab pemanggil (app.py), bukan modul ini.
"""

import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

EMERGENCY_FUND_PCT = 0.10
INVESTMENT_PCT = 0.10


def format_rupiah(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return "Rp 0"
    sign = "-" if x < 0 else ""
    return f"{sign}Rp {abs(x):,.0f}".replace(",", ".")


def build_reset_password_html(reset_link):
    return f"""
    <div style="font-family: Arial, sans-serif; max-width: 500px; margin: 0 auto; color:#222;">
        <h2 style="color:#1a1a1a;">🔒 Reset Password</h2>
        <p>Kami menerima permintaan untuk mereset password akun Anda di
        Aplikasi Keuangan Pribadi.</p>
        <p style="margin:24px 0;">
            <a href="{reset_link}"
               style="background:#1a4d8f;color:#ffffff;padding:12px 24px;border-radius:6px;
                      text-decoration:none;display:inline-block;font-weight:bold;">
                Reset Password Saya
            </a>
        </p>
        <p style="color:#555;font-size:13px;">
            Link ini berlaku selama 1 jam. Kalau Anda tidak meminta reset password,
            abaikan saja email ini — password Anda tidak akan berubah.
        </p>
        <p style="color:#999;font-size:12px;">
            Kalau tombolnya tidak berfungsi, salin dan tempel link berikut ke browser:<br>
            {reset_link}
        </p>
    </div>
    """


def build_recap_html(period, ringkasan, income_items):
    """
    period: dict dari db.get_period() / db.get_periods_pending_recap()
    ringkasan: dict dari db.hitung_ringkasan(period)
    income_items: list dari db.get_income_items(period_id)
    """
    dana_darurat = ringkasan["pendapatan"] * EMERGENCY_FUND_PCT
    investasi = ringkasan["pendapatan"] * INVESTMENT_PCT

    income_rows_html = ""
    for it in income_items:
        if it["mode"] == "per_unit":
            rincian = f"{format_rupiah(it['unit_amount'])} &times; {int(it['quantity'])}"
        else:
            rincian = "-"
        income_rows_html += f"""
        <tr>
            <td style="padding:6px 10px;border-bottom:1px solid #eee;">{it['name']}</td>
            <td style="padding:6px 10px;border-bottom:1px solid #eee;color:#666;">{rincian}</td>
            <td style="padding:6px 10px;border-bottom:1px solid #eee;text-align:right;">{format_rupiah(it['amount'])}</td>
        </tr>
        """
    if not income_rows_html:
        income_rows_html = """
        <tr><td colspan="3" style="padding:6px 10px;color:#999;">Tidak ada data pendapatan tercatat.</td></tr>
        """

    status_sisa = "Sisa anggaran" if ringkasan["sisa_anggaran"] >= 0 else "⚠️ Anggaran minus (kelebihan pengeluaran)"

    html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; color:#222;">
        <h2 style="color:#1a1a1a;">📊 Rekap Keuangan — {period['period_label']}</h2>
        <p style="color:#555;">Gaji bulan <b>{period['salary_month_label']}</b> membiayai periode ini
        ({period['start_date']} s/d {period['end_date']}).</p>

        <h3 style="margin-top:24px;">💵 Rincian Pendapatan</h3>
        <table style="width:100%;border-collapse:collapse;font-size:14px;">
            <thead>
                <tr style="background:#f5f5f5;">
                    <th style="padding:6px 10px;text-align:left;">Komponen</th>
                    <th style="padding:6px 10px;text-align:left;">Rincian</th>
                    <th style="padding:6px 10px;text-align:right;">Jumlah</th>
                </tr>
            </thead>
            <tbody>
                {income_rows_html}
            </tbody>
        </table>

        <table style="width:100%;border-collapse:collapse;font-size:14px;margin-top:20px;">
            <tr><td style="padding:6px 0;">Total Pendapatan</td><td style="padding:6px 0;text-align:right;"><b>{format_rupiah(ringkasan['pendapatan'])}</b></td></tr>
            <tr><td style="padding:6px 0;">Kebutuhan Bulanan Tetap</td><td style="padding:6px 0;text-align:right;">-{format_rupiah(ringkasan['kebutuhan'])}</td></tr>
            <tr><td style="padding:6px 0;">Estimasi Liburan</td><td style="padding:6px 0;text-align:right;">-{format_rupiah(ringkasan['liburan'])}</td></tr>
            <tr><td style="padding:6px 0;border-top:1px solid #ddd;">Anggaran Harian Periode Ini</td><td style="padding:6px 0;border-top:1px solid #ddd;text-align:right;">{format_rupiah(ringkasan['anggaran_periode'])}</td></tr>
            <tr><td style="padding:6px 0;">Total Pengeluaran Harian</td><td style="padding:6px 0;text-align:right;">-{format_rupiah(ringkasan['total_pengeluaran'])}</td></tr>
            <tr><td style="padding:8px 0;font-size:16px;"><b>{status_sisa}</b></td><td style="padding:8px 0;text-align:right;font-size:16px;"><b>{format_rupiah(ringkasan['sisa_anggaran'])}</b></td></tr>
        </table>

        <div style="background:#f0f7ff;border-radius:8px;padding:16px;margin-top:24px;">
            <h3 style="margin-top:0;color:#1a4d8f;">💡 Saran Alokasi Bulan Depan</h3>
            <p style="margin:4px 0;">Dana Darurat (10% dari pendapatan): <b>{format_rupiah(dana_darurat)}</b></p>
            <p style="margin:4px 0;">Investasi (10% dari pendapatan): <b>{format_rupiah(investasi)}</b></p>
            <p style="margin:12px 0 0 0;color:#555;font-size:13px;">
                Ini saran umum (masing-masing 10% dari total pendapatan), bukan nasihat keuangan personal.
                Sesuaikan dengan kondisi dan prioritas keuangan Anda sendiri.
            </p>
        </div>

        <p style="color:#999;font-size:12px;margin-top:30px;">
            Email ini dikirim otomatis oleh Aplikasi Keuangan Pribadi Anda.
        </p>
    </div>
    """
    return html


def send_email(to_email, subject, html_body, smtp_address, smtp_app_password):
    """
    Kirim email lewat Gmail SMTP. Mengembalikan (berhasil: bool, pesan_error: str|None).
    """
    if not smtp_address or not smtp_app_password:
        return False, "Kredensial email (gmail_address / gmail_app_password) belum diset di Secrets."

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_address
    msg["To"] = to_email
    msg.attach(MIMEText(html_body, "html"))

    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=15) as server:
            server.starttls()
            server.login(smtp_address, smtp_app_password)
            server.sendmail(smtp_address, to_email, msg.as_string())
        return True, None
    except Exception as e:
        return False, str(e)
