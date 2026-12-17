"""Tahap fetch: unduh dari URL dengan yt-dlp (paket Python) atau pakai file lokal."""
import json
import os
import re
import subprocess
from pathlib import Path

from config import BIN, FFPROBE, FFMPEG
from proc import Cancelled

# deno.exe ikut dibundel di BIN/ — daftarkan ke PATH agar yt-dlp bisa
# memakai JS runtime untuk YouTube (EJS) tanpa warning "no runtime".
if str(BIN) not in os.environ.get("PATH", ""):
    os.environ["PATH"] = str(BIN) + os.pathsep + os.environ.get("PATH", "")

RES_HEIGHT = {"720p": 720, "1080p": 1080, "2k": 1440, "4k": 2160}
COOKIES_MODES = ("off", "file", "browser")
COOKIES_BROWSERS = ("firefox", "chrome", "edge", "brave", "opera", "safari")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def safe_name(text: str, limit=60) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f\']', "", text or "video").strip(" .")
    return (text[:limit] or "video").strip()


def validate_cookies_text(content: str) -> tuple[bool, int, int, str]:
    """Validasi isi file Netscape cookies.txt. Kembalikan (ok, total_entries, yt_entries, message)."""
    if not content or not content.strip():
        return False, 0, 0, "File cookies.txt kosong."
    total = 0
    yt = 0
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = raw_line.split("\t")
        if len(parts) >= 7:
            total += 1
            dom = parts[0].lower()
            if "youtube.com" in dom or "youtu.be" in dom or "google.com" in dom:
                yt += 1
    if total == 0:
        return (
            False, 0, 0,
            "Format file bukan Netscape cookies.txt (baris harus dipisah Tab). "
            "Ekspor dari browser pakai ekstensi 'Get cookies.txt LOCALLY'.",
        )
    if yt == 0:
        return (
            True, total, 0,
            f"Terbaca {total} cookies, tapi belum ada cookies youtube.com. Pastikan buka youtube.com (sudah login) saat mengekspor.",
        )
    return True, total, yt, f"Valid · {yt} cookies YouTube/Google ({total} total)."


def cookies_file_info(path: Path) -> dict:
    if not path.is_file():
        return {"exists": False, "entries": 0, "yt_entries": 0, "size": 0}
    try:
        txt = path.read_text(encoding="utf-8", errors="ignore")
        _, total, yt, _ = validate_cookies_text(txt)
        return {"exists": True, "entries": total, "yt_entries": yt, "size": path.stat().st_size}
    except OSError:
        return {"exists": False, "entries": 0, "yt_entries": 0, "size": 0}


def test_cookies_config(mode: str, browser: str, cookies_file: Path) -> dict:
    """Uji apakah cookies (file atau browser) bisa dibaca oleh yt-dlp."""
    if mode == "off":
        return {"ok": True, "message": "Cookies dimatikan (mode default tanpa login)."}
    if mode == "file":
        if not cookies_file.is_file():
            return {"ok": False, "message": "Belum ada file cookies.txt. Unggah file dulu."}
        ok, total, yt, msg = validate_cookies_text(cookies_file.read_text(encoding="utf-8", errors="ignore"))
        return {"ok": ok and yt > 0, "message": msg, "entries": total, "yt_entries": yt}
    if mode == "browser":
        if browser not in COOKIES_BROWSERS:
            return {"ok": False, "message": f"Browser tidak dikenal: {browser}"}
        try:
            from yt_dlp.cookies import extract_cookies_from_browser
            jar = extract_cookies_from_browser(browser)
            total = 0
            yt = 0
            for c in jar:
                total += 1
                dom = (getattr(c, "domain", "") or "").lower()
                if "youtube.com" in dom or "google.com" in dom:
                    yt += 1
            if yt == 0:
                return {
                    "ok": False,
                    "message": f"Browser {browser} terbaca ({total} cookies), tapi tidak ada sesi login YouTube. Login YouTube dulu di {browser}.",
                }
            return {"ok": True, "message": f"Berhasil! Terbaca {yt} cookies YouTube/Google dari {browser}."}
        except Exception as e:  # noqa: BLE001
            raw = _ANSI_RE.sub("", str(e)).strip()
            return {"ok": False, "message": _friendly_browser_cookie_error(raw, browser)}
    return {"ok": False, "message": "Mode cookies tidak dikenal."}


def _friendly_browser_cookie_error(raw: str, browser: str) -> str:
    low = raw.lower()
    if any(k in low for k in ("could not copy", "database is locked", "permission", "being used by another process")):
        return (
            f"Browser {browser} sedang mengunci database cookies-nya. Tutup semua jendela {browser} dulu lalu coba lagi, "
            "atau pakai mode Upload file cookies.txt."
        )
    if any(k in low for k in ("dpapi", "decrypt", "app-bound", "keyring", "secretstorage", "v20")):
        return (
            f"Cookies {browser} terenkripsi oleh sistem/browser terbaru sehingga tidak bisa dibaca otomatis. "
            "Pakai Firefox atau ubah ke mode Upload file cookies.txt (paling stabil)."
        )
    if any(k in low for k in ("could not find", "no such file", "not found", "profile")):
        return f"Profil browser {browser} tidak ditemukan di komputer ini. Pilih browser lain atau unggah cookies.txt."
    return f"Gagal baca cookies {browser}: {raw[:240]}"


def _friendly_download_error(raw: str, cookies_mode: str, cookies_browser: str) -> str:
    msg = _ANSI_RE.sub("", raw).replace("ERROR: ", "").strip()
    low = msg.lower()
    if cookies_mode == "browser" and any(
        k in low for k in ("could not copy", "cookie database", "dpapi", "failed to decrypt", "cookiesfrombrowser", "could not find")
    ):
        return _friendly_browser_cookie_error(msg, cookies_browser)
    if any(k in low for k in ("sign in to confirm you're not a bot", "sign in to confirm you’re not a bot", "confirm you're not a bot")):
        extra = (
            " Pastikan file cookies.txt masih baru (ekspor ulang saat login YouTube)."
            if cookies_mode == "file"
            else " Buka Pengaturan → Cookies YouTube (unggah cookies.txt atau pilih browser Firefox), lalu klik Coba lagi. "
                 "Alternatif: matikan VPN/WARP atau unduh video manual lalu pilih file."
        )
        return "YouTube meminta verifikasi login untuk mengunduh dari jaringan ini." + extra
    if "sign in to confirm your age" in low or "login required" in low:
        return (
            "Video ini memerlukan akun YouTube yang login (batas usia / khusus anggota). "
            "Atur Cookies YouTube di Pengaturan lalu klik Coba lagi."
        )
    return f"Download gagal: {msg[:400]}"


def build_format(resolution: str, language: str | None = None) -> str:
    """Bangun selector format yt-dlp yang mengutamakan audio asli (non-dubbing)."""
    max_h = RES_HEIGHT.get(resolution, 1080)
    v = f"bv*[height<={max_h}]"
    fmt_parts = []
    if language in ("id", "en"):
        fmt_parts.append(f"{v}+ba[language^={language}][format_note*=original]")
        fmt_parts.append(f"{v}+ba[language^={language}][format_note!*=?dubbed]")
    fmt_parts.extend([
        f"{v}+ba[format_note*=original]",
        f"{v}+ba[format_note!*=?dubbed]",
        f"{v}+ba",
        f"b[height<={max_h}]",
        "bv*+ba",
        "b",
    ])
    return "/".join(fmt_parts)


def _has_audio_stream(path: Path) -> bool:
    try:
        p = subprocess.run(
            [str(FFPROBE), "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
            capture_output=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return b"audio" in (p.stdout or b"")
    except Exception:  # noqa: BLE001
        return False


def _rescue_partial_download(work: Path, url: str, base_opts: dict) -> Path | None:
    """Video sudah terunduh penuh tapi audio/gabung gagal (mis. HTTP 403):
    unduh audio terpisah lalu mux ke source.mp4."""
    vids = [p for p in work.glob("source.*")
            if p.is_file() and p.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")
            and p.stat().st_size > 20_000_000 and p.name != "source.mp4"]
    if not vids:
        return None
    vpath = max(vids, key=lambda p: p.stat().st_size)
    import yt_dlp
    aout = work / "source_audio.%(ext)s"
    aopts = dict(base_opts)
    aopts.update({"outtmpl": str(aout), "format": "bestaudio/best",
                  "merge_output_format": None})
    aopts.pop("merge_output_format", None)
    apath = None
    try:
        with yt_dlp.YoutubeDL(aopts) as ydl:
            ainfo = ydl.extract_info(url, download=True)
            apath = Path(ydl.prepare_filename(ainfo))
            if apath.suffix.lower() != ".mp4":
                mp4 = apath.with_suffix(".mp4")
                apath = mp4 if mp4.exists() else apath
    except Exception:  # noqa: BLE001
        apath = None
    if not apath or not apath.exists():
        cands = sorted(work.glob("source_audio.*"),
                       key=lambda p: p.stat().st_size, reverse=True)
        apath = cands[0] if cands else None
    if not apath or not apath.exists():
        return None
    merged = work / "source.mp4"
    tmp = work / "source.mux.mp4"
    try:
        p = subprocess.run(
            [str(FFMPEG), "-y", "-v", "error", "-i", str(vpath), "-i", str(apath),
             "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
             str(tmp)],
            capture_output=True, timeout=600,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if p.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 1024:
            return None
        os.replace(tmp, merged)
        return merged
    except Exception:  # noqa: BLE001
        return None


def _meta_from_info(info: dict, path: Path) -> dict:
    heatmap = _parse_heatmap(info or {})
    return {"path": path, "title": (info or {}).get("title") or "video",
            "heatmap": heatmap,
            "channel": ((info or {}).get("channel") or (info or {}).get("uploader") or "").strip()}


def download(url: str, work: Path, resolution: str, job, emit, language: str | None = None,
             cookies_mode: str = "off", cookies_browser: str = "firefox", cookies_file: Path | None = None,
             stage: str = "fetch", pct_lo: float = 0.0, pct_hi: float = 100.0) -> dict:
    import yt_dlp

    def hook(d):
        if job.cancelled.is_set():
            raise Cancelled()
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                got = d.get("downloaded_bytes", 0)
                frac = got / total
                pct = pct_lo + frac * (pct_hi - pct_lo)
                emit("progress", stage=stage, pct=round(pct, 1),
                     detail=f"Mengunduh video · {got / 1e6:.0f} dari {total / 1e6:.0f} MB")

    opts = {
        "format": build_format(resolution, language),
        "merge_output_format": "mp4",
        "outtmpl": str(work / "source.%(ext)s"),
        "ffmpeg_location": str(BIN),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "progress_hooks": [hook],
        "socket_timeout": 45,
        "retries": 15,
        "fragment_retries": 15,
        "file_access_retries": 8,
        "concurrent_fragment_downloads": 4,
        "continuedl": True,
        "buffersize": 1024 * 1024,   # batasi buffer memori untuk file GB-an
        "http_chunk_size": 10 * 1024 * 1024,
        "overwrites": False,
    }
    legacy_cookies = work.parent.parent / "cookies.txt"
    if cookies_mode == "file" and cookies_file and cookies_file.is_file():
        opts["cookiefile"] = str(cookies_file)
    elif cookies_mode == "browser" and cookies_browser in COOKIES_BROWSERS:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    elif legacy_cookies.is_file():
        opts["cookiefile"] = str(legacy_cookies)
    # Cache per-URL: source.mp4 yang sudah lengkap (video+audio) dipakai ulang —
    # retry tidak perlu mengunduh ratusan MB ulang.
    cached = work / "source.mp4"
    if cached.is_file() and cached.stat().st_size > 5_000_000 and _has_audio_stream(cached):
        info = {}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False) or {}
        except Exception:  # noqa: BLE001
            pass
        return _meta_from_info(info, cached)
    info = {}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            path = Path(ydl.prepare_filename(info)).with_suffix(".mp4")
    except Cancelled:
        raise
    except Exception as e:  # noqa: BLE001
        if job.cancelled.is_set():  # yt-dlp membungkus exception dari hook
            raise Cancelled() from None
        rescued = _rescue_partial_download(work, url, opts)
        if rescued is not None:
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False) or {}
            except Exception:  # noqa: BLE001
                info = {}
            return _meta_from_info(info, rescued)
        raise RuntimeError(_friendly_download_error(str(e), cookies_mode, cookies_browser)) from None
    if not path.exists():
        cands = sorted(work.glob("source.*"), key=lambda p: p.stat().st_size, reverse=True)
        if not cands:
            raise RuntimeError("Download selesai tapi file video tidak ditemukan")
        path = cands[0]
    heatmap = []
    for h in (info.get("heatmap") or []):
        try:
            s_, e_, v_ = float(h["start_time"]), float(h["end_time"]), float(h["value"])
            if e_ > s_:
                heatmap.append({"s": round(s_, 2), "e": round(e_, 2), "v": round(max(0.0, min(1.0, v_)), 3)})
        except (KeyError, TypeError, ValueError):
            continue
    return {"path": path, "title": info.get("title") or "video", "heatmap": heatmap,
            "channel": (info.get("channel") or info.get("uploader") or "").strip()}


def _cookie_opts(cookies_mode: str, cookies_browser: str, cookies_file, work: Path) -> dict:
    opts = {}
    legacy = work.parent.parent / "cookies.txt"
    if cookies_mode == "file" and cookies_file and Path(cookies_file).is_file():
        opts["cookiefile"] = str(cookies_file)
    elif cookies_mode == "browser" and cookies_browser in COOKIES_BROWSERS:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    elif legacy.is_file():
        opts["cookiefile"] = str(legacy)
    return opts


def _dl_opts(work: Path, outtmpl: str, extra: dict | None = None) -> dict:
    opts = {
        "outtmpl": outtmpl,
        "ffmpeg_location": str(BIN),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "socket_timeout": 45,
        "retries": 15,
        "fragment_retries": 15,
        "file_access_retries": 8,
        "concurrent_fragment_downloads": 4,
        "continuedl": True,
        "buffersize": 1024 * 1024,
        "http_chunk_size": 10 * 1024 * 1024,
        "overwrites": False,
    }
    if extra:
        opts.update(extra)
    return opts


def _parse_heatmap(info: dict) -> list:
    heatmap = []
    for h in (info.get("heatmap") or []):
        try:
            s_, e_, v_ = float(h["start_time"]), float(h["end_time"]), float(h["value"])
            if e_ > s_:
                heatmap.append({"s": round(s_, 2), "e": round(e_, 2), "v": round(max(0.0, min(1.0, v_)), 3)})
        except (KeyError, TypeError, ValueError):
            continue
    return heatmap


def download_audio(url: str, work: Path, job, emit, language: str | None = None,
                   cookies_mode: str = "off", cookies_browser: str = "firefox",
                   cookies_file: Path | None = None) -> dict:
    """Unduh AUDIO saja (kualitas cukup untuk transkrip) — jauh lebih kecil dari video penuh."""
    import yt_dlp

    def hook(d):
        if job.cancelled.is_set():
            raise Cancelled()
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                got = d.get("downloaded_bytes", 0)
                emit("progress", stage="fetch", pct=round(got * 100 / total, 1),
                     detail=f"Mengunduh audio · {got / 1e6:.1f} dari {total / 1e6:.1f} MB")

    opts = _dl_opts(work, str(work / "source_audio.%(ext)s"), {
        "format": "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best",
        "progress_hooks": [hook],
    })
    opts.update(_cookie_opts(cookies_mode, cookies_browser, cookies_file, work))
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            path = Path(ydl.prepare_filename(info))
    except Cancelled:
        raise
    except Exception as e:  # noqa: BLE001
        if job.cancelled.is_set():
            raise Cancelled() from None
        raise RuntimeError(_friendly_download_error(str(e), cookies_mode, cookies_browser)) from None
    if not path.exists():
        cands = sorted(work.glob("source_audio.*"), key=lambda p: p.stat().st_size, reverse=True)
        if not cands:
            raise RuntimeError("Download audio selesai tapi file tidak ditemukan")
        path = cands[0]
    duration = info.get("duration")
    try:  # durasi kontainer lebih akurat daripada metadata extractor
        p = subprocess.run(
            [str(FFPROBE), "-v", "error", "-show_entries", "format=duration",
             "-of", "json", str(path)],
            capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if p.returncode == 0:
            duration = float(json.loads(p.stdout)["format"]["duration"]) or duration
    except Exception:  # noqa: BLE001
        pass
    return {"path": path, "bytes": path.stat().st_size,
            "title": info.get("title") or "video",
            "duration": duration,
            "heatmap": _parse_heatmap(info),
            "channel": (info.get("channel") or info.get("uploader") or "").strip()}


def download_section(url: str, work: Path, name: str, start_s: float, end_s: float,
                     resolution: str, job, emit, language: str | None = None,
                     cookies_mode: str = "off", cookies_browser: str = "firefox",
                     cookies_file: Path | None = None,
                     pct_lo: float = 0.0, pct_hi: float = 100.0,
                     tag: str = "Mengunduh potongan") -> dict:
    """Unduh HANYA potongan [start_s, end_s] detik dari video (yt-dlp download-sections).

    pct_lo/pct_hi: rentang persen tahap fetch_clips yang dicakup file ini —
    pct byte-progress digabung menjadi persen tahap secara keseluruhan.
    """
    import yt_dlp

    def hook(d):
        if job.cancelled.is_set():
            raise Cancelled()
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                got = d.get("downloaded_bytes", 0)
                pct = pct_lo + (got / total) * (pct_hi - pct_lo)
                emit("progress", stage="fetch_clips", pct=round(pct, 1),
                     detail=f"{tag} · {got / 1e6:.1f} dari {total / 1e6:.1f} MB")

    span = max(0.5, float(end_s) - float(start_s))
    opts = _dl_opts(work, str(work / f"{name}.%(ext)s"), {
        "format": build_format(resolution, language),
        "merge_output_format": "mp4",
        "download_sections": [f"*{max(0.0, float(start_s)):.2f}-{float(start_s) + span:.2f}"],
        "progress_hooks": [hook],
    })
    opts.update(_cookie_opts(cookies_mode, cookies_browser, cookies_file, work))
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            path = Path(ydl.prepare_filename(info))
            if path.suffix.lower() != ".mp4":
                mp4 = path.with_suffix(".mp4")
                if mp4.exists():
                    path = mp4
    except Cancelled:
        raise
    except Exception as e:  # noqa: BLE001
        if job.cancelled.is_set():
            raise Cancelled() from None
        raise RuntimeError(_friendly_download_error(str(e), cookies_mode, cookies_browser)) from None
    if not path.exists():
        cands = sorted(work.glob(f"{name}.*"), key=lambda p: p.stat().st_size, reverse=True)
        if not cands:
            raise RuntimeError(f"Download potongan {name} selesai tapi file tidak ditemukan")
        path = cands[0]
    return {"path": path, "bytes": path.stat().st_size}


def probe_url(url: str, language: str | None = None, cookies_mode: str = "off",
              cookies_browser: str = "firefox", cookies_file=None) -> dict:
    """Metadata ringan untuk Pratinjau Instan (yt-dlp --dump-json tanpa download).

    Dipakai halaman Buat Klip: tampilkan thumbnail/judul/channel/durasi dalam
    1-2 detik setelah link ditempel. Gagal -> fallback oEmbed YouTube.
    """
    u = (url or "").strip()
    if not u.lower().startswith(("http://", "https://")):
        raise FetchError("Link harus diawali http:// atau https://")
    try:
        import yt_dlp
    except ImportError as e:
        raise FetchError("yt-dlp tidak terpasang") from e
    opts = {
        "quiet": True, "no_warnings": True, "noplaylist": True,
        "skip_download": True, "socket_timeout": 15, "retries": 1,
        "cachedir": False, "extract_flat": "in_playlist",
    }
    if cookies_mode == "file" and cookies_file and Path(cookies_file).is_file():
        opts["cookiefile"] = str(cookies_file)
    elif cookies_mode == "browser" and cookies_browser in COOKIES_BROWSERS:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    try:
        with yt_dlp.YoutubeDL(opts) as y:
            info = y.extract_info(u, download=False) or {}
        entries = info.get("entries")
        if isinstance(entries, list) and entries:
            info = entries[0] or info
        elif isinstance(entries, dict):
            info = entries
        return {
            "ok": True,
            "title": str(info.get("title") or "")[:300],
            "channel": str(info.get("channel") or info.get("uploader") or "")[:120],
            "duration": info.get("duration"),
            "thumbnail": str(info.get("thumbnail") or "")[:1000],
            "webpage_url": str(info.get("webpage_url") or u)[:1000],
            "extractor": str(info.get("extractor_key") or "")[:40],
            "width": info.get("width"),
            "height": info.get("height"),
        }
    except Exception as e:  # noqa: BLE001
        # fallback oEmbed YouTube (cepat, tanpa yt-dlp)
        if "youtube.com" in u or "youtu.be" in u:
            try:
                import httpx
                r = httpx.get("https://www.youtube.com/oembed",
                              params={"url": u, "format": "json"}, timeout=8,
                              follow_redirects=True)
                if r.status_code == 200:
                    d = r.json()
                    return {"ok": True, "title": str(d.get("title") or "")[:300],
                            "channel": str(d.get("author_name") or "")[:120],
                            "duration": None, "thumbnail": str(d.get("thumbnail") or "")[:1000],
                            "webpage_url": u, "extractor": "youtube-oembed"}
            except Exception:  # noqa: BLE001
                pass
        raise FetchError(f"Pratinjau gagal: {str(e)[:160]}") from None
