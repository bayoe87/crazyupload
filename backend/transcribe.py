"""Tahap transkrip. Dua mode: Groq Whisper (online) dan offline (faster-whisper).

Audio diekstrak streaming per segmen ke MP3 16 kHz mono 48 kbps (~21 MB per jam)
lewat ffmpeg -ss/-t sebelum -i (fast seek, tanpa baca seluruh file ke RAM).
Video panjang (audio > 20 MB) otomatis dipecah per 15 menit supaya tiap request
ke Groq aman dari error 413 Payload Too Large / timeout.
"""
import time
from pathlib import Path

import httpx

from config import FFMPEG, GROQ_STT_MODEL, PROVIDERS
from proc import interruptible_sleep

CHUNK_S = 20 * 60
CHUNK_S_LONG = 15 * 60
AUDIO_BYTES_PER_SEC = 6000          # 48 kbps mono
AUDIO_CHUNK_LIMIT = 20 * 1024 * 1024


def _chunk_seconds(duration: float) -> float:
    """Durasi segmen audio: 15 menit bila total audio diperkirakan > 20 MB."""
    return CHUNK_S_LONG if duration * AUDIO_BYTES_PER_SEC > AUDIO_CHUNK_LIMIT else CHUNK_S

# Prompt konteks STT: bahasa gaul Indonesia yang sering dicampur istilah Inggris.
ID_SLANG_PROMPT = (
    "Video Bahasa Indonesia gaul yang sering mencampur istilah bahasa Inggris. "
    "Istilah umum: gas, bestie, literally, no cap, based, slay, lowkey, highkey, "
    "nggak, enggak, wkwk, iyess, santuy, mager, gabut, receh, cuy, sis, anjir, "
    "flexing, salty, delulu, baper, rizz. "
    "Pertahankan kata persis seperti diucapkan apa adanya, jangan terjemahkan, "
    "jangan dikoreksi, dan eja istilah Inggris sesuai pelafalan aslinya."
)
EN_SLANG_PROMPT = (
    "Casual English speech often code-switched with Indonesian slang. "
    "Keep the original wording and spelling; do not translate or normalize."
)


def extract_audio(src: Path, out: Path, start: float, dur: float, job):
    job.run([
        FFMPEG, "-hide_banner", "-y", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", src,
        "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "48k", out,
    ])


def groq_chunk(path: Path, key: str, language, job) -> dict:
    data = {
        "model": GROQ_STT_MODEL,
        "response_format": "verbose_json",
        "timestamp_granularities[]": ["word", "segment"],
        "temperature": "0",
    }
    if language in ("id", "en"):
        data["language"] = language
    data["prompt"] = EN_SLANG_PROMPT if language == "en" else ID_SLANG_PROMPT
    from config import api_headers, explain_auth_error
    url = PROVIDERS["groq"]["base"] + "/audio/transcriptions"
    headers = api_headers("groq", key)
    for attempt in range(4):
        job.check()
        with open(path, "rb") as f:
            r = httpx.post(
                url,
                headers=headers,
                data=data,
                files={"file": (path.name, f, "audio/mpeg")},
                timeout=httpx.Timeout(300, connect=20),
            )
        if r.status_code in (429, 503) and attempt < 3:
            wait = float(r.headers.get("retry-after", "10") or 10)
            interruptible_sleep(job, min(wait, 60))
            continue
        if r.status_code in (401, 403):
            raise RuntimeError(explain_auth_error("Groq", r.status_code, r.text))
        if r.status_code >= 400:
            raise RuntimeError(f"Transkrip Groq gagal (HTTP {r.status_code}): {r.text[:300]}")
        return r.json()
    raise RuntimeError("Transkrip Groq kena limit terus (HTTP 429/503). Coba lagi beberapa menit lagi.")


def _chunk_loop(src: Path, duration: float, work: Path, language, job, emit,
                chunk_fn, engine: str, label: str) -> dict:
    words, segments, lang = [], [], None
    cs = _chunk_seconds(duration)
    n = max(1, int((duration + cs - 1) // cs))
    for i in range(n):
        start = i * cs
        dur = min(cs, duration - start)
        if dur <= 0.5:
            break
        mp3 = work / f"audio_{i:02d}.mp3"
        extract_audio(src, mp3, start, dur, job)
        emit("progress", stage="transcribe", pct=round((i + 0.5) * 100 / n, 1),
             detail=f"Transkrip {label} bagian {i + 1} dari {n}" if n > 1 else f"Transkrip {label}")
        res = chunk_fn(mp3, language, job)
        lang = lang or res.get("language")
        for w in res.get("words") or []:
            t = (w.get("word") or "").strip()
            if t:
                words.append({"t": t, "s": round(w["start"] + start, 3), "e": round(w["end"] + start, 3)})
        for s in res.get("segments") or []:
            txt = (s.get("text") or "").strip()
            if txt:
                segments.append({"s": round(s["start"] + start, 3), "e": round(s["end"] + start, 3), "text": txt})
        emit("progress", stage="transcribe", pct=round((i + 1) * 100 / n, 1))
    if not words:
        raise RuntimeError("Transkrip kosong: tidak ada ucapan yang terdeteksi di video ini.")
    return {"engine": engine, "words": words, "segments": segments, "language": lang}


def transcribe_groq(src: Path, duration: float, work: Path, key: str, language, job, emit) -> dict:
    if not key:
        raise RuntimeError("API key Groq belum diisi. Buka Pengaturan, isi key Groq (gratis), lalu ulangi.")
    return _chunk_loop(
        src, duration, work, language, job, emit,
        lambda p, lang, j: groq_chunk(p, key, lang, j),
        f"groq:{GROQ_STT_MODEL}", "online (Groq)",
    )

