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
import time
from pathlib import Path

import httpx

API_TIMEOUT = httpx.Timeout(120, connect=20)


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
    body = {
        "snippet": {"title": title, "description": desc, "tags": tags[:30], "categoryId": "22"},
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
    }
    r = httpx.post(
        "https://www.googleapis.com/upload/youtube/v3/videos"
        "?uploadType=resumable&part=snippet,status",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "video/mp4",
            "X-Upload-Content-Length": str(size),
        },
        json=body, timeout=API_TIMEOUT,
    )
    if r.status_code not in (200, 201):
        raise RuntimeError(f"YouTube menolak upload (HTTP {r.status_code}): {r.text[:250]}")
    loc = r.headers.get("location") or r.headers.get("Location")
    if not loc:
        raise RuntimeError("YouTube tidak mengembalikan URL upload.")
    with open(video, "rb") as f:
        up = httpx.put(loc, content=f.read(), headers={"Content-Type": "video/mp4"},
                       timeout=httpx.Timeout(600, connect=20))
    if up.status_code not in (200, 201):
        raise RuntimeError(f"Upload video YouTube gagal (HTTP {up.status_code}): {up.text[:250]}")
    vid = (up.json() or {}).get("id", "")
    return f"https://www.youtube.com/watch?v={vid}" if vid else "https://www.youtube.com"


# ---------------- TikTok (Content Posting API, FILE_UPLOAD) ----------------

def upload_tiktok(job, account) -> str:
    creds = _creds(account)
    _need(creds, "access_token")
    video = _check_file(job)
    title, _, _, caption = _meta(job, "tiktok")
    token = str(creds["access_token"]).strip()
    size = video.stat().st_size
    chunk = min(size, 64 * 1024 * 1024)
    r = httpx.post(
        "https://open.tiktokapis.com/v2/post/publish/video/init/",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"},
        json={
            "post_info": {
                "title": caption[:2200],
                "privacy_level": "PUBLIC_TO_EVERYONE",
                "disable_duet": False, "disable_comment": False, "disable_stitch": False,
            },
            "source_info": {"source": "FILE_UPLOAD", "video_size": size,
                            "chunk_size": chunk, "total_chunk_count": 1},
        },
        timeout=API_TIMEOUT,
    )
    data = (r.json() or {}).get("data") or {}
    if r.status_code != 200 or data.get("error", {}).get("code") not in (None, "ok"):
        raise RuntimeError(f"TikTok init upload gagal: {r.text[:250]}")
    upload_url, publish_id = data.get("upload_url"), data.get("publish_id")
    if not upload_url:
        raise RuntimeError("TikTok tidak mengembalikan upload_url.")
    with open(video, "rb") as f:
        up = httpx.put(upload_url, content=f.read(), headers={"Content-Type": "video/mp4"},
                       timeout=httpx.Timeout(600, connect=20))
    if up.status_code >= 400:
        raise RuntimeError(f"Upload chunk TikTok gagal (HTTP {up.status_code}).")
    # poll status singkat
    for _ in range(6):
        time.sleep(5)
        st = httpx.get(
            "https://open.tiktokapis.com/v2/post/publish/status/fetch/",
            params={"publish_id": publish_id},
            headers={"Authorization": f"Bearer {token}"}, timeout=API_TIMEOUT,
        )
        sj = ((st.json() or {}).get("data") or {})
        status = (sj.get("status") or "").upper()
        if status == "PUBLISH_COMPLETE" or status == "SUCCESS":
            return "https://www.tiktok.com/"
        if status in ("FAILED", "FAIL"):
            raise RuntimeError(f"TikTok menolak video: {sj.get('fail_reason') or sj.get('error') or status}")
    return "https://www.tiktok.com/  (upload diterima, sedang diproses TikTok)"


# ---------------- Instagram Reels (Graph API, resumable rupload) ----------------

def upload_instagram(job, account) -> str:
    creds = _creds(account)
    _need(creds, "access_token", "ig_user_id")
    video = _check_file(job)
    _, _, _, caption = _meta(job, "instagram")
    token = str(creds["access_token"]).strip()
    ig_id = str(creds["ig_user_id"]).strip()
    base = "https://graph.facebook.com/v21.0"
    size = video.stat().st_size
    r = httpx.post(
        f"{base}/{ig_id}/media",
        data={"media_type": "REELS", "upload_type": "resumable", "caption": caption,
              "access_token": token},
        timeout=API_TIMEOUT,
    )
    j = r.json() or {}
    if r.status_code != 200 or not j.get("uri"):
        raise RuntimeError(f"Instagram media container gagal: {r.text[:250]}")
    container_id, uri = j["id"], j["uri"]
    with open(video, "rb") as f:
        up = httpx.post(uri, content=f.read(),
                        headers={"Authorization": f"OAuth {token}", "offset": "0",
                                 "file_size": str(size), "Content-Type": "application/octet-stream"},
                        timeout=httpx.Timeout(600, connect=20))
    if up.status_code >= 400:
        raise RuntimeError(f"Upload video Instagram gagal (HTTP {up.status_code}): {up.text[:250]}")
    pub = httpx.post(f"{base}/{ig_id}/media_publish",
                     data={"creation_id": container_id, "access_token": token}, timeout=API_TIMEOUT)
    pj = pub.json() or {}
    if pub.status_code != 200 or not pj.get("id"):
        raise RuntimeError(f"Instagram publish gagal: {pub.text[:250]}")
    return "https://www.instagram.com/"


# ---------------- Facebook Reels (Graph API video_reels) ----------------

def upload_facebook(job, account) -> str:
    creds = _creds(account)
    _need(creds, "access_token", "page_id")
    video = _check_file(job)
    title, desc, _, caption = _meta(job, "facebook")
    token = str(creds["access_token"]).strip()
    page_id = str(creds["page_id"]).strip()
    base = "https://graph.facebook.com/v21.0"
    size = video.stat().st_size
    r = httpx.post(
        f"{base}/{page_id}/video_reels",
        data={"upload_phase": "start", "access_token": token},
        timeout=API_TIMEOUT,
    )
    j = r.json() or {}
    if r.status_code != 200 or not j.get("upload_url"):
        raise RuntimeError(f"Facebook Reels init gagal: {r.text[:250]}")
    video_id, uri = j.get("video_id"), j["upload_url"]
    with open(video, "rb") as f:
        up = httpx.post(uri, content=f.read(),
                        headers={"Authorization": f"OAuth {token}", "file_size": str(size),
                                 "Content-Type": "application/octet-stream"},
                        timeout=httpx.Timeout(600, connect=20))
    if up.status_code >= 400:
        raise RuntimeError(f"Upload video Facebook gagal (HTTP {up.status_code}): {up.text[:250]}")
    fin = httpx.post(
        f"{base}/{page_id}/video_reels",
        data={"upload_phase": "finish", "video_id": video_id, "video_state": "PUBLISHED",
              "description": caption[:2200], "access_token": token},
        timeout=API_TIMEOUT,
    )
    if fin.status_code != 200:
        raise RuntimeError(f"Facebook Reels publish gagal: {fin.text[:250]}")
    return f"https://www.facebook.com/{page_id}/videos/{video_id}" if video_id else "https://www.facebook.com/"


UPLOADERS = {
    "youtube": upload_youtube,
    "tiktok": upload_tiktok,
    "instagram": upload_instagram,
    "facebook": upload_facebook,
}


def upload(job: dict, account: dict) -> str:
    fn = UPLOADERS.get(account.get("platform"))
    if not fn:
        raise RuntimeError(f"Platform '{account.get('platform')}' belum didukung.")
    return fn(job, account)
