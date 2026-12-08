"""Tahap transkrip. Tiga mode: Groq Whisper, Gemini API, dan offline (faster-whisper).

Audio diekstrak ke MP3 16 kHz mono 32 kbps (sekitar 14 MB per jam) lalu dipecah
per 20 menit supaya aman di bawah batas ukuran request per file.
"""
import base64
import json
import re
import time
from pathlib import Path

import httpx

from config import FFMPEG, GROQ_STT_MODEL, PROVIDERS

CHUNK_S = 20 * 60
GEMINI_STT_MODEL = "gemini-3.5-flash-lite"
GEMINI_STT_MODEL_FALLBACK = "gemini-2.5-flash"
GEMINI_BACKOFF = (5, 12, 25)  # detik: retry ke-1, ke-2, ke-3 untuk HTTP 503/429
GEMINI_API = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiBusyError(RuntimeError):
    """Gemini masih 503/429 setelah semua retry — pemicu auto-fallback."""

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
        "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "32k", out,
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
        if r.status_code == 429 and attempt < 3:
            wait = float(r.headers.get("retry-after", "10") or 10)
            time.sleep(min(wait, 60))
            continue
        if r.status_code in (401, 403):
            raise RuntimeError(explain_auth_error("Groq", r.status_code, r.text))
        if r.status_code >= 400:
            raise RuntimeError(f"Transkrip Groq gagal (HTTP {r.status_code}): {r.text[:300]}")
        return r.json()
    raise RuntimeError("Transkrip Groq kena limit terus (HTTP 429). Coba lagi beberapa menit lagi.")


def _gemini_prompt(language) -> str:
    lang_note = ""
    if language == "id":
        lang_note = (" The speech is casual Bahasa Indonesia heavily mixed with English slang "
                     "(e.g. gas, bestie, literally, no cap, wkwk, cuy, mager). Keep every word "
                     "exactly as spoken in its original language, preserve slang spelling, "
                     "never translate or autocorrect.")
    elif language == "en":
        lang_note = (" The speech is casual English often code-switched with Indonesian slang; "
                     "keep the original wording and slang spelling.")
    else:
        lang_note = (" The speech is likely Bahasa Indonesia mixed with English slang; "
                     "keep the original wording and slang spelling.")
    return (
        "You are a precise speech-to-text engine. Transcribe the attached audio file."
        " Return ONLY a JSON object (no markdown fences, no commentary) with this exact shape:\n"
        '{"segments":[{"start":0.0,"end":2.4,"text":"..."}]}\n'
        "Rules:\n"
        '- "start" and "end" are seconds measured from the beginning of THIS audio file (floats).\n'
        "- Split the transcript into short segments of at most ~8 seconds each and cover the whole audio without gaps.\n"
        '- "text" is the exact spoken transcription in its original language' + lang_note + ".\n"
        "- Preserve punctuation. Do not translate. Do not put timestamps inside \"text\"."
    )


def _parse_gemini(data: dict) -> dict:
    """Ubah respons generateContent Gemini menjadi format {words, segments, language}."""
    parts = []
    for cand in data.get("candidates") or []:
        for p in (cand.get("content") or {}).get("parts") or []:
            if p.get("text"):
                parts.append(p["text"])
    raw = "".join(parts).strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE).strip()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        if not m:
            raise RuntimeError(f"Respons Gemini bukan JSON transkrip: {raw[:200]}") from None
        try:
            payload = json.loads(m.group(0))
        except json.JSONDecodeError:
            raise RuntimeError(f"Gagal parse JSON transkrip Gemini: {raw[:200]}") from None
    segs_in = payload.get("segments") if isinstance(payload, dict) else payload
    if not isinstance(segs_in, list):
        raise RuntimeError("Format transkrip Gemini tidak dikenal (segments bukan list).")

    segments, words = [], []
    for sg in segs_in:
        if not isinstance(sg, dict):
            continue
        try:
            s = float(sg.get("start"))
            e = float(sg.get("end"))
        except (TypeError, ValueError):
            continue
        text = str(sg.get("text") or "").strip()
        if not text or e <= s:
            continue
        segments.append({"s": round(s, 3), "e": round(e, 3), "text": text})
        # Gemini tidak menjamin timestamp per kata; tebarkan kata secara proporsional
        # di dalam segmen berdasarkan panjang teks agar caption tetap mengikuti ritme.
        toks = text.split()
        weights = [max(1, len(t)) for t in toks]
        total_w = sum(weights)
        cursor = s
        for j, tok in enumerate(toks):
            share = (e - s) * weights[j] / total_w
            words.append({
                "word": tok,
                "start": round(cursor, 3),
                "end": round(cursor + share, 3),
            })
            cursor += share
    if not segments:
        raise RuntimeError("Transkrip Gemini kosong: tidak ada segmen ucapan yang terdeteksi.")
    return {
        "words": [{"t": w["word"], "s": w["start"], "e": w["end"]} for w in words],
        "segments": segments,
        "language": None,
    }


def gemini_chunk(path: Path, key: str, language, job, model: str = GEMINI_STT_MODEL) -> dict:
    from config import explain_auth_error
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    body = {
        "contents": [{"parts": [
            {"text": _gemini_prompt(language)},
            {"inline_data": {"mime_type": "audio/mpeg", "data": b64}},
        ]}],
        "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
    }
    url = f"{GEMINI_API}/{model}:generateContent"
    headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
    # 1x percobaan awal + maks 3 retry dengan backoff 5s/12s/25s untuk 503/429
    for attempt in range(len(GEMINI_BACKOFF) + 1):
        job.check()
        r = httpx.post(url, headers=headers, json=body, timeout=httpx.Timeout(600, connect=20))
        if r.status_code in (429, 503):
            if attempt < len(GEMINI_BACKOFF):
                wait = GEMINI_BACKOFF[attempt]
                ra = r.headers.get("retry-after")
                if ra:
                    try:
                        wait = max(wait, min(float(ra), 60))
                    except (TypeError, ValueError):
                        pass
                time.sleep(wait)
                continue
            raise GeminiBusyError(
                f"Transkrip Gemini sibuk terus (HTTP {r.status_code}) setelah {len(GEMINI_BACKOFF)} retry.")
        if r.status_code in (401, 403):
            raise RuntimeError(explain_auth_error("Gemini", r.status_code, r.text))
        if r.status_code >= 400:
            raise RuntimeError(f"Transkrip Gemini gagal (HTTP {r.status_code}): {r.text[:300]}")
        return _parse_gemini(r.json())
    raise GeminiBusyError("Transkrip Gemini sibuk (HTTP 503/429) — semua percobaan habis.")


def _chunk_loop(src: Path, duration: float, work: Path, language, job, emit,
                chunk_fn, engine: str, label: str) -> dict:
    words, segments, lang = [], [], None
    n = max(1, int((duration + CHUNK_S - 1) // CHUNK_S))
    for i in range(n):
        start = i * CHUNK_S
        dur = min(CHUNK_S, duration - start)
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


def transcribe_online(src: Path, duration: float, work: Path, key: str, language, job, emit) -> dict:
    if not key:
        raise RuntimeError("API key Groq belum diisi. Buka Pengaturan, isi key Groq (gratis), lalu ulangi.")
    return _chunk_loop(
        src, duration, work, language, job, emit,
        lambda p, lang, j: groq_chunk(p, key, lang, j),
        f"groq:{GROQ_STT_MODEL}", "online (Groq)",
    )


def transcribe_gemini(src: Path, duration: float, work: Path, key: str, language, job, emit) -> dict:
    if not key:
        raise RuntimeError("API key Gemini belum diisi. Buka Pengaturan, isi key Gemini, lalu ulangi.")
    try:
        return _chunk_loop(
            src, duration, work, language, job, emit,
            lambda p, lang, j: gemini_chunk(p, key, lang, j),
            f"gemini:{GEMINI_STT_MODEL}", "online (Gemini)",
        )
    except GeminiBusyError as busy:
        # Auto-fallback 1: Groq Whisper large-v3 bila API key Groq tersedia.
        try:
            import keys as _keys
            groq_key = _keys.get("groq")
        except Exception:  # noqa: BLE001
            groq_key = None
        if groq_key:
            try:
                return _chunk_loop(
                    src, duration, work, language, job, emit,
                    lambda p, lang, j: groq_chunk(p, groq_key, lang, j),
                    f"groq:{GROQ_STT_MODEL} (fallback)", "online (Groq fallback)",
                )
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(
                    f"{busy} Fallback Groq juga gagal: {e}") from None
        # Auto-fallback 2: model Gemini cadangan sebelum menyerah.
        try:
            return _chunk_loop(
                src, duration, work, language, job, emit,
                lambda p, lang, j: gemini_chunk(p, key, lang, j, model=GEMINI_STT_MODEL_FALLBACK),
                f"gemini:{GEMINI_STT_MODEL_FALLBACK} (fallback)", "online (Gemini fallback)",
            )
        except GeminiBusyError:
            raise RuntimeError(
                f"{busy} Model cadangan {GEMINI_STT_MODEL_FALLBACK} juga sibuk. Coba lagi beberapa menit lagi.") from None
