"""
tandatangan.py - Pasang tandatangan e-mel seragam untuk ramai staf sekali gus (T6)

Aliran:
  staf.csv (nama, jawatan, telefon) --> templat HTML --> Gmail API (sendAs.patch)
  menggunakan service account + domain-wide delegation (skop gmail.settings.basic)

Guna:
  python tandatangan.py staf.csv --pratonton   # buat fail pratonton HTML sahaja, TIADA perubahan
  python tandatangan.py staf.csv               # pasang tandatangan (simpan backup dulu)
  python tandatangan.py --pulih backup_tandatangan_YYYYMMDD_HHMM.csv   # pulihkan tandatangan lama

staf.csv:
  email,nama,jawatan,telefon
  test1@athirahrozlan.com,Ali Bin Abu,Pegawai Akaun,+60 12-345 6789
"""
import argparse
import csv
import html
import sys
from datetime import datetime

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

SCOPES = ["https://www.googleapis.com/auth/gmail.settings.basic"]
KEY_FILE = "service-account.json"

# ---- Tukar ikut syarikat ----
SYARIKAT = "Nurul Athirah Rozlan (SA0660375-V)"
LAMAN_WEB = "https://athirahrozlan.com"
WARNA = "#0369A1"


def templat(r):
    """Bina HTML tandatangan. Gaya inline sahaja (Gmail buang <style>)."""
    e = {k: html.escape((v or "").strip()) for k, v in r.items()}
    tel = f'<br>Tel: {e["telefon"]}' if e.get("telefon") else ""
    web = html.escape(LAMAN_WEB)
    return (
        '<div style="font-family:Arial,sans-serif;font-size:13px;color:#333;line-height:1.4">'
        f'<b style="font-size:14px;color:{WARNA}">{e["nama"]}</b><br>'
        f'{e["jawatan"]}<br>'
        f'<b>{html.escape(SYARIKAT)}</b>'
        f'{tel}<br>'
        f'<a href="{web}" style="color:{WARNA};text-decoration:none">{web.replace("https://", "")}</a>'
        '</div>'
    )


def gmail_for(email):
    creds = service_account.Credentials.from_service_account_file(
        KEY_FILE, scopes=SCOPES).with_subject(email)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def ralat(e):
    if isinstance(e, HttpError):
        return f"HTTP {e.resp.status}: {e.reason}"
    return f"{type(e).__name__}: {e}"


def baca_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [r for r in csv.DictReader(f) if (r.get("email") or "").strip()]


def pratonton(rows):
    name = "pratonton_tandatangan.html"
    with open(name, "w", encoding="utf-8") as f:
        f.write('<!DOCTYPE html><meta charset="utf-8"><title>Pratonton tandatangan</title>'
                '<body style="font-family:Arial;background:#f4f6f8;padding:20px">')
        for r in rows:
            f.write(f'<p style="color:#888;font-size:12px">{html.escape(r["email"])}</p>'
                    f'<div style="background:#fff;padding:16px;border:1px solid #ddd;margin-bottom:20px">'
                    f'Salam,<br><br>[isi e-mel]<br><br>--<br>{templat(r)}</div>')
    print(f"Pratonton disimpan: {name} (buka dengan pelayar). Tiada perubahan dibuat.")


def pasang(rows):
    stamp = f"{datetime.now():%Y%m%d_%H%M}"
    backup, laporan = f"backup_tandatangan_{stamp}.csv", f"laporan_tandatangan_{stamp}.csv"
    ok = fail = 0
    with open(backup, "w", newline="", encoding="utf-8") as fb, \
         open(laporan, "w", newline="", encoding="utf-8") as fl:
        wb = csv.writer(fb); wb.writerow(["email", "signature_lama"])
        wl = csv.writer(fl); wl.writerow(["email", "status", "catatan"])
        for r in rows:
            email = r["email"].strip()
            try:
                sa = gmail_for(email).users().settings().sendAs()
                lama = sa.get(userId="me", sendAsEmail=email).execute().get("signature", "")
                wb.writerow([email, lama]); fb.flush()          # backup DULU sebelum tukar
                baru = templat(r)
                sa.patch(userId="me", sendAsEmail=email, body={"signature": baru}).execute()
                semak = sa.get(userId="me", sendAsEmail=email).execute().get("signature", "")
                if semak.strip():
                    ok += 1; wl.writerow([email, "ok", ""])
                    print(f"  OK     {email}")
                else:
                    fail += 1; wl.writerow([email, "gagal", "tandatangan kosong selepas patch"])
                    print(f"  GAGAL  {email}: tandatangan kosong selepas patch")
            except Exception as e:
                fail += 1; wl.writerow([email, "gagal", ralat(e)])
                print(f"  GAGAL  {email}: {ralat(e)}")
    print(f"SIAP: {ok} berjaya, {fail} gagal. Backup: {backup}  Laporan: {laporan}")


def pulih(path):
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        try:
            gmail_for(r["email"]).users().settings().sendAs().patch(
                userId="me", sendAsEmail=r["email"],
                body={"signature": r["signature_lama"]}).execute()
            print(f"  DIPULIH  {r['email']}")
        except Exception as e:
            print(f"  GAGAL    {r['email']}: {ralat(e)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv", nargs="?", help="staf.csv")
    ap.add_argument("--pratonton", action="store_true", help="buat fail HTML sahaja, tiada perubahan")
    ap.add_argument("--pulih", metavar="BACKUP_CSV", help="pulihkan tandatangan lama dari fail backup")
    a = ap.parse_args()
    if a.pulih:
        return pulih(a.pulih)
    if not a.csv:
        ap.error("perlukan staf.csv")
    rows = baca_csv(a.csv)
    print(f"{len(rows)} staf dalam {a.csv}")
    if a.pratonton:
        return pratonton(rows)
    pasang(rows)


if __name__ == "__main__":
    sys.exit(main())
