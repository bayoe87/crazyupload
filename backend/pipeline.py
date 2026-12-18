"""Antrian kerja + pipeline fetch -> transcribe -> detect -> render.

Satu worker thread: satu pekerjaan jalan pada satu waktu supaya laptop tetap ringan.
Progres dikirim sebagai event (dibaca UI lewat SSE).
"""
import hashlib
import json
import math
import os
import queue
import random
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import traceback
import wave
from datetime import datetime
from pathlib import Path

import db
import keys
from config import COOKIES_FILE, DATA, DEFAULT_OUTPUT, FFMPEG
from detect import detect, local_fallback
from fetch import download, download_audio, download_section, probe_url, safe_name
from proc import Cancelled, Job, probe, replace_file
from render import clip_segments, render_clip
import styles
from tracking import analyze
from transcribe import transcribe_groq

_q: "queue.Queue[tuple]" = queue.Queue()
_jobs: dict[str, Job] = {}
_events: dict[str, list] = {}
_cond = threading.Condition()
_jobs_lock = threading.Lock()


# ---------- event ----------

def emit(session_id, kind, **data):
    if kind == "log":
        # Cap waktu di setiap baris log teknis yang tampil di UI & SSE.
        t = data.get("text")
        if isinstance(t, str) and t and not t.startswith("["):
            data["text"] = f"[{datetime.now():%H:%M:%S}] {t}"
    with _cond:
        lst = _events.setdefault(session_id, [])
        lst.append({"seq": len(lst), "kind": kind, "ts": time.time(), **data})
        if len(lst) > 2000:
            del lst[:500]
            for i, e in enumerate(lst):
                e["seq"] = i
        _cond.notify_all()


_last_prog = {}


def progress(session_id, stage, pct, detail=None, force=False):
    """Kirim progres maksimal 4x per detik per sesi (kecuali force)."""
    now_ = time.time()
    if not force and now_ - _last_prog.get(session_id, 0) < 0.25:
        return
    _last_prog[session_id] = now_
    emit(session_id, "progress", stage=stage, pct=round(max(0.0, min(100.0, pct)), 1), detail=detail)


def last_progress(session_id):
    """Event progress terakhir sesi (untuk halaman Proses / monitor antrean)."""
    lst = _events.get(session_id) or []
    for e in reversed(lst):
        if e.get("kind") == "progress":
            return {"stage": e.get("stage"), "pct": e.get("pct", 0),
                    "detail": e.get("detail") or ""}
    return None


def events_since(session_id, seq, timeout=15.0):
    with _cond:
        lst = _events.get(session_id, [])
        if len(lst) <= seq:
            _cond.wait(timeout)
            lst = _events.get(session_id, [])
        return lst[seq:]


def log_line(session_id, text):
    emit(session_id, "log", text=text)
    s = db.one("SELECT output_dir FROM sessions WHERE id=?", (session_id,))
    if s:
        try:
            p = work_dir(session_id, s["output_dir"])
            p.mkdir(parents=True, exist_ok=True)
            with open(p / "pipeline.log", "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now():%H:%M:%S}] {text}\n")
        except OSError:
            pass


# ---------- path ----------

def output_root() -> Path:
    d = db.get_settings().get("output_dir")
    return Path(d) if d else DEFAULT_OUTPUT


def work_dir(session_id, output_dir) -> Path:
    return Path(output_dir) / ".work" / session_id


def result_dir(session) -> Path:
    # tanggal lokal laptop (created_at disimpan UTC)
    created = datetime.fromisoformat(session["created_at"].replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d")
    return Path(session["output_dir"]) / f"{created} {safe_name(session['title'] or 'video', 50)} ({session['id'][:4]})"


def clip_out_dir(res_dir, clip) -> Path:
    """Folder output per bahasa subtitle: klip yang diterjemahkan masuk
    subfolder bernama bahasa (mis. 'English') di dalam folder hasil."""
    lang = str((clip or {}).get("sub_lang") or "").strip().lower()
    if lang:
        try:
            from translate import TARGET_LANGUAGES
            name = TARGET_LANGUAGES.get(lang)
        except Exception:  # noqa: BLE001
            name = None
        if name:
            d = Path(res_dir) / safe_name(name, 40)
            d.mkdir(parents=True, exist_ok=True)
            return d
    return Path(res_dir)


# ---------- Smart Video Cache (anti download ulang) ----------

CACHE_MIN_BYTES = 1_000_000  # > 1 MB dianggap unduhan valid


def _cache_dir(output_dir) -> Path:
    return Path(output_dir) / ".cache_videos"


def _cache_key(url: str) -> str:
    return hashlib.sha1((url or "").strip().lower().encode("utf-8")).hexdigest()[:20]


def _cache_find(output_dir, url: str) -> dict | None:
    """Cari video hasil unduhan sebelumnya untuk URL yang sama."""
    key = _cache_key(url)
    vd = _cache_dir(output_dir)
    mp4 = vd / f"{key}.mp4"
    meta_p = vd / f"{key}.json"
    if not (mp4.is_file() and mp4.stat().st_size > CACHE_MIN_BYTES):
        return None
    meta = {}
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.is_file() else {}
    except Exception:  # noqa: BLE001
        meta = {}
    tr = None
    tr_p = vd / f"{key}.tr.json"
    try:
        if tr_p.is_file():
            tr = json.loads(tr_p.read_text(encoding="utf-8"))
            if not (tr.get("words") or []):
                tr = None
    except Exception:  # noqa: BLE001
        tr = None
    return {"path": mp4, "title": meta.get("title") or "", "channel": meta.get("channel") or "",
            "heatmap": meta.get("heatmap") or [], "url": url, "tr": tr}


def _cache_store_tr(output_dir, url: str, tr: dict) -> None:
    """Simpan transkrip per video_id/URL ke cache lokal (skip Whisper saat diproses ulang)."""
    try:
        if not tr or not tr.get("words"):
            return
        vd = _cache_dir(output_dir)
        vd.mkdir(parents=True, exist_ok=True)
        payload = {
            "engine": tr.get("engine") or "",
            "language": tr.get("language") or "",
            "words": tr.get("words") or [],
            "segments": tr.get("segments") or [],
        }
        (vd / f"{_cache_key(url)}.tr.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _cache_store(output_dir, url: str, src: Path, meta: dict) -> None:
    """Daftarkan file video ke cache (hardlink bila satu volume, fallback copy)."""
    try:
        vd = _cache_dir(output_dir)
        vd.mkdir(parents=True, exist_ok=True)
        key = _cache_key(url)
        dst = vd / f"{key}.mp4"
        if not dst.exists():
            try:
                os.link(src, dst)
            except OSError:
                shutil.copy2(src, dst)
        (vd / f"{key}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass  # cache opsional — jangan gagalkan pipeline


def _reuse_or_download(url, work: Path, opts, s, job, ev, log_line_fn=None, check_old=True,
                       stage="fetch", pct_lo=0.0, pct_hi=100.0):
    """Kembalikan dict {path,title,channel,heatmap} — pakai cache/session lama bila valid."""
    # 1) file hasil unduhan sesi ini masih ada (mis. retry setelah transkrip gagal)
    old = s.get("source_path") if check_old else None
    if old:
        p = Path(old)
        if p.is_file() and p.stat().st_size > CACHE_MIN_BYTES:
            try:
                probe(p)  # validasi ffprobe — file setengah jadi akan gagal di sini
                if log_line_fn:
                    log_line_fn("Menggunakan video tersimpan dari cache lokal (skip download)")
                return {"path": p, "title": s.get("title") or "", "channel": "",
                        "heatmap": json.loads(s.get("heatmap") or "[]") if s.get("heatmap") else []}
            except Exception:  # noqa: BLE001
                pass
    # 2) cache global per-URL di output_dir/.cache_videos/
    cached = _cache_find(s.get("output_dir") or DEFAULT_OUTPUT, url)
    if cached:
        # tautkan ke work dir agar konsisten dengan layout pipeline
        dst = work / "source.mp4"
        try:
            if not dst.exists():
                try:
                    os.link(cached["path"], dst)
                except OSError:
                    shutil.copy2(cached["path"], dst)
            cached["path"] = dst
        except Exception:  # noqa: BLE001
            pass
        if log_line_fn:
            log_line_fn("Menggunakan video tersimpan dari cache lokal (skip download)")
        return cached
    # 3) unduh normal lalu daftarkan ke cache
    st_cur = db.get_settings()
    got = download(
        url, work, opts["resolution"], job, ev,
        language=s.get("language"),
        cookies_mode=st_cur.get("cookies_mode") or "off",
        cookies_browser=st_cur.get("cookies_browser") or "firefox",
        cookies_file=COOKIES_FILE,
        stage=stage, pct_lo=pct_lo, pct_hi=pct_hi,
    )
    _cache_store(s.get("output_dir") or DEFAULT_OUTPUT, url, got["path"], {
        "title": got.get("title") or "", "channel": got.get("channel") or "",
        "heatmap": got.get("heatmap") or [], "url": url, "ts": db.now(),
    })
    return got


# ---------- API dipanggil server ----------

DETECT_HARD_TIMEOUT_S = 45.0


def _detect_guarded(tr, total_dur, clip_count, clip_duration, provider, model, key, job, ev,
                    heatmap=None, prompt=None, compile_mode=False):
    """detect() dengan pagar waktu keras — AI yang macet tidak boleh menggantung
    pipeline; fallback ke heatmap + transkrip lokal (<1 dtk)."""
    import concurrent.futures
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    fut = pool.submit(detect, tr, total_dur, clip_count, clip_duration,
                      provider, model, key, job, ev,
                      heatmap=heatmap, prompt=prompt, compile_mode=compile_mode)
    # Groq chunked butuh waktu lebih lama (multi-blok + retry rate limit).
    timeout_s = 300.0 if provider == "groq" and not compile_mode else DETECT_HARD_TIMEOUT_S
    try:
        return fut.result(timeout=timeout_s)
    except concurrent.futures.TimeoutError:
        pool.shutdown(wait=False)  # jangan tunggu thread AI yang macet
        ev("log", text="AI melebihi batas waktu — momen diambil dari heatmap + transkrip.")
        return local_fallback(tr, total_dur, clip_count, clip_duration,
                              heatmap=heatmap, compile_mode=compile_mode)
    finally:
        pool.shutdown(wait=False)


def _ensure_output_dir(requested: str | None, st: dict) -> Path:
    """Pastikan folder hasil bisa ditulis; jika folder default diblokir (mis. Controlled Folder Access), fallback ke DATA/output."""
    custom = bool(requested or st.get("output_dir"))
    target = Path(requested or st.get("output_dir") or DEFAULT_OUTPUT)

    def _try_dir(p: Path):
        p.mkdir(parents=True, exist_ok=True)
        probe_f = p / ".klipku-write-test"
        probe_f.write_text("ok", encoding="utf-8")
        probe_f.unlink(missing_ok=True)

    try:
        _try_dir(target)
        return target
    except OSError as e:
        if not custom:
            fallback = DATA / "output"
            try:
                _try_dir(fallback)
                return fallback
            except OSError:
                pass
        raise ValueError(
            f"Folder hasil tidak bisa ditulis ({target}): {e}. Buka Pengaturan → Folder hasil → Ganti ke folder lain."
        ) from None


def create_session(params: dict) -> dict:
    st = db.get_settings()
    sid = db.new_id()
    out = _ensure_output_dir(params.get("output_dir"), st)
    src_type = "url" if params.get("url") else "file"
    provider = params.get("provider") or st.get("provider") or "groq"
    if provider == "gemini":
        provider = "groq"
    model = params.get("model") or st.get("model") or "llama-3.1-8b-instant"
    if str(model).startswith("gemini"):
        model = "llama-3.1-8b-instant"
    tmode = params.get("transcribe_mode") or st.get("transcribe_mode") or "groq"
    if tmode in ("online", "gemini"):
        tmode = "groq"
    if tmode not in ("offline", "groq"):
        tmode = "groq"
    clip_count = max(1, min(20, int(params.get("clip_count") or st.get("clip_count") or 5)))
    clip_dur = params.get("clip_duration") or st.get("clip_duration") or "30-60"
    if clip_dur not in ("30", "60", "90", "30-60", "60-90"):
        clip_dur = "30-60"
    db.exec_(
        "INSERT INTO sessions(id, source_type, source_url, source_path, title, provider, model, transcribe_mode, "
        "clip_count, clip_duration, stage, output_dir, language, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            sid, src_type, params.get("url"), params.get("file_path"),
            Path(params["file_path"]).stem if src_type == "file" else None,
            provider, model, tmode, clip_count, clip_dur, "queued", str(out),
            params.get("language"), db.now(), db.now(),
        ),
    )
    sub_lang = (params.get("subtitle_lang") or "").strip().lower()
    if sub_lang not in ("", "id", "en", "ms", "ja", "ko"):
        sub_lang = ""
    raw_urls = [str(u).strip() for u in (params.get("urls") or []) if str(u).strip()]
    # kustomisasi judul (font/ukuran/warna) & subtitle per sesi
    title_style = {}
    if params.get("title_font") and styles.font_family_known(str(params["title_font"])):
        title_style["font"] = str(params["title_font"])[:60]
    if params.get("title_size"):
        try:
            title_style["size"] = max(24, min(260, int(params["title_size"])))
        except (TypeError, ValueError):
            pass
    if params.get("title_color") and str(params["title_color"]).startswith("#"):
        title_style["color"] = str(params["title_color"])[:9]
    # Template Universal: frame 9:16 + logo kreator + nama channel medsos
    if params.get("uni_template"):
        title_style["uni_template"] = str(params["uni_template"])[:120]
    if params.get("title_fx") in ("normal", "box", "lines_tb", "hollow", "brackets",
                                  "corner", "dash", "yellow_box", "tiltbox",
                                  "brackets_bold", "search", "left_bracket", "subbar",
                                  "twotone", "lowerthird", "corners", "block_lines"):
        title_style["fx"] = str(params["title_fx"])
    if params.get("creator_logo"):
        lp = str(params["creator_logo"]).strip()
        if Path(lp).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and len(lp) <= 400:
            title_style["creator_logo"] = lp
    if params.get("logo_size") is not None:
        try:
            title_style["logo_size"] = max(0.05, min(1.0, float(params["logo_size"])))
        except (TypeError, ValueError):
            pass
    cn = params.get("channel_names")
    if isinstance(cn, dict):
        clean = {k: str(cn.get(k) or "").strip()[:60] for k in ("youtube", "facebook", "instagram", "tiktok")}
        clean = {k: v for k, v in clean.items() if v}
        if clean:
            title_style["channels"] = clean
    bc = str(params.get("brand_color") or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", bc):
        title_style["brand_color"] = bc
    try:
        bs = float(params.get("brand_size") or 0)
        if 8 <= bs <= 160:
            title_style["brand_size"] = bs
    except (TypeError, ValueError):
        pass
    sub_font = str(params.get("sub_font") or "").strip()[:80]
    sub_size = params.get("sub_size")
    sub_color = str(params.get("sub_color") or "").strip()
    if sub_font or sub_size or sub_color:
        base = styles.get(params.get("caption_style_id") or st.get("caption_style_id") or styles.DEFAULT_ID) or {}
        vals = {
            "name": f"Kustom {sid[:6]}",
            "font_family": sub_font if sub_font and styles.font_family_known(sub_font) else base.get("font_family"),
            "font_size": int(sub_size) if sub_size else base.get("font_size"),
            "color": sub_color if sub_color.startswith("#") else base.get("color"),
        }
        vals["font_size"] = max(20, min(200, int(vals["font_size"] or 88)))
        csid = db.new_id()
        b = base or {}
        def _bv(k, default):
            v = vals.get(k, b.get(k, default))
            return v if v is not None else default
        db.exec_(
            "INSERT INTO caption_styles(id, name, builtin, font_family, font_size, color, highlight_color, "
            "outline_color, outline_px, bold, uppercase, box, words_per_line, position_y, template, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (csid, vals["name"], 0,
             _bv("font_family", "Arial"), _bv("font_size", 88),
             _bv("color", "#FFFFFF"), _bv("highlight_color", "#FACC15"),
             _bv("outline_color", "#000000"), int(_bv("outline_px", 4)),
             int(bool(_bv("bold", 1))), int(bool(_bv("uppercase", 0))), int(bool(_bv("box", 0))),
             int(_bv("words_per_line", 0) or 0), float(_bv("position_y", 0.70)),
             str(_bv("template", "") or ""), db.now(), db.now()))
        caption_csid = csid
    else:
        caption_csid = _safe_style_id(
            params.get("caption_style_id") or st.get("caption_style_id") or styles.DEFAULT_ID)
    opts = {
        "format": params.get("format") or "face916",
        "resolution": params.get("resolution") or st.get("resolution") or "1080p",
        "subtitle_on": 1 if params.get("subtitle_on", True) else 0,
        "subtitle_lang": sub_lang,
        "gaming_split": float(params.get("gaming_split") or 0.50),
        "caption_style_id": caption_csid,
        "title_overlay": 1 if params.get("title_overlay") else 0,
        "hook_clip_on": 1 if params.get("hook_clip_on") else 0,
        "prompt": (params.get("prompt") or "").strip()[:300],
        "compile_mode": 1 if params.get("compile_mode") else 0,
        "output_dest": str(params.get("output_dest") or "folder")[:20],
        "urls": raw_urls if len(raw_urls) > 1 else [],
        "title_style": title_style,
        "auto_full": 1 if params.get("auto_full") else 0,
        "manual_cut": params.get("manual_cut") or None,
    }
    db.update("sessions", sid, {"opts": json.dumps(opts)})
    _jobs[sid] = Job()
    _q.put(("pipeline", sid, opts))
    emit(sid, "stage", stage="queued")
    return db.one("SELECT * FROM sessions WHERE id=?", (sid,))


def retry(session_id):
    """Ulangi pipeline sesi yang gagal/dibatalkan dengan pilihan yang sama."""
    s = db.one("SELECT * FROM sessions WHERE id=?", (session_id,))
    opts = json.loads(s.get("opts") or "{}")
    st = db.get_settings()
    opts = {"format": "face916", "resolution": st["resolution"], "subtitle_on": 1, "subtitle_lang": "",
            "gaming_split": 0.50,
            "caption_style_id": st.get("caption_style_id") or styles.DEFAULT_ID, "title_overlay": 0,
            "hook_clip_on": 0, "prompt": "", "compile_mode": 0, "urls": [], **opts}
    # pakai pengaturan terbaru: biasanya user baru memperbaiki key/mode/provider sebelum Coba lagi
    with _jobs_lock:
        if session_id in _jobs:
            raise SessionBusy("Sesi ini masih dalam proses, tunggu hingga selesai.")
        db.update("sessions", session_id, {"stage": "queued", "error": None,
                                           "transcribe_mode": st["transcribe_mode"],
                                           "provider": st["provider"], "model": st["model"]})
        _jobs[session_id] = Job()
        emit(session_id, "stage", stage="queued")
        _q.put(("pipeline", session_id, opts))


class SessionBusy(RuntimeError):
    pass


def render_again(session_id, clip_ids=None):
    with _jobs_lock:
        if session_id in _jobs:
            raise SessionBusy("Sesi ini masih dalam proses, tunggu hingga selesai.")
        db.update("sessions", session_id, {"stage": "queued", "error": None})
        _jobs[session_id] = Job()
        _q.put(("render", session_id, {"clip_ids": clip_ids}))


def cancel(session_id):
    job = _jobs.get(session_id)
    if not job:
        return
    log_line(session_id, "Permintaan batalkan diterima — menghentikan proses…")
    job.cancel()
    # Paksa-final 10 dtk kemudian bila worker belum selesai — mis. macet di
    # panggilan native (cv2/ffmpeg) yang tidak bisa mengecek flag batal.
    t = threading.Timer(10.0, _force_cancel_session, args=(session_id, job))
    t.daemon = True
    t.start()


def _force_cancel_session(sid, job):
    """Bila worker belum selesai 10 dtk setelah Batalkan: bunuh proses anak
    yang tersisa dan tetap tandai sesi Dibatalkan (thread worker adalah
    daemon — bila ia bangun nanti, handler Cancelled menulis status yang sama)."""
    try:
        if _jobs.get(sid) is not job:
            return  # sudah selesai atau sudah ada job baru (retry)
        job.cancel()  # bunuh proses anak yang mungkin baru lahir
        db.update("sessions", sid, {"stage": "cancelled", "error": None})
        db.exec_("UPDATE clips SET status='cancelled' WHERE session_id=? "
                 "AND status IN ('pending','tracking','rendering')", (sid,))
        emit(sid, "stage", stage="cancelled")
        log_line(sid, "Membatalkan dipaksa setelah 10 dtk — status Dibatalkan.")
    except Exception:  # noqa: BLE001
        pass


def queue_variant(vid, attempt):
    _q.put(("variant", vid, {"attempt": attempt}))


def _safe_style_id(csid):
    """caption_style_id yang masih ada di DB; kalau sudah dihapus -> gaya default.
    Mencegah FOREIGN KEY constraint failed saat insert clips."""
    try:
        if csid and db.one("SELECT id FROM caption_styles WHERE id=?", (csid,)):
            return csid
    except Exception:  # noqa: BLE001
        pass
    return styles.DEFAULT_ID


def _clip_needs_review(c: dict) -> bool:
    """Mode otomatis: klip 'ragu' -> daftar Perlu dicek (tidak dihitung siap upload).

    Ragu = hasil retry longgar AI, pengisi heatmap/otomatis, atau skor rendah."""
    if c.get("loose_retry"):
        return True
    reason = str(c.get("reason") or "").lower()
    if "pengisi otomatis" in reason or "heatmap" in reason:
        return True
    try:
        if int(c.get("score_total") or 0) < 55:
            return True
    except (TypeError, ValueError):
        pass
    return False


def _auto_summary(sid: str) -> dict:
    """Ringkasan mode otomatis: siap upload / perlu dicek / gagal (+ alasan)."""
    clips = db.all_("SELECT status, needs_review, error, hook_title, rank FROM clips "
                    "WHERE session_id=? ORDER BY rank", (sid,))
    ready = review = failed = 0
    reasons = []
    for c in clips:
        if c["status"] == "failed":
            failed += 1
            r = (c.get("error") or "gagal render").strip()
            reasons.append(f"#{c['rank']}: {r[:120]}")
        elif c["status"] == "done":
            if c.get("needs_review"):
                review += 1
            else:
                ready += 1
    return {"ready": ready, "review": review, "failed": failed,
            "total": len(clips), "fail_reasons": reasons[:10]}


def _auto_done_report(sid: str):
    """Emit + log ringkasan akhir untuk sesi mode otomatis."""
    try:
        summ = _auto_summary(sid)
    except Exception:  # noqa: BLE001
        return
    emit(sid, "auto_done", **summ)
    log_line(sid, f"Mode otomatis selesai: {summ['ready']} siap upload, "
                  f"{summ['review']} perlu dicek, {summ['failed']} gagal.")
    for r in summ["fail_reasons"]:
        log_line(sid, f"  Gagal {r}")


def _resume_auto_sessions():
    """Saat app dibuka ulang: lanjutkan sesi mode-otomatis yang belum selesai."""
    try:
        rows = db.all_("SELECT id, stage, opts FROM sessions "
                       "WHERE stage IN ('queued','fetch','transcribe','detect','fetch_clips','render')")
    except Exception:  # noqa: BLE001
        return
    for r in rows:
        try:
            opts = json.loads(r["opts"] or "{}")
        except Exception:  # noqa: BLE001
            opts = {}
        if not opts.get("auto_full"):
            continue
        sid = r["id"]
        with _jobs_lock:
            if sid in _jobs:
                continue
            _jobs[sid] = Job()
        if r["stage"] == "render":
            unfinished = [c["id"] for c in db.all_(
                "SELECT id FROM clips WHERE session_id=? AND status != 'done'", (sid,))]
            if not unfinished:
                db.update("sessions", sid, {"stage": "done", "error": None})
                with _jobs_lock:
                    _jobs.pop(sid, None)
                continue
            _q.put(("render", sid, {"clip_ids": unfinished}))
            emit(sid, "stage", stage="render")
            log_line(sid, "Dilanjutkan otomatis setelah aplikasi dibuka ulang.")
        else:
            _q.put(("pipeline", sid, opts))
            emit(sid, "stage", stage="queued")
            log_line(sid, "Dilanjutkan otomatis setelah aplikasi dibuka ulang.")


def start_worker():
    threading.Thread(target=_worker, name="klipku-worker", daemon=True).start()
    threading.Thread(target=_resume_auto_sessions, name="klipku-resume", daemon=True).start()


# ---------- worker ----------

def _worker():
    while True:
        kind, sid, opts = _q.get()
        if kind == "variant":
            import variants
            try:
                variants.run(sid, opts["attempt"])
            except Exception:
                traceback.print_exc()
            finally:
                _q.task_done()
            continue
        job = _jobs.get(sid) or Job()
        stop_wd = threading.Event()
        wd = threading.Thread(target=_stage_watchdog, args=(sid, job, stop_wd),
                              name=f"klipku-wd-{sid[:6]}", daemon=True)
        wd.start()
        try:
            if kind == "pipeline":
                _run_pipeline(sid, opts, job)
            else:
                _run_render(sid, opts.get("clip_ids"), job)
        except Cancelled:
            tmsg = getattr(job, "timeout_msg", None)
            if tmsg:
                db.update("sessions", sid, {"stage": "error", "error": tmsg})
                emit(sid, "stage", stage="error", error=tmsg)
                log_line(sid, f"ERROR: {tmsg}")
            else:
                db.update("sessions", sid, {"stage": "cancelled", "error": None})
                db.exec_("UPDATE clips SET status='cancelled' WHERE session_id=? AND status IN ('pending','tracking','rendering')", (sid,))
                emit(sid, "stage", stage="cancelled")
                log_line(sid, "Dibatalkan.")
        except Exception as e:  # noqa: BLE001
            if job.cancelled.is_set() and not getattr(job, "timeout_msg", None):
                # Worker bangun dengan error biasa padahal user sudah membatalkan —
                # status akhir tetap Dibatalkan, bukan Gagal.
                db.update("sessions", sid, {"stage": "cancelled", "error": None})
                db.exec_("UPDATE clips SET status='cancelled' WHERE session_id=? "
                         "AND status IN ('pending','tracking','rendering')", (sid,))
                emit(sid, "stage", stage="cancelled")
                log_line(sid, "Dibatalkan.")
            else:
                msg = str(e) or e.__class__.__name__
                low = msg.lower()
                if "foreign key" in low or "integrityerror" in low:
                    msg = ("Data klip gagal disimpan karena referensi tidak valid "
                           "(kemungkinan gaya subtitle sudah dihapus). Coba lagi — sistem kini "
                           "otomatis memakai gaya default. Detail: " + msg[:160])
                elif "no such table" in low or "no such column" in low:
                    msg = "Struktur database belum lengkap — restart aplikasi lalu coba lagi. Detail: " + msg[:160]
                db.update("sessions", sid, {"stage": "error", "error": msg})
                emit(sid, "stage", stage="error", error=msg)
                log_line(sid, "ERROR " + msg + "\n" + traceback.format_exc()[-1500:])
        finally:
            stop_wd.set()
            _stage_since.pop(sid, None)
            with _jobs_lock:
                if _jobs.get(sid) is job:
                    _jobs.pop(sid)
            _q.task_done()


# Batas waktu maksimum per tahap — tahap yang menggantung (mis. retry AI
# tanpa henti) dihentikan otomatis dan ditandai gagal, bukan menggantung.
STAGE_LIMITS = {"fetch": 5400.0, "transcribe": 7200.0, "detect": 5400.0,
                "fetch_clips": 5400.0, "render": 21600.0}
_stage_since: dict[str, float] = {}


def _stage_watchdog(sid, job: Job, stop: threading.Event):
    """Periksa tiap 20 dtk: tahap berjalan melebihi STAGE_LIMITS -> batalkan job."""
    while not stop.wait(20):
        try:
            row = db.one("SELECT stage FROM sessions WHERE id=?", (sid,))
            stage = row["stage"] if row else ""
            if not stage or stage in ("done", "error", "cancelled"):
                return
            t0 = _stage_since.get(sid)
            limit = STAGE_LIMITS.get(stage)
            if t0 and limit and time.time() - t0 > limit:
                job.timeout_msg = (f"Tahap '{STAGE_DETAIL.get(stage, stage)}' "
                                   f"melewati batas {int(limit / 60)} menit — dihentikan otomatis.")
                log_line(sid, f"WARNING: tahap {stage} > {int(limit / 60)} mnt — membatalkan job.")
                job.cancel()
                return
        except Exception:  # noqa: BLE001
            pass


def _stage(sid, stage):
    _stage_since[sid] = time.time()
    # error dari tahap sebelumnya tidak boleh tampil saat tahap baru berjalan
    db.update("sessions", sid, {"stage": stage, "error": None})
    emit(sid, "stage", stage=stage)
    log_line(sid, f"== {STAGE_DETAIL.get(stage, stage)}")


def _maybe_translate_clips(sid, s, opts, words, total_dur, job: Job):
    sub_lang = (opts.get("subtitle_lang") or "").strip().lower()
    if not (sub_lang and opts.get("subtitle_on")):
        return
    from translate import TARGET_LANGUAGES, translate_clip_words
    if sub_lang not in TARGET_LANGUAGES:
        return
    clip_rows = db.all_("SELECT * FROM clips WHERE session_id=? ORDER BY rank", (sid,))
    log_line(sid, f"Menerjemahkan subtitle ke {TARGET_LANGUAGES[sub_lang]} ({len(clip_rows)} klip)")
    for ci, crow in enumerate(clip_rows):
        job.check()
        progress(sid, "detect", round(90 + (ci / max(1, len(clip_rows))) * 10, 1),
                 f"Menerjemahkan subtitle klip {ci + 1} dari {len(clip_rows)}", force=True)
        try:
            segs = clip_segments(crow, total_dur)
            res_tr = translate_clip_words(
                words, segs, sub_lang,
                s["provider"], s["model"], keys.get(s["provider"]), job,
                hook_title=crow["hook_title"],
            )
            upd = {}
            if res_tr["overrides"]:
                upd["caption_overrides"] = json.dumps(res_tr["overrides"], ensure_ascii=False)
                upd["sub_lang"] = sub_lang
            if res_tr.get("hook_title"):
                upd["hook_title"] = res_tr["hook_title"]
            if upd:
                db.update("clips", crow["id"], upd)
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            log_line(sid, f"Klip {crow['rank']}: terjemahan subtitle dilewati ({e}), pakai teks asli.")


def _run_multilink_pipeline(sid, s, opts, work: Path, job: Job, ev):
    """Unduh, transkrip, cari momen terbaik dari beberapa link, lalu gabungkan jadi 1 video sumber & klip kompilasi."""
    urls = [str(u).strip() for u in (opts.get("urls") or []) if str(u).strip()]
    n = len(urls)
    st_cur = db.get_settings()
    ck_mode = st_cur.get("cookies_mode") or "off"
    ck_browser = st_cur.get("cookies_browser") or "firefox"
    log_line(sid, f"Mode Multi-Link: {n} video sumber akan digabung menjadi 1 klip kompilasi")

    # 1. fetch semua sumber
    _stage(sid, "fetch")
    sources = []
    for i, url in enumerate(urls):
        job.check()
        sub_work = work / f"src_{i:02d}"
        sub_work.mkdir(parents=True, exist_ok=True)
        def sub_ev(kind, i=i, n=n, **d):
            if kind == "progress":
                pct = ((i + (d.get("pct", 0) / 100.0)) / n) * 100.0
                progress(sid, "fetch", pct, f"Mengunduh video {i + 1} dari {n}")
            else:
                emit(sid, kind, **d)
        progress(sid, "fetch", round(i * 100 / n, 1), f"Mengunduh video {i + 1} dari {n}", force=True)
        got = _reuse_or_download(
            url, sub_work, opts, s, job, sub_ev,
            log_line_fn=lambda m, i=i: log_line(sid, f"Sumber {i + 1}: {m}"),
            check_old=False,  # source_path sesi = video gabungan, bukan per-URL
        )
        inf = probe(got["path"])
        sources.append({
            "url": url, "path": got["path"], "title": got["title"],
            "channel": got.get("channel") or "",
            "heatmap": got.get("heatmap") or [], "info": inf, "work": sub_work,
            "tr": got.get("tr"),
        })
        log_line(sid, f"Sumber {i + 1}/{n}: {got['title']} ({inf['duration']:.0f} dtk)")

    # 2. transcribe semua sumber
    _stage(sid, "transcribe")
    for i, item in enumerate(sources):
        job.check()
        def sub_ev_tr(kind, i=i, n=n, **d):
            if kind == "progress":
                pct = ((i + (d.get("pct", 0) / 100.0)) / n) * 100.0
                progress(sid, "transcribe", pct, f"Transkrip video {i + 1} dari {n}")
            else:
                emit(sid, kind, **d)
        progress(sid, "transcribe", round(i * 100 / n, 1), f"Transkrip video {i + 1} dari {n}", force=True)
        tr = item.get("tr")
        if tr and tr.get("words"):
            log_line(sid, f"Transkrip sumber {i + 1}: memakai cache (skip Whisper)")
        elif s["transcribe_mode"] == "offline":
            from whisper_local import transcribe_offline
            tr = transcribe_offline(
                item["path"], item["info"]["duration"],
                st_cur.get("whisper_model") or "small", s["language"], job, sub_ev_tr,
            )
        else:
            tr = transcribe_groq(
                item["path"], item["info"]["duration"], item["work"],
                keys.get("groq"), s["language"], job, sub_ev_tr,
            )
            _cache_store_tr(s.get("output_dir") or DEFAULT_OUTPUT, item["url"], tr)
        item["tr"] = tr
        log_line(sid, f"Transkrip sumber {i + 1}/{n}: {len(tr['words'])} kata")

    # 3. detect momen terbaik dari masing-masing sumber
    _stage(sid, "detect")
    prompt = (opts.get("prompt") or "").strip()
    target_total = {"30": 35.0, "60": 65.0, "90": 90.0, "30-60": 55.0, "60-90": 85.0}.get(s["clip_duration"], 60.0)
    per_src_cap = max(8.0, min(35.0, (target_total / max(1, n)) * 1.15))
    per_src_dur = "30" if per_src_cap <= 35.0 else "30-60"
    # Jumlah momen per link: mode kompilasi = 1 (digabung 1 klip),
    # mode biasa = clip_count user (1-20) per link.
    picks_per_src = 1 if opts.get("compile_mode") else max(1, min(20, int(s["clip_count"] or 1)))
    picks = []
    for i, item in enumerate(sources):
        job.check()
        progress(sid, "detect", round(i * 75 / n, 1), f"AI mencari momen video {i + 1} dari {n}", force=True)
        chosen_list = []
        try:
            found = _detect_guarded(
                item["tr"], item["info"]["duration"], picks_per_src, per_src_dur,
                s["provider"], s["model"], keys.get(s["provider"]), job, ev,
                heatmap=item["heatmap"], prompt=prompt, compile_mode=False,
            )
            chosen_list = list(found or [])[:picks_per_src]
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            log_line(sid, f"Sumber {i + 1}/{n}: deteksi AI dilewati ({e}), pakai potongan awal.")
        if not chosen_list:
            dur_s = float(item["info"]["duration"] or 15.0)
            chosen_list = [{
                "start_s": 0.0, "end_s": min(dur_s, per_src_cap),
                "score_total": 75, "score_hook": 75, "score_flow": 75, "score_value": 75,
                "heat_score": 0, "hook_title": item["title"][:80], "reason": "",
            }]
        for chosen in chosen_list:
            ss = max(0.0, float(chosen["start_s"]))
            ee = min(float(item["info"]["duration"] or chosen["end_s"]), float(chosen["end_s"]))
            if ee - ss > per_src_cap:
                ee = ss + per_src_cap
            if ee - ss < 1.5:
                ee = min(float(item["info"]["duration"] or ss + 5.0), ss + 5.0)
            picks.append((item, chosen, round(ss, 3), round(ee, 3)))

    # 4. potong & normalisasi tiap segmen lalu gabungkan jadi 1 master video sumber
    progress(sid, "detect", 80.0, f"Menggabungkan {len(picks)} potongan sumber", force=True)
    out_w, out_h = (1280, 720) if opts["resolution"] == "720p" else (1920, 1080)
    parts = []
    merged_words = []
    merged_tr_segs = []
    clip_segs = []
    offset = 0.0

    for i, (item, chosen, ss, ee) in enumerate(picks):
        job.check()
        seg_dur = max(1.0, ee - ss)
        part = work / f"merged_part_{i:02d}.mp4"
        vf = (f"scale={out_w}:{out_h}:force_original_aspect_ratio=decrease:flags=lanczos,"
              f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30")
        job.run([
            FFMPEG, "-hide_banner", "-y",
            "-ss", f"{ss:.3f}", "-t", f"{seg_dur:.3f}", "-i", item["path"],
            "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
            "-movflags", "+faststart", part,
        ])
        pinfo = probe(part)
        actual_dur = max(0.5, float(pinfo.get("duration") or seg_dur))
        parts.append(part)
        for w in item["tr"]["words"]:
            if w["e"] <= ss or w["s"] >= ee:
                continue
            ws = max(0.0, max(w["s"], ss) - ss)
            we = min(actual_dur, min(w["e"], ee) - ss)
            if we > ws:
                merged_words.append({"t": w["t"], "s": round(offset + ws, 3), "e": round(offset + we, 3)})
        for ts in item["tr"].get("segments") or []:
            if ts["e"] <= ss or ts["s"] >= ee:
                continue
            ts_s = max(0.0, max(ts["s"], ss) - ss)
            ts_e = min(actual_dur, min(ts["e"], ee) - ss)
            if ts_e > ts_s:
                merged_tr_segs.append({"s": round(offset + ts_s, 3), "e": round(offset + ts_e, 3), "text": ts["text"]})
        clip_segs.append({"s": round(offset, 3), "e": round(offset + actual_dur, 3), "note": item["title"][:70]})
        offset += actual_dur

    concat_list = work / "concat_sources.txt"
    concat_lines = [f"file '{str(p.resolve()).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for p in parts]
    concat_list.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
    merged_src = work / "source_merged.mp4"
    job.run([
        FFMPEG, "-hide_banner", "-y", "-f", "concat", "-safe", "0", "-i", concat_list,
        "-c", "copy", "-movflags", "+faststart", merged_src,
    ])
    merged_info = probe(merged_src)
    total_dur = max(1.0, float(merged_info.get("duration") or offset))
    session_title = f"Kompilasi {len(picks)} video · {sources[0]['title'][:42]}"
    db.update("sessions", sid, {
        "source_path": str(merged_src), "title": session_title, "duration_s": total_dur,
        "width": merged_info["width"], "height": merged_info["height"], "fps": merged_info["fps"],
        "heatmap": "[]",
    })
    engine_lbl = sources[0]["tr"].get("engine") or "multi"
    db.exec_("INSERT OR REPLACE INTO transcripts(session_id, engine, words, segments, created_at) VALUES(?,?,?,?,?)",
             (sid, engine_lbl, json.dumps(merged_words), json.dumps(merged_tr_segs), db.now()))

    src_channels = list(dict.fromkeys(it.get("channel") for it, _c, _s, _e in picks if it.get("channel")))
    src_channel = " + ".join(src_channels)[:80]

    fo_json = json.dumps({opts["format"]: opts.get("title_style") or {}}, ensure_ascii=False)
    db.exec_("DELETE FROM clips WHERE session_id=?", (sid,))
    cap_id = _safe_style_id(opts.get("caption_style_id"))
    if cap_id != opts.get("caption_style_id"):
        log_line(sid, "Gaya subtitle tersimpan sudah dihapus — dipakai gaya default.")
    clip_row = (
        "INSERT INTO clips(id, session_id, rank, start_s, end_s, score_total, score_hook, score_flow, score_value, "
        "heat_score, reason, hook_title, title_options, format, subtitle_on, gaming_split, resolution, source_channel, status, caption_style_id, "
        "title_overlay, hook_clip_on, peak_s, segments, format_options, needs_review, title_pending, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
    )

    def _score(chosen, key, default=80):
        try:
            return int(round(max(0.0, min(100.0, float(chosen.get(key) or default)))))
        except (TypeError, ValueError):
            return default

    if opts.get("compile_mode") or len(picks) == 1 and len(sources) == 1:
        # Mode kompilasi / single-link: 1 klip mencakup seluruh segmen gabungan.
        avg_sc = round(sum(p[1].get("score_total", 80) for p in picks) / max(1, len(picks)))
        avg_hook = round(sum(p[1].get("score_hook", avg_sc) for p in picks) / max(1, len(picks)))
        avg_flow = round(sum(p[1].get("score_flow", avg_sc) for p in picks) / max(1, len(picks)))
        avg_val = round(sum(p[1].get("score_value", avg_sc) for p in picks) / max(1, len(picks)))
        hook_title = (picks[0][1].get("hook_title") or session_title)[:80]
        reason = f"Gabungan momen terbaik dari {len(picks)} link video ({round(total_dur)} dtk)" + (f" · {prompt}" if prompt else "")
        db.exec_(clip_row, (
            db.new_id(), sid, 1, 0.0, round(total_dur, 3), avg_sc, avg_hook, avg_flow, avg_val,
            0, reason[:300], hook_title, "[]", opts["format"], opts["subtitle_on"], opts["gaming_split"],
            opts["resolution"], src_channel or None, "pending", cap_id, opts["title_overlay"],
            opts.get("hook_clip_on", 0), clip_segs[0]["s"],
            json.dumps(clip_segs, ensure_ascii=False), fo_json,
            1 if _clip_needs_review({"reason": reason, "score_total": avg_sc}) else 0,
            0, db.now(), db.now()),
        )
    else:
        # Mode multi-link biasa: 1 klip per segmen (momen) dari tiap link.
        for rank, ((item, chosen, _ss, _ee), seg) in enumerate(zip(picks, clip_segs), start=1):
            hook_title = (chosen.get("hook_title") or item["title"] or session_title)[:80]
            reason = f"Momen {rank} dari {item['title'][:60]}" + (f" · {prompt}" if prompt else "")
            ch = (item.get("channel") or "")[:80] or None
            db.exec_(clip_row, (
                db.new_id(), sid, rank, seg["s"], seg["e"],
                _score(chosen, "score_total"), _score(chosen, "score_hook"),
                _score(chosen, "score_flow"), _score(chosen, "score_value"),
                int(round(max(0.0, min(100.0, float(chosen.get("heat_score") or 0))))),
                reason[:300], hook_title, "[]", opts["format"], opts["subtitle_on"], opts["gaming_split"],
                opts["resolution"], ch, "pending", cap_id, opts["title_overlay"],
                opts.get("hook_clip_on", 0), seg["s"],
                json.dumps([seg], ensure_ascii=False), fo_json,
                1 if _clip_needs_review(chosen) else 0,
                0, db.now(), db.now()),
            )
    log_line(sid, f"Multi-Link siap: {len(picks)} klip dari {len(sources)} sumber ({total_dur:.1f} dtk total, {len(merged_words)} kata)")
    _maybe_translate_clips(sid, s, opts, merged_words, total_dur, job)
    emit(sid, "clips")

    # 5. render
    _run_render(sid, None, job, merged_info)


def _run_pipeline(sid, opts, job: Job):
    s = db.one("SELECT * FROM sessions WHERE id=?", (sid,))
    work = work_dir(sid, s["output_dir"])
    work.mkdir(parents=True, exist_ok=True)
    def ev(kind, **d):
        if kind == "progress":
            progress(sid, d["stage"], d.get("pct", 0), d.get("detail") or STAGE_DETAIL.get(d["stage"]))
        else:
            emit(sid, kind, **d)

    if s["source_type"] == "url" and len(opts.get("urls") or []) >= 2:
        _run_multilink_pipeline(sid, s, opts, work, job, ev)
        return

    # Alur hemat data (YouTube): metadata -> audio -> transkrip -> momen ->
    # unduh hanya potongan klip. Kegagalan audio/metadata -> alur video penuh.
    if _smart_download(s):
        try:
            _run_smart_pipeline(sid, s, opts, work, job, ev)
            return
        except _FallbackFull as fb:
            log_line(sid, f"{fb} — beralih ke alur video penuh.")

    # 1. fetch
    _stage(sid, "fetch")
    heatmap = []
    src_channel = ""
    if s["source_type"] == "url":
        st_cur = db.get_settings()
        ck_mode = st_cur.get("cookies_mode") or "off"
        ck_browser = st_cur.get("cookies_browser") or "firefox"
        if ck_mode == "file" and COOKIES_FILE.is_file():
            log_line(sid, "Cookies YouTube: file cookies.txt")
        elif ck_mode == "browser":
            log_line(sid, f"Cookies YouTube: browser {ck_browser}")
        got = _reuse_or_download(
            s["source_url"], work, opts, s, job, ev,
            log_line_fn=lambda m: log_line(sid, m),
        )
        src, title, heatmap = got["path"], got["title"], got.get("heatmap") or []
        src_channel = got.get("channel") or ""
    else:
        src, title = Path(s["source_path"]), s["title"]
        if not src.exists():
            raise RuntimeError(f"File tidak ditemukan: {src}")
    info = probe(src)
    db.update("sessions", sid, {
        "source_path": str(src), "title": title, "duration_s": info["duration"],
        "width": info["width"], "height": info["height"], "fps": info["fps"],
        "heatmap": json.dumps(heatmap),
    })
    log_line(sid, f"Video: {title} | {info['width']}x{info['height']} | {info['duration']:.0f} detik"
                  + (f" | Heatmap YouTube: {len(heatmap)} segmen" if heatmap else ""))

    # 2. transcribe — pakai cache transkrip per video / sesi sebelumnya
    _stage(sid, "transcribe")
    tr = _transcribe_block(sid, s, src, info["duration"], work, job, ev,
                           prefetched_tr=got.get("tr") if s["source_type"] == "url" else None)

    # 3. detect + simpan momen (atau potong manual sesuai input user)
    _stage(sid, "detect")
    if opts.get("manual_cut"):
        _insert_manual_clip(sid, s, opts, tr, info["duration"], job, ev)
    else:
        _detect_insert_clips(sid, s, opts, tr, info["duration"], heatmap, src_channel, job, ev)

    # 4. render
    _run_render(sid, None, job, info)


def _transcribe_block(sid, s, src, duration, work, job, ev, prefetched_tr=None):
    """Transkrip sumber (video penuh ATAU file audio) -> simpan ke tabel transcripts."""
    tr = prefetched_tr
    if not tr:
        old_tr = db.one("SELECT engine, words, segments FROM transcripts WHERE session_id=?", (sid,))
        if old_tr:
            try:
                tr = {"engine": old_tr["engine"], "words": json.loads(old_tr["words"] or "[]"),
                      "segments": json.loads(old_tr["segments"] or "[]")}
                if tr["words"]:
                    log_line(sid, "Transkrip: memakai data transkrip sesi sebelumnya (skip Whisper)")
                else:
                    tr = None
            except Exception:  # noqa: BLE001
                tr = None
    if not tr:
        if s["transcribe_mode"] == "offline":
            from whisper_local import transcribe_offline
            tr = transcribe_offline(src, duration, db.get_settings().get("whisper_model") or "small",
                                    s["language"], job, ev)
        else:
            tr = transcribe_groq(src, duration, work, keys.get("groq"), s["language"], job, ev)
        if s["source_type"] == "url":
            _cache_store_tr(s.get("output_dir") or DEFAULT_OUTPUT, s["source_url"], tr)
    db.exec_("INSERT OR REPLACE INTO transcripts(session_id, engine, words, segments, created_at) VALUES(?,?,?,?,?)",
             (sid, tr["engine"], json.dumps(tr["words"]), json.dumps(tr["segments"]), db.now()))
    if tr.get("language") and not s["language"]:
        db.update("sessions", sid, {"language": tr["language"]})
    log_line(sid, f"Transkrip: {len(tr['words'])} kata")
    return tr


MIN_CLIP_DUR = 60.0  # aturan produk: klip momen tidak boleh di bawah 1 menit


def _enforce_min_clip_dur(clips, total_dur):
    """Perpanjang klip < MIN_CLIP_DUR detik jadi 60 dtk.

    Batas akhir: awal klip berikutnya (jangan menelan klip lain) atau akhir
    sumber; bila itu tidak cukup, geser awal ke belakang. Mutasi dict klip."""
    clips.sort(key=lambda c: float(c.get("start_s") or 0))
    for i, c in enumerate(clips):
        s = float(c.get("start_s") or 0)
        e = float(c.get("end_s") or 0)
        if e - s >= MIN_CLIP_DUR:
            continue
        limit = total_dur
        for c2 in clips[i + 1:]:
            s2 = float(c2.get("start_s") or 0)
            if s2 > s + 1:
                limit = min(limit, s2)
                break
        new_e = min(limit, s + MIN_CLIP_DUR)
        new_s = s
        if new_e - new_s < MIN_CLIP_DUR:
            # mentok batas — mundurkan awal selama masih muat
            new_s = max(0.0, min(s, new_e - MIN_CLIP_DUR))
            if new_e - new_s < MIN_CLIP_DUR:
                new_e = min(total_dur, new_s + MIN_CLIP_DUR)
        c["start_s"], c["end_s"] = round(new_s, 3), round(new_e, 3)
        pk = c.get("peak_s")
        if pk is not None:
            c["peak_s"] = round(max(c["start_s"], min(float(pk), c["end_s"] - 0.5)), 3)


def _detect_insert_clips(sid, s, opts, tr, total_dur, heatmap, src_channel, job, ev):
    """Detect momen + judul AI + insert baris clips + emit 'clips' (UI langsung tampil)."""
    prompt = (opts.get("prompt") or "").strip()
    compile_mode = bool(opts.get("compile_mode"))
    if prompt or compile_mode:
        log_line(sid, ("Mode kompilasi (1 klip)" if compile_mode else "Fokus momen")
                      + (f": {prompt}" if prompt else ""))
    found = _detect_guarded(tr, total_dur, s["clip_count"], s["clip_duration"],
                            s["provider"], s["model"], keys.get(s["provider"]), job, ev,
                            heatmap=heatmap, prompt=prompt, compile_mode=compile_mode)
    if not compile_mode:
        _enforce_min_clip_dur(found, total_dur)
    # Judul gaya santai: 5 opsi per klip, AI pilih yang terbaik (hook vs kesesuaian isi)
    try:
        from detect import title_pass_for_clips
        log_line(sid, f"Memoles judul AI untuk {len(found)} klip…")
        _tok = title_pass_for_clips(
            found, tr["words"], s["provider"], s["model"], keys.get(s["provider"]), job,
            emit=ev, examples=(db.get_settings().get("title_examples") or ""))
        if _tok:
            log_line(sid, f"Judul AI baru dipasang di {_tok} klip")
    except Exception as _te:  # noqa: BLE001
        log_line(sid, f"Judul otomatis AI dilewati: {_te}")
    inserted = _save_clips(sid, s, opts, found, src_channel, tr["words"], total_dur, job)
    log_line(sid, f"Momen ditemukan: {inserted}")


def _save_clips(sid, s, opts, found, src_channel, words, total_dur, job):
    """Insert baris clips (detect AI / potong manual) + terjemahan + emit 'clips'."""
    db.exec_("DELETE FROM clips WHERE session_id=?", (sid,))
    fo_json = json.dumps({opts["format"]: opts.get("title_style") or {}}, ensure_ascii=False)
    cap_id = _safe_style_id(opts.get("caption_style_id"))
    if cap_id != opts.get("caption_style_id"):
        log_line(sid, "Gaya subtitle tersimpan sudah dihapus — dipakai gaya default.")
    inserted = 0
    for rank, c in enumerate(found, 1):
        try:
            db.exec_(
                "INSERT INTO clips(id, session_id, rank, start_s, end_s, score_total, score_hook, score_flow, score_value, "
                "heat_score, reason, hook_title, title_options, format, subtitle_on, gaming_split, resolution, source_channel, status, caption_style_id, "
                "title_overlay, hook_clip_on, peak_s, segments, format_options, needs_review, title_pending, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (db.new_id(), sid, rank, c["start_s"], c["end_s"], c["score_total"], c["score_hook"], c["score_flow"],
                 c["score_value"], c.get("heat_score", 0), c["reason"], c["hook_title"],
                 json.dumps(c.get("title_options") or [], ensure_ascii=False),
                 opts["format"],
                 opts["subtitle_on"], opts["gaming_split"], opts["resolution"], src_channel or None, "pending", cap_id,
                 opts["title_overlay"], opts.get("hook_clip_on", 0), c.get("peak_s"),
                 json.dumps(c.get("segments") or [], ensure_ascii=False), fo_json,
                 1 if _clip_needs_review(c) else 0, 1 if c.get("title_pending") else 0,
                 db.now(), db.now()),
            )
            inserted += 1
        except Exception as e:  # noqa: BLE001  satu klip gagal simpan tidak membatalkan yang lain
            log_line(sid, f"Klip {rank} gagal disimpan: {e}")
            emit(sid, "clip", rank=rank, status="failed", error=f"gagal disimpan: {str(e)[:160]}")
    if not inserted:
        raise RuntimeError(f"Semua {len(found)} klip gagal disimpan ke database: periksa log.")
    if inserted < len(found):
        log_line(sid, f"{len(found) - inserted} klip gagal disimpan — sisanya tetap diproses.")
    _maybe_translate_clips(sid, s, opts, words, total_dur, job)
    emit(sid, "clips")
    return inserted


def _insert_manual_clip(sid, s, opts, tr, total_dur, job, ev):
    """Mode potong manual: lewati AI detect — klip-klip dengan start/end pilihan user."""
    mc = opts.get("manual_cut") or []
    if not isinstance(mc, list) or not mc:
        raise RuntimeError("Data potong manual tidak valid — buat sesi baru.")
    pairs = [p for p in mc if isinstance(p, (list, tuple)) and len(p) == 2]
    if not pairs:
        raise RuntimeError("Data potong manual tidak valid — buat sesi baru.")
    clips = []
    for p in pairs[:10]:
        s0, e0 = float(p[0]), float(p[1])
        if total_dur:
            e0 = min(e0, float(total_dur))
        if e0 - s0 < 5:
            log_line(sid, f"Potongan manual {s0:.0f}–{float(p[1]):.0f} dtk terlewati "
                          f"(di luar durasi video {float(total_dur or 0):.0f} dtk).")
            continue
        clips.append({
            "start_s": round(s0, 3), "end_s": round(e0, 3),
            "score_total": 80, "score_hook": 80, "score_flow": 80, "score_value": 80,
            "heat_score": 0, "reason": "Potongan manual sesuai input",
            "hook_title": s.get("title") or "Potongan manual",
            "title_options": [],
            "peak_s": round(min(s0 + 1.0, max(s0, e0 - 1.0)), 3),
            "segments": [], "title_pending": 0,
        })
    if not clips:
        raise RuntimeError("Semua potongan manual di luar durasi video — periksa input.")
    rentang = ", ".join("{}–{}".format(int(c["start_s"]), int(c["end_s"])) for c in clips)
    log_line(sid, f"Mode potong manual: {len(clips)} potongan ({rentang} dtk) — AI detect dilewati.")
    progress(sid, "detect", 100, f"{len(clips)} potongan manual diterapkan", force=True)
    # judul AI opsional untuk klip manual — best effort, tidak boleh menggagalkan alur
    try:
        from detect import title_pass_for_clips
        title_pass_for_clips(
            clips, tr["words"], s["provider"], s["model"], keys.get(s["provider"]), job,
            emit=ev, examples=(db.get_settings().get("title_examples") or ""))
    except Exception as _te:  # noqa: BLE001
        log_line(sid, f"Judul AI untuk potongan manual dilewati: {_te}")
    _save_clips(sid, s, opts, clips, None, tr["words"], total_dur, job)


class _FallbackFull(RuntimeError):
    """Alur hemat gagal di tahap awal — lanjut dengan unduh video penuh (alur lama)."""


def _smart_download(s) -> bool:
    """True = pakai alur hemat (metadata -> audio -> potongan) untuk URL YouTube."""
    if s.get("source_type") != "url":
        return False
    st = db.get_settings()
    # Alur hemat masih dalam pengerjaan (render per-potongan belum tersambung
    # penuh) — default "full" memakai alur video lama yang sudah terbukti.
    # Set download_mode="smart" di pengaturan untuk mengaktifkan alur baru.
    if (st.get("download_mode") or "full") == "full":
        return False
    return bool(yt_video_id(s.get("source_url")))


def _run_smart_pipeline(sid, s, opts, work, job, ev):
    """YouTube: metadata -> audio saja -> transkrip -> momen -> unduh hanya
    potongan klip (+2 dtk margin) -> render. Jauh lebih hemat data."""
    st_cur = db.get_settings()
    ck = dict(cookies_mode=st_cur.get("cookies_mode") or "off",
              cookies_browser=st_cur.get("cookies_browser") or "firefox",
              cookies_file=COOKIES_FILE)
    url = s["source_url"]
    # 1) metadata tanpa mengunduh video
    _stage(sid, "fetch")
    try:
        meta = probe_url(url, language=s.get("language"), **ck)
    except Exception as e:  # noqa: BLE001
        raise _FallbackFull(f"Metadata YouTube gagal: {str(e)[:160]}") from None
    total_dur = meta.get("duration")
    log_line(sid, f"Metadata: {meta.get('title') or s.get('title') or 'video'}"
                  + (f" | {float(total_dur):.0f} dtk" if total_dur else ""))
    progress(sid, "fetch", 5, "Metadata didapat — mengunduh audio saja", force=True)
    # 2) audio saja untuk transkrip (bukan video)
    try:
        got_a = download_audio(url, work, job, ev, language=s.get("language"), **ck)
    except Exception as e:  # noqa: BLE001
        raise _FallbackFull(f"Unduhan audio gagal: {str(e)[:160]}") from None
    audio = got_a["path"]
    heatmap = got_a.get("heatmap") or []
    src_channel = got_a.get("channel") or meta.get("channel") or ""
    db.update("sessions", sid, {
        "title": got_a.get("title") or meta.get("title") or s.get("title"),
        "duration_s": float(got_a.get("duration") or total_dur or 0) or None,
        "heatmap": json.dumps(heatmap),
    })
    log_line(sid, f"Audio terunduh: {got_a.get('bytes', 0) / 1e6:.1f} MB — bukan video penuh")
    progress(sid, "fetch", 20, f"Audio {got_a.get('bytes', 0) / 1e6:.1f} MB — lanjut transkrip", force=True)
    # 3) transkrip (Groq/Offline sesuai pengaturan)
    _stage(sid, "transcribe")
    tr = _transcribe_block(sid, s, audio, float(got_a.get("duration") or total_dur or 0) or None,
                           work, job, ev)
    # 4) AI cari momen + judul -> baris clips tampil SEBELUM video diunduh
    _stage(sid, "detect")
    if opts.get("manual_cut"):
        _insert_manual_clip(sid, s, opts, tr,
                            float(total_dur or got_a.get("duration") or 0) or 0, job, ev)
    else:
        _detect_insert_clips(sid, s, opts, tr, float(total_dur or got_a.get("duration") or 0) or 0,
                             heatmap, src_channel, job, ev)
    # 5) unduh hanya potongan momen terpilih
    _stage(sid, "fetch_clips")
    _download_clip_sections(sid, s, opts, work, job, ev, url,
                            float(total_dur or 0) or None, ck)
    # 6) render dari file potongan
    _run_render(sid, None, job, None)


def _download_clip_sections(sid, s, opts, work, job, ev, url, full_dur, ck):
    """Unduh tiap klip sebagai file video potongan [start-2, end+2] detik.

    Klip dengan segmen kustom (kompilasi lintas video) memakai video penuh.
    Gagal total per klip -> klip ditandai failed, klip lain tetap lanjut.
    """
    clips = db.all_("SELECT * FROM clips WHERE session_id=? ORDER BY rank", (sid,))
    PAD = 2.0
    tr_row = db.one("SELECT words FROM transcripts WHERE session_id=?", (sid,))
    session_words = json.loads(tr_row["words"] or "[]") if tr_row else []
    full_src = None
    dims = None

    def _segs(c):
        try:
            return [x for x in json.loads(c.get("segments") or "[]") if isinstance(x, dict)]
        except Exception:  # noqa: BLE001
            return []

    # klip kompilasi multi-segmen -> pakai video penuh (diunduh di akhir)
    todo = [c for c in clips if not _segs(c)]
    needs_full = any(_segs(c) and c.get("src_path") is None for c in clips)
    # satu unit ekstra dicadangkan untuk video penuh (kompilasi / fallback dims)
    units = max(1, len(todo) + (1 if needs_full else 0))
    n_show = max(1, len(todo))
    for i, c in enumerate(todo):
        job.check()
        s0 = max(0.0, float(c["start_s"]) - PAD)
        e0 = float(c["end_s"]) + PAD
        if full_dur:
            e0 = min(e0, float(full_dur))
        e0 = max(e0, s0 + 1.0)
        name = f"clip_{int(c['rank']):02d}"
        lo = i * 100.0 / units
        hi = (i + 1) * 100.0 / units
        try:
            progress(sid, "fetch_clips", lo,
                     f"Potongan klip {i + 1}/{n_show} · {e0 - s0:.0f} dtk", force=True)
            got = download_section(url, work, name, s0, e0, opts["resolution"], job, ev,
                                   language=s.get("language"),
                                   pct_lo=lo, pct_hi=hi,
                                   tag=f"Potongan klip {i + 1}/{n_show}", **ck)
            path = got["path"]
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            log_line(sid, f"Klip {c['rank']}: unduhan potongan gagal ({str(e)[:140]}) — coba potong dari video penuh.")
            try:
                if full_src is None:
                    full_src = _reuse_or_download(
                        url, work, opts, s, job, ev,
                        log_line_fn=lambda m: log_line(sid, m),
                        stage="fetch_clips", pct_lo=lo, pct_hi=hi)["path"]
                path = work / f"{name}_cut.mp4"
                job.run([FFMPEG, "-hide_banner", "-y", "-ss", f"{s0:.3f}", "-to", f"{e0:.3f}",
                         "-i", str(full_src), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                         "-c:a", "aac", "-b:a", "160k", str(path)], timeout=600)
            except Exception as e2:  # noqa: BLE001
                db.update("clips", c["id"], {"status": "failed",
                                             "error": f"potongan gagal diunduh: {str(e2)[-300:]}"})
                emit(sid, "clip", id=c["id"], status="failed", error="gagal diunduh")
                log_line(sid, f"Klip {c['rank']} gagal diunduh: {e2}")
                continue
        try:
            _localize_clip(sid, c, path, s0, e0, session_words)
            if dims is None:
                try:
                    dims = probe(path)
                except Exception:  # noqa: BLE001
                    dims = {}
            mb = path.stat().st_size / 1e6
            log_line(sid, f"Klip {c['rank']}: potongan {e0 - s0:.0f} dtk → {mb:.1f} MB")
            progress(sid, "fetch_clips", hi,
                     f"Potongan klip {i + 1}/{n_show} selesai · {mb:.1f} MB", force=True)
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            db.update("clips", c["id"], {"status": "failed", "error": str(e)[-300:]})
            emit(sid, "clip", id=c["id"], status="failed", error="gagal disiapkan")
            log_line(sid, f"Klip {c['rank']} gagal disiapkan: {e}")
    # klip kompilasi multi-segmen butuh video penuh — unduh sekali bila belum ada
    if needs_full or dims is None:
        try:
            if full_src is None:
                full_src = _reuse_or_download(
                    url, work, opts, s, job, ev,
                    log_line_fn=lambda m: log_line(sid, m),
                    stage="fetch_clips",
                    pct_lo=len(todo) * 100.0 / units, pct_hi=100.0)["path"]
            if dims is None or dims == {}:
                try:
                    dims = probe(full_src)
                except Exception:  # noqa: BLE001
                    dims = {}
            db.update("sessions", sid, {"source_path": str(full_src)})
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            log_line(sid, f"Video penuh untuk klip kompilasi gagal diunduh: {str(e)[:160]}")
    if not needs_full:
        progress(sid, "fetch_clips", 100.0, "Semua potongan klip siap", force=True)
    if dims:
        upd = {"width": dims.get("width"), "height": dims.get("height"), "fps": dims.get("fps")}
        upd = {k: v for k, v in upd.items() if v}
        if upd:
            db.update("sessions", sid, upd)
            s.update(upd)


def _localize_clip(sid, c, path, s0, e0, session_words):
    """Geser start/end/segments/peak/words klip ke waktu lokal file potongan."""
    off = s0
    new_start = max(0.0, round(float(c["start_s"]) - off, 3))
    new_end = max(0.1, round(float(c["end_s"]) - off, 3))
    segs = []
    for sg in json.loads(c.get("segments") or "[]"):
        try:
            ss_, se_ = float(sg["s"]) - off, float(sg["e"]) - off
            note = str(sg.get("note") or "")[:80]
        except Exception:  # noqa: BLE001
            continue
        if se_ - ss_ >= 0.3:
            segs.append({"s": round(ss_, 3), "e": round(se_, 3), "note": note})
    peak = c.get("peak_s")
    peak = round(float(peak) - off, 3) if peak is not None else None
    local_words = []
    for w in session_words:
        try:
            ws, we = float(w["s"]), float(w["e"])
        except Exception:  # noqa: BLE001
            continue
        if we <= s0 or ws >= e0:
            continue
        local_words.append({"t": w.get("t", ""),
                            "s": round(max(ws, s0) - off, 3),
                            "e": round(min(we, e0) - off, 3)})
    db.update("clips", c["id"], {
        "start_s": new_start, "end_s": new_end,
        "segments": json.dumps(segs, ensure_ascii=False),
        "peak_s": peak,
        "src_path": str(path), "src_dur": round(e0 - s0, 3),
        "local_words": json.dumps(local_words, ensure_ascii=False),
    })


HOOK_TRANSITIONS = ("none", "fade", "wipeleft", "slideup", "zoomin")
HOOK_SOUNDS = ("none", "pop", "ding", "whoosh", "riser")


def _synth_sound(kind: str, path: Path, dur: float = 1.2):
    """Buat efek suara transisi .wav 48kHz stereo sederhana (tanpa aset eksternal)."""
    sr = 48000
    n = int(sr * dur)
    frames = bytearray()
    for i in range(n):
        t = i / sr
        if kind == "pop":
            f = 150 - 110 * min(1.0, t / 0.12)
            v = math.sin(2 * math.pi * f * t) * max(0.0, 1.0 - t / 0.2) * 0.9
        elif kind == "ding":
            v = (math.sin(2 * math.pi * 880 * t) + 0.5 * math.sin(2 * math.pi * 1318.5 * t)) \
                * math.exp(-t * 4.5) * 0.5
        elif kind == "whoosh":
            env = math.sin(math.pi * min(1.0, t / dur)) ** 2
            v = (random.random() * 2 - 1) * env * 0.30
        else:  # riser
            f = 180 + 1400 * (t / dur) ** 1.5
            v = math.sin(2 * math.pi * f * t) * (t / dur) ** 1.5 * 0.4
        v = max(-1.0, min(1.0, v))
        q = int(v * 32767)
        frames += struct.pack("<hh", q, q)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(bytes(frames))


def _embed_hook(out: Path, clip: dict, cover: Path, hook_s: float, job: Job,
                on_progress=None):
    """Prepend hook thumbnail (cover full-frame) hook_s detik + transisi + suara opsional.

    Dua tahap: (1) encode segmen intro thumb_intro.mp4 CFR 30fps + audio
    (anullsrc + SFX transisi), (2) xfade/concat intro + video utama.
    on_progress(frac) menerima progres gabungan 0..1 bila diberikan."""
    hook_s = min(max(0.5, hook_s), 10.0)
    trans = str(clip.get("hook_transition") or "fade").lower()
    if trans not in HOOK_TRANSITIONS:
        trans = "fade"
    sound = str(clip.get("hook_sound") or "none").lower()
    if sound not in HOOK_SOUNDS:
        sound = "none"
    try:
        info = probe(out)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"ffprobe gagal membaca video sumber: {exc}") from exc
    W, H = info["width"], info["height"]
    tmp = out.with_name(out.stem + ".hook.mp4")
    intro = out.with_name(out.stem + ".intro.mp4")
    xd = 0.4 if trans != "none" else 0.0
    off = max(0.0, hook_s - xd)
    sound_path = None
    try:
        # ---- tahap 1: intro.mp4 (video loop cover + audio netral + SFX) ----
        a_args = [
            FFMPEG, "-hide_banner", "-y", "-progress", "pipe:1",
            "-loop", "1", "-framerate", "30", "-t", f"{hook_s:.2f}", "-i", str(cover),
            "-f", "lavfi", "-t", f"{hook_s:.2f}", "-i", "anullsrc=r=44100:cl=stereo",
        ]
        if sound != "none":
            try:
                sound_path = Path(tempfile.gettempdir()) / f"ku_hook_{clip['id']}.{sound}.wav"
                _synth_sound(sound, sound_path)
                a_args += ["-i", str(sound_path)]
            except Exception:  # noqa: BLE001
                sound_path = None
        snd_idx = 2 if sound_path else None
        fc1 = (
            f"[0:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
            f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p,"
            f"trim=duration={hook_s:.2f},setpts=PTS-STARTPTS,settb=AVTB[vout];"
            f"[1:a]atrim=0:{hook_s:.2f},asetpts=PTS-STARTPTS,"
            f"aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo[ha];"
        )
        if sound_path:
            ms = int(max(0.0, off) * 1000)
            fc1 += (f"[{snd_idx}:a]adelay={ms}|{ms},volume=0.9[sd];"
                    f"[ha][sd]amix=inputs=2:duration=first:dropout_transition=0[aout];")
        else:
            fc1 += "[ha]acopy[aout];"
        # progres: intro ~2-15%, re-encode utama ~15-100%
        def _cb_intro(frac):
            if on_progress:
                on_progress(0.02 + max(0.0, min(1.0, frac)) * 0.13)

        def _cb_main(frac):
            if on_progress:
                on_progress(0.15 + max(0.0, min(1.0, frac)) * 0.85)

        job.run(a_args + [
            "-filter_complex", fc1,
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2",
            "-movflags", "+faststart", str(intro),
        ], timeout=300, on_progress=_cb_intro if on_progress else None,
            total_s=hook_s)

        # ---- tahap 2: xfade/concat intro.mp4 + video utama ----
        args = [FFMPEG, "-hide_banner", "-y", "-progress", "pipe:1",
                "-i", str(intro), "-i", str(out),
                "-loop", "1", "-framerate", "1", "-t", "1", "-i", str(cover)]
        def _build_fc2(tr, xd_, off_):
            fc = (
                "[0:v]setsar=1,fps=30,format=yuv420p,settb=AVTB[vh];"
                "[1:v]setsar=1,fps=30,format=yuv420p,settb=AVTB[vv];"
                "[0:a]asetpts=PTS-STARTPTS,aresample=44100,"
                "aformat=sample_fmts=fltp:channel_layouts=stereo[ha];"
                "[1:a]asetpts=PTS-STARTPTS,aresample=44100,"
                "aformat=sample_fmts=fltp:channel_layouts=stereo[va];"
            )
            if tr == "none":
                fc += "[vh][vv]concat=n=2:v=1:a=0[vout];"
                fc += "[ha][va]concat=n=2:v=0:a=1[acat];"
            else:
                fc += (f"[vh][vv]xfade=transition={tr}:duration={xd_:.2f}:offset={off_:.3f}[vout];"
                       f"[ha][va]acrossfade=d={xd_:.2f}:c1=tri:c2=tri[acat];")
            fc += "[acat]acopy[aout];"
            return fc
        tail = (["-map", "[vout]", "-map", "[aout]", "-map", "2:v",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                 "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2",
                 "-c:v:1", "mjpeg", "-disposition:v:1", "attached_pic",
                 "-movflags", "+faststart", str(tmp)])

        def _run_fc(fc):
            job.run(args + ["-filter_complex", fc] + tail, timeout=900,
                    on_progress=_cb_main if on_progress else None,
                    total_s=max(1.0, hook_s + float(info.get("duration") or 0)))

        try:
            try:
                _run_fc(_build_fc2(trans, xd, off))
            except Exception:  # noqa: BLE001  xfade gagal -> fallback concat bersih
                if trans == "none":
                    raise
                _run_fc(_build_fc2("none", 0.0, hook_s))
            replace_file(tmp, out)
        finally:
            tmp.unlink(missing_ok=True)
            intro.unlink(missing_ok=True)
    finally:
        if sound_path:
            sound_path.unlink(missing_ok=True)
        intro.unlink(missing_ok=True)


def _embed_cover(out: Path, clip: dict, auto_thumb, job: Job):
    """Tempel cover thumbnail ke video: hook opsional + frame pembuka + attached_pic."""
    cover = None
    intro = out.parent / f"thumb_intro_{clip['id']}.png"
    custom = out.parent / f"thumb_custom_{clip['id']}.jpg"
    if intro.exists():
        cover = intro
    elif custom.exists():
        cover = custom
    elif auto_thumb and Path(auto_thumb).exists():
        cover = Path(auto_thumb)
    if cover is None:
        return
    hook_s = float(clip.get("hook_seconds") or 0)
    if hook_s > 0.2:
        _embed_hook(out, clip, cover, hook_s, job)
        return
    try:
        info = probe(out)
    except Exception:  # noqa: BLE001
        return
    W, H = info["width"], info["height"]
    tmp = out.with_name(out.stem + ".cover.mp4")
    fc = (
        f"[0:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
        f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,settb=AVTB,trim=0.15[v0];"
        f"[2:v]setsar=1,fps=30,settb=AVTB[v1];"
        f"[v0][v1]concat=n=2:v=1:a=0[vout];"
        f"[1:a][2:a]concat=n=2:v=0:a=1[aout]"
    )
    args = [
        FFMPEG, "-hide_banner", "-y",
        "-loop", "1", "-framerate", "30", "-t", "0.15", "-i", str(cover),
        "-f", "lavfi", "-t", "0.15", "-i", "anullsrc=r=48000:cl=stereo",
        "-i", str(out),
        "-loop", "1", "-framerate", "1", "-t", "1", "-i", str(cover),
        "-filter_complex", fc,
        "-map", "[vout]", "-map", "[aout]", "-map", "3:v",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-c:a", "aac", "-b:a", "160k",
        "-c:v:1", "mjpeg", "-disposition:v:1", "attached_pic",
        "-movflags", "+faststart", str(tmp),
    ]
    job.run(args, timeout=600)
    replace_file(tmp, out)


def _run_render(sid, clip_ids, job: Job, info=None):
    s = db.one("SELECT * FROM sessions WHERE id=?", (sid,))
    tr = db.one("SELECT words FROM transcripts WHERE session_id=?", (sid,))
    if not tr:
        raise RuntimeError("Transkrip sesi ini tidak ada")
    words = json.loads(tr["words"])
    clips = db.all_("SELECT * FROM clips WHERE session_id=? ORDER BY rank", (sid,))
    if clip_ids:
        clips = [c for c in clips if c["id"] in clip_ids]
    _stage(sid, "render")
    progress(sid, "render", 0, "Menyiapkan render", force=True)
    src = Path(s["source_path"])
    if not src.exists():
        raise RuntimeError(f"Video sumber sudah tidak ada: {src}")
    # Older sessions stored coded dimensions. Rebuild tracks made from stretched frames.
    info = info or probe(src)
    if (s["width"], s["height"]) != (info["width"], info["height"]):
        with db.conn() as conn:
            conn.execute("DELETE FROM crop_tracks WHERE clip_id IN (SELECT id FROM clips WHERE session_id=?)", (sid,))
            conn.execute("UPDATE sessions SET width=?, height=?, updated_at=? WHERE id=?",
                         (info["width"], info["height"], db.now(), sid))
        s.update(width=info["width"], height=info["height"])
    work = work_dir(sid, s["output_dir"])
    work.mkdir(parents=True, exist_ok=True)
    res = result_dir(s)
    res.mkdir(parents=True, exist_ok=True)
    n = len(clips)

    def _render_one(i, c):
        job.check()
        db.update("clips", c["id"], {"status": "rendering", "error": None})
        emit(sid, "clip", id=c["id"], status="rendering")
        label = f"Klip {i + 1} dari {n}"
        manual_gaming = c["format"] == "gaming916" and json.loads(c.get("gaming_crop") or "{}").get("mode") == "manual"
        use_track = bool(c["face_tracking"]) and c["format"] in TRACKED and not manual_gaming
        track_row = db.one("SELECT path FROM crop_tracks WHERE clip_id=?", (c["id"],)) if use_track else None
        needs_track = use_track and read_tracking_cache(
            track_row["path"] if track_row else None, c["format"], clip_segments(c, s.get("duration_s"))
        ) is None
        split = 0.35 if needs_track else 0.0

        def track_prog(frac, i=i, n=n, label=label, split=split):
            progress(sid, "render", (i + frac * split) * 100 / n, f"{label} · mencari wajah")

        def enc_prog(frac, i=i, n=n, label=label, split=split):
            progress(sid, "render", (i + split + frac * (1 - split)) * 100 / n, f"{label} · render")

        progress(sid, "render", i * 100 / n, f"{label} · {'mencari wajah' if needs_track else 'render'}", force=True)
        out_dir = clip_out_dir(res, c)
        out = out_dir / f"{c['rank']:02d} - {safe_name(c['hook_title'], 60)}.mp4"
        old = c.get("output_path")
        try:
            t0 = time.time()
            analysis = None
            if use_track:
                analysis = _analysis(sid, s, c, src, job, track_prog)
                db.update("clips", c["id"], {"status": "rendering"})
                emit(sid, "clip", id=c["id"], status="rendering")
            thumb = render_clip(src, s["width"], s["height"], c, words, out, work, job,
                                style=styles.get(c["caption_style_id"]), analysis=analysis,
                                watermark=watermark_settings(), on_progress=enc_prog,
                                source_dur=s.get("duration_s"))
            cover_thumb = thumb
            try:
                import thumbgen
                at = thumbgen.auto_thumbnail(c, src, out_dir, s.get("duration_s"), job)
                if at:
                    cover_thumb = at["best"]
                    db.update("clips", c["id"], {"thumb_path": str(at["best"])})
            except Exception as _te:  # noqa: BLE001
                log_line(sid, f"Klip {c['rank']}: thumbnail otomatis dilewati ({str(_te)[:120]})")
            if old and old != str(out) and Path(old).exists():
                Path(old).unlink(missing_ok=True)
            try:
                _embed_cover(out, c, cover_thumb, job)
                custom = out.parent / f"thumb_custom_{c['id']}.jpg"
                db.update("clips", c["id"], {
                    "status": "done", "output_path": str(out),
                    "thumb_path": str(custom) if custom.exists() else str(cover_thumb)})
            except Exception as e:  # noqa: BLE001  cover gagal tidak membatalkan klip
                db.update("clips", c["id"], {"status": "done", "output_path": str(out),
                                             "thumb_path": str(thumb), "error": f"cover thumbnail: {e}"})
                log_line(sid, f"Klip {c['rank']}: cover thumbnail dilewati ({str(e)[:120]})")
            emit(sid, "clip", id=c["id"], status="done")
            log_line(sid, f"Klip {c['rank']} selesai ({time.time() - t0:.0f} dtk): {out.name}")
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001  satu klip gagal tidak membatalkan yang lain
            db.update("clips", c["id"], {"status": "failed", "error": str(e)[-500:]})
            emit(sid, "clip", id=c["id"], status="failed", error=str(e)[-300:])
            log_line(sid, f"Klip {c['rank']} gagal: {e}")

    # render maksimal 2 klip paralel (file temp per-clip, aman)
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        list(ex.map(lambda t: _render_one(*t), enumerate(clips)))
    progress(sid, "render", 100, f"{len(clips)} klip selesai", force=True)
    counts = db.one("SELECT COUNT(*) AS total, SUM(status='failed') AS failed "
                    "FROM clips WHERE session_id=?", (sid,))
    failed, total = counts["failed"] or 0, counts["total"]
    if failed and failed == total:
        db.update("sessions", sid, {"stage": "error", "error": f"Semua {failed} klip gagal dirender"})
        emit(sid, "stage", stage="error", error=f"Semua {failed} klip gagal dirender")
        log_line(sid, f"ERROR: semua {failed} klip gagal.")
    elif failed:
        db.update("sessions", sid, {"stage": "done", "error": f"{failed} dari {total} klip gagal"})
        emit(sid, "stage", stage="done", failed=failed)
        log_line(sid, f"Selesai dengan {failed} dari {total} klip gagal.")
    else:
        db.update("sessions", sid, {"stage": "done", "error": None})
        emit(sid, "stage", stage="done", failed=0)
        log_line(sid, "Selesai.")
    try:
        if json.loads(s.get("opts") or "{}").get("auto_full"):
            _auto_done_report(sid)
    except Exception as _ae:  # noqa: BLE001
        log_line(sid, f"Ringkasan mode otomatis dilewati: {_ae}")
    _dedupe_failed_sessions(sid)


def yt_video_id(url) -> str:
    """Ekstrak ID video YouTube 11 karakter dari berbagai format URL."""
    u = str(url or "")
    pats = [
        r"(?:youtube\.com/(?:watch\?[^#]*v=|shorts/|live/|embed/)|youtu\.be/)([\w-]{11})",
        r"youtube\.com/watch\?v=([\w-]{11})",
        r"studio\.youtube\.com/video/([\w-]{11})",
    ]
    for p in pats:
        m = re.search(p, u)
        if m:
            return m.group(1)
    return ""


def _norm_source(u) -> str:
    """Normalisasi URL sumber untuk dedup riwayat (buang query/fragment)."""
    u = str(u or "").strip().lower()
    u = u.split("#", 1)[0]
    # buang parameter tracking umum YouTube dsb, pertahankan v=/shorts path
    if "?" in u:
        path, q = u.split("?", 1)
        keep = [p for p in q.split("&") if p.startswith(("v=", "list="))]
        u = path + ("?" + "&".join(keep) if keep else "")
    return u.rstrip("/")


def _dedupe_failed_sessions(sid: str) -> None:
    """Setelah sesi berhasil, hapus entri Gagal/Dibatalkan lama untuk sumber
    yang sama (mis. hasil Coba Lagi) supaya tidak menumpuk di tab Gagal."""
    s = db.one("SELECT source_url, source_path, title FROM sessions WHERE id=?", (sid,))
    if not s:
        return
    key_url = _norm_source(s.get("source_url"))
    key_path = str(s.get("source_path") or "")
    key_vid = yt_video_id(s.get("source_url"))
    key_title = str(s.get("title") or "").strip().lower()
    rows = db.all_("SELECT id, source_url, source_path, title FROM sessions "
                   "WHERE stage IN ('error','cancelled') AND id != ?", (sid,))
    for r in rows:
        same_url = key_url and _norm_source(r.get("source_url")) == key_url
        same_path = key_path and str(r.get("source_path") or "") == key_path
        same_vid = key_vid and yt_video_id(r.get("source_url")) == key_vid
        rt = str(r.get("title") or "").strip().lower()
        same_title = len(key_title) >= 10 and rt == key_title
        if same_url or same_path or same_vid or same_title:
            try:
                db.exec_("DELETE FROM sessions WHERE id=?", (r["id"],))
                log_line(sid, f"Riwayat gagal duplikat dihapus ({str(r['id'])[:8]}).")
            except Exception:  # noqa: BLE001
                pass


TRACKED = {"face916", "square", "gaming916"}
STAGE_DETAIL = {"queued": "Antre", "fetch": "Ambil video", "transcribe": "Transkrip",
                "detect": "Cari momen", "fetch_clips": "Unduh potongan klip",
                "render": "Render video", "done": "Selesai", "error": "Gagal",
                "cancelled": "Dibatalkan"}
WATERMARK_IMG = DATA / "watermark.png"


def watermark_settings():
    wm = dict(db.get_settings().get("watermark") or {})
    wm["image"] = str(WATERMARK_IMG)
    return wm


def read_tracking_cache(raw, fmt, segments):
    if not raw:
        return None
    try:
        analysis = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(analysis, dict):
        return None
    if fmt == "gaming916" and len(segments) > 1:
        cameras = analysis.get("facecams")
        if (not isinstance(cameras, list) or len(cameras) != len(segments)
                or any(not isinstance(camera, dict) or not {"s", "e", "facecam"} <= camera.keys()
                       for camera in cameras)):
            return None
    return analysis


def _analysis(sid, s, c, src, job, on_progress=None):
    """Ambil analisis wajah dari cache, atau hitung (status klip: tracking)."""
    timeline = clip_segments(c, s.get("duration_s"))
    with db.conn() as conn:
        conn.execute("BEGIN")
        current = db.one("SELECT * FROM clips WHERE id=?", (c["id"],))
        row = db.one("SELECT path FROM crop_tracks WHERE clip_id=?", (c["id"],))
        if row and current and clip_segments(current, s.get("duration_s")) == timeline:
            cached = read_tracking_cache(row["path"], c["format"], timeline)
            if cached is not None:
                return cached
    db.update("clips", c["id"], {"status": "tracking"})
    emit(sid, "clip", id=c["id"], status="tracking")
    t0 = time.time()
    a = compute_analysis(sid, s, c, src, job, on_progress)
    if a is None:
        return None
    with db.conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = db.one("SELECT * FROM clips WHERE id=?", (c["id"],))
        if current and clip_segments(current, s.get("duration_s")) == timeline:
            conn.execute(
                "INSERT OR REPLACE INTO crop_tracks(clip_id, mode, path, shots, created_at) VALUES(?,?,?,?,?)",
                (c["id"], "auto", json.dumps(a), json.dumps([sh["s"] for sh in a["shots"]]), db.now()))
    n2 = sum(1 for sh in a["shots"] if len(sh["tracks"]) >= 2)
    log_line(sid, f"Klip {c['rank']}: {len(a['shots'])} shot, {n2} shot 2 orang, "
                  f"facecam {'ketemu' if a.get('facecam') else 'tidak ketemu'} ({time.time() - t0:.0f} dtk)")
    return a


def analyze_segments(src, width, height, fps, segs, job, on_progress=None):
    """Analyze faces and shots across clip segments without reading or writing DB state."""
    if len(segs) == 1:
        ss, se = segs[0]
        return analyze(src, ss, se - ss, width, height, job, fps or 30.0, on_progress)
    # Hook 5 detik di depan + segmen cerita utama: analisis keduanya lalu gabungkan timeline shot
    tot = sum(max(0.1, se - ss) for ss, se in segs)
    shots, samples, fc = [], 0, None
    facecams = []
    offset = 0.0
    for ss, se in segs:
        d = max(0.1, se - ss)
        sub_cb = (lambda frac, off=offset, d=d: on_progress((off + frac * d) / tot)) if on_progress else None
        part = analyze(src, ss, d, width, height, job, fps or 30.0, sub_cb)
        for sh in part["shots"]:
            shots.append({**sh, "s": round(sh["s"] + offset, 4), "e": round(sh["e"] + offset, 4)})
        facecams.append({"s": offset, "e": offset + d, "facecam": part.get("facecam")})
        samples += part.get("samples", 0)
        if part.get("facecam"):
            fc = part["facecam"]
        offset += d
    return {"shots": shots, "facecam": fc, "facecams": facecams, "samples": samples}


def compute_analysis(sid, s, c, src, job, on_progress=None):
    segs = clip_segments(c, s.get("duration_s"))
    try:
        return analyze_segments(src, s["width"], s["height"], s["fps"] or 30.0, segs, job, on_progress)
    except Cancelled:
        raise
    except Exception as e:  # noqa: BLE001  tracking gagal: render tetap jalan dengan crop tengah
        log_line(sid, f"Klip {c['rank']}: deteksi wajah gagal ({e}), pakai crop tengah.")
        return None


def cleanup_work(session_id):
    s = db.one("SELECT output_dir FROM sessions WHERE id=?", (session_id,))
    if s:
        shutil.rmtree(work_dir(session_id, s["output_dir"]), ignore_errors=True)
