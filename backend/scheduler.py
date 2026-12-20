"""Background scheduler untuk antrean auto-upload (thread daemon, tanpa dependensi).

Model "Cloud Scheduled Upload" (Metode 2):
- Platform dengan API remote-schedule (YouTube publishAt, Meta
  scheduled_publish_time) langsung di-upload SEKARANG oleh scheduler,
  lalu status menjadi 'remote_scheduled' — video tayang otomatis di
  server platform sesuai jadwal walau aplikasi/PC sudah ditutup.
- Platform tanpa remote-schedule (TikTok, Instagram Reels) tetap
  di-upload lokal tepat saat jadwal tiba (membutuhkan aplikasi aktif).
- Satu job diproses per tick; jeda acak 3-10 menit dipaksakan antar
  dispatch lewat _gap_until.
- Job gagal di-retry otomatis maks MAX_ATTEMPTS dengan backoff.
- Kuota harian per akun: job yang jatuh tempo saat kuota habis ditunda +1 hari.
"""
import json
import random
import threading
import time
from datetime import datetime, timedelta

import db
import uploader

POLL_S = 20
MAX_ATTEMPTS = 3
RETRY_DELAY_S = 30 * 60
GAP_MIN_S, GAP_MAX_S = 3 * 60, 10 * 60
MAX_LOGS = 500

# Platform yang mendukung penjadwalan di server platform (cloud schedule).
REMOTE_PLATFORMS = {"youtube", "facebook"}
# Platform tanpa remote-schedule -> upload lokal saat jadwal tiba.
LOCAL_PLATFORMS = {"tiktok", "instagram"}

_lock = threading.Lock()
_thread = None
_STOP = threading.Event()
_gap_until = 0.0


def start():
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return
        _STOP.clear()
        _thread = threading.Thread(target=_loop, daemon=True, name="klipku-scheduler")
        _thread.start()


def stop():
    _STOP.set()


def _loop():
    while not _STOP.wait(POLL_S):
        try:
            tick()
        except Exception as exc:  # noqa: BLE001
            log(None, "error", f"Scheduler error: {exc}")


def log(job_id, level, message):
    try:
        db.exec_(
            "INSERT INTO upload_logs(id, job_id, level, message, created_at) VALUES(?,?,?,?,?)",
            (db.new_id(), job_id, level, str(message)[:500], db.now()),
        )
        db.exec_(
            "DELETE FROM upload_logs WHERE id NOT IN "
            "(SELECT id FROM upload_logs ORDER BY created_at DESC LIMIT ?)", (MAX_LOGS,))
    except Exception:  # noqa: BLE001
        pass


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def quota_used_today(account_id: str) -> int:
    r = db.one(
        "SELECT COUNT(*) AS c FROM upload_queue WHERE account_id=? "
        "AND status IN ('done','remote_scheduled') "
        "AND date(updated_at)=date('now','localtime')", (account_id,))
    return int(r["c"]) if r else 0


def _job_sched(job) -> datetime:
    try:
        return datetime.fromisoformat(job["scheduled_at"])
    except (TypeError, ValueError):
        return datetime.now()


def tick():
    """Proses satu job: remote-dispatch (cloud) atau upload lokal yang jatuh tempo."""
    global _gap_until
    now = datetime.now()
    if time.time() < _gap_until:
        return
    jobs = db.all_(
        "SELECT * FROM upload_queue WHERE status='scheduled' ORDER BY scheduled_at LIMIT 50")
    for job in jobs:
        sched = _job_sched(job)
        acc = db.one("SELECT * FROM upload_accounts WHERE id=?", (job["account_id"],))
        if not acc or not acc["enabled"]:
            continue
        plat = acc["platform"]
        # Remote schedule hanya masuk akal bila jadwal masih di masa depan
        # (publishAt/scheduled_publish_time platform mensyaratkan waktu depan).
        can_remote = plat in REMOTE_PLATFORMS and sched > now + timedelta(minutes=2)
        if not can_remote and sched > now:
            continue  # platform lokal / jadwal lewat: tunggu jatuh tempo
        if quota_used_today(acc["id"]) >= int(acc["daily_quota"] or 20):
            db.update("upload_queue", job["id"], {"scheduled_at": _iso(sched + timedelta(days=1))})
            log(job["id"], "warn", "Kuota harian akun habis — dijadwalkan ulang besok.")
            continue
        _run(job, acc)
        _gap_until = time.time() + random.uniform(GAP_MIN_S, GAP_MAX_S)
        return


def _run(job: dict, acc: dict):
    jid = job["id"]
    db.update("upload_queue", jid, {"status": "uploading", "attempts": job["attempts"] + 1})
    sched = _job_sched(job)
    remote = acc["platform"] in REMOTE_PLATFORMS and sched > datetime.now() + timedelta(minutes=2)
    log(jid, "info", f"Mulai upload ke {acc['platform']} ({acc['name']}).")
    try:
        url, was_remote = uploader.upload(job, acc)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)[:480]
        attempts = job["attempts"] + 1
        if attempts >= MAX_ATTEMPTS:
            db.update("upload_queue", jid, {"status": "failed", "last_error": msg})
            log(jid, "error", f"Upload gagal (percobaan {attempts}): {msg}")
        else:
            nxt = datetime.now() + timedelta(seconds=RETRY_DELAY_S)
            db.update("upload_queue", jid, {
                "status": "scheduled", "scheduled_at": _iso(nxt), "last_error": msg})
            log(jid, "warn", f"Upload gagal, coba lagi {nxt:%d %b %H:%M}: {msg}")
        uploader.PROGRESS.pop(jid, None)
        return
    uploader.PROGRESS.pop(jid, None)
    if was_remote:
        db.update("upload_queue", jid, {
            "status": "remote_scheduled", "video_url": url, "last_error": None})
        log(jid, "info",
            f"Terjadwal di server {acc['platform']}: tayang {sched:%d %b %Y %H:%M}. "
            f"Link/ID: {url}. PC/aplikasi sudah aman untuk ditutup.")
    else:
        db.update("upload_queue", jid, {"status": "done", "video_url": url, "last_error": None})
        log(jid, "info", f"Berhasil terupload: {url}")
