"""Klipku backend - API lokal untuk UI Electron.

Hanya listen di 127.0.0.1. Setiap request wajib bawa token (header X-Klipku-Token,
atau query ?t= untuk <video>/<img> yang tidak bisa kirim header).
"""
import argparse
import asyncio
import base64
import json
import math
import os
import platform
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

# Pastikan folder backend yang dijalankan (termasuk folder hot-patch) selalu jadi prioritas pertama di sys.path
# mengalahkan entri ..\backend di python311._pth Windows embeddable.
_BACKEND_DIR = str(Path(__file__).resolve().parent)
if sys.path[:1] != [_BACKEND_DIR]:
    sys.path.insert(0, _BACKEND_DIR)

from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse  # noqa: E402
from pydantic import BaseModel, ConfigDict, Field  # noqa: E402

import config  # noqa: E402
import capcut  # noqa: E402
import ytdlp_update  # noqa: E402

ytdlp_update.activate()  # harus sebelum yt_dlp di-import di mana pun

import db  # noqa: E402
import keys  # noqa: E402
import brand  # noqa: E402
import layouts  # noqa: E402
import tools  # noqa: E402
import pipeline  # noqa: E402
import scheduler  # noqa: E402
import styles  # noqa: E402
from variants import Format, Resolution, router as export_router  # noqa: E402
from config import COOKIES_FILE, DENO, FFMPEG, NO_WINDOW, PROVIDERS, TOKEN, YUNET  # noqa: E402
from server_util import first_line, run  # noqa: E402

VERSION = "2.2.0"
app = FastAPI(title="Klipku backend", version=VERSION)
app.include_router(export_router)


@app.on_event("startup")
def _start_scheduler():
    scheduler.start()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["null", "file://"],
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
    allow_headers=["X-Klipku-Token", "Content-Type"],
    expose_headers=["X-Klipku-Provisional"],
)


def _assert_web_upload_path(path: Path) -> None:
    """Di mode Web (Docker), batasi akses file lokal hanya ke folder uploads internal."""
    if not config.WEB:
        return
    uploads_root = (config.DATA / "uploads").resolve()
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise HTTPException(400, "File tidak ditemukan") from exc
    if uploads_root not in resolved.parents:
        raise HTTPException(403, "Akses path lokal dibatasi pada mode web")


# Path statis UI yang boleh diakses tanpa token (halaman & asetnya sendiri
# tidak rahasia; seluruh endpoint API/data tetap wajib token).
_STATIC_GET_OK = {"/", "/index.html", "/app.js", "/style.css", "/exports.js",
                  "/web-info", "/favicon.ico"}
_STATIC_GET_PRE = ("/assets/", "/fonts/")


@app.middleware("http")
async def check_token(request: Request, call_next):
    if request.method != "OPTIONS" and TOKEN:
        path = request.url.path
        statis = (request.method == "GET"
                  and (path in _STATIC_GET_OK or path.startswith(_STATIC_GET_PRE)))
        got = request.headers.get("X-Klipku-Token") or request.query_params.get("t") or ""
        if not statis and not secrets.compare_digest(got.encode("utf-8"), TOKEN.encode("utf-8")):
            return JSONResponse({"detail": "token salah"}, status_code=401)
    try:
        return await call_next(request)
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        return JSONResponse({"detail": f"Kesalahan server ({exc.__class__.__name__}): {exc}"}, status_code=500)


# ---------- config user persisten (output_dir dsb) ----------

_USER_CFG = config.DATA / "user_config.json"


def _user_cfg_read() -> dict:
    try:
        if _USER_CFG.is_file():
            d = json.loads(_USER_CFG.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        pass
    return {}


def _user_cfg_write(patch: dict) -> None:
    try:
        d = _user_cfg_read()
        d.update({k: v for k, v in patch.items() if v is not None})
        _USER_CFG.parent.mkdir(parents=True, exist_ok=True)
        _USER_CFG.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _restore_output_dir() -> None:
    """Pulihkan output_dir dari user_config.json bila pengaturan DB kosong,
    dan sinkronkan dua arah agar path tidak pernah hilang."""
    try:
        saved = str(_user_cfg_read().get("output_dir") or "").strip()
        cur = str(db.get_settings().get("output_dir") or "").strip()
        if saved and not cur:
            db.set_setting("output_dir", saved)
        elif cur:
            _user_cfg_write({"output_dir": cur})
    except Exception:  # noqa: BLE001
        pass


def _sync_dev_backend() -> None:
    """Mode dev: backend/ (sumber kebenaran, di-track git) -> engine/backend/.

    Hanya aktif bila folder <repo>/backend ada di sebelah engine/ — di installer
    hasil build tidak ada folder itu, jadi tidak pernah menimpa apa pun.
    File yang berbeda disalin; kalau kode inti berubah, backend yang sedang
    berjalan tetap versi lama sampai aplikasi di-restart."""
    try:
        here = Path(__file__).resolve().parent               # engine/backend
        repo_backend = here.parent.parent / "backend"        # <repo>/backend
        if not repo_backend.is_dir() or repo_backend.resolve() == here.resolve():
            return
        changed = []
        for f in sorted(repo_backend.glob("*.py")) + sorted(repo_backend.glob("*.sql")):
            dst = here / f.name
            try:
                if not dst.is_file() or dst.read_bytes() != f.read_bytes():
                    dst.write_bytes(f.read_bytes())
                    changed.append(f.name)
            except OSError:
                continue
        # aset statis (assets/) juga disalin bila ada
        src_assets = repo_backend / "assets"
        dst_assets = here / "assets"
        if src_assets.is_dir():
            import shutil
            for af in src_assets.rglob("*"):
                if af.is_file():
                    rel = af.relative_to(src_assets)
                    out = dst_assets / rel
                    if not out.is_file() or out.read_bytes() != af.read_bytes():
                        out.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(af, out)
                        if str(rel) not in changed:
                            changed.append(f"assets/{rel}")
        if changed:
            print(f"[sync] backend -> engine/backend: {len(changed)} file diperbarui: "
                  + ", ".join(changed[:10]) + (" …" if len(changed) > 10 else ""))
            if any(n in ("server.py", "pipeline.py", "detect.py", "render.py",
                         "captions.py", "thumbgen.py", "db.py") for n in changed):
                print("[sync] PERINGATAN: kode inti berubah — restart aplikasi untuk menerapkan.")
    except Exception as e:  # noqa: BLE001
        print(f"[sync] sinkronisasi dilewati: {e}")


@app.on_event("startup")
def startup():
    _sync_dev_backend()
    db.init()
    styles.seed()
    pipeline.start_worker()
    _restore_output_dir()


# ---------- sistem ----------

@app.get("/health")
def health():
    ok_ff, ff = run([FFMPEG, "-hide_banner", "-version"])
    ok_dn, dn = run([DENO, "--version"])
    try:
        import yt_dlp.version as ytv
        ytdlp = ytv.__version__
    except Exception as e:  # noqa: BLE001
        ytdlp = f"error: {e}"
    try:
        import cv2
        opencv = cv2.__version__
    except Exception as e:  # noqa: BLE001
        opencv = f"error: {e}"
    return {
        "app": VERSION,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "engine_dir": str(config.ENGINE),
        "output_dir": str(pipeline.output_root()),
        "ffmpeg": first_line(ff) if ok_ff else f"error: {first_line(ff)}",
        "deno": first_line(dn) if ok_dn else f"error: {first_line(dn)}",
        "yt_dlp": ytdlp,
        "opencv": opencv,
        "yunet_model": YUNET.exists(),
    }


@app.post("/selftest")
def selftest_route():
    import selftest
    return selftest.selftest()


# ---------- settings ----------

GamingSplit = Annotated[float, Field(ge=0.25, le=0.60, allow_inf_nan=False)]


class WatermarkIn(BaseModel):
    mode: str = "off"
    text: str = ""
    position: str = "tr"
    opacity: float = 0.85
    size: float = 0.18


class SettingsIn(BaseModel):
    transcribe_mode: str | None = None
    whisper_model: str | None = None
    watermark: WatermarkIn | None = None
    cookies_mode: str | None = None
    cookies_browser: str | None = None
    theme: str | None = None
    caption_style_id: str | None = None
    provider: str | None = None
    model: str | None = None
    output_dir: str | None = None
    clip_count: int | None = None
    clip_duration: str | None = None
    resolution: Resolution | None = None
    welcome_seen: bool | None = None
    groq_model_order: list[str] | None = None
    title_examples: str | None = None
    meta: dict | None = None
    schedule_presets: list | None = None


@app.get("/settings")
def get_settings():
    import fetch
    import whisper_local
    st = db.get_settings()
    _restore_output_dir()  # file user_config.json adalah sumber cadangan path output
    st = db.get_settings()
    st["output_dir_effective"] = str(pipeline.output_root())
    st["watermark_image"] = pipeline.WATERMARK_IMG.exists()
    st["cookies_file"] = fetch.cookies_file_info(COOKIES_FILE)
    st["whisper"] = whisper_local.status()
    return {"settings": st, "keys": keys.status(PROVIDERS), "providers": PROVIDERS}


def _meta_env_apply(meta: dict):
    """Terapkan kredensial Meta ke memori (os.environ) + file DATA/.env
    agar langsung aktif tanpa restart dan tetap tersimpan antar sesi."""
    import os
    mapping = {"page_id": "META_PAGE_ID", "ig_id": "META_IG_ID",
               "access_token": "META_PAGE_ACCESS_TOKEN"}
    env_file = config.DATA / ".env"
    lines = []
    if env_file.is_file():
        try:
            lines = env_file.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            lines = []
    seen = set()
    out = []
    for ln in lines:
        key = ln.split("=", 1)[0].strip() if "=" in ln and not ln.strip().startswith("#") else None
        if key in mapping.values():
            seen.add(key)
            inv = {v: k for k, v in mapping.items()}
            val = str(meta.get(inv[key]) or "").strip()
            out.append(f"{key}={val}")
        else:
            out.append(ln)
    for k, ev in mapping.items():
        if ev not in seen:
            out.append(f"{ev}={str(meta.get(k) or '').strip()}")
        os.environ[ev] = str(meta.get(k) or "").strip()
    try:
        config.DATA.mkdir(parents=True, exist_ok=True)
        env_file.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
    except OSError:
        pass


@app.put("/settings")
def put_settings(body: SettingsIn):
    import fetch
    data = body.model_dump(exclude_unset=True)
    if "resolution" in data and data["resolution"] is None:
        raise HTTPException(400, "Pilih resolusi video")
    if "provider" in data and data["provider"] not in PROVIDERS:
        raise HTTPException(400, "provider tidak dikenal")
    if "transcribe_mode" in data:
        if data["transcribe_mode"] in ("online", "gemini"):
            data["transcribe_mode"] = "groq"
        if data["transcribe_mode"] not in ("offline", "groq"):
            raise HTTPException(400, "mode transkrip tidak dikenal")
    if "cookies_mode" in data and data["cookies_mode"] not in fetch.COOKIES_MODES:
        raise HTTPException(400, "mode cookies tidak dikenal")
    if config.WEB and data.get("cookies_mode") == "browser":
        raise HTTPException(403, "Mode cookies browser tidak tersedia di mode web")
    if "cookies_browser" in data and data["cookies_browser"] not in fetch.COOKIES_BROWSERS:
        raise HTTPException(400, "browser cookies tidak dikenal")
    if "theme" in data and data["theme"] not in ("dark", "glass", "light"):
        raise HTTPException(400, "tema tidak dikenal")
    if "whisper_model" in data:
        import whisper_local
        if data["whisper_model"] not in whisper_local.MODELS:
            raise HTTPException(400, "model tidak dikenal")
    if "groq_model_order" in data:
        order = []
        for m in (data["groq_model_order"] or []):
            m = str(m).strip()[:120]
            if m and m not in order and not any(
                    s in m.lower() for s in ("guard", "safeguard", "whisper", "tts", "orpheus")):
                order.append(m)
        data["groq_model_order"] = order[:6]
    if "title_examples" in data:
        data["title_examples"] = "\n".join(
            l.strip()[:100] for l in str(data["title_examples"] or "").splitlines()
            if l.strip())[:2000]
    if body.watermark is not None:
        data["watermark"] = w = body.watermark.model_dump()  # isi default untuk field yang tidak dikirim
        if w["mode"] not in ("off", "text", "image") or w["position"] not in ("tl", "tr", "bl", "br"):
            raise HTTPException(400, "pengaturan watermark tidak valid")
        w["opacity"] = max(0.05, min(1.0, float(w["opacity"])))
        w["size"] = max(0.05, min(0.5, float(w["size"])))
        w["text"] = (w["text"] or "")[:60]
    if data.get("output_dir"):
        if config.WEB:
            raise HTTPException(403, "Folder output tidak dapat diubah di mode web")
        p = Path(data["output_dir"])
        try:
            p.mkdir(parents=True, exist_ok=True)
            (p / ".klipku-write-test").write_text("ok")
            (p / ".klipku-write-test").unlink()
        except OSError as e:
            raise HTTPException(400, f"Folder output tidak bisa ditulis: {e}") from None
    if "schedule_presets" in data and isinstance(data["schedule_presets"], list):
        clean = []
        for p in data["schedule_presets"][:20]:
            if not isinstance(p, dict):
                continue
            name = str(p.get("name") or "").strip()[:40]
            raw_times = str(p.get("times") or "")
            times = []
            for t in re.split(r"[,\s]+", raw_times):
                m = re.fullmatch(r"(\d{1,2}):(\d{2})", t.strip())
                if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
                    times.append(f"{int(m.group(1)):02d}:{m.group(2)}")
            times = sorted(set(times))
            if name and times:
                clean.append({"id": str(p.get("id") or db.new_id())[:40],
                              "name": name, "times": ",".join(times)})
        data["schedule_presets"] = clean
    if "meta" in data and isinstance(data["meta"], dict):
        m = data["meta"]
        data["meta"] = {
            "page_id": str(m.get("page_id") or "").strip()[:40],
            "ig_id": str(m.get("ig_id") or "").strip()[:40],
            "access_token": str(m.get("access_token") or "").strip()[:2000],
        }
        _meta_env_apply(data["meta"])
    for k, v in data.items():
        db.set_setting(k, v)
    if data.get("output_dir"):
        _user_cfg_write({"output_dir": data["output_dir"]})
    return get_settings()


class KeyIn(BaseModel):
    key: str


@app.put("/settings/keys/{provider}")
def put_key(provider: str, body: KeyIn):
    if provider not in PROVIDERS:
        raise HTTPException(404, "provider tidak dikenal")
    keys.set_(provider, body.key)
    return {"ok": True, "keys": keys.status(PROVIDERS)}


class CookiesIn(BaseModel):
    content: str


@app.put("/settings/cookies")
def put_cookies(body: CookiesIn):
    """Simpan file Netscape cookies.txt ke folder data lokal (tidak pernah diekspos ulang)."""
    import os
    import fetch

    raw = body.content or ""
    if len(raw.encode("utf-8", errors="ignore")) > 5 * 1024 * 1024:
        raise HTTPException(400, "File cookies.txt terlalu besar (maks 5 MB).")
    ok, total, yt, msg = fetch.validate_cookies_text(raw)
    if not ok:
        raise HTTPException(400, msg)
    COOKIES_FILE.parent.mkdir(parents=True, exist_ok=True)
    COOKIES_FILE.write_text(raw, encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(COOKIES_FILE, 0o600)
        except OSError:
            pass
    db.set_setting("cookies_mode", "file")
    return {"ok": True, "message": msg, "yt_entries": yt, "entries": total, "cookies_file": fetch.cookies_file_info(COOKIES_FILE)}


@app.delete("/settings/cookies")
def delete_cookies():
    import fetch
    COOKIES_FILE.unlink(missing_ok=True)
    if db.get_settings().get("cookies_mode") == "file":
        db.set_setting("cookies_mode", "off")
    return {"ok": True, "cookies_file": fetch.cookies_file_info(COOKIES_FILE)}


@app.post("/settings/test-cookies")
def test_cookies():
    import fetch
    st = db.get_settings()
    return fetch.test_cookies_config(st.get("cookies_mode") or "off", st.get("cookies_browser") or "firefox", COOKIES_FILE)


class PathIn(BaseModel):
    path: str


@app.put("/settings/watermark-image")
def put_watermark_image(body: PathIn):
    """Salin gambar logo ke folder data sebagai PNG (ffmpeg mengonversi JPG/WEBP/PNG)."""
    src = Path(body.path)
    _assert_web_upload_path(src)
    if not src.is_file():
        raise HTTPException(400, "File gambar tidak ditemukan")
    with TemporaryDirectory(dir=pipeline.WATERMARK_IMG.parent) as directory:
        logo = Path(directory) / "watermark.png"
        ok, out = run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-frames:v", "1",
                       "-vf", "scale='min(1200,iw)':-2", logo])
        if not ok:
            raise HTTPException(400, f"Gambar tidak bisa dibaca: {out[-200:]}")
        logo.replace(pipeline.WATERMARK_IMG)
    return {"ok": True}


@app.get("/settings/watermark-image")
def get_watermark_image():
    if not pipeline.WATERMARK_IMG.exists():
        raise HTTPException(404, "belum ada logo")
    return FileResponse(pipeline.WATERMARK_IMG, media_type="image/png")


@app.post("/models/whisper/{name}/download")
def whisper_download(name: str):
    import whisper_local
    try:
        whisper_local.start_download(name)
    except ValueError as e:
        raise HTTPException(404, str(e)) from None
    return whisper_local.status()


@app.delete("/models/whisper/{name}")
def whisper_delete(name: str):
    import whisper_local
    try:
        whisper_local.delete(name)
    except ValueError as e:
        raise HTTPException(404, str(e)) from None
    return whisper_local.status()


@app.get("/models/whisper")
def whisper_status():
    import whisper_local
    return whisper_local.status()


@app.get("/engine/ytdlp")
def ytdlp_status():
    try:
        latest, _ = ytdlp_update.check_latest()
    except Exception:  # noqa: BLE001
        latest = None
    return {"active": ytdlp_update.active_version(), "latest": latest}


@app.post("/engine/update-ytdlp")
def ytdlp_do_update():
    try:
        return ytdlp_update.update()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Update yt-dlp gagal: {e}") from None


def _filter_provider_models(provider: str, data: list) -> list[str]:
    defaults = list(PROVIDERS[provider]["models"])
    raw_ids = []
    for item in data or []:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid:
            continue
        raw_ids.append(mid)

    seen = set()
    uniq = []
    for m in raw_ids:
        if m not in seen:
            seen.add(m)
            uniq.append(m)

    if provider == "groq":
        skip = ("whisper", "playai-tts", "orpheus", "prompt-guard", "llama-guard", "safeguard")
        filtered = [m for m in uniq if not any(s in m.lower() for s in skip)]
        prioritized = [m for m in defaults if m in filtered]
        rest = sorted(m for m in filtered if m not in prioritized)
        return (prioritized + rest) or defaults

    if provider == "openrouter":
        free_models = sorted(m for m in uniq if m.endswith(":free"))
        others = [m for m in uniq if not m.endswith(":free")]
        out = []
        for m in defaults + free_models[:40] + others[:40]:
            if m not in out:
                out.append(m)
        return out or defaults

    return uniq or defaults


@app.get("/settings/models/{provider}")
def list_provider_models(provider: str):
    """Ambil daftar model chat yang tersedia langsung dari API key pengguna."""
    import httpx
    if provider not in PROVIDERS:
        raise HTTPException(404, "provider tidak dikenal")
    defaults = list(PROVIDERS[provider]["models"])
    k = keys.get(provider)
    if not k:
        return {"ok": False, "models": defaults, "source": "default", "message": "Key belum diisi"}
    try:
        r = httpx.get(
            PROVIDERS[provider]["base"] + "/models",
            headers=config.api_headers(provider, k),
            timeout=20,
        )
    except httpx.HTTPError as e:
        return {"ok": False, "models": defaults, "source": "default", "message": f"Tidak bisa terhubung: {e}"}
    if r.status_code != 200:
        msg = config.explain_auth_error(PROVIDERS[provider]["label"], r.status_code, r.text)
        return {"ok": False, "models": defaults, "source": "default", "message": msg}
    try:
        payload = r.json()
        items = payload.get("data") if isinstance(payload, dict) else []
    except Exception:  # noqa: BLE001
        items = []
    models = _filter_provider_models(provider, items)
    return {"ok": True, "models": models, "source": "api", "count": len(models)}


@app.post("/settings/test-key/{provider}")
def test_key(provider: str):
    import httpx
    if provider not in PROVIDERS:
        raise HTTPException(404, "provider tidak dikenal")
    k = keys.get(provider)
    if not k:
        return {"ok": False, "message": "Key belum diisi"}
    try:
        r = httpx.get(
            PROVIDERS[provider]["base"] + "/models",
            headers=config.api_headers(provider, k),
            timeout=20,
        )
    except httpx.HTTPError as e:
        return {"ok": False, "message": f"Tidak bisa terhubung: {e}"}
    if r.status_code == 200:
        return {"ok": True, "message": "Key valid"}
    return {"ok": False, "message": config.explain_auth_error(PROVIDERS[provider]["label"], r.status_code, r.text)}


# ---------- sesi & klip ----------

class SessionIn(BaseModel):
    url: str | None = None
    urls: list[str] | None = None
    file_path: str | None = None
    provider: str | None = None
    model: str | None = None
    transcribe_mode: str | None = None
    clip_count: int | None = None
    clip_duration: str | None = None
    format: Format | None = None
    resolution: Resolution | None = None
    subtitle_on: bool = True
    subtitle_lang: str | None = None
    gaming_split: GamingSplit | None = None
    language: str | None = None
    caption_style_id: str | None = None
    title_overlay: bool = False
    hook_clip_on: bool = False
    prompt: str | None = None
    compile_mode: bool = False
    title_font: str | None = None
    title_size: int | None = None
    title_color: str | None = None
    uni_template: str | None = None
    title_fx: str | None = None
    creator_logo: str | None = None
    logo_size: float | None = None
    channel_names: dict | None = None
    brand_color: str | None = None
    brand_size: float | None = None
    sub_font: str | None = None
    sub_size: int | None = None
    sub_color: str | None = None
    output_dest: str | None = None
    auto_full: bool = False
    manual_start_s: float | None = None
    manual_end_s: float | None = None
    manual_cuts: list[list[float]] | None = None
    manual_cuts_map: dict[str, list[list[float]]] | None = None


FORMATS = {"face916", "blurbg916", "square", "landscape", "gaming916", "template916", "original"}
CLIP_DURATIONS = {"30", "60", "90", "30-60", "60-90"}
SUBTITLE_LANGS = {"", "id", "en", "ms", "ja", "ko"}


def _parse_session_urls(url: str | None, urls: list[str] | None) -> list[str]:
    raw: list[str] = []
    if urls:
        for u in urls:
            for line in str(u or "").splitlines():
                s = line.strip()
                if s:
                    raw.append(s)
    elif url:
        for line in str(url).splitlines():
            s = line.strip()
            if s:
                raw.append(s)
    seen: set[str] = set()
    out: list[str] = []
    for s in raw:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


@app.post("/sessions")
def create_session(body: SessionIn):
    clean_urls = _parse_session_urls(body.url, body.urls)
    if bool(clean_urls) == bool(body.file_path):
        raise HTTPException(400, "Isi salah satu: link video atau file lokal")
    if len(clean_urls) > 10:
        raise HTTPException(400, "Maksimal 10 link video dalam satu sesi multi-link")
    for u in clean_urls:
        if not u.lower().startswith(("http://", "https://")):
            raise HTTPException(400, f"Link harus diawali http:// atau https:// ({u[:60]})")
    if body.file_path:
        _assert_web_upload_path(Path(body.file_path))
        try:
            exists = Path(body.file_path).is_file()
        except OSError as e:
            raise HTTPException(400, f"File tidak bisa diakses: {e}") from None
        if not exists:
            raise HTTPException(400, f"File tidak ditemukan: {body.file_path}")
    if body.format and body.format not in FORMATS:
        raise HTTPException(400, "format tidak dikenal")
    if body.clip_duration and body.clip_duration not in CLIP_DURATIONS:
        raise HTTPException(400, "durasi klip tidak dikenal")
    if body.subtitle_lang is not None and body.subtitle_lang.strip().lower() not in SUBTITLE_LANGS:
        raise HTTPException(400, "bahasa terjemahan subtitle tidak dikenal")
    if body.clip_count is not None and not 1 <= body.clip_count <= 20:
        raise HTTPException(400, "Jumlah klip 1 sampai 20")
    if body.transcribe_mode:
        if body.transcribe_mode in ("online", "gemini"):
            body.transcribe_mode = "groq"
        if body.transcribe_mode not in ("offline", "groq"):
            raise HTTPException(400, "mode transkrip tidak dikenal")
    def _validate_manual_cuts(raw):
        if len(raw) > 10:
            raise HTTPException(400, "Maksimal 10 potongan manual")
        out = []
        for pair in raw:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise HTTPException(400, "Format potongan manual tidak valid")
            s0, e0 = float(pair[0]), float(pair[1])
            if not (0 <= s0 < e0) or e0 - s0 < 5:
                raise HTTPException(400, "Rentang potong manual tidak valid (min 5 detik)")
            out.append([round(s0, 3), round(e0, 3)])
        out.sort(key=lambda p: p[0])
        return out

    manual_cut = None
    raw_cuts = body.manual_cuts or []
    if body.manual_start_s is not None or body.manual_end_s is not None:
        raw_cuts = [[body.manual_start_s, body.manual_end_s]]
    if raw_cuts:
        if len(clean_urls) > 1:
            raise HTTPException(400, "Potong manual hanya untuk 1 video — bukan multi-link")
        manual_cut = _validate_manual_cuts(raw_cuts)
    # Potongan manual per video (multi-link): kunci = URL persis seperti di urls.
    manual_map = {}
    for u, pairs in (body.manual_cuts_map or {}).items():
        if u not in clean_urls or not pairs:
            continue
        manual_map[u] = _validate_manual_cuts(list(pairs))
    payload = body.model_dump()
    if manual_cut:
        payload["manual_cut"] = manual_cut
    payload.pop("manual_cuts_map", None)
    if clean_urls:
        payload["url"] = clean_urls[0]
        payload["urls"] = clean_urls if len(clean_urls) > 1 else []
    else:
        payload["urls"] = []
    try:
        # Multi-link: 1 link = 1 sesi/job tersendiri -> kartu progres individual di halaman Proses
        if len(clean_urls) > 1:
            sessions = []
            for u in clean_urls:
                p = dict(payload)
                p["url"] = u
                p["urls"] = []
                p.pop("manual_cut", None)
                if u in manual_map:
                    p["manual_cut"] = manual_map[u]
                    p["clip_count"] = len(manual_map[u])
                sessions.append(pipeline.create_session(p))
            first = sessions[0]
            first["siblings"] = [s["id"] for s in sessions[1:]]
            return first
        if clean_urls and clean_urls[0] in manual_map:
            payload["manual_cut"] = manual_map[clean_urls[0]]
        return pipeline.create_session(payload)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from None


@app.get("/preview")
def preview_meta(url: str):
    """Metadata ringan untuk Pratinjau Instan (tanpa download video)."""
    import fetch
    u = (url or "").strip()
    if not u.lower().startswith(("http://", "https://")):
        raise HTTPException(400, "Link harus diawali http:// atau https://")
    if len(u) > 2000:
        raise HTTPException(400, "Link terlalu panjang")
    st = db.get_settings()
    try:
        return fetch.probe_url(
            u,
            cookies_mode=st.get("cookies_mode") or "off",
            cookies_browser=st.get("cookies_browser") or "firefox",
            cookies_file=COOKIES_FILE,
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"Pratinjau gagal: {e}") from None


@app.get("/video/thumbnail")
def video_thumbnail(url: str):
    """Proxy bytes thumbnail video — cadangan saat <img> langsung gagal (TikTok/IG/jaringan)."""
    import httpx
    from urllib.parse import quote
    u = (url or "").strip()
    if not u.lower().startswith(("http://", "https://")) or len(u) > 2000:
        raise HTTPException(400, "url tidak valid")
    cands: list[str] = []
    m = re.search(r"(?:youtube\.com/(?:watch\?[^#]*v=|shorts/|embed/|live/)|youtu\.be/)([\w-]{6,})", u)
    if m:
        vid = m.group(1)
        cands += [f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg",
                  f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                  f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"]
    # oEmbed bisa menyediakan thumbnail_url untuk YouTube & situs lain (noembed)
    for ep in (f"https://www.youtube.com/oembed?url={quote(u, safe='')}&format=json",
               f"https://noembed.com/embed?url={quote(u, safe='')}"):
        try:
            r = httpx.get(ep, timeout=10, headers={"User-Agent": config.API_USER_AGENT})
            if r.status_code == 200:
                t = str(r.json().get("thumbnail_url") or "").strip()
                if t:
                    cands.append(t)
        except Exception:  # noqa: BLE001
            pass
    seen = set()
    for c in cands:
        if c in seen:
            continue
        seen.add(c)
        try:
            r = httpx.get(c, timeout=15, headers={"User-Agent": config.API_USER_AGENT},
                          follow_redirects=True)
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/") \
                    and len(r.content) > 500:
                return Response(content=r.content,
                                media_type=r.headers.get("content-type", "image/jpeg"))
        except Exception:  # noqa: BLE001
            continue
    raise HTTPException(404, "thumbnail tidak ditemukan")


def _video_key(url: str) -> str:
    """Normalisasi URL video → kunci ID (YouTube/TikTok/IG) untuk deteksi duplikat."""
    import re
    u = (url or "").strip()
    m = re.search(r"(?:youtube\.com/(?:watch\?[^#]*v=|shorts/|embed/|live/)|youtu\.be/)([\w-]{6,})", u)
    if m:
        return "yt:" + m.group(1)
    m = re.search(r"tiktok\.com/@[\w.]+/(?:video|photo)/(\d+)", u)
    if m:
        return "tt:" + m.group(1)
    m = re.search(r"instagram\.com/(?:reel|reels|p|tv)/(\w+)", u)
    if m:
        return "ig:" + m.group(1)
    return "url:" + u.lower()


@app.get("/videos/check-history")
def check_video_history(url: str):
    """Cek apakah URL video sudah pernah berhasil diproses (punya klip done) di History."""
    u = (url or "").strip()
    if not u:
        raise HTTPException(400, "url kosong")
    key = _video_key(u)
    rows = db.all_(
        "SELECT s.id, s.title, s.source_url, s.created_at, s.stage, "
        "(SELECT COUNT(*) FROM clips c WHERE c.session_id=s.id AND c.status='done') AS done_clips "
        "FROM sessions s WHERE s.source_type='url' ORDER BY s.created_at DESC LIMIT 500")
    for r in rows:
        if _video_key(r["source_url"] or "") != key:
            continue
        if r["stage"] == "done" and (r["done_clips"] or 0) > 0:
            return {"found": True, "session_id": r["id"], "title": r["title"] or "",
                    "date": (r["created_at"] or "")[:10], "clips": r["done_clips"]}
    return {"found": False}


def _recent_dismissed_list() -> list:
    """Daftar URL yang dihapus user dari Riwayat Link (disimpan di settings)."""
    try:
        r = db.one("SELECT value FROM settings WHERE key='recent_dismissed'")
        v = json.loads(r["value"]) if r else []
        return [str(x) for x in v] if isinstance(v, list) else []
    except Exception:  # noqa: BLE001
        return []


def _recent_dismissed() -> set:
    return set(_recent_dismissed_list())


@app.post("/videos/recent-links/dismiss")
async def dismiss_recent_link(request: Request):
    """Hapus satu link dari Riwayat Link Tersimpan (permanen, tersimpan di settings)."""
    body = await request.json()
    u = str((body or {}).get("url") or "").strip()
    if not u:
        raise HTTPException(400, "url kosong")
    lst = _recent_dismissed_list()
    if u in lst:
        lst.remove(u)
    lst.insert(0, u)
    db.set_setting("recent_dismissed", lst[:300])
    return {"ok": True}


@app.get("/videos/recent-links")
def recent_video_links(limit: int = 15):
    """Daftar link video unik yang pernah diproses/di-cache — untuk quick-pick di Buat klip."""
    limit = max(1, min(30, int(limit or 15)))
    dismissed = _recent_dismissed()
    items: dict[str, dict] = {}
    # 1) riwayat sessions: sumber URL + judul + tanggal
    rows = db.all_(
        "SELECT source_url, title, output_dir, created_at FROM sessions "
        "WHERE source_type='url' AND source_url IS NOT NULL AND source_url != '' "
        "ORDER BY created_at DESC LIMIT 500")
    for r in rows:
        u = (r["source_url"] or "").strip()
        if not u or u in items or u in dismissed:
            continue
        try:
            cached = pipeline._cache_find(r.get("output_dir") or str(pipeline.output_root()), u) is not None
        except Exception:  # noqa: BLE001
            cached = False
        items[u] = {"url": u, "title": (r.get("title") or "").strip(),
                    "cached": cached, "ts": r.get("created_at") or ""}
    # 2) meta .cache_videos yang menyimpan url (entri lama tanpa url dilewati)
    dirs = {str(pipeline.output_root())}
    dirs.update(d for d in (r.get("output_dir") or "" for r in rows) if d)
    for d in dirs:
        vd = Path(d) / ".cache_videos"
        if not vd.is_dir():
            continue
        for mp in vd.glob("*.mp4"):
            try:
                if mp.stat().st_size <= pipeline.CACHE_MIN_BYTES:
                    continue
                meta_p = mp.with_suffix(".json")
                meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.is_file() else {}
            except Exception:  # noqa: BLE001
                continue
            u = (meta.get("url") or "").strip()
            if not u or u in items or u in dismissed:
                continue
            items[u] = {"url": u, "title": (meta.get("title") or "").strip(),
                        "cached": True, "ts": meta.get("ts") or ""}
    out = sorted(items.values(), key=lambda x: x["ts"], reverse=True)[:limit]
    for it in out:
        it.pop("ts", None)
    return {"links": out}


def _cleanup_failed_duplicates() -> int:
    """Hapus otomatis item Gagal/Dibatalkan yang sumbernya (Video ID YouTube
    atau judul) sudah punya versi Selesai — membersihkan tumpukan lama."""
    try:
        rows = db.all_("SELECT id, stage, source_url, source_path, title FROM sessions")
        vids: set = set()
        titles: set = set()
        for s in rows:
            if s["stage"] != "done":
                continue
            v = pipeline.yt_video_id(s.get("source_url"))
            if v:
                vids.add(v)
            t = str(s.get("title") or "").strip().lower()
            if len(t) >= 10:
                titles.add(t)
        removed = 0
        for s in rows:
            if s["stage"] not in ("error", "cancelled"):
                continue
            v = pipeline.yt_video_id(s.get("source_url"))
            t = str(s.get("title") or "").strip().lower()
            if (v and v in vids) or (len(t) >= 10 and t in titles):
                db.exec_("DELETE FROM sessions WHERE id=?", (s["id"],))
                removed += 1
        return removed
    except Exception:  # noqa: BLE001
        return 0


def _promote_output_folders(limit_sessions: int = 300):
    """Auto-scan folder hasil: subfolder sesi yang berisi klip .mp4 utuh
    (>100 KB, bukan .part/thumb_*) dipromosikan ke status done agar muncul
    di tab Berhasil & Edit — meski status sesi/klip tercatat gagal."""
    try:
        sessions = db.all_(
            "SELECT id, stage, output_dir, title, created_at FROM sessions "
            "ORDER BY created_at DESC LIMIT ?", (limit_sessions,))
    except Exception:  # noqa: BLE001
        return 0
    promoted = 0
    for s in sessions:
        try:
            clips = db.all_("SELECT id, rank, status, output_path FROM clips WHERE session_id=?", (s["id"],))
        except Exception:  # noqa: BLE001
            continue
        if not clips:
            continue
        res = None
        try:
            res = pipeline.result_dir(s)
        except Exception:  # noqa: BLE001
            res = None
        files = {}
        if res and Path(res).is_dir():
            try:
                for f in Path(res).glob("*.mp4"):
                    if f.name.endswith(".part.mp4") or f.name.startswith("thumb_"):
                        continue
                    try:
                        if f.stat().st_size > 100 * 1024:
                            files[f.name] = f
                    except OSError:
                        continue
            except OSError:
                pass
        changed = False
        for c in clips:
            # hanya klip yang benar-benar gagal/batal — jangan ganggu yang sedang render
            if c["status"] not in ("failed", "cancelled", "skipped"):
                continue
            ok = False
            p = c.get("output_path")
            if p:
                fp = Path(p)
                try:
                    ok = fp.is_file() and fp.stat().st_size > 100 * 1024 and ".part." not in fp.name
                except OSError:
                    ok = False
            if not ok and files:
                try:
                    prefix = f"{int(c['rank']):02d} - "
                except (TypeError, ValueError):
                    prefix = ""
                hit = next((f for n, f in files.items() if prefix and n.startswith(prefix)), None)
                if hit:
                    db.update("clips", c["id"], {"output_path": str(hit), "status": "done", "error": None})
                    changed = True
                    promoted += 1
                    continue
            if ok:
                db.update("clips", c["id"], {"status": "done", "error": None})
                changed = True
                promoted += 1
        if changed and s["stage"] in ("error", "cancelled"):
            done_n = db.one("SELECT COUNT(*) AS n FROM clips WHERE session_id=? AND status='done'",
                            (s["id"],))
            if done_n and done_n["n"]:
                db.update("sessions", s["id"], {"stage": "done"})
    return promoted


@app.get("/sessions")
def list_sessions(limit: int = 50, offset: int = 0):
    _cleanup_failed_duplicates()
    try:
        _sync_output_videos()
    except Exception:  # noqa: BLE001
        _promote_output_folders()
    rows = db.all_(
        "SELECT s.*, (SELECT COUNT(*) FROM clips c WHERE c.session_id=s.id AND c.status='done') AS done_count, "
        "(SELECT c.id FROM clips c WHERE c.session_id=s.id AND c.thumb_path IS NOT NULL ORDER BY c.rank LIMIT 1) AS cover_clip "
        "FROM sessions s ORDER BY s.updated_at DESC LIMIT ? OFFSET ?", (limit, offset))
    return {"sessions": rows}


@app.get("/sessions/{sid}")
def get_session(sid: str):
    s = db.one("SELECT * FROM sessions WHERE id=?", (sid,))
    if not s:
        raise HTTPException(404, "sesi tidak ada")
    s["clips"] = db.all_("SELECT * FROM clips WHERE session_id=? ORDER BY score_total DESC, rank", (sid,))
    for c in s["clips"]:
        t = db.one("SELECT path FROM crop_tracks WHERE clip_id=?", (c["id"],))
        c["tracking"] = None
        if t:
            a = json.loads(t["path"])
            c["tracking"] = {
                "shots": len(a["shots"]),
                "dual_shots": sum(1 for sh in a["shots"] if len(sh["tracks"]) >= 2),
                "face_shots": sum(1 for sh in a["shots"] if sh["tracks"]),
                "facecam": bool(a.get("facecam")),
            }
    s["result_dir"] = str(pipeline.result_dir(s))
    s["progress"] = pipeline.last_progress(sid)
    s["fc_used"] = _fc_used(sid)
    try:
        if json.loads(s.get("opts") or "{}").get("auto_full"):
            s["auto_summary"] = pipeline._auto_summary(sid)
    except Exception:  # noqa: BLE001
        pass
    return s


@app.get("/api/history")
def api_history(limit: int = 50, offset: int = 0):
    """Alias daftar riwayat (sama dengan /sessions, sudah auto-dedupe)."""
    return list_sessions(limit, offset)


_FOLDER_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s+(.*?)\s*\(([0-9a-fA-F]{4})\)\s*$")


def _norm_folder_title(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "")).strip().lower()[:20]


def _scan_output_folders(root: Path) -> list:
    """Pindai subfolder level-1 output_dir; kembalikan folder berisi >=1 MP4 valid."""
    out = []
    try:
        entries = list(os.scandir(root))
    except OSError:
        return out
    for e in entries:
        try:
            if not e.is_dir() or e.name.startswith("."):
                continue
        except OSError:
            continue
        m = _FOLDER_RE.match(e.name)
        title = m.group(2) if m else e.name
        files = []
        try:
            for f in sorted(Path(e.path).glob("*.mp4")):
                n = f.name
                if n.endswith(".part.mp4") or n.startswith("thumb_"):
                    continue
                try:
                    if f.stat().st_size > 100 * 1024:
                        files.append(f)
                except OSError:
                    continue
        except OSError:
            pass
        if files:
            out.append({
                "dir": Path(e.path), "name": e.name, "title": title,
                "date": m.group(1) if m else "", "sid4": (m.group(3) or "").lower() if m else "",
                "files": files,
            })
    return out


_CLIP_COLS = ("id", "session_id", "rank", "start_s", "end_s", "score_total", "score_hook",
              "score_flow", "score_value", "heat_score", "reason", "hook_title", "format",
              "status", "output_path", "created_at", "updated_at")
_CLIP_SQL = ("INSERT INTO clips(" + ",".join(_CLIP_COLS) + ") VALUES(" +
             ",".join("?" for _ in _CLIP_COLS) + ")")


def _clip_row_for_file(clips, fp: Path):
    """Cari clip existing untuk file mp4 (path sama atau rank dari awalan 'NN - ')."""
    nm = fp.name
    for c in clips:
        if c.get("output_path") and Path(c["output_path"]).name == nm:
            return c
    m = re.match(r"^(\d+)\s*-\s*", nm)
    if m:
        rk = int(m.group(1))
        for c in clips:
            try:
                if int(c["rank"]) == rk:
                    return c
            except (TypeError, ValueError):
                continue
    return None


def _clip_title_from_name(nm: str) -> str:
    m = re.match(r"^\d+\s*-\s*(.*)\.mp4$", nm, re.I)
    t = (m.group(1) if m else nm[:-4]).strip()
    return (t or nm)[:80]


def _fix_synced_clip_durations() -> int:
    """Klip hasil sinkronisasi folder dibuat dengan end_s=1 placeholder;
    isi durasi asli dari ffprobe agar kartu klip menampilkan detik yang benar."""
    import proc
    try:
        rows = db.all_(
            "SELECT c.id, c.output_path FROM clips c JOIN sessions s ON s.id=c.session_id "
            "WHERE s.source_type='file' AND c.status='done' AND c.output_path IS NOT NULL "
            "AND (c.end_s - c.start_s) < 1.5")
    except Exception:  # noqa: BLE001
        return 0
    fixed = 0
    for r in rows:
        fp = r.get("output_path")
        if not fp or not Path(fp).is_file():
            continue
        try:
            dur = float(proc.probe(fp)["duration"])
        except Exception:  # noqa: BLE001
            continue
        if dur > 1.5:
            db.update("clips", r["id"], {"end_s": round(dur, 3)})
            fixed += 1
    return fixed


def _sync_output_videos(output_dir=None) -> dict:
    """Sinkronisasi penuh folder OUTPUT HASIL VIDEO dengan riwayat:
    scan semua subfolder, promosikan/buat entri Berhasil untuk folder
    berisi MP4 utuh, dan bersihkan entri Gagal yang cocok."""
    root = Path(output_dir) if output_dir else pipeline.output_root()
    promoted_clips = _promote_output_folders()
    folders = _scan_output_folders(root)
    # buang entri sesi yang terlanjur tercipta dari folder sistem (.cache_videos, .work, dst)
    try:
        for s in db.all_("SELECT id, title, source_path FROM sessions WHERE source_type='file'"):
            sp = str(s.get("source_path") or "")
            if (str(s.get("title") or "").startswith(".") or Path(sp).name.startswith(".")
                    or Path(sp).parent.name.startswith(".")):
                db.exec_("DELETE FROM sessions WHERE id=?", (s["id"],))
    except Exception:  # noqa: BLE001
        pass
    sessions = db.all_("SELECT * FROM sessions")
    by_id4 = {}
    for s in sessions:
        by_id4.setdefault(str(s["id"])[:4].lower(), s)
    by_title = {}
    for s in sessions:
        by_title.setdefault(_norm_folder_title(s.get("title")), []).append(s)
    now = db.now()
    touched = 0
    completed = []
    for fo in folders:
        try:
            sess = by_id4.get(fo["sid4"]) if fo["sid4"] else None
            if not sess:
                for s in by_title.get(_norm_folder_title(fo["title"]), []):
                    if str(s.get("output_dir") or "") == str(root):
                        sess = s
                        break
            clips = db.all_("SELECT * FROM clips WHERE session_id=?", (sess["id"],)) if sess else []
            if sess:
                for fp in fo["files"]:
                    c = _clip_row_for_file(clips, fp)
                    if c is None:
                        nm = fp.name
                        m = re.match(r"^(\d+)\s*-\s*", nm)
                        rank = int(m.group(1)) if m else (len(clips) + 1)
                        cid = db.new_id()
                        db.exec_(_CLIP_SQL, (cid, sess["id"], rank, 0, 1, 0, 0, 0, 0, 0,
                                             "", _clip_title_from_name(nm), "face916",
                                             "done", str(fp), now, now))
                        clips.append({"id": cid, "rank": rank, "status": "done", "output_path": str(fp)})
                    elif c["status"] != "done" or not c.get("output_path"):
                        db.update("clips", c["id"], {"status": "done", "output_path": str(fp), "error": None})
                if sess["stage"] in ("error", "cancelled", "queued"):
                    done_n = db.one("SELECT COUNT(*) AS n FROM clips WHERE session_id=? AND status='done'",
                                    (sess["id"],))
                    if done_n and done_n["n"]:
                        db.update("sessions", sess["id"], {"stage": "done"})
                touched += 1
                completed.append(fo["title"])
            else:
                # folder MP4 yatim (sesi sudah terhapus) -> buat entri sesi baru di Berhasil
                sid = db.new_id()
                st = db.get_settings()
                created = f"{fo['date']}T00:00:00Z" if fo["date"] else now
                db.exec_(
                    "INSERT INTO sessions(id, source_type, source_url, source_path, title, provider, model, "
                    "transcribe_mode, clip_count, clip_duration, stage, output_dir, opts, created_at, updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (sid, "file", None, str(fo["dir"]), fo["title"][:120],
                     st.get("provider") or "groq", st.get("model") or "", st.get("transcribe_mode") or "groq",
                     min(len(fo["files"]), 20), "30-60", "done", str(root), "{}", created, now))
                for i, fp in enumerate(fo["files"], 1):
                    nm = fp.name
                    m = re.match(r"^(\d+)\s*-\s*", nm)
                    rank = int(m.group(1)) if m else i
                    db.exec_(_CLIP_SQL, (db.new_id(), sid, rank, 0, 1, 0, 0, 0, 0, 0,
                                         "", _clip_title_from_name(nm), "face916",
                                         "done", str(fp), now, now))
                touched += 1
                completed.append(fo["title"])
        except Exception:  # noqa: BLE001
            # satu folder bermasalah tidak boleh menghentikan sinkronisasi folder lain
            continue
    # hapus entri Gagal yang judulnya cocok dengan folder yang sudah Berhasil
    ok_titles = {_norm_folder_title(fo["title"]) for fo in folders}
    removed_fail = 0
    try:
        for s in db.all_("SELECT id, title FROM sessions WHERE stage IN ('error','cancelled')"):
            if _norm_folder_title(s.get("title")) in ok_titles:
                db.exec_("DELETE FROM sessions WHERE id=?", (s["id"],))
                removed_fail += 1
    except Exception:  # noqa: BLE001
        pass
    failed_now = db.all_("SELECT title FROM sessions WHERE stage IN ('error','cancelled') LIMIT 200")
    durations_fixed = _fix_synced_clip_durations()
    return {"ok": True, "folders": len(folders), "touched": touched,
            "promoted_clips": promoted_clips, "removed_failed": removed_fail,
            "durations_fixed": durations_fixed,
            "completed": completed, "failed": [s["title"] for s in failed_now if s.get("title")]}


@app.get("/api/videos")
def api_videos(limit: int = 100, offset: int = 0):
    """Daftar hasil video — membaca langsung subfolder OUTPUT HASIL VIDEO
    (sinkronisasi folder->DB) lalu mengembalikan sesi terbaru."""
    try:
        _sync_output_videos()
    except Exception:  # noqa: BLE001
        _promote_output_folders()
    return list_sessions(limit, offset)


@app.post("/api/videos/sync")
async def api_videos_sync(request: Request):
    """Sinkronisasi instan folder OUTPUT HASIL VIDEO -> daftar Berhasil/Gagal."""
    output_dir = None
    try:
        body = await request.json()
        if isinstance(body, dict) and body.get("output_dir"):
            output_dir = str(body["output_dir"]).strip() or None
    except Exception:  # noqa: BLE001
        pass
    return _sync_output_videos(output_dir)


@app.post("/api/history/resync")
def api_history_resync():
    """Alias lama: sinkronisasi folder output (sama dengan /api/videos/sync)."""
    return _sync_output_videos()


@app.post("/api/history/delete")
def api_history_delete(body: dict):
    """Hapus permanen item riwayat gagal berdasarkan id / video_id / title.

    Body: {id?, video_id?, url?, title?, exclude_id?}
    Hanya menghapus sesi berstatus error/cancelled (kecuali id eksplisit
    tetap dibatasi ke status gagal agar sesi aktif tidak terhapus)."""
    id_ = str(body.get("id") or "").strip()
    vid = str(body.get("video_id") or "").strip()
    if not vid or "youtube.com" in vid or "youtu.be" in vid:
        vid = pipeline.yt_video_id(body.get("url") or vid or "")
    title = str(body.get("title") or "").strip().lower()
    excl = str(body.get("exclude_id") or "").strip()
    rows = db.all_("SELECT id, stage, source_url, title FROM sessions")
    removed = 0
    for s in rows:
        if s["stage"] not in ("error", "cancelled"):
            continue
        if excl and s["id"] == excl:
            continue
        hit = False
        if id_ and s["id"] == id_:
            hit = True
        elif vid and (pipeline.yt_video_id(s.get("source_url")) == vid
                      or vid in str(s.get("source_url") or "")):
            hit = True
        elif title and len(title) >= 10 and str(s.get("title") or "").strip().lower() == title:
            hit = True
        if hit:
            db.exec_("DELETE FROM sessions WHERE id=?", (s["id"],))
            removed += 1
    return {"ok": True, "deleted": removed}


@app.get("/sessions/{sid}/logs")
def session_logs(sid: str):
    """Baris log teknis sesi (event kind='log') untuk panel Log teknis."""
    if not db.one("SELECT id FROM sessions WHERE id=?", (sid,)):
        raise HTTPException(404, "sesi tidak ada")
    lines = [str(e.get("text") or "") for e in (pipeline._events.get(sid) or [])
             if e.get("kind") == "log"]
    return {"logs": lines}


@app.get("/sessions/{sid}/events")
async def session_events(sid: str, since: int = 0):
    async def gen():
        seq = since
        while True:
            evs = await asyncio.to_thread(pipeline.events_since, sid, seq, 15.0)
            if not evs:
                yield ": ping\n\n"
                continue
            for e in evs:
                seq = e["seq"] + 1
                yield f"data: {json.dumps(e)}\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.post("/sessions/{sid}/cancel")
def cancel_session(sid: str):
    pipeline.cancel(sid)
    return {"ok": True}


@app.post("/sessions/{sid}/retry")
def retry_session(sid: str):
    s = db.one("SELECT stage FROM sessions WHERE id=?", (sid,))
    if not s:
        raise HTTPException(404, "sesi tidak ada")
    if s["stage"] not in ("error", "cancelled"):
        raise HTTPException(400, "Sesi ini tidak sedang gagal atau dibatalkan")
    try:
        pipeline.retry(sid)
    except pipeline.SessionBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@app.post("/sessions/{sid}/retry-fresh")
def retry_fresh(sid: str):
    """Coba Lagi permanen: hapus sesi gagal lama dari DB lalu buat sesi baru
    dengan pengaturan yang sama — item Gagal langsung hilang dari riwayat."""
    s = db.one("SELECT * FROM sessions WHERE id=?", (sid,))
    if not s:
        raise HTTPException(404, "sesi tidak ada")
    if s["stage"] not in ("error", "cancelled"):
        raise HTTPException(400, "Sesi ini tidak sedang gagal atau dibatalkan")
    opts = json.loads(s.get("opts") or "{}")
    ts = opts.get("title_style") or {}
    payload = {
        "url": s.get("source_url"),
        "file_path": s.get("source_path") if s.get("source_type") == "file" else None,
        "clip_count": s.get("clip_count"),
        "clip_duration": s.get("clip_duration"),
        "format": opts.get("format"),
        "resolution": opts.get("resolution"),
        "subtitle_on": opts.get("subtitle_on"),
        "subtitle_lang": opts.get("subtitle_lang"),
        "gaming_split": opts.get("gaming_split"),
        "caption_style_id": opts.get("caption_style_id"),
        "title_overlay": opts.get("title_overlay"),
        "hook_clip_on": opts.get("hook_clip_on"),
        "prompt": opts.get("prompt"),
        "compile_mode": opts.get("compile_mode"),
        "output_dest": opts.get("output_dest"),
        "provider": s.get("provider"),
        "model": s.get("model"),
        "transcribe_mode": s.get("transcribe_mode"),
        "language": s.get("language"),
        "output_dir": s.get("output_dir"),
        # petakan title_style nested -> parameter flat create_session
        "title_font": ts.get("font"),
        "title_size": ts.get("size"),
        "title_color": ts.get("color"),
        "title_fx": ts.get("fx"),
        "creator_logo": ts.get("creator_logo"),
        "logo_size": ts.get("logo_size"),
        "channel_names": ts.get("channels"),
        "uni_template": ts.get("uni_template"),
    }
    pipeline.cancel(sid)
    pipeline.cleanup_work(sid)
    try:
        ns = pipeline.create_session(payload)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from None
    # hapus catatan gagal lama hanya setelah sesi baru benar-benar dibuat —
    # kalau pembuatan gagal, item Gagal tetap ada (tidak ada data yang hilang)
    db.exec_("DELETE FROM sessions WHERE id=?", (sid,))
    return ns


_STAGE_ORDER = ["fetch", "transcribe", "detect", "fetch_clips", "render"]
_STAGE_W = {"fetch": 0.15, "transcribe": 0.30, "detect": 0.10,
            "fetch_clips": 0.15, "render": 0.30}
# Alur video-penuh tidak punya tahap fetch_clips — bobotnya dialihkan ke render
# supaya persen tetap mulus 0 -> 100 tanpa lompatan.
_STAGE_ORDER_NOFC = ["fetch", "transcribe", "detect", "render"]
_STAGE_W_NOFC = {"fetch": 0.15, "transcribe": 0.30, "detect": 0.10, "render": 0.45}


def _fc_used(sid: str) -> bool:
    """True bila sesi pernah melewati tahap unduh potongan klip (alur hemat)."""
    try:
        return any(e.get("kind") == "progress" and e.get("stage") == "fetch_clips"
                   for e in pipeline._events.get(sid, []))
    except Exception:  # noqa: BLE001
        return False


def _overall_pct(stage: str, pct: float, fc: bool = True) -> float:
    """Persen keseluruhan satu job (0-100) dari stage + pct dalam stage."""
    if stage in ("done", "error", "cancelled"):
        return 100.0
    order = _STAGE_ORDER if fc else _STAGE_ORDER_NOFC
    weights = _STAGE_W if fc else _STAGE_W_NOFC
    if stage == "queued" or stage not in order:
        return 0.0
    i = order.index(stage)
    before = sum(weights[s] for s in order[:i])
    return min(100.0, (before + weights[stage] * (pct or 0) / 100.0) * 100.0)


@app.get("/active")
def active_session():
    """Semua job aktif untuk indikator lingkaran progres di sidebar.

    Batch = sesi yang dibuat dalam rentang 120 detik dari job berjalan
    tertua (satu POST multi-link membuat N sesi berurutan)."""
    running = db.all_(
        "SELECT id, title, source_url, stage, created_at FROM sessions "
        "WHERE stage IN ('queued','fetch','transcribe','detect','fetch_clips','render') "
        "ORDER BY created_at ASC LIMIT 50")
    if not running:
        return {"session": None, "jobs": [], "percent": 0, "total": 0, "done": 0}
    try:
        from datetime import datetime, timedelta, timezone
        t0 = datetime.fromisoformat(str(running[0]["created_at"]).replace("Z", "+00:00"))
        bound = (t0 + timedelta(seconds=120)).isoformat().replace("+00:00", "Z")
    except Exception:  # noqa: BLE001
        bound = "9999"
    batch = db.all_(
        "SELECT id, title, source_url, stage, created_at FROM sessions "
        "WHERE created_at >= ? AND created_at <= ? ORDER BY created_at ASC LIMIT 50",
        (running[0]["created_at"], bound))
    jobs = []
    for s in batch:
        last = next((e for e in reversed(pipeline._events.get(s["id"], []))
                     if e.get("kind") == "progress"), None)
        pct = last["pct"] if last and last.get("stage") == s["stage"] else 0.0
        fc = _fc_used(s["id"])
        jobs.append({
            "id": s["id"], "title": s.get("title"), "source_url": s.get("source_url"),
            "stage": s["stage"], "pct": pct, "fc": fc,
            "overall": round(_overall_pct(s["stage"], pct, fc), 1),
        })
    total = len(jobs)
    done = sum(1 for j in jobs if j["overall"] >= 100)
    percent = round(sum(j["overall"] for j in jobs) / total) if total else 0
    first = dict(running[0])
    j0 = jobs[0] if jobs else {}
    first["pct"] = j0.get("pct", 0)
    first["detail"] = None
    return {"session": first, "jobs": jobs, "percent": percent,
            "total": total, "done": done}


@app.post("/sessions/{sid}/render-all")
def render_all(sid: str):
    if not db.one("SELECT id FROM sessions WHERE id=?", (sid,)):
        raise HTTPException(404, "sesi tidak ada")
    try:
        pipeline.render_again(sid)
    except pipeline.SessionBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@app.delete("/sessions/{sid}")
def delete_session(sid: str):
    if config.WEB:
        row = db.one("SELECT source_path FROM sessions WHERE id=?", (sid,))
    pipeline.cancel(sid)
    pipeline.cleanup_work(sid)
    db.exec_("DELETE FROM sessions WHERE id=?", (sid,))
    if config.WEB and row and row["source_path"]:
        import shutil

        directory = Path(row["source_path"]).resolve().parent
        if directory.parent == (config.DATA / "uploads").resolve() and directory.name.startswith("upload-"):
            shutil.rmtree(directory, ignore_errors=True)
    return {"ok": True}


def _clean_rect(v):
    if not isinstance(v, (list, tuple)) or len(v) != 4:
        return None
    try:
        x, y, w, h = (float(n) for n in v)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(n) for n in (x, y, w, h)):
        raise HTTPException(400, "Koordinat crop harus berupa angka terbatas")
    w = max(0.05, min(1.0, w))
    h = max(0.05, min(1.0, h))
    x = max(0.0, min(1.0 - w, x))
    y = max(0.0, min(1.0 - h, y))
    return [round(x, 4), round(y, 4), round(w, 4), round(h, 4)]


def _clean_gaming_crop(raw) -> str:
    if not isinstance(raw, dict):
        return "{}"
    mode = raw.get("mode")
    if mode not in ("auto", "manual"):
        mode = "auto"
    out = {"mode": mode}
    for key in ("swap", "gameplay_fit"):
        if raw.get(key) is True:
            out[key] = True
    if raw.get("no_facecam") == "fit":
        out["no_facecam"] = "fit"
    for k in ("facecam", "gameplay"):
        rect = _clean_rect(raw.get(k))
        if rect:
            out[k] = rect
    return json.dumps(out)


def _clean_segments(raw, max_dur: float | None = None) -> list[dict]:
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[:30]:
        if not isinstance(item, dict):
            continue
        try:
            s, e = float(item["s"]), float(item["e"])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(s) or not math.isfinite(e):
            continue
        s, e = max(0.0, s), max(0.0, e)
        if max_dur and max_dur > 0:
            s = min(s, max_dur)
            e = min(e, max_dur)
        if e - s < 0.5:
            continue
        note = str(item.get("note") or "")[:80].strip()
        out.append({"s": round(s, 3), "e": round(e, 3), "note": note})
    return out


class ShotCropIn(BaseModel):
    s: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    e: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    x: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    y: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    zoom: Annotated[float, Field(ge=1, le=3, allow_inf_nan=False)]


class FramingIn(BaseModel):
    model_config = ConfigDict(extra="allow")  # pertahankan kunci title_style (uni_template, fx, channels, dst.)
    shots: list[ShotCropIn] = Field(default_factory=list, max_length=150)
    mode: Literal["auto", "fit", "fill"] = "auto"
    x: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] = 0.5
    y: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] = 0.5
    zoom: Annotated[float, Field(ge=1, le=3, allow_inf_nan=False)] = 1
    background: Literal["black", "solid", "blur"] | None = None
    color: Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")] = "#000000"
    blur: Annotated[int, Field(ge=2, le=48)] = 24
    dim: Annotated[float, Field(ge=0, le=0.5, allow_inf_nan=False)] = 0.08
    split_screen: bool = True
    template_id: str | None = None
    preset_id: str | None = None
    title: Annotated[str, Field(max_length=100)] | None = None
    source: Annotated[str, Field(max_length=100)] | None = None
    title_font: Annotated[str, Field(max_length=60)] | None = None
    title_color: Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")] | None = None
    title_size: Annotated[int, Field(ge=20, le=260)] | None = None
    box_color: Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")] | None = None


class ClipPatch(BaseModel):
    caption_style_id: str | None = None
    caption_overrides: dict[str, str] | None = None
    title_overlay: bool | None = None
    hook_clip_on: bool | None = None
    peak_s: float | None = None
    segments: list[dict] | None = None
    hook_title: str | None = None
    manual_title: str | None = None
    upload_title: str | None = None
    upload_desc: str | None = None
    upload_tags: str | None = None
    face_tracking: bool | None = None
    format: Format | None = None
    subtitle_on: bool | None = None
    resolution: Resolution | None = None
    gaming_split: GamingSplit | None = None
    gaming_crop: dict | None = None
    format_options: dict[Format, FramingIn] | None = None
    start_s: float | None = None
    end_s: float | None = None
    hook_seconds: float | None = None
    hook_transition: str | None = None
    hook_sound: str | None = None
    source_channel: str | None = None
    sub_lang: str | None = None


@app.patch("/clips/{cid}")
def patch_clip(cid: str, body: ClipPatch):
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "klip tidak ada")
    sess = db.one("SELECT duration_s FROM sessions WHERE id=?", (c["session_id"],))
    max_dur = float(sess["duration_s"]) if sess and sess.get("duration_s") else None
    data = body.model_dump(exclude_unset=True)
    for key in ("start_s", "end_s"):
        if key in data and (data[key] is None or not math.isfinite(data[key])):
            raise HTTPException(400, "Waktu mulai dan akhir klip harus valid")
    if data.get("peak_s") is not None and not math.isfinite(data["peak_s"]):
        raise HTTPException(400, "Posisi hook harus valid")
    if any(k in data and data[k] is None for k in ("resolution", "gaming_split")):
        raise HTTPException(400, "Resolusi dan tinggi facecam wajib diisi")
    if "format" in data and data["format"] not in FORMATS:
        raise HTTPException(400, "format tidak dikenal")
    if "subtitle_on" in data:
        data["subtitle_on"] = 1 if data["subtitle_on"] else 0
    if "sub_lang" in data:
        sl = (data["sub_lang"] or "").strip().lower()
        if sl and sl not in ("id", "en", "ms", "ja", "ko"):
            raise HTTPException(400, "Kode bahasa subtitle tidak dikenal")
        data["sub_lang"] = sl or None
    if "face_tracking" in data:
        data["face_tracking"] = 1 if data["face_tracking"] else 0
    if "title_overlay" in data:
        data["title_overlay"] = 1 if data["title_overlay"] else 0
    if "hook_clip_on" in data:
        data["hook_clip_on"] = 1 if data["hook_clip_on"] else 0
    if "peak_s" in data and data["peak_s"] is not None:
        pk = max(0.0, round(float(data["peak_s"]), 3))
        if max_dur and max_dur > 0:
            pk = min(pk, max_dur)
        data["peak_s"] = pk
    if "hook_seconds" in data:
        hs = data["hook_seconds"]
        if hs is None or not math.isfinite(float(hs)):
            raise HTTPException(400, "Durasi hook tidak valid")
        data["hook_seconds"] = round(min(max(0.0, float(hs)), 10.0), 2)
    if "hook_transition" in data:
        t = str(data["hook_transition"] or "fade").lower()
        data["hook_transition"] = t if t in pipeline.HOOK_TRANSITIONS else "fade"
    if "hook_sound" in data:
        d = str(data["hook_sound"] or "none").lower()
        data["hook_sound"] = d if d in pipeline.HOOK_SOUNDS else "none"
    if "hook_title" in data:
        data["title_pending"] = 0  # judul baru dipasang manual/AI -> tidak lagi mentah
    if "format_options" in data:
        data["format_options"] = json.dumps(data["format_options"] or {})
    if "gaming_crop" in data:
        data["gaming_crop"] = _clean_gaming_crop(data["gaming_crop"])
    if "caption_overrides" in data:
        clean = {str(int(k)): str(v)[:60] for k, v in (data["caption_overrides"] or {}).items() if k.isascii() and k.isdecimal() and len(k) < 12}
        data["caption_overrides"] = json.dumps(clean, ensure_ascii=False)
    if data.get("caption_style_id") and not db.one("SELECT id FROM caption_styles WHERE id=?",
                                                    (data["caption_style_id"],)):
        raise HTTPException(400, "preset caption tidak ada")
    if "hook_title" in data:
        data["hook_title"] = (data["hook_title"] or "").strip()[:100] or c["hook_title"]
    if "manual_title" in data:
        data["manual_title"] = (data["manual_title"] or "").strip()[:100] or None
    if "upload_title" in data:
        data["upload_title"] = (data["upload_title"] or "").strip()[:100] or None
    if "upload_desc" in data:
        data["upload_desc"] = (data["upload_desc"] or "").strip()[:2000] or None
    if "upload_tags" in data:
        data["upload_tags"] = (data["upload_tags"] or "").strip()[:300] or None
    if "source_channel" in data:
        data["source_channel"] = (data["source_channel"] or "").strip()[:80] or None
    has_segs = False
    if "segments" in data:
        segs = _clean_segments(data["segments"] or [], max_dur=max_dur)
        if data["segments"] and not segs:
            raise HTTPException(400, "Minimal 1 potongan segmen valid (>= 0.5 detik)")
        data["segments"] = json.dumps(segs, ensure_ascii=False)
        if segs:
            has_segs = True
            if sum(x["e"] - x["s"] for x in segs) < 1.5:
                raise HTTPException(400, "Total durasi potongan minimal 1.5 detik")
            data["start_s"] = min(x["s"] for x in segs)
            data["end_s"] = max(max(x["e"] for x in segs), data["start_s"] + 0.5)
    if not has_segs and ("start_s" in data or "end_s" in data):
        s_ = round(max(0.0, float(data.get("start_s", c["start_s"]))), 3)
        e_ = round(max(0.0, float(data.get("end_s", c["end_s"]))), 3)
        if max_dur and max_dur > 0:
            s_ = min(s_, max(0.0, max_dur - 3.0))
            e_ = min(e_, max_dur)
        if e_ - s_ < 3.0:
            raise HTTPException(400, "Durasi klip minimal 3 detik")
        data["start_s"] = s_
        data["end_s"] = e_
    with db.conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = db.one("SELECT * FROM clips WHERE id=?", (cid,))
        if not current:
            raise HTTPException(404, "klip tidak ada")
        if pipeline.clip_segments(current, max_dur) != pipeline.clip_segments({**current, **data}, max_dur):
            conn.execute("DELETE FROM crop_tracks WHERE clip_id=?", (cid,))
        db.update("clips", cid, data, transaction=conn)
        return db.one("SELECT * FROM clips WHERE id=?", (cid,))


class LayoutIn(BaseModel):
    format: Format
    face_tracking: bool
    gaming_split: GamingSplit = 0.40
    gaming_crop: dict = Field(default_factory=dict)
    format_options: dict[Format, FramingIn] = Field(default_factory=dict)
    start_s: float
    end_s: float
    segments: list[dict] = Field(default_factory=list)
    hook_clip_on: bool = False
    peak_s: float | None = None


@app.post("/clips/{cid}/layout")
def clip_layout(cid: str, body: LayoutIn):
    from render import clip_segments, format_layout, out_size

    row = db.one("SELECT c.*, s.width, s.height, s.duration_s, t.path AS analysis "
                 "FROM clips c JOIN sessions s ON s.id=c.session_id LEFT JOIN crop_tracks t ON t.clip_id=c.id "
                 "WHERE c.id=?", (cid,))
    if not row:
        raise HTTPException(404, "klip tidak ada")
    sw, sh = row["width"], row["height"]
    if not sw or not sh:
        raise HTTPException(409, "Ukuran video sumber belum tersedia")
    draft = {**row, **body.model_dump(), "segments": json.dumps(_clean_segments(body.segments, row["duration_s"]))}
    tracked = (body.face_tracking and body.format in pipeline.TRACKED
               and not (body.format == "gaming916" and body.gaming_crop.get("mode") == "manual"))
    analysis = None
    if tracked and row["analysis"] and clip_segments(draft, row["duration_s"]) == clip_segments(row, row["duration_s"]):
        analysis = pipeline.read_tracking_cache(row["analysis"], body.format, clip_segments(draft, row["duration_s"]))
    W, H = out_size(body.format, row["resolution"])
    return {"width": W, "height": H, "source_width": sw, "source_height": sh,
            "provisional": tracked and analysis is None,
            "shots": format_layout(body.format, sw, sh, W, H, body.gaming_split, analysis, json.loads(_clean_gaming_crop(body.gaming_crop)),
                                   framing=body.model_dump()["format_options"].get(body.format))}


class PreviewIn(ClipPatch):
    timestamp: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0


_preview_slot = threading.BoundedSemaphore(1)
PREVIEW_ANALYSIS_MAX_S = 120.0
PREVIEW_ANALYSIS_MAX_SEGMENTS = 12
PREVIEW_ANALYSIS_TIMEOUT_S = 12.0


def _preview_analysis(src: Path, info: dict, segs: list[tuple[float, float]]) -> dict | None:
    """Run bounded on-demand face/shot analysis for an eligible draft timeline without touching DB."""
    from proc import Cancelled, Job

    total_s = sum(max(0.0, se - ss) for ss, se in segs)
    if not segs or len(segs) > PREVIEW_ANALYSIS_MAX_SEGMENTS or total_s > PREVIEW_ANALYSIS_MAX_S:
        return None
    job = Job()
    timer = threading.Timer(PREVIEW_ANALYSIS_TIMEOUT_S, job.cancel)
    timer.daemon = True
    timer.start()
    try:
        return pipeline.analyze_segments(src, info["width"], info["height"], info.get("fps") or 30.0, segs, job)
    except (Cancelled, OSError, RuntimeError, ImportError, ValueError):
        return None
    except Exception:  # noqa: BLE001  OpenCV/YuNet failure falls back to provisional framing
        return None
    finally:
        timer.cancel()


@app.post("/clips/{cid}/preview")
def clip_preview(cid: str, body: PreviewIn):
    from proc import Job, probe
    from render import clip_segments, render_preview

    row = db.one("SELECT c.*, s.source_path, s.width, s.height, s.duration_s, t.path AS analysis, tr.words "
                 "FROM clips c JOIN sessions s ON s.id=c.session_id LEFT JOIN crop_tracks t ON t.clip_id=c.id "
                 "LEFT JOIN transcripts tr ON tr.session_id=c.session_id WHERE c.id=?", (cid,))
    if not row:
        raise HTTPException(404, "klip tidak ada")
    src = Path(row["source_path"] or "")
    if not src.is_file():
        raise HTTPException(404, "Video sumber sudah tidak tersedia")
    draft = {**row, **body.model_dump(exclude_none=True, exclude={"timestamp"})}
    for key in ("start_s", "end_s", "peak_s"):
        if draft.get(key) is not None and not math.isfinite(draft[key]):
            raise HTTPException(400, "Waktu klip tidak valid")
    duration = row["duration_s"]
    if body.segments is not None:
        draft["segments"] = json.dumps(_clean_segments(body.segments, duration))
    if body.caption_overrides is not None:
        draft["caption_overrides"] = json.dumps(body.caption_overrides)
    if body.format_options is not None:
        draft["format_options"] = json.dumps(draft["format_options"])
    if body.gaming_crop is not None:
        draft["gaming_crop"] = _clean_gaming_crop(body.gaming_crop)
    if duration is not None and not 0 <= draft["start_s"] < draft["end_s"] <= duration:
        raise HTTPException(400, "Rentang klip di luar video sumber")

    if not _preview_slot.acquire(blocking=False):
        raise HTTPException(409, "Preview lain sedang diproses")
    try:
        info = probe(src)
        analysis = None
        gc_mode = json.loads(draft.get("gaming_crop") or "{}").get("mode")
        framing = json.loads(draft.get("format_options") or "{}").get(draft["format"]) or {}
        tracked = (
            draft["format"] in pipeline.TRACKED
            and bool(draft["face_tracking"])
            and (
                gc_mode != "manual"
                if draft["format"] == "gaming916"
                else framing.get("mode", "auto") == "auto"
            )
        )
        segs = clip_segments(draft, duration)
        if (tracked and row["analysis"] and
                (info["width"], info["height"]) == (row["width"], row["height"]) and
                segs == clip_segments(row, duration)):
            analysis = pipeline.read_tracking_cache(row["analysis"], draft["format"], segs)
        if tracked and analysis is None:
            analysis = _preview_analysis(src, info, segs)
        with TemporaryDirectory(prefix="klipku-preview-") as tmp:
            image = render_preview(src, info["width"], info["height"], draft, json.loads(row["words"] or "[]"),
                                   body.timestamp, Path(tmp), Job(), styles.get(draft["caption_style_id"]),
                                   analysis, pipeline.watermark_settings(), duration)
    except (OSError, RuntimeError) as exc:
        raise HTTPException(422, f"Preview gagal: {exc}") from exc
    finally:
        _preview_slot.release()
    return Response(image, media_type="image/jpeg", headers={
        "Cache-Control": "no-store",
        "X-Klipku-Provisional": str(tracked and analysis is None).lower(),
    })


class PreviewVideoIn(ClipPatch):
    timestamp: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0
    seconds: Annotated[float, Field(ge=2, le=120, allow_inf_nan=False)] = 4


def _preview_draft(row, body):
    """Siapkan draft klip + jendela waktu preview — dipakai bersama oleh
    preview-video (render) dan caption-metrics (ukuran font efektif)."""
    from render import clip_segments
    duration = row["duration_s"]
    dump = body.model_dump(exclude_none=True, exclude={"timestamp", "seconds"})
    draft = {**row, **dump}
    for key in ("start_s", "end_s", "peak_s"):
        if draft.get(key) is not None and not math.isfinite(draft[key]):
            raise HTTPException(400, "Waktu klip tidak valid")
    if "format_options" in dump:
        draft["format_options"] = json.dumps(dump["format_options"])
    if body.gaming_crop is not None:
        draft["gaming_crop"] = _clean_gaming_crop(body.gaming_crop)
    draft["hook_clip_on"] = 0  # pratinjau = konten saja, tanpa teaser hook
    draft["resolution"] = "540p"  # preview cukup 540p — frame tampil hanya ~350px, encode ~2x lebih cepat

    # Petakan jendela waktu output [timestamp, +seconds] ke segmen sumber.
    base = dict(draft)
    base.pop("segments", None)
    base["hook_clip_on"] = 0
    segs_full = clip_segments(base, duration)
    total = sum(max(0.0, e - s) for s, e in segs_full)
    secs = float(body.seconds)
    at = min(max(0.0, float(body.timestamp)), max(0.0, total - secs))
    win, acc = [], 0.0
    for ss, se in segs_full:
        d = max(0.0, se - ss)
        a = max(at, acc) - acc
        b = min(at + secs, acc + d) - acc
        if b - a >= 0.4:
            win.append({"s": round(ss + a, 3), "e": round(ss + b, 3), "note": "preview"})
        acc += d
        if acc >= at + secs:
            break
    if not win and segs_full:
        ss, se = segs_full[0]
        win = [{"s": round(ss, 3), "e": round(min(se, ss + secs), 3), "note": "preview"}]
    if not win:
        raise HTTPException(400, "Tidak ada segmen untuk preview")
    draft["segments"] = json.dumps(win)
    return draft, at, secs, duration


@app.post("/clips/{cid}/preview-video")
def clip_preview_video(cid: str, body: PreviewVideoIn):
    """Render pratinjau video pendek (default 4 dtk) dengan draft format/opsi
    — untuk review cepat tiap format output tanpa merender klip penuh."""
    import hashlib
    from proc import Job, probe
    from render import clip_segments, render_clip

    row = db.one("SELECT c.*, s.source_path, s.width, s.height, s.duration_s, t.path AS analysis, tr.words "
                 "FROM clips c JOIN sessions s ON s.id=c.session_id "
                 "LEFT JOIN crop_tracks t ON t.clip_id=c.id "
                 "LEFT JOIN transcripts tr ON tr.session_id=c.session_id WHERE c.id=?", (cid,))
    if not row:
        raise HTTPException(404, "klip tidak ada")
    src = Path(row["source_path"] or "")
    if not src.is_file():
        raise HTTPException(404, "Video sumber sudah tidak tersedia")
    draft, at, secs, duration = _preview_draft(row, body)
    win = json.loads(draft["segments"])

    if not _preview_slot.acquire(blocking=False):
        raise HTTPException(409, "Preview lain sedang diproses")
    try:
        info = probe(src)
        gc_mode = json.loads(draft.get("gaming_crop") or "{}").get("mode")
        framing = json.loads(draft.get("format_options") or "{}").get(draft["format"]) or {}
        tracked = (
            draft["format"] in pipeline.TRACKED
            and bool(draft["face_tracking"])
            and (gc_mode != "manual" if draft["format"] == "gaming916"
                 else framing.get("mode", "auto") == "auto")
        )
        analysis = None
        if tracked:
            win_segs = [(w["s"], w["e"]) for w in win]
            analysis = _preview_analysis(src, info, win_segs)
        words = json.loads(row["words"] or "[]")
        # sertakan mtime file template & render.py agar cache invalid saat
        # template diubah atau kode render diupdate
        tpl_m = 0.0
        try:
            _fo = json.loads(draft.get("format_options") or "{}")
            _ut = (_fo.get(draft.get("format")) or {}).get("uni_template")
            _tp = brand.universal_path(str(_ut or ""))
            if _tp:
                tpl_m = _tp.stat().st_mtime
            _rm = Path(__file__).with_name("render.py").stat().st_mtime
            _cm = Path(__file__).with_name("captions.py").stat().st_mtime
        except (OSError, ValueError, TypeError):
            tpl_m = 0.0
            _rm = 0.0
            _cm = 0.0
        style_row = styles.get(draft.get("caption_style_id"))
        key_src = json.dumps({
            "f": draft.get("format"), "fo": draft.get("format_options"),
            "gc": draft.get("gaming_crop"), "ft": draft.get("face_tracking"),
            "sub": draft.get("subtitle_on"),
            # Subtitle tidak lagi di-burn ke preview (overlay HTML live) —
            # saat subtitle_on=0 field style tidak memengaruhi frame sama sekali.
            "cs": None if not draft.get("subtitle_on") else draft.get("caption_style_id"),
            # Isi style masuk hash: preset kustom di-update di tempat (id sama),
            # jadi tanpa ini preview video menampilkan hasil cache yang basi.
            "st": {} if not draft.get("subtitle_on") else {k: (style_row or {}).get(k) for k in
                   ("font_family", "font_size", "color", "highlight_color", "outline_color",
                    "outline_px", "bold", "uppercase", "box", "words_per_line",
                    "position_y", "template", "letter_spacing", "strip_punct",
                    "emphasis_words", "emphasis_color", "chunk_mode",
                    "glow_color", "glow_px", "allow_box")},
            "at": round(at, 1), "sec": round(secs, 1), "win": win, "tpl_m": tpl_m,
            "rm": _rm, "cm": _cm,
        }, sort_keys=True, default=str)
        out_dir = config.DATA / "preview_cache"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"{cid[:8]}_{hashlib.sha1(key_src.encode()).hexdigest()[:14]}.mp4"
        if not out.exists():
            with TemporaryDirectory(prefix="klipku-pvvid-") as tmp:
                render_clip(src, info["width"], info["height"], draft, words, out,
                            Path(tmp), Job(), style=style_row,
                            analysis=analysis, watermark=pipeline.watermark_settings(),
                            source_dur=duration)
        # batasi jumlah file cache (hapus yang terlama bila > 60)
        try:
            files = sorted(out_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime)
            for old in files[:-60]:
                old.unlink(missing_ok=True)
        except OSError:
            pass
    except (OSError, RuntimeError) as exc:
        raise HTTPException(422, f"Preview video gagal: {exc}") from exc
    finally:
        _preview_slot.release()
    return {"url": f"/preview-media/{out.name}"}


class CaptionMetricsIn(PreviewVideoIn):
    # Patch field style yang sedang diedit user (font_size dll) — metrik dihitung
    # dari nilai ini tanpa menunggu style sempat disimpan ke database.
    style_patch: dict | None = None


@app.post("/clips/{cid}/caption-metrics")
def clip_caption_metrics(cid: str, body: CaptionMetricsIn):
    """Ukuran font subtitle efektif (px pada resolusi preview 540p) setelah
    skala + auto-shrink — untuk kotak contoh subtitle di UI agar proporsional
    persis dengan frame output, tanpa menunggu render preview selesai."""
    from captions import caption_font_px
    from proc import probe
    from render import caption_style_for, clip_segments, out_size, even

    row = db.one("SELECT c.*, s.source_path, s.width, s.height, s.duration_s, tr.words "
                 "FROM clips c JOIN sessions s ON s.id=c.session_id "
                 "LEFT JOIN transcripts tr ON tr.session_id=c.session_id WHERE c.id=?", (cid,))
    if not row:
        raise HTTPException(404, "klip tidak ada")
    src = Path(row["source_path"] or "")
    if not src.is_file():
        raise HTTPException(404, "Video sumber sudah tidak tersedia")
    draft, _at, _secs, duration = _preview_draft(row, body)
    fmt = draft.get("format")
    if fmt == "original":
        info = probe(src)
        W, H = even(info["width"]), even(info["height"])
    else:
        W, H = out_size(fmt, "540p")
    style_row = styles.get(draft.get("caption_style_id")) or {}
    if body.style_patch:
        style_row = {**style_row,
                     **{k: v for k, v in body.style_patch.items() if v is not None}}
    cap_style = caption_style_for(fmt, style_row)
    words = json.loads(row["words"] or "[]")
    segs = clip_segments(draft, duration)
    overrides = json.loads(draft.get("caption_overrides") or "{}")
    px = caption_font_px(words, segs, W, H, cap_style, overrides)
    return {"px": px, "w": W, "h": H}


class SubCuesIn(PreviewVideoIn):
    style_patch: dict | None = None


@app.post("/clips/{cid}/sub-cues")
def clip_sub_cues(cid: str, body: SubCuesIn):
    """Cue subtitle terstruktur untuk overlay HTML di preview video — instan,
    tanpa render FFmpeg. Grup kata & timing identik dengan build_ass."""
    from captions import caption_cues, caption_font_px
    from proc import probe
    from render import caption_style_for, clip_segments, out_size, even

    row = db.one("SELECT c.*, s.source_path, s.width, s.height, s.duration_s, tr.words "
                 "FROM clips c JOIN sessions s ON s.id=c.session_id "
                 "LEFT JOIN transcripts tr ON tr.session_id=c.session_id WHERE c.id=?", (cid,))
    if not row:
        raise HTTPException(404, "klip tidak ada")
    src = Path(row["source_path"] or "")
    if not src.is_file():
        raise HTTPException(404, "Video sumber sudah tidak tersedia")
    draft, _at, _secs, duration = _preview_draft(row, body)
    fmt = draft.get("format")
    if fmt == "original":
        info = probe(src)
        W, H = even(info["width"]), even(info["height"])
    else:
        W, H = out_size(fmt, "540p")
    style_row = styles.get(draft.get("caption_style_id")) or {}
    if body.style_patch:
        style_row = {**style_row,
                     **{k: v for k, v in body.style_patch.items() if v is not None}}
    cap_style = caption_style_for(fmt, style_row)
    words = json.loads(row["words"] or "[]")
    segs = clip_segments(draft, duration)
    overrides = json.loads(draft.get("caption_overrides") or "{}")
    cues = caption_cues(words, segs, W, H, cap_style, overrides)["cues"]
    font_frac = caption_font_px(words, segs, W, H, cap_style, overrides) / max(1, H)
    keys = ("font_family", "font_size", "color", "highlight_color", "outline_color",
            "outline_px", "bold", "uppercase", "box", "position_y", "template",
            "letter_spacing", "glow_color", "glow_px", "chunk_mode", "allow_box",
            "emphasis_color")
    return {"cues": cues, "font_frac": round(font_frac, 6),
            "style": {k: cap_style.get(k) for k in keys}, "w": W, "h": H}


@app.get("/preview-media/{name}")
def preview_media(name: str):
    root = (config.DATA / "preview_cache").resolve()
    p = (root / name).resolve()
    if root not in p.parents or p.suffix.lower() != ".mp4" or not p.is_file():
        raise HTTPException(404, "preview tidak ada")
    return FileResponse(p, media_type="video/mp4", headers={"Cache-Control": "no-store"})


class SessionGamingCropIn(BaseModel):
    gaming_crop: dict
    gaming_split: GamingSplit | None = None
    set_format: bool = True


@app.put("/sessions/{sid}/gaming-crop")
def apply_session_gaming_crop(sid: str, body: SessionGamingCropIn):
    if not db.one("SELECT id FROM sessions WHERE id=?", (sid,)):
        raise HTTPException(404, "sesi tidak ada")
    gc_json = _clean_gaming_crop(body.gaming_crop)
    fields = {"gaming_crop": gc_json}
    if body.gaming_split is not None:
        fields["gaming_split"] = max(0.25, min(0.60, float(body.gaming_split)))
    if body.set_format:
        fields["format"] = "gaming916"
    clips = db.all_("SELECT id FROM clips WHERE session_id=?", (sid,))
    for c in clips:
        db.update("clips", c["id"], fields)
    return {"ok": True, "updated": len(clips)}


@app.post("/clips/{cid}/render")
def render_clip(cid: str):
    c = db.one("SELECT session_id FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "klip tidak ada")
    try:
        pipeline.render_again(c["session_id"], [cid])
    except pipeline.SessionBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@app.get("/clips/{cid}/render-status")
def clip_render_status(cid: str):
    """Status render klip + progres sesi terakhir untuk overlay Hasil Gabungan."""
    c = db.one("SELECT id, status, session_id, rank, output_path, updated_at, error "
               "FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "klip tidak ada")
    prog = pipeline.last_progress(c["session_id"]) or {}
    return {
        "status": c["status"],
        "percent": prog.get("pct", 0),
        "stage": prog.get("stage") or "",
        "detail": prog.get("detail") or "",
        "output_path": c["output_path"],
        "updated_at": c["updated_at"],
        "error": c["error"],
    }


@app.get("/clips/{cid}/words")
def clip_words(cid: str, start_s: float | None = None, end_s: float | None = None, segments: str | None = None,
               hook_clip_on: bool | None = None, peak_s: float | None = None):
    """Kata-kata di rentang klip atau daftar segmen kompilasi, waktu relatif ke timeline klip."""
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "klip tidak ada")
    s = db.one("SELECT width, height, duration_s, heatmap FROM sessions WHERE id=?", (c["session_id"],))
    max_dur = float(s["duration_s"]) if s and s.get("duration_s") else None
    tr = db.one("SELECT words FROM transcripts WHERE session_id=?", (c["session_id"],))
    ct = db.one("SELECT path FROM crop_tracks WHERE clip_id=?", (cid,))
    fc = json.loads(ct["path"]).get("facecam") if ct else None
    words = json.loads(tr["words"]) if tr else []
    ov = json.loads(c["caption_overrides"] or "{}")

    from render import clip_segments

    draft = dict(c)
    if start_s is not None:
        draft["start_s"] = max(0.0, start_s)
    if end_s is not None:
        draft["end_s"] = min(end_s, max_dur) if max_dur else end_s
    if segments is not None:
        try:
            draft["segments"] = _clean_segments(json.loads(segments), max_dur=max_dur)
        except ValueError as exc:
            raise HTTPException(400, "Segmen tidak valid") from exc
    if hook_clip_on is not None:
        draft["hook_clip_on"] = hook_clip_on
    if peak_s is not None:
        draft["peak_s"] = peak_s

    timeline, out = [], []
    offset = 0.0
    for si, (ss, se) in enumerate(clip_segments(draft, max_dur)):
        timeline.append({"s": ss, "e": se, "offset": round(offset, 3)})
        for i, w in enumerate(words):
            if w["e"] <= ss or w["s"] >= se:
                continue
            ws, we = max(w["s"], ss), min(w["e"], se)
            out.append({
                "i": i, "orig": w["t"], "t": ov.get(str(i), w["t"]),
                "s": round(offset + ws - ss, 3), "e": round(offset + we - ss, 3),
                "src_s": round(ws, 3), "seg": si,
            })
        offset += se - ss
    try:
        heatmap = json.loads(s["heatmap"] or "[]") if s and s.get("heatmap") else []
    except Exception:
        heatmap = []
    return {
        "clip": c, "words": out, "timeline": timeline,
        "style": styles.get(c["caption_style_id"]),
        "source": {
            "width": s["width"] if s else 1920,
            "height": s["height"] if s else 1080,
            "duration_s": s["duration_s"] if s else c["end_s"],
        },
        "facecam": fc,
        "heatmap": heatmap,
    }


class TitleIn(BaseModel):
    hint: str | None = None


@app.post("/clips/{cid}/regenerate-title")
def regenerate_title(cid: str, body: TitleIn):
    from detect import regenerate_titles
    from proc import Job
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "klip tidak ada")
    s = db.one("SELECT provider, model FROM sessions WHERE id=?", (c["session_id"],))
    st = db.get_settings()
    provider = st["provider"] or s["provider"]
    model = st["model"] or s["model"]
    text = " ".join(w["t"] for w in clip_words(cid)["words"])
    try:
        titles = regenerate_titles(text, c["hook_title"], provider, model, keys.get(provider), Job(),
                                   body.hint, examples=(st.get("title_examples") or ""))
    except RuntimeError as e:
        raise HTTPException(400, str(e)) from None
    return {"titles": titles}


class TranslateIn(BaseModel):
    target_lang: str
    translate_title: bool = True
    start_s: float | None = None
    end_s: float | None = None
    segments: list[dict] | None = None


@app.post("/clips/{cid}/translate")
def translate_clip(cid: str, body: TranslateIn):
    from proc import Job
    from render import clip_segments
    from translate import TARGET_LANGUAGES, translate_clip_words

    lang = (body.target_lang or "").strip().lower()
    if lang not in TARGET_LANGUAGES:
        raise HTTPException(400, "Bahasa terjemahan tidak dikenal")
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "klip tidak ada")
    s = db.one("SELECT provider, model, duration_s FROM sessions WHERE id=?", (c["session_id"],))
    tr = db.one("SELECT words FROM transcripts WHERE session_id=?", (c["session_id"],))
    if not tr:
        raise HTTPException(400, "Transkrip sesi ini tidak ditemukan")
    words = json.loads(tr["words"] or "[]")
    max_dur = float(s["duration_s"]) if s and s.get("duration_s") else None

    if body.segments is not None:
        cleaned = _clean_segments(body.segments, max_dur=max_dur)
        segs = [(x["s"], x["e"]) for x in cleaned]
    elif body.start_s is not None and body.end_s is not None:
        cs = max(0.0, float(body.start_s))
        ce = max(cs + 0.5, float(body.end_s))
        if max_dur and max_dur > 0:
            ce = min(ce, max_dur)
        segs = [(cs, ce)]
    else:
        segs = clip_segments(c, max_dur)

    if not segs:
        raise HTTPException(400, "Rentang klip tidak valid untuk diterjemahkan")

    st = db.get_settings()
    provider = st["provider"] or s["provider"]
    model = st["model"] or s["model"]
    try:
        res = translate_clip_words(
            words, segs, lang, provider, model, keys.get(provider), Job(),
            hook_title=c["hook_title"] if body.translate_title else None,
        )
    except RuntimeError as e:
        raise HTTPException(400, str(e)) from None
    if res.get("overrides"):
        db.update("clips", cid, {"sub_lang": lang})
    return res


# ---------- Template Universal 9:16 (E:\Template Universal) ----------

_TPL_MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
              ".webp": "image/webp", ".gif": "image/gif"}


@app.get("/templates/universal")
def universal_list():
    return {"templates": brand.universal_list()}


@app.get("/templates/universal/{name}/file")
def universal_file(name: str):
    p = brand.universal_path(name)
    if not p:
        raise HTTPException(404, "template tidak ada")
    return FileResponse(p, media_type=_TPL_MEDIA.get(p.suffix.lower(), "image/png"))


class UniversalTemplateIn(BaseModel):
    path: str
    name: str = ""


@app.post("/templates/universal")
def universal_add(body: UniversalTemplateIn):
    src = Path(body.path)
    _assert_web_upload_path(src)
    try:
        row = brand.universal_add(src, body.name)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from None
    _cleanup_web_upload(src)
    return {"template": row}


@app.delete("/templates/universal/{name}")
def universal_delete(name: str):
    if not brand.universal_delete(name):
        raise HTTPException(404, "template tidak ada")
    return {"ok": True}


# ---------- editor layout visual (browser eksternal) ----------

@app.get("/layout-editor")
def layout_editor_page():
    return FileResponse(Path(__file__).parent / "layout_editor.html",
                        media_type="text/html; charset=utf-8")


def _layout_tpl(name: str) -> str:
    p = brand.universal_path(name)
    if not p:
        raise HTTPException(404, "template tidak ada")
    return p.name


@app.get("/api/layouts/{name}")
def layout_get(name: str):
    tpl = _layout_tpl(name)
    return {"template": tpl, "defaults": layouts.DEFAULTS,
            "elements": layouts.get(tpl)}


@app.post("/api/layouts/{name}")
async def layout_save(name: str, request: Request):
    tpl = _layout_tpl(name)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "body JSON tidak valid") from None
    elements = (body or {}).get("elements") if isinstance(body, dict) else None
    return {"template": tpl, "elements": layouts.save(tpl, elements or {})}


# ---------- aksi per-video tanpa render (download / transkrip / momen) ----------

_TOOL_KINDS = {"download", "transcribe", "moments", "full"}


class ToolIn(BaseModel):
    url: Annotated[str, Field(min_length=4, max_length=2000)]
    language: Annotated[str | None, Field(max_length=10)] = None
    clip_count: Annotated[int, Field(ge=1, le=20)] = 5
    clip_duration: Literal["30", "60", "90", "30-60", "60-90"] = "30-60"
    prompt: Annotated[str | None, Field(max_length=300)] = None


@app.post("/api/tools/{kind}")
def tool_start(kind: str, body: ToolIn):
    if kind not in _TOOL_KINDS:
        raise HTTPException(404, "aksi tidak dikenal")
    url = body.url.strip()
    if not url.startswith(("http://", "https://")):
        raise HTTPException(400, "URL tidak valid")
    jid = tools.run(kind, url, body.model_dump(exclude={"url"}))
    return {"job": jid}


@app.get("/api/tools")
def tool_list():
    return {"jobs": tools.list_jobs()}


@app.get("/api/tools/{jid}")
def tool_status(jid: str):
    st = tools.get(jid)
    if not st:
        raise HTTPException(404, "job tidak ada atau sudah dibersihkan")
    return st


@app.post("/api/tools/{jid}/cancel")
def tool_cancel(jid: str):
    return {"ok": tools.cancel(jid)}


# ---------- Template Frame 9:16: background template & preset branding ----------

def _brand_tpl_out(row):
    return {**row, "url": f"/brand/templates/{row['id']}/file"}


def _brand_preset_out(row):
    return {**row}


class BrandTemplateIn(BaseModel):
    path: str
    name: str = ""


class BrandPresetIn(BaseModel):
    name: str = ""
    channel_name: str = ""
    source_text: str = ""


@app.get("/brand/templates")
def brand_templates():
    return {"templates": [_brand_tpl_out(r) for r in brand.list_templates()]}


@app.post("/brand/templates")
def brand_template_add(body: BrandTemplateIn):
    src = Path(body.path)
    _assert_web_upload_path(src)
    try:
        row = brand.add_template(src, body.name)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from None
    _cleanup_web_upload(src)
    return {"template": _brand_tpl_out(row)}


_TPL_MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
              ".webp": "image/webp", ".gif": "image/gif"}


@app.get("/brand/templates/{tid}/file")
def brand_template_file(tid: str):
    p = brand.template_path(tid)
    if not p:
        raise HTTPException(404, "template tidak ada")
    return FileResponse(p, media_type=_TPL_MEDIA.get(p.suffix.lower(), "image/png"))


@app.delete("/brand/templates/{tid}")
def brand_template_del(tid: str):
    if not brand.delete_template(tid):
        raise HTTPException(404, "template tidak ada")
    return {"ok": True}


@app.get("/brand/presets")
def brand_presets():
    return {"presets": [_brand_preset_out(r) for r in brand.list_presets()]}


@app.post("/brand/presets")
def brand_preset_add(body: BrandPresetIn):
    try:
        row = brand.save_preset(None, body.name, body.channel_name, body.source_text)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from None
    return {"preset": _brand_preset_out(row)}


@app.put("/brand/presets/{pid}")
def brand_preset_update(pid: str, body: BrandPresetIn):
    try:
        row = brand.save_preset(pid, body.name, body.channel_name, body.source_text)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from None
    return {"preset": _brand_preset_out(row)}


@app.delete("/brand/presets/{pid}")
def brand_preset_del(pid: str):
    if not brand.delete_preset(pid):
        raise HTTPException(404, "preset tidak ada")
    return {"ok": True}


def _cleanup_web_upload(src: Path):
    """Mode web: hapus salinan upload sementara setelah aset dipindah ke folder assets."""
    if not config.WEB:
        return
    try:
        directory = src.resolve().parent
        uploads = (config.DATA / "uploads").resolve()
        if uploads in directory.parents and directory.name.startswith("upload-"):
            import shutil
            shutil.rmtree(directory, ignore_errors=True)
    except OSError:
        pass


# ---------- preset caption & font ----------

class StyleIn(BaseModel):
    name: str
    font_family: str
    font_size: int
    color: str
    highlight_color: str
    outline_color: str = "#000000"
    outline_px: int = 6
    bold: int = 0
    uppercase: int = 1
    box: int = 0
    words_per_line: int = 3
    position_y: float = 0.70
    template: str = ""
    letter_spacing: int = 0
    strip_punct: int = 0
    emphasis_words: str = ""
    emphasis_color: str = "#FFD54F"
    glow_color: str = ""
    glow_px: int = 0
    allow_box: int = 0
    chunk_mode: str = "auto"


CHUNK_MODES = {"", "auto", "word", "chunk", "sentence"}


def _check_style(b: StyleIn):
    import re
    if b.template not in styles.TEMPLATES:
        raise HTTPException(400, "template tidak dikenal")
    if b.chunk_mode not in CHUNK_MODES:
        raise HTTPException(400, "chunk_mode tidak dikenal")
    if not styles.font_family_known(b.font_family):
        raise HTTPException(400, "font tidak tersedia")
    for col in (b.color, b.highlight_color, b.outline_color, b.emphasis_color):
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", col):
            raise HTTPException(400, f"warna tidak valid: {col}")
    if not (20 <= b.font_size <= 200 and 0 <= b.outline_px <= 40 and 1 <= b.words_per_line <= 4
            and 0.05 <= b.position_y <= 0.95 and b.name.strip()):
        raise HTTPException(400, "nilai gaya di luar batas")
    if not (0 <= b.letter_spacing <= 60 and b.strip_punct in (0, 1)
            and len(b.emphasis_words) <= 500):
        raise HTTPException(400, "nilai gaya di luar batas")


@app.get("/caption-styles")
def list_styles():
    return {"styles": styles.all_(), "fonts": styles.all_font_families(),
            "font_files": styles.font_file_map(), "default": db.get_settings()["caption_style_id"]}


@app.post("/caption-styles")
def create_style(b: StyleIn):
    _check_style(b)
    if db.one("SELECT id FROM caption_styles WHERE name=?", (b.name.strip(),)):
        raise HTTPException(400, "Nama preset sudah dipakai")
    sid = db.new_id()
    d = b.model_dump()
    d["name"] = d["name"].strip()
    cols = ["id", *d.keys(), "builtin", "created_at", "updated_at"]
    db.exec_(f"INSERT INTO caption_styles({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
             (sid, *d.values(), 0, db.now(), db.now()))
    return styles.get(sid)


@app.put("/caption-styles/{sid}")
def update_style(sid: str, b: StyleIn):
    s = db.one("SELECT builtin FROM caption_styles WHERE id=?", (sid,))
    if not s:
        raise HTTPException(404, "preset tidak ada")
    _check_style(b)
    d = b.model_dump()
    d["name"] = d["name"].strip()
    sets = ", ".join(f"{k}=?" for k in d)
    db.exec_(f"UPDATE caption_styles SET {sets}, updated_at=? WHERE id=?",
             (*d.values(), db.now(), sid))
    return styles.get(sid)


@app.delete("/caption-styles/{sid}")
def delete_style(sid: str):
    s = db.one("SELECT builtin FROM caption_styles WHERE id=?", (sid,))
    if not s:
        raise HTTPException(404, "preset tidak ada")
    if s["builtin"]:
        raise HTTPException(400, "Preset bawaan tidak bisa dihapus")
    db.exec_("DELETE FROM caption_styles WHERE id=?", (sid,))
    return {"ok": True}


# ---------- Font kustom (custom_fonts/) ----------

class FontsIn(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=50)


@app.get("/fonts/custom")
def custom_fonts_list():
    return {"fonts": styles.custom_fonts()}


@app.post("/fonts/custom")
def custom_fonts_add(body: FontsIn):
    imported, errors = [], []
    for raw in body.paths:
        src = Path(str(raw).strip())
        _assert_web_upload_path(src)
        try:
            imported.append(styles.import_font(src))
        except (ValueError, OSError) as e:
            errors.append(f"{src.name}: {e}")
        else:
            _cleanup_web_upload(src)
    if not imported and errors:
        raise HTTPException(400, "; ".join(errors))
    return {"fonts": styles.custom_fonts(), "imported": imported, "errors": errors}


def _custom_font_path(fpath: str):
    """Resolve path font custom (boleh bersubfolder) dengan guard traversal."""
    rel = Path(fpath)
    if rel.is_absolute() or ".." in rel.parts or rel.suffix.lower() not in styles.FONT_EXT:
        raise HTTPException(400, "nama font tidak valid")
    target = (config.CUSTOM_FONTS / rel).resolve()
    root = config.CUSTOM_FONTS.resolve()
    if root not in target.parents or not target.is_file():
        raise HTTPException(404, "font tidak ada")
    return target


@app.delete("/fonts/custom/{fpath:path}")
def custom_fonts_del(fpath: str):
    target = _custom_font_path(fpath)
    target.unlink()
    return {"ok": True, "fonts": styles.custom_fonts()}


@app.get("/fonts/custom/{fpath:path}")
def custom_fonts_file(fpath: str):
    target = _custom_font_path(fpath)
    return FileResponse(target, media_type="font/otf" if fpath.lower().endswith(".otf") else "font/ttf")


@app.get("/img-file")
def img_file(path: str):
    """Sajikan file gambar lokal (logo kreator dsb.) untuk pratinjau — hanya ekstensi gambar."""
    p = Path(path.strip())
    if p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp") or not p.is_file():
        raise HTTPException(404, "gambar tidak ada")
    return FileResponse(p)


@app.get("/fonts/{name}")
def font_file(name: str):
    if name not in styles.FONT_FILES.values():
        raise HTTPException(404, "font tidak ada")
    return FileResponse(config.FONTS / name, media_type="font/ttf")


@app.get("/api/capcut/styles")
def capcut_styles():
    """Katalog template teks CapCut yang sudah diimpor (auto-scan saat pertama)."""
    if not capcut.STYLE_DIR.is_dir() or not any(capcut.STYLE_DIR.iterdir()):
        capcut.scan_and_import()
    return {"styles": capcut.list_styles()}


@app.get("/api/capcut/cover/{sid}")
def capcut_cover(sid: str):
    p = (capcut.STYLE_DIR / sid / "cover.png").resolve()
    if capcut.STYLE_DIR.resolve() not in p.parents or not p.is_file():
        raise HTTPException(404, "cover tidak ada")
    return FileResponse(p, media_type="image/png")


@app.post("/api/capcut/import")
def capcut_import():
    """Pindai ulang cache CapCut PC (font & gaya teks terbaru)."""
    return capcut.scan_and_import()


@app.get("/sessions/{sid}/source")
def session_source(sid: str):
    s = db.one("SELECT source_path FROM sessions WHERE id=?", (sid,))
    if not s or not s["source_path"] or not Path(s["source_path"]).exists():
        raise HTTPException(404, "video sumber tidak ada")
    return FileResponse(s["source_path"])


def _clip_file(cid, field):
    c = db.one(f"SELECT {field} FROM clips WHERE id=?", (cid,))
    if not c or not c[field] or not Path(c[field]).exists():
        raise HTTPException(404, "file tidak ada")
    return c[field]


@app.get("/clips/{cid}/video")
def clip_video(cid: str):
    return FileResponse(_clip_file(cid, "output_path"), media_type="video/mp4")


@app.get("/api/video-file")
def video_file(path: str):
    """Streaming file video lokal (mendukung HTTP Range 206) untuk pemutar Edit."""
    p = Path(path).expanduser()
    if not p.is_file() or p.suffix.lower() != ".mp4":
        raise HTTPException(404, "file video tidak ada")
    return FileResponse(str(p), media_type="video/mp4")


_YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|/shorts/|/embed/|/live/|/watch\?v=)([A-Za-z0-9_-]{11})")
_YT_PREVIEW_DIR = config.DATA / "yt_preview"


@app.get("/yt-preview")
def yt_preview(url: str):
    """Unduh preview ringan (<=360p mp4) untuk Potong Manual bila embed
    YouTube diblokir. Hasil di-cache per video ID."""
    m = _YT_ID_RE.search(url or "")
    if not m:
        raise HTTPException(400, "link YouTube tidak valid")
    vid = m.group(1)
    _YT_PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    out = _YT_PREVIEW_DIR / f"{vid}.mp4"
    if not (out.is_file() and out.stat().st_size > 100_000):
        import yt_dlp
        opts = {
            "format": "bv*[height<=360]+ba[ext=m4a]/b[height<=360]/b",
            "merge_output_format": "mp4",
            "outtmpl": str(_YT_PREVIEW_DIR / f"{vid}.%(ext)s"),
            "ffmpeg_location": str(config.BIN),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "socket_timeout": 45,
            "retries": 10,
            "fragment_retries": 10,
            "concurrent_fragment_downloads": 4,
            "continuedl": True,
        }
        # Pakai mode cookies yang sama dengan download utama — tanpa cookies
        # YouTube sering menjawab 403 (bot check) untuk preview juga.
        st = db.get_settings()
        cmode = st.get("cookies_mode") or "off"
        cbrowser = st.get("cookies_browser") or "firefox"
        if cmode == "file" and COOKIES_FILE.is_file():
            opts["cookiefile"] = str(COOKIES_FILE)
        elif cmode == "browser":
            opts["cookiesfrombrowser"] = (cbrowser,)
        elif COOKIES_FILE.is_file():
            opts["cookiefile"] = str(COOKIES_FILE)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([f"https://www.youtube.com/watch?v={vid}"])
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"Gagal mengunduh preview: {e}") from None
        if not out.is_file():
            cands = [p for p in _YT_PREVIEW_DIR.glob(f"{vid}.*") if p.is_file()]
            if not cands:
                raise HTTPException(502, "preview tidak ditemukan setelah unduh")
            src = max(cands, key=lambda p: p.stat().st_size)
            if src != out:
                if out.exists():
                    out.unlink()
                src.replace(out)
    return {"url": f"/yt-preview-file/{vid}"}


@app.get("/yt-preview-file/{vid}")
def yt_preview_file(vid: str):
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or ""):
        raise HTTPException(400, "id tidak valid")
    p = _YT_PREVIEW_DIR / f"{vid}.mp4"
    if not p.is_file():
        raise HTTPException(404, "preview tidak ada")
    return FileResponse(str(p), media_type="video/mp4")


@app.get("/clips/{cid}/thumb")
def clip_thumb(cid: str):
    return FileResponse(_clip_file(cid, "thumb_path"), media_type="image/jpeg")


def _clip_res_dir(cid: str):
    row = db.one("SELECT output_path FROM clips WHERE id=?", (cid,))
    if not row or not row["output_path"]:
        return None
    return Path(row["output_path"]).parent


@app.get("/clips/{cid}/thumb-alts")
def clip_thumb_alts(cid: str):
    """Daftar varian thumbnail otomatis (best + alternatif) untuk halaman Edit."""
    res = _clip_res_dir(cid)
    if not res:
        return {"best": None, "alts": []}
    best = res / f"auto_best_{cid}.jpg"
    alts = sorted(res.glob(f"auto_thumb_{cid}_*.jpg"))
    files = [p for p in alts if p.is_file()]
    return {"best": str(best) if best.is_file() else None,
            "alts": [str(p) for p in files]}


@app.post("/clips/{cid}/auto-thumbnail")
def clip_auto_thumbnail(cid: str):
    """Buat ulang thumbnail otomatis (3 varian) dari video sumber klip."""
    row = db.one("SELECT c.*, s.source_path, s.duration_s, s.output_dir "
                 "FROM clips c JOIN sessions s ON s.id=c.session_id WHERE c.id=?", (cid,))
    if not row:
        raise HTTPException(404, "klip tidak ada")
    src = Path(row["source_path"] or "")
    if not src.is_file():
        src = Path(row.get("output_path") or "")
    if not src.is_file():
        raise HTTPException(404, "Video sumber sudah tidak tersedia")
    res = _clip_res_dir(cid)
    if res is None:
        raise HTTPException(404, "folder hasil tidak ada")
    try:
        import thumbgen
        r = thumbgen.auto_thumbnail(row, src, res, row.get("duration_s"))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"gagal membuat thumbnail: {e}") from None
    if not r:
        raise HTTPException(422, "tidak ada frame kandidat (mungkin video tanpa wajah/gambar)")
    return {"best": str(r["best"]), "alts": [str(p) for p in r["alts"]]}


@app.get("/clips/{cid}/thumb-frame")
def clip_thumb_frame(cid: str, at: float = 0.0, contrast: float = 1.1, sharp: float = 1.0,
                     crop: str | None = None, enhance: int = 0):
    """Satu frame JPEG 1280px dari video sumber pada posisi klip (untuk editor thumbnail).

    at = detik relatif ke timeline klip (sudah termasuk urutan segmen kompilasi).
    contrast 0.5-2.0, sharp 0-3 (jumlah unsharp FFmpeg).
    """
    row = db.one("SELECT c.*, s.source_path, s.duration_s FROM clips c "
                 "JOIN sessions s ON s.id=c.session_id WHERE c.id=?", (cid,))
    if not row:
        raise HTTPException(404, "klip tidak ada")
    src = Path(row["source_path"] or "")
    if not src.is_file():
        # sesi hasil scan folder: source_path adalah direktori — pakai file klip itu sendiri
        src = Path(row.get("output_path") or "")
    if not src.is_file():
        raise HTTPException(404, "Video sumber sudah tidak tersedia")
    from render import clip_segments
    segs = clip_segments(row, row["duration_s"] or (row.get("end_s", 0) - row.get("start_s", 0)) or None)
    if not segs:
        raise HTTPException(422, "Klip tidak punya segmen valid")
    acc, src_t = 0.0, segs[0][0]
    tt = max(0.0, min(at, sum(max(0.0, e - s) for s, e in segs) - 0.01))
    for ss, se in segs:
        d = max(0.0, se - ss)
        if tt <= acc + d or (ss, se) == segs[-1]:
            src_t = ss + max(0.0, min(tt - acc, d))
            break
        acc += d
    contrast = max(0.5, min(2.0, float(contrast)))
    sharp = max(0.0, min(3.0, float(sharp)))
    vf = ""
    if crop:
        try:
            parts = [float(x) for x in crop.split(",")]
            if len(parts) == 4:
                cx0, cy0, cw, ch = parts
                if 0 <= cx0 <= 1 and 0 <= cy0 <= 1 and 0.02 <= cw <= 1 and 0.02 <= ch <= 1:
                    vf += (f"crop=iw*{cw:.4f}:ih*{ch:.4f}:iw*{max(0.0, min(cx0, 1 - cw)):.4f}:"
                           f"ih*{max(0.0, min(cy0, 1 - ch)):.4f},")
        except (ValueError, TypeError):
            pass
    vf += "scale=1280:-2:flags=lanczos"
    if enhance:
        vf += (",eq=contrast=1.24:brightness=0.02:saturation=1.2:gamma=1.05,"
               "unsharp=5:5:1.1:5:5:0.4,colorbalance=rs=0.03:gs=0.01:bs=-0.03")
    else:
        vf += f",eq=contrast={contrast:.2f}:saturation=1.08:brightness=0.01"
        if sharp > 0.01:
            vf += f",unsharp=5:5:{sharp:.2f}:5:5:0.0"
    p = subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", f"{src_t:.3f}", "-i", str(src),
         "-frames:v", "1", "-vf", vf, "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "3", "-"],
        capture_output=True, timeout=60, creationflags=NO_WINDOW,
    )
    if p.returncode != 0 or not p.stdout:
        err = p.stderr.decode("utf-8", "replace")[-200:] if p.stderr else "frame kosong"
        raise HTTPException(422, f"Gagal mengambil frame: {err}")
    return Response(p.stdout, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


def _yunet_faces(jpeg: bytes):
    """Semua deteksi wajah YuNet: [{crop, score, area}] diurut dari paling jelas/besar."""
    try:
        import cv2
        import numpy as np
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return []
        H, W = img.shape[:2]
        det = cv2.FaceDetectorYN.create(str(YUNET), "", (W, H), 0.6, 0.3, 5000)
        _, faces = det.detect(img)
        if faces is None:
            return []
        out = []
        for f in faces:
            try:
                x, y, w, h = (float(v) for v in f[:4])
            except Exception:  # noqa: BLE001
                continue
            if w <= 0 or h <= 0:
                continue
            area = (w * h) / max(1.0, W * H)
            if area < 0.008:  # wajah terlalu kecil -> tidak jelas/besar
                continue
            score = float(f[14]) if len(f) > 14 else 0.6
            cx, cy = (x + w / 2) / W, (y + h / 2) / H
            nw, nh = w / W, h / H
            bw = min(0.92, nw * 3.0)
            bh = min(0.96, nh * 4.2)
            bx = min(max(0.0, cx - bw / 2), max(0.0, 1.0 - bw))
            by = min(max(0.0, cy - bh * 0.60), max(0.0, 1.0 - bh))
            # q: gabungan skor keyakinan + ukuran relatif frame
            q = score * min(1.0, area / 0.05)
            out.append({"crop": [round(bx, 4), round(by, 4), round(bw, 4), round(bh, 4)],
                        "score": round(score, 3), "area": round(area, 4), "q": round(q, 4)})
        out.sort(key=lambda d: d["q"], reverse=True)
        return out
    except Exception:  # noqa: BLE001
        return []


def _yunet_crop(jpeg: bytes):
    """Crop wajah terbaik dari frame JPEG via YuNet; None bila cv2/model tak tersedia."""
    fs = _yunet_faces(jpeg)
    return fs[0]["crop"] if fs else None


def _sample_faces_fallback(row: dict):
    """Ambil frame FFmpeg di beberapa titik klip + deteksi wajah YuNet (fallback tanpa crop_tracks)."""
    src = Path(row.get("source_path") or "")
    if not src.is_file():
        # sesi hasil scan folder: source_path direktori — sampling langsung dari file klip
        src = Path(row.get("output_path") or "")
    if not src.is_file():
        return []
    from render import clip_segments
    segs = clip_segments(row, row.get("duration_s") or (row.get("end_s", 0) - row.get("start_s", 0)) or None)
    if not segs:
        return []
    total = sum(max(0.0, e - s) for s, e in segs)
    if total <= 0:
        return []
    out = []
    # Petakan tiap posisi clip ke waktu sumber lebih dulu, lalu ekstrak frame
    # secara paralel — 14x ffmpeg sequential dulu sangat lambat pada file besar.
    times = []
    for i in range(14):
        at = total * (0.05 + i * (0.9 / 13))
        acc, src_t = 0.0, segs[0][0]
        for ss, se in segs:
            d = max(0.0, se - ss)
            if at <= acc + d or (ss, se) == segs[-1]:
                src_t = ss + max(0.0, min(at - acc, d))
                break
            acc += d
        times.append((at, src_t))

    def _grab(item):
        at, src_t = item
        try:
            p = subprocess.run(
                [FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", f"{src_t:.3f}",
                 "-i", str(src), "-frames:v", "1", "-vf", "scale=640:-2",
                 "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "4", "-"],
                capture_output=True, timeout=30, creationflags=NO_WINDOW)
        except Exception:  # noqa: BLE001
            return []
        if p.returncode != 0 or not p.stdout:
            return []
        return [{"t": round(at, 2), "crop": d["crop"], "q": d["q"]}
                for d in _yunet_faces(p.stdout)[:3]]

    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=6) as ex:
            for res in ex.map(_grab, times):
                out.extend(res)
    except Exception:  # noqa: BLE001
        for res in map(_grab, times):
            out.extend(res)
    out.sort(key=lambda f: f.get("q", 0), reverse=True)
    return out[:14]


def _face_cache_fp(row: dict) -> str:
    """Fingerprint cache wajah: file video + crop_tracks + segmen klip.
    Dulu memakai updated_at — berubah tiap PATCH (judul/subtitle/dll) sehingga
    cache selalu miss dan wajah di-scan ulang terus. Sekarang hanya berubah
    bila file/frame sumber atau pemotongan klip benar-benar berubah."""
    import hashlib
    parts = ["v4"]
    try:
        from render import clip_segments
        segs = clip_segments(row, row.get("duration_s") or
                             (row.get("end_s", 0) - row.get("start_s", 0)) or None)
        parts.append("seg:" + hashlib.sha1(repr(segs).encode("utf-8")).hexdigest()[:10])
    except Exception:  # noqa: BLE001
        parts.append("seg:?")
    try:
        tr = db.one("SELECT path FROM crop_tracks WHERE clip_id=?", (row.get("id"),))
        tp = (tr or {}).get("path")
        if tp:
            st = Path(tp).stat()
            parts.append(f"trk:{int(st.st_mtime)}:{st.st_size}")
    except Exception:  # noqa: BLE001
        pass
    for k in ("output_path", "source_path"):
        p = row.get(k)
        if not p:
            continue
        try:
            st = Path(p).stat()
            parts.append(f"{k}:{int(st.st_mtime)}:{st.st_size}")
            break
        except OSError:
            continue
    if len(parts) == 1:
        parts.append("upd:" + str(row.get("updated_at") or ""))
    return "|".join(parts)


def _face_cache_path(key: str) -> Path:
    d = config.DATA / "face_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{key}.json"


def _clip_faces(cid: str):
    row = db.one("SELECT c.*, s.source_path, s.duration_s FROM clips c "
                 "JOIN sessions s ON s.id=c.session_id WHERE c.id=?", (cid,))
    if not row:
        return []
    cf = _face_cache_path(cid)
    fp = _face_cache_fp(row)
    try:
        if cf.is_file():
            d = json.loads(cf.read_text(encoding="utf-8"))
            if d.get("fp") == fp and isinstance(d.get("faces"), list):
                return d["faces"]
    except Exception:  # noqa: BLE001
        pass
    faces = []
    track = db.one("SELECT path FROM crop_tracks WHERE clip_id=?", (cid,))
    path = track["path"] if track else None
    if path:
        try:
            ana = json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            ana = {}
        for sh in ana.get("shots") or []:
            try:
                mid = (float(sh["s"]) + float(sh["e"])) / 2
            except Exception:  # noqa: BLE001
                continue
            if not (0 <= mid <= 3600):
                continue
            for tr in (sh.get("tracks") or [])[:2]:
                try:
                    cx, cy, w, h = float(tr["cx"]), float(tr["cy"]), float(tr["w"]), float(tr["h"])
                except Exception:  # noqa: BLE001
                    continue
                if w <= 0 or h <= 0:
                    continue
                bw = min(0.92, w * 3.0)
                bh = min(0.96, h * 4.2)
                bx = min(max(0.0, cx - bw / 2), max(0.0, 1.0 - bw))
                by = min(max(0.0, cy - bh * 0.60), max(0.0, 1.0 - bh))
                faces.append({"t": round(mid, 2),
                              "crop": [round(bx, 4), round(by, 4), round(bw, 4), round(bh, 4)],
                              "q": round(0.75 * min(1.0, (w * h) / 0.05), 4)})
    faces.sort(key=lambda f: f["t"])
    out, last = [], -99.0
    for f in faces:
        # wajah ke-2 pada shot/timestamp yang sama tetap dipertahankan
        if f["t"] - last >= 1.8 or f["t"] == last or not out:
            out.append(f)
            last = f["t"]
        if len(out) >= 14:
            break
    if not out:
        # tanpa crop_tracks: sampling frame + deteksi wajah YuNet langsung
        out = _sample_faces_fallback(row)
    # urut dari wajah paling jelas & paling besar (q dari deteksi/track)
    out.sort(key=lambda f: f.get("q", 0.0), reverse=True)
    try:
        cf.write_text(json.dumps({"fp": fp, "faces": out}, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return out


@app.get("/clips/{cid}/faces")
def clip_faces(cid: str):
    """Kandidat crop wajah untuk thumbnail 9:16 dari analisis crop_tracks."""
    if not db.one("SELECT id FROM clips WHERE id=?", (cid,)):
        raise HTTPException(404, "klip tidak ada")
    return {"faces": _clip_faces(cid)}


_NAME_STOP = {
    "video", "klip", "full", "live", "ep", "episode", "part", "resmi", "baru",
    "terbaru", "viral", "lagu", "dangdut", "sinetron", "film", "barat",
    "indonesia", "cerita", "akhir", "akhirnya", "rahasia", "terungkap",
    "terkungkap", "alasan", "sebenarnya", "begini", "detik", "semua", "panik",
    "bikin", "geger", "nggak", "nyangka", "isinya", "ternyata", "ini", "itu",
    "dan", "yang", "di", "ke", "dari", "untuk", "pada", "dalam", "lewat",
    "dengan", "tanpa", "bisa", "akan", "sedang", "sudah", "belum", "masih",
    "juga", "atau", "tapi", "karena", "kalau", "saat", "ketika", "namun",
    "bahkan", "agar", "supaya", "lagi", "sekali", "tidak", "bukan", "ada",
    "apa", "siapa", "mengapa", "bagaimana", "kapan", "dimana", "kenapa",
    "ya", "ia", "kita", "mereka", "saya", "kamu", "dia", "hati", "hati-hati",
    "shorts", "reels", "tiktok", "youtube", "facebook", "drama", "skandal",
    "kejutan", "adu", "domba", "konfrontasi", "debat", "ngamuk", "skakmat",
    "duel", "panas", "posko", "pendukung", "artis", "tokoh", "wajah",
    "hajatan", "nikahan", " Pernikahan".strip(), "keluarga", "teman",
    "masa", "jumping", "bungge", "bungee", "kocak", "lapor", "nekat",
    "house", "party", "malam", "pagi", "siang", "sore", "terbaru",
    # kata percakapan umum Indonesia — jangan pernah jadi nama
    "iya", "kok", "dulu", "dapet", "dapat", "enggak", "gak", "nggak", "suka",
    "anak", "pernah", "guru", "salah", "jadi", "ilfil", "dihujat", "duet",
    "bareng", "pasukin", "momen", "seru", "kantor", "orang", "dong", "sih",
    "tuh", "kan", "deh", "wah", "aduh", "astaga", "duh", "lho", "lah", "mah",
    "nih", "banget", "parah", "gila", "edan", "anjay", "sumpah", "buset",
    "tamat", "eh", "oh", "ah", "huh", "emang", "emangnya", "kayak", "macam",
    "contoh", "misal", "bilang", "omong", "ngomong", "omongan", "cerita",
    "bahas", "bahasan", "jawab", "nanya", "tanya", "dong", "kok", "si", "ta",
    "pun", "sih", "dong", "tah", "tahu", "tau", "yuk", "yuk", "ayo", "mari",
    "hai", "halo", "hei", "woi", "eh", "loh", "kan", "aja", "aj", "sja",
    "lagi", "udh", "udah", "dah", "sudah", "belom", "blm", "belum", "gimana",
    "gmn", "gimana", "kenapa", "knp", "krn", "karena", "kn", "jg", "jga",
    "ajaib", "keren", "lucu", "sedih", "marah", "senang", "gembira", "takut",
    "khawatir", "cemas", "penasaran", "bingung", "salah", "benar", "betul",
    "salah", "keliru", "keliruan", "keliru", "ngaco", "ngawur", "bego",
    "tolol", "pintar", "bodoh", "rajin", "malas", "suka", "benci", "cinta",
    "sayang", "kecewa", "dendam", "marah", "kesal", "sebal", "jengkel",
    "bete", "males", "capek", "lelah", "ngantuk", "laper", "haus", "mau",
    "mau", "pengen", "ingin", "suka", "hobi", "kerja", "kantor", "sekolah",
    "kuliah", "rumah", "keluarga", "teman", "temen", "pacar", "suami",
    "istri", "anak", "bapak", "ibu", "adik", "kakak", "abang", "mbak",
    "mas", "mbak", "kak", "bang", "pak", "bu", "om", "tante", "dok", "host",
}


_HONORIFIC_RE = re.compile(
    r"\b(bang|kakak?|pak|bu|mas|mba|om|tante|dok|host|abang|tuan|nyonya|"
    r"saudara|sodara|boss|gan|sis)\b[\s,!.:;-]+"
    r"([A-Za-z][A-Za-z'’\-]*(?:[\s,]+[A-Za-z][A-Za-z'’\-]*)?)",
    re.IGNORECASE)


def _clean_person_name(n) -> str:
    """Bersihkan kandidat nama: maks 2 kata, tolak kata percakapan/stopword."""
    n = re.sub(r"\s+", " ", str(n or "")).strip(" .,!?;:")
    toks = [t for t in n.split() if t]
    if not toks:
        return ""
    clean = [t.strip("'’.,!?") for t in toks]
    low = [t.lower() for t in clean]
    if not low or low[0] in _NAME_STOP or n.lower() in _NAME_STOP:
        return ""
    if all(t in _NAME_STOP for t in low):
        return ""
    # buang token stopword di belakang, sisakan maks 2 kata nama
    keep = []
    for t, l in zip(clean, low):
        if l in _NAME_STOP and keep:
            break
        if l not in _NAME_STOP:
            keep.append(t)
        if len(keep) >= 2:
            break
    if not keep:
        return ""
    return " ".join(keep)[:40]


def _extract_honorific_names(text: str, limit: int = 8) -> list:
    """Nama setelah sapaan: 'Bang Hesti', 'Kak Davina', 'Host Rigen', dst."""
    out, seen = [], set()
    if not text:
        return out
    for m in _HONORIFIC_RE.finditer(text):
        cand = m.group(2)
        toks = [t for t in re.split(r"[\s,]+", cand) if t]
        keep = []
        for ti, t in enumerate(toks[:2]):
            tl = t.lower().strip("'’.,!?")
            # kata kedua harus diawali huruf kapital — "Bang Hesti ketemu"
            # bukan nama "Hesti Ketemu"
            if ti > 0 and not t[:1].isupper():
                break
            if len(tl) >= 3 and tl not in _NAME_STOP:
                keep.append(t.capitalize() if t.islower() else t)
        if not keep:
            continue
        name = _valid_artist_name(" ".join(keep))
        if name and name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
        if len(out) >= limit:
            break
    return out


def _extract_person_names(text: str, limit: int = 8) -> list:
    """Ekstrak kandidat nama orang dari teks: nama setelah sapaan (prioritas),
    lalu token kapital non-stopword, pasangan kapital berurutan ('Haji Bolot')."""
    if not text:
        return []
    out, seen = [], set()
    for n in _extract_honorific_names(text, limit) + _extract_cap_names(text, limit * 2):
        c = _clean_person_name(n)
        if c and c.lower() not in seen:
            seen.add(c.lower())
            out.append(c)
        if len(out) >= limit:
            break
    return out


def _extract_cap_names(text: str, limit: int = 16) -> list:
    """Kandidat token kapital mentah (sebelum pembersihan).

    Token yang SELURUHNYA huruf kapital dilewati: judul Indonesia sering
    ditulis CAPS dan menghasilkan kata biasa ('JUMPING', 'NEKAT') yang
    terbaca sebagai nama. Nama asli tetap tertangkap lewat sapaan
    ('Bang Hesti') dan AI."""
    toks = re.findall(r"[A-Z][A-Za-z'’.]{2,}", text or "")
    raw = []
    i = 0
    while i < len(toks) and len(raw) < limit:
        w = toks[i].strip("'’.")
        wl = w.lower()
        if wl in _NAME_STOP or len(wl) < 3 or (w.isupper() and len(wl) > 3):
            i += 1
            continue
        # pasangan kapital berurutan -> nama ganda
        nxt = toks[i + 1].strip("'’.)") if i + 1 < len(toks) else ""
        if (nxt and nxt.lower() not in _NAME_STOP and len(nxt.lower()) >= 3
                and not (nxt.isupper() and len(nxt) > 3)):
            raw.append(f"{w} {toks[i + 1].strip(chr(39) + chr(8217) + '.)')}")
            i += 2
            continue
        raw.append(w)
        i += 1
    return raw


_BAD_NAME_PARTS = {
    "yee", "ih", "eh", "oh", "ah", "uh", "wah", "hmm", "hm", "anu",
    "entah", "yg", "aja", "sih", "dong", "nih", "tuh", "deh", "lah",
    "mah", "kan", "lu", "lo", "elu", "loe", "ajaib", "dong", "sih",
}


def _valid_artist_name(n) -> str:
    """Nama dari AI tetap harus lolos filter: bukan kata seru/percakapan,
    bukan kata benda -nya ('Takutnya', 'Bapaknya'), maks 2 kata."""
    c = _clean_person_name(n)
    if not c:
        return ""
    for t in c.split():
        tl = t.lower().strip("'’.,!?")
        if tl in _NAME_STOP or tl in _BAD_NAME_PARTS or tl.endswith("nya"):
            return ""
    return c


def _artist_names(row: dict, count: int) -> list:
    """Ekstrak nama artis/orang dari judul + transkrip klip via AI (1 panggilan cepat)."""
    if count <= 0:
        return []
    try:
        words = " ".join(w.get("t", "") for w in clip_words(row["id"])["words"])[:1600]
    except Exception:  # noqa: BLE001
        words = ""
    context = " | ".join(x for x in [
        row.get("session_title") or "", row.get("hook_title") or "",
        row.get("reason") or "", words] if x)
    st = db.get_settings()
    provider = st["provider"] or row.get("provider")
    model = st["model"] or row.get("model")
    key = keys.get(provider)
    if not key:
        return []
    try:
        from detect import chat
        from proc import Job
        system = ("Kamu analis konten video pendek. Dari konteks yang diberikan, sebutkan nama "
                  "orang/artis publik yang paling mungkin tampil dalam video ini "
                  "(bisa lebih dari satu). Jawab HANYA JSON: {\"names\": [\"Nama\", ...]} "
                  "maksimal " + str(count) + " nama, urut dari yang paling mungkin. "
                  "Jika tidak ada nama yang jelas, jawab {\"names\":[]}.")
        raw = chat(provider, model, key, system, context, Job(),
                   json_mode=True, timeout_s=20, max_attempts=1)
        data = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
        names = []
        for n in (data.get("names") or [])[:count]:
            n = _valid_artist_name(n)
            if n and n.lower() not in {x.lower() for x in names}:
                names.append(n)
        # lengkapi dengan nama dari sapaan di transkrip (non-AI) —
        # tebakan kata kapital dari judul clickbait tidak dipakai
        if len(names) < count:
            have = {x.lower() for x in names}
            for n in _extract_honorific_names(words or context, limit=count * 2):
                n = _valid_artist_name(n)
                if not n or n.lower() in have:
                    continue
                names.append(n)
                have.add(n.lower())
                if len(names) >= count:
                    break
        return names[:count]
    except Exception:  # noqa: BLE001
        # AI gagal -> tetap ekstrak nama dari sapaan transkrip
        return _extract_honorific_names(words or context, limit=count)


def _role_labels(row: dict, count: int) -> list:
    """Label peran kontekstual bila tak ada nama orang sama sekali (Host/Tamu/dll)."""
    if count <= 0:
        return []
    ctx = " ".join(x for x in [
        row.get("session_title") or "", row.get("hook_title") or "",
        row.get("reason") or ""] if x).lower()
    try:
        ctx += " " + " ".join(w.get("t", "") for w in clip_words(row["id"])["words"])[:2000].lower()
    except Exception:  # noqa: BLE001
        pass
    if any(k in ctx for k in ["podcast", "wawancara", "interview", "talkshow", "talk show", "bedah"]):
        base = ["Host", "Tamu", "Narasumber"]
    elif any(k in ctx for k in ["sepak", "bola", "badminton", "bulutangkis", "motogp", "liga", "olahraga", "wasit"]):
        base = ["Pemain", "Wasit", "Pelatih", "Manajer"]
    elif any(k in ctx for k in ["sinetron", "drama", "komedi", "sitkom", "pemeran"]):
        base = ["Pemeran", "Karakter", "Figur"]
    elif any(k in ctx for k in ["gaming", "gamer", "streamer", "ranked", "main game"]):
        base = ["Pemain", "Host", "Narasumber"]
    else:
        base = ["Pembawa Acara", "Figur", "Narator"]
    return [base[i % len(base)] + (f" {i // len(base) + 1}" if i >= len(base) else "")
            for i in range(count)]


def _artist_mentions(row: dict, count: int) -> list:
    """Nama tokoh + timestamp penyebutan pertama di transkrip (waktu relatif klip)."""
    names = _artist_names(row, count)
    try:
        cw = clip_words(row["id"])["words"]
    except Exception:  # noqa: BLE001
        cw = []
    out = []
    for n in names[:count]:
        first = (n.split()[0] if n else "").lower()
        t = None
        if first:
            for w in cw:
                if first in (w.get("t") or "").lower():
                    t = w.get("s")
                    break
        out.append({"name": n, "t": t})
    # pad dengan nama kosong -> UI menampilkan "Wajah N" (bukan nama karangan)
    while len(out) < count:
        out.append({"name": "", "t": None})
    return out[:count]


def _crop_center(crop):
    try:
        return ((crop[0] + crop[2] / 2), (crop[1] + crop[3] / 2))
    except Exception:  # noqa: BLE001
        return (0.5, 0.5)


def _cluster_faces(faces: list, gap: float = 1.6) -> list:
    """Cluster wajah yang berdekatan waktu DAN posisinya mirip — dua artis
    berbeda yang tampil bergantian tidak lagi melebur jadi satu."""
    clusters = []
    for f in sorted(faces, key=lambda x: x["t"]):
        placed = False
        if clusters:
            cl = clusters[-1]
            ref = cl[-1]
            if f["t"] - ref["t"] <= gap:
                ax, ay = _crop_center(ref.get("crop"))
                bx, by = _crop_center(f.get("crop"))
                if ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5 < 0.18:
                    cl.append(f)
                    placed = True
        if not placed:
            clusters.append([f])
    # perwakilan = anggota berkualitas tertinggi, bukan yang di tengah
    return [max(cl, key=lambda x: x.get("q", 0.0)) for cl in clusters] or list(faces)


def _saved_artist_names(session_id: str) -> list:
    """Nama artis yang diketik manual pengguna, dari state edit tersimpan
    (_EDIT_JSON). Hanya dipakai bila state tersebut milik sesi yang sama."""
    try:
        if not session_id or not _EDIT_JSON.is_file():
            return []
        d = json.loads(_EDIT_JSON.read_text(encoding="utf-8"))
        if not isinstance(d, dict) or d.get("sid") != session_id:
            return []
        out = []
        for f in d.get("faces") or []:
            n = str(f.get("name") or "").strip()[:60]
            if n:
                out.append({"t": f.get("t"), "name": n})
        return out
    except Exception:  # noqa: BLE001
        return []


def _match_saved_name(face: dict, saved: list) -> str:
    """Nama manual terdekat berdasarkan timestamp wajah (toleransi 1.5 dtk)."""
    t = face.get("t")
    if t is None or not saved:
        return ""
    try:
        t = float(t)
    except (TypeError, ValueError):
        return ""
    best, bd = "", 1.5
    for s in saved:
        st = s.get("t")
        if st is None:
            continue
        try:
            d = abs(float(st) - t)
        except (TypeError, ValueError):
            continue
        if d < bd:
            bd, best = d, s["name"]
    return best


@app.get("/clips/{cid}/artists")
def clip_artists(cid: str):
    """Wajah artis terdeteksi untuk klip. Nama tidak ditebak otomatis —
    hanya nama yang sudah diketik manual pengguna (dari state edit)."""
    row = db.one("SELECT c.*, s.title AS session_title, s.provider, s.model "
                 "FROM clips c JOIN sessions s ON s.id=c.session_id WHERE c.id=?", (cid,))
    if not row:
        raise HTTPException(404, "klip tidak ada")
    faces = _clip_faces(cid)
    reps = _cluster_faces(faces)
    saved_names = _saved_artist_names(row.get("session_id"))
    # tampilkan dari wajah paling jelas & paling besar; buang deteksi
    # terlalu kecil/buram dan batasi daftar agar tetap ringkas.
    # Dedupe per posisi crop: orang yang sama di momen berbeda tidak
    # boleh muncul dua kali, sedangkan artis berbeda tetap tampil semua.
    artists = [{**rep, "name": ""} for rep in reps]
    artists.sort(key=lambda a: a.get("q", 0.0), reverse=True)
    uniq = []
    for a in artists:
        ax, ay = _crop_center(a.get("crop"))
        if a.get("q", 1.0) < 0.2:
            continue
        if any(((ax - _crop_center(b.get("crop"))[0]) ** 2 +
                (ay - _crop_center(b.get("crop"))[1]) ** 2) ** 0.5 < 0.15
               for b in uniq):
            continue
        a["name"] = _match_saved_name(a, saved_names)
        uniq.append(a)
        if len(uniq) >= 8:
            break
    return {"artists": uniq}


def _sample_video_faces(video: Path, want: int = 12) -> list:
    """Sampling 10-12 frame merata sepanjang file mp4 + deteksi wajah YuNet."""
    import proc
    try:
        dur = float(proc.probe(video)["duration"])
    except Exception:  # noqa: BLE001
        try:
            import cv2
            cap = cv2.VideoCapture(str(video))
            fps = cap.get(cv2.CAP_PROP_FPS) or 30
            n = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
            cap.release()
            dur = n / fps if fps else 0
        except Exception:  # noqa: BLE001
            dur = 0
    if dur <= 0:
        return []
    out = []
    times = [dur * (0.04 + (0.92 * i) / max(1, want - 1)) for i in range(want)]

    def _grab(at):
        try:
            p = subprocess.run(
                [FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", f"{at:.3f}",
                 "-i", str(video), "-frames:v", "1", "-vf", "scale=640:-2",
                 "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "4", "-"],
                capture_output=True, timeout=30, creationflags=NO_WINDOW)
        except Exception:  # noqa: BLE001
            return []
        if p.returncode != 0 or not p.stdout:
            return []
        return [{"t": round(at, 2), "crop": d["crop"], "q": d["q"]}
                for d in _yunet_faces(p.stdout)[:3]]

    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=6) as ex:
            for res in ex.map(_grab, times):
                out.extend(res)
    except Exception:  # noqa: BLE001
        for res in map(_grab, times):
            out.extend(res)
    # dedup per waktu sampling: wajah-wajah pada timestamp yang sama tetap
    # dipertahankan; kelompok berikutnya baru diambil bila jeda >= 1.5 dtk
    dedup, last_t = [], -99.0
    for f in out:
        same_t = abs(f["t"] - last_t) < 0.001
        if same_t or f["t"] - last_t >= 1.5 or not dedup:
            dedup.append(f)
            if not same_t:
                last_t = f["t"]
    # urut dari wajah paling jelas & paling besar
    dedup.sort(key=lambda f: f.get("q", 0), reverse=True)
    return dedup[:12]


def _detect_faces_cached(video: Path, title: str = "") -> list:
    """Deteksi wajah per file video dengan cache JSON (fingerprint mtime+size)."""
    import hashlib
    try:
        st = video.stat()
        fp = f"v3:{int(st.st_mtime)}:{st.st_size}"
    except OSError:
        fp = ""
    key = hashlib.sha1(str(video).lower().encode("utf-8")).hexdigest()[:16]
    cf = _face_cache_path("v_" + key)
    if fp and cf.is_file():
        try:
            d = json.loads(cf.read_text(encoding="utf-8"))
            if d.get("fp") == fp and isinstance(d.get("faces"), list):
                return d["faces"]
        except Exception:  # noqa: BLE001
            pass
    faces = _sample_video_faces(video)
    # Nama artis tidak ditebak otomatis — diisi manual oleh pengguna.
    out = [{"t": f["t"], "crop": f["crop"], "name": ""}
           for f in faces]
    if fp:
        try:
            cf.write_text(json.dumps({"fp": fp, "faces": out}, ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    return out


class DetectFacesReq(BaseModel):
    clip_id: str | None = None
    video_path: str = ""
    group_title: str = ""


@app.post("/api/edit/detect-faces")
def edit_detect_faces(req: DetectFacesReq):
    """Deteksi wajah otomatis untuk klip (termasuk file hasil scan folder);
    hasil di-cache per file video sehingga panggilan berikutnya instan (<0.1 dtk)."""
    path = (req.video_path or "").strip()
    title = (req.group_title or "").strip()
    session_id = ""
    if req.clip_id:
        row = db.one("SELECT c.output_path, c.hook_title, c.session_id, s.title AS session_title "
                     "FROM clips c JOIN sessions s ON s.id=c.session_id WHERE c.id=?", (req.clip_id,))
        if row:
            session_id = row.get("session_id") or ""
            if not path:
                path = row.get("output_path") or ""
            title = title or row.get("session_title") or row.get("hook_title") or ""
    if not path or not Path(path).is_file():
        raise HTTPException(404, "file video klip tidak ditemukan")
    faces = _detect_faces_cached(Path(path), title)
    saved_names = _saved_artist_names(session_id)
    for f in faces:
        if not (f.get("name") or "").strip():
            f["name"] = _match_saved_name(f, saved_names)
    return {"faces": faces, "count": len(faces)}


class EditRenderReq(BaseModel):
    clip_id: str | None = None
    video_path: str = ""
    thumbnail_png_base64: str = ""
    hook_duration: float = 0.0
    transition_effect: str = "fade"
    transition_sound: str = "none"


# Progres render gabungan (merge hook) per clip_id — di-update dari thread
# ffmpeg, dibaca frontend lewat GET /api/edit/render-progress.
_EDIT_MERGE_PROG: dict = {}


@app.get("/api/edit/render-progress")
def edit_render_progress(clip_id: str = ""):
    return _EDIT_MERGE_PROG.get(clip_id) or {"pct": 0.0, "stage": "idle"}


@app.post("/api/edit/render")
def edit_render_combined(req: EditRenderReq):
    """Gabungkan Thumbnail Hook (PNG 1080x1920) + efek transisi + suara transisi
    ke video klip menjadi 1 file MP4 utuh — bekerja langsung pada file video
    (termasuk klip hasil scan folder yang tidak punya transkrip sesi).

    Setiap perintah FFmpeg dicatat lengkap (args + output/error) ke file log
    di DATA/logs/ dan diverifikasi exit code + file hasil >0 byte."""
    import shutil
    import time as _time
    from proc import Job, probe, replace_file
    from urllib.parse import quote

    log_lines = []

    class _LogJob(Job):
        def run(self, args, **kw):
            cmd = " ".join(str(a) for a in args)
            log_lines.append(f"$ {cmd}")
            try:
                out_txt = super().run(args, **kw)
                tail = (out_txt or "").strip()
                log_lines.append(tail[-4000:] if tail else "(ffmpeg tanpa output)")
                return out_txt
            except Exception as exc:
                full = getattr(exc, "output", "") or str(exc)
                log_lines.append(f"!!! FFMPEG GAGAL (exit {getattr(exc, 'returncode', '?')}):\n{full[-6000:]}")
                raise

    def _write_log(result: str):
        try:
            d = config.DATA / "logs"
            d.mkdir(parents=True, exist_ok=True)
            lp = d / f"edit_render_{int(_time.time())}_{db.new_id()[:6]}.log"
            head = [
                f"# Klipku render gabungan — {db.now()}",
                f"clip_id: {req.clip_id or '-'}",
                f"video_path: {video}",
                f"hook_duration: {req.hook_duration} | transition: {req.transition_effect} | sound: {req.transition_sound}",
                f"thumbnail_png: {'ada' if req.thumbnail_png_base64 else 'tidak ada'}",
                f"hasil: {result}",
                "",
            ]
            lp.write_text("\n".join(head + log_lines), encoding="utf-8")
            return lp
        except Exception:  # noqa: BLE001
            return None

    video = Path((req.video_path or "").strip()).expanduser()
    if req.clip_id and (not video.is_file() or video.suffix.lower() != ".mp4"):
        crow = db.one("SELECT output_path FROM clips WHERE id=?", (req.clip_id,))
        if crow and crow.get("output_path"):
            video = Path(crow["output_path"])
    if not video.is_file() or video.suffix.lower() != ".mp4":
        lp = _write_log("video tidak ditemukan")
        raise HTTPException(404, "file video klip tidak ditemukan" + (f" (log: {lp})" if lp else ""))

    _EDIT_MERGE_PROG[req.clip_id or str(video)] = {
        "pct": 0.0, "stage": "siapkan", "ts": _time.time()}

    cover = None
    tmp_png = None
    b64 = (req.thumbnail_png_base64 or "").strip()
    if b64:
        try:
            raw = base64.b64decode(b64.split(",", 1)[-1])
        except Exception:
            raise HTTPException(400, "thumbnail_png_base64 tidak valid") from None
        if raw[:8] != b"\x89PNG\r\n\x1a\n":
            raise HTTPException(400, "thumbnail harus berupa PNG")
        tmp_png = Path(tempfile.gettempdir()) / f"ku_editintro_{db.new_id()[:8]}.png"
        tmp_png.write_bytes(raw)
        norm = tmp_png.with_name(tmp_png.stem + "_1080.png")
        norm_cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(tmp_png),
                    "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease,"
                           "pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1",
                    "-frames:v", "1", str(norm)]
        log_lines.append("$ " + " ".join(str(a) for a in norm_cmd))
        try:
            p = subprocess.run(norm_cmd, capture_output=True, timeout=60, creationflags=NO_WINDOW)
            log_lines.append((p.stderr or b"").decode("utf-8", "replace")[-2000:] or f"exit {p.returncode}")
            if p.returncode != 0:
                raise RuntimeError("normalisasi thumbnail gagal")
        except subprocess.CalledProcessError:
            raise
        cover = norm
    elif req.clip_id:
        cand = video.parent / f"thumb_intro_{req.clip_id}.png"
        if cand.is_file():
            cover = cand
            log_lines.append(f"cover dipakai dari disk: {cand}")

    hook_s = float(req.hook_duration or 0)
    if cover is None or hook_s <= 0.2:
        lp = _write_log("tanpa intro — video sumber dikembalikan")
        return {"ok": True, "merged": False, "path": str(video),
                "url": "/api/video-file?path=" + quote(str(video)),
                "log_path": str(lp) if lp else None}

    work = video.parent / (video.stem + ".combine_src.mp4")
    out = video.parent / (video.stem + "_gabungan.mp4")
    prog_key = req.clip_id or str(video)
    _EDIT_MERGE_PROG[prog_key] = {"pct": 0.0, "stage": "encode", "ts": _time.time()}

    def _merge_prog(frac):
        _EDIT_MERGE_PROG[prog_key] = {
            "pct": round(max(0.0, min(1.0, frac)) * 100.0, 1),
            "stage": "encode", "ts": _time.time()}

    try:
        shutil.copy2(video, work)
        clip = {"id": req.clip_id or video.stem,
                "hook_transition": str(req.transition_effect or "fade").lower(),
                "hook_sound": str(req.transition_sound or "none").lower()}
        log_lines.append(f"# merge: hook_s={hook_s} trans={clip['hook_transition']} sound={clip['hook_sound']}")
        pipeline._embed_hook(work, clip, cover, hook_s, _LogJob(), on_progress=_merge_prog)
        _EDIT_MERGE_PROG[prog_key] = {"pct": 100.0, "stage": "done", "ts": _time.time()}
        replace_file(work, out)
        # verifikasi file hasil benar-benar ada, >0 byte, dan bisa di-probe
        if not out.is_file() or out.stat().st_size <= 0:
            raise RuntimeError(f"file hasil tidak valid: {out} "
                               f"(ada={out.is_file()}, size={out.stat().st_size if out.is_file() else 0})")
        try:
            vinfo = probe(out)
            log_lines.append(f"# output OK: {out} size={out.stat().st_size} dur={vinfo['duration']:.2f}s")
        except Exception as exc:  # noqa: BLE001
            log_lines.append(f"# ffprobe output memperingatkan: {exc}")
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        work.unlink(missing_ok=True)
        _EDIT_MERGE_PROG[prog_key] = {"pct": 0.0, "stage": "error", "ts": _time.time()}
        lp = _write_log(f"GAGAL: {e}")
        detail = str(e)
        if lp:
            detail += f" — log: {lp}"
        raise HTTPException(500, detail) from None
    finally:
        if tmp_png:
            tmp_png.unlink(missing_ok=True)
            tmp_png.with_name(tmp_png.stem + "_1080.png").unlink(missing_ok=True)
    lp = _write_log(f"OK -> {out}")
    return {"ok": True, "merged": True, "path": str(out),
            "url": "/api/video-file?path=" + quote(str(out)),
            "log_path": str(lp) if lp else None}


class EditTitleReq(BaseModel):
    clip_id: str
    session_title: str = ""
    artists: list = Field(default_factory=list)
    previous: list = Field(default_factory=list)


@app.post("/edit/generate-hook-title")
def edit_generate_hook_title(req: EditTitleReq):
    """Generate judul thumbnail viral (adu domba/penasaran) via AI; kosong bila tanpa key."""
    st = db.get_settings()
    provider = st["provider"]
    model = st["model"]
    key = keys.get(provider)
    if not key:
        return {"title": "", "ai": False}
    context = " | ".join(x for x in [
        req.session_title or "",
        ", ".join(str(a) for a in (req.artists or [])[:3]),
        ", ".join(str(p) for p in (req.previous or [])[-6:])] if x)
    system = (
        "Kamu penulis judul thumbnail video pendek viral. Buat SATU judul thumbnail "
        "Bahasa Indonesia yang singkat (3-6 kata, HURUF KAPITAL semua, boleh ada "
        "tanda ?! atau !) yang memancing klik. Rotasi dua gaya: (1) ADU DOMBA/DRAMA "
        "- ketegangan, sindiran, atau pertentangan antar tokoh/artis; (2) PENASARAN "
        "- curiosity gap tanpa membocorkan akhir. Jangan mengulang judul sebelumnya. "
        "Jawab HANYA JSON: {\"title\": \"JUDUL\"}")
    try:
        from detect import chat
        from proc import Job
        raw = chat(provider, model, key, system, context or "video klip",
                   Job(), json_mode=True, timeout_s=25, max_attempts=1)
        data = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
        title = re.sub(r"\s+", " ", str(data.get("title") or "")).strip(" .")[:60]
        if not title:
            return {"title": "", "ai": False}
        return {"title": title.upper(), "ai": True}
    except Exception:  # noqa: BLE001
        return {"title": "", "ai": False}


_EDIT_DIR = config.DATA / "edit_session"
_EDIT_JSON = _EDIT_DIR / "last_session.json"
_EDIT_FACE_FILES = {"top_face.png": "top_face_data", "bottom_face.png": "bottom_face_data"}


@app.post("/edit/save-session")
async def edit_save_session(request: Request):
    """Simpan state sesi edit + gambar wajah ke disk lokal."""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return {"ok": False}
    if not isinstance(body, dict):
        return {"ok": False}
    try:
        _EDIT_DIR.mkdir(parents=True, exist_ok=True)
        for fn, key in _EDIT_FACE_FILES.items():
            data = body.pop(key, None)
            if data:
                b64 = str(data).split(",", 1)[-1]
                try:
                    (_EDIT_DIR / fn).write_bytes(base64.b64decode(b64))
                except Exception:  # noqa: BLE001
                    pass
        else:
            # hapus file lama bila slot dikosongkan
            for fn, key in _EDIT_FACE_FILES.items():
                if key not in body and not (_EDIT_DIR / fn).exists():
                    continue
        _EDIT_JSON.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True}


@app.get("/edit/load-session")
def edit_load_session():
    """Muat state sesi edit terakhir + URL gambar wajah yang tersimpan."""
    try:
        if _EDIT_JSON.is_file():
            d = json.loads(_EDIT_JSON.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                for fn in _EDIT_FACE_FILES:
                    if (_EDIT_DIR / fn).is_file():
                        d[fn.replace(".png", "_url")] = f"/edit/session-image/{fn}"
                return d
    except Exception:  # noqa: BLE001
        pass
    return {}


@app.get("/edit/session-image/{name}")
def edit_session_image(name: str):
    """Sajikan gambar wajah sesi edit yang tersimpan."""
    if name not in _EDIT_FACE_FILES:
        raise HTTPException(404, "tidak ada")
    p = _EDIT_DIR / name
    if not p.is_file():
        raise HTTPException(404, "gambar tidak ada")
    return FileResponse(p)


@app.delete("/edit/save-session")
def edit_clear_session():
    """Hapus state + gambar sesi edit terakhir (Reset Sesi)."""
    try:
        for fn in _EDIT_FACE_FILES:
            (_EDIT_DIR / fn).unlink(missing_ok=True)
        _EDIT_JSON.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True}


# ---------- Library artis (foto + nama, dipakai untuk auto-isi nama & label 9:16) ----------
_ART_DIR = config.DATA / "artists"
_ART_JSON = _ART_DIR / "index.json"


def _art_load() -> list:
    try:
        if _ART_JSON.is_file():
            d = json.loads(_ART_JSON.read_text(encoding="utf-8"))
            if isinstance(d, list):
                return [r for r in d if isinstance(r, dict) and r.get("id")]
    except Exception:  # noqa: BLE001
        pass
    return []


def _art_save(rows: list):
    _ART_DIR.mkdir(parents=True, exist_ok=True)
    _ART_JSON.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


@app.get("/artists")
def artists_list():
    rows = _art_load()
    for r in rows:
        r["img"] = f"/artists/{r['id']}/image"
    return {"artists": rows}


class ArtistIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    image: str = Field(min_length=20, max_length=8_000_000)  # dataURL / base64


@app.post("/artists")
def artist_add(req: ArtistIn):
    name = " ".join(str(req.name).split())[:60]
    if not name:
        raise HTTPException(422, "Nama artis kosong")
    b64 = str(req.image).split(",", 1)[-1]
    try:
        raw = base64.b64decode(b64, validate=False)
    except Exception:  # noqa: BLE001
        raise HTTPException(422, "Gambar tidak valid")
    if len(raw) < 200:
        raise HTTPException(422, "Gambar terlalu kecil")
    ext = ".png" if raw[:8].startswith(b"\x89PNG") else ".jpg"
    aid = uuid.uuid4().hex[:12]
    (_ART_DIR).mkdir(parents=True, exist_ok=True)
    (_ART_DIR / f"{aid}{ext}").write_bytes(raw)
    rows = _art_load()
    row = {"id": aid, "name": name, "file": f"{aid}{ext}", "created": db.now()}
    rows.append(row)
    _art_save(rows)
    return {"ok": True, "artist": {**row, "img": f"/artists/{aid}/image"}}


@app.delete("/artists/{aid}")
def artist_delete(aid: str):
    rows = _art_load()
    hit = next((r for r in rows if r.get("id") == aid), None)
    if not hit:
        raise HTTPException(404, "Artis tidak ada")
    for r in rows:
        if r.get("id") == aid:
            (_ART_DIR / str(r.get("file") or "")).unlink(missing_ok=True)
    _art_save([r for r in rows if r.get("id") != aid])
    return {"ok": True}


@app.get("/artists/{aid}/image")
def artist_image(aid: str):
    hit = next((r for r in _art_load() if r.get("id") == aid), None)
    if not hit:
        raise HTTPException(404, "Artis tidak ada")
    fn = str(hit.get("file") or "")
    if not fn or "/" in fn or "\\" in fn:
        raise HTTPException(404, "Gambar tidak ada")
    p = _ART_DIR / fn
    if not p.is_file():
        raise HTTPException(404, "Gambar tidak ada")
    return FileResponse(p)


@app.put("/clips/{cid}/thumbnail")
async def clip_thumbnail(cid: str, request: Request):
    """Simpan thumbnail kustom (PNG/JPEG) hasil kanvas editor sebagai thumb klip."""
    row = db.one("SELECT id, output_path FROM clips WHERE id=?", (cid,))
    if not row:
        raise HTTPException(404, "klip tidak ada")
    data = await request.body()
    if not data or len(data) > 20 * 1024 * 1024:
        raise HTTPException(400, "body thumbnail tidak valid")
    tmp = Path(tempfile.gettempdir()) / f"ku_thumbup_{cid}.img"
    if not row["output_path"]:
        raise HTTPException(400, "klip belum punya hasil render")
    out_dir = Path(row["output_path"]).parent
    dst = out_dir / f"thumb_custom_{cid}.jpg"
    intro = out_dir / f"thumb_intro_{cid}.png"
    is_png = data[:8] == b"\x89PNG\r\n\x1a\n"
    try:
        tmp.write_bytes(data)
        # JPG selalu dibuat (untuk attached_pic / fallback); PNG 1080x1920 jadi intro video
        subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(tmp),
             "-vf", "scale=1280:-2", "-q:v", "3", str(dst)],
            check=True, capture_output=True, timeout=30, creationflags=NO_WINDOW,
        )
        if is_png:
            subprocess.run(
                [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(tmp),
                 "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease,"
                        "pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1",
                 "-frames:v", "1", str(intro)],
                check=True, capture_output=True, timeout=30, creationflags=NO_WINDOW,
            )
        db.update("clips", cid, {"thumb_path": str(intro) if intro.exists() else str(dst)})
        return {"ok": True, "thumb_path": str(dst), "intro": str(intro) if intro.exists() else None}
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or b"").decode("utf-8", "replace")[-300:]
        raise HTTPException(500, f"gagal simpan thumbnail: {detail}") from None
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"gagal simpan thumbnail: {e}") from None
    finally:
        tmp.unlink(missing_ok=True)


# ---------- Jadwal & Auto Upload ----------

class AccountIn(BaseModel):
    platform: Literal["youtube", "tiktok", "instagram", "facebook"]
    name: str
    credentials: dict = {}
    daily_quota: int = 20
    enabled: int = 1


@app.get("/upload/accounts")
def list_accounts():
    rows = db.all_("SELECT * FROM upload_accounts ORDER BY created_at")
    for a in rows:
        a["used_today"] = scheduler.quota_used_today(a["id"])
        creds = json.loads(a.get("credentials") or "{}")
        a["connected"] = bool(a.get("enabled") and any(str(v).strip() for v in creds.values()))
        a["credentials"] = {k: ("•••" if v else "") for k, v in creds.items()}
    return {"accounts": rows}


@app.post("/upload/accounts")
def create_account(b: AccountIn):
    aid = db.new_id()
    now = db.now()
    db.exec_(
        "INSERT INTO upload_accounts(id, platform, name, credentials, daily_quota, enabled, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (aid, b.platform, b.name.strip()[:80] or b.platform, json.dumps(b.credentials),
         max(1, min(500, b.daily_quota)), 1 if b.enabled else 0, now, now))
    _sync_upload_json()
    return db.one("SELECT * FROM upload_accounts WHERE id=?", (aid,))


@app.put("/upload/accounts/{aid}")
def update_account(aid: str, b: AccountIn):
    if not db.one("SELECT id FROM upload_accounts WHERE id=?", (aid,)):
        raise HTTPException(404, "akun tidak ada")
    # credentials kosong/••• = pertahankan yang lama
    old = json.loads(db.one("SELECT credentials FROM upload_accounts WHERE id=?", (aid,))["credentials"] or "{}")
    creds = {k: v for k, v in b.credentials.items() if v and v != "•••"}
    merged = {**old, **creds}
    db.update("upload_accounts", aid, {
        "platform": b.platform, "name": b.name.strip()[:80] or b.platform,
        "credentials": json.dumps(merged), "daily_quota": max(1, min(500, b.daily_quota)),
        "enabled": 1 if b.enabled else 0,
    })
    _sync_upload_json()
    return db.one("SELECT * FROM upload_accounts WHERE id=?", (aid,))


@app.delete("/upload/accounts/{aid}")
def delete_account(aid: str):
    if not db.one("SELECT id FROM upload_accounts WHERE id=?", (aid,)):
        raise HTTPException(404, "akun tidak ada")
    db.exec_("DELETE FROM upload_queue WHERE account_id=?", (aid,))
    db.exec_("DELETE FROM upload_accounts WHERE id=?", (aid,))
    _sync_upload_json()
    return {"ok": True}


@app.get("/upload/clips")
def upload_clips():
    """Klip siap upload (sudah dirender) untuk pemilih batch."""
    return {"clips": db.all_(
        "SELECT c.id, c.hook_title, c.manual_title, c.upload_title, c.upload_desc, c.upload_tags, "
        "c.rank, c.format, c.created_at, c.output_path, s.title AS session_title "
        "FROM clips c JOIN sessions s ON s.id=c.session_id "
        "WHERE c.status='done' AND c.output_path IS NOT NULL ORDER BY c.created_at DESC LIMIT 300")}


_TAG_STOP = {"yang", "dan", "di", "ke", "dari", "untuk", "dengan", "ini", "itu", "adalah", "pada",
             "sebagai", "oleh", "karena", "jika", "saat", "sudah", "belum", "tidak", "ada", "juga",
             "lebih", "sangat", "bisa", "akan", "kami", "kita", "mereka", "dia", "the", "a", "an", "to",
             "of", "in", "on", "for", "and", "or", "is", "are", "was", "were", "be", "it", "this", "that"}
_PLATFORM_TAG = {"youtube": "#Shorts", "tiktok": "#fyp", "instagram": "#reels", "facebook": "#reels"}


def _auto_tags(title: str, platform: str) -> str:
    words = []
    for w in re.split(r"[^\w]+", (title or "").lower()):
        if len(w) >= 4 and w not in _TAG_STOP and w not in words:
            words.append(w)
    tags = ["#" + w for w in words[:4]]
    if _PLATFORM_TAG.get(platform) and _PLATFORM_TAG[platform] not in tags:
        tags.append(_PLATFORM_TAG[platform])
    return " ".join(tags)


class BulkIn(BaseModel):
    clip_ids: list[str] = Field(min_length=1, max_length=100)
    account_ids: list[str] = Field(min_length=1, max_length=20)
    start_at: str                       # "YYYY-MM-DDTHH:MM" waktu lokal
    interval_min: int = Field(default=120, ge=15, le=1440)
    delay_min: int = Field(default=3, ge=0, le=60)
    delay_max: int = Field(default=10, ge=0, le=120)
    description: str = ""
    hashtags: str = ""
    title_template: str = ""            # opsional, {title} = hook_title klip
    slot_times: list[str] = []          # mode slot harian: ["08:00","12:00","19:00"]
    now: bool = False                   # upload segera: abaikan batas min 15 menit


@app.get("/upload/hashtag-suggest")
def hashtag_suggest(q: str = "", limit: int = 40):
    """Saran hashtag dari riwayat upload_tags klip + hashtags antrean lama."""
    q = (q or "").strip().lower()
    counts: dict[str, int] = {}
    for row in db.all_("SELECT upload_tags FROM clips WHERE upload_tags IS NOT NULL AND upload_tags<>''"):
        for t in re.split(r"\s+", row["upload_tags"]):
            t = t.strip()
            if t.startswith("#") and len(t) > 1:
                counts[t.lower()] = counts.get(t.lower(), 0) + 1
    for row in db.all_("SELECT hashtags FROM upload_queue WHERE hashtags<>''"):
        for t in re.split(r"\s+", row["hashtags"]):
            t = t.strip()
            if t.startswith("#") and len(t) > 1:
                counts[t.lower()] = counts.get(t.lower(), 0) + 1
    tags = sorted(counts, key=lambda t: (-counts[t], t))
    if q:
        tags = [t for t in tags if t.startswith("#" + q.lstrip("#")) or q.lstrip("#") in t]
    return {"tags": tags[:limit]}


@app.post("/upload/queue/bulk")
def bulk_schedule(b: BulkIn):
    import random as _rnd
    from datetime import datetime as _dt, timedelta as _td
    try:
        base = _dt.fromisoformat(b.start_at.strip())
    except ValueError:
        raise HTTPException(400, "Format tanggal mulai tidak valid (pakai YYYY-MM-DDTHH:MM).")
    if b.now:
        # Mundur 10 dtk agar job langsung jatuh tempo — tick yang sedang
        # berjalan tidak lagi melewatkan job karena scheduled_at > now.
        base = _dt.now() - _td(seconds=10)
    elif base < _dt.now() + _td(minutes=15):
        raise HTTPException(400, "Jadwal mulai minimal 15 menit dari waktu sekarang (batas platform).")
    if b.delay_max < b.delay_min:
        raise HTTPException(400, "Jeda acak maks harus >= min.")
    accs = {a["id"]: a for a in db.all_(
        "SELECT * FROM upload_accounts WHERE enabled=1") if a["id"] in b.account_ids}
    if not accs:
        raise HTTPException(400, "Tidak ada akun aktif yang dipilih.")
    clips = {c["id"]: c for c in db.all_(
        "SELECT c.*, s.title AS session_title FROM clips c JOIN sessions s ON s.id=c.session_id "
        "WHERE c.id IN (%s)" % ",".join("?" * len(b.clip_ids)), tuple(b.clip_ids))}
    clips = {k: v for k, v in clips.items() if v.get("output_path")}
    if not clips:
        raise HTTPException(400, "Tidak ada klip terpilih yang sudah dirender.")
    pairs = [(cid, aid) for cid in b.clip_ids if cid in clips for aid in accs]
    if len(pairs) > 500:
        raise HTTPException(400, "Maksimal 500 antrean per batch.")
    # Mode slot harian: slot_times berisi "HH:MM" — tiap job mengambil slot
    # berikutnya secara berurutan, berganti hari otomatis setelah slot terakhir.
    slots = []
    for t in (b.slot_times or [])[:12]:
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(t).strip())
        if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
            slots.append(f"{int(m.group(1)):02d}:{m.group(2)}")
    slots = sorted(set(slots))
    slot_iter = None
    if slots:
        def _slot_gen():
            d = base.date()
            while True:
                for t in slots:
                    hh, mm = (int(x) for x in t.split(":"))
                    dt = _dt(d.year, d.month, d.day, hh, mm)
                    if dt >= base:
                        yield dt
                d += _td(days=1)
        slot_iter = _slot_gen()
    cursor = base
    created = 0
    for cid, aid in pairs:
        c = clips[cid]
        hook = (c.get("hook_title") or c.get("session_title") or "Klipping Klipku").strip()
        # Prioritas: metadata upload per-klip > template global > hook judul.
        cu = (c.get("upload_title") or "").strip()
        title = cu or (b.title_template.strip().replace("{title}", hook) if b.title_template.strip() else "") or hook
        cd = (c.get("upload_desc") or "").strip()
        desc = cd or b.description.strip() or hook
        ct = (c.get("upload_tags") or "").strip()
        tags = ct or b.hashtags.strip() or _auto_tags(hook, accs[aid]["platform"])
        jid = db.new_id()
        now = db.now()
        if slot_iter is not None:
            sched_dt = next(slot_iter)
            if b.delay_max >= b.delay_min:
                sched_dt += _td(minutes=_rnd.uniform(b.delay_min, b.delay_max))
            if sched_dt <= cursor:
                sched_dt = cursor + _td(minutes=5)
            sched_iso = sched_dt.isoformat(timespec="seconds")
        else:
            sched_iso = cursor.isoformat(timespec="seconds")
        db.exec_(
            "INSERT INTO upload_queue(id, account_id, clip_id, video_path, title, description, hashtags, "
            "status, scheduled_at, attempts, last_error, video_url, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,'scheduled',?,0,NULL,NULL,?,?)",
            (jid, aid, cid, c["output_path"], title[:100], desc[:2000], tags[:300],
             sched_iso, now, now))
        sched_lbl = (sched_dt if slot_iter is not None else cursor).strftime("%d %b %Y %H:%M")
        scheduler.log(jid, "info", f"Dijadwalkan {sched_lbl} -> {accs[aid]['platform']} ({accs[aid]['name']}).")
        if slot_iter is not None:
            cursor = sched_dt
        else:
            cursor += _td(minutes=b.interval_min + _rnd.uniform(b.delay_min, b.delay_max))
        created += 1
    _sync_upload_json()
    if b.now:
        # Bangunkan worker segera agar upload berjalan tanpa menunggu poll 20 dtk.
        import threading as _th
        _th.Thread(target=scheduler.tick, daemon=True, name="klipku-tick-now").start()
    return {"created": created, "first_at": base.isoformat(timespec="seconds")}


@app.get("/upload/queue")
def list_queue(status: str | None = None, limit: int = 300):
    sql = ("SELECT q.*, a.platform, a.name AS account_name, a.daily_quota, "
           "c.hook_title, c.rank AS clip_rank, s.title AS session_title "
           "FROM upload_queue q JOIN upload_accounts a ON a.id=q.account_id "
           "LEFT JOIN clips c ON c.id=q.clip_id LEFT JOIN sessions s ON s.id=c.session_id")
    args = []
    if status:
        sql += " WHERE q.status=?"
        args.append(status)
    sql += " ORDER BY q.scheduled_at DESC LIMIT ?"
    args.append(min(500, limit))
    jobs = db.all_(sql, tuple(args))
    try:
        import uploader as _up
        for j in jobs:
            p = _up.PROGRESS.get(j["id"])
            if isinstance(p, dict):
                j["progress"] = p.get("pct")
                j["progress_label"] = p.get("label") or ""
            elif p is not None:
                j["progress"] = p
    except Exception:  # noqa: BLE001
        pass
    return {"jobs": jobs}


class JobPatch(BaseModel):
    title: str | None = None
    description: str | None = None
    hashtags: str | None = None
    scheduled_at: str | None = None
    status: Literal["scheduled", "cancelled"] | None = None


@app.patch("/upload/queue/{jid}")
def patch_job(jid: str, b: JobPatch):
    job = db.one("SELECT * FROM upload_queue WHERE id=?", (jid,))
    if not job:
        raise HTTPException(404, "antrean tidak ada")
    fields = {}
    if b.title is not None:
        fields["title"] = b.title.strip()[:100]
    if b.description is not None:
        fields["description"] = b.description[:2000]
    if b.hashtags is not None:
        fields["hashtags"] = b.hashtags[:300]
    if b.scheduled_at is not None:
        if job.get("status") == "remote_scheduled":
            raise HTTPException(400, "Video sudah terjadwal di server platform — ubah jadwalnya langsung di dashboard platform.")
        try:
            from datetime import datetime as _dt
            _dt.fromisoformat(b.scheduled_at.strip())
            fields["scheduled_at"] = b.scheduled_at.strip()
        except ValueError:
            raise HTTPException(400, "Format jadwal tidak valid.")
    if b.status is not None:
        fields["status"] = b.status
    if fields:
        db.update("upload_queue", jid, fields)
        _sync_upload_json()
    return db.one("SELECT * FROM upload_queue WHERE id=?", (jid,))


@app.post("/upload/queue/{jid}/retry")
def retry_job(jid: str):
    job = db.one("SELECT * FROM upload_queue WHERE id=?", (jid,))
    if not job:
        raise HTTPException(404, "antrean tidak ada")
    if job["status"] not in ("failed", "cancelled"):
        raise HTTPException(400, "Hanya job gagal/dibatalkan yang bisa di-retry.")
    from datetime import datetime, timedelta
    db.update("upload_queue", jid, {
        "status": "scheduled",
        "scheduled_at": (datetime.now() + timedelta(minutes=2)).isoformat(timespec="seconds"),
        "last_error": None})
    scheduler.log(jid, "info", "Di-retry manual oleh user.")
    _sync_upload_json()
    return {"ok": True}


BLOCKED_DELETE = {"uploading", "remote_scheduled", "done"}


@app.delete("/upload/queue/{jid}")
def delete_job(jid: str):
    job = db.one("SELECT id, status FROM upload_queue WHERE id=?", (jid,))
    if not job:
        raise HTTPException(404, "antrean tidak ada")
    if job["status"] in BLOCKED_DELETE:
        raise HTTPException(
            400, f"Antrean sedang {job['status']} / sudah dikirim ke server platform — tidak bisa dihapus.")
    db.exec_("DELETE FROM upload_queue WHERE id=?", (jid,))
    _sync_upload_json()
    return {"ok": True}


@app.get("/upload/logs")
def upload_logs(limit: int = 200):
    return {"logs": db.all_(
        "SELECT l.*, q.title AS job_title, a.platform, a.name AS account_name "
        "FROM upload_logs l LEFT JOIN upload_queue q ON q.id=l.job_id "
        "LEFT JOIN upload_accounts a ON a.id=q.account_id "
        "ORDER BY l.created_at DESC LIMIT ?", (min(500, limit),))}


@app.get("/upload/quota")
def upload_quota():
    rows = db.all_("SELECT * FROM upload_accounts")
    out = []
    for a in rows:
        item = {"account_id": a["id"], "platform": a["platform"], "name": a["name"],
                "daily_quota": a["daily_quota"], "limit": scheduler.quota_limit(a)}
        if a["platform"] == "youtube":
            # Siklus kuota YouTube: reset tiap 15:00 WIB.
            item["used_today"] = scheduler.quota_used_cycle(a["id"])
            item["reset"] = "15:00 WIB"
        else:
            item["used_today"] = scheduler.quota_used_today(a["id"])
        out.append(item)
    return {"quota": out}


@app.get("/upload/meta-status")
def meta_status():
    """Cek koneksi Meta Graph API (Facebook Page + Instagram) pakai
    kredensial default (settings.meta / .env). Untuk panel status di UI."""
    import uploader as _up
    import httpx
    creds = _up._meta_defaults()
    token = str(creds.get("access_token") or "").strip()
    base = f"https://graph.facebook.com/{_up.META_GRAPH}"
    out = {"configured": bool(token), "facebook": None, "instagram": None,
           "token_length": len(token),
           "token_masked": (token[:6] + "…" + token[-4:]) if len(token) > 12 else ""}
    if not token:
        out["error"] = "Access token Meta belum diisi (Pengaturan > Media Sosial atau file .env)."
        return out
    pid = str(creds.get("page_id") or "").strip()
    if pid:
        try:
            r = httpx.get(f"{base}/{pid}", params={"fields": "name", "access_token": token}, timeout=20)
            j = r.json() or {}
            if r.status_code == 200 and j.get("name"):
                out["facebook"] = {"ok": True, "name": str(j["name"])[:80]}
            else:
                out["facebook"] = {"ok": False,
                                   "error": str((j.get("error") or {}).get("message") or r.status_code)[:200]}
        except Exception as e:  # noqa: BLE001
            out["facebook"] = {"ok": False, "error": str(e)[:200]}
    else:
        out["facebook"] = {"ok": False, "error": "META_PAGE_ID belum diisi."}
    iid = str(creds.get("ig_id") or "").strip()
    if iid:
        name = ""
        try:
            # 1) Resolve IG Business Account lewat relasi Facebook Page —
            # lebih andal karena token Page otomatis membawa izin halaman.
            if pid:
                rp = httpx.get(f"{base}/{pid}",
                               params={"fields": "instagram_business_account{id,username,name}",
                                       "access_token": token}, timeout=20)
                jp = rp.json() or {}
                ig = jp.get("instagram_business_account") or {}
                name = str(ig.get("name") or ig.get("username") or "").strip()
            # 2) Fallback: query langsung IG User ID dengan fields eksplisit.
            if not name:
                r = httpx.get(f"{base}/{iid}",
                              params={"fields": "id,username,name", "access_token": token},
                              timeout=20)
                j = r.json() or {}
                if r.status_code == 200:
                    name = str(j.get("name") or j.get("username") or "").strip()
                else:
                    err = str((j.get("error") or {}).get("message") or r.status_code)[:200]
                    out["instagram"] = {"ok": False, "error": err}
            if name and out["instagram"] is None:
                out["instagram"] = {"ok": True, "name": name[:80]}
            elif out["instagram"] is None:
                out["instagram"] = {"ok": False, "error": "Akun IG tidak ditemukan / belum jadi IG Business."}
        except Exception as e:  # noqa: BLE001
            out["instagram"] = {"ok": False, "error": str(e)[:200]}
    else:
        out["instagram"] = {"ok": False, "error": "META_IG_ID belum diisi."}
    return out



# ---------------- JSON mirror + OAuth + browser login + run-now ----------------

def _sync_upload_json():
    """Cermin tabel upload ke data/social_accounts.json & data/upload_queue.json."""
    try:
        d = config.DATA
        d.mkdir(parents=True, exist_ok=True)
        accs = db.all_("SELECT * FROM upload_accounts ORDER BY created_at")
        (d / "social_accounts.json").write_text(
            json.dumps(accs, ensure_ascii=False, indent=2), encoding="utf-8")
        jobs = db.all_("SELECT * FROM upload_queue ORDER BY scheduled_at LIMIT 1000")
        (d / "upload_queue.json").write_text(
            json.dumps(jobs, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


class OauthIn(BaseModel):
    client_id: str = ""
    client_secret: str = ""


@app.post("/upload/accounts/{aid}/tiktok-oauth")
def tiktok_oauth(aid: str, b: OauthIn):
    """OAuth TikTok Login Kit: buka browser authorize, tangkap code di
    http://localhost:<port>/callback/tiktok, tukar jadi token, simpan.
    Redirect URI wajib didaftarkan di TikTok Developer Portal."""
    acc = db.one("SELECT * FROM upload_accounts WHERE id=?", (aid,))
    if not acc:
        raise HTTPException(404, "akun tidak ada")
    creds = json.loads(acc.get("credentials") or "{}")
    ck = (b.client_id or creds.get("client_key")
          or os.environ.get("TIKTOK_CLIENT_KEY") or "").strip()
    cs = (b.client_secret or creds.get("client_secret")
          or os.environ.get("TIKTOK_CLIENT_SECRET") or "").strip()
    if not ck or not cs:
        raise HTTPException(400, "Isi Client Key & Client Secret TikTok app dulu (atau set TIKTOK_CLIENT_KEY/SECRET di .env).")
    import hashlib
    import urllib.parse
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    port = int(os.environ.get("TIKTOK_OAUTH_PORT") or 8977)
    redirect_uri = f"http://localhost:{port}/callback/tiktok"
    state = aid
    # PKCE (wajib untuk TikTok Login Kit di app Desktop): verifier acak
    # per sesi, challenge = hex SHA-256(verifier), dikirim saat tukar code.
    code_verifier = secrets.token_urlsafe(64)  # ~86 char, URL-safe
    code_challenge = hashlib.sha256(code_verifier.encode()).hexdigest()
    auth_url = ("https://www.tiktok.com/v2/auth/authorize/?" + urllib.parse.urlencode({
        "client_key": ck, "scope": "user.info.basic,video.upload",
        "response_type": "code", "redirect_uri": redirect_uri, "state": state,
        "code_challenge": code_challenge, "code_challenge_method": "S256"}))
    got = {}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.urlparse(self.path)
            if q.path != "/callback/tiktok":
                self.send_response(404); self.end_headers(); return
            params = urllib.parse.parse_qs(q.query)
            got["code"] = (params.get("code") or [""])[0]
            got["error"] = (params.get("error_description") or params.get("error") or [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            ok = bool(got["code"])
            msg = ("TikTok terhubung — silakan tutup jendela ini dan kembali ke aplikasi."
                   if ok else f"OAuth gagal: {got['error'] or 'code tidak diterima'}")
            self.wfile.write(f"<h3 style='font-family:sans-serif'>{msg}</h3>".encode())
        def log_message(self, *a):  # senyapkan log http.server
            pass

    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    except OSError:
        raise HTTPException(500, f"Port {port} dipakai proses lain. Tutup aplikasi lain atau set TIKTOK_OAUTH_PORT.")
    srv.timeout = 300
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        webbrowser.open(auth_url)
        deadline = time.time() + 300
        while time.time() < deadline and "code" not in got and not got.get("error"):
            time.sleep(0.3)
        srv.shutdown()
    finally:
        srv.server_close()
    if got.get("error"):
        raise HTTPException(400, f"OAuth TikTok ditolak: {got['error']}")
    code = got.get("code") or ""
    if not code:
        raise HTTPException(500, "OAuth TikTok kedaluwarsa (5 menit) tanpa callback.")
    import httpx
    tr = httpx.post("https://open.tiktokapis.com/v2/oauth/token/", data={
        "client_key": ck, "client_secret": cs, "code": code,
        "grant_type": "authorization_code", "redirect_uri": redirect_uri,
        "code_verifier": code_verifier,
    }, timeout=30)
    tj = tr.json() or {}
    # TikTok bisa mengembalikan token di root MAUPUN di dalam "data".
    tdata = tj.get("data") or {}
    access = str(tj.get("access_token") or tdata.get("access_token") or "").strip()
    refresh = str(tj.get("refresh_token") or tdata.get("refresh_token") or "").strip()
    open_id = str(tj.get("open_id") or tdata.get("open_id") or "").strip()
    expires_in = tj.get("expires_in") or tdata.get("expires_in")
    scope = tj.get("scope") or tdata.get("scope")
    err = tj.get("error") or tdata.get("error") or (tj.get("error_description") if isinstance(tj.get("error_description"), str) else "")
    if tr.status_code != 200 or not access:
        raise HTTPException(500, f"Penukaran token TikTok gagal: {tr.text[:400]}")
    merged = {**creds, "client_key": ck, "client_secret": cs,
              "access_token": access, "refresh_token": refresh}
    try:
        merged["expires_at"] = time.time() + float(expires_in or 86400)
    except (TypeError, ValueError):
        pass
    if open_id:
        merged["open_id"] = open_id
    if scope:
        merged["scope"] = str(scope)
    # Nama tampilan dari Login Kit user.info.basic.
    tt_name = ""
    try:
        import uploader as _up
        tt_name = _up.tiktok_display_name(merged, access)
    except Exception as exc:  # noqa: BLE001
        scheduler.log(None, "warn", f"Nama TikTok belum terdeteksi: {exc}")
    db.update("upload_accounts", aid, {"credentials": json.dumps(merged)})
    if tt_name:
        db.update("upload_accounts", aid, {"name": tt_name})
        rows = _load_social()
        for a_ in rows:
            if a_.get("id") == aid:
                a_["name"] = tt_name
                break
        _save_social(rows)
    _sync_upload_json()
    scheduler.log(None, "info", f"OAuth TikTok berhasil untuk akun {acc['name']} ({tt_name or acc['name']}).")
    return {"ok": True, "username": tt_name or None,
            "redirect_uri": redirect_uri, "scope": scope}


@app.post("/upload/accounts/{aid}/youtube-oauth")
def youtube_oauth(aid: str, b: OauthIn):
    """OAuth YouTube lokal: buka browser, user login, refresh_token tersimpan otomatis."""
    acc = db.one("SELECT * FROM upload_accounts WHERE id=?", (aid,))
    if not acc:
        raise HTTPException(404, "akun tidak ada")
    creds = json.loads(acc.get("credentials") or "{}")
    cid = (b.client_id or creds.get("client_id") or "").strip()
    csec = (b.client_secret or creds.get("client_secret") or "").strip()
    if not cid or not csec:
        raise HTTPException(400, "Isi Client ID & Client Secret Google Cloud dulu.")
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        raise HTTPException(501, "google-auth-oauthlib belum terpasang. Jalankan: pip install google-auth-oauthlib")
    flow = InstalledAppFlow.from_client_config(
        {"installed": {"client_id": cid, "client_secret": csec,
                       "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                       "token_uri": "https://oauth2.googleapis.com/token",
                       "redirect_uris": ["http://localhost"]}},
        # youtube.upload untuk upload; youtube.readonly agar channels.list(mine)
        # (deteksi nama channel) tidak ditolak 403 insufficient scopes.
        scopes=["https://www.googleapis.com/auth/youtube.upload",
                "https://www.googleapis.com/auth/youtube.readonly"],
        redirect_uri="http://localhost")
    try:
        # prompt=select_account consent -> Google selalu tampilkan pilihan
        # akun/Brand Account dan keluarkan refresh_token baru setiap koneksi.
        flow_res = flow.run_local_server(
            port=0, open_browser=True, timeout_seconds=300,
            access_type="offline", prompt="select_account consent")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"OAuth dibatalkan/gagal: {exc}")
    rt = getattr(flow_res, "refresh_token", None)
    if not rt:
        raise HTTPException(500, "Refresh token tidak didapat. Cabut akses lama di myaccount.google.com/permissions lalu coba lagi.")
    merged = {**json.loads(acc.get("credentials") or "{}"),
              "client_id": cid, "client_secret": csec, "refresh_token": rt}
    db.update("upload_accounts", aid, {"credentials": json.dumps(merged)})
    _sync_upload_json()
    scheduler.log(None, "info", f"OAuth YouTube berhasil untuk akun {acc['name']} ({acc['platform']}).")
    # Deteksi nama channel asli via YouTube Data API.
    yt_name = ""
    try:
        yt_name = _api_display_name("youtube", merged)
    except Exception as exc:  # noqa: BLE001
        scheduler.log(None, "warn", f"Nama channel YouTube belum terdeteksi: {exc}")
    if yt_name:
        db.update("upload_accounts", aid, {"name": yt_name})
        rows = _load_social()
        for a in rows:
            if a.get("id") == aid:
                a["name"] = yt_name
                break
        _save_social(rows)
        _sync_upload_json()
        scheduler.log(None, "info", f"Nama channel YouTube terdeteksi: {yt_name}")
    return {"ok": True, "refresh_token": rt, "channel_name": yt_name or None}


_BROWSER_LOGIN = {}

@app.post("/upload/accounts/{aid}/browser-login")
def browser_login(aid: str):
    """Login browser dinonaktifkan — upload kini murni API resmi (Metode 2)."""
    raise HTTPException(400, "Login browser dinonaktifkan. Gunakan Konfigurasi API / OAuth Token untuk menghubungkan akun.")
    acc = db.one("SELECT * FROM upload_accounts WHERE id=?", (aid,))
    if not acc:
        raise HTTPException(404, "akun tidak ada")
    if acc["platform"] not in ("tiktok", "instagram", "facebook"):
        raise HTTPException(400, "Login browser hanya untuk TikTok/Instagram/Facebook.")
    if aid in _BROWSER_LOGIN and _BROWSER_LOGIN[aid].is_alive():
        return {"ok": True, "already": True}
    def _run():
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            scheduler.log(None, "error", "Playwright belum terpasang. Jalankan: pip install playwright && playwright install chromium")
            _BROWSER_LOGIN.pop(aid, None)
            return
        urls = {"tiktok": "https://www.tiktok.com/login",
                "instagram": "https://www.instagram.com/accounts/login/",
                "facebook": "https://www.facebook.com/login"}
        profile = config.DATA / "browser_profiles" / aid
        profile.mkdir(parents=True, exist_ok=True)
        try:
            with sync_playwright() as pw:
                ctx = pw.chromium.launch_persistent_context(str(profile), headless=False)
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto(urls[acc["platform"]], wait_until="domcontentloaded")
                deadline = time.time() + 600
                while time.time() < deadline:
                    if not ctx.pages:
                        break
                    time.sleep(3)
                ctx.close()
            creds = json.loads(db.one("SELECT credentials FROM upload_accounts WHERE id=?", (aid,))["credentials"] or "{}")
            creds["browser_session"] = "1"
            db.update("upload_accounts", aid, {"credentials": json.dumps(creds)})
            scheduler.log(None, "info", f"Sesi browser {acc['platform']} tersimpan untuk akun {acc['name']}.")
        except Exception as exc:  # noqa: BLE001
            scheduler.log(None, "error", f"Login browser gagal: {exc}")
        finally:
            _BROWSER_LOGIN.pop(aid, None)
    import threading as _th
    t = _th.Thread(target=_run, daemon=True, name=f"browser-login-{aid}")
    _BROWSER_LOGIN[aid] = t
    t.start()
    return {"ok": True, "started": True}


@app.post("/upload/queue/{jid}/run-now")
def run_now(jid: str):
    job = db.one("SELECT * FROM upload_queue WHERE id=?", (jid,))
    if not job:
        raise HTTPException(404, "antrean tidak ada")
    if job["status"] not in ("scheduled", "failed", "cancelled"):
        raise HTTPException(400, "Job sedang diproses.")
    from datetime import datetime, timedelta
    db.update("upload_queue", jid, {
        "status": "scheduled",
        "scheduled_at": (datetime.now() - timedelta(seconds=10)).isoformat(timespec="seconds"),
        "last_error": None})
    scheduler.log(jid, "info", "Dijadwalkan upload SEKARANG oleh user.")
    _sync_upload_json()
    import threading as _th
    _th.Thread(target=scheduler.tick, daemon=True, name="klipku-tick-now").start()
    return {"ok": True}


# ---------------- Social Accounts JSON (/api/social-accounts) ----------------

def _social_path():
    d = config.DATA
    d.mkdir(parents=True, exist_ok=True)
    return d / "social_accounts.json"


def _load_social() -> list:
    """Baca akun dari tabel upload_accounts (sumber kebenaran).
    social_accounts.json hanyalah mirror hasil _sync_upload_json —
    membacanya di sini pernah menimpa kredensial baru dengan data basi."""
    try:
        out = []
        for a in db.all_("SELECT * FROM upload_accounts ORDER BY created_at"):
            r = dict(a)
            creds = r.get("credentials")
            if isinstance(creds, str):
                try:
                    creds = json.loads(creds)
                except Exception:  # noqa: BLE001
                    creds = {}
            r["credentials"] = creds or {}
            out.append(r)
        return out
    except Exception:  # noqa: BLE001
        try:
            return json.loads(_social_path().read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return []


def _save_social(rows: list):
    _social_path().write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    # sinkron ke tabel upload_accounts agar scheduler tetap jalan
    try:
        for a in rows:
            creds = a.get("credentials")
            if isinstance(creds, dict):
                creds = json.dumps(creds)
            db.exec_(
                "INSERT INTO upload_accounts(id, platform, name, credentials, daily_quota, enabled, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET platform=excluded.platform, "
                "name=excluded.name, credentials=excluded.credentials, daily_quota=excluded.daily_quota, "
                "enabled=excluded.enabled, updated_at=excluded.updated_at",
                (a["id"], a.get("platform", "youtube"), (a.get("name") or "")[:80],
                 creds or "{}", max(1, min(500, int(a.get("daily_quota") or 20))),
                 1 if a.get("enabled", True) else 0, a.get("created_at") or db.now(), db.now()))
        ids = {a["id"] for a in rows}
        if ids:
            db.exec_("DELETE FROM upload_accounts WHERE id NOT IN (%s)" %
                     ",".join("?" * len(ids)), tuple(ids))
        else:
            db.exec_("DELETE FROM upload_accounts")
    except Exception:  # noqa: BLE001
        pass


class SocialIn(BaseModel):
    platform: str = "youtube"
    name: str = ""
    credentials: dict = {}
    daily_quota: int = 20
    enabled: bool = True


@app.get("/api/social-accounts")
def social_list():
    rows = _load_social()
    out = []
    for a in rows:
        r = dict(a)
        r["used_today"] = scheduler.quota_used_today(a["id"])
        creds = r.get("credentials") or {}
        if isinstance(creds, str):
            try:
                creds = json.loads(creds)
            except Exception:  # noqa: BLE001
                creds = {}
        r["credentials"] = {k: ("•••" if v else "") for k, v in creds.items()}
        r["connected"] = bool(a.get("enabled", True) and any(str(v).strip() for v in creds.values()))
        out.append(r)
    return {"accounts": out}


@app.post("/api/social-accounts")
def social_create(b: SocialIn):
    if not b.name.strip():
        raise HTTPException(400, "Nama akun wajib diisi.")
    rows = _load_social()
    aid = db.new_id()
    row = {"id": aid, "platform": b.platform, "name": b.name.strip()[:80],
           "credentials": b.credentials or {}, "daily_quota": max(1, min(500, b.daily_quota)),
           "enabled": bool(b.enabled), "created_at": db.now()}
    rows.append(row)
    _save_social(rows)
    _sync_upload_json()
    api_name = _try_api_name(b.platform, b.credentials or {})
    if api_name:
        row["name"] = api_name
        for a in rows:
            if a.get("id") == aid:
                a["name"] = api_name
                break
        _save_social(rows)
        _sync_upload_json()
    return row


@app.put("/api/social-accounts/{aid}")
def social_update(aid: str, b: SocialIn):
    rows = _load_social()
    for a in rows:
        if a.get("id") == aid:
            old = a.get("credentials") or {}
            if isinstance(old, str):
                try:
                    old = json.loads(old)
                except Exception:  # noqa: BLE001
                    old = {}
            creds = {k: v for k, v in (b.credentials or {}).items() if v and v != "•••"}
            a.update({"platform": b.platform, "name": b.name.strip()[:80] or a.get("name"),
                      "credentials": {**old, **creds},
                      "daily_quota": max(1, min(500, b.daily_quota)),
                      "enabled": bool(b.enabled)})
            _save_social(rows)
            _sync_upload_json()
            api_name = _try_api_name(a.get("platform"), a.get("credentials"))
            if api_name and api_name != a.get("name"):
                a["name"] = api_name
                _save_social(rows)
                _sync_upload_json()
            return a
    raise HTTPException(404, "akun tidak ada")


@app.delete("/api/social-accounts/{aid}")
def social_delete(aid: str):
    rows = _load_social()
    n = len(rows)
    rows = [a for a in rows if a.get("id") != aid]
    if len(rows) == n:
        raise HTTPException(404, "akun tidak ada")
    _save_social(rows)
    db.exec_("DELETE FROM upload_queue WHERE account_id=?", (aid,))
    db.exec_("DELETE FROM upload_accounts WHERE id=?", (aid,))
    _sync_upload_json()
    return {"ok": True}


# ---------------- Browser connect session (Playwright persistent) ----------------

_PW_CTX = {}   # account_id -> {"ctx": BrowserContext, "thread": Thread, "stop": Event}
_CONNECT_URLS = {
    "youtube": "https://studio.youtube.com",
    "facebook": "https://www.facebook.com",
    "instagram": "https://www.instagram.com",
    "tiktok": "https://www.tiktok.com/tiktokstudio/upload",
}


class ConnectIn(BaseModel):
    platform: str
    label: str = ""
    account_id: str = ""


@app.post("/api/social-accounts/connect-browser")
def connect_browser(b: ConnectIn):
    """Browser connect Playwright dinonaktifkan — pakai API token resmi."""
    raise HTTPException(400, "Koneksi browser dinonaktifkan. Isi API token / OAuth di form akun.")
    plat = (b.platform or "").strip().lower()
    if plat not in _CONNECT_URLS:
        raise HTTPException(400, "Platform tidak dikenal.")
    rows = _load_social()
    aid = (b.account_id or "").strip()
    row = next((a for a in rows if a.get("id") == aid), None) if aid else None
    if row is None:
        aid = db.new_id()
        row = {"id": aid, "platform": plat,
               "name": (b.label or plat).strip()[:80] or plat,
               "credentials": {"browser_session": "1"},
               "daily_quota": 20, "enabled": True,
               "connected": False, "created_at": db.now()}
        rows.append(row)
        _save_social(rows)
        _sync_upload_json()
    else:
        row["platform"] = plat
        if b.label.strip():
            row["name"] = b.label.strip()[:80]
        creds = row.get("credentials") or {}
        if isinstance(creds, str):
            try:
                creds = json.loads(creds)
            except Exception:  # noqa: BLE001
                creds = {}
        creds["browser_session"] = "1"
        row["credentials"] = creds
        row["connected"] = False
        _save_social(rows)
        _sync_upload_json()
    aid = row["id"]

    # hentikan sesi lama untuk akun yang sama bila masih hidup
    old = _PW_CTX.pop(aid, None)
    if old:
        try:
            old["stop"].set()
        except Exception:  # noqa: BLE001
            pass

    import threading as _th
    stop = threading.Event()

    def _run():
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            scheduler.log(None, "error", "Playwright belum terpasang: pip install playwright && playwright install chromium")
            _PW_CTX.pop(aid, None)
            return
        profile = config.DATA / "browser_profiles" / aid
        profile.mkdir(parents=True, exist_ok=True)
        try:
            with sync_playwright() as pw:
                ctx = pw.chromium.launch_persistent_context(str(profile), headless=False)
                _PW_CTX[aid] = {"ctx": ctx, "stop": stop}

                def _finish_connect(payload):
                    """Dipanggil dari banner browser: simpan akun Terhubung & tutup browser."""
                    try:
                        info = json.loads(payload) if isinstance(payload, str) else (payload or {})
                    except Exception:  # noqa: BLE001
                        info = {}
                    name = (info.get("name") or "").strip()[:80]
                    if not name:
                        name = f"Akun {plat.capitalize()} #{aid[-4:]}"
                    rows = _load_social()
                    for a in rows:
                        if a.get("id") == aid:
                            a["name"] = name
                            creds = a.get("credentials") or {}
                            if isinstance(creds, str):
                                try:
                                    creds = json.loads(creds)
                                except Exception:  # noqa: BLE001
                                    creds = {}
                            creds["browser_session"] = "1"
                            a["credentials"] = creds
                            a["connected"] = True
                            break
                    _save_social(rows)
                    _sync_upload_json()
                    scheduler.log(None, "info", f"Akun {plat} '{name}' terhubung dari banner browser.")
                    try:
                        stop.set()
                        ctx.close()
                    except Exception:  # noqa: BLE001
                        pass

                ctx.expose_function("crazyUploadFinishConnect", _finish_connect)
                ctx.add_init_script("""
(() => {
  const mount = () => {
    if (document.getElementById('cu-connect-banner')) return;
    const bar = document.createElement('div');
    bar.id = 'cu-connect-banner';
    bar.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;' +
      'display:flex;align-items:center;justify-content:center;gap:12px;' +
      'padding:10px 16px;background:linear-gradient(135deg,#0f172a,#1e293b);' +
      'color:#fff;font:600 13px/1.4 system-ui,sans-serif;box-shadow:0 4px 20px rgba(0,0,0,.4);';
    bar.innerHTML = '<span>CRAZY UPLOAD — Login ke akun Anda lalu klik tombol di samping untuk menghubungkan:</span>';
    const btn = document.createElement('button');
    btn.textContent = 'Hubungkan Akun Ini ke Aplikasi';
    btn.style.cssText = 'border:0;border-radius:8px;padding:8px 14px;cursor:pointer;' +
      'background:linear-gradient(135deg,#FBBF24,#D97706);color:#090D16;font-weight:700;font-size:13px;';
    btn.onclick = () => {
      let name = '';
      try {
        name = (document.querySelector('ytcp-account-button, #channel-name, [data-username], .username, header h1, h1') || {}).textContent || '';
      } catch (e) {}
      name = (name || document.title || '').trim().slice(0, 80);
      window.crazyUploadFinishConnect(JSON.stringify({ name, title: document.title, url: location.href }));
      btn.textContent = 'Tersambung!';
      btn.disabled = true;
    };
    bar.appendChild(btn);
    document.documentElement.appendChild(bar);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
  else mount();
})();
""")
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto(_CONNECT_URLS[plat], wait_until="domcontentloaded", timeout=60000)
                # tunggu sampai confirm-connect memanggil ctx.close() atau timeout 10 mnt
                deadline = time.time() + 600
                while time.time() < deadline and not stop.is_set():
                    if not ctx.pages:
                        break
                    time.sleep(1)
                try:
                    ctx.close()
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001
            scheduler.log(None, "error", f"Browser connect {plat} gagal: {exc}")
        finally:
            _PW_CTX.pop(aid, None)

    t = _th.Thread(target=_run, daemon=True, name=f"pw-connect-{aid}")
    _PW_CTX[aid] = {"ctx": None, "stop": stop, "thread": t}
    t.start()
    return {"ok": True, "account_id": aid, "platform": plat, "name": row.get("name")}


class ConfirmIn(BaseModel):
    account_id: str
    label: str = ""


@app.post("/api/social-accounts/confirm-connect")
def confirm_connect(b: ConfirmIn):
    """Tutup sesi browser dengan rapi lalu tandai akun Terhubung."""
    aid = b.account_id
    sess = _PW_CTX.get(aid)
    if sess:
        try:
            sess["stop"].set()
            ctx = sess.get("ctx")
            if ctx is not None:
                ctx.close()
        except Exception:  # noqa: BLE001
            pass
        _PW_CTX.pop(aid, None)
    rows = _load_social()
    found = False
    for a in rows:
        if a.get("id") == aid:
            if b.label.strip():
                a["name"] = b.label.strip()[:80]
            elif not str(a.get("name") or "").strip():
                a["name"] = f"Akun {str(a.get('platform') or 'account').capitalize()} #{aid[-4:]}"
            creds = a.get("credentials") or {}
            if isinstance(creds, str):
                try:
                    creds = json.loads(creds)
                except Exception:  # noqa: BLE001
                    creds = {}
            creds["browser_session"] = "1"
            a["credentials"] = creds
            a["connected"] = True
            found = True
            break
    if not found:
        raise HTTPException(404, "akun tidak ada")
    _save_social(rows)
    _sync_upload_json()
    scheduler.log(None, "info", f"Akun {a.get('platform')} '{a.get('name')}' berhasil dihubungkan.")
    return {"ok": True, "account": a}


def _api_display_name(platform: str, creds: dict) -> str:
    """Ambil nama akun asli via API resmi platform. Raise RuntimeError bila gagal."""
    import httpx
    creds = creds or {}
    if platform == "youtube":
        token = str(creds.get("access_token") or "").strip()
        if not token:
            import uploader as _up
            token = _up._yt_access_token(creds)  # refresh_token -> access_token
        r = httpx.get(
            "https://www.googleapis.com/youtube/v3/channels",
            params={"part": "snippet", "mine": "true"},
            headers={"Authorization": f"Bearer {token}"}, timeout=20)
        j = r.json() or {}
        items = j.get("items") or []
        if r.status_code != 200 or not items:
            raise RuntimeError(f"YouTube API menolak: {(j.get('error') or {}).get('message') or r.status_code}")
        return str((items[0].get("snippet") or {}).get("title") or "").strip()[:80]
    if platform in ("facebook", "instagram"):
        import uploader as _up
        merged = dict(_up._meta_defaults())
        merged.update({k: v for k, v in creds.items() if str(v or "").strip()})
        creds = merged
        base_url = f"https://graph.facebook.com/{_up.META_GRAPH}"
    else:
        base_url = "https://graph.facebook.com/v21.0"
    token = str(creds.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("Access token belum diisi.")
    if platform == "facebook":
        pid = str(creds.get("page_id") or "").strip()
        if not pid:
            raise RuntimeError("Page ID belum diisi.")
        r = httpx.get(f"{base_url}/{pid}", params={"fields": "name", "access_token": token}, timeout=20)
        j = r.json() or {}
        name = str(j.get("name") or "").strip()
        if r.status_code != 200 or not name:
            raise RuntimeError(f"Graph API Facebook menolak: {j.get('error', {}).get('message') or r.status_code}")
        return name[:80]
    if platform == "instagram":
        iid = str(creds.get("ig_user_id") or "").strip()
        # Resolve lewat relasi Halaman bila ig_user_id kosong.
        if not iid and creds.get("page_id"):
            try:
                rp = httpx.get(
                    f"{base_url}/{creds['page_id']}",
                    params={"fields": "instagram_business_account{id}",
                            "access_token": token}, timeout=20)
                iid = str(((rp.json() or {}).get("instagram_business_account") or {}).get("id") or "")
            except Exception:  # noqa: BLE001
                iid = ""
        if not iid:
            raise RuntimeError("Instagram User ID belum diisi / halaman tidak punya IG Business Account.")
        r = httpx.get(f"{base_url}/{iid}", params={"fields": "id,username,name", "access_token": token}, timeout=20)
        j = r.json() or {}
        name = str(j.get("name") or j.get("username") or "").strip()
        if r.status_code != 200 or not name:
            raise RuntimeError(f"Graph API Instagram menolak: {j.get('error', {}).get('message') or r.status_code}")
        return name[:80]
    if platform == "tiktok":
        import uploader as _up
        token = _up._tiktok_access_token(creds)
        return _up.tiktok_display_name(creds, token) or ""
    return ""


def _try_api_name(platform: str, creds) -> str:
    """Best-effort: nama via API; '' bila creds dict/string tidak lengkap."""
    if isinstance(creds, str):
        try:
            creds = json.loads(creds)
        except Exception:  # noqa: BLE001
            creds = {}
    if not isinstance(creds, dict):
        return ""
    try:
        return _api_display_name(platform, creds)
    except Exception:  # noqa: BLE001
        return ""


@app.post("/api/social-accounts/{aid}/detect-name")
def social_detect_name(aid: str):
    """Deteksi ulang nama channel/profil asli dari profil browser tersimpan."""
    import uploader as _up
    rows = _load_social()
    acc = next((a for a in rows if a.get("id") == aid), None)
    if not acc:
        raise HTTPException(404, "akun tidak ada")
    prof = str(acc.get("credentials", {}).get("profile_dir") or "") if isinstance(acc.get("credentials"), dict) else ""
    if not prof:
        # cari di upload_accounts
        row = db.one("SELECT credentials FROM upload_accounts WHERE id=?", (aid,))
        if row:
            try:
                prof = (json.loads(row["credentials"] or "{}") or {}).get("profile_dir", "")
            except Exception:  # noqa: BLE001
                prof = ""
    if not prof:
        prof = str(config.DATA / "browser_profiles" / f"social_{acc.get('platform')}")
    # 1) Nama asli via API resmi (token OAuth/Graph) — prioritas Metode 2.
    api_name = ""
    api_err = ""
    try:
        api_name = _api_display_name(acc.get("platform"), acc.get("credentials") or {})
    except Exception as exc:  # noqa: BLE001
        api_err = str(exc)[:200]
    if api_name:
        acc["name"] = api_name
        _save_social(rows)
        _sync_upload_json()
        scheduler.log(None, "info", f"Nama akun {acc.get('platform')} terdeteksi via API: {api_name}")
        return {"ok": True, "name": api_name, "via": "api"}
    # 2) Fallback: deteksi dari profil browser tersimpan (legacy).
    name = _up.detect_account_display_name(acc.get("platform"), prof)
    if name:
        acc["name"] = name
        _save_social(rows)
        _sync_upload_json()
        return {"ok": True, "name": name, "via": "browser"}
    return {"ok": False, "name": acc.get("name"), "error": api_err or "Nama belum terdeteksi."}


# ---------- sajikan UI statis agar bisa dibuka di browser biasa ----------
# Route API tetap didaftarkan lebih dulu sehingga tetap menang; mount ini
# hanya menangkap path yang belum punya route (/, /app.js, /style.css, dst).

@app.get("/web-info")
def web_info_self():
    # Mode browser: url kosong = origin yang sama; token untuk header API.
    return JSONResponse({"url": "", "token": TOKEN},
                        headers={"Cache-Control": "no-store"})


# ui/ bisa berada di root repo (backend/server.py) maupun root engine
# (engine/backend/server.py) — coba kedua kandidat.
_UI_CANDIDATES = [
    Path(__file__).resolve().parent.parent / "ui",
    Path(__file__).resolve().parent.parent.parent / "ui",
]
_UI_DIR = next((p for p in _UI_CANDIDATES if p.is_dir()), None)
if _UI_DIR:
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=_UI_DIR, html=True), name="ui-static")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    args = ap.parse_args()
    import uvicorn
    scheduler.start()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
