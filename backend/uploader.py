"""Eksekutor upload ke YouTube / TikTok / Instagram / Facebook.

Kredensial disimpan per akun di upload_accounts.credentials (JSON):
- youtube:     {"client_id","client_secret","refresh_token"}  -> OAuth2 Google
- tiktok:      {"access_token"}                               -> Content Posting API
- instagram:   {"access_token","ig_user_id"}                  -> Graph API Reels
- facebook:    {"access_token","page_id"}                     -> Graph API Reels

Setiap fungsi mengembalikan URL video publik atau raise RuntimeError
pesan yang ramah-user (ditampilkan di dashboard antrean).
"""
import json
import re
import time
from pathlib import Path

import httpx

API_TIMEOUT = httpx.Timeout(120, connect=20)

# Progress upload real-time per queue job_id: {"pct": 0-100, "label": str}.
# Dibaca endpoint /upload/queue; dibersihkan scheduler setelah job selesai/gagal.
PROGRESS: dict[str, dict] = {}


def _j(r) -> dict:
    """Parse JSON response dengan aman — body kosong/error page -> {}."""
    try:
        return r.json() or {}
    except Exception:  # noqa: BLE001
        return {}


def _prog(jid: str, pct: int, label: str = ""):
    """Update progress job — milestone + persen, selalu di-clamp 0-100."""
    if not jid:
        return
    PROGRESS[jid] = {"pct": max(0, min(100, int(pct))), "label": str(label or "")[:80]}

META_GRAPH = "v27.0"


def _meta_defaults() -> dict:
    """Kredensial Meta default: settings['meta'] di DB, ditimpa env .env.
    Urutan prioritas saat upload: kredensial akun > settings.meta > env."""
    out = {}
    try:
        import db
        m = (db.get_settings().get("meta") or {})
        out = {k: str(v or "").strip() for k, v in m.items()}
    except Exception:  # noqa: BLE001
        pass
    import os
    env_map = {
        "page_id": "META_PAGE_ID", "ig_id": "META_IG_ID",
        "access_token": "META_PAGE_ACCESS_TOKEN",
    }
    for k, ev in env_map.items():
        v = os.environ.get(ev, "").strip()
        if v:
            out[k] = v
    return out


def _merged_creds(account, platform) -> dict:
    """Kredensial akun digabung di atas default Meta (settings/.env)."""
    creds = _creds(account)
    if platform in ("facebook", "instagram"):
        base = _meta_defaults()
        merged = dict(base)
        merged.update({k: v for k, v in creds.items() if str(v or "").strip()})
        return merged
    return creds


def _creds(account) -> dict:
    try:
        return json.loads(account.get("credentials") or "{}")
    except json.JSONDecodeError:
        return {}


def _need(creds: dict, *keys):
    missing = [k for k in keys if not str(creds.get(k) or "").strip()]
    if missing:
        raise RuntimeError(
            "Kredensial belum lengkap untuk akun ini. Buka Jadwal & Auto Upload > Akun, "
            f"isi field: {', '.join(missing)}."
        )


def _meta(job, platform):
    title = (job.get("title") or "Klipping Klipku").strip()[:100]
    desc = (job.get("description") or "").strip()
    tags_raw = (job.get("hashtags") or "").strip()
    tags = [t.lstrip("#").strip() for t in tags_raw.replace(",", " ").split() if t.strip()]
    caption = desc
    if tags:
        caption = (caption + "\n\n" if caption else "") + " ".join("#" + t for t in tags)
    return title, desc, tags, caption[:2200]


def _check_file(job):
    p = Path(job.get("video_path") or "")
    if not p.is_file():
        raise RuntimeError("File video belum dirender / tidak ditemukan. Render klip dulu.")
    return p


def _sched_local(job) -> "datetime | None":
    """Parse scheduled_at (ISO lokal naive) -> datetime lokal; None bila kosong."""
    from datetime import datetime
    raw = str((job or {}).get("scheduled_at") or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _sched_utc_iso(job) -> str:
    """scheduled_at lokal -> ISO 8601 UTC (format publishAt YouTube)."""
    dt = _sched_local(job)
    if dt is None:
        return ""
    from datetime import timezone
    if dt.tzinfo is None:
        dt = dt.astimezone()  # naive -> waktu lokal sistem
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sched_unix(job) -> int:
    """scheduled_at lokal -> Unix timestamp UTC (Meta scheduled_publish_time)."""
    dt = _sched_local(job)
    if dt is None:
        return 0
    from datetime import timezone
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return int(dt.astimezone(timezone.utc).timestamp())


# ---------------- YouTube (Data API v3, resumable upload) ----------------

def _yt_access_token(creds: dict) -> str:
    if creds.get("access_token"):
        return str(creds["access_token"]).strip()
    _need(creds, "client_id", "client_secret", "refresh_token")
    r = httpx.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": creds["client_id"], "client_secret": creds["client_secret"],
            "refresh_token": creds["refresh_token"], "grant_type": "refresh_token",
        },
        timeout=API_TIMEOUT,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Token YouTube kedaluwarsa/ditolak: {r.text[:200]}")
    return r.json()["access_token"]


def upload_youtube(job, account) -> str:
    creds = _creds(account)
    _need(creds, "refresh_token", "client_id", "client_secret")
    video = _check_file(job)
    title, desc, tags, _ = _meta(job, "youtube")
    token = _yt_access_token(creds)
    size = video.stat().st_size
    # Cloud schedule: upload SEKARANG sebagai private + publishAt -> YouTube
    # yang merilis otomatis sesuai jadwal walau aplikasi sudah ditutup.
    pub_at = _sched_utc_iso(job)
    status = {"selfDeclaredMadeForKids": False}
    publish_future = False
    if pub_at:
        try:
            from datetime import datetime as _dtt, timezone as _tz, timedelta as _tdl
            pdt = _dtt.strptime(pub_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=_tz.utc)
            publish_future = pdt > _dtt.now(_tz.utc) + _tdl(minutes=2)
        except Exception:  # noqa: BLE001
            publish_future = True
    if pub_at and publish_future:
        status["privacyStatus"] = "private"
        status["publishAt"] = pub_at
    else:
        status["privacyStatus"] = "public"
    body = {
        "snippet": {"title": title, "description": desc, "tags": tags[:30], "categoryId": "22"},
        "status": status,
    }
    # Upload resumable via googleapiclient, chunk 1 MB — progress nyata
    # dilaporkan ke PROGRESS[job_id] untuk progress bar live di UI.
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    jid = str(job.get("id") or "")
    _prog(jid, 5, "Menyiapkan upload…")
    if creds.get("refresh_token"):
        gcred = Credentials(
            None, refresh_token=str(creds["refresh_token"]).strip(),
            client_id=str(creds.get("client_id") or "").strip(),
            client_secret=str(creds.get("client_secret") or "").strip(),
            token_uri="https://oauth2.googleapis.com/token")
    else:
        gcred = Credentials(token)
    yt = build("youtube", "v3", credentials=gcred, cache_discovery=False)
    media = MediaFileUpload(str(video), chunksize=1024 * 1024,
                            resumable=True, mimetype="video/mp4")
    request = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        status, response = request.next_chunk()
        if status is not None:
            _prog(jid, 10 + min(85, int(status.progress() * 85)), "Mengupload ke YouTube…")
    _prog(jid, 98, "Memfinalkan…")
    if jid:
        PROGRESS[jid] = {"pct": 100, "label": "Selesai"}
    vid = (response or {}).get("id", "")
    url = f"https://www.youtube.com/watch?v={vid}" if vid else "https://www.youtube.com"
    return url, bool(pub_at and publish_future)


# ---------------- TikTok (Login Kit OAuth + Content Posting API) ----------------

TIKTOK_AUTHORIZE = "https://www.tiktok.com/v2/auth/authorize/"
TIKTOK_TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
TIKTOK_USERINFO = "https://open.tiktokapis.com/v2/user/info/"


def _tt_client(creds: dict) -> tuple:
    """(client_key, client_secret) — akun dulu, lalu env TIKTOK_*."""
    import os
    ck = str(creds.get("client_key") or os.environ.get("TIKTOK_CLIENT_KEY") or "").strip()
    cs = str(creds.get("client_secret") or os.environ.get("TIKTOK_CLIENT_SECRET") or "").strip()
    return ck, cs


def _tiktok_access_token(creds: dict, account: dict | None = None) -> str:
    """Access token TikTok; auto-refresh via refresh_token bila expired/hampir habis.
    Token hasil refresh langsung ditulis balik ke upload_accounts."""
    token = str(creds.get("access_token") or "").strip()
    try:
        exp = float(creds.get("expires_at") or 0)
    except (TypeError, ValueError):
        exp = 0.0
    # refresh 5 menit sebelum expired; tanpa expires_at diasumsikan masih valid
    # bila access_token ada (token sandbox bisa dicek manual).
    if token and (not exp or time.time() < exp - 300):
        return token
    ck, cs = _tt_client(creds)
    rt = str(creds.get("refresh_token") or "").strip()
    if not (ck and cs and rt):
        if token:
            return token
        raise RuntimeError(
            "Kredensial TikTok belum lengkap. Klik 'API / OAuth' pada akun TikTok "
            "lalu 'Hubungkan TikTok (OAuth)' — butuh Client Key & Client Secret app.")
    r = httpx.post(TIKTOK_TOKEN_URL, data={
        "client_key": ck, "client_secret": cs,
        "grant_type": "refresh_token", "refresh_token": rt,
    }, timeout=API_TIMEOUT)
    j = _j(r)
    data = j.get("data") or {}
    new_token = str(j.get("access_token") or data.get("access_token") or "").strip()
    if r.status_code != 200 or not new_token:
        raise RuntimeError(f"Refresh token TikTok ditolak: {r.text[:400]}")
    creds["access_token"] = new_token
    new_rt = str(j.get("refresh_token") or data.get("refresh_token") or "").strip()
    if new_rt:
        creds["refresh_token"] = new_rt
    exp_in = j.get("expires_in") or data.get("expires_in")
    try:
        creds["expires_at"] = time.time() + float(exp_in or 86400)
    except (TypeError, ValueError):
        pass
    if account and account.get("id"):
        try:
            import db
            row = db.one("SELECT credentials FROM upload_accounts WHERE id=?", (account["id"],))
            merged = json.loads((row or {}).get("credentials") or "{}")
            merged.update({k: creds[k] for k in
                           ("access_token", "refresh_token", "expires_at") if k in creds})
            db.update("upload_accounts", account["id"], {"credentials": json.dumps(merged)})
        except Exception:  # noqa: BLE001
            pass
    return new_token


def tiktok_display_name(creds: dict, token: str) -> str:
    """Ambil display_name akun TikTok via Login Kit user.info.basic."""
    r = httpx.get(TIKTOK_USERINFO,
                  params={"fields": "open_id,display_name,username"},
                  headers={"Authorization": f"Bearer {token}"}, timeout=API_TIMEOUT)
    j = _j(r)
    user = (j.get("data") or {}).get("user") or {}
    if r.status_code != 200 or not user:
        raise RuntimeError(f"TikTok user info gagal: {r.text[:300]}")
    return str(user.get("display_name") or user.get("username") or "").strip()[:80]


def upload_tiktok(job, account) -> str:
    creds = _creds(account)
    video = _check_file(job)
    title, _, _, caption = _meta(job, "tiktok")
    token = _tiktok_access_token(creds, account)
    jid = str(job.get("id") or "")
    _prog(jid, 5, "Menyiapkan upload…")
    size = video.stat().st_size
    chunk = min(size, 64 * 1024 * 1024)
    # Endpoint inbox = upload ke Draft/Inbox (scope video.upload).
    # /v2/post/publish/video/init/ adalah Direct Post (butuh video.publish) —
    # memakainya menghasilkan 401 scope_not_authorized.
    init_url = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"}
    body = {
        "post_info": {
            "title": caption[:2200],
            "privacy_level": "PUBLIC_TO_EVERYONE",
            "disable_duet": False, "disable_comment": False, "disable_stitch": False,
        },
        "source_info": {"source": "FILE_UPLOAD", "video_size": size,
                        "chunk_size": chunk, "total_chunk_count": 1},
    }
    r = httpx.post(init_url, headers=headers, json=body, timeout=API_TIMEOUT)
    data = _j(r).get("data") or {}
    # App sandbox/unaudited sering menolak privacy_level — fallback ke
    # post_info minimal agar video tetap masuk Draft/Inbox TikTok.
    if r.status_code != 200 or data.get("error", {}).get("code") not in (None, "ok"):
        minimal = {"post_info": {"title": caption[:2200]},
                   "source_info": body["source_info"]}
        r2 = httpx.post(init_url, headers=headers, json=minimal, timeout=API_TIMEOUT)
        d2 = _j(r2).get("data") or {}
        if r2.status_code == 200 and d2.get("upload_url"):
            r, data = r2, d2
        else:
            blob = f"{r.text[:400]} {r2.text[:400]}"
            if "scope_not_authorized" in blob or "not authorize the scope" in blob:
                raise RuntimeError(
                    "Token TikTok tidak memiliki scope video.upload. "
                    "Klik 'Hubungkan TikTok (OAuth Login Kit)' lagi dan setujui semua izin, "
                    "lalu pastikan produk Content Posting API + scope video.upload aktif di TikTok Developer Portal.")
            raise RuntimeError(f"TikTok init upload gagal: {r.text[:800]}")
    upload_url, publish_id = data.get("upload_url"), data.get("publish_id")
    if not upload_url:
        raise RuntimeError("TikTok tidak mengembalikan upload_url.")
    _prog(jid, 15, "Mengupload video…")
    # TikTok chunked upload mewajibkan header Content-Range per chunk —
    # tanpa itu server membalas 416 Range Not Satisfiable.
    with open(video, "rb") as f:
        payload = f.read()
    up = httpx.put(upload_url, content=payload, headers={
        "Content-Type": "video/mp4",
        "Content-Range": f"bytes 0-{len(payload) - 1}/{len(payload)}",
    }, timeout=httpx.Timeout(600, connect=20))
    if up.status_code >= 400:
        raise RuntimeError(f"Upload chunk TikTok gagal (HTTP {up.status_code}): {up.text[:300]}")
    _prog(jid, 90, "Memverifikasi di TikTok…")
    # poll status singkat
    for i in range(6):
        time.sleep(5)
        _prog(jid, 90 + min(8, i), "Memverifikasi di TikTok…")
        st = httpx.get(
            "https://open.tiktokapis.com/v2/post/publish/status/fetch/",
            params={"publish_id": publish_id},
            headers={"Authorization": f"Bearer {token}"}, timeout=API_TIMEOUT,
        )
        # Response bisa kosong/non-JSON — jangan crash, anggap masih diproses.
        sj = (_j(st).get("data") or {}) if st.status_code == 200 else {}
        status = (sj.get("status") or "").upper()
        if status == "PUBLISH_COMPLETE" or status == "SUCCESS":
            _prog(jid, 100, "Selesai — cek Draft/Inbox TikTok")
            return "https://www.tiktok.com/", False
        if status in ("FAILED", "FAIL"):
            raise RuntimeError(f"TikTok menolak video: {sj.get('fail_reason') or sj.get('error') or status}")
    _prog(jid, 98, "Dikirim — diproses TikTok")
    return "https://www.tiktok.com/  (upload diterima, masuk Draft/Inbox — sedang diproses TikTok)", False


# ---------------- Instagram Reels (Graph API, resumable rupload) ----------------

def upload_instagram(job, account) -> str:
    creds = _merged_creds(account, "instagram")
    _need(creds, "access_token")
    video = _check_file(job)
    _, _, _, caption = _meta(job, "instagram")
    token = str(creds["access_token"]).strip()
    ig_id = str(creds.get("ig_user_id") or "").strip()
    jid = str(job.get("id") or "")
    _prog(jid, 5, "Menyiapkan container…")
    base = f"https://graph.facebook.com/{META_GRAPH}"
    # Resolve IG Business Account lewat relasi Halaman bila ig_user_id kosong.
    if not ig_id and creds.get("page_id"):
        try:
            rp = httpx.get(f"{base}/{creds['page_id']}",
                           params={"fields": "instagram_business_account{id}",
                                   "access_token": token}, timeout=API_TIMEOUT)
            ig_id = str(((rp.json() or {}).get("instagram_business_account") or {}).get("id") or "")
        except Exception:  # noqa: BLE001
            ig_id = ""
    if not ig_id:
        raise RuntimeError("Instagram User ID belum diisi dan halaman tidak punya IG Business Account.")
    size = video.stat().st_size
    r = httpx.post(
        f"{base}/{ig_id}/media",
        data={"media_type": "REELS", "upload_type": "resumable", "caption": caption,
              "access_token": token},
        timeout=API_TIMEOUT,
    )
    j = r.json() or {}
    if r.status_code != 200 or not j.get("uri"):
        raise RuntimeError(f"Instagram media container gagal: {r.text[:800]}")
    container_id, uri = j["id"], j["uri"]
    _prog(jid, 15, "Mengupload video…")
    with open(video, "rb") as f:
        up = httpx.post(uri, content=f.read(),
                        headers={"Authorization": f"OAuth {token}", "offset": "0",
                                 "file_size": str(size), "Content-Type": "application/octet-stream"},
                        timeout=httpx.Timeout(600, connect=20))
    if up.status_code >= 400:
        raise RuntimeError(f"Upload video Instagram gagal (HTTP {up.status_code}): {up.text[:800]}")
    # Tunggu container selesai diproses Meta (status_code FINISHED)
    # sebelum publish — wajib untuk Reels API.
    for i in range(30):
        time.sleep(5)
        _prog(jid, 60 + min(30, i), "Memproses di Instagram…")
        st = httpx.get(f"{base}/{container_id}",
                       params={"fields": "status_code,status", "access_token": token},
                       timeout=API_TIMEOUT)
        sj = st.json() or {}
        code = str(sj.get("status_code") or "").upper()
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(
                f"Instagram memproses video gagal: {(sj.get('status') or {}).get('error_message') or code}")
    else:
        raise RuntimeError("Instagram container belum selesai diproses (timeout 150 dtk). Coba lagi.")
    _prog(jid, 95, "Memublikasikan…")
    pub = httpx.post(f"{base}/{ig_id}/media_publish",
                     data={"creation_id": container_id, "access_token": token}, timeout=API_TIMEOUT)
    pj = pub.json() or {}
    if pub.status_code != 200 or not pj.get("id"):
        raise RuntimeError(f"Instagram publish gagal: {pub.text[:800]}")
    _prog(jid, 100, "Selesai")
    media_id = str(pj.get("id") or "")
    url = f"https://www.instagram.com/reel/{media_id}/" if media_id else "https://www.instagram.com/"
    return url, False


# ---------------- Facebook Reels (Graph API video_reels) ----------------

def upload_facebook(job, account) -> str:
    creds = _merged_creds(account, "facebook")
    _need(creds, "access_token", "page_id")
    video = _check_file(job)
    title, desc, _, caption = _meta(job, "facebook")
    token = str(creds["access_token"]).strip()
    page_id = str(creds["page_id"]).strip()
    jid = str(job.get("id") or "")
    _prog(jid, 5, "Menyiapkan upload…")
    base = f"https://graph.facebook.com/{META_GRAPH}"
    size = video.stat().st_size
    r = httpx.post(
        f"{base}/{page_id}/video_reels",
        data={"upload_phase": "start", "access_token": token},
        timeout=API_TIMEOUT,
    )
    j = r.json() or {}
    if r.status_code != 200 or not j.get("upload_url"):
        msg = f"Facebook Reels init gagal: {r.text[:800]}"
        if "Cannot call API for app" in r.text or '"code":200' in r.text or '"code": 200' in r.text:
            msg += (" — Page Access Token Facebook sudah kedaluwarsa/dicabut. "
                    "Buat token baru di Meta for Developers lalu tempel di Pengaturan → Media Sosial.")
        elif '"code":190' in r.text:
            msg += " — Access token tidak valid. Periksa token di Pengaturan → Media Sosial."
        raise RuntimeError(msg)
    video_id, uri = j.get("video_id"), j["upload_url"]
    _prog(jid, 15, "Mengupload video…")
    with open(video, "rb") as f:
        up = httpx.post(uri, content=f.read(),
                        headers={"Authorization": f"OAuth {token}", "offset": "0",
                                 "file_size": str(size),
                                 "Content-Type": "application/octet-stream"},
                        timeout=httpx.Timeout(600, connect=20))
    if up.status_code >= 400:
        raise RuntimeError(f"Upload video Facebook gagal (HTTP {up.status_code}): {up.text[:800]}")
    # Cloud schedule: coba jadwalkan di server Meta (scheduled_publish_time,
    # unix timestamp). Bila API menolak, fallback terbit langsung.
    _prog(jid, 90, "Memfinalkan…")
    sched_ts = _sched_unix(job)
    fin_data = {"upload_phase": "finish", "video_id": video_id,
                "description": caption[:2200], "access_token": token}
    remote = False
    if sched_ts:
        fin = httpx.post(
            f"{base}/{page_id}/video_reels",
            data={**fin_data, "video_state": "SCHEDULED",
                  "scheduled_publish_time": str(sched_ts)},
            timeout=API_TIMEOUT,
        )
        remote = fin.status_code == 200
        if not remote:
            fin = httpx.post(
                f"{base}/{page_id}/video_reels",
                data={**fin_data, "video_state": "PUBLISHED"},
                timeout=API_TIMEOUT,
            )
    else:
        fin = httpx.post(
            f"{base}/{page_id}/video_reels",
            data={**fin_data, "video_state": "PUBLISHED"},
            timeout=API_TIMEOUT,
        )
    if fin.status_code != 200:
        raise RuntimeError(f"Facebook Reels publish gagal: {fin.text[:800]}")
    _prog(jid, 100, "Selesai")
    url = f"https://www.facebook.com/{page_id}/videos/{video_id}" if video_id else "https://www.facebook.com/"
    return url, remote


UPLOADERS = {
    "youtube": upload_youtube,
    "tiktok": upload_tiktok,
    "instagram": upload_instagram,
    "facebook": upload_facebook,
}




# ---------------- Deteksi nama akun/profil dari profil browser ----------

def _chrome_exe() -> str | None:
    import os
    cands = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for c in cands:
        if c and Path(c).is_file():
            return c
    return None


def _profile_dir(account) -> Path:
    creds = _creds(account)
    custom = str(creds.get("profile_dir") or "").strip()
    if custom:
        p = Path(custom)
        if not p.is_absolute():
            import config
            p = config.DATA / "browser_profiles" / custom
    else:
        import config
        p = config.DATA / "browser_profiles" / str(account.get("id") or "default")
    return p


def _prefs_account_name(prefs_file: Path) -> str:
    try:
        if not prefs_file.is_file():
            return ""
        data = json.loads(prefs_file.read_text(encoding="utf-8", errors="ignore"))
        infos = (data.get("account_info") or [])
        if infos:
            full = str(infos[0].get("full_name") or "").strip()
            if full:
                return full
            email = str(infos[0].get("email") or "").strip()
            if email:
                return email.split("@")[0]
    except Exception:  # noqa: BLE001
        pass
    return ""


def _name_from_preferences(profile: Path) -> str:
    """Ambil full_name/email Google dari Preferences profil akun + profil default."""
    name = ""
    for rel in ("Default/Preferences", "Preferences"):
        name = _prefs_account_name(profile / rel)
        if name:
            return name
    # profil Chrome/Edge default Windows (tempat user benar-benar login sekarang)
    import os
    local = os.environ.get("LOCALAPPDATA", "")
    for base in (
        Path(local) / "Google" / "Chrome" / "User Data",
        Path(local) / "Microsoft" / "Edge" / "User Data",
    ):
        for prof in ("Default", "Profile 1", "Profile 2"):
            name = _prefs_account_name(base / prof / "Preferences")
            if name:
                return name
    return ""


def _has_session(profile: Path) -> bool:
    if profile is None:
        return False
    return any((profile / rel).exists() for rel in (
        "Default/Network/Cookies", "Default/Cookies", "Network/Cookies", "Cookies"))


def _effective_profile(profile: Path):
    """Pakai profil akun bila punya sesi; selain itu profil Chrome default."""
    if _has_session(profile):
        return profile
    import os
    local = os.environ.get("LOCALAPPDATA", "")
    fallback = Path(local) / "Google" / "Chrome" / "User Data" / "Default"
    for base in (
        fallback,
        Path(local) / "Microsoft" / "Edge" / "User Data" / "Default",
    ):
        if _has_session(base):
            return base
    return profile or fallback


def _headless_dom(profile: Path, url: str, timeout: int = 40) -> str:
    """Dump DOM halaman via Chrome headless dengan profil yang sama (best-effort)."""
    import subprocess, tempfile
    exe = _chrome_exe()
    if not exe or not profile.is_dir():
        return ""
    # jangan jalankan bila profil sedang dipakai Chrome lain (lock)
    if (profile / "SingletonLock").exists() or (profile / "lockfile").exists():
        return ""
    tmp = Path(tempfile.gettempdir()) / f"cu-dom-{abs(hash(url))}.html"
    try:
        subprocess.run(
            [exe, f"--user-data-dir={profile}", "--headless=new", "--no-first-run",
             "--disable-gpu", "--dump-dom", f"--virtual-time-budget=15000", url],
            stdout=open(tmp, "w", encoding="utf-8", errors="ignore"),
            stderr=subprocess.DEVNULL, timeout=timeout, check=False)
        return tmp.read_text(encoding="utf-8", errors="ignore") if tmp.is_file() else ""
    except Exception:  # noqa: BLE001
        return ""
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass


def _clean_name(raw: str, platform: str) -> str:
    n = re.sub(r"\s+", " ", (raw or "")).strip(" -–—|@#")
    for suf in (" - YouTube Studio", " - YouTube", " | Facebook", " - Facebook",
                " • Instagram", " - Instagram", " | TikTok", " - TikTok"):
        if n.endswith(suf):
            n = n[: -len(suf)]
    low = n.lower()
    generic = {"youtube", "studio", "facebook", "instagram", "tiktok",
               "youtube studio", "dasbor channel", "channel dashboard",
               "konten channel", "channel content", "beranda youtube",
               "youtube creator studio", "creator studio",
               "before you continue to youtube", "before you continue",
               "(20+) facebook", "facebook - log in or sign up"}
    if low in generic or low.startswith("log in") or low.startswith("masuk"):
        return ""
    return n[:80]




def _chrome_user_data_dirs() -> list:
    import os
    local = os.environ.get("LOCALAPPDATA", "")
    out = []
    for base in (
        Path(local) / "Google" / "Chrome" / "User Data",
        Path(local) / "Microsoft" / "Edge" / "User Data",
    ):
        if base.is_dir():
            out.append(base)
    return out


def _name_from_local_state() -> str:
    """Baca gaia_name/name dari Local State -> profile.info_cache (tanpa kunci DB)."""
    for base in _chrome_user_data_dirs():
        f = base / "Local State"
        try:
            if not f.is_file():
                continue
            data = json.loads(f.read_text(encoding="utf-8", errors="ignore"))
            cache = (data.get("profile") or {}).get("info_cache") or {}
            # prioritaskan profil yang sedang aktif/terakhir dipakai
            order = sorted(cache.items(), key=lambda kv: -(kv[1].get("active_time") or 0))
            for _key, info in order:
                name = str(info.get("gaia_name") or info.get("name") or "").strip()
                if name:
                    return name[:80]
        except Exception:  # noqa: BLE001
            continue
    return ""




def _chrome_window_titles() -> list:
    """Judul jendela Chrome/Edge yang sedang terbuka (PowerShell, ringan)."""
    import subprocess
    ps = ("Get-Process chrome,msedge -ErrorAction SilentlyContinue | "
          "Where-Object { $_.MainWindowTitle -ne '' } | "
          "Select-Object -ExpandProperty MainWindowTitle")
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=10)
        return [t.strip() for t in (r.stdout or "").splitlines() if t.strip()]
    except Exception:  # noqa: BLE001
        return []


def _name_from_window_titles(platform: str) -> str:
    """Ekstrak nama halaman dari judul jendela browser aktif."""
    plat = (platform or "").lower()
    suffixes = (" - Google Chrome", " - Google Chrome", " - Microsoft Edge", " - Chromium")
    marks = {"facebook": ("facebook",), "youtube": ("youtube", "studio"),
             "instagram": ("instagram",), "tiktok": ("tiktok",)}
    keys = marks.get(plat, ())
    for raw in _chrome_window_titles():
        t = raw.strip()
        for suf in suffixes:
            if t.endswith(suf):
                t = t[: -len(suf)]
        # bersihkan awalan notifikasi "(12) " dan akhiran platform
        t = re.sub(r"^\(\d+\)\s*", "", t)
        t = re.sub(r"\s*[-–—|]\s*(Facebook|YouTube( Studio)?|Instagram|TikTok)\s*$",
                   "", t, flags=re.IGNORECASE).strip()
        if not t:
            continue
        low = t.lower()
        if any(k in low for k in keys) and low not in ("facebook", "youtube", "instagram", "tiktok"):
            # judul masih nama platform generik -> lewati
            continue
        if plat == "facebook" and low in ("facebook", "log in", "masuk"):
            continue
        c = _clean_name(t, plat)
        if c:
            return c
    return ""


def _fb_public_name(slug: str) -> str:
    """Ambil og:title halaman profil publik facebook.com/<slug> (HTTP ringan)."""
    try:
        import httpx
        r = httpx.get(f"https://www.facebook.com/{slug}",
                      headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                      timeout=15, follow_redirects=True)
        m = re.search(r'property="og:title"\s+content="([^"]{2,80})"', r.text or "")
        if m:
            t = re.sub(r"\s*[-–—|]\s*Facebook\s*$", "", m.group(1), flags=re.IGNORECASE).strip()
            if t and t.lower() not in ("facebook", "log in"):
                return t[:80]
        m = re.search(r'"name"\s*:\s*"([^"]{2,80})"', r.text or "")
        if m:
            return _clean_name(m.group(1), "facebook") or ""
    except Exception:  # noqa: BLE001
        pass
    # fallback: slug -> Title Case rapi
    pretty = slug.replace(".", " ").replace("_", " ").replace("-", " ").strip().title()
    return pretty[:80] if pretty else ""


def _facebook_name_from_history() -> str:
    """Salin History SQLite SEMUA profil Chrome ke temp (hindari lock),
    ambil judul halaman facebook.com terbaru yang berbentuk nama profil."""
    import shutil, sqlite3, tempfile
    for base in _chrome_user_data_dirs():
        profs = [d for d in base.iterdir()
                 if d.is_dir() and (d.name == "Default" or d.name.startswith("Profile "))]
        profs.sort(key=lambda d: (d.name != "Default", d.name))
        for prof in profs:
            hist = prof / "History"
            if not hist.is_file():
                continue
            tmp = Path(tempfile.gettempdir()) / f"cu-hist-{prof.name.replace(' ', '_')}.db"
            try:
                shutil.copy2(hist, tmp)
                for ext in ("-wal", "-shm"):
                    side = Path(str(hist) + ext)
                    if side.is_file():
                        shutil.copy2(side, Path(str(tmp) + ext))
                con = sqlite3.connect(str(tmp))
                try:
                    rows = con.execute(
                        "SELECT url, title FROM urls WHERE "
                        "(url LIKE 'https://www.facebook.com/%' OR url LIKE 'https://facebook.com/%' "
                        "OR url LIKE 'https://m.facebook.com/%') "
                        "ORDER BY last_visit_time DESC LIMIT 60").fetchall()
                finally:
                    con.close()
                bad = {"me", "login", "watch", "groups", "events", "marketplace", "gaming",
                       "help", "policies", "privacy", "terms", "settings", "notifications",
                       "reel", "reels", "photo", "photo.php", "hashtag", "pages",
                       "friends", "business", "feed", "home.php", "bookmarks", "saved"}
                for url, title in rows:
                    t = re.sub(r"\s+", " ", (title or "")).strip()
                    t = re.sub(r"^\(\d+\)\s*", "", t)
                    t = re.sub(r"\s*[-–—|]\s*(Facebook|Facebook \(\d+\))\s*$", "", t,
                               flags=re.IGNORECASE).strip()
                    generic = not t or t.lower() in ("facebook", "log in", "masuk", "notifications")
                    # judul profil spesifik -> langsung pakai
                    if not generic:
                        return t[:80]
                    # title generik: coba segmen URL profil / profile.php?id=
                    if "profile.php?id=" in (url or ""):
                        m_id = re.search(r"profile\.php\?id=(\d+)", url or "")
                        return f"Facebook Profile {m_id.group(1)}" if m_id else "Facebook Profile"
                    m2 = re.search(r"facebook\.com/([A-Za-z0-9_.\-]{3,60})", url or "")
                    seg = (m2.group(1) if m2 else "").split("?")[0].lower()
                    if seg and seg not in bad and not seg.isdigit():
                        # slug -> nama terbaca via halaman publik / Title Case
                        pub = _fb_public_name(seg)
                        if pub:
                            return pub
            except Exception:  # noqa: BLE001
                continue
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
    return ""


def _yt_channel_name(channel_id: str) -> str:
    """Nama channel asli dari channel_id: RSS feed resmi -> channel page JSON."""
    import urllib.request
    ua = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 Chrome/124 Safari/537.36",
          "Accept-Language": "en-US,en;q=0.9"}
    # 1) RSS feed resmi — tanpa cookie wall, selalu ada <author><name>
    try:
        req = urllib.request.Request(
            f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}",
            headers=ua)
        with urllib.request.urlopen(req, timeout=15) as r:
            xml = r.read(200_000).decode("utf-8", "ignore")
        m = re.search(r"<author>\s*<name>([^<]{2,100})</name>", xml)
        if m:
            t = _clean_name(m.group(1).strip(), "youtube")
            if t:
                return t
        m = re.search(r"<title>([^<]{2,100})</title>", xml)
        if m:
            t = _clean_name(re.sub(r"\s*-\s*YouTube\s*$", "", m.group(1)).strip(), "youtube")
            if t:
                return t
    except Exception:  # noqa: BLE001
        pass
    # 2) Halaman channel dengan CONSENT cookie -> channelMetadataRenderer
    try:
        req = urllib.request.Request(
            f"https://www.youtube.com/channel/{channel_id}?hl=id",
            headers={**ua, "Cookie": "CONSENT=YES+1"})
        with urllib.request.urlopen(req, timeout=15) as r:
            html = r.read(500_000).decode("utf-8", "ignore")
        for pat in (r'"channelMetadataRenderer"\s*:\s*\{[^}]*"title"\s*:\s*"([^"]{2,100})"',
                    r'"ownerChannelName"\s*:\s*"([^"]{2,100})"',
                    r'property="og:title"\s+content="([^"]{2,100})"',
                    r"<title>([^<]{2,100})</title>"):
            m = re.search(pat, html)
            if m:
                t = _clean_name(m.group(1), "youtube")
                if t:
                    return t
    except Exception:  # noqa: BLE001
        pass
    return ""


def _yt_public_name(url: str) -> str:
    """Ambil nama channel dari halaman publik YouTube via og:title/<title>."""
    try:
        import urllib.request
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                       "AppleWebKit/537.36 Chrome/124 Safari/537.36",
                          "Accept-Language": "en-US,en;q=0.9"})
        with urllib.request.urlopen(req, timeout=15) as r:
            html = r.read(400_000).decode("utf-8", "ignore")
        for pat in (r'property="og:title"\s+content="([^"]{2,100})"',
                    r'"title"\s*:\s*"([^"]{2,100})"',
                    r"<title>([^<]{2,100})</title>"):
            m = re.search(pat, html)
            if m:
                t = _clean_name(m.group(1), "youtube")
                if t:
                    return t
    except Exception:  # noqa: BLE001
        pass
    return ""


def _youtube_name_from_history() -> str:
    """Scan History Chrome (semua profil + wal/shm) untuk channel_id / @handle
    YouTube, lalu ambil nama channel asli dari halaman publik."""
    import shutil, sqlite3, tempfile
    for base in _chrome_user_data_dirs():
        profs = [d for d in base.iterdir()
                 if d.is_dir() and (d.name == "Default" or d.name.startswith("Profile "))]
        profs.sort(key=lambda d: d.name)
        for prof in profs:
            hist = prof / "History"
            if not hist.is_file():
                continue
            tmp = Path(tempfile.gettempdir()) / f"cu-yt-{prof.name.replace(' ', '_')}.db"
            try:
                shutil.copy2(hist, tmp)
                for ext in ("-wal", "-shm"):
                    side = Path(str(hist) + ext)
                    if side.is_file():
                        shutil.copy2(side, Path(str(tmp) + ext))
                con = sqlite3.connect(str(tmp))
                try:
                    rows = con.execute(
                        "SELECT url, title FROM urls WHERE "
                        "(url LIKE '%youtube.com/channel/%' OR url LIKE '%studio.youtube.com/channel/%' "
                        "OR url LIKE '%youtube.com/@%' OR url LIKE '%youtube.com/c/%') "
                        "ORDER BY last_visit_time DESC LIMIT 30").fetchall()
                finally:
                    con.close()
                for url, title in rows:
                    url = url or ""
                    # 1) channel_id UCxxxx -> halaman publik
                    m = re.search(r"(?:studio\.)?youtube\.com/channel/(UC[\w-]{10,60})", url)
                    if m:
                        name = _yt_channel_name(m.group(1)) or _yt_public_name(
                            f"https://www.youtube.com/channel/{m.group(1)}")
                        if name:
                            return name
                    # 2) @handle -> halaman publik
                    m = re.search(r"youtube\.com/@([A-Za-z0-9_.\-]{2,60})", url)
                    if m:
                        name = _yt_public_name(
                            f"https://www.youtube.com/@{m.group(1)}")
                        if name:
                            return name
                        return f"@{m.group(1)}"[:80]
                    # 3) judul history non-generik
                    t = _clean_name(re.sub(r"\s+", " ", (title or "")).strip(), "youtube")
                    if t:
                        return t
            except Exception:  # noqa: BLE001
                continue
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
    return ""


def detect_account_display_name(platform: str, profile_dir) -> str:
    """Deteksi nama channel/profil asli; fallback '' bila gagal."""
    plat = (platform or "").lower()
    profile = Path(profile_dir) if profile_dir else None
    # 1) Preferences Chrome (nama/email Google)
    if profile is not None and profile.is_dir():
        name = _name_from_preferences(profile)
        if name:
            return name
    # 1c) Judul jendela Chrome aktif (paling cepat & akurat saat FB terbuka)
    name = _name_from_window_titles(platform)
    if name:
        return name
    # 1d) Nama channel/platform dari History Chrome utama
    #     Facebook -> title/slug Fanspage; YouTube -> channel_id/@handle.
    #     Didahulukan SEBELUM gaia_name profil Google Chrome.
    if plat == "facebook":
        name = _facebook_name_from_history()
        if name:
            return name
    elif plat == "youtube":
        name = _youtube_name_from_history()
        if name:
            return name
    # 1e) Local State Chrome utama — gaia_name (fallback terakhir non-DOM)
    name = _name_from_local_state()
    if name:
        return name
    # 2) DOM headless per platform — profil efektif (akun atau Chrome default)
    eff = _effective_profile(profile)
    urls = {
        "youtube": "https://studio.youtube.com",
        "facebook": "https://www.facebook.com/me",
        "instagram": "https://www.instagram.com/accounts/edit/",
        "tiktok": "https://www.tiktok.com/tiktokstudio/upload",
    }
    dom = _headless_dom(eff, urls.get(plat, urls["youtube"]))
    if not dom:
        return ""
    pats = [
        r'"SHORT_NAME"\s*:\s*"([^"]{2,80})"',
        r'"NAME"\s*:\s*"([^"]{2,80})"',
        r'<ytcp-entity-page-header[^>]*>[\s\S]{0,400}?entity-name[^>]*>\s*([^<]{2,80})',
        r'id="entity-name"[^>]*>\s*([^<]{2,80})',
        r'"channelName"\s*:\s*"([^"]{2,80})"',
        r'"username"\s*:\s*"(@?[A-Za-z0-9_.]{2,30})"',
        r'property="og:title"\s+content="([^"]{2,80})"',
        r'<title[^>]*>\s*([^<]{2,80})',
    ]
    if plat == "facebook":
        # judul generik Facebook tidak boleh dipakai sebagai nama
        pats.append(r'aria-label="Profil ([^"]{2,80})"')
    for pat in pats:
        m = re.search(pat, dom)
        if m:
            n = _clean_name(m.group(1), plat)
            if n:
                return n
    return ""


def upload(job: dict, account: dict):
    """Upload via API resmi platform. Return (url, remote_scheduled).

    remote_scheduled=True berarti video sudah masuk jadwal di server
    platform (YouTube publishAt / Meta scheduled_publish_time) — aplikasi
    boleh ditutup. False = terbit langsung saat fungsi ini dipanggil.
    """
    plat = account.get("platform")
    api_fn = UPLOADERS.get(plat)
    if not api_fn:
        raise RuntimeError(f"Platform '{plat}' belum didukung.")
    try:
        return api_fn(job, account)
    except RuntimeError as exc:
        if "Kredensial belum lengkap" in str(exc):
            raise RuntimeError(
                str(exc) + " Buka Jadwal & Auto Upload > Akun > API untuk mengisi token.")
        raise
