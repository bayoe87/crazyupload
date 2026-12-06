"""Background scheduler untuk antrean auto-upload (thread daemon, tanpa dependensi).

- Bangun dari thread sendiri; server tetap responsif.
- Satu job diproses per tick; jeda acak 3-10 menit dipaksakan antar upload
  lewat _gap_until, jadi tidak membanjiri API platform.
- Job gagal di-retry otomatis maks MAX_ATTEMPTS dengan backoff, lalu 'failed'.
- Kuota harian per akun: job yang jatuh tempo saat kuota habis ditunda +1 hari.
"""
import json
import random
import threading
import time
from datetime import datetime, timedelta

import db
import uploader

POLL_S = 15
MAX_ATTEMPTS = 3
RETRY_DELAY_S = 30 * 60
GAP_MIN_S, GAP_MAX_S = 3 * 60, 10 * 60
MAX_LOGS = 500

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
        "SELECT COUNT(*) AS c FROM upload_queue WHERE account_id=? AND status='done' "
        "AND date(updated_at)=date('now','localtime')", (account_id,))
    return int(r["c"]) if r else 0


def tick():
    """Proses satu job yang jatuh tempo (bila ada)."""
    global _gap_until
    now = datetime.now()
    if time.time() < _gap_until:
        return
    jobs = db.all_(
        "SELECT * FROM upload_queue WHERE status='scheduled' ORDER BY scheduled_at LIMIT 50")
    for job in jobs:
        try:
            sched = datetime.fromisoformat(job["scheduled_at"])
        except (TypeError, ValueError):
            sched = now
        if sched > now:
            continue
        acc = db.one("SELECT * FROM upload_accounts WHERE id=?", (job["account_id"],))
        if not acc or not acc["enabled"]:
            continue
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
    log(jid, "info", f"Mulai upload ke {acc['platform']} ({acc['name']}).")
    try:
        url = uploader.upload(job, acc)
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
        return
    db.update("upload_queue", jid, {"status": "done", "video_url": url, "last_error": None})
    log(jid, "info", f"Berhasil terupload: {url}")
