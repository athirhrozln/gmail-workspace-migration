"""
migrate.py - Pindah emel Gmail peribadi -> Google Workspace (projek belajar)

Aliran:
  Gmail lama (IMAP + app password) --> baca "All Mail" SEKALI + label setiap emel
  --> Gmail API (service account, domain-wide delegation) --> akaun Workspace

Kelebihan berbanding IMAP import Google: setiap emel dibaca sekali sahaja
(bukan INBOX + All Mail berasingan), label dipindah terus.

Guna:
  python migrate.py akaun.csv               # migrasi penuh / sambung semula
  python migrate.py akaun.csv --since 2025-01-01
  python migrate.py akaun.csv --workers 3

Versi 28 Nov (2): ralat dipapar ringkas dengan saiz emel.
Versi 28 Nov: emel dihantar sebagai raw base64 (betulkan ralat 'ascii' codec untuk emel
ada emoji / huruf bukan Inggeris) + 8 emel serentak setiap akaun (lebih laju).

akaun.csv (JANGAN kongsi fail ini, ada app password):
  source_email,app_password,target_email
  old.staff@gmail.com,xxxx xxxx xxxx xxxx,staff@yourcompany.com
"""
import argparse
import base64
import csv
import imaplib
import io
import re
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseUpload

SCOPES = ["https://www.googleapis.com/auth/gmail.insert",
          "https://www.googleapis.com/auth/gmail.labels"]
KEY_FILE = "service-account.json"
STATE_DB = "progress.sqlite"
BATCH = 25
BIG_EMAIL = 4 * 1024 * 1024  # emel > 4 MB dihantar cara "resumable" (berperingkat)
THREADS = 8  # emel dihantar serentak untuk SATU akaun (had Gmail API ~10 import/saat setiap user)

# Label sistem Gmail (dari IMAP X-GM-LABELS) -> ID label sistem Gmail API
SYSTEM_LABELS = {"\\Inbox": "INBOX", "\\Sent": "SENT", "\\Starred": "STARRED",
                 "\\Important": "IMPORTANT"}
SKIP_LABELS = {"\\Draft", "\\Drafts", "\\Trash", "\\Spam", "\\All", "\\AllMail"}

db_lock = threading.Lock()
print_lock = threading.Lock()


def log(msg):
    with print_lock:
        print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# ---------- Bahagian IMAP ----------

def tokenize(s):
    """Pecahkan senarai IMAP: \\Inbox "Project/Client A" Kerja -> token."""
    out, i, n = [], 0, len(s)
    while i < n:
        c = s[i]
        if c.isspace():
            i += 1
        elif c == '"':
            j, buf = i + 1, []
            while j < n and s[j] != '"':
                if s[j] == "\\" and j + 1 < n:
                    j += 1
                buf.append(s[j])
                j += 1
            out.append("".join(buf))
            i = j + 1
        else:
            j = i
            while j < n and not s[j].isspace():
                j += 1
            out.append(s[i:j])
            i = j
    return out


def imap_utf7_decode(s):
    """Nama label IMAP guna 'modified UTF-7' (cth &AOk- untuk huruf khas)."""
    def repl(m):
        b = m.group(1)
        if b == "":
            return "&"
        b = b.replace(",", "/")
        b += "=" * (-len(b) % 4)
        return base64.b64decode(b).decode("utf-16-be")
    return re.sub(r"&([A-Za-z0-9+,]*)-", repl, s)


def parse_fetch_header(h):
    """Ambil UID, FLAGS dan X-GM-LABELS dari baris respon FETCH."""
    h = h.decode("utf-8", "replace") if isinstance(h, bytes) else h
    uid = int(re.search(r"UID (\d+)", h).group(1))
    fm = re.search(r"FLAGS \(([^)]*)\)", h)
    flags = fm.group(1).split() if fm else []
    lm = re.search(r"X-GM-LABELS \((.*?)\)(?= UID| FLAGS| BODY| INTERNALDATE|\s*$)", h)
    labels = [imap_utf7_decode(t) for t in tokenize(lm.group(1))] if lm else []
    return uid, flags, labels


def find_all_mail(imap):
    """Cari folder 'All Mail' ikut flag \\All (nama berbeza ikut bahasa Gmail)."""
    typ, data = imap.list()
    for line in data:
        line = line.decode("utf-8", "replace")
        if "\\All" in line:
            m = re.search(r'"([^"]+)"\s*$', line) or re.search(r"(\S+)\s*$", line)
            return m.group(1)
    return "[Gmail]/All Mail"


# ---------- Bahagian Gmail API ----------

def gmail_for(target):
    creds = service_account.Credentials.from_service_account_file(
        KEY_FILE, scopes=SCOPES).with_subject(target)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


_local = threading.local()


def gmail_thread(target):
    """Setiap thread ada sambungan Gmail sendiri (httplib2 tak selamat dikongsi antara thread)."""
    cache = getattr(_local, "svc", None)
    if cache is None:
        cache = _local.svc = {}
    if target not in cache:
        cache[target] = gmail_for(target)
    return cache[target]


def err_text(e):
    """Sebab ralat yang ringkas. HttpError: kod + sebab dari Google (tanpa URL panjang)."""
    if isinstance(e, HttpError):
        try:
            detail = e.error_details if e.error_details else ""
        except Exception:
            detail = ""
        return f"HTTP {e.resp.status}: {e.reason} {detail}".strip()
    return f"{type(e).__name__}: {e}"


def with_retry(fn, what):
    for attempt in range(6):
        try:
            return fn()
        except HttpError as e:
            code = e.resp.status
            if code in (429, 500, 502, 503, 504):
                wait = 2 ** attempt
                log(f"  {what}: HTTP {code}, cuba semula dalam {wait}s")
                time.sleep(wait)
                continue
            raise
    raise RuntimeError(f"{what}: gagal selepas 6 cubaan")


class LabelMap:
    def __init__(self, svc):
        self.svc = svc
        res = with_retry(lambda: svc.users().labels().list(userId="me").execute(), "senarai label")
        self.by_name = {l["name"]: l["id"] for l in res.get("labels", [])}

    def ids_for(self, labels, flags):
        ids = []
        for name in labels:
            if name in SKIP_LABELS:
                continue
            if name in SYSTEM_LABELS:
                ids.append(SYSTEM_LABELS[name])
            elif name.startswith("\\"):
                continue
            else:
                ids.append(self.get_or_create(name))
        if "\\Seen" not in flags:
            ids.append("UNREAD")
        if "\\Flagged" in flags and "STARRED" not in ids:
            ids.append("STARRED")
        return sorted(set(ids))

    def get_or_create(self, name):
        if name in self.by_name:
            return self.by_name[name]
        # cipta induk dulu supaya "Project/Client A" bersarang betul
        if "/" in name:
            self.get_or_create(name.rsplit("/", 1)[0])
        body = {"name": name, "labelListVisibility": "labelShow",
                "messageListVisibility": "show"}
        try:
            lab = with_retry(lambda: self.svc.users().labels().create(
                userId="me", body=body).execute(), f"cipta label {name}")
            self.by_name[name] = lab["id"]
        except HttpError as e:
            if e.resp.status == 409:  # dah wujud
                res = self.svc.users().labels().list(userId="me").execute()
                self.by_name = {l["name"]: l["id"] for l in res.get("labels", [])}
            else:
                raise
        return self.by_name[name]


# ---------- Rekod kemajuan (untuk sambung semula / delta) ----------

def db():
    con = sqlite3.connect(STATE_DB, check_same_thread=False)
    con.execute("""CREATE TABLE IF NOT EXISTS done(
        source TEXT, target TEXT, uidvalidity TEXT, uid INTEGER, status TEXT, note TEXT,
        PRIMARY KEY(source, target, uidvalidity, uid))""")
    return con


def done_uids(con, src, tgt, uv):
    with db_lock:
        rows = con.execute("SELECT uid FROM done WHERE source=? AND target=? AND uidvalidity=? "
                           "AND status='ok'", (src, tgt, uv)).fetchall()
    return {r[0] for r in rows}


def mark(con, src, tgt, uv, uid, status, note=""):
    with db_lock:
        con.execute("INSERT OR REPLACE INTO done VALUES (?,?,?,?,?,?)",
                    (src, tgt, uv, uid, status, note[:300]))
        con.commit()


def import_one(svc, raw, ids):
    """Hantar satu emel ke Gmail API.
    - Emel biasa (<= 4 MB): dihantar sebagai 'raw' (base64) dalam JSON. Selamat untuk
      emel yang ada emoji / huruf bukan Inggeris (cara multipart gagal: 'ascii' codec).
    - Emel besar (> 4 MB): dihantar cara resumable (berperingkat).
    Data dicipta semula setiap cubaan supaya retry tak hantar fail kosong."""
    if len(raw) <= BIG_EMAIL:
        body = {"raw": base64.urlsafe_b64encode(raw).decode("ascii"), "labelIds": ids}
        return svc.users().messages().import_(
            userId="me", body=body, internalDateSource="dateHeader",
            neverMarkSpam=True, processForCalendar=False).execute()
    media = MediaIoBaseUpload(io.BytesIO(raw), mimetype="message/rfc822", resumable=True)
    return svc.users().messages().import_(
        userId="me", body={"labelIds": ids}, media_body=media,
        internalDateSource="dateHeader", neverMarkSpam=True,
        processForCalendar=False).execute()


# ---------- Migrasi satu akaun ----------

def migrate_account(row, since, con):
    src, pw, tgt = row["source_email"].strip(), row["app_password"].replace(" ", ""), row["target_email"].strip()
    t0 = time.time()
    ok = fail = skip = 0
    imap = imaplib.IMAP4_SSL("imap.gmail.com")
    imap.login(src, pw)
    folder = find_all_mail(imap)
    imap.select(f'"{folder}"', readonly=True)
    uv = imap.response("UIDVALIDITY")[1][0].decode()
    crit = f'(SINCE "{datetime.strptime(since, "%Y-%m-%d"):%d-%b-%Y}")' if since else "ALL"
    typ, data = imap.uid("SEARCH", None, crit)
    uids = [int(x) for x in data[0].split()]
    already = done_uids(con, src, tgt, uv)
    todo = [u for u in uids if u not in already]
    skip = len(uids) - len(todo)
    log(f"{src} -> {tgt}: {len(uids)} emel dijumpai, {skip} dah dipindah, {len(todo)} untuk dipindah")

    svc = gmail_for(tgt)
    labels = LabelMap(svc)

    counter_lock = threading.Lock()

    def send(uid, raw, ids):
        nonlocal ok, fail
        try:
            with_retry(lambda: import_one(gmail_thread(tgt), raw, ids), f"import UID {uid}")
            mark(con, src, tgt, uv, uid, "ok")
            with counter_lock:
                ok += 1
        except Exception as e:
            mark(con, src, tgt, uv, uid, "fail", err_text(e))
            with counter_lock:
                fail += 1
            log(f"  GAGAL UID {uid} ({len(raw) / 1024 / 1024:.1f} MB): {err_text(e)[:300]}")

    with ThreadPoolExecutor(max_workers=THREADS) as pool:
        for i in range(0, len(todo), BATCH):
            chunk = todo[i:i + BATCH]
            typ, data = imap.uid("FETCH", ",".join(map(str, chunk)), "(UID FLAGS X-GM-LABELS BODY.PEEK[])")
            jobs = []
            for item in data:
                if not isinstance(item, tuple):
                    continue
                header, raw = item
                try:
                    uid, flags, labs = parse_fetch_header(header)
                except Exception as e:
                    log(f"  tak dapat baca header: {e}")
                    continue
                if "\\Draft" in labs or "\\Drafts" in labs:
                    mark(con, src, tgt, uv, uid, "ok", "draf dilangkau")
                    continue
                try:
                    ids = labels.ids_for(labs, flags)  # label dicipta di thread utama sahaja
                except Exception as e:
                    mark(con, src, tgt, uv, uid, "fail", err_text(e))
                    with counter_lock:
                        fail += 1
                    log(f"  GAGAL label UID {uid}: {err_text(e)[:300]}")
                    continue
                jobs.append(pool.submit(send, uid, raw, ids))
            for j in jobs:
                j.result()
            done = min(i + BATCH, len(todo))
            rate = (ok + fail) / max(time.time() - t0, 1) * 60
            log(f"{src}: {done}/{len(todo)} ({rate:.0f} emel/min)")

    imap.logout()
    mins = (time.time() - t0) / 60
    log(f"SIAP {src} -> {tgt}: {ok} berjaya, {fail} gagal, {skip} dilangkau, {mins:.1f} minit")
    return {"source": src, "target": tgt, "found": len(uids), "imported": ok,
            "failed": fail, "skipped": skip, "minutes": round(mins, 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--since", help="hanya emel selepas tarikh ini, YYYY-MM-DD")
    ap.add_argument("--workers", type=int, default=3, help="bilangan akaun serentak")
    a = ap.parse_args()
    with open(a.csv, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    con = db()
    results = []
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = [ex.submit(migrate_account, r, a.since, con) for r in rows]
        for fu, r in zip(futs, rows):
            try:
                results.append(fu.result())
            except Exception as e:
                log(f"AKAUN GAGAL {r['source_email']}: {e}")
                results.append({"source": r["source_email"], "target": r["target_email"],
                                "found": "", "imported": "", "failed": "", "skipped": "",
                                "minutes": "", "error": str(e)[:200]})
    name = f"laporan_{datetime.now():%Y%m%d_%H%M}.csv"
    with open(name, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["source", "target", "found", "imported", "failed",
                                          "skipped", "minutes", "error"])
        w.writeheader()
        for r in results:
            w.writerow(r)
    log(f"Laporan disimpan: {name}")


if __name__ == "__main__":
    sys.exit(main())
